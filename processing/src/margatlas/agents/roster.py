"""The 13 specialist agents of the M21 roster (the Master Survey Orchestrator is in ``orchestrator.py``).

Every specialist is a deterministic controller around existing engines: measurements come only from those engines.
Inputs are checked before anything runs; the reasons and "how to unblock" are recorded when something is missing.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..contracts.agents import (
    AgentSpec,
    Capability,
    ConfidenceMetadata,
    InputKind,
    InputSpec,
    MissingCapability,
    MissingInput,
    OutputSpec,
    ResourceRequirements,
)
from ..contracts.common import DataStatus
from .base import AgentContext, BaseAgent, Outcome, Skip
from .tools import ToolFailure, ToolSession

V = "0.1.0"
NOT_MEASURED = (
    "not measured per agent; whole-pipeline peaks on this laptop (M18, docs/benchmarks/m18/2026-12-20_full): "
    "199 MiB sensors only, 301 MiB with width"
)
NOT_MEASURED_DET = (
    "not measured per agent; M18 measured about 1.3 GB peak for the whole pipeline with CPU damage detection "
    "(docs/EVALUATION.md)"
)
DB_RES = ResourceRequirements(database=True, peak_ram_basis="not measured; database queries over one survey")


def _in(name, kind, desc, required=True, contract=None) -> InputSpec:
    return InputSpec(name=name, kind=kind, required=required, contract=contract, description=desc)


PKG = _in("package", InputKind.survey_package, "stored survey package", contract="SurveyManifest")
ING = _in("ingest_run", InputKind.run, "M03 ingest run (frame times, frame quality)")
ALI = _in("alignment_run", InputKind.run, "M04 alignment run (poses, chainage)")
DEV = _in("device_cal", InputKind.device_calibration, "camera intrinsics", contract="DeviceCalibration")
MNT = _in("mount_cal", InputKind.mount_calibration, "mount height and attitude", contract="MountCalibration")
SESSION = _in("db_session", InputKind.db_session, "database session")
USER = _in("user", InputKind.user, "user the agent reads on behalf of")
SURVEY = _in("survey_record", InputKind.survey_record, "survey imported in the database and visible to the user")


def _run_dirs(ctx: AgentContext) -> list[Path]:
    return [Path(p) for p in ctx.artefacts.values() if Path(p).is_dir()]


def _lines(p: Path) -> list[dict]:
    if not p.is_file():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _cap_missing(ctx: AgentContext, agent: BaseAgent, artefact: str, capability: str) -> MissingCapability:
    reason, unblock = agent._producer_note(ctx, artefact)
    return MissingCapability(capability=capability, reason=reason, unblock=unblock)


NO_VIDEO = "not applicable: the survey package has no camera video (visual analysis needs video)"


class VisualAgent(BaseAgent):
    """Agents whose results come from camera frames: never run, and never produce output, without video."""

    def applicable(self, ctx):
        return None if ctx.has_video else NO_VIDEO


# ============================================================================ 4 Sensor Fusion
class SensorFusionAgent(BaseAgent):
    spec = AgentSpec(
        agent_id="sensor_fusion",
        number=4,
        name="Sensor Fusion Agent",
        version=V,
        role="Synchronises video, GNSS and IMU clocks, smooths the GNSS track into a travelled path with chainage, "
        "and estimates the mount orientation over the survey when the mount is calibrated.",
        capabilities=[
            Capability(
                name="time_synchronisation",
                description="camera/GNSS/IMU time alignment and survey quality",
                tools=["ingest_survey"],
                inputs=["package"],
                outputs=["ingest_run"],
            ),
            Capability(
                name="gnss_alignment",
                description="Kalman + RTS track, chainage, road segments",
                tools=["align_survey"],
                inputs=["package", "ingest_run"],
                outputs=["alignment_run"],
            ),
            Capability(
                name="mount_orientation",
                description="IMU attitude of the calibrated mount",
                tools=["orient_survey"],
                optional=True,
                inputs=["package", "mount_cal"],
                outputs=["orientation_run"],
            ),
        ],  # fmt: skip
        inputs=[
            PKG,
            _in(
                "mount_cal",
                InputKind.mount_calibration,
                "mount calibration (for orientation)",
                False,
                "MountCalibration",
            ),
            _in("ingest_run", InputKind.run, "M03 ingest run (task mode: alignment)", required=False),
        ],  # fmt: skip
        outputs=[
            OutputSpec(
                name="ingest_run",
                kind="run_directory",
                description="M03 ingest run",
                contracts=["FrameAssociation", "FrameQuality", "SyncEstimate", "SurveyQualityReport"],
            ),
            OutputSpec(
                name="alignment_run",
                kind="run_directory",
                description="M04 alignment run",
                contracts=["AlignedGnssSample", "AlignmentSummary", "RoadSegment"],
            ),
            OutputSpec(name="orientation_run", kind="run_directory", description="M05 orientation run"),
        ],  # fmt: skip
        allowed_tools=["ingest_survey", "align_survey", "orient_survey"],
        resources=ResourceRequirements(peak_ram_basis=NOT_MEASURED),
        validation_evidence="synthetic_only",
        validation_ref="docs/EVALUATION.md (road length error, synthetic tracks)",
        reuses="M03 ingest, M04 alignment, M05 orientation",
        never=["bridge GNSS gaps with invented geometry", "relabel synthetic data as recorded"],
    )

    def extra_readiness(self, ctx):
        missing, caps = [], []
        cap = self.current_capability
        if cap in (None, "time_synchronisation") and ctx.has_video and "ffprobe" not in _which():
            missing.append(MissingInput(name="tool:ffprobe", reason="the package has video but ffprobe is not on PATH",
                                        unblock="install ffmpeg"))  # fmt: skip
        if cap is None and ctx.mount_cal is None:
            caps.append(MissingCapability(capability="mount_orientation", reason="no mount calibration registered",
                                          unblock="run the mount calibration (OPERATOR_GUIDE §2) and register it"))  # fmt: skip
        return missing, caps, None

    def run(self, ctx, tools: ToolSession, out: Outcome) -> None:
        cap = self.current_capability
        if cap == "mount_orientation":  # task mode: a failure here is the task's own failure
            out.outputs["orientation_run"] = tools.call("orient_survey", Path(ctx.package), Path(ctx.runs_dir),
                                                        Path(ctx.mount_cal))  # fmt: skip
            return
        if cap in (None, "time_synchronisation"):
            ing = tools.call("ingest_survey", Path(ctx.package), Path(ctx.runs_dir),
                             ctx.params.get("sample_interval_s", 0.5))  # fmt: skip
            out.outputs["ingest_run"] = ing
            if cap:
                return
        ing = out.outputs.get("ingest_run") or ctx.artefacts["ingest_run"]
        ali = tools.call("align_survey", Path(ctx.package), Path(ctx.runs_dir), ing)
        out.outputs["alignment_run"] = ali
        if cap is None and ctx.mount_cal is not None:
            try:
                out.outputs["orientation_run"] = tools.call("orient_survey", Path(ctx.package), Path(ctx.runs_dir),
                                                            Path(ctx.mount_cal))  # fmt: skip
            except ToolFailure as e:  # optional capability: the core outputs stay usable, the failure is reviewed
                out.missing_capabilities.append(MissingCapability(capability="mount_orientation", reason=str(e),
                                                                  unblock="check the mount calibration"))  # fmt: skip
                out.review_reasons.append(f"mount orientation failed: {e}")
        summ = ali / "alignment_summary.json"
        if summ.is_file():
            s = json.loads(summ.read_text())
            out.details["alignment"] = {k: s.get(k) for k in ("lengths_m", "length_note", "grade", "grade_reasons")}


def _which() -> set[str]:
    import shutil

    return {b for b in ("ffprobe", "ffmpeg") if shutil.which(b)}


# ============================================================================ 6 Road Damage
class RoadDamageAgent(VisualAgent):
    spec = AgentSpec(
        agent_id="road_damage",
        number=6,
        name="Road Damage Agent",
        version=V,
        role="Runs the registered road-damage detector over the survey video frames.",
        capabilities=[
            Capability(
                name="damage_detection", description="potholes and cracks in video frames", tools=["detect_damage"]
            )
        ],  # fmt: skip
        inputs=[PKG, ING, _in("damage_model", InputKind.damage_model, "registered damage model directory")],
        outputs=[
            OutputSpec(
                name="damage_detection_run",
                kind="run_directory",
                contracts=["VisualDetection"],
                description="M06 detections with frame evidence",
            )
        ],  # fmt: skip
        allowed_tools=["detect_damage"],
        requires=["sensor_fusion"],
        resources=ResourceRequirements(gpu="optional", peak_ram_basis=NOT_MEASURED_DET),
        validation_evidence="public_dataset",
        validation_ref="docs/DAMAGE.md (RDD2022 test set; provisional targets not met)",
        reuses="M06 damage registry",
        never=["treat zero detections as evidence that the road is undamaged", "pick a model on its own"],
    )

    def run(self, ctx, tools, out):
        model = Path(ctx.damage_model_dir)
        d = tools.call("detect_damage", Path(ctx.package), ctx.artefacts["ingest_run"], model, Path(ctx.runs_dir),
                       ctx.params.get("device:damage_detection", "cpu"))  # fmt: skip
        rj = json.loads((d / "run.json").read_text()) if (d / "run.json").is_file() else {}
        out.details["device"] = (rj.get("parameters") or {}).get("device", "cpu")
        out.outputs["damage_detection_run"] = d
        n = len(_lines(d / "detections.jsonl"))
        card = json.loads((model / "model_card.json").read_text())
        out.details |= {"detections": n, "model_id": card.get("model_id"), "model_status": card.get("status")}
        if n:
            out.review_reasons.append(
                f"{n} detections from model {card.get('model_id')} (status '{card.get('status')}'): not validated on "
                "MARGATLAS footage; an engineer must review them"
            )
        else:
            out.details["note"] = "no detections; absence of detections is not evidence of an undamaged road"


# ============================================================================ 7 Infrastructure Asset
class InfrastructureAssetAgent(VisualAgent):
    spec = AgentSpec(
        agent_id="infrastructure_asset",
        number=7,
        name="Infrastructure Asset Agent",
        version=V,
        role="Runs the registered roadside-asset detector; reports support level per category.",
        capabilities=[
            Capability(
                name="asset_detection",
                description="roadside assets and pedestrian facilities",
                tools=["observe_assets"],
            )
        ],  # fmt: skip
        inputs=[PKG, ING, _in("asset_model", InputKind.asset_model, "registered asset model directory")],
        outputs=[
            OutputSpec(
                name="asset_detection_run",
                kind="run_directory",
                contracts=["VisualDetection", "AssetObservation"],
                description="M07 observations",
            )
        ],  # fmt: skip
        allowed_tools=["observe_assets"],
        requires=["sensor_fusion"],
        resources=ResourceRequirements(gpu="optional", peak_ram_basis="not measured: no asset model exists yet"),
        validation_evidence="none",
        reuses="M07 asset pipeline",
        never=["infer that an asset is absent", "treat an unvalidated category as validated"],
    )

    def run(self, ctx, tools, out):
        model = Path(ctx.asset_model_dir)
        d = tools.call("observe_assets", Path(ctx.package), ctx.artefacts["ingest_run"], model, Path(ctx.runs_dir))
        out.outputs["asset_detection_run"] = d
        n = len(_lines(d / "visual_detections.jsonl"))
        card = json.loads((model / "model_card.json").read_text())
        validated = card.get("validated_classes") or []
        out.details |= {"detections": n, "model_id": card.get("model_id"), "validated_classes": validated}
        if n:
            out.review_reasons.append(
                f"{n} asset detections; validated classes: {', '.join(validated) or 'none'}; engineer review needed"
            )


# ============================================================================ 2 Computer Vision
class ComputerVisionAgent(VisualAgent):
    spec = AgentSpec(
        agent_id="computer_vision",
        number=2,
        name="Computer Vision Agent",
        version=V,
        role="Associates detections across video frames into object tracks with the calibrated camera model, and "
        "separates same-object duplicates; uncertain cross-track links are deferred to geolocation.",
        capabilities=[
            Capability(name="multi_frame_tracking", description="two-stage Hungarian tracking", tools=["track_objects"])
        ],  # fmt: skip
        inputs=[
            PKG,
            ING,
            ALI,
            DEV,
            MNT,
            _in("damage_detection_run", InputKind.run, "damage detections", required=False),
            _in("asset_detection_run", InputKind.run, "asset detections", required=False),
        ],  # fmt: skip
        outputs=[
            OutputSpec(
                name="tracking_run",
                kind="run_directory",
                contracts=["ObjectTrack", "CrossTrackCandidate"],
                description="M09 tracks and association log",
            )
        ],  # fmt: skip
        allowed_tools=["track_objects"],
        requires=["sensor_fusion"],
        after=["road_damage", "infrastructure_asset"],
        resources=ResourceRequirements(peak_ram_basis=NOT_MEASURED),
        validation_evidence="synthetic_only",
        validation_ref="docs/TRACKING.md (synthetic ground truth)",
        reuses="M09 tracking",
        never=["merge uncertain cross-track links"],
    )

    def _det_runs(self, ctx) -> list[Path]:
        return [ctx.artefacts[k] for k in ("damage_detection_run", "asset_detection_run") if k in ctx.artefacts]

    def extra_readiness(self, ctx):
        from ..backend.pipeline import _count_detections

        runs = self._det_runs(ctx)
        if not runs:
            notes = [self._producer_note(ctx, k)[0] for k in ("damage_detection_run", "asset_detection_run")]
            return [MissingInput(name="detection_runs", reason="; ".join(notes),
                                 unblock="configure a damage or asset model so a detector can run")], [], None  # fmt: skip
        if sum(_count_detections(r) for r in runs) == 0:
            return [], [], "detection ran but produced no detections"
        return [], [], None

    def run(self, ctx, tools, out):
        trk = tools.call("track_objects", Path(ctx.package), ctx.artefacts["ingest_run"], ctx.artefacts["alignment_run"],
                         Path(ctx.device_cal), Path(ctx.mount_cal), self._det_runs(ctx), Path(ctx.runs_dir))  # fmt: skip
        out.outputs["tracking_run"] = trk
        tracks = _lines(trk / "object_tracks.jsonl")
        out.details["tracks"] = {"total": len(tracks),
                                 "confirmed": sum(t.get("track_state") == "confirmed" for t in tracks)}  # fmt: skip


# ============================================================================ 3 Road Geometry
class RoadGeometryAgent(VisualAgent):
    spec = AgentSpec(
        agent_id="road_geometry",
        number=3,
        name="Road Geometry Agent",
        version=V,
        role="Measures carriageway width and narrow sections from calibrated camera geometry; reports road length "
        "and chainage from the alignment. Unmeasurable sections stay null with a rejection code.",
        capabilities=[
            Capability(name="carriageway_width", description="IPM width with uncertainty", tools=["measure_width"])
        ],  # fmt: skip
        inputs=[PKG, ING, ALI, _in("orientation_run", InputKind.run, "M05 orientation run"), DEV, MNT],
        outputs=[
            OutputSpec(
                name="width_run",
                kind="run_directory",
                contracts=["WidthSample", "NarrowRoadSection"],
                description="M08 width samples, profile and narrow sections",
            )
        ],  # fmt: skip
        allowed_tools=["measure_width"],
        requires=["sensor_fusion"],
        resources=ResourceRequirements(peak_ram_basis=NOT_MEASURED),
        validation_evidence="synthetic_only",
        validation_ref="docs/WIDTH.md, docs/WIDTH_VALIDATION.md (synthetic renders)",
        reuses="M08 width",
        never=["produce a width without a calibrated camera height", "use relative depth as a metric source"],
    )

    def run(self, ctx, tools, out):
        a = ctx.artefacts
        w = tools.call("measure_width", Path(ctx.package), a["ingest_run"], a["alignment_run"], Path(ctx.device_cal),
                       Path(ctx.mount_cal), Path(ctx.runs_dir), a["orientation_run"])  # fmt: skip
        out.outputs["width_run"] = w
        ws = _lines(w / "width_samples.jsonl")
        out.details["width_samples"] = {"total": len(ws), "measured": sum(x.get("width_m") is not None for x in ws)}
        out.details["narrow_sections"] = len(_lines(w / "narrow_sections.jsonl"))


# ============================================================================ 5 Geospatial Intelligence
class GeospatialIntelligenceAgent(VisualAgent):
    spec = AgentSpec(
        agent_id="geospatial_intelligence",
        number=5,
        name="Geospatial Intelligence Agent",
        version=V,
        role="Places tracked objects on the map from the camera ray (not the phone's own position), with covariance, "
        "chainage and side of road; resolves spatial duplicates. Objects without a usable range stay unresolved.",
        capabilities=[
            Capability(
                name="object_geolocation", description="correlated-GLS multi-frame positions", tools=["locate_objects"]
            )
        ],  # fmt: skip
        inputs=[
            PKG,
            ING,
            ALI,
            _in("tracking_run", InputKind.run, "M09 tracking run"),
            DEV,
            MNT,
            _in("orientation_run", InputKind.run, "M05 orientation run", required=False),
        ],  # fmt: skip
        outputs=[
            OutputSpec(
                name="positioning_run",
                kind="run_directory",
                contracts=["ObjectLocation", "DuplicateResolution"],
                description="M10 object locations",
            )
        ],  # fmt: skip
        allowed_tools=["locate_objects"],
        requires=["computer_vision", "sensor_fusion"],
        resources=ResourceRequirements(peak_ram_basis=NOT_MEASURED),
        validation_evidence="synthetic_only",
        validation_ref="docs/POSITIONING.md (synthetic ground truth)",
        reuses="M10 positioning",
        never=["use the phone's GNSS position as an object's position"],
    )

    def run(self, ctx, tools, out):
        a = ctx.artefacts
        p = tools.call("locate_objects", Path(ctx.package), a["ingest_run"], a["alignment_run"], Path(ctx.device_cal),
                       Path(ctx.mount_cal), a["tracking_run"], Path(ctx.runs_dir), a.get("orientation_run"))  # fmt: skip
        out.outputs["positioning_run"] = p
        locs = _lines(p / "object_locations.jsonl")
        out.details["object_locations"] = len(locs)


# ============================================================================ 10 Road Condition Analysis
class RoadConditionAnalysisAgent(BaseAgent):
    spec = AgentSpec(
        agent_id="road_condition_analysis",
        number=10,
        name="Road Condition Analysis Agent",
        version=V,
        role="Analyses road-surface vibration from the IMU and fuses vibration, camera and width evidence into "
        "hazard records, naming the evidence that was not available.",
        capabilities=[
            Capability(
                name="vibration_analysis",
                description="M11 motion events",
                tools=["motion_survey"],
                inputs=["package", "alignment_run"],
                outputs=["motion_run"],
            ),
            Capability(
                name="hazard_evidence_fusion",
                description="M12 multimodal fusion",
                tools=["fuse_hazards"],
                inputs=["package", "alignment_run"],
                outputs=["hazards_run"],
            ),
        ],  # fmt: skip
        inputs=[
            PKG,
            ALI,
            _in("mount_cal", InputKind.mount_calibration, "mount calibration", False, "MountCalibration"),
            _in("width_run", InputKind.run, "M08 width run", required=False),
            _in("positioning_run", InputKind.run, "M10 positioning run", required=False),
            _in("motion_run", InputKind.run, "M11 motion run (task mode: fusion)", required=False),
        ],  # fmt: skip
        outputs=[
            OutputSpec(name="motion_run", kind="run_directory", contracts=["MotionEvent"], description="M11 run"),
            OutputSpec(name="hazards_run", kind="run_directory", contracts=["HazardRecord"], description="M12 run"),
        ],
        allowed_tools=["motion_survey", "fuse_hazards"],
        requires=["sensor_fusion"],
        after=["road_geometry", "geospatial_intelligence"],
        resources=ResourceRequirements(peak_ram_basis=NOT_MEASURED),
        validation_evidence="synthetic_only",
        validation_ref="docs/MOTION.md, docs/HAZARD_FUSION.md (synthetic)",
        reuses="M11 motion, M12 hazard fusion",
        never=["treat missing vibration as evidence of a good road"],
    )

    def extra_readiness(self, ctx):
        caps = []
        if self.current_capability == "vibration_analysis":
            return [], [], None
        if self.current_capability and "motion_run" not in ctx.artefacts:
            caps.append(_cap_missing(ctx, self, "motion_run", "hazard_evidence_fusion.vibration_evidence"))
        if "width_run" not in ctx.artefacts:
            caps.append(_cap_missing(ctx, self, "width_run", "hazard_evidence_fusion.width_evidence"))
        if "positioning_run" not in ctx.artefacts:
            caps.append(_cap_missing(ctx, self, "positioning_run", "hazard_evidence_fusion.camera_evidence"))
        return [], caps, None

    def run(self, ctx, tools, out):
        a = ctx.artefacts
        cap = self.current_capability
        mot = a.get("motion_run")
        if cap in (None, "vibration_analysis"):
            mot = tools.call("motion_survey", Path(ctx.package), a["alignment_run"], Path(ctx.runs_dir),
                             Path(ctx.mount_cal) if ctx.mount_cal else None)  # fmt: skip
            out.outputs["motion_run"] = mot
            out.details["motion_events"] = len(_lines(mot / "motion_events.jsonl"))
            if cap:
                return
        hz = tools.call("fuse_hazards", Path(ctx.package), a["alignment_run"], Path(ctx.runs_dir),
                        a.get("positioning_run"), mot, a.get("width_run"))  # fmt: skip
        out.outputs["hazards_run"] = hz
        out.details["hazard_records"] = len(_lines(hz / "hazard_records.jsonl"))


# ============================================================================ 12 Maintenance Planning
class MaintenancePlanningAgent(BaseAgent):
    spec = AgentSpec(
        agent_id="maintenance_planning",
        number=12,
        name="Maintenance Planning Agent",
        version=V,
        role="Applies the documented M13 rules: severity, inspection priority and intervention recommendations, "
        "every recommendation pending engineer approval.",
        capabilities=[
            Capability(name="priorities_and_recommendations", description="M13 rule table", tools=["assess_hazards"])
        ],  # fmt: skip
        inputs=[
            PKG,
            _in("hazards_run", InputKind.run, "M12 hazards run"),
            _in("device_cal", InputKind.device_calibration, "camera intrinsics", False, "DeviceCalibration"),
            _in("review_events", InputKind.review_events, "engineer ReviewEvents", required=False),
        ],  # fmt: skip
        outputs=[
            OutputSpec(
                name="assessment_run",
                kind="run_directory",
                contracts=["HazardAssessment", "SegmentCondition", "InterventionRecommendation"],
                description="M13 assessments and recommendations",
            )
        ],  # fmt: skip
        allowed_tools=["assess_hazards"],
        requires=["road_condition_analysis"],
        resources=ResourceRequirements(peak_ram_basis=NOT_MEASURED),
        validation_evidence="synthetic_only",
        validation_ref="docs/ASSESSMENT.md, docs/ASSESSMENT_RULES.md (rules not field-validated)",
        reuses="M13 assessment",
        never=["approve a recommendation", "claim crash probability"],
    )

    def run(self, ctx, tools, out):
        d = tools.call("assess_hazards", Path(ctx.package), ctx.artefacts["hazards_run"], Path(ctx.runs_dir),
                       Path(ctx.device_cal) if ctx.device_cal else None,
                       Path(ctx.review_events) if ctx.review_events else None)  # fmt: skip
        out.outputs["assessment_run"] = d
        recs = _lines(d / "recommendations.jsonl")
        ass = _lines(d / "hazard_assessments.jsonl")
        pr: dict[str, int] = {}
        for a in ass:
            k = str(a.get("inspection_priority_level") or "unknown")
            pr[k] = pr.get(k, 0) + 1
        out.details |= {"recommendations": len(recs), "assessments": len(ass), "priorities": dict(sorted(pr.items()))}
        if recs:
            out.review_reasons.append(f"{len(recs)} intervention recommendations pending engineer approval")


# ============================================================================ 8 Evidence Verification
PRODUCERS = ["sensor_fusion", "road_damage", "infrastructure_asset", "computer_vision", "road_geometry",
             "geospatial_intelligence", "road_condition_analysis", "maintenance_planning"]  # fmt: skip


class EvidenceVerificationAgent(BaseAgent):
    spec = AgentSpec(
        agent_id="evidence_verification",
        number=8,
        name="Evidence Verification Agent",
        version=V,
        role="Re-validates the survey package (checksums, contracts), every record file produced for the survey and "
        "every evidence reference (the file exists inside the package and its SHA-256 matches).",
        capabilities=[
            Capability(name="package_integrity", description="M01 validator", tools=["validate_package"]),
            Capability(name="record_contracts", description="contract validation of records", tools=["verify_records"]),
            Capability(name="evidence_references", description="evidence files resolve", tools=["verify_evidence"]),
            Capability(
                name="hazard_verification",
                description="M24 per-hazard evidence classification and verdict",
                tools=["verify_hazards"],
                optional=True,
                inputs=["package", "hazards_run"],
                outputs=["verification_run"],
            ),
        ],  # fmt: skip
        inputs=[PKG, _in("hazards_run", InputKind.run, "M12 hazards run (hazard verification)", required=False)],
        outputs=[
            OutputSpec(name="verification", kind="summary", description="integrity findings"),
            OutputSpec(
                name="verification_run",
                kind="run_directory",
                contracts=["VerificationRecord"],
                description="M24 verification records",
            ),
        ],  # fmt: skip
        allowed_tools=["validate_package", "verify_records", "verify_evidence", "verify_hazards"],
        after=PRODUCERS,
        resources=ResourceRequirements(peak_ram_basis="not measured; streams files, hashes each evidence file once"),
        validation_evidence="synthetic_only",
        validation_ref="processing/tests/test_agents.py (tampered and missing evidence cases)",
        reuses="M01 package validator and record validator",
        never=["repair or modify evidence", "drop a record that fails validation"],
    )

    def run(self, ctx, tools, out):
        if self.current_capability == "hazard_verification":
            a = ctx.artefacts
            d = tools.call("verify_hazards", Path(ctx.package), a["hazards_run"], Path(ctx.runs_dir),
                           {k: a.get(k) for k in ("tracking_run", "positioning_run", "motion_run", "width_run",
                                                  "assessment_run", "damage_detection_run", "asset_detection_run")},
                           ctx.device_cal, ctx.mount_cal, ctx.review_events)  # fmt: skip
            out.outputs["verification_run"] = d
            summ = json.loads((d / "verification_summary.json").read_text())
            out.details = summ
            esc = summ["decisions"].get("escalated_for_review", 0)
            if esc:
                out.review_reasons.append(f"{esc} hazards escalated for engineer review (conflicting or insufficient)")
            return
        pkg = tools.call("validate_package", Path(ctx.package))
        runs = _run_dirs(ctx)
        recs = tools.call("verify_records", runs)
        ev = tools.call("verify_evidence", Path(ctx.package), runs)
        out.details |= {"package": pkg, "records": recs, "evidence": ev, "runs_checked": sorted(p.name for p in runs)}
        out.outputs["verification"] = "package valid" if pkg["valid"] else "package INVALID"
        if not pkg["valid"]:
            out.review_reasons.append("survey package does not validate: " + "; ".join(pkg["errors"][:3]))
        if recs["issue_count"]:
            out.review_reasons.append(f"{recs['issue_count']} record contract issues in the outputs")
        for k, label in (("missing_files", "missing"), ("outside_package", "outside the package"),
                         ("sha256_mismatch", "with a SHA-256 mismatch")):  # fmt: skip
            if ev[k]:
                out.review_reasons.append(f"evidence files {label}: {', '.join(ev[k][:3])}")
        out.confidence_unavailable_reason = "integrity check: no measured values"


# ============================================================================ 9 Uncertainty Assessment
class UncertaintyAssessmentAgent(BaseAgent):
    spec = AgentSpec(
        agent_id="uncertainty_assessment",
        number=9,
        name="Uncertainty Assessment Agent",
        version=V,
        role="Collects the uncertainty stored with every produced value (distribution per field), the values left "
        "null with a reason, and the caution flags (unvalidated model, unverified scale, nominal intrinsics...).",
        capabilities=[
            Capability(
                name="uncertainty_summary", description="read-only scan of records", tools=["summarise_uncertainty"]
            )
        ],  # fmt: skip
        inputs=[],
        outputs=[OutputSpec(name="uncertainty", kind="summary", description="ConfidenceMetadata over all outputs")],
        allowed_tools=["summarise_uncertainty"],
        after=PRODUCERS,
        resources=ResourceRequirements(peak_ram_basis="not measured; streams record files"),
        validation_evidence="synthetic_only",
        validation_ref="processing/tests/test_agents.py",
        reuses="uncertainty fields of the M01 contracts",
        never=["estimate or tighten an uncertainty", "fill a null value"],
    )

    def applicable(self, ctx):
        return None if _run_dirs(ctx) else "no engine outputs to assess"

    def run(self, ctx, tools, out):
        from .inspect import CAUTION_FLAGS

        meta: ConfidenceMetadata = tools.call("summarise_uncertainty", _run_dirs(ctx), "synthetic_only")
        statuses = set(meta.data_status)
        label = "synthetic_only" if DataStatus.synthetic in statuses or not statuses else "none"
        out.confidence = meta.model_copy(update={"validation_evidence": label})
        out.outputs["uncertainty"] = f"{len(meta.uncertainty)} uncertainty fields summarised"
        flagged = {f: n for f, n in meta.quality_flags.items() if f in CAUTION_FLAGS}
        out.details |= {"caution_flags": flagged, "null_values": sum(meta.null_values.values())}
        for f, n in sorted(flagged.items()):
            out.review_reasons.append(f"{n} records flagged {f}")


# ============================================================================ 11 Historical Monitoring
class HistoricalMonitoringAgent(BaseAgent):
    spec = AgentSpec(
        agent_id="historical_monitoring",
        number=11,
        name="Historical Monitoring Agent",
        version=V,
        role="Finds earlier surveys of the same road and compares them conservatively on the earlier survey's "
        "chainage: new, recurring, ambiguous and 'potentially repaired' records; never a repair, never a forecast.",
        capabilities=[
            Capability(name="candidate_search", description="surveys of the same road", tools=["history_candidates"]),
            Capability(name="survey_comparison", description="M17 comparison", tools=["compare_surveys"]),
        ],
        inputs=[SESSION, USER, SURVEY],
        outputs=[OutputSpec(name="comparison", kind="summary", description="M17 comparison summary")],
        allowed_tools=["history_candidates", "compare_surveys"],
        resources=DB_RES,
        validation_evidence="synthetic_only",
        validation_ref="docs/HISTORY.md (synthetic repeat surveys)",
        reuses="M17 history",
        never=["declare a repair", "forecast deterioration"],
    )

    def run(self, ctx, tools, out):
        from ..backend.models import Survey

        cands = tools.call("history_candidates", ctx.session, ctx.user, ctx.survey_id)
        usable = [c for c in cands if c["alignment_status"] in ("aligned", "partial")]
        out.details["candidates"] = cands
        if not usable:
            raise Skip("no earlier visible survey of the same road with an overlapping alignment")
        me = ctx.session.get(Survey, ctx.survey_id)

        def cap(sv):
            return (sv.manifest or {}).get("capture", {}).get("started_utc")

        def earlier(sv) -> bool:  # the M17 rule (history.compare.order_chronologically): capture time, else upload
            a, b = cap(sv), cap(me)
            if a and b and a != b:
                return a < b
            return sv.uploaded_at < me.uploaded_at

        rows = {c["survey_id"]: ctx.session.get(Survey, c["survey_id"]) for c in usable}
        prior = [c for c in usable if earlier(rows[c["survey_id"]])]
        if not prior:
            raise Skip("this is the earliest visible survey of its road: nothing earlier to compare with")
        ref = max(prior, key=lambda c: (cap(rows[c["survey_id"]]) or "", rows[c["survey_id"]].uploaded_at))
        res = tools.call("compare_surveys", ctx.session, ref["survey_id"], ctx.survey_id)
        summ = {k: v["summary"] for k, v in res["layers"].items()}
        out.details |= {"reference_survey_id": ref["survey_id"], "alignment": res["alignment"], "summary": summ}
        out.outputs["comparison"] = f"compared with {ref['survey_id']}"
        rep = sum(s.get("potentially_repaired", 0) for s in summ.values())
        amb = sum(s.get("ambiguous_no_unique_match", 0) for s in summ.values())
        if rep:
            out.review_reasons.append(f"{rep} records 'potentially repaired': site verification required")
        if amb:
            out.review_reasons.append(f"{amb} records without a unique match: engineer decision needed")
        out.confidence = ConfidenceMetadata(
            data_status=sorted(
                {
                    DataStatus(x)
                    for x in (res["reference"]["data_status"], res["compared"]["data_status"])
                    if x in DataStatus._value2member_map_
                }
            ),  # fmt: skip
            validation_evidence="synthetic_only",
            notes=[res["note"]],
        )


# ============================================================================ 13 Report Generation
class ReportGenerationAgent(BaseAgent):
    spec = AgentSpec(
        agent_id="report_generation",
        number=13,
        name="Report Generation Agent",
        version=V,
        role="Produces GIS exports and HTML / PDF reports from one database snapshot with a record fingerprint; "
        "imagery is redacted; every export is audited. Reports are drafts until an engineer signs them off.",
        capabilities=[Capability(name="gis_and_reports", description="M16 exports", tools=["export_survey"])],
        inputs=[SESSION, USER, SURVEY],
        outputs=[OutputSpec(name="exports", kind="report", description="export files")],
        allowed_tools=["export_survey"],
        resources=DB_RES,
        validation_evidence="synthetic_only",
        validation_ref="docs/EXPORTS.md (exports checked against the database, synthetic surveys)",
        reuses="M16 exports",
        never=["mark a report final", "include unredacted imagery for a role without evidence permission"],
    )

    def extra_readiness(self, ctx):
        import importlib.util

        from .adapters import FORMAT_MODULES

        missing, caps = [], []
        if ctx.export_dir is None:
            missing.append(MissingInput(name="export_dir", reason="no export directory configured",
                                        unblock="choose where the exports are written"))  # fmt: skip
        bad = [f for f in ctx.export_formats if f not in FORMAT_MODULES]
        if bad:
            missing.append(MissingInput(name="export_formats", reason=f"unknown formats {bad}",
                                        unblock="use geojson, kml, kmz, html or pdf"))  # fmt: skip
        for f in ctx.export_formats:
            lack = [m for m in FORMAT_MODULES.get(f, []) if importlib.util.find_spec(m) is None]
            if lack:
                caps.append(MissingCapability(capability=f"export_{f}", reason=f"not installed: {', '.join(lack)}",
                                              unblock="uv sync --extra reports"))  # fmt: skip
        return missing, caps, None

    def run(self, ctx, tools, out):
        skip = {c.capability.removeprefix("export_") for c in out.missing_capabilities}
        made = []
        for f in ctx.export_formats:
            if f in skip:
                continue
            p = tools.call("export_survey", ctx.session, ctx.user, ctx.survey_id, f, ctx.package_dir_in_store,
                           Path(ctx.export_dir))  # fmt: skip
            out.outputs[f"export_{f}"] = p
            made.append(p.name)
        if not made:
            raise Skip("no requested export format is available on this machine")
        out.details["files"] = made
        out.review_reasons.append("exports are drafts: an engineer must check and sign them off before issue")
        out.confidence_unavailable_reason = "exports copy stored records; see the records' own uncertainty"


# ============================================================================ 14 AI Government CoWorker
class GovernmentCoWorkerAgent(BaseAgent):
    spec = AgentSpec(
        agent_id="government_coworker",
        number=14,
        name="AI Government CoWorker",
        version=V,
        role="The existing M20 CoWorker, registered as an agent: answers an engineer's question with allow-listed "
        "read-only tools, citations and a grounding check. It cannot approve or change anything.",
        capabilities=[
            Capability(name="grounded_answers", description="M20 question answering", tools=["coworker_ask"])
        ],  # fmt: skip
        inputs=[SESSION, USER, _in("question", InputKind.question, "the engineer's question", required=False)],
        outputs=[OutputSpec(name="answer", kind="answer", description="templated answer with [Cn] citations")],
        allowed_tools=["coworker_ask"],
        resources=ResourceRequirements(
            database=True,
            peak_ram_basis="not measured; the optional local model (Ollama qwen3:8b, CPU) runs in its own process",
        ),
        validation_evidence="synthetic_only",
        validation_ref="docs/COWORKER.md (designed and held-out question sets, synthetic records)",
        reuses="M20 CoWorker (margatlas.coworker.service.ask)",
        never=["approve, reject or edit records", "state a value that is not in the records"],
    )

    def applicable(self, ctx):
        return None if (ctx.question or "").strip() else "no question asked"

    def run(self, ctx, tools, out):
        res = tools.call("coworker_ask", ctx.session, ctx.user, ctx.question, ctx.survey_id, ctx.coworker_interpreter)
        out.details = {k: res.get(k) for k in ("question", "refused", "answer_markdown", "citations", "tool_call",
                                                "interpretation", "clarification_needed", "empty_reason",
                                                "grounded_values")}  # fmt: skip
        out.outputs["answer"] = "refused" if res["refused"] else f"{len(res['citations'])} citations"
        if "withheld" in (res.get("answer_markdown") or ""):
            out.review_reasons.append("answer withheld: it could not be verified against the records")
        out.confidence = ConfidenceMetadata(
            data_status=sorted(DataStatus(x) for x in res.get("data_status", []) if x in DataStatus._value2member_map_),
            validation_evidence="synthetic_only",
            notes=list(res.get("uncertainty_notes") or []),
        )


SPECIALISTS: list[type[BaseAgent]] = [
    ComputerVisionAgent,
    RoadGeometryAgent,
    SensorFusionAgent,
    GeospatialIntelligenceAgent,
    RoadDamageAgent,
    InfrastructureAssetAgent,
    EvidenceVerificationAgent,
    UncertaintyAssessmentAgent,
    RoadConditionAnalysisAgent,
    HistoricalMonitoringAgent,
    MaintenancePlanningAgent,
    ReportGenerationAgent,
    GovernmentCoWorkerAgent,
]
