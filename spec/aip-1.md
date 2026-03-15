# AIP-1: Agent Infrastructure Protocol v1

| Field | Value |
|-------|-------|
| **AIP** | 1 |
| **Title** | Agent Infrastructure Protocol v1 |
| **Status** | Draft |
| **Created** | 2026-03-15 |
| **Authors** | OctopusOS Contributors |

## Abstract

This document specifies the Agent Infrastructure Protocol (AIP), an open protocol that defines a standard **control plane** between AI agent runtimes and tool execution layers. AIP introduces four core objects — **Capability**, **Invocation**, **Policy**, and **Evidence** — to make governance, audit, risk management, and resource control protocol-native concerns rather than application-level afterthoughts.

AIP is positioned as a **governance layer above tool protocols** (such as MCP). It does not replace existing tool invocation mechanisms; it wraps them with a standardized control plane.

## 1. Motivation

### 1.1 Problem Statement

Current AI agent tool protocols (MCP, function calling, tool use) solve a narrow problem: **agent → tool invocation**. They lack:

- **Capability abstraction**: Tools are atomic and ungoverned. There is no standard way to declare risk, budget, or approval requirements.
- **Governance**: No protocol-level policy enforcement. Every enterprise must build its own permission, quota, and audit layer.
- **Multi-agent coordination**: Current protocols assume a single agent talking to a single tool. Multi-agent systems require delegation chains, shared context, and coordinated resource management.
- **Runtime control**: No standard for quota, rate limiting, circuit breaking, cost tracking, or scheduling.
- **Observability**: No standard audit trail. Compliance teams cannot answer "what did the agent do, why, and at what cost?"

### 1.2 Design Goals

1. **Capability-first**: The core abstraction is a *capability* — a governed, typed, risk-classified unit of functionality — not a raw tool.
2. **Governance-native**: Policy, approval, quota, and audit are protocol primitives, not optional extensions.
3. **Execution-agnostic**: AIP does not mandate transport. MCP, REST, CLI, containers, and in-process handlers are all valid execution bindings.
4. **Enterprise-ready**: Authentication, secret isolation, cost control, and compliance audit are first-class.
5. **Incrementally adoptable**: Existing MCP servers work as AIP execution backends through a thin adapter layer.

### 1.3 Protocol Scope

AIP v1 standardizes **control-plane objects, semantics, and conformance behavior**. It does not standardize a runtime wire transport.

Implementations MAY expose an AIP Runtime via HTTP/JSON, gRPC, stdio, message bus, or any other transport mechanism. The choice of wire transport is an **implementation binding**, not a protocol conformance requirement. AIP v1 specifies *what* flows between layers (Capability, Invocation, Policy, Evidence), not *how* those objects are serialized on the wire.

This is a deliberate design choice: premature transport standardization would raise adoption barriers and create binding conflicts with existing tool protocols. The semantic layer must stabilize before a wire format can be meaningfully standardized.

### 1.4 Relationship to MCP

```
┌──────────────────────────────────────────┐
│            Agent Runtime                 │
│  (Claude, GPT, Cursor, custom agents)    │
├──────────────────────────────────────────┤
│         AIP Control Plane                │
│  (capability registry, policy engine,    │
│   quota manager, evidence store)         │
├──────────────────────────────────────────┤
│         Execution Adapters               │
├────────┬────────┬────────┬───────────────┤
│  MCP   │  REST  │  CLI   │ Internal/etc  │
└────────┴────────┴────────┴───────────────┘
```

AIP ⊃ MCP. AIP provides the control plane; MCP (and others) provide transport.

## 2. Architecture

### 2.1 Layer Model

AIP defines a four-layer architecture:

| Layer | Responsibility | Components |
|-------|---------------|------------|
| **Agent Layer** | Reasoning, planning, task execution | Agent runtime, planner, memory |
| **Control Plane** | Governance, registry, observability | Capability registry, policy engine, quota manager, evidence store |
| **Capability Layer** | Capability contracts and lifecycle | Capability manifests, version management, lifecycle tracking |
| **Execution Layer** | Tool invocation via various transports | MCP adapter, REST adapter, CLI adapter, internal handlers |

### 2.2 Control Flow

Every capability invocation follows this path:

```
Agent Runtime
    │
    ▼
┌─────────────────────┐
│  1. Resolve         │ Look up capability in registry
│     Capability      │ Validate input against schema
├─────────────────────┤
│  2. Evaluate        │ Run all matching policies
│     Policies        │ Enforce allow/deny/approve/modify
├─────────────────────┤
│  3. Check           │ Verify quota not exceeded
│     Quota           │ Reserve budget units
├─────────────────────┤
│  4. Dispatch        │ Route to execution adapter
│     Execution       │ Handle transport (MCP/REST/CLI/...)
├─────────────────────┤
│  5. Record          │ Create immutable evidence record
│     Evidence        │ Emit telemetry
└─────────────────────┘
    │
    ▼
  Response
```

### 2.3 Failure Modes

AIP defines explicit failure modes at each layer:

| Failure | Status Code | Layer |
|---------|-------------|-------|
| Capability not found | `CAPABILITY_NOT_FOUND` | Registry |
| Input validation failed | `INPUT_VALIDATION_FAILED` | Registry |
| Policy denied | `POLICY_DENIED` | Policy |
| Approval required | `APPROVAL_REQUIRED` | Policy |
| Quota exceeded | `QUOTA_EXCEEDED` | Quota |
| Auth required/failed | `AUTH_REQUIRED` / `AUTH_FAILED` | Auth |
| Execution error | `EXECUTION_FAILED` | Execution |
| Timeout | `TIMEOUT` | Execution |
| Circuit open | `CIRCUIT_OPEN` | Execution |
| Transport error | `TRANSPORT_ERROR` | Execution |

## 3. Core Objects

AIP v1 defines four core objects. Full JSON Schema definitions are provided in the `schemas/` directory.

### 3.1 Capability

A **Capability** is the fundamental unit of AIP. It declares:

- **What** it does (description, input/output schemas)
- **What it risks** (risk tier: LOW / MEDIUM / HIGH / CRITICAL)
- **What it costs** (constraints: rate limits, timeouts, budgets)
- **How it authenticates** (auth requirements)
- **How it executes** (execution binding: MCP / REST / CLI / internal)
- **Where it is in its lifecycle** (shadow / staged / active / deprecated)

#### 3.1.1 Capability ID Convention

Capability IDs use dot-separated hierarchical namespacing:

```
<domain>.<resource>.<action>
```

Examples:
- `github.repo.read`
- `filesystem.write`
- `database.query`
- `browser.navigate`
- `email.send`

#### 3.1.2 Risk Tiers

Every capability MUST declare a risk tier:

| Tier | Meaning | Examples |
|------|---------|----------|
| `LOW` | Read-only, no side effects | Read a file, query a database |
| `MEDIUM` | External access, reversible side effects | HTTP fetch, send notification |
| `HIGH` | Data mutation, hard to reverse | Write file, delete record, deploy code |
| `CRITICAL` | Financial, irreversible, or affects core systems | Transfer funds, delete database, modify IAM |

Risk tiers drive default policy behavior (see §3.3).

#### 3.1.3 Lifecycle

Capabilities progress through lifecycle stages:

```
shadow → staged → active → deprecated
```

- **shadow**: Capability is registered but invocations are logged only (no execution). Used for monitoring and testing.
- **staged**: Limited rollout. Invocations execute but with tighter constraints.
- **active**: Full production use.
- **deprecated**: Being phased out. A `successor` capability ID should be specified.

#### 3.1.4 Capability Versioning

Capability versions follow `MAJOR.MINOR` semantics:

- **MINOR** increments MUST be **backward compatible**. A capability at version `1.1` MUST accept all inputs that `1.0` accepted and MUST NOT remove or change the semantics of existing output fields.
- **MAJOR** increments indicate **breaking changes**. A capability at version `2.0` MAY change input/output schemas, risk tier, or constraints in incompatible ways.
- Within the same major version, the capability's `input_schema` may only be **relaxed** (new optional fields) and the `output_schema` may only be **extended** (new fields added, existing fields preserved).

#### 3.1.5 Version Resolution

When an invocation specifies `capability_version`:

- The AIP runtime MUST perform an **exact match** against registered capabilities in v1. Fuzzy or range-based resolution is deferred to future versions.
- If no exact match exists, the runtime MUST return `CAPABILITY_VERSION_NOT_FOUND`.

When an invocation omits `capability_version`:

- The AIP runtime MUST resolve to the **latest non-deprecated active version** of the capability.
- If multiple major versions coexist (e.g., `1.3` and `2.0`), the runtime MUST select the latest version with `lifecycle.status = "active"`.
- If no active version exists, the runtime MUST return `CAPABILITY_NOT_FOUND`.

### 3.2 Invocation

An **Invocation** is a single request-response cycle against a capability.

#### 3.2.1 Request

```json
{
  "invocation_id": "inv_a1b2c3d4",
  "capability_id": "github.repo.read",
  "actor": {
    "actor_id": "agent-executor-1",
    "actor_type": "agent",
    "delegation_chain": ["user_alice", "planner_agent", "agent-executor-1"]
  },
  "input": {
    "repo": "octopusos/octopus",
    "path": "README.md"
  },
  "context": {
    "run_id": "run_001",
    "plan_id": "plan_abc",
    "step_index": 2
  },
  "options": {
    "dry_run": false,
    "trace": true
  }
}
```

#### 3.2.2 Response

```json
{
  "invocation_id": "inv_a1b2c3d4",
  "status": "success",
  "output": {
    "content": "# OctopusOS\n...",
    "size_bytes": 4096
  },
  "cost": {
    "latency_ms": 142,
    "cost_units": 0.001,
    "cost_currency": "USD"
  },
  "evidence_id": "ev_x9y8z7",
  "policy_decisions": [
    { "policy_id": "pol_github_read", "decision": "allow" }
  ]
}
```

#### 3.2.3 Actor Model

The `actor` field identifies who is making the invocation. The `delegation_chain` is critical for multi-agent systems:

```
user_alice → planner_agent → executor_agent → tool
```

Each link in the chain is recorded, enabling:
- **Least-privilege enforcement**: Each agent in the chain can only use capabilities delegated to it.
- **Audit trail**: Every invocation traces back to the originating user.
- **Blame assignment**: When something goes wrong, the chain shows exactly which agent made which decision.

#### 3.2.4 Idempotency

Clients MAY include an `idempotency_key` in the invocation context. If the AIP runtime receives a duplicate idempotency key, it MUST return the cached response without re-executing the capability.

### 3.3 Policy

A **Policy** defines governance rules that gate invocations.

#### 3.3.1 Policy Targeting

Policies can target invocations by:
- **Capability**: Specific IDs or glob patterns (`filesystem.*`)
- **Risk tier**: All capabilities at a given tier (`HIGH`, `CRITICAL`)
- **Actor**: Specific actors or actor types

#### 3.3.2 Policy Decisions

| Decision | Effect |
|----------|--------|
| `allow` | Invocation proceeds |
| `deny` | Invocation is rejected with `POLICY_DENIED` |
| `require_approval` | Invocation is paused until a human approves |
| `modify` | Invocation proceeds with modified input/options |
| `log_only` | Invocation proceeds but a warning is recorded |

#### 3.3.3 Policy Evaluation Order

1. Policies are evaluated in `priority` order (lower = first).
2. `deny` decisions are **terminal** — no further policies are evaluated.
3. `require_approval` decisions are **terminal** — invocation pauses.
4. `modify` decisions are **cumulative** — modifications are applied and evaluation continues.
5. `allow` decisions continue evaluation (later policies may still deny).
6. If no policy explicitly allows, the default depends on the capability's risk tier:
   - `LOW`: default allow
   - `MEDIUM`: default allow
   - `HIGH`: default require_approval
   - `CRITICAL`: default deny

#### 3.3.4 Modification Merge Rules

When multiple policies produce `modify` decisions for the same invocation:

1. **Application order**: Modifications are applied in policy evaluation order (by `priority`, lower first).
2. **Field-level override**: If two policies modify the same `input` field or `options` field, the **later** modification (higher priority number) overwrites the earlier one. This follows last-writer-wins semantics.
3. **Risk tier monotonicity**: When multiple policies set `override_effective_risk_tier`, the resolved effective tier is the **most restrictive** (highest) among all modifications. A policy MUST NOT reduce governance strictness — the effective risk tier can only stay the same or become more restrictive relative to the capability's declared `risk_tier`. Implementations MUST reject or ignore any policy that attempts to lower the effective risk tier below the capability's declared tier.

Example: If Policy A (priority 10) sets `override_effective_risk_tier: "HIGH"` and Policy B (priority 20) sets `override_effective_risk_tier: "MEDIUM"`, the resolved tier is `HIGH` (most restrictive wins), not `MEDIUM`.

#### 3.3.5 Condition Language

Policy conditions support:
- **Field access**: Dot-path into the invocation request (`input.path`, `actor.actor_type`)
- **Operators**: `eq`, `ne`, `gt`, `lt`, `gte`, `lte`, `in`, `not_in`, `matches`, `starts_with`, `contains`
- **Composition**: `all_of` (AND), `any_of` (OR), `not` (NOT)

### 3.4 Evidence

Every invocation — whether successful or not — MUST produce an **Evidence** record.

#### 3.4.1 Evidence Guarantees

- **Immutable**: Evidence records cannot be modified after creation.
- **Complete**: Every invocation produces exactly one evidence record.
- **Auditable**: Records contain enough information to answer "who did what, when, why, and at what cost."
- **Privacy-aware**: Input/output can be stored as digests (SHA-256 hashes) rather than raw values. This supports audit without exposing sensitive data.

#### 3.4.2 Evidence Fields

Required:
- `evidence_id`, `invocation_id`, `capability_id`, `actor`, `timestamp`, `status`

Recommended:
- `risk_tier`, `cost`, `policy_evaluations`, `execution` details

Optional:
- `input_snapshot` / `output_summary` (may be omitted for privacy)
- `trace` (detailed execution timeline, when requested)
- `replay` (deterministic replay support)

#### 3.4.3 Replay Support

Evidence records MAY include replay metadata that enables deterministic re-execution:

```json
{
  "replay": {
    "deterministic": true,
    "replay_digest": "sha256:...",
    "replay_bundle_ref": "s3://evidence/bundles/ev_x9y8z7.tar.gz"
  }
}
```

This is critical for:
- **Incident investigation**: Replay the exact invocation that caused a failure.
- **Compliance**: Prove that an invocation produced a specific output.
- **Testing**: Regression testing against recorded invocations.

## 4. Execution Bindings

AIP is execution-agnostic. The `execution` field in a Capability Contract specifies how it runs.

### 4.1 Supported Transport Types

| Type | Description | Example |
|------|-------------|---------|
| `mcp` | Model Context Protocol server | `{"type": "mcp", "endpoint": "github-mcp", "method": "get_file_contents"}` |
| `rest` | HTTP REST API | `{"type": "rest", "endpoint": "https://api.github.com", "method": "GET"}` |
| `cli` | Command-line tool | `{"type": "cli", "endpoint": "git", "method": "log --oneline"}` |
| `internal` | In-process function | `{"type": "internal", "method": "fs.write"}` |
| `container` | Container execution | `{"type": "container", "endpoint": "ghcr.io/tool:latest"}` |
| `worker` | Async worker queue | `{"type": "worker", "endpoint": "queue://tools"}` |

### 4.2 MCP Adapter

Since MCP is the most common tool protocol in the AI ecosystem, AIP provides a first-class adapter:

```
AIP Invocation Request
    │
    ▼
┌─────────────────────┐
│  MCP Adapter        │
│  - Map capability   │
│    to MCP tool      │
│  - Translate input  │
│  - Call MCP server  │
│  - Normalize output │
└─────────────────────┘
    │
    ▼
MCP Server (stdio/SSE)
```

Any existing MCP server can be wrapped as an AIP capability without modification to the MCP server itself. See `examples/mcp-adapter.md` for details.

### 4.3 Transport Normalization

All transports MUST normalize their output to a common structure:

```json
{
  "status": "success | error",
  "output": { },
  "error": { "code": "...", "message": "..." },
  "latency_ms": 142
}
```

This ensures that the control plane (policy evaluation, evidence recording, cost tracking) works identically regardless of the underlying transport.

## 5. Authentication and Secrets

### 5.1 Authentication Methods

AIP supports:

| Method | Use Case |
|--------|----------|
| `oauth2` | User identity delegation |
| `api_key` | System-to-system access |
| `oidc` | Enterprise SSO |
| `mtls` | Service mesh / inter-service |
| `bearer_token` | Token-based auth |

### 5.2 Secret Isolation

Credentials MUST NOT appear in:
- Invocation requests (use capability-level credential binding)
- Evidence records (use digest references)
- Policy definitions

Credentials are resolved at the execution layer, never exposed to the agent.

## 6. Quota and Budget

Quota is a **governed runtime resource constraint**, not a core AIP object. It is a reusable schema that can be attached to capabilities, actors, sessions, or tenants. The canonical quota shape is defined in [`schemas/quota.json`](schemas/quota.json).

### 6.1 Quota Model

AIP supports multiple quota dimensions and scopes:

```json
{
  "scope": "capability",
  "max_calls_per_minute": 60,
  "max_calls_per_day": 10000,
  "max_tokens_per_day": 1000000,
  "max_cost_per_day": 50.00,
  "cost_currency": "USD",
  "max_parallel": 5
}
```

Quotas MAY be declared at four scopes:

| Scope | Meaning |
|-------|---------|
| `capability` | Limits apply to all invocations of a specific capability |
| `actor` | Limits apply to all invocations by a specific actor |
| `session` | Limits apply within a single session/run |
| `tenant` | Limits apply across all actors in an organization |
| `global` | Limits apply system-wide |

When quotas exist at multiple scopes, the **most restrictive** limit applies.

### 6.2 Budget Enforcement

- Quotas are checked **before** execution (step 3 in the control flow).
- If a quota would be exceeded, the invocation returns `QUOTA_EXCEEDED`.
- The runtime SHOULD include the exceeded quota dimension in the error detail (e.g., `"exceeded": "max_calls_per_day"`).

## 7. Circuit Breaker

### 7.1 Per-Capability Circuit Breaker

AIP implementations SHOULD implement circuit breakers per capability:

```
CLOSED ──(failure threshold)──► OPEN ──(reset timeout)──► HALF_OPEN
   ▲                                                         │
   └─────────────────(success)───────────────────────────────┘
```

- **CLOSED**: Normal operation.
- **OPEN**: Invocations immediately return `CIRCUIT_OPEN`. No execution occurs.
- **HALF_OPEN**: A single probe invocation is allowed. If it succeeds, circuit closes. If it fails, circuit opens again.

### 7.2 Circuit State in Evidence

The circuit breaker state at invocation time is recorded in the evidence record, enabling post-hoc analysis of availability patterns.

## 8. Multi-Agent Support

### 8.1 Delegation

AIP supports multi-agent delegation through the `delegation_chain` in the Actor model:

```
User (Alice)
  └── Planner Agent
        └── Research Agent → github.repo.read
        └── Writer Agent → filesystem.write
```

Each agent in the chain:
- Can only invoke capabilities it has been delegated
- Is recorded in the evidence trail
- Can have its own policy constraints

### 8.2 Agent Roles

AIP defines standard agent roles for multi-agent systems:

| Role | Responsibility |
|------|---------------|
| `planner` | Creates execution plans, delegates to executors |
| `executor` | Invokes capabilities to complete plan steps |
| `supervisor` | Monitors execution, enforces constraints, handles escalation |
| `auditor` | Reviews evidence, flags anomalies |

## 9. Conformance

### 9.1 Conformance Levels

| Level | Requirements |
|-------|-------------|
| **AIP Core** | Capability resolution, invocation request/response, evidence recording |
| **AIP Governed** | Core + policy evaluation + quota enforcement |
| **AIP Full** | Governed + multi-agent support + circuit breaker + replay |

### 9.2 Required Behaviors

An AIP-conformant implementation MUST:

1. Resolve capability IDs to Capability Contracts.
2. Validate invocation input against the capability's `input_schema`.
3. Record an Evidence record for every invocation (including failures).
4. Return structured errors with defined error codes.

An AIP-conformant implementation SHOULD:

5. Evaluate policies before execution.
6. Enforce quota limits.
7. Support at least one execution binding (MCP recommended).
8. Implement per-capability circuit breakers.

## 10. Security Considerations

### 10.1 Least Privilege

Capabilities SHOULD be defined at the narrowest useful granularity. `github.repo.read` is preferable to a single `github` capability that can do everything.

### 10.2 Audit Completeness

Evidence records MUST be tamper-evident. Implementations SHOULD use append-only storage and content-addressable digests.

### 10.3 Delegation Risks

Multi-agent delegation chains can amplify privilege if not carefully constrained. Implementations SHOULD enforce that delegated capabilities are a **subset** of the delegator's capabilities.

### 10.4 Input Sanitization

The AIP control plane validates input against JSON Schema, but this does not prevent injection attacks within string values. Execution adapters MUST sanitize inputs appropriate to their transport (e.g., shell escaping for CLI, parameterized queries for SQL).

## 11. Future Extensions (Out of Scope for v1)

The following are explicitly deferred to future AIP versions:

- **Scheduler**: Time-based or event-triggered invocation scheduling.
- **Federation**: Cross-organization capability sharing and trust.
- **Marketplace**: Capability discovery and distribution.
- **Streaming**: Long-running invocations with incremental output.
- **Transactions**: Multi-capability atomic operations with rollback.

## 12. References

- [Model Context Protocol (MCP)](https://modelcontextprotocol.io/)
- [OctopusOS Kernel Contracts](https://github.com/octopusos/octopus)
- [JSON Schema 2020-12](https://json-schema.org/draft/2020-12/schema)
- [OWASP Top 10](https://owasp.org/www-project-top-ten/)

## Appendix A: Schema Files

- [`capability.json`](schemas/capability.json) — Capability Contract
- [`invocation.json`](schemas/invocation.json) — Invocation Request/Response
- [`policy.json`](schemas/policy.json) — Policy Object
- [`evidence.json`](schemas/evidence.json) — Evidence Record
- [`quota.json`](schemas/quota.json) — Quota Specification (reusable, not a core object)

## Appendix B: OctopusOS Mapping

AIP was extracted from OctopusOS. The following table maps AIP concepts to their OctopusOS origins:

| AIP Concept | OctopusOS Source |
|-------------|-----------------|
| Capability | `CapabilityManifest` + `CapabilityRegistryEntryV2` |
| Invocation | `PlanStep` → `DispatchRouter` → `DispatchResult` |
| Policy | `PolicyDecision` + `AccessDecision` + `DiscoveryPolicy` + `StandingGrant` |
| Evidence | `AuditEnvelope` + `EvidenceIndexEntry` + `ExecutionOutcome` |
| Risk Tier | `RiskTier` (LOW / MEDIUM / HIGH / CRITICAL) |
| Lifecycle | `LifecycleTier` (shadow / staged / active) |
| Circuit Breaker | `_CircuitState` in `DispatchRouter` |
| Delegation Chain | `RunIdentity.session_id` + `DecisionRecord` chain |
| Execution Binding | `TransportKind` (INTERNAL / CLI / API / SYSTEM) |
| Quota | `BudgetQuotaSpec` + `QuotaLedgerPort` + `ResourceMeterPort` |
