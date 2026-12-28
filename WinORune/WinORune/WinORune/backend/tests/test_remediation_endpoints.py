"""Tests for the incident remediation-mode REST endpoints.

These exercise ``api/routers/incidents.py`` (Website B controls) without a live
database by monkeypatching ``IncidentService`` with an in-memory incident. The
autonomous branch is stubbed so no real agent/network call is made.

Run: ``python -m pytest tests/test_remediation_endpoints.py -q``
"""

import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.oncall_agent.api.schemas import Incident, IncidentStatus, Severity

# ``routers/__init__.py`` rebinds some submodule names, so import the module
# object directly to reach its ``router``.
incidents_mod = importlib.import_module("src.oncall_agent.api.routers.incidents")
telegram_mod = importlib.import_module("src.oncall_agent.api.routers.telegram")
IncidentService = incidents_mod.IncidentService


def _make_incident(**overrides) -> Incident:
    base = dict(
        id="inc_test_remediation",
        title="[checkout-api] HTTP 500 Internal Server Error",
        description="unit test incident",
        severity=Severity.CRITICAL,
        status=IncidentStatus.TRIGGERED,
        service_name="checkout-api",
        alert_source="unit-test",
        timeline=[],
        metadata={},
    )
    base.update(overrides)
    return Incident(**base)


@pytest.fixture
def client(monkeypatch):
    """App with the incidents router + a tiny in-memory incident store."""
    store: dict[str, Incident] = {"inc_test_remediation": _make_incident()}

    async def fake_get(incident_id: str):
        return store.get(incident_id)

    async def fake_update(incident: Incident):
        store[incident.id] = incident
        return incident

    monkeypatch.setattr(IncidentService, "get", staticmethod(fake_get))
    monkeypatch.setattr(IncidentService, "update", staticmethod(fake_update))
    # No real agent run / dashboard sync during unit tests.
    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(telegram_mod, "_run_autonomous_remediation", noop)
    monkeypatch.setattr(telegram_mod, "_sync_dashboard_status", noop)

    app = FastAPI()
    app.include_router(incidents_mod.router, prefix="/api/v1")
    with TestClient(app) as c:
        c.store = store  # type: ignore[attr-defined]
        yield c


def test_state_defaults_to_unassigned(client):
    r = client.get("/api/v1/incidents/inc_test_remediation/remediation")
    assert r.status_code == 200
    body = r.json()
    assert body["handling_mode"] == "unassigned"
    assert body["audit"] == []
    assert body["rollbacks"] == []


def test_manual_mode_persists(client):
    r = client.post(
        "/api/v1/incidents/inc_test_remediation/remediation/mode",
        params={"mode": "manual", "user": "alice"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True

    state = client.get("/api/v1/incidents/inc_test_remediation/remediation").json()
    assert state["handling_mode"] == "manual"
    # Manual mode acknowledges the incident and assigns it, without executing.
    assert state["assignee"] == "alice"
    assert state["audit"] == []


def test_autonomous_mode_persists(client):
    r = client.post(
        "/api/v1/incidents/inc_test_remediation/remediation/mode",
        params={"mode": "autonomous", "user": "bob"},
    )
    assert r.status_code == 200
    state = client.get("/api/v1/incidents/inc_test_remediation/remediation").json()
    assert state["handling_mode"] == "autonomous"
    # Autonomous must never silently resolve the incident.
    assert state["status"] != "resolved"


def test_invalid_mode_rejected(client):
    r = client.post(
        "/api/v1/incidents/inc_test_remediation/remediation/mode",
        params={"mode": "bogus"},
    )
    assert r.status_code == 422


def test_unknown_incident_returns_404(client):
    assert client.get("/api/v1/incidents/inc_missing/remediation").status_code == 404
    assert (
        client.post(
            "/api/v1/incidents/inc_missing/remediation/mode",
            params={"mode": "manual"},
        ).status_code
        == 404
    )


def test_mode_switch_does_not_execute_remediation(client):
    """Switching to manual must not add any policy audit entry (no execution)."""
    client.post(
        "/api/v1/incidents/inc_test_remediation/remediation/mode",
        params={"mode": "manual"},
    )
    state = client.get("/api/v1/incidents/inc_test_remediation/remediation").json()
    assert state["audit"] == []
    assert state["rollbacks"] == []
