import { chainage, humanise } from "../format";
import { chainageTicks, scale, type MapFeature } from "../mapdata";
import type { LayerName, SegmentCondition } from "../types";
import { PRIORITY_COLOR } from "./MapView";

const W = 1000;
const BAND: Record<string, string> = { good: "#0A6B4E", fair: "#C59A00", poor: "#B42318", not_assessable: "#B9C4C0" };

/**
 * Straight-line diagram of the surveyed road: chainage from 0 to the alignment length with kilometre-stone style
 * markers, segment condition bands, and every located record as a tick at its chainage.
 */
export function ChainageStrip({
  lengthM,
  conditions,
  features,
  selectedId,
  onSelect,
}: {
  lengthM: number | null;
  conditions: SegmentCondition[];
  features: MapFeature[];
  selectedId: string | null;
  onSelect: (layer: LayerName, id: string) => void;
}) {
  if (lengthM === null || !(lengthM > 0)) {
    return (
      <div className="strip strip-empty">
        Chainage diagram not available: this survey has no road alignment yet (it has not been processed, or the
        alignment stage was skipped).
      </div>
    );
  }
  const x = scale(0, lengthM, 40, W - 20);
  const ticks = chainageTicks(lengthM);
  const placed = features.filter((f) => f.properties.chainage_m !== null);
  const unplaced = features.length - placed.length;
  return (
    <figure className="strip">
      <figcaption>
        Straight-line diagram, {chainage(0)} to {chainage(lengthM)}. Bands: segment condition (screening). Marks: records
        at their chainage.
        {unplaced ? ` ${unplaced} record(s) have no chainage and are only on the map.` : ""}
      </figcaption>
      <svg viewBox={`0 0 ${W} 96`} role="img" aria-label="Chainage diagram of the surveyed road">
        <rect x={x(0)} y={44} width={x(lengthM) - x(0)} height={14} fill="#3B4A4F" rx={2} />
        {conditions.map((c) => (
          <rect
            key={c.segment_condition_id}
            x={x(c.chainage_start_m)}
            y={46}
            width={Math.max(1, x(Math.min(c.chainage_end_m, lengthM)) - x(c.chainage_start_m))}
            height={10}
            fill={BAND[c.condition_band] ?? "#B9C4C0"}
          >
            <title>
              {chainage(c.chainage_start_m)} to {chainage(c.chainage_end_m)}: {humanise(c.condition_band)}
            </title>
          </rect>
        ))}
        {ticks.map((t) => (
          <g key={t} transform={`translate(${x(t)},60)`} className="kmstone">
            <path d="M-11,6 h22 v18 h-22 z" fill="#FFFFFF" stroke="#1E2A2F" strokeWidth={1} />
            <path d="M-11,6 a11,7 0 0 1 22,0 z" fill="#EDB400" stroke="#1E2A2F" strokeWidth={1} />
            <text y={20} textAnchor="middle" fontSize={8.5}>
              {chainage(t).replace("km ", "")}
            </text>
          </g>
        ))}
        {placed.map((f) => {
          const p = f.properties;
          const cx = x(Math.min(p.chainage_m!, lengthM));
          const col = p.layer === "assets" ? "#2F5D8A" : p.layer === "motion" ? "#6B7C78" : PRIORITY_COLOR[p.priority ?? ""] ?? PRIORITY_COLOR.P4;
          const sel = p.id === selectedId;
          return (
            <g
              key={p.id}
              className="strip-mark"
              tabIndex={0}
              role="button"
              aria-label={`${humanise(p.type)} at ${chainage(p.chainage_m)}${p.priority ? `, priority ${p.priority}` : ""}`}
              onClick={() => onSelect(p.layer, p.id)}
              onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onSelect(p.layer, p.id)}
            >
              <line x1={cx} x2={cx} y1={p.layer === "motion" ? 30 : 14} y2={44} stroke={col} strokeWidth={sel ? 3 : 2} opacity={p.verification === "rejected" ? 0.35 : 1} />
              <circle
                cx={cx}
                cy={p.layer === "motion" ? 30 : 14}
                r={sel ? 7 : 5}
                fill={col}
                stroke={sel ? "#EDB400" : p.origin === "synthetic" ? "#6A4FA0" : "#FFFFFF"}
                strokeWidth={sel ? 3 : 1.5}
                opacity={p.verification === "rejected" ? 0.35 : 1}
              />
            </g>
          );
        })}
      </svg>
    </figure>
  );
}
