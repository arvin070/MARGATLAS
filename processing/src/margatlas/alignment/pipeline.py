"""M04 pipeline: validated package (+ its M03 ingest run) -> travelled path, lengths, chainage, segments.

Outputs in ``<runs_dir>/<survey_id>/<run_id>/``::

    run.json                  RunRecord (module processing.alignment)
    aligned_gnss.csv          AlignedGnssSample per raw fix (raw values preserved + status + smoothed estimate)
    tracks.geojson            raw valid fixes, filtered fixes, smoothed travelled path parts, rejected fixes, stops
    segments.geojson          fixed-length segments + gap segments (WGS84, [lon, lat])
    road_segments.jsonl       RoadSegment records (geometry_kind = travelled_path)
    alignment_summary.json    AlignmentSummary (lengths raw/filtered/smoothed, stops, gaps, quality grade)
"""

from __future__ import annotations

import csv
import json
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ..contracts.alignment import AlignedGnssSample, AlignmentSummary
from ..contracts.capture import FileRole, SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import RoadSegment
from ..ingest.runs import RunWriter, normalized_sha256, run_id_for
from ..package.validate import ValidationConfig, sha256_file, validate_package
from .core import AlignParams, ImuInput, align
from .gnss import load_raw
from .matching import compare, load_reference

MODULE = "processing.alignment"
NS = 1_000_000_000


class AlignmentError(RuntimeError):
    pass


def _r(x, nd):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), nd)


def find_ingest_run(runs_dir: Path, survey_id: str) -> Path | None:
    cands = []
    for rj in sorted((runs_dir / survey_id).glob("run_*/run.json")):
        rec = json.loads(rj.read_text())
        if rec.get("module") == "processing.ingest" and rec.get("status") == "succeeded":
            cands.append(rj.parent)
    if len(cands) > 1:
        raise AlignmentError(
            f"several M03 ingest runs for {survey_id}; pass --ingest-run explicitly: {[c.name for c in cands]}"
        )
    return cands[0] if cands else None


def load_imu_mags(path: Path) -> ImuInput:
    ta, am, tg, gm = [], [], [], []
    with path.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            m = (float(r["x"]) ** 2 + float(r["y"]) ** 2 + float(r["z"]) ** 2) ** 0.5
            if r["sensor"] == "accelerometer":
                ta.append(int(r["t_mono_ns"]))
                am.append(m)
            elif r["sensor"] == "gyroscope":
                tg.append(int(r["t_mono_ns"]))
                gm.append(m)
    return ImuInput(np.array(ta, np.int64), np.array(am), np.array(tg, np.int64), np.array(gm))


def align_survey(
    pkg: str | Path,
    runs_dir: str | Path,
    params: AlignParams | None = None,
    *,
    ingest_run: str | Path | None = None,
    require_ingest_run: bool = True,
    reference: str | Path | None = None,
    reference_meta: str | Path | None = None,
    force: bool = False,
) -> Path:
    prm = params or AlignParams()
    pkg = Path(pkg)
    runs_dir = Path(runs_dir)
    started = datetime.now(UTC)
    rep = validate_package(pkg, ValidationConfig(probe_video=False))
    if not rep.valid:
        raise AlignmentError(
            "package invalid: " + "; ".join(f"{i.code}: {i.message}" for i in rep.issues if i.severity == "error")
        )
    manifest = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    ing_dir = Path(ingest_run) if ingest_run else find_ingest_run(runs_dir, manifest.survey_id)
    ing_rec = None
    if ing_dir is not None:
        ing_rec = json.loads((ing_dir / "run.json").read_text())
        if ing_rec.get("module") != "processing.ingest" or ing_rec.get("status") != "succeeded":
            raise AlignmentError(f"{ing_dir} is not a succeeded M03 ingest run")
        if ing_rec["inputs"].get("manifest.json") != msha:
            raise AlignmentError("M03 ingest run was produced from a different package (manifest hash mismatch)")
    elif require_ingest_run:
        raise AlignmentError(f"no M03 ingest run found for {manifest.survey_id}; run `margatlas process` first")
    params_d = prm.to_dict()
    ref_sha = ""
    if reference:
        ref_sha = sha256_file(Path(reference)) + sha256_file(Path(reference_meta)) if reference_meta else "no-meta"
    run_id = run_id_for(msha, params_d, MODULE, extra=(ing_rec or {}).get("run_id", "") + ref_sha)
    final = runs_dir / manifest.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(f"{final} exists (same inputs and parameters); use --force")
        shutil.rmtree(final)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp, MODULE)
    try:
        _run(pkg, manifest, rep, run_id, prm, w, ing_dir, ing_rec, reference, reference_meta, started)
        inputs = {fe.path: fe.sha256 for fe in manifest.files} | {"manifest.json": msha}
        if ing_dir is not None:
            inputs[f"ingest_run/{ing_rec['run_id']}/run.json"] = sha256_file(ing_dir / "run.json")
        if reference:
            inputs["reference"] = sha256_file(Path(reference))
            if reference_meta:
                inputs["reference_meta"] = sha256_file(Path(reference_meta))
        w.finish(run_id, params_d, inputs, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _run(pkg, manifest, rep, run_id, prm, w, ing_dir, ing_rec, reference, reference_meta, started):
    synthetic = manifest.data_status == "synthetic"
    g = load_raw(pkg / manifest.file(FileRole.gnss).path)
    imu = load_imu_mags(pkg / manifest.file(FileRole.imu).path)
    ev: dict[str, list[int]] = {}
    with (pkg / manifest.file(FileRole.events).path).open(newline="") as f:
        for r in csv.DictReader(f):
            ev.setdefault(r["event"], []).append(int(r["t_mono_ns"]))
    window = ((ev.get("recording_start") or [None])[0], (ev.get("recording_stop") or [None])[0])
    try:
        res = align(g, imu, prm, window)
    except ValueError as e:
        raise AlignmentError(str(e)) from e

    # chainage per fix (only path vertices carry chainage directly; others interpolated in time within a part)
    chain = np.full(len(g), np.nan)
    chain_sig = np.full(len(g), np.nan)
    sig0 = None
    for part in res.path.parts:
        pos = np.searchsorted(res.path.vertex_idx, part.idx)
        cv = res.path.chainage[pos]
        if sig0 is None:
            sig0 = float(res.sigma_pos[part.idx[0]])
        lo, hi = part.idx[0], part.idx[-1]
        sel = np.arange(lo, hi + 1)
        sel = sel[~np.isnan(res.xs[sel, 0])]
        chain[sel] = np.interp(g.t[sel], g.t[part.idx], cv)
        chain_sig[sel] = np.sqrt(sig0**2 + res.sigma_pos[sel] ** 2)
    vert = np.zeros(len(g), dtype=bool)
    vert[res.path.vertex_idx] = True
    sm_speed = np.hypot(res.xs[:, 2], res.xs[:, 3])

    # ---- aligned_gnss.csv
    cols = list(AlignedGnssSample.model_fields)
    p = w.path("aligned_gnss.csv")
    with p.open("w", encoding="utf-8", newline="") as f:
        wr = csv.writer(f, lineterminator="\n")
        wr.writerow(cols)
        for i in range(len(g)):
            row = AlignedGnssSample(
                fix_index=i,
                t_mono_ns=int(g.t[i]),
                lat_deg=float(g.lat[i]),
                lon_deg=float(g.lon[i]),
                h_acc_m=_r(g.h_acc[i], 3),
                speed_mps=_r(g.speed[i], 3),
                easting_m=round(float(res.e[i]), 3),
                northing_m=round(float(res.n[i]), 3),
                status=str(res.status[i]),
                stationary=bool(res.stationary[i]),
                smoothed_lat_deg=_r(res.s_lat[i], 8),
                smoothed_lon_deg=_r(res.s_lon[i], 8),
                position_sigma_m=_r(res.sigma_pos[i], 3),
                heading_deg=_r(res.heading[i], 2)
                if not np.isnan(res.heading[i]) and round(float(res.heading[i]), 2) < 360
                else None,
                heading_sigma_deg=_r(res.heading_sigma[i], 2),
                smoothed_speed_mps=_r(sm_speed[i], 3),
                path_vertex=bool(vert[i]),
                chainage_m=_r(chain[i], 3),
                chainage_sigma_m=_r(chain_sig[i], 3),
            )
            d = row.model_dump()
            wr.writerow(
                ["" if d[c] is None else ("true" if d[c] is True else "false" if d[c] is False else d[c]) for c in cols]
            )
    w.register("aligned_gnss.csv")

    # ---- GeoJSON tracks
    ok0 = np.array(
        [
            s
            not in (
                "rejected:mock",
                "rejected:no_accuracy",
                "rejected:low_accuracy",
                "rejected:duplicate_time",
                "rejected:outside_recording",
            )
            for s in res.status
        ]
    )

    def line(lon, lat):
        return {
            "type": "LineString",
            "coordinates": [[round(float(a), 8), round(float(b), 8)] for a, b in zip(lon, lat, strict=True)],
        }

    feats = [
        {
            "type": "Feature",
            "properties": {"kind": "raw_gnss_valid_fixes", "data": "recorded-as-is"},
            "geometry": line(g.lon[ok0], g.lat[ok0]),
        },
        {
            "type": "Feature",
            "properties": {"kind": "filtered_gnss_fixes", "data": "recorded, outliers removed"},
            "geometry": line(g.lon[res.used], g.lat[res.used]),
        },
    ]
    for k, part in enumerate(res.path.parts):
        if len(part.idx) >= 2:
            feats.append(
                {
                    "type": "Feature",
                    "properties": {
                        "kind": "travelled_path_smoothed",
                        "part": k,
                        "data": "inferred",
                        "note": "vehicle trajectory, not a road centreline",
                    },
                    "geometry": line(res.s_lon[part.idx], res.s_lat[part.idx]),
                }
            )
    for i in np.flatnonzero(res.status != "ok"):
        feats.append(
            {
                "type": "Feature",
                "properties": {"kind": "rejected_fix", "reason": str(res.status[i]), "fix_index": int(i)},
                "geometry": {"type": "Point", "coordinates": [round(float(g.lon[i]), 8), round(float(g.lat[i]), 8)]},
            }
        )
    for s in res.stops:
        i = int(np.searchsorted(g.t, s["start_ns"]))
        feats.append(
            {
                "type": "Feature",
                "properties": {"kind": "stop", **s},
                "geometry": {"type": "Point", "coordinates": [_r(res.s_lon[i], 8), _r(res.s_lat[i], 8)]},
            }
        )
    w.write_json("tracks.geojson", {"type": "FeatureCollection", "name": "margatlas_tracks", "features": feats})

    # ---- RoadSegment records
    gnss_fe = manifest.file(FileRole.gnss)
    base_flags = [QualityFlag.SYNTHETIC_INPUT] if synthetic else []
    if not res.imu_used:
        base_flags.append(QualityFlag.IMU_UNAVAILABLE)
    created = started.isoformat().replace("+00:00", "Z")
    prov = {
        "data_status": "synthetic" if synthetic else "inferred",
        "producer_module": MODULE,
        "producer_version": __import__("margatlas").__version__,
        "algorithm": "gnss_validation+cv_kalman_rts+geodesic_chainage",
        "algorithm_version": "0.1.0",
        "run_id": run_id,
        "input_ids": [manifest.survey_id],
        "created_utc": created,
    }
    segs = []
    seg_feats = []
    for s in res.segments:
        flags = list(base_flags)
        med_sig = float(np.nanmedian(res.sigma_pos[[s.vertex_from, s.vertex_to]]))
        if med_sig > 5.0:
            flags.append(QualityFlag.GNSS_LOW_ACCURACY)
        if s.after_gap:
            flags.append(QualityFlag.EXTRAPOLATED)  # chainage depends on a gap chord (lower bound)
        sid = derived_id("rseg", run_id, "seg", s.part, round(s.chain_start_m, 3))
        unc = float(np.hypot(s.sigma_start_m, s.sigma_end_m))
        t0, t1 = int(g.t[s.vertex_from]), int(g.t[s.vertex_to])
        rec = RoadSegment(
            road_segment_id=sid,
            survey_id=manifest.survey_id,
            geometry_kind="travelled_path",
            geometry={"type": "LineString", "coordinates": [(round(a, 8), round(b, 8)) for a, b in s.lonlat]},
            local_crs_epsg=res.epsg,
            chainage_start_m=round(s.chain_start_m, 3),
            chainage_end_m=round(s.chain_end_m, 3),
            length_m=round(s.length_geodesic_m, 3),
            length_uncertainty={
                "value": round(unc, 3),
                "unit": "m",
                "kind": "std_dev",
                "confidence_level": 0.68,
                "method": "endpoint_position_sigma (excludes path-shape error)",
            },
            provenance=prov,
            quality_flags=flags,
            evidence=[
                {
                    "evidence_id": derived_id("evd", run_id, "seg", sid),
                    "kind": "gnss_window",
                    "survey_id": manifest.survey_id,
                    "path": gnss_fe.path,
                    "file_sha256": gnss_fe.sha256,
                    "t_mono_start_ns": min(t0, t1),
                    "t_mono_end_ns": max(t0, t1),
                }
            ],
        )
        segs.append(rec)
        seg_feats.append(
            {
                "type": "Feature",
                "properties": {
                    "road_segment_id": sid,
                    "kind": "travelled_path_segment",
                    "chainage_start_m": rec.chainage_start_m,
                    "chainage_end_m": rec.chainage_end_m,
                    "length_m": rec.length_m,
                    "length_sigma_m": round(unc, 3),
                    "part": s.part,
                    "flags": [f.value for f in flags],
                },
                "geometry": rec.geometry.model_dump(mode="json"),
            }
        )
    for k, gp in enumerate(res.path.gaps):
        a, b = gp["from_index"], gp["to_index"]
        sid = derived_id("rseg", run_id, "gap", k)
        rec = RoadSegment(
            road_segment_id=sid,
            survey_id=manifest.survey_id,
            geometry_kind="travelled_path",
            geometry={
                "type": "LineString",
                "coordinates": [
                    (round(float(res.s_lon[a]), 8), round(float(res.s_lat[a]), 8)),
                    (round(float(res.s_lon[b]), 8), round(float(res.s_lat[b]), 8)),
                ],
            },
            local_crs_epsg=res.epsg,
            chainage_start_m=round(gp["chainage_from_m"], 3),
            chainage_end_m=round(gp["chainage_from_m"] + max(gp["chord_m"], 0.01), 3),
            length_m=None,
            length_unavailable_reason=f"GNSS gap of {gp['duration_s']} s: route unknown; chord {gp['chord_m']} m is a lower bound",
            provenance=prov,
            quality_flags=base_flags + [QualityFlag.GNSS_GAP, QualityFlag.EXTRAPOLATED],
            evidence=[
                {
                    "evidence_id": derived_id("evd", run_id, "gap", k),
                    "kind": "gnss_window",
                    "survey_id": manifest.survey_id,
                    "path": gnss_fe.path,
                    "file_sha256": gnss_fe.sha256,
                    "t_mono_start_ns": int(g.t[a]),
                    "t_mono_end_ns": int(g.t[b]),
                }
            ],
        )
        segs.append(rec)
        seg_feats.append(
            {
                "type": "Feature",
                "properties": {
                    "road_segment_id": sid,
                    "kind": "gnss_gap_chord",
                    "length_m": None,
                    "chainage_start_m": rec.chainage_start_m,
                    "note": rec.length_unavailable_reason,
                },
                "geometry": rec.geometry.model_dump(mode="json"),
            }
        )
    segs.sort(key=lambda r: r.chainage_start_m)
    w.write_jsonl("road_segments.jsonl", iter(segs))
    w.write_json("segments.geojson", {"type": "FeatureCollection", "name": "margatlas_segments", "features": seg_feats})

    # ---- reference comparison (optional)
    ref = None
    if reference:
        if not reference_meta:
            raise AlignmentError("--reference requires --reference-meta (source, licence, authorised, verified, date)")
        line_ref, meta = load_reference(Path(reference), Path(reference_meta), res.epsg)
        vi = res.path.vertex_idx
        ref = compare(line_ref, meta, res.xs[vi, 0], res.xs[vi, 1], res.lengths["smoothed_geodesic_m"]).to_dict()

    # ---- quality grade
    counts: dict[str, int] = {}
    for s in res.status:
        counts[str(s)] = counts.get(str(s), 0) + 1
    used = int(res.used.sum())
    rej = len(g) - counts.get("ok", 0)
    reasons, flags, grade = [], set(base_flags), "usable"

    def lower(to, why):
        nonlocal grade
        order = ["usable", "limited", "unusable"]
        grade = to if order.index(to) > order.index(grade) else grade
        reasons.append(f"[{to}] {why}")

    if used < 10:
        lower("unusable", f"only {used} usable GNSS fixes")
    if rej / len(g) > 0.1:
        lower("limited", f"{rej}/{len(g)} fixes rejected")
    if res.path.gaps:
        lower(
            "limited",
            f"{len(res.path.gaps)} GNSS gap(s) > {prm.max_gap_s} s: chainage after the first gap is a lower bound",
        )
        flags.update({QualityFlag.GNSS_GAP, QualityFlag.EXTRAPOLATED})
    med_sigma = float(np.nanmedian(res.sigma_pos[res.used])) if used else None
    if med_sigma is not None and med_sigma > 5.0:
        lower("limited", f"median smoothed position sigma {med_sigma:.1f} m > 5 m")
        flags.add(QualityFlag.GNSS_LOW_ACCURACY)
    if not res.imu_used:
        lower("limited", "no IMU: stationarity from GNSS speed only")
    big_drift = [s for s in res.stops if s["raw_drift_radius_m"] > 10]
    if big_drift:
        reasons.append(f"[note] {len(big_drift)} stop(s) with raw GNSS drift radius > 10 m (poor sky view?)")
    if ing_dir is not None:
        q = json.loads((ing_dir / "survey_quality.json").read_text())
        if q["grade"] == "unusable":
            lower("unusable", "M03 survey quality grade is unusable")
        elif q["grade"] == "limited":
            reasons.append("[note] M03 survey quality grade is limited (see its report)")
    if not reasons:
        reasons.append("no automated spatial quality issue detected")
    L = res.lengths
    sm = L["smoothed_geodesic_m"]
    metrics = {
        "median_h_acc_m": _r(np.nanmedian(g.h_acc[res.used]) if used else np.nan, 2),
        "median_position_sigma_m": _r(med_sigma, 3),
        "raw_over_smoothed_length_ratio": _r(L["raw_valid_fixes_geodesic_m"] / sm, 4) if sm > 0 else None,
        "filtered_over_smoothed_length_ratio": _r(L["filtered_geodesic_m"] / sm, 4) if sm > 0 else None,
        "utm_planar_over_geodesic_ratio": _r(L["smoothed_utm_planar_m"] / L["smoothed_parts_geodesic_m"], 6)
        if L["smoothed_parts_geodesic_m"] > 0
        else None,
        "heading_available_fraction": _r(float(np.mean(~np.isnan(res.heading[res.used]))) if used else np.nan, 4),
        "stationary_fix_fraction": _r(float(np.mean(res.stationary[res.used])) if used else np.nan, 4),
        "end_chainage_sigma_m": _r(float(np.nanmax(chain_sig)) if np.any(~np.isnan(chain_sig)) else np.nan, 3),
        "imu_used_for_stationarity": res.imu_used,
    }
    w.write_json(
        "alignment_summary.json",
        AlignmentSummary(
            survey_id=manifest.survey_id,
            run_id=run_id,
            ingest_run_id=(ing_rec or {}).get("run_id"),
            data_status=manifest.data_status,
            local_crs_epsg=res.epsg,
            lengths_m={k: round(float(v), 3) for k, v in L.items() if k != "non_mock_fixes"},
            length_note=(
                "raw = geodesic sum over every valid raw fix (includes noise and stationary drift); filtered = after "
                "spike/innovation rejection; smoothed = Kalman-RTS travelled path with stops collapsed (primary). "
                "smoothed_geodesic_m includes gap chords (lower bounds); smoothed_parts_geodesic_m excludes them."
            ),
            counts={**counts, "total": len(g), "used": used},
            stops=res.stops,
            gaps=res.path.gaps,
            segment_length_m=prm.segment_length_m,
            segments=len(res.segments),
            grade=grade,
            grade_reasons=reasons,
            quality_flags=sorted(flags, key=lambda f: f.value),
            metrics=metrics,
            reference_match=ref,
        ),
    )


def verify_alignment(run_dir: str | Path, pkg: str | Path) -> tuple[bool, list[str]]:
    """Re-run with recorded parameters and compare outputs (ignoring wall-clock provenance timestamps)."""
    run_dir = Path(run_dir)
    rec = json.loads((run_dir / "run.json").read_text())
    ing = next((k.split("/")[1] for k in rec["inputs"] if k.startswith("ingest_run/")), None)
    ing_dir = run_dir.parent / ing if ing else None
    with tempfile.TemporaryDirectory() as td:
        out = align_survey(
            pkg, td, AlignParams(**rec["parameters"]), ingest_run=ing_dir, require_ingest_run=ing_dir is not None
        )
        diffs = [k for k in sorted(rec["outputs"]) if normalized_sha256(run_dir / k) != normalized_sha256(out / k)]
        rid = json.loads((out / "run.json").read_text())["run_id"]
    if rid != rec["run_id"]:
        diffs.insert(0, "run_id differs")
    return not diffs, diffs
