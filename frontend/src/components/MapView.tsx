import maplibregl, { type GeoJSONSource, type Map as MLMap, type StyleSpecification } from "maplibre-gl";
import { useEffect, useMemo, useRef, useState } from "react";
import { useApp, useSurvey } from "../context";
import { humanise, length } from "../format";
import { useAsync } from "../hooks";
import {
  DEFAULT_FILTERS,
  applyFilters,
  boundsOf,
  groundRadiusExpression,
  toMapFeatures,
  type Filters,
  type MapFeature,
} from "../mapdata";
import { VERIFICATION_LABEL, type Verification } from "../provenance";
import type { Assessment, LayerName, SegmentCondition, SegmentFeature } from "../types";
import { ChainageStrip } from "./ChainageStrip";
import { RecordPanel } from "./RecordPanel";
import { WidthProfile } from "./WidthProfile";
import { Empty, ErrorState, Loading } from "./ui";

const LAYER_LABEL: Record<LayerName, string> = {
  hazards: "Road safety hazards",
  defects: "Road damage",
  assets: "Roadside assets",
  motion: "Vibration events",
  width: "Width samples",
};
export const PRIORITY_COLOR: Record<string, string> = { P1: "#B42318", P2: "#D9670B", P3: "#C59A00", P4: "#5B7083" };
const CONDITION_COLOR: Record<string, string> = {
  good: "#0A6B4E",
  fair: "#C59A00",
  poor: "#B42318",
  not_assessable: "#9AA8A4",
};
const SEVERITIES = ["low", "moderate", "high", "critical"];

function baseStyle(): StyleSpecification {
  const env = import.meta.env as Record<string, string | undefined>;
  const tiles = env.VITE_BASEMAP_TILES;
  const style: StyleSpecification = {
    version: 8,
    sources: {},
    layers: [{ id: "bg", type: "background", paint: { "background-color": "#E4EAE8" } }],
  };
  if (tiles) {
    style.sources.basemap = {
      type: "raster",
      tiles: [tiles],
      tileSize: 256,
      attribution: env.VITE_BASEMAP_ATTRIBUTION ?? "",
    };
    style.layers.push({ id: "basemap", type: "raster", source: "basemap", paint: { "raster-saturation": -0.6 } });
  }
  return style;
}

export function MapView() {
  const { api, surveyId, refreshSurveys } = useApp();
  const survey = useSurvey();
  const data = useAsync(async () => {
    if (!surveyId) return null;
    const p = { survey_id: surveyId };
    const [hazards, defects, assets, motion, width, segments, conditions, assessments, alignment] = await Promise.all([
      api.layer("hazards", p),
      api.layer("defects", p),
      api.layer("assets", p),
      api.layer("motion", p),
      api.layer("width", p),
      api.segments(surveyId),
      api.segmentConditions(surveyId),
      api.assessments(surveyId),
      api.alignment(surveyId),
    ]);
    return { hazards, defects, assets, motion, width, segments, conditions, assessments, alignment };
  }, [api, surveyId]);

  const [filters, setFilters] = useState<Filters>(DEFAULT_FILTERS);
  const [showUncertainty, setShowUncertainty] = useState(true);
  const [selected, setSelected] = useState<{ layer: LayerName; id: string } | null>(null);

  const all = useMemo<MapFeature[]>(() => {
    const d = data.data;
    if (!d) return [];
    const a = d.assessments as Assessment[];
    return [
      ...toMapFeatures("hazards", d.hazards.features, a),
      ...toMapFeatures("defects", d.defects.features, a),
      ...toMapFeatures("assets", d.assets.features, a),
      ...toMapFeatures("motion", d.motion.features, a),
      ...toMapFeatures("width", d.width.features, a),
    ];
  }, [data.data]);
  const visible = useMemo(() => applyFilters(all, filters), [all, filters]);
  const types = useMemo(() => {
    const m = new Map<string, number>();
    all.filter((f) => filters.layers[f.properties.layer]).forEach((f) => m.set(f.properties.type, (m.get(f.properties.type) ?? 0) + 1));
    return [...m.entries()].sort();
  }, [all, filters.layers]);
  const unlocated = useMemo(() => {
    const d = data.data;
    if (!d) return 0;
    return [d.hazards, d.defects, d.assets].reduce((n, fc) => n + fc.features.filter((f) => !f.geometry).length, 0);
  }, [data.data]);

  if (!surveyId) return <Empty title="Select or upload a survey to see its map." />;
  if (data.status === "loading" && !data.data) return <Loading what="map layers" />;
  if (data.status === "error" && !data.data) return <ErrorState error={data.error} retry={data.reload} what="the map layers" />;
  const d = data.data!;
  const conds = d.conditions as SegmentCondition[];
  const lengthM = d.alignment?.length_m ?? (d.segments.features.length ? Math.max(...d.segments.features.map((s) => s.properties.chainage_end_m)) : null);

  const toggleSet = <T,>(key: "priorities" | "severities" | "verification", v: T) =>
    setFilters((f) => {
      const s = new Set(f[key] as Set<T>);
      if (s.has(v)) s.delete(v);
      else s.add(v);
      return { ...f, [key]: s };
    });

  return (
    <section className="page page-map">
      <div className="map-head">
        <h1>Road map</h1>
        <p className="muted">
          Alignment {d.alignment ? length(d.alignment.length_m) : "not available"}, {d.segments.features.length} segments,
          showing {visible.length} of {all.length} located records
          {unlocated ? `; ${unlocated} record(s) without a position are not drawn` : ""}
        </p>
      </div>
      <div className="map-layout">
        <aside className="filters" aria-label="Map filters">
          <fieldset>
            <legend>Layers</legend>
            {(Object.keys(LAYER_LABEL) as LayerName[]).map((l) => {
              const n = all.filter((f) => f.properties.layer === l).length;
              return (
                <label key={l} className="check">
                  <input
                    type="checkbox"
                    checked={filters.layers[l]}
                    onChange={() => setFilters((f) => ({ ...f, layers: { ...f.layers, [l]: !f.layers[l] }, types: null }))}
                  />
                  <span className={`swatch swatch-${l}`} aria-hidden />
                  {LAYER_LABEL[l]} <span className="count">{n}</span>
                </label>
              );
            })}
            <label className="check">
              <input type="checkbox" checked={showUncertainty} onChange={() => setShowUncertainty((v) => !v)} />
              Position uncertainty (95 % radius)
            </label>
          </fieldset>
          <fieldset>
            <legend>Category</legend>
            {types.length ? (
              types.map(([t, n]) => (
                <label key={t} className="check">
                  <input
                    type="checkbox"
                    checked={!filters.types || filters.types.has(t)}
                    onChange={() =>
                      setFilters((f) => {
                        const s = new Set(f.types ?? types.map(([x]) => x));
                        if (s.has(t)) s.delete(t);
                        else s.add(t);
                        return { ...f, types: s.size === types.length ? null : s };
                      })
                    }
                  />
                  {humanise(t)} <span className="count">{n}</span>
                </label>
              ))
            ) : (
              <p className="muted small">No records in the selected layers.</p>
            )}
          </fieldset>
          <fieldset>
            <legend>Inspection priority</legend>
            <div className="chips">
              {["P1", "P2", "P3", "P4"].map((p) => (
                <button key={p} type="button" className={`chip priority-${p}`} aria-pressed={filters.priorities.has(p)} onClick={() => toggleSet("priorities", p)}>
                  {p}
                </button>
              ))}
            </div>
          </fieldset>
          <fieldset>
            <legend>Severity</legend>
            <div className="chips">
              {SEVERITIES.map((s) => (
                <button key={s} type="button" className="chip" aria-pressed={filters.severities.has(s)} onClick={() => toggleSet("severities", s)}>
                  {humanise(s)}
                </button>
              ))}
            </div>
            <p className="muted small">Severity comes from the M13 assessment; records not assessed are hidden while a severity is selected.</p>
          </fieldset>
          <fieldset>
            <legend>Verification</legend>
            {(Object.keys(VERIFICATION_LABEL) as Verification[]).map((v) => (
              <label key={v} className="check">
                <input type="checkbox" checked={filters.verification.has(v)} onChange={() => toggleSet("verification", v)} />
                {VERIFICATION_LABEL[v]}
              </label>
            ))}
          </fieldset>
          <fieldset>
            <legend>Detection confidence</legend>
            <label className="range">
              <span>At least {Math.round(filters.minConfidence * 100)} %</span>
              <input
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={filters.minConfidence}
                onChange={(e) => setFilters((f) => ({ ...f, minConfidence: Number(e.target.value) }))}
              />
            </label>
            <p className="muted small">Records without a detection confidence are hidden when a threshold is set.</p>
          </fieldset>
          <button type="button" className="btn btn-quiet" onClick={() => setFilters(DEFAULT_FILTERS)}>
            Reset filters
          </button>
        </aside>
        <div className="map-main">
          <MapCanvas
            features={visible}
            segments={d.segments.features}
            conditions={conds}
            bbox={survey?.bbox ?? null}
            showUncertainty={showUncertainty}
            selectedId={selected?.id ?? null}
            onSelect={(layer, id) => setSelected({ layer, id })}
          />
          <MapLegend />
          <ChainageStrip
            lengthM={lengthM}
            conditions={conds}
            features={visible.filter((f) => f.properties.layer !== "width")}
            selectedId={selected?.id ?? null}
            onSelect={(layer, id) => setSelected({ layer, id })}
          />
          <WidthProfile samples={d.width.features} lengthM={lengthM} />
        </div>
        {selected ? (
          <RecordPanel
            key={selected.id}
            layer={selected.layer}
            id={selected.id}
            assessments={d.assessments}
            onClose={() => setSelected(null)}
            onChanged={() => {
              data.reload();
              refreshSurveys();
            }}
          />
        ) : (
          <aside className="record-panel record-empty">
            <p>Select a point on the map or a mark on the chainage strip to review its evidence.</p>
          </aside>
        )}
      </div>
    </section>
  );
}

function MapLegend() {
  return (
    <div className="legend" aria-label="Map legend">
      {Object.entries(PRIORITY_COLOR).map(([p, c]) => (
        <span key={p}>
          <i style={{ background: c }} /> {p}
        </span>
      ))}
      <span>
        <i className="legend-synthetic" /> Synthetic (violet ring)
      </span>
      <span>
        <i className="legend-verified" /> Engineer verified (dark ring)
      </span>
      <span>
        <i className="legend-rejected" /> Rejected (faded)
      </span>
      {Object.entries(CONDITION_COLOR).map(([k, c]) => (
        <span key={k}>
          <i className="legend-line" style={{ background: c }} /> Segment {humanise(k).toLowerCase()}
        </span>
      ))}
    </div>
  );
}

interface CanvasProps {
  features: MapFeature[];
  segments: SegmentFeature[];
  conditions: SegmentCondition[];
  bbox: [number, number, number, number] | null;
  showUncertainty: boolean;
  selectedId: string | null;
  onSelect: (layer: LayerName, id: string) => void;
}

function MapCanvas({ features, segments, conditions, bbox, showUncertainty, selectedId, onSelect }: CanvasProps) {
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<MLMap | null>(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

  const segFc = useMemo(() => {
    const band = new Map(conditions.map((c) => [c.road_segment_id, c.condition_band]));
    return {
      type: "FeatureCollection" as const,
      features: segments.map((s) => ({ ...s, properties: { ...s.properties, band: band.get(s.properties.id) ?? "none" } })),
    };
  }, [segments, conditions]);
  const lat = bbox ? (bbox[1] + bbox[3]) / 2 : 0;

  useEffect(() => {
    if (!el.current) return;
    let m: MLMap;
    try {
      m = new maplibregl.Map({ container: el.current, style: baseStyle(), attributionControl: { compact: true } });
    } catch (e) {
      setFailed((e as Error).message);
      return;
    }
    map.current = m;
    m.addControl(new maplibregl.NavigationControl({ visualizePitch: false }), "top-right");
    m.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-left");
    m.on("load", () => {
      m.addSource("segments", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addSource("points", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({ id: "seg-casing", type: "line", source: "segments", paint: { "line-color": "#1E2A2F", "line-width": 9, "line-opacity": 0.85 }, layout: { "line-cap": "round" } });
      m.addLayer({
        id: "seg",
        type: "line",
        source: "segments",
        layout: { "line-cap": "round" },
        paint: {
          "line-width": 5,
          "line-color": ["match", ["get", "band"], "good", CONDITION_COLOR.good, "fair", CONDITION_COLOR.fair, "poor", CONDITION_COLOR.poor, "not_assessable", CONDITION_COLOR.not_assessable, "#F7F9F8"],
        },
      });
      m.addLayer({
        id: "uncertainty",
        type: "circle",
        source: "points",
        filter: ["!=", ["get", "layer"], "motion"],
        paint: {
          "circle-radius": groundRadiusExpression("r95", lat) as never,
          "circle-color": ["match", ["get", "priority"], "P1", PRIORITY_COLOR.P1, "P2", PRIORITY_COLOR.P2, "P3", PRIORITY_COLOR.P3, "#5B7083"],
          "circle-opacity": 0.1,
          "circle-stroke-width": 1,
          "circle-stroke-color": "#1E2A2F",
          "circle-stroke-opacity": 0.35,
        },
      });
      m.addLayer({
        id: "pts",
        type: "circle",
        source: "points",
        paint: {
          "circle-radius": ["match", ["get", "layer"], "motion", 4, "width", 3, 7],
          "circle-color": [
            "match",
            ["get", "layer"],
            "assets",
            "#2F5D8A",
            "motion",
            "#6B7C78",
            "width",
            "#0A6B4E",
            ["match", ["get", "priority"], "P1", PRIORITY_COLOR.P1, "P2", PRIORITY_COLOR.P2, "P3", PRIORITY_COLOR.P3, PRIORITY_COLOR.P4],
          ],
          "circle-opacity": ["case", ["==", ["get", "verification"], "rejected"], 0.35, 1],
          "circle-stroke-width": ["case", ["==", ["get", "verification"], "verified"], 3, ["==", ["get", "origin"], "synthetic"], 2.5, 1.5],
          "circle-stroke-color": ["case", ["==", ["get", "verification"], "verified"], "#1E2A2F", ["==", ["get", "origin"], "synthetic"], "#6A4FA0", "#FFFFFF"],
        },
      });
      m.addLayer({
        id: "selected",
        type: "circle",
        source: "points",
        filter: ["==", ["get", "id"], ""],
        paint: { "circle-radius": 13, "circle-color": "rgba(0,0,0,0)", "circle-stroke-width": 3, "circle-stroke-color": "#EDB400" },
      });
      m.on("click", "pts", (e) => {
        const p = e.features?.[0]?.properties as { layer: LayerName; id: string } | undefined;
        if (p) onSelectRef.current(p.layer, p.id);
      });
      m.on("mouseenter", "pts", () => (m.getCanvas().style.cursor = "pointer"));
      m.on("mouseleave", "pts", () => (m.getCanvas().style.cursor = ""));
      setReady(true);
    });
    return () => {
      m.remove();
      map.current = null;
      setReady(false);
    };
  }, [lat]);

  useEffect(() => {
    const m = map.current;
    if (!m || !ready) return;
    (m.getSource("segments") as GeoJSONSource).setData(segFc as never);
    (m.getSource("points") as GeoJSONSource).setData({
      type: "FeatureCollection",
      features: features.map((f) => ({ ...f, properties: { ...f.properties, r95: f.properties.sigma_m !== null ? f.properties.sigma_m * 2.4477 : 0 } })),
    } as never);
  }, [ready, features, segFc]);

  useEffect(() => {
    const m = map.current;
    if (!m || !ready) return;
    m.setLayoutProperty("uncertainty", "visibility", showUncertainty ? "visible" : "none");
  }, [ready, showUncertainty]);

  useEffect(() => {
    const m = map.current;
    if (!m || !ready) return;
    m.setFilter("selected", ["==", ["get", "id"], selectedId ?? ""]);
  }, [ready, selectedId]);

  // fit once per survey
  const fitted = useRef(false);
  useEffect(() => {
    const m = map.current;
    if (!m || !ready || fitted.current) return;
    const b = boundsOf(segments) ?? bbox ?? boundsOf(features);
    if (b) {
      m.fitBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 40, duration: 0, maxZoom: 18 });
      fitted.current = true;
    }
  }, [ready, segments, bbox, features]);

  if (failed) return <div className="map map-failed">The map could not start in this browser (WebGL unavailable: {failed}). The chainage strip and tables below still work.</div>;
  return (
    <div className="map-wrap">
      <div ref={el} className="map" role="region" aria-label="Interactive road map" />
      {!(import.meta.env as Record<string, string | undefined>).VITE_BASEMAP_TILES ? (
        <p className="map-note">No basemap configured: survey locations are not sent to any map tile service.</p>
      ) : null}
    </div>
  );
}
