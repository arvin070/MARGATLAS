"""Registered model directories for the backend (audit finding F1).

The API never takes a server path for a model. A client names a model by its id, which is the name of a directory
directly inside the model root (``MARGATLAS_MODEL_ROOT``, default ``<data_dir>/models``). Only an administrator
places directories there (copy, mount or symlink), so the set of models the server reads is decided by whoever
runs the server, not by the request.

An id is one path component: letters, digits, ``_``, ``.`` and ``-``, at most 64 characters, starting with a
letter or digit. Separators, ``..`` and absolute paths are therefore impossible. A directory counts as registered
only when it contains ``model_card.json``; nothing is hashed or loaded here.

Errors never echo a filesystem path, so an unknown id reveals nothing about the server's files.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .config import Settings

MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class ModelNotRegistered(ValueError):
    """The id is malformed or names no registered model directory."""


def model_root(settings: Settings) -> Path:
    return settings.model_root if settings.model_root is not None else settings.data_dir / "models"


def resolve_model(root: Path, model_id: str) -> Path:
    """Directory of a registered model, or ModelNotRegistered. The message names the id, never a path."""
    if not isinstance(model_id, str) or not MODEL_ID.fullmatch(model_id) or ".." in model_id:
        raise ModelNotRegistered("model id must be 1-64 characters of A-Z a-z 0-9 _ . - (no paths)")
    d = root / model_id
    if not (d.is_dir() and (d / "model_card.json").is_file()):
        raise ModelNotRegistered(f"model '{model_id}' is not registered on this server")
    return d


def list_models(root: Path) -> list[dict]:
    """Registered models: id plus what the model card says about itself. No paths, no hashing."""
    out: list[dict] = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not MODEL_ID.fullmatch(d.name) or not (d.is_dir() and (d / "model_card.json").is_file()):
            continue
        try:
            card = json.loads((d / "model_card.json").read_text())
        except (OSError, ValueError):
            out.append({"model_id": d.name, "error": "model_card.json is not valid JSON"})
            continue
        if not isinstance(card, dict):
            out.append({"model_id": d.name, "error": "model_card.json is not an object"})
            continue
        out.append(
            {
                "model_id": d.name,
                "card_model_id": card.get("model_id"),
                "backend": card.get("backend"),
                "classes": card.get("classes"),
                "status": card.get("status"),
                "weights_sha256": card.get("weights_sha256"),
                "licence": card.get("licence"),
            }
        )
    return out
