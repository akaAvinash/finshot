import { Card } from "@/components/ui/card";
import { Status } from "@/components/ui/status";
import { formatAgentTime } from "@/lib/agents";
import type { AgentHandoff, OwnerAgentPipeline, OwnerScannerShortlist, PipelineDecision } from "@/lib/api/owner-pipeline-client";
import type { OwnerScannerFeedStatus } from "@/lib/api/owner-scanner-client";

export const pipelineFeedLabels = {
  live: "Live", closed: "Market closed", stale: "Feed stale", tokenExpired: "Zerodha session ended", disconnected: "Disconnected",
} satisfies Record<OwnerScannerFeedStatus, string>;
const handoffBadges = {
  ok: { label: "OK", tone: "positive" }, stale: { label: "Stale", tone: "accent" },
  blocked: { label: "Blocked", tone: "negative" }, paused: { label: "Paused", tone: "accent" },
  notBuilt: { label: "Not built yet", tone: "neutral" },
} as const satisfies Record<AgentHandoff["status"], { label: string; tone: "positive" | "accent" | "negative" | "neutral" }>;
const agentLabels = {
  "market-scanner": "Market Scanner", "market-trend": "Market Trend", "options-selector": "Options Selector",
  "execution-signal": "Execution Signal", controller: "Controller",
} satisfies Record<PipelineDecision["agent"], string>;
const decisionLabels = {
  published: "Published", skipped: "Skipped", statusChanged: "Status changed",
  killSwitchOn: "Kill switch engaged", killSwitchOff: "Kill switch cleared",
} satisfies Record<PipelineDecision["decision"], string>;
const number = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });

export function formatPipelineAge(milliseconds: number | null) {
  if (milliseconds === null) return "—";
  return milliseconds < 1000 ? `${number.format(milliseconds)} ms` : `${number.format(milliseconds / 1000)} s`;
}

export function HandoffBadge({ status }: { status: AgentHandoff["status"] }) {
  const badge = handoffBadges[status];
  return <Status tone={badge.tone} dot>{badge.label}</Status>;
}

export function PipelineTime({ value }: { value: string | null }) {
  return value ? <time dateTime={value}>{formatAgentTime(value, "second")}</time> : "—";
}

export function DecisionLog({ decisions }: { decisions: OwnerAgentPipeline["controller"]["decisions"] }) {
  return <Card aria-labelledby="controller-decisions" className="space-y-3 p-4 sm:p-5">
    <h2 id="controller-decisions" className="font-semibold">Controller decision log</h2>
    {decisions.length === 0 ? <p className="text-sm text-muted-foreground">No decisions recorded in this run.</p> :
      <ol className="max-h-72 divide-y divide-border overflow-y-auto rounded-lg border border-border"
        aria-label="Decisions, newest first" tabIndex={0}>
        {decisions.map(({ at, agent, decision, handoffId, reason }, index) => <li
          key={`${at}:${agent}:${decision}:${handoffId ?? ""}:${index}`} className="space-y-1 px-3 py-2.5 wrap-anywhere">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <strong>{agentLabels[agent]}</strong>
            <Status>{decisionLabels[decision]}</Status>
            <span className="text-muted-foreground"><PipelineTime value={at} /></span>
          </div>
          <p className="text-sm text-muted-foreground">{reason}</p>
        </li>)}
      </ol>}
  </Card>;
}

export function OptionsUniverse({ universe }: { universe: OwnerScannerShortlist["universe"] }) {
  return <Card aria-labelledby="options-universe" className="space-y-3 p-4 sm:p-5">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h2 id="options-universe" className="font-semibold">Options universe</h2>
      <Status>{number.format(universe.contractCount)} contracts</Status>
    </header>
    <ul className="divide-y divide-border rounded-lg border border-border">
      {universe.underlyings.map(({ instrumentId, name, atmStrike, expiries }) => <li key={instrumentId}
        className="grid gap-2 px-3 py-2.5 text-sm sm:grid-cols-[minmax(0,1fr)_minmax(7rem,0.5fr)_minmax(0,1fr)]">
        <div className="flex flex-wrap items-baseline gap-x-2">
          <strong>{name}</strong><span className="text-xs text-muted-foreground">{instrumentId}</span>
        </div>
        <span className="text-muted-foreground">ATM strike <span className="font-medium text-foreground">{atmStrike === null ? "—" : number.format(atmStrike)}</span></span>
        <span className="flex flex-wrap gap-x-2 text-muted-foreground">Expiries
          {expiries.length > 0
            ? expiries.map((expiry) => <time className="text-foreground" key={expiry} dateTime={expiry}>{expiry}</time>)
            : "—"}
        </span>
      </li>)}
    </ul>
  </Card>;
}

export function RankedShortlist({ shortlist }: { shortlist: OwnerScannerShortlist }) {
  const { handoff, items } = shortlist;
  return <Card aria-labelledby="ranked-shortlist" className="space-y-4 p-4 sm:p-5">
    <header className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="ranked-shortlist" className="font-semibold">Ranked shortlist</h2>
        <HandoffBadge status={handoff.status} />
      </div>
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground [&>div]:flex [&>div]:gap-1.5">
        <div><dt>Produced</dt><dd><PipelineTime value={handoff.producedAt} /></dd></div>
        <div><dt>Data age at handoff</dt><dd>{formatPipelineAge(handoff.dataAgeMs)}</dd></div>
        <div><dt>Feed at handoff</dt><dd>{pipelineFeedLabels[handoff.feedStatus]}</dd></div>
      </dl>
    </header>
    {items.length === 0 ? <p className="text-sm text-muted-foreground">No options in the latest shortlist.</p> :
      <ol className="space-y-2" aria-label="Options ranked by score">
        {items.map(({ instrumentId, rank, underlying, expiry, strike, optionType, score, spreadBps, quoteTimestamp, dataAgeMs, reasons }) =>
          <li key={instrumentId} className="space-y-2 rounded-lg border border-border p-3 wrap-anywhere">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <span className="text-xs tabular-nums text-muted-foreground">#{rank}</span>
              <h3 className="text-sm font-semibold">{instrumentId}</h3>
              <span className="text-xs text-muted-foreground">{underlying} · {number.format(strike)} {optionType} · <time dateTime={expiry}>{expiry}</time></span>
            </div>
            <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground [&>div]:flex [&>div]:gap-1.5">
              <div><dt>Score</dt><dd>{number.format(score)}</dd></div>
              <div><dt>Spread</dt><dd>{spreadBps === null ? "—" : `${number.format(spreadBps)} bps`}</dd></div>
              <div><dt>Quote age at ranking</dt>
                <dd><time dateTime={quoteTimestamp} title={formatAgentTime(quoteTimestamp, "second")}>{formatPipelineAge(dataAgeMs)}</time></dd>
              </div>
            </dl>
            <ul className="space-y-1 text-xs text-muted-foreground" aria-label="Ranking reasons">
              {reasons.map(({ code, text }) => <li key={code} className="flex flex-wrap gap-x-2">
                <span className="font-mono text-accent-foreground">{code}</span>{text}
              </li>)}
            </ul>
          </li>)}
      </ol>}
  </Card>;
}
