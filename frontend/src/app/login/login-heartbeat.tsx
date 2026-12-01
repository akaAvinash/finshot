"use client";

import { useEffect, useState } from "react";
import styles from "./login-frame.module.css";

export function LoginHeartbeat({ path }: { path: string }) {
  const [run, setRun] = useState(0);

  useEffect(() => {
    const restart = () => {
      if (document.visibilityState === "visible") {
        setRun((current) => current + 1);
      }
    };
    const restore = (event: PageTransitionEvent) => {
      if (event.persisted) restart();
    };

    document.addEventListener("visibilitychange", restart);
    window.addEventListener("pageshow", restore);
    return () => {
      document.removeEventListener("visibilitychange", restart);
      window.removeEventListener("pageshow", restore);
    };
  }, []);

  return (
    <path
      key={run}
      data-testid="login-heartbeat"
      d={path}
      pathLength={100}
      fill="none"
      stroke="var(--gold-highlight)"
      strokeWidth="2.75"
      strokeLinejoin="round"
      strokeLinecap="round"
      vectorEffect="non-scaling-stroke"
      className={styles.heartbeat}
    />
  );
}
