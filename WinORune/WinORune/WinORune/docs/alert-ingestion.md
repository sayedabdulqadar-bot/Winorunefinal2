# Alert Ingestion, Deduplication & Correlation

WinORune now includes a normalized, persisted alert-processing core that feeds
the existing incident system. It is designed to be extended with new provider
adapters (Prometheus/Alertmanager ship today) without rewriting the core.

## Normalized alert schema

Fields persisted in the `alerts` table:

| Field | Type | Notes |
|---|---|---|
| `id` | text | internal id `alt_*` |
| `provider` | text | `generic`, `prometheus`, `alertmanager`, ... |
| `external_id` | text | provider-side idempotency key (nullable) |
| `fingerprint` | text | stable hash used for dedup/correlation |
| `title`, `description` | text | |
| `severity` | text | `low` / `medium` / `high` / `critical` |
| `status` | text | `active` or `duplicate` |
| `service_name` | text | affected service |
| `environment` | text | default `production` |
| `labels` | jsonb | provider labels |
| `payload` | jsonb | raw provider payload (for evidence) |
| `incident_id` | text (FK) | linked incident |
| `is_duplicate` | bool | |
| `correlation_reason` | text | why the alert was grouped or deduped |
| `received_at`, `created_at` | timestamptz | |

## Endpoints

All under `/api/v1` (auth via shared ingest key: `X-WinORune-Key` or
`?key=`, reusing the `WINORUNE_CLIENT_INGEST_KEY` configuration):

- `POST /alerts/ingest?provider=generic` — ingest a normalized JSON alert.
- `POST /alerts/webhook/{provider}` — provider-specific webhook (e.g.
  `/alerts/webhook/prometheus` for Alertmanager).
- `GET /alerts/list?provider=&service=&incident_id=` — persisted alert history.
- `GET /alerts/detail/{alert_id}` — single alert with raw payload.
- `GET /alerts/audit?incident_id=` — audit trail for correlation decisions.

## Deduplication

1. Exact `(provider, external_id)` match inside or before the request → duplicate.
2. Same `fingerprint` within `ALERT_DEDUP_WINDOW_MINUTES` (default 30) → duplicate.

Duplicates are persisted as `status='duplicate'` markers linked to the existing
incident; **no new incident is created** and the incident is not modified.

## Correlation rules (explicit, configurable)

Within `ALERT_CORRELATION_WINDOW_MINUTES` (default 15), an incoming alert is
correlated into an existing open incident (`triggered` / `acknowledged`) only
when **all** of the following hold:

- same `service_name`
- same `environment`

Severity is escalated to the higher of the two. The alert is appended to the
incident timeline (`alert_correlated`), the `correlated_alert_count` metadata
counter is incremented, `last_alert_at` is recorded, and the reason is written
to `correlation_reason` and the `audit_log` table. Unrelated alerts (different
service or environment) always create a new incident — no cross-service merging.

## Audit

Every ingestion decision (new incident, correlation, or duplicate) writes a row
to `audit_log` with `action`, `actor`, `incident_id`, `alert_id`, `details`
(fingerprint, service, environment, correlation reason) and timestamp. These
survive application restarts (PostgreSQL-backed).

## Extension

Add a new adapter by subclassing `BaseAlertProvider` in
`services/alert_ingestion.py` and registering it in the `PROVIDERS` dict. No
core changes are required. Set `name` and implement `parse(raw) -> list[NormalizedAlert]`.

## Disabled/missing services

- Telegram delivery is still gated by `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`
  and reports `enabled:false` honestly when unset (no fake delivery).
- AI investigation reuses the existing provider; invalid credentials surface as
  `no_result` / `failed` analysis records (never `pending`).
