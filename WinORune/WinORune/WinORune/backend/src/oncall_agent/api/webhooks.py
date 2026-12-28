"""PagerDuty webhook endpoints."""

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from src.oncall_agent.api.dependencies import get_user_from_request
from src.oncall_agent.api.log_streaming import log_stream_manager
from src.oncall_agent.api.models import (
    PagerDutyIncidentData,
    PagerDutyService,
    PagerDutyWebhookPayload,
)
from src.oncall_agent.api.oncall_agent_trigger import OncallAgentTrigger
from src.oncall_agent.api.schemas import Incident, IncidentStatus, Severity
from src.oncall_agent.config import get_config
from src.oncall_agent.services import agent_settings_service
from src.oncall_agent.services.dashboard_sync_service import (
    record_ai_action,
    sync_incident_to_dashboard,
    update_incident_status,
)
from src.oncall_agent.services.incident_service import (
    AnalysisService,
    IncidentService,
)
from src.oncall_agent.services.slack_notifier import get_slack_notifier
from src.oncall_agent.utils import get_logger

router = APIRouter(prefix="/webhook", tags=["webhooks"])
logger = get_logger(__name__)
config = get_config()

# Global trigger instance
agent_trigger: OncallAgentTrigger | None = None

UTC = timezone.utc


async def get_agent_trigger() -> OncallAgentTrigger:
    """Get or create the agent trigger instance."""
    global agent_trigger
    if agent_trigger is None:
        agent_trigger = OncallAgentTrigger(use_enhanced=True)
        await agent_trigger.initialize()
    return agent_trigger


async def post_incident_to_slack(incident, result: dict[str, Any]) -> None:
    """Post the AI analysis to Slack after an incident is processed."""
    try:
        slack_notifier = get_slack_notifier()
        if not slack_notifier.enabled:
            return
        agent_response = result.get("agent_response", {}) if isinstance(result, dict) else {}
        analysis = agent_response.get("analysis") if isinstance(agent_response, dict) else None
        if not analysis:
            return
        severity = "high" if getattr(incident, "urgency", "medium") == "high" else "medium"
        slack_result = await slack_notifier.post_incident_analysis(
            incident_id=incident.id,
            title=incident.title,
            severity=severity,
            analysis=analysis
        )
        if slack_result.get("success"):
            logger.info(f"📢 Posted incident analysis to Slack for {incident.id}")
        else:
            logger.warning(f"Failed to post to Slack: {slack_result.get('error')}")
    except Exception as slack_err:
        logger.error(f"Error posting to Slack: {slack_err}")


def _incident_severity_for_telegram(incident) -> str:
    """Derive a severity string for Telegram from a PagerDuty incident."""
    urgency = getattr(incident, "urgency", None) or "medium"
    return "high" if str(urgency).lower() == "high" else "medium"


async def _notify_telegram_detected(incident, severity: str, source: str = "pagerduty") -> None:
    """Best-effort Telegram notification for a newly detected incident."""
    try:
        from src.oncall_agent.services.telegram_notifier import get_telegram_notifier

        service = getattr(getattr(incident, "service", None), "name", None) or "Unknown Service"
        await get_telegram_notifier().notify_incident_detected(
            incident_id=str(getattr(incident, "id", "")),
            title=str(getattr(incident, "title", "")),
            severity=severity,
            description=getattr(incident, "description", "") or "",
            service=service,
            source=source,
            status="triggered",
        )
    except Exception as exc:
        logger.warning(f"Telegram detected notification failed: {exc}")


async def _notify_telegram_analysis(incident, result, severity: str) -> None:
    """Best-effort Telegram notification when AI analysis is ready."""
    try:
        from src.oncall_agent.services.telegram_notifier import get_telegram_notifier

        analysis = None
        if isinstance(result, dict):
            agent_response = result.get("agent_response")
            if isinstance(agent_response, dict):
                analysis = agent_response.get("analysis")
            analysis = analysis or result.get("analysis")
        if not analysis:
            return
        if not isinstance(analysis, str):
            analysis = str(analysis)
        service = getattr(getattr(incident, "service", None), "name", None)
        await get_telegram_notifier().notify_analysis_ready(
            incident_id=str(getattr(incident, "id", "")),
            title=str(getattr(incident, "title", "")),
            severity=severity,
            ai_analysis=analysis,
            service=service,
            status="analyzed",
        )
    except Exception as exc:
        logger.warning(f"Telegram analysis notification failed: {exc}")


def verify_pagerduty_signature(payload: bytes, signature: str, secret: str) -> bool:
    """Verify PagerDuty webhook signature."""
    if not secret:
        return True  # Skip verification if no secret configured

    # Handle PagerDuty V3 signature format: v1=<signature>
    if signature and signature.startswith('v1='):
        signature = signature[3:]  # Remove 'v1=' prefix

    expected = hmac.new(
        secret.encode('utf-8'),
        payload,
        hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(expected, signature)


async def record_alert_usage(user_id: str, incident_id: str, alert_type: str = "pagerduty"):
    """Record alert usage for the user."""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                "http://localhost:8000/api/v1/alert-tracking/record",
                json={
                    "user_id": user_id,
                    "alert_type": alert_type,
                    "incident_id": incident_id,
                    "metadata": {"source": "pagerduty_webhook"}
                }
            )
            if response.status_code == 403:
                # Alert limit reached
                logger.warning(f"Alert limit reached for user {user_id}")
                return False, response.json()
            elif response.status_code == 200:
                data = response.json()
                logger.info(f"Alert recorded: {data['alerts_used']}/{data.get('alerts_remaining', 'unlimited')} used")
                return True, data
            else:
                logger.error(f"Failed to record alert usage: {response.status_code}")
                return True, None  # Don't block on tracking failures
    except Exception as e:
        logger.error(f"Error recording alert usage: {e}")
        return True, None  # Don't block on tracking failures


@router.post("/pagerduty")
async def pagerduty_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_pagerduty_signature: str | None = Header(None)
) -> JSONResponse:
    """
    Handle PagerDuty webhook events.

    Processes incident.triggered events and automatically triggers the WinORune agent.
    """
    logger.info("=" * 80)
    logger.info("📨 PAGERDUTY WEBHOOK RECEIVED!")
    logger.info("=" * 80)

    try:
        # Get raw body for signature verification
        body = await request.body()

        # Verify signature if configured
        webhook_secret = getattr(config, 'pagerduty_webhook_secret', None)
        if webhook_secret and x_pagerduty_signature:
            if not verify_pagerduty_signature(body, x_pagerduty_signature, webhook_secret):
                logger.warning("Invalid PagerDuty webhook signature")
                raise HTTPException(status_code=401, detail="Invalid signature")

        # Parse payload
        payload_dict = await request.json()

        # Log the raw payload for debugging
        # logger.debug(f"Raw webhook payload: {payload_dict}")

        # Detect if this is a V3 webhook
        logger.info(f"Webhook payload keys: {list(payload_dict.keys())}")
        if 'event' in payload_dict and isinstance(payload_dict['event'], dict):
            # V3 webhook format
            from src.oncall_agent.api.models import PagerDutyV3WebhookPayload
            v3_payload = PagerDutyV3WebhookPayload(**payload_dict)

            logger.info(f"Received PagerDuty V3 webhook: {v3_payload.event.event_type}")

            # Get agent trigger
            trigger = await get_agent_trigger()

            # Process V3 event
            event_data = v3_payload.event.data
            results = []

            # Handle incident events
            if v3_payload.event.event_type.startswith('incident.'):
                incident_data = event_data.get('incident', event_data)

                # Handle different incident statuses
                incident_status = incident_data.get('status')
                incident_id = incident_data.get('id')

                if incident_status == 'resolved':
                    # Log incident resolution
                    logger.info(f"Incident {incident_id} resolved")

                    # Update incident status in database
                    try:
                        existing_incident = await IncidentService.get(incident_id)
                        if existing_incident:
                            existing_incident.status = IncidentStatus.RESOLVED
                            existing_incident.resolved_at = datetime.now(UTC)
                            await IncidentService.update(existing_incident)
                    except Exception as db_err:
                        logger.warning(f"Could not update incident status in DB: {db_err}")

                    # Update dashboard incident status
                    try:
                        await update_incident_status(incident_id, "resolved")
                        logger.info(f"Updated dashboard incident status: {incident_id}")
                    except Exception as sync_err:
                        logger.warning(f"Could not update dashboard incident status: {sync_err}")

                    # Send resolution log to frontend
                    resolved_by = 'System'
                    if v3_payload.event.agent:
                        resolved_by = v3_payload.event.agent.summary or v3_payload.event.agent.type or 'Unknown'

                    await log_stream_manager.log_success(
                        f"✅ Incident resolved: {incident_data.get('title', 'Unknown')}",
                        incident_id=incident_id,
                        stage="incident_resolved",
                        progress=1.0,
                        metadata={
                            "event_type": v3_payload.event.event_type,
                            "resolved_by": resolved_by,
                            "resolved_at": v3_payload.event.occurred_at.isoformat()
                        }
                    )

                    return JSONResponse(
                        status_code=200,
                        content={"status": "success", "message": "Incident resolution logged"}
                    )

                elif incident_status != 'triggered':
                    logger.info(f"Skipping incident {incident_id} with status {incident_status}")
                    return JSONResponse(
                        status_code=200,
                        content={"status": "success", "message": "Incident not in triggered state"}
                    )

                # Extract service info - handle multiple formats
                service_data = incident_data.get('service', {})
                service_name = (
                    service_data.get('name') or
                    service_data.get('summary') or
                    service_data.get('description') or
                    'Unknown Service'
                )
                service_id = service_data.get('id', 'unknown')

                # Extract assignee info from assignments
                assignee = None
                assignments = incident_data.get('assignments', [])
                if assignments and len(assignments) > 0:
                    first_assignment = assignments[0]
                    assignee_data = first_assignment.get('assignee', {})
                    assignee = (
                        assignee_data.get('name') or
                        assignee_data.get('summary') or
                        assignee_data.get('email')
                    )

                # Convert V3 incident to our format
                incident = PagerDutyIncidentData(
                    id=incident_data.get('id'),
                    incident_number=incident_data.get('incident_number') or incident_data.get('number', 0),
                    title=incident_data.get('title', 'Unknown'),
                    description=incident_data.get('description'),
                    created_at=incident_data.get('created_at', v3_payload.event.occurred_at),
                    status=incident_data.get('status', 'triggered'),
                    incident_key=incident_data.get('incident_key'),
                    service=PagerDutyService(
                        id=service_id,
                        name=service_name
                    ) if service_data else None,
                    urgency=incident_data.get('urgency', 'high'),
                    html_url=incident_data.get('html_url', '')
                )

                # Get user from request headers (falls back to default user if no Authentik headers)
                current_user = await get_user_from_request(request)
                user_id = current_user.user_id
                allowed = True
                usage_data = None

                if not allowed:
                    # Alert limit reached
                    logger.warning(f"Alert limit reached for user {user_id}, incident {incident.id} not processed")

                    # Send limit reached notification
                    await log_stream_manager.log_warning(
                        "⚠️ Alert limit reached for user. Upgrade required.",
                        incident_id=incident.id,
                        stage="alert_limit_reached",
                        metadata={
                            "alerts_used": usage_data.get("detail", {}).get("alerts_used", 0),
                            "alerts_limit": usage_data.get("detail", {}).get("alerts_limit", 3),
                            "account_tier": usage_data.get("detail", {}).get("account_tier", "free")
                        }
                    )

                    return JSONResponse(
                        status_code=403,
                        content={
                            "status": "limit_reached",
                            "message": "Alert limit reached. Please upgrade your subscription.",
                            "usage": usage_data.get("detail", {})
                        }
                    )

                # Process incident
                await log_stream_manager.log_info(
                    f"🔍 Processing incident: {incident.title}",
                    incident_id=incident.id,
                    stage="webhook_received",
                    metadata={
                        "service": incident.service.name if incident.service else "Unknown",
                        "urgency": incident.urgency,
                        "alerts_used": usage_data.get("alerts_used") if usage_data else None
                    }
                )

                # Store incident in database
                db_incident = Incident(
                    id=incident.id,
                    title=incident.title,
                    description=incident.description or "",
                    severity=Severity.HIGH if incident.urgency == 'high' else Severity.MEDIUM,
                    status=IncidentStatus.TRIGGERED,
                    service_name=incident.service.name if incident.service else "Unknown Service",
                    alert_source="pagerduty",
                    assignee=assignee,  # Use extracted assignee
                    created_at=datetime.now(UTC),
                    metadata={
                        "source_id": incident.id,
                        "urgency": incident.urgency,
                        "html_url": incident.html_url,
                        "userId": int(user_id) if user_id.isdigit() else 1
                    }
                )
                try:
                    await IncidentService.create(db_incident)
                except Exception as db_err:
                    logger.warning(f"Could not store incident in DB: {db_err}")

                # Sync to dashboard table for frontend
                dashboard_incident_id = None
                try:
                    # Let sync use the default user to avoid foreign key constraint errors
                    dashboard_incident_id = await sync_incident_to_dashboard(
                        source_id=incident.id,
                        title=incident.title,
                        description=incident.description or "",
                        severity="high" if incident.urgency == 'high' else "medium",
                        status="triggered",
                        source="pagerduty",
                        user_id=None,
                        metadata={
                            "urgency": incident.urgency,
                            "html_url": incident.html_url,
                            "service": incident.service.name if incident.service else "Unknown"
                        }
                    )
                    logger.info(f"Synced incident to dashboard: {dashboard_incident_id}")
                except Exception as sync_err:
                    logger.warning(f"Could not sync incident to dashboard: {sync_err}")

                # Telegram notification: alert responders immediately.
                await _notify_telegram_detected(incident, "high" if incident.urgency == 'high' else "medium")

                # Check if AI agent is enabled before processing
                # ENV VAR takes precedence over UI toggle
                env_ai_enabled = config.ai_agent_enabled
                if not env_ai_enabled:
                    # AI agent is disabled via ENV VAR - this takes precedence
                    logger.info(f"⏸️ AI agent is DISABLED via ENV VAR (AI_AGENT_ENABLED=false) - skipping analysis for incident: {incident.id}")
                    await log_stream_manager.log_info(
                        "⏸️ AI agent is disabled via environment variable - incident logged but not analyzed",
                        incident_id=incident.id,
                        stage="ai_agent_disabled",
                        metadata={
                            "ai_agent_enabled": False,
                            "reason": "AI_AGENT_ENABLED environment variable is set to false"
                        }
                    )

                    return JSONResponse(
                        status_code=200,
                        content={
                            "status": "skipped",
                            "event_type": v3_payload.event.event_type,
                            "incident_id": incident.id,
                            "message": "AI agent is disabled via environment variable. Incident logged but not analyzed.",
                            "ai_agent_enabled": False,
                            "disabled_by": "environment_variable"
                        }
                    )

                # Check UI toggle (only if ENV VAR allows)
                ui_ai_enabled = await agent_settings_service.is_ai_agent_enabled(user_id=1)
                if not ui_ai_enabled:
                    # AI agent is disabled via UI toggle
                    logger.info(f"⏸️ AI agent is DISABLED via UI toggle - skipping analysis for incident: {incident.id}")
                    await log_stream_manager.log_info(
                        "⏸️ AI agent is disabled via UI toggle - incident logged but not analyzed",
                        incident_id=incident.id,
                        stage="ai_agent_disabled",
                        metadata={
                            "ai_agent_enabled": False,
                            "reason": "AI agent toggle is OFF in UI"
                        }
                    )

                    return JSONResponse(
                        status_code=200,
                        content={
                            "status": "skipped",
                            "event_type": v3_payload.event.event_type,
                            "incident_id": incident.id,
                            "message": "AI agent is disabled via UI toggle. Incident logged but not analyzed.",
                            "ai_agent_enabled": False,
                            "disabled_by": "ui_toggle"
                        }
                    )

                # Process incident via agent in background to avoid webhook timeout
                logger.info(f"🤖 Processing incident via agent (background): {incident.id}")

                # Add AI processing to background tasks so webhook returns immediately
                async def process_in_background(incident_obj, trigger_obj):
                    try:
                        result = await trigger_obj.trigger_oncall_agent(incident_obj)
                        logger.info(f"📊 Background AI processing complete for {incident_obj.id}")

                        # Post analysis to Slack after processing completes
                        await post_incident_to_slack(incident_obj, result)

                        # Notify Telegram that AI analysis is ready
                        await _notify_telegram_analysis(incident_obj, result, _incident_severity_for_telegram(incident_obj))

                        # Store result in DB
                        try:
                            from src.oncall_agent.services.dashboard_sync_service import record_ai_action
                            # Extract analysis from result
                            analysis = result.get("agent_response", {}).get("analysis", "") if isinstance(result, dict) else str(result)
                            description = f"AI analyzed incident: {incident_obj.title}"
                            if len(analysis) > 200:
                                description += f" | First 200 chars: {analysis[:200]}..."
                            await record_ai_action(
                                action="incident_analysis",
                                description=description,
                                incident_id=None,
                                user_id=None,
                                status="completed",
                                metadata={
                                    "alert_id": incident_obj.id,
                                    "ai_mode": result.get("agent_response", {}).get("ai_mode", "yolo") if isinstance(result, dict) else "yolo"
                                }
                            )
                        except Exception as db_err:
                            logger.warning(f"Could not record AI action: {db_err}")
                    except Exception as ai_err:
                        logger.error(f"Background AI processing failed for {incident_obj.id}: {ai_err}")

                background_tasks.add_task(process_in_background, incident, trigger)

                # Return immediately - AI will process in background
                results.append({
                    "status": "accepted",
                    "incident_id": incident.id,
                    "message": "Incident received, AI analysis running in background",
                    "alert_id": incident.id
                })

            return JSONResponse(
                status_code=200,
                content={
                    "status": "success",
                    "event_type": v3_payload.event.event_type,
                    "incidents_processed": len(results),
                    "results": results
                }
            )

        else:
            # Legacy webhook format
            payload = PagerDutyWebhookPayload(**payload_dict)
            logger.info(f"Received PagerDuty webhook with {len(payload.messages)} messages")

            # Process each message
            results = []
            trigger = await get_agent_trigger()

            for message in payload.messages:
                event = message.event
                incident = message.incident

                logger.info(f"Processing event: {event} for incident: {incident.incident_number}")

                # Only process triggered incidents
                if event == "incident.trigger":
                    # Get user from request headers (falls back to default user if no Authentik headers)
                    current_user = await get_user_from_request(request)
                    user_id = current_user.user_id
                    allowed = True
                    usage_data = None

                    if not allowed:
                        # Alert limit reached
                        logger.warning(f"Alert limit reached for user {user_id}, incident {incident.id} not processed")

                        # Send limit reached notification
                        await log_stream_manager.log_warning(
                            "⚠️ Alert limit reached for user. Upgrade required.",
                            incident_id=incident.id,
                            stage="alert_limit_reached",
                            metadata={
                                "alerts_used": usage_data.get("detail", {}).get("alerts_used", 0),
                                "alerts_limit": usage_data.get("detail", {}).get("alerts_limit", 3),
                                "account_tier": usage_data.get("detail", {}).get("account_tier", "free")
                            }
                        )

                        return JSONResponse(
                            status_code=403,
                            content={
                                "status": "limit_reached",
                                "message": "Alert limit reached. Please upgrade your subscription.",
                                "usage": usage_data.get("detail", {})
                            }
                        )

                    # Process incident
                    await log_stream_manager.log_info(
                        f"🔍 Processing incident: {incident.title}",
                        incident_id=incident.id,
                        stage="webhook_received",
                        metadata={
                            "service": incident.service.name if incident.service else "Unknown",
                            "urgency": incident.urgency,
                            "event": event,
                            "alerts_used": usage_data.get("alerts_used") if usage_data else None
                        }
                    )

                    # Store incident in database
                    db_incident = Incident(
                        id=incident.id,
                        title=incident.title,
                        description=incident.description or "",
                        severity=Severity.HIGH if incident.urgency == 'high' else Severity.MEDIUM,
                        status=IncidentStatus.TRIGGERED,
                        service_name=incident.service.name if hasattr(incident, 'service') and incident.service else "Unknown Service",
                        alert_source="pagerduty",
                        created_at=datetime.now(UTC),
                        metadata={
                            "source_id": incident.id,
                            "urgency": getattr(incident, 'urgency', 'medium'),
                            "userId": int(user_id) if user_id.isdigit() else 1
                        }
                    )
                    try:
                        await IncidentService.create(db_incident)
                    except Exception as db_err:
                        logger.warning(f"Could not store incident in DB: {db_err}")

                    # Sync to dashboard table for frontend
                    dashboard_incident_id = None
                    try:
                        dashboard_incident_id = await sync_incident_to_dashboard(
                            source_id=incident.id,
                            title=incident.title,
                            description=incident.description or "",
                            severity="high" if getattr(incident, 'urgency', 'medium') == 'high' else "medium",
                            status="triggered",
                            source="pagerduty",
                            user_id=int(user_id) if user_id.isdigit() else None,
                            metadata={
                                "urgency": getattr(incident, 'urgency', 'medium'),
                                "service": incident.service.name if hasattr(incident, 'service') and incident.service else "Unknown"
                            }
                        )
                        logger.info(f"Synced incident to dashboard: {dashboard_incident_id}")
                    except Exception as sync_err:
                        logger.warning(f"Could not sync incident to dashboard: {sync_err}")

                    # Telegram notification: alert responders immediately.
                    await _notify_telegram_detected(incident, "high" if getattr(incident, 'urgency', 'medium') == 'high' else "medium")

                    # Check if AI agent is enabled before processing
                    # ENV VAR takes precedence over UI toggle
                    env_ai_enabled = config.ai_agent_enabled
                    if not env_ai_enabled:
                        logger.info(f"⏸️ AI agent is DISABLED via ENV VAR (AI_AGENT_ENABLED=false) - skipping analysis for incident: {incident.id}")
                        await log_stream_manager.log_info(
                            "⏸️ AI agent is disabled via environment variable - incident logged but not analyzed",
                            incident_id=incident.id,
                            stage="ai_agent_disabled",
                            metadata={
                                "ai_agent_enabled": False,
                                "reason": "AI_AGENT_ENABLED environment variable is set to false"
                            }
                        )
                        continue

                    ui_ai_enabled = await agent_settings_service.is_ai_agent_enabled(user_id=1)
                    if not ui_ai_enabled:
                        logger.info(f"⏸️ AI agent is DISABLED via UI toggle - skipping analysis for incident: {incident.id}")
                        await log_stream_manager.log_info(
                            "⏸️ AI agent is disabled via UI toggle - incident logged but not analyzed",
                            incident_id=incident.id,
                            stage="ai_agent_disabled",
                            metadata={
                                "ai_agent_enabled": False,
                                "reason": "AI agent toggle is OFF in UI"
                            }
                        )
                        continue

                    # Process with agent
                    logger.info(f"🤖 Triggering WinORune agent for incident: {incident.id}")
                    result = await trigger.trigger_oncall_agent(incident)
                    results.append(result)

                    # Post analysis to Slack after processing completes
                    await post_incident_to_slack(incident, result)

                    # Notify Telegram that AI analysis is ready
                    await _notify_telegram_analysis(incident, result, _incident_severity_for_telegram(incident))

                    # Log the result
                    await log_stream_manager.log_success(
                        "✅ Incident processed successfully",
                        incident_id=incident.id,
                        stage="agent_triggered",
                        progress=0.5,
                        metadata={"agent_result": result}
                    )

                    logger.info(f"✅ Agent triggered successfully: {result}")
                else:
                    logger.info(f"Skipping event {event} - only processing incident.trigger events")

            return JSONResponse(
                status_code=200,
                content={
                    "status": "success",
                    "message": f"Processed {len(results)} incidents",
                    "results": results
                }
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error processing webhook: {e}", exc_info=True)

        # Log error to frontend
        await log_stream_manager.log_error(
            f"❌ Error processing webhook: {str(e)}",
            stage="webhook_error",
            metadata={"error": str(e)}
        )

        raise HTTPException(status_code=500, detail=str(e))


@router.post("/pagerduty/test")
async def pagerduty_test_event(
    background_tasks: BackgroundTasks
) -> JSONResponse:
    """
    Trigger a test PagerDuty incident and immediately resolve it.

    This endpoint is used by the frontend "Simulate Test Event" button.
    It sends a test event via the PagerDuty Events V2 API with a unique
    dedup key and IMMEDIATELY resolves it so the on-call engineer is
    not disturbed. The AI agent analyzes and auto-resolves it.
    """
    try:
        from src.oncall_agent.pagerduty_client import PagerDutyClient

        dedup_key = f"test-winorune-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
        summary = "(TEST BY SKY) WinORune demo simulation - please ignore"

        # Construct a synthetic incident payload the webhook handler understands
        async def simulate_webhook_and_resolve():
            try:
                incident_id = None
                async with PagerDutyClient() as client:
                    # Step 1: trigger the test event
                    trigger_result = await client.trigger_event(
                        summary=summary,
                        severity="warning",
                        source="WinORune-test-button",
                        dedup_key=dedup_key,
                        custom_details={
                            "test": True,
                            "triggered_by": "winorune-demo-ui",
                            "incident_type": "kubernetes_crashloop"
                        }
                    )

                    if "error" in trigger_result:
                        await log_stream_manager.log_warning(
                            f"⚠️ Could not trigger test event: {trigger_result['error']}",
                            stage="test_event",
                            metadata=trigger_result
                        )
                        return

                    incident_id = trigger_result.get("dedup_key", dedup_key)

                    # Step 2: Stream the simulated webhook to the frontend
                    await log_stream_manager.log_info(
                        f"📨 TEST WEBHOOK RECEIVED: {summary}",
                        incident_id=incident_id,
                        stage="webhook_received",
                        progress=0.1,
                        metadata={"webhook_type": "incident.triggered", "service": "winorune-demo"}
                    )

                    # Step 3: Resolve the test incident immediately to avoid disturbing on-call
                    resolve_result = await client.resolve_event(dedup_key=dedup_key)

                    if "error" in resolve_result:
                        await log_stream_manager.log_warning(
                            "⚠️ Test event created but could NOT auto-resolve. Please resolve manually!",
                            incident_id=incident_id,
                            stage="test_event",
                            progress=1.0,
                            metadata=resolve_result
                        )
                    else:
                        await log_stream_manager.log_success(
                            "✅ TEST EVENT SENT AND AUTO-RESOLVED",
                            incident_id=incident_id,
                            stage="test_event",
                            progress=1.0,
                            metadata={"dedup_key": dedup_key}
                        )
            except Exception as e:
                logger.error(f"Error in test event background task: {e}")

        background_tasks.add_task(simulate_webhook_and_resolve)

        return JSONResponse(
            status_code=200,
            content={
                "status": "success",
                "message": "Test event sent (trigger + auto-resolve)",
                "dedup_key": dedup_key,
                "summary": summary
            }
        )
    except Exception as e:
        logger.error(f"Error triggering test event: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/pagerduty/status")
async def webhook_status() -> dict[str, Any]:
    """Get PagerDuty webhook configuration status."""
    api_key_configured = bool(getattr(config, 'pagerduty_api_key', None))

    return {
        "webhook_enabled": config.pagerduty_enabled,
        "secret_configured": bool(getattr(config, 'pagerduty_webhook_secret', None)),
        "api_key_configured": api_key_configured,
        "user_email_configured": bool(getattr(config, 'pagerduty_user_email', None)),
        "webhook_url": f"{config.api_host}:{config.api_port}/webhook/pagerduty",
        "agent_status": {
            "initialized": agent_trigger is not None,
            "agent_available": agent_trigger is not None
        },
        "features": {
            "webhook_receiving": True,  # Always available
            "incident_acknowledgment": api_key_configured,
            "incident_resolution": api_key_configured,
            "incident_notes": api_key_configured
        },
        "note": "API key is optional. Without it, incidents will be received and processed, but cannot be updated in PagerDuty."
    }

