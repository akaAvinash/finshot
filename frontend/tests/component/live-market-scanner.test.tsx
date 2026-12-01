import { act, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OwnerAgentPipeline } from "@/components/agents/owner-agent-pipeline";
import { feedSignal, ruleSignal, scannerFixtureNow, scannerPage, scannerStatus } from "../fixtures/owner-scanner";

const router = vi.hoisted(() => ({ replace: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const statusPath = "/api/v1/market/owner/scanner";
const signalsPath = `${statusPath}/signals`;
const ok = (value: unknown) => Response.json(value);
const fail = (status: number, code: string) => Response.json({ code }, { status });
const signalList = () => within(screen.getByRole("region", { name: "Scanner signals" }));

function mockScanner(handler: (url: URL, signal?: AbortSignal | null) => Response | Promise<Response>) {
  const fetch = vi.fn((path: string, init?: RequestInit) =>
    Promise.resolve(handler(new URL(path, "https://finshot.test"), init?.signal)));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

async function mount() {
  await act(async () => { render(<OwnerAgentPipeline />); });
}

async function advance(ms = 5000) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(scannerFixtureNow));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  router.replace.mockClear();
  vi.useRealTimers();
});

describe("Live Market Scanner", () => {
  it("renders the five pipeline stages in order and reserves activity for the scanner", async () => {
    const fetch = mockScanner(({ pathname }) => ok(pathname === statusPath ? scannerStatus() : scannerPage()));
    await mount();
    const pipeline = within(screen.getByRole("region", { name: "Advisory agent pipeline" }));
    expect(pipeline.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent)).toEqual([
      "1. Market Scanner", "2. Market Trend", "3. Options Selector", "4. Execution Signal", "5. Controller",
    ]);
    expect(screen.getByRole("note")).toHaveTextContent("Advisory only, no orders are placed");
    const scanner = within(pipeline.getByRole("region", { name: "1. Market Scanner" }));
    expect(scanner.getByText("Running")).toBeVisible();
    expect(scanner.getByText("12 s ago")).toHaveAttribute("datetime", "2026-12-01T04:30:00Z");
    expect(scanner.getByText(/10:00:02 IST/)).toHaveAttribute("datetime", "2026-12-01T04:30:02Z");
    for (const stage of pipeline.getAllByRole("region").slice(1)) {
      expect(stage).toHaveTextContent("Disabled");
      expect(stage).toHaveTextContent("Not built yet");
      expect(within(stage).getAllByText("—")).toHaveLength(2);
    }
    expect(screen.queryByRole("button", { name: /buy|sell|order/i })).not.toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("shows severities, rule and feed events, instrument freshness, and advancing quote age", async () => {
    const fetch = mockScanner(({ pathname }) => ok(pathname === statusPath ? scannerStatus() : scannerPage([ruleSignal(2), feedSignal(1)])));
    await mount();
    expect(fetch).toHaveBeenCalledWith(`${signalsPath}?limit=100`, expect.objectContaining({ mode: "same-origin", cache: "no-store" }));
    const status = within(screen.getByRole("region", { name: "Market scanner status" }));
    expect(status.getByText("Live")).toBeVisible();
    expect(status.getByText("Scanning")).toBeVisible();
    expect(status.getByText("Quotes stale after 15 s")).toBeVisible();
    const [rule, feed] = signalList().getAllByRole("listitem");
    expect(rule).toHaveTextContent("NSE:SBIN");
    expect(rule).toHaveTextContent("Fast move");
    expect(rule).toHaveTextContent("Warning");
    expect(rule).toHaveTextContent(ruleSignal(2).reason);
    expect(within(rule).getByText("Feed at observation")).toBeVisible();
    expect(within(rule).getByText("Live", { exact: true })).toBeVisible();
    expect(within(rule).getByText("12 s ago")).toHaveAttribute("datetime", "2026-12-01T04:30:00Z");
    expect(rule.querySelector("time[datetime='2026-12-01T04:30:02Z']")).toBeInTheDocument();
    expect(feed).toHaveTextContent("Feed event");
    expect(feed).toHaveTextContent("Feed degraded");
    expect(feed).toHaveTextContent(feedSignal(1).reason);
    expect(feed).toHaveTextContent("Feed stale");
    expect(feed).not.toHaveTextContent(/Data age|NSE:/);
    const watched = within(screen.getByRole("region", { name: "Watched instruments" }));
    expect(watched.getByText("Fresh", { exact: true })).toBeVisible();
    expect(watched.getByText("No quote yet")).toBeVisible();
    expect(watched.getAllByRole("listitem")[0]).toHaveTextContent("Last signal");
    await advance(1000);
    expect(within(rule).getByText("13 s ago")).toBeVisible();
    expect(watched.getByText("13 s ago")).toBeVisible();
  });

  it("shows the reconnect link and paused scanner when the token has expired", async () => {
    mockScanner(({ pathname }) => ok(pathname === statusPath ? scannerStatus("run-1", "tokenExpired") : scannerPage()));
    await mount();
    expect(screen.getByText("Zerodha session ended")).toBeVisible();
    expect(within(screen.getByRole("region", { name: "1. Market Scanner" })).getByText("Token expired")).toBeVisible();
    expect(screen.getByRole("link", { name: "Reconnect in Brokers" })).toHaveAttribute("href", "/brokers");
    expect(screen.getByText("Paused")).toBeVisible();
    expect(signalList().getByText("No signals in this scanner run.")).toBeVisible();
  });

  it("marks an aging quote stale before the next poll and preserves missing quote states", async () => {
    const status = scannerStatus();
    status.instruments.push({
      instrumentId: "NSE:UNLISTED", quoteState: "unknown", quoteTimestamp: null, dataAgeMs: null, lastSignalAt: null,
    });
    const fetch = mockScanner(({ pathname }) => ok(pathname === statusPath ? status : scannerPage()));
    await mount();

    const watched = within(screen.getByRole("region", { name: "Watched instruments" }));
    const [stock, index, unknown] = watched.getAllByRole("listitem").map((row) => within(row));
    await advance(3000);
    expect(stock.getByText("15 s ago")).toBeVisible();
    expect(stock.getByText("Fresh")).toBeVisible();

    await advance(1000);
    expect(stock.getByText("16 s ago")).toBeVisible();
    expect(stock.getByText("Stale")).toBeVisible();
    expect(stock.queryByText("Fresh")).not.toBeInTheDocument();
    expect(index.getByText("No quote yet")).toBeVisible();
    expect(unknown.getByText("Unknown instrument")).toBeVisible();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it.each([["closed", "Idle"], ["stale", "Stale"], ["disconnected", "Stale"]] as const)(
    "uses the %s feed state for the scanner stage status",
    async (feed, label) => {
      mockScanner(({ pathname }) => ok(pathname === statusPath ? scannerStatus("run-1", feed) : scannerPage()));
      await mount();
      expect(within(screen.getByRole("region", { name: "1. Market Scanner" })).getByText(label)).toBeVisible();
    },
  );

  it("catches up across two pages, merges by ID, and drops older-run signals on restart", async () => {
    let runId = "run-1";
    let burst = false;
    const cursors: (string | null)[] = [];
    mockScanner(({ pathname, searchParams }) => {
      if (pathname === statusPath) return ok(scannerStatus(runId));
      const cursor = searchParams.get("cursor");
      cursors.push(cursor);
      if (runId === "run-2") return ok(scannerPage([ruleSignal(1, runId)], null, runId));
      if (!burst) return ok(scannerPage([ruleSignal(1)]));
      return ok(cursor ? scannerPage([ruleSignal(2), ruleSignal(1)], "past-known")
        : scannerPage([ruleSignal(4), ruleSignal(3)], "next"));
    });
    await mount();
    burst = true;
    await advance();
    expect(cursors).toEqual([null, null, "next"]);
    expect(signalList().getAllByRole("listitem")).toHaveLength(4);
    expect(signalList().getAllByRole("listitem")[0]).toHaveTextContent(ruleSignal(4).reason);

    runId = "run-2";
    await advance();
    expect(signalList().getAllByRole("listitem")).toHaveLength(1);
    expect(signalList().getByText(ruleSignal(1, runId).reason)).toBeVisible();
    expect(signalList().queryByText(ruleSignal(1).reason)).not.toBeInTheDocument();
    expect(cursors.at(-1)).toBeNull();
  });

  it("restarts from the first page on an invalid cursor", async () => {
    const cursors: (string | null)[] = [];
    mockScanner(({ pathname, searchParams }) => {
      if (pathname === statusPath) return ok(scannerStatus());
      const cursor = searchParams.get("cursor");
      cursors.push(cursor);
      if (cursor) return fail(400, "INVALID_REQUEST");
      return ok(cursors.length === 1 ? scannerPage([ruleSignal(2)], "expired") : scannerPage([ruleSignal(1)]));
    });
    await mount();
    expect(cursors).toEqual([null, "expired", null]);
    expect(signalList().getAllByRole("listitem")).toHaveLength(1);
    expect(signalList().getByText(ruleSignal(1).reason)).toBeVisible();
  });

  it("pauses polling in a hidden tab and refreshes immediately on return", async () => {
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const fetch = mockScanner(({ pathname }) => ok(pathname === statusPath ? scannerStatus() : scannerPage()));
    await mount();
    expect(fetch).toHaveBeenCalledTimes(2);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    await advance(15_000);
    expect(fetch).toHaveBeenCalledTimes(2);
    hidden.mockReturnValue(false);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(fetch).toHaveBeenCalledTimes(4);
    await advance();
    expect(fetch).toHaveBeenCalledTimes(6);
  });

  it("discards a late response from a poll interrupted by hiding the tab", async () => {
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const firstStatus = Promise.withResolvers<Response>();
    const firstSignals = Promise.withResolvers<Response>();
    const interrupted: AbortSignal[] = [];
    let requestCount = 0;
    const fetch = mockScanner(({ pathname }, signal) => {
      if (requestCount++ < 2) {
        if (signal) interrupted.push(signal);
        return pathname === statusPath ? firstStatus.promise : firstSignals.promise;
      }
      return ok(pathname === statusPath ? scannerStatus("run-2") : scannerPage([ruleSignal(2, "run-2")], null, "run-2"));
    });

    await mount();
    expect(screen.getByText("Loading scanner…")).toBeVisible();
    expect(interrupted).toHaveLength(2);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(interrupted.every((signal) => signal.aborted)).toBe(true);
    await advance(5000);
    expect(fetch).toHaveBeenCalledTimes(2);

    hidden.mockReturnValue(false);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(fetch).toHaveBeenCalledTimes(4);
    expect(signalList().getByText(ruleSignal(2, "run-2").reason)).toBeVisible();

    await advance(1000);
    // These responses deliberately ignore abort and complete after the resumed poll.
    await act(async () => {
      firstStatus.resolve(ok(scannerStatus()));
      firstSignals.resolve(ok(scannerPage([ruleSignal(1)])));
    });
    expect(signalList().getByText(ruleSignal(2, "run-2").reason)).toBeVisible();
    expect(signalList().queryByText(ruleSignal(1).reason)).not.toBeInTheDocument();

    await advance(4000);
    expect(fetch).toHaveBeenCalledTimes(6);
    await advance(1000);
    expect(fetch).toHaveBeenCalledTimes(6);
  });

  it("stops polling when the scanner is disabled", async () => {
    const fetch = mockScanner(() => fail(404, "NOT_FOUND"));
    await mount();
    expect(screen.getByText("Market scanner is not enabled.")).toBeVisible();
    expect(within(screen.getByRole("region", { name: "1. Market Scanner" })).getByText("Disabled")).toBeVisible();
    await advance(15_000);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("clears the displayed rows on error and recovers without a demo fallback", async () => {
    let mode: "normal" | "server-error" | "network-error" = "normal";
    mockScanner(({ pathname }) => {
      if (mode === "server-error") return fail(500, "INTERNAL_ERROR");
      if (mode === "network-error") throw new TypeError("Connection dropped");
      return ok(pathname === statusPath ? scannerStatus() : scannerPage([ruleSignal(1)]));
    });
    await mount();
    expect(signalList().getByText(ruleSignal(1).reason)).toBeVisible();
    mode = "server-error";
    await advance();
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load the live market scanner.");
    expect(within(screen.getByRole("region", { name: "1. Market Scanner" })).getByText("Stale")).toBeVisible();
    expect(screen.queryByRole("region", { name: "Scanner signals" })).not.toBeInTheDocument();
    expect(screen.queryByText(ruleSignal(1).reason)).not.toBeInTheDocument();
    mode = "network-error";
    await advance();
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load the live market scanner.");
    expect(screen.queryByRole("region", { name: "Scanner signals" })).not.toBeInTheDocument();
    mode = "normal";
    await advance();
    expect(signalList().getByText(ruleSignal(1).reason)).toBeVisible();
  });

  it.each(["MARKET_OWNER_FORBIDDEN", "TESTER_ACCESS_DENIED"])("hides the panel after %s", async (code) => {
    mockScanner(() => fail(403, code));
    await mount();
    expect(screen.queryByRole("region", { name: "Advisory agent pipeline" })).not.toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("redirects an expired session through sign-in", async () => {
    mockScanner(() => fail(401, "UNAUTHENTICATED"));
    await mount();
    expect(router.replace).toHaveBeenCalledWith("/login");
    expect(screen.queryByRole("region", { name: "Advisory agent pipeline" })).not.toBeInTheDocument();
  });
});
