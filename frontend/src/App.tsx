import { useCallback, useEffect, useMemo, useState } from "react";
import { Api } from "./api";
import { Admin } from "./components/Admin";
import { CoWorker } from "./components/CoWorker";
import { Safety } from "./components/Safety";
import { AgentControl } from "./components/AgentControl";
import { Downloads } from "./components/Downloads";
import { History } from "./components/History";
import { Login } from "./components/Login";
import { MapView } from "./components/MapView";
import { OverviewView } from "./components/Overview";
import { Priorities } from "./components/Priorities";
import { Processing } from "./components/Processing";
import { Surveys } from "./components/Surveys";
import { ErrorState, Loading, OriginBadge } from "./components/ui";
import { Ctx } from "./context";
import { shortId } from "./format";
import { useAsync } from "./hooks";
import { originOf } from "./provenance";
import type { Session } from "./types";

const ROUTES = [
  { id: "overview", label: "Network overview" },
  { id: "surveys", label: "Surveys" },
  { id: "map", label: "Road map" },
  { id: "priorities", label: "Inspection priorities" },
  { id: "safety", label: "Road safety" },
  { id: "history", label: "Survey history" },
  { id: "coworker", label: "CoWorker" },
  { id: "agents", label: "Agents" },
  { id: "processing", label: "Processing" },
  { id: "downloads", label: "Downloads" },
  { id: "admin", label: "Users and audit" },
] as const;
type RouteId = (typeof ROUTES)[number]["id"];

const KEY = "margatlas.session"; // sessionStorage: the token ends with the browser tab

function readHash(): { route: RouteId; survey: string | null } {
  const [path, query] = window.location.hash.replace(/^#\/?/, "").split("?");
  const route = (ROUTES.find((r) => r.id === path)?.id ?? "overview") as RouteId;
  return { route, survey: new URLSearchParams(query ?? "").get("survey") };
}

export function App() {
  const [session, setSession] = useState<Session | null>(() => {
    try {
      const s = sessionStorage.getItem(KEY);
      return s ? (JSON.parse(s) as Session) : null;
    } catch {
      return null;
    }
  });
  const signOut = useCallback(() => {
    sessionStorage.removeItem(KEY);
    setSession(null);
  }, []);
  const api = useMemo(() => new Api(session?.token ?? null, undefined, signOut), [session, signOut]);

  if (!session) {
    return (
      <Login
        api={api}
        onSignedIn={(s) => {
          sessionStorage.setItem(KEY, JSON.stringify(s));
          setSession(s);
        }}
      />
    );
  }
  return <Shell api={api} session={session} signOut={signOut} />;
}

function Shell({ api, session, signOut }: { api: Api; session: Session; signOut: () => void }) {
  const [{ route, survey }, setLoc] = useState(readHash);
  useEffect(() => {
    const on = () => setLoc(readHash());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  const ov = useAsync(() => api.overview(), [api, route]); // fresh counts on every section change
  const surveys = ov.data?.surveys ?? [];
  const surveyId = survey && surveys.some((s) => s.survey_id === survey) ? survey : (surveys[0]?.survey_id ?? null);
  const current = surveys.find((s) => s.survey_id === surveyId) ?? null;

  const go = useCallback(
    (r: string, sid: string | null = surveyId) => {
      window.location.hash = `/${r}${sid ? `?survey=${encodeURIComponent(sid)}` : ""}`;
    },
    [surveyId],
  );

  const ctx = {
    api,
    session,
    surveys,
    surveyId,
    setSurveyId: (id: string | null) => go(route, id),
    refreshSurveys: ov.reload,
    navigate: (r: string, sid?: string | null) => go(r, sid === undefined ? surveyId : sid),
  };
  const origin = current ? originOf(current.data_status) : null;

  return (
    <Ctx.Provider value={ctx}>
      <div className="shell">
        <header className="topbar">
          <div className="brand">
            <span className="brand-mark" aria-hidden />
            <span className="brand-name">MARGATLAS</span>
            <span className="brand-sub">Road safety survey review</span>
          </div>
          <div className="survey-picker">
            <label htmlFor="survey-select">Survey</label>
            <select
              id="survey-select"
              value={surveyId ?? ""}
              onChange={(e) => go(route, e.target.value || null)}
              disabled={!surveys.length}
            >
              {!surveys.length ? <option value="">No surveys yet</option> : null}
              {surveys.map((s) => (
                <option key={s.survey_id} value={s.survey_id}>
                  {shortId(s.survey_id)} ({s.data_status}, {s.status})
                </option>
              ))}
            </select>
            {origin ? <OriginBadge origin={origin} /> : null}
          </div>
          <div className="who">
            <span>
              {session.username} <span className="role">{session.role}</span>
            </span>
            <button
              type="button"
              className="btn btn-quiet"
              onClick={() => {
                api.logout().catch(() => undefined);
                signOut();
              }}
            >
              Sign out
            </button>
          </div>
        </header>
        {origin === "synthetic" ? (
          <div className="synthetic-band" role="note">
            This survey is synthetic: it was generated by software for development and testing. Nothing on these pages
            is a field result.
          </div>
        ) : null}
        <nav className="rail" aria-label="Sections">
          {ROUTES.map((r) => (
            <a key={r.id} href={`#/${r.id}${surveyId ? `?survey=${encodeURIComponent(surveyId)}` : ""}`} aria-current={r.id === route ? "page" : undefined}>
              {r.label}
            </a>
          ))}
        </nav>
        <main className="content" id="main">
          {ov.status === "loading" && !ov.data ? (
            <Loading what="surveys" />
          ) : ov.status === "error" && !ov.data ? (
            <ErrorState error={ov.error} retry={ov.reload} what="the survey list" />
          ) : (
            <>
              {route === "overview" && <OverviewView overview={ov.data!} />}
              {route === "surveys" && <Surveys />}
              {route === "map" && <MapView key={surveyId ?? "none"} />}
              {route === "priorities" && <Priorities key={surveyId ?? "none"} />}
              {route === "safety" && <Safety key={surveyId ?? "none"} />}
              {route === "history" && <History key={surveyId ?? "none"} />}
              {route === "coworker" && <CoWorker />}
              {route === "agents" && <AgentControl key={surveyId ?? "none"} />}
              {route === "processing" && <Processing key={surveyId ?? "none"} />}
              {route === "downloads" && <Downloads key={surveyId ?? "none"} />}
              {route === "admin" && <Admin />}
            </>
          )}
        </main>
      </div>
    </Ctx.Provider>
  );
}
