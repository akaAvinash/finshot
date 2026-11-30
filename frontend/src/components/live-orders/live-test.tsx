"use client";

import { useEffect, useRef, useState } from "react";
import { OwnerInstrumentSearch } from "@/components/markets/instrument-search";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { AuthError, authRetryMessage, verifyAccountStepUp } from "@/lib/auth/browser-client";
import {
  armLiveInstrument, disarmLiveInstrument, getLiveKillSwitch, getLiveProbe, setLiveKillSwitch, startLiveProbe,
} from "@/lib/api/live-orders-client";
import { isActiveProbe, liveInstrumentPattern, type LiveArming, type LiveKillSwitch, type LiveProbe } from "@/lib/api/live-orders";
import { formatInr } from "@/lib/format";
import { LiveProbeResult } from "./live-probe-result";
import { probeQuoteBlock, quoteAgeMs, readProbeQuote, suggestedBuyPricePaise, useProbeQuote } from "./use-probe-quote";

const probeQuantity = 1;
const maxOrderValuePaise = 50_000;

type Props = {
  initialArming: LiveArming | null;
  initialKillSwitch: LiveKillSwitch;
  initialProbe?: { id: string; pendingStart: boolean };
};

function messageFor(error: unknown, fallback: string) {
  if (!(error instanceof AuthError)) return fallback;
  if (error.code === "STEP_UP_REQUIRED") return "Verify a current authenticator code to continue.";
  if (error.code === "LIVE_LIMIT_EXCEEDED") return error.detail || "The probe exceeds the configured live order limits.";
  if (error.status === 429 && !error.detail) return authRetryMessage(error);
  return error.detail ?? fallback;
}

function showProbeInUrl(probeId?: string, pendingStart = false) {
  const url = new URL(window.location.href);
  if (probeId) url.searchParams.set("probe", probeId);
  else url.searchParams.delete("probe");
  if (pendingStart) url.searchParams.set("pendingStart", "1");
  else url.searchParams.delete("pendingStart");
  if (url.href !== window.location.href) window.history.replaceState(null, "", url);
}

export function LiveTest({ initialArming, initialKillSwitch, initialProbe }: Props) {
  const [arming, setArming] = useState(initialArming);
  const [killSwitch, setKillSwitch] = useState(initialKillSwitch);
  const [trackedProbe, setTrackedProbe] = useState(initialProbe);
  const [probe, setProbe] = useState<LiveProbe>();
  const [switchCheckedForProbe, setSwitchCheckedForProbe] = useState<string>();
  const [pollAttempt, setPollAttempt] = useState(0);
  const [lookupError, setLookupError] = useState<{ message: string; missing: boolean }>();
  const [killError, setKillError] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [killBusy, setKillBusy] = useState(false);
  const [code, setCode] = useState("");
  const [stepUpUntil, setStepUpUntil] = useState<string>();
  const [entriesUnavailable, setEntriesUnavailable] = useState(false);
  const [instrument, setInstrument] = useState(initialArming?.armed ? initialArming.instrumentId : "");
  const [priceOverride, setPriceOverride] = useState<string>();
  const activeBuy = useRef<AbortController | null>(null);
  const { result: quoteResult, now } = useProbeQuote(instrument);
  const probeId = trackedProbe?.id;
  const pendingStart = trackedProbe?.pendingStart === true;

  useEffect(() => () => activeBuy.current?.abort(), []);

  useEffect(() => {
    if (!stepUpUntil) return;
    const timer = window.setTimeout(() => setStepUpUntil(undefined), Math.max(0, Date.parse(stepUpUntil) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [stepUpUntil]);

  useEffect(() => {
    if (!arming?.armed) return;
    const timer = window.setTimeout(() => setArming({ armed: false }), Math.max(0, Date.parse(arming.expiresAt) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [arming]);

  useEffect(() => {
    if (!probeId) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let confirmingStart = pendingStart;

    async function poll(id: string) {
      let checkingKillSwitch = false;
      try {
        const result = await getLiveProbe(id, controller.signal);
        if (result.probeId !== id.toLowerCase()) throw new AuthError(502);
        if (controller.signal.aborted) return;
        if (confirmingStart) {
          showProbeInUrl(id);
          confirmingStart = false;
        }
        setProbe(result);
        setLookupError(undefined);
        if (!isActiveProbe(result)) {
          checkingKillSwitch = true;
          const latestKill = await getLiveKillSwitch(controller.signal);
          if (!controller.signal.aborted) {
            setKillSwitch((current) => current.revision > latestKill.revision ? current : latestKill);
            setSwitchCheckedForProbe(result.probeId);
          }
          return;
        }
      } catch (cause) {
        if (controller.signal.aborted) return;
        const missing = !checkingKillSwitch && cause instanceof AuthError && cause.status === 404 && cause.code === "NOT_FOUND";
        let message = messageFor(cause, "Could not refresh live status. Checking again shortly.");
        if (checkingKillSwitch) message = "Could not refresh the kill switch after the probe ended.";
        if (missing) {
          message = confirmingStart
            ? "The probe start is unconfirmed. Refresh the lookup to check again."
            : "No probe was found for this ID.";
        }
        setLookupError({ message, missing });
        if (cause instanceof AuthError && [401, 403, 404].includes(cause.status)) return;
      }
      timer = window.setTimeout(() => void poll(id), 2000);
    }

    void poll(probeId);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [probeId, pendingStart, pollAttempt]);

  async function run(action: () => Promise<void>, fallback: string) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (cause) {
      if (cause instanceof AuthError) {
        if (cause.code === "STEP_UP_REQUIRED") setStepUpUntil(undefined);
        if (cause.code === "LIVE_ORDERS_UNAVAILABLE") {
          setEntriesUnavailable(true);
          return;
        }
      }
      setError(messageFor(cause, fallback));
    } finally {
      setBusy(false);
    }
  }

  async function updateKillSwitch(engaged: boolean) {
    setKillBusy(true);
    setKillError("");
    try {
      const current = engaged && killSwitch.engaged ? await getLiveKillSwitch() : killSwitch;
      let result = current;
      try {
        if (!engaged || !current.engaged) result = await setLiveKillSwitch(engaged, current.revision);
      } catch (cause) {
        if (!(cause instanceof AuthError) || cause.code !== "REVISION_CONFLICT") throw cause;
        const latest = await getLiveKillSwitch();
        setKillSwitch(latest);
        if (!engaged) throw cause;
        result = latest.engaged ? latest : await setLiveKillSwitch(true, latest.revision);
      }
      setKillSwitch((current) => current.revision > result.revision ? current : result);
      setArming({ armed: false });
    } catch (cause) {
      if (cause instanceof AuthError && cause.code === "STEP_UP_REQUIRED") setStepUpUntil(undefined);
      setKillError(messageFor(cause, "Could not confirm the kill switch. Check its state and try again."));
    } finally {
      setKillBusy(false);
    }
  }

  const armed = arming?.armed && !killSwitch.engaged ? arming : undefined;
  const canDismissMissingProbe = lookupError?.missing && !pendingStart && !probe;
  const probePending = !!probeId && (probe?.probeId !== probeId.toLowerCase() ||
    isActiveProbe(probe) || switchCheckedForProbe !== probe.probeId);
  const quote = quoteResult.status === "ready" ? quoteResult.quote : undefined;
  const quoteBlock = probeQuoteBlock(quoteResult, now);
  const suggestedPrice = quote && !quoteBlock ? suggestedBuyPricePaise(quote.price) : undefined;
  const maxPrice = priceOverride ?? (suggestedPrice === undefined ? "" : String(suggestedPrice));
  const maxBuyPricePaise = /^[0-9]+$/.test(maxPrice) ? Number(maxPrice) : 0;
  const validPrice = Number.isSafeInteger(maxBuyPricePaise) && maxBuyPricePaise > 0;
  const exceedsCap = validPrice && maxBuyPricePaise * probeQuantity > maxOrderValuePaise;
  const canStart = !!stepUpUntil && !killSwitch.engaged && !entriesUnavailable && !probePending && !busy && !killBusy &&
    liveInstrumentPattern.test(instrument) && validPrice && !exceedsCap && !quoteBlock;

  function selectInstrument(id: string) {
    if (id === instrument) return;
    setInstrument(id);
    setPriceOverride(undefined);
    setError("");
  }

  async function start() {
    const initialBlock = probeQuoteBlock(quoteResult, Date.now());
    if (initialBlock) {
      setError(initialBlock);
      return;
    }
    const controller = new AbortController();
    activeBuy.current = controller;
    try {
      const confirmed = armed?.instrumentId === instrument && armed.ordersRemaining >= 2 && Date.parse(armed.expiresAt) > Date.now()
        ? armed : await armLiveInstrument(instrument, controller.signal);
      if (controller.signal.aborted) return;
      setArming(confirmed);
      if (!confirmed.armed || confirmed.instrumentId !== instrument || confirmed.ordersRemaining < 2 || Date.parse(confirmed.expiresAt) <= Date.now()) {
        setError("The probe needs two available live orders for the buy and exit.");
        return;
      }
      if (probeQuoteBlock(quoteResult, Date.now())) {
        const updated = await readProbeQuote(instrument, AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]));
        if (controller.signal.aborted) return;
        const block = probeQuoteBlock({ status: "ready", ...updated }, Date.now());
        if (block) {
          setError(block);
          return;
        }
      }
      if (!stepUpUntil || Date.parse(stepUpUntil) <= Date.now()) {
        setError("Verify a current authenticator code to continue.");
        return;
      }
      await submitProbe(instrument);
    } finally {
      activeBuy.current = null;
    }
  }

  async function submitProbe(instrumentId: string) {
    const id = crypto.randomUUID();
    const previousId = probeId;
    showProbeInUrl(id, true);
    try {
      const result = await startLiveProbe({ instrumentId, maxBuyPricePaise, quantity: probeQuantity }, id);
      if (result.probeId !== id) throw new AuthError(502);
      showProbeInUrl(id);
      setProbe(result);
      setTrackedProbe({ id, pendingStart: false });
      setArming({ armed: false });
    } catch (cause) {
      if (!(cause instanceof AuthError) ||
          (cause.status >= 500 && cause.code !== "LIVE_ORDERS_UNAVAILABLE") || cause.code === "IDEMPOTENCY_CONFLICT") {
        setProbe(undefined);
        setLookupError(undefined);
        setTrackedProbe({ id, pendingStart: true });
        setArming({ armed: false });
        return;
      }
      showProbeInUrl(previousId);
      throw cause;
    }
  }

  return (
    <div className="space-y-4">
      <Card aria-labelledby="live-kill-title" className="space-y-3 border-negative p-4">
        <h2 id="live-kill-title" className="font-semibold">Live kill switch</h2>
        <p role="status" className="text-sm">
          {killSwitch.engaged ? `Engaged by ${killSwitch.updatedBy}` : "Released"}
          {killSwitch.reason && ` · ${killSwitch.reason}`}
        </p>
        <p className="text-sm text-muted-foreground">Engaging disarms live orders. The server can still send a pending probe exit.</p>
        <Button className="bg-negative text-white hover:bg-negative/85" disabled={killBusy}
          onClick={() => void updateKillSwitch(true)}>Engage kill switch</Button>
        {killSwitch.engaged && (
          <Button variant="outline" className="ml-2" disabled={!stepUpUntil || killBusy}
            onClick={() => void updateKillSwitch(false)}>Release kill switch</Button>
        )}
        {killError && <p role="alert" className="text-sm text-negative">{killError}</p>}
      </Card>

      <Card aria-labelledby="live-step-up-title" className="space-y-3 p-4">
        <h2 id="live-step-up-title" className="font-semibold">Authenticator verification</h2>
        <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
          event.preventDefault();
          void run(async () => {
            const proof = code;
            setCode("");
            setStepUpUntil(await verifyAccountStepUp(proof));
          }, "Could not verify the authenticator code.");
        }}>
          <div className="space-y-1">
            <Label htmlFor="live-authenticator">Authenticator code</Label>
            <Input id="live-authenticator" value={code} onChange={(event) => setCode(event.target.value)}
              inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" required maxLength={6} />
          </div>
          <Button type="submit" variant="outline" disabled={busy || !/^[0-9]{6}$/.test(code)}>Verify code</Button>
        </form>
        <p role="status" className="text-sm text-muted-foreground">
          {stepUpUntil ? "Authenticator verified." : "Verification is required to arm, start a probe or release the kill switch."}
        </p>
      </Card>

      <Card aria-labelledby="live-arming-title" className="space-y-3 p-4">
        <h2 id="live-arming-title" className="font-semibold">Arming</h2>
        {entriesUnavailable && <p role="alert" className="text-sm text-negative">Live orders are unavailable.</p>}
        <p role="status" className="text-sm">
          {armed ? `${armed.instrumentId} · ${armed.ordersRemaining} orders remaining · expires ${new Date(armed.expiresAt).toLocaleTimeString()}`
            : arming === null ? "Arming status unavailable." : "Disarmed"}
        </p>
        <OwnerInstrumentSearch onSelect={selectInstrument} disabled={busy || probePending} />
        <div className="flex flex-wrap items-end gap-2">
          <div className="grid gap-1">
            <Label htmlFor="live-instrument">NSE instrument ID</Label>
            <Input id="live-instrument" value={instrument} placeholder="Select an instrument" readOnly />
          </div>
          <Button variant="ghost" disabled={busy || !armed} onClick={() => {
            void run(async () => setArming(await disarmLiveInstrument()), "Could not confirm disarming.");
          }}>Disarm</Button>
        </div>
      </Card>

      <Card aria-labelledby="live-probe-title" className="space-y-3 p-4">
        <h2 id="live-probe-title" className="font-semibold">Latency probe</h2>
        <p className="text-sm text-muted-foreground">1 share · MIS · ₹500 maximum order value</p>
        {instrument && <section aria-label="Selected instrument quote" className="space-y-2">
          <dl className="grid max-w-sm grid-cols-3 gap-3 text-sm tabular-nums">
            <div><dt className="text-muted-foreground">Last price</dt><dd>{quote ? formatInr(quote.price) : "Unavailable"}</dd></div>
            <div><dt className="text-muted-foreground">Bid</dt><dd>Unavailable</dd></div>
            <div><dt className="text-muted-foreground">Ask</dt><dd>Unavailable</dd></div>
          </dl>
          {quote && <p className="text-xs text-muted-foreground">Quote age <time dateTime={quote.asOf}>
            {Math.max(0, quoteAgeMs(quote, now) / 1000).toFixed(1)} s
          </time></p>}
          {quoteBlock && <p className="text-sm text-muted-foreground">{quoteBlock}</p>}
        </section>}
        <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
          event.preventDefault();
          if (!canStart || activeBuy.current) return;
          void run(start, "Could not start the probe.");
        }}>
          <div className="grid gap-1">
            <Label htmlFor="live-max-price">Maximum buy price (paise)</Label>
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <Input id="live-max-price" value={maxPrice} disabled={busy || probePending} onChange={(event) => setPriceOverride(event.target.value)}
                inputMode="numeric" pattern="[0-9]+" aria-describedby={validPrice ? "live-max-price-rupees" : undefined}
                required className="w-36" />
              {validPrice && <span id="live-max-price-rupees" className="text-sm font-medium tabular-nums">
                = {formatInr(maxBuyPricePaise / 100)} per share
              </span>}
            </div>
          </div>
          <Button type="submit" disabled={!canStart}>Buy</Button>
        </form>
        {exceedsCap && <p className="text-sm text-negative" role="alert">Maximum buy price exceeds the ₹500 order limit.</p>}
        {probeId && (
          <div className="space-y-2 border-t border-border pt-3">
            <p className="break-all text-sm text-muted-foreground">Probe {probeId}</p>
            {probe && <LiveProbeResult probe={probe} />}
            {!probe && !lookupError && <p role="status" className="text-sm">Checking probe status…</p>}
            {lookupError && (
              <>
                <p role="alert" className="text-sm text-negative">{lookupError.message}</p>
                <div className="flex flex-wrap gap-2">
                  <Button variant="outline" size="sm" onClick={() => {
                    setLookupError(undefined);
                    setPollAttempt((attempt) => attempt + 1);
                  }}>Refresh probe</Button>
                  {canDismissMissingProbe && (
                    <Button variant="ghost" size="sm" onClick={() => {
                      showProbeInUrl();
                      setTrackedProbe(undefined);
                      setLookupError(undefined);
                    }}>Dismiss missing probe</Button>
                  )}
                </div>
              </>
            )}
          </div>
        )}
      </Card>
      {error && <p role="alert" className="text-sm text-negative">{error}</p>}
    </div>
  );
}
