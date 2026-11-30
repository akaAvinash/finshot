import "server-only";

import type { requireWorkspaceSession } from "@/lib/auth/workspace-session";
import type { MarketStreamMode } from "@/lib/api/market-stream";

export function workspaceMarketStream(session: Awaited<ReturnType<typeof requireWorkspaceSession>>): MarketStreamMode | undefined {
  const provider = process.env.TRADEO_MARKET_STREAM_PROVIDER;
  if (provider !== "kite" && provider !== "mock") return;
  if (session.mode === "staging" && session.totpEnabled && !session.tester &&
    session.userId === process.env.TRADEO_MARKET_STREAM_OWNER_USER_ID) return provider;
}
