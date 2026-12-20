import { useState, type FormEvent } from "react";
import { ApiError, type Api } from "../api";
import type { Session } from "../types";

export function Login({ api, onSignedIn }: { api: Api; onSignedIn: (s: Session) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api.login(username, password);
      onSignedIn({ token: r.access_token, role: r.role, username });
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 401
          ? "Username or password is incorrect."
          : err instanceof ApiError && err.status === 0
            ? "The server cannot be reached. Check that the MARGATLAS backend is running."
            : `Sign-in failed: ${(err as Error).message}`,
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <form className="login-card" onSubmit={submit} aria-labelledby="login-title">
        <div className="brand">
          <span className="brand-mark" aria-hidden />
          <span className="brand-name">MARGATLAS</span>
        </div>
        <h1 id="login-title">Sign in to review road surveys</h1>
        <p className="muted">
          Accounts are issued by your administrator. Every sign-in, review decision and evidence view is recorded in the
          audit log.
        </p>
        <label>
          Username
          <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
        </label>
        <label>
          Password
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
        <button className="btn btn-primary" type="submit" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
