# FinShot UI interaction QA

Catalog: [`TEST_CASE_CATALOG.csv`](TEST_CASE_CATALOG.csv) (297 planned cases, source: Finshot_UI_Interaction_QA package) and
[`IMPLEMENTATION_SPEC.md`](IMPLEMENTATION_SPEC.md). This extends the existing independent QA framework instead of adding a new one:
the runner is the repo's own Playwright (`frontend/`), the CI hook is `.github/workflows/qa-ui.yml`, the verdict is joined to the
catalog by `qa/ui/report.py`, and `qa/ui/DEFECTS.md` records product defects with reproducible evidence.

## Safety

Two targets only, both local and synthetic:

| Config | Target | Data |
|---|---|---|
| `frontend/playwright.ui.config.ts` | Next.js in **preview mode** on `127.0.0.1:3110` | sample data, no backend, no network mutation |
| `frontend/playwright.ui-staging.config.ts` | Next.js in staging mode + the repo's **local fixture upstream** (`tests/staging/auth-fixture.mjs`, ports 3101-3103) | synthetic accounts, fake broker/market/paper ledger |

No production or home-server staging URL is configured. A case that needs a real market feed, WebSocket or partial fills is recorded as
`blocked` / `na` with the reason, never as passed. Tests never change product behaviour; failures are product defects or test bugs and are triaged in `DEFECTS.md`.

## Run

```bash
cd frontend && npm ci && npm run build && npx playwright install chromium firefox webkit
UI_PROFILES=chromium-desktop,chromium-mobile,firefox-desktop,webkit-desktop npx playwright test -c playwright.ui.config.ts
UI_PROFILES=chromium-desktop npx playwright test -c playwright.ui-staging.config.ts
UI_SOAK_FULL=1 npx playwright test -c playwright.ui.config.ts soak     # full 5/15/30 min and 2 h cases
python qa/ui/report.py --json frontend/test-results/ui-results.json frontend/test-results/ui-staging-results.json --defects qa/ui/DEFECTS.md --out reports/ui
```

Every test title starts with its catalog id (`UI-0268 P0 ...`), which is how `report.py` maps results back.

## Layout

| Path | What |
|---|---|
| `frontend/tests/ui/helpers/` | catalog loader, gesture harness (mouse + Chromium CDP touch, pinch, cancel), burst/sequence dispatch with measured gaps, invariants, guard (page errors, console errors, failed requests, 5xx), seeded PRNG |
| `frontend/tests/ui/preview/` | gestures (UI-0001..0096), rapid (0097..0156), multi-touch (0157..0166), navigation, layout, input/focus, market/broker/strategy/report features, soak and fuzz |
| `frontend/tests/ui/staging/` | paper-engine financial safety (0268..0284), async and fault injection (0219..0238), authentication (0239..0245), offline/online soak (0296) |
| `qa/ui/report.py` | planned vs executed counts, gate evaluation, `traceability.csv`, Markdown summary |

## Reading a result

* `passed` counts only cases that ran to completion at full scope on every profile that executed them.
* `passed-reduced`: the case ran at reduced duration/cycles (set `UI_SOAK_FULL=1` for the catalog amount). Not a pass of the full case.
* `blocked`: the browser or environment cannot exercise it (for example touch gestures on Firefox/WebKit, OS keyboard, autofill, safe-area insets). Needs a physical device or an owner-approved fixture change.
* `not-applicable`: the product has no such surface (no WebSocket, no indicators, no cancel-run control, no manual buy/sell).
* Retries are off; a flaky case is reported as flaky, never hidden.

## Coverage notes

* "All applicable screens" cases are sampled pairwise: each case visits a deterministic subset of the 10 workspace screens (screens that lack the control type are skipped, and a case with no applicable screen is `na`).
* The product has no manual buy/sell ticket. The order-creating action is `Start paper engine`; the exits are `Pause paper engine` and the typed-STOP halt. Financial cases are mapped to those and verified against the server ledger, not only the UI.
* Browser zoom, text scaling and virtual-keyboard cases are emulations (viewport width, root font size, viewport height) and say so in their annotations. Real iPhone Safari needs a device lab.
