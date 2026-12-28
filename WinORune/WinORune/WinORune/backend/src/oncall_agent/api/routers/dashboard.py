"""Dashboard API endpoints."""

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from src.oncall_agent.api.schemas import (
    DashboardMetric,
    DashboardStats,
    MetricValue,
)
from src.oncall_agent.config import get_config
from src.oncall_agent.services.incident_service import IncidentService, get_pool
from src.oncall_agent.utils import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/dashboard", tags=["dashboard"])

UTC = timezone.utc


def _period_bounds(period: str) -> tuple[datetime, datetime, int, int]:
    """Return (start_time, now, points, bucket_minutes) for a period."""
    now = datetime.now(UTC)
    if period == "24h":
        return now - timedelta(days=1), now, 24, 60
    if period == "7d":
        return now - timedelta(days=7), now, 28, 360
    return now - timedelta(days=30), now, 30, 1440


async def _automation_success_rate() -> tuple[float, list[dict[str, Any]]]:
    """Compute automation success rate from recorded AI actions."""
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            total = await conn.fetchval("SELECT COUNT(*) FROM ai_actions")
            failed = await conn.fetchval(
                "SELECT COUNT(*) FROM ai_actions WHERE status = 'failed'"
            )

        success_rate = round((total - failed) / total, 4) if total else 0.0
        return success_rate, []
    except Exception as e:
        logger.warning(f"Could not compute automation success rate: {e}")
        return 0.0, []


@router.get("/stats", response_model=DashboardStats)
async def get_dashboard_stats() -> DashboardStats:
    """Get dashboard statistics overview."""
    try:
        incidents = await IncidentService.get_aggregate_stats()
        automation_rate, _ = await _automation_success_rate()

        # Integration health based on configured integrations
        config = get_config()
        integrations = {
            "pagerduty": bool(config.pagerduty_events_integration_key or config.pagerduty_api_key),
            "slack": bool(config.slack_webhook_url or config.slack_bot_token),
            "kubernetes": bool(config.k8s_enabled),
            "grafana": bool(config.grafana_enabled),
        }
        total_integrations = len(integrations)
        healthy = sum(1 for configured in integrations.values() if configured)

        pool = await get_pool()
        async with pool.acquire() as conn:
            last_incident = await conn.fetchval(
                "SELECT MAX(created_at) FROM incidents"
            )
        last_incident_time = last_incident if last_incident else datetime.now(UTC)

        return DashboardStats(
            incidents_total=incidents["total"],
            incidents_active=incidents["active"],
            incidents_resolved_today=incidents["resolved_today"],
            avg_resolution_time_minutes=incidents["avg_resolution_minutes"],
            automation_success_rate=automation_rate,
            integrations_healthy=healthy,
            integrations_total=total_integrations,
            last_incident_time=last_incident_time
        )
    except Exception as e:
        logger.warning(f"Database unavailable, returning empty dashboard stats: {e}")
        return DashboardStats(
            incidents_total=0,
            incidents_active=0,
            incidents_resolved_today=0,
            avg_resolution_time_minutes=0,
            automation_success_rate=0.0,
            integrations_healthy=0,
            integrations_total=4,
            last_incident_time=datetime.now(UTC)
        )


@router.get("/metrics/incidents", response_model=DashboardMetric)
async def get_incident_metrics(
    period: str = Query("24h", description="Time period: 24h, 7d, 30d")
) -> DashboardMetric:
    """Get incident trend metrics."""
    try:
        start_time, now, points, bucket_minutes = _period_bounds(period)

        counts = await IncidentService.counts_over_range(start_time, bucket_minutes, points)
        trend_data = [
            MetricValue(
                value=counts[i],
                timestamp=start_time + timedelta(minutes=bucket_minutes * i)
            )
            for i in range(points)
        ]

        current_value = counts[-1] if counts else 0
        previous_sum = sum(counts[:-1]) if len(counts) > 1 else 0
        change_percentage = (
            round(((current_value - previous_sum) / previous_sum) * 100, 1)
            if previous_sum > 0 else 0.0
        )

        return DashboardMetric(
            name="incident_count",
            current_value=current_value,
            change_percentage=change_percentage,
            trend=trend_data,
            unit="incidents"
        )
    except Exception as e:
        logger.warning(f"Database unavailable, returning empty incident metrics: {e}")
        return DashboardMetric(
            name="incident_count",
            current_value=0,
            change_percentage=0.0,
            trend=[],
            unit="incidents"
        )


@router.get("/metrics/resolution-time", response_model=DashboardMetric)
async def get_resolution_time_metrics(
    period: str = Query("24h", description="Time period: 24h, 7d, 30d")
) -> DashboardMetric:
    """Get mean time to resolution metrics."""
    try:
        start_time, now, points, bucket_minutes = _period_bounds(period)

        mttr_buckets = await IncidentService.mttr_over_range(start_time, bucket_minutes, points)
        trend_data = [
            MetricValue(
                value=mttr_buckets[i],
                timestamp=start_time + timedelta(minutes=bucket_minutes * i)
            )
            for i in range(points)
        ]

        current_mttr = mttr_buckets[-1] if mttr_buckets else 0
        populated = [v for v in mttr_buckets if v > 0]
        avg_mttr = round(sum(populated) / len(populated), 1) if populated else 0
        change_percentage = 0.0
        if current_mttr > 0 and avg_mttr > 0:
            change_percentage = round(((current_mttr - avg_mttr) / avg_mttr) * 100, 1)

        return DashboardMetric(
            name="mttr",
            current_value=current_mttr,
            change_percentage=change_percentage,
            trend=trend_data,
            unit="minutes"
        )
    except Exception as e:
        logger.warning(f"Database unavailable, returning empty MTTR metrics: {e}")
        return DashboardMetric(
            name="mttr",
            current_value=0,
            change_percentage=0.0,
            trend=[],
            unit="minutes"
        )


@router.get("/metrics/automation", response_model=DashboardMetric)
async def get_automation_metrics() -> DashboardMetric:
    """Get automation success rate metrics."""
    try:
        success_rate, _ = await _automation_success_rate()

        trend_data = []
        try:
            pool = await get_pool()
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT DATE(created_at) AS day, "
                    "COUNT(*) FILTER (WHERE status = 'failed') AS failed, "
                    "COUNT(*) AS total "
                    "FROM ai_actions WHERE created_at >= $1 "
                    "GROUP BY DATE(created_at) ORDER BY day DESC LIMIT 7",
                    datetime.now(UTC) - timedelta(days=7)
                )
            for row in reversed(rows):
                day = row["day"]
                if isinstance(day, datetime):
                    day = day.date()
                rate = round((row["total"] - row["failed"]) / row["total"], 4) if row["total"] else 0.0
                trend_data.append(MetricValue(
                    value=rate,
                    timestamp=datetime(day.year, day.month, day.day, tzinfo=UTC)
                ))
        except Exception as e:
            logger.warning(f"Could not compute automation trend: {e}")

        return DashboardMetric(
            name="automation_success_rate",
            current_value=success_rate,
            change_percentage=0.0,
            trend=trend_data,
            unit="percentage"
        )
    except Exception as e:
        logger.warning(f"Database unavailable, returning empty automation metrics: {e}")
        return DashboardMetric(
            name="automation_success_rate",
            current_value=0.0,
            change_percentage=0.0,
            trend=[],
            unit="percentage"
        )


@router.get("/activity-feed")
async def get_activity_feed(
    limit: int = Query(20, ge=1, le=100)
) -> JSONResponse:
    """Get recent activity feed."""
    try:
        activities: list[dict[str, Any]] = []

        try:
            incidents = await IncidentService.recent(limit=limit)
            for incident in incidents:
                activities.append({
                    "id": f"incident-{incident.id}",
                    "timestamp": (incident.created_at.isoformat()
                                  if incident.created_at else datetime.now(UTC).isoformat()),
                    "type": "incident_resolved" if incident.status.value == "resolved" else "incident_created",
                    "message": (
                        f"Incident resolved: {incident.title}"
                        if incident.status.value == "resolved"
                        else f"New incident: {incident.title}"
                    ),
                    "severity": incident.severity.value,
                    "user": incident.assignee or "system"
                })
        except Exception as e:
            logger.warning(f"Could not load incident activity: {e}")

        try:
            pool = await get_pool()
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT id, action, description, status, created_at "
                    "FROM ai_actions ORDER BY created_at DESC LIMIT $1",
                    limit
                )
            for row in rows:
                activities.append({
                    "id": f"ai-action-{row['id']}",
                    "timestamp": row["created_at"].isoformat(),
                    "type": "action_executed",
                    "message": row["description"] or f"AI action: {row['action']}",
                    "severity": "error" if row["status"] == "failed" else "info",
                    "user": "system"
                })
        except Exception as e:
            logger.warning(f"Could not load AI action activity: {e}")

        activities.sort(key=lambda a: a["timestamp"], reverse=True)
        activities = activities[:limit]

        return JSONResponse(content={
            "activities": activities,
            "total": len(activities)
        })
    except Exception as e:
        logger.error(f"Error fetching activity feed: {e}")
        raise


@router.get("/top-services")
async def get_top_affected_services(
    limit: int = Query(5, ge=1, le=20)
) -> JSONResponse:
    """Get top affected services by incident count."""
    try:
        services = await IncidentService.counts_per_service(limit=limit)

        return JSONResponse(content={
            "services": services,
            "period": "all_time"
        })
    except Exception as e:
        logger.warning(f"Database unavailable, returning empty top services: {e}")
        return JSONResponse(content={"services": [], "period": "all_time"})


@router.get("/severity-distribution")
async def get_severity_distribution() -> JSONResponse:
    """Get incident distribution by severity."""
    try:
        incidents_data = await IncidentService.get_aggregate_stats()

        by_severity = incidents_data["by_severity"]
        total = sum(by_severity.values())
        distribution = []

        for severity, count in by_severity.items():
            distribution.append({
                "severity": severity,
                "count": count,
                "percentage": round((count / total) * 100, 1) if total > 0 else 0
            })

        return JSONResponse(content={
            "distribution": distribution,
            "total": total
        })
    except Exception as e:
        logger.warning(f"Database unavailable, returning empty severity distribution: {e}")
        return JSONResponse(content={"distribution": [], "total": 0})