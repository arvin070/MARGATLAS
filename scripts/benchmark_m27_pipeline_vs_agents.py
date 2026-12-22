"""M27: original processing pipeline (pre-M22 code, from a git worktree) versus the multi-agent orchestration (this
checkout) on identical SYNTHETIC packages: wall time, stage outcomes, run-id parity, and behaviour under an
injected failure (benefit of failure isolation). Each run is a fresh process with a fresh runs directory.

    git worktree add <dir> b26e9e6   # M21 commit: run_pipeline before the orchestrator
    cd processing && uv run python ../scripts/benchmark_m27_pipeline_vs_agents.py --legacy <dir>/processing
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RUNNER = r"""
import json, sys, time
from pathlib import Path
from margatlas.backend.pipeline import PipelineConfig, run_pipeline, StageFailed
a = json.loads(sys.argv[1])
cfg = PipelineConfig(device_cal=Path(a["dev"]) if a["dev"] else None, mount_cal=Path(a["mount"]) if a["mount"] else None,
                     fail_at_stage=a.get("fail"))
t0 = time.perf_counter()
try:
    st = run_pipeline(Path(a["pkg"]), Path(a["runs"]), cfg); err = None
except StageFailed as e:
    st, err = e.stages, e.stage
print(json.dumps({"wall_s": time.perf_counter() - t0, "failed_stage": err,
                  "stages": {s["stage"]: [s["status"], s.get("run_id")] for s in st}}))
"""


def run(project: Path, args: dict) -> dict:
    p = subprocess.run(["uv", "run", "--directory", str(project), "python", "-c", RUNNER, json.dumps(args)],
                       capture_output=True, text=True)  # fmt: skip
    if p.returncode != 0:
        return {"error": p.stderr[-1500:]}
    return json.loads(p.stdout.strip().splitlines()[-1])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy", required=True, type=Path)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--out", default=str(ROOT / "docs/benchmarks/m27" / datetime.now(UTC).strftime("%Y-%m-%d")))
    a = ap.parse_args()
    sys.path.insert(0, str(ROOT / "processing" / "tests"))
    from margatlas.package.synthetic import generate
    from test_agents import _calibrations

    tmp = Path(tempfile.mkdtemp(prefix="m27pva."))
    dev, mount = _calibrations(tmp)
    work = {
        "sensors_180s": {"pkg": str(generate(tmp / "s", seed=9, duration_s=180)), "dev": None, "mount": None},
        "video_width_60s": {"pkg": str(generate(tmp / "v", seed=41, duration_s=60, with_video=True,
                                                video_size=(640, 360))), "dev": str(dev), "mount": str(mount)},
    }  # fmt: skip
    current = ROOT / "processing"
    res: dict = {"date_utc": datetime.now(UTC).isoformat(), "evidence": "system_measurement on SYNTHETIC packages",
                 "legacy_code": "git b26e9e6 (M21, run_pipeline before M22)", "workloads": {}}  # fmt: skip
    n = 0
    for name, w in work.items():
        times: dict[str, list[float]] = {"pipeline": [], "agents": []}
        last: dict = {}
        for _ in range(a.reps):
            for which, proj in (("pipeline", a.legacy), ("agents", current)):  # alternate to share thermal state
                n += 1
                r = run(proj, w | {"runs": str(tmp / f"runs_{n}")})
                if "error" in r:
                    res["workloads"][name] = {"error": r["error"]}
                    break
                times[which].append(r["wall_s"])
                last[which] = r
        lp, la = last.get("pipeline", {}).get("stages", {}), last.get("agents", {}).get("stages", {})
        shared = sorted(set(lp) & set(la))
        res["workloads"][name] = {
            "wall_s_median": {k: round(statistics.median(v), 2) for k, v in times.items() if v},
            "wall_s_all": {k: [round(x, 2) for x in v] for k, v in times.items()},
            "overhead_s": round(statistics.median(times["agents"]) - statistics.median(times["pipeline"]), 2)
            if times["agents"] and times["pipeline"] else None,
            "stage_outcomes": {s: {"pipeline": lp[s][0], "agents": la[s][0]} for s in shared},
            "run_ids_identical_for_stages_that_ran": all(lp[s][1] == la[s][1] for s in shared
                                                         if lp[s][0] in ("ran", "reused") and la[s][0] in ("ran", "reused")),
        }  # fmt: skip
    # benefit: failure isolation under an injected failure of the width stage
    w = work["video_width_60s"]
    iso = {}
    for which, proj in (("pipeline", a.legacy), ("agents", current)):
        n += 1
        r = run(proj, w | {"runs": str(tmp / f"runs_{n}"), "fail": "width"})
        ran = [s for s, (st, _rid) in r.get("stages", {}).items() if st in ("ran", "reused")]
        iso[which] = {"failed_stage": r.get("failed_stage"), "stages_completed": ran, "n_completed": len(ran),
                      "error": r.get("error")}  # fmt: skip
    res["failure_isolation_width_injected"] = iso
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "pipeline_vs_agents.json").write_text(json.dumps(res, indent=1).replace(str(Path.home()), "~"))
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
