"""M26 structured logging: one JSON object per line, with a redaction filter.

Agent and executor events are logged with ids, states, durations and error codes only. The filter removes fields
that may carry sensitive content (questions, answers, reviewer comments, credentials, evidence bytes) and masks
token-, e-mail- and home-path-like strings in any message, so these never reach log files that operators can read.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path

LOGGER = "margatlas.agents"
SENSITIVE_KEYS = frozenset({"question", "answer", "answer_markdown", "comment", "password", "token", "authorization",
                            "access_token", "secret", "api_key", "content", "data", "notes", "corrections"})  # fmt: skip
PATTERNS = [
    (re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]{8,}"), "Bearer [REDACTED]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[EMAIL]"),
    (re.compile(r"(?i)(password|passwd|token|secret|api[_-]?key)\s*[=:]\s*\S+"), r"\1=[REDACTED]"),
    (re.compile(r"/home/[^/\s]+"), "/home/[USER]"),
]


def redact(v):
    if isinstance(v, dict):
        return {k: ("[REDACTED]" if k.lower() in SENSITIVE_KEYS else redact(x)) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [redact(x) for x in v]
    if isinstance(v, str):
        for pat, rep in PATTERNS:
            v = pat.sub(rep, v)
        return v
    return v


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ev = getattr(record, "event", None) or {}
        out = {"ts": datetime.now(UTC).isoformat(), "level": record.levelname, "logger": record.name,
               "msg": record.getMessage()} | (ev if isinstance(ev, dict) else {"event": ev})  # fmt: skip
        return json.dumps(redact(out), default=str, ensure_ascii=False)


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(str(record.msg))
        if record.args:
            record.args = tuple(
                redact(str(a)) for a in (record.args if isinstance(record.args, tuple) else (record.args,))
            )
        return True


def configure(path: Path | None = None, level: int = logging.INFO) -> logging.Logger:
    """JSON lines to ``path`` (and nothing else). Safe to call more than once."""
    log = logging.getLogger(LOGGER)
    log.setLevel(level)
    if path is not None and not any(getattr(h, "_margatlas", None) == str(path) for h in log.handlers):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        h = logging.FileHandler(path, encoding="utf-8")
        h.setFormatter(JsonFormatter())
        h.addFilter(RedactionFilter())
        h._margatlas = str(path)  # type: ignore[attr-defined]
        log.addHandler(h)
    return log


def event(name: str, level: int = logging.INFO, **fields) -> None:
    logging.getLogger(LOGGER).log(level, name, extra={"event": {"event": name, **fields}})
