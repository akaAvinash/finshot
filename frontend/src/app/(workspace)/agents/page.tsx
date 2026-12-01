import type { Metadata } from "next";
import { Agents } from "@/components/agents/agents";
import { OwnerAgentPipeline } from "@/components/agents/owner-agent-pipeline";
import { StagingAgents } from "@/components/agents/staging-agents";
import { requireWorkspaceSession } from "@/lib/auth/workspace-session";
import { workspaceMarketStream } from "@/lib/market/workspace-stream";

export const metadata: Metadata = { title: "Agents" };

export default async function AgentsPage() {
  const session = await requireWorkspaceSession();
  if (session.mode !== "staging") return <Agents />;
  return workspaceMarketStream(session) === "kite" ? <OwnerAgentPipeline /> : <StagingAgents />;
}
