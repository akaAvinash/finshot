import type { Metadata } from "next";
import { Agents } from "@/components/agents/agents";
import { StagingAgents } from "@/components/agents/staging-agents";
import { requireWorkspaceSession } from "@/lib/auth/workspace-session";
import { workspaceMarketStream } from "@/lib/market/workspace-stream";

export const metadata: Metadata = { title: "Agents" };

export default async function AgentsPage() {
  const session = await requireWorkspaceSession();
  return session.mode === "staging"
    ? <StagingAgents ownerMarketScanner={workspaceMarketStream(session) === "kite"} />
    : <Agents />;
}
