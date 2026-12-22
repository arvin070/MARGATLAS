"""Generate docs/API.md from the FastAPI application's own OpenAPI schema (no database needed).

cd processing && uv run --extra backend python ../scripts/make_api_doc.py
"""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def main() -> int:
    import margatlas.backend.api as api_mod
    from margatlas.backend.api import create_app
    from margatlas.backend.config import Settings

    api_mod.has_postgis = lambda _engine: False  # no database: only the route table is needed

    tmp = Path(tempfile.mkdtemp())
    app = create_app(Settings(database_url="postgresql+psycopg://doc@/doc?host=/nonexistent", storage_root=tmp / "s",
                              data_dir=tmp / "d"))  # fmt: skip
    spec = app.openapi()
    src = (REPO / "processing/src/margatlas/backend/api.py").read_text()
    perms = {}
    decos = list(re.finditer(r'@app\.(get|post|put|delete|patch)\("([^"]+)"', src))
    for k, m in enumerate(decos):
        body = src[m.end() : decos[k + 1].start() if k + 1 < len(decos) else len(src)]
        sig = body[: body.find("):") + 2] if "):" in body else body[:600]
        need = re.search(r'need\("([a-z_]+)"\)', sig)
        if need:
            perm = need.group(1)
        elif "Depends(current_user)" in sig:
            perm = "signed in" + (" + role check in the handler" if "security.allowed(" in body[:1200] else "")
        else:
            perm = "none (public)"
        perms[(m.group(1).upper(), m.group(2))] = perm
    lines = ["# MARGATLAS HTTP API", "", "Generated from the application's OpenAPI schema by `scripts/make_api_doc.py` "
             f"(version {spec['info'].get('version')}). Permissions are from `backend/security.py` (role matrix); "
             "every survey endpoint also checks that the caller may read the survey. Interactive docs are off unless "
             "`MARGATLAS_API_DOCS=1`.", "", "| Method | Path | Permission | Summary |", "|---|---|---|---|"]  # fmt: skip
    for path, ops in sorted(spec["paths"].items()):
        for meth, op in ops.items():
            doc = (op.get("description") or op.get("summary") or "").strip().split("\n")[0]
            lines.append(f"| {meth.upper()} | `{path}` | {perms.get((meth.upper(), path), '?')} | {doc} |")
    from margatlas.backend.security import PERMISSIONS

    lines += ["", "## Roles per permission", "", "| Permission | Roles |", "|---|---|"]
    lines += [f"| {k} | {', '.join(sorted(v))} |" for k, v in PERMISSIONS.items()]
    (REPO / "docs/API.md").write_text("\n".join(lines) + "\n")
    print(f"{sum(len(v) for v in spec['paths'].values())} operations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
