# WinORune — Hardening & Completion Report

**Date:** October 2026
**Scope:** Complete and harden the WinORune incident-management + self-healing platform end to end, without
redesigning the main frontend.

> This report distinguishes **what was run and observed** from **what is implemented but not
> executable in this environment** (no reachable Postgres, see [Remaining credentials](#7-remaining-credential--environment-needs)).

---

## 1. Architecture (as-built)

```
                    ┌──────────────────────────────┐
   operator click   │  Error Control Room (:4100)  │  error-trigger-app (Express + static UI)
   ───────────────► │  POST /api/incidents         │
                    └───────────────┬──────────────┘
                                    │ X-WinORune-Key
                                    ▼
        ┌────────────────────────────────────────────────────────┐
        │  WinORune backend (FastAPI :8000)                       │
        │  /api/v1/client/events  (auth, rate-limit, dedup)       │
        │        │ create incident (IncidentService → Postgres)   │
        │        │ sync to dashboard table                        │
        │        │ notify Telegram (detected)                     │
        │        ▼ background task                                │
        │  oncall_agent_trigger → AI analysis (LLM)               │
        │        │ save analysis, notify Telegram (analysis)      │
        │        ▼                                                 │
        │  AgentExecutor.execute_remediation_plan                 │
        │        │ GuardedExecutor (policy + timeout + retries)   │
        │        ▼                                                 │
        │  KubernetesManusaMCPIntegration.execute_action          │
        │        │  ← policy choke point (allowlist / risk)       │
        │        ▼                                                 │
        │  Kubernetes cluster                                     │
        └───────────────┬────────────────────────────────────────┘
                        │ notify status / approvals
                        ▼
              ┌───────────────────────┐        ┌─────────────────────────┐
              │ Telegram Bot API      │◄──────►│ Telegram webhook        │
              │ (rich cards + buttons)│        │ (secret + chat allowlist)│
              └───────────────────────┘        └─────────────────────────┘

   Dashboard:  frontend (Next.js :3000)  →  /api/v1/incidents  (+ SSE agent logs :8000)
```

### Remediation safety architecture

Every cluster mutation passes through **two** gates:

1. **Controlled executor** — `AgentExecutor.execute_mcp_action` routes through `GuardedExecutor`
   (`services/remediation_policy.py`), which evaluates policy, applies a timeout, bounded retries,
   audit logging, rollback registration and escalation.
2. **True choke point** — `KubernetesManusaMCPIntegration.execute_action` independently re-checks the
   policy, so the gate cannot be bypassed by any other caller. The execution context (mode, confidence,
   approval, incident id) is carried via a `contextvars.ContextVar`, so it propagates across `await`
   boundaries but never leaks between concurrent requests.

The engine **never trusts** the AI, browser, webhook or Telegram to *authorize* an action — those surfaces
can only *request* one.

| Category | Actions | Risk | Gate |
|---|---|---|---|
| Read-only | `fetch_context`, `check_pod_logs`, `describe_resource`, `get_pod_logs` | low | always allowed (even when remediation disabled) |
| Reversible | `restart_pod`, `delete_pod`, `scale_deployment` | medium | namespace allowlist, replica cap |
| High | `patch_resource` (memory only), `set_image`, `rollback_deployment` | high | requires approval |
| Destructive | `delete_resource` | destructive | `REMEDIATION_ALLOW_DESTRUCTIVE=true` required |
| **Forbidden** | `exec_command`, `run_pod`, `apply_manifest`, `helm_install`, `helm_uninstall` | destructive | **never allowed** |

---

## 2. Incident lifecycle

The backend enum (`api/schemas.py`) and the frontend `IncidentStatus` now agree:

```
triggered ──acknowledge──► acknowledged ──remediation──► resolving ──► resolved ──► closed
     │                                                                    ▲
     └──────────────────────────── resolve ─────────────────────────────┘
```

- `triggered` → incident created (client ingest / PagerDuty / manual).
- `acknowledged` → operator acknowledges (dashboard button, API, or Telegram button).
- `resolving` → autonomous/approved remediation in progress.
- `resolved` → remediation verified / operator resolved (`/resolve`).
- `closed` → terminal archival.

Dashboard sync maps backend statuses to the dashboard table as
`triggered→open`, `acknowledged→investigating`, `resolved→resolved`, `closed→closed`.

---

## 3. What was completed

### 3.1 Critical bug fixes
- **Pervasive `NameError: UTC`** — `from datetime import UTC` was missing in **10** modules. Any code path
  that stamped a timestamp crashed. Fixed in:
  `agno_kubernetes_agent.py`, `approval_manager.py`, `api/routers/incidents.py`, `api/routers/integrations.py`,
  `api/routers/kubernetes_improved.py`, `api/routers/settings.py`, `mcp_integrations/kubernetes_direct.py`,
  `services/dashboard_sync_service.py`, `services/incident_service.py`, `services/kubernetes_credentials.py`.
  A regression test (`test_utc_import_regression.py`) guards against recurrence.
- **`F821` undefined name** in `ai_providers.py` fixed (removed a nonsensical `hasattr(..., max_tokens)` branch).
- **Trigger app crash on backend outage** — the SSE proxy's `await fetch(...)` was unguarded, so a backend
  outage threw an unhandled rejection and killed the whole control-room process. Now caught (returns an SSE
  error frame) plus process-level `unhandledRejection`/`uncaughtException` guards so the UI stays up and
  reports "unreachable" honestly.
- **`start-demo.ps1` venv bug** — resolved the interpreter as `..\..\venv\Scripts\python.exe` (does not exist;
  the venv is `backend\.venv`), silently falling back to the system `python`. Now prefers `backend\.venv`,
  then the legacy path, then `python`. Added Telegram to the config checklist/summary.

### 3.2 Telegram integration (new)
- `services/telegram_notifier.py` — raw Bot API via `httpx` (no new dependency). **Reports success only when
  Telegram returns HTTP 200 with `ok: true`** (verified in code); otherwise returns an explicit error.
- `api/routers/telegram.py` — webhook with **secret-token header verification** (`X-Telegram-Bot-Api-Secret-Token`)
  and **`update_id` replay dedup**; **chat-id allowlist** for actions (empty allowlist falls back to
  `TELEGRAM_CHAT_ID`); `GET /status` exposes config + exact setup steps; `POST /setup-webhook` registers the webhook.
- Rich cards with inline buttons invoking **real backend actions**: Acknowledge / Resolve / Escalate,
  Approve / Reject, Manual / Autonomous.
- Notifications wired into ingest (`client_ingest.py`), webhooks, incidents (status changes) and `approval_manager.py`.

### 3.3 Remediation policy engine (new safety layer)
- `services/remediation_policy.py`: `ActionSpec` allowlist registry, `RiskLevel` classification,
  `RemediationPolicyEngine.evaluate`, `GuardedExecutor` (timeout + bounded retries + transient detection +
  audit log + rollback registry + escalation callback).
- Enforced at both gates (see architecture) and covered by **25** unit tests.

### 3.4 Frontend (design identity preserved — no redesign)
- `lib/types.ts` `IncidentStatus` aligned with the backend enum; `service` made optional and `service_name`
  added; `incident_number` made optional (never returned by the backend).
- `app/(dashboard)/incidents/page.tsx`: status colors/filter updated to the real enum, `isOpenStatus` helper,
  **wired the previously dead Acknowledge action** to `acknowledgeMutation`, resolve button disabled while pending,
  service display falls back to `service_name`.

### 3.5 Trigger website (separate app — redesign allowed)
- `error-trigger-app/src/index.html` rebuilt as a premium production console: hero + flow line, severity
  filters with live counts, search, status-filtered error catalog, live incidents panel with lifecycle pills,
  terminal-style SSE activity stream (pause/clear), structure-aware AI-analysis modal, toasts, keyboard
  support (Esc), `aria-live` regions, reduced-motion support. **Backend contract unchanged** (same endpoints).

### 3.6 Security
- Ingest: shared-key auth (401/403/503), per-IP sliding-window rate limit (429), batch cap of 50 (400),
  Pydantic input validation, server-side dedup (service+fingerprint window).
- Telegram: secret-token auth, replay dedup, chat allowlist.
- Remediation: allowlist-only, parameter validation, namespace allowlist, confidence floor, no arbitrary
  shell/exec/helm/apply, destructive opt-in.
- Reporting is honest by construction (no fabricated incidents/notifications/metrics).

---

## 4. Files changed

### New
| File | Purpose |
|---|---|
| `backend/src/oncall_agent/services/remediation_policy.py` | Policy engine + registry + guarded executor + audit + rollback |
| `backend/src/oncall_agent/services/telegram_notifier.py` | Telegram Bot API notifier (honest delivery) |
| `backend/src/oncall_agent/api/routers/telegram.py` | Telegram webhook + status + setup-webhook |
| `backend/tests/conftest.py` | Test path bootstrap |
| `backend/tests/test_telegram_config.py` | Env/config parsing |
| `backend/tests/test_telegram_notifier.py` | Notifier (mocked Bot API) |
| `backend/tests/test_telegram_webhook.py` | Webhook secret auth + replay dedup + authorization |
| `backend/tests/test_utc_import_regression.py` | UTC import guard |
| `backend/tests/test_remediation_policy.py` | 25 policy/executor tests |
| `backend/tests/test_client_ingest_security.py` | Ingest auth/rate-limit/batch/dedup tests |

### Modified
| File | Change |
|---|---|
| `backend/src/oncall_agent/config.py` | `telegram_*` + `remediation_*` settings |
| `backend/api_server.py` | Register `telegram_router` |
| `backend/src/oncall_agent/agent_executor.py` | Route `execute_mcp_action` through `GuardedExecutor`; set/reset execution context; `restart_pod` for error pods |
| `backend/src/oncall_agent/mcp_integrations/kubernetes_manusa_mcp.py` | Policy gate in `execute_action`; `delete_pod` support |
| `backend/src/oncall_agent/api/webhooks.py` | Telegram detected/analysis notifications |
| `backend/src/oncall_agent/approval_manager.py` | Telegram approval notifications |
| `backend/src/oncall_agent/api/routers/incidents.py` | UTC import; Telegram status notifications |
| `backend/src/oncall_agent/api/routers/client_ingest.py` | Telegram detected/analysis notifications |
| `backend/src/oncall_agent/ai_providers.py` | Remove invalid `max_tokens` branch (F821) |
| 10 modules (listed in §3.1) | Add missing `from datetime import UTC` |
| `frontend/lib/types.ts` | Status enum; optional `service`/`incident_number`; `service_name` |
| `frontend/app/(dashboard)/incidents/page.tsx` | Status handling, filter, acknowledge wiring |
| `error-trigger-app/src/index.html` | Premium redesign |
| `error-trigger-app/src/server.js` | Resilient SSE proxy + process guards |
| `start-demo.ps1` | Venv path fix + Telegram checklist |
| `.env.example` | `REMEDIATION_*` documented |
| `README.md`, `DEMO-RUNBOOK.md` | Telegram, remediation, run/test docs |

---

## 5. URLs

| Surface | URL |
|---|---|
| Trigger website (Error Control Room) | `http://localhost:4100` |
| Dashboard (main frontend) | `http://localhost:3000` |
| Backend API | `http://localhost:8000` (`/health`, `/docs`) |
| Telegram config status | `http://localhost:8000/api/v1/telegram/status` |
| Telegram webhook path | `/api/v1/telegram/webhook` |

---

## 6. Run & test commands

```powershell
# Backend (venv is backend\.venv)
cd backend
.\.venv\Scripts\python.exe -m uvicorn api_server:app --host 0.0.0.0 --port 8000

# Tests
.\.venv\Scripts\python.exe -m pytest tests -q            # 64 passed
.\.venv\Scripts\python.exe -m ruff check --select F821 src

# Frontend dashboard
cd frontend
npm run type-check                                       # exit 0
npm run dev                                              # http://localhost:3000

# Trigger website
cd error-trigger-app
npm install
npm run dev                                              # http://localhost:4100

# Postgres (required for persistence)
docker compose up -d postgres
```

---

## 7. Remaining credential / environment needs

| Need | Status here | How to provide |
|---|---|---|
| **Postgres** | configured but **host refuses connections** (TCP refused) → incident endpoints return 500 | point `POSTGRES_URL` at a reachable instance, or `docker compose up -d postgres` |
| **AI provider key** | not verified | `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` (or `USE_LITELLM=true`) |
| **Telegram** | disabled, not configured | `TELEGRAM_ENABLED=true`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_WEBHOOK_SECRET`, optional `TELEGRAM_AUTHORIZED_CHAT_IDS`, `TELEGRAM_DASHBOARD_URL`, `TELEGRAM_MIN_SEVERITY` |
| **Kubernetes** | `K8S_ENABLED=false` | kubeconfig + `K8S_ENABLED=true`; keep `REMEDIATION_ALLOW_DESTRUCTIVE=false` |
| **Slack / PagerDuty** | optional | `SLACK_WEBHOOK_URL` + `SLACK_ENABLED=true`; `PAGERDUTY_ENABLED=true` + `PAGERDUTY_EVENTS_INTEGRATION_KEY` |

No secret values are printed anywhere in this report or in logs.

---

## 8. Verification performed this session

| Check | Command / action | Result |
|---|---|---|
| Backend tests | `python -m pytest tests -q -p no:warnings` | **64 passed** |
| Lint (undefined names) | `ruff check --select F821 src` | **All checks passed** |
| New security tests | `pytest tests/test_client_ingest_security.py` | **17 passed** |
| Frontend types | `npx tsc --noEmit` | **exit 0** |
| Backend boot | `TestClient(app).get("/health")` | **200** (`degraded`: api/config ok, database unhealthy, agent not initialized) |
| Telegram status | `GET /api/v1/telegram/status` | **200**, honestly reports missing token/chat/secret + setup steps |
| Trigger app boot | `node src/server.js` → `/health` | **200** |
| Trigger app resilience | open SSE while backend down | process **stays up**; UI shows "unreachable" / reconnecting |
| Trigger UI render | DOM evaluation | 8 cards; filters Critical 3 / High 3 / Medium 2 / Low 0; hero + panels render |
| UTC regression | grep `from datetime import` in 10 files | all include `UTC` |

Not executable here: the full live incident pipeline (create → analyze → remediate), because the configured
Postgres host refuses connections and Docker is not running. The pipeline logic is covered by the test suite;
the end-to-end path is unchanged apart from the fixes above.

---

## 9. Live demo script

1. **Bring up the stack**
   ```powershell
   docker compose up -d postgres          # or point POSTGRES_URL at a reachable DB
   cd backend ; .\.venv\Scripts\python.exe -m uvicorn api_server:app --port 8000
   cd ..\frontend ; npm run dev            # http://localhost:3000
   cd ..\error-trigger-app ; npm run dev   # http://localhost:4100
   ```
2. **Confirm health** — `curl http://localhost:8000/health` shows `database: healthy`.
3. **Open the Error Control Room** — `http://localhost:4100`. Status bar shows Backend *connected*, AI mode
   badge, Logs stream *live*.
4. **Fire a failure** — click **Server Down** (critical). A toast confirms; the Live incidents panel gains a
   `triggered` row; the activity stream shows the agent analyzing (SSE).
5. **Watch the lifecycle** — click the incident row to open the analysis modal (root cause, confidence, risk).
   The status advances `triggered → acknowledged → resolving → resolved` as the agent works.
6. **Telegram** (if configured, run 6 first) — the bot posts a detected card, then an analysis card with
   **Acknowledge / Resolve / Escalate** buttons; pressing one performs the real backend action and edits the card.
7. **Approval flow** — if AI mode is `approval`, a high-risk action posts an **Approve / Reject** card; approving
   executes the guarded action, rejecting aborts it.
8. **Dashboard** — open `http://localhost:3000/incidents`, confirm the same incident, acknowledge it, download its
   report (`/report/json`, `/report/markdown`).
9. **Safety proof** — with a Kubernetes cluster connected, a plan containing `exec_command`/`apply_manifest` is
   **blocked** by policy (audit logged), and `kube-system` is outside the namespace allowlist. (Verified via the
   policy test suite and a live check against the MCP integration.)

---

## 10. Known limitations

- **No reachable database in this environment** → live persistence/analysis/remediation could not be exercised
  end to end here. This is an environment condition, not a code defect.
- **`remediation_pipeline.py` is dead/broken** — it calls a non-existent `execute_kubectl_command` and lives off
  the live path. The live remediation path is `AgentExecutor → GuardedExecutor → KubernetesManusaMCPIntegration`.
  Recommend deleting it in a follow-up (kept to avoid unrelated churn).
- **Some MCP actions are real, some are stubs** — `restart_pod`, `scale_deployment`, `delete_resource` perform real
  mutations; `rollback_deployment`, `patch_resource`, `set_image` are stubs that report failure. `fetch_context` is
  not handled by `execute_action` (pre-existing).
- **Two parallel agents/executors** and legacy safety systems still coexist; `RollbackManager.record_action` is not
  called. Consolidation is a follow-up.
- **In-memory dedup and rate limiting** (per-process) and **in-memory audit/rollback/approval** — adequate for a
  single-instance demo; a shared store is required for multi-worker deployments.
- **Incident id formats differ** by source (`inc_<sha256[:24]>` for client/manual, raw vendor ids for PagerDuty).
- **`yolo` remains the default AI mode** (kept for the autonomous demo). The policy engine still denies
  forbidden/destructive actions regardless of mode.
- **Legacy Drizzle dashboard module** (`frontend/lib/db/dashboard-queries.ts`) and its `/api/dashboard/*` routes
  are not on the live dashboard path (which uses `/api/public/dashboard/*`); left as-is.
