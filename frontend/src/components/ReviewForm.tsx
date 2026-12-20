import { useState, type FormEvent } from "react";
import { ApiError, can } from "../api";
import { useApp } from "../context";
import { dateTime, humanise } from "../format";
import { REVIEW_STATUS_LABEL } from "../provenance";
import type { ReviewAction, ReviewEntry, ReviewLayer } from "../types";

const ACTIONS: Record<"record" | "recommendation", { action: ReviewAction; label: string; decide: boolean }[]> = {
  record: [
    { action: "confirm", label: "Confirm", decide: true },
    { action: "reject", label: "Reject", decide: true },
    { action: "correct", label: "Correct", decide: true },
    { action: "request_evidence", label: "Request more evidence", decide: false },
    { action: "comment", label: "Comment", decide: false },
  ],
  recommendation: [
    { action: "confirm", label: "Approve", decide: true },
    { action: "reject", label: "Reject", decide: true },
    { action: "request_evidence", label: "Request more evidence", decide: false },
    { action: "comment", label: "Comment", decide: false },
  ],
};

/**
 * Engineer verification. Decisions are stored by the server (append-only) and sent with the status the reviewer
 * saw; if someone else decided meanwhile the server refuses (409) and the panel reloads.
 */
export function ReviewForm({
  layer,
  targetId,
  currentStatus,
  onDone,
}: {
  layer: ReviewLayer;
  targetId: string;
  currentStatus: string;
  onDone: () => void;
}) {
  const { api, session } = useApp();
  const kind = layer === "recommendations" ? "recommendation" : "record";
  const allowed = ACTIONS[kind].filter((a) => (a.decide ? can.decide(session.role) : can.comment(session.role)));
  const [action, setAction] = useState<ReviewAction>(allowed[0]?.action ?? "comment");
  const [comment, setComment] = useState("");
  const [correctedType, setCorrectedType] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  if (!allowed.length) {
    return <p className="muted small">Your role ({session.role}) can view decisions but cannot record them.</p>;
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (action === "correct" && !correctedType.trim()) {
      setMsg({ ok: false, text: "A correction needs the corrected category." });
      return;
    }
    if ((action === "comment" || action === "request_evidence") && !comment.trim()) {
      setMsg({ ok: false, text: "Add a comment that says what is needed." });
      return;
    }
    setBusy(true);
    setMsg(null);
    try {
      const r = await api.review({
        target_layer: layer,
        target_id: targetId,
        action,
        expected_status: currentStatus,
        comment: comment.trim() || undefined,
        corrections: action === "correct" ? { type: correctedType.trim() } : undefined,
      });
      setMsg({ ok: true, text: `Saved. Status is now ${REVIEW_STATUS_LABEL[r.new_status] ?? r.new_status}.` });
      setComment("");
      setCorrectedType("");
      onDone();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setMsg({ ok: false, text: `Not saved: ${err.detail}. The record has been reloaded; check it and decide again.` });
        onDone();
      } else setMsg({ ok: false, text: `Not saved: ${err instanceof ApiError ? err.detail : (err as Error).message}` });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="review-form" onSubmit={submit}>
      <fieldset>
        <legend>Decision</legend>
        <div className="seg-control" role="radiogroup" aria-label="Review action">
          {allowed.map((a) => (
            <label key={a.action} className={action === a.action ? "on" : ""}>
              <input type="radio" name={`act-${targetId}`} value={a.action} checked={action === a.action} onChange={() => setAction(a.action)} />
              {a.label}
            </label>
          ))}
        </div>
      </fieldset>
      {action === "correct" ? (
        <label>
          Corrected category
          <input value={correctedType} onChange={(e) => setCorrectedType(e.target.value)} placeholder="for example pothole" />
        </label>
      ) : null}
      <label>
        Comment {action === "comment" || action === "request_evidence" ? "(required)" : "(optional)"}
        <textarea value={comment} onChange={(e) => setComment(e.target.value)} rows={2} maxLength={4000} />
      </label>
      {msg ? (
        <p className={msg.ok ? "form-ok" : "form-error"} role={msg.ok ? "status" : "alert"}>
          {msg.text}
        </p>
      ) : null}
      <button className="btn btn-primary" type="submit" disabled={busy}>
        {busy ? "Saving…" : `Save ${allowed.find((a) => a.action === action)?.label.toLowerCase() ?? "decision"}`}
      </button>
    </form>
  );
}

const REC_ACTION: Record<string, string> = { confirm: "Approve", reject: "Reject" };

export function ReviewHistory({ entries, recommendation = false }: { entries: ReviewEntry[]; recommendation?: boolean }) {
  if (!entries.length) return <p className="muted small">No review decisions yet.</p>;
  return (
    <ol className="history">
      {entries.map((r) => (
        <li key={r.id}>
          <span className="history-when">{dateTime(r.at)}</span>
          <span>
            <strong>{recommendation ? (REC_ACTION[r.action] ?? humanise(r.action)) : humanise(r.action)}</strong> by {r.reviewer ?? "a user"} ({r.reviewer_role})
            {r.previous_status && r.previous_status !== r.new_status
              ? `: ${REVIEW_STATUS_LABEL[r.previous_status] ?? r.previous_status} to ${REVIEW_STATUS_LABEL[r.new_status] ?? r.new_status}`
              : ""}
          </span>
          {r.comment ? <q>{r.comment}</q> : null}
          {r.corrections ? <code className="small">{JSON.stringify(r.corrections)}</code> : null}
        </li>
      ))}
    </ol>
  );
}
