"""Telegram notification + interactive action service for WinORune.

This module talks to the Telegram Bot API directly over HTTPS (via ``httpx``)
so no extra dependency is required. It is responsible for:

* Sending rich incident notifications (severity, service, source, time, AI
  diagnosis, remediation, status) to a configured chat.
* Attaching inline keyboards so responders can acknowledge / resolve incidents
  and approve / reject remediation plans without leaving Telegram.
* Reporting *honest* delivery status: ``send_message`` only reports success
  when the Telegram API explicitly confirms it (HTTP 200 + ``ok: true``).

The notifier never decides whether remediation is allowed. Authorization and
execution live in the backend (the Telegram webhook router verifies the shared
secret token and an authorized chat-id allowlist before any action runs).
"""

from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any

import httpx

from src.oncall_agent.config import get_config
from src.oncall_agent.utils import get_logger

logger = get_logger(__name__)

# Severity ordering used to honor TELEGRAM_MIN_SEVERITY.
_SEVERITY_RANK = {
    "info": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}

_SEVERITY_EMOJI = {
    "critical": "🔴",
    "high": "🟠",
    "medium": "🟡",
    "low": "🔵",
    "info": "⚪",
}

_REQUEST_TIMEOUT = 15.0


def _escape(value: Any) -> str:
    """Escape a value for Telegram HTML parse mode."""
    return html.escape(str(value if value is not None else ""))


def _clip(value: Any, limit: int) -> str:
    """Clip a string to a maximum length, appending an ellipsis."""
    text = str(value if value is not None else "")
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _cb(*parts: str) -> str:
    """Build callback_data from parts, capped at Telegram's 64-byte limit."""
    data = ":".join(str(p) for p in parts)
    return data.encode("utf-8")[:64].decode("utf-8", "ignore")


def severity_at_least(severity: str, minimum: str) -> bool:
    """Return True when ``severity`` is >= ``minimum`` in severity ordering."""
    sev = _SEVERITY_RANK.get((severity or "").lower(), 2)
    min_rank = _SEVERITY_RANK.get((minimum or "").lower(), 2)
    return sev >= min_rank


class TelegramNotifier:
    """Sends incident notifications and interactive keyboards to Telegram."""

    def __init__(self) -> None:
        # Read config fresh so env changes picked up between calls are honored.
        config = get_config()
        self.bot_token = (config.telegram_bot_token or "").strip()
        self.chat_id = (config.telegram_chat_id or "").strip()
        self.dashboard_url = (config.telegram_dashboard_url or "http://localhost:3000").rstrip("/")
        self.min_severity = config.telegram_min_severity or "medium"
        self.api_base = (config.telegram_api_base or "https://api.telegram.org").rstrip("/")
        # Explicit enable flag OR presence of both token + chat id.
        self.enabled = bool(
            config.telegram_enabled
            or (self.bot_token and self.chat_id)
        )

    # -- low level API -----------------------------------------------------
    def _api_url(self, method: str) -> str:
        return f"{self.api_base}/bot{self.bot_token}/{method}"

    async def _call(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Call a Telegram Bot API method and normalize the response."""
        if not self.bot_token:
            return {"success": False, "error": "Telegram bot token not configured"}
        try:
            async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT) as client:
                response = await client.post(self._api_url(method), json=payload)
                try:
                    data = response.json()
                except Exception:
                    data = {}
                if response.status_code == 200 and data.get("ok"):
                    return {"success": True, "data": data.get("result"), "error": None}
                error = data.get("description") or f"HTTP {response.status_code}"
                return {"success": False, "error": error, "data": data.get("result")}
        except httpx.TimeoutException:
            return {"success": False, "error": "Telegram request timed out"}
        except Exception as exc:  # network/JSON errors
            logger.warning(f"Telegram API call {method} failed: {exc}")
            return {"success": False, "error": str(exc)}

    async def get_me(self) -> dict[str, Any]:
        """Return bot identity (used by the status endpoint)."""
        return await self._call("getMe", {})

    async def set_webhook(self, webhook_url: str, secret_token: str | None = None) -> dict[str, Any]:
        """Register the webhook URL with Telegram."""
        payload: dict[str, Any] = {"url": webhook_url, "allowed_updates": ["message", "callback_query"]}
        if secret_token:
            payload["secret_token"] = secret_token
        return await self._call("setWebhook", payload)

    async def delete_webhook(self) -> dict[str, Any]:
        """Remove the registered webhook."""
        return await self._call("deleteWebhook", {})

    async def send_message(
        self,
        text: str,
        chat_id: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        disable_notification: bool = False,
    ) -> dict[str, Any]:
        """Send an HTML message. Returns success only when Telegram confirms."""
        target = (chat_id or self.chat_id or "").strip()
        if not target:
            return {"success": False, "error": "No Telegram chat id configured"}
        payload: dict[str, Any] = {
            "chat_id": target,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": disable_notification,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        result = await self._call("sendMessage", payload)
        if result.get("success"):
            message_id = None
            data = result.get("data")
            if isinstance(data, dict):
                message_id = data.get("message_id")
            logger.info(f"Telegram message delivered to {target} (message_id={message_id})")
            return {"success": True, "message_id": message_id, "chat_id": target, "error": None}
        logger.warning(f"Telegram message NOT delivered: {result.get('error')}")
        return {"success": False, "error": result.get("error"), "chat_id": target}

    async def answer_callback_query(self, callback_query_id: str, text: str | None = None, show_alert: bool = False) -> dict[str, Any]:
        """Acknowledge a button press (stops the client-side spinner)."""
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = _clip(text, 200)
            payload["show_alert"] = show_alert
        return await self._call("answerCallbackQuery", payload)

    async def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Edit an existing message (used after an action is taken)."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self._call("editMessageText", payload)

    # -- keyboards ---------------------------------------------------------
    def _dashboard_link(self, incident_id: str) -> str:
        if not self.dashboard_url:
            return ""
        return f"{self.dashboard_url}/incidents"

    def build_incident_keyboard(
        self,
        incident_id: str,
        *,
        allow_actions: bool = True,
        include_resolve: bool = True,
    ) -> dict[str, Any]:
        """Build an inline keyboard for an incident notification."""
        rows: list[list[dict[str, str]]] = []
        if allow_actions:
            row = [
                {"text": "✅ Acknowledge", "callback_data": _cb("inc", incident_id, "ack")},
            ]
            if include_resolve:
                row.append({"text": "🛠 Resolve", "callback_data": _cb("inc", incident_id, "resolve")})
            rows.append(row)
            rows.append(
                [
                    {"text": "🖐 Handle manually", "callback_data": _cb("mode", incident_id, "manual")},
                    {"text": "🤖 Run autonomous fix", "callback_data": _cb("mode", incident_id, "autonomous")},
                ]
            )
        link = self._dashboard_link(incident_id)
        if link:
            rows.append([{"text": "📊 View in dashboard", "callback_data": _cb("inc", incident_id, "view")}])
        return {"inline_keyboard": rows} if rows else {}

    def build_approval_keyboard(self, approval_id: str, incident_id: str = "") -> dict[str, Any]:
        """Build an approve/reject inline keyboard for a pending approval."""
        return {
            "inline_keyboard": [
                [
                    {"text": "✅ Approve", "callback_data": _cb("appr", approval_id, "approve")},
                    {"text": "❌ Reject", "callback_data": _cb("appr", approval_id, "reject")},
                ],
            ]
        }

    # -- high level notifications -----------------------------------------
    def _format_incident_message(
        self,
        *,
        heading: str,
        incident_id: str,
        title: str,
        severity: str,
        service: str | None = None,
        source: str | None = None,
        created_at: Any = None,
        description: str | None = None,
        ai_analysis: str | None = None,
        remediation: str | None = None,
        status: str | None = None,
        risk_level: str | None = None,
    ) -> str:
        sev = (severity or "medium").lower()
        emoji = _SEVERITY_EMOJI.get(sev, "⚪")
        lines = [
            f"{emoji} <b>{_escape(heading)}</b>",
            "",
            f"<b>Incident:</b> <code>{_escape(incident_id)}</code>",
            f"<b>Title:</b> {_escape(_clip(title, 300))}",
            f"<b>Severity:</b> {_escape(sev.upper())}",
        ]
        if status:
            lines.append(f"<b>Status:</b> {_escape(status)}")
        if service:
            lines.append(f"<b>Service:</b> {_escape(service)}")
        if source:
            lines.append(f"<b>Source:</b> {_escape(source)}")
        if created_at:
            lines.append(f"<b>Time:</b> {_escape(created_at)}")
        if risk_level:
            lines.append(f"<b>Risk:</b> {_escape(risk_level)}")
        if description:
            lines += ["", f"<b>Description:</b>\n{_escape(_clip(description, 800))}"]
        if ai_analysis:
            lines += ["", f"<b>🧠 AI diagnosis:</b>\n{_escape(_clip(ai_analysis, 1500))}"]
        if remediation:
            lines += ["", f"<b>🛠 Remediation:</b>\n{_escape(_clip(remediation, 800))}"]
        return "\n".join(lines)

    async def notify_incident_detected(
        self,
        incident_id: str,
        title: str,
        severity: str,
        description: str | None = None,
        service: str | None = None,
        source: str | None = None,
        created_at: datetime | str | None = None,
        status: str | None = None,
        allow_actions: bool = True,
    ) -> dict[str, Any]:
        """Notify that a new incident was detected."""
        if not self.enabled or not self._should_notify(severity):
            return {"success": False, "error": "Telegram disabled or below severity threshold", "skipped": True}
        text = self._format_incident_message(
            heading="New incident detected",
            incident_id=incident_id,
            title=title,
            severity=severity,
            service=service,
            source=source,
            created_at=created_at.isoformat() if isinstance(created_at, datetime) else created_at,
            description=description,
            status=status,
        )
        keyboard = self.build_incident_keyboard(incident_id, allow_actions=allow_actions)
        return await self.send_message(text, reply_markup=keyboard or None)

    async def notify_analysis_ready(
        self,
        incident_id: str,
        title: str,
        severity: str,
        ai_analysis: str,
        service: str | None = None,
        remediation: str | None = None,
        risk_level: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Notify that AI analysis (and possibly a plan) is ready."""
        if not self.enabled or not self._should_notify(severity):
            return {"success": False, "error": "Telegram disabled or below severity threshold", "skipped": True}
        text = self._format_incident_message(
            heading="AI analysis ready",
            incident_id=incident_id,
            title=title,
            severity=severity,
            service=service,
            ai_analysis=ai_analysis,
            remediation=remediation,
            risk_level=risk_level,
            status=status,
        )
        keyboard = self.build_incident_keyboard(incident_id)
        return await self.send_message(text, reply_markup=keyboard or None)

    async def notify_status_change(
        self,
        incident_id: str,
        title: str,
        severity: str,
        status: str,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Notify that an incident changed state (ack/resolve/escalate)."""
        if not self.enabled:
            return {"success": False, "error": "Telegram disabled", "skipped": True}
        text = self._format_incident_message(
            heading="Incident update",
            incident_id=incident_id,
            title=title,
            severity=severity,
            status=status,
            description=note,
        )
        return await self.send_message(text, disable_notification=False)

    async def notify_approval_required(
        self,
        approval_id: str,
        incident_id: str,
        action_type: str,
        description: str,
        risk_level: str,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Notify that a remediation action is awaiting human approval."""
        if not self.enabled:
            return {"success": False, "error": "Telegram disabled", "skipped": True}
        lines = [
            "⏸️ <b>Approval required</b>",
            "",
            f"<b>Incident:</b> <code>{_escape(incident_id)}</code>",
            f"<b>Action:</b> {_escape(action_type)}",
            f"<b>Risk:</b> {_escape(risk_level)}",
        ]
        if confidence is not None:
            lines.append(f"<b>Confidence:</b> {_escape(f'{confidence:.2f}')}")
        lines += ["", _escape(_clip(description, 1000)), "", "<i>Approve or reject in Telegram, or use the dashboard.</i>"]
        return await self.send_message("\n".join(lines), reply_markup=self.build_approval_keyboard(approval_id, incident_id))

    async def notify_remediation(
        self,
        incident_id: str,
        title: str,
        severity: str,
        action: str,
        result: str | None = None,
        success: bool = True,
    ) -> dict[str, Any]:
        """Notify of a remediation outcome."""
        if not self.enabled:
            return {"success": False, "error": "Telegram disabled", "skipped": True}
        icon = "✅" if success else "⚠️"
        lines = [
            f"{icon} <b>Remediation {'complete' if success else 'failed'}</b>",
            "",
            f"<b>Incident:</b> <code>{_escape(incident_id)}</code>",
            f"<b>Title:</b> {_escape(_clip(title, 300))}",
            f"<b>Action:</b> {_escape(action)}",
        ]
        if result:
            lines += ["", _escape(_clip(result, 800))]
        return await self.send_message("\n".join(lines))

    # -- helpers -----------------------------------------------------------
    def _should_notify(self, severity: str) -> bool:
        """Return True if the severity meets the configured minimum."""
        if not self.min_severity:
            return True
        return severity_at_least(severity, self.min_severity)


def get_telegram_notifier() -> TelegramNotifier:
    """Return a fresh notifier with the latest configuration."""
    return TelegramNotifier()


def strip_html(text: str) -> str:
    """Remove HTML tags (used when editing messages to re-render safely)."""
    return re.sub(r"<[^>]+>", "", text or "")
