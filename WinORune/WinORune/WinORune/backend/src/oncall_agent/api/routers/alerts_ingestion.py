"""Normalized alert ingestion API.

Provides authenticated, validated webhook/API ingestion of alerts. Supports
multiple providers (generic webhook, Prometheus/Alertmanager) via the provider
adapter architecture in :mod:`src.oncall_agent.services.alert_ingestion`.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query, Request
from pydantic import BaseModel

from ...config import get_config
from ...services.alert_ingestion import (
    IngestResult,
    NormalizedAlert,
    get_provider,
    AlertService,
    list_alerts as list_normalized_alerts,
    get_alert as get_normalized_alert,
    list_audit as list_audit_log,
)
from ...utils import get_logger

logger = get_logger(__name__)
config = get_config()

router = APIRouter(prefix="/alerts", tags=["alert-ingestion"])

# In-memory per-IP rate limit (mirrors client_ingest demo pattern).
_rate_hits: defaultdict[str, deque] = defaultdict(deque)
_RATE_WINDOW = 60


def _rate_limit(ip: str) -> None:
    limit = getattr(config, "webhook_rate_limit", 0) or 0
    if limit <= 0:
        return
    now = time.time()
    hits = _rate_hits[ip]
    while hits and now - hits[0] >= _RATE_WINDOW:
        hits.popleft()
    if len(hits) >= limit:
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    hits.append(now)


def _authenticate(x_winorune_key: str | None, x_api_key: str | None, key: str | None) -> str:
    from .client_ingest import _authenticate as _client_auth

    return _client_auth(x_winorune_key, x_api_key, key)


class IngestResponse(BaseModel):
    ok: bool = True
    alert_id: str
    incident_id: str | None = None
    duplicate: bool = False
    correlated: bool = False
    correlation_reason: str | None = None
    message: str = ""
    provider: str = "generic"


@router.post("/ingest", response_model=IngestResponse)
async def ingest_alert(
    request: Request,
    payload: dict[str, Any],
    background_tasks: BackgroundTasks,
    provider: str = Query("generic", description="Provider adapter name"),
    x_winorune_key: str | None = Header(None),
    x_api_key: str | None = Header(None),
    key: str | None = Query(None),
) -> IngestResponse:
    """Ingest a single normalized alert (generic JSON)."""
    _authenticate(x_winorune_key, x_api_key, key)
    _rate_limit(request.client.host if request.client else "unknown")

    adapter = get_provider(provider)
    # Generic adapter verifies against shared key when provided via headers.
    alerts = adapter.parse(payload)
    if not alerts:
        raise HTTPException(status_code=400, detail="No alerts parsed from payload")

    # Ingest each; return the first result (batch handling is via payload.alerts).
    last: IngestResult | None = None
    for a in alerts:
        last = await AlertService.ingest(a)
    assert last is not None

    if (not last.duplicate) and (not last.correlated) and last.incident_id:
        background_tasks.add_task(_run_alert_ai, last.incident_id)

    return IngestResponse(**last.model_dump())


@router.post("/webhook/{provider}")
async def ingest_webhook(
    provider: str,
    request: Request,
    background_tasks: BackgroundTasks,
    x_winorune_key: str | None = Header(None),
    x_api_key: str | None = Header(None),
    key: str | None = Query(None),
) -> dict[str, Any]:
    """Provider-specific webhook endpoint (e.g. /alerts/webhook/prometheus)."""
    _authenticate(x_winorune_key, x_api_key, key)
    _rate_limit(request.client.host if request.client else "unknown")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    adapter = get_provider(provider)
    alerts = adapter.parse(body if isinstance(body, dict) else {})
    if not alerts:
        return {"ok": True, "processed": 0, "message": "No firing alerts in payload."}

    results = []
    for a in alerts:
        r = await AlertService.ingest(a)
        results.append(r.model_dump())
        if (not r.duplicate) and (not r.correlated) and r.incident_id:
            background_tasks.add_task(_run_alert_ai, r.incident_id)
    return {
        "ok": True,
        "provider": provider,
        "processed": len(results),
        "results": results,
    }


@router.get("/list")
async def list_normalized(
    provider: str | None = Query(None),
    service: str | None = Query(None),
    incident_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    rows = await list_normalized_alerts(
        provider=provider, service=service, incident_id=incident_id, limit=limit, offset=offset
    )
    # Make rows JSON-friendly (asyncpg records -> dict already).
    out = []
    for r in rows:
        d = dict(r)
        for k in ("labels",):
            if isinstance(d.get(k), str):
                try:
                    d[k] = __import__("json").loads(d[k])
                except Exception:
                    pass
        for t in ("received_at", "created_at"):
            if d.get(t) is not None and not isinstance(d[t], str):
                d[t] = d[t].isoformat()
        out.append(d)
    return {"ok": True, "count": len(out), "alerts": out}


@router.get("/detail/{alert_id}")
async def get_normalized(alert_id: str) -> dict[str, Any]:
    row = await get_normalized_alert(alert_id)
    if not row:
        raise HTTPException(status_code=404, detail="Alert not found")
    d = dict(row)
    if isinstance(d.get("labels"), str):
        try:
            d["labels"] = __import__("json").loads(d["labels"])
        except Exception:
            pass
    if isinstance(d.get("payload"), str):
        try:
            d["payload"] = __import__("json").loads(d["payload"])
        except Exception:
            pass
    for t in ("received_at", "created_at"):
        if d.get(t) is not None and not isinstance(d[t], str):
            d[t] = d[t].isoformat()
    return {"ok": True, "alert": d}


@router.get("/audit")
async def get_audit(
    incident_id: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    rows = await list_audit_log(incident_id=incident_id, limit=limit)
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("details"), str):
            try:
                d["details"] = __import__("json").loads(d["details"])
            except Exception:
                pass
        if d.get("created_at") is not None and not isinstance(d["created_at"], str):
            d["created_at"] = d["created_at"].isoformat()
        out.append(d)
    return {"ok": True, "count": len(out), "audit": out}

async def _run_alert_ai(incident_id: str) -> None:
    """Background task: run AI investigation for an alert-created incident."""
    try:
        import importlib

        ci = importlib.import_module("src.oncall_agent.api.routers.client_ingest")
        process = getattr(ci, "_process_in_background", None)
        if process is None:
            return
        from src.oncall_agent.services.incident_service import IncidentService
        from src.oncall_agent.api.webhooks import get_agent_trigger

        inc = await IncidentService.get(incident_id)
        if inc is None:
            return
        cfg = get_config()
        if not getattr(cfg, "ai_agent_enabled", True):
            return
        trigger = await get_agent_trigger()
        await process(inc, trigger)
    except Exception as exc:  # pragma: no cover - best effort
        try:
            logger.warning(f"Alert AI processing failed for {incident_id}: {exc}")
        except Exception:
            pass
