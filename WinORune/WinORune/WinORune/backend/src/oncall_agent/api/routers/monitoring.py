"""Live monitoring and logs API endpoints."""

import asyncio
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse

from src.oncall_agent.api.log_streaming import LogLevel as AgentLogLevel
from src.oncall_agent.api.log_streaming import create_sse_response, log_stream_manager
from src.oncall_agent.api.schemas import (
    LogEntry,
    LogLevel,
    MonitoringMetric,
    SystemStatus,
)
from src.oncall_agent.config import get_config
from src.oncall_agent.services.incident_service import IncidentService, check_database_health
from src.oncall_agent.utils import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/monitoring", tags=["monitoring"])

# Active WebSocket connections
active_connections: list[WebSocket] = []

UTC = timezone.utc

_LEVEL_MAP = {
    AgentLogLevel.DEBUG: LogLevel.DEBUG,
    AgentLogLevel.INFO: LogLevel.INFO,
    AgentLogLevel.WARNING: LogLevel.WARNING,
    AgentLogLevel.ERROR: LogLevel.ERROR,
    # Map non-standard levels from the agent log stream
    AgentLogLevel.SUCCESS: LogLevel.INFO,
    AgentLogLevel.ALERT: LogLevel.CRITICAL,
}


def _entry_to_log_entry(entry) -> dict[str, Any]:
    """Convert an agent log entry to a monitoring log entry dict."""
    data = entry if isinstance(entry, dict) else entry.to_dict()
    level_raw = data.get("level", "INFO")
    try:
        agent_level = AgentLogLevel(level_raw)
    except ValueError:
        agent_level = AgentLogLevel.INFO
    level = _LEVEL_MAP.get(agent_level, LogLevel.INFO)
    return {
        "timestamp": data.get("timestamp"),
        "level": level.value,
        "source": data.get("integration") or data.get("action_type") or "agent",
        "message": data.get("message", ""),
        "context": {
            "incident_id": data.get("incident_id"),
            "stage": data.get("stage"),
            "progress": data.get("progress"),
            "metadata": data.get("metadata"),
        },
    }


@router.get("/logs")
async def get_logs(
    level: LogLevel | None = Query(None, description="Filter by log level"),
    source: str | None = Query(None, description="Filter by source"),
    limit: int = Query(100, ge=1, le=1000),
    since: datetime | None = Query(None, description="Logs since timestamp")
) -> JSONResponse:
    """Get real system logs from the agent log stream buffer."""
    try:
        logs = []
        for entry in reversed(list(log_stream_manager.buffer)):
            log_data = _entry_to_log_entry(entry)

            if since and log_data["timestamp"]:
                ts = datetime.fromisoformat(log_data["timestamp"].replace("Z", "+00:00"))
                if ts < since:
                    continue

            if level and log_data["level"] != level.value:
                continue
            if source and source not in log_data["source"]:
                continue

            logs.append(log_data)
            if len(logs) >= limit:
                break

        return JSONResponse(content={
            "logs": logs,
            "total": len(logs)
        })

    except Exception as e:
        logger.error(f"Error fetching logs: {e}")
        raise


@router.get("/logs/stream")
async def stream_logs(
    level: LogLevel | None = Query(None, description="Filter by log level"),
    source: str | None = Query(None, description="Filter by source")
) -> StreamingResponse:
    """Stream real agent logs in real-time using Server-Sent Events."""
    return create_sse_response(request=None, client_id=f"monitoring-{uuid.uuid4().hex[:8]}")


@router.websocket("/ws/metrics")
async def websocket_metrics(websocket: WebSocket):
    """WebSocket endpoint for real-time metrics."""
    await websocket.accept()
    active_connections.append(websocket)

    try:
        while True:
            metrics = await generate_real_time_metrics()
            await websocket.send_json(metrics)
            await asyncio.sleep(5)

    except WebSocketDisconnect:
        active_connections.remove(websocket)
    except Exception as e:
        logger.error(f"WebSocket error: {e}")
        active_connections.remove(websocket)


async def generate_real_time_metrics() -> dict[str, Any]:
    """Generate real-time system metrics from current state."""
    incident_stats = {"total": 0, "active": 0}
    db_healthy = False
    try:
        incident_stats = await IncidentService.get_aggregate_stats()
        db_healthy = True
    except Exception as e:
        logger.warning(f"Could not fetch incident stats for metrics: {e}")

    error_count = sum(
        1 for e in log_stream_manager.buffer
        if (e.to_dict() if not isinstance(e, dict) else e).get("level") == "ERROR"
    )

    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "metrics": {
            "active_incidents": incident_stats["active"],
            "total_incidents": incident_stats["total"],
            "resolved_today": incident_stats["resolved_today"],
            "database_healthy": db_healthy,
            "queue_size": 0,
            "recent_errors": error_count,
            "active_connections": len(active_connections),
        }
    }


@router.get("/metrics")
async def get_current_metrics() -> JSONResponse:
    """Get current system metrics from real state."""
    try:
        incident_stats = {"total": 0, "active": 0, "resolved_today": 0}
        db_healthy = False
        try:
            incident_stats = await IncidentService.get_aggregate_stats()
            db_healthy = True
        except Exception as e:
            logger.warning(f"Could not fetch incident stats: {e}")

        config = get_config()
        integrations_total = sum([
            1 if config.pagerduty_events_integration_key else 0,
            1 if config.slack_webhook_url or config.slack_bot_token else 0,
            1 if config.k8s_enabled else 0,
            1 if config.grafana_enabled else 0,
        ])

        metrics = [
            MonitoringMetric(
                name="active_incidents",
                value=incident_stats["active"],
                unit="count"
            ),
            MonitoringMetric(
                name="total_incidents",
                value=incident_stats["total"],
                unit="count"
            ),
            MonitoringMetric(
                name="resolved_today",
                value=incident_stats["resolved_today"],
                unit="count"
            ),
            MonitoringMetric(
                name="database_healthy",
                value="true" if db_healthy else "false",
                unit="status"
            ),
            MonitoringMetric(
                name="integrations_configured",
                value=integrations_total,
                unit="count"
            ),
            MonitoringMetric(
                name="agent_log_buffer_size",
                value=len(log_stream_manager.buffer),
                unit="entries"
            ),
        ]

        return JSONResponse(content={
            "metrics": [
                {
                    "name": m.name,
                    "value": m.value,
                    "unit": m.unit,
                    "timestamp": m.timestamp.isoformat(),
                    "tags": m.tags,
                }
                for m in metrics
            ],
            "timestamp": datetime.now(UTC).isoformat()
        })

    except Exception as e:
        logger.error(f"Error fetching metrics: {e}")
        raise


@router.get("/status", response_model=SystemStatus)
async def get_system_status() -> SystemStatus:
    """Get overall system status."""
    try:
        config = get_config()
        db_health = await check_database_health()

        components = {
            "api": "healthy",
            "database": db_health.get("status", "unhealthy"),
            "pagerduty": "healthy" if (config.pagerduty_events_integration_key or config.pagerduty_api_key) else "degraded",
            "slack": "healthy" if (config.slack_webhook_url or config.slack_bot_token) else "degraded",
            "kubernetes": "healthy" if config.k8s_enabled else "degraded",
            "grafana": "healthy" if config.grafana_enabled else "degraded",
        }

        # Determine overall status
        if any(status == "down" for status in components.values()):
            overall_status = "critical"
        elif any(status == "degraded" for status in components.values()):
            overall_status = "degraded"
        else:
            overall_status = "healthy"

        metrics = [
            MonitoringMetric(name="total_incidents", value=db_health.get("incident_count", 0), unit="count"),
            MonitoringMetric(name="analyzed_incidents", value=db_health.get("analysis_count", 0), unit="count"),
            MonitoringMetric(name="database_pool_size", value=db_health.get("pool_size", 0), unit="connections"),
        ]

        # Active incidents as alerts
        alerts = []
        try:
            incidents, total = await IncidentService.list(
                page=1, page_size=50, status=None, severity=None, service=None
            )
            for incident in incidents:
                if incident.status.value in ("triggered", "acknowledged"):
                    alerts.append({
                        "id": incident.id,
                        "severity": incident.severity.value,
                        "message": f"{incident.service_name}: {incident.title}",
                        "timestamp": incident.created_at.isoformat() if incident.created_at else datetime.now(UTC).isoformat()
                    })
        except Exception as e:
            logger.warning(f"Could not load active incidents: {e}")

        return SystemStatus(
            status=overall_status,
            components=components,
            metrics=metrics,
            alerts=alerts
        )

    except Exception as e:
        logger.error(f"Error getting system status: {e}")
        raise


@router.get("/traces")
async def get_distributed_traces(
    service: str | None = Query(None, description="Filter by service"),
    duration_min: int | None = Query(None, description="Minimum duration in ms"),
    limit: int = Query(20, ge=1, le=100)
) -> JSONResponse:
    """Get distributed traces (empty until a tracing backend is connected)."""
    return JSONResponse(content={
        "traces": [],
        "total": 0,
        "message": "No tracing backend configured"
    })


@router.get("/alerts/active")
async def get_active_alerts() -> JSONResponse:
    """Get currently active monitoring alerts from real incident data."""
    try:
        try:
            incidents, total = await IncidentService.list(
                page=1, page_size=100, status=None, severity=None, service=None
            )
        except Exception as e:
            logger.warning(f"Could not load active incidents: {e}")
            return JSONResponse(content={
                "alerts": [],
                "total": 0,
                "by_severity": {"critical": 0, "warning": 0, "info": 0},
                "message": "Incident data unavailable"
            })

        alerts = []
        for incident in incidents:
            if incident.status.value not in ("triggered", "acknowledged"):
                continue
            alerts.append({
                "id": incident.id,
                "name": incident.title,
                "condition": f"{incident.service_name} incident",
                "severity": incident.severity.value,
                "service": incident.service_name,
                "triggered_at": incident.created_at.isoformat() if incident.created_at else datetime.now(UTC).isoformat(),
                "value": "",
                "status": "firing"
            })

        return JSONResponse(content={
            "alerts": alerts,
            "total": len(alerts),
            "by_severity": {
                "critical": len([a for a in alerts if a["severity"] == "critical"]),
                "warning": len([a for a in alerts if a["severity"] == "high"]),
                "info": len([a for a in alerts if a["severity"] in ("medium", "low")])
            }
        })

    except Exception as e:
        logger.error(f"Error fetching active alerts: {e}")
        raise


@router.get("/profiling")
async def get_profiling_data(
    service: str = Query(..., description="Service to profile"),
    type: str = Query("cpu", description="Profile type: cpu, memory, goroutines")
) -> JSONResponse:
    """Get service profiling data (empty until a profiler is connected)."""
    return JSONResponse(content={
        "service": service,
        "type": type,
        "timestamp": datetime.now(UTC).isoformat(),
        "data": {},
        "message": "No profiler configured"
    })