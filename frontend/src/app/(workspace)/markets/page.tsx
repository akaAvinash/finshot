import type { Metadata } from "next";
import { Markets } from "@/components/markets/markets";
import { requireWorkspaceSession } from "@/lib/auth/workspace-session";
import { workspaceMarketStream } from "@/lib/market/workspace-stream";

export const metadata: Metadata = { title: "Markets" };

export default async function MarketsPage() {
  const session = await requireWorkspaceSession();
  return <Markets mode={session.mode} stream={workspaceMarketStream(session)} />;
}
