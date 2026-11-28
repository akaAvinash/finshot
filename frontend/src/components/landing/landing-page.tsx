import Link from "next/link";
import { CandlestickChart, FlaskConical, ShieldCheck } from "lucide-react";
import { ThemeToggle } from "@/components/theme-toggle";
import { Button } from "@/components/ui/button";
import { Wordmark } from "@/components/wordmark";
import { GoldBraid } from "./gold-braid";
import styles from "./landing.module.css";

export const landingDescription = "Explore Indian markets, test trading ideas, and build your routine automation trade setups";

const workflow = [
  {
    icon: CandlestickChart,
    title: "Read the market",
    description: "Follow Indian indices and equities, compare timeframes, and build a watchlist.",
  },
  {
    icon: FlaskConical,
    title: "Test a strategy",
    description: "Run a backtest and review the results before deciding what to try next.",
  },
  {
    icon: ShieldCheck,
    title: "Set your trade controls",
    description: "Configure trade setups and risk limits, then review your activity in Reports.",
  },
];

export function LandingPage() {
  return (
    <div className={`${styles.landing} min-h-dvh bg-background`}>
      <header>
        <div className={`${styles.shell} flex h-18 items-center justify-between gap-3 sm:grid sm:grid-cols-[1fr_auto_1fr]`}>
          <Link href="/" aria-label="FinShot home" className="rounded-md sm:justify-self-start">
            <Wordmark />
          </Link>
          <nav aria-label="Main" className="hidden items-center gap-8 text-sm font-medium text-muted-foreground sm:flex">
            <a className="rounded hover:text-foreground" href="#workflow">How it works</a>
          </nav>
          <div className="flex items-center gap-1 sm:justify-self-end sm:gap-3">
            <ThemeToggle />
            <Button asChild variant="outline" className={styles.signIn}><Link href="/login" prefetch={false}>Sign in</Link></Button>
          </div>
        </div>
      </header>

      <main>
        <section className={styles.hero} aria-labelledby="landing-title">
          <GoldBraid />
          <div className={`${styles.shell} ${styles.heroContent}`}>
            <h1 id="landing-title" className={styles.title}>
              Read the market.<br />{" "}
              <span>Rehearse the trade.</span>
            </h1>
            <p className={styles.description}>{landingDescription}</p>
            <Button asChild className={`${styles.workspace} mt-8 min-h-12 px-6 text-base font-semibold sm:mt-10 sm:min-h-14 sm:px-8 sm:text-lg`}>
              <Link href="/login" prefetch={false}>Open workspace</Link>
            </Button>
          </div>
        </section>

        <section id="workflow" aria-labelledby="workflow-title" className={`${styles.shell} scroll-mt-6 pb-14 sm:pb-18`}>
          <div className="border-t border-border pt-9 sm:pt-12">
            <h2 id="workflow-title" className="text-2xl font-semibold tracking-[-0.045em] sm:text-3xl">How FinShot works</h2>
            <div className="mt-6 grid gap-3 sm:grid-cols-3">
              {workflow.map(({ icon: Icon, title, description }) => (
                <article key={title} className="rounded-2xl border border-border bg-card p-5 sm:p-6">
                  <div className="mb-4 flex size-10 items-center justify-center rounded-lg bg-primary/10 text-accent-foreground">
                    <Icon aria-hidden className="size-5" />
                  </div>
                  <h3 className="font-semibold tracking-tight">{title}</h3>
                  <p className="mt-1.5 max-w-xs text-sm leading-relaxed text-muted-foreground">{description}</p>
                </article>
              ))}
            </div>
          </div>
        </section>
      </main>
    </div>
  );
}
