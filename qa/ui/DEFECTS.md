# UI interaction QA: defects and open findings

Found by the UI suite on commit `8691a16` (main) with the harness at this branch. No product code was changed.
Severity is the tester's proposal; the owner confirms. `report.py` counts rows with severity critical/high and status open toward the "no unresolved critical/high defects" gate.

| ID | Severity | Status | Case | Summary |
|---|---|---|---|---|
| D-001 | medium | open | UI-0192 | At 200% text size (root font 200%, 1280 px window) five screens scroll sideways at page level: Markets +12 px, Settings +15 px, Agents +72 px, Strategies +97 px, Backtesting +146 px. Content stays reachable by scrolling, but the layout does not reflow (WCAG 1.4.4/1.4.10). |
| D-002 | medium | open | UI-0280 | The paper Trade log renders a repeated fill id twice. With a response whose `trades` array contains the same fill twice, `Trade log` shows 2 NIFTY 50 rows instead of 1 (no dedupe by id). The server ledger was not changed; only the display (and anything summed from it) is affected. Duplicate fill events are an explicit catalog scenario. |
| D-003 | low | open | UI-0202 | Reverse tab order lands on the Backtesting `holdout` date input with no visible focus indicator (no outline, no box shadow, `:focus-visible` false for the date segment). |

## Failures not yet classified (no product claim made)

These fail, but the cause is not established as product vs test. They stay failed in the report, not passed.

| Case | Observation | Next step |
|---|---|---|
| UI-0160 | After a second finger lands during a chart drag, the next real mouse click on the theme toggle does not register (the click hits the header, page scrolled 21 px). Not reproduced on a blank page. | Device-lab check; compare with a hand-driven touch sequence. |
| UI-0273, UI-0275, UI-0278 | P0 financial race cases time out at 45 s on the staging fixture (cancel/confirm race, kill switch while a start is in flight, response lost after the server accepted a command). The ledger invariants that did run (UI-0268, 0269, 0270, 0272, 0274, 0276, 0283, 0284) show no duplicate order or fill. | Trace review: `test-results/ui-staging/financial-UI-0273*` and siblings. Until classified these block the financial gate. |
| UI-0239, UI-0240 | After rapid "Request a new code" clicks the fixture email code `842615` no longer verifies. May be fixture throttling or a real resend/verify race. | Check the fixture's challenge handling, then the UI. |
| UI-0258, UI-0265 | Preview-mode broker sync spam and invalid backtest date windows: the test's expectation or timing is not yet right. | Fix the test; no product claim. |

## Not exercisable here (recorded, never passed)

* UI-0194 safe-area insets, UI-0216 autofill / password manager: need a physical device or manual check.
* UI-0279 partial fill then exit: the staging fixture ledger cannot produce a partial fill. Needs an owner-approved fixture extension.
* Touch gestures and multi-touch on Firefox and WebKit: Playwright exposes taps only there. Real iPhone Safari is a separate device check.
* No WebSocket or tick stream (UI-0233, 0235, 0236, 0253), no indicator controls (UI-0250), no cancel-run control (UI-0262, 0263), and no manual order quantity or buy/sell ticket (UI-0271): not applicable to this product.
