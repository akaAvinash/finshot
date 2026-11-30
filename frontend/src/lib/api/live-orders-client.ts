import { AuthError, requestAccount, writeAccount } from "@/lib/auth/browser-client";
import { isLiveArming, isLiveKillSwitch, isLiveProbe, liveOrdersPath } from "./live-orders";

const armingPath = `${liveOrdersPath}/arming`;
const killSwitchPath = `${liveOrdersPath}/kill-switch`;
const probesPath = `${liveOrdersPath}/latency-probes`;

async function read<T>(response: Response, isExpected: (value: unknown) => value is T): Promise<T> {
  const payload: unknown = await response.json().catch(() => undefined);
  if (!isExpected(payload)) throw new AuthError(502);
  return payload;
}

export async function armLiveInstrument(instrumentId: string, signal?: AbortSignal) {
  return read(await writeAccount(armingPath, "PUT", { instrumentId, durationSeconds: 600, maxOrders: 2 }, signal), isLiveArming);
}

export async function disarmLiveInstrument() {
  return read(await writeAccount(armingPath, "DELETE"), isLiveArming);
}

export async function getLiveKillSwitch(signal?: AbortSignal) {
  return read(await requestAccount(killSwitchPath, { signal }), isLiveKillSwitch);
}

export async function setLiveKillSwitch(engaged: boolean, revision: number) {
  return read(await writeAccount(killSwitchPath, "PUT", { engaged, revision }), isLiveKillSwitch);
}

export async function startLiveProbe({ instrumentId, maxBuyPricePaise, quantity }: {
  instrumentId: string;
  maxBuyPricePaise: number;
  quantity: number;
}, idempotencyKey: string) {
  const body = { instrumentId, maxBuyPricePaise, quantity, product: "MIS", holdSeconds: 300 };
  return read(await writeAccount(probesPath, "POST", body, undefined, idempotencyKey), isLiveProbe);
}

export async function getLiveProbe(id: string, signal: AbortSignal) {
  return read(await requestAccount(`${probesPath}/${encodeURIComponent(id)}`, { signal }), isLiveProbe);
}
