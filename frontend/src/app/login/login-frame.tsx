import type { ReactNode } from "react";
import { ShieldCheck } from "lucide-react";
import { Wordmark } from "@/components/wordmark";
import { ThemeToggle } from "@/components/theme-toggle";
import styles from "./login-frame.module.css";

const equityLine = "M0 420 C120 420 170 398 249 398 S350 355 415 365 C452 371 475 377 499 355 L532 322 Q546 308 555 325 L583 371 Q590 383 596 364 L640 220 Q648 202 656 222 L696 320 Q704 338 714 323 L750 277 Q760 264 772 277 C819 324 872 272 936 243 S1069 192 1132 177 S1220 126 1280 106";

export function LoginFrame({ preview = false, title, children }: { preview?: boolean; title: string; children: ReactNode }) {
  return (
    <main className="relative isolate flex min-h-dvh flex-col overflow-hidden bg-background">
      <div aria-hidden className="pointer-events-none absolute inset-0 -z-10 bg-[radial-gradient(ellipse_at_70%_40%,var(--chart-fill),transparent_55%)]" />
      <div aria-hidden className="pointer-events-none absolute inset-0 -z-10 bg-[linear-gradient(var(--border)_1px,transparent_1px),linear-gradient(90deg,var(--border)_1px,transparent_1px)] bg-[size:64px_64px] opacity-40 [mask-image:linear-gradient(180deg,transparent,#000_40%,transparent)]" />
      <svg aria-hidden viewBox="0 0 1280 520" preserveAspectRatio="none" className="pointer-events-none absolute inset-x-0 bottom-0 -z-10 h-[56vh] w-full opacity-80">
        <defs>
          <linearGradient id="login-equity" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0" style={{ stopColor: "var(--chart-line)", stopOpacity: 0 }} />
            <stop offset="0.35" style={{ stopColor: "var(--chart-line)", stopOpacity: 0.9 }} />
            <stop offset="1" style={{ stopColor: "var(--chart-line)", stopOpacity: 0.7 }} />
          </linearGradient>
          <linearGradient id="login-equity-fill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" style={{ stopColor: "var(--chart-line)", stopOpacity: 0.15 }} />
            <stop offset="1" style={{ stopColor: "var(--chart-line)", stopOpacity: 0 }} />
          </linearGradient>
        </defs>
        <path d={`${equityLine} L1280 520 L0 520 Z`} fill="url(#login-equity-fill)" />
        <path d={equityLine} fill="none" stroke="url(#login-equity)" strokeWidth="2.5" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
        <path
          data-testid="login-heartbeat"
          d={equityLine}
          pathLength={100}
          fill="none"
          stroke="var(--gold-highlight)"
          strokeWidth="2.75"
          strokeLinejoin="round"
          strokeLinecap="round"
          vectorEffect="non-scaling-stroke"
          className={styles.heartbeat}
        />
      </svg>

      <header className="flex items-center justify-between gap-4 px-6 py-6 sm:px-10 lg:px-16 lg:py-10">
        <Wordmark />
        <div className="flex items-center gap-3">
          <span className="hidden items-center gap-2 rounded-full border border-border bg-card/60 px-3 py-1.5 font-mono text-xs text-muted-foreground sm:inline-flex">
            <span aria-hidden className="size-1.5 rounded-full bg-primary" />
            {preview ? "Frontend preview" : "Paper mode · no real money"}
          </span>
          <ThemeToggle />
        </div>
      </header>

      <div className="flex flex-1 flex-col justify-end gap-10 px-6 pb-12 sm:px-10 lg:flex-row lg:items-end lg:justify-between lg:gap-16 lg:px-16 lg:pb-16">
        <div className="max-w-2xl pb-2">
          <p className="text-[clamp(2.6rem,6.4vw,5.25rem)] font-semibold leading-[0.98] tracking-[-0.06em] text-foreground">
            Rehearse every trade before it is{" "}
            <span className="text-accent-foreground">real.</span>
          </p>
          <p className="mt-6 max-w-md text-base leading-relaxed text-muted-foreground sm:text-lg">
            Strategies, backtests and a live paper engine for the Indian market. Invite only.
          </p>
        </div>

        <section aria-labelledby="login-heading" className="w-full max-w-md rounded-2xl border border-border bg-card/80 p-6 shadow-2xl backdrop-blur-xl sm:p-8 lg:shrink-0">
          <div className="mb-5 inline-flex size-11 items-center justify-center rounded-xl border border-primary/25 bg-primary/10 text-accent-foreground">
            <ShieldCheck aria-hidden className="size-5" />
          </div>
          <h1 id="login-heading" className="text-3xl font-semibold tracking-[-0.055em]">{title}</h1>
          {children}
        </section>
      </div>
    </main>
  );
}
