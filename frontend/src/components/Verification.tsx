import { ApiError } from "../api";
import { useApp } from "../context";
import { humanise, metres } from "../format";
import { useAsync } from "../hooks";
import type { VerificationRecordView } from "../types";
import { ErrorState, Loading, Unavailable } from "./ui";

const CLASS_LABEL: Record<string, string> = {
  supporting: "Supporting",
  conflicting: "Conflicting",
  missing: "Missing",
  insufficient: "Insufficient",
  invalid: "Invalid",
};

/** M24: the model-side verdict and its classified evidence, with the engineer's decision shown separately. */
export function VerificationPanel({ surveyId, hazardId }: { surveyId: string; hazardId: string }) {
  const { api } = useApp();
  const st = useAsync(async () => {
    try {
      return await api.verification(surveyId, hazardId);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return null;
      throw e;
    }
  }, [api, surveyId, hazardId]);
  if (st.status === "loading" && st.data === undefined) return <Loading what="the evidence verification" />;
  if (st.status === "error") return <ErrorState error={st.error} retry={st.reload} what="the evidence verification" />;
  const r: VerificationRecordView | null | undefined = st.data;
  if (!r) return <Unavailable reason="no verification record (survey processed before M24, or not a fused hazard)" />;
  return (
    <div className="verification">
      <dl className="facts">
        <div>
          <dt>Model evidence verdict</dt>
          <dd>
            {humanise(r.prediction_status)} → {humanise(r.decision)}
          </dd>
        </div>
        <div>
          <dt>Engineer decision (separate)</dt>
          <dd>{humanise(r.engineer_status_live)}</dd>
        </div>
        <div>
          <dt>Independent observations</dt>
          <dd>
            {Object.entries(r.independent_observations)
              .filter(([, n]) => n > 0)
              .map(([k, n]) => `${k} ${n}`)
              .join(", ") || "none"}
          </dd>
        </div>
        <div>
          <dt>Location uncertainty</dt>
          <dd>
            {r.location_uncertainty?.radius_95_m != null ? (
              <>95 % within {metres(r.location_uncertainty.radius_95_m)}</>
            ) : (
              <Unavailable reason={r.location_unavailable_reason ?? "not from an object position"} />
            )}
          </dd>
        </div>
        <div>
          <dt>Measurement</dt>
          <dd>{r.measurement_uncertainty ? "measured (see width)" : <Unavailable reason={r.measurement_unavailable_reason ?? "not measured"} />}</dd>
        </div>
      </dl>
      <p className="muted small">
        A model verdict is never a confirmation: only an engineer's review confirms a finding.
        {r.decision === "accepted_as_candidate" ? " Accepted here means: a well-supported candidate for review." : ""}
      </p>
      <ul className="plain small">
        {r.rationale.map((x, i) => (
          <li key={i}>{x}</li>
        ))}
      </ul>
      <table className="small">
        <caption className="sr-only">Evidence by factor</caption>
        <thead>
          <tr>
            <th scope="col">Factor</th>
            <th scope="col">Evidence</th>
            <th scope="col">Why</th>
          </tr>
        </thead>
        <tbody>
          {r.evidence.map((e) => (
            <tr key={e.factor} data-class={e.classification}>
              <td>{humanise(e.factor)}</td>
              <td>{CLASS_LABEL[e.classification] ?? e.classification}</td>
              <td>{e.explanation}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
