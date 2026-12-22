"""M26 resource measurement (Linux, no extra dependencies): system snapshot, GPU inspection via ``nvidia-smi`` and
torch, and a per-task monitor that samples process memory and GPU memory while a task runs.

Every value is measured or explicitly ``None`` with a reason; nothing is estimated. Process-level figures cover the
whole process: with ``max_workers=1`` (the default) they are attributable to the running task, otherwise the
monitor records how many tasks overlapped.
"""

from __future__ import annotations

import os
import resource
import shutil
import subprocess
import threading
import time
from pathlib import Path

PAGE = os.sysconf("SC_PAGE_SIZE")


def _meminfo() -> dict[str, int]:
    out = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            out[k] = int(v.split()[0]) * 1024
    except OSError:
        pass
    return out


def rss_bytes() -> int | None:
    try:
        return int(Path("/proc/self/statm").read_text().split()[1]) * PAGE
    except (OSError, ValueError, IndexError):
        return None


def gpu_devices() -> dict:
    """Actual GPU state from nvidia-smi (total / used / free MiB). Empty with a reason when unavailable."""
    smi = shutil.which("nvidia-smi")
    if smi is None:
        return {"available": False, "reason": "nvidia-smi not found", "devices": []}
    try:
        out = subprocess.run([smi, "--query-gpu=index,name,memory.total,memory.used,memory.free,driver_version",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, check=True)  # fmt: skip
    except (subprocess.SubprocessError, OSError) as e:
        return {"available": False, "reason": f"nvidia-smi failed: {type(e).__name__}", "devices": []}
    devs = []
    for line in out.stdout.strip().splitlines():
        i, name, tot, used, free, drv = (x.strip() for x in line.split(","))
        devs.append({"index": int(i), "name": name, "total_mib": int(tot), "used_mib": int(used), "free_mib": int(free),
                     "driver": drv})  # fmt: skip
    return {"available": bool(devs), "reason": None if devs else "no GPU listed", "devices": devs}


def gpu_process_mib(pid: int | None = None) -> int | None:
    """GPU memory used by this process (MiB); 0 when the process holds no CUDA context; None when unknown."""
    smi = shutil.which("nvidia-smi")
    if smi is None:
        return None
    pid = pid or os.getpid()
    try:
        out = subprocess.run([smi, "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5, check=True)  # fmt: skip
    except (subprocess.SubprocessError, OSError):
        return None
    total = 0
    for line in out.stdout.strip().splitlines():
        p, m = (x.strip() for x in line.split(","))
        if p.isdigit() and int(p) == pid:
            total += int(m)
    return total


def torch_cuda() -> dict:
    import importlib.util

    if importlib.util.find_spec("torch") is None:
        return {"available": False, "reason": "torch not installed"}
    import torch

    if not torch.cuda.is_available():
        return {
            "available": False,
            "reason": f"torch {torch.__version__} has no usable CUDA device",
            "torch": torch.__version__,
        }
    free, total = torch.cuda.mem_get_info()
    return {"available": True, "device": torch.cuda.get_device_name(0), "free_mib": free // 2**20,
            "total_mib": total // 2**20, "torch": torch.__version__}  # fmt: skip


def system_snapshot(data_dir: Path | None = None) -> dict:
    mi = _meminfo()
    disk = shutil.disk_usage(data_dir) if data_dir and Path(data_dir).exists() else None
    return {
        "cpu_count": os.cpu_count(),
        "load_avg_1m": os.getloadavg()[0],
        "ram_total_mib": mi.get("MemTotal", 0) // 2**20 or None,
        "ram_available_mib": mi.get("MemAvailable", 0) // 2**20 or None,
        "process_rss_mib": round((rss_bytes() or 0) / 2**20, 1),
        "disk_free_gib": round(disk.free / 2**30, 1) if disk else None,
        "gpu": gpu_devices(),
    }


def bounded_workers(requested: int, *, per_worker_mib: int = 2048, reserve_mib: int = 2048) -> tuple[int, str]:
    """Cap concurrency by cores and *available* RAM (design budget: ``per_worker_mib`` per task plus a reserve; the
    budget is a configuration value, not a measurement)."""
    avail = (_meminfo().get("MemAvailable", 0) // 2**20) or None
    by_cpu = max(1, (os.cpu_count() or 2) // 2)
    by_ram = max(1, (avail - reserve_mib) // per_worker_mib) if avail else 1
    n = max(1, min(requested, by_cpu, by_ram))
    return n, (f"requested {requested}; cores allow {by_cpu}; available RAM {avail} MiB allows {by_ram} at "
               f"{per_worker_mib} MiB per task + {reserve_mib} MiB reserve")  # fmt: skip


class ResourceMonitor:
    """Samples process RSS (and GPU memory every ``gpu_every_s``) in a background thread during one task."""

    def __init__(self, interval_s: float = 0.1, gpu_every_s: float = 1.0, gpu: bool | None = None):
        self.interval_s, self.gpu_every_s = interval_s, gpu_every_s
        self.gpu = shutil.which("nvidia-smi") is not None if gpu is None else gpu
        self._stop = threading.Event()
        self._peak = 0
        self._gpu_proc_peak: int | None = None
        self._gpu_dev_peak: int | None = None
        self._samples = 0

    def __enter__(self) -> ResourceMonitor:
        self.t0 = time.perf_counter()
        r = resource.getrusage(resource.RUSAGE_SELF)
        c = resource.getrusage(resource.RUSAGE_CHILDREN)
        self.cpu0 = (r.ru_utime + r.ru_stime, c.ru_utime + c.ru_stime)
        self.rss0 = rss_bytes()
        self._th = threading.Thread(target=self._loop, name="margatlas-monitor", daemon=True)
        self._th.start()
        return self

    def _loop(self) -> None:
        last_gpu = 0.0
        while not self._stop.is_set():
            r = rss_bytes()
            if r:
                self._peak = max(self._peak, r)
            self._samples += 1
            now = time.perf_counter()
            if self.gpu and now - last_gpu >= self.gpu_every_s:
                last_gpu = now
                p = gpu_process_mib()
                if p is not None:
                    self._gpu_proc_peak = max(self._gpu_proc_peak or 0, p)
                d = gpu_devices()
                if d["devices"]:
                    self._gpu_dev_peak = max(self._gpu_dev_peak or 0, d["devices"][0]["used_mib"])
            self._stop.wait(self.interval_s)

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._th.join(timeout=2)
        wall = time.perf_counter() - self.t0
        r = resource.getrusage(resource.RUSAGE_SELF)
        c = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu_self = r.ru_utime + r.ru_stime - self.cpu0[0]
        cpu_child = c.ru_utime + c.ru_stime - self.cpu0[1]
        rss1 = rss_bytes()
        self.result = {
            "wall_s": round(wall, 3),
            "cpu_s": round(cpu_self, 3),
            "cpu_children_s": round(cpu_child, 3),
            "cpu_cores_equivalent": round((cpu_self + cpu_child) / wall, 2) if wall > 0 else None,
            "rss_start_mib": round((self.rss0 or 0) / 2**20, 1),
            "rss_end_mib": round((rss1 or 0) / 2**20, 1),
            "rss_peak_mib": round(max(self._peak, rss1 or 0) / 2**20, 1),
            "gpu_process_peak_mib": self._gpu_proc_peak,
            "gpu_device_used_peak_mib": self._gpu_dev_peak,
            "gpu_note": None if self.gpu else "nvidia-smi not available: GPU memory not measured",
            "samples": self._samples,
        }
