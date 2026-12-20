import { useState } from "react";
import { ApiError, can } from "../api";
import { useApp } from "../context";
import { dateTime, humanise } from "../format";
import { useAsync, useInterval } from "../hooks";
import type { Job } from "../types";
import { Empty, ErrorState, Loading } from "./ui";

// The pipeline order (docs/BACKEND.md); stages are a real sequence, so they are numbered.
const STAGE_LABEL: Record<string, string> = {
  ingest: "Ingest and time alignment",
  align: "Road alignment",
  orient: "Phone orientation",
  motion: "Vibration analysis",
  width: "Carriageway width",
  damage_detection: "Road damage detection",
  asset_detection: "Roadside asset detection",
  tracking: "Multi-frame tracking",
  geolocation: "Object geolocation",
  hazards: "Hazard evidence fusion",
  assessment: "Assessment and recommendations",
};

export function Processing() {
  const { api, surveyId, session, refreshSurveys } = useApp();
  const st = useAsync(() => (surveyId ? api.jobs(surveyId) : Promise.resolve([] as Job[])), [api, surveyId]);
  const active = !!st.data?.some((j) => j.status === "queued" || j.status === "running");
  useInterval(st.reload, 3000, active);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  async function act(fn: () => Promise<unknown>, ok: string) {
    setMsg(null);
    try {
      await fn();
      setMsg({ ok: true, text: ok });
      st.reload();
      refreshSurveys();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.detail : (e as Error).message });
    }
  }

  if (!surveyId) return <Empty title="Select a survey to see its processing." />;
  return (
    <section className="page">
      <h1>Processing</h1>
      <div className="row">
        <p className="lede">
          Each job runs the pipeline stages in order. Stages whose inputs are missing are skipped with the reason, never
          filled in. {active ? "This page refreshes every 3 seconds while a job is queued or running." : ""}
        </p>
        {can.process(session.role) ? (
          <button type="button" className="btn btn-primary" onClick={() => act(() => api.process(surveyId), "Processing requested.")}>
            Request processing
          </button>
        ) : null}
      </div>
      {msg ? (
        <p className={msg.ok ? "form-ok" : "form-error"} role={msg.ok ? "status" : "alert"}>
          {msg.text}
        </p>
      ) : null}
      {st.status === "loading" && !st.data ? (
        <Loading what="processing jobs" />
      ) : st.status === "error" && !st.data ? (
        <ErrorState error={st.error} retry={st.reload} what="processing jobs" />
      ) : !st.data!.length ? (
        <Empty title="This survey has not been processed yet." />
      ) : (
        st.data!.map((j) => (
          <article key={j.job_id} className={`panel job job-${j.status}`}>
            <header className="job-head">
              <h2>
                Job {j.job_id.slice(0, 8)} <span className={`status status-${j.status}`}>{humanise(j.status)}</span>
              </h2>
              <p className="muted small">
                Requested {dateTime(j.created_at)}
                {j.finished_at ? `, finished ${dateTime(j.finished_at)}` : ""}. Attempt {j.attempts} of {j.max_attempts}.
              </p>
              {j.status === "failed" && can.retry(session.role) ? (
                <button type="button" className="btn" onClick={() => act(() => api.retryJob(j.job_id), "Job re-queued.")}>
                  Retry job
                </button>
              ) : null}
            </header>
            {j.error ? <p className="form-error">{j.error}</p> : null}
            <ProgressBar job={j} />
            <ol className="stages">
              {j.stages.map((s) => (
                <li key={s.stage} className={`stage stage-${s.status}`}>
                  <span className="stage-name">{STAGE_LABEL[s.stage] ?? humanise(s.stage)}</span>
                  <span className="stage-status">{s.status === "reused" ? "Reused earlier result" : humanise(s.status)}</span>
                  {s.reason ? <span className="stage-reason">{s.reason}</span> : null}
                  {s.error ? <span className="stage-reason form-error">{s.error}</span> : null}
                </li>
              ))}
            </ol>
            {!j.stages.length ? <p className="muted small">No stage has reported yet.</p> : null}
          </article>
        ))
      )}
    </section>
  );
}

function ProgressBar({ job }: { job: Job }) {
  const total = Object.keys(STAGE_LABEL).length;
  const done = job.stages.filter((s) => s.status !== "failed").length;
  const pct = job.status === "succeeded" ? 100 : Math.round((done / total) * 100);
  return (
    <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label="Stages reported">
      <span style={{ width: `${pct}%` }} />
      <em>
        {done} of {total} stages reported
      </em>
    </div>
  );
}
