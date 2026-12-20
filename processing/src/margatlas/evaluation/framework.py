"""Evaluation run bookkeeping: metric rows, environment capture, provisional target comparison, results + report.

Every metric row states its **evidence** (what kind of data produced it) and **status**:

evidence  synthetic_simulation | public_dataset | field | system_measurement (on synthetic input)
status    measured | missing_evidence | failed | not_applicable

A provisional target is compared only with the evidence that exists: ``met_on_synthetic_only`` is NOT a met target
(it says the method can work under the simulator's assumptions), ``met_on_public_dataset`` is not field validation,
and a target counts as met for MARGATLAS only with ``field`` evidence - which does not exist yet.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]

# Provisional research targets (docs/ROADMAP.md) - not guarantees, not official standards.
TARGETS = {
    "defect_precision": (">=", 0.85),
    "defect_recall": (">=", 0.80),
    "asset_precision": (">=", 0.85),
    "width_mae_m": ("<=", 0.30),
    "length_abs_error_pct": ("<=", 2.0),
    "geolocation_median_m": ("<=", 5.0),
    "duplicate_rate": ("<=", 0.05),
}


@dataclass
class Metric:
    suite: str
    name: str
    value: float | int | str | None
    unit: str | None
    evidence: str
    status: str = "measured"
    scenario: str | None = None
    source: str | None = None
    note: str | None = None
    target_key: str | None = None
    target: str | None = None
    target_comparison: str | None = None

    def compare(self) -> Metric:
        if self.target_key is None:
            return self
        op, thr = TARGETS[self.target_key]
        self.target = f"{op} {thr}"
        if self.status != "measured" or not isinstance(self.value, (int, float)):
            self.target_comparison = "not_evaluable_missing_evidence"
            return self
        ok = self.value >= thr if op == ">=" else self.value <= thr
        if self.evidence == "field":
            self.target_comparison = "met" if ok else "not_met"
        else:
            self.target_comparison = f"met_on_{self.evidence}_only" if ok else f"not_met_on_{self.evidence}"
        return self


@dataclass
class Run:
    out: Path
    quick: bool
    metrics: list[Metric] = field(default_factory=list)
    artefacts: dict[str, dict] = field(default_factory=dict)
    commands: list[dict] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)
    started_utc: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))

    def add(self, *ms: Metric) -> None:
        self.metrics.extend(m.compare() for m in ms)

    def missing(self, suite: str, name: str, why: str, target_key: str | None = None, unit: str | None = None) -> None:
        self.add(Metric(suite, name, None, unit, "field", status="missing_evidence", note=why, target_key=target_key))

    def artefact(self, key: str, path: Path, how: str) -> dict:
        data = json.loads(Path(path).read_text())
        self.artefacts[key] = {
            "path": str(Path(path).relative_to(self.out))
            if Path(path).is_relative_to(self.out)
            else str(Path(path).resolve().relative_to(REPO))
            if Path(path).resolve().is_relative_to(REPO)
            else Path(path).name,  # never record absolute local paths
            "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            "how": how,
        }
        return data

    def script(self, key: str, script: str, args: list[str]) -> dict | None:
        """Run one of the repository's evaluators (scripts/*.py) and load its JSON output."""
        out = self.out / "artefacts" / f"{key}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, str(REPO / "scripts" / script), *args, "--out", str(out)]
        t0 = datetime.now(UTC)
        p = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO / "processing")
        rec = {
            "key": key,
            "command": " ".join(["python", f"scripts/{script}", *args, "--out", f"artefacts/{key}.json"]),
            "returncode": p.returncode,
            "seconds": round((datetime.now(UTC) - t0).total_seconds(), 1),
        }
        self.commands.append(rec)
        if p.returncode != 0:
            self.failures.append({"key": key, "stderr_tail": p.stderr[-2000:]})
            return None
        return self.artefact(key, out, rec["command"])


def environment() -> dict:
    def git(*a):
        try:
            return subprocess.run(["git", *a], capture_output=True, text=True, cwd=REPO, check=True).stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            return None

    versions = {}
    for mod in ("numpy", "scipy", "cv2", "torch", "torchvision", "shapely", "pyproj", "sqlalchemy", "fastapi"):
        try:
            m = __import__(mod)
            versions[mod] = getattr(m, "__version__", "unknown")
        except ImportError:
            versions[mod] = None
    mem = None
    try:
        mem = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (ValueError, OSError):
        pass
    return {
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "memory_gib": mem,
        "gpu_used": False,
        "packages": versions,
    }


def write(run: Run) -> dict:
    res = {
        "what": "MARGATLAS M18 evaluation run",
        "started_utc": run.started_utc,
        "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "quick": run.quick,
        "environment": environment(),
        "targets_note": "Provisional research targets, not guarantees or official standards. A target counts as met "
        "only with field evidence; synthetic and public-dataset results say what the method can do under those "
        "conditions.",
        "metrics": [asdict(m) for m in run.metrics],
        "commands": run.commands,
        "artefacts": run.artefacts,
        "failures": run.failures,
    }
    (run.out / "results.json").write_text(json.dumps(res, indent=1, default=str) + "\n")
    (run.out / "REPORT.md").write_text(report_markdown(res))
    return res


def _fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def report_markdown(res: dict) -> str:
    ms = res["metrics"]
    env = res["environment"]
    lines = [
        "# MARGATLAS evaluation report (generated)",
        "",
        f"Run {res['started_utc']} to {res['finished_utc']}{' (quick settings)' if res['quick'] else ''}; commit "
        f"`{(env['git_commit'] or 'unknown')[:12]}`{' with uncommitted changes' if env['git_dirty'] else ''}; "
        f"{env['platform']}, {env['cpu_count']} CPUs, {env['memory_gib']} GiB; GPU not used.",
        "",
        "Evidence types: **synthetic_simulation** (known truth from MARGATLAS simulators; not field accuracy), "
        "**public_dataset** (RDD2022 images; not MARGATLAS field data), **system_measurement** (this computer, "
        "synthetic input), **field** (independent reference measurements from a pilot survey: none exist yet).",
        "",
        "## Provisional targets",
        "",
        "| Target | Value | Evidence | Comparison |",
        "|---|---|---|---|",
    ]
    for m in ms:
        if m["target_key"]:
            lines.append(
                f"| {m['target_key']} {m['target']} | {_fmt(m['value'])} | {m['evidence']} ({m['scenario'] or m['name']}) | {m['target_comparison']} |"
            )
    for suite in dict.fromkeys(m["suite"] for m in ms):
        lines += [
            "",
            f"## {suite}",
            "",
            "| Metric | Scenario | Value | Unit | Evidence | Status | Note |",
            "|---|---|---|---|---|---|---|",
        ]
        for m in ms:
            if m["suite"] == suite:
                note = (m["note"] or "").replace("|", "/")
                lines.append(
                    f"| {m['name']} | {m['scenario'] or ''} | {_fmt(m['value'])} | {m['unit'] or ''} | {m['evidence']} | {m['status']} | {note} |"
                )
    missing = [m for m in ms if m["status"] == "missing_evidence"]
    lines += ["", "## Missing evidence", ""]
    lines += [f"* {m['suite']}: {m['name']} — {m['note']}" for m in missing] or ["* none"]
    lines += ["", "## Failures during this run", ""]
    lines += [f"* {f['key']}: {f.get('stderr_tail', '')[-300:]}" for f in res["failures"]] or ["* none"]
    lines += ["", "## Reproduce", ""]
    lines += [f"* `{c['command']}` ({c['seconds']} s, exit {c['returncode']})" for c in res["commands"]]
    lines += [
        "",
        "No statement in this report concerns accident or casualty reduction: that needs longitudinal studies that have not been done.",
        "",
    ]
    return "\n".join(lines)
