import type { Metadata } from "next";
import { Dashboard } from "@/components/dashboard/dashboard";
import { StagingDashboard } from "@/components/dashboard/staging-dashboard";
import { requireWorkspaceSession } from "@/lib/auth/workspace-session";
import { dashboardDate } from "@/lib/dashboard-ledger";
import { workspaceMarketStream } from "@/lib/market/workspace-stream";

export const metadata: Metadata = { title: "Dashboard" };

export default async function DashboardPage() {
  const session = await requireWorkspaceSession();
  return session.mode === "staging"
    ? <StagingDashboard today={dashboardDate(new Date())} ownerQuotes={workspaceMarketStream(session) === "kite"} />
    : <Dashboard />;
}
