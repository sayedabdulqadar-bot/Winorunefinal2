"""Normalized alert ingestion, deduplication and correlation.

See package docs. This module provides a small "Keep-inspired" alert core on
top of the existing WinORune incident store.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Optional

import asyncpg
from pydantic import BaseModel, Field

from src.oncall_agent.api.schemas import Incident, IncidentStatus, Severity
from src.oncall_agent.config import get_config
from src.oncall_agent.utils import get_logger

logger = get_logger(__name__)
config = get_config()

_SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
_AGGREGATE = {0: "low", 1: "medium", 2: "high", 3: "critical"}

CORRELATION_WINDOW_MINUTES = int(os.getenv("ALERT_CORRELATION_WINDOW_MINUTES", "15"))
DEDUP_WINDOW_MINUTES = int(os.getenv("ALERT_DEDUP_WINDOW_MINUTES", "30"))


def _now() -> datetime:
    return datetime.now(UTC)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _coerce_severity(value: Any) -> str:
    v = (str(value) if value is not None else "warning").lower().strip()
    if v in ("critical", "fatal", "emergency"):
        return "critical"
    if v in ("error",):
        return "high"
    if v in ("warning", "warn"):
        return "medium"
    if v in ("info", "informational", "none", "ok", "resolved"):
        return "low"
    if v in _SEVERITY_RANK:
        return v
    return "medium"


_SEVERITY_TO_ENUM = {
    "low": Severity.LOW,
    "medium": Severity.MEDIUM,
    "high": Severity.HIGH,
    "critical": Severity.CRITICAL,
}


class NormalizedAlert(BaseModel):
    provider: str = Field(..., description="Provider name")
    external_id: Optional[str] = Field(None, description="Provider idempotency key")
    title: str = Field(..., min_length=1, max_length=300)
    description: str = Field("", max_length=10000)
    severity: str = "medium"
    service: str = "default"
    environment: str = "production"
    labels: dict[str, Any] = Field(default_factory=dict)
    fingerprint: Optional[str] = Field(None, max_length=80)
    started_at: Optional[str] = None
    resolved_at: Optional[str] = None
    payload: dict[str, Any] = Field(default_factory=dict)

    def normalized_severity(self) -> str:
        return _coerce_severity(self.severity)

    def compute_fingerprint(self) -> str:
        if self.fingerprint:
            return self.fingerprint[:80]
        base = f"{self.provider}:{self.service}:{self.environment}:{self.title}"
        return _sha256(base)


class IngestResult(BaseModel):
    ok: bool = True
    alert_id: str
    incident_id: str | None = None
    duplicate: bool = False
    correlated: bool = False
    correlation_reason: str | None = None
    message: str = ""
    provider: str = "generic"


class BaseAlertProvider:
    name: str = "generic"

    def verify(self, *, headers: dict[str, str], secret: str | None) -> bool:
        if not secret:
            return True
        provided = headers.get("x-winorune-key") or headers.get("x-api-key")
        return provided == secret

    def parse(self, raw: dict[str, Any]) -> list[NormalizedAlert]:
        raise NotImplementedError


class GenericAlertProvider(BaseAlertProvider):
    name = "generic"

    def parse(self, raw: dict[str, Any]) -> list[NormalizedAlert]:
        candidates: list[dict[str, Any]] = []
        if isinstance(raw.get("alerts"), list):
            candidates = [a for a in raw["alerts"] if isinstance(a, dict)]
        else:
            candidates = [raw]

        out: list[NormalizedAlert] = []
        for a in candidates:
            source = str(a.get("source") or raw.get("source") or "generic")
            out.append(
                NormalizedAlert(
                    provider=a.get("provider") or source,
                    external_id=a.get("external_id") or a.get("id") or a.get("alert_id"),
                    title=a.get("title") or a.get("name") or a.get("message") or "Untitled alert",
                    description=a.get("description") or a.get("details") or "",
                    severity=a.get("severity") or a.get("level") or "medium",
                    service=a.get("service") or a.get("service_name") or a.get("app") or "default",
                    environment=a.get("environment") or a.get("env") or "production",
                    labels=a.get("labels") if isinstance(a.get("labels"), dict) else {},
                    fingerprint=a.get("fingerprint"),
                    started_at=a.get("started_at") or a.get("startsAt"),
                    resolved_at=a.get("resolved_at") or a.get("endsAt"),
                    payload=a,
                )
            )
        return out


class PrometheusAlertmanagerProvider(BaseAlertProvider):
    name = "prometheus"

    def parse(self, raw: dict[str, Any]) -> list[NormalizedAlert]:
        alerts = raw.get("alerts")
        if not isinstance(alerts, list):
            return GenericAlertProvider().parse(raw)

        out: list[NormalizedAlert] = []
        for a in alerts:
            if not isinstance(a, dict):
                continue
            labels = a.get("labels") if isinstance(a.get("labels"), dict) else {}
            annotations = a.get("annotations") if isinstance(a.get("annotations"), dict) else {}
            status = str(a.get("status", "firing")).lower()
            if status == "resolved":
                continue
            alertname = labels.get("alertname") or labels.get("alert") or "PrometheusAlert"
            service = (
                labels.get("service")
                or labels.get("job")
                or labels.get("instance")
                or "default"
            )
            severity = labels.get("severity") or annotations.get("severity") or "warning"
            title = annotations.get("summary") or annotations.get("title") or alertname
            description = annotations.get("description") or annotations.get("message") or ""
            desc_parts = [description] if description else []
            if a.get("generatorURL"):
                desc_parts.append(f"generator: {a['generatorURL']}")
            external_id = a.get("fingerprint") or labels.get("fingerprint")
            out.append(
                NormalizedAlert(
                    provider=self.name,
                    external_id=external_id,
                    title=str(title)[:300],
                    description="\n".join(desc_parts)[:10000],
                    severity=severity,
                    service=str(service)[:100],
                    environment=labels.get("environment") or labels.get("env") or "production",
                    labels=labels,
                    fingerprint=external_id,
                    started_at=a.get("startsAt"),
                    resolved_at=a.get("endsAt"),
                    payload=a,
                )
            )
        return out


PROVIDERS: dict[str, BaseAlertProvider] = {
    "generic": GenericAlertProvider(),
    "generic_webhook": GenericAlertProvider(),
    "prometheus": PrometheusAlertmanagerProvider(),
    "alertmanager": PrometheusAlertmanagerProvider(),
}


def get_provider(name: str | None) -> BaseAlertProvider:
    key = (name or "generic").lower().strip()
    return PROVIDERS.get(key, GenericAlertProvider())


def _severity_enum(sev: str) -> Severity:
    return _SEVERITY_TO_ENUM.get(_coerce_severity(sev), Severity.MEDIUM)


class AlertService:
    @staticmethod
    async def ensure_tables() -> None:
        from src.oncall_agent.services.incident_service import get_pool

        await get_pool()

    @staticmethod
    async def _fetch_open_correlated_incident(conn: asyncpg.Connection, service: str, environment: str, window_start: datetime):
        return await conn.fetchrow(
            """
            SELECT id, title, severity, status, metadata
            FROM incidents
            WHERE service_name = $1
              AND status IN ('triggered','acknowledged')
              AND created_at >= $2
              AND (metadata->>'environment' IS NULL OR metadata->>'environment' = $3)
            ORDER BY created_at DESC
            LIMIT 1
            """,
            service,
            window_start,
            environment,
        )

    @staticmethod
    async def _max_severity(current: str, incoming: str) -> str:
        a = _SEVERITY_RANK.get(_coerce_severity(current), 1)
        b = _SEVERITY_RANK.get(_coerce_severity(incoming), 1)
        return _AGGREGATE[max(a, b)]

    @staticmethod
    async def ingest(alert: NormalizedAlert, *, actor: str = "alert-ingestion") -> IngestResult:
        from src.oncall_agent.services.incident_service import get_pool, IncidentService
        from src.oncall_agent.services.dashboard_sync_service import sync_incident_to_dashboard

        pool = await get_pool()
        fingerprint = alert.compute_fingerprint()
        severity = alert.normalized_severity()
        env = alert.environment or "production"
        received = _now()

        try:
            created_at = (
                datetime.fromisoformat(alert.started_at.replace("Z", "+00:00"))
                if alert.started_at
                else None
            )
        except (ValueError, AttributeError):
            created_at = None
        created_at = created_at or received

        async with pool.acquire() as conn:
            async with conn.transaction():
                # dedup 1: exact (provider, external_id)
                existing_row = None
                if alert.external_id:
                    existing_row = await conn.fetchrow(
                        """
                        SELECT id, incident_id, fingerprint, created_at
                        FROM alerts
                        WHERE provider = $1 AND external_id = $2
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        alert.provider,
                        alert.external_id,
                    )

                # dedup 2: same fingerprint within window
                window_start = received - timedelta(minutes=DEDUP_WINDOW_MINUTES)
                if existing_row is None and fingerprint:
                    existing_row = await conn.fetchrow(
                        """
                        SELECT id, incident_id, fingerprint, created_at
                        FROM alerts
                        WHERE fingerprint = $1 AND created_at >= $2
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        fingerprint,
                        window_start,
                    )

                if existing_row is not None:
                    incident_id = existing_row["incident_id"]
                    alert_id = f"alt_{_sha256(f'{alert.provider}:{alert.external_id or fingerprint}:{received.isoformat()}')}"
                    await conn.execute(
                        """
                        INSERT INTO alerts (
                            id, provider, external_id, fingerprint, title, description,
                            severity, status, service_name, environment, labels, payload,
                            incident_id, is_duplicate, correlation_reason, received_at, created_at
                        ) VALUES ($1,$2,$3,$4,$5,$6,$7,'duplicate',$8,$9,$10::jsonb,$11::jsonb,$12,TRUE,$13,$14,$15)
                        """,
                        alert_id,
                        alert.provider,
                        alert.external_id,
                        fingerprint,
                        alert.title,
                        alert.description,
                        severity,
                        alert.service,
                        env,
                        __import__("json").dumps(alert.labels or {}),
                        __import__("json").dumps(alert.payload or {}),
                        incident_id,
                        "duplicate of an alert already processed within the dedup window",
                        received,
                        received,
                    )
                    await conn.execute(
                        """
                        INSERT INTO audit_log (incident_id, alert_id, action, actor, details, created_at)
                        VALUES ($1,$2,'alert_duplicate',$3,$4::jsonb,$5)
                        """,
                        incident_id,
                        alert_id,
                        actor,
                        __import__("json").dumps({"provider": alert.provider, "fingerprint": fingerprint}),
                        received,
                    )
                    return IngestResult(
                        ok=True,
                        alert_id=alert_id,
                        incident_id=incident_id,
                        duplicate=True,
                        message="Duplicate alert - existing incident reused.",
                        provider=alert.provider,
                    )

                # new alert: correlate or create incident
                corr_window_start = received - timedelta(minutes=CORRELATION_WINDOW_MINUTES)
                open_incident = await AlertService._fetch_open_correlated_incident(
                    conn, alert.service, env, corr_window_start
                )

                correlated = False
                correlation_reason: str | None = None
                incident_id: str | None = None

                if open_incident is not None:
                    incident_id = open_incident["id"]
                    correlated = True
                    correlation_reason = (
                        f"service '{alert.service}' + environment '{env}' within "
                        f"{CORRELATION_WINDOW_MINUTES} minute correlation window"
                    )
                    current_sev = str(open_incident["severity"])
                    new_sev = await AlertService._max_severity(current_sev, severity)
                    escalated = new_sev != _coerce_severity(current_sev)
                    metadata = open_incident["metadata"]
                    if not isinstance(metadata, dict):
                        try:
                            metadata = json.loads(metadata or "{}")
                        except Exception:
                            metadata = {}
                    metadata = metadata or {}
                    metadata.setdefault("environment", env)
                    metadata["last_alert_at"] = received.isoformat()
                    metadata["correlated_alert_count"] = int(metadata.get("correlated_alert_count", 0)) + 1

                    if escalated:
                        await conn.execute(
                            """
                            UPDATE incidents
                            SET severity = $1, metadata = $2::jsonb, updated_at = $3
                            WHERE id = $4
                            """,
                            new_sev,
                            json.dumps(metadata),
                            received,
                            incident_id,
                        )
                    else:
                        await conn.execute(
                            """
                            UPDATE incidents SET metadata = $1::jsonb, updated_at = $2 WHERE id = $3
                            """,
                            json.dumps(metadata),
                            received,
                            incident_id,
                        )

                    timeline_row = await conn.fetchval(
                        "SELECT timeline FROM incidents WHERE id = $1", incident_id
                    )
                    timeline = []
                    if timeline_row:
                        timeline = (
                            timeline_row
                            if isinstance(timeline_row, list)
                            else json.loads(timeline_row or "[]")
                        )
                    timeline.append(
                        {
                            "event": "alert_correlated",
                            "timestamp": received.isoformat(),
                            "user": actor,
                            "description": (
                                f"Alert '{alert.title}' ({severity}) correlated into this incident: "
                                + correlation_reason
                            ),
                        }
                    )
                    await conn.execute(
                        "UPDATE incidents SET timeline = $1::jsonb WHERE id = $2",
                        json.dumps(timeline),
                        incident_id,
                    )
                    logger.info(f"Correlated alert '{alert.title}' into incident {incident_id}")
                else:
                    inc_severity = _severity_enum(severity)
                    incident_id = f"inc_{_sha256(f'{alert.service}:{alert.title}:{received.isoformat()}')}"
                    incident_obj = Incident(
                        id=incident_id,
                        title=f"[{alert.service}] {alert.title}".strip()[:200],
                        description=alert.description or alert.title,
                        severity=inc_severity,
                        status=IncidentStatus.TRIGGERED,
                        service_name=alert.service,
                        alert_source=f"alert:{alert.provider}",
                        metadata={
                            "source": f"alert:{alert.provider}",
                            "environment": env,
                            "labels": alert.labels or {},
                            "first_seen": received.isoformat(),
                            "last_seen": received.isoformat(),
                            "correlated_alert_count": 1,
                        },
                        created_at=created_at,
                    )
                    await IncidentService.create(incident_obj)
                    correlation_reason = "new incident created (no open correlated incident in window)"
                    try:
                        await sync_incident_to_dashboard(
                            source_id=incident_id,
                            title=incident_obj.title,
                            description=incident_obj.description,
                            severity=severity,
                            status="triggered",
                            source=f"alert:{alert.provider}",
                            user_id=None,
                            metadata=incident_obj.metadata,
                        )
                    except Exception as sync_err:
                        logger.warning(f"Dashboard sync failed: {sync_err}")

                alert_id = f"alt_{_sha256(f'{alert.provider}:{alert.external_id or fingerprint}:{received.isoformat()}')}"
                await conn.execute(
                    """
                    INSERT INTO alerts (
                        id, provider, external_id, fingerprint, title, description,
                        severity, status, service_name, environment, labels, payload,
                        incident_id, is_duplicate, correlation_reason, received_at, created_at
                    ) VALUES ($1,$2,$3,$4,$5,$6,$7,'active',$8,$9,$10::jsonb,$11::jsonb,$12,FALSE,$13,$14,$15)
                    """,
                    alert_id,
                    alert.provider,
                    alert.external_id,
                    fingerprint,
                    alert.title,
                    alert.description,
                    severity,
                    alert.service,
                    env,
                    json.dumps(alert.labels or {}),
                    json.dumps(alert.payload or {}),
                    incident_id,
                    correlation_reason,
                    received,
                    created_at,
                )

                await conn.execute(
                    """
                    INSERT INTO audit_log (incident_id, alert_id, action, actor, details, created_at)
                    VALUES ($1,$2,$3,$4,$5::jsonb,$6)
                    """,
                    incident_id,
                    alert_id,
                    "alert_correlated" if correlated else "incident_created",
                    actor,
                    json.dumps(
                        {
                            "provider": alert.provider,
                            "fingerprint": fingerprint,
                            "service": alert.service,
                            "environment": env,
                            "correlation_reason": correlation_reason,
                        }
                    ),
                    received,
                )

                # Telegram notification (best effort)
                try:
                    from src.oncall_agent.services.telegram_notifier import get_telegram_notifier

                    await get_telegram_notifier().notify_incident_detected(
                        incident_id=incident_id,
                        title=f"[{alert.service}] {alert.title}",
                        severity=severity,
                        description=alert.description or alert.title,
                        service=alert.service,
                        source=f"alert:{alert.provider}",
                        created_at=created_at,
                        status="triggered",
                    )
                except Exception as tg_err:
                    logger.warning(f"Telegram notification failed: {tg_err}")

        return IngestResult(
            ok=True,
            alert_id=alert_id,
            incident_id=incident_id,
            duplicate=False,
            correlated=correlated,
            correlation_reason=correlation_reason,
            message=(
                "Alert correlated into existing incident."
                if correlated
                else "New incident created."
            ),
            provider=alert.provider,
        )



async def list_alerts(
    *,
    provider: str | None = None,
    service: str | None = None,
    incident_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    from src.oncall_agent.services.incident_service import get_pool

    pool = await get_pool()
    clauses = []
    args: list[Any] = []
    idx = 1
    if provider:
        clauses.append(f"provider = ${idx}")
        args.append(provider)
        idx += 1
    if service:
        clauses.append(f"service_name = ${idx}")
        args.append(service)
        idx += 1
    if incident_id:
        clauses.append(f"incident_id = ${idx}")
        args.append(incident_id)
        idx += 1
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    args.extend([limit, offset])
    q = f"""
        SELECT id, provider, external_id, fingerprint, title, description, severity, status,
               service_name, environment, labels, incident_id, is_duplicate,
               correlation_reason, received_at, created_at
        FROM alerts {where}
        ORDER BY received_at DESC
        LIMIT ${idx} OFFSET ${idx + 1}
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(q, *args)
    return [dict(r) for r in rows]


async def get_alert(alert_id: str) -> dict[str, Any] | None:
    from src.oncall_agent.services.incident_service import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, provider, external_id, fingerprint, title, description, severity, status,
                   service_name, environment, labels, payload, incident_id, is_duplicate,
                   correlation_reason, received_at, created_at
            FROM alerts WHERE id = $1
            """,
            alert_id,
        )
    return dict(row) if row else None


async def list_audit(incident_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    from src.oncall_agent.services.incident_service import get_pool

    pool = await get_pool()
    args: list[Any] = []
    where = ""
    if incident_id:
        where = "WHERE incident_id = $1"
        args.append(incident_id)
    args.append(limit)
    q = f"""
        SELECT id, incident_id, alert_id, action, actor, details, created_at
        FROM audit_log {where}
        ORDER BY created_at DESC
        LIMIT ${len(args)}
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(q, *args)
    return [dict(r) for r in rows]
