"""Optional FastAPI transport for agents, with bounded and cancellable runs.

Install ``aetheragents[server]`` and serve ``create_app({name: agent})`` with
an ASGI server. FastAPI stays optional; importing this module needs only core
dependencies. Agent routes can require a Bearer token via ``api_key=``.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import math
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .workspace import StudioSettings

from pydantic import BaseModel, Field

from .core.agent import Agent, AgentResult
from .core.errors import (
    AetherError,
    BudgetExceeded,
    CircuitOpenError,
    ConfigError,
    GuardrailError,
    MaxStepsExceeded,
    ProviderError,
    StructuredOutputError,
    ToolError,
)


class RunRequest(BaseModel):
    """Run options. A request timeout overrides the app's default timeout."""

    prompt: str
    timeout_s: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)
    max_cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False, strict=True)


def _error(exc: Exception) -> tuple[int, dict[str, Any]]:
    """Map errors to stable public messages without provider or tool secrets."""
    if isinstance(exc, asyncio.TimeoutError):
        status, kind, message = 504, "timeout", "The agent run timed out."
    elif isinstance(exc, BudgetExceeded):
        status, kind, message = 429, "budget_exceeded", "The agent cost budget was exceeded."
    elif isinstance(exc, GuardrailError):
        status, kind, message = 422, "guardrail_rejected", "The request or response was rejected by a guardrail."
    elif isinstance(exc, StructuredOutputError):
        status, kind, message = 422, "invalid_output", "The agent did not produce valid structured output."
    elif isinstance(exc, MaxStepsExceeded):
        status, kind, message = 422, "max_steps_exceeded", "The agent reached its step limit."
    elif isinstance(exc, CircuitOpenError):
        status, kind, message = 503, "provider_unavailable", "The model provider is temporarily unavailable."
    elif isinstance(exc, ProviderError):
        status, kind, message = 502, "provider_error", "The model provider request failed."
    elif isinstance(exc, ToolError):
        status, kind, message = 502, "tool_error", "An agent tool request failed."
    elif isinstance(exc, ConfigError):
        status, kind, message = 500, "configuration_error", "The agent configuration is invalid."
    elif isinstance(exc, AetherError):
        status, kind, message = 500, "agent_error", "The agent run failed."
    else:
        status, kind, message = 500, "internal_error", "An internal error interrupted the agent run."
    return status, {"error": {"type": kind, "message": message}}


def _result_payload(result: AgentResult, *, steps: bool) -> dict[str, Any]:
    trace = result.to_trace_dict()
    keys = ["agent", "output", "usage", "model", "cost_usd", "run_id", "duration_s", "completions"]
    if steps:
        keys.append("steps")
    return {key: trace[key] for key in keys if key in trace}


async def _next_event(stream: AsyncIterator[Any], deadline: float | None) -> Any:
    from anyio import CancelScope  # installed with the optional FastAPI dependency

    remaining = None if deadline is None else deadline - asyncio.get_running_loop().time()
    if remaining is not None and remaining <= 0:
        raise asyncio.TimeoutError

    async def pull() -> Any:
        return await anext(stream)

    # Starlette uses AnyIO level cancellation. Running provider work in a
    # separate task lets its finally blocks complete after one cancellation,
    # instead of being interrupted at every subsequent cleanup await.
    operation = asyncio.create_task(pull())
    try:
        return await asyncio.wait_for(asyncio.shield(operation), timeout=remaining)
    finally:
        if not operation.done():
            operation.cancel()
        with CancelScope(shield=True):
            await asyncio.gather(operation, return_exceptions=True)


async def _close_stream(stream: Any) -> None:
    from anyio import CancelScope

    close = getattr(stream, "aclose", None)
    if close is not None:
        with CancelScope(shield=True):
            await close()


def _managed_response(
    body: AsyncIterator[str], media_type: str, release: Callable[[], None]
) -> Any:
    """Close and drain a stream even when a client disconnects during send."""
    from fastapi.responses import StreamingResponse

    class ManagedStreamingResponse(StreamingResponse):
        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            try:
                await super().__call__(scope, receive, send)
            finally:
                try:
                    await _close_stream(self.body_iterator)
                finally:
                    release()

    return ManagedStreamingResponse(
        body, media_type=media_type,
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def create_app(
    agents: dict[str, Agent],
    *,
    request_timeout_s: float | None = None,
    max_concurrency: int | None = None,
    api_key: str | None = None,
    studio: bool = False,
    studio_workflow_file: str | Path | None = None,
    studio_agent_file: str | Path | None = None,
    studio_factory: str = "build_workflow",
    studio_settings: StudioSettings | None = None,
) -> Any:
    """Build an agent HTTP API with optional authentication and execution limits.

    ``max_concurrency`` limits active run/stream requests across this app instance.
    Excess requests receive HTTP 429 immediately, without calling an agent.
    ``request_timeout_s`` is a whole-run default, including all streamed events;
    callers can override it with ``timeout_s``. Cancellation drains async work,
    but cannot undo effects of synchronous tools already running in a thread.

    ``api_key`` protects every agent route with Bearer authentication; ``/health``
    stays public. This app does not provide TLS, distributed admission control,
    or isolation for mutable state shared by agent instances.

    Set ``studio=True`` to serve the bundled workflow console at ``/studio/``.
    Passing ``studio_workflow_file`` or ``studio_agent_file`` also enables Studio
    and loads trusted Python factories. Its API shares this app's auth,
    deadline and admission limits.

    Run failures return ``{"error": {"type": ..., "message": ...}}`` with an
    appropriate HTTP status. Stream failures emit one terminal ``error`` event;
    the HTTP status is already 200 after streaming starts. Error messages do not
    include raw provider/tool exception text.
    """
    if request_timeout_s is not None and (
        isinstance(request_timeout_s, bool)
        or not isinstance(request_timeout_s, (int, float))
        or not math.isfinite(request_timeout_s)
        or request_timeout_s <= 0
    ):
        raise ValueError("request_timeout_s must be finite and greater than zero")
    if max_concurrency is not None and (
        isinstance(max_concurrency, bool)
        or not isinstance(max_concurrency, int)
        or max_concurrency < 1
    ):
        raise ValueError("max_concurrency must be a positive integer or None")
    if api_key is not None and (not isinstance(api_key, str) or not api_key):
        raise ValueError("api_key must be a nonempty string or None")

    try:
        from fastapi import Depends, FastAPI, Header, HTTPException
        from fastapi.exceptions import RequestValidationError
        from fastapi.responses import JSONResponse
    except ImportError as exc:  # pragma: no cover - depends on env
        raise ImportError(
            "FastAPI is not installed. Install it with: pip install 'aetheragents[server]'"
        ) from exc

    from . import __version__

    app = FastAPI(title="AetherAgents", version=__version__)
    registry = dict(agents)
    running = 0
    admission_lock = threading.Lock()

    async def authorize(authorization: str | None = Header(default=None)) -> None:
        if api_key is None:
            return
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            token.encode("utf-8"), api_key.encode("utf-8")
        ):
            raise HTTPException(
                status_code=401, detail="A valid Bearer token is required.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    dependencies = [Depends(authorize)]

    def resolve(name: str) -> Agent:
        if name not in registry:
            raise HTTPException(status_code=404, detail=f"Unknown agent: {name}")
        return registry[name]

    def reserve() -> Callable[[], None]:
        nonlocal running
        with admission_lock:
            if max_concurrency is not None and running >= max_concurrency:
                raise HTTPException(status_code=429, detail="The agent server is at capacity.")
            running += 1
        released = False

        def release() -> None:
            nonlocal released, running
            with admission_lock:
                if not released:
                    running -= 1
                    released = True

        return release

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Any, exc: Any) -> Any:
        # Don't reflect inputs or validator contexts, which may contain sensitive
        # data or nonfinite numbers that cannot be encoded in a JSON response.
        details = [
            {"loc": item["loc"], "msg": item["msg"], "type": item["type"]}
            for item in exc.errors()
        ]
        return JSONResponse(status_code=422, content={
            "error": {"type": "validation_error", "message": "Invalid request."},
            "detail": details,
        })

    @app.get("/agents", dependencies=dependencies)
    def list_agents() -> dict[str, list[str]]:
        return {"agents": list(registry)}

    @app.get("/agents/{name}", dependencies=dependencies)
    def describe_agent(name: str) -> dict[str, Any]:
        agent = resolve(name)
        return {
            "name": agent.name,
            "model": agent.model,
            "tools": agent.tools.get_schemas(),
            "limits": {
                "max_steps": agent.max_steps,
                "max_cost_usd": agent.max_cost_usd,
                "tool_timeout_s": agent.tool_timeout_s,
                "request_timeout_s": request_timeout_s,
                "max_concurrency": max_concurrency,
            },
        }

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/agents/{name}/run", dependencies=dependencies)
    async def run_agent(name: str, body: RunRequest) -> Any:
        agent = resolve(name)
        release = reserve()
        timeout = body.timeout_s if body.timeout_s is not None else request_timeout_s
        try:
            result = await asyncio.wait_for(
                agent.arun(body.prompt, max_cost_usd=body.max_cost_usd), timeout=timeout,
            )
            return _result_payload(result, steps=True)
        except Exception as exc:
            status, payload = _error(exc)
            return JSONResponse(status_code=status, content=payload)
        finally:
            release()

    @app.post("/agents/{name}/stream", dependencies=dependencies)
    async def stream_agent(name: str, body: RunRequest) -> Any:
        agent = resolve(name)
        release = reserve()
        timeout = body.timeout_s if body.timeout_s is not None else request_timeout_s
        deadline = asyncio.get_running_loop().time() + timeout if timeout is not None else None

        async def gen() -> AsyncIterator[str]:
            stream = agent.astream(body.prompt, max_cost_usd=body.max_cost_usd)
            try:
                while True:
                    try:
                        event = await _next_event(stream, deadline)
                    except StopAsyncIteration:
                        raise ProviderError("Agent stream ended without a result event") from None
                    if event.type == "delta":
                        payload = {"text": event.delta}
                    elif event.type == "step" and event.step is not None:
                        payload = event.step.model_dump(mode="json")
                    elif event.type == "result" and event.result is not None:
                        payload = _result_payload(event.result, steps=False)
                    else:
                        raise ProviderError("Invalid agent stream event")
                    yield f"event: {event.type}\ndata: {json.dumps(payload)}\n\n"
                    if event.type == "result":
                        return
            except Exception as exc:
                _, payload = _error(exc)
                yield f"event: error\ndata: {json.dumps(payload)}\n\n"
            finally:
                try:
                    await _close_stream(stream)
                finally:
                    release()

        return _managed_response(gen(), "text/event-stream", release)

    if studio or studio_workflow_file is not None or studio_agent_file is not None or studio_settings is not None:
        if studio_settings and studio_settings.shared and agents and api_key is None:
            raise ValueError("Configure a separate api_key for the host agent registry.")
        from .studio import _mount_studio

        _mount_studio(
            app, authorize, reserve, request_timeout_s, studio_workflow_file,
            studio_factory, studio_settings, studio_agent_file,
        )
    return app
