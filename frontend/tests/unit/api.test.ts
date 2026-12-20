import { describe, expect, it, vi } from "vitest";
import { Api, ApiError, can, qs } from "../../src/api";
import { jsonResponse } from "./helpers";

describe("api client", () => {
  it("sends the bearer token and parses JSON", async () => {
    const f = vi.fn().mockResolvedValue(jsonResponse({ id: 1, username: "e", role: "engineer" }));
    vi.stubGlobal("fetch", f);
    const r = await new Api("T", "http://x").me();
    expect(r.role).toBe("engineer");
    const [url, init] = f.mock.calls[0];
    expect(url).toBe("http://x/me");
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer T");
  });
  it("turns error bodies into ApiError with the server detail", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "status changed meanwhile" }, 409)));
    await expect(new Api("T", "").overview()).rejects.toMatchObject({ status: 409, detail: "status changed meanwhile" });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: [{ msg: "field required" }, { msg: "bad" }] }, 422)));
    await expect(new Api("T", "").overview()).rejects.toMatchObject({ status: 422, detail: "field required; bad" });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>", { status: 502, statusText: "Bad Gateway" })));
    await expect(new Api("T", "").overview()).rejects.toMatchObject({ status: 502, detail: "Bad Gateway" });
  });
  it("reports an unreachable server as status 0", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const e = await new Api("T", "").overview().catch((x) => x);
    expect(e).toBeInstanceOf(ApiError);
    expect(e.status).toBe(0);
  });
  it("signs out on 401 with a token, but not on a failed login", async () => {
    const out = vi.fn();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "invalid or expired token" }, 401)));
    await new Api("T", "", out).overview().catch(() => undefined);
    expect(out).toHaveBeenCalledTimes(1);
    const out2 = vi.fn();
    await new Api(null, "", out2).login("a", "b").catch(() => undefined);
    expect(out2).not.toHaveBeenCalled();
  });
  it("treats a missing alignment (404) as unavailable, other errors as errors", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "no road alignment" }, 404)));
    expect(await new Api("T", "").alignment("svy")).toBeNull();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "database error" }, 500)));
    await expect(new Api("T", "").alignment("svy")).rejects.toMatchObject({ status: 500 });
  });
  it("builds query strings without empty values and encodes ids", async () => {
    expect(qs({ a: 1, b: undefined, c: "", d: "x y" })).toBe("?a=1&d=x+y");
    expect(qs({})).toBe("");
    const f = vi.fn().mockResolvedValue(jsonResponse([]));
    vi.stubGlobal("fetch", f);
    await new Api("T", "").jobs("a/b");
    expect(f.mock.calls[0][0]).toBe("/surveys/a%2Fb/jobs");
  });
  it("mirrors the backend permission matrix", () => {
    expect(can.decide("engineer")).toBe(true);
    expect(can.decide("analyst")).toBe(false);
    expect(can.comment("analyst")).toBe(true);
    expect(can.evidence("viewer")).toBe(false);
    expect(can.upload("surveyor")).toBe(true);
    expect(can.process("surveyor")).toBe(false);
    expect(can.admin("engineer")).toBe(false);
  });
});
