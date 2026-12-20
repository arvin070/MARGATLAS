import { useApp } from "../context";
import { dateTime, length, shortId } from "../format";
import { originOf } from "../provenance";
import type { Overview, SurveyOverview } from "../types";
import { Empty, OriginBadge, Unavailable } from "./ui";

function sum(o: Record<string, number>) {
  return Object.values(o).reduce((a, b) => a + b, 0);
}

function verified(s: SurveyOverview) {
  const r = s.hazards_by_review_status;
  return (r.confirmed ?? 0) + (r.corrected ?? 0);
}

export function OverviewView({ overview }: { overview: Overview }) {
  const { navigate, session } = useApp();
  const { surveys, totals } = overview;
  if (!surveys.length) {
    return (
      <section className="page">
        <h1>Road network overview</h1>
        <Empty title="No surveys have been uploaded yet.">
          <p>
            Upload a survey package recorded with the MARGATLAS phone app. Once processed, its road alignment, hazards
            and inspection priorities appear here.
          </p>
          {["admin", "analyst", "surveyor"].includes(session.role) ? (
            <button type="button" className="btn btn-primary" onClick={() => navigate("surveys")}>
              Upload a survey
            </button>
          ) : null}
        </Empty>
      </section>
    );
  }
  const hazards = surveys.reduce((a, s) => a + s.counts.hazards, 0);
  const ver = surveys.reduce((a, s) => a + verified(s), 0);
  const byStatus = Object.entries(totals.surveys_by_data_status)
    .map(([k, v]) => `${v} ${k}`)
    .join(", ");

  return (
    <section className="page">
      <h1>Road network overview</h1>
      <p className="lede">
        {totals.surveys} survey{totals.surveys === 1 ? "" : "s"} ({byStatus}) covering{" "}
        {totals.road_length_m !== null ? <strong>{length(totals.road_length_m)}</strong> : "an unmeasured length"} of
        surveyed alignment
        {totals.surveys_without_alignment ? ` (${totals.surveys_without_alignment} without an alignment yet)` : ""}.{" "}
        {hazards} hazard candidate{hazards === 1 ? "" : "s"} stored, {ver} verified by an engineer.
      </p>

      <div className="table-wrap">
        <table className="ledger">
          <caption>Surveys, most recent first. Counts are stored records; nothing here is estimated.</caption>
          <thead>
            <tr>
              <th scope="col">Survey</th>
              <th scope="col">Data</th>
              <th scope="col">Status</th>
              <th scope="col" className="num">
                Alignment length
              </th>
              <th scope="col">Hazards by inspection priority</th>
              <th scope="col">Verification</th>
              <th scope="col" className="num">
                Damage / assets
              </th>
              <th scope="col">Recommendations</th>
              <th scope="col">Uploaded</th>
            </tr>
          </thead>
          <tbody>
            {surveys.map((s) => {
              const total = s.counts.hazards;
              const v = verified(s);
              const recs = s.recommendations_by_approval;
              return (
                <tr key={s.survey_id}>
                  <th scope="row">
                    <button
                      type="button"
                      className="link"
                      onClick={() => navigate("map", s.survey_id)}
                      title={s.survey_id}
                    >
                      {shortId(s.survey_id)}
                    </button>
                  </th>
                  <td>
                    <OriginBadge origin={originOf(s.data_status)} />
                  </td>
                  <td>{s.status}</td>
                  <td className="num">{s.road_length_m !== null ? length(s.road_length_m) : <Unavailable reason="not processed" />}</td>
                  <td>
                    <PriorityBar counts={s.hazards_by_priority} />
                  </td>
                  <td>
                    {total ? (
                      <span className="progress-text">
                        <span className="mini-progress" aria-hidden>
                          <span style={{ width: `${(v / total) * 100}%` }} />
                        </span>
                        {v} of {total}
                      </span>
                    ) : (
                      <span className="muted">No hazards</span>
                    )}
                  </td>
                  <td className="num">
                    {s.counts.defects} / {s.counts.assets}
                  </td>
                  <td>
                    {sum(recs) ? (
                      <span>
                        {recs.pending_engineer_review ?? 0} awaiting, {recs.approved_by_engineer ?? 0} approved
                      </span>
                    ) : (
                      <span className="muted">None</span>
                    )}
                  </td>
                  <td>
                    {dateTime(s.uploaded_at)}
                    <span className="muted"> by {s.uploaded_by ?? "unknown"}</span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="footnote">
        Inspection priority (P1 highest to P4) is a screening order for site visits computed by documented rules. It
        is not a crash probability, a certified safety score or a repair approval.
      </p>
    </section>
  );
}

export function PriorityBar({ counts }: { counts: Record<string, number> }) {
  const total = sum(counts);
  if (!total) return <span className="muted">None</span>;
  const levels = ["P1", "P2", "P3", "P4"];
  return (
    <span className="prio-bar" aria-label={levels.map((l) => `${l}: ${counts[l] ?? 0}`).join(", ")}>
      {levels.map((l) =>
        counts[l] ? (
          <span key={l} className={`prio-seg priority-${l}`} style={{ flexGrow: counts[l] }} title={`${l}: ${counts[l]}`}>
            {l} {counts[l]}
          </span>
        ) : null,
      )}
    </span>
  );
}
