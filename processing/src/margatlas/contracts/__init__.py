"""Versioned data contracts shared by mobile capture, processing, backend and frontend.

The Pydantic models are the source of truth; portable JSON Schema files in ``schemas/`` are generated
from them (``margatlas schemas export``) and checked for drift in CI.
"""

from __future__ import annotations

import json
from pathlib import Path

from .agents import AgentAvailability, AgentResult, AgentSpec, AgentTask, ReadinessReport
from .alignment import AlignedGnssSample, AlignmentSummary
from .assessment import HazardAssessment, InterventionRecommendation, SegmentCondition
from .calibration import IntrinsicsReport, MountCalibration
from .capture import (
    CameraFrameTimestamp,
    DeviceCalibration,
    FramePTS,
    GNSSSample,
    IMUSample,
    SessionEvent,
    SurveyManifest,
    VideoSegment,
)
from .common import CONTRACT_VERSION, EvidenceReference, Provenance, Uncertainty
from .derived import (
    AssetObservation,
    HazardRecord,
    PoseEstimate,
    ReviewEvent,
    RoadSegment,
    RunRecord,
    VisualDetection,
    WidthSample,
)
from .fusion import DefectObservation
from .ingest import ClockModel, FrameAssociation, FrameQuality, SurveyQualityReport, SyncEstimate
from .messaging import AgentMessage, SharedRecord
from .motion import MotionEvent
from .orchestration import ExecutionPlan, SurveyInspection, SurveyResult, TaskRecord
from .positioning import DuplicateResolution, ObjectLocation, ObjectReference
from .tracking import CrossTrackCandidate, ObjectTrack
from .verification import VerificationRecord
from .width import NarrowRoadSection, WidthReference

CONTRACTS = {
    m.__name__: m
    for m in (
        SurveyManifest,
        DeviceCalibration,
        VideoSegment,
        FramePTS,
        CameraFrameTimestamp,
        GNSSSample,
        IMUSample,
        SessionEvent,
        PoseEstimate,
        RoadSegment,
        WidthSample,
        VisualDetection,
        AssetObservation,
        HazardRecord,
        EvidenceReference,
        Uncertainty,
        Provenance,
        ReviewEvent,
        RunRecord,
        SyncEstimate,
        ClockModel,
        FrameAssociation,
        FrameQuality,
        SurveyQualityReport,
        AlignedGnssSample,
        AlignmentSummary,
        IntrinsicsReport,
        MountCalibration,
        DefectObservation,
        NarrowRoadSection,
        WidthReference,
        ObjectTrack,
        CrossTrackCandidate,
        ObjectLocation,
        DuplicateResolution,
        ObjectReference,
        MotionEvent,
        HazardAssessment,
        SegmentCondition,
        InterventionRecommendation,
        AgentSpec,
        AgentTask,
        ReadinessReport,
        AgentResult,
        AgentAvailability,
        SurveyInspection,
        ExecutionPlan,
        TaskRecord,
        SurveyResult,
        AgentMessage,
        SharedRecord,
        VerificationRecord,
    )
}

# Primary-key field of every record contract exchanged as JSON Lines.
ID_FIELDS = {
    "PoseEstimate": "pose_id",
    "RoadSegment": "road_segment_id",
    "WidthSample": "width_sample_id",
    "VisualDetection": "detection_id",
    "AssetObservation": "asset_observation_id",
    "HazardRecord": "hazard_id",
    "ReviewEvent": "review_event_id",
    "DefectObservation": "defect_observation_id",
    "NarrowRoadSection": "narrow_section_id",
    "WidthReference": "width_reference_id",
    "ObjectTrack": "object_track_id",
    "CrossTrackCandidate": "cross_track_candidate_id",
    "ObjectLocation": "object_location_id",
    "DuplicateResolution": "duplicate_resolution_id",
    "ObjectReference": "object_reference_id",
    "MotionEvent": "motion_event_id",
    "HazardAssessment": "hazard_assessment_id",
    "SegmentCondition": "segment_condition_id",
    "InterventionRecommendation": "recommendation_id",
    "VerificationRecord": "verification_id",
}


def schema_filename(name: str) -> str:
    return f"{name}.v{CONTRACT_VERSION}.schema.json"


def json_schema(name: str) -> dict:
    s = CONTRACTS[name].model_json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://margatlas.local/schemas/{schema_filename(name)}",
        **s,
    }


def export_schemas(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name in sorted(CONTRACTS):
        p = out_dir / schema_filename(name)
        p.write_text(json.dumps(json_schema(name), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(p)
    return written
