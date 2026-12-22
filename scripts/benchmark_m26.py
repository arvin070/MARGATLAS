"""M26 benchmark: latency, memory and reliability of the orchestrated agents on representative SYNTHETIC workloads,
measured on this machine. Every workload runs in a fresh Python process (clean peak RSS). Results:
docs/benchmarks/m26/<date>/results.json and REPORT.md. Nothing is estimated; values that cannot be measured here
(GPU memory of a CPU-only torch build) are reported as such.

    uv run --directory processing python ../scripts/benchmark_m26.py [--damage-model DIR] [--out DIR]
"""

from __future__ import annotations

import argparse
import json
import random
import resource
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "processing" / "tests"))


def _calib(tmp: Path):
    from test_agents import _calibrations

    return _calibrations(tmp)


def _km(ctx) -> float | None:
    a = ctx.artefacts.get("alignment_run")
    if not a:
        return None
    s = json.loads((a / "alignment_summary.json").read_text())
    return s["lengths_m"]["smoothed_geodesic_m"] / 1000


def _summ(plan, res, ctx, wall) -> dict:
    tasks = {}
    for r in res.tasks:
        t = r.telemetry
        if t and t.duration_s is not None:
            tasks[r.task] = {"state": r.state.value, "duration_s": t.duration_s, "cpu_s": t.resources.get("cpu_s"),
                             "rss_peak_mib": t.resources.get("rss_peak_mib"),
                             "gpu_process_peak_mib": t.resources.get("gpu_process_peak_mib"), "device": t.device}  # fmt: skip
    busy = sum(v["duration_s"] for v in tasks.values())
    km = _km(ctx)
    return {"state": res.state, "wall_s": round(wall, 2), "task_time_s": round(busy, 2),
            "orchestration_overhead_s": round(wall - busy, 2), "km": round(km, 3) if km else None,
            "s_per_km": round(wall / km, 1) if km else None,
            "process_peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
            "tasks": tasks, "states": {r.task: r.state.value for r in res.tasks}}  # fmt: skip


def workload(name: str, args) -> dict:
    from margatlas.agents import AgentContext, default_registry
    from margatlas.agents.orchestrator import orchestrate
    from margatlas.package.synthetic import generate

    tmp = Path(tempfile.mkdtemp(prefix="m26bench."))
    if name == "sensors_180s":
        pkg = generate(tmp / "pkg", seed=9, duration_s=180)
        ctx = AgentContext(package=pkg, runs_dir=tmp / "runs")
    elif name == "video_width_60s":
        pkg = generate(tmp / "pkg", seed=41, duration_s=60, with_video=True, video_size=(640, 360))
        dev, mount = _calib(tmp)
        ctx = AgentContext(package=pkg, runs_dir=tmp / "runs", device_cal=dev, mount_cal=mount)
    elif name == "video_real_damage_model_40s":
        pkg = generate(tmp / "pkg", seed=41, duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360),
                       video_fps=10)  # fmt: skip
        dev, mount = _calib(tmp)
        ctx = AgentContext(package=pkg, runs_dir=tmp / "runs", device_cal=dev, mount_cal=mount,
                           damage_model_dir=Path(args.damage_model))  # fmt: skip
    else:
        raise SystemExit(f"unknown workload {name}")
    reg = default_registry()
    t0 = time.perf_counter()
    plan, res = orchestrate(ctx, reg)
    out = _summ(plan, res, ctx, time.perf_counter() - t0)
    if name == "video_real_damage_model_40s":  # model cache: second detector request in the same process
        from margatlas.damage.model import CACHE_STATS, cached_detector

        card = json.loads((Path(args.damage_model) / "model_card.json").read_text())
        t1 = time.perf_counter()
        cached_detector(Path(args.damage_model) / "model.pt", card["input"]["min_size"], card["input"]["max_size"],
                        classes=tuple(card["classes"]), backbone=card.get("backbone", "mobilenet_v3_large_fpn"))  # fmt: skip
        out["model_cache"] = {"second_request_s": round(time.perf_counter() - t1, 4), **CACHE_STATS}
        from margatlas.obs.gpu import choose_detector_config

        out["detector_config"] = {k: v for k, v in choose_detector_config(Path(args.damage_model)).items()
                                  if k in ("device", "batch_size", "reason")}  # fmt: skip
    return out


def reliability(n_runs: int, p_fail: float, attempts: int) -> dict:
    """Transient tool failures injected at random (seeded); each run must either finish every task or end in a
    recorded FAILED state with the dependants blocked - never hang or crash."""
    from margatlas.agents import AgentContext, default_registry
    from margatlas.agents.adapters import default_tools
    from margatlas.agents.orchestrator import orchestrate
    from margatlas.package.synthetic import generate

    tmp = Path(tempfile.mkdtemp(prefix="m26rel."))
    pkg = generate(tmp / "pkg", seed=9, duration_s=20)
    rng = random.Random(26)
    stats = {"runs": n_runs, "p_fail_per_call": p_fail, "max_attempts": attempts, "injected": 0, "runs_completed": 0,
             "runs_failed_safely": 0, "runs_crashed": 0, "tasks_recovered_by_retry": 0, "tasks_failed": 0}  # fmt: skip
    for i in range(n_runs):
        tools = default_tools()
        for name in ("ingest_survey", "align_survey", "motion_survey", "fuse_hazards", "assess_hazards"):
            fn = tools.get(name).fn

            def flaky(*a, _f=fn, **k):
                if rng.random() < p_fail:
                    stats["injected"] += 1
                    raise OSError("injected transient fault")
                return _f(*a, **k)

            tools.replace(name, flaky)
        try:
            _, res = orchestrate(AgentContext(package=pkg, runs_dir=tmp / f"runs{i}"), default_registry(tools),
                                 max_attempts=attempts)  # fmt: skip
        except Exception:  # noqa: BLE001 - counted, never expected
            stats["runs_crashed"] += 1
            continue
        stats["tasks_recovered_by_retry"] += sum(1 for r in res.tasks if r.attempts > 1 and r.state.value != "FAILED")
        stats["tasks_failed"] += len(res.failed)
        if res.failed:
            ok = all(
                r.state.value in ("BLOCKED", "COMPLETED", "REVIEW_REQUIRED", "SKIPPED", "FAILED") for r in res.tasks
            )
            stats["runs_failed_safely"] += int(ok)
        else:
            stats["runs_completed"] += 1
    return stats


def interrupted() -> dict:
    """Interrupt after alignment, resume from the checkpoint; the resumed result must equal an uninterrupted run."""
    from margatlas.agents import AgentContext, default_registry
    from margatlas.agents.executor import ExecutionOptions
    from margatlas.agents.orchestrator import orchestrate
    from margatlas.package.synthetic import generate

    tmp = Path(tempfile.mkdtemp(prefix="m26int."))
    pkg = generate(tmp / "pkg", seed=9, duration_s=60)
    flag = {"stop": False}

    def prog(recs):
        flag["stop"] = flag["stop"] or any(r.task == "align" for r in recs)

    _, r1 = orchestrate(AgentContext(package=pkg, runs_dir=tmp / "a"), default_registry(),
                        options=ExecutionOptions(checkpoint_dir=tmp / "ck", progress=prog, cancel=lambda: flag["stop"]))  # fmt: skip
    t0 = time.perf_counter()
    _, r2 = orchestrate(AgentContext(package=pkg, runs_dir=tmp / "a"), default_registry(),
                        options=ExecutionOptions(checkpoint_dir=tmp / "ck"))  # fmt: skip
    resume_s = time.perf_counter() - t0
    _, r3 = orchestrate(AgentContext(package=pkg, runs_dir=tmp / "b"), default_registry())
    return {"first_state": r1.state, "resumed_state": r2.state, "restored": sorted(r.task for r in r2.tasks
                                                                                   if r.restored_from_checkpoint),
            "resume_s": round(resume_s, 2), "artefacts_identical_to_uninterrupted": r2.artefacts == r3.artefacts}  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--damage-model", default=str(Path.home() / "margatlas-data/models/rddfrcnn-6c7e7729eeac"))
    ap.add_argument("--out", default=str(ROOT / "docs/benchmarks/m26" / datetime.now(UTC).strftime("%Y-%m-%d")))
    ap.add_argument("--one")
    ap.add_argument("--reliability-runs", type=int, default=20)
    a = ap.parse_args()
    if a.one:
        r = {"reliability": lambda: reliability(a.reliability_runs, 0.3, 3),
             "interrupted": interrupted}.get(a.one, lambda: workload(a.one, a))()  # fmt: skip
        print(json.dumps(r, default=str))
        return 0
    from margatlas.obs.resources import system_snapshot, torch_cuda

    res = {"date_utc": datetime.now(UTC).isoformat(), "evidence": "system_measurement on SYNTHETIC packages",
           "machine": system_snapshot() | {"torch_cuda": torch_cuda()}, "workloads": {}}  # fmt: skip
    names = ["sensors_180s", "video_width_60s"]
    if Path(a.damage_model, "model.pt").is_file():
        names.append("video_real_damage_model_40s")
    else:
        res["workloads"]["video_real_damage_model_40s"] = {
            "status": "not_run",
            "reason": "no damage model on this machine",
        }
    for n in [*names, "reliability", "interrupted"]:
        p = subprocess.run([sys.executable, __file__, "--one", n, "--damage-model", a.damage_model,
                            "--reliability-runs", str(a.reliability_runs)], capture_output=True, text=True)  # fmt: skip
        last = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else ""
        res["workloads"][n] = json.loads(last) if p.returncode == 0 and last.startswith("{") else {
            "status": "error", "stderr_tail": p.stderr[-1500:]}  # fmt: skip
        print(n, "done", flush=True)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(res, indent=1, default=str).replace(str(Path.home()), "~")
    (out / "results.json").write_text(txt)
    print(out / "results.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
