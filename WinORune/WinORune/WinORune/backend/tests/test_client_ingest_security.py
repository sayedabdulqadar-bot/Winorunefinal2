"""Security tests for the client error-ingest API.

These exercise the auth / rate-limit / batch-limit surface of
``api/routers/client_ingest.py`` without needing a database: every DB write on
the ingest path is best-effort (failures are logged, not raised), and the
checks under test run *before* any persistence is attempted.

Run: ``python -m pytest tests/test_client_ingest_security.py -q``
"""

import importlib

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

# NOTE: ``routers/__init__.py`` re-exports ``client_ingest`` as the *router*
# object, which shadows the submodule name on the package. Import the module
# directly so we can reach its helper functions.
ci = importlib.import_module("src.oncall_agent.api.routers.client_ingest")
from src.oncall_agent.config import get_config


# ---------------------------------------------------------------------------
# Key resolution
# ---------------------------------------------------------------------------
def test_resolve_client_key_prefers_winorune_header():
    assert ci._resolve_client_key("a", "b", "c") == "a"


def test_resolve_client_key_falls_back():
    assert ci._resolve_client_key(None, "b", "c") == "b"
    assert ci._resolve_client_key(None, None, "c") == "c"
    assert ci._resolve_client_key(None, None, None) is None


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
def test_authenticate_requires_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    with pytest.raises(HTTPException) as exc:
        ci._authenticate(None, None, None)
    assert exc.value.status_code == 401


def test_authenticate_rejects_wrong_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    with pytest.raises(HTTPException) as exc:
        ci._authenticate("nope", None, None)
    assert exc.value.status_code == 401


def test_authenticate_disabled(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", False)
    with pytest.raises(HTTPException) as exc:
        ci._authenticate("secret", None, None)
    assert exc.value.status_code == 403


def test_authenticate_without_server_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "")
    with pytest.raises(HTTPException) as exc:
        ci._authenticate("anything", None, None)
    assert exc.value.status_code == 503


def test_authenticate_accepts_any_configured_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "alpha, beta ,")
    assert ci._authenticate("alpha", None, None) == "alpha"
    assert ci._authenticate(None, "beta", None) == "beta"
    assert ci._authenticate(None, None, "beta") == "beta"


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------
def test_rate_limit_blocks_after_threshold(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "webhook_rate_limit", 3)
    ci._rate_limit_hits.clear()
    ip = "203.0.113.7"
    for _ in range(3):
        ci._check_rate_limit(ip)
    with pytest.raises(HTTPException) as exc:
        ci._check_rate_limit(ip)
    assert exc.value.status_code == 429


def test_rate_limit_disabled_when_non_positive(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "webhook_rate_limit", 0)
    ci._rate_limit_hits.clear()
    for _ in range(100):
        ci._check_rate_limit("203.0.113.8")  # must never raise


# ---------------------------------------------------------------------------
# Dedup window
# ---------------------------------------------------------------------------
def test_dedup_records_and_looks_up(monkeypatch):
    ci._dedup_map.clear()
    monkeypatch.setattr(ci, "DEDUP_WINDOW_SECONDS", 1800)
    assert ci._dedup_lookup("svc:abc") is None
    ci._dedup_record("svc:abc", "inc_1")
    assert ci._dedup_lookup("svc:abc") == "inc_1"


def test_dedup_prunes_stale(monkeypatch):
    ci._dedup_map.clear()
    monkeypatch.setattr(ci, "DEDUP_WINDOW_SECONDS", 0)
    ci._dedup_record("svc:old", "inc_old")
    # A window of 0 seconds means the entry is immediately stale.
    assert ci._dedup_lookup("svc:old") is None


# ---------------------------------------------------------------------------
# Payload validation
# ---------------------------------------------------------------------------
def test_payload_requires_message():
    with pytest.raises(ValidationError):
        ci.ClientEventRequest(message="")


def test_payload_rejects_oversized_message():
    with pytest.raises(ValidationError):
        ci.ClientEventRequest(message="x" * 3000)


def test_payload_defaults():
    evt = ci.ClientEventRequest(message="boom")
    assert evt.service == "default"
    assert evt.severity == "error"


# ---------------------------------------------------------------------------
# Endpoint-level guards (no DB touched)
# ---------------------------------------------------------------------------
def _client() -> TestClient:
    app = FastAPI()
    app.include_router(ci.router, prefix="/api/v1")
    return TestClient(app)


def test_endpoint_rejects_missing_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    ci._rate_limit_hits.clear()
    response = _client().post("/api/v1/client/events", json={"message": "boom"})
    assert response.status_code == 401


def test_endpoint_rejects_invalid_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    ci._rate_limit_hits.clear()
    response = _client().post(
        "/api/v1/client/events",
        json={"message": "boom"},
        headers={"X-WinORune-Key": "wrong"},
    )
    assert response.status_code == 401


def test_endpoint_rejects_oversized_batch(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    monkeypatch.setattr(cfg, "webhook_rate_limit", 10_000)
    ci._rate_limit_hits.clear()
    batch = [{"message": f"e{i}"} for i in range(51)]
    response = _client().post(
        "/api/v1/client/events",
        json=batch,
        headers={"X-WinORune-Key": "secret"},
    )
    assert response.status_code == 400
    assert "max 50" in response.json()["detail"].lower()
