"""Tests for HTTP Binding — uses FastAPI TestClient."""

from __future__ import annotations

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from aip_runtime.models import (
    Capability,
    ExecutionBinding,
    Policy,
    PolicyRule,
    PolicyTarget,
)
from aip_runtime.runtime import AIPRuntime

try:
    from fastapi.testclient import TestClient
    from aip_runtime.http_binding import create_app
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


def _make_runtime() -> AIPRuntime:
    runtime = AIPRuntime()
    cap = Capability(
        capability_id="test.echo",
        version="1.0",
        description="Echo input",
        risk_tier="LOW",
        execution=ExecutionBinding(type="internal", method="echo"),
    )
    runtime.registry.register(cap)
    runtime.register_handler("internal", lambda c, i, o: {"echo": i.get("message", "")})
    return runtime


def _skip_if_no_fastapi():
    if not HAS_FASTAPI:
        print("  SKIP  (fastapi not installed)")
        return True
    return False


# ── POST /invoke ─────────────────────────────────────────────────────────


def test_invoke_success():
    if _skip_if_no_fastapi():
        return

    runtime = _make_runtime()
    client = TestClient(create_app(runtime))

    resp = client.post("/invoke", json={
        "invocation_id": "inv_001",
        "capability_id": "test.echo",
        "actor": {"actor_id": "user-1", "actor_type": "user"},
        "input": {"message": "hello"},
    })

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["output"]["echo"] == "hello"
    assert data["evidence_id"].startswith("ev_")
    assert data["cost"]["latency_ms"] >= 0


def test_invoke_not_found():
    if _skip_if_no_fastapi():
        return

    runtime = _make_runtime()
    client = TestClient(create_app(runtime))

    resp = client.post("/invoke", json={
        "invocation_id": "inv_002",
        "capability_id": "nonexistent",
        "actor": {"actor_id": "user-1", "actor_type": "user"},
        "input": {},
    })

    assert resp.status_code == 422
    data = resp.json()
    assert data["status"] == "error"
    assert data["error"]["code"] == "CAPABILITY_NOT_FOUND"


def test_invoke_policy_deny():
    if _skip_if_no_fastapi():
        return

    runtime = _make_runtime()
    policy = Policy(
        policy_id="pol_deny",
        target=PolicyTarget(actor_types=("agent",)),
        rules=(PolicyRule(rule_id="deny", decision="deny", reason_code="BLOCKED"),),
    )
    runtime.policy_engine.add_policy(policy)
    client = TestClient(create_app(runtime))

    resp = client.post("/invoke", json={
        "invocation_id": "inv_003",
        "capability_id": "test.echo",
        "actor": {"actor_id": "agent-1", "actor_type": "agent"},
        "input": {"message": "hi"},
    })

    assert resp.status_code == 422
    data = resp.json()
    assert data["status"] == "denied"
    assert data["error"]["code"] == "POLICY_DENIED"


# ── GET /capabilities ────────────────────────────────────────────────────


def test_list_capabilities():
    if _skip_if_no_fastapi():
        return

    runtime = _make_runtime()
    # Add a second capability
    cap2 = Capability(
        capability_id="test.greet",
        version="1.0",
        description="Greet someone",
        risk_tier="LOW",
        owner="test",
        tags=("greeting",),
        execution=ExecutionBinding(type="internal"),
    )
    runtime.registry.register(cap2)
    client = TestClient(create_app(runtime))

    resp = client.get("/capabilities")
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 2
    ids = [c["capability_id"] for c in data["capabilities"]]
    assert "test.echo" in ids
    assert "test.greet" in ids


# ── GET /evidence/{id} ──────────────────────────────────────────────────


def test_get_evidence():
    if _skip_if_no_fastapi():
        return

    runtime = _make_runtime()
    client = TestClient(create_app(runtime))

    # First invoke to create evidence
    invoke_resp = client.post("/invoke", json={
        "invocation_id": "inv_ev_001",
        "capability_id": "test.echo",
        "actor": {"actor_id": "user-1", "actor_type": "user"},
        "input": {"message": "test"},
    })
    evidence_id = invoke_resp.json()["evidence_id"]

    # Retrieve evidence
    ev_resp = client.get(f"/evidence/{evidence_id}")
    assert ev_resp.status_code == 200
    data = ev_resp.json()
    assert data["evidence_id"] == evidence_id
    assert data["capability_id"] == "test.echo"
    assert data["status"] == "success"
    assert data["actor"]["actor_id"] == "user-1"
    assert data["input_digest"].startswith("sha256:")
    assert data["cost"]["latency_ms"] >= 0


def test_get_evidence_not_found():
    if _skip_if_no_fastapi():
        return

    runtime = _make_runtime()
    client = TestClient(create_app(runtime))

    resp = client.get("/evidence/ev_nonexistent")
    assert resp.status_code == 404


# ── Full flow: invoke → evidence ─────────────────────────────────────────


def test_full_flow_invoke_then_evidence():
    """Complete demo: invoke capability, retrieve evidence, verify consistency."""
    if _skip_if_no_fastapi():
        return

    runtime = _make_runtime()

    # Add a policy
    policy = Policy(
        policy_id="pol_log",
        target=PolicyTarget(capabilities=("test.*",)),
        rules=(PolicyRule(rule_id="allow_all", decision="allow"),),
    )
    runtime.policy_engine.add_policy(policy)

    client = TestClient(create_app(runtime))

    # Invoke with delegation chain
    invoke_resp = client.post("/invoke", json={
        "invocation_id": "inv_full_001",
        "capability_id": "test.echo",
        "actor": {
            "actor_id": "executor-agent",
            "actor_type": "agent",
            "session_id": "session_xyz",
            "delegation_chain": ["user_alice", "planner", "executor-agent"],
        },
        "input": {"message": "AIP works!"},
        "context": {
            "run_id": "run_001",
            "plan_id": "plan_abc",
            "step_index": 3,
        },
    })

    assert invoke_resp.status_code == 200
    invoke_data = invoke_resp.json()
    assert invoke_data["status"] == "success"
    assert invoke_data["output"]["echo"] == "AIP works!"
    assert invoke_data["policy_decisions"][0]["decision"] == "allow"

    # Retrieve evidence
    evidence_id = invoke_data["evidence_id"]
    ev_resp = client.get(f"/evidence/{evidence_id}")
    ev_data = ev_resp.json()

    assert ev_data["capability_id"] == "test.echo"
    assert ev_data["actor"]["delegation_chain"] == ["user_alice", "planner", "executor-agent"]
    assert ev_data["context"]["run_id"] == "run_001"
    assert ev_data["context"]["step_index"] == 3
    assert ev_data["policy_evaluations"][0]["policy_id"] == "pol_log"


if __name__ == "__main__":
    import inspect

    tests = [
        (name, obj) for name, obj in inspect.getmembers(
            sys.modules[__name__], inspect.isfunction
        )
        if name.startswith("test_")
    ]

    passed = 0
    failed = 0
    skipped = 0
    for name, func in tests:
        try:
            func()
            if not HAS_FASTAPI:
                skipped += 1
            else:
                print(f"  PASS  {name}")
                passed += 1
        except Exception as e:
            print(f"  FAIL  {name}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed, {skipped} skipped, {passed + failed + skipped} total")
    sys.exit(1 if failed else 0)
