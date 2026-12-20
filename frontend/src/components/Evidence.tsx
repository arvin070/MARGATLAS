import { useEffect, useState } from "react";
import { ApiError, can } from "../api";
import { useApp } from "../context";
import { humanise } from "../format";
import type { EvidenceRef } from "../types";
import { Empty } from "./ui";

type Loaded =
  | { kind: "image"; url: string }
  | { kind: "csv"; header: string[]; rows: string[][] }
  | { kind: "json"; data: unknown }
  | { kind: "error"; text: string };

const KIND_LABEL: Record<string, string> = {
  video_frame: "Photograph (video frame)",
  imu_window: "Motion sensor window",
  gnss_window: "GNSS window",
  record: "Source record",
};

/** Supporting evidence for a record: photographs (decoded video frames), sensor windows and source records. */
export function EvidenceList({ evidence }: { evidence: EvidenceRef[] }) {
  const { session } = useApp();
  const photos = evidence.filter((e) => e.kind === "video_frame");
  if (!evidence.length) {
    return <Empty title="No evidence is linked to this record." />;
  }
  if (!can.evidence(session.role)) {
    return (
      <p className="notice">
        {evidence.length} evidence item(s) are linked, including {photos.length} photograph(s). Your role ({session.role})
        cannot open unredacted imagery or raw sensor data.
      </p>
    );
  }
  return (
    <div className="evidence">
      {!photos.length ? (
        <p className="muted small">
          No supporting photographs: this record comes from {evidence.map((e) => humanise(e.kind).toLowerCase()).join(", ")}{" "}
          only. Photographs exist only for camera detections.
        </p>
      ) : null}
      {evidence.map((e) => (
        <EvidenceItem key={e.id} ev={e} />
      ))}
      <p className="muted small">
        Each evidence view is recorded in the audit log. Photographs are redacted: everything outside the detection box is pixelated. Automatic
        face and number-plate detection is not active in this build, so check a photograph before sharing it.
      </p>
    </div>
  );
}

function EvidenceItem({ ev }: { ev: EvidenceRef }) {
  const { api } = useApp();
  const [open, setOpen] = useState(ev.kind === "video_frame");
  const [data, setData] = useState<Loaded | null>(null);

  useEffect(() => {
    if (!open || data) return;
    let url: string | null = null;
    let live = true;
    api
      .evidence(ev.id)
      .then(async (r) => {
        const ct = r.headers.get("content-type") ?? "";
        if (ct.startsWith("image/")) {
          url = URL.createObjectURL(await r.blob());
          return { kind: "image", url } as Loaded;
        }
        if (ct.includes("csv")) {
          const lines = (await r.text()).trim().split("\n");
          return { kind: "csv", header: lines[0].split(","), rows: lines.slice(1).map((l) => l.split(",")) } as Loaded;
        }
        return { kind: "json", data: await r.json() } as Loaded;
      })
      .catch((e) => ({ kind: "error", text: e instanceof ApiError ? e.detail : (e as Error).message }) as Loaded)
      .then((d) => live && setData(d));
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [open, data, api, ev.id]);

  return (
    <details className="evidence-item" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>
        {KIND_LABEL[ev.kind] ?? humanise(ev.kind)}
        {ev.frame_index !== null ? `, frame ${ev.frame_index}` : ""}
        {ev.package_path ? <span className="muted"> ({ev.package_path})</span> : null}
      </summary>
      {!data ? (
        open ? <p className="muted small">Loading evidence…</p> : null
      ) : data.kind === "error" ? (
        <p className="form-error">Evidence unavailable: {data.text}</p>
      ) : data.kind === "image" ? (
        <img className="evidence-photo" src={data.url} alt={`Video frame ${ev.frame_index ?? ""} supporting this record`} />
      ) : data.kind === "csv" ? (
        <SensorTrace header={data.header} rows={data.rows} />
      ) : (
        <pre className="json">{JSON.stringify(data.data, null, 2).slice(0, 4000)}</pre>
      )}
    </details>
  );
}

/** Accelerometer magnitude (or GNSS speed) over the evidence window. */
export function SensorTrace({ header, rows }: { header: string[]; rows: string[][] }) {
  const ix = (k: string) => header.indexOf(k);
  const t = ix("t_mono_ns");
  let pts: [number, number][] = [];
  let unit = "";
  let label = "";
  if (ix("sensor") >= 0 && ix("x") >= 0) {
    const s = ix("sensor"),
      X = ix("x"),
      Y = ix("y"),
      Z = ix("z");
    pts = rows
      .filter((r) => r[s] === "accelerometer")
      .map((r) => [Number(r[t]), Math.hypot(Number(r[X]), Number(r[Y]), Number(r[Z]))]);
    unit = "m/s²";
    label = "Acceleration magnitude (includes gravity)";
  } else if (ix("speed_mps") >= 0) {
    const v = ix("speed_mps");
    pts = rows.map((r) => [Number(r[t]), Number(r[v])]);
    unit = "m/s";
    label = "GNSS speed";
  }
  pts = pts.filter(([a, b]) => Number.isFinite(a) && Number.isFinite(b));
  if (pts.length < 2) return <p className="muted small">{rows.length} rows; nothing to plot.</p>;
  const t0 = pts[0][0],
    t1 = pts[pts.length - 1][0];
  const lo = Math.min(...pts.map((p) => p[1])),
    hi = Math.max(...pts.map((p) => p[1]));
  const W = 320,
    H = 110;
  const px = (v: number) => 30 + ((v - t0) / (t1 - t0 || 1)) * (W - 36);
  const py = (v: number) => H - 16 - ((v - lo) / (hi - lo || 1)) * (H - 26);
  return (
    <figure className="trace">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label}>
        <path d={pts.map(([a, b], i) => `${i ? "L" : "M"}${px(a).toFixed(1)},${py(b).toFixed(1)}`).join("")} fill="none" stroke="#1E2A2F" strokeWidth={1} />
        <text x={2} y={12} fontSize={9}>
          {hi.toFixed(1)}
        </text>
        <text x={2} y={H - 16} fontSize={9}>
          {lo.toFixed(1)}
        </text>
        <text x={W - 4} y={H - 3} fontSize={9} textAnchor="end">
          {((t1 - t0) / 1e9).toFixed(2)} s
        </text>
      </svg>
      <figcaption>
        {label} ({unit}), {pts.length} samples. Raw sensor data from the survey package.
      </figcaption>
    </figure>
  );
}
