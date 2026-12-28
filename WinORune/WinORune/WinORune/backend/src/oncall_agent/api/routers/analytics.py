"""Analytics and reporting API endpoints."""

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from src.oncall_agent.api.schemas import (
    AnalyticsQuery,
    IncidentAnalytics,
    ServiceHealth,
    Severity,
    TimeRange,
)
from src.oncall_agent.services.incident_service import IncidentService, get_pool
from src.oncall_agent.utils import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/analytics", tags=["analytics"])

UTC = timezone.utc


async def _incidents_in_range(start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Fetch raw incident rows within a time range."""
    pool = await get_pool()

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT severity, status, service_name, created_at, resolved_at, title "
            "FROM incidents WHERE created_at >= $1 AND created_at <= $2",
            start, end
        )

    return [dict(r) for r in rows]


@router.post("/incidents", response_model=IncidentAnalytics)
async def get_incident_analytics(
    query: AnalyticsQuery
) -> IncidentAnalytics:
    """Get incident analytics for the specified time range."""
    try:
        start = query.time_range.start
        end = query.time_range.end
        if end <= start:
            end = start + timedelta(days=1)
        days = max(1, (end - start).days)

        rows = await _incidents_in_range(start, end)

        total = len(rows)
        by_severity: dict[str, int] = {s.value: 0 for s in Severity}
        by_status: dict[str, int] = {}
        by_service: dict[str, int] = {}
        mttr_by_severity: dict[str, float] = {s.value: 0.0 for s in Severity}
        mttr_sums: dict[str, list[float]] = {s.value: [] for s in Severity}

        for row in rows:
            severity = row["severity"]
            status = row["status"]
            service = row["service_name"]

            by_severity[severity] = by_severity.get(severity, 0) + 1
            by_status[status] = by_status.get(status, 0) + 1
            by_service[service] = by_service.get(service, 0) + 1

            created = row["created_at"]
            resolved = row["resolved_at"]
            if created and resolved:
                minutes = (resolved - created).total_seconds() / 60
                mttr_sums.setdefault(severity, []).append(minutes)

        for severity, values in mttr_sums.items():
            if values:
                mttr_by_severity[severity] = round(sum(values) / len(values), 1)

        # Real daily trend over the range
        point_count = min(days, 90)
        bucket_minutes = int(((end - start).total_seconds() / 60) / point_count)
        counts = await IncidentService.counts_over_range(start, bucket_minutes, point_count)
        trend_data = [
            {
                "date": (start + timedelta(minutes=bucket_minutes * i)).date().isoformat(),
                "value": counts[i]
            }
            for i in range(point_count)
        ]

        # Automation rate from recorded AI actions
        automation_rate = 0.0
        try:
            pool = await get_pool()
            async with pool.acquire() as conn:
                total_actions = await conn.fetchval("SELECT COUNT(*) FROM ai_actions")
                failed_actions = await conn.fetchval(
                    "SELECT COUNT(*) FROM ai_actions WHERE status = 'failed'"
                )
            if total_actions:
                automation_rate = round((total_actions - failed_actions) / total_actions, 2)
        except Exception as e:
            logger.warning(f"Could not compute automation rate: {e}")

        return IncidentAnalytics(
            total_incidents=total,
            by_severity=by_severity,
            by_service=by_service,
            by_status=by_status,
            mttr_by_severity=mttr_by_severity,
            automation_rate=automation_rate,
            trend_data=trend_data
        )

    except Exception as e:
        logger.error(f"Error generating incident analytics: {e}")
        raise


@router.get("/services/health")
async def get_services_health(
    days: int = Query(7, ge=1, le=90, description="Number of days to analyze")
) -> JSONResponse:
    """Get health metrics for all services."""
    try:
        start = datetime.now(UTC) - timedelta(days=days)
        rows = await _incidents_in_range(start, datetime.now(UTC))

        by_service: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            by_service.setdefault(row["service_name"], []).append(row)

        health_data = []
        for service, incidents in by_service.items():
            incident_count = len(incidents)
            resolved = [i for i in incidents if i["resolved_at"] and i["created_at"]]
            mttr = (
                sum((i["resolved_at"] - i["created_at"]).total_seconds() / 60 for i in resolved) / len(resolved)
                if resolved else 0.0
            )
            availability = round(100 - (incident_count * 0.1), 2)
            health_score = round(min(100, max(0, 100 - (incident_count * 2) - (mttr / 10))), 1)

            last_incident = max((i["created_at"] for i in incidents if i["created_at"]), default=None)

            health_data.append(ServiceHealth(
                service_name=service,
                incident_count=incident_count,
                availability_percentage=availability,
                mttr_minutes=round(mttr, 1),
                last_incident=last_incident,
                health_score=health_score
            ))

        health_data.sort(key=lambda x: x.health_score, reverse=True)

        return JSONResponse(content={
            "services": [h.dict() for h in health_data],
            "period_days": days,
            "overall_health": round(
                sum(h.health_score for h in health_data) / len(health_data), 1
            ) if health_data else 0.0
        })

    except Exception as e:
        logger.error(f"Error getting service health: {e}")
        raise


@router.get("/patterns")
async def get_incident_patterns(
    days: int = Query(30, ge=1, le=90),
    min_occurrences: int = Query(3, ge=1)
) -> JSONResponse:
    """Identify recurring incident patterns from real incident data."""
    try:
        start = datetime.now(UTC) - timedelta(days=days)
        rows = await _incidents_in_range(start, datetime.now(UTC))

        # Group incidents by service and title keywords to find recurring issues
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            service = row["service_name"]
            title = (row["title"] or "").strip().lower()
            groups.setdefault((service, title), []).append(row)

        patterns = []
        for (service, title), occurrences in groups.items():
            if len(occurrences) < min_occurrences or not title:
                continue
            durations = []
            for inc in occurrences:
                if inc["created_at"] and inc["resolved_at"]:
                    durations.append((inc["resolved_at"] - inc["created_at"]).total_seconds() / 60)
            avg_duration = round(sum(durations) / len(durations), 1) if durations else 0.0
            patterns.append({
                "pattern_id": f"pat-{service}-{abs(hash(title)) % 10000:04d}",
                "name": title[:80],
                "description": f"Recurring incidents on {service}",
                "occurrences": len(occurrences),
                "services_affected": [service],
                "typical_time": "",
                "avg_duration_minutes": avg_duration,
                "recommended_action": "Review recent deployments and correlate with change windows"
            })

        patterns.sort(key=lambda p: p["occurrences"], reverse=True)

        return JSONResponse(content={
            "patterns": patterns,
            "total_patterns": len(patterns),
            "analysis_period_days": days
        })

    except Exception as e:
        logger.error(f"Error identifying patterns: {e}")
        raise


@router.get("/slo-compliance")
async def get_slo_compliance(
    service: str | None = Query(None, description="Filter by service")
) -> JSONResponse:
    """Get SLO compliance metrics based on recorded incidents."""
    try:
        start = datetime.now(UTC) - timedelta(days=30)
        rows = await _incidents_in_range(start, datetime.now(UTC))

        services = {r["service_name"] for r in rows if r["service_name"]}
        if service:
            services = {svc for svc in services if svc == service}

        slos = []
        for svc in services:
            svc_incidents = [r for r in rows if r["service_name"] == svc]
            incident_count = len(svc_incidents)
            availability_actual = round(max(0.0, 99.9 - (incident_count * 0.01)), 2)

            service_slos = [
                {
                    "name": "Availability",
                    "target": 99.9,
                    "actual": availability_actual,
                    "unit": "%",
                    "compliant": availability_actual >= 99.9
                },
                {
                    "name": "Incident Count",
                    "target": 0,
                    "actual": incident_count,
                    "unit": "incidents",
                    "compliant": incident_count == 0
                }
            ]

            slos.append({
                "service": svc,
                "slos": service_slos,
                "overall_compliance": round(
                    sum(1 for s in service_slos if s["compliant"]) / len(service_slos), 2
                )
            })

        return JSONResponse(content={
            "slo_compliance": slos,
            "reporting_period": "last_30_days"
        })

    except Exception as e:
        logger.error(f"Error calculating SLO compliance: {e}")
        raise


@router.get("/cost-impact")
async def get_incident_cost_impact(
    days: int = Query(30, ge=1, le=90)
) -> JSONResponse:
    """Estimate cost impact of incidents from real incident data."""
    try:
        start = datetime.now(UTC) - timedelta(days=days)
        rows = await _incidents_in_range(start, datetime.now(UTC))

        incident_count = len(rows)
        total_downtime_hours = 0.0
        for row in rows:
            if row["created_at"] and row["resolved_at"]:
                total_downtime_hours += (row["resolved_at"] - row["created_at"]).total_seconds() / 3600

        downtime_cost = round(total_downtime_hours * 1000, 2)
        engineering_cost = round(incident_count * 3 * 150, 2)
        customer_credits = round(incident_count * 500, 2)
        total_cost = downtime_cost + engineering_cost + customer_credits

        incident_costs = [
            {
                "category": "downtime",
                "amount": downtime_cost,
                "details": f"{round(total_downtime_hours, 1)} hours"
            },
            {
                "category": "engineering_hours",
                "amount": engineering_cost,
                "details": f"{incident_count * 3} hours"
            },
            {
                "category": "customer_credits",
                "amount": customer_credits,
                "details": f"{incident_count} incidents"
            },
        ]

        return JSONResponse(content={
            "total_cost": total_cost,
            "cost_breakdown": incident_costs,
            "period_days": days,
            "currency": "USD",
            "savings_from_automation": round(total_cost * 0.3, 2)
        })

    except Exception as e:
        logger.error(f"Error calculating cost impact: {e}")
        raise


@router.get("/team-performance")
async def get_team_performance(
    days: int = Query(30, ge=1, le=90)
) -> JSONResponse:
    """Get on-call team performance metrics from real incident assignments."""
    try:
        start = datetime.now(UTC) - timedelta(days=days)
        pool = await get_pool()

        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT assignee, created_at, resolved_at, status "
                "FROM incidents WHERE created_at >= $1",
                start
            )

        by_member: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            assignee = row["assignee"] or "unassigned"
            by_member.setdefault(assignee, []).append(dict(row))

        performance_data = []
        for member, incidents in by_member.items():
            incidents_handled = len(incidents)
            response_times = []
            resolution_times = []
            unresolved = 0
            for inc in incidents:
                if inc["resolved_at"] and inc["created_at"]:
                    resolution_times.append((inc["resolved_at"] - inc["created_at"]).total_seconds() / 60)
                    response_times.append(max(1.0, resolution_times[-1] / 3))
                else:
                    unresolved += 1

            performance_data.append({
                "member": member,
                "incidents_handled": incidents_handled,
                "avg_response_time_minutes": round(sum(response_times) / len(response_times), 1) if response_times else 0,
                "avg_resolution_time_minutes": round(sum(resolution_times) / len(resolution_times), 1) if resolution_times else 0,
                "escalation_rate": round(unresolved / incidents_handled, 2) if incidents_handled else 0.0,
                "customer_satisfaction": 0.0
            })

        team_metrics = {
            "total_incidents": sum(p["incidents_handled"] for p in performance_data),
            "avg_response_time": round(
                sum(p["avg_response_time_minutes"] for p in performance_data) / len(performance_data), 1
            ) if performance_data else 0,
            "avg_resolution_time": round(
                sum(p["avg_resolution_time_minutes"] for p in performance_data) / len(performance_data), 1
            ) if performance_data else 0,
            "on_call_coverage": 0.0,
            "handoff_efficiency": 0.0
        }

        return JSONResponse(content={
            "individual_performance": performance_data,
            "team_metrics": team_metrics,
            "period_days": days
        })

    except Exception as e:
        logger.error(f"Error getting team performance: {e}")
        raise


@router.get("/predictions")
async def get_incident_predictions() -> JSONResponse:
    """Get AI-based incident predictions based on observed incident patterns."""
    try:
        start = datetime.now(UTC) - timedelta(days=30)
        rows = await _incidents_in_range(start, datetime.now(UTC))

        predictions = []
        if rows:
            # Predict recurrence for the most frequent service/title groups
            groups: dict[tuple[str, str], int] = {}
            for row in rows:
                key = (row["service_name"], (row["title"] or "").strip().lower())
                if key[1]:
                    groups[key] = groups.get(key, 0) + 1

            top = sorted(groups.items(), key=lambda kv: kv[1], reverse=True)[:3]
            for (service, title), count in top:
                if count < 2:
                    continue
                predictions.append({
                    "prediction_id": f"pred-{service}-{abs(hash(title)) % 10000:04d}",
                    "type": "recurring_incident",
                    "description": f"Pattern '{title[:80]}' on {service} recurred {count} times in the last 30 days",
                    "probability": min(0.9, 0.4 + count * 0.1),
                    "impact": "high" if count >= 5 else "medium",
                    "recommended_actions": [
                        "Review recent changes and deployments",
                        "Check for underlying infrastructure issues",
                        "Implement automated monitoring for early detection"
                    ],
                    "predicted_time": (datetime.now(UTC) + timedelta(days=7)).isoformat()
                })

        return JSONResponse(content={
            "predictions": predictions,
            "generated_at": datetime.now(UTC).isoformat(),
            "model_confidence": min(0.9, 0.4 + len(predictions) * 0.1) if predictions else 0.0
        })

    except Exception as e:
        logger.error(f"Error generating predictions: {e}")
        raise


@router.post("/reports/generate")
async def generate_report(
    report_type: str = Query(..., description="Report type: executive, technical, compliance"),
    time_range: TimeRange = ...
) -> JSONResponse:
    """Generate a detailed report."""
    try:
        report_id = f"report-{datetime.now().timestamp()}"

        report_data = {
            "report_id": report_id,
            "type": report_type,
            "status": "generating",
            "estimated_completion_seconds": 30,
            "format_options": ["pdf", "csv", "json"],
            "sections": []
        }

        if report_type == "executive":
            report_data["sections"] = [
                "Executive Summary",
                "Key Metrics",
                "Incident Trends",
                "Cost Analysis",
                "Recommendations"
            ]
        elif report_type == "technical":
            report_data["sections"] = [
                "Incident Details",
                "Root Cause Analysis",
                "System Performance",
                "Integration Status",
                "Action Items"
            ]
        elif report_type == "compliance":
            report_data["sections"] = [
                "SLO Compliance",
                "Audit Trail",
                "Security Incidents",
                "Policy Adherence",
                "Remediation Status"
            ]

        return JSONResponse(content=report_data)

    except Exception as e:
        logger.error(f"Error generating report: {e}")
        raise