"""Process-wide settings for the API and the worker (set once at start-up)."""

from __future__ import annotations

from .config import Settings

_S: Settings | None = None


def set_settings(s: Settings) -> None:
    global _S
    _S = s


def get_settings() -> Settings:
    if _S is None:
        raise RuntimeError("backend settings not initialised")
    return _S
