import { act, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LiveMarketScanner } from "@/components/agents/live-market-scanner";

vi.mock("@/components/markets/owner-quote-feed", () => ({
  OwnerQuoteProvider: ({ children }: { children: ReactNode }) => children,
  OwnerQuoteNotice: () => <p>Live quotes</p>,
  useOwnerQuoteFeed: () => undefined,
}));

afterEach(() => vi.useRealTimers());

describe("Live Market Scanner", () => {
  it("distinguishes a connected quote feed from a scanner service with no data source yet", () => {
    const { rerender } = render(<LiveMarketScanner />);
    const signals = screen.getByRole("region", { name: "Scanner signals" });
    expect(screen.getByText("Live quotes")).toBeVisible();
    expect(signals).toHaveTextContent("Awaiting live signals from the scanner service.");

    rerender(<LiveMarketScanner signals={[]} />);
    expect(signals).toHaveTextContent("No signals in the current view.");
  });

  it("shows the instrument, reason, and advancing age of the data behind an advisory", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-01T04:30:12Z"));
    render(<LiveMarketScanner signals={[{
      id: "signal-1",
      instrumentId: "NSE:SBIN",
      reason: "Volume exceeded the prevailing five-minute range.",
      dataAsOf: "2026-12-01T04:30:00Z",
      flaggedAt: "2026-12-01T04:30:02Z",
    }]} />);
    const signal = screen.getByRole("listitem");
    expect(within(signal).getByRole("heading", { name: "SBIN" })).toBeVisible();
    expect(signal).toHaveTextContent("NSE:SBIN");
    expect(signal).toHaveTextContent("Volume exceeded the prevailing five-minute range.");
    expect(within(signal).getByText("Flagged").nextElementSibling?.querySelector("time"))
      .toHaveAttribute("datetime", "2026-12-01T04:30:02Z");

    act(() => vi.advanceTimersByTime(1000));
    expect(within(signal).getByText("13 s ago")).toHaveAttribute("datetime", "2026-12-01T04:30:00Z");
    act(() => vi.advanceTimersByTime(60_000));
    expect(within(signal).getByText("1 min ago")).toBeVisible();
  });
});
