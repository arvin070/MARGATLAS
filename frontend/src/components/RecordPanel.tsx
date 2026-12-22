import { useApp } from "../context";
import { chainage, humanise, metres, radius95, shortId } from "../format";
import { useAsync } from "../hooks";
import { available } from "../provenance";
import type { Assessment, LayerName, ReviewLayer } from "../types";
import { EvidenceList } from "./Evidence";
import { ReviewForm, ReviewHistory } from "./ReviewForm";
import { VerificationPanel } from "./Verification";
import { ConfidenceBar, ErrorState, Field, Loading, OriginOf, PriorityChip, SeverityChip, Unavailable, VerificationBadge } from "./ui";

const TYPE_KEYS = ["hazard_type", "defect_class", "asset_class", "candidate_type", "kind"] as const;

export function RecordPanel({
  layer,
  id,
  assessments,
  onClose,
  onChanged,
}: {
  layer: LayerName;
  id: string;
  assessments: Assessment[];
  onClose: () => void;
  onChanged: () => void;
}) {
  const { api } = useApp();
  const st = useAsync(async () => {
    const [d, history] = await Promise.all([
      api.record(layer, id),
      layer === "motion" ? Promise.resolve([]) : api.reviewHistory(layer as ReviewLayer, id),
    ]);
    return { ...d, history };
  }, [api, layer, id]);
  const a = assessments.find((x) => x.subject_id === id);

  return (
    <aside className="record-panel" aria-label="Selected record">
      <div className="record-head">
        <button type="button" className="btn btn-quiet close" onClick={onClose} aria-label="Close record">
          Close
        </button>
      </div>
      {st.status === "loading" && !st.data ? (
        <Loading what="the record" />
      ) : st.status === "error" && !st.data ? (
        <ErrorState error={st.error} retry={st.reload} what="this record" />
      ) : (
        (() => {
          const d = st.data!;
          const p = d.feature.properties;
          const rec = d.record as Record<string, unknown>;
          const type = TYPE_KEYS.map((k) => p[k]).find(Boolean) as string | undefined;
          const sigma = p.position_sigma_m;
          const flags = (rec.quality_flags as string[] | undefined) ?? [];
          const explanation = (rec.fusion_explanation as string[] | undefined) ?? [];
          const modalities = (rec.modalities_used as string[] | undefined) ?? [];
          return (
            <>
              <h2>{humanise(type)}</h2>
              <p className="muted small" title={p.id}>
                {humanise(layer)} record {shortId(p.id)}
              </p>
              <div className="badges">
                <OriginOf survey={p.survey_data_status} record={p.record_data_status} />
                {layer !== "motion" ? <VerificationBadge status={p.review_status} /> : null}
                <PriorityChip level={a?.inspection_priority_level ?? p.review_priority_level} />
                {a ? <SeverityChip level={a.severity_level} /> : null}
              </div>

              <section>
                <h3>Confidence and uncertainty</h3>
                <p className="muted small">Shown separately: whether it exists, how reliable the severity is, and where it is.</p>
                <ConfidenceBar label="Detection confidence (does it exist?)" value={p.detection_confidence} />
                {a ? <ConfidenceBar label="Measurement confidence (severity reliability)" value={a.measurement_confidence} /> : null}
                {a?.measurement_confidence_rationale ? <p className="small">{a.measurement_confidence_rationale}</p> : null}
                <dl className="facts">
                  <Field label="Position uncertainty">
                    {available(sigma) ? (
                      <>
                        {metres(sigma)} (1σ), 95 % within {metres(radius95(sigma))}
                      </>
                    ) : (
                      <Unavailable reason="no position estimate" />
                    )}
                  </Field>
                  {rec.position_status ? <Field label="Position basis">{humanise(String(rec.position_status))}</Field> : null}
                  {layer === "width" ? (
                    <Field label="Width">
                      {available(p.width_m) ? `${metres(p.width_m, 2)} ± ${metres(p.width_sigma_m, 2)}` : <Unavailable reason="sample rejected" />}
                    </Field>
                  ) : null}
                </dl>
              </section>

              <section>
                <h3>Details</h3>
                <dl className="facts">
                  <Field label="Chainage">{chainage(p.chainage_m ?? a?.chainage_m)}</Field>
                  {p.evidence_status ? <Field label="Evidence">{humanise(p.evidence_status)}</Field> : null}
                  {modalities.length ? <Field label="Sensors used">{modalities.join(", ")}</Field> : null}
                  {a ? <Field label="Inspection priority score">{a.inspection_priority_score.toFixed(1)} of 100</Field> : null}
                  {a && Object.keys(a.vulnerable_road_users ?? {}).length ? (
                    <Field label="Road users affected">
                      <ul className="plain">
                        {Object.entries(a.vulnerable_road_users).map(([k, v]) => (
                          <li key={k}>
                            {humanise(k)}: {v}
                          </li>
                        ))}
                      </ul>
                    </Field>
                  ) : null}
                  {flags.length ? <Field label="Quality flags">{flags.map(humanise).join(", ")}</Field> : null}
                  <Field label="Processing run">
                    <code>{p.run_id}</code>
                  </Field>
                </dl>
                {explanation.length ? (
                  <details>
                    <summary>How the evidence was combined</summary>
                    <ol className="small">
                      {explanation.map((x, i) => (
                        <li key={i}>{x}</li>
                      ))}
                    </ol>
                  </details>
                ) : null}
                {a?.rules_applied?.length ? <p className="muted small">Assessment rules applied: {a.rules_applied.join(", ")}</p> : null}
              </section>

              {layer === "hazards" && p.survey_id ? (
                <section>
                  <h3>Evidence verification</h3>
                  <VerificationPanel surveyId={p.survey_id} hazardId={p.id} />
                </section>
              ) : null}

              <section>
                <h3>Supporting evidence</h3>
                <EvidenceList evidence={d.evidence} />
              </section>

              {layer !== "motion" ? (
                <section>
                  <h3>Engineer review</h3>
                  <ReviewForm
                    layer={layer as ReviewLayer}
                    targetId={p.id}
                    currentStatus={p.review_status ?? "unreviewed"}
                    onDone={() => {
                      st.reload();
                      onChanged();
                    }}
                  />
                  <h4>History</h4>
                  <ReviewHistory entries={d.history} />
                </section>
              ) : (
                <p className="muted small">Vibration events are inputs to hazard records; review the hazard record instead.</p>
              )}
            </>
          );
        })()
      )}
    </aside>
  );
}
