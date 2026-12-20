import { useState } from "react";
import { ApiError, type ExportFormat } from "../api";
import { useApp, useSurvey } from "../context";
import { exportMeta, saveFile, toCsv } from "../download";
import { Empty } from "./ui";
import type { LayerName } from "../types";

interface Item {
  id: string;
  title: string;
  detail: string;
  run: () => Promise<void>;
}

export function Downloads() {
  const { api, surveyId, session } = useApp();
  const survey = useSurvey();
  const [status, setStatus] = useState<Record<string, { ok: boolean; text: string }>>({});
  if (!surveyId || !survey) return <Empty title="Select a survey to download its outputs." />;
  const ds = survey.data_status;
  const prefix = `margatlas_${surveyId}${ds === "synthetic" ? "_SYNTHETIC" : ""}`;
  const meta = (endpoint: string) => exportMeta(surveyId, ds, endpoint, session.username);

  const layerGeoJson = (layer: LayerName, title: string): Item => ({
    id: `geo-${layer}`,
    title,
    detail: `GeoJSON points (WGS84) with review status, confidence and position uncertainty.`,
    run: async () => {
      const fc = await api.layer(layer, { survey_id: surveyId });
      const out = { ...fc, margatlas_export: meta(`/layers/${layer}`) };
      saveFile(`${prefix}_${layer}.geojson`, JSON.stringify(out, null, 1), "application/geo+json");
    },
  });

  const items: Item[] = [
    layerGeoJson("hazards", "Road safety hazards"),
    layerGeoJson("defects", "Road damage"),
    layerGeoJson("assets", "Roadside assets"),
    {
      id: "segments",
      title: "Road segments and alignment",
      detail: "GeoJSON line segments with chainage, plus the segment condition bands.",
      run: async () => {
        const [seg, cond] = await Promise.all([api.segments(surveyId), api.segmentConditions(surveyId)]);
        const band = new Map(cond.map((c) => [c.road_segment_id, c.condition_band]));
        const out = {
          ...seg,
          features: seg.features.map((f) => ({ ...f, properties: { ...f.properties, condition_band: band.get(f.properties.id) ?? null } })),
          margatlas_export: meta("/segments"),
        };
        saveFile(`${prefix}_segments.geojson`, JSON.stringify(out, null, 1), "application/geo+json");
      },
    },
    {
      id: "width",
      title: "Width profile",
      detail: "CSV of chainage, width and its standard uncertainty. Rejected samples keep an empty width.",
      run: async () => {
        const fc = await api.layer("width", { survey_id: surveyId });
        const rows = fc.features.map((f) => ({ ...f.properties, lon: f.geometry?.coordinates[0], lat: f.geometry?.coordinates[1] }));
        saveFile(`${prefix}_width.csv`, toCsv(rows, ["id", "chainage_m", "width_m", "width_sigma_m", "kind", "review_status", "lon", "lat"], meta("/layers/width")), "text/csv");
      },
    },
    {
      id: "priorities",
      title: "Inspection priority list",
      detail: "CSV of assessed hazards: priority, severity, measurement and detection confidence as separate columns.",
      run: async () => {
        const a = await api.assessments(surveyId);
        const rows = a
          .sort((x, y) => y.inspection_priority_score - x.inspection_priority_score)
          .map((x) => ({
            ...x,
            lon: x.position?.coordinates[0],
            lat: x.position?.coordinates[1],
            data_status: x.provenance?.data_status,
            rules: x.rules_applied.join(" "),
          }));
        saveFile(
          `${prefix}_inspection_priorities.csv`,
          toCsv(
            rows,
            ["inspection_priority_level", "inspection_priority_score", "hazard_type", "category", "chainage_m", "severity_level", "measurement_confidence", "detection_confidence", "verification_status", "subject_id", "lon", "lat", "data_status", "rules"],
            meta("/assessments"),
          ),
          "text/csv",
        );
      },
    },
    {
      id: "recs",
      title: "Recommendations",
      detail: "JSON recommendation records with their current engineer approval status.",
      run: async () => {
        const r = await api.recommendations(surveyId);
        saveFile(`${prefix}_recommendations.json`, JSON.stringify({ margatlas_export: meta("/recommendations"), recommendations: r }, null, 1), "application/json");
      },
    },
    {
      id: "reviews",
      title: "Engineer review decisions",
      detail: "ReviewEvent JSON Lines for the hazards (input for re-running the assessment with decisions applied).",
      run: async () => {
        const t = await api.reviewExport(surveyId);
        saveFile(`${prefix}_review_events.jsonl`, t, "application/x-ndjson");
      },
    },
  ];

  const server = (format: ExportFormat, title: string, detail: string): Item => ({
    id: `srv-${format}`,
    title,
    detail,
    run: async () => {
      const f = await api.exportFile(surveyId, format);
      saveFile(f.filename, f.blob);
      setStatus((st) => ({
        ...st,
        [`srv-${format}-fp`]: {
          ok: true,
          text: `Record fingerprint ${f.fingerprint?.slice(0, 16) ?? "not reported"}; evidence ${f.evidenceIncluded ? "included" : "not included"}.`,
        },
      }));
    },
  });
  const gis: Item[] = [
    server("kmz", "Google Earth / QGIS package (KMZ)", "KML with every layer, plus the supporting photographs and sensor windows you are allowed to see."),
    server("kml", "KML", "Alignment and segments as lines, defects, assets and hazards as points, measured hazard regions as polygons."),
    server("geojson", "GeoJSON (all layers)", "One RFC 7946 file, WGS84 longitude/latitude, with full metadata per feature."),
  ];
  const reports: Item[] = [
    server("pdf", "Survey report (PDF)", "Summary, road length, width profile, inventories, hazards, priorities, photographs, uncertainty, verification, limitations."),
    server("html", "Survey report (HTML)", "The same report as a single self-contained web page."),
  ];

  async function run(it: Item) {
    setStatus((s) => ({ ...s, [it.id]: { ok: true, text: "Preparing…" } }));
    try {
      await it.run();
      setStatus((s) => ({ ...s, [it.id]: { ok: true, text: "Downloaded." } }));
    } catch (e) {
      setStatus((s) => ({ ...s, [it.id]: { ok: false, text: e instanceof ApiError ? e.detail : (e as Error).message } }));
    }
  }

  return (
    <section className="page">
      <h1>Downloads</h1>
      <p className="lede">
        Files are produced from the stored records at the moment you download them. Every file states its survey, its
        data status{ds === "synthetic" ? " (this survey is synthetic, and file names say so)" : ""}, the time and who
        exported it.
      </p>
      <h2>GIS exports</h2>
      <DownloadList items={gis} status={status} run={run} />
      <h2>Survey reports</h2>
      <DownloadList items={reports} status={status} run={run} />
      <h2>Data tables</h2>
      <ul className="downloads">
        {items.map((it) => (
          <li key={it.id}>
            <div>
              <h3>{it.title}</h3>
              <p className="small muted">{it.detail}</p>
            </div>
            <div className="dl-action">
              <button type="button" className="btn" onClick={() => run(it)}>
                Download
              </button>
              {status[it.id] ? (
                <span className={status[it.id].ok ? "form-ok small" : "form-error small"} role="status">
                  {status[it.id].text}
                </span>
              ) : null}
            </div>
          </li>
        ))}
      </ul>
      <p className="footnote">
        GIS files and reports are built by the server from the stored records and state a record fingerprint: two files
        with the same fingerprint describe the same records. Photographs are unredacted and are included only for roles
        allowed to see evidence.
      </p>
    </section>
  );
}

function DownloadList({
  items,
  status,
  run,
}: {
  items: Item[];
  status: Record<string, { ok: boolean; text: string }>;
  run: (it: Item) => void;
}) {
  return (
    <ul className="downloads">
      {items.map((it) => (
        <li key={it.id}>
          <div>
            <h3>{it.title}</h3>
            <p className="small muted">{it.detail}</p>
            {status[`${it.id}-fp`] ? <p className="small muted">{status[`${it.id}-fp`].text}</p> : null}
          </div>
          <div className="dl-action">
            <button type="button" className="btn" onClick={() => run(it)}>
              Download
            </button>
            {status[it.id] ? (
              <span className={status[it.id].ok ? "form-ok small" : "form-error small"} role="status">
                {status[it.id].text}
              </span>
            ) : null}
          </div>
        </li>
      ))}
    </ul>
  );
}
