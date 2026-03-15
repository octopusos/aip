"""Policy Engine — evaluates policies against invocations per AIP-1 §3.3."""

from __future__ import annotations

import fnmatch
import re
import time
from typing import Any

from aip_runtime.models import (
    Capability,
    InvocationRequest,
    Policy,
    PolicyCondition,
    PolicyDecisionSummary,
    PolicyEvaluation,
    PolicyModifications,
    RISK_TIER_ORDER,
    most_restrictive_tier,
)


# Default decisions when no policy explicitly allows (AIP-1 §3.3.3 rule 6)
_DEFAULT_BY_RISK = {
    "LOW": "allow",
    "MEDIUM": "allow",
    "HIGH": "require_approval",
    "CRITICAL": "deny",
}


class PolicyEngine:
    """Evaluate policies against invocation requests.

    Implements:
    - Policy targeting (capability, risk tier, actor)
    - Condition evaluation (field access, operators, AND/OR/NOT)
    - Decision semantics (deny=terminal, require_approval=terminal, modify=cumulative)
    - Modification merge rules (last-writer-wins, risk tier monotonicity)
    """

    def __init__(self) -> None:
        self._policies: list[Policy] = []

    def add_policy(self, policy: Policy) -> None:
        self._policies.append(policy)
        self._policies.sort(key=lambda p: p.priority)

    def remove_policy(self, policy_id: str) -> bool:
        before = len(self._policies)
        self._policies = [p for p in self._policies if p.policy_id != policy_id]
        return len(self._policies) < before

    def evaluate(
        self,
        request: InvocationRequest,
        capability: Capability,
    ) -> tuple[str, list[PolicyDecisionSummary], list[PolicyEvaluation], dict[str, Any]]:
        """Evaluate all matching policies.

        Returns:
            (final_decision, decision_summaries, evaluations, accumulated_modifications)

        final_decision: "allow" | "deny" | "require_approval"
        """
        summaries: list[PolicyDecisionSummary] = []
        evaluations: list[PolicyEvaluation] = []
        accumulated_mods: dict[str, Any] = {}
        effective_risk_tier = capability.risk_tier
        has_explicit_allow = False

        for policy in self._policies:
            if not policy.enabled:
                continue
            if not self._policy_matches_target(policy, request, capability):
                continue

            for rule in policy.rules:
                t0 = time.monotonic()

                # Check condition
                if rule.condition and not self._evaluate_condition(
                    rule.condition, request, capability
                ):
                    continue

                elapsed_ms = int((time.monotonic() - t0) * 1000)

                eval_record = PolicyEvaluation(
                    policy_id=policy.policy_id,
                    rule_id=rule.rule_id,
                    decision=rule.decision,
                    reason_code=rule.reason_code,
                    evaluation_ms=elapsed_ms,
                )
                evaluations.append(eval_record)

                summary = PolicyDecisionSummary(
                    policy_id=policy.policy_id,
                    decision=rule.decision,
                    reason=rule.reason_code,
                )
                summaries.append(summary)

                # Terminal: deny
                if rule.decision == "deny":
                    return "deny", summaries, evaluations, {}

                # Terminal: require_approval
                if rule.decision == "require_approval":
                    return "require_approval", summaries, evaluations, {}

                # Cumulative: modify
                if rule.decision == "modify" and rule.modifications:
                    mods = rule.modifications
                    if mods.override_input:
                        accumulated_mods.setdefault("override_input", {})
                        accumulated_mods["override_input"].update(mods.override_input)
                    if mods.inject_options:
                        accumulated_mods.setdefault("inject_options", {})
                        accumulated_mods["inject_options"].update(mods.inject_options)
                    # Risk tier monotonicity: only allow more restrictive
                    if mods.override_effective_risk_tier:
                        candidate = mods.override_effective_risk_tier
                        # MUST NOT reduce below capability's declared tier
                        if RISK_TIER_ORDER.get(candidate, 0) >= RISK_TIER_ORDER.get(
                            capability.risk_tier, 0
                        ):
                            effective_risk_tier = most_restrictive_tier(
                                effective_risk_tier, candidate
                            )

                if rule.decision == "allow":
                    has_explicit_allow = True

                if rule.decision == "log_only":
                    pass  # Continue evaluation

                # First matching rule per policy, then move to next policy
                break

        if effective_risk_tier != capability.risk_tier:
            accumulated_mods["effective_risk_tier"] = effective_risk_tier

        # Default decision based on risk tier (AIP-1 §3.3.3 rule 6)
        if has_explicit_allow:
            return "allow", summaries, evaluations, accumulated_mods

        default = _DEFAULT_BY_RISK.get(capability.risk_tier, "deny")
        return default, summaries, evaluations, accumulated_mods

    # ── Targeting ────────────────────────────────────────────────────────

    def _policy_matches_target(
        self, policy: Policy, request: InvocationRequest, capability: Capability
    ) -> bool:
        target = policy.target

        # If no targeting criteria, policy matches everything
        has_any = (
            target.capabilities
            or target.risk_tiers
            or target.actors
            or target.actor_types
        )
        if not has_any:
            return True

        # Capability targeting (glob patterns)
        if target.capabilities:
            if not any(
                fnmatch.fnmatch(request.capability_id, pat)
                for pat in target.capabilities
            ):
                return False

        # Risk tier targeting
        if target.risk_tiers:
            if capability.risk_tier not in target.risk_tiers:
                return False

        # Actor targeting (glob patterns)
        if target.actors:
            if not any(
                fnmatch.fnmatch(request.actor.actor_id, pat)
                for pat in target.actors
            ):
                return False

        # Actor type targeting
        if target.actor_types:
            if request.actor.actor_type not in target.actor_types:
                return False

        return True

    # ── Condition evaluation ─────────────────────────────────────────────

    def _evaluate_condition(
        self,
        cond: PolicyCondition,
        request: InvocationRequest,
        capability: Capability,
    ) -> bool:
        # Composite: all_of (AND)
        if cond.all_of:
            return all(
                self._evaluate_condition(c, request, capability) for c in cond.all_of
            )

        # Composite: any_of (OR)
        if cond.any_of:
            return any(
                self._evaluate_condition(c, request, capability) for c in cond.any_of
            )

        # Composite: not
        if cond.not_:
            return not self._evaluate_condition(cond.not_, request, capability)

        # Leaf condition: field + operator + value
        if not cond.field or not cond.operator:
            return True  # No condition = always matches

        actual = self._resolve_field(cond.field, request, capability)
        return self._compare(actual, cond.operator, cond.value)

    def _resolve_field(
        self, field_path: str, request: InvocationRequest, capability: Capability
    ) -> Any:
        """Resolve a dot-path field from the invocation request."""
        # Top-level virtual fields
        if field_path == "capability_id":
            return request.capability_id
        if field_path == "risk_tier":
            return capability.risk_tier

        parts = field_path.split(".")
        root = parts[0]
        rest = parts[1:]

        if root == "input":
            obj: Any = request.input
        elif root == "actor":
            obj = {
                "actor_id": request.actor.actor_id,
                "actor_type": request.actor.actor_type,
                "session_id": request.actor.session_id,
            }
        elif root == "options":
            obj = {
                "dry_run": request.options.dry_run,
                "timeout_ms": request.options.timeout_ms,
                "priority": request.options.priority,
                "trace": request.options.trace,
            }
        elif root == "context":
            obj = {
                "run_id": request.context.run_id,
                "plan_id": request.context.plan_id,
                "step_index": request.context.step_index,
            }
        else:
            return None

        for part in rest:
            if isinstance(obj, dict):
                obj = obj.get(part)
            else:
                return None
            if obj is None:
                return None

        return obj

    def _compare(self, actual: Any, operator: str, expected: Any) -> bool:
        """Compare a resolved value against an expected value."""
        if operator == "eq":
            return actual == expected
        if operator == "ne":
            return actual != expected
        if operator == "gt":
            return actual is not None and actual > expected
        if operator == "lt":
            return actual is not None and actual < expected
        if operator == "gte":
            return actual is not None and actual >= expected
        if operator == "lte":
            return actual is not None and actual <= expected
        if operator == "in":
            return actual in (expected or [])
        if operator == "not_in":
            return actual not in (expected or [])
        if operator == "starts_with":
            return isinstance(actual, str) and actual.startswith(str(expected))
        if operator == "contains":
            return isinstance(actual, str) and str(expected) in actual
        if operator == "matches":
            return isinstance(actual, str) and bool(re.search(str(expected), actual))
        return False
