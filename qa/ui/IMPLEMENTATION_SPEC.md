# Implementation specification

## Coverage and interaction model
Inventory every route, modal, menu, chart, table, form, toggle, navigation item and order control. Record supported gestures and intentional scroll axes. Expand catalog across applicable surfaces; avoid blind Cartesian duplication. Use pairwise combinations for viewport, network, gesture and state; exhaust critical financial transitions.

## Safety state machines
Read approved contracts. For paper orders, verify intent -> pending -> acknowledged/rejected/unknown -> partial/filled/cancelled as applicable. Duplicate clicks must not create duplicate intents. Distinct deliberate orders must remain possible. Unknown outcomes must reconcile before retry. Kill switch must block new risk according to contract; do not assume it cancels existing orders. Assert paper/live isolation and visible mode. No real order endpoint may be reachable.

## Gesture harness
Parameterize direction, start position, distance, duration, pointer count and repetitions. Use viewport-relative coordinates clamped inside device bounds; record actual delivered events and measured timing. Test edges at 1–5 px from viewport and component bounds; distinguish browser/OS navigation from app behavior. For rapid actions use controlled dispatch and record actual timestamps; avoid serial awaits that unintentionally slow the burst. Check scroll positions, chart range, focus, overlays and pointer capture after release/cancel.

## Performance
Collect interaction-to-next-paint where supported, long tasks, frame intervals, request counts, JS heap where available and DOM/listener growth proxies. Initial proposed targets: p95 ordinary interaction feedback <=200 ms on defined reference hardware; no persistent freeze >1 s during normal interaction; no sustained heap growth across repeated equivalent cycles after warmup. These are provisional engineering budgets, not measured Finshot performance. Separate network wait from UI response; loading indicators should appear promptly. Establish baselines before enforcing memory thresholds.

## Suggested repository layout
qa/ui/fixtures, qa/ui/pages, qa/ui/tests/gestures, rapid, navigation, responsive, async, financial, accessibility, soak; qa/ui/helpers/gesture, network, invariants, seeded_random; docs/qa/ui/traceability.csv; reports/ui/ (ignored raw artifacts). Adapt to existing structure.

## Reporting
Produce JUnit, HTML and concise Markdown summary with commit SHA, environment, browser/device, test IDs, pass/fail/blocked/skipped/flaky counts, reproducible steps, seed, expected/actual, screenshots/traces, severity, and remaining gaps. Include exact commands and CI run links when available. Retries diagnose flakiness, not erase initial failures.

## Delivery sequence
1. Audit and map catalog, establish safe fixtures and baseline.
2. Implement gesture and rapid interaction harness plus critical paper trading/auth tests.
3. Expand chart, navigation, async, responsive and accessibility coverage.
4. Add deterministic fuzz, soak, browser matrix and CI artifacts.
5. Run suite, file defects, rerun after approved fixes and report remaining gaps.
