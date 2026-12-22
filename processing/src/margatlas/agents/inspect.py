"""Read-only inspection of engine outputs, used by the Evidence Verification and Uncertainty Assessment agents and for
every agent's confidence metadata. Values are copied from stored records; nothing is estimated here."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from ..contracts.agents import ConfidenceMetadata, UncertaintySummary
from ..contracts.common import DataStatus

UNC_KEYS = {"value", "unit", "kind", "confidence_level", "method"}
# existing quality flags that say a value must be treated with caution until checked
CAUTION_FLAGS = (
    "MODEL_UNVALIDATED",
    "SCALE_UNVERIFIED",
    "FRAME_CLOCK_UNVERIFIED",
    "INTRINSICS_NOMINAL",
    "INTRINSICS_UNKNOWN",
    "MOUNT_UNCALIBRATED",
    "EXTRAPOLATED",
)


def _jsonl_files(run_dirs: list[Path]) -> list[Path]:
    out: list[Path] = []
    for d in run_dirs:
        if d is not None and Path(d).is_dir():
            out += sorted(Path(d).rglob("*.jsonl"))
    return out


def _walk(obj, path: str, visit) -> None:
    if isinstance(obj, dict):
        visit(path, obj)
        for k, v in obj.items():
            _walk(v, f"{path}.{k}" if path else k, visit)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, path, visit)


def summarise_runs(run_dirs: list[Path], validation_evidence: str) -> ConfidenceMetadata:
    counts: Counter[str] = Counter()
    nulls: Counter[str] = Counter()
    flags: Counter[str] = Counter()
    statuses: set[str] = set()
    unc: dict[tuple, list[float]] = defaultdict(list)
    for f in _jsonl_files(run_dirs):
        stem = f.stem
        with f.open(encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                counts[stem] += 1

                def visit(path, d, stem=stem):
                    if UNC_KEYS <= d.keys() and isinstance(d.get("value"), int | float):
                        unc[(stem, path, d["unit"], d["kind"], float(d["confidence_level"]))].append(float(d["value"]))
                    for k, v in d.items():
                        if k.endswith("_unavailable_reason") and v:
                            nulls[f"{stem}.{(path + '.' if path else '')}{k.removesuffix('_unavailable_reason')}"] += 1
                        elif k == "quality_flags" and isinstance(v, list):
                            flags.update(x for x in v if isinstance(x, str))
                        elif k == "data_status" and isinstance(v, str):
                            statuses.add(v)

                _walk(rec, "", visit)
    summaries = []
    for (stem, path, unit, kind, level), vals in sorted(unc.items()):
        a = np.asarray(vals)
        summaries.append(
            UncertaintySummary(
                records=stem,
                field=path,
                unit=unit,
                kind=kind,
                confidence_level=level,
                n=len(vals),
                median=float(np.median(a)),
                p95=float(np.percentile(a, 95)),
                max=float(a.max()),
            )
        )
    notes = []
    if not counts:
        notes.append("no JSON Lines records in the outputs")
    if DataStatus.synthetic.value in statuses:
        notes.append("outputs include SYNTHETIC data: not a field result")
    return ConfidenceMetadata(
        data_status=sorted(DataStatus(s) for s in statuses if s in DataStatus._value2member_map_),
        validation_evidence=validation_evidence,
        record_counts=dict(sorted(counts.items())),
        uncertainty=summaries,
        null_values=dict(sorted(nulls.items())),
        quality_flags=dict(sorted(flags.items())),
        notes=notes,
    )


def verify_records(run_dirs: list[Path]) -> dict:
    """Validate every JSON Lines file of contract records against its contract (M01 ``validate_jsonl``), with
    duplicate ids checked across files. Files that are not contract records are listed, not validated."""
    from ..contracts import ID_FIELDS
    from ..contracts.records import validate_jsonl

    known: set[str] = set()
    files, not_contract = [], []
    for f in _jsonl_files(run_dirs):
        first = next((x for x in f.read_text(encoding="utf-8").splitlines() if x.strip()), None)
        if first is None:
            files.append({"file": f"{f.parent.name}/{f.name}", "records": 0, "issues": []})
            continue
        try:
            name = str(json.loads(first).get("contract", "")).removeprefix("margatlas.")
        except (json.JSONDecodeError, AttributeError):
            name = ""
        if name not in ID_FIELDS:
            not_contract.append(f"{f.parent.name}/{f.name}")
            continue
        rep = validate_jsonl(f, known)
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    rid = json.loads(line).get(ID_FIELDS[name])
                except (json.JSONDecodeError, AttributeError):
                    rid = None
                if rid:
                    known.add(rid)
        files.append(
            {
                "file": f"{f.parent.name}/{f.name}",
                "records": rep.records,
                "by_contract": rep.by_contract,
                "issues": [f"line {i.line} {i.code}: {i.message}" for i in rep.issues[:20]],
                "issue_count": len(rep.issues),
            }
        )
    return {
        "files": files,
        "not_contract_records": not_contract,
        "issue_count": sum(x.get("issue_count", 0) for x in files),
    }


def verify_evidence(pkg: Path, run_dirs: list[Path]) -> dict:
    """Check that every evidence reference with a path points to an existing file inside the package, and that its
    SHA-256 matches when the record stores one (raw evidence is never copied or modified)."""
    from ..package.validate import sha256_file

    root = Path(pkg).resolve()
    hashes: dict[Path, str] = {}
    checked, missing, outside, mismatch = 0, [], [], []

    def visit(_path, d):
        nonlocal checked
        if not ("evidence_id" in d and "kind" in d and d.get("path")):
            return
        checked += 1
        rel = str(d["path"])
        p = (root / rel).resolve()
        if not p.is_relative_to(root):
            outside.append(rel)
            return
        if not p.is_file():
            missing.append(rel)
            return
        if d.get("file_sha256"):
            if p not in hashes:
                hashes[p] = sha256_file(p)
            if hashes[p] != d["file_sha256"]:
                mismatch.append(rel)

    for f in _jsonl_files(run_dirs):
        with f.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    try:
                        _walk(json.loads(line), "", visit)
                    except json.JSONDecodeError:
                        continue
    return {
        "references_checked": checked,
        "missing_files": sorted(set(missing))[:50],
        "outside_package": sorted(set(outside))[:50],
        "sha256_mismatch": sorted(set(mismatch))[:50],
        "files_hashed": len(hashes),
    }
