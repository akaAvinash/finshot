export const liveOrdersPath = "/api/v1/live";
export const liveInstrumentPattern = /^NSE:[A-Z0-9_.&-]+$/;
export const probeIdPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

export type LiveArming = { armed: false } | {
  armed: true;
  instrumentId: string;
  expiresAt: string;
  ordersRemaining: number;
  armedAt: string;
};

export type LiveKillSwitch = {
  engaged: boolean;
  revision: number;
  updatedAt: string;
  updatedBy: "owner" | "system";
  reason?: string;
};

export const probeStateLabels = {
  buying: "Buying",
  reconciling: "Reconciling",
  holding: "Holding",
  selling: "Selling",
  completed: "Completed",
  not_filled: "Buy did not fill",
  exit_failed: "Exit failed",
  refused: "Refused",
} as const;

export const durationLabels = {
  appUs: "App to buy request",
  reservationUs: "Reservation",
  buyAckUs: "Buy acknowledgement",
  buyOpenUs: "Buy open",
  buyFillUs: "Buy fill",
  buyTotalUs: "Total buy",
  sellAckUs: "Sell acknowledgement",
  sellFillUs: "Sell fill",
  sellTotalUs: "Total sell",
} as const;

export const timestampLabels = {
  kiteBuyOrderTimestamp: "Kite buy order",
  kiteBuyExchangeTimestamp: "Exchange buy",
  kiteSellOrderTimestamp: "Kite sell order",
  kiteSellExchangeTimestamp: "Exchange sell",
} as const;

type ProbeTimings = Partial<
  Record<keyof typeof durationLabels, number> &
  Record<keyof typeof timestampLabels, string> &
  { connectionReused: boolean }
>;

export type LiveProbe = {
  probeId: string;
  state: keyof typeof probeStateLabels;
  instrumentId: string;
  quantity: number;
  holdSeconds: number;
  timings: ProbeTimings;
  failureCode?: string;
  realizedPnlPaise?: number;
};

export function isActiveProbe(probe: LiveProbe) {
  return ["buying", "reconciling", "holding", "selling"].includes(probe.state);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isTimestamp(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

function isWholeAtLeast(value: unknown, minimum: number) {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= minimum;
}

function isInstrumentId(value: unknown) {
  return typeof value === "string" && liveInstrumentPattern.test(value);
}

export function isLiveArming(value: unknown): value is LiveArming {
  if (!isRecord(value)) return false;
  return value.armed === false || (value.armed === true && isInstrumentId(value.instrumentId) &&
    isTimestamp(value.expiresAt) && isTimestamp(value.armedAt) && isWholeAtLeast(value.ordersRemaining, 0));
}

export function isLiveKillSwitch(value: unknown): value is LiveKillSwitch {
  return isRecord(value) && typeof value.engaged === "boolean" && isWholeAtLeast(value.revision, 0) &&
    isTimestamp(value.updatedAt) && (value.updatedBy === "owner" || value.updatedBy === "system") &&
    (value.reason === undefined || typeof value.reason === "string");
}

export function isLiveProbe(value: unknown): value is LiveProbe {
  if (!isRecord(value) || !isRecord(value.timings)) return false;
  const timings = value.timings;
  return typeof value.probeId === "string" && probeIdPattern.test(value.probeId) &&
    typeof value.state === "string" && Object.hasOwn(probeStateLabels, value.state) &&
    isInstrumentId(value.instrumentId) && isWholeAtLeast(value.quantity, 1) && isWholeAtLeast(value.holdSeconds, 0) &&
    (value.failureCode === undefined || typeof value.failureCode === "string") &&
    (value.realizedPnlPaise === undefined || Number.isSafeInteger(value.realizedPnlPaise)) &&
    Object.keys(durationLabels).every((key) => timings[key] === undefined || isWholeAtLeast(timings[key], 0)) &&
    Object.keys(timestampLabels).every((key) => timings[key] === undefined || isTimestamp(timings[key])) &&
    (timings.connectionReused === undefined || typeof timings.connectionReused === "boolean");
}
