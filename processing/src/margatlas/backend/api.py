"""M14 HTTP API (FastAPI). See docs/BACKEND.md for the endpoint list and the permission matrix."""

from __future__ import annotations

import csv
import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, select, text
from sqlalchemy.exc import DBAPIError

from ..contracts.calibration import MountCalibration
from ..contracts.capture import DeviceCalibration
from ..contracts.common import new_id
from ..contracts.derived import ReviewEvent
from ..exports.evidence import EvidenceUnavailable, read_evidence
from ..privacy.redact import redact_jpeg
from . import queries, security
from .config import Settings
from .db import has_postgis, make_engine, sessions
from .jobs import audit, enqueue
from .model_store import ModelNotRegistered, list_models, model_root, resolve_model
from .models import (
    ApiToken,
    AssessmentRow,
    AuditLog,
    ContextFeature,
    DeviceCalibrationRow,
    EvidenceFile,
    HazardRow,
    HistoryDecision,
    MaintenanceIntervention,
    MotionObservation,
    ProcessingJob,
    ProcessingRun,
    QualityMeasure,
    RecommendationRow,
    ReviewDecision,
    RoadAlignment,
    RoadDefect,
    RoadSegmentRow,
    RoadsideAsset,
    Survey,
    User,
    WidthMeasurement,
)
from .packages import UploadError, import_zip, receive
from .settings_holder import set_settings
from .storage import Storage

LOCKOUT_WINDOW_MIN = 15
LOCKOUT_FAILS_PER_USER = 5
LOCKOUT_FAILS_PER_CLIENT = 20

ACTION_STATUS = {
    "confirm": "confirmed",
    "reject": "rejected",
    "correct": "corrected",
    "request_evidence": "needs_more_evidence",
}
LAYERS = {
    "hazards": HazardRow,
    "defects": RoadDefect,
    "assets": RoadsideAsset,
    "width": WidthMeasurement,
    "motion": MotionObservation,
}
TYPE_COL = {
    "hazards": "hazard_type",
    "defects": "defect_class",
    "assets": "asset_class",
    "width": "kind",
    "motion": "candidate_type",
}
TABLE_OF = {
    "hazards": "hazard_records",
    "defects": "road_defects",
    "assets": "roadside_assets",
    "width": "width_measurements",
    "recommendations": "recommendations",
}
# Recommendations carry an approval status instead of a review status. Only engineers / admins decide; nothing is
# approved automatically. The pipeline record keeps "pending_engineer_review"; the decision lives in the column and
# in the append-only review_decisions table.
APPROVAL_STATUS = {
    "confirm": "approved_by_engineer",
    "reject": "rejected_by_engineer",
    "request_evidence": "needs_more_evidence",
}


class TokenIn(BaseModel):
    username: str
    password: str


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=10, max_length=256)
    role: Literal["admin", "engineer", "analyst", "surveyor", "viewer"]


class CalibrationIn(BaseModel):
    kind: Literal["device", "mount"]
    record: dict


_MODEL_ID = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"


class ProcessIn(BaseModel):
    # registered model ids (directories under the model root), never server paths (audit finding F1); unknown
    # fields such as the former damage_model_dir are refused, not silently ignored
    model_config = ConfigDict(extra="forbid")

    damage_model: str | None = Field(default=None, pattern=_MODEL_ID)
    asset_model: str | None = Field(default=None, pattern=_MODEL_ID)
    fail_at_stage: str | None = None
    max_workers: int | None = Field(default=None, ge=1, le=4)  # bounded parallel tasks (default 1)
    task_attempts: int | None = Field(default=None, ge=1, le=3)


class HistoryDecisionIn(BaseModel):
    kind: Literal["match_confirm", "match_reject", "repair_confirmed", "repair_not_confirmed"]
    layer: Literal["defects", "assets", "hazards"]
    reference_survey_id: str
    reference_record_id: str
    survey_id: str
    record_id: str | None = None
    comment: str | None = Field(default=None, max_length=4000)


class InterventionIn(BaseModel):
    survey_id: str
    chainage_start_m: float = Field(ge=0)
    chainage_end_m: float = Field(ge=0)
    intervention: str = Field(min_length=3, max_length=48, pattern=r"^[a-z0-9_]+$")
    performed_on: date
    recommendation_id: str | None = None
    record_ids: list[str] = Field(default_factory=list, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)


class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    survey_id: str | None = None


class ContextImportIn(BaseModel):
    kind: Literal["school", "bus_stop", "hospital", "market", "junction", "crossing"]
    source: str = Field(min_length=3, max_length=200, description="where the locations come from")
    licence: str = Field(min_length=2, max_length=100, description="licence of the source data")
    data_status: Literal["recorded", "synthetic"]
    features: dict = Field(description="GeoJSON FeatureCollection of Points (WGS84 lon, lat)")


class ReviewIn(BaseModel):
    target_layer: Literal["hazards", "defects", "assets", "width", "recommendations"]
    target_id: str
    action: Literal["confirm", "reject", "correct", "request_evidence", "comment"]
    expected_status: str = Field(description="current review status the reviewer saw (optimistic concurrency)")
    comment: str | None = Field(default=None, max_length=4000)
    corrections: dict | None = None


def create_app(settings: Settings) -> FastAPI:
    set_settings(settings)
    engine = make_engine(settings.database_url)
    Session = sessions(engine)
    storage = Storage(settings.storage_root)
    docs = os.environ.get("MARGATLAS_API_DOCS") == "1"  # interactive docs off unless asked for (M18 hardening)
    app = FastAPI(
        title="MARGATLAS backend",
        version="0.1.0",
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if request.url.path.startswith("/app"):
            resp.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                "worker-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            )
        else:
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    app.state.engine, app.state.sessions, app.state.storage = engine, Session, storage
    postgis = has_postgis(engine)
    allow_test_hooks = os.environ.get("MARGATLAS_ALLOW_TEST_HOOKS") == "1"

    def db():
        with Session() as s:
            yield s

    def current_user(request: Request, s=Depends(db)) -> User:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise HTTPException(401, "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        t = s.scalar(select(ApiToken).where(ApiToken.token_sha256 == security.token_sha(auth[7:].strip())))
        if t is None or t.revoked or t.expires_at < datetime.now(UTC):
            raise HTTPException(401, "invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
        u = s.get(User, t.user_id)
        if u is None or not u.active:
            raise HTTPException(401, "inactive user")
        return u

    def need(perm):
        def dep(u: User = Depends(current_user)) -> User:
            if not security.allowed(u.role, perm):
                raise HTTPException(403, f"role '{u.role}' may not {perm.replace('_', ' ')}")
            return u

        return dep

    def client(request: Request) -> str | None:
        return request.client.host if request.client else None

    def survey_status(s, ids) -> dict[str, str]:
        if not ids:
            return {}
        return dict(s.execute(select(Survey.survey_id, Survey.data_status).where(Survey.survey_id.in_(ids))).all())

    def survey_visible(s, u: User, survey_id: str) -> Survey:
        sv = s.get(Survey, survey_id)
        if sv is None or (not security.allowed(u.role, "read_all_surveys") and sv.uploaded_by != u.id):
            raise HTTPException(404, "survey not found")
        return sv

    @app.exception_handler(UploadError)
    def _upload_err(_, e: UploadError):
        return JSONResponse({"detail": e.message, "issues": e.details}, status_code=e.status)

    @app.get("/health")
    def health(s=Depends(db)):
        s.execute(text("SELECT 1"))
        return {"status": "ok", "postgis": postgis}

    # ---------------------------------------------------------------- auth / users
    @app.post("/auth/token")
    def login(body: TokenIn, request: Request, s=Depends(db)):
        since = datetime.now(UTC) - timedelta(minutes=LOCKOUT_WINDOW_MIN)
        fails_user = s.scalar(
            select(func.count()).where(
                AuditLog.action == "auth.failed", AuditLog.object_id == body.username[:64], AuditLog.at >= since
            )
        )
        fails_client = s.scalar(
            select(func.count()).where(
                AuditLog.action == "auth.failed", AuditLog.client == client(request), AuditLog.at >= since
            )
        )
        if fails_user >= LOCKOUT_FAILS_PER_USER or fails_client >= LOCKOUT_FAILS_PER_CLIENT:
            audit(
                s,
                None,
                "auth.locked",
                "user",
                body.username[:64],
                {"failures_user": fails_user, "failures_client": fails_client},
                client(request),
            )
            s.commit()
            raise HTTPException(
                429,
                f"too many failed sign-ins; try again after {LOCKOUT_WINDOW_MIN} minutes or ask an administrator",
                headers={"Retry-After": str(LOCKOUT_WINDOW_MIN * 60)},
            )
        u = s.scalar(select(User).where(User.username == body.username))
        if u is None or not u.active or not security.verify_password(body.password, u.password_hash):
            audit(s, None, "auth.failed", "user", body.username[:64], {}, client(request))
            s.commit()
            raise HTTPException(401, "invalid credentials")
        tok, sha = security.new_token()
        s.add(
            ApiToken(
                user_id=u.id,
                token_sha256=sha,
                created_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=settings.token_ttl_h),
                revoked=False,
            )
        )
        audit(s, u.id, "auth.login", "user", str(u.id), {}, client(request))
        s.commit()
        return {
            "access_token": tok,
            "token_type": "bearer",
            "expires_in_s": settings.token_ttl_h * 3600,
            "role": u.role,
        }

    @app.post("/auth/logout")
    def logout(request: Request, u: User = Depends(current_user), s=Depends(db)):
        t = s.scalar(
            select(ApiToken).where(
                ApiToken.token_sha256 == security.token_sha(request.headers["authorization"][7:].strip())
            )
        )
        t.revoked = True
        audit(s, u.id, "auth.logout", "user", str(u.id))
        s.commit()
        return {"revoked": True}

    @app.get("/me")
    def me(u: User = Depends(current_user)):
        return {"id": u.id, "username": u.username, "role": u.role}

    @app.post("/users", status_code=201)
    def create_user(body: UserIn, u: User = Depends(need("manage_users")), s=Depends(db)):
        if s.scalar(select(User).where(User.username == body.username)):
            raise HTTPException(409, "username exists")
        nu = User(
            username=body.username,
            password_hash=security.hash_password(body.password),
            role=body.role,
            active=True,
            created_at=datetime.now(UTC),
        )
        s.add(nu)
        s.flush()
        audit(s, u.id, "user.create", "user", str(nu.id), {"username": body.username, "role": body.role})
        s.commit()
        return {"id": nu.id, "username": nu.username, "role": nu.role}

    # ---------------------------------------------------------------- surveys
    @app.post("/surveys", status_code=201)
    def upload(
        request: Request,
        file: UploadFile,
        x_content_sha256: str = Header(..., alias="X-Content-SHA256"),
        u: User = Depends(need("upload")),
        s=Depends(db),
    ):
        tmp, sha = receive(file.file, storage, x_content_sha256, settings.max_upload_mb << 20)
        try:
            ex = s.scalar(select(Survey).where(Survey.package_sha256 == sha))
            if ex is not None:
                audit(s, u.id, "survey.upload_duplicate", "survey", ex.survey_id, {"sha256": sha}, client(request))
                s.commit()
                return JSONResponse({"detail": "package already uploaded", "survey_id": ex.survey_id}, status_code=409)
            try:
                pk = import_zip(tmp, sha, storage, settings.max_zip_members, settings.max_unzipped_mb << 20)
            except UploadError as e:
                audit(
                    s,
                    u.id,
                    "survey.upload_rejected",
                    "upload",
                    sha,
                    {"reason": e.message, "issues": e.details[:10]},
                    client(request),
                )
                s.commit()
                raise
            if s.get(Survey, pk.manifest.survey_id) is not None:
                raise UploadError(409, "a different package with the same survey_id is already stored")
            bbox = _bbox(pk.package_dir)
            sv = Survey(
                survey_id=pk.manifest.survey_id,
                package_sha256=sha,
                storage_key=pk.storage_key,
                status="validated",
                data_status=pk.manifest.data_status,
                manifest=json.loads(pk.manifest.model_dump_json()),
                validation=pk.validation,
                uploaded_by=u.id,
                uploaded_at=datetime.now(UTC),
                **bbox,
            )
            s.add(sv)
            audit(
                s,
                u.id,
                "survey.upload",
                "survey",
                sv.survey_id,
                {"sha256": sha, "data_status": sv.data_status},
                client(request),
            )
            s.commit()
            return {
                "survey_id": sv.survey_id,
                "sha256": sha,
                "status": sv.status,
                "data_status": sv.data_status,
                "warnings": [i for i in pk.validation["issues"] if i["severity"] == "warning"][:20],
            }
        finally:
            tmp.unlink(missing_ok=True)

    @app.get("/surveys")
    def list_surveys(u: User = Depends(need("read")), s=Depends(db)):
        q = select(Survey).order_by(Survey.uploaded_at.desc())
        if not security.allowed(u.role, "read_all_surveys"):
            q = q.where(Survey.uploaded_by == u.id)
        return [
            {
                "survey_id": v.survey_id,
                "status": v.status,
                "data_status": v.data_status,
                "uploaded_at": v.uploaded_at.isoformat(),
            }
            for v in s.scalars(q)
        ]

    @app.get("/surveys/{survey_id}")
    def get_survey(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        v = survey_visible(s, u, survey_id)
        jobs = s.scalars(
            select(ProcessingJob).where(ProcessingJob.survey_id == survey_id).order_by(ProcessingJob.created_at)
        ).all()
        return {
            "survey_id": v.survey_id,
            "status": v.status,
            "data_status": v.data_status,
            "sha256": v.package_sha256,
            "manifest": v.manifest,
            "validation": v.validation,
            "jobs": [j.id for j in jobs],
        }

    @app.post("/surveys/{survey_id}/calibrations", status_code=201)
    def add_calibration(survey_id: str, body: CalibrationIn, u: User = Depends(need("process")), s=Depends(db)):
        survey_visible(s, u, survey_id)
        try:
            rec = (DeviceCalibration if body.kind == "device" else MountCalibration).model_validate(body.record)
        except Exception as e:
            raise HTTPException(422, f"invalid {body.kind} calibration: {str(e)[:500]}") from e
        js = json.loads(rec.model_dump_json())
        import hashlib

        from .models import SurveyCalibration

        sha = hashlib.sha256(json.dumps(js, sort_keys=True).encode()).hexdigest()
        cur = s.get(DeviceCalibrationRow, rec.calibration_id)
        if cur is not None and cur.record_sha256 != sha:
            raise HTTPException(409, f"calibration {rec.calibration_id} is already registered with different content")
        if cur is None:
            s.add(DeviceCalibrationRow(calibration_id=rec.calibration_id, kind=body.kind, survey_id=survey_id, record=js,
                                       record_sha256=sha, created_at=datetime.now(UTC)))  # fmt: skip
            s.flush()
        old = [link for link in s.scalars(select(SurveyCalibration).where(SurveyCalibration.survey_id == survey_id,
               SurveyCalibration.kind == body.kind)) if link.calibration_id != rec.calibration_id]  # fmt: skip
        for link in old:  # one device and one mount calibration per survey: the newer registration replaces it
            s.delete(link)
        if s.get(SurveyCalibration, (survey_id, rec.calibration_id)) is None:
            s.add(SurveyCalibration(survey_id=survey_id, calibration_id=rec.calibration_id, kind=body.kind,
                                    registered_by=u.id, created_at=datetime.now(UTC)))  # fmt: skip
        audit(
            s,
            u.id,
            "calibration.register",
            "survey",
            survey_id,
            {"kind": body.kind, "calibration_id": rec.calibration_id},
        )
        s.commit()
        return {"calibration_id": rec.calibration_id, "kind": body.kind}

    @app.post("/surveys/{survey_id}/process", status_code=202)
    def process(
        survey_id: str,
        body: ProcessIn,
        idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
        u: User = Depends(need("process")),
        s=Depends(db),
    ):
        sv = survey_visible(s, u, survey_id)
        params = {k: v for k, v in body.model_dump().items() if v is not None}
        if "fail_at_stage" in params and not allow_test_hooks:
            raise HTTPException(400, "fail_at_stage is a test hook and is disabled")
        for key in ("damage_model", "asset_model"):
            if key in params:
                try:
                    resolve_model(model_root(settings), params[key])
                except ModelNotRegistered as e:
                    raise HTTPException(404, str(e)) from e
        try:
            j, created = enqueue(s, sv, params, u.id, idempotency_key, settings.job_max_attempts)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        s.commit()
        return JSONResponse(
            {"job_id": j.id, "status": j.status, "created": created}, status_code=202 if created else 200
        )

    @app.get("/jobs/{job_id}")
    def job(job_id: str, u: User = Depends(need("read")), s=Depends(db)):
        j = s.get(ProcessingJob, job_id)
        if j is None:
            raise HTTPException(404, "job not found")
        survey_visible(s, u, j.survey_id)
        return {
            "job_id": j.id,
            "survey_id": j.survey_id,
            "status": j.status,
            "attempts": j.attempts,
            "max_attempts": j.max_attempts,
            "error": j.error,
            "stages": [{k: v for k, v in st.items() if k != "trace"} for st in (j.stages or [])],
            "created_at": j.created_at.isoformat(),
            "finished_at": j.finished_at.isoformat() if j.finished_at else None,
        }

    @app.post("/jobs/{job_id}/retry")
    def retry(job_id: str, u: User = Depends(need("retry_jobs")), s=Depends(db)):
        j = s.get(ProcessingJob, job_id)
        if j is None:
            raise HTTPException(404, "job not found")
        if j.status != "failed":
            raise HTTPException(409, f"only failed jobs can be retried (status {j.status})")
        j.status, j.attempts, j.error, j.finished_at, j.cancel_requested = "queued", 0, None, None, False
        audit(s, u.id, "job.retry", "processing_job", j.id)
        s.commit()
        return {"job_id": j.id, "status": j.status}

    # ---------------------------------------------------------------- M22 orchestration: plan, status, cancel
    @app.get("/models")
    def registered_models(u: User = Depends(need("process"))):
        """Models registered under the model root, by id, with what each model card says. No server paths."""
        return {"models": list_models(model_root(settings))}

    @app.get("/surveys/{survey_id}/plan")
    def survey_plan(
        survey_id: str,
        request: Request,
        damage_model: str | None = Query(default=None, pattern=_MODEL_ID),
        asset_model: str | None = Query(default=None, pattern=_MODEL_ID),
        u: User = Depends(need("process")),
        s=Depends(db),
    ):
        """Dry run of the Master Survey Orchestrator: inspection of the stored package and the deterministic plan
        (which tasks can run, which are skipped or blocked and why) with the registered calibrations. Nothing runs.
        Models are named by registered id; the planner hashes weights, so this needs the process permission."""
        import tempfile

        from ..agents import AgentContext, default_registry
        from ..agents.planner import plan_survey
        from .jobs import _calibration_files, job_config

        legacy = [k for k in ("damage_model_dir", "asset_model_dir") if k in request.query_params]
        if legacy:
            raise HTTPException(400, f"{', '.join(legacy)} (a server path) is no longer accepted; use damage_model / "
                                     "asset_model with a registered model id (GET /models)")  # fmt: skip
        sv = survey_visible(s, u, survey_id)
        with tempfile.TemporaryDirectory() as tmp:
            dev, mount = _calibration_files(s, survey_id, Path(tmp))
            try:
                cfg = job_config({"damage_model": damage_model, "asset_model": asset_model}, dev, mount,
                                 model_root(settings))  # fmt: skip
            except ModelNotRegistered as e:
                raise HTTPException(404, str(e)) from e
            ctx = AgentContext(package=storage.package_dir(sv.package_sha256), runs_dir=settings.data_dir / "runs",
                               device_cal=cfg.device_cal, mount_cal=cfg.mount_cal,
                               damage_model_dir=cfg.damage_model_dir, asset_model_dir=cfg.asset_model_dir)  # fmt: skip
            plan = plan_survey(ctx, default_registry())
        return plan.model_dump(mode="json")

    @app.get("/surveys/{survey_id}/verification")
    def survey_verification(
        survey_id: str, hazard_id: str | None = None, u: User = Depends(need("read")), s=Depends(db)
    ):
        """M24 evidence verification records (model-side verdicts) with the live engineer status from the review
        log beside them; the two are never merged."""
        from ..agents.shared import SharedStore
        from ..contracts.messaging import Namespace

        survey_visible(s, u, survey_id)
        ctx = SharedStore(s.get_bind()).context(survey_id, "system")
        recs = [r for r in ctx.list(Namespace.verification) if r.record_type == "hazard_verification"]
        if hazard_id:
            recs = [r for r in recs if r.record_id == hazard_id]
            if not recs:
                raise HTTPException(404, "no verification record for this hazard")
        ids = [r.record_id for r in recs]
        latest: dict[str, ReviewDecision] = {}
        if ids:
            for d in s.scalars(select(ReviewDecision).where(ReviewDecision.target_id.in_(ids))
                               .order_by(ReviewDecision.created_at)):  # fmt: skip
                latest[d.target_id] = d
        out = []
        for r in recs:
            d = latest.get(r.record_id)
            out.append(r.content | {
                "engineer_status_live": d.new_status if d else "unreviewed",
                "engineer_review_live": {"review_id": d.id, "action": d.action, "at": d.created_at.isoformat()}
                if d else None,
                "shared_record_key": r.key,
            })  # fmt: skip
        return {"survey_id": survey_id, "records": out}

    # ---------------------------------------------------------------- M26 Agent Control Centre
    @app.get("/agents/health")
    def agents_health(u: User = Depends(need("agent_health")), s=Depends(db)):
        """Health checks with measured values (database, disk, memory, GPU, programs, detector runtime, local LLM,
        worker leases, agent tools)."""
        from ..obs.health import health

        return health(s, settings.data_dir)

    def _task_records(s, u: User, survey_id: str | None = None) -> list[tuple[ProcessingJob, dict]]:
        q = select(ProcessingJob).order_by(ProcessingJob.created_at)
        if survey_id:
            q = q.where(ProcessingJob.survey_id == survey_id)
        vis = set(queries.visible_ids(s, u))
        return [(j, t) for j in s.scalars(q) if j.survey_id in vis for t in (j.execution or {}).get("tasks", [])]

    @app.get("/agents")
    def agents(u: User = Depends(need("read")), s=Depends(db)):
        """Every registered agent with three separate tiers: registered (the class exists), operational (its tools
        are installed here AND it has completed a task in a stored job the caller may see) and field validated
        (validation evidence from field data; none so far)."""
        from ..agents import default_registry

        reg = default_registry()
        stats: dict[str, dict] = {}
        for _j, t in _task_records(s, u):
            st = stats.setdefault(t["agent_id"], {"completed": 0, "review_required": 0, "failed": 0, "blocked": 0,
                                                  "skipped": 0, "cancelled": 0, "last_success_utc": None})  # fmt: skip
            k = t["state"].lower()
            st[k] = st.get(k, 0) + 1
            if t["state"] in ("COMPLETED", "REVIEW_REQUIRED"):
                st["last_success_utc"] = t.get("finished_utc")
        out = []
        for a in reg.availability():
            st = stats.get(a.agent_id, {})
            ok_runs = st.get("completed", 0) + st.get("review_required", 0)
            out.append(a.model_dump(mode="json") | {
                "registered": True,
                "operational": a.environment != "tools_unavailable" and ok_runs > 0,
                "operational_basis": f"{ok_runs} successful task(s) in stored jobs" if ok_runs
                else "no successful task in any stored job (registered only)",
                "field_validated": a.validation_evidence == "field",
                "task_counts": st,
                "spec": reg.get(a.agent_id).spec.model_dump(mode="json", include={"role", "requires", "after",
                                                                                   "allowed_tools", "resources", "never"}),
            })  # fmt: skip
        return {"agents": out, "counts": {"registered": len(out), "operational": sum(o["operational"] for o in out),
                                          "field_validated": sum(o["field_validated"] for o in out)}}  # fmt: skip

    @app.get("/surveys/{survey_id}/agents")
    def survey_agents(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        """The latest processing job of a survey as the Control Centre shows it: dependency graph, active /
        completed / blocked / skipped tasks with reasons, timeline, measured resources, results and review requests."""
        from sqlalchemy import select as sel

        from ..agents.shared import MESSAGES

        survey_visible(s, u, survey_id)
        j = s.scalars(select(ProcessingJob).where(ProcessingJob.survey_id == survey_id)
                      .order_by(ProcessingJob.created_at.desc()).limit(1)).first()  # fmt: skip
        if j is None:
            return {"survey_id": survey_id, "job": None}
        ex = j.execution or {}
        tasks = ex.get("tasks", [])
        plan = ex.get("plan") or {}
        with s.get_bind().connect() as c:
            msgs = c.execute(sel(MESSAGES.c.envelope).where(MESSAGES.c.survey_id == survey_id,
                                                            MESSAGES.c.kind == "review_request")).scalars().all()  # fmt: skip
        reviews = [{"task": t["task"], "reason": r} for t in tasks for r in (t.get("review_reasons") or [])]
        reviews += [{"task": "collaboration", "record_key": m["payload"]["record_key"], "reason": "; ".join(m["payload"]["reasons"]),
                     "source": m["source"]} for m in msgs]  # fmt: skip
        return {
            "survey_id": survey_id,
            "job": {
                "job_id": j.id,
                "status": j.status,
                "attempts": j.attempts,
                "max_attempts": j.max_attempts,
                "error": j.error,
                "created_at": j.created_at.isoformat(),
                "cancel_requested": j.cancel_requested,
            },
            "graph": [
                {
                    "task": t["task"],
                    "agent_id": t["agent_id"],
                    "depends_on": t["depends_on"],
                    "uses_if_available": t["uses_if_available"],
                    "predicted_state": t["predicted_state"],
                    "device": t["device"],
                    "resources": t["resources"],
                }
                for t in plan.get("tasks", [])
            ],
            "running": ex.get("running", []),
            "tasks": tasks,
            "result": ex.get("result"),
            "review_requests": reviews,
            "collaboration": {k: v for k, v in (ex.get("collaboration") or {}).items() if k != "missing_information"},
        }

    @app.get("/surveys/{survey_id}/safety")
    def survey_safety(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        """M25 infrastructure hazard indicators for two-wheeler riders and pedestrians: explainable screening priorities
        and inspection recommendation categories (all pending engineer review), history (new / persistent /
        potentially resolved) and the categories that are not assessed. Not an official safety or pavement index."""
        from ..safety.service import safety_report

        survey_visible(s, u, survey_id)
        return safety_report(s, u, survey_id, settings_safety_config)

    @app.get("/jobs/{job_id}/execution")
    def job_execution(job_id: str, u: User = Depends(need("read")), s=Depends(db)):
        """Plan, live task progress and the consolidated survey result of a processing job."""
        j = s.get(ProcessingJob, job_id)
        if j is None:
            raise HTTPException(404, "job not found")
        survey_visible(s, u, j.survey_id)
        ex = j.execution or {}
        return {"job_id": j.id, "status": j.status, "cancel_requested": j.cancel_requested,
                "plan": ex.get("plan"), "tasks": ex.get("tasks", []), "result": ex.get("result")}  # fmt: skip

    @app.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, u: User = Depends(need("process")), s=Depends(db)):
        """Cooperative cancellation: a queued job is cancelled at once; a running job stops dispatching new tasks
        (running tasks finish) and ends 'cancelled'; finished tasks stay checkpointed for a later run."""
        j = s.get(ProcessingJob, job_id)
        if j is None:
            raise HTTPException(404, "job not found")
        survey_visible(s, u, j.survey_id)
        if j.status == "queued":
            j.status, j.finished_at, j.error = "cancelled", datetime.now(UTC), "cancelled on request"
        elif j.status == "running":
            j.cancel_requested = True
        else:
            raise HTTPException(409, f"job is {j.status}: nothing to cancel")
        audit(s, u.id, "job.cancel", "processing_job", j.id, {"status_before": j.status})
        s.commit()
        return {"job_id": j.id, "status": j.status, "cancel_requested": j.cancel_requested}

    # ---------------------------------------------------------------- spatial layers
    def spatial_query(model, survey_id, bbox, lon, lat, radius_m):
        conds = []
        if survey_id:
            conds.append(model.survey_id == survey_id)
        if bbox:
            try:
                x0, y0, x1, y1 = (float(v) for v in bbox.split(","))
            except ValueError as e:
                raise HTTPException(422, "bbox must be minlon,minlat,maxlon,maxlat") from e
            if not (-180 <= x0 <= x1 <= 180 and -90 <= y0 <= y1 <= 90):
                raise HTTPException(422, "bbox out of range or inverted")
            if postgis:
                conds.append(
                    text(f"{model.__tablename__}.geom && ST_MakeEnvelope(:x0, :y0, :x1, :y1, 4326)").bindparams(
                        x0=x0, y0=y0, x1=x1, y1=y1
                    )
                )
            else:
                conds += [model.lon >= x0, model.lon <= x1, model.lat >= y0, model.lat <= y1]
        if lon is not None or lat is not None or radius_m is not None:
            if (
                None in (lon, lat, radius_m)
                or not (0 < radius_m <= 50000)
                or not (-180 <= lon <= 180 and -90 <= lat <= 90)
            ):
                raise HTTPException(422, "lon, lat and radius_m (0-50000 m) are required together")
            if postgis:
                conds.append(
                    text(
                        f"ST_DWithin({model.__tablename__}.geom::geography, ST_SetSRID(ST_MakePoint(:lo, :la), 4326)::geography, :r)"
                    ).bindparams(lo=lon, la=lat, r=radius_m)
                )
            else:
                import math

                dlat = radius_m / 111320.0
                dlon = radius_m / (111320.0 * max(math.cos(math.radians(lat)), 1e-6))
                conds += [model.lon.between(lon - dlon, lon + dlon), model.lat.between(lat - dlat, lat + dlat)]
                hav = (
                    2
                    * 6371008.8
                    * func.asin(
                        func.sqrt(
                            func.power(func.sin(func.radians(model.lat - lat) / 2), 2)
                            + func.cos(func.radians(lat))
                            * func.cos(func.radians(model.lat))
                            * func.power(func.sin(func.radians(model.lon - lon) / 2), 2)
                        )
                    )
                )
                conds.append(hav <= radius_m)
        return conds

    def feature(layer, r, data_status=None):
        props = {
            "id": r.id,
            "survey_id": r.survey_id,
            "run_id": r.run_id,
            "position_sigma_m": r.position_sigma_m,
            # provenance: the survey package's data status (recorded / synthetic ...) and the record's own status
            "survey_data_status": data_status,
            "record_data_status": ((r.record or {}).get("provenance") or {}).get("data_status"),
        }
        for k in (
            "hazard_type",
            "defect_class",
            "asset_class",
            "kind",
            "candidate_type",
            "detection_confidence",
            "evidence_status",
            "review_priority_level",
            "review_status",
            "chainage_m",
            "width_m",
            "width_sigma_m",
            "status",
            "speed_mps",
        ):
            if hasattr(r, k):
                props[k] = getattr(r, k)
        geom = {"type": "Point", "coordinates": [r.lon, r.lat]} if r.lon is not None else None
        return {"type": "Feature", "geometry": geom, "properties": props}

    @app.get("/layers/{layer}")
    def layer(
        layer: Literal["hazards", "defects", "assets", "width", "motion"],
        survey_id: str | None = None,
        bbox: str | None = None,
        lon: float | None = None,
        lat: float | None = None,
        radius_m: float | None = None,
        type: str | None = None,
        min_confidence: float | None = Query(None, ge=0, le=1),
        review_status: str | None = None,
        limit: int = Query(500, ge=1, le=5000),
        offset: int = Query(0, ge=0),
        u: User = Depends(need("read")),
        s=Depends(db),
    ):
        m = LAYERS[layer]
        conds = spatial_query(m, survey_id, bbox, lon, lat, radius_m)
        if type:
            conds.append(getattr(m, TYPE_COL[layer]) == type)
        if min_confidence is not None and layer == "hazards":
            conds.append(m.detection_confidence >= min_confidence)
        if review_status and hasattr(m, "review_status"):
            conds.append(m.review_status == review_status)
        if not security.allowed(u.role, "read_all_surveys"):
            conds.append(m.survey_id.in_(select(Survey.survey_id).where(Survey.uploaded_by == u.id)))
        rows = s.scalars(
            select(m).where(and_(*conds) if conds else True).order_by(m.id).limit(limit).offset(offset)
        ).all()
        ds = survey_status(s, {r.survey_id for r in rows})
        return {
            "type": "FeatureCollection",
            "features": [feature(layer, r, ds.get(r.survey_id)) for r in rows],
            "spatial_backend": "postgis" if postgis else "lonlat_index",
        }

    @app.get("/layers/{layer}/{record_id}")
    def record(
        layer: Literal["hazards", "defects", "assets", "width", "motion"],
        record_id: str,
        u: User = Depends(need("read")),
        s=Depends(db),
    ):
        r = s.get(LAYERS[layer], record_id)
        if r is None:
            raise HTTPException(404, "not found")
        survey_visible(s, u, r.survey_id)
        tbl = LAYERS[layer].__tablename__
        q = s.scalars(
            select(QualityMeasure).where(QualityMeasure.record_table == tbl, QualityMeasure.record_id == record_id)
        ).all()
        ev = s.scalars(select(EvidenceFile).where(EvidenceFile.record_id == record_id)).all()
        rv = s.scalars(
            select(ReviewDecision)
            .where(ReviewDecision.target_table == tbl, ReviewDecision.target_id == record_id)
            .order_by(ReviewDecision.created_at)
        ).all()
        return {
            "feature": feature(layer, r, survey_status(s, {r.survey_id}).get(r.survey_id)),
            "record": r.record,
            "quality": {x.quantity: {"value": x.value, "unit": x.unit, "method": x.method} for x in q},
            "evidence": [
                {"id": e.id, "kind": e.kind, "frame_index": e.frame_index, "package_path": e.package_path} for e in ev
            ],
            "reviews": [
                {
                    "id": d.id,
                    "action": d.action,
                    "new_status": d.new_status,
                    "reviewer_role": d.reviewer_role,
                    "at": d.created_at.isoformat(),
                    "comment": d.comment,
                }
                for d in rv
            ],
        }

    @app.get("/segments")
    def segments(survey_id: str | None = None, bbox: str | None = None, u: User = Depends(need("read")), s=Depends(db)):
        conds = []
        if survey_id:
            conds.append(RoadSegmentRow.survey_id == survey_id)
        if bbox:
            x0, y0, x1, y1 = (float(v) for v in bbox.split(","))
            conds += [
                RoadSegmentRow.max_lon >= x0,
                RoadSegmentRow.min_lon <= x1,
                RoadSegmentRow.max_lat >= y0,
                RoadSegmentRow.min_lat <= y1,
            ]
        rows = s.scalars(
            select(RoadSegmentRow).where(and_(*conds) if conds else True).order_by(RoadSegmentRow.chainage_start_m)
        ).all()
        return {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": r.geojson,
                    "properties": {
                        "id": r.id,
                        "survey_id": r.survey_id,
                        "chainage_start_m": r.chainage_start_m,
                        "chainage_end_m": r.chainage_end_m,
                    },
                }
                for r in rows
            ],
        }

    @app.get("/assessments")
    def assessments(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        survey_visible(s, u, survey_id)
        return [r.record for r in s.scalars(select(AssessmentRow).where(AssessmentRow.survey_id == survey_id))]

    @app.get("/recommendations")
    def recommendations(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        survey_visible(s, u, survey_id)
        rows = s.scalars(
            select(RecommendationRow).where(RecommendationRow.survey_id == survey_id).order_by(RecommendationRow.id)
        )
        # the stored pipeline record is unchanged; approval_status reflects engineer decisions (database column)
        return [r.record | {"approval_status": r.approval_status} for r in rows]

    # ---------------------------------------------------------------- evidence
    @app.get("/evidence/{evidence_id}")
    def evidence(
        evidence_id: str,
        request: Request,
        unredacted: bool = Query(False, description="original frame (admin only; audited)"),
        u: User = Depends(need("evidence")),
        s=Depends(db),
    ):
        e = s.get(EvidenceFile, evidence_id)
        if e is None:
            raise HTTPException(404, "evidence not found")
        sv = survey_visible(s, u, e.survey_id)
        if unredacted and not security.allowed(u.role, "evidence_unredacted"):
            audit(s, u.id, "evidence.unredacted_denied", "evidence", evidence_id, {"role": u.role}, client(request))
            s.commit()
            raise HTTPException(403, f"role '{u.role}' may not view unredacted imagery")
        pkg = storage.package_dir(sv.package_sha256)
        audit(
            s,
            u.id,
            "evidence.access_unredacted" if unredacted else "evidence.access",
            "evidence",
            evidence_id,
            {"kind": e.kind, "survey_id": e.survey_id},
            client(request),
        )
        s.commit()
        if e.kind == "record":
            for m in (HazardRow, RoadDefect, RoadsideAsset, MotionObservation, WidthMeasurement):
                r = s.get(m, e.record_id) if e.record_id else None
                if r is not None:
                    return r.record
            raise HTTPException(404, "referenced record not stored")
        try:
            blob = read_evidence(pkg, e.kind, e.package_path, e.frame_index, e.t_start_ns, e.t_end_ns)
        except EvidenceUnavailable as x:
            raise HTTPException(x.status, x.message) from x
        headers = {"Cache-Control": "no-store"}
        data = blob.data
        if blob.media_type.startswith("image/"):
            if unredacted:
                headers["X-Privacy"] = "unredacted imagery - restricted, access audited"
                headers["X-Redaction"] = "none"
            else:
                bbox = (e.reference or {}).get("bbox_px")
                data, rep = redact_jpeg(data, tuple(bbox) if bbox else None)
                headers["X-Redaction"] = rep.header()
        return Response(data, media_type=blob.media_type, headers=headers)

    # ---------------------------------------------------------------- human verification
    @app.post("/reviews", status_code=201)
    def review(body: ReviewIn, request: Request, u: User = Depends(current_user), s=Depends(db)):
        perm = "review_decide" if body.action in ("confirm", "reject", "correct") else "review_comment"
        if not security.allowed(u.role, perm):
            raise HTTPException(403, f"role '{u.role}' may not {body.action}")
        is_rec = body.target_layer == "recommendations"
        m = RecommendationRow if is_rec else LAYERS[body.target_layer]
        field = "approval_status" if is_rec else "review_status"
        r = s.get(m, body.target_id, with_for_update=True)
        if r is None:
            raise HTTPException(404, "target not found")
        survey_visible(s, u, r.survey_id)
        current = getattr(r, field)
        if current != body.expected_status:
            raise HTTPException(409, f"status changed meanwhile: now '{current}', you saw '{body.expected_status}'")
        if body.action == "correct" and is_rec:
            raise HTTPException(422, "recommendations are approved, rejected or returned for evidence, not corrected")
        if body.action == "correct" and not body.corrections:
            raise HTTPException(422, "correct requires corrections")
        new = (APPROVAL_STATUS if is_rec else ACTION_STATUS).get(body.action, current)
        d = ReviewDecision(
            id=new_id("rev"),
            target_table=TABLE_OF[body.target_layer],
            target_id=body.target_id,
            reviewer_id=u.id,
            reviewer_role=u.role,
            action=body.action,
            previous_status=current,
            new_status=new,
            comment=body.comment,
            corrections=body.corrections,
            created_at=datetime.now(UTC),
        )
        s.add(d)
        setattr(r, field, new)
        audit(
            s,
            u.id,
            f"review.{body.action}",
            TABLE_OF[body.target_layer],
            body.target_id,
            {"previous": d.previous_status, "new": new},
            client(request),
        )
        s.commit()
        return {"review_id": d.id, "previous_status": d.previous_status, "new_status": new}

    @app.get("/reviews/export", response_class=PlainTextResponse)
    def export_reviews(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        """ReviewEvent JSONL (contract) for the hazards of a survey - input to M13 (assess --reviews)."""
        survey_visible(s, u, survey_id)
        ids = select(HazardRow.id).where(HazardRow.survey_id == survey_id)
        lines = []
        for d in s.scalars(
            select(ReviewDecision)
            .where(ReviewDecision.target_table == "hazard_records", ReviewDecision.target_id.in_(ids))
            .order_by(ReviewDecision.created_at)
        ):
            if d.reviewer_role not in ("engineer", "analyst"):
                continue
            ev = ReviewEvent(
                review_event_id=d.id,
                target_id=d.target_id,
                target_contract="margatlas.HazardRecord",
                reviewer_id=f"user-{d.reviewer_id}",
                reviewer_role=d.reviewer_role,
                action=d.action,
                previous_status=d.previous_status,
                new_status=d.new_status,
                corrections=d.corrections,
                comment=d.comment,
                reviewed_utc=d.created_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            )
            lines.append(ev.model_dump_json())
        return "\n".join(lines) + ("\n" if lines else "")

    @app.get("/audit")
    def audit_log(limit: int = Query(200, ge=1, le=5000), u: User = Depends(need("audit")), s=Depends(db)):
        rows = s.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)).all()
        return [
            {
                "id": a.id,
                "at": a.at.isoformat(),
                "user_id": a.user_id,
                "action": a.action,
                "object_type": a.object_type,
                "object_id": a.object_id,
                "details": a.details,
            }
            for a in rows
        ]

    # ---------------------------------------------------------------- dashboard support (M15)
    @app.get("/overview")
    def overview(u: User = Depends(need("read")), s=Depends(db)):
        """Road network overview: per visible survey, what has been stored (counts come from the database only;
        nothing is estimated). Road length is the M03 smoothed alignment length when an alignment exists."""
        q = select(Survey).order_by(Survey.uploaded_at.desc())
        if not security.allowed(u.role, "read_all_surveys"):
            q = q.where(Survey.uploaded_by == u.id)
        surveys = s.scalars(q).all()
        ids = [v.survey_id for v in surveys]
        names = dict(s.execute(select(User.id, User.username)).all())

        def count_by(model, col=None):
            if not ids:
                return {}
            cols = [model.survey_id] + ([getattr(model, col)] if col else [])
            out: dict = {}
            for row in s.execute(select(*cols, func.count()).where(model.survey_id.in_(ids)).group_by(*cols)):
                if col:
                    out.setdefault(row[0], {})[row[1]] = row[2]
                else:
                    out[row[0]] = row[1]
            return out

        lengths: dict[str, float | None] = {}
        if ids:
            for a in s.scalars(
                select(RoadAlignment).where(RoadAlignment.survey_id.in_(ids)).order_by(RoadAlignment.id)
            ):
                lengths[a.survey_id] = a.length_m  # latest alignment wins
        layer_counts = {k: count_by(m) for k, m in LAYERS.items()}
        hz_review = count_by(HazardRow, "review_status")
        hz_priority = count_by(HazardRow, "review_priority_level")
        rec_status = count_by(RecommendationRow, "approval_status")
        last_job: dict[str, ProcessingJob] = {}
        if ids:
            for j in s.scalars(
                select(ProcessingJob).where(ProcessingJob.survey_id.in_(ids)).order_by(ProcessingJob.created_at)
            ):
                last_job[j.survey_id] = j
        rows = []
        for v in surveys:
            lj = last_job.get(v.survey_id)
            rows.append(
                {
                    "survey_id": v.survey_id,
                    "status": v.status,
                    "data_status": v.data_status,
                    "uploaded_at": v.uploaded_at.isoformat(),
                    "uploaded_by": names.get(v.uploaded_by),
                    "bbox": [v.min_lon, v.min_lat, v.max_lon, v.max_lat] if v.min_lon is not None else None,
                    "road_length_m": lengths.get(v.survey_id),
                    "counts": {k: layer_counts[k].get(v.survey_id, 0) for k in LAYERS},
                    "hazards_by_review_status": hz_review.get(v.survey_id, {}),
                    "hazards_by_priority": hz_priority.get(v.survey_id, {}),
                    "recommendations_by_approval": rec_status.get(v.survey_id, {}),
                    "last_job": {"job_id": lj.id, "status": lj.status, "created_at": lj.created_at.isoformat()}
                    if lj
                    else None,
                }
            )
        measured = [r["road_length_m"] for r in rows if r["road_length_m"] is not None]
        return {
            "surveys": rows,
            "totals": {
                "surveys": len(rows),
                "surveys_by_data_status": {
                    k: sum(1 for r in rows if r["data_status"] == k) for k in {r["data_status"] for r in rows}
                },
                "road_length_m": sum(measured) if measured else None,
                "surveys_without_alignment": sum(1 for r in rows if r["road_length_m"] is None),
            },
            "spatial_backend": "postgis" if postgis else "lonlat_index",
        }

    @app.get("/surveys/{survey_id}/alignment")
    def alignment(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        survey_visible(s, u, survey_id)
        a = s.scalars(
            select(RoadAlignment).where(RoadAlignment.survey_id == survey_id).order_by(RoadAlignment.id.desc())
        ).first()
        if a is None:
            raise HTTPException(404, "no road alignment stored for this survey (not processed, or M03 skipped)")
        return {"run_id": a.run_id, "length_m": a.length_m, "epsg": a.epsg, "geojson": a.geojson, "summary": a.summary}

    @app.get("/surveys/{survey_id}/jobs")
    def survey_jobs(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        survey_visible(s, u, survey_id)
        jobs = s.scalars(
            select(ProcessingJob).where(ProcessingJob.survey_id == survey_id).order_by(ProcessingJob.created_at.desc())
        ).all()
        return [
            {
                "job_id": j.id,
                "status": j.status,
                "attempts": j.attempts,
                "max_attempts": j.max_attempts,
                "error": j.error,
                "stages": [{k: v for k, v in st.items() if k != "trace"} for st in (j.stages or [])],
                "created_at": j.created_at.isoformat(),
                "started_at": j.started_at.isoformat() if j.started_at else None,
                "finished_at": j.finished_at.isoformat() if j.finished_at else None,
            }
            for j in jobs
        ]

    @app.get("/surveys/{survey_id}/segment-conditions")
    def segment_conditions(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        """M13 SegmentCondition records of the latest assessment run (read from the run directory)."""
        from pathlib import Path

        from ..contracts.assessment import SegmentCondition

        survey_visible(s, u, survey_id)
        for run in s.scalars(
            select(ProcessingRun).where(ProcessingRun.survey_id == survey_id).order_by(ProcessingRun.created_at.desc())
        ):
            f = Path(run.run_dir) / "segment_conditions.jsonl"
            if f.is_file():
                return [
                    json.loads(SegmentCondition.model_validate_json(x).model_dump_json())
                    for x in f.read_text().splitlines()
                    if x.strip()
                ]
        return []

    @app.get("/users")
    def list_users(u: User = Depends(need("manage_users")), s=Depends(db)):
        return [
            {
                "id": x.id,
                "username": x.username,
                "role": x.role,
                "active": x.active,
                "created_at": x.created_at.isoformat(),
            }
            for x in s.scalars(select(User).order_by(User.id))
        ]

    @app.get("/reviews")
    def review_history(
        target_layer: Literal["hazards", "defects", "assets", "width", "recommendations"],
        target_id: str,
        u: User = Depends(need("read")),
        s=Depends(db),
    ):
        m = RecommendationRow if target_layer == "recommendations" else LAYERS[target_layer]
        r = s.get(m, target_id)
        if r is None:
            raise HTTPException(404, "target not found")
        survey_visible(s, u, r.survey_id)
        rows = s.scalars(
            select(ReviewDecision)
            .where(ReviewDecision.target_table == TABLE_OF[target_layer], ReviewDecision.target_id == target_id)
            .order_by(ReviewDecision.created_at)
        ).all()
        names = dict(s.execute(select(User.id, User.username)).all())
        return [
            {
                "id": d.id,
                "action": d.action,
                "previous_status": d.previous_status,
                "new_status": d.new_status,
                "reviewer": names.get(d.reviewer_id),
                "reviewer_role": d.reviewer_role,
                "comment": d.comment,
                "corrections": d.corrections,
                "at": d.created_at.isoformat(),
            }
            for d in rows
        ]

    # ---------------------------------------------------------------- M16 GIS export and reports
    @app.get("/surveys/{survey_id}/export/{fmt}")
    def export(
        survey_id: str,
        fmt: Literal["geojson", "kml", "kmz", "html", "pdf"],
        request: Request,
        evidence: bool | None = Query(
            None, description="bundle evidence (KMZ) / photographs (reports); default: when permitted"
        ),
        u: User = Depends(need("read")),
        s=Depends(db),
    ):
        """GeoJSON / KML / KMZ export or HTML / PDF report, built from the stored records. Evidence (KMZ files,
        report photographs) is included only for roles allowed to see unredacted evidence."""
        from ..exports.service import produce

        sv = survey_visible(s, u, survey_id)
        allowed = security.allowed(u.role, "evidence")
        if evidence and not allowed:
            raise HTTPException(403, f"role '{u.role}' may not export unredacted evidence")
        inc = allowed if evidence is None else evidence
        out = produce(s, survey_id, fmt, storage.package_dir(sv.package_sha256), inc)
        audit(
            s,
            u.id,
            "export.create",
            "survey",
            survey_id,
            {"format": fmt, "fingerprint": out.fingerprint}
            | {k: v for k, v in out.details.items() if k != "not_bundled"},
            client(request),
        )
        s.commit()
        return Response(
            out.data,
            media_type=out.media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{out.filename}"',
                "X-Margatlas-Fingerprint": out.fingerprint,
                "X-Margatlas-Evidence-Included": "true" if inc else "false",
                "Cache-Control": "no-store",
            },
        )

    # ---------------------------------------------------------------- M17 historical survey intelligence
    def _decisions(s, ids: list[str]) -> list[dict]:
        return queries.decisions(s, ids)

    def _interventions(s, ids: list[str]) -> list[dict]:
        return queries.interventions(s, ids)

    @app.get("/history/candidates")
    def history_candidates(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        """Other visible surveys that follow the same road (bounding boxes overlap and M17 alignment overlaps)."""
        return queries.history_candidates(s, u, survey_visible(s, u, survey_id))

    @app.get("/history/compare")
    def history_compare(reference: str, compared: str, u: User = Depends(need("read")), s=Depends(db)):
        """M17 two-survey comparison on the reference survey's chainage (descriptive; no forecasts)."""
        from ..exports.collect import collect
        from ..history.compare import compare

        if reference == compared:
            raise HTTPException(422, "choose two different surveys")
        survey_visible(s, u, reference)
        survey_visible(s, u, compared)
        return compare(
            collect(s, reference),
            collect(s, compared),
            _decisions(s, [reference, compared]),
            _interventions(s, [reference, compared]),
        )

    @app.get("/history/road")
    def history_road(reference: str, surveys: str, u: User = Depends(need("read")), s=Depends(db)):
        """Recurring hazard locations and maintenance history across a reference survey and later surveys."""
        from ..exports.collect import collect
        from ..history.compare import road_history

        ids = [x for x in dict.fromkeys(surveys.split(",")) if x and x != reference]
        if not ids or len(ids) > 20:
            raise HTTPException(422, "surveys must list 1 to 20 other survey ids, comma separated")
        for sid in [reference, *ids]:
            survey_visible(s, u, sid)
        names = dict(s.execute(select(User.id, User.username)).all())
        recs = []
        for sid in [reference, *ids]:
            for r in s.scalars(select(RecommendationRow).where(RecommendationRow.survey_id == sid)):
                evs = s.scalars(
                    select(ReviewDecision)
                    .where(ReviewDecision.target_table == "recommendations", ReviewDecision.target_id == r.id)
                    .order_by(ReviewDecision.created_at)
                ).all()
                recs.append(
                    r.record
                    | {
                        "survey_id": sid,
                        "approval_status": r.approval_status,
                        "decisions": [
                            {
                                "at": e.created_at.astimezone(UTC).isoformat(),
                                "new_status": e.new_status,
                                "reviewer": names.get(e.reviewer_id),
                                "comment": e.comment,
                            }
                            for e in evs
                            if e.new_status != e.previous_status
                        ],
                    }
                )
        all_ids = [reference, *ids]
        # the earliest survey is the reference frame (chainage) for the whole road history
        data = sorted((collect(s, x) for x in all_ids), key=lambda d: (d.capture_started_utc or "", d.uploaded_at))
        return road_history(data[0], data[1:], _decisions(s, all_ids), _interventions(s, all_ids), recs)

    @app.post("/history/decisions", status_code=201)
    def history_decision(
        body: HistoryDecisionIn, request: Request, u: User = Depends(need("review_decide")), s=Depends(db)
    ):
        """Engineer decision on a cross-survey match or on a repair (the only way a repair is recorded)."""
        survey_visible(s, u, body.reference_survey_id)
        survey_visible(s, u, body.survey_id)
        m = {"defects": RoadDefect, "assets": RoadsideAsset, "hazards": HazardRow}[body.layer]
        a = s.get(m, body.reference_record_id)
        if a is None or a.survey_id != body.reference_survey_id:
            raise HTTPException(404, "reference record not found in the reference survey")
        if body.kind.startswith("match"):
            b = s.get(m, body.record_id) if body.record_id else None
            if b is None or b.survey_id != body.survey_id:
                raise HTTPException(422, "a match decision needs record_id of a record in the compared survey")
        elif body.layer != "defects":
            raise HTTPException(422, "repair decisions apply to defects only")
        d = HistoryDecision(
            id=_db_id("hdc"),
            kind=body.kind,
            layer=body.layer,
            reference_survey_id=body.reference_survey_id,
            reference_record_id=body.reference_record_id,
            survey_id=body.survey_id,
            record_id=body.record_id,
            comment=body.comment,
            decided_by=u.id,
            decided_role=u.role,
            created_at=datetime.now(UTC),
        )
        s.add(d)
        audit(
            s,
            u.id,
            f"history.{body.kind}",
            body.layer,
            body.reference_record_id,
            {"record_id": body.record_id, "survey_id": body.survey_id},
            client(request),
        )
        s.commit()
        return {"id": d.id, "kind": d.kind}

    @app.get("/history/interventions")
    def list_interventions(survey_id: str, u: User = Depends(need("read")), s=Depends(db)):
        survey_visible(s, u, survey_id)
        return _interventions(s, [survey_id])

    @app.post("/history/interventions", status_code=201)
    def add_intervention(
        body: InterventionIn, request: Request, u: User = Depends(need("review_decide")), s=Depends(db)
    ):
        """Record a maintenance intervention carried out on site (engineer / admin). Append-only."""
        survey_visible(s, u, body.survey_id)
        if body.chainage_end_m < body.chainage_start_m:
            raise HTTPException(422, "chainage_end_m must not be less than chainage_start_m")
        if body.performed_on > datetime.now(UTC).date():
            raise HTTPException(422, "performed_on is in the future")
        mi = MaintenanceIntervention(
            id=_db_id("mnt"),
            survey_id=body.survey_id,
            chainage_start_m=body.chainage_start_m,
            chainage_end_m=body.chainage_end_m,
            intervention=body.intervention,
            performed_on=body.performed_on,
            recommendation_id=body.recommendation_id,
            record_ids=body.record_ids,
            notes=body.notes,
            recorded_by=u.id,
            recorded_at=datetime.now(UTC),
        )
        s.add(mi)
        audit(
            s,
            u.id,
            "history.intervention_recorded",
            "survey",
            body.survey_id,
            {"intervention": body.intervention, "performed_on": body.performed_on.isoformat()},
            client(request),
        )
        s.commit()
        return {"id": mi.id}

    # ---------------------------------------------------------------- M20 CoWorker (read-only, evidence-grounded)
    def _visible_ids(s, u: User) -> list[str]:
        return queries.visible_ids(s, u)

    coworker_interpreter = None
    settings_safety_config = (
        Path(os.environ["MARGATLAS_SAFETY_CONFIG"]) if os.environ.get("MARGATLAS_SAFETY_CONFIG") else None
    )

    @app.post("/coworker/ask")
    def coworker_ask(body: AskIn, request: Request, u: User = Depends(need("read")), s=Depends(db)):
        """Answer a question with allow-listed read-only tools over the records the caller may read, with citations."""
        from ..coworker.interpret import interpreter_from_env
        from ..coworker.service import ask
        from ..coworker.tools import ToolContext

        nonlocal coworker_interpreter
        if coworker_interpreter is None:
            coworker_interpreter = interpreter_from_env()
        ctx = ToolContext(s, u, _visible_ids(s, u), security.allowed(u.role, "evidence"))
        res = ask(ctx, body.question, body.survey_id, coworker_interpreter)
        audit(
            s,
            u.id,
            "coworker.ask",
            "coworker",
            (res["tool_call"] or {}).get("tool") or ("refused" if res["refused"] else "none"),
            {
                "question": body.question[:300],
                "refused": res["refused"],
                "citations": len(res["citations"]),
                "interpreter": (res["interpretation"] or {}).get("interpreter"),
            },
            client(request),
        )
        s.commit()
        return res

    @app.post("/context/features", status_code=201)
    def import_context(
        body: ContextImportIn, request: Request, u: User = Depends(need("review_decide")), s=Depends(db)
    ):
        """Import points of interest (schools, bus stops, ...) with their source and licence. Append-only."""
        fc = body.features
        if fc.get("type") != "FeatureCollection" or not isinstance(fc.get("features"), list) or not fc["features"]:
            raise HTTPException(422, "features must be a non-empty GeoJSON FeatureCollection")
        if len(fc["features"]) > 5000:
            raise HTTPException(422, "at most 5000 features per import")
        rows = []
        for i, f in enumerate(fc["features"]):
            g = (f or {}).get("geometry") or {}
            c = g.get("coordinates")
            if g.get("type") != "Point" or not isinstance(c, list) or len(c) < 2:
                raise HTTPException(422, f"feature {i}: geometry must be a Point")
            lon, lat = float(c[0]), float(c[1])
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise HTTPException(422, f"feature {i}: coordinates must be [lon, lat] in WGS84")
            props = (f.get("properties") or {}) if isinstance(f.get("properties"), dict) else {}
            sig = props.get("position_sigma_m")
            rows.append(
                ContextFeature(
                    id=_db_id("ctx"),
                    kind=body.kind,
                    name=str(props.get("name"))[:200] if props.get("name") else None,
                    lon=lon,
                    lat=lat,
                    position_sigma_m=float(sig) if isinstance(sig, (int, float)) and sig > 0 else None,
                    source=body.source,
                    licence=body.licence,
                    data_status=body.data_status,
                    properties=props,
                    imported_by=u.id,
                    imported_at=datetime.now(UTC),
                )
            )
        s.add_all(rows)
        audit(
            s,
            u.id,
            "context.import",
            "context",
            body.kind,
            {"count": len(rows), "source": body.source, "licence": body.licence},
            client(request),
        )
        s.commit()
        return {"imported": len(rows), "kind": body.kind}

    @app.get("/context/features")
    def list_context(kind: str | None = None, u: User = Depends(need("read")), s=Depends(db)):
        q = select(ContextFeature).order_by(ContextFeature.imported_at)
        if kind:
            q = q.where(ContextFeature.kind == kind)
        return {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [c.lon, c.lat]},
                    "properties": {
                        "id": c.id,
                        "kind": c.kind,
                        "name": c.name,
                        "source": c.source,
                        "licence": c.licence,
                        "data_status": c.data_status,
                    },
                }
                for c in s.scalars(q.limit(5000))
            ],
        }

    dist = os.environ.get("MARGATLAS_FRONTEND_DIST")
    if dist and os.path.isdir(dist):  # serve the built M15 dashboard from the same origin (no CORS needed)
        app.mount("/app", StaticFiles(directory=dist, html=True), name="dashboard")

    @app.exception_handler(DBAPIError)
    def _db_err(_, e: DBAPIError):
        return JSONResponse({"detail": "database error"}, status_code=500)

    return app


def _db_id(prefix: str) -> str:
    """ULID-style id for database-only rows (not contract records, so not in the contract id registry)."""
    import time

    from ..contracts.common import _b32

    return f"{prefix}_{_b32(int(time.time() * 1000).to_bytes(6, 'big') + os.urandom(10))}"


def _bbox(pkg) -> dict:
    lats, lons = [], []
    p = pkg / "gnss.csv"
    if p.is_file():
        with p.open(newline="") as fh:
            for r in csv.DictReader(fh):
                try:
                    lats.append(float(r["lat_deg"]))
                    lons.append(float(r["lon_deg"]))
                except (KeyError, ValueError):
                    continue
    if not lats:
        return {}
    return {"min_lon": min(lons), "min_lat": min(lats), "max_lon": max(lons), "max_lat": max(lats)}
