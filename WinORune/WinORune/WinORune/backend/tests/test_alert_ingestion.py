"""Tests for the normalized alert-ingestion, dedup & correlation API.

Auth/parser/endpoint-guard surface is covered without a database. The
DB-backed persistence path was verified end-to-end against the running
PostgreSQL instance (see FINAL-VERIFICATION-REPORT.md).

Run: ``python -m pytest tests/test_alert_ingestion.py -q``
"""

import importlib

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

# Import the module directly (routers/__init__ re-exports the router).
ai = importlib.import_module("src.oncall_agent.api.routers.alerts_ingestion")
from src.oncall_agent.services.alert_ingestion import (
    NormalizedAlert,
    GenericAlertProvider,
    PrometheusAlertmanagerProvider,
    get_provider,
    _coerce_severity,
)
from src.oncall_agent.config import get_config


# ---------------------------------------------------------------------------
# Severity normalization
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "inp,exp", [("critical", "critical"), ("error", "high"), ("warning", "medium"),
                ("info", "low"), ("weird", "medium"), (None, "medium")]
)
def test_coerce_severity(inp, exp):
    assert _coerce_severity(inp) == exp


# ---------------------------------------------------------------------------
# Provider parsing
# ---------------------------------------------------------------------------
def test_generic_provider_parses_single():
    alerts = GenericAlertProvider().parse({"title": "Boom", "severity": "critical", "service": "svc"})
    assert len(alerts) == 1
    a = alerts[0]
    assert a.title == "Boom"
    assert a.normalized_severity() == "critical"
    assert a.service == "svc"


def test_generic_provider_parses_array():
    alerts = GenericAlertProvider().parse({"alerts": [
        {"title": "A", "service": "s1"}, {"title": "B", "service": "s2"}]})
    assert [a.title for a in alerts] == ["A", "B"]
    assert [a.service for a in alerts] == ["s1", "s2"]


def test_generic_provider_defaults():
    alerts = GenericAlertProvider().parse({})
    assert len(alerts) == 1
    a = alerts[0]
    assert a.title == "Untitled alert"
    assert a.service == "default"
    assert a.environment == "production"


def test_prometheus_provider_parses_alertmanager_payload():
    payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "HighCPU", "severity": "critical", "service": "checkout-api"},
                "annotations": {"summary": "CPU high", "description": "cpu above limit"},
                "fingerprint": "fp1",
                "startsAt": "2026-01-01T00:00:00Z",
            },
            {"status": "resolved", "labels": {"alertname": "X"}, "annotations": {}},
        ]
    }
    alerts = PrometheusAlertmanagerProvider().parse(payload)
    assert len(alerts) == 1
    a = alerts[0]
    assert a.title == "CPU high"
    assert a.service == "checkout-api"
    assert a.provider == "prometheus"
    assert a.external_id == "fp1"
    assert a.normalized_severity() == "critical"


def test_prometheus_provider_empty():
    assert PrometheusAlertmanagerProvider().parse({"alerts": []}) == []


def test_get_provider_fallback():
    assert get_provider("nope").name == "generic"
    assert get_provider("prometheus").name == "prometheus"
    assert get_provider(None).name == "generic"


def test_normalized_alert_fingerprint_stable():
    a = NormalizedAlert(provider="generic", title="T", service="svc", environment="prod")
    fp1 = a.compute_fingerprint()
    a2 = NormalizedAlert(provider="generic", title="T", service="svc", environment="prod")
    assert a2.compute_fingerprint() == fp1
    # Different title -> different fingerprint
    a3 = NormalizedAlert(provider="generic", title="Other", service="svc", environment="prod")
    assert a3.compute_fingerprint() != fp1


def test_normalized_alert_validation():
    with pytest.raises(ValidationError):
        NormalizedAlert(provider="generic", title="")  # min length
    with pytest.raises(ValidationError):
        NormalizedAlert(provider="generic", title="x" * 400)


# ---------------------------------------------------------------------------
# Authentication (router-level)
# ---------------------------------------------------------------------------
def test_authenticate_requires_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    with pytest.raises(HTTPException) as exc:
        ai._authenticate(None, None, None)
    assert exc.value.status_code == 401


def test_authenticate_rejects_wrong_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    with pytest.raises(HTTPException) as exc:
        ai._authenticate("wrong", None, None)
    assert exc.value.status_code == 401


# ---------------------------------------------------------------------------
# Endpoint guards
# ---------------------------------------------------------------------------
def _client() -> TestClient:
    app = FastAPI()
    app.include_router(ai.router, prefix="/api/v1")
    return TestClient(app)


def test_endpoint_rejects_missing_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    ai._rate_hits.clear()
    response = _client().post("/api/v1/alerts/ingest", json={"title": "t", "service": "svc"})
    assert response.status_code == 401


def test_endpoint_rejects_invalid_key(monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "client_ingest_enabled", True)
    monkeypatch.setattr(cfg, "client_ingest_key", "secret")
    ai._rate_hits.clear()
    response = _client().post(
        "/api/v1/alerts/ingest",
        json={"title": "t", "service": "svc"},
        headers={"X-WinORune-Key": "wrong"},
    )
    assert response.status_code == 401
