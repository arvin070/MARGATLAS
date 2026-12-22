"""Adapters: the existing MARGATLAS engines (M01-M20) exposed as allow-listed tools.

Each adapter calls an existing function with the same arguments the backend pipeline (``backend/pipeline.py``) uses,
so an agent produces the same deterministic run directories as the pipeline would. Engines are imported lazily: the
registry can be listed (and availability probed) without loading PyTorch or the database stack.
"""

from __future__ import annotations

from pathlib import Path

from ..contracts.agents import ToolSpec
from .tools import ToolRegistry

VIDEO = ["ffprobe"]
DB = ["sqlalchemy"]
TORCH = ["torch", "torchvision"]


# ------------------------------------------------------------------ file-based engines (package + run directories)
def validate_package(pkg: Path) -> dict:
    from ..package.validate import validate_package as v

    rep = v(pkg)
    return {
        "valid": rep.valid,
        "survey_id": rep.survey_id,
        "data_status": rep.data_status,
        "errors": [f"{i.code}: {i.message}" for i in rep.issues if i.severity == "error"][:50],
        "warnings": sorted({i.code for i in rep.issues if i.severity == "warning"}),
        "info": sorted({i.code for i in rep.issues if i.severity == "info"}),
    }


def ingest(pkg: Path, runs_dir: Path, sample_interval_s: float = 0.5) -> Path:
    from ..ingest.pipeline import ProcessParams, process_survey

    return process_survey(pkg, runs_dir, ProcessParams(sample_interval_s=sample_interval_s, save_frames=True))


def align(pkg: Path, runs_dir: Path, ingest_run: Path) -> Path:
    from ..alignment.pipeline import align_survey

    return align_survey(pkg, runs_dir, ingest_run=ingest_run)


def orient(pkg: Path, runs_dir: Path, mount_cal: Path) -> Path:
    from ..calibration.survey import orient_survey

    return orient_survey(pkg, runs_dir, mount_cal)


def motion(pkg: Path, alignment_run: Path, runs_dir: Path, mount_cal: Path | None) -> Path:
    from ..motion.pipeline import motion_survey

    return motion_survey(pkg, alignment_run, runs_dir, mount_cal=mount_cal)


def width(pkg, ingest_run, alignment_run, device_cal, mount_cal, runs_dir, orientation_run) -> Path:
    from ..width.pipeline import measure_survey

    return measure_survey(
        pkg, ingest_run, alignment_run, device_cal, mount_cal, runs_dir, orientation_run=orientation_run
    )


def detect_damage(pkg: Path, ingest_run: Path, model_dir: Path, runs_dir: Path, device: str = "cpu") -> Path:
    """M26: on CUDA the batch size comes from the measured VRAM (obs.gpu); a CUDA failure falls back to CPU."""
    from ..damage.registry import detect_survey

    if device != "cuda":
        return detect_survey(pkg, ingest_run, model_dir, runs_dir)
    from ..damage.model import release_models
    from ..obs.gpu import choose_detector_config
    from ..obs.logs import event

    cfg = choose_detector_config(model_dir)
    if cfg["device"] != "cuda":
        event("cpu_fallback", tool="detect_damage", reason=cfg["reason"])
        return detect_survey(pkg, ingest_run, model_dir, runs_dir)
    try:
        return detect_survey(pkg, ingest_run, model_dir, runs_dir, device="cuda", batch_size=cfg["batch_size"])
    except RuntimeError as e:  # CUDA out of memory / driver error: free the GPU and continue on the CPU
        if "CUDA" not in str(e) and "cuda" not in str(e):
            raise
        release_models()
        event("cpu_fallback", tool="detect_damage", reason=f"{type(e).__name__}: {str(e)[:200]}")
        return detect_survey(pkg, ingest_run, model_dir, runs_dir)


def observe_assets(pkg: Path, ingest_run: Path, model_dir: Path, runs_dir: Path) -> Path:
    from ..assets.pipeline import observe_survey

    return observe_survey(pkg, ingest_run, model_dir, runs_dir)


def track(pkg, ingest_run, alignment_run, device_cal, mount_cal, detection_runs, runs_dir) -> Path:
    from ..tracking.pipeline import track_survey

    return track_survey(pkg, ingest_run, alignment_run, device_cal, mount_cal, detection_runs, runs_dir)


def locate(pkg, ingest_run, alignment_run, device_cal, mount_cal, tracking_run, runs_dir, orientation_run) -> Path:
    from ..positioning.pipeline import locate_survey

    return locate_survey(
        pkg, ingest_run, alignment_run, device_cal, mount_cal, tracking_run, runs_dir, orientation_run=orientation_run
    )


def fuse_hazards(pkg, alignment_run, runs_dir, positioning_run, motion_run, width_run) -> Path:
    from ..hazards.pipeline import hazard_survey

    return hazard_survey(
        pkg, alignment_run, runs_dir, positioning_run=positioning_run, motion_run=motion_run, width_run=width_run
    )


def assess(pkg, hazards_run, runs_dir, device_cal, review_events) -> Path:
    from ..assessment.pipeline import assess_survey

    return assess_survey(pkg, hazards_run, runs_dir, device_cal=device_cal, review_events=review_events)


def verify_hazards(pkg, hazards_run, runs_dir, runs: dict, device_cal, mount_cal, review_events) -> Path:
    from ..verification.pipeline import verify_survey

    dets = [runs[k] for k in ("damage_detection_run", "asset_detection_run") if runs.get(k)]
    return verify_survey(pkg, hazards_run, runs_dir, tracking_run=runs.get("tracking_run"),
                         positioning_run=runs.get("positioning_run"), motion_run=runs.get("motion_run"),
                         width_run=runs.get("width_run"), assessment_run=runs.get("assessment_run"),
                         detection_runs=dets, device_cal=device_cal, mount_cal=mount_cal,
                         review_events=review_events)  # fmt: skip


def verify_records(run_dirs: list[Path]) -> dict:
    from .inspect import verify_records as v

    return v(run_dirs)


def verify_evidence(pkg: Path, run_dirs: list[Path]) -> dict:
    from .inspect import verify_evidence as v

    return v(pkg, run_dirs)


def summarise_uncertainty(run_dirs: list[Path], validation_evidence: str):
    from .inspect import summarise_runs

    return summarise_runs(run_dirs, validation_evidence)


# ------------------------------------------------------------------ database-backed engines (M16, M17, M20)
def history_candidates(session, user, survey_id: str) -> list[dict]:
    from ..backend.queries import history_candidates as hc
    from ..backend.queries import is_visible

    ref = is_visible(session, user, survey_id)
    if ref is None:
        raise LookupError(f"survey {survey_id} not visible to the user")
    return hc(session, user, ref)


def compare_surveys(session, reference: str, compared: str) -> dict:
    from ..backend import queries
    from ..exports.collect import collect
    from ..history.compare import compare

    ids = [reference, compared]
    return compare(collect(session, reference), collect(session, compared), queries.decisions(session, ids),
                   queries.interventions(session, ids))  # fmt: skip


def export_survey(session, user, survey_id: str, fmt: str, package_dir: Path | None, out_dir: Path) -> Path:
    from ..backend import security
    from ..backend.jobs import audit
    from ..exports.service import produce

    out = produce(session, survey_id, fmt, package_dir, security.allowed(user.role, "evidence"))
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / out.filename
    p.write_bytes(out.data)
    audit(session, user.id, "agent.export", "survey", survey_id, {"format": fmt, "fingerprint": out.fingerprint})
    session.commit()
    return p


def coworker_ask(session, user, question: str, survey_id: str | None, interpreter=None) -> dict:
    from ..backend import queries, security
    from ..backend.jobs import audit
    from ..coworker.service import ask
    from ..coworker.tools import ToolContext

    ctx = ToolContext(session, user, queries.visible_ids(session, user), security.allowed(user.role, "evidence"))
    res = ask(ctx, question, survey_id, interpreter)
    audit(
        session,
        user.id,
        "coworker.ask",
        "coworker",
        (res["tool_call"] or {}).get("tool") or ("refused" if res["refused"] else "none"),
        {
            "question": question[:300],
            "refused": res["refused"],
            "citations": len(res["citations"]),
            "interpreter": (res["interpretation"] or {}).get("interpreter"),
            "via": "agent",
        },
    )
    session.commit()
    return res


def _t(name, fn, engine, module, desc, *, writes=None, py=(), exe=(), db=False, gpu="none") -> tuple[ToolSpec, object]:
    return (
        ToolSpec(
            name=name,
            engine=engine,
            module=module,
            read_only=writes is None,
            writes=writes,
            python_modules=list(py),
            executables=list(exe),
            needs_db=db,
            gpu=gpu,
            description=desc,
        ),
        fn,
    )


RUN = "a new deterministic run directory under runs/<survey_id>/"
TOOL_DEFS = [
    _t("validate_package", validate_package, "margatlas.package.validate.validate_package", "M01",
       "streaming survey-package validation (checksums, contracts, timing, rates)"),
    _t("ingest_survey", ingest, "margatlas.ingest.pipeline.process_survey", "M03",
       "time synchronisation, frame-level time / position / IMU association, survey quality", writes=RUN),
    _t("align_survey", align, "margatlas.alignment.pipeline.align_survey", "M04",
       "GNSS Kalman/RTS smoothing, travelled path, chainage, road segments", writes=RUN),
    _t("orient_survey", orient, "margatlas.calibration.survey.orient_survey", "M05",
       "IMU orientation of the calibrated mount over the survey", writes=RUN),
    _t("motion_survey", motion, "margatlas.motion.pipeline.motion_survey", "M11",
       "vibration features and explainable road-surface motion events", writes=RUN),
    _t("measure_width", width, "margatlas.width.pipeline.measure_survey", "M08",
       "carriageway width from calibrated camera geometry", writes=RUN, exe=VIDEO),
    _t("detect_damage", detect_damage, "margatlas.damage.registry.detect_survey", "M06",
       "road-damage detection with a registered model", writes=RUN, py=TORCH, exe=VIDEO, gpu="optional"),
    _t("observe_assets", observe_assets, "margatlas.assets.pipeline.observe_survey", "M07",
       "roadside-asset detection with a registered asset model", writes=RUN, py=TORCH, exe=VIDEO, gpu="optional"),
    _t("track_objects", track, "margatlas.tracking.pipeline.track_survey", "M09",
       "multi-frame tracking and same-object duplicate handling", writes=RUN),
    _t("locate_objects", locate, "margatlas.positioning.pipeline.locate_survey", "M10",
       "camera-ray object geolocation with covariance; spatial duplicate resolution", writes=RUN),
    _t("fuse_hazards", fuse_hazards, "margatlas.hazards.pipeline.hazard_survey", "M12",
       "multimodal hazard evidence fusion", writes=RUN),
    _t("assess_hazards", assess, "margatlas.assessment.pipeline.assess_survey", "M13",
       "severity, inspection priority and recommendations (pending engineer review)", writes=RUN),
    _t("verify_hazards", verify_hazards, "margatlas.verification.pipeline.verify_survey", "M24",
       "per-hazard evidence classification (supporting / conflicting / missing / insufficient / invalid) and verdict",
       writes=RUN),
    _t("verify_records", verify_records, "margatlas.contracts.records.validate_jsonl", "M01",
       "contract validation of every record file, duplicate ids across files"),
    _t("verify_evidence", verify_evidence, "margatlas.agents.inspect.verify_evidence", "M18",
       "evidence references resolve to files inside the package; SHA-256 matches"),
    _t("summarise_uncertainty", summarise_uncertainty, "margatlas.agents.inspect.summarise_runs", "M18",
       "distribution of stored uncertainties, null values with reasons and quality flags"),
    _t("history_candidates", history_candidates, "margatlas.backend.queries.history_candidates", "M17",
       "earlier visible surveys of the same road", py=DB, db=True),
    _t("compare_surveys", compare_surveys, "margatlas.history.compare.compare", "M17",
       "conservative two-survey comparison on the reference chainage", py=DB, db=True),
    _t("export_survey", export_survey, "margatlas.exports.service.produce", "M16",
       "GeoJSON / KML / KMZ / HTML / PDF from one database snapshot", writes="one export file in the export directory",
       py=DB, db=True),
    _t("coworker_ask", coworker_ask, "margatlas.coworker.service.ask", "M20",
       "evidence-grounded CoWorker answer (read-only tools, citations)", py=DB, db=True),
]  # fmt: skip

# formats need extra libraries: a per-format availability check for the Report Generation Agent
FORMAT_MODULES = {"geojson": [], "kml": [], "kmz": [], "html": ["jinja2"], "pdf": ["reportlab", "jinja2"]}


def default_tools() -> ToolRegistry:
    reg = ToolRegistry()
    for spec, fn in TOOL_DEFS:
        reg.register(spec, fn)
    return reg
