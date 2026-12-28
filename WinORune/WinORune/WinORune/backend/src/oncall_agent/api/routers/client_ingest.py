"""Client-side error ingest API.

Receives error reports pushed from the `winorune.js` snippet installed on
customer websites/apps. Mirrors the PagerDuty webhook flow: create a backend
incident, sync it to the dashboard, then hand it to the AI agent (in the
background so the snippet gets an immediate 202).

Auth is a shared ingest key sent as `X-WinORune-Key` (or `?key=`). The key is
configured via `WINORUNE_CLIENT_INGEST_KEY` (default `winorune-dev-key`).
Per-user keys wired to the `user_api_keys` table can replace this later; for
now the demo is a single shared key consistent with the single-user SaaS shell.
"""

import hashlib
import os
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...config import get_config
from ..schemas import Incident, IncidentStatus, Severity
from ...services import agent_settings_service
from ...services.dashboard_sync_service import (
    record_ai_action,
    sync_incident_to_dashboard,
)
from ...services.incident_service import AnalysisService, IncidentService
from ...services.telegram_notifier import get_telegram_notifier
from ...utils import get_logger
from ..webhooks import get_agent_trigger, post_incident_to_slack
from .alert_tracking import RecordAlertRequest, record_alert_usage

router = APIRouter(prefix="/client", tags=["client-ingest"])
logger = get_logger(__name__)
config = get_config()

UTC = timezone.utc

SEVERITY_MAP = {
    "critical": Severity.CRITICAL,
    "error": Severity.HIGH,
    "warning": Severity.MEDIUM,
    "info": Severity.LOW,
}


class ClientEventRequest(BaseModel):
    """Error report from a client-side snippet."""

    message: str = Field(..., min_length=1, max_length=2000, description="Error message / summary")
    service: str = Field("default", max_length=100, description="Client app/service name")
    url: str | None = Field(None, max_length=2000, description="Page/API URL where the error happened")
    error_type: str | None = Field(None, max_length=100, description="Error class, e.g. TypeError")
    stack: str | None = Field(None, max_length=10000, description="Stack trace")
    severity: str = Field("error", description="One of: critical, error, warning, info")
    fingerprint: str | None = Field(None, max_length=64, description="Client-computed dedup hash")
    timestamp: str | None = Field(None, max_length=64, description="ISO-8601 timestamp of the event")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Free-form extra context")


def _sha256(value: str) -> str:
    """Return a short sha256 fingerprint."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _resolve_client_key(x_winorune_key: str | None, x_api_key: str | None, key: str | None) -> str | None:
    """Extract the ingest key from header or query param."""
    if x_winorune_key:
        return x_winorune_key
    if x_api_key:
        return x_api_key
    if key:
        return key
    return None


def _authenticate(x_winorune_key: str | None, x_api_key: str | None, key: str | None) -> str:
    """Validate the ingest key against the configured key."""
    if not config.client_ingest_enabled:
        raise HTTPException(status_code=403, detail="Client error ingest is disabled")

    provided = _resolve_client_key(x_winorune_key, x_api_key, key)
    if not provided:
        raise HTTPException(
            status_code=401,
            detail="Missing ingest key. Send it as X-WinORune-Key header or ?key= query param.",
        )

    configured_keys = [
        k.strip()
        for k in (config.client_ingest_key or "").split(",")
        if k.strip()
    ]
    if not configured_keys:
        raise HTTPException(status_code=503, detail="Server has no ingest key configured")

    if provided not in configured_keys:
        raise HTTPException(status_code=401, detail="Invalid ingest key")

    return provided


# In-memory dedup for client events (mirrors alert_tracking's in-memory demo pattern).
# Key: "service:fingerprint" -> {incident_id, at}. DB-backed dedup replaces this later.
DEDUP_WINDOW_SECONDS = int(os.getenv("CLIENT_INGEST_DEDUP_WINDOW_SECONDS", "1800"))
_dedup_map: dict[str, dict] = {}


def _clean_dedup() -> None:
    """Prune stale dedup entries."""
    now = time.time()
    stale = [k for k, v in _dedup_map.items() if now - v["at"] >= DEDUP_WINDOW_SECONDS]
    for k in stale:
        del _dedup_map[k]


def _dedup_lookup(dedup_key: str) -> str | None:
    """Return the existing incident id for a dedup key within the window."""
    _clean_dedup()
    entry = _dedup_map.get(dedup_key)
    if entry:
        return entry["incident_id"]
    return None


def _dedup_record(dedup_key: str, incident_id: str) -> None:
    _dedup_map[dedup_key] = {"incident_id": incident_id, "at": time.time()}


# Simple per-IP sliding-window rate limit (in-memory; matches demo architecture).
_rate_limit_hits: dict[str, deque] = defaultdict(deque)
_RATE_WINDOW_SECONDS = 60


def _check_rate_limit(client_ip: str) -> None:
    limit = config.webhook_rate_limit
    if limit <= 0:
        return
    now = time.time()
    hits = _rate_limit_hits[client_ip]
    while hits and now - hits[0] >= _RATE_WINDOW_SECONDS:
        hits.popleft()
    if len(hits) >= limit:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded - too many ingest requests",
        )
    hits.append(now)


def _ai_provider_failed(text: str) -> bool:
    """Return True when analysis text indicates the AI provider failed."""
    low = (text or "").lower()
    # Match specific error phrases, not generic status codes
    needles = (
        "temporarily unavailable",
        "invalid x-api-key",
        "authentication_error",
        "credit balance",
        "rate limit",
        "quota",
        "resource_exhausted",
        "model_decommissioned",
        "model_not_found",
        "insufficient_quota",
        "billing_hard_limit",
    )
    # Also check for explicit error patterns like "Error code: 400" or "Error code: 401"
    import re
    if re.search(r"error code:\s*(400|401|429)\b", low):
        return True
    return any(n in low for n in needles)


def _deterministic_analysis(incident: Incident) -> str:
    """Produce a rule-based fallback when the LLM provider is unavailable."""
    title = (incident.title or "").strip()
    try:
        sev = incident.severity.value if hasattr(incident.severity, "value") else str(incident.severity)
    except Exception:
        sev = str(incident.severity)
    svc = incident.service_name or "unknown"
    src = incident.alert_source or "unknown"
    desc = (incident.description or "").strip()[:500]
    return (
        "**Deterministic fallback analysis** "
        "(AI provider unavailable or quota exhausted - served by WinORune's rule-based engine).\n\n"
        f"**Summary:** A {sev} severity incident was detected on service `{svc}` "
        f"via `{src}`.\n"
        f"**Probable root cause (hypothesis, NOT verified):** Inferred only from "
        f"the alert title `{title}` - WinORune did not retrieve live logs/metrics "
        "for this incident, so treat this as a starting point, not a conclusion.\n"
        f"**Evidence available to WinORune:** {desc if desc else '(none captured)'}\n"
        f"**Recommended next steps:** acknowledge the incident, review recent "
        f"deploys and logs for `{svc}`, verify upstream dependencies, and "
        "monitor for recovery; roll back the most recent change if it correlates "
        "with onset.\n"
        "**Confidence:** low - rule-based fallback, no LLM or external telemetry used."
    )


async def _process_in_background(incident_obj: Incident, trigger_obj) -> None:
    """Run the AI agent on an ingested incident after the response is sent."""
    try:
        result = await trigger_obj.trigger_oncall_agent(incident_obj)
        logger.info(f"Background AI processing complete for {incident_obj.id}")

        # Persist an honest analysis record so the /analysis endpoint can report
        # the real outcome instead of returning "pending" forever. On AI provider
        # failure the agent returns no analysis text; record that explicitly.
        try:
            analysis_text = ""
            parsed = None
            confidence = None
            risk = None
            if isinstance(result, dict):
                agent_response = result.get("agent_response")
                if isinstance(agent_response, dict):
                    analysis_text = agent_response.get("analysis") or ""
                    parsed = agent_response.get("parsed_analysis")
                    confidence = agent_response.get("confidence_score")
                    risk = agent_response.get("risk_level")
                analysis_text = analysis_text or result.get("analysis") or ""
                parsed = parsed or result.get("parsed_analysis")
                confidence = confidence if confidence is not None else result.get("confidence_score")
                risk = risk or result.get("risk_level")
            if not isinstance(analysis_text, str):
                analysis_text = str(analysis_text)

            # Strong fallback: if the AI provider failed (invalid key, quota, auth)
            # or returned nothing, generate a deterministic rule-based analysis so
            # the incident always has an honest, useful analysis record.
            if _ai_provider_failed(analysis_text) or not (analysis_text or "").strip():
                analysis_text = _deterministic_analysis(incident_obj)
                parsed = None
                confidence = 0.2
                risk = "low"

            if analysis_text:
                await AnalysisService.save(incident_id=incident_obj.id, analysis_data={
                    "analysis": analysis_text,
                    "parsed_analysis": parsed,
                    "confidence_score": confidence,
                    "risk_level": risk,
                    "service": incident_obj.service_name,
                    "severity": incident_obj.severity.value,
                    "ai_mode": result.get("ai_mode", "yolo") if isinstance(result, dict) else "yolo",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "status": "analyzed",
                })
            else:
                await AnalysisService.save(incident_id=incident_obj.id, analysis_data={
                    "analysis": "",
                    "service": incident_obj.service_name,
                    "severity": incident_obj.severity.value,
                    "timestamp": datetime.now(UTC).isoformat(),
                    "status": "no_result",
                    "message": "The agent returned no analysis (AI provider may be unavailable)",
                })
                logger.warning(f"AI analysis produced no result for incident {incident_obj.id}")
        except Exception as save_err:
            logger.warning(f"Could not persist analysis for {incident_obj.id}: {save_err}")

        # Post analysis to Slack after processing completes
        await post_incident_to_slack(incident_obj, result)

        # Notify Telegram that AI analysis is ready (with remediation buttons).
        try:
            analysis_text = None
            if isinstance(result, dict):
                agent_response = result.get("agent_response")
                if isinstance(agent_response, dict):
                    analysis_text = agent_response.get("analysis")
                analysis_text = analysis_text or result.get("analysis")
            if analysis_text:
                sev = incident_obj.severity.value if hasattr(incident_obj.severity, "value") else str(incident_obj.severity)
                if not isinstance(analysis_text, str):
                    analysis_text = str(analysis_text)
                await get_telegram_notifier().notify_analysis_ready(
                    incident_id=incident_obj.id,
                    title=incident_obj.title,
                    severity=sev,
                    ai_analysis=analysis_text,
                    service=incident_obj.service_name,
                    status="analyzed",
                )
        except Exception as tg_err:
            logger.warning(f"Telegram analysis notification failed: {tg_err}")

        # Store AI action in dashboard
        try:
            analysis = result.get("agent_response", {}).get("analysis", "") if isinstance(result, dict) else str(result)
            description = f"AI analyzed client error: {incident_obj.title}"
            if len(analysis) > 200:
                description += f" | First 200 chars: {analysis[:200]}..."
            await record_ai_action(
                action="incident_analysis",
                description=description,
                incident_id=None,
                user_id=None,
                status="completed",
                metadata={
                    "source": "client_snippet",
                    "incident_id": incident_obj.id,
                    "title": incident_obj.title,
                },
            )
        except Exception as db_err:
            logger.warning(f"Could not record AI action: {db_err}")
    except Exception as e:
        logger.error(f"Background AI processing failed for {incident_obj.id}: {e}")
        # Record an honest failure so /analysis does not report "pending" forever.
        try:
            await AnalysisService.save(incident_id=incident_obj.id, analysis_data={
                "analysis": "",
                "error_type": type(e).__name__,
                "message": "AI analysis failed; the AI provider request did not succeed",
                "service": incident_obj.service_name,
                "severity": incident_obj.severity.value,
                "timestamp": datetime.now(UTC).isoformat(),
                "status": "failed",
            })
        except Exception as save_err:  # pragma: no cover - best effort
            logger.error(f"Could not persist analysis failure for {incident_obj.id}: {save_err}")


@router.post("/events")
async def ingest_client_event(
    request: Request,
    payload: ClientEventRequest | list[ClientEventRequest],
    background_tasks: BackgroundTasks,
    x_winorune_key: str | None = Header(None),
    x_api_key: str | None = Header(None),
    key: str | None = Query(None),
) -> JSONResponse:
    """Receive client-side error report(s) and turn them into incidents.

    Accepts a single event object or a batch array (as sent by winorune.js).
    Returns 202 Accepted immediately; AI analysis runs in the background.
    """
    ingest_key = _authenticate(x_winorune_key, x_api_key, key)
    _check_rate_limit(request.client.host if request.client else "unknown")

    events = payload if isinstance(payload, list) else [payload]
    if len(events) > 50:
        raise HTTPException(status_code=400, detail="Batch too large - max 50 events per request")

    results = []
    failures = []
    for evt in events:
        try:
            results.append(await _process_client_event(request, evt, ingest_key, background_tasks))
        except HTTPException as e:
            failures.append({"message": evt.message, "error": str(e.detail), "status": e.status_code})
        except Exception as e:
            logger.error(f"Failed to ingest client event: {e}")
            failures.append({"message": evt.message, "error": "Internal server error", "status": 500})

    generic_500 = "Failed to ingest client event(s)."
    if isinstance(payload, list):
        if not results and failures:
            first = failures[0]
            raise HTTPException(
                status_code=first["status"],
                detail=first["error"] if first["status"] != 500 else generic_500,
            )
        return JSONResponse(
            status_code=202,
            content={
                "ok": not failures,
                "count": len(results),
                "failed": len(failures),
                "incidents": [r["incident_id"] for r in results],
                "failures": failures or None,
                "partial": bool(failures),
                "message": f"{len(results)} of {len(events)} events processed.",
            },
        )

    if failures:
        first = failures[0]
        raise HTTPException(
            status_code=first["status"],
            detail=first["error"] if first["status"] != 500 else generic_500,
        )

    return JSONResponse(status_code=202, content=results[0])


async def _process_client_event(
    request: Request,
    payload: ClientEventRequest,
    ingest_key: str,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Process a single client event into an incident + agent trigger."""
    fingerprint = payload.fingerprint or _sha256(
        f"{payload.service}:{payload.error_type or 'Error'}:{payload.message}:{payload.url or ''}"
    )
    dedup_key = f"{payload.service}:{fingerprint}"

    # Server-side dedup: same service+fingerprint within the window reuses the incident.
    existing_id = _dedup_lookup(dedup_key)
    if existing_id:
        logger.info(f"Duplicate client event {dedup_key} - reusing incident {existing_id}")
        return {
            "ok": True,
            "incident_id": existing_id,
            "dedup_key": fingerprint,
            "message": "Duplicate event - existing incident returned.",
            "ai_agent_enabled": None,
            "alerts_used": 0,
            "alerts_remaining": -1,
            "deduplicated": True,
        }

    current_user = None
    try:
        from ..dependencies import get_user_from_request
        current_user = await get_user_from_request(request)
    except Exception:
        pass
    user_id = str(getattr(current_user, "user_id", None) or "1")

    incident_id = f"inc_{_sha256(f'{payload.service}:{payload.fingerprint or payload.message}:{datetime.now(UTC).isoformat()}')}"
    severity = SEVERITY_MAP.get(payload.severity.lower(), Severity.HIGH)

    try:
        created_at = datetime.fromisoformat(payload.timestamp.replace("Z", "+00:00")) if payload.timestamp else None
    except ValueError:
        created_at = None
    created_at = created_at or datetime.now(UTC)

    title = f"[{payload.service}] {payload.message}".strip()[:200]
    description = payload.message
    if payload.url:
        description += f"\nURL: {payload.url}"
    if payload.error_type:
        description += f"\nType: {payload.error_type}"
    if payload.stack:
        description += f"\n\n{payload.stack}"

    # Record alert usage (shared counter with PagerDuty webhook path)
    alerts_used, alerts_remaining = 0, -1
    try:
        usage_request = RecordAlertRequest(
            user_id=user_id,
            alert_type="client_snippet",
            incident_id=incident_id,
            metadata={"service": payload.service, "fingerprint": fingerprint},
        )
        usage_result = await record_alert_usage(usage_request)
        alerts_used = usage_result.get("alerts_used", 0)
        alerts_remaining = usage_result.get("alerts_remaining", -1)
    except HTTPException as e:
        if e.status_code == 403:
            raise
        logger.error(f"Failed to record alert usage: {e}")
    except Exception as e:
        logger.error(f"Failed to record alert usage: {e}")

    incident = Incident(
        id=incident_id,
        title=title,
        description=description,
        severity=severity,
        status=IncidentStatus.TRIGGERED,
        service_name=payload.service,
        alert_source="client_snippet",
        assignee=None,
        created_at=created_at,
        metadata={
            "source_id": incident_id,
            "service": payload.service,
            "url": payload.url,
            "error_type": payload.error_type or "",
            "fingerprint": fingerprint,
            "client_key": f"{ingest_key[:4]}...",
            "userId": int(user_id) if user_id.isdigit() else 1,
        },
    )

    try:
        await IncidentService.create(incident)
    except Exception as db_err:
        logger.warning(f"Could not store incident in DB: {db_err}")

    _dedup_record(dedup_key, incident_id)

    # Sync to dashboard table for frontend
    try:
        dashboard_incident_id = await sync_incident_to_dashboard(
            source_id=incident.id,
            title=title,
            description=description,
            severity=severity.value,
            status="triggered",
            source="client_snippet",
            user_id=None,
            metadata={
                "service": payload.service,
                "url": payload.url,
                "error_type": payload.error_type or "",
                "fingerprint": fingerprint,
            },
        )
        logger.info(f"Synced client incident to dashboard: {dashboard_incident_id}")
    except Exception as sync_err:
        logger.warning(f"Could not sync client incident to dashboard: {sync_err}")

    # Telegram notification: alert responders immediately (independent of AI status).
    try:
        await get_telegram_notifier().notify_incident_detected(
            incident_id=incident.id,
            title=title,
            severity=severity.value,
            description=payload.message,
            service=payload.service,
            source="client_snippet",
            created_at=created_at,
            status="triggered",
        )
    except Exception as tg_err:
        logger.warning(f"Telegram incident notification failed: {tg_err}")

    # AI agent handling — mirrors the PagerDuty webhook flow
    env_ai_enabled = config.ai_agent_enabled
    ai_disabled_by = None
    if not env_ai_enabled:
        ai_disabled_by = "environment_variable"
    else:
        ui_ai_enabled = await agent_settings_service.is_ai_agent_enabled(user_id=1)
        if not ui_ai_enabled:
            ai_disabled_by = "ui_toggle"

    if ai_disabled_by:
        logger.info(f"⏸️ AI agent is DISABLED ({ai_disabled_by}) - incident {incident.id} logged but not analyzed")
        return {
            "ok": True,
            "incident_id": incident.id,
            "dedup_key": fingerprint,
            "message": "Event received. AI analysis skipped (agent disabled).",
            "ai_agent_enabled": False,
            "alerts_used": alerts_used,
            "alerts_remaining": alerts_remaining,
        }

    trigger = await get_agent_trigger()
    background_tasks.add_task(_process_in_background, incident, trigger)
    logger.info(f"🤖 Queued client incident for agent: {incident.id}")

    return {
        "ok": True,
        "incident_id": incident.id,
        "dedup_key": fingerprint,
        "message": "Event received and queued for AI analysis.",
        "ai_agent_enabled": True,
        "alerts_used": alerts_used,
        "alerts_remaining": alerts_remaining,
    }


@router.get("/health")
async def client_ingest_health() -> JSONResponse:
    """Unauthenticated health check used by demo pages and the snippet."""
    return JSONResponse(
        content={
            "ok": True,
            "service": "WinORune Client Ingest",
            "enabled": config.client_ingest_enabled,
            "endpoint": "/api/v1/client/events",
        }
    )