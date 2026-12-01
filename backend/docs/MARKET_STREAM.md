# Owner market stream

Updated 2026-11-30 (UTC). Implements `contracts/live-market-stream.asyncapi.yaml`
(0.2.0-draft: chart stream PR #83, quotes stream PR #109). Read-only: nothing here places, changes or reads orders.

## What it does

`GET /api/v1/market/stream?instrumentId=NSE:RELIANCE&timeframe=5m` upgrades to a
WebSocket for one instrument and timeframe. Only the account named by
`MARKET_STREAM_OWNER_USER_ID` can connect. The server sends:

1. `snapshot`: the latest quote and recent candles (`history.source` is `market`).
2. `status`: the upstream feed state (`live`, `closed`, `stale`, `unavailable`),
   right after the snapshot, on every change, and every
   `MARKET_STREAM_HEARTBEAT_SECONDS` (15) while no update was sent.
3. `update`: the latest quote and the current candle. A candle with the same
   `time` replaces the last bar; a later `time` appends one. When ticks cross into
   a new bar, the finished bar is sent first.

The browser sends nothing. To switch instrument or timeframe, close and reconnect.

One upstream connection serves all owner connections. The REST market routes
(`/instruments`, `/overview`, `/candles`) stay on demo data.

## Quotes stream (many instruments)

`GET /api/v1/market/stream?instrumentIds=NSE:NIFTY50,NSE:RELIANCE,...` (same URL
and ingress route; the query selects the channel). 1 to 100 unique, well-formed
ids and no other parameter, else 400. The same owner, Origin, session, cap and
close-code rules apply; a quotes connection takes one slot of the shared cap.

1. `snapshot`: `{source, session, quotes, unknown}`, from one batch quote call.
   `unknown` ids are well-formed but not in the catalog.
2. `status`: as above, plus `reason: brokerSessionEnded` with `unavailable` when
   Kite refused the token (REST or ticker 403, or an empty token file).
3. `quotes`: the newest quote per changed instrument, coalesced, with no polling
   interval. Never sent before the snapshot, and never older than the last sent.

The upstream feed state never refuses the upgrade. Until its snapshot has gone
out, a quotes connection reports `unavailable` even when the shared ticker is
live, and a refused token on its snapshot read is reported on that connection
only (the chart streams keep the ticker's own state). If the snapshot cannot be
served (token ended, outage), the socket opens, sends `status unavailable`, and
retries the snapshot every 10 s and when the feed reconnects. After the owner
presses Brokers > Reconnect the token file changes and the hub's next upstream
attempt (backoff up to 60 s) restores the feed without any client action.

## Before the upgrade (HTTP status, error body `{code, message}`)

| Order | Condition | Status | `code` |
|---|---|---|---|
| 1 | `MARKET_STREAM_ENABLED` is false | 404 | `NOT_FOUND` |
| 2 | `Origin` is not exactly `PUBLIC_ORIGIN` | 403 | `ORIGIN_NOT_ALLOWED` |
| 3 | No session cookie, or it is expired or revoked | 401 | `UNAUTHENTICATED` |
| 4 | Not the owner, a tester session, or authenticator setup pending | 403 | `MARKET_STREAM_FORBIDDEN` |
| 5 | Chart stream: missing, unknown, repeated or extra query parameters; instrument not in the catalog. Quotes stream: `instrumentIds` missing, empty, repeated, over 100 or duplicated, a malformed id, or any other parameter (an id missing from the catalog is not an error: it is listed in `unknown`) | 400 | `INVALID_REQUEST` |
| 6 | Either stream: more than `MARKET_STREAM_MAX_CONNECTIONS` (5) streams (checked before any instrument is registered). Chart stream only: no first tick within `MARKET_STREAM_SNAPSHOT_TIMEOUT_SECONDS` (5), feed down, or history failed. The quotes stream opens during an outage instead and reports `status unavailable` | 503 | `MARKET_STREAM_UNAVAILABLE` (with `Retry-After: 5`) |

## After the upgrade (close codes)

| Code | When | Client action |
|---|---|---|
| 4401 | Session ended (checked every `MARKET_STREAM_SESSION_RECHECK_SECONDS`, 30) | Stop. Sign in again. |
| 4403 | Account no longer eligible (for example, its authenticator was removed) | Stop. |
| 1008 | The client sent a message | Stop. |
| 1013 | The client fell behind (`MARKET_STREAM_QUEUE_SIZE`, 256 ticks), a send stalled past `MARKET_STREAM_SEND_TIMEOUT_SECONDS` (10), or the session check could not reach the database | Reconnect with backoff. |
| 1012 | Server restart (sent by the server process) | Reconnect with backoff. |

The session is checked again just before the snapshot is sent, and then
every 30 seconds before any other frame. A passing check renews the session (owner decision, 2026-11-27): an
open chart keeps the session alive, so it is not signed out by the idle timeout.
The absolute expiry (`SESSION_ABSOLUTE_TTL_SECONDS`, 12 hours) still ends it with
4401, as do sign-out and revocation. A refused check never renews. The settings
refuse a recheck interval above half of `SESSION_IDLE_TTL_SECONDS`.

## Configuration (server environment only)

| Variable | Default | Notes |
|---|---|---|
| `MARKET_STREAM_ENABLED` | `false` | Needs `MARKET_STREAM_OWNER_USER_ID`. |
| `MARKET_STREAM_OWNER_USER_ID` | none | `python -m app.auth.admin user-id +91XXXXXXXXXX` prints it. |
| `MARKET_STREAM_PROVIDER` | `mock` | `mock` or `kite`. `mock` is refused in production. |
| `KITE_API_KEY` | none | Needed for `kite`. |
| `KITE_ACCESS_TOKEN_FILE` | none | Needed for `kite`. A file the API process can read, mode 0600. |
| `KITE_API_SECRET` | none | Only for the token exchange command below. |

Tuning: `MARKET_STREAM_MAX_CONNECTIONS`, `MARKET_STREAM_QUEUE_SIZE`,
`MARKET_STREAM_HEARTBEAT_SECONDS`, `MARKET_STREAM_SESSION_RECHECK_SECONDS`,
`MARKET_STREAM_STALE_AFTER_SECONDS` (30, no upstream message while open means
`stale`), `MARKET_STREAM_SNAPSHOT_TIMEOUT_SECONDS`, `MARKET_STREAM_MOCK_TICK_SECONDS` (1).

### Mock feed

A random walk from the demo catalog's last closes, ticking every second for every
subscribed instrument, around the clock (its status is never `closed`). **Not real
prices**, even though frames say `source: market` as the contract requires. Use it
on staging to build the chart.

### Kite feed

- Quotes: the Kite ticker WebSocket in `full` mode, so each quote carries the
  exchange timestamp. Order messages on that connection are dropped.
- History: Kite historical candles, paced to about 3 requests a second and cached
  for 10 seconds. Daily bars are dated at the 09:15 IST open. Candles stay in
  memory only (Kite terms 4(b); `docs/DATA_RIGHTS.md`).
- Instrument tokens are looked up from Kite's NSE instrument list once a day. The
  stream accepts any NSE equity or index in that list, not only the 12 built-in instruments. The list stays in memory and is refreshed once a day.
- Daily token: Kite access tokens expire every morning (about 06:00 IST). On the
  server:

  ```
  python -m app.market.stream.kite_session login-url   # open it, sign in to Kite
  python -m app.market.stream.kite_session exchange    # paste request_token (hidden)
  ```

  The token is written to `KITE_ACCESS_TOKEN_FILE` (0600, atomic). The stream uses
  it on its next connection attempt (backoff up to 60 seconds); no restart needed.
- Nothing logs the API key, token or WebSocket URL. Errors are logged by type or
  HTTP status.
- The binary tick parser follows Kite's published layout and is tested against
  constructed packets, not a live feed. The first live connection is the owner's
  check.

### Not covered

- NSE holidays are not known: on a holiday the Kite feed shows `stale` during
  market hours.
- A connection opened mid-bar starts that bar from the history's last bar; after
  that, bar volume is the growth of the day's cumulative volume.
- A broker-wide outage or an expired token affects this feed and any future order
  path alike (the contract notes this).

## Market scanner (owner, advisory)

`GET /api/v1/market/owner/scanner` and `/scanner/signals` (contract 0.16.0,
"Market scanner"). Code: `app/market/scanner/` (rules are pure in
`rules.py`; `service.py` holds one quotes subscription on the hub, so it uses
one of `MARKET_STREAM_MAX_CONNECTIONS`). Advisory only: no order, broker or
settings dependency. Signals are memory-only (newest
`MARKET_SCANNER_MAX_SIGNALS`, default 1,000); a restart clears them and
changes `runId`.

| Variable | Default | Meaning |
|---|---|---|
| `MARKET_SCANNER_ENABLED` | `false` | Off: both routes answer 404. Needs `MARKET_STREAM_ENABLED=true`. |
| `MARKET_SCANNER_INSTRUMENTS` | (empty) | 1 to 50 comma-separated ids to watch, e.g. `NSE:NIFTY50,NSE:NHPC`. |
| `MARKET_SCANNER_STALE_AFTER_SECONDS` | `15` | Oldest quote a rule may read. |
| `MARKET_SCANNER_PRICE_MOVE_STEP_PERCENT` | `2.0` | PRICE_MOVE level step. |
| `MARKET_SCANNER_FAST_MOVE_PERCENT` / `_WINDOW_SECONDS` / `_COOLDOWN_SECONDS` | `1.0` / `60` / `300` | FAST_MOVE. |
| `MARKET_SCANNER_RANGE_BREAK_COOLDOWN_SECONDS` | `900` | DAY_RANGE_BREAK (from 09:45 IST). |
| `MARKET_SCANNER_SPREAD_BPS` / `_SPREAD_COOLDOWN_SECONDS` | `50` / `600` | WIDE_SPREAD (needs depth: Kite full-mode packets now carry best bid/ask). |

Because the scanner stays subscribed, its instruments' latest tick stays
cached in the hub after the last chart or quotes client leaves, so a new
chart connection can get that cached tick in its snapshot (its `asOf` shows
its age). The scanner holds one `MARKET_STREAM_MAX_CONNECTIONS` slot, so the
settings refuse it with a limit below 2.

Rules run only on quotes at most the stale limit old, with the feed `live`,
09:15 to 15:30 IST (the mock feed, staging only, runs around the clock).

## Agent pipeline (owner, advisory; contract 0.17.0)

`GET /api/v1/market/owner/pipeline` and `GET /api/v1/market/owner/scanner/shortlist`.
Off by default; served only while the stream, the scanner and the options universe
are all on (404 otherwise, tester 403 first). Nothing here places, changes or
suggests an order. Agents 2 to 4 report `notBuilt`.

| Variable | Default | Meaning |
|---|---|---|
| `MARKET_SCANNER_OPTIONS_ENABLED` | `false` | Turns the options universe, shortlist and controller on. Needs the scanner on and `MARKET_STREAM_MAX_CONNECTIONS >= 3` (it holds one more slot). |
| `MARKET_SCANNER_OPTION_UNDERLYINGS` | `NSE:NIFTY50,NSE:BANKNIFTY,NSE:FINNIFTY` | 1 to 5 of these three (their NFO names NIFTY, BANKNIFTY, FINNIFTY). |
| `MARKET_SCANNER_OPTION_EXPIRIES` | `2` | Nearest expiries per underlying (1 to 4). |
| `MARKET_SCANNER_OPTION_STRIKES_EACH_SIDE` | `10` | Strikes below and above the at-the-money strike (1 to 50). |
| `MARKET_PIPELINE_CYCLE_SECONDS` | `10` | How often the shortlist is ranked. |
| `MARKET_PIPELINE_SHORTLIST_SIZE` | `20` | Top contracts kept (1 to 100). |
| `MARKET_PIPELINE_MOVE_WINDOW_SECONDS` | `60` | Window for `movePercent` (exchange time). |
| `MARKET_PIPELINE_OI_STEP_PERCENT` | `10` | Open-interest change worth one score point. |
| `MARKET_PIPELINE_MAX_SPREAD_BPS` | `200` | Contracts wider than this are dropped before ranking. |
| `MARKET_PIPELINE_FRESHNESS_LIMIT_SECONDS` | `30` | Oldest quote ranked; older handoff data is `stale`. |
| `MARKET_PIPELINE_KILL_SWITCH` / `_REASON` | `false` / none | Engaged: nothing is produced, the scanner shows `paused`. |

The universe (underlyings x expiries x (2 x strikes + 1) x 2) must be at most 3,000
contracts; a larger setting stops the server at startup, it is never trimmed. The
default is 252. The whole shared connection is checked too: the universe, the
underlyings, the scanner's instruments and 100 for each other stream slot
(`MARKET_STREAM_MAX_CONNECTIONS` - 2) must together stay at or under 3,000. With Kite, the option chain comes from the NFO instrument list,
downloaded once a session day (memory only), and the window re-centres when another
strike becomes the nearest to the index price. Option ticks use full mode, which
carries open interest. The mock feed lists synthetic weekly contracts (MOCK prices).

Decision log: one line per published handoff, per status change and per kill-switch
change. A skipped cycle is logged once per reason, not every cycle, so a quiet night
cannot push the useful lines out of the 200-line log.

## Staging test steps (for wiring the chart)

Needs the owner's go-ahead to deploy, and an ingress change: the Next.js proxy does
not carry WebSocket upgrades, so `/api/v1/market/stream` must be routed by the
ingress straight to the API, keeping the `Origin` header and cookies.

1. Owner, on the staging host: get the owner id with
   `python -m app.auth.admin user-id <owner phone>` (inside the API container).
2. Set in the API environment: `MARKET_STREAM_ENABLED=true`,
   `MARKET_STREAM_OWNER_USER_ID=<id>`, `MARKET_STREAM_PROVIDER=mock`. Restart the API.
3. Route `wss://<staging origin>/api/v1/market/stream` to the API (ingress).
4. Sign in as the owner in the browser, then in the console:

   ```js
   const ws = new WebSocket(`wss://${location.host}/api/v1/market/stream?instrumentId=NSE:NIFTY50&timeframe=1m`);
   ws.onmessage = (e) => console.log(JSON.parse(e.data));
   ws.onclose = (e) => console.log('closed', e.code);
   ```

   Expect one `snapshot`, one `status` with `state: "live"`, then an `update`
   about every second.
5. Negative checks: a signed-out window or a tester session gets a failed upgrade
   (browsers show 1006; the server answered 401 or 403). Signing out in another tab
   closes the stream with 4401 within 30 seconds.
6. Kite (later, owner only): set `MARKET_STREAM_PROVIDER=kite`, `KITE_API_KEY`,
   `KITE_ACCESS_TOKEN_FILE`, run the daily token exchange, restart once. During
   market hours the status should be `live`; outside them, `closed`.

Server log lines: `market_stream_opened`, `market_stream_closed` (with close code),
`market_stream_upstream_failed` (error type), `kite_http_error` (status).
