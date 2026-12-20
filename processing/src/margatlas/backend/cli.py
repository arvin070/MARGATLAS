"""``margatlas backend migrate|create-user|serve|worker`` (settings from MARGATLAS_* environment variables)."""

from __future__ import annotations

import getpass
import os
import time
from datetime import UTC, datetime

from .config import Settings


def migrate_cmd() -> int:
    from .db import migrate

    migrate(Settings.from_env().database_url)
    print("database migrated to head")
    return 0


def create_user_cmd(username: str, role: str) -> int:
    from sqlalchemy import select

    from .db import make_engine, sessions
    from .jobs import audit
    from .models import User
    from .security import hash_password

    pw = os.environ.get("MARGATLAS_NEW_USER_PASSWORD") or getpass.getpass(f"password for {username}: ")
    S = sessions(make_engine(Settings.from_env().database_url))
    with S() as s:
        if s.scalar(select(User).where(User.username == username)):
            raise SystemExit("user exists")
        u = User(
            username=username, password_hash=hash_password(pw), role=role, active=True, created_at=datetime.now(UTC)
        )
        s.add(u)
        s.flush()
        audit(s, None, "user.create_cli", "user", str(u.id), {"username": username, "role": role})
        s.commit()
    print(f"created {role} {username}")
    return 0


def serve_cmd(host: str, port: int) -> int:
    import uvicorn

    from .api import create_app

    uvicorn.run(create_app(Settings.from_env()), host=host, port=port)
    return 0


def worker_cmd(poll_s: float, once: bool) -> int:
    from .db import make_engine, sessions
    from .jobs import work_once
    from .settings_holder import set_settings

    st = Settings.from_env()
    set_settings(st)
    S = sessions(make_engine(st.database_url))
    while True:
        r = work_once(S, st.job_lease_s)
        if r is not None:
            print(f"job finished: {r}", flush=True)
        if once:
            return 0
        if r is None:
            time.sleep(poll_s)


def export_cmd(survey_id: str, fmt: str, out: str, evidence: bool) -> int:
    """Write an M16 export / report straight from the database (operator use; the CLI user is trusted with evidence
    only when --evidence is given)."""
    from pathlib import Path

    from ..exports.service import produce
    from .db import make_engine, sessions
    from .jobs import audit
    from .models import Survey
    from .storage import Storage

    st = Settings.from_env()
    S = sessions(make_engine(st.database_url))
    with S() as s:
        sv = s.get(Survey, survey_id)
        if sv is None:
            raise SystemExit(f"survey {survey_id} not found")
        o = produce(s, survey_id, fmt, Storage(st.storage_root).package_dir(sv.package_sha256), evidence)
        audit(s, None, "export.create_cli", "survey", survey_id, {"format": fmt, "fingerprint": o.fingerprint})
        s.commit()
    p = Path(out)
    if p.is_dir():
        p = p / o.filename
    p.write_bytes(o.data)
    print(f"wrote {p} ({len(o.data)} bytes, fingerprint {o.fingerprint})")
    return 0
