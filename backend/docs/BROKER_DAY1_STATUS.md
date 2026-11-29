# Backend broker work, day 1 status (2026-11-30 plan start)

Read-only. No order placement, no real trades, no credentials in this file.
Staging checks were made on 2026-11-29 against `homelab.tail14603a.ts.net:8446`
(deployed API revision `c4bc9e3`, Alembic `0019`).

## 1. Kite / market stream access

| Check | Result |
|---|---|
| Staging API healthy, `./ops verify` | Passed (readiness, CSRF, Postgres, Redis, Alembic 0019, frontend, ingress) |
| Stream route reaches the API (ingress `handle /api/v1/market/stream` -> `api:8000`) | Verified: anonymous upgrade returns 401, wrong Origin returns 403 |
| Stream enabled on staging | `MARKET_STREAM_ENABLED=true`, owner id set, `MARKET_STREAM_PROVIDER=mock` |
| Kite provider on staging | **Not configured.** No `KITE_API_KEY` or token file in the API environment |
| Owner session receives snapshot, status, updates | **Not verified.** Needs the owner signed in to a browser (steps in `MARKET_STREAM.md`) |
| Real Zerodha access (app, API key, daily login) | **Blocked on the owner** |

Data use: unchanged from `DATA_RIGHTS.md` section 8 (owner-only, accepted risk).

### Owner actions for Tuesday (secrets entered on the server only)

1. Confirm a Kite Connect app exists (paid plan, redirect URL set) and tell me
   yes or no. Do not paste the key or secret anywhere.
2. On the staging host, put `KITE_API_KEY` and `KITE_API_SECRET` into the API
   env file and create the token file (0600). I will give exact paths.
3. Daily: run `python -m app.market.stream.kite_session login-url`, sign in,
   then `exchange` and paste the request token at the hidden prompt.

## 2. T19 / T20 broker tasks (Jira)

| Key | Task | Jira status | Repo state |
|---|---|---|---|
| TRAD-11 | T18 audit | To Do | Draft in `BROKER_ABSTRACTION_AUDIT.md`; closes after T17 |
| TRAD-12 | T19 canonical models and capabilities | To Do | Largely landed in contract 0.13.0 (`BrokerPortfolio`, `BrokerHolding`, `BrokerCapability`, opaque `BrokerProviderId`). Gap: no structured error and source-metadata examples; `source`/`environment` are `const: demo`/`DEMO` |
| TRAD-13 | T20 isolation and credential policy | To Do | Not written. Needs a doc: per-connection identity, encrypted token storage, threat model, log redaction |
| TRAD-17 | T21 conformance suite (QA Codex) | To Do | Depends on T19 and T20 |
| TRAD-35 | T26 reference broker and read-only credentials | To Do | Owner, Dec 3 |

## 3. Callback and portfolio contract to agree with Codex

Existing (contract 0.13.0, no change proposed today):

- `POST /api/v1/broker-connections/authorizations` -> `{authorizationId, providerId, authorizeUrl, expiresAt}`
- `POST /api/v1/broker-connections/authorizations/callback` with `{state, params}`; frontend page `brokers/callback`
- `GET /api/v1/broker-connections/{id}/portfolio` returns stored holdings, positions, orders, funds; `null` section means capability not granted.

Proposed changes, to go in a **separate contract PR** (not made here):

1. Allow `environment` values beyond `DEMO` (for example `LIVE_READONLY`) and `source` beyond `demo`, gated by owner approval. Today any real-broker response would violate the schema.
2. Add `BrokerError` examples (expired token, unsupported capability, upstream failure) with stable codes.
3. State that unsupported writes return a `403` or `405`-class structured error, never a silent no-op, so T21 can assert write denial.
4. Callback `params` stays opaque to the frontend; the Kite `request_token` is exchanged server-side only and never logged.

Codex needs to confirm: callback page posts `state` plus all returned query params unchanged, and the portfolio UI tolerates `null` sections and non-demo `source`/`environment`.

## 4. Regression baseline (main at `8691a16`)

- Staging `./ops verify`: passed.
- Frontend `vitest run`: 83 of 84 passed. The one failure is
  `tests/component/backtesting.test.tsx` "validates the holdout, queues a first run..." timing out at 5000 ms on this machine; not related to brokers. Re-run alone before treating it as a regression.
- Backend unit tests: not run locally (no Python environment with dependencies). See staging `./ops test` result in the thread.
