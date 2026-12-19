"""Survey package upload/import: streamed size-limited upload, SHA-256 checksum validation against the client's
declared value, duplicate detection, safe zip extraction (no absolute paths, no '..', no symlinks, member and
uncompressed-size limits) and full M01 package validation (manifest, per-file SHA-256, contracts)."""

from __future__ import annotations

import hashlib
import shutil
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..contracts.capture import SurveyManifest
from ..package.validate import ValidationConfig, validate_package
from .storage import Storage


class UploadError(Exception):
    def __init__(self, status: int, message: str, details: list | None = None):
        super().__init__(message)
        self.status, self.message, self.details = status, message, details or []


@dataclass
class ImportedPackage:
    sha256: str
    storage_key: str
    package_dir: Path
    manifest: SurveyManifest
    validation: dict


def receive(stream, storage: Storage, declared_sha256: str | None, max_bytes: int) -> tuple[Path, str]:
    """Write the upload to a temp file, hashing as it streams; enforce the size limit and the checksum."""
    if declared_sha256 is not None and (
        len(declared_sha256) != 64 or any(c not in "0123456789abcdef" for c in declared_sha256.lower())
    ):
        raise UploadError(400, "X-Content-SHA256 must be 64 hex characters")
    tmp = storage.tmpfile()
    h = hashlib.sha256()
    n = 0
    with open(tmp, "wb") as f:
        while True:
            b = stream.read(1 << 20)
            if not b:
                break
            n += len(b)
            if n > max_bytes:
                f.close()
                tmp.unlink(missing_ok=True)
                raise UploadError(413, f"upload exceeds {max_bytes // (1 << 20)} MB")
            h.update(b)
            f.write(b)
    sha = h.hexdigest()
    if n == 0:
        tmp.unlink(missing_ok=True)
        raise UploadError(400, "empty upload")
    if declared_sha256 is not None and sha != declared_sha256.lower():
        tmp.unlink(missing_ok=True)
        raise UploadError(
            400,
            "checksum mismatch: the uploaded bytes do not match X-Content-SHA256",
            [{"declared": declared_sha256, "received": sha}],
        )
    return tmp, sha


def _safe_members(zf: zipfile.ZipFile, max_members: int, max_unzipped: int) -> list[zipfile.ZipInfo]:
    infos = zf.infolist()
    if len(infos) > max_members:
        raise UploadError(422, f"too many files in the zip ({len(infos)} > {max_members})")
    total = 0
    for i in infos:
        p = PurePosixPath(i.filename)
        if p.is_absolute() or ".." in p.parts or i.filename.startswith(("/", "\\")) or "\\" in i.filename:
            raise UploadError(422, f"unsafe path in zip: {i.filename!r}")
        if stat.S_ISLNK(i.external_attr >> 16):
            raise UploadError(422, f"symbolic link in zip: {i.filename!r}")
        total += i.file_size
        if total > max_unzipped:
            raise UploadError(422, "uncompressed size exceeds the limit (zip bomb?)")
    return infos


def import_zip(zip_path: Path, sha: str, storage: Storage, max_members: int, max_unzipped: int) -> ImportedPackage:
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as e:
        raise UploadError(422, "not a valid zip file") from e
    with zf:
        infos = _safe_members(zf, max_members, max_unzipped)
        bad = zf.testzip()
        if bad is not None:
            raise UploadError(422, f"corrupt zip member {bad!r}")
        dest = storage.package_dir(sha)
        work = dest.with_name(dest.name + ".partial")
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        for i in infos:
            target = (work / i.filename).resolve()
            if work.resolve() not in target.parents and target != work.resolve():
                raise UploadError(422, f"unsafe path in zip: {i.filename!r}")
            if i.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(i) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    # the package may be zipped with or without a top-level folder
    root = work
    if not (work / "manifest.json").is_file():
        subs = [d for d in work.iterdir() if d.is_dir()]
        if len(subs) == 1 and (subs[0] / "manifest.json").is_file():
            root = subs[0]
        else:
            shutil.rmtree(work, ignore_errors=True)
            raise UploadError(422, "manifest.json not found at the top of the package")
    rep = validate_package(root, ValidationConfig(probe_video=False))
    issues = [
        {"code": i.code, "severity": i.severity, "message": i.message, "file": i.file, "row": i.row} for i in rep.issues
    ]
    if not rep.valid:
        shutil.rmtree(work, ignore_errors=True)
        raise UploadError(422, "survey package failed validation", [x for x in issues if x["severity"] == "error"][:50])
    if dest.exists():
        shutil.rmtree(work, ignore_errors=True)
    else:
        if root != work:
            root.rename(dest)
            shutil.rmtree(work, ignore_errors=True)
        else:
            work.rename(dest)
    man = SurveyManifest.model_validate_json((dest / "manifest.json").read_bytes())
    key, _ = storage.put(zip_path, sha)
    return ImportedPackage(sha, key, dest, man, {"valid": True, "issues": issues})
