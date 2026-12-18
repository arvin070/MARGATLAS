"""Versioned, reproducible run directories.

``run_id`` is derived from (module, module version, input manifest SHA-256, canonical parameters), so the
same inputs + code version + parameters always map to the same run directory. ``run.json`` (RunRecord)
holds everything needed to reproduce the run; output files are hashed. Output files contain no wall-clock
times, so a re-run can be compared byte-for-byte (``margatlas verify-run``).
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from .. import __version__
from ..contracts.common import _b32
from ..contracts.derived import RunRecord
from ..package.validate import sha256_file

MODULE = "processing.ingest"


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def run_id_for(manifest_sha256: str, params: dict, module: str = MODULE, extra: str = "") -> str:
    h = hashlib.sha256("\x1f".join([module, __version__, manifest_sha256, canonical(params), extra]).encode()).digest()
    return "run_" + _b32(h[:17])


def code_revision() -> str | None:
    root = Path(__file__).resolve().parents[4]
    try:
        rev = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--", "processing/src"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        return rev + ("-dirty" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return None


def environment() -> dict[str, str]:
    import cv2
    import numpy
    import pydantic
    import scipy

    ff = subprocess.run(["ffprobe", "-version"], capture_output=True, text=True).stdout.splitlines()[:1]
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "margatlas": __version__,
        "numpy": numpy.__version__,
        "scipy": scipy.__version__,
        "opencv": cv2.__version__,
        "pydantic": pydantic.__version__,
        "ffprobe": ff[0] if ff else "unknown",
    }


class RunWriter:
    def __init__(self, run_dir: Path, module: str = MODULE):
        self.dir = run_dir
        self.module = module
        self.outputs: dict[str, str] = {}

    def path(self, rel: str) -> Path:
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def write_json(self, rel: str, obj) -> None:
        p = self.path(rel)
        data = obj.model_dump(mode="json") if hasattr(obj, "model_dump") else obj
        p.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.outputs[rel] = sha256_file(p)

    def write_jsonl(self, rel: str, rows) -> int:
        p = self.path(rel)
        n = 0
        with p.open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(r.model_dump_json() + "\n")
                n += 1
        self.outputs[rel] = sha256_file(p)
        return n

    def register(self, rel: str) -> None:
        self.outputs[rel] = sha256_file(self.dir / rel)

    def finish(
        self, run_id: str, params: dict, inputs: dict[str, str], started: datetime, status: str, seed: int | None = None
    ) -> RunRecord:
        rec = RunRecord(
            run_id=run_id,
            module=self.module,
            module_version=__version__,
            code_revision=code_revision(),
            parameters=params,
            parameters_sha256=hashlib.sha256(canonical(params).encode()).hexdigest(),
            inputs=inputs,
            outputs=dict(sorted(self.outputs.items())),
            environment=environment(),
            random_seed=seed,
            started_utc=started,
            ended_utc=datetime.now(UTC),
            status=status,
        )
        (self.dir / "run.json").write_text(json.dumps(rec.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
        return rec


def normalized_sha256(path: Path) -> str:
    """Content hash ignoring wall-clock provenance fields (``provenance.created_utc``) in JSON/JSONL outputs."""
    if path.suffix not in (".jsonl", ".json", ".geojson"):
        return sha256_file(path)

    def strip(o):
        if isinstance(o, dict):
            return {k: strip(v) for k, v in o.items() if k != "created_utc"}
        if isinstance(o, list):
            return [strip(v) for v in o]
        return o

    h = hashlib.sha256()
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines() if path.suffix == ".jsonl" else [text]
    for line in lines:
        if line.strip():
            h.update(canonical(strip(json.loads(line))).encode() + b"\n")
    return h.hexdigest()
