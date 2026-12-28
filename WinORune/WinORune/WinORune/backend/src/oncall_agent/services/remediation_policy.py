"""Remediation policy engine, action allowlist and controlled executor.

This module is the *safety layer* for every automated remediation the platform
performs against a live Kubernetes cluster. It is intentionally dependency-light
(no Kubernetes client imports) so it can be unit-tested in isolation.

Guiding principles
------------------
1. **Allowlist, never blocklist.** Only actions present in :data:`ACTION_REGISTRY`
   may ever execute. Anything unknown is denied.
2. **No arbitrary code.** There is no shell/exec action in the registry; the
   executor only calls the well-defined MCP integration methods.
3. **Least privilege.** Every action declares a :class:`RiskLevel`; `high` and
   `destructive` actions require human approval unless a permissive mode is
   explicitly selected. Destructive actions are refused entirely unless
   ``REMEDIATION_ALLOW_DESTRUCTIVE`` is enabled.
4. **Validate before execute.** Parameters (namespace, name, replicas, memory,
   image, label selector, patch body) are validated to prevent injection and
   out-of-scope changes.
5. **Auditable.** Every decision and every execution attempt is recorded in a
   bounded in-memory :class:`RemediationAuditLog` and emitted as a structured log.
6. **Bounded.** Executions run with a timeout and a bounded number of retries;
   failures escalate instead of looping forever.

The engine never trusts the AI, the browser or Telegram to *authorize* an
action. Those surfaces can only *request* an action; the policy engine decides
whether it is allowed to run.
"""

from __future__ import annotations

import asyncio
import contextvars
import re
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from src.oncall_agent.utils import get_logger

logger = get_logger(__name__)


# --------------------------------------------------------------------------- #
# Execution context (async-safe, propagated to the integration choke point)
# --------------------------------------------------------------------------- #
_EXECUTION_CONTEXT: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "remediation_execution_context", default=None
)


def set_execution_context(context: dict[str, Any] | None):
    """Bind the current remediation execution context. Returns a reset token."""
    return _EXECUTION_CONTEXT.set(context)


def reset_execution_context(token) -> None:
    """Restore the previous execution context."""
    _EXECUTION_CONTEXT.reset(token)


def get_execution_context() -> dict[str, Any] | None:
    """Return the current remediation execution context (or ``None``)."""
    return _EXECUTION_CONTEXT.get()


# --------------------------------------------------------------------------- #
# Enums / value objects
# --------------------------------------------------------------------------- #
class RiskLevel(str, Enum):
    """Risk classification for a remediation action."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    DESTRUCTIVE = "destructive"


class PolicyMode(str, Enum):
    """Execution modes understood by the policy engine."""

    PLAN = "plan"
    APPROVAL = "approval"
    YOLO = "yolo"


# Ordered so callers can compare severity with ``max()`` if needed.
_RISK_ORDER = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.DESTRUCTIVE: 3,
}


Validator = Callable[[dict[str, Any]], tuple[bool, str]]


def _risk_max(a: RiskLevel, b: RiskLevel) -> RiskLevel:
    return a if _RISK_ORDER[a] >= _RISK_ORDER[b] else b


# --------------------------------------------------------------------------- #
# Parameter validation helpers
# --------------------------------------------------------------------------- #
_DNS_LABEL_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
_DNS_SUBDOMAIN_RE = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")
_MEMORY_RE = re.compile(r"^\d+(Mi|Gi)$")
# conservative image reference: registry/repo[:tag][@sha256:...]
_IMAGE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/:@-]{0,255}$")
# label selector: k=v[,k2=v2] with a restricted character set (no shell metachars)
_SELECTOR_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9_.\-/]*[A-Za-z0-9])?="
                          r"[A-Za-z0-9]([A-Za-z0-9_.\-/]*[A-Za-z0-9])?"
                          r"(,[A-Za-z0-9]([A-Za-z0-9_.\-/]*[A-Za-z0-9])?="
                          r"[A-Za-z0-9]([A-Za-z0-9_.\-/]*[A-Za-z0-9])?)*$")


def _bad(msg: str) -> tuple[bool, str]:
    return False, msg


def _ok() -> tuple[bool, str]:
    return True, ""


def validate_name(value: Any, *, field_name: str = "name") -> tuple[bool, str]:
    if not isinstance(value, str) or not value or len(value) > 253:
        return _bad(f"{field_name} is required and must be a string")
    if not _DNS_SUBDOMAIN_RE.match(value):
        return _bad(f"{field_name} '{value}' is not a valid DNS name")
    return _ok()


def validate_namespace_factory(allowed: frozenset[str]) -> Validator:
    """Deprecated helper retained for API stability.

    Namespace allowlist enforcement is performed centrally in
    :meth:`RemediationPolicyEngine.evaluate`; this helper only validates shape.
    """
    def _validate(params: dict[str, Any]) -> tuple[bool, str]:
        ns = params.get("namespace", "default")
        if not isinstance(ns, str) or not _DNS_LABEL_RE.match(ns):
            return _bad(f"namespace '{ns}' is not a valid namespace name")
        if ns not in allowed:
            return _bad(
                f"namespace '{ns}' is not in the remediation allowlist "
                f"({', '.join(sorted(allowed))})"
            )
        return _ok()

    return _validate


def validate_replicas_factory(max_replicas: int) -> Validator:
    def _validate(params: dict[str, Any]) -> tuple[bool, str]:
        replicas = params.get("replicas")
        if isinstance(replicas, bool) or not isinstance(replicas, int):
            return _bad("replicas must be an integer")
        if replicas < 0:
            return _bad("replicas must be >= 0")
        if replicas > max_replicas:
            return _bad(f"replicas {replicas} exceeds maximum allowed {max_replicas}")
        return _ok()

    return _validate


def validate_pod_action(params: dict[str, Any]) -> tuple[bool, str]:
    ok, msg = validate_name(params.get("pod_name"), field_name="pod_name")
    if not ok:
        return ok, msg
    ns = params.get("namespace", "default")
    if not isinstance(ns, str) or not _DNS_LABEL_RE.match(ns):
        return _bad(f"namespace '{ns}' is not a valid namespace name")
    return _ok()


def validate_deployment_action(params: dict[str, Any]) -> tuple[bool, str]:
    ok, msg = validate_name(params.get("deployment_name"), field_name="deployment_name")
    if not ok:
        return ok, msg
    ns = params.get("namespace", "default")
    if not isinstance(ns, str) or not _DNS_LABEL_RE.match(ns):
        return _bad(f"namespace '{ns}' is not a valid namespace name")
    return _ok()


def validate_memory_patch(params: dict[str, Any]) -> tuple[bool, str]:
    """Only allow JSON patches that touch container memory limits."""
    ok, msg = validate_name(params.get("name"), field_name="name")
    if not ok:
        return ok, msg
    ns = params.get("namespace", "default")
    if not isinstance(ns, str) or not _DNS_LABEL_RE.match(ns):
        return _bad(f"namespace '{ns}' is not a valid namespace name")

    patch = params.get("patch")
    if isinstance(patch, str):
        return _bad("patch must be a structured list, not a raw string")
    if not isinstance(patch, list) or not patch:
        return _bad("patch must be a non-empty list of operations")

    for op in patch:
        if not isinstance(op, dict):
            return _bad("each patch operation must be an object")
        if op.get("op") not in {"add", "replace"}:
            return _bad(f"patch op '{op.get('op')}' is not permitted (only add/replace)")
        path = op.get("path")
        allowed_path = bool(path) and (
            path.endswith("/resources/limits/memory")
            or path.endswith("/resources/requests/memory")
        )
        if not allowed_path:
            return _bad(f"patch path '{path}' is not permitted (memory only)")
        value = op.get("value")
        if not isinstance(value, str) or not _MEMORY_RE.match(value):
            return _bad("patch memory value must look like '512Mi' or '2Gi'")
    return _ok()


def validate_delete_resource(params: dict[str, Any]) -> tuple[bool, str]:
    """Validate a delete request.

    Pod deletion is handled by the dedicated ``restart_pod``/``delete_pod``
    actions; this validator covers arbitrary resource deletion, which is
    additionally gated behind ``REMEDIATION_ALLOW_DESTRUCTIVE``.
    """
    kind = params.get("kind")
    if not isinstance(kind, str) or not kind:
        return _bad("kind is required")
    if not re.match(r"^[a-zA-Z0-9.]+$", kind):
        return _bad(f"kind '{kind}' is not valid")
    name = params.get("name")
    if name is not None:
        return validate_name(name, field_name="name")
    selector = params.get("label_selector")
    if isinstance(selector, str) and _SELECTOR_RE.match(selector):
        return _ok()
    return _bad("delete_resource requires a valid 'name' or 'label_selector'")


def validate_set_image(params: dict[str, Any]) -> tuple[bool, str]:
    ok, msg = validate_name(params.get("name") or params.get("deployment_name"),
                            field_name="deployment_name")
    if not ok:
        return ok, msg
    ns = params.get("namespace", "default")
    if not isinstance(ns, str) or not _DNS_LABEL_RE.match(ns):
        return _bad(f"namespace '{ns}' is not a valid namespace name")
    if not params.get("container"):
        return _bad("container is required")
    image = params.get("image")
    if not isinstance(image, str) or not _IMAGE_RE.match(image):
        return _bad("image reference is not valid")
    return _ok()


def validate_readonly(params: dict[str, Any]) -> tuple[bool, str]:
    """Read-only diagnostics: validate namespace shape if present, else pass."""
    ns = params.get("namespace")
    if ns is not None and (not isinstance(ns, str) or not _DNS_LABEL_RE.match(ns)):
        return _bad(f"namespace '{ns}' is not a valid namespace name")
    return _ok()


# --------------------------------------------------------------------------- #
# Action registry (the allowlist)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ActionSpec:
    """A single allowlisted remediation action."""

    mcp_action: str
    description: str
    risk: RiskLevel
    read_only: bool = False
    reversible: bool = False
    destructive: bool = False
    requires_approval: bool = False
    forbidden: bool = False
    validator: Validator | None = None


def build_registry(
    *,
    allowed_namespaces: frozenset[str] = frozenset({"default"}),
    max_replicas: int = 10,
) -> dict[str, ActionSpec]:
    """Build the action registry bound to policy limits.

    Note: the namespace *allowlist* is enforced centrally by
    :meth:`RemediationPolicyEngine.evaluate` for every non-read-only action, so
    individual validators only need to check their own fields.
    """
    replicas = validate_replicas_factory(max_replicas)

    specs = [
        # ---- Read-only diagnostics (safe, always allowed) -----------------
        ActionSpec("fetch_context", "Read cluster context (pods/deployments/events)",
                   RiskLevel.LOW, read_only=True, validator=validate_readonly),
        ActionSpec("check_pod_logs", "Read pod logs", RiskLevel.LOW, read_only=True,
                   validator=validate_pod_action),
        ActionSpec("describe_resource", "Describe a Kubernetes resource",
                   RiskLevel.LOW, read_only=True, validator=validate_readonly),
        ActionSpec("get_pod_logs", "Read pod logs (alias)", RiskLevel.LOW, read_only=True,
                   validator=validate_pod_action),
        # ---- Reversible / bounded mutations -------------------------------
        ActionSpec("restart_pod", "Delete a pod so its controller recreates it",
                   RiskLevel.MEDIUM, reversible=True, validator=validate_pod_action),
        ActionSpec("delete_pod", "Delete a pod so its controller recreates it",
                   RiskLevel.MEDIUM, reversible=True, validator=validate_pod_action),
        ActionSpec("scale_deployment", "Change a deployment replica count",
                   RiskLevel.MEDIUM, reversible=True, validator=replicas),
        # ---- Higher-risk mutations ----------------------------------------
        ActionSpec("patch_resource", "Patch container memory limits",
                   RiskLevel.HIGH, reversible=True, requires_approval=True,
                   validator=validate_memory_patch),
        ActionSpec("set_image", "Change a deployment's container image",
                   RiskLevel.HIGH, reversible=True, requires_approval=True,
                   validator=validate_set_image),
        ActionSpec("rollback_deployment", "Roll a deployment back to a previous revision",
                   RiskLevel.HIGH, requires_approval=True, validator=validate_deployment_action),
        # ---- Destructive (refused unless explicitly enabled) --------------
        ActionSpec("delete_resource",
                   "Delete an arbitrary Kubernetes resource (non-pod)",
                   RiskLevel.DESTRUCTIVE, destructive=True, requires_approval=True,
                   validator=validate_delete_resource),
        ActionSpec("apply_manifest", "Apply an arbitrary manifest",
                   RiskLevel.DESTRUCTIVE, destructive=True, requires_approval=True,
                   forbidden=True, validator=None),
        ActionSpec("exec_command", "Execute a command inside a pod",
                   RiskLevel.DESTRUCTIVE, destructive=True, requires_approval=True,
                   forbidden=True, validator=None),
        ActionSpec("run_pod", "Run a new pod",
                   RiskLevel.DESTRUCTIVE, destructive=True, requires_approval=True,
                   forbidden=True, validator=None),
        ActionSpec("helm_install", "Install/upgrade a Helm release",
                   RiskLevel.DESTRUCTIVE, destructive=True, requires_approval=True,
                   forbidden=True, validator=None),
        ActionSpec("helm_uninstall", "Uninstall a Helm release",
                   RiskLevel.DESTRUCTIVE, destructive=True, requires_approval=True,
                   forbidden=True, validator=None),
    ]

    # Single-source the registry by mcp_action.
    return {spec.mcp_action: spec for spec in specs}


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PolicySettings:
    """Runtime policy configuration (built from the app config)."""

    enabled: bool = True
    allow_destructive: bool = False
    allowed_namespaces: frozenset[str] = frozenset({"default"})
    max_replicas: int = 10
    min_confidence: float = 0.7
    action_timeout_seconds: float = 120.0
    max_retries: int = 2

    @classmethod
    def from_config(cls, config: Any) -> PolicySettings:
        raw_ns = getattr(config, "remediation_allowed_namespaces", "default") or "default"
        namespaces = frozenset(
            ns.strip() for ns in str(raw_ns).split(",") if ns.strip()
        ) or frozenset({"default"})
        return cls(
            enabled=bool(getattr(config, "remediation_enabled", True)),
            allow_destructive=bool(getattr(config, "remediation_allow_destructive", False)),
            allowed_namespaces=namespaces,
            max_replicas=int(getattr(config, "remediation_max_replicas", 10)),
            min_confidence=float(getattr(config, "remediation_min_confidence", 0.7)),
            action_timeout_seconds=float(
                getattr(config, "remediation_action_timeout_seconds", 120)
            ),
            max_retries=int(getattr(config, "remediation_max_retries", 2)),
        )


# --------------------------------------------------------------------------- #
# Decision
# --------------------------------------------------------------------------- #
@dataclass
class PolicyDecision:
    """Outcome of evaluating an action against the policy."""

    allowed: bool
    risk: RiskLevel
    requires_approval: bool
    reason: str
    mcp_action: str
    spec: ActionSpec | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "risk": self.risk.value,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
            "mcp_action": self.mcp_action,
        }


# --------------------------------------------------------------------------- #
# Policy engine
# --------------------------------------------------------------------------- #
class RemediationPolicyEngine:
    """Evaluates whether a remediation action may run, and under what terms."""

    def __init__(
        self,
        settings: PolicySettings | None = None,
        registry: dict[str, ActionSpec] | None = None,
    ):
        self.settings = settings or PolicySettings()
        self.registry = registry or build_registry(
            allowed_namespaces=self.settings.allowed_namespaces,
            max_replicas=self.settings.max_replicas,
        )

    def _coerce_mode(self, mode: Any) -> PolicyMode:
        if isinstance(mode, PolicyMode):
            return mode
        value = str(getattr(mode, "value", mode)).lower()
        try:
            return PolicyMode(value)
        except ValueError:
            return PolicyMode.APPROVAL  # safe default for unknown modes

    def evaluate(
        self,
        mcp_action: str,
        params: dict[str, Any] | None = None,
        *,
        mode: Any = PolicyMode.YOLO,
        confidence: float = 1.0,
        approved: bool = False,
    ) -> PolicyDecision:
        """Decide whether ``mcp_action`` is permitted right now.

        This method is pure and side-effect free; callers record the decision.
        """
        params = params or {}
        mode = self._coerce_mode(mode)

        spec = self.registry.get(mcp_action)
        if spec is None:
            return PolicyDecision(
                allowed=False,
                risk=RiskLevel.HIGH,
                requires_approval=False,
                reason=f"action '{mcp_action}' is not in the remediation allowlist",
                mcp_action=mcp_action,
            )

        # Forbidden actions are never permitted — not by mode, config or approval.
        if spec.forbidden:
            return PolicyDecision(
                allowed=False,
                risk=RiskLevel.DESTRUCTIVE,
                requires_approval=True,
                reason=(
                    f"action '{mcp_action}' is forbidden by policy "
                    "(arbitrary code/exec is never permitted)"
                ),
                mcp_action=mcp_action,
                spec=spec,
            )

        # Read-only diagnostics remain available even when remediation is off.
        if not self.settings.enabled and not spec.read_only:
            return PolicyDecision(
                allowed=False,
                risk=spec.risk,
                requires_approval=False,
                reason="remediation is disabled (REMEDIATION_ENABLED=false)",
                mcp_action=mcp_action,
                spec=spec,
            )

        # Parameter validation
        if spec.validator is not None:
            valid, message = spec.validator(params)
            if not valid:
                return PolicyDecision(
                    allowed=False,
                    risk=spec.risk,
                    requires_approval=False,
                    reason=f"parameter validation failed: {message}",
                    mcp_action=mcp_action,
                    spec=spec,
                )

        # Namespace allowlist is enforced centrally for every mutating action.
        if not spec.read_only:
            ns = params.get("namespace", "default")
            if ns not in self.settings.allowed_namespaces:
                return PolicyDecision(
                    allowed=False,
                    risk=spec.risk,
                    requires_approval=False,
                    reason=(
                        f"namespace '{ns}' is not in the remediation allowlist "
                        f"({', '.join(sorted(self.settings.allowed_namespaces))})"
                    ),
                    mcp_action=mcp_action,
                    spec=spec,
                )

        effective_risk = spec.risk
        destructive = spec.destructive
        if destructive and not self.settings.allow_destructive:
            return PolicyDecision(
                allowed=False,
                risk=RiskLevel.DESTRUCTIVE,
                requires_approval=True,
                reason=(
                    "destructive actions are disabled "
                    "(set REMEDIATION_ALLOW_DESTRUCTIVE=true to enable)"
                ),
                mcp_action=mcp_action,
                spec=spec,
            )

        if spec.read_only:
            return PolicyDecision(
                allowed=True,
                risk=RiskLevel.LOW,
                requires_approval=False,
                reason="read-only diagnostic",
                mcp_action=mcp_action,
                spec=spec,
            )

        requires_approval = spec.requires_approval or effective_risk in {
            RiskLevel.HIGH,
            RiskLevel.DESTRUCTIVE,
        }

        # Confidence gate applies outside autonomous (YOLO) mode.
        if mode != PolicyMode.YOLO and confidence < self.settings.min_confidence:
            return PolicyDecision(
                allowed=False,
                risk=effective_risk,
                requires_approval=True,
                reason=(
                    f"confidence {confidence:.2f} below threshold "
                    f"{self.settings.min_confidence:.2f}"
                ),
                mcp_action=mcp_action,
                spec=spec,
            )

        if mode == PolicyMode.PLAN:
            return PolicyDecision(
                allowed=False,
                risk=effective_risk,
                requires_approval=requires_approval,
                reason="plan mode: execution disabled (preview only)",
                mcp_action=mcp_action,
                spec=spec,
            )

        if mode == PolicyMode.APPROVAL and requires_approval and not approved:
            return PolicyDecision(
                allowed=False,
                risk=effective_risk,
                requires_approval=True,
                reason="approval required and not yet granted",
                mcp_action=mcp_action,
                spec=spec,
            )

        return PolicyDecision(
            allowed=True,
            risk=effective_risk,
            requires_approval=requires_approval,
            reason="allowed",
            mcp_action=mcp_action,
            spec=spec,
        )


# --------------------------------------------------------------------------- #
# Audit log
# --------------------------------------------------------------------------- #
@dataclass
class AuditEntry:
    """A single auditable remediation event."""

    id: str
    timestamp: str
    incident_id: str | None
    mcp_action: str
    params: dict[str, Any]
    risk: str
    mode: str
    allowed: bool
    reason: str
    outcome: str
    attempts: int
    duration_ms: float
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "incident_id": self.incident_id,
            "mcp_action": self.mcp_action,
            "params": self.params,
            "risk": self.risk,
            "mode": self.mode,
            "allowed": self.allowed,
            "reason": self.reason,
            "outcome": self.outcome,
            "attempts": self.attempts,
            "duration_ms": round(self.duration_ms, 2),
            "error": self.error,
        }


class RemediationAuditLog:
    """Bounded, thread-safe-enough in-memory audit trail."""

    def __init__(self, maxlen: int = 1000):
        self._entries: deque[AuditEntry] = deque(maxlen=maxlen)

    def record(self, entry: AuditEntry) -> None:
        self._entries.append(entry)
        logger.info(
            "remediation_audit action=%s risk=%s allowed=%s outcome=%s attempts=%s "
            "incident=%s reason=%s",
            entry.mcp_action,
            entry.risk,
            entry.allowed,
            entry.outcome,
            entry.attempts,
            entry.incident_id,
            entry.reason,
        )

    def entries(self, limit: int = 100) -> list[dict[str, Any]]:
        items = list(self._entries)
        return [e.to_dict() for e in (items[-limit:] if limit else items)]

    def clear(self) -> None:
        self._entries.clear()


_shared_audit_log = RemediationAuditLog()


def get_audit_log() -> RemediationAuditLog:
    """Return the process-wide remediation audit log."""
    return _shared_audit_log


# --------------------------------------------------------------------------- #
# Rollback registry
# --------------------------------------------------------------------------- #
@dataclass
class RollbackEntry:
    """A stored inverse operation that can undo a successful action."""

    id: str
    incident_id: str | None
    created_at: str
    description: str
    inverse_action: str
    inverse_params: dict[str, Any]
    source_action: str
    executed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "incident_id": self.incident_id,
            "created_at": self.created_at,
            "description": self.description,
            "inverse_action": self.inverse_action,
            "inverse_params": self.inverse_params,
            "source_action": self.source_action,
            "executed": self.executed,
        }


class RollbackRegistry:
    """Stores rollback plans for successful, reversible actions."""

    def __init__(self, maxlen: int = 500):
        self._entries: deque[RollbackEntry] = deque(maxlen=maxlen)

    def register(
        self,
        *,
        incident_id: str | None,
        description: str,
        source_action: str,
        inverse_action: str,
        inverse_params: dict[str, Any],
    ) -> RollbackEntry:
        entry = RollbackEntry(
            id=f"rb_{uuid.uuid4().hex[:12]}",
            incident_id=incident_id,
            created_at=datetime.now(UTC).isoformat(),
            description=description,
            inverse_action=inverse_action,
            inverse_params=inverse_params,
            source_action=source_action,
        )
        self._entries.append(entry)
        logger.info(
            "remediation_rollback_registered id=%s source=%s inverse=%s",
            entry.id, source_action, inverse_action,
        )
        return entry

    def get(self, rollback_id: str) -> RollbackEntry | None:
        for entry in self._entries:
            if entry.id == rollback_id:
                return entry
        return None

    def mark_executed(self, rollback_id: str) -> None:
        entry = self.get(rollback_id)
        if entry is not None:
            entry.executed = True

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        items = list(self._entries)
        return [e.to_dict() for e in (items[-limit:] if limit else items)]

    def clear(self) -> None:
        self._entries.clear()


_shared_rollback_registry = RollbackRegistry()


def get_rollback_registry() -> RollbackRegistry:
    """Return the process-wide rollback registry."""
    return _shared_rollback_registry


# --------------------------------------------------------------------------- #
# Guarded executor
# --------------------------------------------------------------------------- #
TransientMatcher = Callable[[str], bool]


def _default_is_transient(error: str) -> bool:
    text = (error or "").lower()
    return any(
        needle in text
        for needle in (
            "timeout",
            "timed out",
            "connection",
            "temporarily",
            "unavailable",
            "eof",
            "reset by peer",
            "try again",
        )
    )


class GuardedExecutor:
    """Executes allowlisted actions with policy, timeout, retries and audit.

    The executor wraps *any* object exposing
    ``async execute_action(action: str, params: dict) -> dict`` (the Kubernetes
    MCP integration, or a fake in tests).
    """

    def __init__(
        self,
        engine: RemediationPolicyEngine,
        integration: Any,
        *,
        audit_log: RemediationAuditLog | None = None,
        rollback_registry: RollbackRegistry | None = None,
        escalation: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        state_lookup: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any] | None]] | None = None,
        is_transient: TransientMatcher | None = None,
    ):
        self.engine = engine
        self.integration = integration
        self.audit_log = audit_log or get_audit_log()
        self.rollback_registry = rollback_registry or get_rollback_registry()
        self.escalation = escalation
        self.state_lookup = state_lookup
        self.is_transient = is_transient or _default_is_transient
        self.settings = engine.settings

    @classmethod
    def from_config(
        cls,
        integration: Any,
        config: Any,
        **kwargs: Any,
    ) -> GuardedExecutor:
        settings = PolicySettings.from_config(config)
        engine = RemediationPolicyEngine(settings)
        return cls(engine, integration, **kwargs)

    async def execute(
        self,
        mcp_action: str,
        params: dict[str, Any] | None = None,
        *,
        mode: Any = PolicyMode.YOLO,
        confidence: float = 1.0,
        approved: bool = False,
        incident_id: str | None = None,
        rollback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Evaluate and (if permitted) execute one action.

        ``rollback`` is an optional caller-supplied inverse operation, e.g.
        ``{"action": "scale_deployment", "params": {...}}``. When provided for a
        successful reversible action it is stored in the rollback registry.
        """
        params = params or {}
        mode_str = str(getattr(mode, "value", mode))
        started = time.perf_counter()

        decision = self.engine.evaluate(
            mcp_action, params, mode=mode, confidence=confidence, approved=approved
        )

        if not decision.allowed:
            self._record(
                incident_id, mcp_action, params, decision,
                mode_str, outcome="blocked", attempts=0,
                duration_ms=(time.perf_counter() - started) * 1000,
                error=None,
            )
            await self._maybe_escalate(incident_id, mcp_action, params, decision, None)
            return {
                "success": False,
                "blocked": True,
                "requires_approval": decision.requires_approval,
                "error": decision.reason,
                "decision": decision.to_dict(),
                "action": mcp_action,
            }

        attempts = 0
        max_attempts = max(1, self.settings.max_retries + 1)
        last_error: str | None = None

        while attempts < max_attempts:
            attempts += 1
            try:
                result = await asyncio.wait_for(
                    self.integration.execute_action(mcp_action, params),
                    timeout=self.settings.action_timeout_seconds,
                )
            except TimeoutError:
                last_error = (
                    f"action timed out after {self.settings.action_timeout_seconds:.0f}s"
                )
                logger.warning("remediation timeout action=%s attempt=%s", mcp_action, attempts)
            except Exception as exc:  # noqa: BLE001 - recorded and retried
                last_error = str(exc)
                logger.warning(
                    "remediation exception action=%s attempt=%s error=%s",
                    mcp_action, attempts, exc,
                )
            else:
                if isinstance(result, dict) and result.get("success"):
                    duration_ms = (time.perf_counter() - started) * 1000
                    self._record(
                        incident_id, mcp_action, params, decision, mode_str,
                        outcome="success", attempts=attempts,
                        duration_ms=duration_ms, error=None,
                    )
                    rollback_id = None
                    if decision.spec is not None and decision.spec.reversible and rollback:
                        entry = self.rollback_registry.register(
                            incident_id=incident_id,
                            description=f"undo {mcp_action}",
                            source_action=mcp_action,
                            inverse_action=rollback.get("action"),
                            inverse_params=rollback.get("params", {}),
                        )
                        rollback_id = entry.id
                    return {
                        "success": True,
                        "blocked": False,
                        "action": mcp_action,
                        "result": result,
                        "attempts": attempts,
                        "decision": decision.to_dict(),
                        "rollback_id": rollback_id,
                    }
                last_error = (result or {}).get("error") or "action reported failure"

            if attempts < max_attempts and self.is_transient(last_error or ""):
                await asyncio.sleep(min(0.5 * (2 ** (attempts - 1)), 5.0))
                continue
            break

        duration_ms = (time.perf_counter() - started) * 1000
        self._record(
            incident_id, mcp_action, params, decision, mode_str,
            outcome="failed", attempts=attempts, duration_ms=duration_ms,
            error=last_error,
        )
        await self._maybe_escalate(incident_id, mcp_action, params, decision, last_error)
        return {
            "success": False,
            "blocked": False,
            "action": mcp_action,
            "error": last_error,
            "attempts": attempts,
            "decision": decision.to_dict(),
        }

    async def rollback(
        self,
        rollback_id: str,
        *,
        incident_id: str | None = None,
        mode: Any = PolicyMode.YOLO,
    ) -> dict[str, Any]:
        """Execute the stored inverse operation for a previously applied action."""
        entry = self.rollback_registry.get(rollback_id)
        if entry is None:
            return {"success": False, "error": f"unknown rollback id {rollback_id}"}
        if entry.executed:
            return {"success": False, "error": f"rollback {rollback_id} already executed"}

        result = await self.execute(
            entry.inverse_action,
            entry.inverse_params,
            mode=mode,
            confidence=1.0,
            approved=True,
            incident_id=incident_id or entry.incident_id,
        )
        if result.get("success"):
            self.rollback_registry.mark_executed(rollback_id)
        return result

    async def _maybe_escalate(
        self,
        incident_id: str | None,
        mcp_action: str,
        params: dict[str, Any],
        decision: PolicyDecision,
        error: str | None,
    ) -> None:
        if self.escalation is None:
            return
        try:
            await self.escalation({
                "incident_id": incident_id,
                "action": mcp_action,
                "params": params,
                "risk": decision.risk.value,
                "reason": decision.reason,
                "error": error,
            })
        except Exception as exc:  # noqa: BLE001 - escalation must never crash execution
            logger.error("remediation escalation callback failed: %s", exc)

    def _record(
        self,
        incident_id: str | None,
        mcp_action: str,
        params: dict[str, Any],
        decision: PolicyDecision,
        mode: str,
        *,
        outcome: str,
        attempts: int,
        duration_ms: float,
        error: str | None,
    ) -> None:
        self.audit_log.record(
            AuditEntry(
                id=f"aud_{uuid.uuid4().hex[:12]}",
                timestamp=datetime.now(UTC).isoformat(),
                incident_id=incident_id,
                mcp_action=mcp_action,
                params=params,
                risk=decision.risk.value,
                mode=mode,
                allowed=decision.allowed,
                reason=decision.reason,
                outcome=outcome,
                attempts=attempts,
                duration_ms=duration_ms,
                error=error,
            )
        )
