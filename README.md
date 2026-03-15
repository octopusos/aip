# Agent Infrastructure Protocol (AIP)

**AIP is a control-plane protocol for agent execution systems. It is designed to operate *above* tool invocation protocols such as MCP.**

AIP makes governance, audit, risk management, and resource control **protocol-native** concerns — not afterthoughts bolted on by each enterprise.

```
Agent Runtime (Claude, GPT, Cursor, custom agents)
    ↓
AIP Control Plane (capability registry, policy engine, quota, evidence store)
    ↓
Execution Adapters
    ↓
MCP / REST / CLI / Container / Local
```

## The Problem

Current tool protocols solve one thing: **agent → tool invocation**.

They don't answer:
- *Is this agent allowed to call this tool?* (governance)
- *How many times has it called it today?* (quota)
- *What did it do, and can we prove it?* (audit)
- *How do we stop a runaway agent from burning $10K?* (budget)
- *Which human approved this action?* (delegation chain)

Every enterprise building with MCP ends up reinventing these layers. AIP standardizes them.

## AIP vs MCP

AIP does **not** replace MCP. It wraps MCP (and other transports) with a governance layer.

| Concern | MCP | AIP |
|---------|-----|-----|
| Tool invocation | Yes | Yes (via adapters) |
| Capability contracts (risk, schema, lifecycle) | No | **Yes** |
| Policy enforcement (allow / deny / approve) | No | **Yes** |
| Budget and quota | No | **Yes** |
| Audit trail (every invocation) | No | **Yes** |
| Multi-agent delegation chains | No | **Yes** |
| Circuit breaker (per capability) | No | **Yes** |
| Version resolution | No | **Yes** |
| Execution transport | stdio / SSE | **Transport-agnostic** |

Any existing MCP server works as an AIP execution backend — **without modification**.

## Quick Start

```bash
# Clone
git clone https://github.com/octopusos/agent-infra-protocol.git
cd agent-infra-protocol

# Run the demo (no external dependencies)
python3 reference/demo.py

# Run tests (34 tests)
python3 reference/tests/test_runtime.py
python3 reference/tests/test_mcp_adapter.py

# With HTTP binding (optional)
pip install fastapi pydantic httpx
python3 reference/tests/test_http_binding.py
```

## Demo Output

```
Scenario 1: Agent reads a file (LOW risk)
  Status: success
  Evidence: ev_14140b63b4e7

Scenario 2: Agent writes to /workspace (HIGH risk, policy forces dry_run)
  Status: success
  Policy: pol_sandbox → allow
  Policy: pol_force_dry_run → modify (injected dry_run=true)

Scenario 3: Agent writes to /etc (sandbox policy denies)
  Status: denied
  Error: POLICY_DENIED — PATH_NOT_IN_SANDBOX

Scenario 4: Agent deletes file (CRITICAL — blocked by policy)
  Status: denied
  Error: POLICY_DENIED — AGENT_CRITICAL_BLOCKED

Evidence Audit Trail:
  [ev_14140b63b4e7]
    Capability: filesystem.read_file (v1.0)
    Actor: research-agent (agent)
    Delegation: user_alice → planner → research-agent
    Risk Tier: LOW
    Input Digest: sha256:1e2c05a1b355...
```

## Core Concepts

AIP v1 defines four objects:

### Capability

A governed unit of functionality. Not just "what it does" — also what it risks, what it costs, and how it executes.

```json
{
  "capability_id": "github.repo.read",
  "version": "1.0",
  "risk_tier": "LOW",
  "execution": { "type": "mcp", "endpoint": "github-mcp", "method": "get_file_contents" },
  "constraints": { "max_calls_per_minute": 60, "timeout_ms": 10000 }
}
```

### Invocation

A request-response cycle through the control plane.

```json
{
  "invocation_id": "inv_001",
  "capability_id": "github.repo.read",
  "actor": {
    "actor_id": "executor-agent",
    "actor_type": "agent",
    "delegation_chain": ["user_alice", "planner", "executor-agent"]
  },
  "input": { "repo": "octopusos/octopus", "path": "README.md" }
}
```

### Policy

Governance rules that gate invocations. Supports AND/OR/NOT conditions, glob targeting, and five decision types.

```json
{
  "policy_id": "pol_sandbox",
  "target": { "capabilities": ["filesystem.write*"] },
  "rules": [
    { "rule_id": "allow_workspace", "decision": "allow",
      "condition": { "field": "input.path", "operator": "starts_with", "value": "/workspace" } },
    { "rule_id": "deny_rest", "decision": "deny", "reason_code": "PATH_NOT_ALLOWED" }
  ]
}
```

### Evidence

Immutable audit record. Every invocation — success or failure — produces one.

```json
{
  "evidence_id": "ev_x9y8z7",
  "capability_id": "github.repo.read",
  "actor": { "actor_id": "executor-agent", "delegation_chain": ["user_alice", "planner", "executor-agent"] },
  "status": "success",
  "input_digest": "sha256:e3b0c44298fc1c...",
  "policy_evaluations": [{ "policy_id": "pol_read", "decision": "allow" }],
  "cost": { "latency_ms": 142 }
}
```

## Architecture

Every invocation flows through five stages:

```
1. Resolve Capability     → Registry lookup + version resolution + schema validation
2. Evaluate Policies      → Run matching policies (deny/allow/approve/modify)
3. Check Quota            → Verify budget not exceeded
4. Dispatch Execution     → Route to adapter (MCP / REST / CLI / internal)
5. Record Evidence        → Immutable audit record
```

## Reference Implementation

The `reference/` directory contains a complete, working Python implementation:

| Module | Purpose |
|--------|---------|
| `models.py` | Frozen dataclasses for all AIP objects |
| `registry.py` | Capability registration + version resolution |
| `policy_engine.py` | Condition evaluation + decision logic + modify merge |
| `evidence_store.py` | Append-only audit store with SHA-256 digests |
| `runtime.py` | AIP control flow (5 stages) |
| `mcp_adapter.py` | MCP server bridge (auto-discovery, input/output normalization) |
| `http_binding.py` | FastAPI wrapper (POST /invoke, GET /capabilities, GET /evidence/{id}) |

34 tests. Zero dependencies for core runtime. FastAPI optional for HTTP binding.

## MCP Adapter

Wrap any MCP server as governed AIP capabilities in three lines:

```python
from aip_runtime import AIPRuntime
from aip_runtime.mcp_adapter import MCPAdapter, MCPProviderConfig

runtime = AIPRuntime()
adapter = MCPAdapter()

# Start MCP server
adapter.register_provider(MCPProviderConfig(
    provider_id="github-mcp",
    command=["npx", "-y", "@modelcontextprotocol/server-github"],
))

# Auto-discover tools → AIP capabilities
for cap in adapter.discover_capabilities("github-mcp"):
    runtime.registry.register(cap)

# Register adapter as execution handler
runtime.register_handler("mcp", adapter.handle)

# Now every MCP invocation goes through AIP governance
```

## HTTP API

```bash
# Invoke a capability
curl -X POST http://localhost:8000/invoke -H 'Content-Type: application/json' -d '{
  "invocation_id": "inv_001",
  "capability_id": "github.repo.read",
  "actor": {"actor_id": "agent-1", "actor_type": "agent"},
  "input": {"repo": "octopusos/octopus", "path": "README.md"}
}'

# List capabilities
curl http://localhost:8000/capabilities

# Get evidence
curl http://localhost:8000/evidence/ev_x9y8z7
```

## Specification

The full AIP-1 RFC and JSON schemas are in `spec/`:

```
spec/
├── aip-1.md                 # Full RFC specification
└── schemas/
    ├── capability.json      # Capability Contract
    ├── invocation.json      # Invocation Request/Response
    ├── policy.json          # Policy + condition language
    ├── evidence.json        # Evidence Record
    └── quota.json           # Quota Specification
```

## Design Principles

1. **Capability-first** — The core abstraction is a *capability*, not a tool. Capabilities declare risk, cost, and lifecycle.
2. **Governance-native** — Policy, approval, quota, and audit are protocol primitives.
3. **Execution-agnostic** — AIP defines *what* flows between layers, not *how*. Wire transport is an implementation choice.
4. **Enterprise-ready** — Secret isolation, cost control, delegation chains, compliance audit.
5. **Incrementally adoptable** — Existing MCP servers work without modification.

## Roadmap

- [x] AIP-1 RFC specification
- [x] JSON schemas (5 objects)
- [x] Python reference implementation (34 tests)
- [x] MCP adapter with auto-discovery
- [x] HTTP binding (FastAPI)
- [ ] PyPI package (`pip install aip-runtime`)
- [ ] TypeScript SDK
- [ ] Live MCP server demo
- [ ] Streaming invocations (AIP-2)
- [ ] Federation (AIP-3)

## Naming

**AIP** is a working title for **Agent Infrastructure Protocol**. If ecosystem adoption requires disambiguation, the spec may later be published under a longer canonical name.

## License

Apache 2.0

## Origin

AIP was extracted from the governance and capability infrastructure of [OctopusOS](https://octopusos.com), where these patterns have been implemented and proven across 834+ tests.
