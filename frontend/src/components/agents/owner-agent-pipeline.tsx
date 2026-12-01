"use client";

import { ArrowDown, ArrowRight, ListFilter, Radar, Radio, ShieldCheck, TrendingUp, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { PageHeading } from "@/components/page-heading";
import { Card } from "@/components/ui/card";
import { Status } from "@/components/ui/status";
import {
  refreshOwnerPipeline, type AgentHandoff, type OwnerAgentPipeline as Pipeline, type OwnerPipelineSnapshot, type PipelineAgentId,
} from "@/lib/api/owner-pipeline-client";
import { cn } from "@/lib/utils";
import { ScannerHistory } from "./live-market-scanner";
import { DecisionLog, formatPipelineAge, HandoffBadge, OptionsUniverse, pipelineFeedLabels, PipelineTime, RankedShortlist } from "./options-pipeline-details";
import { useOwnerMarketRead, useOwnerScanner, type OwnerMarketView } from "./use-owner-scanner";

const stages = {
  "market-scanner": { name: "Market Scanner", icon: Radar, accent: "bg-sky-500/10 text-sky-700 dark:text-sky-300" },
  "market-trend": { name: "Market Trend", icon: TrendingUp, accent: "bg-teal-500/10 text-teal-700 dark:text-teal-300" },
  "options-selector": { name: "Options Selector", icon: ListFilter, accent: "bg-lime-500/10 text-lime-800 dark:text-lime-300" },
  "execution-signal": { name: "Execution Signal", icon: Radio, accent: "bg-amber-500/10 text-amber-800 dark:text-amber-300" },
} satisfies Record<PipelineAgentId, { name: string; icon: LucideIcon; accent: string }>;

function AgentStage({ handoff, index }: { handoff: AgentHandoff; index: number }) {
  const { name, icon: Icon, accent } = stages[handoff.agent];
  const headingId = `agent-stage-${index + 1}`;
  return <Card aria-labelledby={headingId} className="flex h-full flex-col gap-3 p-3 sm:p-4">
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <span aria-hidden className={cn("grid size-8 shrink-0 place-items-center rounded-lg", accent)}><Icon className="size-4" /></span>
      <h3 id={headingId} className="text-sm font-semibold"><span className="text-muted-foreground">{index + 1}.</span> {name}</h3>
    </div>
    <div className="space-y-2">
      <HandoffBadge status={handoff.status} />
      {handoff.reasons.length > 0 && <ul className="space-y-1 text-xs text-muted-foreground wrap-anywhere">
        {handoff.reasons.map((reason, reasonIndex) => <li key={`${reasonIndex}:${reason}`}>{reason}</li>)}
      </ul>}
    </div>
    <dl className="mt-auto flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground [&>div]:flex [&>div]:gap-1">
      <div><dt>Data age at handoff</dt><dd>{formatPipelineAge(handoff.dataAgeMs)}</dd></div>
      <div><dt>Last update</dt><dd><PipelineTime value={handoff.producedAt} /></dd></div>
    </dl>
  </Card>;
}

function Controller({ pipeline }: { pipeline: Pipeline }) {
  const { killSwitch, freshnessLimitSeconds, cycleSeconds } = pipeline.controller;
  return <Card aria-labelledby="agent-stage-5" className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 border-violet-500/30 bg-violet-500/5 p-3 sm:p-4">
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span aria-hidden className="grid size-8 place-items-center rounded-lg bg-violet-500/10 text-violet-700 dark:text-violet-300"><ShieldCheck className="size-4" /></span>
        <h3 id="agent-stage-5" className="text-sm font-semibold"><span className="text-muted-foreground">5.</span> Controller</h3>
      </div>
      <p className="text-xs text-muted-foreground">Freshness limit {freshnessLimitSeconds} s · Cycle {cycleSeconds} s</p>
    </div>
    <div className="space-y-1 text-sm wrap-anywhere">
      <div className="flex flex-wrap items-center gap-2"><span>Kill switch</span>
        <Status tone={killSwitch.engaged ? "negative" : "neutral"} dot>{killSwitch.engaged ? "Engaged" : "Clear"}</Status>
      </div>
      {killSwitch.reason && <p className="text-xs text-muted-foreground">{killSwitch.reason}</p>}
      {killSwitch.since && <p className="text-xs text-muted-foreground">Since <PipelineTime value={killSwitch.since} /></p>}
    </div>
  </Card>;
}

function ConnectedStages({ pipeline }: { pipeline: Pipeline }) {
  return <section aria-labelledby="owner-agent-pipeline" className="space-y-7">
    <h2 id="owner-agent-pipeline" className="sr-only">Advisory agent pipeline</h2>
    <div className="relative flex flex-wrap items-center justify-center gap-2 rounded-lg border border-border bg-surface-raised/40 px-4 py-2.5 text-sm font-medium">
      Zerodha market feed
      <Status tone={pipeline.feedStatus === "live" ? "positive" : "neutral"} dot>{pipelineFeedLabels[pipeline.feedStatus]}</Status>
      {pipeline.feedStatus === "tokenExpired" && <Link href="/brokers" className="text-xs underline underline-offset-2">Reconnect in Brokers</Link>}
      <ArrowDown aria-hidden className="pointer-events-none absolute left-1/2 top-full mt-1.5 size-4 -translate-x-1/2 text-muted-foreground xl:left-[12%]" />
    </div>
    <ol className="grid gap-7 xl:grid-cols-4 xl:gap-y-12">
      {pipeline.agents.map((handoff, index) => <li key={handoff.agent} className="relative min-w-0">
        <AgentStage handoff={handoff} index={index} />
        <ArrowDown aria-hidden
          className="pointer-events-none absolute left-1/2 top-full mt-1.5 size-4 -translate-x-1/2 text-muted-foreground xl:mt-4" />
        {index < pipeline.agents.length - 1 && <ArrowRight aria-hidden
          className="pointer-events-none absolute left-full top-1/2 ml-1.5 hidden size-4 -translate-y-1/2 text-muted-foreground xl:block" />}
      </li>)}
      <li className="min-w-0 xl:col-span-4"><Controller pipeline={pipeline} /></li>
    </ol>
  </section>;
}

function AgentsReadout({ view }: { view: OwnerMarketView<OwnerPipelineSnapshot> }) {
  const scanner = useOwnerScanner();
  if (scanner.kind === "hidden") return null;
  return <div className="space-y-4 sm:space-y-5">
    <div role="note" className="sticky top-16 z-10 flex items-center gap-2 rounded-lg border border-primary/30 bg-card px-3 py-2 text-sm font-medium text-accent-foreground">
      <ShieldCheck aria-hidden className="size-4 shrink-0" />
      Advisory only, no orders are placed
    </div>
    <PageHeading title="Agents" description="Follow the market scanner, option rankings, and controller decisions." />
    {view.kind === "loading" && <Card role="status" className="p-4 text-sm text-muted-foreground">Loading options pipeline…</Card>}
    {view.kind === "disabled" && <Card role="status" className="p-4 text-sm text-muted-foreground">The options pipeline is off.</Card>}
    {view.kind === "error" && <Card role="alert" className="p-4 text-sm text-negative">{view.message}</Card>}
    {view.kind === "ready" && <>
      <ConnectedStages pipeline={view.snapshot.pipeline} />
      <DecisionLog decisions={view.snapshot.pipeline.controller.decisions} />
      <OptionsUniverse universe={view.snapshot.shortlist.universe} />
      <RankedShortlist shortlist={view.snapshot.shortlist} />
    </>}
    <ScannerHistory view={scanner} />
  </div>;
}

export function OwnerAgentPipeline() {
  const view = useOwnerMarketRead(refreshOwnerPipeline, "Could not load the options pipeline.");
  return view.kind === "hidden" ? null : <AgentsReadout view={view} />;
}
