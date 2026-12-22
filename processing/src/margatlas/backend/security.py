"""Authentication (scrypt password hashes, opaque bearer tokens stored as SHA-256) and role-based permissions.

Roles: admin (everything), engineer (read, process, review decisions incl. confirm / reject / correct, evidence),
analyst (read, upload, process, comment / request evidence, evidence), surveyor (upload and read own surveys),
viewer (read derived records; no evidence). Evidence imagery is served redacted (M18); only admins may request the
original frame, and every such access is audited.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

ROLES = ("admin", "engineer", "analyst", "surveyor", "viewer")
PERMISSIONS = {
    "read": {"admin", "engineer", "analyst", "viewer", "surveyor"},
    "read_all_surveys": {"admin", "engineer", "analyst", "viewer"},
    "upload": {"admin", "analyst", "surveyor"},
    "process": {"admin", "engineer", "analyst"},
    "evidence": {"admin", "engineer", "analyst"},  # redacted imagery (faces / plates blurred) and sensor windows
    "evidence_unredacted": {"admin"},  # original frames; every access audited
    "review_decide": {"admin", "engineer"},  # confirm / reject / correct
    "review_comment": {"admin", "engineer", "analyst"},  # comment / request_evidence
    "manage_users": {"admin"},
    "audit": {"admin"},
    "retry_jobs": {"admin", "engineer"},
    "agent_health": {"admin", "engineer"},  # M26: system health and resource state
}


def allowed(role: str, perm: str) -> bool:
    return role in PERMISSIONS.get(perm, set())


def hash_password(pw: str) -> str:
    if len(pw) < 10:
        raise ValueError("password must have at least 10 characters")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, dk = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(got.hex(), dk)
    except (ValueError, TypeError):
        return False


def new_token() -> tuple[str, str]:
    """(token for the client, SHA-256 stored in the database)."""
    t = secrets.token_urlsafe(32)
    return t, hashlib.sha256(t.encode()).hexdigest()


def token_sha(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()
