# WinORune — Demo Runbook (Zero-Error Setup)

> **Goal:** One web app with **Error Buttons**. Click one → incident created in WinORune → AI analysis → YOLO auto-resolution → engineers notified on Slack + PagerDuty.

```
┌────────────────────┐   click    ┌────────────────────────┐   POST      ┌──────────────────────────┐
│  Error Control Room │ ─────────► │  error-trigger-app      │ ───────────► │  WinORune Backend (8000) │
│  (port 4100)        │   button   │  (this app)             │ /client/events│  creates incident        │
└────────────────────┘            └────────────────────────┘             │  queues AI agent (YOLO)   │
        ▲                              ▲                                  └────────────┬─────────────┘
        │ SSE agent logs               │ proxies health/config                        │ AI analysis + auto-resolve
        └──────────────────────────────┴──────────────────────────────────────────────┘
```

---

## 1. The ONLY things you provide (fill `WinORune/.env`)

Copy the template and fill three groups:

```bash
cp WinORune/.env.example WinORune/.env
```

| Group | Variable | Where to get it |
|-------|----------|-----------------|
| **Database** | `POSTGRES_URL` (or `DATABASE_URL` / `NEON_DATABASE_URL`) | Neon / RDS / any Postgres connection string |
| **AI** | `GEMINI_API_KEY` (free) or `ANTHROPIC_API_KEY` | https://aistudio.google.com/app/apikey or console.anthropic.com |
| **Slack** | `SLACK_WEBHOOK_URL`, `SLACK_ENABLED=true`, `SLACK_CHANNEL` | Slack → Apps → Incoming Webhooks (channel URL it posts to) |
| **PagerDuty** | `PAGERDUTY_ENABLED=true`, `PAGERDUTY_EVENTS_INTEGRATION_KEY` (also accepts `PAGERDUTY_INTEGRATION_KEY`) | PagerDuty → Integrations → Events API v2 (routing key) |

Optional: `SLACK_BOT_TOKEN` + `SLACK_CHANNEL_ID` (thread replies), `PAGERDUTY_API_KEY` (write-back ack/resolve), `PAGERDUTY_WEBHOOK_SECRET` (signature verification).

### Telegram (optional but recommended)

Telegram is a first-class notification + action channel. Configuration is env-only; if credentials are missing the platform
honestly reports it and sends nothing (it never fakes delivery). Check live status any time:

```bash
curl http://localhost:8000/api/v1/telegram/status
```

| Variable | Purpose |
|----------|---------|
| `TELEGRAM_ENABLED` | `true` to turn the integration on (default `false`) |
| `TELEGRAM_BOT_TOKEN` | Token from [@BotFather](https://core.telegram.org/bots#how-do-i-create-a-bot) |
| `TELEGRAM_CHAT_ID` | Default chat/channel that receives alerts (add the bot to it first) |
| `TELEGRAM_WEBHOOK_SECRET` | Random string; sent/verified via the `X-Telegram-Bot-Api-Secret-Token` header (replay protection) |
| `TELEGRAM_AUTHORIZED_CHAT_IDS` | Comma-separated allowlist of chats allowed to press action buttons; empty = only `TELEGRAM_CHAT_ID` may act |
| `TELEGRAM_DASHBOARD_URL` | Base URL used for "Open dashboard" links in messages (default `http://localhost:3000`) |
| `TELEGRAM_MIN_SEVERITY` | Minimum severity to notify: `low` \| `medium` \| `high` \| `critical` (default `medium`) |

Setup steps (also returned by `/api/v1/telegram/status` when incomplete):

1. Create a bot with @BotFather and copy the token → `TELEGRAM_BOT_TOKEN`.
2. Add the bot to your chat/channel and get the chat id (message the bot then check `getUpdates`, or use @userinfobot) → `TELEGRAM_CHAT_ID`.
3. Set a random `TELEGRAM_WEBHOOK_SECRET`.
4. Expose the backend publicly (e.g. ngrok) and register the webhook:

   ```bash
   curl -X POST http://localhost:8000/api/v1/telegram/setup-webhook \
     -H "Content-Type: application/json" \
     -d '{"webhook_url":"https://<PUBLIC_URL>"}'
   ```

   This calls Telegram's `setWebhook` with the secret token. Incident/analysis/approval cards include inline buttons
   (Acknowledge / Resolve / Escalate, Approve / Reject, Manual / Autonomous) that invoke real backend actions.

### Remediation safety (K8s)

Autonomous remediation is guarded by a backend policy engine (`backend/src/oncall_agent/services/remediation_policy.py`)
applied at the Kubernetes MCP mutation choke point. Even in `yolo` AI mode, forbidden actions (`exec_command`, `apply_manifest`,
`helm_*`, `run_pod`) are always denied and destructive actions are denied unless explicitly enabled.

| Variable | Default | Purpose |
|----------|---------|---------|
| `REMEDIATION_ENABLED` | `true` | Master switch for the policy gate |
| `REMEDIATION_ALLOW_DESTRUCTIVE` | `false` | Allow destructive actions (e.g. `delete_resource`) |
| `REMEDIATION_ALLOWED_NAMESPACES` | `default` | Comma-separated namespace allowlist |
| `REMEDIATION_MAX_REPLICAS` | `10` | Upper bound for `scale_deployment` |
| `REMEDIATION_ACTION_TIMEOUT_SECONDS` | `120` | Per-action timeout |
| `REMEDIATION_MAX_RETRIES` | `2` | Bounded retries for transient failures |
| `REMEDIATION_MIN_CONFIDENCE` | `0.7` | AI confidence floor for autonomous execution |

> The backend reads exactly these names — see `backend/src/oncall_agent/config.py`. No code changes needed.

---

## 2. Start everything (Windows)

```powershell
# one command — validates config, prints checklist, starts backend + control room
.\start-demo.ps1
```

Or run manually:

```powershell
# Backend (venv lives at backend\.venv)
cd backend
.\.venv\Scripts\python.exe -m uvicorn api_server:app --host 0.0.0.0 --port 8000

# Control room
cd error-trigger-app
npm install
npm run dev          # → http://localhost:4100

# Dashboard (separate terminal)
cd frontend
npm install
npm run dev          # → http://localhost:3000
```

> Postgres must be running for persistence. Preferred (if Docker works): `docker compose up -d postgres` (uses `POSTGRES_PASSWORD` from `.env`). **If Docker is unavailable**, use the bundled portable PostgreSQL — see *Appendix A: Portable PostgreSQL* at the end of this file. The backend will also start without a reachable DB but `/health` will report `database: unhealthy` and incident operations will fail — that is intentional (no silent in-memory fallback).

---

## 3. The demo (3 clicks, zero code)

1. Open **http://localhost:4100** — the dark *Error Control Room*.
2. Top row shows live status: **Backend connected**, **AI mode (YOLO)**, **Logs stream live**.
3. Click any error card — e.g. **Server Down**.
4. Watch:
   - a new incident appears in the **Live incidents** panel,
   - the **Agent activity stream** shows the AI agent analyzing (SSE),
   - the incident detail modal shows status / confidence / risk / analysis,
   - YOLO mode executes the fix automatically and resolves it,
   - Slack messages the on-call channel; PagerDuty records the incident.

> If AI mode is `plan`/`approval`, WinORune proposes actions and waits for approval instead of auto-executing (that's the point of YOLO).

---

## 4. Verification checklist (run before demo day)

```powershell
# 1. Backend health (should show database: healthy)
curl http://localhost:8000/health

# 2. Trigger app reports backend connected
curl http://localhost:4100/api/backend-status

# 3. Trigger an incident without the UI
curl -X POST http://localhost:4100/api/incidents `
  -H "Content-Type: application/json" `
  -d '{"error_id":"db_timeout"}'
# → expect: {"ok":true,"incident_id":"inc_...","backend":{... "Event received and queued for AI analysis."}}

# 4. List incidents to confirm persistence
curl http://localhost:8000/api/v1/incidents/

# 5. Report exports (must never 500)
curl http://localhost:8000/api/v1/incidents/<INCIDENT_ID>/report/json
curl http://localhost:8000/api/v1/incidents/<INCIDENT_ID>/report/markdown

# 6. Telegram config status (never fabricates delivery)
curl http://localhost:8000/api/v1/telegram/status
```

---

## 4a. Backend tests

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest tests -q        # unit + integration + policy tests
.\.venv\Scripts\python.exe -m ruff check --select F821 src   # undefined-name lint
```

The suite covers: config/env parsing, the Telegram notifier (mocked Bot API), the Telegram webhook (secret-token auth +
`update_id` replay dedup), the UTC-import regression guard, client-ingest security (key auth / rate limit / batch limit /
dedup), and the remediation policy engine (allowlist, risk classification, namespace/confidence/destructive gating,
guarded executor timeouts + bounded retries).

---

## 5. Architecture / how they connect

| Piece | Path | Role |
|-------|------|------|
| Error Control Room | `error-trigger-app/` | Static UI + tiny Express proxy (port 4100) |
| — trigger endpoint | `error-trigger-app/src/server.js` `POST /api/incidents` | Calls WinORune `/api/v1/client/events` with `X-WinORune-Key` |
| — SSE proxy | `.../server.js` `GET /api/logs/stream` | Browser → this app → WinORune `/api/v1/agent-logs/stream` |
| WinORune ingest | `backend/src/oncall_agent/api/routers/client_ingest.py` | Validates key, dedups, creates incident, queues AI agent |
| Incident + analysis | `backend/src/oncall_agent/services/incident_service.py` | Postgres persistence, `incidents` / `incident_analysis` / `incident_reports` |
| Auto-resolve (YOLO) | `backend/src/oncall_agent/api/oncall_agent_trigger.py` + agent | Analyzes and executes remediations per `AI_MODE` |
| Remediation policy | `backend/src/oncall_agent/services/remediation_policy.py` | Allowlist + risk classification + policy gate + guarded executor (timeout/retries/audit/rollback) |
| K8s mutation choke point | `backend/src/oncall_agent/mcp_integrations/kubernetes_manusa_mcp.py` `execute_action` | Every cluster mutation is policy-checked here |
| Telegram | `backend/src/oncall_agent/services/telegram_notifier.py`, `api/routers/telegram.py` | Rich notifications + interactive approve/ack/resolve/escalate via webhook |
| Slack / PagerDuty | `backend/src/oncall_agent/services/slack_notifier.py`, `pagerduty_client.py` | Notifications to engineers |
| Frontend dashboard | `frontend/` (Next.js :3000) | Incident list + AI tabs + report download |

---

## 6. Troubleshooting (each = one known failure the code is hardened against)

| Symptom | Fix |
|---------|-----|
| Backend health shows `database: unhealthy` | Check `POSTGRES_URL` (or dockered postgres running); `/health` now returns fast instead of hanging |
| `Level ERROR [prometheus_client]` at startup | In the venv: `pip install prometheus-client` (already fixed in this repo’s runtime) |
| Control room shows "unreachable" | Start backend first, or set `WINORUNE_API_BASE` in `error-trigger-app/.env` |
| No Slack message | Set real `SLACK_WEBHOOK_URL` + `SLACK_ENABLED=true`, verify the channel the webhook posts to |
| Analysis fails with 401 | `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` invalid — swap to a valid key or fall back to LiteLLM |
| Login / CORS issues on :8001 | `api_server.py` sets `redirect_slashes=False` and CORS from `CORS_ORIGINS` (BUG-001 fixed) |

---

## 7. Docker compose (optional, for deployment)

```bash
cd WinORune
docker compose up -d --build
# nginx routes:  /  → frontend, /api → backend, /control → error-trigger-app
```

---

## 8. Remediation modes (manual vs autonomous)

Website B (http://localhost:3000/incidents) expands each incident to a
**Remediation Handling** panel backed by two REST endpoints:

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/incidents/{id}/remediation` | Read current `handling_mode`, status, assignee, policy audit, rollbacks |
| `POST` | `/api/v1/incidents/{id}/remediation/mode?mode=manual\|autonomous&user=<name>` | Switch mode (invalid mode → 422, unknown incident → 404) |

- **manual** acknowledges the incident and assigns it; it **never** executes remediation.
- **autonomous** requests a policy-gated agent run (same code path as the Telegram
  buttons). Every action passes through `remediation_policy.GuardedExecutor`:
  allowlist check → risk classification → approval/destructive gate → audit log → rollback registry.
- A mode switch to `autonomous` does not guarantee a fix: if the AI provider or MCP
  integration is unavailable, the run reports the failure and the incident is **not**
  marked resolved. Recovery is never asserted from an action's return value alone.

---

## Appendix A: Portable PostgreSQL (when Docker is unavailable)

If the Docker daemon is not running (or you lack admin rights), run the backend
against a standalone PostgreSQL 16 instance:

```powershell
# 1. Download the EnterpriseDB "binaries" zip (no installer/admin needed):
#    https://www.enterprisedb.com/download-postgresql-binaries
#    Extract to e.g. C:\pg\pgsql

$bin = 'C:\pg\pgsql\bin'
$data = 'C:\pg\data'

# 2. Create the data directory + cluster (password must match POSTGRES_PASSWORD in backend/.env.local)
& "$bin\initdb.exe" -D $data -U WinORune --auth=scram-sha-256 --pwfile=<(echo $env:POSTGRES_PASSWORD) -E UTF8

# 3. Start the server. NOTE: on some Windows builds `pg_ctl start` fails with
#    0xC0000142 (DLL init). Launching postgres.exe directly with a minimal PATH works:
$env:PATH = "$bin;$env:SystemRoot\System32;$env:SystemRoot"
Start-Process "$bin\postgres.exe" -ArgumentList '-D',$data,'-p','5432'

# 4. Create the database (the backend also auto-creates its tables on boot)
& "$bin\createdb.exe" -h 127.0.0.1 -U WinORune WinORune

# 5. Verify
& "$bin\psql.exe" -h 127.0.0.1 -U WinORune -d WinORune -c "select version();"
```

Then set `POSTGRES_HOST=localhost`, `POSTGRES_PORT=5432`,
`POSTGRES_USER=WinORune`, `POSTGRES_DB=WinORune`, `POSTGRES_PASSWORD=…` in
`backend/.env.local` (the backend composes `POSTGRES_URL` from these parts).
Confirm with `GET http://localhost:8000/health` → `"database": "healthy"`.

> Data persists in `$data` across backend restarts and `postgres.exe` restarts.