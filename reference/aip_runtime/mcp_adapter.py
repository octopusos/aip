"""MCP Adapter — bridges MCP servers into the AIP control plane.

This is the key integration point: any existing MCP server can serve
as an AIP execution backend without modification.

Architecture:
    AIP Runtime
        ↓ invoke()
    MCPAdapter (this module)
        ↓ JSON-RPC 2.0 over stdio
    MCP Server (unmodified)

The adapter handles:
- MCP server lifecycle (start / stop / restart)
- MCP initialization handshake
- Capability auto-discovery from MCP tools/list
- AIP input → MCP arguments translation
- MCP result → AIP output normalization
- MCP errors → AIP error code mapping
"""

from __future__ import annotations

import json
import logging
import select
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from aip_runtime.models import (
    Capability,
    ExecutionBinding,
    Lifecycle,
)

log = logging.getLogger(__name__)

_JSONRPC_VERSION = "2.0"
_MCP_PROTOCOL_VERSION = "2024-11-05"


# ── Errors ───────────────────────────────────────────────────────────────────


class MCPAdapterError(RuntimeError):
    """Base error for MCP adapter failures."""


class MCPTimeoutError(MCPAdapterError):
    """MCP request timed out."""


class MCPServerExitedError(MCPAdapterError):
    """MCP server process exited unexpectedly."""


# ── MCP Provider Config ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class MCPProviderConfig:
    """Configuration for a single MCP server."""
    provider_id: str
    command: list[str]
    env: dict[str, str] | None = None
    cwd: str | None = None
    startup_timeout_s: float = 10.0
    request_timeout_s: float = 30.0
    max_restarts: int = 3


# ── stdio transport ─────────────────────────────────────────────────────────


class _StdioTransport:
    """Manages a single MCP server subprocess with JSON-RPC 2.0 framing."""

    def __init__(self, cfg: MCPProviderConfig) -> None:
        self._cfg = cfg
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._request_id = 0
        self._initialized = False
        self._restart_count = 0

    @property
    def provider_id(self) -> str:
        return self._cfg.provider_id

    def start(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            self._proc = subprocess.Popen(
                self._cfg.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=self._cfg.cwd,
                env=self._cfg.env,
                bufsize=1,
            )
            self._initialized = False
            self._do_initialize()

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._initialized = False
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=5.0)
        except Exception:
            if proc.poll() is None:
                proc.kill()

    def restart(self) -> bool:
        if self._restart_count >= self._cfg.max_restarts:
            return False
        self.stop()
        self._restart_count += 1
        try:
            self.start()
            return True
        except MCPAdapterError:
            return False

    def is_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._ensure_running()
            self._request_id += 1
            req_id = self._request_id
            msg = {
                "jsonrpc": _JSONRPC_VERSION,
                "id": req_id,
                "method": method,
                "params": params,
            }
            self._write(msg)
            resp = self._read_response(req_id, self._cfg.request_timeout_s)
        if "error" in resp:
            err = resp["error"]
            raise MCPAdapterError(
                f"MCP error from {self.provider_id}: [{err.get('code', -1)}] {err.get('message', '')}"
            )
        return resp.get("result", {})

    # ── private ──

    def _ensure_running(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            raise MCPServerExitedError(f"MCP server {self.provider_id} not running")

    def _do_initialize(self) -> None:
        self._request_id += 1
        req_id = self._request_id
        init_req = {
            "jsonrpc": _JSONRPC_VERSION,
            "id": req_id,
            "method": "initialize",
            "params": {
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "aip-runtime", "version": "0.1.0"},
            },
        }
        self._write(init_req)
        resp = self._read_response(req_id, self._cfg.startup_timeout_s)
        if "error" in resp:
            raise MCPAdapterError(f"MCP init failed: {resp['error']}")
        self._write({"jsonrpc": _JSONRPC_VERSION, "method": "notifications/initialized"})
        self._initialized = True

    def _write(self, msg: dict[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        line = json.dumps(msg, separators=(",", ":")) + "\n"
        try:
            self._proc.stdin.write(line)
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise MCPAdapterError(f"Write failed: {exc}") from exc

    def _read_response(self, expected_id: int, timeout_s: float) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        deadline = time.monotonic() + timeout_s
        fd = self._proc.stdout.fileno()

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPTimeoutError(f"Timeout ({timeout_s}s) from {self.provider_id}")
            ready, _, _ = select.select([fd], [], [], min(remaining, 1.0))
            if not ready:
                if self._proc.poll() is not None:
                    raise MCPServerExitedError(f"Server {self.provider_id} exited")
                continue
            line = self._proc.stdout.readline()
            if not line:
                raise MCPServerExitedError(f"Server {self.provider_id} closed stdout")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "id" not in msg:
                continue  # skip notifications
            if msg["id"] == expected_id:
                return msg


# ── Risk tier inference ──────────────────────────────────────────────────────

# Simple heuristic: infer risk tier from tool name/description
_HIGH_RISK_KEYWORDS = {"write", "delete", "remove", "create", "update", "modify", "send", "deploy", "execute", "run"}
_MEDIUM_RISK_KEYWORDS = {"fetch", "request", "post", "put", "patch", "connect", "upload"}


def infer_risk_tier(tool_name: str, description: str = "") -> str:
    """Infer a risk tier from MCP tool name and description."""
    text = f"{tool_name} {description}".lower()
    if any(kw in text for kw in _HIGH_RISK_KEYWORDS):
        return "HIGH"
    if any(kw in text for kw in _MEDIUM_RISK_KEYWORDS):
        return "MEDIUM"
    return "LOW"


# ── MCP Adapter ──────────────────────────────────────────────────────────────

# MCP error → AIP error code mapping
_MCP_ERROR_MAP: dict[str, str] = {
    "tool_not_found": "CAPABILITY_NOT_FOUND",
    "invalid_params": "INPUT_VALIDATION_FAILED",
    "invalid_request": "INPUT_VALIDATION_FAILED",
}


class MCPAdapter:
    """Bridges MCP servers into the AIP runtime as an execution handler.

    Usage:
        adapter = MCPAdapter()
        adapter.register_provider(MCPProviderConfig(
            provider_id="github-mcp",
            command=["npx", "-y", "@modelcontextprotocol/server-github"],
        ))

        # Auto-discover MCP tools as AIP capabilities
        capabilities = adapter.discover_capabilities("github-mcp")

        # Register as AIP execution handler
        runtime.register_handler("mcp", adapter.handle)
    """

    def __init__(self) -> None:
        self._transports: dict[str, _StdioTransport] = {}

    def register_provider(self, cfg: MCPProviderConfig) -> None:
        """Register and start an MCP server."""
        transport = _StdioTransport(cfg)
        transport.start()
        old = self._transports.get(cfg.provider_id)
        self._transports[cfg.provider_id] = transport
        if old is not None:
            old.stop()

    def unregister_provider(self, provider_id: str) -> None:
        transport = self._transports.pop(provider_id, None)
        if transport:
            transport.stop()

    def shutdown(self) -> None:
        for t in self._transports.values():
            t.stop()
        self._transports.clear()

    def is_healthy(self, provider_id: str) -> bool:
        t = self._transports.get(provider_id)
        return t is not None and t.is_alive()

    # ── Capability discovery ─────────────────────────────────────────────

    def discover_capabilities(
        self,
        provider_id: str,
        *,
        risk_tier_override: dict[str, str] | None = None,
    ) -> list[Capability]:
        """Query an MCP server's tools/list and convert to AIP capabilities.

        Args:
            provider_id: Which MCP server to query.
            risk_tier_override: Optional {tool_name: risk_tier} overrides.

        Returns:
            List of AIP Capability objects ready to register.
        """
        transport = self._transports.get(provider_id)
        if transport is None:
            raise MCPAdapterError(f"Unknown MCP provider: {provider_id}")

        result = transport.request("tools/list", {})
        tools = result.get("tools", [])
        overrides = risk_tier_override or {}

        capabilities = []
        for tool in tools:
            name = tool.get("name", "")
            desc = tool.get("description", "")
            input_schema = tool.get("inputSchema", {"type": "object"})

            cap_id = f"{provider_id}.{name}"
            tier = overrides.get(name, infer_risk_tier(name, desc))

            cap = Capability(
                capability_id=cap_id,
                version="1.0",
                description=desc,
                risk_tier=tier,
                owner=provider_id,
                tags=(provider_id, "mcp"),
                input_schema=input_schema,
                output_schema={"type": "object", "additionalProperties": True},
                execution=ExecutionBinding(
                    type="mcp",
                    endpoint=provider_id,
                    method=name,
                ),
                lifecycle=Lifecycle(status="active"),
            )
            capabilities.append(cap)

        return capabilities

    # ── Execution handler ────────────────────────────────────────────────

    def handle(
        self,
        capability: Capability,
        input_data: dict[str, Any],
        options: dict[str, Any],
    ) -> dict[str, Any]:
        """AIP execution handler for MCP transport.

        This is the function you register with runtime.register_handler("mcp", adapter.handle).
        It translates AIP invocations into MCP tools/call requests.
        """
        if capability.execution is None:
            raise MCPAdapterError("Capability has no execution binding")

        provider_id = capability.execution.endpoint
        tool_name = capability.execution.method

        transport = self._transports.get(provider_id)
        if transport is None:
            raise MCPAdapterError(f"MCP provider not connected: {provider_id}")

        if not transport.is_alive():
            if not transport.restart():
                raise MCPAdapterError(f"MCP provider {provider_id} unreachable")

        # Translate AIP invocation → MCP tools/call
        mcp_params = {
            "name": tool_name,
            "arguments": input_data,
        }

        try:
            mcp_result = transport.request("tools/call", mcp_params)
        except MCPTimeoutError:
            raise MCPAdapterError(f"MCP timeout calling {tool_name} on {provider_id}")
        except MCPServerExitedError:
            raise MCPAdapterError(f"MCP server {provider_id} exited during {tool_name}")
        except MCPAdapterError:
            raise

        # Normalize MCP result → AIP output
        return self._normalize_output(mcp_result)

    def _normalize_output(self, mcp_result: dict[str, Any]) -> dict[str, Any]:
        """Convert MCP tools/call result to AIP output dict.

        MCP result format:
            {"content": [{"type": "text", "text": "..."}, ...], "isError": false}

        AIP output: flat dict with normalized keys.
        """
        content_list = mcp_result.get("content", [])
        is_error = mcp_result.get("isError", False)

        if is_error:
            error_text = ""
            for item in content_list:
                if item.get("type") == "text":
                    error_text += item.get("text", "")
            raise MCPAdapterError(f"MCP tool error: {error_text}")

        # Extract content by type
        texts: list[str] = []
        images: list[dict[str, Any]] = []
        resources: list[dict[str, Any]] = []

        for item in content_list:
            item_type = item.get("type", "text")
            if item_type == "text":
                texts.append(item.get("text", ""))
            elif item_type == "image":
                images.append({
                    "data": item.get("data", ""),
                    "mimeType": item.get("mimeType", ""),
                })
            elif item_type == "resource":
                resources.append(item.get("resource", {}))

        output: dict[str, Any] = {}

        # If single text result, try to parse as JSON for richer output
        if len(texts) == 1 and not images and not resources:
            try:
                parsed = json.loads(texts[0])
                if isinstance(parsed, dict):
                    output = parsed
                else:
                    output["content"] = texts[0]
            except (json.JSONDecodeError, ValueError):
                output["content"] = texts[0]
        elif texts:
            output["content"] = "\n".join(texts)

        if images:
            output["images"] = images
        if resources:
            output["resources"] = resources

        return output
