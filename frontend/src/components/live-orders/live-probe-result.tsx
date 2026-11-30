import { durationLabels, probeStateLabels, timestampLabels, type LiveProbe } from "@/lib/api/live-orders";

export function LiveProbeResult({ probe }: { probe: LiveProbe }) {
  const times = { ...durationLabels, ...timestampLabels };
  const timings = Object.entries(times).flatMap(([key, label]) => {
    const value = probe.timings[key as keyof typeof times];
    if (value === undefined) return [];
    return [{ label, value: typeof value === "number" ? `${value.toLocaleString("en-IN")} µs` : value }];
  });
  const reused = probe.timings.connectionReused;

  return (
    <>
      <p role="status" className="font-medium">{probeStateLabels[probe.state]} · {probe.instrumentId}</p>
      {probe.failureCode && <p className="text-sm" role="alert">{probe.failureCode}
        {probe.state === "exit_failed" && " · Check the position in Kite."}
      </p>}
      {probe.realizedPnlPaise !== undefined && (
        <p className="text-sm">Realized P&L before charges ₹{(probe.realizedPnlPaise / 100).toFixed(2)}</p>
      )}
      {timings.length === 0 && reused === undefined ? (
        <p className="text-sm text-muted-foreground">Waiting for server timings.</p>
      ) : (
        <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[minmax(0,1fr)_auto]">
          {timings.map(({ label, value }) => (
            <div className="contents" key={label}>
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="break-all tabular-nums">{value}</dd>
            </div>
          ))}
          {reused !== undefined && (
            <div className="contents">
              <dt className="text-muted-foreground">Kite connection reused</dt>
              <dd>{reused ? "Yes" : "No"}</dd>
            </div>
          )}
        </dl>
      )}
    </>
  );
}
