"""HTTP Binding — exposes AIP Runtime as an HTTP API.

Three endpoints only (v1):
    POST /invoke            — invoke a capability
    GET  /capabilities      — list registered capabilities
    GET  /evidence/{id}     — retrieve an evidence record

This is intentionally minimal. Registry admin, policy admin, and quota
admin endpoints are deferred to later versions.

Usage:
    from aip_runtime.http_binding import create_app
    from aip_runtime.runtime import AIPRuntime

    runtime = AIPRuntime()
    # ... register capabilities, policies, handlers ...
    app = create_app(runtime)

    # Run with: uvicorn aip_runtime.http_binding:app
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from aip_runtime.models import (
    Actor,
    InvocationContext,
    InvocationOptions,
    InvocationRequest,
)
from aip_runtime.runtime import AIPRuntime

try:
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, Field
except ImportError:
    raise ImportError(
        "HTTP binding requires fastapi and pydantic. "
        "Install with: pip install fastapi pydantic uvicorn"
    )


# ── Request / Response models (Pydantic) ─────────────────────────────────────


class ActorIn(BaseModel):
    actor_id: str
    actor_type: str = "user"
    session_id: str = ""
    delegation_chain: list[str] = Field(default_factory=list)


class ContextIn(BaseModel):
    run_id: str = ""
    plan_id: str = ""
    step_index: int = 0
    parent_invocation_id: str = ""
    idempotency_key: str = ""


class OptionsIn(BaseModel):
    dry_run: bool = False
    timeout_ms: int = 0
    priority: str = "normal"
    trace: bool = False


class InvokeRequest(BaseModel):
    invocation_id: str
    capability_id: str
    actor: ActorIn
    input: dict[str, Any] = Field(default_factory=dict)
    capability_version: str = ""
    context: ContextIn = Field(default_factory=ContextIn)
    options: OptionsIn = Field(default_factory=OptionsIn)


# ── App factory ──────────────────────────────────────────────────────────────


def create_app(runtime: AIPRuntime) -> FastAPI:
    """Create a FastAPI app bound to the given AIP Runtime."""

    app = FastAPI(
        title="AIP Runtime",
        description="Agent Infrastructure Protocol v1 — HTTP Binding",
        version="0.1.0",
    )

    @app.post("/invoke")
    async def invoke(req: InvokeRequest) -> JSONResponse:
        """Invoke a capability through the AIP control plane.

        Full control flow: resolve → policy → quota → execute → evidence.
        """
        aip_request = InvocationRequest(
            invocation_id=req.invocation_id,
            capability_id=req.capability_id,
            capability_version=req.capability_version,
            actor=Actor(
                actor_id=req.actor.actor_id,
                actor_type=req.actor.actor_type,
                session_id=req.actor.session_id,
                delegation_chain=tuple(req.actor.delegation_chain),
            ),
            input=req.input,
            context=InvocationContext(
                run_id=req.context.run_id,
                plan_id=req.context.plan_id,
                step_index=req.context.step_index,
                parent_invocation_id=req.context.parent_invocation_id,
                idempotency_key=req.context.idempotency_key,
            ),
            options=InvocationOptions(
                dry_run=req.options.dry_run,
                timeout_ms=req.options.timeout_ms,
                priority=req.options.priority,
                trace=req.options.trace,
            ),
        )

        response = runtime.invoke(aip_request)

        # Serialize response
        result: dict[str, Any] = {
            "invocation_id": response.invocation_id,
            "status": response.status,
            "evidence_id": response.evidence_id,
        }

        if response.output:
            result["output"] = response.output

        if response.error:
            result["error"] = {
                "code": response.error.code,
                "message": response.error.message,
                "retryable": response.error.retryable,
            }
            if response.error.detail:
                result["error"]["detail"] = response.error.detail

        result["cost"] = {
            "latency_ms": response.cost.latency_ms,
            "execution_ms": response.cost.execution_ms,
            "tokens_consumed": response.cost.tokens_consumed,
            "cost_units": response.cost.cost_units,
            "cost_currency": response.cost.cost_currency,
        }

        if response.policy_decisions:
            result["policy_decisions"] = [
                {"policy_id": d.policy_id, "decision": d.decision, "reason": d.reason}
                for d in response.policy_decisions
            ]

        status_code = 200 if response.status == "success" else 422
        return JSONResponse(content=result, status_code=status_code)

    @app.get("/capabilities")
    async def list_capabilities() -> JSONResponse:
        """List all registered capabilities."""
        caps = runtime.registry.list_all()
        result = []
        for cap in caps:
            entry: dict[str, Any] = {
                "capability_id": cap.capability_id,
                "version": cap.version,
                "description": cap.description,
                "risk_tier": cap.risk_tier,
                "owner": cap.owner,
                "tags": list(cap.tags),
                "lifecycle_status": cap.lifecycle.status,
            }
            if cap.execution:
                entry["execution"] = {
                    "type": cap.execution.type,
                    "endpoint": cap.execution.endpoint,
                    "method": cap.execution.method,
                }
            result.append(entry)

        return JSONResponse(content={"capabilities": result, "count": len(result)})

    @app.get("/evidence/{evidence_id}")
    async def get_evidence(evidence_id: str) -> JSONResponse:
        """Retrieve an evidence record by ID."""
        ev = runtime.evidence_store.get(evidence_id)
        if ev is None:
            raise HTTPException(status_code=404, detail="Evidence not found")

        result: dict[str, Any] = {
            "evidence_id": ev.evidence_id,
            "invocation_id": ev.invocation_id,
            "capability_id": ev.capability_id,
            "capability_version": ev.capability_version,
            "actor": {
                "actor_id": ev.actor.actor_id,
                "actor_type": ev.actor.actor_type,
                "session_id": ev.actor.session_id,
                "delegation_chain": list(ev.actor.delegation_chain),
            },
            "timestamp": ev.timestamp,
            "status": ev.status,
            "risk_tier": ev.risk_tier,
            "input_digest": ev.input_digest,
            "output_digest": ev.output_digest,
        }

        if ev.context.run_id:
            result["context"] = {
                "run_id": ev.context.run_id,
                "plan_id": ev.context.plan_id,
                "step_index": ev.context.step_index,
            }

        if ev.output_summary:
            result["output_summary"] = ev.output_summary

        if ev.policy_evaluations:
            result["policy_evaluations"] = [
                {
                    "policy_id": pe.policy_id,
                    "rule_id": pe.rule_id,
                    "decision": pe.decision,
                    "reason_code": pe.reason_code,
                    "evaluation_ms": pe.evaluation_ms,
                }
                for pe in ev.policy_evaluations
            ]

        result["cost"] = {
            "latency_ms": ev.cost.latency_ms,
            "execution_ms": ev.cost.execution_ms,
            "tokens_consumed": ev.cost.tokens_consumed,
            "cost_units": ev.cost.cost_units,
            "cost_currency": ev.cost.cost_currency,
        }

        if ev.execution.transport_type:
            result["execution"] = {
                "transport_type": ev.execution.transport_type,
                "endpoint": ev.execution.endpoint,
                "retry_count": ev.execution.retry_count,
                "circuit_state": ev.execution.circuit_state,
            }

        if ev.error:
            result["error"] = {
                "code": ev.error.code,
                "message": ev.error.message,
                "retryable": ev.error.retryable,
            }

        return JSONResponse(content=result)

    return app
