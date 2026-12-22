import { useApp } from "../context";
import { chainage, humanise } from "../format";
import { useAsync } from "../hooks";
import type { SafetyReport } from "../types";
import { Empty, ErrorState, Loading, PriorityChip } from "./ui";

/** M25: infrastructure hazard indicators for two-wheeler riders and pedestrians (screening, never approvals). */
export function Safety() {
  const { api, surveyId } = useApp();
  const st = useAsync(async () => (surveyId ? api.safety(surveyId) : null), [api, surveyId]);
  if (!surveyId) return <Empty title="Select a survey to see its road-safety indicators." />;
  if (st.status === "loading" && !st.data) return <Loading what="road-safety indicators" />;
  if (st.status === "error" && !st.data) return <ErrorState error={st.error} retry={st.reload} what="road-safety indicators" />;
  const r: SafetyReport = st.data!;
  return (
    <section className="page">
      <h1>Road safety: two-wheeler riders and pedestrians</h1>
      <p className="lede">{r.disclaimer}</p>
      {r.data_status === "synthetic" ? <p className="badge">SYNTHETIC survey: not field measurements</p> : null}

      <h2>Screening priorities</h2>
      {!r.items.length ? (
        <Empty title="No assessed hazards in this survey." />
      ) : (
        <table className="small">
          <thead>
            <tr>
              <th scope="col">Priority</th>
              <th scope="col">Category</th>
              <th scope="col">Chainage</th>
              <th scope="col">Two-wheeler / pedestrian</th>
              <th scope="col">History</th>
              <th scope="col">Evidence (M24) / engineer</th>
              <th scope="col">Why (score = sum of factors)</th>
            </tr>
          </thead>
          <tbody>
            {r.items.map((i) => (
              <tr key={i.id}>
                <td>
                  <PriorityChip level={i.level} /> {i.score.toFixed(1)}
                </td>
                <td>{i.category_label}</td>
                <td>{chainage(i.chainage_m)}</td>
                <td>
                  {i.two_wheeler_relevant ? "two-wheeler" : "–"} / {i.pedestrian_relevant ? "pedestrian" : "–"}
                </td>
                <td>
                  {humanise(i.history.status)}
                  {i.history.match_class ? ` (${i.history.match_class} match)` : ""}
                </td>
                <td>
                  {humanise(i.verification)} / {humanise(i.engineer_status)}
                </td>
                <td>
                  <ul className="plain">
                    {i.factors.map((f) => (
                      <li key={f.factor}>
                        {f.contribution >= 0 ? "+" : ""}
                        {f.contribution} {humanise(f.factor)}: {f.explanation}
                      </li>
                    ))}
                  </ul>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h2>Inspection recommendations (pending engineer approval)</h2>
      <ul className="plain">
        {r.recommendations.map((c) => (
          <li key={c.category}>
            <strong>{humanise(c.category)}</strong>:{" "}
            {c.approval_status === "not_generated" ? `not generated (${c.reason})` : `${c.items.length} item(s), pending engineer review`}
          </li>
        ))}
      </ul>

      <h2>Since the previous survey</h2>
      {r.history.available ? (
        <p>
          New {r.history.counts.new}, persistent {r.history.counts.persistent}, possibly persistent {r.history.counts.possibly_persistent},
          potentially resolved {r.history.potentially_resolved.length} (site verification required). {r.history.note}
        </p>
      ) : (
        <p className="muted">No earlier survey of this road is available, so nothing is compared.</p>
      )}

      <h2>Not assessed</h2>
      <ul className="plain small">
        {r.not_assessed.map((n) => (
          <li key={n.category}>
            {humanise(n.category)}: {n.reason}
          </li>
        ))}
      </ul>
    </section>
  );
}
