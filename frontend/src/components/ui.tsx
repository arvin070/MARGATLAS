import type { ReactNode } from "react";
import { ApiError } from "../api";
import { UNAVAILABLE, humanise, percent } from "../format";
import {
  ORIGIN_HINT,
  ORIGIN_LABEL,
  REVIEW_STATUS_LABEL,
  VERIFICATION_LABEL,
  available,
  originOf,
  verificationOf,
  type Origin,
} from "../provenance";

export function OriginBadge({ origin }: { origin: Origin }) {
  return (
    <span className={`badge origin-${origin}`} title={ORIGIN_HINT[origin]}>
      {ORIGIN_LABEL[origin]}
    </span>
  );
}

export function OriginOf({ survey, record }: { survey?: string | null; record?: string | null }) {
  return <OriginBadge origin={originOf(survey, record)} />;
}

export function VerificationBadge({ status }: { status?: string | null }) {
  const v = verificationOf(status);
  return (
    <span className={`badge verify-${v}`} title={status ? REVIEW_STATUS_LABEL[status] ?? status : undefined}>
      {status && status !== "unreviewed" && REVIEW_STATUS_LABEL[status] ? REVIEW_STATUS_LABEL[status] : VERIFICATION_LABEL[v]}
    </span>
  );
}

export function PriorityChip({ level }: { level?: string | null }) {
  if (!level) return <Unavailable />;
  return (
    <span className={`priority priority-${level}`} title="Inspection priority (screening, not a crash probability)">
      {level}
    </span>
  );
}

export function SeverityChip({ level }: { level?: string | null }) {
  if (!level) return <Unavailable reason="not assessed" />;
  return <span className={`severity severity-${level}`}>{humanise(level)}</span>;
}

export function Unavailable({ reason }: { reason?: string }) {
  return (
    <span className="unavailable" title={reason}>
      {UNAVAILABLE}
      {reason ? <span className="unavailable-reason"> ({reason})</span> : null}
    </span>
  );
}

/** A 0-1 belief shown as a bar; `label` names what it is so detection and measurement confidence never mix. */
export function ConfidenceBar({ value, label }: { value?: number | null; label: string }) {
  if (!available(value)) {
    return (
      <div className="conf">
        <span className="conf-label">{label}</span>
        <Unavailable />
      </div>
    );
  }
  return (
    <div className="conf">
      <span className="conf-label">{label}</span>
      <span className="conf-track" role="meter" aria-valuemin={0} aria-valuemax={1} aria-valuenow={value} aria-label={label}>
        <span className="conf-fill" style={{ width: `${Math.max(2, value * 100)}%` }} />
      </span>
      <span className="conf-value">{percent(value)}</span>
    </div>
  );
}

export function Loading({ what }: { what: string }) {
  return (
    <div className="state state-loading" role="status" aria-live="polite">
      <span className="spinner" aria-hidden /> Loading {what}…
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state state-empty">
      <p className="state-title">{title}</p>
      {children ? <div className="state-body">{children}</div> : null}
    </div>
  );
}

export function ErrorState({ error, retry, what }: { error: Error; retry?: () => void; what: string }) {
  const status = error instanceof ApiError ? error.status : undefined;
  const msg =
    status === 403
      ? `Your role cannot view ${what}.`
      : status === 0
        ? "The server cannot be reached. Check that the MARGATLAS backend is running."
        : `Could not load ${what}: ${error instanceof ApiError ? error.detail : error.message}`;
  return (
    <div className="state state-error" role="alert">
      <p className="state-title">{msg}</p>
      {retry && status !== 403 ? (
        <button type="button" className="btn btn-quiet" onClick={retry}>
          Try again
        </button>
      ) : null}
    </div>
  );
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="field">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}
