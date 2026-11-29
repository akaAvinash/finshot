# Broker account isolation and credential policy (TRAD-13 / T20), DRAFT

Status: draft for owner review. Scope is the owner-only Zerodha pilot. A second
user, a second broker with its own credentials, or any write capability needs a
new review and owner approval.

## 1. Per-connection identity

- A connection row belongs to one Tradeo user. Every query filters on `user_id`
  (`app/brokers/connections.py`, `_owned`); another user's connection id is a
  404, not a 403.
- `account_ref` is the provider's permanent account id (Kite `user_id`). It is
  never sent to a client; clients get a four-digit display mask.
- On each sync the Kite adapter reads `/user/profile` and refuses to return
  data if the token's `user_id` differs from the connection's `account_ref`
  (`BrokerAuthInvalidError`, connection becomes `expired`). A token swapped to
  another Zerodha account cannot leak into this connection.
- One connection per provider per user (`maxConnections: 1`).

## 2. Credential storage

| Secret | Where | Never in |
|---|---|---|
| `KITE_API_KEY`, `KITE_API_SECRET` | Server env file (`api.env`, mode 600), entered by the owner on the host | Git, chat, logs, database, client |
| Daily access token | File named by `KITE_ACCESS_TOKEN_FILE` (0600, atomic replace, private directory on the host) | Database, API responses, logs |
| Login `request_token` | Browser redirect to the callback, posted once to the server, exchanged immediately | Logs (the contract marks `params` never logged) |

The pilot keeps the token in a file because the market stream already reads it
and it expires at about 06:00 IST. Encrypting stored tokens in the database is
**not built**; it is required before a second user or a long-lived refresh
token exists. Decision for the owner: accept file storage for the pilot.

## 3. Authorization boundaries

- Only `GET` calls to Kite for profile, holdings, positions, orders and margins,
  plus `POST /session/token`. `_request` rejects every other method and path;
  the adapter class has no order methods (unit tests enforce both).
- Starting or completing authorization needs a signed-in session, CSRF header and
  step-up. Sync and disconnect need CSRF. Portfolio reads need a session.
- Order placement, modification and cancellation are out of scope and need gate
  G9 plus separate owner approval (see `DATA_RIGHTS.md`).

## 4. Threat model

| Threat | Control | Gap |
|---|---|---|
| Another user reads this portfolio | `user_id` filter; 404 on foreign ids | none known |
| Token for a different Zerodha account | `user_id` check on every sync | none known |
| Secret in logs | Adapter logs only error type, HTTP status and path; tests assert no secret in URL | Review application logs after first live run |
| Secret in client or Git | Server-side exchange; env file outside the repo | Owner must not paste secrets in chat |
| Stolen host file | 0600 files in a 0700 directory, single owner | Disk is not encrypted by the app |
| Redirect hijack | `state` is single use and bound to the user; callback `status` and `request_token` validated | none known |
| Write via a bug | Read-only adapter protocol and method allow-list | Write attempts return `BROKER_CAPABILITY_UNSUPPORTED`; add a contract example |
| Token expiry mid-session | Daily 06:00 IST expiry; 401/403 turns the connection `expired` | Reconnect needs the owner's daily login |

## 5. Redaction rules

Do not log request or response bodies, the `Authorization` header, the
`request_token`, access token, API key or secret, or `account_ref`. Log the
provider id, error type and HTTP status only.
