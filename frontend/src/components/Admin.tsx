import { useMemo, useState, type FormEvent } from "react";
import { ApiError, can } from "../api";
import { useApp } from "../context";
import { dateTime, humanise } from "../format";
import { useAsync } from "../hooks";
import type { Role } from "../types";
import { Empty, ErrorState, Loading } from "./ui";

const ROLE_TEXT: Record<Role, string> = {
  admin: "Everything, including users and the audit log",
  engineer: "Review decisions (confirm, reject, correct, approve), processing, evidence",
  analyst: "Upload, processing, evidence, comments and evidence requests",
  surveyor: "Upload surveys and read their own surveys",
  viewer: "Read derived records; no unredacted evidence",
};

export function Admin() {
  const { session } = useApp();
  return (
    <section className="page">
      <h1>Users and audit</h1>
      <h2>Roles</h2>
      <table className="ledger compact">
        <tbody>
          {(Object.keys(ROLE_TEXT) as Role[]).map((r) => (
            <tr key={r} aria-current={r === session.role ? "true" : undefined}>
              <th scope="row">
                {humanise(r)}
                {r === session.role ? <span className="muted small"> (you)</span> : null}
              </th>
              <td>{ROLE_TEXT[r]}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {can.admin(session.role) ? (
        <>
          <Users />
          <Audit />
        </>
      ) : (
        <p className="notice">User management and the audit history are visible to administrators only.</p>
      )}
    </section>
  );
}

function Users() {
  const { api } = useApp();
  const st = useAsync(() => api.users(), [api]);
  const [form, setForm] = useState({ username: "", password: "", role: "viewer" as Role });
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  async function create(e: FormEvent) {
    e.preventDefault();
    setMsg(null);
    try {
      const u = await api.createUser(form.username, form.password, form.role);
      setMsg({ ok: true, text: `Created ${u.role} account ${u.username}.` });
      setForm({ username: "", password: "", role: "viewer" });
      st.reload();
    } catch (err) {
      setMsg({ ok: false, text: err instanceof ApiError ? err.detail : (err as Error).message });
    }
  }

  return (
    <>
      <h2>Users</h2>
      {st.status === "loading" && !st.data ? (
        <Loading what="users" />
      ) : st.status === "error" && !st.data ? (
        <ErrorState error={st.error} retry={st.reload} what="users" />
      ) : (
        <table className="ledger compact">
          <thead>
            <tr>
              <th scope="col">Username</th>
              <th scope="col">Role</th>
              <th scope="col">Active</th>
              <th scope="col">Created</th>
            </tr>
          </thead>
          <tbody>
            {st.data!.map((u) => (
              <tr key={u.id}>
                <th scope="row">{u.username}</th>
                <td>{humanise(u.role)}</td>
                <td>{u.active ? "Yes" : "No"}</td>
                <td>{dateTime(u.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form className="panel row-form" onSubmit={create}>
        <h3>Add a user</h3>
        <label>
          Username
          <input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} pattern="[A-Za-z0-9_.\-]{3,64}" required />
        </label>
        <label>
          Initial password (at least 10 characters)
          <input type="password" autoComplete="new-password" minLength={10} value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} required />
        </label>
        <label>
          Role
          <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>
            {(Object.keys(ROLE_TEXT) as Role[]).map((r) => (
              <option key={r} value={r}>
                {humanise(r)}
              </option>
            ))}
          </select>
        </label>
        <button className="btn btn-primary" type="submit">
          Add user
        </button>
        {msg ? (
          <p className={msg.ok ? "form-ok" : "form-error"} role={msg.ok ? "status" : "alert"}>
            {msg.text}
          </p>
        ) : null}
      </form>
    </>
  );
}

function Audit() {
  const { api } = useApp();
  const st = useAsync(() => Promise.all([api.audit(500), api.users()]), [api]);
  const [q, setQ] = useState("");
  const names = useMemo(() => new Map((st.data?.[1] ?? []).map((u) => [u.id, u.username])), [st.data]);
  const rows = useMemo(
    () =>
      (st.data?.[0] ?? []).filter((a) =>
        !q ? true : [a.action, a.object_type, a.object_id, names.get(a.user_id ?? -1)].some((v) => v?.toLowerCase().includes(q.toLowerCase())),
      ),
    [st.data, q, names],
  );
  return (
    <>
      <h2>Audit history</h2>
      <p className="muted small">The audit log is append-only: the database refuses edits and deletions.</p>
      <label className="search">
        Filter
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="action, user or object" />
      </label>
      {st.status === "loading" && !st.data ? (
        <Loading what="the audit log" />
      ) : st.status === "error" && !st.data ? (
        <ErrorState error={st.error} retry={st.reload} what="the audit log" />
      ) : !rows.length ? (
        <Empty title={q ? "No audit entries match the filter." : "The audit log is empty."} />
      ) : (
        <div className="table-wrap">
          <table className="ledger compact">
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">User</th>
                <th scope="col">Action</th>
                <th scope="col">Object</th>
                <th scope="col">Details</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.id}>
                  <td>{dateTime(a.at)}</td>
                  <td>{a.user_id !== null ? names.get(a.user_id) ?? `user ${a.user_id}` : <span className="muted">system</span>}</td>
                  <td>
                    <code>{a.action}</code>
                  </td>
                  <td className="small">
                    {a.object_type} {a.object_id}
                  </td>
                  <td className="small">{Object.keys(a.details).length ? JSON.stringify(a.details).slice(0, 160) : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
