// Pure data preparation for the map and chainage strip (unit-tested; no MapLibre or DOM here).
import { originOf, verificationOf, type Origin, type Verification } from "./provenance";
import type { Assessment, LayerName, PointFeature } from "./types";

export interface MapFeatureProps {
  id: string;
  layer: LayerName;
  type: string; // hazard_type / defect_class / asset_class / candidate_type / width kind
  origin: Origin;
  verification: Verification;
  review_status: string | null;
  priority: string | null; // inspection priority (M13) or the M12 review priority when not assessed
  severity: string | null;
  confidence: number | null; // detection confidence (M12) where defined
  sigma_m: number | null;
  chainage_m: number | null;
}

export interface MapFeature {
  type: "Feature";
  geometry: { type: "Point"; coordinates: [number, number] };
  properties: MapFeatureProps;
}

const TYPE_KEY: Record<LayerName, keyof PointFeature["properties"]> = {
  hazards: "hazard_type",
  defects: "defect_class",
  assets: "asset_class",
  motion: "candidate_type",
  width: "kind",
};

/** Flatten API features for display. Features without a position are kept out of the map (they stay listed). */
export function toMapFeatures(layer: LayerName, features: PointFeature[], assessments: Assessment[] = []): MapFeature[] {
  const bySubject = new Map(assessments.map((a) => [a.subject_id, a]));
  const out: MapFeature[] = [];
  for (const f of features) {
    if (!f.geometry) continue;
    const p = f.properties;
    const a = bySubject.get(p.id);
    out.push({
      type: "Feature",
      geometry: f.geometry,
      properties: {
        id: p.id,
        layer,
        type: String(p[TYPE_KEY[layer]] ?? "unknown"),
        origin: originOf(p.survey_data_status, p.record_data_status),
        verification: verificationOf(p.review_status),
        review_status: p.review_status ?? null,
        priority: a?.inspection_priority_level ?? p.review_priority_level ?? null,
        severity: a?.severity_level ?? null,
        confidence: p.detection_confidence ?? null,
        sigma_m: p.position_sigma_m ?? null,
        chainage_m: p.chainage_m ?? a?.chainage_m ?? null,
      },
    });
  }
  return out;
}

export interface Filters {
  layers: Record<LayerName, boolean>;
  types: Set<string> | null; // null = all types
  priorities: Set<string>; // empty = all
  severities: Set<string>; // empty = all
  verification: Set<Verification>; // empty = all
  minConfidence: number; // 0 = no threshold; features with unknown confidence pass only when 0
}

export const DEFAULT_FILTERS: Filters = {
  layers: { hazards: true, defects: true, assets: true, motion: false, width: false },
  types: null,
  priorities: new Set(),
  severities: new Set(),
  verification: new Set(),
  minConfidence: 0,
};

export function applyFilters(features: MapFeature[], f: Filters): MapFeature[] {
  return features.filter(({ properties: p }) => {
    if (!f.layers[p.layer]) return false;
    if (f.types && !f.types.has(p.type)) return false;
    if (f.priorities.size && !(p.priority && f.priorities.has(p.priority))) return false;
    if (f.severities.size && !(p.severity && f.severities.has(p.severity))) return false;
    if (f.verification.size && !f.verification.has(p.verification)) return false;
    if (f.minConfidence > 0 && !(p.confidence !== null && p.confidence >= f.minConfidence)) return false;
    return true;
  });
}

/** Ground metres per screen pixel at zoom 0 (Web Mercator, 512 px tiles as in MapLibre) at a latitude. */
export function metresPerPixelZ0(latDeg: number): number {
  return (40075016.686 * Math.cos((latDeg * Math.PI) / 180)) / 512;
}

/**
 * MapLibre expression for a circle radius (px) equal to a ground distance (m) in the `prop` property,
 * correct at latitude `latDeg` for every zoom (exponential base-2 interpolation).
 */
export function groundRadiusExpression(prop: string, latDeg: number, scale = 1): unknown[] {
  const m0 = metresPerPixelZ0(latDeg);
  return [
    "interpolate",
    ["exponential", 2],
    ["zoom"],
    0,
    ["*", ["coalesce", ["get", prop], 0], scale / m0],
    24,
    ["*", ["coalesce", ["get", prop], 0], (scale * 2 ** 24) / m0],
  ];
}

export function boundsOf(features: { geometry: { coordinates: unknown } }[]): [number, number, number, number] | null {
  let x0 = Infinity,
    y0 = Infinity,
    x1 = -Infinity,
    y1 = -Infinity;
  const visit = (c: unknown) => {
    if (Array.isArray(c) && typeof c[0] === "number") {
      const [x, y] = c as number[];
      x0 = Math.min(x0, x);
      y0 = Math.min(y0, y);
      x1 = Math.max(x1, x);
      y1 = Math.max(y1, y);
    } else if (Array.isArray(c)) c.forEach(visit);
  };
  features.forEach((f) => visit(f.geometry.coordinates));
  return Number.isFinite(x0) ? [x0, y0, x1, y1] : null;
}

/** Linear scale for the chainage strip. */
export function scale(d0: number, d1: number, r0: number, r1: number) {
  const k = d1 === d0 ? 0 : (r1 - r0) / (d1 - d0);
  return (v: number) => r0 + (v - d0) * k;
}

/** Chainage ticks: every 100 m on short roads, every km on long ones (at most ~12 labels). */
export function chainageTicks(lengthM: number): number[] {
  if (!(lengthM > 0)) return [];
  const steps = [50, 100, 200, 500, 1000, 2000, 5000, 10000];
  const step = steps.find((s) => lengthM / s <= 12) ?? 20000;
  const out: number[] = [];
  for (let c = 0; c <= lengthM + 1e-6; c += step) out.push(c);
  return out;
}
