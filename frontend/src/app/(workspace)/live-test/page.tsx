import type { Metadata } from "next";
import { cookies } from "next/headers";
import { notFound } from "next/navigation";
import { LiveTest } from "@/components/live-orders/live-test";
import { isLiveArming, isLiveKillSwitch, liveOrdersPath, probeIdPattern } from "@/lib/api/live-orders";
import { readAuthConfig } from "@/lib/auth/config";
import { authCookieHeader, sessionCookie } from "@/lib/auth/upstream";
import { requireWorkspaceSession } from "@/lib/auth/workspace-session";

export const metadata: Metadata = { title: "Live order test" };

async function readLiveControls(upstream: string, cookie: string) {
  const read = async (path: string) => {
    const response = await fetch(`${upstream}${liveOrdersPath}/${path}`, {
      headers: { Accept: "application/json", Cookie: cookie },
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(8000),
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  };

  try {
    const killSwitch = await read("kill-switch");
    if (killSwitch.status !== 200 || !isLiveKillSwitch(killSwitch.body)) return;
    const arming = await read("arming").catch(() => null);
    if (arming?.status === 503 && arming.body?.code === "LIVE_ORDERS_UNAVAILABLE") return;
    return {
      killSwitch: killSwitch.body,
      arming: arming?.status === 200 && isLiveArming(arming.body) ? arming.body : null,
    } as const;
  } catch {
    // The backend must confirm owner access before this page renders.
  }
}

type SearchParams = { probe?: string | string[]; pendingStart?: string | string[] };

export default async function LiveTestPage({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const session = await requireWorkspaceSession();
  const config = readAuthConfig();
  if (session.mode !== "staging" || session.tester || config.mode !== "staging") notFound();

  const cookieStore = await cookies();
  const cookie = authCookieHeader((name) => name === sessionCookie ? cookieStore.get(name)?.value : undefined);
  const controls = await readLiveControls(config.upstream, cookie);
  if (!controls) notFound();

  const { probe, pendingStart } = await searchParams;
  const probeId = typeof probe === "string" && probeIdPattern.test(probe) ? probe : undefined;

  return (
    <div className="mx-auto w-full max-w-3xl space-y-5">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold">Live order test</h1>
        <p className="text-sm text-muted-foreground">Select an NSE share and buy through a Zerodha MIS latency probe with a 300-second hold.</p>
      </header>
      <LiveTest initialArming={controls.arming} initialKillSwitch={controls.killSwitch}
        initialProbe={probeId ? { id: probeId, pendingStart: pendingStart === "1" } : undefined} />
    </div>
  );
}
