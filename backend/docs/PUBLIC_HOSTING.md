# Public hosting: finshot.ksaklabs.com (production on the home server)

Paper and demo trading only. Live order execution stays off: `BROKER_PROVIDER=demo`,
no live broker adapter exists. Access is invite only. No secret value is in this
file; secrets live in 0600 files under `~/.config/` on the server. The ops tooling
below is **not in Git** (the server copy is authoritative), the same as staging.

Set up 2026-11-28 by a Remote Control session on the owner's machine, with the
owner's approval. Server user `avinaks`, SSH over Tailscale only.

## Addresses

| Name | What | Reachable from |
|---|---|---|
| `https://finshot.ksaklabs.com` | FinShot production (sign-in page and app) | Public internet, through Cloudflare Tunnel |
| `https://ksaklabs.com`, `www` | Minimal KSAK Labs page linking to FinShot (`~/finshot-launch/site/index.html`) | Public |
| `homelab.ksaklabs.org` | Private server name, `ssh avinaks@homelab.ksaklabs.org` | Tailscale devices only (split DNS) |
| `https://homelab.tail14603a.ts.net:8446/login` | Private staging, unchanged | Tailscale only |

Do not expose SSH, PostgreSQL, Redis or the API listener publicly.

## What runs

| Part | Where on the server | Notes |
|---|---|---|
| Production stack `finshot-prod` | `~/finshot-prod` with `./ops` | Own Postgres (`finshot_prod`), Redis, `api.env`, auth key and backup key. Config dir `~/.config/finshot-prod`. Compose files are adapted from staging's. |
| Public origin (Caddy) | `~/finshot-launch`, container `finshot-launch-origin-1` | Binds `127.0.0.1:18447` only. Answers 403 unless Cloudflare's `CF-Connecting-IP` header is present. Strips client-sent `X-Tradeo-Client-IP`, `X-Tradeo-Ingress-Token`, `X-Forwarded-For`. Forces `Cache-Control: private, no-store` on everything except `/_next/static/*`. Hosts: `finshot.ksaklabs.com` (app), `ksaklabs.com` and `www` (static page). Backups: `Caddyfile.bak-*`, `compose.yaml.bak-*`. |
| Cloudflare connector | user unit `finshot-edge.service` | Locally managed tunnel `finshot`, config `~/finshot-launch/tunnel-config.yaml`, credentials `~/.config/finshot-launch/finshot-tunnel.json` (0600). Separate from the system `cloudflared` (cartlab tunnel for tinkted.com). |
| Private DNS | `~/finshot-launch/private-dns` (CoreDNS, host network) | Answers `homelab.ksaklabs.org` with the tailnet addresses, bound to the tailnet IP port 53. Tailscale admin has split DNS: nameserver `100.108.199.120`, restricted to `ksaklabs.org`. |

Isolation: the API listens on `127.0.0.1:8000` inside its network namespace and
Next.js shares that namespace. The origin reaches only Next.js at `finshot-api:3000`
over the `finshot-launch_edge` Docker network. Postgres and Redis sit on an
internal network with no published ports.

Public origin, session and callback settings: `PUBLIC_ORIGIN` and
`TRADEO_PUBLIC_ORIGIN` are `https://finshot.ksaklabs.com`. Cookies are host-only
`__Host-` cookies (Secure, HttpOnly, SameSite=Lax), so they never carry between
hostnames. `TRUSTED_PROXY_HOPS=1`. First sign-in codes go by email (SMTP, STARTTLS).

## Deployed revisions (2026-11-28)

- Backend `c4bc9e3` (PR #88), image `finshot-prod-api:local`; the same image runs on staging.
- Database: Alembic **0019**, empty apart from operator invites. No staging data was
  copied: every staging account is a QA or tester account.
- Frontend: built from `main` (`3a26f94`) plus the PR #91 changes (login page, app shell and
  shared components), image `finshot-prod-frontend:local` (tag `app-restyle`). Earlier
  production frontends were built from the staging box's `af23ff4` source. After PR #91
  merges, rebuild from `main` and run the production checks. Signed-in screens were checked
  in preview mode only.

## Operator tasks

Run in `~/finshot-prod`:

- Invite: `./ops admin invite add +91XXXXXXXXXX --email name@example.com`
- Backup (encrypted): `./ops backup`; checks: `./ops verify`
- Compose: `./ops compose ...`
- Temporary tester access for checks: set `TESTER_SIGN_IN_ENABLED=true` in
  `~/.config/finshot-prod/signin.env` and `TRADEO_TESTER_SIGN_IN_ENABLED` in
  `compose.yaml`, recreate `api` and `frontend`, `./ops admin tester issue +9190000000NN`.
  Afterwards `tester revoke` and `tester purge`, then switch both flags back off.
  A tester account is demo and paper only, but its rows stay in the database.
- Accounts do not carry over from staging: authenticator secrets are sealed with each
  stack's own `AUTH_SECRET_KEY`. Users register again by emailed code.

## Verified 2026-11-28 from outside Tailscale

- `/login` 200; `http` redirects 301 to `https`; signed out, `/` leads to `/login`.
- Signed-out API: `/api/v1/auth/me`, `/alerts`, `/settings/profile` 401; docs and
  openapi 404; market stream 404; tester endpoint 404 while disabled.
- Temporary tester session: sign-in, refresh, strategy, backtest, activate, paper
  assign and start (one filled paper order), pause, report, sign-out; the session was
  rejected after sign-out.
- Private staging 200; `homelab.ksaklabs.org` resolves on the tailnet and SSH works.
- Not verified: that SSH is unreachable from the public internet (server firewall rules
  are not readable without root).

## Gotchas found on the way

- **Redis ACL:** production's Redis ACL must match staging's current one (keys
  `tradeo:rl:*` and `tradeo:rv:*`, commands including `get decr hget hset hincrby time`).
  A first provisioning without them made tester sign-in return 500 (`NoPermissionError`).
- **Cloudflare tunnel DNS:** never run `cloudflared tunnel route dns` on this server.
  Its saved login is scoped to `tinkted.com` and creates records there. Create the
  proxied CNAME records in the Cloudflare dashboard.
- **Nameserver change:** after moving `ksaklabs.com` to Cloudflare, some resolvers kept
  the old Hostinger delegation (a two-day cache) and answered "does not exist" for
  `finshot`. It is intermittent and clears on its own within about two days of the
  change. Google DNS and most ISP DNS worked immediately.
- **No Cloudflare Access:** `finshot.ksaklabs.com` is not behind Access, because the
  sign-in page must be reachable. Access control is the app's invites.

## Rollback

- Close public access: `systemctl --user disable --now finshot-edge`, then remove the
  hostnames in Cloudflare. Optionally copy `Caddyfile.readiness` to `Caddyfile` in
  `~/finshot-launch` and recreate the origin to return 503.
- Revert the origin config: `cp Caddyfile.bak-20261128 Caddyfile`, restore
  `compose.yaml.bak-20261128`, recreate `origin`.
- Frontend: retag the previous image (`finshot-prod-frontend:rollback-*`) as
  `finshot-prod-frontend:local` and `./ops compose up -d --force-recreate frontend`.
- Stop production: `./ops compose down` (volumes stay). Removing volumes (`down -v`)
  needs the owner's approval.
- Private DNS: `cd ~/finshot-launch/private-dns && docker compose down`, and remove the
  Tailscale split-DNS entry.

## Moving to finshot.in or finshot.com later (needs the owner's approval)

Keep the same production database. Existing users sign in again, because cookies are
host-only.

1. Own the domain and put its DNS on Cloudflare.
2. Tunnel: add the new hostname to the `finshot` tunnel (ingress rule in
   `tunnel-config.yaml` with `httpHostHeader` set to it) and create its proxied CNAME to
   `<tunnel-id>.cfargotunnel.com` in the dashboard.
3. Origin: add a site block for the hostname to `~/finshot-launch/Caddyfile.production`,
   copied from the `finshot.ksaklabs.com` block, then recreate the origin.
4. App: change `PUBLIC_ORIGIN` and `TRADEO_PUBLIC_ORIGIN` in `~/finshot-prod/compose.yaml`,
   recreate `api` and `frontend`. Secrets and the database stay.
5. TLS is Cloudflare's certificate for the new hostname; nothing on the server.
6. Broker callbacks: none today (demo brokers). When a real broker is enabled, add
   `https://<new host>/brokers/callback` to its redirect allowlist and remove the old one.
7. Redirect `finshot.ksaklabs.com` to the new host permanently, with a Cloudflare Redirect
   Rule or a Caddy `redir` in the old site block.
8. Verify as above, then tell users to sign in again.

## Login page and app look (PR #91)

The public sign-in page no longer says "staging". It shows "Sign in", the placeholder
`9xxxx xxxxx`, and the hero "Rehearse every trade before it is real." with a rising
equity line and a frosted card (direction "Signal Glass"; the other two explored were
"Obsidian & Gold" and "Ledger Paper"). The layout is `frontend/src/app/login/login-frame.tsx`
and uses the theme tokens, so light and dark both work. The staging e2e spec expects the
`Sign in` heading.

Inside the app the same look comes from shared pieces: `components/ui/card.tsx` (hairline, soft
glass), `components/ui/table.tsx` (ledger rows, mono uppercase headers, tabular figures),
`components/page-heading.tsx` (gold rule), `components/workspace-shell-client.tsx` (outlined active
nav item, top glow, "Paper session" and "Paper trading" labels) and the larger dashboard value in
`components/dashboard/portfolio-card.tsx`.
