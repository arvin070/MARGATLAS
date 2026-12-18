#!/usr/bin/env python3
"""Benchmark M03 processing time and peak memory on this machine (SYNTHETIC test-pattern video).

    cd processing && uv run python ../scripts/benchmark_m03.py [--out ../docs/benchmarks/m03.json]

Each case runs the M03 pipeline in a fresh subprocess, which reports its own peak RSS (RUSAGE_SELF); the ffmpeg
encoder used to generate the input is excluded. ffprobe children are not reported (Linux ru_maxrss of a forked
child includes the parent's pre-exec size, so the value would be meaningless). Test-pattern video compresses differently from road footage,
so decode cost per frame is comparable but file sizes are not.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from margatlas.package.synthetic import generate

CASES = [
    {"name": "720p30_120s", "size": (1280, 720), "fps": 30, "duration_s": 120.5},
    {"name": "1080p30_300s", "size": (1920, 1080), "fps": 30, "duration_s": 300.5},
]


def run_case(case: dict, td: Path, sample_interval: float) -> dict:
    pkg = td / case["name"]
    t = time.perf_counter()
    generate(
        pkg,
        seed=1,
        duration_s=case["duration_s"],
        with_video=True,
        video_size=case["size"],
        video_fps=case["fps"],
        camera_drop_frames=(100, 1234, 2001),
    )
    gen_s = time.perf_counter() - t
    code = (
        "import sys,json,resource;from margatlas.ingest.pipeline import process_survey, ProcessParams;"
        f"process_survey(sys.argv[1], sys.argv[2], ProcessParams(sample_interval_s={sample_interval}));"
        "print(json.dumps({'self_kb': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,"
        "'children_kb': resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss}))"
    )
    t = time.perf_counter()
    res = subprocess.run(
        [sys.executable, "-c", code, str(pkg), str(td / "runs")], check=True, capture_output=True, text=True
    )
    wall = time.perf_counter() - t
    mem = json.loads(res.stdout.strip().splitlines()[-1])
    run = next((td / "runs").glob("*/run_*"))
    q = json.loads((run / "survey_quality.json").read_text())
    seg = next(iter(q["metrics"]["video_segments"].values()))
    size = sum(p.stat().st_size for p in pkg.rglob("*") if p.is_file())
    out = {
        "case": case["name"],
        "video_s": case["duration_s"] - 1.0,
        "encoded_frames": seg["encoded_frames"],
        "package_mb": round(size / 1e6, 1),
        "generate_s": round(gen_s, 1),
        "process_wall_s": round(wall, 2),
        "realtime_factor": round((case["duration_s"] - 1.0) / wall, 2),
        "peak_rss_python_mb": round(mem["self_kb"] / 1024, 1),
        # children ru_maxrss inherits the parent's pre-exec high-water mark after fork, so it is not reported
        "frames_sampled": seg["frames_sampled"],
        "sync_status": seg["sync_status"],
    }
    import shutil

    shutil.rmtree(td / "runs")
    shutil.rmtree(pkg)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--sample-interval", type=float, default=1.0)
    a = ap.parse_args()
    import cv2
    import numpy

    host = {
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "python": sys.version.split()[0],
        "opencv": cv2.__version__,
        "numpy": numpy.__version__,
        "gpu_used": False,
        "note": "SYNTHETIC test-pattern video; CPU only; other desktop processes were running",
    }
    try:
        host["mem_total_gb"] = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9, 1)
    except (ValueError, OSError):
        pass
    results = []
    with tempfile.TemporaryDirectory() as td:
        for c in CASES:
            r = run_case(c, Path(td), a.sample_interval)
            print(json.dumps(r))
            results.append(r)
    doc = {"host": host, "sample_interval_s": a.sample_interval, "results": results}
    if a.out:
        Path(a.out).write_text(json.dumps(doc, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
