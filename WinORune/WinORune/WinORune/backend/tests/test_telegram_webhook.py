"""Tests for the Telegram webhook router security + action handling."""

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from src.oncall_agent.api.routers import telegram as tg
from src.oncall_agent.config import get_config


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(tg.router, prefix="/api/v1")
    return TestClient(app)


def test_remember_update_deduplicates():
    tg._processed_updates.clear()
    assert tg._remember_update(111) is True
    assert tg._remember_update(111) is False
    assert tg._remember_update(112) is True


def test_is_authorized_with_allowlist(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_authorized_chat_ids", "100, 200")
    monkeypatch.setattr(cfg, "telegram_chat_id", "100")
    assert tg._is_authorized(200) is True
    assert tg._is_authorized("100") is True
    assert tg._is_authorized(999) is False
    assert tg._is_authorized(None) is False


def test_is_authorized_falls_back_to_default_chat(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_authorized_chat_ids", "")
    monkeypatch.setattr(cfg, "telegram_chat_id", "555")
    assert tg._is_authorized(555) is True
    assert tg._is_authorized(1) is False


def test_verify_secret_rejects_mismatch(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_webhook_secret", "s3cret")
    with pytest.raises(HTTPException) as exc:
        tg._verify_secret("wrong")
    assert exc.value.status_code == 401
    # Correct secret does not raise.
    tg._verify_secret("s3cret")


def test_verify_secret_allows_when_unset(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_webhook_secret", None)
    tg._verify_secret(None)  # should not raise


def test_webhook_rejects_bad_secret(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_webhook_secret", "s3cret")
    client = _client()
    response = client.post(
        "/api/v1/telegram/webhook",
        json={"update_id": 1},
        headers={"X-Telegram-Bot-Api-Secret-Token": "nope"},
    )
    assert response.status_code == 401


def test_webhook_deduplicates_updates(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_webhook_secret", None)
    tg._processed_updates.clear()
    client = _client()
    first = client.post("/api/v1/telegram/webhook", json={"update_id": 999001})
    second = client.post("/api/v1/telegram/webhook", json={"update_id": 999001})
    assert first.status_code == 200 and first.json()["ok"] is True
    assert second.status_code == 200 and second.json().get("duplicate") is True


async def test_webhook_accepts_callback_without_authorization(monkeypatch):
    """An unauthorized chat's callback is answered but performs no action."""
    cfg = get_config()
    monkeypatch.setattr(cfg, "telegram_webhook_secret", None)
    monkeypatch.setattr(cfg, "telegram_authorized_chat_ids", "100")

    answers = []

    async def fake_answer(self, callback_id, text=None, show_alert=False):
        answers.append(text)
        return {"success": True}

    from src.oncall_agent.services import telegram_notifier as tn

    monkeypatch.setattr(tn.TelegramNotifier, "answer_callback_query", fake_answer)

    await tg._handle_callback_query(
        {
            "id": "cb1",
            "data": "inc:inc_1:ack",
            "from": {"id": 42, "username": "intruder"},
            "message": {"message_id": 5, "chat": {"id": 999}, "text": "alert"},
        },
        tn.get_telegram_notifier(),
    )
    assert answers and "not authorized" in answers[0].lower()


async def test_apply_approval_action_unknown_id():
    message = await tg._apply_approval_action("does-not-exist", "approve", "tester")
    assert "not found" in message.lower()
