import { available } from "./provenance";

export const UNAVAILABLE = "Not available";

/** Chainage as road engineers write it: km 1+234 (kilometres + metres). */
export function chainage(m: number | null | undefined): string {
  if (!available(m)) return UNAVAILABLE;
  const km = Math.floor(m / 1000);
  const rest = Math.round(m - km * 1000);
  return rest === 1000 ? `km ${km + 1}+000` : `km ${km}+${String(rest).padStart(3, "0")}`;
}

export function metres(m: number | null | undefined, digits = 1): string {
  if (!available(m)) return UNAVAILABLE;
  if (Math.abs(m) >= 10000) return `${(m / 1000).toFixed(2)} km`;
  return `${m.toFixed(digits)} m`;
}

export function length(m: number | null | undefined): string {
  if (!available(m)) return UNAVAILABLE;
  return m >= 1000 ? `${(m / 1000).toFixed(2)} km` : `${Math.round(m)} m`;
}

export function percent(p: number | null | undefined): string {
  if (!available(p)) return UNAVAILABLE;
  return `${Math.round(p * 100)} %`;
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return UNAVAILABLE;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return UNAVAILABLE;
  return d.toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
}

/** snake_case identifiers from the pipeline to sentence case for display. */
export function humanise(s: string | null | undefined): string {
  if (!s) return UNAVAILABLE;
  const t = s.replace(/_/g, " ").trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

export function shortId(id: string): string {
  return id.length > 14 ? `${id.slice(0, 4)}…${id.slice(-6)}` : id;
}

/** 95 % horizontal radius from a 1-sigma (per axis) position uncertainty, circular bivariate normal. */
export function radius95(sigma: number | null | undefined): number | null {
  return available(sigma) ? sigma * 2.4477 : null;
}
