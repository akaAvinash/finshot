import type { Metadata } from "next";
import { Markets } from "@/components/markets/markets";
import { requireWorkspaceSession } from "@/lib/auth/workspace-session";

export const metadata: Metadata = { title: "Markets" };

export default async function MarketsPage() {
  const session = await requireWorkspaceSession();
  const configuredStream = process.env.TRADEO_MARKET_STREAM_PROVIDER;
  const stream = session.mode === "staging" && session.totpEnabled && !session.tester &&
    session.userId === process.env.TRADEO_MARKET_STREAM_OWNER_USER_ID &&
    (configuredStream === "kite" || configuredStream === "mock") ? configuredStream : undefined;
  return <Markets mode={session.mode} stream={stream} />;
}
