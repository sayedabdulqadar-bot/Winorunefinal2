"""Telegram integration: webhook receiver, status, and interactive actions.

Security model
--------------
* The webhook endpoint verifies Telegram's shared secret token
  (``X-Telegram-Bot-Api-Secret-Token``) when ``TELEGRAM_WEBHOOK_SECRET`` is set.
* Every state-changing action (acknowledge / resolve / approve / reject) is
  authorized against ``TELEGRAM_AUTHORIZED_CHAT_IDS`` (falling back to the
  configured default ``TELEGRAM_CHAT_ID`` when the allowlist is empty).
* Updates are de-duplicated by Telegram ``update_id`` to protect against
  webhook replay.

The router never lets Telegram itself authorize infrastructure changes: the
approval manager / incident service remain the source of truth.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ...config import get_config
from ...services.incident_service import IncidentService
from ...services.telegram_notifier import get_telegram_notifier
from ...utils import get_logger

router = APIRouter(prefix="/telegram", tags=["telegram"])
logger = get_logger(__name__)
config = get_config()

# Bounded replay-protection cache of recently processed Telegram update IDs.
_MAX_TRACKED_UPDATES = 5000
_processed_updates: "OrderedDict[int, float]" = OrderedDict()


def _remember_update(update_id: int) -> bool:
    """Record an update ID. Returns False if it was already processed."""
    if update_id in _processed_updates:
        return False
    _processed_updates[update_id] = time.time()
    while len(_processed_updates) > _MAX_TRACKED_UPDATES:
        _processed_updates.popitem(last=False)
    return True


def _authorized_chat_ids() -> list[str]:
    raw = (config.telegram_authorized_chat_ids or "").strip()
    ids = [c.strip() for c in raw.split(",") if c.strip()]
    if ids:
        return ids
    default = (config.telegram_chat_id or "").strip()
    return [default] if default else []


def _is_authorized(chat_id: object) -> bool:
    """Return True when the chat is allowed to run incident actions."""
    if chat_id is None:
        return False
    return str(chat_id) in _authorized_chat_ids()


def _verify_secret(header_value: str | None) -> None:
    """Validate Telegram's secret token header when one is configured."""
    expected = (config.telegram_webhook_secret or "").strip()
    if not expected:
        # No secret configured: accept (setup mode) but log a warning.
        logger.warning("TELEGRAM_WEBHOOK_SECRET not set - Telegram webhook is unauthenticated")
        return
    if not header_value or header_value != expected:
        raise HTTPException(status_code=401, detail="Invalid Telegram webhook secret token")


class TelegramTestRequest(BaseModel):
    """Request body for the test-notification endpoint."""

    chat_id: str | None = None
    text: str | None = None


class SetWebhookRequest(BaseModel):
    """Request body for the set-webhook convenience endpoint."""

    webhook_url: str


# ---------------------------------------------------------------------------
# Status / setup
# ---------------------------------------------------------------------------
@router.get("/status")
async def telegram_status() -> JSONResponse:
    """Report Telegram configuration status and exact setup instructions."""
    notifier = get_telegram_notifier()
    token_configured = bool((config.telegram_bot_token or "").strip())
    chat_configured = bool((config.telegram_chat_id or "").strip())
    secret_configured = bool((config.telegram_webhook_secret or "").strip())
    authorized = _authorized_chat_ids()

    missing: list[str] = []
    if not token_configured:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not chat_configured:
        missing.append("TELEGRAM_CHAT_ID")
    if not secret_configured:
        missing.append("TELEGRAM_WEBHOOK_SECRET (recommended)")

    # Optionally confirm the token against Telegram (never leak the token).
    bot_identity = None
    if token_configured:
        me = await notifier.get_me()
        if me.get("success") and isinstance(me.get("data"), dict):
            data = me["data"]
            bot_identity = {"id": data.get("id"), "username": data.get("username")}

    ready = token_configured and chat_configured

    return JSONResponse(
        content={
            "enabled": notifier.enabled,
            "ready": ready,
            "configured": {
                "bot_token": token_configured,
                "chat_id": chat_configured,
                "webhook_secret": secret_configured,
                "authorized_chat_ids": authorized,
                "min_severity": config.telegram_min_severity,
                "dashboard_url": config.telegram_dashboard_url,
            },
            "bot_identity": bot_identity,
            "missing": missing,
            "webhook_path": "/api/v1/telegram/webhook",
            "setup_steps": [
                "1. Create a bot with @BotFather and copy the token.",
                "2. Set TELEGRAM_BOT_TOKEN in the backend environment.",
                "3. Add the bot to your chat/channel and get the chat id "
                "(message the bot, then check getUpdates, or use @userinfobot).",
                "4. Set TELEGRAM_CHAT_ID to that id.",
                "5. Set TELEGRAM_WEBHOOK_SECRET to a random string.",
                "6. Expose the backend publicly (e.g. ngrok) and call "
                "POST /api/v1/telegram/setup-webhook with the public base URL, "
                "or run: curl 'https://api.telegram.org/bot<TOKEN>/setWebhook' "
                "-d 'url=<PUBLIC_URL>/api/v1/telegram/webhook' "
                "-d 'secret_token=<SECRET>'.",
                "7. Optional: set TELEGRAM_AUTHORIZED_CHAT_IDS to restrict who can "
                "approve/reject/acknowledge from Telegram.",
            ],
        }
    )


@router.post("/test")
async def telegram_test(payload: TelegramTestRequest | None = None) -> JSONResponse:
    """Send a test message and report the *actual* Telegram delivery result."""
    notifier = get_telegram_notifier()
    if not (config.telegram_bot_token or "").strip():
        raise HTTPException(status_code=400, detail="TELEGRAM_BOT_TOKEN is not configured")
    body = payload or TelegramTestRequest()
    text = body.text or "✅ WinORune Telegram integration test - notifications are working."
    result = await notifier.send_message(text, chat_id=body.chat_id)
    return JSONResponse(status_code=200 if result.get("success") else 502, content=result)


@router.post("/setup-webhook")
async def telegram_setup_webhook(
    payload: SetWebhookRequest,
    x_winorune_key: str | None = Header(None),
) -> JSONResponse:
    """Register the Telegram webhook (guarded by the shared ingest key)."""
    configured_keys = [k.strip() for k in (config.client_ingest_key or "").split(",") if k.strip()]
    if not configured_keys or x_winorune_key not in configured_keys:
        raise HTTPException(status_code=401, detail="A valid X-WinORune-Key header is required")

    notifier = get_telegram_notifier()
    if not (config.telegram_bot_token or "").strip():
        raise HTTPException(status_code=400, detail="TELEGRAM_BOT_TOKEN is not configured")

    webhook_url = payload.webhook_url.rstrip("/")
    if not webhook_url.startswith("http"):
        raise HTTPException(status_code=400, detail="webhook_url must be an absolute http(s) URL")

    result = await notifier.set_webhook(webhook_url, secret_token=config.telegram_webhook_secret)
    return JSONResponse(status_code=200 if result.get("success") else 502, content=result)


# ---------------------------------------------------------------------------
# Webhook receiver
# ---------------------------------------------------------------------------
@router.post("/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(None),
) -> JSONResponse:
    """Receive Telegram updates and dispatch commands / button actions."""
    _verify_secret(x_telegram_bot_api_secret_token)

    try:
        update = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    update_id = update.get("update_id")
    if isinstance(update_id, int) and not _remember_update(update_id):
        logger.info(f"Ignoring duplicate Telegram update_id={update_id}")
        return JSONResponse(content={"ok": True, "duplicate": True})

    notifier = get_telegram_notifier()

    try:
        if "callback_query" in update:
            await _handle_callback_query(update["callback_query"], notifier)
        elif "message" in update:
            await _handle_message(update["message"], notifier)
    except Exception as exc:
        logger.error(f"Error handling Telegram update: {exc}", exc_info=True)

    # Telegram expects a fast 200 for every update.
    return JSONResponse(content={"ok": True})


async def _handle_message(message: dict, notifier) -> None:
    """Handle plain text commands sent to the bot."""
    chat_id = (message.get("chat") or {}).get("id")
    text = (message.get("text") or "").strip()
    if not text:
        return
    command = text.split()[0].split("@")[0].lower()

    if command in ("/start", "/help"):
        await notifier.send_message(
            "<b>WinORune on-call bot</b>\n\n"
            "I notify you about incidents and let you act on them.\n\n"
            "<b>Commands</b>\n"
            "/status - system + agent status\n"
            "/incidents - recent incidents\n"
            "/help - this message\n\n"
            "Use the inline buttons on incident alerts to acknowledge, resolve, "
            "or approve remediation.",
            chat_id=str(chat_id) if chat_id is not None else None,
        )
    elif command == "/status":
        await _reply_status(chat_id, notifier)
    elif command == "/incidents":
        await _reply_incidents(chat_id, notifier)
    else:
        await notifier.send_message(
            "Unknown command. Try /help, /status, or /incidents.",
            chat_id=str(chat_id) if chat_id is not None else None,
        )


async def _reply_status(chat_id, notifier) -> None:
    """Reply with a concise incident summary from the database."""
    target = str(chat_id) if chat_id is not None else None
    try:
        incidents, total = await IncidentService.list(page=1, page_size=100)
        active = sum(
            1
            for i in incidents
            if getattr(i.status, "value", str(i.status)) in ("triggered", "acknowledged", "resolving")
        )
        await notifier.send_message(
            "<b>WinORune status</b>\n\n"
            f"Total incidents (page): <b>{len(incidents)}</b>\n"
            f"Active: <b>{active}</b>\n"
            f"Reported total: <b>{total}</b>",
            chat_id=target,
        )
    except Exception as exc:
        await notifier.send_message(
            f"⚠️ Could not load status: {exc}",
            chat_id=target,
        )


async def _reply_incidents(chat_id, notifier) -> None:
    """Reply with the most recent incidents."""
    target = str(chat_id) if chat_id is not None else None
    try:
        incidents, _ = await IncidentService.list(page=1, page_size=5)
        if not incidents:
            await notifier.send_message("No incidents recorded.", chat_id=target)
            return
        lines = ["<b>Recent incidents</b>", ""]
        for inc in incidents:
            sev = getattr(inc.severity, "value", str(inc.severity))
            status = getattr(inc.status, "value", str(inc.status))
            lines.append(f"• <code>{inc.id}</code> [{sev}/{status}] {_safe(inc.title)}")
        await notifier.send_message("\n".join(lines), chat_id=target)
    except Exception as exc:
        await notifier.send_message(f"⚠️ Could not load incidents: {exc}", chat_id=target)


async def _handle_callback_query(callback: dict, notifier) -> None:
    """Handle inline-button presses with real backend actions."""
    callback_id = callback.get("id")
    data = callback.get("data") or ""
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")
    from_user = callback.get("from") or {}
    actor = from_user.get("username") or from_user.get("first_name") or str(from_user.get("id"))

    parts = data.split(":")
    if len(parts) < 3:
        await notifier.answer_callback_query(callback_id, "Unsupported action")
        return

    kind, entity_id, action = parts[0], parts[1], parts[2]

    if not _is_authorized(chat_id):
        logger.warning(f"Unauthorized Telegram action attempt by chat_id={chat_id} actor={actor}")
        await notifier.answer_callback_query(
            callback_id,
            "⛔ You are not authorized to act on incidents.",
            show_alert=True,
        )
        return

    try:
        if kind == "inc":
            text = await _apply_incident_action(entity_id, action, actor)
        elif kind == "appr":
            text = await _apply_approval_action(entity_id, action, actor)
        elif kind == "mode":
            text = await _apply_mode_action(entity_id, action, actor)
        else:
            text = "Unsupported action"
    except Exception as exc:
        logger.error(f"Telegram action {data} failed: {exc}", exc_info=True)
        text = f"⚠️ Action failed: {exc}"

    await notifier.answer_callback_query(callback_id, text)
    if message_id is not None and chat_id is not None:
        await _update_message_after_action(notifier, chat_id, message_id, message, text)


async def _apply_incident_action(incident_id: str, action: str, actor: str) -> str:
    """Apply an acknowledge/resolve/escalate action to an incident."""
    incident = await IncidentService.get(incident_id)
    if not incident:
        return f"Incident {incident_id} not found"

    now = datetime.now(UTC)
    status_map = {"ack": "acknowledged", "resolve": "resolved", "escalate": "escalated"}

    old_status = getattr(incident.status, "value", str(incident.status))
    if action == "ack":
        from ..schemas import IncidentStatus

        incident.status = IncidentStatus.ACKNOWLEDGED
        incident.assignee = incident.assignee or actor
        incident.timeline.append(
            {
                "timestamp": now.isoformat(),
                "event": "acknowledged",
                "description": f"Incident acknowledged via Telegram by {actor}",
                "user": actor,
            }
        )
        await IncidentService.update(incident)
        await _sync_dashboard_status(incident_id, "acknowledged")
        return f"✅ Acknowledged by {actor}"

    if action == "resolve":
        from ..schemas import IncidentStatus

        incident.status = IncidentStatus.RESOLVED
        incident.resolved_at = now
        incident.resolution = incident.resolution or f"Resolved via Telegram by {actor}"
        incident.timeline.append(
            {
                "timestamp": now.isoformat(),
                "event": "resolved",
                "description": f"Incident resolved via Telegram by {actor}",
                "user": actor,
            }
        )
        await IncidentService.update(incident)
        await _sync_dashboard_status(incident_id, "resolved")
        return f"✅ Resolved by {actor}"

    if action == "escalate":
        incident.timeline.append(
            {
                "timestamp": now.isoformat(),
                "event": "escalated",
                "description": f"Incident escalated via Telegram by {actor}",
                "user": actor,
            }
        )
        await IncidentService.update(incident)
        return f"🚨 Escalated by {actor}"

    return f"Unknown incident action '{action}' (was {old_status})"


async def _apply_mode_action(incident_id: str, action: str, actor: str) -> str:
    """Switch an incident between manual handling and autonomous remediation."""
    incident = await IncidentService.get(incident_id)
    if not incident:
        return f"Incident {incident_id} not found"

    now = datetime.now(UTC)
    if action == "manual":
        from ..schemas import IncidentStatus

        incident.status = IncidentStatus.ACKNOWLEDGED
        incident.assignee = incident.assignee or actor
        incident.timeline.append(
            {
                "timestamp": now.isoformat(),
                "event": "handling_mode_changed",
                "description": f"Switched to MANUAL handling via Telegram by {actor}",
                "user": actor,
            }
        )
        await IncidentService.update(incident)
        await _sync_dashboard_status(incident_id, "acknowledged")
        return f"🖐 Manual handling enabled by {actor}"

    if action == "autonomous":
        incident.timeline.append(
            {
                "timestamp": now.isoformat(),
                "event": "handling_mode_changed",
                "description": f"Autonomous remediation requested via Telegram by {actor}",
                "user": actor,
            }
        )
        try:
            await IncidentService.update(incident)
        except Exception as exc:
            logger.warning(f"Could not record autonomous request for {incident_id}: {exc}")

        import asyncio

        asyncio.create_task(_run_autonomous_remediation(incident))
        return f"🤖 Autonomous remediation started by {actor}"

    return f"Unknown handling mode '{action}'"


async def _run_autonomous_remediation(incident) -> None:
    """Run the WinORune agent against an incident (fire-and-forget)."""
    from ...services.telegram_notifier import get_telegram_notifier

    notifier = get_telegram_notifier()
    try:
        from ..webhooks import get_agent_trigger, post_incident_to_slack

        trigger = await get_agent_trigger()
        result = await trigger.trigger_oncall_agent(incident)
        try:
            await post_incident_to_slack(incident, result)
        except Exception:
            pass

        analysis = None
        if isinstance(result, dict):
            agent_response = result.get("agent_response")
            if isinstance(agent_response, dict):
                analysis = agent_response.get("analysis")
            analysis = analysis or result.get("analysis")

        severity = getattr(getattr(incident, "severity", None), "value", str(getattr(incident, "severity", "high")))
        if analysis:
            await notifier.notify_analysis_ready(
                incident_id=incident.id,
                title=incident.title,
                severity=severity,
                ai_analysis=analysis if isinstance(analysis, str) else str(analysis),
                service=getattr(incident, "service_name", None),
                status="analyzed",
            )
        else:
            await notifier.notify_remediation(
                incident_id=incident.id,
                title=incident.title,
                severity=severity,
                action="autonomous analysis",
                result="Agent completed but returned no analysis.",
                success=False,
            )
    except Exception as exc:
        logger.error(f"Autonomous remediation failed for {getattr(incident, 'id', '?')}: {exc}", exc_info=True)
        try:
            await notifier.notify_remediation(
                incident_id=str(getattr(incident, "id", "?")),
                title=str(getattr(incident, "title", "Incident")),
                severity=str(getattr(getattr(incident, "severity", None), "value", "high")),
                action="autonomous analysis",
                result=f"Failed: {exc}",
                success=False,
            )
        except Exception:
            pass


async def _sync_dashboard_status(incident_id: str, status: str) -> None:
    """Best-effort sync of an incident status to the dashboard table."""
    try:
        from ...services.dashboard_sync_service import update_incident_status

        await update_incident_status(incident_id, status)
    except Exception as exc:
        logger.warning(f"Could not sync dashboard status for {incident_id}: {exc}")


async def _apply_approval_action(approval_id: str, action: str, actor: str) -> str:
    """Approve or reject a pending remediation approval."""
    from ...approval_manager import approval_manager

    if action == "approve":
        ok = approval_manager.approve_action(approval_id)
        return f"✅ Approved by {actor}" if ok else "Approval not found or already processed"
    if action == "reject":
        ok = approval_manager.reject_action(approval_id)
        return f"❌ Rejected by {actor}" if ok else "Approval not found or already processed"
    return f"Unknown approval action '{action}'"


async def _update_message_after_action(notifier, chat_id, message_id, message: dict, outcome: str) -> None:
    """Annotate the original alert after an action was taken."""
    original = message.get("text") or ""
    if not original:
        return
    note = f"\n\n➡️ <i>{_safe(outcome)}</i>"
    await notifier.edit_message_text(
        chat_id=str(chat_id),
        message_id=message_id,
        text=original + note,
        reply_markup={"inline_keyboard": []},
    )


def _safe(value: object) -> str:
    """HTML-escape a value for Telegram messages."""
    import html

    return html.escape(str(value if value is not None else ""))
