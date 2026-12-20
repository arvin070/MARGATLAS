"""System performance on this computer: processing latency per kilometre, peak memory, storage per kilometre and
offline operation, measured by running the backend pipeline in a child process on synthetic packages.

* latency: wall-clock seconds of ``run_pipeline`` / surveyed km (M04 smoothed length of the processed package);
* memory: peak resident set size of the child process (``getrusage(RUSAGE_CHILDREN).ru_maxrss``, Linux KiB);
* storage: package bytes and derived-output bytes per km;
* offline: the child runs with a socket guard that refuses every non-local connection and records attempts.

Battery consumption needs the phone and is not measurable here (reported as missing evidence). Synthetic videos are
small (640x360 or less), so storage per km of video is not representative of a phone recording.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

CHILD = textwrap.dedent(
    """
    import json, resource, sys, time
    from pathlib import Path
    from margatlas.backend.pipeline import PipelineConfig, run_pipeline
    a = json.loads(sys.argv[1])
    cfg = PipelineConfig(**{k: (Path(v) if v else None) for k, v in a["cfg"].items()})
    t = time.perf_counter()
    try:
        st = run_pipeline(Path(a["pkg"]), Path(a["runs"]), cfg)
        ok, err = True, None
    except Exception as e:
        st, ok, err = getattr(e, "stages", []), False, f"{type(e).__name__}: {e}"
    print(json.dumps({"seconds": time.perf_counter() - t, "ok": ok, "error": err,
                      "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                      "stages": [{k: s.get(k) for k in ("stage", "status", "reason", "run_dir")} for s in st]}))
    """
)

GUARD = textwrap.dedent(
    """
    import os, socket
    _orig = socket.socket.connect
    def _guard(self, addr):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            host = addr[0] if isinstance(addr, tuple) else str(addr)
            if host not in ("127.0.0.1", "::1", "localhost"):
                with open(os.environ["MARGATLAS_NET_LOG"], "a") as fh:
                    fh.write(f"{host}\\n")
                raise OSError("network disabled for the offline test")
        return _orig(self, addr)
    socket.socket.connect = _guard
    """
)


def dir_bytes(p: Path) -> int:
    return sum(f.stat().st_size for f in Path(p).rglob("*") if f.is_file())


def run_child(pkg: Path, runs: Path, cfg: dict, work: Path, offline: bool = True) -> dict:
    env = dict(os.environ)
    netlog = work / "net_attempts.log"
    netlog.write_text("")
    if offline:
        g = work / "guard"
        g.mkdir(exist_ok=True)
        (g / "sitecustomize.py").write_text(GUARD)
        env["PYTHONPATH"] = f"{g}{os.pathsep}{env.get('PYTHONPATH', '')}"
        env["MARGATLAS_NET_LOG"] = str(netlog)
    p = subprocess.run(
        [sys.executable, "-c", CHILD, json.dumps({"pkg": str(pkg), "runs": str(runs), "cfg": cfg})],
        capture_output=True,
        text=True,
        env=env,
    )
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        out = {"ok": False, "error": p.stderr[-1500:], "seconds": None, "stages": []}
    out["peak_rss_mib"] = round(out["peak_rss_kib"] / 1024, 1) if out.get("peak_rss_kib") else None
    out["peak_rss_note"] = "peak RSS of the Python pipeline process (excludes ffmpeg / ffprobe helpers)"
    out["network_attempts"] = [x for x in netlog.read_text().splitlines() if x]
    return out


def surveyed_km(stages: list[dict]) -> float | None:
    for s in stages:
        if s.get("stage") == "align" and s.get("run_dir"):
            f = Path(s["run_dir"]) / "alignment_summary.json"
            if f.is_file():
                m = json.loads(f.read_text()).get("lengths_m", {}).get("smoothed_geodesic_m")
                return m / 1000 if m else None
    return None


def measure(pkg: Path, runs: Path, cfg: dict, work: Path) -> dict:
    out = run_child(pkg, runs, cfg, work)
    km = surveyed_km(out["stages"])
    derived = sum(
        dir_bytes(Path(s["run_dir"])) for s in out["stages"] if s.get("run_dir") and Path(s["run_dir"]).is_dir()
    )
    pb = dir_bytes(pkg)
    out |= {
        "km": km,
        "seconds_per_km": out["seconds"] / km if out.get("seconds") and km else None,
        "package_bytes": pb,
        "package_mib_per_km": pb / 2**20 / km if km else None,
        "derived_bytes": derived,
        "derived_mib_per_km": derived / 2**20 / km if km else None,
    }
    return out
