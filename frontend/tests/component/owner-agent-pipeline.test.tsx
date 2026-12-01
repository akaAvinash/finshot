import { act, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { OwnerAgentPipeline } from "@/components/agents/owner-agent-pipeline";
import fixture from "../fixtures/owner-pipeline.json";

const router = vi.hoisted(() => ({ replace: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const pipelinePath = "/api/v1/market/owner/pipeline";
const shortlistPath = "/api/v1/market/owner/scanner/shortlist";

function upstream({ pipeline = fixture.pipeline, shortlist = fixture.shortlist, status = 200, code = "NOT_FOUND" }: {
  pipeline?: unknown; shortlist?: unknown; status?: number; code?: string;
} = {}) {
  const fetch = vi.fn(async (path: string) => {
    if (path !== pipelinePath && path !== shortlistPath) return Response.json({ code: "NOT_FOUND" }, { status: 404 });
    if (status !== 200) return Response.json({ code }, { status });
    return Response.json(path === pipelinePath ? pipeline : shortlist);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

async function mount() {
  await act(async () => { render(<OwnerAgentPipeline />); });
}

afterEach(() => {
  router.replace.mockClear();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("shows four server handoffs, controller decisions, the options universe, and ranked reasons", async () => {
  vi.useFakeTimers();
  const fetch = upstream();
  await mount();
  const stages = within(screen.getByRole("region", { name: "Advisory agent pipeline" }));
  expect(stages.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent)).toEqual([
    "1. Market Scanner", "2. Market Trend", "3. Options Selector", "4. Execution Signal", "5. Controller",
  ]);
  const scanner = within(stages.getByRole("region", { name: "1. Market Scanner" }));
  expect(scanner.getByText("OK")).toBeVisible();
  expect(scanner.getByText("2 s")).toBeVisible();
  expect(scanner.getByText(/10:00:10 IST/)).toHaveAttribute("datetime", fixture.pipeline.agents[0].producedAt);
  expect(scanner.getByText("Scanner published a ranked shortlist.")).toBeVisible();
  expect(stages.getAllByText("Not built yet")).toHaveLength(3);
  const controller = within(stages.getByRole("region", { name: "5. Controller" }));
  expect(controller.getByText("Kill switch")).toBeVisible();
  expect(controller.getByText("Clear")).toBeVisible();
  expect(within(screen.getByRole("region", { name: "Controller decision log" })).getAllByRole("listitem").map((item) => item.querySelector("time")?.dateTime))
    .toEqual(["2026-12-01T04:30:10Z", "2026-12-01T04:30:00Z"]);
  const universe = within(screen.getByRole("region", { name: "Options universe" }));
  expect(universe.getByText("84 contracts")).toBeVisible();
  expect(universe.getByText("26,000")).toBeVisible();
  expect(universe.getByText("2026-12-08")).toHaveAttribute("datetime", "2026-12-08");
  const shortlist = within(screen.getByRole("region", { name: "Ranked shortlist" }));
  expect(shortlist.getByText("NFO:NIFTY26DEC26000CE")).toBeVisible();
  for (const text of ["FAST_MOVE", "OI_CHANGE", "PRICE_MOVE", "3.5", "19.98 bps", "3 s"]) {
    expect(shortlist.getByText(text, { exact: true })).toBeVisible();
  }
  expect(screen.getByRole("note")).toHaveTextContent("Advisory only, no orders are placed");
  expect(screen.queryByRole("button", { name: /buy|sell|order/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /live order/i })).not.toBeInTheDocument();

  const pipelineCalls = () => fetch.mock.calls.filter(([path]) => path === pipelinePath || path === shortlistPath);
  expect(pipelineCalls()).toHaveLength(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(pipelineCalls()).toHaveLength(4);
});

it("renders the empty shortlist and an unproduced handoff", async () => {
  upstream({ shortlist: { ...fixture.shortlist, items: [],
    handoff: { ...fixture.shortlist.handoff, id: null, status: "stale", producedAt: null, dataAsOf: null, dataAgeMs: null } } });
  await mount();
  const shortlist = within(screen.getByRole("region", { name: "Ranked shortlist" }));
  expect(shortlist.getByText("No options in the latest shortlist.")).toBeVisible();
  expect(shortlist.getByText("Stale")).toBeVisible();
  expect(shortlist.getAllByText("—")).toHaveLength(2);
});

it("shows pipeline off on 404 and stops polling it", async () => {
  vi.useFakeTimers();
  const fetch = upstream({ status: 404 });
  await mount();
  expect(screen.getByText("The options pipeline is off.")).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Ranked shortlist" })).not.toBeInTheDocument();
  await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
  expect(fetch.mock.calls.filter(([path]) => path === pipelinePath || path === shortlistPath)).toHaveLength(2);
});

it.each(["MARKET_OWNER_FORBIDDEN", "TESTER_ACCESS_DENIED"])("hides owner content after %s", async (code) => {
  upstream({ status: 403, code });
  await mount();
  expect(screen.queryByRole("note")).not.toBeInTheDocument();
  expect(router.replace).not.toHaveBeenCalled();
});

it("returns an expired owner session to sign-in", async () => {
  upstream({ status: 401, code: "UNAUTHENTICATED" });
  await mount();
  expect(screen.queryByRole("note")).not.toBeInTheDocument();
  expect(router.replace).toHaveBeenCalledWith("/login");
});

it.each([["stale", "Feed stale"], ["disconnected", "Disconnected"]])("shows %s feed and the server's blocked reason", async (feedStatus, label) => {
  const [scanner, ...agents] = fixture.pipeline.agents;
  upstream({ pipeline: {
    ...fixture.pipeline, feedStatus,
    agents: [{ ...scanner, status: "blocked", reasons: ["The scanner needs a live feed."] }, ...agents],
  } });
  await mount();
  const stages = within(screen.getByRole("region", { name: "Advisory agent pipeline" }));
  expect(stages.getByText(label, { exact: true })).toBeVisible();
  expect(stages.getByText("Blocked")).toBeVisible();
  expect(stages.getByText("The scanner needs a live feed.")).toBeVisible();
});

it("shows the engaged kill switch as read-only and keeps downstream notBuilt states", async () => {
  const [scanner, ...agents] = fixture.pipeline.agents;
  upstream({ pipeline: { ...fixture.pipeline, agents: [{ ...scanner, status: "paused" }, ...agents],
    controller: { ...fixture.pipeline.controller,
      killSwitch: { engaged: true, reason: "Paused by configuration.", since: "2026-12-01T04:30:00Z" } } } });
  await mount();
  const stages = within(screen.getByRole("region", { name: "Advisory agent pipeline" }));
  expect(stages.getByText("Paused", { exact: true })).toBeVisible();
  expect(stages.getByText("Engaged")).toBeVisible();
  expect(stages.getByText("Paused by configuration.")).toBeVisible();
  expect(stages.getAllByText("Not built yet")).toHaveLength(3);
  expect(stages.queryByRole("button")).not.toBeInTheDocument();
});
