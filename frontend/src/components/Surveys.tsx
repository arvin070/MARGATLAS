import { useState, type FormEvent } from "react";
import { ApiError, can, sha256Hex } from "../api";
import { useApp } from "../context";
import { dateTime, length } from "../format";
import { originOf } from "../provenance";
import { Empty, OriginBadge, Unavailable } from "./ui";

interface Issue {
  severity?: string;
  code?: string;
  message?: string;
  path?: string;
}

export function Surveys() {
  const { api, session, surveys, refreshSurveys, setSurveyId, navigate } = useApp();
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [result, setResult] = useState<{ kind: "ok" | "error"; text: string; issues?: Issue[] } | null>(null);

  async function upload(e: FormEvent) {
    e.preventDefault();
    if (!file) return;
    setResult(null);
    try {
      setBusy("Computing checksum…");
      const sha = await sha256Hex(file);
      setBusy("Uploading and validating…");
      const r = await api.uploadSurvey(file, sha, file.name);
      setResult({
        kind: "ok",
        text: `Uploaded survey ${r.survey_id} (${r.data_status}). ${r.warnings.length} validation warning(s).`,
      });
      refreshSurveys();
      setSurveyId(r.survey_id);
    } catch (err) {
      if (err instanceof ApiError) {
        const body = err.body as { issues?: Issue[]; survey_id?: string } | undefined;
        const text =
          err.status === 409
            ? `This package was already uploaded${body?.survey_id ? ` as ${body.survey_id}` : ""}.`
            : err.status === 422
              ? "The package failed validation. Fix the issues below and upload it again."
              : err.status === 413
                ? "The package is larger than the server's upload limit."
                : err.detail;
        setResult({ kind: "error", text, issues: body?.issues });
      } else setResult({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(null);
    }
  }

  async function process(id: string) {
    setResult(null);
    try {
      const r = await api.process(id);
      setResult({ kind: "ok", text: r.created ? "Processing requested." : "Processing was already requested; showing that job." });
      navigate("processing", id);
    } catch (err) {
      setResult({ kind: "error", text: err instanceof ApiError ? err.detail : (err as Error).message });
    }
  }

  return (
    <section className="page">
      <h1>Surveys</h1>
      {can.upload(session.role) ? (
        <form className="panel upload" onSubmit={upload}>
          <h2>Upload a survey package</h2>
          <p className="muted">
            A zipped package exported by the phone app. The server checks its checksum, unpacks it safely and validates
            every file before it is stored.
          </p>
          <div className="row">
            <input
              type="file"
              accept=".zip,application/zip"
              aria-label="Survey package (.zip)"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
            <button className="btn btn-primary" type="submit" disabled={!file || !!busy}>
              {busy ?? "Upload package"}
            </button>
          </div>
        </form>
      ) : null}
      {result ? (
        <div className={result.kind === "ok" ? "notice notice-ok" : "notice notice-error"} role={result.kind === "ok" ? "status" : "alert"}>
          <p>{result.text}</p>
          {result.issues?.length ? (
            <ul className="issues">
              {result.issues.slice(0, 20).map((i, n) => (
                <li key={n}>
                  <strong>{i.severity ?? "issue"}</strong> {i.code ? <code>{i.code}</code> : null} {i.message}
                  {i.path ? <span className="muted"> ({i.path})</span> : null}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {!surveys.length ? (
        <Empty title="No surveys yet.">
          <p>{can.upload(session.role) ? "Upload a package above to start." : "Ask a surveyor or analyst to upload one."}</p>
        </Empty>
      ) : (
        <div className="table-wrap">
          <table className="ledger">
            <thead>
              <tr>
                <th scope="col">Survey id</th>
                <th scope="col">Data</th>
                <th scope="col">Status</th>
                <th scope="col">Last processing</th>
                <th scope="col" className="num">
                  Alignment length
                </th>
                <th scope="col">Uploaded</th>
                <th scope="col">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {surveys.map((s) => (
                <tr key={s.survey_id}>
                  <th scope="row">
                    <code>{s.survey_id}</code>
                  </th>
                  <td>
                    <OriginBadge origin={originOf(s.data_status)} />
                  </td>
                  <td>{s.status}</td>
                  <td>{s.last_job ? `${s.last_job.status}, ${dateTime(s.last_job.created_at)}` : <span className="muted">Never processed</span>}</td>
                  <td className="num">{s.road_length_m !== null ? length(s.road_length_m) : <Unavailable />}</td>
                  <td>
                    {dateTime(s.uploaded_at)} <span className="muted">by {s.uploaded_by ?? "unknown"}</span>
                  </td>
                  <td className="actions">
                    <button type="button" className="btn btn-quiet" onClick={() => navigate("map", s.survey_id)}>
                      Open map
                    </button>
                    {can.process(session.role) ? (
                      <button type="button" className="btn" onClick={() => process(s.survey_id)}>
                        {s.last_job ? "Process again" : "Process"}
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
