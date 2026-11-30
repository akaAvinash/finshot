import { demoInstruments } from "@/lib/api/market-fixture";
import type { Instrument } from "@/lib/api/market-types";

export const ownerMarketIndexIds = ["NSE:NIFTY50", "NSE:BANKNIFTY", "NSE:FINNIFTY"] as const;

const knownInstruments = new Map(demoInstruments.map((instrument) => [instrument.id, instrument]));

export function ownerInstrument(id: string): Instrument {
  const symbol = id.slice("NSE:".length);
  return knownInstruments.get(id) ??
    { id, symbol, name: symbol, exchange: "NSE", currency: "INR", kind: "equity", aliases: [] };
}
