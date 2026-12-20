import { createContext, useContext } from "react";
import type { Api } from "./api";
import type { Session, SurveyOverview } from "./types";

export interface AppCtx {
  api: Api;
  session: Session;
  surveys: SurveyOverview[];
  surveyId: string | null;
  setSurveyId: (id: string | null) => void;
  refreshSurveys: () => void;
  navigate: (route: string, surveyId?: string | null) => void;
}

export const Ctx = createContext<AppCtx | null>(null);

export function useApp(): AppCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("useApp outside the app shell");
  return c;
}

export function useSurvey(): SurveyOverview | null {
  const { surveys, surveyId } = useApp();
  return surveys.find((s) => s.survey_id === surveyId) ?? null;
}
