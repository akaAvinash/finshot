import { NextRequest } from "next/server";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as route from "@/app/api/v1/[...endpoint]/route";
import { sessionCookie } from "@/lib/auth/upstream";

vi.mock("server-only", () => ({}));

const paths = ["market/owner/pipeline", "market/owner/scanner/shortlist"];
const origin = "https://finshot.test";
const upstream = "https://finshot-api.test";
const ingressToken = "t".repeat(43);
const methods = ["HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"] as const;

function request(path: string, method: string, signedIn = true) {
  return new NextRequest(`${origin}/api/v1/${path}`, {
    method,
    headers: {
      "X-Tradeo-Client-IP": "192.0.2.1", "X-Tradeo-Ingress-Token": ingressToken,
      ...(signedIn ? { Cookie: `${sessionCookie}=fixture-session` } : {}),
    },
  });
}

beforeEach(() => {
  vi.stubEnv("TRADEO_AUTH_MODE", "staging");
  vi.stubEnv("TRADEO_API_ORIGIN", upstream);
  vi.stubEnv("TRADEO_PUBLIC_ORIGIN", origin);
  vi.stubEnv("TRADEO_AUTH_INGRESS_TOKEN", ingressToken);
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it.each(paths)("forwards signed-in GET and rejects other methods and queries for %s", async (path) => {
  const fetch = vi.fn(async () => Response.json({ source: "market" }));
  vi.stubGlobal("fetch", fetch);
  const context = { params: Promise.resolve({ endpoint: path.split("/") }) };

  const result = await route.GET(request(path, "GET"), context);
  expect(result.status).toBe(200);
  expect(await result.json()).toEqual({ source: "market" });
  expect(fetch).toHaveBeenCalledWith(`${upstream}/api/v1/${path}`, expect.objectContaining({
    method: "GET",
    headers: expect.any(Headers),
  }));
  for (const method of methods) {
    const denied = await route[method](request(path, method), context);
    expect(denied.status).toBe(405);
    expect(denied.headers.get("Allow")).toBe("GET");
  }
  expect((await route.GET(request(`${path}?limit=1`, "GET"), context)).status).toBe(400);
  expect((await route.GET(request(path, "GET", false), context)).status).toBe(401);
  expect(fetch).toHaveBeenCalledTimes(1);
});
