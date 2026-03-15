"""Tests for MCP Adapter — uses a mock MCP server to test the full flow."""

from __future__ import annotations

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from aip_runtime.mcp_adapter import (
    MCPAdapter,
    MCPProviderConfig,
    infer_risk_tier,
)
from aip_runtime.models import (
    Actor,
    Capability,
    ExecutionBinding,
    InvocationRequest,
    Policy,
    PolicyRule,
    PolicyTarget,
)
from aip_runtime.runtime import AIPRuntime


# ── Risk tier inference ──────────────────────────────────────────────────


def test_infer_risk_tier_low():
    assert infer_risk_tier("get_contents", "Read file contents") == "LOW"
    assert infer_risk_tier("list_repos", "List repositories") == "LOW"
    assert infer_risk_tier("search", "Search for items") == "LOW"


def test_infer_risk_tier_medium():
    assert infer_risk_tier("fetch_page", "Fetch a web page") == "MEDIUM"
    assert infer_risk_tier("upload_file", "Upload a file") == "MEDIUM"


def test_infer_risk_tier_high():
    assert infer_risk_tier("create_issue", "Create a GitHub issue") == "HIGH"
    assert infer_risk_tier("delete_file", "Delete a file") == "HIGH"
    assert infer_risk_tier("write_file", "Write content to file") == "HIGH"
    assert infer_risk_tier("send_email", "Send an email") == "HIGH"


# ── Capability creation from MCP tool metadata ──────────────────────────


def test_capability_from_mcp_tool():
    """Verify that AIP capabilities can be correctly created from MCP tool metadata."""
    # Simulate what discover_capabilities() produces
    provider_id = "github-mcp"
    tool_name = "get_file_contents"
    tool_desc = "Get the contents of a file from a GitHub repository"
    tool_input_schema = {
        "type": "object",
        "required": ["owner", "repo", "path"],
        "properties": {
            "owner": {"type": "string"},
            "repo": {"type": "string"},
            "path": {"type": "string"},
            "branch": {"type": "string"},
        },
    }

    cap = Capability(
        capability_id=f"{provider_id}.{tool_name}",
        version="1.0",
        description=tool_desc,
        risk_tier=infer_risk_tier(tool_name, tool_desc),
        owner=provider_id,
        tags=(provider_id, "mcp"),
        input_schema=tool_input_schema,
        output_schema={"type": "object", "additionalProperties": True},
        execution=ExecutionBinding(
            type="mcp",
            endpoint=provider_id,
            method=tool_name,
        ),
    )

    assert cap.capability_id == "github-mcp.get_file_contents"
    assert cap.risk_tier == "LOW"  # read operation
    assert cap.execution.type == "mcp"
    assert cap.execution.endpoint == "github-mcp"
    assert cap.execution.method == "get_file_contents"


# ── MCP output normalization ────────────────────────────────────────────


def test_normalize_text_output():
    adapter = MCPAdapter()

    # Single text content
    mcp_result = {
        "content": [{"type": "text", "text": "Hello, world!"}],
        "isError": False,
    }
    output = adapter._normalize_output(mcp_result)
    assert output == {"content": "Hello, world!"}


def test_normalize_json_text_output():
    adapter = MCPAdapter()

    # JSON text should be parsed into structured output
    mcp_result = {
        "content": [{"type": "text", "text": '{"name": "test", "count": 42}'}],
        "isError": False,
    }
    output = adapter._normalize_output(mcp_result)
    assert output == {"name": "test", "count": 42}


def test_normalize_multi_text_output():
    adapter = MCPAdapter()

    mcp_result = {
        "content": [
            {"type": "text", "text": "line 1"},
            {"type": "text", "text": "line 2"},
        ],
        "isError": False,
    }
    output = adapter._normalize_output(mcp_result)
    assert output == {"content": "line 1\nline 2"}


def test_normalize_image_output():
    adapter = MCPAdapter()

    mcp_result = {
        "content": [
            {"type": "text", "text": "Here is the image"},
            {"type": "image", "data": "base64data", "mimeType": "image/png"},
        ],
        "isError": False,
    }
    output = adapter._normalize_output(mcp_result)
    assert output["content"] == "Here is the image"
    assert len(output["images"]) == 1
    assert output["images"][0]["mimeType"] == "image/png"


def test_normalize_error_output():
    adapter = MCPAdapter()

    mcp_result = {
        "content": [{"type": "text", "text": "File not found"}],
        "isError": True,
    }
    try:
        adapter._normalize_output(mcp_result)
        assert False, "Should have raised"
    except Exception as e:
        assert "File not found" in str(e)


def test_normalize_empty_output():
    adapter = MCPAdapter()

    mcp_result = {"content": [], "isError": False}
    output = adapter._normalize_output(mcp_result)
    assert output == {}


# ── Full runtime integration with MCP adapter ───────────────────────────


def test_runtime_with_mcp_handler():
    """Test that AIP Runtime correctly routes to MCP adapter handler."""
    runtime = AIPRuntime()

    # Register a capability that uses MCP transport
    cap = Capability(
        capability_id="github.repo.read",
        version="1.0",
        description="Read repo files",
        risk_tier="LOW",
        execution=ExecutionBinding(type="mcp", endpoint="github-mcp", method="get_file_contents"),
    )
    runtime.registry.register(cap)

    # Register a mock MCP handler (simulates what adapter.handle does)
    def mock_mcp_handler(capability, input_data, options):
        assert capability.execution.method == "get_file_contents"
        return {"content": f"File content of {input_data.get('path', '?')}"}

    runtime.register_handler("mcp", mock_mcp_handler)

    # Invoke
    req = InvocationRequest(
        invocation_id="inv_mcp_001",
        capability_id="github.repo.read",
        actor=Actor(actor_id="agent-1", actor_type="agent"),
        input={"owner": "octopusos", "repo": "octopus", "path": "README.md"},
    )
    resp = runtime.invoke(req)

    assert resp.status == "success"
    assert "README.md" in resp.output["content"]

    # Evidence should record MCP transport
    ev = runtime.evidence_store.get(resp.evidence_id)
    assert ev is not None
    assert ev.execution.transport_type == "mcp"
    assert ev.execution.endpoint == "github-mcp"


def test_runtime_with_mcp_and_policy():
    """Test policy enforcement on MCP-backed capabilities."""
    runtime = AIPRuntime()

    # Register MCP capabilities
    read_cap = Capability(
        capability_id="github.repo.read",
        version="1.0",
        description="Read repo",
        risk_tier="LOW",
        execution=ExecutionBinding(type="mcp", endpoint="github-mcp", method="get_file_contents"),
    )
    write_cap = Capability(
        capability_id="github.repo.write",
        version="1.0",
        description="Write to repo",
        risk_tier="HIGH",
        execution=ExecutionBinding(type="mcp", endpoint="github-mcp", method="create_or_update_file"),
    )
    runtime.registry.register(read_cap)
    runtime.registry.register(write_cap)

    # Policy: deny agents from writing
    policy = Policy(
        policy_id="pol_no_agent_write",
        target=PolicyTarget(
            capabilities=("github.repo.write",),
            actor_types=("agent",),
        ),
        rules=(PolicyRule(rule_id="deny", decision="deny", reason_code="AGENT_WRITE_BLOCKED"),),
    )
    runtime.policy_engine.add_policy(policy)

    runtime.register_handler("mcp", lambda c, i, o: {"status": "ok"})

    # Agent can read
    req_read = InvocationRequest(
        invocation_id="inv_read",
        capability_id="github.repo.read",
        actor=Actor(actor_id="agent-1", actor_type="agent"),
        input={"owner": "o", "repo": "r", "path": "f"},
    )
    assert runtime.invoke(req_read).status == "success"

    # Agent cannot write
    req_write = InvocationRequest(
        invocation_id="inv_write",
        capability_id="github.repo.write",
        actor=Actor(actor_id="agent-1", actor_type="agent"),
        input={"owner": "o", "repo": "r", "path": "f", "content": "x"},
    )
    resp_write = runtime.invoke(req_write)
    assert resp_write.status == "denied"
    assert resp_write.error.code == "POLICY_DENIED"

    # User can write (policy only targets agents)
    req_user_write = InvocationRequest(
        invocation_id="inv_user_write",
        capability_id="github.repo.write",
        actor=Actor(actor_id="user-1", actor_type="user"),
        input={"owner": "o", "repo": "r", "path": "f", "content": "x"},
    )
    # HIGH risk with no explicit allow → default require_approval
    # But since we have no approval handler, it will be denied
    resp_user = runtime.invoke(req_user_write)
    # HIGH default is require_approval, which our runtime treats as denied
    assert resp_user.status == "denied"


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
