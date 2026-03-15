"""AIP Runtime — the main entry point that wires together registry, policy, evidence.

This is the core of the reference implementation. It implements the
AIP-1 §2.2 control flow:

    1. Resolve Capability
    2. Evaluate Policies
    3. Check Quota (basic)
    4. Dispatch Execution
    5. Record Evidence
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from aip_runtime.models import (
    Actor,
    Capability,
    Evidence,
    ExecutionDetail,
    InvocationCost,
    InvocationError,
    InvocationRequest,
    InvocationResponse,
    PolicyDecisionSummary,
    PolicyEvaluation,
    InvocationContext,
)
from aip_runtime.registry import CapabilityRegistry
from aip_runtime.policy_engine import PolicyEngine
from aip_runtime.evidence_store import EvidenceStore


# Type for execution handlers: (capability, input, options) -> output dict
ExecutionHandler = Callable[[Capability, dict[str, Any], dict[str, Any]], dict[str, Any]]


class AIPRuntime:
    """Reference implementation of the AIP control plane.

    Usage:
        runtime = AIPRuntime()
        runtime.registry.register(capability)
        runtime.policy_engine.add_policy(policy)
        runtime.register_handler("internal", my_handler)

        response = runtime.invoke(request)
    """

    def __init__(self) -> None:
        self.registry = CapabilityRegistry()
        self.policy_engine = PolicyEngine()
        self.evidence_store = EvidenceStore()
        self._handlers: dict[str, ExecutionHandler] = {}

    def register_handler(self, transport_type: str, handler: ExecutionHandler) -> None:
        """Register an execution handler for a transport type."""
        self._handlers[transport_type] = handler

    def invoke(self, request: InvocationRequest) -> InvocationResponse:
        """Execute the full AIP control flow for an invocation."""
        t0 = time.monotonic()
        evidence_id = f"ev_{uuid.uuid4().hex[:12]}"

        # ── Step 1: Resolve Capability ───────────────────────────────────
        capability = self.registry.get(
            request.capability_id, request.capability_version
        )
        if capability is None:
            error_code = (
                "CAPABILITY_VERSION_NOT_FOUND"
                if request.capability_version
                else "CAPABILITY_NOT_FOUND"
            )
            return self._fail(
                request, evidence_id, t0,
                error_code=error_code,
                message=f"Capability {request.capability_id}"
                        + (f"@{request.capability_version}" if request.capability_version else "")
                        + " not found",
                status="error",
                capability=capability,
            )

        # ── Step 2: Evaluate Policies ────────────────────────────────────
        decision, summaries, evaluations, mods = self.policy_engine.evaluate(
            request, capability
        )

        if decision == "deny":
            return self._fail(
                request, evidence_id, t0,
                error_code="POLICY_DENIED",
                message="Invocation denied by policy",
                status="denied",
                capability=capability,
                policy_summaries=summaries,
                policy_evaluations=evaluations,
            )

        if decision == "require_approval":
            return self._fail(
                request, evidence_id, t0,
                error_code="POLICY_DENIED",
                message="Invocation requires approval",
                status="denied",
                capability=capability,
                policy_summaries=summaries,
                policy_evaluations=evaluations,
            )

        # ── Step 3: Apply Modifications ──────────────────────────────────
        effective_input = dict(request.input)
        if "override_input" in mods:
            effective_input.update(mods["override_input"])

        effective_options = {
            "dry_run": request.options.dry_run,
            "timeout_ms": request.options.timeout_ms,
            "priority": request.options.priority,
            "trace": request.options.trace,
        }
        if "inject_options" in mods:
            effective_options.update(mods["inject_options"])

        # ── Step 4: Dispatch Execution ───────────────────────────────────
        transport_type = capability.execution.type if capability.execution else "internal"
        handler = self._handlers.get(transport_type)

        if handler is None:
            return self._fail(
                request, evidence_id, t0,
                error_code="TRANSPORT_ERROR",
                message=f"No handler registered for transport '{transport_type}'",
                status="error",
                capability=capability,
                policy_summaries=summaries,
                policy_evaluations=evaluations,
            )

        try:
            output = handler(capability, effective_input, effective_options)
        except Exception as exc:
            return self._fail(
                request, evidence_id, t0,
                error_code="EXECUTION_FAILED",
                message=str(exc),
                status="error",
                capability=capability,
                policy_summaries=summaries,
                policy_evaluations=evaluations,
                retryable=True,
            )

        # ── Step 5: Record Evidence & Return ─────────────────────────────
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        cost = InvocationCost(
            latency_ms=elapsed_ms,
            execution_ms=elapsed_ms,
        )

        evidence = Evidence(
            evidence_id=evidence_id,
            invocation_id=request.invocation_id,
            capability_id=request.capability_id,
            capability_version=capability.version,
            actor=request.actor,
            timestamp=datetime.now(timezone.utc).isoformat(),
            status="success",
            risk_tier=mods.get("effective_risk_tier", capability.risk_tier),
            context=request.context,
            input_digest=EvidenceStore.compute_digest(effective_input),
            output_digest=EvidenceStore.compute_digest(output),
            policy_evaluations=tuple(evaluations),
            cost=cost,
            execution=ExecutionDetail(
                transport_type=transport_type,
                endpoint=capability.execution.endpoint if capability.execution else "",
            ),
        )
        self.evidence_store.record(evidence)

        return InvocationResponse(
            invocation_id=request.invocation_id,
            status="success",
            output=output,
            cost=cost,
            evidence_id=evidence_id,
            policy_decisions=tuple(summaries),
        )

    def _fail(
        self,
        request: InvocationRequest,
        evidence_id: str,
        t0: float,
        *,
        error_code: str,
        message: str,
        status: str,
        capability: Capability | None = None,
        policy_summaries: list[PolicyDecisionSummary] | None = None,
        policy_evaluations: list[PolicyEvaluation] | None = None,
        retryable: bool = False,
    ) -> InvocationResponse:
        """Create a failure response and record evidence."""
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        error = InvocationError(
            code=error_code,
            message=message,
            retryable=retryable,
        )
        cost = InvocationCost(latency_ms=elapsed_ms)

        evidence = Evidence(
            evidence_id=evidence_id,
            invocation_id=request.invocation_id,
            capability_id=request.capability_id,
            capability_version=request.capability_version,
            actor=request.actor,
            timestamp=datetime.now(timezone.utc).isoformat(),
            status=status,
            risk_tier=capability.risk_tier if capability else "",
            context=request.context,
            input_digest=EvidenceStore.compute_digest(request.input),
            policy_evaluations=tuple(policy_evaluations or []),
            cost=cost,
            error=error,
        )
        self.evidence_store.record(evidence)

        return InvocationResponse(
            invocation_id=request.invocation_id,
            status=status,
            error=error,
            cost=cost,
            evidence_id=evidence_id,
            policy_decisions=tuple(policy_summaries or []),
        )
