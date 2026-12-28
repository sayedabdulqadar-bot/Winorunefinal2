"""Config tests for the Telegram integration settings."""

from src.oncall_agent.config import Config, get_config

TELEGRAM_FIELDS = [
    "telegram_enabled",
    "telegram_bot_token",
    "telegram_chat_id",
    "telegram_webhook_secret",
    "telegram_authorized_chat_ids",
    "telegram_dashboard_url",
    "telegram_min_severity",
    "telegram_api_base",
]


def test_config_exposes_telegram_fields():
    cfg = get_config()
    for field in TELEGRAM_FIELDS:
        assert hasattr(cfg, field), f"missing config field: {field}"


def test_config_env_override(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100123")
    monkeypatch.setenv("TELEGRAM_MIN_SEVERITY", "critical")
    monkeypatch.setenv("TELEGRAM_ENABLED", "true")
    cfg = Config()
    assert cfg.telegram_chat_id == "-100123"
    assert cfg.telegram_min_severity == "critical"
    assert cfg.telegram_enabled is True


def test_telegram_defaults_are_safe():
    # A bare Config() (no telegram env) must default to disabled/no creds.
    import os

    for key in [
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "TELEGRAM_WEBHOOK_SECRET",
        "TELEGRAM_AUTHORIZED_CHAT_IDS",
    ]:
        os.environ.pop(key, None)
    cfg = Config()
    assert cfg.telegram_enabled is False
    assert cfg.telegram_bot_token in (None, "")
    assert cfg.telegram_authorized_chat_ids == ""
