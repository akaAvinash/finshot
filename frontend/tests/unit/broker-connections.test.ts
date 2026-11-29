import { describe, expect, it } from "vitest";
import { brokerAuthorizationDestination, demoAuthorizationPath, parseBrokerCallback } from "@/lib/api/broker-connections-client";

const origin = "https://demo.example";
const state = "synthetic-state-123456";
const callback = `/brokers/callback?state=${state}&code=demo`;

describe("demo broker authorization", () => {
  it("keeps redirects on the app’s callback page", () => {
    expect(demoAuthorizationPath(callback, origin)).toBe(callback);
    expect(demoAuthorizationPath(`${origin}${callback}`, origin)).toBe(callback);
    expect(demoAuthorizationPath(`https://other.example${callback}`, origin)).toBeUndefined();
    expect(demoAuthorizationPath(`/other?state=${state}`, origin)).toBeUndefined();
    expect(demoAuthorizationPath(`https://user@demo.example${callback}`, origin)).toBeUndefined();
    expect(demoAuthorizationPath(`${origin}${callback}#fragment`, origin)).toBeUndefined();
    expect(demoAuthorizationPath(`http://demo.example${callback}`, origin)).toBeUndefined();
  });

  it("preserves provider values and rejects duplicate callback parameters", () => {
    expect(parseBrokerCallback(new URLSearchParams(`state=${state}&code=demo%2Bvalue`)))
      .toEqual({ state, params: { code: "demo+value" } });
    expect(parseBrokerCallback(new URLSearchParams(`state=${state}&request_token=fixture%2Bvalue&status=success`)))
      .toEqual({ state, params: { request_token: "fixture+value", status: "success" } });
    expect(parseBrokerCallback(new URLSearchParams(`state=${state}&state=${state}`))).toBeUndefined();
    expect(parseBrokerCallback(new URLSearchParams(`state=${state}&code=a&code=b`))).toBeUndefined();
  });
});

describe("Zerodha broker authorization", () => {
  const provider = { id: "zerodha", environment: "LIVE_READONLY" } as const;
  const kite = `https://kite.zerodha.com/connect/login?v=3&api_key=fixture&redirect_params=state%3D${state}`;
  const result = { authorizationId: "550e8400-e29b-41d4-a716-446655440000", expiresAt: "2026-12-01T10:00:00Z", providerId: provider.id };

  it("accepts the Kite login endpoint with the backend's state parameter", () => {
    expect(brokerAuthorizationDestination({ ...result, authorizeUrl: kite }, provider, origin)).toBe(kite);
  });

  it.each([
    kite.replace("https:", "http:"), kite.replace("kite.zerodha.com", "kite.zerodha.com.example"),
    kite.replace("kite.zerodha.com", "someone@kite.zerodha.com"), kite.replace("/connect/login", "/other"),
    kite.replace("kite.zerodha.com", "kite.zerodha.com:444"), `${kite}#fragment`, `${kite}&redirect_uri=https://example.test`,
    `${kite}&v=3`, kite.replace(`state%3D${state}`, "state%3Dshort"), callback,
  ])("rejects addresses outside the configured Kite login flow (%s)", (authorizeUrl) => {
    expect(brokerAuthorizationDestination({ ...result, authorizeUrl }, provider, origin)).toBeUndefined();
  });

  it("requires the returned provider and the selected authorization mode to match", () => {
    expect(brokerAuthorizationDestination({ ...result, providerId: "fyers", authorizeUrl: kite }, provider, origin)).toBeUndefined();
    expect(brokerAuthorizationDestination({ ...result, authorizeUrl: kite }, { ...provider, environment: "DEMO" }, origin)).toBeUndefined();
  });
});
