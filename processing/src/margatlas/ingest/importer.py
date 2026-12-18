"""Import a survey package (directory or .zip) into the local data store.

    <data_dir>/surveys/<survey_id>/      validated package, files read-only (raw data preserved)
    <data_dir>/imports/<survey_id>.json  import record (source, manifest SHA-256, validation summary)

Packages are staged in <data_dir>/.incoming, validated (including SHA-256 of every file) and only then
moved into place. Rejected packages are not stored. Zip archives are checked for path traversal,
symlinks, duplicate names and decompression bombs before extraction.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from ..package.validate import ValidationConfig, ValidationReport, sha256_file, validate_package

MAX_TOTAL_BYTES = 64 * 1024**3
MAX_RATIO = 200  # uncompressed / compressed per member (zip bomb guard; video does not compress)


class ImportError_(RuntimeError):  # noqa: N801 - avoid shadowing builtin ImportError
    pass


@dataclass
class ImportResult:
    status: str  # imported | already_imported | rejected
    survey_id: str | None
    dest: str | None
    reasons: list[str] = field(default_factory=list)
    report: dict | None = None


def default_data_dir() -> Path:
    return Path(os.environ.get("MARGATLAS_DATA_DIR", Path.home() / "margatlas-data")).expanduser()


def _safe_extract(zpath: Path, dest: Path) -> Path:
    with zipfile.ZipFile(zpath) as z:
        names: set[str] = set()
        total = 0
        for info in z.infolist():
            name = info.filename
            pp = PurePosixPath(name)
            if name.startswith("/") or "\\" in name or ".." in pp.parts or (pp.parts and ":" in pp.parts[0]):
                raise ImportError_(f"unsafe path in archive: {name!r}")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ImportError_(f"symlink in archive: {name!r}")
            if name in names:
                raise ImportError_(f"duplicate entry in archive: {name!r}")
            names.add(name)
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise ImportError_("archive exceeds size limit")
            if info.compress_size and info.file_size / info.compress_size > MAX_RATIO and info.file_size > 10**7:
                raise ImportError_(f"suspicious compression ratio for {name!r}")
        z.extractall(dest)
    manifests = sorted(dest.rglob("manifest.json"))
    if len(manifests) != 1:
        raise ImportError_(f"archive must contain exactly one manifest.json (found {len(manifests)})")
    return manifests[0].parent


def _reject_symlinks(root: Path) -> None:
    for p in root.rglob("*"):
        if p.is_symlink():
            raise ImportError_(f"symlink not allowed in package: {p.relative_to(root)}")


def _make_read_only(root: Path) -> None:
    for p in sorted(root.rglob("*"), reverse=True):
        p.chmod(0o444 if p.is_file() else 0o555)
    root.chmod(0o555)


def import_package(
    src: str | Path, data_dir: str | Path | None = None, config: ValidationConfig | None = None
) -> ImportResult:
    src = Path(src)
    data = Path(data_dir) if data_dir else default_data_dir()
    incoming = data / ".incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="stage_", dir=incoming))
    try:
        if src.is_file() and zipfile.is_zipfile(src):
            pkg = _safe_extract(src, stage / "x")
        elif src.is_dir():
            _reject_symlinks(src)
            pkg = Path(shutil.copytree(src, stage / "x", symlinks=True))
        else:
            return ImportResult("rejected", None, None, [f"not a package directory or zip archive: {src}"])
        _reject_symlinks(pkg)
        rep: ValidationReport = validate_package(pkg, config)
        if not rep.valid:
            errs = [
                f"{i.code}: {i.message}" + (f" [{i.file}]" if i.file else "")
                for i in rep.issues
                if i.severity == "error"
            ]
            return ImportResult("rejected", rep.survey_id, None, errs, rep.to_dict())
        sid = rep.survey_id
        dest = data / "surveys" / sid
        msha = sha256_file(pkg / "manifest.json")
        if dest.exists():
            if sha256_file(dest / "manifest.json") == msha:
                return ImportResult(
                    "already_imported", sid, str(dest), ["identical manifest already imported"], rep.to_dict()
                )
            return ImportResult(
                "rejected", sid, str(dest), ["a different package with this survey_id already exists"], rep.to_dict()
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(pkg), dest)
        _make_read_only(dest)
        rec = {
            "survey_id": sid,
            "source": str(src.resolve()),
            "source_sha256": sha256_file(src) if src.is_file() else None,
            "manifest_sha256": msha,
            "imported_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "data_status": rep.data_status,
            "warnings": sorted({i.code for i in rep.issues if i.severity == "warning"}),
            "validator_version": rep.validator_version,
        }
        (data / "imports").mkdir(exist_ok=True)
        (data / "imports" / f"{sid}.json").write_text(json.dumps(rec, indent=2) + "\n")
        return ImportResult("imported", sid, str(dest), [], rep.to_dict())
    except (ImportError_, zipfile.BadZipFile, OSError) as e:
        return ImportResult("rejected", None, None, [f"{type(e).__name__}: {e}"])
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def tree_sha256(root: Path) -> str:
    """Hash of all file paths + contents (used to show raw data is unchanged after processing)."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + b"\0" + sha256_file(p).encode())
    return h.hexdigest()
