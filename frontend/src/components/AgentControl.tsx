import { ApiError } from "../api";
import { useApp } from "../context";
import { humanise } from "../format";
import { useAsync } from "../hooks";
import type { AgentRow, AgentTaskView, HealthReport, SurveyAgents } from "../types";
import { Empty, ErrorState, Loading } from "./ui";

function Tier({ a }: { a: AgentRow }) {
  if (a.field_validated) return <span className="badge">Field validated</span>;
  if (a.operational) return <span className="badge">Operational</span>;
  return <span className="badge muted">Registered only</span>;
}

function seconds(v: number | null | undefined) {
  return v == null ? "–" : `${v.toFixed(2)} s`;
}

function TaskTable({ title, tasks, reason }: { title: string; tasks: AgentTaskView[]; reason?: boolean }) {
  if (!tasks.length) return null;
  return (
    <>
      <h3>
        {title} ({tasks.length})
      </h3>
      <table className="small">
        <thead>
          <tr>
            <th scope="col">Task</th>
            <th scope="col">Agent</th>
            <th scope="col">State</th>
            <th scope="col">Attempts</th>
            <th scope="col">{reason ? "Reason" : "Outputs"}</th>
          </tr>
        </thead>
        <tbody>
          {tasks.map((t) => (
            <tr key={t.task}>
              <td>{humanise(t.task)}</td>
              <td>{t.agent_id}</td>
              <td>{t.state}</td>
              <td>{t.attempts}</td>
              <td>{reason ? t.reason : Object.values(t.outputs).join(", ") || "–"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function Timeline({ tasks }: { tasks: AgentTaskView[] }) {
  const ran = tasks.filter((t) => t.started_utc && t.finished_utc);
  if (!ran.length) return <p className="muted">No task has run yet.</p>;
  const t0 = Math.min(...ran.map((t) => Date.parse(t.started_utc!)));
  const t1 = Math.max(...ran.map((t) => Date.parse(t.finished_utc!)));
  const span = Math.max(1, t1 - t0);
  return (
    <ul className="plain timeline" aria-label="Execution timeline">
      {ran.map((t) => {
        const a = Date.parse(t.started_utc!) - t0;
        const b = Date.parse(t.finished_utc!) - t0;
        return (
          <li key={t.task} title={`${t.task}: ${((b - a) / 1000).toFixed(2)} s`}>
            <span className="tl-label">{humanise(t.task)}</span>
            <span className="tl-bar" style={{ marginLeft: `${(100 * a) / span}%`, width: `${Math.max(0.5, (100 * (b - a)) / span)}%` }} />
          </li>
        );
      })}
    </ul>
  );
}

export function AgentControl() {
  const { api, surveyId } = useApp();
  const reg = useAsync(() => api.agents(), [api]);
  const health = useAsync(async (): Promise<HealthReport | null> => {
    try {
      return await api.agentsHealth();
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) return null;
      throw e;
    }
  }, [api]);
  const sv = useAsync(async () => (surveyId ? api.surveyAgents(surveyId) : null), [api, surveyId]);

  if (reg.status === "loading" && !reg.data) return <Loading what="the agents" />;
  if (reg.status === "error" && !reg.data) return <ErrorState error={reg.error} retry={reg.reload} what="the agents" />;
  const r = reg.data!;
  const s: SurveyAgents | null | undefined = sv.data;
  const tasks = s?.tasks ?? [];
  const by = (st: string[]) => tasks.filter((t) => st.includes(t.state));
  return (
    <section className="page">
      <h1>Agent Control Centre</h1>
      <p className="lede">
        {r.counts.registered} agents registered, {r.counts.operational} operational on this deployment (tools installed and at least one
        successful task in a stored job), {r.counts.field_validated} field validated. A registered class alone is not a working agent.
      </p>
      <table className="small">
        <thead>
          <tr>
            <th scope="col">#</th>
            <th scope="col">Agent</th>
            <th scope="col">Status</th>
            <th scope="col">Tools here</th>
            <th scope="col">Evidence class</th>
            <th scope="col">Basis</th>
          </tr>
        </thead>
        <tbody>
          {r.agents.map((a) => (
            <tr key={a.agent_id}>
              <td>{a.number}</td>
              <td>
                {a.name} <span className="muted">v{a.version}</span>
              </td>
              <td>
                <Tier a={a} />
              </td>
              <td>{humanise(a.environment)}</td>
              <td>{humanise(a.validation_evidence)}</td>
              <td className="small">{a.operational_basis}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {health.data ? (
        <>
          <h2>Health ({health.data.status})</h2>
          <ul className="plain small">
            {health.data.checks.map((c) => (
              <li key={c.check}>
                <strong>{humanise(c.check)}</strong>: {c.status} — {c.detail}
              </li>
            ))}
          </ul>
        </>
      ) : null}

      <h2>Selected survey</h2>
      {!surveyId ? (
        <Empty title="Select a survey to see its processing by the agents." />
      ) : sv.status === "loading" && !s ? (
        <Loading what="the survey's agent tasks" />
      ) : sv.status === "error" ? (
        <ErrorState error={sv.error} retry={sv.reload} what="the survey's agent tasks" />
      ) : !s?.job ? (
        <Empty title="This survey has not been processed yet." />
      ) : (
        <>
          <p>
            Job {s.job.job_id}: {s.job.status} (attempt {s.job.attempts} of {s.job.max_attempts}); result: {s.result?.state ?? "–"}
          </p>
          {s.running.length ? <p>Active: {s.running.map(humanise).join(", ")}</p> : <p className="muted">No active task.</p>}
          <h3>Dependencies</h3>
          <ul className="plain small">
            {s.graph.map((g) => (
              <li key={g.task}>
                {humanise(g.task)} ({g.agent_id}){g.depends_on.length ? ` ← needs ${g.depends_on.join(", ")}` : ""}
                {g.uses_if_available.length ? `; uses ${g.uses_if_available.join(", ")} if available` : ""}
              </li>
            ))}
          </ul>
          <TaskTable title="Completed" tasks={by(["COMPLETED", "REVIEW_REQUIRED"])} />
          <TaskTable title="Blocked, skipped, failed or cancelled" tasks={by(["BLOCKED", "SKIPPED", "FAILED", "CANCELLED"])} reason />
          <h3>Timeline</h3>
          <Timeline tasks={tasks} />
          <h3>Measured resources</h3>
          <table className="small">
            <thead>
              <tr>
                <th scope="col">Task</th>
                <th scope="col">Duration</th>
                <th scope="col">CPU time</th>
                <th scope="col">Peak process RSS</th>
                <th scope="col">GPU (process)</th>
                <th scope="col">Device</th>
              </tr>
            </thead>
            <tbody>
              {tasks
                .filter((t) => t.telemetry?.duration_s != null)
                .map((t) => (
                  <tr key={t.task}>
                    <td>{humanise(t.task)}</td>
                    <td>{seconds(t.telemetry!.duration_s)}</td>
                    <td>{seconds(t.telemetry!.resources.cpu_s as number | undefined)}</td>
                    <td>{t.telemetry!.resources.rss_peak_mib != null ? `${t.telemetry!.resources.rss_peak_mib} MiB` : "–"}</td>
                    <td>{t.telemetry!.resources.gpu_process_peak_mib != null ? `${t.telemetry!.resources.gpu_process_peak_mib} MiB` : "not measured"}</td>
                    <td>{t.telemetry!.device}</td>
                  </tr>
                ))}
            </tbody>
          </table>
          <h3>Human review requests ({s.review_requests.length})</h3>
          <ul className="plain small">
            {s.review_requests.map((q, i) => (
              <li key={i}>
                {humanise(q.task)}: {q.reason}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
