"""Local stack for the M15 dashboard: a throw-away PostgreSQL cluster (initdb, user-level, unix socket), the M14
API (serving the built dashboard at /app when it exists), and optional seeding with ONE SYNTHETIC survey package
processed by the real M03-M13 pipeline.

Everything seeded here is synthetic and labelled so by its package manifest (data_status = synthetic); it is
used for development and the frontend-backend integration tests, never as a field result.

Usage (from processing/):
    uv run --extra backend python ../scripts/dashboard_stack.py --dir /tmp/mstack --port 8765 [--seed-synthetic]

Writes <dir>/stack.json with the API base URL and the generated test-account credentials (local only, never
committed). Stops the cluster on Ctrl-C / SIGTERM.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROLES = {"admin": "admin", "engineer": "engineer", "analyst": "analyst", "surveyor": "surveyor", "viewer": "viewer"}
REPO = Path(__file__).resolve().parents[1]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_cluster(d: Path) -> tuple[str, callable]:
    if not shutil.which("initdb") or not shutil.which("pg_ctl"):
        raise SystemExit("PostgreSQL server binaries (initdb, pg_ctl) are required")
    sock = d / "sock"
    sock.mkdir(parents=True, exist_ok=True)
    port = free_port()
    subprocess.run(["initdb", "-D", str(d / "pg"), "-A", "trust", "-U", "postgres"], check=True, capture_output=True)
    subprocess.run(
        [
            "pg_ctl",
            "-D",
            str(d / "pg"),
            "-o",
            f"-k {sock} -p {port} -c listen_addresses=''",
            "-l",
            str(d / "pg.log"),
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
    )

    def stop():
        subprocess.run(["pg_ctl", "-D", str(d / "pg"), "-m", "fast", "stop"], capture_output=True)

    from sqlalchemy import create_engine, text

    eng = create_engine(
        f"postgresql+psycopg://postgres@/postgres?host={sock}&port={port}", isolation_level="AUTOCOMMIT"
    )
    with eng.connect() as c:
        c.execute(text("CREATE DATABASE margatlas"))
    eng.dispose()
    return f"postgresql+psycopg://postgres@/margatlas?host={sock}&port={port}", stop


def seed_users(url: str) -> dict[str, str]:
    from margatlas.backend.db import make_engine, sessions
    from margatlas.backend.jobs import audit
    from margatlas.backend.models import User
    from margatlas.backend.security import hash_password

    creds = {}
    S = sessions(make_engine(url))
    with S() as s:
        for name, role in ROLES.items():
            pw = secrets.token_urlsafe(12)
            u = User(
                username=name, password_hash=hash_password(pw), role=role, active=True, created_at=datetime.now(UTC)
            )
            s.add(u)
            s.flush()
            audit(s, None, "user.create_cli", "user", str(u.id), {"username": name, "role": role})
            creds[name] = pw
        s.commit()
    return creds


def seed_synthetic(base: str, creds: dict[str, str], d: Path, settings) -> str:
    """Upload and process one synthetic package through the real API and worker."""
    import httpx

    from margatlas.backend.db import make_engine, sessions
    from margatlas.backend.jobs import work_once
    from margatlas.backend.settings_holder import set_settings
    from margatlas.package.synthetic import generate

    # synthetic shocks (t_s, peak m/s^2) so M11-M13 have candidate events to report - still synthetic data
    shocks = ((25.0, 9.0), (38.0, 7.0), (52.0, 11.0), (53.5, 8.0), (66.0, 10.0))
    pkg = generate(d / "synthetic_pkg", seed=11, duration_s=90, road_impulses=shocks)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(pkg.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(pkg).as_posix())
    data = buf.getvalue()
    with httpx.Client(base_url=base, timeout=120) as c:

        def tok(u):
            return {
                "Authorization": "Bearer "
                + c.post("/auth/token", json={"username": u, "password": creds[u]}).json()["access_token"]
            }

        r = c.post(
            "/surveys",
            headers=tok("surveyor") | {"X-Content-SHA256": hashlib.sha256(data).hexdigest()},
            files={"file": ("synthetic.zip", data, "application/zip")},
        )
        r.raise_for_status()
        sid = r.json()["survey_id"]
        c.post(f"/surveys/{sid}/process", headers=tok("engineer"), json={}).raise_for_status()
    set_settings(settings)
    S = sessions(make_engine(settings.database_url))
    print("worker:", work_once(S, settings.job_lease_s), flush=True)
    return sid


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", required=True, type=Path, help="state directory (must not exist)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--seed-synthetic", action="store_true", help="upload + process one synthetic package")
    ap.add_argument("--frontend-dist", type=Path, default=REPO / "frontend" / "dist")
    a = ap.parse_args()
    if a.dir.exists() and any(a.dir.iterdir()):
        raise SystemExit(f"{a.dir} exists and is not empty")
    a.dir.mkdir(parents=True, exist_ok=True)
    url, stop = start_cluster(a.dir)
    try:
        import threading

        import uvicorn

        from margatlas.backend.api import create_app
        from margatlas.backend.config import Settings
        from margatlas.backend.db import migrate

        migrate(url)
        creds = seed_users(url)
        st = Settings(database_url=url, storage_root=a.dir / "storage", data_dir=a.dir / "storage" / "data")
        if a.frontend_dist.is_dir():
            os.environ["MARGATLAS_FRONTEND_DIST"] = str(a.frontend_dist)
        app = create_app(st)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=a.port, log_level="warning"))
        th = threading.Thread(target=server.run, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{a.port}"
        import time

        import httpx

        for _ in range(100):
            try:
                if httpx.get(base + "/health").status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        sid = seed_synthetic(base, creds, a.dir, st) if a.seed_synthetic else None
        info = {"base_url": base, "credentials": creds, "synthetic_survey_id": sid, "database_url": url}
        (a.dir / "stack.json").write_text(json.dumps(info, indent=2))
        print(f"READY {base} (state {a.dir / 'stack.json'})", flush=True)
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
        th.join()
    except KeyboardInterrupt:
        pass
    finally:
        stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
