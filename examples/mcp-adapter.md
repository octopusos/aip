# MCP Adapter Guide

How to use existing MCP servers as AIP execution backends.

## Overview

AIP does not replace MCP — it wraps it. Any MCP server can serve as an AIP execution backend without modification. The AIP MCP Adapter handles the translation.

```
AIP Invocation Request
    │
    ├── 1. Policy Check (AIP)
    ├── 2. Quota Check (AIP)
    │
    ▼
┌─────────────────────┐
│    MCP Adapter       │
│                      │
│  capability_id       │
│    → provider_id     │
│    → tool name       │
│                      │
│  AIP input           │
│    → MCP arguments   │
│                      │
│  MCP result          │
│    → AIP output      │
└─────────────────────┘
    │
    ▼
MCP Server (stdio / SSE)
```

## Step 1: Register MCP Tools as AIP Capabilities

For each MCP tool, create an AIP Capability Contract:

```json
{
  "capability_id": "github.repo.read",
  "version": "1.0",
  "description": "Read files from a GitHub repository",
  "risk_tier": "LOW",
  "input_schema": {
    "type": "object",
    "required": ["repo", "path"],
    "properties": {
      "repo": { "type": "string" },
      "path": { "type": "string" }
    }
  },
  "output_schema": {
    "type": "object",
    "properties": {
      "content": { "type": "string" }
    }
  },
  "execution": {
    "type": "mcp",
    "endpoint": "github-mcp",
    "method": "get_file_contents"
  }
}
```

The key fields:
- `execution.type` = `"mcp"`
- `execution.endpoint` = the MCP provider ID (matches your MCP server config)
- `execution.method` = the MCP tool name

## Step 2: Configure MCP Provider

Define the MCP server connection:

```json
{
  "provider_id": "github-mcp",
  "command": ["npx", "-y", "@modelcontextprotocol/server-github"],
  "env": {
    "GITHUB_PERSONAL_ACCESS_TOKEN": "{{secret:github_pat}}"
  },
  "startup_timeout_s": 10,
  "request_timeout_s": 30,
  "max_restarts": 3
}
```

Note: Secrets use `{{secret:...}}` references — never inline credentials.

## Step 3: Invocation Flow

When an agent invokes `github.repo.read`:

1. **AIP Runtime** resolves the capability, finds `execution.type = "mcp"`
2. **Policy Engine** evaluates matching policies
3. **Quota Manager** checks rate limits
4. **MCP Adapter** translates:
   - AIP `input` → MCP `arguments`
   - Calls MCP server via JSON-RPC: `tools/call` with tool name from `execution.method`
5. **MCP Adapter** translates response:
   - MCP `content[].text` → AIP `output`
   - MCP errors → AIP error codes
6. **Evidence Store** records the full invocation

## Step 4: Bulk Registration

For MCP servers with many tools, you can auto-generate capability contracts:

```python
# Pseudo-code for auto-registration
mcp_tools = mcp_client.list_tools()

for tool in mcp_tools:
    capability = {
        "capability_id": f"{provider_id}.{tool.name}",
        "version": "1.0",
        "description": tool.description,
        "risk_tier": infer_risk_tier(tool),  # based on tool name/description
        "input_schema": tool.inputSchema,
        "output_schema": {"type": "object", "additionalProperties": True},
        "execution": {
            "type": "mcp",
            "endpoint": provider_id,
            "method": tool.name
        }
    }
    registry.register(capability)
```

## What You Get

By wrapping MCP with AIP, you gain — without modifying the MCP server:

| Feature | MCP alone | MCP + AIP |
|---------|-----------|-----------|
| Tool invocation | Yes | Yes |
| Risk classification | No | Yes |
| Policy enforcement | No | Yes |
| Rate limiting | No | Yes |
| Cost tracking | No | Yes |
| Audit trail | No | Yes |
| Circuit breaker | No | Yes |
| Multi-agent delegation | No | Yes |
| Approval workflows | No | Yes |

## Error Mapping

| MCP Error | AIP Error Code |
|-----------|---------------|
| Tool not found | `CAPABILITY_NOT_FOUND` |
| Invalid arguments | `INPUT_VALIDATION_FAILED` |
| Server crash | `TRANSPORT_ERROR` |
| Timeout | `TIMEOUT` |
| Connection refused | `TRANSPORT_ERROR` |
| JSON-RPC error | `EXECUTION_FAILED` |
