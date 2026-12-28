"""Tests for the Telegram notifier service (no network access required)."""

from src.oncall_agent.config import get_config
from src.oncall_agent.services import telegram_notifier as tn


def _force_enabled(monkeypatch, token="123:abc", chat="-100"):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_bot_token", token)
    monkeypatch.setattr(cfg, "telegram_chat_id", chat)
    monkeypatch.setattr(cfg, "telegram_enabled", True)


def test_severity_at_least():
    assert tn.severity_at_least("high", "medium") is True
    assert tn.severity_at_least("critical", "critical") is True
    assert tn.severity_at_least("low", "medium") is False
    assert tn.severity_at_least("info", "low") is False


def test_notifier_disabled_without_credentials(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_enabled", False)
    monkeypatch.setattr(cfg, "telegram_bot_token", None)
    monkeypatch.setattr(cfg, "telegram_chat_id", None)
    notifier = tn.get_telegram_notifier()
    assert notifier.enabled is False


async def test_send_message_without_chat_fails_cleanly(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_bot_token", "123:abc")
    monkeypatch.setattr(cfg, "telegram_chat_id", None)
    monkeypatch.setattr(cfg, "telegram_enabled", True)
    notifier = tn.get_telegram_notifier()
    result = await notifier.send_message("hello")
    assert result["success"] is False
    assert "chat" in (result.get("error") or "").lower()


async def test_send_message_reports_delivery_failure(monkeypatch):
    _force_enabled(monkeypatch)
    notifier = tn.get_telegram_notifier()

    async def fake_call(method, payload):
        return {"success": False, "error": "Bad Request: chat not found"}

    monkeypatch.setattr(notifier, "_call", fake_call)
    result = await notifier.send_message("hello")
    assert result["success"] is False
    assert "chat not found" in result["error"]


async def test_send_message_reports_delivery_success(monkeypatch):
    _force_enabled(monkeypatch)
    notifier = tn.get_telegram_notifier()

    async def fake_call(method, payload):
        assert payload["parse_mode"] == "HTML"
        return {"success": True, "data": {"message_id": 4242}, "error": None}

    monkeypatch.setattr(notifier, "_call", fake_call)
    result = await notifier.send_message("hello")
    assert result["success"] is True
    assert result["message_id"] == 4242


async def test_notify_incident_detected_uses_keyboard(monkeypatch):
    _force_enabled(monkeypatch)
    notifier = tn.get_telegram_notifier()
    captured = {}

    async def fake_send(text, chat_id=None, reply_markup=None, disable_notification=False):
        captured["text"] = text
        captured["markup"] = reply_markup
        return {"success": True, "message_id": 1}

    monkeypatch.setattr(notifier, "send_message", fake_send)
    await notifier.notify_incident_detected(
        incident_id="inc_123",
        title="DB down",
        severity="critical",
        service="payments",
        source="client_snippet",
        description="connection refused",
    )
    assert "inc_123" in captured["text"]
    buttons = captured["markup"]["inline_keyboard"]
    datas = [b.get("callback_data") for row in buttons for b in row]
    assert "inc:inc_123:ack" in datas
    assert "mode:inc_123:manual" in datas
    assert "mode:inc_123:autonomous" in datas


def test_keyboard_callback_data_within_limit(monkeypatch):
    _force_enabled(monkeypatch)
    notifier = tn.get_telegram_notifier()
    kb = notifier.build_incident_keyboard("inc_" + "a" * 40)
    for row in kb["inline_keyboard"]:
        for button in row:
            if "callback_data" in button:
                assert len(button["callback_data"].encode("utf-8")) <= 64


def test_message_escapes_html(monkeypatch):
    _force_enabled(monkeypatch)
    notifier = tn.get_telegram_notifier()
    text = notifier._format_incident_message(
        heading="New",
        incident_id="i1",
        title="<script>alert(1)</script>",
        severity="high",
    )
    assert "<script>" not in text
    assert "&lt;script&gt;" in text


async def test_notify_skips_below_severity_threshold(monkeypatch):
    _force_enabled(monkeypatch)
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_min_severity", "high")
    notifier = tn.get_telegram_notifier()

    async def fail_send(*args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("send_message should not be called below threshold")

    monkeypatch.setattr(notifier, "send_message", fail_send)
    result = await notifier.notify_incident_detected(
        incident_id="inc_low", title="noise", severity="low"
    )
    assert result.get("skipped") is True
