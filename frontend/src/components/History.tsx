import maplibregl, { type GeoJSONSource, type Map as MLMap, type StyleSpecification } from "maplibre-gl";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { ApiError, can } from "../api";
import { useApp, useSurvey } from "../context";
import { chainage, dateTime, humanise, metres, percent, shortId } from "../format";
import { MATCH_LABEL, pairRows, statusInfo } from "../history";
import { useAsync } from "../hooks";
import { boundsOf, scale } from "../mapdata";
import type { HistoryCompare, HistoryLayer, HistoryMatch, HistoryRecord, SegmentFeature, WidthBin } from "../types";
import { Empty, ErrorState, Loading, OriginBadge, Unavailable } from "./ui";
import { originOf } from "../provenance";

const LAYER_TITLE: Record<HistoryLayer, string> = { defects: "Road defects", assets: "Roadside assets", hazards: "Road safety hazards" };
const MATCH_COLOUR: Record<string, string> = { confirmed: "#1E2A2F", probable: "#0A6B4E", uncertain: "#C59A00" };

export function History() {
  const { api, surveyId, session } = useApp();
  const survey = useSurvey();
  const cands = useAsync(() => (surveyId ? api.historyCandidates(surveyId) : Promise.resolve([])), [api, surveyId]);
  const comparable = (cands.data ?? []).filter((c) => c.alignment_status !== "not_comparable");
  const [picked, setPicked] = useState<string | null>(null);
  const compared = picked && comparable.some((c) => c.survey_id === picked) ? picked : (comparable[0]?.survey_id ?? null);
  const cmp = useAsync(
    () => (surveyId && compared ? api.historyCompare(surveyId, compared) : Promise.resolve(null)),
    [api, surveyId, compared],
  );
  const road = useAsync(
    () => (surveyId && comparable.length ? api.historyRoad(surveyId, comparable.map((c) => c.survey_id)) : Promise.resolve(null)),
    [api, surveyId, comparable.map((c) => c.survey_id).join(",")],
  );
  const reload = () => {
    cmp.reload();
    road.reload();
  };

  if (!surveyId || !survey) return <Empty title="Select a survey to compare it with other surveys of the same road." />;
  return (
    <section className="page">
      <h1>Survey history</h1>
      <p className="lede">
        Compares this survey with other surveys of the same road, always from the earlier survey to the later one. Matches are
        conservative and labelled confirmed, probable or uncertain. A defect missing from a later survey is never
        recorded as repaired unless an engineer says so. No deterioration forecast is made: that needs validated
        repeat field surveys, which do not exist yet.
      </p>
      {cands.status === "loading" && !cands.data ? (
        <Loading what="surveys of the same road" />
      ) : cands.status === "error" && !cands.data ? (
        <ErrorState error={cands.error} retry={cands.reload} what="other surveys" />
      ) : !comparable.length ? (
        <Empty title="No other survey of this road yet.">
          <p>
            History needs at least two processed surveys that follow the same road.
            {(cands.data ?? []).length ? ` ${(cands.data ?? []).length} nearby survey(s) do not overlap this road enough to compare.` : ""}
          </p>
        </Empty>
      ) : (
        <>
          <div className="panel row history-pick">
            <label>
              Compare with
              <select value={compared ?? ""} onChange={(e) => setPicked(e.target.value)}>
                {comparable.map((c) => (
                  <option key={c.survey_id} value={c.survey_id}>
                    {shortId(c.survey_id)}, {c.capture_started_utc ? dateTime(c.capture_started_utc) : "date unknown"}, overlap{" "}
                    {percent(c.overlap_fraction)} ({c.direction} direction)
                  </option>
                ))}
              </select>
            </label>
            <span className="muted small">
              Selected survey: <code>{shortId(surveyId)}</code> <OriginBadge origin={originOf(survey.data_status)} />
            </span>
          </div>
          {cmp.status === "loading" && !cmp.data ? (
            <Loading what="the comparison" />
          ) : cmp.status === "error" && !cmp.data ? (
            <ErrorState error={cmp.error} retry={cmp.reload} what="the comparison" />
          ) : cmp.data ? (
            <Comparison data={cmp.data} canDecide={can.decide(session.role)} onChanged={reload} />
          ) : null}
          <h2>Recurring hazard locations</h2>
          {road.status === "loading" && !road.data ? (
            <Loading what="recurring hazard locations" />
          ) : road.status === "error" && !road.data ? (
            <ErrorState error={road.error} retry={road.reload} what="recurring hazards" />
          ) : !road.data?.recurring_hazard_locations.length ? (
            <Empty title="No hazard location appears in more than one survey." />
          ) : (
            <div className="table-wrap">
              <table className="ledger">
                <caption>
                  Locations with hazards in two or more of the {1 + (road.data?.surveys.length ?? 0)} surveys of this road, on the chainage of the earliest
                  survey ({shortId(road.data.reference.survey_id)}).
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Chainage</th>
                    <th scope="col">Status</th>
                    <th scope="col" className="num">Surveys</th>
                    <th scope="col">Categories</th>
                    <th scope="col">Seen in</th>
                  </tr>
                </thead>
                <tbody>
                  {road.data.recurring_hazard_locations.map((l, i) => (
                    <tr key={i}>
                      <th scope="row">{chainage(l.reference_chainage_m)}</th>
                      <td>
                        <StatusChip status={l.status} />
                      </td>
                      <td className="num">{l.survey_count}</td>
                      <td>{l.categories.map(humanise).join(", ")}</td>
                      <td className="small">
                        {l.surveys.map((s) => `${shortId(s.survey_id)} (${s.capture_started_utc ? s.capture_started_utc.slice(0, 10) : "date unknown"})`).join(", ")}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <h2>Maintenance history</h2>
          <Timeline entries={road.data?.maintenance_timeline ?? []} />
          {can.decide(session.role) ? <InterventionForm surveyId={surveyId} onSaved={reload} /> : null}
        </>
      )}
    </section>
  );
}

function StatusChip({ status }: { status: string }) {
  const s = statusInfo(status);
  return (
    <span className={`hstatus tone-${s.tone}`} title={s.hint}>
      {s.label}
    </span>
  );
}

function Comparison({ data, canDecide, onChanged }: { data: HistoryCompare; canDecide: boolean; onChanged: () => void }) {
  const al = data.alignment;
  const [layer, setLayer] = useState<HistoryLayer>("defects");
  return (
    <>
      <p className="history-align">
        Earlier survey <code>{shortId(data.reference.survey_id)}</code> ({data.reference.capture_started_utc?.slice(0, 10) ?? "date unknown"}), later
        survey <code>{shortId(data.compared.survey_id)}</code> ({data.compared.capture_started_utc?.slice(0, 10) ?? "date unknown"}); order from{" "}
        {data.chronology.basis.startsWith("capture") ? "capture dates" : "upload times, because the capture dates are equal or missing"}. Chainage is the
        earlier survey's.
      </p>
      <p className="history-align">
        {al.status === "not_comparable" ? (
          <>The surveys cannot be compared: {al.notes.join("; ")}.</>
        ) : (
          <>
            Alignment <strong>{al.status}</strong>: {percent(al.overlap_fraction)} of the later path lies within {al.corridor_m} m of the earlier survey's road,
            covering {al.reference_overlap_m ? `${chainage(al.reference_overlap_m[0])} to ${chainage(al.reference_overlap_m[1])}` : "an unknown stretch"},
            driven in the {al.direction} direction. The two GNSS tracks agree to {metres(al.registration_sigma_m, 1)} (1σ), which is added
            to every match's uncertainty.
            {al.notes.length ? ` ${al.notes.join(" ")}` : ""}
          </>
        )}
      </p>
      <HistoryMap data={data} />
      <div className="tabs" role="tablist" aria-label="Layers">
        {(Object.keys(LAYER_TITLE) as HistoryLayer[]).map((l) => (
          <button key={l} role="tab" type="button" aria-selected={layer === l} className="tab" onClick={() => setLayer(l)}>
            {LAYER_TITLE[l]} <span className="count">{data.layers[l].records.length}</span>
          </button>
        ))}
      </div>
      <LayerTable data={data} layer={layer} canDecide={canDecide} onChanged={onChanged} />
      <h2>Width variation</h2>
      <WidthCompare bins={data.width} />
      <h2>Road condition change</h2>
      <ConditionStrip data={data} />
    </>
  );
}

function LayerTable({ data, layer, canDecide, onChanged }: { data: HistoryCompare; layer: HistoryLayer; canDecide: boolean; onChanged: () => void }) {
  const { api } = useApp();
  const L = data.layers[layer];
  const rows = useMemo(() => pairRows(L.records), [L.records]);
  const matchOf = new Map(L.matches.map((m) => [m.reference_id, m]));
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  async function decide(kind: "match_confirm" | "match_reject" | "repair_confirmed" | "repair_not_confirmed", ref: HistoryRecord, cmp?: HistoryRecord | null) {
    let comment: string | undefined;
    if (kind.startsWith("repair")) {
      const c = window.prompt("What did you see on site? This note is stored with the decision.");
      if (c === null) return; // cancelled: nothing recorded
      comment = c.trim() || undefined;
    }
    setMsg(null);
    try {
      await api.historyDecision({
        kind,
        layer,
        reference_survey_id: data.reference.survey_id,
        reference_record_id: ref.record_id,
        survey_id: data.compared.survey_id,
        record_id: cmp?.record_id,
        comment,
      });
      setMsg({ ok: true, text: "Decision saved." });
      onChanged();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.detail : (e as Error).message });
    }
  }
  const summary = Object.entries(L.summary)
    .map(([k, v]) => `${v} ${statusInfo(k).label.toLowerCase()}`)
    .join(", ");
  return (
    <div className="panel">
      <p className="small">
        {summary || "No records in either survey."}{" "}
        <span className="muted">
          Detection run: earlier survey {L.detection_run.reference ? "yes" : "no"}, later survey {L.detection_run.compared ? "yes" : "no"}.
        </span>
      </p>
      {msg ? <p className={msg.ok ? "form-ok" : "form-error"} role={msg.ok ? "status" : "alert"}>{msg.text}</p> : null}
      {!rows.length ? (
        <Empty title={`No ${LAYER_TITLE[layer].toLowerCase()} in either survey.`}>
          <p>
            {layer === "hazards" ? "Hazards come from the fusion stage." : "These records come from camera detection, which needs video, calibrations and a detection model."}
          </p>
        </Empty>
      ) : (
        <div className="table-wrap">
          <table className="ledger compact">
            <thead>
              <tr>
                <th scope="col">Chainage</th>
                <th scope="col">Earlier survey</th>
                <th scope="col">Later survey</th>
                <th scope="col">Match</th>
                <th scope="col">Status</th>
                {canDecide ? <th scope="col">Engineer decision</th> : null}
              </tr>
            </thead>
            <tbody>
              {rows.map(({ ref, cmp }) => {
                const m: HistoryMatch | undefined = ref ? matchOf.get(ref.record_id) : undefined;
                const st = (ref ?? cmp)!.status;
                return (
                  <tr key={(ref?.record_id ?? "") + (cmp?.record_id ?? "")}>
                    <th scope="row">{chainage((ref ?? cmp)!.reference_chainage_m)}</th>
                    <td>{ref ? <Rec r={ref} /> : <span className="muted">not detected</span>}</td>
                    <td>{cmp ? <Rec r={cmp} /> : <span className="muted">not detected</span>}</td>
                    <td className="small">
                      {m ? (
                        <span title={m.reasons.join("; ")}>
                          <span className={`mclass mclass-${m.match_class}`}>{MATCH_LABEL[m.match_class]}</span>
                          <br />
                          {m.separation_m !== null ? `${metres(m.separation_m, 1)} apart` : "by chainage only"}, z {m.z.toFixed(2)}
                        </span>
                      ) : (
                        <span className="muted">none</span>
                      )}
                    </td>
                    <td>
                      <StatusChip status={st} />
                      {(ref ?? cmp)!.notes.length ? <p className="muted small">{(ref ?? cmp)!.notes.join(" ")}</p> : null}
                    </td>
                    {canDecide ? (
                      <td className="decide">
                        {m && ref && cmp && m.match_class !== "confirmed" ? (
                          <>
                            <button type="button" className="btn btn-quiet" onClick={() => decide("match_confirm", ref, cmp)}>Confirm match</button>
                            <button type="button" className="btn btn-quiet" onClick={() => decide("match_reject", ref, cmp)}>Not the same</button>
                          </>
                        ) : null}
                        {layer === "defects" && ref && !cmp && ref.status === "potentially_repaired" ? (
                          <>
                            <button type="button" className="btn btn-quiet" onClick={() => decide("repair_confirmed", ref)}>Repair seen on site</button>
                            <button type="button" className="btn btn-quiet" onClick={() => decide("repair_not_confirmed", ref)}>Not repaired</button>
                          </>
                        ) : null}
                      </td>
                    ) : null}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Rec({ r }: { r: HistoryRecord }) {
  return (
    <span className="small">
      {humanise(r.category)} <code title={r.record_id}>{shortId(r.record_id)}</code>
      <br />
      <span className="muted">
        {r.position_sigma_m !== null ? `σ ${metres(r.position_sigma_m, 1)}` : "no position σ"}, {r.verification.replace(/_/g, " ")}
      </span>
    </span>
  );
}

function WidthCompare({ bins }: { bins: WidthBin[] }) {
  const usable = bins.filter((b) => b.reference_median_m !== null || b.compared_median_m !== null);
  if (!usable.length) {
    return (
      <Empty title="No width measurements to compare.">
        <p>Width needs video and calibrations in both surveys; without them the comparison is unavailable rather than estimated.</p>
      </Empty>
    );
  }
  const W = 1000,
    H = 200;
  const c1 = Math.max(...bins.map((b) => b.chainage_end_m));
  const hi = Math.ceil(Math.max(4, ...usable.flatMap((b) => [b.reference_median_m ?? 0, b.compared_median_m ?? 0])) + 1);
  const x = scale(0, c1, 44, W - 10);
  const y = scale(0, hi, H - 22, 10);
  const bar = (b: WidthBin, side: "reference" | "compared", dx: number, colour: string) => {
    const m = side === "reference" ? b.reference_median_m : b.compared_median_m;
    const s = side === "reference" ? b.reference_sigma_m : b.compared_sigma_m;
    if (m === null) return null;
    const cx = (x(b.chainage_start_m) + x(b.chainage_end_m)) / 2 + dx;
    return (
      <g key={side}>
        {s !== null ? <line x1={cx} x2={cx} y1={y(m + 2 * s)} y2={y(Math.max(0, m - 2 * s))} stroke={colour} strokeWidth={2} /> : null}
        <circle cx={cx} cy={y(m)} r={4} fill={side === "reference" ? "#fff" : colour} stroke={colour} strokeWidth={2} />
      </g>
    );
  };
  return (
    <figure className="chart">
      <figcaption>
        Median carriageway width per {bins[0].chainage_end_m - bins[0].chainage_start_m} m of reference chainage: hollow = earlier survey, filled =
        later survey, bars = ± 2 uncertainties of the median. A change is reported only when the difference exceeds twice its uncertainty.
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Width comparison by chainage">
        {Array.from({ length: hi + 1 }, (_, v) => v).filter((v) => v % 2 === 0).map((v) => (
          <g key={v}>
            <line x1={44} x2={W - 10} y1={y(v)} y2={y(v)} stroke="#D3DBD8" />
            <text x={38} y={y(v) + 3} textAnchor="end" fontSize={10}>{v} m</text>
          </g>
        ))}
        {bins.map((b) => (
          <g key={b.chainage_start_m}>
            {b.result === "wider" || b.result === "narrower" ? (
              <rect x={x(b.chainage_start_m)} y={10} width={x(b.chainage_end_m) - x(b.chainage_start_m)} height={H - 32} fill="#EDB400" opacity={0.18} />
            ) : null}
            {bar(b, "reference", -4, "#4A5A5F")}
            {bar(b, "compared", 4, "#0A6B4E")}
          </g>
        ))}
      </svg>
      <table className="ledger compact">
        <thead>
          <tr>
            <th scope="col">Chainage</th>
            <th scope="col">Earlier (n)</th>
            <th scope="col">Later (n)</th>
            <th scope="col">Difference</th>
            <th scope="col">Result</th>
          </tr>
        </thead>
        <tbody>
          {bins.map((b) => (
            <tr key={b.chainage_start_m}>
              <th scope="row">{chainage(b.chainage_start_m)} to {chainage(b.chainage_end_m)}</th>
              <td>{b.reference_median_m !== null ? `${metres(b.reference_median_m, 2)} (${b.reference_n})` : <Unavailable />}</td>
              <td>{b.compared_median_m !== null ? `${metres(b.compared_median_m, 2)} (${b.compared_n})` : <Unavailable />}</td>
              <td>{b.difference_m !== null ? `${b.difference_m > 0 ? "+" : ""}${b.difference_m.toFixed(2)} ± ${b.difference_sigma_m!.toFixed(2)} m` : <Unavailable />}</td>
              <td>{humanise(b.result)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}

const BAND: Record<string, string> = { good: "#0A6B4E", fair: "#C59A00", poor: "#B42318", not_assessable: "#B9C4C0" };

function ConditionStrip({ data }: { data: HistoryCompare }) {
  const rows = data.condition;
  if (!rows.length) return <Empty title="No road segments to compare." />;
  const W = 1000;
  const c1 = Math.max(...rows.map((r) => r.chainage_end_m));
  const x = scale(0, c1, 90, W - 10);
  const changed = rows.filter((r) => r.change === "improved" || r.change === "worsened");
  return (
    <figure className="chart">
      <figcaption>
        Condition band per segment of the earlier survey (M13 screening bands, not a certified pavement index). {changed.length} of {rows.length} segment(s) changed band;
        {" "}{rows.filter((r) => r.change === "not_comparable").length} cannot be compared.
      </figcaption>
      <svg viewBox={`0 0 ${W} 84`} role="img" aria-label="Condition band before and after">
        <text x={84} y={24} textAnchor="end" fontSize={11}>Earlier</text>
        <text x={84} y={52} textAnchor="end" fontSize={11}>Later</text>
        {rows.map((r) => (
          <g key={r.road_segment_id}>
            <rect x={x(r.chainage_start_m)} y={12} width={x(r.chainage_end_m) - x(r.chainage_start_m) - 1} height={18} fill={BAND[r.reference_band ?? ""] ?? "#E4EAE8"}>
              <title>{chainage(r.chainage_start_m)}: {r.reference_band ?? "no band"}</title>
            </rect>
            <rect x={x(r.chainage_start_m)} y={40} width={x(r.chainage_end_m) - x(r.chainage_start_m) - 1} height={18} fill={BAND[r.compared_band ?? ""] ?? "#E4EAE8"}>
              <title>{chainage(r.chainage_start_m)}: {r.compared_band ?? "no band"} ({r.change})</title>
            </rect>
            {r.change === "worsened" || r.change === "improved" ? (
              <text x={(x(r.chainage_start_m) + x(r.chainage_end_m)) / 2} y={76} textAnchor="middle" fontSize={10}>
                {r.change === "worsened" ? "worse" : "better"}
              </text>
            ) : null}
          </g>
        ))}
      </svg>
    </figure>
  );
}

function Timeline({ entries }: { entries: { date: string; kind: string; title: string; by: string | null; notes: string | null; reference_chainage_start_m: number | null; reference_chainage_end_m: number | null; id: string }[] }) {
  if (!entries.length) return <Empty title="No maintenance history recorded for this road yet." />;
  const KIND: Record<string, string> = {
    intervention_recorded: "Intervention carried out",
    recommendation_approved_by_engineer: "Recommendation approved",
    recommendation_rejected_by_engineer: "Recommendation rejected",
    recommendation_needs_more_evidence: "Recommendation returned for evidence",
    repair_confirmed: "Repair confirmed on site",
    repair_not_confirmed: "Repair not confirmed on site",
  };
  return (
    <ol className="timeline">
      {entries.map((e) => (
        <li key={e.kind + e.id + e.date}>
          <span className="history-when">{e.date}</span>
          <span>
            <strong>{KIND[e.kind] ?? humanise(e.kind)}</strong>: {humanise(e.title)}
            {e.reference_chainage_start_m !== null ? `, ${chainage(e.reference_chainage_start_m)} to ${chainage(e.reference_chainage_end_m)}` : ""}
            {e.by ? <span className="muted"> by {e.by}</span> : null}
          </span>
          {e.notes ? <q>{e.notes}</q> : null}
        </li>
      ))}
    </ol>
  );
}

function InterventionForm({ surveyId, onSaved }: { surveyId: string; onSaved: () => void }) {
  const { api } = useApp();
  const [f, setF] = useState({ chainage_start_m: "", chainage_end_m: "", intervention: "pothole_patching", performed_on: "", notes: "" });
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  async function save(e: FormEvent) {
    e.preventDefault();
    setMsg(null);
    try {
      await api.addIntervention({
        survey_id: surveyId,
        chainage_start_m: Number(f.chainage_start_m),
        chainage_end_m: Number(f.chainage_end_m),
        intervention: f.intervention,
        performed_on: f.performed_on,
        notes: f.notes || null,
      });
      setMsg({ ok: true, text: "Intervention recorded." });
      setF({ ...f, chainage_start_m: "", chainage_end_m: "", notes: "" });
      onSaved();
    } catch (err) {
      setMsg({ ok: false, text: err instanceof ApiError ? err.detail : (err as Error).message });
    }
  }
  return (
    <form className="panel row-form" onSubmit={save}>
      <h3>Record a maintenance intervention</h3>
      <p className="muted small" style={{ width: "100%", margin: 0 }}>
        Located on this survey's chainage. Records cannot be edited afterwards; record a correction as a new entry.
      </p>
      <label>
        From chainage (m)
        <input type="number" min={0} step="0.1" required value={f.chainage_start_m} onChange={(e) => setF({ ...f, chainage_start_m: e.target.value })} />
      </label>
      <label>
        To chainage (m)
        <input type="number" min={0} step="0.1" required value={f.chainage_end_m} onChange={(e) => setF({ ...f, chainage_end_m: e.target.value })} />
      </label>
      <label>
        Intervention
        <select value={f.intervention} onChange={(e) => setF({ ...f, intervention: e.target.value })}>
          {["pothole_patching", "crack_sealing", "resurfacing", "edge_repair", "shoulder_repair", "drainage_cleaning", "signage_installed", "streetlight_repaired", "other"].map((x) => (
            <option key={x} value={x}>{humanise(x)}</option>
          ))}
        </select>
      </label>
      <label>
        Carried out on
        <input type="date" required value={f.performed_on} max={new Date().toISOString().slice(0, 10)} onChange={(e) => setF({ ...f, performed_on: e.target.value })} />
      </label>
      <label style={{ flexGrow: 1 }}>
        Notes
        <input value={f.notes} onChange={(e) => setF({ ...f, notes: e.target.value })} maxLength={4000} />
      </label>
      <button className="btn btn-primary" type="submit">Record intervention</button>
      {msg ? <p className={msg.ok ? "form-ok" : "form-error"} role={msg.ok ? "status" : "alert"}>{msg.text}</p> : null}
    </form>
  );
}

function HistoryMap({ data }: { data: HistoryCompare }) {
  const { api } = useApp();
  const segs = useAsync(() => api.segments(data.reference.survey_id), [api, data.reference.survey_id]);
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<MLMap | null>(null);
  const [ready, setReady] = useState(false);
  const fc = useMemo(() => {
    const pts = (["defects", "assets", "hazards"] as HistoryLayer[]).flatMap((l) =>
      data.layers[l].records
        .filter((r) => r.lon !== null && r.lat !== null)
        .map((r) => ({ type: "Feature" as const, geometry: { type: "Point" as const, coordinates: [r.lon!, r.lat!] }, properties: { survey: r.survey, tone: statusInfo(r.status).tone, id: r.record_id } })),
    );
    const byId = new Map((["defects", "assets", "hazards"] as HistoryLayer[]).flatMap((l) => data.layers[l].records.map((r) => [r.record_id, r] as const)));
    const lines = (["defects", "assets", "hazards"] as HistoryLayer[]).flatMap((l) =>
      data.layers[l].matches.flatMap((m) => {
        const a = byId.get(m.reference_id),
          b = byId.get(m.record_id);
        if (!a || !b || a.lon === null || b.lon === null) return [];
        return [{ type: "Feature" as const, geometry: { type: "LineString" as const, coordinates: [[a.lon, a.lat!], [b.lon, b.lat!]] }, properties: { cls: m.match_class } }];
      }),
    );
    return { pts, lines };
  }, [data]);

  useEffect(() => {
    if (!el.current) return;
    let m: MLMap;
    try {
      const style: StyleSpecification = { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": "#E4EAE8" } }] };
      m = new maplibregl.Map({ container: el.current, style, attributionControl: false });
    } catch {
      return;
    }
    map.current = m;
    m.addControl(new maplibregl.NavigationControl({ visualizePitch: false }), "top-right");
    m.on("load", () => {
      for (const id of ["road", "links", "points"]) m.addSource(id, { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({ id: "road", type: "line", source: "road", paint: { "line-color": "#3B4A4F", "line-width": 6 } });
      m.addLayer({
        id: "links",
        type: "line",
        source: "links",
        paint: { "line-width": 2.5, "line-color": ["match", ["get", "cls"], "confirmed", MATCH_COLOUR.confirmed, "probable", MATCH_COLOUR.probable, MATCH_COLOUR.uncertain] },
      });
      m.addLayer({
        id: "points",
        type: "circle",
        source: "points",
        paint: {
          "circle-radius": 6,
          "circle-color": ["case", ["==", ["get", "survey"], "reference"], "#FFFFFF", ["match", ["get", "tone"], "change", "#B42318", "attention", "#EDB400", "same", "#0A6B4E", "#5B7083"]],
          "circle-stroke-width": 2.5,
          "circle-stroke-color": ["match", ["get", "tone"], "change", "#B42318", "attention", "#C59A00", "same", "#0A6B4E", "#5B7083"],
        },
      });
      setReady(true);
    });
    return () => {
      m.remove();
      map.current = null;
      setReady(false);
    };
  }, []);

  useEffect(() => {
    const m = map.current;
    if (!m || !ready) return;
    const road = (segs.data?.features ?? []) as SegmentFeature[];
    (m.getSource("road") as GeoJSONSource).setData({ type: "FeatureCollection", features: road } as never);
    (m.getSource("links") as GeoJSONSource).setData({ type: "FeatureCollection", features: fc.lines } as never);
    (m.getSource("points") as GeoJSONSource).setData({ type: "FeatureCollection", features: fc.pts } as never);
    const b = boundsOf(road) ?? boundsOf(fc.pts);
    if (b) m.fitBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 40, duration: 0, maxZoom: 19 });
  }, [ready, segs.data, fc]);

  return (
    <div className="map-wrap">
      <div ref={el} className="map map-history" role="region" aria-label="Map of the two surveys with matched records linked" />
      <div className="legend">
        <span><i style={{ background: "#fff", border: "2px solid #5B7083" }} /> Earlier survey</span>
        <span><i style={{ background: "#5B7083" }} /> Later survey</span>
        <span><i style={{ background: "#B42318" }} /> New / recurring</span>
        <span><i style={{ background: "#EDB400" }} /> Potentially repaired (verify)</span>
        <span><i style={{ background: "#0A6B4E" }} /> Unchanged</span>
        {Object.entries(MATCH_COLOUR).map(([k, c]) => (
          <span key={k}><i className="legend-line" style={{ background: c }} /> {MATCH_LABEL[k]}</span>
        ))}
      </div>
    </div>
  );
}
