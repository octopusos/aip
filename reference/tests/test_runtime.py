"""End-to-end tests for AIP Runtime reference implementation."""

from __future__ import annotations

import sys
import os

# Add reference dir to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from aip_runtime.models import (
    Actor,
    Capability,
    ExecutionBinding,
    InvocationRequest,
    InvocationOptions,
    Lifecycle,
    Policy,
    PolicyCondition,
    PolicyModifications,
    PolicyRule,
    PolicyTarget,
)
from aip_runtime.runtime import AIPRuntime


def _make_runtime() -> AIPRuntime:
    """Create a runtime with a test capability and handler."""
    runtime = AIPRuntime()

    # Register a test capability
    cap = Capability(
        capability_id="test.echo",
        version="1.0",
        description="Echo input back",
        risk_tier="LOW",
        input_schema={"type": "object", "properties": {"message": {"type": "string"}}},
        output_schema={"type": "object", "properties": {"echo": {"type": "string"}}},
        execution=ExecutionBinding(type="internal", method="echo"),
    )
    runtime.registry.register(cap)

    # Register handler
    def echo_handler(cap, input_data, options):
        return {"echo": input_data.get("message", "")}

    runtime.register_handler("internal", echo_handler)
    return runtime


def _make_request(
    invocation_id: str = "inv_001",
    capability_id: str = "test.echo",
    message: str = "hello",
    actor_type: str = "user",
) -> InvocationRequest:
    return InvocationRequest(
        invocation_id=invocation_id,
        capability_id=capability_id,
        actor=Actor(actor_id="test-user", actor_type=actor_type),
        input={"message": message},
    )


# ── Basic invocation ────────────────────────────────────────────────────


def test_basic_invoke():
    runtime = _make_runtime()
    req = _make_request()
    resp = runtime.invoke(req)

    assert resp.status == "success"
    assert resp.output == {"echo": "hello"}
    assert resp.evidence_id.startswith("ev_")
    assert resp.invocation_id == "inv_001"


def test_evidence_recorded():
    runtime = _make_runtime()
    req = _make_request()
    resp = runtime.invoke(req)

    ev = runtime.evidence_store.get(resp.evidence_id)
    assert ev is not None
    assert ev.capability_id == "test.echo"
    assert ev.status == "success"
    assert ev.actor.actor_id == "test-user"
    assert ev.input_digest.startswith("sha256:")


# ── Capability not found ────────────────────────────────────────────────


def test_capability_not_found():
    runtime = _make_runtime()
    req = _make_request(capability_id="nonexistent.tool")
    resp = runtime.invoke(req)

    assert resp.status == "error"
    assert resp.error is not None
    assert resp.error.code == "CAPABILITY_NOT_FOUND"


def test_capability_version_not_found():
    runtime = _make_runtime()
    req = InvocationRequest(
        invocation_id="inv_v",
        capability_id="test.echo",
        capability_version="9.9",
        actor=Actor(actor_id="test-user", actor_type="user"),
        input={"message": "hi"},
    )
    resp = runtime.invoke(req)

    assert resp.status == "error"
    assert resp.error.code == "CAPABILITY_VERSION_NOT_FOUND"


# ── Version resolution ──────────────────────────────────────────────────


def test_version_resolution_latest():
    runtime = _make_runtime()

    # Register v1.1
    cap_v11 = Capability(
        capability_id="test.echo",
        version="1.1",
        description="Echo v1.1",
        risk_tier="LOW",
        execution=ExecutionBinding(type="internal"),
    )
    runtime.registry.register(cap_v11)

    def handler(cap, inp, opts):
        return {"echo": inp.get("message", ""), "version": cap.version}

    runtime.register_handler("internal", handler)

    req = _make_request()
    resp = runtime.invoke(req)

    assert resp.status == "success"
    assert resp.output["version"] == "1.1"  # Latest


def test_version_resolution_skips_deprecated():
    runtime = _make_runtime()

    # Register v1.1 as deprecated
    cap_deprecated = Capability(
        capability_id="test.echo",
        version="1.1",
        description="Deprecated",
        risk_tier="LOW",
        execution=ExecutionBinding(type="internal"),
        lifecycle=Lifecycle(status="deprecated"),
    )
    runtime.registry.register(cap_deprecated)

    def handler(cap, inp, opts):
        return {"echo": inp.get("message", ""), "version": cap.version}

    runtime.register_handler("internal", handler)

    req = _make_request()
    resp = runtime.invoke(req)

    assert resp.status == "success"
    assert resp.output["version"] == "1.0"  # Skipped deprecated 1.1


# ── Policy: deny ────────────────────────────────────────────────────────


def test_policy_deny():
    runtime = _make_runtime()

    policy = Policy(
        policy_id="pol_deny_agents",
        target=PolicyTarget(actor_types=("agent",)),
        rules=(
            PolicyRule(rule_id="deny_all", decision="deny", reason_code="AGENTS_BLOCKED"),
        ),
    )
    runtime.policy_engine.add_policy(policy)

    req = _make_request(actor_type="agent")
    resp = runtime.invoke(req)

    assert resp.status == "denied"
    assert resp.error.code == "POLICY_DENIED"

    # User should still work
    req_user = _make_request(actor_type="user", invocation_id="inv_user")
    resp_user = runtime.invoke(req_user)
    assert resp_user.status == "success"


# ── Policy: modify ──────────────────────────────────────────────────────


def test_policy_modify_input():
    runtime = _make_runtime()

    policy = Policy(
        policy_id="pol_force_upper",
        target=PolicyTarget(capabilities=("test.echo",)),
        rules=(
            PolicyRule(
                rule_id="force_prefix",
                decision="modify",
                modifications=PolicyModifications(
                    override_input={"message": "MODIFIED"},
                ),
            ),
        ),
    )
    runtime.policy_engine.add_policy(policy)

    req = _make_request(message="original")
    resp = runtime.invoke(req)

    assert resp.status == "success"
    assert resp.output["echo"] == "MODIFIED"


# ── Policy: condition evaluation ─────────────────────────────────────


def test_policy_condition_starts_with():
    runtime = _make_runtime()

    # Register filesystem capability
    fs_cap = Capability(
        capability_id="filesystem.write",
        version="1.0",
        description="Write file",
        risk_tier="HIGH",
        execution=ExecutionBinding(type="internal"),
    )
    runtime.registry.register(fs_cap)
    runtime.register_handler("internal", lambda c, i, o: {"status": "ok"})

    # Policy: only allow writes under /workspace
    policy = Policy(
        policy_id="pol_sandbox",
        target=PolicyTarget(capabilities=("filesystem.write",)),
        priority=10,
        rules=(
            PolicyRule(
                rule_id="allow_workspace",
                decision="allow",
                condition=PolicyCondition(
                    field="input.path",
                    operator="starts_with",
                    value="/workspace",
                ),
            ),
            PolicyRule(rule_id="deny_rest", decision="deny", reason_code="PATH_BLOCKED"),
        ),
    )
    runtime.policy_engine.add_policy(policy)

    # Allowed path
    req_ok = InvocationRequest(
        invocation_id="inv_ok",
        capability_id="filesystem.write",
        actor=Actor(actor_id="agent-1", actor_type="agent"),
        input={"path": "/workspace/test.txt", "content": "data"},
    )
    resp_ok = runtime.invoke(req_ok)
    assert resp_ok.status == "success"

    # Blocked path
    req_bad = InvocationRequest(
        invocation_id="inv_bad",
        capability_id="filesystem.write",
        actor=Actor(actor_id="agent-1", actor_type="agent"),
        input={"path": "/etc/passwd", "content": "hack"},
    )
    resp_bad = runtime.invoke(req_bad)
    assert resp_bad.status == "denied"


# ── Policy: risk tier monotonicity ──────────────────────────────────


def test_risk_tier_monotonicity():
    runtime = _make_runtime()

    # Two policies both try to modify risk tier
    pol_a = Policy(
        policy_id="pol_a",
        target=PolicyTarget(capabilities=("test.echo",)),
        priority=10,
        rules=(
            PolicyRule(
                rule_id="escalate",
                decision="modify",
                modifications=PolicyModifications(
                    override_effective_risk_tier="HIGH",
                ),
            ),
        ),
    )
    pol_b = Policy(
        policy_id="pol_b",
        target=PolicyTarget(capabilities=("test.echo",)),
        priority=20,
        rules=(
            PolicyRule(
                rule_id="try_lower",
                decision="modify",
                modifications=PolicyModifications(
                    override_effective_risk_tier="MEDIUM",
                ),
            ),
        ),
    )
    runtime.policy_engine.add_policy(pol_a)
    runtime.policy_engine.add_policy(pol_b)

    req = _make_request()
    resp = runtime.invoke(req)

    # Should succeed (LOW capability, explicit allow from default)
    assert resp.status == "success"

    # Evidence should show HIGH (most restrictive wins)
    ev = runtime.evidence_store.get(resp.evidence_id)
    assert ev.risk_tier == "HIGH"


# ── Policy: composite conditions (AND/OR) ───────────────────────────


def test_composite_conditions():
    runtime = _make_runtime()

    policy = Policy(
        policy_id="pol_composite",
        target=PolicyTarget(),
        rules=(
            PolicyRule(
                rule_id="deny_agent_dry_run_false",
                decision="deny",
                condition=PolicyCondition(
                    all_of=(
                        PolicyCondition(field="actor.actor_type", operator="eq", value="agent"),
                        PolicyCondition(
                            not_=PolicyCondition(
                                field="options.dry_run", operator="eq", value=True
                            )
                        ),
                    ),
                ),
                reason_code="AGENT_MUST_DRY_RUN",
            ),
        ),
    )
    runtime.policy_engine.add_policy(policy)

    # Agent without dry_run → denied
    req_agent = _make_request(actor_type="agent")
    resp = runtime.invoke(req_agent)
    assert resp.status == "denied"

    # Agent with dry_run → allowed
    req_dry = InvocationRequest(
        invocation_id="inv_dry",
        capability_id="test.echo",
        actor=Actor(actor_id="agent-1", actor_type="agent"),
        input={"message": "hi"},
        options=InvocationOptions(dry_run=True),
    )
    resp_dry = runtime.invoke(req_dry)
    assert resp_dry.status == "success"

    # User without dry_run → allowed (condition doesn't match)
    req_user = InvocationRequest(
        invocation_id="inv_user2",
        capability_id="test.echo",
        actor=Actor(actor_id="user-1", actor_type="user"),
        input={"message": "hi"},
    )
    resp_user = runtime.invoke(req_user)
    assert resp_user.status == "success"


# ── Evidence store ──────────────────────────────────────────────────


def test_evidence_query():
    runtime = _make_runtime()

    for i in range(5):
        req = _make_request(invocation_id=f"inv_{i}", message=f"msg_{i}")
        runtime.invoke(req)

    assert runtime.evidence_store.count() == 5

    results = runtime.evidence_store.query(capability_id="test.echo")
    assert len(results) == 5

    results = runtime.evidence_store.query(actor_id="test-user", limit=3)
    assert len(results) == 3


def test_evidence_digest_consistency():
    from aip_runtime.evidence_store import EvidenceStore

    data = {"message": "hello", "count": 42}
    d1 = EvidenceStore.compute_digest(data)
    d2 = EvidenceStore.compute_digest(data)
    assert d1 == d2
    assert d1.startswith("sha256:")
    assert len(d1) == 71  # "sha256:" + 64 hex chars


# ── Default risk-based decisions ─────────────────────────────────────


def test_critical_default_deny():
    runtime = _make_runtime()

    cap = Capability(
        capability_id="bank.transfer",
        version="1.0",
        description="Transfer funds",
        risk_tier="CRITICAL",
        execution=ExecutionBinding(type="internal"),
    )
    runtime.registry.register(cap)
    runtime.register_handler("internal", lambda c, i, o: {"status": "ok"})

    req = InvocationRequest(
        invocation_id="inv_bank",
        capability_id="bank.transfer",
        actor=Actor(actor_id="agent-1", actor_type="agent"),
        input={"amount": 1000},
    )
    resp = runtime.invoke(req)

    # CRITICAL with no explicit allow policy → default deny
    assert resp.status == "denied"


def test_execution_error_recorded():
    runtime = _make_runtime()

    def failing_handler(cap, inp, opts):
        raise RuntimeError("Something broke")

    runtime.register_handler("internal", failing_handler)

    req = _make_request(invocation_id="inv_fail")
    resp = runtime.invoke(req)

    assert resp.status == "error"
    assert resp.error.code == "EXECUTION_FAILED"
    assert "Something broke" in resp.error.message

    # Evidence should still be recorded
    ev = runtime.evidence_store.get(resp.evidence_id)
    assert ev is not None
    assert ev.status == "error"


if __name__ == "__main__":
    # Run all tests
    import inspect

    tests = [
        (name, obj) for name, obj in inspect.getmembers(
            sys.modules[__name__], inspect.isfunction
        )
        if name.startswith("test_")
    ]

    passed = 0
    failed = 0
    for name, func in tests:
        try:
            func()
            print(f"  PASS  {name}")
            passed += 1
        except Exception as e:
            print(f"  FAIL  {name}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
    sys.exit(1 if failed else 0)
