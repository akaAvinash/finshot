export const screens = [
  { slug: "dashboard", heading: "Trading overview" },
  { slug: "markets", heading: "Markets" },
  { slug: "auto-trading", heading: "Auto Trading" },
  { slug: "brokers", heading: "Brokers" },
  { slug: "strategies", heading: "Strategies" },
  { slug: "backtesting", heading: "Backtesting" },
  { slug: "reports", heading: "Reports" },
  { slug: "agents", heading: "Agents" },
  { slug: "alerts", heading: "Alerts" },
  { slug: "settings", heading: "Settings" },
] as const;
export type Screen = (typeof screens)[number];

/** Deterministic, pairwise-style spread: each case visits a few screens chosen from its number, not the full Cartesian product. */
export function screensFor(n: number, count = 2): Screen[] {
  const step = [1, 3, 7, 9][n % 4]; // coprime with 10, so the walk visits every screen before repeating
  return Array.from({ length: Math.min(count, screens.length) }, (_, k) => screens[(n + k * step) % screens.length]);
}
