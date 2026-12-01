"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { refreshOwnerScanner, type OwnerScannerSnapshot } from "@/lib/api/owner-scanner-client";
import { stagingError } from "@/lib/api/staging-client";
import { AuthError } from "@/lib/auth/browser-client";

export type OwnerMarketView<T> =
  | { kind: "loading" | "disabled" | "hidden" }
  | { kind: "ready"; snapshot: T }
  | { kind: "error"; message: string };

export type ScannerView = OwnerMarketView<OwnerScannerSnapshot>;

export function useOwnerMarketRead<T>(
  read: (previous: T | undefined, signal: AbortSignal) => Promise<T>,
  errorMessage: string,
) {
  const router = useRouter();
  const [view, setView] = useState<OwnerMarketView<T>>({ kind: "loading" });

  useEffect(() => {
    let active: AbortController | undefined;
    let timer: number | undefined;
    let terminal = false;
    let snapshot: T | undefined;

    function pause() {
      window.clearTimeout(timer);
      active?.abort();
      active = undefined;
    }

    async function poll() {
      if (active || terminal || document.hidden) return;
      const request = new AbortController();
      active = request;
      try {
        const next = await read(snapshot, request.signal);
        if (request.signal.aborted) return;
        snapshot = next;
        setView({ kind: "ready", snapshot });
      } catch (error) {
        if (request.signal.aborted) return;
        if (error instanceof AuthError) {
          if (error.status === 404) {
            terminal = true;
            setView({ kind: "disabled" });
            return;
          }
          if (error.status === 401 || (error.status === 403 &&
            (error.code === "MARKET_OWNER_FORBIDDEN" || error.code === "TESTER_ACCESS_DENIED"))) {
            terminal = true;
            setView({ kind: "hidden" });
            if (error.status === 401) router.replace("/login");
            return;
          }
        }
        setView({ kind: "error", message: stagingError(error, errorMessage) });
      } finally {
        if (active === request) {
          request.abort();
          active = undefined;
          if (!terminal && !document.hidden) timer = window.setTimeout(() => void poll(), 5000);
        }
      }
    }

    function onVisibilityChange() {
      if (document.hidden) pause();
      else void poll();
    }

    document.addEventListener("visibilitychange", onVisibilityChange);
    void poll();
    return () => {
      terminal = true;
      pause();
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [router, read, errorMessage]);

  return view;
}

export function useOwnerScanner() {
  return useOwnerMarketRead(refreshOwnerScanner, "Could not load the live market scanner.");
}
