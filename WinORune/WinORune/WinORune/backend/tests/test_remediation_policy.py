"""Tests for the remediation policy engine, guarded executor and audit log."""

import asyncio

import pytest

from src.oncall_agent.services.remediation_policy import (
    ActionSpec,
    GuardedExecutor,
    PolicyMode,
    PolicySettings,
    RemediationAuditLog,
    RemediationPolicyEngine,
    RiskLevel,
    RollbackRegistry,
    build_registry,
)


def _engine(**overrides):
    settings = PolicySettings(allowed_namespaces=frozenset({"default"}), **overrides)
    return RemediationPolicyEngine(settings)


# --------------------------------------------------------------------------- #
# Registry / allowlist
# --------------------------------------------------------------------------- #
def test_registry_contains_expected_actions():
    registry = build_registry()
    for action in (
        "restart_pod",
        "scale_deployment",
        "patch_resource",
        "delete_resource",
        "fetch_context",
    ):
        assert action in registry, action


def test_unknown_action_is_denied():
    decision = _engine().evaluate("rm -rf /", {"pod_name": "x"}, mode=PolicyMode.YOLO)
    assert decision.allowed is False
    assert "allowlist" in decision.reason


def test_no_exec_or_shell_action_is_allowed():
    engine = _engine(allow_destructive=True)
    for action in ("exec_command", "run_pod", "apply_manifest"):
        decision = engine.evaluate(action, {}, mode=PolicyMode.YOLO)
        assert decision.allowed is False


# --------------------------------------------------------------------------- #
# Risk / destructive policy
# --------------------------------------------------------------------------- #
def test_destructive_denied_by_default_even_in_yolo():
    decision = _engine().evaluate(
        "delete_resource", {"kind": "service", "name": "payments"}, mode=PolicyMode.YOLO
    )
    assert decision.allowed is False
    assert decision.risk is RiskLevel.DESTRUCTIVE


def test_destructive_allowed_only_when_enabled():
    engine = _engine(allow_destructive=True)
    # non-pod kind refused by default; with the explicit opt-in it is allowed
    denied = _engine().evaluate(
        "delete_resource", {"kind": "deployment", "name": "web"}, mode=PolicyMode.YOLO
    )
    assert denied.allowed is False
    allowed = engine.evaluate(
        "delete_resource", {"kind": "deployment", "name": "web"}, mode=PolicyMode.YOLO
    )
    assert allowed.allowed is True


def test_delete_pod_is_medium_and_allowed():
    decision = _engine().evaluate(
        "delete_pod", {"pod_name": "web-123", "namespace": "default"}, mode=PolicyMode.YOLO
    )
    assert decision.allowed is True
    assert decision.risk is RiskLevel.MEDIUM


def test_high_risk_requires_approval_outside_yolo():
    engine = _engine()
    pending = engine.evaluate("patch_resource",
                              {"name": "web", "namespace": "default",
                               "patch": [{"op": "replace",
                                          "path": "/spec/template/spec/containers/0/resources/limits/memory",
                                          "value": "1Gi"}]},
                              mode=PolicyMode.APPROVAL)
    assert pending.allowed is False and pending.requires_approval is True

    approved = engine.evaluate("patch_resource",
                               {"name": "web", "namespace": "default",
                                "patch": [{"op": "replace",
                                           "path": "/spec/template/spec/containers/0/resources/limits/memory",
                                           "value": "1Gi"}]},
                               mode=PolicyMode.APPROVAL, approved=True)
    assert approved.allowed is True


def test_low_risk_restart_allowed_in_yolo():
    decision = _engine().evaluate("restart_pod",
                                  {"pod_name": "web-abc", "namespace": "default"},
                                  mode=PolicyMode.YOLO)
    assert decision.allowed is True
    assert decision.risk is RiskLevel.MEDIUM


# --------------------------------------------------------------------------- #
# Parameter validation
# --------------------------------------------------------------------------- #
def test_namespace_allowlist_blocks_other_namespaces():
    decision = _engine().evaluate("restart_pod",
                                  {"pod_name": "web-abc", "namespace": "kube-system"},
                                  mode=PolicyMode.YOLO)
    assert decision.allowed is False
    assert "allowlist" in decision.reason


def test_scale_replicas_bounds():
    engine = _engine(max_replicas=5)
    assert engine.evaluate("scale_deployment",
                           {"deployment_name": "web", "namespace": "default", "replicas": 4},
                           mode=PolicyMode.YOLO).allowed
    over = engine.evaluate("scale_deployment",
                           {"deployment_name": "web", "namespace": "default", "replicas": 99},
                           mode=PolicyMode.YOLO)
    assert over.allowed is False
    assert "exceeds maximum" in over.reason


def test_scale_replicas_rejects_bool():
    decision = _engine().evaluate(
        "scale_deployment",
        {"deployment_name": "web", "namespace": "default", "replicas": True},
        mode=PolicyMode.YOLO,
    )
    assert decision.allowed is False


def test_memory_patch_rejects_arbitrary_paths():
    engine = _engine()
    bad = engine.evaluate(
        "patch_resource",
        {"name": "web", "namespace": "default",
         "patch": [{"op": "replace", "path": "/spec/replicas", "value": "0"}]},
        mode=PolicyMode.YOLO,
    )
    assert bad.allowed is False
    assert "not permitted" in bad.reason


def test_memory_patch_rejects_raw_string():
    engine = _engine()
    bad = engine.evaluate(
        "patch_resource",
        {"name": "web", "namespace": "default", "patch": '{"spec":{}}'},
        mode=PolicyMode.YOLO,
    )
    assert bad.allowed is False


def test_invalid_pod_name_rejected():
    decision = _engine().evaluate(
        "restart_pod", {"pod_name": "web; rm -rf /", "namespace": "default"},
        mode=PolicyMode.YOLO,
    )
    assert decision.allowed is False


# --------------------------------------------------------------------------- #
# Plan mode / confidence
# --------------------------------------------------------------------------- #
def test_plan_mode_never_mutates():
    decision = _engine().evaluate("restart_pod",
                                  {"pod_name": "web-abc", "namespace": "default"},
                                  mode=PolicyMode.PLAN)
    assert decision.allowed is False
    assert "plan mode" in decision.reason


def test_low_confidence_blocks_in_approval():
    decision = _engine().evaluate("restart_pod",
                                  {"pod_name": "web-abc", "namespace": "default"},
                                  mode=PolicyMode.APPROVAL, confidence=0.1)
    assert decision.allowed is False


def test_remediation_disabled_blocks_mutations_but_allows_reads():
    engine = _engine(enabled=False)
    assert engine.evaluate("restart_pod",
                           {"pod_name": "web-abc", "namespace": "default"},
                           mode=PolicyMode.YOLO).allowed is False
    assert engine.evaluate("fetch_context", {"type": "pods"},
                           mode=PolicyMode.YOLO).allowed is True


# --------------------------------------------------------------------------- #
# Guarded executor
# --------------------------------------------------------------------------- #
class _FakeIntegration:
    def __init__(self, *, success=True, error="boom", transient=False, fail_times=0):
        self.calls = []
        self._success = success
        self._error = error
        self._transient = transient
        self._fail_times = fail_times

    async def execute_action(self, action, params):
        self.calls.append((action, params))
        if len(self.calls) <= self._fail_times:
            return {"success": False, "error": self._error}
        return {"success": self._success, "error": None if self._success else self._error}


@pytest.mark.asyncio
async def test_guarded_executor_blocks_disallowed_action():
    integration = _FakeIntegration()
    executor = GuardedExecutor(_engine(), integration,
                               audit_log=RemediationAuditLog(),
                               rollback_registry=RollbackRegistry())
    result = await executor.execute("nope", {}, mode=PolicyMode.YOLO)
    assert result["success"] is False
    assert result["blocked"] is True
    assert integration.calls == []


@pytest.mark.asyncio
async def test_guarded_executor_runs_allowed_action_and_audits():
    audit = RemediationAuditLog()
    integration = _FakeIntegration(success=True)
    executor = GuardedExecutor(_engine(), integration, audit_log=audit,
                               rollback_registry=RollbackRegistry())
    result = await executor.execute(
        "restart_pod", {"pod_name": "web-abc", "namespace": "default"},
        mode=PolicyMode.YOLO, incident_id="inc_1",
    )
    assert result["success"] is True
    entries = audit.entries()
    assert len(entries) == 1
    assert entries[0]["outcome"] == "success"
    assert entries[0]["incident_id"] == "inc_1"


@pytest.mark.asyncio
async def test_guarded_executor_retries_transient_failure():
    integration = _FakeIntegration(success=True, error="connection reset", fail_times=1)
    executor = GuardedExecutor(_engine(max_retries=2), integration,
                               audit_log=RemediationAuditLog(),
                               rollback_registry=RollbackRegistry())
    result = await executor.execute(
        "restart_pod", {"pod_name": "web-abc", "namespace": "default"},
        mode=PolicyMode.YOLO,
    )
    assert result["success"] is True
    assert result["attempts"] == 2
    assert len(integration.calls) == 2


@pytest.mark.asyncio
async def test_guarded_executor_does_not_retry_non_transient():
    integration = _FakeIntegration(success=False, error="not found", fail_times=99)
    executor = GuardedExecutor(_engine(max_retries=3), integration,
                               audit_log=RemediationAuditLog(),
                               rollback_registry=RollbackRegistry())
    result = await executor.execute(
        "restart_pod", {"pod_name": "web-abc", "namespace": "default"},
        mode=PolicyMode.YOLO,
    )
    assert result["success"] is False
    assert result["attempts"] == 1


@pytest.mark.asyncio
async def test_guarded_executor_timeout():
    class _Slow:
        async def execute_action(self, action, params):
            await asyncio.sleep(1)
            return {"success": True}

    executor = GuardedExecutor(_engine(action_timeout_seconds=0.05), _Slow(),
                               audit_log=RemediationAuditLog(),
                               rollback_registry=RollbackRegistry(),
                               is_transient=lambda _e: False)
    result = await executor.execute(
        "restart_pod", {"pod_name": "web-abc", "namespace": "default"},
        mode=PolicyMode.YOLO,
    )
    assert result["success"] is False
    assert "timed out" in result["error"]


@pytest.mark.asyncio
async def test_escalation_called_on_failure():
    calls = []

    async def _escalate(payload):
        calls.append(payload)

    integration = _FakeIntegration(success=False, error="nope", fail_times=99)
    executor = GuardedExecutor(_engine(max_retries=0), integration,
                               audit_log=RemediationAuditLog(),
                               rollback_registry=RollbackRegistry(),
                               escalation=_escalate)
    await executor.execute("restart_pod",
                           {"pod_name": "web-abc", "namespace": "default"},
                           mode=PolicyMode.YOLO, incident_id="inc_9")
    assert calls and calls[0]["incident_id"] == "inc_9"


@pytest.mark.asyncio
async def test_rollback_registered_and_executed():
    registry = RollbackRegistry()
    integration = _FakeIntegration(success=True)
    executor = GuardedExecutor(_engine(), integration,
                               audit_log=RemediationAuditLog(),
                               rollback_registry=registry)
    result = await executor.execute(
        "scale_deployment",
        {"deployment_name": "web", "namespace": "default", "replicas": 3},
        mode=PolicyMode.YOLO,
        rollback={"action": "scale_deployment",
                  "params": {"deployment_name": "web", "namespace": "default", "replicas": 1}},
    )
    assert result["rollback_id"]
    rb = await executor.rollback(result["rollback_id"])
    assert rb["success"] is True
    assert registry.get(result["rollback_id"]).executed is True


def test_action_spec_is_frozen():
    spec = ActionSpec("x", "y", RiskLevel.LOW)
    with pytest.raises(Exception):
        spec.risk = RiskLevel.HIGH  # type: ignore[misc]
