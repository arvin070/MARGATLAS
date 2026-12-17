"""Unit tests for contract rules: IDs, time, units, coordinates, evidence, lineage, review."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from margatlas.contracts import CONTRACTS, ID_FIELDS
from margatlas.contracts.capture import (
    CameraIntrinsics,
    FramePTS,
    GNSSSample,
    IMUSample,
    Mount,
    PtsMapping,
)
from margatlas.contracts.common import (
    ID_PATTERN,
    EvidenceReference,
    Provenance,
    Uncertainty,
    derived_id,
    new_id,
)
from margatlas.contracts.derived import HazardRecord, PoseEstimate, ReviewEvent, VisualDetection

RUN = "run_5YNTHET1C00000000000000000"
SVY = derived_id("svy", RUN, "t")
T_UTC = "2026-01-15T05:00:00Z"


def prov(**kw):
    base = dict(
        data_status="synthetic",
        producer_module="test",
        producer_version="0",
        algorithm="a",
        run_id=RUN,
        created_utc=T_UTC,
    )
    return {**base, **kw}


def evd(**kw):
    base = dict(
        evidence_id=derived_id("evd", RUN, 1),
        kind="gnss_window",
        survey_id=SVY,
        path="gnss.csv",
        t_mono_start_ns=10,
        t_mono_end_ns=20,
    )
    return {**base, **kw}


def unc(unit="m", value=3.0):
    return dict(value=value, unit=unit, kind="std_dev", confidence_level=0.68, method="test")


def pose(**kw):
    base = dict(
        pose_id=derived_id("pose", RUN, 1),
        survey_id=SVY,
        t_mono_ns=15,
        position={"type": "Point", "coordinates": [80.2, 13.0]},
        local_crs_epsg=32644,
        easting_m=1.0,
        northing_m=2.0,
        horizontal_uncertainty=unc(),
        source="gnss_only",
        provenance=prov(),
        quality_flags=["SYNTHETIC_INPUT"],
        evidence=[evd()],
    )
    return {**base, **kw}


# ---------------------------------------------------------------- IDs
def test_new_id_format_and_uniqueness():
    import re

    ids = {new_id("svy") for _ in range(1000)}
    assert len(ids) == 1000
    assert all(re.match(ID_PATTERN, i) for i in ids)


def test_new_id_time_ordered():
    assert new_id("run", t_ms=1000) < new_id("run", t_ms=2000)


def test_derived_id_deterministic_and_key_sensitive():
    assert derived_id("det", RUN, 1, "a") == derived_id("det", RUN, 1, "a")
    assert derived_id("det", RUN, 1, "a") != derived_id("det", RUN, 1, "b")
    assert derived_id("det", RUN, 1) != derived_id("det", "run_00000000000000000000000001", 1)


def test_unknown_prefix_rejected():
    with pytest.raises(ValueError):
        new_id("xyz")


def test_wrong_prefix_for_field_rejected():
    with pytest.raises(ValidationError, match="pose_"):
        PoseEstimate.model_validate(pose(pose_id=derived_id("det", RUN, 1)))


def test_id_with_ambiguous_crockford_chars_rejected():
    with pytest.raises(ValidationError):
        PoseEstimate.model_validate(pose(pose_id="pose_" + "I" * 26))


def test_every_record_contract_has_id_field():
    for name, field in ID_FIELDS.items():
        assert field in CONTRACTS[name].model_fields


# ---------------------------------------------------------------- time
def test_naive_datetime_rejected():
    with pytest.raises(ValidationError, match="timezone-aware"):
        Provenance.model_validate(prov(created_utc="2026-01-15T05:00:00"))


def test_non_utc_offset_rejected():
    with pytest.raises(ValidationError, match="UTC"):
        Provenance.model_validate(prov(created_utc="2026-01-15T10:30:00+05:30"))


def test_monotonic_must_be_integer_ns():
    with pytest.raises(ValidationError):
        PoseEstimate.model_validate(pose(t_mono_ns=15.5))
    with pytest.raises(ValidationError):
        PoseEstimate.model_validate(pose(t_mono_ns=-1))


def test_evidence_time_window_order():
    with pytest.raises(ValidationError, match="before"):
        EvidenceReference.model_validate(evd(t_mono_start_ns=30, t_mono_end_ns=20))


def test_gnss_utc_ms_vs_seconds_confusion():
    row = dict(
        t_mono_ns="1", utc_time_ms=str(1_768_451_400), lat_deg="13", lon_deg="80", provider="gps", is_mock="false"
    )
    with pytest.raises(ValidationError, match="utc_time_ms"):
        GNSSSample.model_validate(row)  # seconds since epoch, not ms
    row["utc_time_ms"] = str(1_768_451_400_000)
    assert GNSSSample.model_validate(row).utc_time_ms == 1_768_451_400_000


def test_frame_pts_time_needs_uncertainty():
    with pytest.raises(ValidationError, match="uncertainty"):
        FramePTS(segment_id=derived_id("vseg", RUN, 0), frame_index=0, pts_ns=0, t_mono_ns=5)


def test_pts_mapping_estimate_needs_uncertainty():
    with pytest.raises(ValidationError):
        PtsMapping(method="anchor_offset_estimate", t_mono_at_pts0_ns=100)
    assert PtsMapping(method="unknown").t_mono_at_pts0_ns is None


# ---------------------------------------------------------------- units
def test_uncertainty_unit_must_match_quantity():
    with pytest.raises(ValidationError, match="does not match"):
        PoseEstimate.model_validate(pose(horizontal_uncertainty=unc("deg")))


def test_gyro_in_degrees_rejected():
    with pytest.raises(ValidationError, match="rad/s"):
        IMUSample(t_mono_ns=1, sensor="gyroscope", x=45.0, y=0, z=0)
    IMUSample(t_mono_ns=1, sensor="gyroscope", x=0.8, y=0, z=0)


def test_accel_in_milli_g_rejected():
    with pytest.raises(ValidationError, match="m/s"):
        IMUSample(t_mono_ns=1, sensor="accelerometer", x=1000.0, y=0, z=0)


def test_mount_height_in_cm_rejected():
    base = dict(
        vehicle_class="two_wheeler",
        mount_type="clamp",
        secured_hands_free=True,
        camera_height_method="measured_tape",
        device_orientation="landscape",
        orientation_method="unknown",
    )
    with pytest.raises(ValidationError):
        Mount(**base, camera_height_m=110)
    assert Mount(**base, camera_height_m=1.1).camera_height_m == 1.1


def test_unknown_height_must_be_null():
    with pytest.raises(ValidationError, match="null"):
        Mount(
            vehicle_class="car",
            mount_type="x",
            secured_hands_free=True,
            camera_height_m=1.2,
            camera_height_method="unknown",
            device_orientation="landscape",
            orientation_method="unknown",
        )


def test_nan_rejected():
    with pytest.raises(ValidationError):
        Uncertainty(value=float("nan"), unit="m", kind="std_dev", confidence_level=0.68, method="x")


def test_intrinsics_principal_point_inside_image():
    with pytest.raises(ValidationError):
        CameraIntrinsics(width_px=100, height_px=100, fx_px=90, fy_px=90, cx_px=150, cy_px=50, source="nominal_fov")


# ---------------------------------------------------------------- coordinates
def test_lonlat_order_enforced_when_detectable():
    with pytest.raises(ValidationError, match=r"coordinates\.1"):
        PoseEstimate.model_validate(pose(position={"type": "Point", "coordinates": [13.0, 95.0]}))


def test_local_crs_must_be_utm():
    with pytest.raises(ValidationError, match="UTM"):
        PoseEstimate.model_validate(pose(local_crs_epsg=3857))


def test_gnss_latitude_range():
    with pytest.raises(ValidationError):
        GNSSSample(t_mono_ns=1, utc_time_ms=1_768_451_400_000, lat_deg=91, lon_deg=80, provider="gps", is_mock=False)


# ---------------------------------------------------------------- evidence & lineage
def test_missing_evidence_rejected():
    with pytest.raises(ValidationError, match="at least 1"):
        PoseEstimate.model_validate(pose(evidence=[]))


def test_frame_evidence_needs_frame_index():
    with pytest.raises(ValidationError, match="frame_index"):
        EvidenceReference.model_validate(evd(kind="video_frame", t_mono_start_ns=None, t_mono_end_ns=None))


def test_evidence_path_traversal_rejected():
    with pytest.raises(ValidationError):
        EvidenceReference.model_validate(evd(path="../secret.csv"))


def test_inferred_needs_algorithm_and_run():
    with pytest.raises(ValidationError, match="algorithm and run_id"):
        Provenance.model_validate(prov(data_status="inferred", run_id=None))


def test_human_verified_needs_review_event():
    with pytest.raises(ValidationError, match="ReviewEvent"):
        Provenance.model_validate(prov(data_status="human_verified"))


def test_synthetic_record_must_be_flagged():
    with pytest.raises(ValidationError, match="SYNTHETIC_INPUT"):
        PoseEstimate.model_validate(pose(quality_flags=[]))


def test_detection_requires_model_and_unvalidated_flag():
    model = dict(name="m", version="1", license="AGPL-3.0")
    base = dict(
        detection_id=derived_id("det", RUN, 1),
        survey_id=SVY,
        segment_id=derived_id("vseg", RUN, 0),
        frame_index=3,
        t_mono_ns=None,
        category="defect",
        class_label="pothole",
        bbox_px=(1, 1, 10, 10),
        score=0.7,
        evidence=[evd()],
    )
    with pytest.raises(ValidationError, match="name its model"):
        VisualDetection.model_validate({**base, "provenance": prov(data_status="inferred"), "quality_flags": []})
    with pytest.raises(ValidationError, match="MODEL_UNVALIDATED"):
        VisualDetection.model_validate(
            {**base, "provenance": prov(data_status="inferred", model=model), "quality_flags": []}
        )
    ok = VisualDetection.model_validate(
        {**base, "provenance": prov(data_status="inferred", model=model), "quality_flags": ["MODEL_UNVALIDATED"]}
    )
    assert ok.score == 0.7
    with pytest.raises(ValidationError, match="bbox"):
        VisualDetection.model_validate(
            {
                **base,
                "bbox_px": (10, 1, 5, 10),
                "provenance": prov(data_status="inferred", model=model),
                "quality_flags": ["MODEL_UNVALIDATED"],
            }
        )


def test_hazard_priority_must_be_explained():
    base = dict(
        hazard_id=derived_id("hzd", RUN, 1),
        survey_id=SVY,
        hazard_type="pothole",
        position=None,
        review_priority_score=60,
        review_priority_level="P2",
        source_record_ids=[derived_id("det", RUN, 1)],
        provenance=prov(),
        quality_flags=["SYNTHETIC_INPUT"],
        evidence=[evd()],
    )
    f = dict(factor="severity", value=0.8, weight=50, contribution=40, rationale="x")
    with pytest.raises(ValidationError, match="sum to"):
        HazardRecord.model_validate({**base, "priority_factors": [f]})
    HazardRecord.model_validate({**base, "priority_factors": [f, {**f, "factor": "traffic", "contribution": 20}]})
    with pytest.raises(ValidationError, match="review_event_ids"):
        HazardRecord.model_validate(
            {**base, "priority_factors": [{**f, "contribution": 60}], "review_status": "confirmed"}
        )


def test_review_event_rules():
    base = dict(
        review_event_id=derived_id("rev", RUN, 1),
        target_id=derived_id("hzd", RUN, 1),
        target_contract="margatlas.HazardRecord",
        reviewer_id="ENG-1",
        reviewer_role="engineer",
        previous_status="unreviewed",
        reviewed_utc=T_UTC,
    )
    ReviewEvent.model_validate({**base, "action": "confirm", "new_status": "confirmed"})
    with pytest.raises(ValidationError, match="must set new_status"):
        ReviewEvent.model_validate({**base, "action": "confirm", "new_status": "rejected"})
    with pytest.raises(ValidationError, match="only an engineer"):
        ReviewEvent.model_validate({**base, "reviewer_role": "analyst", "action": "reject", "new_status": "rejected"})
    with pytest.raises(ValidationError, match="corrections"):
        ReviewEvent.model_validate({**base, "action": "correct", "new_status": "corrected"})


def test_extra_fields_rejected():
    with pytest.raises(ValidationError, match="Extra inputs"):
        PoseEstimate.model_validate({**pose(), "speed_kmh": 30})


def test_records_round_trip_json():
    p = PoseEstimate.model_validate(pose())
    again = PoseEstimate.model_validate_json(p.model_dump_json())
    assert again == p
    assert json.loads(p.model_dump_json())["position"]["coordinates"] == [80.2, 13.0]


def test_created_time_serialises_as_utc():
    p = Provenance.model_validate(prov())
    assert p.created_utc == datetime(2026, 1, 15, 5, tzinfo=UTC)
    assert p.created_utc.utcoffset() == timedelta(0)
