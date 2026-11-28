import type { ReactNode } from "react";
import { ShieldCheck } from "lucide-react";
import { Wordmark } from "@/components/wordmark";
import { ThemeToggle } from "@/components/theme-toggle";

const equityLine = "M0 420 L120 400 L200 410 L300 350 L380 372 L470 300 L560 320 L650 250 L740 270 L830 190 L920 210 L1010 130 L1100 150 L1190 80 L1280 60";

export function LoginFrame({ preview = false, title, children }: { preview?: boolean; title: string; children: ReactNode }) {
  return (
    <main className="relative isolate flex min-h-dvh flex-col overflow-hidden bg-background">
      <div aria-hidden className="pointer-events-none absolute inset-0 -z-10 bg-[radial-gradient(ellipse_at_70%_40%,var(--chart-fill),transparent_55%),radial-gradient(ellipse_at_10%_100%,color-mix(in_srgb,var(--positive)_14%,transparent),transparent_50%)]" />
      <div aria-hidden className="pointer-events-none absolute inset-0 -z-10 bg-[linear-gradient(var(--border)_1px,transparent_1px),linear-gradient(90deg,var(--border)_1px,transparent_1px)] bg-[size:64px_64px] opacity-40 [mask-image:linear-gradient(180deg,transparent,#000_40%,transparent)]" />
      <svg aria-hidden viewBox="0 0 1280 520" preserveAspectRatio="none" className="pointer-events-none absolute inset-x-0 bottom-0 -z-10 h-[56vh] w-full opacity-80">
        <defs>
          <linearGradient id="login-equity" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0" style={{ stopColor: "var(--primary)", stopOpacity: 0 }} />
            <stop offset="0.35" style={{ stopColor: "var(--primary)", stopOpacity: 0.9 }} />
            <stop offset="1" style={{ stopColor: "var(--positive)" }} />
          </linearGradient>
          <linearGradient id="login-equity-fill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" style={{ stopColor: "var(--primary)", stopOpacity: 0.16 }} />
            <stop offset="1" style={{ stopColor: "var(--primary)", stopOpacity: 0 }} />
          </linearGradient>
        </defs>
        <path d={`${equityLine} L1280 520 L0 520 Z`} fill="url(#login-equity-fill)" />
        <path d={equityLine} fill="none" stroke="url(#login-equity)" strokeWidth="2.5" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
      </svg>

      <header className="flex items-center justify-between gap-4 px-6 py-6 sm:px-10 lg:px-16 lg:py-10">
        <Wordmark />
        <div className="flex items-center gap-3">
          <span className="hidden items-center gap-2 rounded-full border border-border bg-card/60 px-3 py-1.5 font-mono text-xs text-muted-foreground sm:inline-flex">
            <span aria-hidden className="size-1.5 rounded-full bg-positive" />
            {preview ? "Frontend preview" : "Paper mode · no real money"}
          </span>
          <ThemeToggle />
        </div>
      </header>

      <div className="flex flex-1 flex-col justify-end gap-10 px-6 pb-12 sm:px-10 lg:flex-row lg:items-end lg:justify-between lg:gap-16 lg:px-16 lg:pb-16">
        <div className="max-w-2xl pb-2">
          <p className="text-[clamp(2.6rem,6.4vw,5.25rem)] font-semibold leading-[0.98] tracking-[-0.06em] text-foreground">
            Rehearse every trade before it is{" "}
            <span className="bg-[linear-gradient(90deg,var(--primary),var(--positive))] bg-clip-text text-transparent">real.</span>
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
