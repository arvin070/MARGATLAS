"""M26 health checks: database, disk, memory, GPU, programs, detector runtime, local LLM, stale worker leases and
the agents' tool availability. Each check is ok / warn / fail with the measured value."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from .resources import system_snapshot, torch_cuda


def _c(name, status, detail, value=None) -> dict:
    return {"check": name, "status": status, "detail": detail, "value": value}


def health(session=None, data_dir: Path | None = None) -> dict:
    checks = []
    snap = system_snapshot(data_dir)
    if session is not None:
        from sqlalchemy import select, text

        from ..backend.models import ProcessingJob

        try:
            session.execute(text("SELECT 1"))
            checks.append(_c("database", "ok", "reachable"))
            now = datetime.now(UTC)
            stale = [j.id for j in session.scalars(select(ProcessingJob).where(ProcessingJob.status == "running"))
                     if j.lease_until and j.lease_until < now]  # fmt: skip
            checks.append(_c("worker_leases", "warn" if stale else "ok",
                             f"{len(stale)} running job(s) with an expired lease (crashed worker; reclaimed on next "
                             "claim)" if stale else "no expired leases", len(stale)))  # fmt: skip
        except Exception as e:  # noqa: BLE001
            checks.append(_c("database", "fail", f"{type(e).__name__}"))
    disk = snap["disk_free_gib"]
    if disk is not None:
        checks.append(_c("disk", "ok" if disk >= 5 else "warn" if disk >= 1 else "fail", f"{disk} GiB free", disk))
    ram = snap["ram_available_mib"]
    checks.append(_c("memory", "ok" if (ram or 0) >= 2048 else "warn",
                     f"{ram} MiB available of {snap['ram_total_mib']} MiB", ram))  # fmt: skip
    g = snap["gpu"]
    if g["available"]:
        d = g["devices"][0]
        checks.append(_c("gpu", "ok", f"{d['name']}: {d['free_mib']} MiB free of {d['total_mib']} MiB", d))
    else:
        checks.append(_c("gpu", "warn", g["reason"]))
    tc = torch_cuda()
    checks.append(_c("torch_cuda", "ok" if tc["available"] else "warn",
                     "CUDA usable by the detectors" if tc["available"] else f"{tc['reason']}: detectors run on the CPU"))  # fmt: skip
    for prog in ("ffmpeg", "ffprobe"):
        checks.append(_c(prog, "ok" if shutil.which(prog) else "fail", "on PATH" if shutil.which(prog) else "missing"))
    rt = all(importlib.util.find_spec(m) for m in ("torch", "torchvision"))
    checks.append(_c("detector_runtime", "ok" if rt else "warn", "torch + torchvision installed" if rt
                     else "vision extra not installed: detection tasks are blocked"))  # fmt: skip
    llm = os.environ.get("MARGATLAS_COWORKER_LLM")
    if not llm:
        checks.append(_c("local_llm", "ok", "not configured: the CoWorker uses the deterministic rule interpreter"))
    else:
        url = os.environ.get("MARGATLAS_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
        try:
            with urllib.request.urlopen(f"{url}/api/version", timeout=2) as r:  # noqa: S310 - local URL
                v = json.loads(r.read()).get("version")
            checks.append(_c("local_llm", "ok", f"{llm} configured; Ollama {v} reachable"))
        except Exception as e:  # noqa: BLE001
            checks.append(_c("local_llm", "warn", f"{llm} configured but Ollama unreachable ({type(e).__name__}): "
                             "the CoWorker falls back to the rules"))  # fmt: skip
    from ..agents import default_registry

    av = default_registry().availability()
    bad = [a.agent_id for a in av if a.environment == "tools_unavailable"]
    checks.append(_c("agents", "warn" if bad else "ok", f"{len(av)} registered; tools unavailable for: "
                     f"{', '.join(bad) or 'none'}", len(av)))  # fmt: skip
    worst = (
        "fail"
        if any(c["status"] == "fail" for c in checks)
        else "warn"
        if any(c["status"] == "warn" for c in checks)
        else "ok"
    )
    return {"status": worst, "checked_utc": datetime.now(UTC).isoformat(), "checks": checks, "system": snap}
