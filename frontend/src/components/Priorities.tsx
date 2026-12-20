import { useState } from "react";
import { useApp } from "../context";
import { chainage, humanise, percent, shortId } from "../format";
import { useAsync } from "../hooks";
import type { Recommendation } from "../types";
import { ReviewForm, ReviewHistory } from "./ReviewForm";
import { Empty, ErrorState, Loading, OriginBadge, PriorityChip, SeverityChip, Unavailable, VerificationBadge } from "./ui";
import { originOf } from "../provenance";

export function Priorities() {
  const { api, surveyId, refreshSurveys } = useApp();
  const st = useAsync(async () => {
    if (!surveyId) return null;
    const [assessments, recommendations] = await Promise.all([api.assessments(surveyId), api.recommendations(surveyId)]);
    return { assessments, recommendations };
  }, [api, surveyId]);
  const [open, setOpen] = useState<string | null>(null);

  if (!surveyId) return <Empty title="Select a survey to see its inspection priorities." />;
  if (st.status === "loading" && !st.data) return <Loading what="inspection priorities" />;
  if (st.status === "error" && !st.data) return <ErrorState error={st.error} retry={st.reload} what="inspection priorities" />;
  const { assessments, recommendations } = st.data!;
  const sorted = [...assessments].sort((a, b) => b.inspection_priority_score - a.inspection_priority_score);

  return (
    <section className="page">
      <h1>Inspection priorities</h1>
      <p className="lede">
        A screening order for site inspections, computed by the documented M13 rules. Severity, measurement confidence
        and detection confidence are separate columns and are never combined into a safety score. Nothing here is an
        approved repair: recommendations wait for an engineer.
      </p>

      <h2>Recommendations awaiting engineer decision</h2>
      {!recommendations.length ? (
        <Empty title="No recommendations for this survey.">
          <p>Recommendations appear after the assessment stage has run on hazards that meet a documented rule.</p>
        </Empty>
      ) : (
        <ul className="rec-list">
          {recommendations.map((r) => (
            <RecommendationCard key={r.recommendation_id} rec={r} open={open === r.recommendation_id} onToggle={() => setOpen(open === r.recommendation_id ? null : r.recommendation_id)} onChanged={() => {
                st.reload();
                refreshSurveys();
              }}
            />
          ))}
        </ul>
      )}

      <h2>Assessed hazards, highest priority first</h2>
      {!sorted.length ? (
        <Empty title="No assessed hazards for this survey." />
      ) : (
        <div className="table-wrap">
          <table className="ledger">
            <thead>
              <tr>
                <th scope="col">Priority</th>
                <th scope="col" className="num">
                  Score
                </th>
                <th scope="col">Hazard</th>
                <th scope="col">Chainage</th>
                <th scope="col">Severity</th>
                <th scope="col">Measurement confidence</th>
                <th scope="col">Detection confidence</th>
                <th scope="col">Verification</th>
                <th scope="col">Data</th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((a) => (
                <tr key={a.hazard_assessment_id}>
                  <td>
                    <PriorityChip level={a.inspection_priority_level} />
                  </td>
                  <td className="num">{a.inspection_priority_score.toFixed(1)}</td>
                  <th scope="row">
                    {humanise(a.hazard_type)}
                    <span className="muted small"> {humanise(a.category)}</span>
                  </th>
                  <td>{chainage(a.chainage_m)}</td>
                  <td>
                    <SeverityChip level={a.severity_level} />
                  </td>
                  <td>{percent(a.measurement_confidence)}</td>
                  <td>{a.detection_confidence !== null ? percent(a.detection_confidence) : <Unavailable />}</td>
                  <td>
                    <VerificationBadge status={a.verification_status === "engineer_confirmed" ? "confirmed" : "unreviewed"} />
                  </td>
                  <td>
                    <OriginBadge origin={originOf(a.provenance?.data_status)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="footnote">
        Verification in this table is as of the last assessment run. Decisions recorded since then are on the map record
        and are applied when the assessment is run again.
      </p>
    </section>
  );
}

function RecommendationCard({ rec, open, onToggle, onChanged }: { rec: Recommendation; open: boolean; onToggle: () => void; onChanged: () => void }) {
  const { api } = useApp();
  const hist = useAsync(() => (open ? api.reviewHistory("recommendations", rec.recommendation_id) : Promise.resolve([])), [api, open, rec.recommendation_id, rec.approval_status]);
  return (
    <li className="rec">
      <div className="rec-head">
        <PriorityChip level={rec.inspection_priority_level} />
        <div>
          <h3>{humanise(rec.intervention)}</h3>
          <p className="small">
            {rec.rationale}. {rec.chainage_start_m !== null ? `${chainage(rec.chainage_start_m)} to ${chainage(rec.chainage_end_m)}.` : ""} Rule {rec.rule_id},{" "}
            {rec.evidence_record_ids.length} evidence record(s).
          </p>
        </div>
        <div className="rec-status">
          <VerificationBadge status={rec.approval_status} />
          <OriginBadge origin={originOf(rec.provenance?.data_status)} />
        </div>
        <button type="button" className="btn btn-quiet" aria-expanded={open} onClick={onToggle}>
          {open ? "Close" : "Review"}
        </button>
      </div>
      {open ? (
        <div className="rec-body">
          <ul className="small constraints">
            {rec.constraints.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
          <p className="small muted">Evidence: {rec.evidence_record_ids.map(shortId).join(", ")}</p>
          <ReviewForm layer="recommendations" targetId={rec.recommendation_id} currentStatus={rec.approval_status} onDone={onChanged} />
          <h4>History</h4>
          {hist.data ? <ReviewHistory entries={hist.data} recommendation /> : <p className="muted small">Loading history…</p>}
        </div>
      ) : null}
    </li>
  );
}
