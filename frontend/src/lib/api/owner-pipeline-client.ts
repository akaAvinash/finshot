import { isInstrumentId } from "./market-client";
import { isOwnerScannerFeedStatus, type OwnerScannerFeedStatus } from "./owner-scanner-client";
import { isOneOf, isRecord, isTimestamp, stagingRequest } from "./staging-client";

export const pipelineAgentIds = ["market-scanner", "market-trend", "options-selector", "execution-signal"] as const;
const handoffStatuses = ["ok", "stale", "blocked", "paused", "notBuilt"] as const;
const decisionTypes = ["published", "skipped", "statusChanged", "killSwitchOn", "killSwitchOff"] as const;
const shortlistReasons = ["FAST_MOVE", "OI_CHANGE", "PRICE_MOVE"] as const;

export type PipelineAgentId = (typeof pipelineAgentIds)[number];
export type AgentHandoff = {
  id: string | null;
  agent: PipelineAgentId;
  status: (typeof handoffStatuses)[number];
  producedAt: string | null;
  dataAsOf: string | null;
  dataAgeMs: number | null;
  feedStatus: OwnerScannerFeedStatus;
  reasons: string[];
  inputs: string[];
};
export type PipelineDecision = {
  at: string;
  agent: PipelineAgentId | "controller";
  decision: (typeof decisionTypes)[number];
  handoffId: string | null;
  reason: string;
};
type AdvisoryRun = { source: "market"; role: "advisory"; runId: string };
export type OwnerAgentPipeline = AdvisoryRun & {
  asOf: string;
  feedStatus: OwnerScannerFeedStatus;
  agents: AgentHandoff[];
  controller: {
    killSwitch: { engaged: boolean; reason: string | null; since: string | null };
    freshnessLimitSeconds: number;
    cycleSeconds: number;
    decisions: PipelineDecision[];
  };
};
type Underlying = { instrumentId: string; name: string; lastPrice: number | null; atmStrike: number | null; expiries: string[] };
type ScannerOptionsUniverse = {
  expiriesPerUnderlying: number; strikesEachSide: number; contractCount: number; underlyings: Underlying[];
};
type ShortlistSettings = {
  cycleSeconds: number; shortlistSize: number; moveWindowSeconds: number; fastMovePercent: number;
  oiStepPercent: number; priceMoveStepPercent: number; maxSpreadBps: number; freshnessLimitSeconds: number;
};
export type ShortlistItem = {
  rank: number; instrumentId: string; underlying: string; expiry: string; strike: number; optionType: "CE" | "PE";
  score: number; reasons: { code: (typeof shortlistReasons)[number]; text: string }[];
  lastPrice: number; bestBid: number | null; bestAsk: number | null; spreadBps: number | null;
  volume: number | null; oi: number | null; oiChangePercent: number | null; oiBaseAt: string | null;
  changePercent: number; movePercent: number; quoteTimestamp: string; dataAgeMs: number;
};
export type OwnerScannerShortlist = AdvisoryRun & {
  handoff: AgentHandoff; settings: ShortlistSettings; universe: ScannerOptionsUniverse; items: ShortlistItem[];
};

function text(value: unknown, max = Infinity, min = 1): value is string {
  return typeof value === "string" && value.length >= min && value.length <= max;
}
function integer(value: unknown, min: number, max = Infinity): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= min && value <= max;
}
function positive(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}
function date(value: unknown) {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) && isTimestamp(value) &&
    new Date(value).toISOString().slice(0, 10) === value;
}
function nullableTime(value: unknown) {
  return value === null || isTimestamp(value);
}
function texts(value: unknown, maxCount: number, maxLength: number) {
  return Array.isArray(value) && value.length <= maxCount && value.every((item) => text(item, maxLength));
}
function isAdvisoryRun(value: unknown): value is AdvisoryRun & Record<string, unknown> {
  return isRecord(value) && value.source === "market" && value.role === "advisory" && text(value.runId, 64);
}
function isHandoff(value: unknown): value is AgentHandoff {
  return isRecord(value) && (value.id === null || text(value.id, 64)) && isOneOf(value.agent, pipelineAgentIds) &&
    isOneOf(value.status, handoffStatuses) && nullableTime(value.producedAt) && nullableTime(value.dataAsOf) &&
    (value.dataAgeMs === null || integer(value.dataAgeMs, 0)) && isOwnerScannerFeedStatus(value.feedStatus) &&
    texts(value.reasons, 10, 300) && texts(value.inputs, 10, 64);
}
function isDecision(value: unknown): value is PipelineDecision {
  return isRecord(value) && isTimestamp(value.at) && (value.agent === "controller" || isOneOf(value.agent, pipelineAgentIds)) &&
    isOneOf(value.decision, decisionTypes) && (value.handoffId === null || text(value.handoffId, 64, 0)) && text(value.reason, 300);
}
function isController(value: unknown): value is OwnerAgentPipeline["controller"] {
  if (!isRecord(value) || !integer(value.freshnessLimitSeconds, 1, 600) || !integer(value.cycleSeconds, 1, 300) ||
      !Array.isArray(value.decisions) || value.decisions.length > 50 || !value.decisions.every(isDecision)) return false;
  const { killSwitch } = value;
  return isRecord(killSwitch) && typeof killSwitch.engaged === "boolean" &&
    (killSwitch.reason === null || text(killSwitch.reason, 300, 0)) && nullableTime(killSwitch.since);
}
function parsePipeline(value: unknown): OwnerAgentPipeline | undefined {
  if (!isAdvisoryRun(value) || !isTimestamp(value.asOf) || !isOwnerScannerFeedStatus(value.feedStatus) ||
      !Array.isArray(value.agents) || value.agents.length !== pipelineAgentIds.length ||
      !value.agents.every((agent, index) => isHandoff(agent) && agent.agent === pipelineAgentIds[index]) ||
      !isController(value.controller)) return;
  return value as OwnerAgentPipeline;
}
function isUnderlying(value: unknown): value is Underlying {
  return isRecord(value) && isInstrumentId(value.instrumentId) && text(value.name) &&
    (value.lastPrice === null || positive(value.lastPrice)) && (value.atmStrike === null || positive(value.atmStrike)) &&
    Array.isArray(value.expiries) && value.expiries.length <= 4 && value.expiries.every(date);
}
function isUniverse(value: unknown): value is ScannerOptionsUniverse {
  return isRecord(value) && integer(value.expiriesPerUnderlying, 1, 4) && integer(value.strikesEachSide, 1, 50) &&
    integer(value.contractCount, 0, 3000) && Array.isArray(value.underlyings) && value.underlyings.length >= 1 &&
    value.underlyings.length <= 5 && value.underlyings.every(isUnderlying);
}
function isSettings(value: unknown): value is ShortlistSettings {
  return isRecord(value) && integer(value.cycleSeconds, 1) && integer(value.shortlistSize, 1, 100) &&
    integer(value.moveWindowSeconds, 1) && positive(value.fastMovePercent) && positive(value.oiStepPercent) &&
    positive(value.priceMoveStepPercent) && positive(value.maxSpreadBps) && integer(value.freshnessLimitSeconds, 1);
}
function isShortlistItem(value: unknown): value is ShortlistItem {
  return isRecord(value) && integer(value.rank, 1) && typeof value.instrumentId === "string" && /^NFO:[A-Z0-9]+$/.test(value.instrumentId) &&
    text(value.underlying) && date(value.expiry) && positive(value.strike) && isOneOf(value.optionType, ["CE", "PE"]) &&
    positive(value.score) && value.score <= 9 && Array.isArray(value.reasons) && value.reasons.length >= 1 &&
    value.reasons.every((reason) => isRecord(reason) && isOneOf(reason.code, shortlistReasons) && text(reason.text, 300)) &&
    positive(value.lastPrice) && (value.bestBid === null || positive(value.bestBid)) &&
    (value.bestAsk === null || positive(value.bestAsk)) &&
    (value.spreadBps === null || (typeof value.spreadBps === "number" && Number.isFinite(value.spreadBps) && value.spreadBps >= 0)) &&
    (value.volume === null || integer(value.volume, 0)) && (value.oi === null || integer(value.oi, 0)) &&
    (value.oiChangePercent === null || Number.isFinite(value.oiChangePercent)) && nullableTime(value.oiBaseAt) &&
    Number.isFinite(value.changePercent) && Number.isFinite(value.movePercent) && isTimestamp(value.quoteTimestamp) && integer(value.dataAgeMs, 0);
}
function parseShortlist(value: unknown): OwnerScannerShortlist | undefined {
  if (!isAdvisoryRun(value) || !isHandoff(value.handoff) || value.handoff.agent !== "market-scanner" ||
      !isSettings(value.settings) || !isUniverse(value.universe) || !Array.isArray(value.items) ||
      value.items.length > 100 || !value.items.every(isShortlistItem)) return;
  return value as OwnerScannerShortlist;
}

export function getOwnerPipeline(signal?: AbortSignal) {
  return stagingRequest("market/owner/pipeline", parsePipeline, signal);
}
export function getOwnerShortlist(signal?: AbortSignal) {
  return stagingRequest("market/owner/scanner/shortlist", parseShortlist, signal);
}

export type OwnerPipelineSnapshot = { pipeline: OwnerAgentPipeline; shortlist: OwnerScannerShortlist };

export async function refreshOwnerPipeline(_previous: OwnerPipelineSnapshot | undefined, signal: AbortSignal): Promise<OwnerPipelineSnapshot> {
  let [pipeline, shortlist] = await Promise.all([getOwnerPipeline(signal), getOwnerShortlist(signal)]);
  if (pipeline.runId !== shortlist.runId) {
    signal.throwIfAborted();
    [pipeline, shortlist] = await Promise.all([getOwnerPipeline(signal), getOwnerShortlist(signal)]);
    if (pipeline.runId !== shortlist.runId) throw new Error("Scanner restarted while reading its pipeline.");
  }
  return { pipeline, shortlist };
}
