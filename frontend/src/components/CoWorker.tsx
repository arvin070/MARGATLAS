import { useRef, useState, type FormEvent } from "react";
import { ApiError } from "../api";
import { useApp } from "../context";
import { humanise, shortId } from "../format";
import { Markdown } from "../markdown";
import type { CoworkerAnswer } from "../types";
import { Empty } from "./ui";

const EXAMPLES = [
  "Which road segments require urgent inspection?",
  "Where are the narrow carriageways?",
  "Show hazards near visible schools and bus stops",
  "Which road sections have damaged shoulders?",
  "Which hazards have appeared since the previous survey?",
  "Generate a draft inspection report",
  "Explain the evidence behind recommendation irec_…",
];

const LAYER_ROUTE: Record<string, string> = { hazards: "map", width: "map", assets: "map", defects: "map", assessments: "priorities", recommendations: "priorities" };

interface Turn {
  q: string;
  a?: CoworkerAnswer;
  error?: string;
}

export function CoWorker() {
  const { api, surveyId, navigate } = useApp();
  const [q, setQ] = useState("");
  const [useSurvey, setUseSurvey] = useState(true);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const citeRefs = useRef<Record<string, HTMLLIElement | null>>({});

  async function ask(question: string) {
    if (!question.trim()) return;
    setBusy(true);
    setTurns((t) => [...t, { q: question }]);
    try {
      const a = await api.coworkerAsk(question, useSurvey ? surveyId : null);
      setTurns((t) => t.map((x, i) => (i === t.length - 1 ? { ...x, a } : x)));
    } catch (e) {
      setTurns((t) => t.map((x, i) => (i === t.length - 1 ? { ...x, error: e instanceof ApiError ? e.detail : (e as Error).message } : x)));
    } finally {
      setBusy(false);
      setQ("");
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    ask(q);
  }

  return (
    <section className="page coworker">
      <h1>CoWorker</h1>
      <p className="lede">
        Ask about the surveys you may read. Answers come only from the stored records, through a fixed set of read-only
        tools, and every statement cites its source. The CoWorker cannot approve, change or delete anything, and it will
        not guess values the records do not hold.
      </p>
      <form className="panel ask" onSubmit={submit}>
        <label htmlFor="cw-q">Question</label>
        <textarea id="cw-q" rows={2} maxLength={1000} value={q} onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(q); } }} />
        <div className="row">
          <label className="check">
            <input type="checkbox" checked={useSurvey} onChange={() => setUseSurvey((v) => !v)} disabled={!surveyId} />
            Use the selected survey {surveyId ? <code>{shortId(surveyId)}</code> : "(none selected)"} when a question needs one
          </label>
          <button className="btn btn-primary" type="submit" disabled={busy || !q.trim()}>
            {busy ? "Looking up records…" : "Ask"}
          </button>
        </div>
        <div className="chips examples" aria-label="Example questions">
          {EXAMPLES.map((x) => (
            <button key={x} type="button" className="chip" onClick={() => setQ(x)}>
              {x}
            </button>
          ))}
        </div>
      </form>
      {!turns.length ? (
        <Empty title="No questions yet.">
          <p>Pick an example above or type your own question.</p>
        </Empty>
      ) : (
        <ol className="turns">
          {turns
            .map((t, i) => (
              <li key={i} className="turn">
                <p className="turn-q">{t.q}</p>
                {!t.a && !t.error ? <p className="muted">Looking up records…</p> : null}
                {t.error ? <p className="form-error" role="alert">The question could not be answered: {t.error}</p> : null}
                {t.a ? (
                  <div className={`turn-a${t.a.refused ? " refused" : ""}`}>
                    {t.a.interpretation?.tool ? (
                      <p className="muted small">
                        Understood as: {humanise(t.a.interpretation.tool)}
                        {Object.entries(t.a.tool_call?.params ?? {}).filter(([, v]) => v !== null && v !== undefined).length
                          ? ` (${Object.entries(t.a.tool_call?.params ?? {}).filter(([, v]) => v !== null && v !== undefined).map(([k, v]) => `${k.replace(/_/g, " ")}: ${Array.isArray(v) ? v.join("/") : String(v)}`).join(", ")})`
                          : ""}
                        ; interpreted by {t.a.interpretation.interpreter}
                      </p>
                    ) : null}
                    <Markdown
                      text={t.a.answer_markdown}
                      onCite={(id) => citeRefs.current[`${i}:${id}`]?.scrollIntoView({ behavior: "smooth", block: "center" })}
                    />
                    {t.a.citations.length ? (
                      <details className="sources" open={t.a.citations.length <= 6}>
                        <summary>Sources ({t.a.citations.length})</summary>
                        <ul>
                          {t.a.citations.map((c) => (
                            <li key={c.id} ref={(el) => { citeRefs.current[`${i}:${c.id}`] = el; }}>
                              <strong>{c.id}</strong> {humanise(c.layer)} <code title={c.record_id}>{shortId(c.record_id)}</code>, {c.label}
                              {c.survey_id && LAYER_ROUTE[c.layer] ? (
                                <button type="button" className="link" onClick={() => navigate(LAYER_ROUTE[c.layer], c.survey_id)}>
                                  open
                                </button>
                              ) : null}
                            </li>
                          ))}
                        </ul>
                      </details>
                    ) : null}
                  </div>
                ) : null}
              </li>
            ))
            .reverse()}
        </ol>
      )}
    </section>
  );
}
