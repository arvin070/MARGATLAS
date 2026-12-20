import { chainage, metres } from "../format";
import { chainageTicks, scale } from "../mapdata";
import { available } from "../provenance";
import type { PointFeature } from "../types";

const W = 1000;
const H = 170;

/**
 * Continuous carriageway width against chainage (M08). Accepted samples are drawn as a line with a +/- 2 sigma
 * band; gaps where no width was accepted stay gaps (rejected samples are marked along the axis, never interpolated).
 */
export function WidthProfile({ samples, lengthM }: { samples: PointFeature[]; lengthM: number | null }) {
  const rows = samples
    .map((f) => f.properties)
    .filter((p) => available(p.chainage_m))
    .sort((a, b) => a.chainage_m! - b.chainage_m!);
  const ok = rows.filter((p) => available(p.width_m));
  const rejected = rows.length - ok.length;
  if (!rows.length) {
    return (
      <div className="chart chart-empty">
        <h3>Carriageway width profile</h3>
        <p>
          No width measurements for this survey. Width needs the forward camera video together with device and mount
          calibrations; until those are processed the width is unavailable rather than estimated.
        </p>
      </div>
    );
  }
  const maxC = Math.max(lengthM ?? 0, rows[rows.length - 1].chainage_m!);
  const hi = Math.max(4, ...ok.map((p) => p.width_m! + 2 * (p.width_sigma_m ?? 0)));
  const x = scale(0, maxC, 44, W - 12);
  const y = scale(0, Math.ceil(hi), H - 24, 10);
  // split into runs at gaps > 3x the median spacing so missing stretches are not bridged
  const gaps = ok.slice(1).map((p, i) => p.chainage_m! - ok[i].chainage_m!).sort((a, b) => a - b);
  const med = gaps.length ? gaps[Math.floor(gaps.length / 2)] : 0;
  const runs: (typeof ok)[] = [];
  ok.forEach((p, i) => {
    if (i === 0 || p.chainage_m! - ok[i - 1].chainage_m! > Math.max(3 * med, 1)) runs.push([]);
    runs[runs.length - 1].push(p);
  });
  const yTicks = Array.from({ length: Math.ceil(hi) + 1 }, (_, i) => i).filter((v) => v % (hi > 8 ? 2 : 1) === 0);
  return (
    <figure className="chart">
      <h3>Carriageway width profile</h3>
      <figcaption>
        {ok.length} accepted width samples, {rejected} rejected (shown as grey marks on the axis). Shaded band: plus or
        minus two standard uncertainties.
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Carriageway width against chainage">
        {yTicks.map((v) => (
          <g key={v}>
            <line x1={44} x2={W - 12} y1={y(v)} y2={y(v)} stroke="#D3DBD8" />
            <text x={38} y={y(v) + 3} textAnchor="end" fontSize={10}>
              {v} m
            </text>
          </g>
        ))}
        {chainageTicks(maxC).map((t) => (
          <text key={t} x={x(t)} y={H - 6} textAnchor="middle" fontSize={10}>
            {chainage(t).replace("km ", "")}
          </text>
        ))}
        {runs.map((r, i) => (
          <g key={i}>
            <path
              d={
                r.map((p, j) => `${j ? "L" : "M"}${x(p.chainage_m!)},${y(p.width_m! + 2 * (p.width_sigma_m ?? 0))}`).join("") +
                r
                  .slice()
                  .reverse()
                  .map((p) => `L${x(p.chainage_m!)},${y(Math.max(0, p.width_m! - 2 * (p.width_sigma_m ?? 0)))}`)
                  .join("") +
                "Z"
              }
              fill="#0A6B4E"
              opacity={0.15}
            />
            <path d={r.map((p, j) => `${j ? "L" : "M"}${x(p.chainage_m!)},${y(p.width_m!)}`).join("")} fill="none" stroke="#0A6B4E" strokeWidth={2} />
          </g>
        ))}
        {rows
          .filter((p) => !available(p.width_m))
          .map((p) => (
            <line key={p.id} x1={x(p.chainage_m!)} x2={x(p.chainage_m!)} y1={H - 24} y2={H - 30} stroke="#8A9893" strokeWidth={2}>
              <title>Rejected at {chainage(p.chainage_m)}</title>
            </line>
          ))}
        {ok.map((p) => (
          <circle key={p.id} cx={x(p.chainage_m!)} cy={y(p.width_m!)} r={2} fill="#0A6B4E">
            <title>
              {chainage(p.chainage_m)}: {metres(p.width_m, 2)} ± {metres(p.width_sigma_m, 2)}
            </title>
          </circle>
        ))}
      </svg>
    </figure>
  );
}
