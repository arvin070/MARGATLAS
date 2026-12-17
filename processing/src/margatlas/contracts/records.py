"""Validate JSON Lines files of contract records (the module-to-module exchange format)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from . import CONTRACTS, ID_FIELDS


@dataclass
class RecordIssue:
    line: int
    code: str
    message: str


@dataclass
class RecordsReport:
    path: str
    records: int = 0
    by_contract: dict[str, int] = field(default_factory=dict)
    issues: list[RecordIssue] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.issues


def validate_jsonl(path: str | Path, known_ids: set[str] | None = None) -> RecordsReport:
    """Validate every line, reject duplicate primary IDs (within the file and against ``known_ids``)."""
    path = Path(path)
    rep = RecordsReport(str(path))
    seen: dict[str, int] = {}
    known = known_ids or set()
    with path.open("r", encoding="utf-8") as f:
        for n, line in enumerate(f, start=1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as e:
                rep.issues.append(RecordIssue(n, "NOT_JSON", str(e)))
                continue
            name = obj.get("contract", "") if isinstance(obj, dict) else ""
            short = name.removeprefix("margatlas.")
            if short not in ID_FIELDS:
                rep.issues.append(RecordIssue(n, "UNKNOWN_CONTRACT", f"unsupported contract {name!r}"))
                continue
            try:
                rec = CONTRACTS[short].model_validate_json(line)
            except ValidationError as e:
                for err in e.errors():
                    loc = ".".join(str(x) for x in err["loc"]) or "<record>"
                    rep.issues.append(RecordIssue(n, "RECORD_INVALID", f"{short}.{loc}: {err['msg']}"))
                continue
            rid = getattr(rec, ID_FIELDS[short])
            if rid in seen:
                rep.issues.append(RecordIssue(n, "DUPLICATE_ID", f"{rid} already defined on line {seen[rid]}"))
                continue
            if rid in known:
                rep.issues.append(RecordIssue(n, "DUPLICATE_ID", f"{rid} already exists in another file"))
                continue
            seen[rid] = n
            rep.records += 1
            rep.by_contract[short] = rep.by_contract.get(short, 0) + 1
    return rep
