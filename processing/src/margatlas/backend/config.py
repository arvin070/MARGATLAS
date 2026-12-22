"""M14 backend settings (environment variables, no secrets in code).

MARGATLAS_DATABASE_URL   postgresql+psycopg://user@host:port/db   (PostgreSQL; PostGIS used when installed)
MARGATLAS_STORAGE_ROOT   directory for packages and evidence files (outside the database; not web-served)
MARGATLAS_DATA_DIR       processing data dir (runs/ ...) used by the pipeline
MARGATLAS_MODEL_ROOT     directory of registered model directories (default <data_dir>/models); the API takes ids only
MARGATLAS_MAX_UPLOAD_MB  upload limit (default 2048)
MARGATLAS_TOKEN_TTL_H    API token lifetime in hours (default 12)
MARGATLAS_JOB_LEASE_S    worker lease before a running job is considered stale (default 600)
MARGATLAS_JOB_MAX_ATTEMPTS  attempts before a job fails permanently (default 3)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    storage_root: Path
    data_dir: Path
    max_upload_mb: int = 2048
    max_unzipped_mb: int = 8192
    max_zip_members: int = 20000
    token_ttl_h: int = 12
    job_lease_s: int = 600
    job_max_attempts: int = 3
    model_root: Path | None = None  # None: <data_dir>/models

    @staticmethod
    def from_env() -> Settings:
        url = os.environ.get("MARGATLAS_DATABASE_URL")
        if not url:
            raise RuntimeError("MARGATLAS_DATABASE_URL is not set")
        root = Path(os.environ.get("MARGATLAS_STORAGE_ROOT", "./storage")).resolve()
        return Settings(
            database_url=url,
            storage_root=root,
            data_dir=Path(os.environ.get("MARGATLAS_DATA_DIR", str(root / "data"))).resolve(),
            max_upload_mb=int(os.environ.get("MARGATLAS_MAX_UPLOAD_MB", "2048")),
            token_ttl_h=int(os.environ.get("MARGATLAS_TOKEN_TTL_H", "12")),
            job_lease_s=int(os.environ.get("MARGATLAS_JOB_LEASE_S", "600")),
            job_max_attempts=int(os.environ.get("MARGATLAS_JOB_MAX_ATTEMPTS", "3")),
            model_root=Path(os.environ["MARGATLAS_MODEL_ROOT"]).resolve()
            if os.environ.get("MARGATLAS_MODEL_ROOT")
            else None,
        )
