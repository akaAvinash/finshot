"use client";

import { ArrowDown, ArrowRight, ListFilter, Radar, Radio, ShieldCheck, TrendingUp, type LucideIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { PageHeading } from "@/components/page-heading";
import { Card } from "@/components/ui/card";
import { Status } from "@/components/ui/status";
import { formatAgentTime } from "@/lib/agents";
import type { OwnerScannerStatus } from "@/lib/api/owner-scanner-client";
import { cn } from "@/lib/utils";
import { DataAge, ScannerDetails } from "./live-market-scanner";
import { useOwnerScanner, type ScannerView } from "./use-owner-scanner";

const stages = [
  { name: "Market Scanner", description: "Flags market moves and feed changes.", icon: Radar,
    accent: "bg-sky-500/10 text-sky-700 dark:text-sky-300" },
  { name: "Market Trend", description: "Summarises market direction and conditions.", icon: TrendingUp,
    accent: "bg-teal-500/10 text-teal-700 dark:text-teal-300" },
  { name: "Options Selector", description: "Picks an option and explains the go or no-go decision.", icon: ListFilter,
    accent: "bg-lime-500/10 text-lime-800 dark:text-lime-300" },
  { name: "Execution Signal", description: "Presents the execution signal for review.", icon: Radio,
    accent: "bg-amber-500/10 text-amber-800 dark:text-amber-300" },
  { name: "Controller", description: "Supervises all four stages, checks data freshness, and records decisions.", icon: ShieldCheck,
    accent: "bg-violet-500/10 text-violet-700 dark:text-violet-300" },
] satisfies { name: string; description: string; icon: LucideIcon; accent: string }[];

const stageTones = { Running: "positive", Idle: "neutral", Stale: "accent", "Token expired": "negative", Disabled: "neutral" } as const;
type StageStatus = keyof typeof stageTones;

function scannerState(view: ScannerView): StageStatus {
  if (view.kind === "disabled") return "Disabled";
  if (view.kind === "error") return "Stale";
  if (view.kind !== "ready") return "Idle";
  const { status } = view.snapshot;
  if (status.feed.status === "tokenExpired") return "Token expired";
  if (status.feed.status === "stale" || status.feed.status === "disconnected") return "Stale";
  return status.feed.status === "live" && status.evaluating ? "Running" : "Idle";
}

function newestQuote(status: OwnerScannerStatus | undefined) {
  return status?.instruments.reduce<string | undefined>((latest, { quoteTimestamp }) => {
    if (quoteTimestamp && (!latest || Date.parse(quoteTimestamp) > Date.parse(latest))) return quoteTimestamp;
    return latest;
  }, undefined);
}

function AgentStage({ stage, index, status, now, lastUpdate, quoteAt }: {
  stage: (typeof stages)[number]; index: number; status: StageStatus; now: number; lastUpdate?: string; quoteAt?: string;
}) {
  const { name, description, icon: Icon, accent } = stage;
  const controller = index === stages.length - 1;
  const headingId = `agent-stage-${index + 1}`;

  return <Card aria-labelledby={headingId} className={cn("flex h-full flex-col gap-3 p-3 sm:p-4",
    controller && "border-violet-500/30 bg-violet-500/5 sm:flex-row sm:items-center sm:justify-between sm:gap-6")}>
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span aria-hidden className={cn("grid size-8 shrink-0 place-items-center rounded-lg", accent)}><Icon className="size-4" /></span>
        <h3 id={headingId} className="text-sm font-semibold"><span className="text-muted-foreground">{index + 1}.</span> {name}</h3>
      </div>
      <p className="text-xs leading-relaxed text-muted-foreground">{description}</p>
    </div>
    <div className={cn("space-y-2", !controller && "mt-auto")}>
      <div className="flex flex-wrap items-center gap-2">
        <Status tone={stageTones[status]} dot>{status}</Status>
        {index > 0 && <span className="text-xs text-muted-foreground">Not built yet</span>}
      </div>
      <dl className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground [&>div]:flex [&>div]:gap-1">
        <div><dt>Data age</dt><dd>{quoteAt ? <DataAge at={quoteAt} now={now} /> : "—"}</dd></div>
        <div><dt>Last update</dt><dd>{lastUpdate ? <time dateTime={lastUpdate}>{formatAgentTime(lastUpdate, "second")}</time> : "—"}</dd></div>
      </dl>
    </div>
  </Card>;
}

export function OwnerAgentPipeline() {
  const scanner = useOwnerScanner();
  const status = scanner.kind === "ready" ? scanner.snapshot.status : scanner.kind === "error" ? scanner.lastStatus : undefined;
  const [now, setNow] = useState(() => Date.now());
  const hasTiming = Boolean(status);

  useEffect(() => {
    if (!hasTiming) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasTiming]);

  if (scanner.kind === "hidden") return null;

  return <div className="space-y-4 sm:space-y-5">
    <div role="note" className="sticky top-16 z-10 flex items-center gap-2 rounded-lg border border-primary/30 bg-card px-3 py-2 text-sm font-medium text-accent-foreground">
      <ShieldCheck aria-hidden className="size-4 shrink-0" />
      Advisory only, no orders are placed
    </div>
    <PageHeading title="Agents" description="Follow market data from the scanner through the advisory pipeline." />
    <section aria-labelledby="owner-agent-pipeline" className="space-y-7">
      <h2 id="owner-agent-pipeline" className="sr-only">Advisory agent pipeline</h2>
      <div className="relative rounded-lg border border-border bg-surface-raised/40 px-4 py-2.5 text-center text-sm font-medium">
        Zerodha market feed
        <ArrowDown aria-hidden className="pointer-events-none absolute left-1/2 top-full mt-1.5 size-4 -translate-x-1/2 text-muted-foreground xl:left-[12%]" />
      </div>
      <ol className="grid gap-7 xl:grid-cols-4 xl:gap-y-12">
        {stages.map((stage, index) => {
          const controller = index === stages.length - 1;
          return <li key={stage.name} className={cn("relative min-w-0", controller && "xl:col-span-4")}>
            <AgentStage stage={stage} index={index} status={index === 0 ? scannerState(scanner) : "Disabled"} now={now}
              lastUpdate={index === 0 ? status?.asOf : undefined} quoteAt={index === 0 ? newestQuote(status) : undefined} />
            {!controller && <ArrowDown aria-hidden
              className="pointer-events-none absolute left-1/2 top-full mt-1.5 size-4 -translate-x-1/2 text-muted-foreground xl:mt-4" />}
            {index < stages.length - 2 && <ArrowRight aria-hidden
              className="pointer-events-none absolute left-full top-1/2 ml-1.5 hidden size-4 -translate-y-1/2 text-muted-foreground xl:block" />}
          </li>;
        })}
      </ol>
    </section>
    <ScannerDetails view={scanner} now={now} />
  </div>;
}
