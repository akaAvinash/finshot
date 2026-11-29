import { render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CandlestickChart } from "@/components/markets/candlestick-chart";
import type { MarketCandle } from "@/lib/api/market-types";

const { series, chart } = vi.hoisted(() => {
  const series = { setData: vi.fn(), update: vi.fn(), applyOptions: vi.fn() };
  const chart = {
    addSeries: vi.fn(() => series), applyOptions: vi.fn(),
    timeScale: () => ({ fitContent: vi.fn() }), subscribeCrosshairMove: vi.fn(), remove: vi.fn(),
  };
  return { series, chart };
});

vi.mock("lightweight-charts", async (importOriginal) => ({
  ...await importOriginal<typeof import("lightweight-charts")>(),
  createChart: vi.fn(() => chart),
}));

const first: MarketCandle = { time: "2026-11-27T03:45:00Z", open: 100, high: 104, low: 99, close: 103, volume: null };
const second: MarketCandle = { ...first, time: "2026-11-27T03:46:00Z", open: 103, close: 104 };

function point({ time, open, high, low, close }: MarketCandle) {
  return { time: Date.parse(time) / 1000, open, high, low, close };
}

describe("streaming candlestick series", () => {
  beforeEach(() => vi.clearAllMocks());

  it("updates a changed last candle at the same timestamp", () => {
    const view = render(<CandlestickChart candles={[first, second]} timeframe="1m" />);
    const updated = { ...second, close: 101 };
    view.rerender(<CandlestickChart candles={[first, updated]} timeframe="1m" />);

    expect(series.setData).toHaveBeenCalledExactlyOnceWith([point(first), point(second)]);
    expect(series.update).toHaveBeenCalledExactlyOnceWith(point(updated));
  });

  it("appends a new candle while preserving the existing series", () => {
    const view = render(<CandlestickChart candles={[first, second]} timeframe="1m" />);
    const third = { ...second, time: "2026-11-27T03:47:00Z" };
    view.rerender(<CandlestickChart candles={[first, second, third]} timeframe="1m" />);

    expect(series.setData).toHaveBeenCalledExactlyOnceWith([point(first), point(second)]);
    expect(series.update).toHaveBeenCalledExactlyOnceWith(point(third));
    expect(chart.addSeries).toHaveBeenCalledTimes(1);
  });

  it("replaces the series when an earlier candle changes", () => {
    const view = render(<CandlestickChart candles={[first, second]} timeframe="1m" />);
    const corrected = { ...first, close: 102 };
    view.rerender(<CandlestickChart candles={[corrected, second]} timeframe="1m" />);

    expect(series.setData).toHaveBeenCalledTimes(2);
    expect(series.setData).toHaveBeenLastCalledWith([point(corrected), point(second)]);
    expect(series.update).not.toHaveBeenCalled();
  });
});
