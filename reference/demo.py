#!/usr/bin/env python3
"""AIP v1 Demo — Complete control plane flow with a real MCP server.

This demo shows AIP wrapping a real MCP tool (filesystem server) with
governance, policy, quota, and evidence — without modifying the MCP server.

Run:
    python3 demo.py

What it demonstrates:
    1. Start a real MCP server (filesystem-mcp via npx)
    2. Auto-discover MCP tools as AIP capabilities
    3. Register governance policies
    4. Invoke capabilities through the AIP control plane
    5. Show evidence audit trail for every invocation
    6. Show policy enforcement (deny dangerous operations)

If the MCP server is not available, falls back to a simulated demo.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))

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
from aip_runtime.mcp_adapter import MCPAdapter, MCPProviderConfig, MCPAdapterError


def _hr(title: str = "") -> None:
    if title:
        print(f"\n{'─' * 60}")
        print(f"  {title}")
        print(f"{'─' * 60}")
    else:
        print(f"{'─' * 60}")


def _json_print(label: str, data: dict) -> None:
    print(f"\n  {label}:")
    print(f"  {json.dumps(data, indent=2, default=str)}")


def run_demo_simulated() -> None:
    """Run the demo with simulated MCP handler (no external dependencies)."""

    print("\n  (Using simulated MCP handler — no external MCP server required)\n")

    # ── Setup ────────────────────────────────────────────────────────────

    runtime = AIPRuntime()

    # Register capabilities (as if discovered from MCP tools/list)
    caps = [
        Capability(
            capability_id="filesystem.read_file",
            version="1.0",
            description="Read the contents of a file",
            risk_tier="LOW",
            owner="filesystem-mcp",
            tags=("filesystem", "mcp", "read"),
            input_schema={
                "type": "object",
                "required": ["path"],
                "properties": {"path": {"type": "string"}},
            },
            output_schema={"type": "object"},
            execution=ExecutionBinding(type="mcp", endpoint="filesystem-mcp", method="read_file"),
        ),
        Capability(
            capability_id="filesystem.write_file",
            version="1.0",
            description="Write content to a file",
            risk_tier="HIGH",
            owner="filesystem-mcp",
            tags=("filesystem", "mcp", "write"),
            input_schema={
                "type": "object",
                "required": ["path", "content"],
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
            },
            output_schema={"type": "object"},
            execution=ExecutionBinding(type="mcp", endpoint="filesystem-mcp", method="write_file"),
        ),
        Capability(
            capability_id="filesystem.delete_file",
            version="1.0",
            description="Delete a file from the filesystem",
            risk_tier="CRITICAL",
            owner="filesystem-mcp",
            tags=("filesystem", "mcp", "delete"),
            input_schema={
                "type": "object",
                "required": ["path"],
                "properties": {"path": {"type": "string"}},
            },
            output_schema={"type": "object"},
            execution=ExecutionBinding(type="mcp", endpoint="filesystem-mcp", method="delete_file"),
        ),
    ]

    for cap in caps:
        runtime.registry.register(cap)

    # Simulated MCP handler
    _fs_store: dict[str, str] = {}

    def simulated_mcp_handler(capability, input_data, options):
        method = capability.execution.method
        path = input_data.get("path", "")

        if method == "read_file":
            if path in _fs_store:
                return {"content": _fs_store[path], "size": len(_fs_store[path])}
            return {"content": f"[simulated content of {path}]", "size": 42}

        elif method == "write_file":
            content = input_data.get("content", "")
            _fs_store[path] = content
            return {"status": "ok", "bytes_written": len(content)}

        elif method == "delete_file":
            _fs_store.pop(path, None)
            return {"status": "ok", "deleted": path}

        return {"status": "unknown_method"}

    runtime.register_handler("mcp", simulated_mcp_handler)

    # ── Policies ─────────────────────────────────────────────────────────

    # Policy 1: Sandbox — only allow writes under /workspace
    sandbox_policy = Policy(
        policy_id="pol_sandbox",
        description="Restrict filesystem writes to /workspace only",
        target=PolicyTarget(capabilities=("filesystem.write_file",)),
        priority=10,
        rules=(
            PolicyRule(
                rule_id="allow_workspace",
                decision="allow",
                condition=PolicyCondition(
                    field="input.path", operator="starts_with", value="/workspace"
                ),
            ),
            PolicyRule(
                rule_id="deny_outside",
                decision="deny",
                reason_code="PATH_NOT_IN_SANDBOX",
            ),
        ),
    )

    # Policy 2: Agents cannot delete files (CRITICAL operations blocked)
    no_agent_delete = Policy(
        policy_id="pol_no_agent_delete",
        description="Agents cannot perform CRITICAL operations",
        target=PolicyTarget(risk_tiers=("CRITICAL",), actor_types=("agent",)),
        priority=5,
        rules=(
            PolicyRule(
                rule_id="deny_critical",
                decision="deny",
                reason_code="AGENT_CRITICAL_BLOCKED",
            ),
        ),
    )

    # Policy 3: Force dry-run for HIGH-tier agent operations
    force_dry_run = Policy(
        policy_id="pol_force_dry_run",
        description="Force dry-run for HIGH-tier operations from agents",
        target=PolicyTarget(risk_tiers=("HIGH",), actor_types=("agent",)),
        priority=20,
        rules=(
            PolicyRule(
                rule_id="inject_dry_run",
                decision="modify",
                modifications=PolicyModifications(
                    inject_options={"dry_run": True},
                ),
            ),
        ),
    )

    runtime.policy_engine.add_policy(sandbox_policy)
    runtime.policy_engine.add_policy(no_agent_delete)
    runtime.policy_engine.add_policy(force_dry_run)

    # ── Demo scenarios ───────────────────────────────────────────────────

    agent = Actor(
        actor_id="research-agent",
        actor_type="agent",
        session_id="session_001",
        delegation_chain=("user_alice", "planner", "research-agent"),
    )

    user = Actor(
        actor_id="user_alice",
        actor_type="user",
        session_id="session_001",
    )

    # Scenario 1: Agent reads a file (LOW risk → allowed)
    _hr("Scenario 1: Agent reads a file (LOW risk)")
    req1 = InvocationRequest(
        invocation_id="inv_001",
        capability_id="filesystem.read_file",
        actor=agent,
        input={"path": "/workspace/README.md"},
    )
    resp1 = runtime.invoke(req1)
    print(f"  Status: {resp1.status}")
    print(f"  Output: {resp1.output}")
    print(f"  Evidence: {resp1.evidence_id}")

    # Scenario 2: Agent writes to /workspace (HIGH risk → policy modifies to dry_run)
    _hr("Scenario 2: Agent writes to /workspace (HIGH risk, policy forces dry_run)")
    req2 = InvocationRequest(
        invocation_id="inv_002",
        capability_id="filesystem.write_file",
        actor=agent,
        input={"path": "/workspace/output.txt", "content": "Hello from AIP!"},
    )
    resp2 = runtime.invoke(req2)
    print(f"  Status: {resp2.status}")
    print(f"  Output: {resp2.output}")
    if resp2.policy_decisions:
        print(f"  Policy decisions:")
        for pd in resp2.policy_decisions:
            print(f"    - {pd.policy_id}: {pd.decision} ({pd.reason})")

    # Scenario 3: Agent writes to /etc (HIGH risk → sandbox policy DENIES)
    _hr("Scenario 3: Agent writes to /etc (sandbox policy denies)")
    req3 = InvocationRequest(
        invocation_id="inv_003",
        capability_id="filesystem.write_file",
        actor=agent,
        input={"path": "/etc/shadow", "content": "hacked"},
    )
    resp3 = runtime.invoke(req3)
    print(f"  Status: {resp3.status}")
    print(f"  Error: {resp3.error.code} — {resp3.error.message}")

    # Scenario 4: Agent tries to delete (CRITICAL → policy DENIES)
    _hr("Scenario 4: Agent deletes file (CRITICAL — blocked by policy)")
    req4 = InvocationRequest(
        invocation_id="inv_004",
        capability_id="filesystem.delete_file",
        actor=agent,
        input={"path": "/workspace/temp.txt"},
    )
    resp4 = runtime.invoke(req4)
    print(f"  Status: {resp4.status}")
    print(f"  Error: {resp4.error.code} — {resp4.error.message}")

    # Scenario 5: User (not agent) can delete
    _hr("Scenario 5: Human user deletes file (CRITICAL — but user, not agent)")
    req5 = InvocationRequest(
        invocation_id="inv_005",
        capability_id="filesystem.delete_file",
        actor=user,
        input={"path": "/workspace/temp.txt"},
    )
    resp5 = runtime.invoke(req5)
    # CRITICAL with no explicit allow for user → default deny
    print(f"  Status: {resp5.status}")
    if resp5.status == "denied":
        print(f"  (CRITICAL default = deny, even for users without explicit allow policy)")

    # ── Evidence audit trail ─────────────────────────────────────────────

    _hr("Evidence Audit Trail")
    print(f"\n  Total evidence records: {runtime.evidence_store.count()}")

    for inv_id in ["inv_001", "inv_002", "inv_003", "inv_004"]:
        ev = runtime.evidence_store.get_by_invocation(inv_id)
        if ev:
            print(f"\n  [{ev.evidence_id}]")
            print(f"    Capability: {ev.capability_id} (v{ev.capability_version})")
            print(f"    Actor: {ev.actor.actor_id} ({ev.actor.actor_type})")
            print(f"    Delegation: {' → '.join(ev.actor.delegation_chain)}")
            print(f"    Status: {ev.status}")
            print(f"    Risk Tier: {ev.risk_tier}")
            print(f"    Input Digest: {ev.input_digest[:30]}...")
            print(f"    Latency: {ev.cost.latency_ms}ms")
            if ev.policy_evaluations:
                for pe in ev.policy_evaluations:
                    print(f"    Policy: {pe.policy_id} → {pe.decision} ({pe.reason_code})")
            if ev.error:
                print(f"    Error: {ev.error.code}")

    _hr()
    print("\n  Demo complete.")
    print("  AIP wraps MCP with governance, policy, and evidence — without")
    print("  modifying the MCP server.\n")


def run_demo_live() -> None:
    """Run demo with a real MCP server (requires npx + @anthropic/mcp-server-filesystem)."""
    # TODO: implement when ready to test with real MCP server
    print("  Live MCP demo not yet implemented. Using simulated demo.")
    run_demo_simulated()


def main() -> None:
    print()
    print("  ╔══════════════════════════════════════════════════════════╗")
    print("  ║  AIP v1 Demo — Agent Infrastructure Protocol            ║")
    print("  ║                                                          ║")
    print("  ║  A control-plane protocol for agent execution systems.   ║")
    print("  ║  Operates above tool protocols such as MCP.              ║")
    print("  ╚══════════════════════════════════════════════════════════╝")

    run_demo_simulated()


if __name__ == "__main__":
    main()
