"""Core data models for AIP v1.

All models are frozen dataclasses — immutable after construction.
These map 1:1 to the JSON schemas in spec/schemas/.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# ── Risk Tier ────────────────────────────────────────────────────────────────

RISK_TIER_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}


def most_restrictive_tier(a: str, b: str) -> str:
    """Return the more restrictive (higher) risk tier."""
    return a if RISK_TIER_ORDER.get(a, 0) >= RISK_TIER_ORDER.get(b, 0) else b


# ── Capability ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ExecutionBinding:
    type: str  # mcp | rest | cli | internal | container | worker
    endpoint: str = ""
    method: str = ""
    config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Lifecycle:
    status: str = "active"  # shadow | staged | active | deprecated
    promoted_at: str | None = None
    deprecated_at: str | None = None
    successor: str | None = None


@dataclass(frozen=True)
class Capability:
    capability_id: str
    version: str
    description: str
    risk_tier: str  # LOW | MEDIUM | HIGH | CRITICAL
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    owner: str = ""
    tags: tuple[str, ...] = ()
    constraints: dict[str, Any] = field(default_factory=dict)
    auth_requirements: dict[str, Any] = field(default_factory=dict)
    execution: ExecutionBinding | None = None
    lifecycle: Lifecycle = field(default_factory=Lifecycle)

    @property
    def major_version(self) -> int:
        return int(self.version.split(".")[0])

    @property
    def minor_version(self) -> int:
        return int(self.version.split(".")[1])


# ── Actor ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Actor:
    actor_id: str
    actor_type: str  # agent | user | system | scheduler
    session_id: str = ""
    delegation_chain: tuple[str, ...] = ()


# ── Invocation ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class InvocationContext:
    run_id: str = ""
    plan_id: str = ""
    step_index: int = 0
    parent_invocation_id: str = ""
    idempotency_key: str = ""


@dataclass(frozen=True)
class InvocationOptions:
    dry_run: bool = False
    timeout_ms: int = 0
    priority: str = "normal"
    trace: bool = False


@dataclass(frozen=True)
class InvocationRequest:
    invocation_id: str
    capability_id: str
    actor: Actor
    input: dict[str, Any] = field(default_factory=dict)
    capability_version: str = ""
    context: InvocationContext = field(default_factory=InvocationContext)
    options: InvocationOptions = field(default_factory=InvocationOptions)


@dataclass(frozen=True)
class InvocationCost:
    latency_ms: int = 0
    execution_ms: int = 0
    tokens_consumed: int = 0
    cost_units: float = 0.0
    cost_currency: str = "USD"


@dataclass(frozen=True)
class InvocationError:
    code: str
    message: str
    detail: dict[str, Any] = field(default_factory=dict)
    retryable: bool = False
    retry_after_ms: int = 0


@dataclass(frozen=True)
class PolicyDecisionSummary:
    policy_id: str
    decision: str  # allow | deny | require_approval | modify
    reason: str = ""


@dataclass(frozen=True)
class InvocationResponse:
    invocation_id: str
    status: str  # success | error | denied | timeout | circuit_open | quota_exceeded
    output: dict[str, Any] = field(default_factory=dict)
    error: InvocationError | None = None
    cost: InvocationCost = field(default_factory=InvocationCost)
    evidence_id: str = ""
    policy_decisions: tuple[PolicyDecisionSummary, ...] = ()


# ── Policy ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PolicyCondition:
    field: str = ""
    operator: str = ""  # eq | ne | gt | lt | gte | lte | in | not_in | matches | starts_with | contains
    value: Any = None
    all_of: tuple[PolicyCondition, ...] = ()
    any_of: tuple[PolicyCondition, ...] = ()
    not_: PolicyCondition | None = None  # 'not' is reserved


@dataclass(frozen=True)
class PolicyModifications:
    override_input: dict[str, Any] = field(default_factory=dict)
    inject_options: dict[str, Any] = field(default_factory=dict)
    override_effective_risk_tier: str = ""


@dataclass(frozen=True)
class PolicyApproval:
    approvers: tuple[str, ...] = ()
    timeout_ms: int = 30000
    auto_approve_below_risk: float = 0.0


@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    decision: str  # allow | deny | require_approval | modify | log_only
    description: str = ""
    condition: PolicyCondition | None = None
    reason_code: str = ""
    modifications: PolicyModifications | None = None
    approval: PolicyApproval | None = None


@dataclass(frozen=True)
class PolicyTarget:
    capabilities: tuple[str, ...] = ()
    risk_tiers: tuple[str, ...] = ()
    actors: tuple[str, ...] = ()
    actor_types: tuple[str, ...] = ()


@dataclass(frozen=True)
class Policy:
    policy_id: str
    target: PolicyTarget
    rules: tuple[PolicyRule, ...]
    description: str = ""
    enabled: bool = True
    priority: int = 100


# ── Evidence ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PolicyEvaluation:
    policy_id: str
    decision: str
    rule_id: str = ""
    reason_code: str = ""
    evaluation_ms: int = 0


@dataclass(frozen=True)
class ExecutionDetail:
    transport_type: str = ""
    endpoint: str = ""
    retry_count: int = 0
    circuit_state: str = "closed"


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    invocation_id: str
    capability_id: str
    actor: Actor
    timestamp: str  # ISO 8601
    status: str
    capability_version: str = ""
    risk_tier: str = ""
    context: InvocationContext = field(default_factory=InvocationContext)
    input_digest: str = ""
    output_digest: str = ""
    output_summary: dict[str, Any] = field(default_factory=dict)
    policy_evaluations: tuple[PolicyEvaluation, ...] = ()
    cost: InvocationCost = field(default_factory=InvocationCost)
    execution: ExecutionDetail = field(default_factory=ExecutionDetail)
    error: InvocationError | None = None


# ── Quota ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class QuotaSpec:
    scope: str = "capability"  # capability | actor | session | tenant | global
    max_calls_per_minute: int = 0
    max_calls_per_hour: int = 0
    max_calls_per_day: int = 0
    max_tokens_per_day: int = 0
    max_cost_per_day: float = 0.0
    cost_currency: str = "USD"
    max_parallel: int = 0
