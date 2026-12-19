# Private 72-hour creator pilot

A separate, invite-only deployment of the existing Docker Compose stack on one cloud VM, with HTTPS and real email to
approved addresses. Nothing from the development database is copied: the pilot starts with an empty database,
migrations, the registry seed, and the normal intelligence pipeline.

## What runs where

| Piece | How |
|---|---|
| VM | One always-on Linux VM (x86_64, ≥ 4 GB RAM, ≥ 40 GB disk) running Docker Compose |
| HTTPS | `caddy` (pinned `caddy:2.11.9-alpine`): Let's Encrypt certificate for `PILOT_DOMAIN`, the only published ports (80/443) |
| App | `frontend` (`next build` + `next start`, target `prod`) proxies same-origin `/api/*` to `backend` (target `runtime`, `ENVIRONMENT=production`, secure cookies, trusted origin `https://PILOT_DOMAIN`) |
| Workers | rss-worker, article-processor (local embeddings + spaCy), research-worker (Gemini agent + SearXNG), matching-worker, digest-worker (scheduler + email outbox). All `restart: unless-stopped`, logs rotated (3 × 10 MB) |
| Private | postgres, backend and frontend bind to `127.0.0.1` only; searxng and the embedding endpoint are internal-network only; Ollama is not started |
| Blocked at the proxy | `/api/admin*`, `/api/sources*`, `/api/discovery/*`, `/api/agent-runs*`, API docs. The admin key is unset and no pilot account is an admin |
| Intelligence | `config/cloud-intelligence.env`: Gemini free tier for signals / enrichment / research agent within 100 requests and 300k tokens a day; embeddings stay local |
| Email | Brevo SMTP relay (`smtp-relay.brevo.com:587`, STARTTLS) through the existing outbox; recipients limited to `PILOT_ALLOWED_EMAILS` |

Files: `docker-compose.pilot.yml` (overlay), `deploy/Caddyfile`, `config/pilot.env` (non-secret settings),
`deploy/make_pilot_env.py` (writes the secret `deploy/.env.pilot`, mode 600, git-ignored), `deploy/pilot.sh`
(operations), `app/pilot_report.py` (report).

## Measured resource needs (development stack, 2026-12-19)

| Service | Memory (steady) |
|---|---|
| article-processor (embeddings + spaCy) | ≈ 0.9 GB, peaks higher in embedding batches |
| frontend / postgres / backend / research / rss / matching / digest / searxng | ≈ 0.17 / 0.21 / 0.11 / 0.15 / 0.11 / 0.08 / 0.05 / 0.04 GB |
| **Total** | **≈ 1.9 GB steady**: use ≥ 4 GB RAM (8 GB comfortable). Images ≈ 6 GB, model cache 0.6 GB |

## Hosting decision (zero added cost)

| Option | Fits? | Cost for 72 h |
|---|---|---|
| **Google Cloud Free Trial**: `e2-standard-2` (2 vCPU, 8 GB), 40 GB balanced disk, `asia-south1` | Yes: x86_64 like the dev images; always on | Paid from the **$300 trial credit** (new accounts, 90 days). Roughly $6–8 of credit for 72 h by list price; check the console estimate. Google says the trial does not bill automatically; usage stops when the credit or the 90 days end unless you upgrade |
| Oracle Cloud Always Free (Ampere A1) | Yes when capacity is available: now **2 OCPU / 12 GB** (halved in 2026), arm64 | $0, but sign-ups are often rejected and "out of capacity" is common. Images would build for arm64 on the VM |
| GCP / AWS always-free micro instances (≤ 1 GB) | No: the article processor alone needs ~1 GB | — |
| Vercel (frontend only), Render free, Railway trial | Not for this stack: no persistent background workers on free tiers, or credit too small for ~2 GB RAM × 72 h | — |

Recommended: **Google Cloud Free Trial VM** (reliable, x86_64, $0 out of pocket within the credit). If the trial is
unavailable to you, Oracle Always Free is the $0 fallback. Any option that would charge money needs your approval
first.

HTTPS name: a free **DuckDNS** subdomain (`duckdns.org` is on the Public Suffix List, so Let's Encrypt rate limits are
per subdomain). `sslip.io` is not on the list.

Email: **Brevo free plan** (300 emails/day). Brevo cannot authenticate free-mail sender domains such as gmail.com and
rewrites such senders, so a Gmail sender works but may land in spam. A domain you own with Brevo's DKIM/DMARC
records delivers better. Outbound SMTP 587 is allowed on Google Cloud (port 25 is blocked, and not used).

## Manual steps (operator)

1. **VM**: in Google Cloud (Free Trial), create a VM: `e2-standard-2`, region `asia-south1`, Ubuntu 24.04 LTS x86_64,
   40 GB balanced disk, tick *Allow HTTP* and *Allow HTTPS*. Under *Security → Manage access → Add item*, paste the
   deploy public key (`~/.ssh/sponsorship_pilot_ed25519.pub`, user name `pilot`). Note the external IP.
2. **DuckDNS**: sign in at duckdns.org, create a subdomain, and set its IP to the VM's external IP.
3. **Brevo**: create a free account, add and verify the sender address (Senders & IP → Senders), then create an SMTP
   key (SMTP & API → SMTP). Put both values in the local `./.env` (never in chat):
   `BREVO_SMTP_LOGIN=<the SMTP login shown by Brevo>` and `BREVO_SMTP_KEY=<the SMTP key>`.
4. Choose the 2–3 pilot email addresses (they are the only ones that can register and receive email).

## Deploy (from the operator's machine)

```bash
python3 deploy/make_pilot_env.py --domain <sub>.duckdns.org --allowed a@x.com,b@y.com --from-address sender@x.com
rsync -az --delete --exclude-from=deploy/rsync-exclude.txt -e "ssh -i ~/.ssh/sponsorship_pilot_ed25519" ./ pilot@<IP>:sponsorship-intel/
scp -i ~/.ssh/sponsorship_pilot_ed25519 deploy/.env.pilot pilot@<IP>:sponsorship-intel/deploy/.env.pilot
ssh -i ~/.ssh/sponsorship_pilot_ed25519 pilot@<IP> 'cd sponsorship-intel && deploy/pilot.sh up && deploy/pilot.sh init'
```
On a fresh VM, install Docker first: `deploy/vm-setup.sh` (Docker Engine + Compose plugin from Docker's apt
repository, 4 GB swap file, unattended security updates).

## Operations (on the VM, in `~/sponsorship-intel`)

| Task | Command |
|---|---|
| Status, health, provider probes | `deploy/pilot.sh status` |
| Logs (all / one service) | `deploy/pilot.sh logs` / `deploy/pilot.sh logs digest-worker` |
| Report for the last 24 / 48 / 72 h + CPU, memory, disk | `deploy/pilot.sh report 24` (or `48`, `72`) |
| Send a test email (approved address only) | `deploy/pilot.sh test-email you@example.com` |
| Stop / restart real email | `deploy/pilot.sh email-off` / `deploy/pilot.sh email-on` |
| Restart one service / everything | `deploy/pilot.sh restart research-worker` / `deploy/pilot.sh restart` |
| Pause the pilot (data kept) | `deploy/pilot.sh stop` (resume with `deploy/pilot.sh up`) |
| End the pilot | `deploy/pilot.sh down`, then **delete the VM** in the cloud console (that stops all credit use), revoke the Brevo SMTP key, delete the DuckDNS subdomain |

The report counts articles, crawls, processing, brands, events, leads per pilot creator (numbered, never named),
research tasks and agent findings, digests and email deliveries (`sent` = accepted by Brevo, not inbox receipt),
failures, and Gemini usage against the local limits.

## Creator flow

1. Open `https://<sub>.duckdns.org`, **Sign up** with an approved address (others get "Registration is limited to
   invited pilot accounts"), then **Onboarding**: display name, categories (a different niche per account), audience.
2. **Settings → Notifications**: frequency **Daily**, time **09:00**, timezone **Asia/Kolkata** (the defaults),
   tick **Email**. The first digest goes out at the next 09:00 IST.
3. Each morning: an opportunity digest with brand, event, why it matches, evidence links, score and a link to the
   dashboard, or a short "no new opportunities today" status email. Opportunities are brand signals, never
   presented as sponsorship offers.

## Safety summary
- Invite-only signup and login (`PILOT_ALLOWED_EMAILS`); pilot accounts are marked `is_pilot`, distinct from
  `is_synthetic` fixtures. The pilot database contains no fixture accounts.
- Tenant isolation, CSRF, auth/lead/notification rate limits, SSRF-safe fetching and robots.txt are unchanged.
- Gemini receives only public article/brand text and generic niche labels: no creator profiles, emails or handles
  (Phase 15E outbound guard). Pitch drafting is disabled.
- Secrets exist only in `deploy/.env.pilot` (local, mode 600) and on the VM. They are never printed or committed.

## Limitations
- Behind the proxy every client shares the per-IP auth rate-limit bucket (the per-account login limit still applies).
  This is fine for 2–3 users.
- A fresh database needs time: brands, events and leads accumulate from live crawling. The first digest may be a
  status email.
- Inbox placement with a free-mail sender is not guaranteed; confirm receipt (and check spam) for the test email.
