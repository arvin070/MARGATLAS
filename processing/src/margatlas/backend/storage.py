"""Content-addressed file storage outside the database (packages, evidence). Keys are relative paths derived
from SHA-256 only; user input never becomes a path. The storage root must not be served by a web server."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path


class Storage:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        (self.root / "objects").mkdir(parents=True, exist_ok=True)
        (self.root / "packages").mkdir(parents=True, exist_ok=True)
        (self.root / "tmp").mkdir(parents=True, exist_ok=True)

    def tmpfile(self) -> Path:
        f = tempfile.NamedTemporaryFile(dir=self.root / "tmp", delete=False)
        f.close()
        return Path(f.name)

    def object_key(self, sha: str) -> str:
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValueError("invalid sha256")
        return f"objects/{sha[:2]}/{sha[2:4]}/{sha}"

    def put(self, src: Path, sha: str | None = None) -> tuple[str, str]:
        if sha is None:
            h = hashlib.sha256()
            with open(src, "rb") as f:
                for b in iter(lambda: f.read(1 << 20), b""):
                    h.update(b)
            sha = h.hexdigest()
        key = self.object_key(sha)
        dst = self.root / key
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            os.chmod(dst, 0o440)
        return key, sha

    def path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise ValueError("key outside storage")
        return p

    def package_dir(self, sha: str) -> Path:
        self.object_key(sha)
        return self.root / "packages" / sha
