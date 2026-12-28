# WinORune Test App

A deliberately fragile web app used to demo and test WinORune's on-call loop
end to end:

```
error in test-app
        │  (1) PagerDuty Events API v2 /v2/enqueue
        ▼
  PagerDuty (real account)  ──or──  local mock (src/mock-pd.js)
        │  (2) Webhook V3  incident.triggered
        ▼
  WinORune API  /webhook/pagerduty
        │  (3) incident created → AI analysis → Slack notification →
        │      approval/YOLO remediation against the cluster
        ▼
  dashboard shows the error, the cause, and the fix
```

## What's inside

| File | Purpose |
|------|---------|
| `src/index.js` | The test web app: normal routes + `/boom` error injection |
| `src/pagerduty.js` | PagerDuty Events API v2 client (trigger / resolve) |
| `src/mock-pd.js` | Local mock PagerDuty — no account needed for local demos |
| `public/index.html` | Small dashboard: trigger errors / view what was sent |

## Quick start (local, no PagerDuty account)

```bash
cd test-app
npm install
cp .env.example .env
npm run mock-pd          # terminal 1 — mock PagerDuty on :9099
npm run dev              # terminal 2 — the test app on :4000
```

Edit `.env` so the test app talks to the mock:

```
PD_ROUTING_KEY=anything
PD_EVENTS_URL=http://localhost:9099/v2/enqueue
```

Backend must be running on :8000 (default `WINORUNE_WEBHOOK_URL`). Then:

1. Open `http://localhost:4000`
2. Click **Server Down** or **Database Timeout**
3. Watch the mock forward `incident.triggered` → WinORune
4. The incident appears in the WinORune dashboard (`/incidents`), AI analysis
   runs, and the analysis is posted to Slack if Slack is configured
5. Click **Resolve last incident** on the test-app dashboard, or resolve in WinORune

## Mode A — real PagerDuty connection

To receive real alerts and have PagerDuty page on-call engineers:

### 1. Create the integration (routing key)

1. In PagerDuty, create a **Service** for your app (e.g. `test-app-prod`)
2. Under the service, **Integrations → Add Integration → Events API v2**
3. Copy the 32-character **Integration Key** — this is the routing key
4. Set it on the test app:

   ```
   PD_ROUTING_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   PD_EVENTS_URL=https://events.pagerduty.com/v2/enqueue
   ```

5. Restart `npm run dev`. Errors in the test app now create real PagerDuty
   incidents that escalate per the service's escalation policy.

### 2. Point PagerDuty's webhook at WinORune

WinORune learns about incidents from PagerDuty Webhook V3:

1. PagerDuty → **Integrations → Webhooks** → **Webhook V3**
2. Payload URL: `https://<your-api-host>/webhook/pagerduty`
3. Copy the **Shared Secret** → set `PAGERDUTY_WEBHOOK_SECRET` on the backend
   (the API verifies the `x-pagerduty-signature` header — see
   `backend/src/oncall_agent/api/webhooks.py:79`)
4. Select the **incident.triggered / incident.acknowledged / incident.resolved**
   event subscriptions for the service(s)

For a locally-running backend use a tunnel so PagerDuty can reach it:

```bash
cloudflared tunnel --url http://localhost:8000     # or: ngrok http 8000
```

Point the webhook at the generated `https://...` URL. Do **not** append
`/webhook/pagerduty` after a path prefix the tunnel already forwards.

### 3. Backend env (WinORune side)

```env
# test-app → PagerDuty → WinORune
PAGERDUTY_ENABLED=true
PAGERDUTY_EVENTS_INTEGRATION_KEY=<routing key from step 1>

# webhook verification (must match the webhook subscription shared secret)
PAGERDUTY_WEBHOOK_SECRET=<shared secret>

# AI acknowledge/resolve back into PagerDuty (rest API)
PAGERDUTY_API_KEY=<PD API token>
PAGERDUTY_USER_EMAIL=<on-call user email, e.g. oncall@yourdomain.com>

# developer notifications on the analysis
SLACK_ENABLED=true
SLACK_BOT_TOKEN=xoxb-<bot token>
SLACK_CHANNEL_ID=C<...>        # or leave blank + use SLACK_WEBHOOK_URL
SLACK_CHANNEL=#oncall
```

With a bot token the analysis is posted as a thread reply under the PagerDuty
notification message (`backend/src/oncall_agent/services/slack_notifier.py`).

## AI automation (analyze + fix)

- **Analysis is automatic**: every triggered incident gets analyzed
  (what happened / what to do) and the result is shown in the dashboard, in
  the agent logs, and in Slack.
- **Fix mode is controlled in the AI Agents page (`/ai-control`)**:
  - **Plan** — AI proposes, human decides
  - **Approval** — AI acts only after an engineer approves
  - **YOLO** — AI executes remediation automatically (this is the
    "button for AI to rectify itself")
- Actual remediation (restart pod, scale deployment, ...) runs through the
  Kubernetes integration and the agent executor
  (`backend/src/oncall_agent/api/routers/incidents.py:303`). The test app is
  business logic; its hosting should be on the cluster WinORune is connected to.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `PD_ROUTING_KEY is not set` | set the key, or use mock mode (`PD_EVENTS_URL=http://localhost:9099/v2/enqueue`) |
| Mock forwards but WinORune shows nothing | backend not running / different port — check `WINORUNE_WEBHOOK_URL` and backend log |
| `401 Invalid signature` | `PAGERDUTY_WEBHOOK_SECRET` on the backend doesn't match the webhook subscription secret |
| Incident created but no AI analysis | agent disabled — enable the agent toggle in `/ai-control`, check `PAGERDUTY_ENABLED` |