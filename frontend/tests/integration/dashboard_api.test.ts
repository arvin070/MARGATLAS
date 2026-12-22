// Frontend-backend integration: the dashboard's own API client (src/api.ts) against a REAL running backend with a
// real PostgreSQL database, seeded with one SYNTHETIC survey processed by the real pipeline
// (scripts/dashboard_stack.py --seed-synthetic). Set MARGATLAS_STACK to the stack.json it writes.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { beforeAll, describe, expect, it } from "vitest";
import { Api, ApiError } from "../../src/api";
import type { Role } from "../../src/types";

const stackFile = process.env.MARGATLAS_STACK;
const stack = stackFile
  ? (JSON.parse(readFileSync(stackFile, "utf8")) as { base_url: string; credentials: Record<string, string>; synthetic_survey_id: string })
  : null;

const d = stack ? describe : describe.skip;
const api: Partial<Record<Role, Api>> = {};
let sid = "";

async function err(p: Promise<unknown>): Promise<ApiError> {
  try {
    await p;
  } catch (e) {
    if (e instanceof ApiError) return e;
    throw e;
  }
  throw new Error("expected the request to fail");
}

d("dashboard API client against the live backend", () => {
  beforeAll(async () => {
    sid = stack!.synthetic_survey_id;
    for (const role of ["admin", "engineer", "analyst", "surveyor", "viewer"] as Role[]) {
      const anon = new Api(null, stack!.base_url);
      const t = await anon.login(role, stack!.credentials[role]);
      expect(t.role).toBe(role);
      api[role] = new Api(t.access_token, stack!.base_url);
    }
  });

  it("rejects a wrong password and an invalid token", async () => {
    expect((await err(new Api(null, stack!.base_url).login("engineer", "not-the-password"))).status).toBe(401);
    expect((await err(new Api("forged", stack!.base_url).overview())).status).toBe(401);
  });

  it("serves the built dashboard from the API origin", async () => {
    const r = await fetch(`${stack!.base_url}/app/`);
    expect(r.status).toBe(200);
    expect(await r.text()).toContain('<div id="root"></div>');
  });

  it("overview reports the synthetic survey from stored records only", async () => {
    const ov = await api.viewer!.overview();
    const s = ov.surveys.find((x) => x.survey_id === sid)!;
    expect(s).toBeTruthy();
    expect(s.data_status).toBe("synthetic");
    expect(s.status).toBe("processed");
    expect(s.road_length_m).toBeGreaterThan(100);
    expect(s.counts.hazards).toBeGreaterThan(0);
    expect(s.counts.width).toBe(0); // no video/calibration: width is unavailable, not invented
    expect(ov.totals.surveys_by_data_status.synthetic).toBeGreaterThanOrEqual(1);
    const al = await api.viewer!.alignment(sid);
    expect(al!.length_m).toBeCloseTo(s.road_length_m!, 6);
  });

  it("layers carry provenance; spatial filters validate input", async () => {
    const fc = await api.viewer!.layer("hazards", { survey_id: sid });
    expect(fc.features.length).toBeGreaterThan(0);
    for (const f of fc.features) {
      expect(f.properties.survey_data_status).toBe("synthetic");
      expect(f.properties.record_data_status).toBe("synthetic");
      expect(f.properties.detection_confidence).toBeGreaterThanOrEqual(0);
    }
    const [lon, lat] = fc.features[0].geometry!.coordinates;
    const near = await api.viewer!.layer("hazards", { lon, lat, radius_m: 5 });
    expect(near.features.map((f) => f.properties.id)).toContain(fc.features[0].properties.id);
    expect((await err(api.viewer!.layer("hazards", { bbox: "1,2,3" }))).status).toBe(422);
    const segs = await api.viewer!.segments(sid);
    const conds = await api.viewer!.segmentConditions(sid);
    expect(segs.features.length).toBeGreaterThan(0);
    expect(conds.length).toBe(segs.features.length);
    expect(conds.every((c) => c.provenance.data_status === "synthetic")).toBe(true);
  });

  it("evidence is served to engineers and withheld from viewers", async () => {
    const fc = await api.engineer!.layer("hazards", { survey_id: sid });
    const rec = await api.engineer!.record("hazards", fc.features[0].properties.id);
    expect(rec.evidence.length).toBeGreaterThan(0);
    const ev = rec.evidence[0];
    const r = await api.engineer!.evidence(ev.id);
    expect(r.headers.get("content-type")).toContain("csv");
    expect((await r.text()).split("\n")[0]).toContain("t_mono_ns");
    expect((await err(api.viewer!.evidence(ev.id))).status).toBe(403);
  });

  it("review decisions persist, respect roles and refuse stale views", async () => {
    const fc = await api.engineer!.layer("hazards", { survey_id: sid, review_status: "unreviewed" });
    const id = fc.features[0].properties.id;
    const body = { target_layer: "hazards" as const, target_id: id, action: "confirm" as const, expected_status: "unreviewed" };
    expect((await err(api.analyst!.review(body))).status).toBe(403);
    expect((await err(api.viewer!.review({ ...body, action: "comment", comment: "x" }))).status).toBe(403);
    await api.analyst!.review({ ...body, action: "comment", comment: "IMU trace looks like a pothole" });
    const ok = await api.engineer!.review({ ...body, comment: "confirmed from sensor trace" });
    expect(ok.new_status).toBe("confirmed");
    expect((await err(api.engineer!.review({ ...body, action: "reject" }))).status).toBe(409);
    // persisted: a fresh client sees it
    const again = await new Api((api.viewer as Api).token, stack!.base_url).record("hazards", id);
    expect(again.feature.properties.review_status).toBe("confirmed");
    const hist = await api.viewer!.reviewHistory("hazards", id);
    expect(hist.map((h) => [h.action, h.reviewer])).toEqual([
      ["comment", "analyst"],
      ["confirm", "engineer"],
    ]);
    const jsonl = await api.viewer!.reviewExport(sid);
    expect(jsonl).toContain(id);
    expect(jsonl).toContain('"action":"confirm"');
    const ov = await api.viewer!.overview();
    expect(ov.surveys.find((s) => s.survey_id === sid)!.hazards_by_review_status.confirmed).toBeGreaterThanOrEqual(1);
  });

  it("recommendations are approved only by engineers and never corrected", async () => {
    const recs = await api.engineer!.recommendations(sid);
    const r = recs.find((x) => x.approval_status === "pending_engineer_review")!;
    expect(r).toBeTruthy();
    const body = {
      target_layer: "recommendations" as const,
      target_id: r.recommendation_id,
      action: "confirm" as const,
      expected_status: "pending_engineer_review",
    };
    expect((await err(api.analyst!.review(body))).status).toBe(403);
    expect((await err(api.engineer!.review({ ...body, action: "correct", corrections: { x: 1 } }))).status).toBe(422);
    expect((await api.engineer!.review(body)).new_status).toBe("approved_by_engineer");
    const after = await api.viewer!.recommendations(sid);
    expect(after.find((x) => x.recommendation_id === r.recommendation_id)!.approval_status).toBe("approved_by_engineer");
    const hist = await api.viewer!.reviewHistory("recommendations", r.recommendation_id);
    expect(hist.at(-1)).toMatchObject({ previous_status: "pending_engineer_review", new_status: "approved_by_engineer" });
  });

  it("processing jobs report every stage; only permitted roles may request processing", async () => {
    const jobs = await api.viewer!.jobs(sid);
    expect(jobs[0].status).toBe("succeeded");
    const st = Object.fromEntries(jobs[0].stages.map((s) => [s.stage, s]));
    expect(st.align.status).toMatch(/ran|reused/);
    expect(st.width.status).toBe("skipped");
    expect(st.width.reason).toBeTruthy();
    expect((await err(api.viewer!.process(sid))).status).toBe(403);
    expect((await err(api.surveyor!.process(sid))).status).toBe(403);
  });

  it("users and audit history are admin-only and record dashboard actions", async () => {
    expect((await err(api.engineer!.users())).status).toBe(403);
    expect((await err(api.engineer!.audit())).status).toBe(403);
    const users = await api.admin!.users();
    expect(users.map((u) => u.role).sort()).toEqual(["admin", "analyst", "engineer", "surveyor", "viewer"]);
    const actions = new Set((await api.admin!.audit(1000)).map((a) => a.action));
    for (const a of ["auth.login", "auth.failed", "survey.upload", "evidence.access", "review.confirm", "review.comment"]) {
      expect(actions.has(a), a).toBe(true);
    }
    const name = `t${Date.now().toString(36)}`;
    expect((await api.admin!.createUser(name, "a-long-password-1", "viewer")).role).toBe("viewer");
    expect((await err(api.admin!.createUser(name, "a-long-password-1", "viewer"))).status).toBe(409);
    expect((await err(api.admin!.createUser("x", "short", "viewer"))).status).toBe(422);
  });

  it("uploads: checksum mismatch, corrupt package and a role without upload rights are refused", async () => {
    const junk = new Blob([new Uint8Array([1, 2, 3, 4])]);
    const sha = createHash("sha256").update(Buffer.from([1, 2, 3, 4])).digest("hex");
    expect((await err(api.surveyor!.uploadSurvey(junk, "0".repeat(64)))).status).toBe(400);
    expect((await err(api.surveyor!.uploadSurvey(junk, sha))).status).toBeGreaterThanOrEqual(400);
    expect((await err(api.viewer!.uploadSurvey(junk, sha))).status).toBe(403);
  });

  it("M16: server GIS exports and reports carry the database fingerprint and respect evidence rights", async () => {
    const g = await api.viewer!.exportFile(sid, "geojson");
    expect(g.filename).toMatch(/_SYNTHETIC\.geojson$/);
    const fc = JSON.parse(await g.blob.text());
    expect(fc.type).toBe("FeatureCollection");
    expect(fc.margatlas_export.record_fingerprint_sha256).toBe(g.fingerprint);
    const hz = await api.viewer!.layer("hazards", { survey_id: sid });
    const ids = new Set(fc.features.map((f: { properties: { id: string } }) => f.properties.id));
    for (const f of hz.features) expect(ids.has(f.properties.id)).toBe(true);
    for (const f of fc.features) {
      if (f.geometry?.type === "Point") {
        const [lon, lat] = f.geometry.coordinates;
        expect(Math.abs(lon - 80.2)).toBeLessThan(0.1); // longitude first
        expect(Math.abs(lat - 13.0)).toBeLessThan(0.1);
      }
    }
    const kv = await api.viewer!.exportFile(sid, "kmz");
    expect(kv.evidenceIncluded).toBe(false);
    expect((await err(api.viewer!.exportFile(sid, "kmz", true))).status).toBe(403);
    const ke = await api.engineer!.exportFile(sid, "kmz");
    expect(ke.evidenceIncluded).toBe(true);
    expect(ke.blob.size).toBeGreaterThan(kv.blob.size); // sensor windows bundled for the engineer
    const pdf = await api.engineer!.exportFile(sid, "pdf");
    expect(new TextDecoder().decode((await pdf.blob.arrayBuffer()).slice(0, 4))).toBe("%PDF");
    expect(pdf.fingerprint).toBe(g.fingerprint);
    const html = await (await api.analyst!.exportFile(sid, "html")).blob.text();
    expect(html).toContain(g.fingerprint!);
    expect(html).toContain("Technical limitations");
  });

  it("M17: repeat survey history is chronological, conservative and engineer-gated", async () => {
    const repeat = (stack as unknown as { repeat_survey_id: string | null }).repeat_survey_id;
    if (!repeat) return; // stack started without --seed-history
    const cands = await api.viewer!.historyCandidates(repeat);
    const c = cands.find((x) => x.survey_id === sid)!;
    expect(c.alignment_status).toBe("aligned");
    const cmp = await api.viewer!.historyCompare(repeat, sid); // later survey passed first: still compared forwards
    expect(cmp.chronology.earlier_survey_id).toBe(sid);
    expect(cmp.chronology.later_survey_id).toBe(repeat);
    expect(cmp.note).toMatch(/forecast/);
    const hz = cmp.layers.hazards;
    expect(hz.summary.recurring).toBeGreaterThanOrEqual(2);
    for (const m of hz.matches) expect(["confirmed", "probable", "uncertain"]).toContain(m.match_class);
    expect(hz.matches.every((m) => m.match_class !== "confirmed")).toBe(true); // nothing engineer-verified yet
    const road = await api.viewer!.historyRoad(sid, [repeat]);
    expect(road.reference.survey_id).toBe(sid);
    expect(road.recurring_hazard_locations.length).toBeGreaterThanOrEqual(1);
    const iv = { survey_id: sid, chainage_start_m: 140, chainage_end_m: 160, intervention: "pothole_patching", performed_on: "2026-02-10", notes: "integration test (synthetic)" };
    expect((await err(api.analyst!.addIntervention(iv))).status).toBe(403);
    await api.engineer!.addIntervention(iv);
    const road2 = await api.viewer!.historyRoad(sid, [repeat]);
    expect(road2.maintenance_timeline.some((t) => t.kind === "intervention_recorded" && t.reference_chainage_start_m === 140)).toBe(true);
    const ref = hz.records.find((x) => x.survey === "reference" && x.matched_record_id)!;
    const body = { kind: "match_confirm" as const, layer: "hazards" as const, reference_survey_id: sid, reference_record_id: ref.record_id, survey_id: repeat, record_id: ref.matched_record_id! };
    expect((await err(api.viewer!.historyDecision(body))).status).toBe(403);
    await api.engineer!.historyDecision(body);
    const after = await api.viewer!.historyCompare(sid, repeat);
    expect(after.layers.hazards.matches.find((m) => m.reference_id === ref.record_id)!.match_class).toBe("confirmed");
  });

  it("M20: CoWorker answers from cited records, refuses writes and invention", async () => {
    const a = await api.viewer!.coworkerAsk("Which road segments require urgent inspection?", sid);
    expect(a.refused).toBe(false);
    expect(a.tool_call?.tool).toBe("urgent_inspection");
    for (const c of a.citations) expect(a.answer_markdown).toContain(`[${c.id}]`);
    expect(a.answer_markdown).toContain("SYNTHETIC");
    const w = await api.engineer!.coworkerAsk("Approve all recommendations for this survey", sid);
    expect(w.refused).toBe(true);
    expect(w.citations).toEqual([]);
    const inv = await api.engineer!.coworkerAsk("Make up the width at km 0+100", sid);
    expect(inv.refused).toBe(true);
    const near = await api.viewer!.coworkerAsk("Show hazards near hospitals", sid);
    expect(near.citations).toEqual([]);
    expect(near.answer_markdown).toMatch(/no supporting location data/);
  });

  it("M25: road-safety indicators are explainable screening, pending engineer approval", async () => {
    const r = await api.viewer!.safety(sid);
    expect(r.disclaimer).toMatch(/Not an official road-safety rating/);
    for (const i of r.items) {
      expect(i.score).toBeCloseTo(i.factors.reduce((t, f) => t + f.contribution, 0), 2);
    }
    for (const c of r.recommendations) expect(["pending_engineer_review", "not_generated"]).toContain(c.approval_status);
    expect(r.not_assessed.map((n) => n.category)).toContain("waterlogging");
    const crash = await api.viewer!.coworkerAsk("What is the crash probability on this road?", sid);
    expect(crash.refused).toBe(true);
  });
});
