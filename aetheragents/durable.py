"""Durable Studio execution with detachable clients and fenced SQLite workers."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import sqlite3
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import aclosing, asynccontextmanager, contextmanager, suppress
from functools import partial
from typing import Any

from fastapi import Depends, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field

from .blueprint_api import BlueprintStore
from .core.agent import Agent, AgentResult
from .core.workflow import GraphEvent, GraphResult, NodeResult, WorkflowGraph
from .costs import estimate_cost
from .llm.base import LLMProvider, StreamEvent, Usage, _managed_stream
from .runstore import LostLease, RunConflict, RunStore, digest
from .server import _error
from .studio import StudioRunRequest, _local_event
from .workspace import Identity, StudioSettings

_logger = logging.getLogger(__name__)
_POLL = 0.15
WorkflowEntry = tuple[dict[str, Any], Callable[[], WorkflowGraph]]
WorkflowCatalog = dict[str, WorkflowEntry]


class CreateRun(StudioRunRequest):
    workflow_id: str = Field(min_length=1, max_length=160)
    request_key: str = Field(min_length=1, max_length=160, pattern=r"^\S+$")


def _model(agent: Agent) -> str | None:
    return (
        agent.model
        or getattr(agent.provider, "model", None)
        or getattr(agent.provider, "_model", None)
    )


def _revision(graph: WorkflowGraph, entry: dict[str, Any]) -> str:
    """Changes in factory source or execution settings invalidate recovery."""
    return digest(
        {
            "entry": entry,
            "nodes": [node.model_dump(mode="json") for node in graph.nodes],
            "agents": {
                name: {
                    "instructions": agent.instructions,
                    "model": _model(agent),
                    "provider": agent.provider.name,
                    "temperature": agent.temperature,
                    "steps": agent.max_steps,
                    "tools": agent.tools.get_schemas(),
                }
                for name, agent in graph._agents.items()
            },
        }
    )


def _checkpoint(graph: WorkflowGraph, state: dict[str, Any]) -> GraphResult:
    """Restore only dependency outputs. Raw messages and tool traces never enter storage."""
    prompt = state["prompt"]
    nodes = {}
    for node in graph.nodes:
        saved = state["nodes"][node.id]
        agent = graph._agents[node.agent]
        if saved["status"] in {"running", "failed"} and (
            len(agent.tools) or agent.memory is not None
        ):
            raise RunConflict("An interrupted tool or memory operation requires reconciliation.")
        if saved["status"] == "completed":
            result = AgentResult(
                agent=node.agent,
                output=saved["output"],
                duration_s=saved["duration"],
                usage=Usage(total_tokens=saved["tokens"]),
            )
            nodes[node.id] = NodeResult(agent=node.agent, status="completed", result=result)
        else:
            nodes[node.id] = NodeResult(agent=node.agent)
    return GraphResult(prompt=prompt, nodes=nodes, fingerprint=graph._fingerprint(prompt))


def _event(
    graph_event: GraphEvent,
    settings: StudioSettings,
    original: dict[str, Any],
    offline_nodes: set[str],
) -> tuple[dict[str, Any], bool]:
    """Share the allowlist used by the legacy custom workflow stream."""
    body = json.loads(_local_event(graph_event))
    recoverable = True
    if graph_event.type == "started":
        body["reused"] = [
            key for key, saved in original["nodes"].items() if saved["status"] == "completed"
        ]

    def project(node_id: str, node: NodeResult, data: dict[str, Any]) -> None:
        nonlocal recoverable
        if node.result is None:
            return
        result = data["result"]
        if result["output"] is not None:
            sanitized = settings.redact(result["output"])
            if sanitized != result["output"]:
                recoverable = False
            result["output"] = sanitized
        saved = original["nodes"][node_id]
        if saved["status"] == "completed":
            result["cost_usd"] = saved["cost_usd"]
        else:
            result["cost_usd"] = 0.0 if node_id in offline_nodes else node.result.cost_usd

    if graph_event.node and graph_event.node_id:
        project(graph_event.node_id, graph_event.node, body["node"])
    if graph_event.result:
        for key, node in graph_event.result.nodes.items():
            project(key, node, body["result"]["nodes"][key])
    return body, recoverable


class _Budget:
    """One reservation at a time when Studio run-wide caps are enabled.

    The provider determines actual usage. A single response may exceed the
    remaining allowance, but it cannot trigger further tools or calls.
    """

    def __init__(self, settings: StudioSettings, state: dict[str, Any]):
        self.settings = settings
        self.lock = asyncio.Lock()
        self.tokens = state.get("metered_tokens", 0)
        self.cost = state.get("metered_cost_usd", 0.0)
        self.reason = ""

    def check(self, model: str | None, offline: bool) -> None:
        if self.settings.max_tokens is not None and self.tokens >= self.settings.max_tokens:
            self.reason = "Token allowance exhausted."
        if self.settings.max_cost_usd is not None and not offline:
            if estimate_cost(model, Usage()) is None:
                self.reason = "A priced model is required for this workspace."
            elif self.cost >= self.settings.max_cost_usd:
                self.reason = "Cost allowance exhausted."
        if self.reason:
            raise RunConflict(self.reason)


class _BudgetProvider:
    def __init__(
        self,
        provider: LLMProvider,
        model: str | None,
        budget: _Budget,
        commit: Callable[[int, float], None],
        *,
        offline: bool,
    ):
        self.provider = provider
        self.offline = offline
        self.model = model
        self.budget = budget
        self.commit = commit
        self.name = provider.name

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[StreamEvent]:
        budget = self.budget
        async with budget.lock:
            budget.check(self.model, self.offline)
            async with _managed_stream(self.provider.stream(*args, **kwargs)) as events:
                async for event in events:
                    if event.type == "done" and event.response:
                        response = event.response
                        price = estimate_cost(response.model or self.model, response.usage)
                        budget.tokens += response.usage.total_tokens
                        budget.cost += 0 if self.offline else price or 0.0
                        self.commit(budget.tokens, budget.cost)
                        limits = budget.settings
                        if limits.max_tokens is not None and budget.tokens > limits.max_tokens:
                            budget.reason = "Token allowance exceeded."
                        if limits.max_cost_usd is not None and not self.offline:
                            if price is None or budget.cost > limits.max_cost_usd:
                                budget.reason = "The completion exceeded the cost policy."
                        if budget.reason:
                            raise RunConflict(budget.reason)
                    yield event


class RunWorker:
    """One scheduler per ASGI application, sharing leases across processes."""

    def __init__(
        self,
        store: RunStore,
        workflows: WorkflowCatalog,
        timeout_s: float | None,
        reserve: Callable[[], Callable[[], None]],
        blueprints: BlueprintStore | None = None,
    ) -> None:
        self.blueprints = blueprints
        self.store = store
        self.workflows = workflows
        self.timeout_s = timeout_s
        self.reserve = reserve
        self.scheduler: asyncio.Task[None] | None = None
        self.running: dict[str, asyncio.Task[None]] = {}
        self.wakeup = asyncio.Event()

    async def resolve(self, workspace: str, workflow_id: str) -> WorkflowEntry:
        if self.blueprints and workflow_id.startswith("bp-"):
            return await asyncio.to_thread(self.blueprints.resolve, workspace, workflow_id)
        return self.workflows[workflow_id]

    def start(self) -> None:
        if self.scheduler is None or self.scheduler.done():
            self.wakeup = asyncio.Event()
            self.scheduler = asyncio.create_task(self._dispatch())
        self.wakeup.set()

    async def shutdown(self) -> None:
        if self.scheduler:
            self.scheduler.cancel()
            await asyncio.gather(self.scheduler, return_exceptions=True)
        tasks = list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _dispatch(self) -> None:
        next_cleanup = 0.0
        while True:
            self.wakeup.clear()
            try:
                if time.monotonic() >= next_cleanup:
                    await asyncio.to_thread(self.store.purge)
                    next_cleanup = time.monotonic() + 3600
                while await asyncio.to_thread(self.store.ready):
                    try:
                        release = self.reserve()
                    except HTTPException as exc:
                        if exc.status_code != 429:
                            raise
                        break
                    try:
                        job = self.store.claim()
                    except BaseException:
                        release()
                        raise
                    if job is None:
                        release()
                        break
                    task = asyncio.create_task(self._work(job))
                    self.running[job["id"]] = task
                    task.add_done_callback(partial(self._finished, job["id"], release))
            except sqlite3.Error:
                _logger.warning("Studio storage unavailable. Retrying queued work.")
            # On Python 3.10, wait_for can swallow cancellation if its inner
            # task completed in the same loop turn. Wait directly on the event
            # so ASGI shutdown always reaches the scheduler.
            timer = asyncio.get_running_loop().call_later(_POLL, self.wakeup.set)
            try:
                await self.wakeup.wait()
            finally:
                timer.cancel()

    def _finished(self, key: str, release: Callable[[], None], task: asyncio.Task[None]) -> None:
        if self.running.get(key) is task:
            del self.running[key]
        if not task.cancelled() and task.exception():
            _logger.warning("Studio worker stopped before recording a terminal state.")
        release()
        self.wakeup.set()

    async def _work(self, job: sqlite3.Row) -> None:
        settings = self.store.settings

        async def monitor() -> None:
            while True:
                await asyncio.sleep(_POLL)
                await asyncio.to_thread(self.store.renew, job)

        timeout = None if self.timeout_s is None else job["began"] + self.timeout_s - time.time()
        if timeout is not None and timeout <= 0:
            self.store.fail(job, "timeout", "The agent run timed out.")
            return
        heartbeat = asyncio.create_task(monitor())
        operation = asyncio.create_task(self._execute(job, settings))
        try:
            with suppress(LostLease):
                try:
                    done, _ = await asyncio.wait(
                        {operation, heartbeat}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                    )
                    if not done:
                        raise asyncio.TimeoutError
                    if heartbeat in done:
                        heartbeat.result()
                    operation.result()
                except RunConflict as exc:
                    self.store.fail(job, "reconcile", str(exc))
                except LostLease:
                    return
                except Exception as exc:
                    _, data = _error(exc)
                    self.store.fail(job, data["error"]["type"], data["error"]["message"])
        finally:
            heartbeat.cancel()
            operation.cancel()
            await asyncio.gather(operation, heartbeat, return_exceptions=True)
            with suppress(LostLease):
                self.store.renew(job, relinquish=True)

    async def _execute(self, job: sqlite3.Row, settings: StudioSettings) -> None:
        try:
            entry, build = await self.resolve(job["workspace"], job["workflow_id"])
        except KeyError:
            self.store.fail(job, "unavailable", "The workflow is no longer available.")
            return
        if digest(entry) != job["catalog_revision"]:
            raise RunConflict("The workflow catalog changed. Start a new run.")
        # Local text operations are free even next to a billed profile. Never
        # infer cost exemptions from the model, provider name or node ID.
        offline_nodes = {
            node["id"]
            for node in entry["nodes"]
            if entry["source"] == "demo"
            or (entry["source"] == "blueprint" and node["operation"] != "agent")
        }
        if len(offline_nodes) == len(entry["nodes"]):
            graph = build()
        else:
            construction = asyncio.create_task(asyncio.to_thread(build))
            try:
                graph = await asyncio.shield(construction)
            finally:
                # Synchronous factories can continue after cancellation. Keep the
                # app's admission slot until Python returns to the executor.
                await asyncio.gather(construction, return_exceptions=True)
        state = json.loads(job["snapshot"])
        revision = _revision(graph, entry)
        if job["revision"] and job["revision"] != revision:
            raise RunConflict("The workflow definition changed. Start a new run.")
        previous = _checkpoint(graph, state) if job["revision"] else None
        budget = _Budget(settings, state)
        if settings.max_tokens is not None or settings.max_cost_usd is not None:
            offline_agents = {node.agent for node in graph.nodes if node.id in offline_nodes}
            for key, agent in graph._agents.items():
                isolated = copy.copy(agent)
                isolated.provider = _BudgetProvider(  # type: ignore[assignment]
                    agent.provider,
                    _model(agent),
                    budget,
                    lambda tokens, cost: self.store.usage(job, tokens, cost),
                    offline=key in offline_agents,
                )
                graph._agents[key] = isolated

        async with aclosing(
            graph.astream(state["prompt"], checkpoint=previous, resume=previous is not None)
        ) as stream:
            async for event in stream:
                if budget.reason:
                    self.store.fail(job, "budget_exceeded", budget.reason)
                    return
                body, recoverable = _event(event, settings, state, offline_nodes)
                # No intervening await: a node_started event must be fenced
                # before the newly scheduled task gets its first turn.
                self.store.publish(job, body, revision, recoverable=recoverable)


def mount_runs(
    app: Any,
    workflows: WorkflowCatalog,
    settings: StudioSettings,
    authorize: Callable,
    timeout_s: float | None,
    reserve: Callable[[], Callable[[], None]],
    blueprints: BlueprintStore,
) -> None:
    store = RunStore(settings)
    worker = RunWorker(store, workflows, timeout_s, reserve, blueprints)
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))
    admin = Depends(authorize("admin"))
    base = "/studio/api/runs"
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Any) -> AsyncIterator[Any]:
        async with original(application) as state:
            worker.start()
            try:
                yield state
            finally:
                await worker.shutdown()

    app.router.lifespan_context = lifespan

    @contextmanager
    def handled() -> Iterator[None]:
        try:
            yield
        except KeyError:
            raise HTTPException(404, "Run or workflow unavailable.") from None
        except RunConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except OverflowError as exc:
            raise HTTPException(429, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc

    def response(payload: dict[str, Any], status: int = 200) -> JSONResponse:
        return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})

    @app.post(base, status_code=202)
    async def submit(body: CreateRun, person: Identity = operator) -> Any:
        with handled():
            entry, _ = await worker.resolve(person.workspace, body.workflow_id)
            state = await asyncio.to_thread(
                store.create, person, entry, body.prompt, body.request_key
            )
        worker.start()
        return response(state, 202)

    @app.get(base)
    async def recent(
        limit: int = Query(default=30, ge=1, le=100), person: Identity = viewer
    ) -> Any:
        worker.start()
        return response({"runs": await asyncio.to_thread(store.recent, person.workspace, limit)})

    @app.get(base + "/{run_id}")
    async def snapshot(run_id: str, person: Identity = viewer) -> Any:
        worker.start()
        with handled():
            return response(await asyncio.to_thread(store.get, person.workspace, run_id))

    @app.get(base + "/{run_id}/events")
    async def stream(
        run_id: str,
        after: int = Query(default=0, ge=0, le=2**63 - 1),
        person: Identity = viewer,
    ) -> Any:
        worker.start()
        with handled():
            current = await asyncio.to_thread(store.get, person.workspace, run_id)
            if after > current["seq"]:
                raise RunConflict("The cursor is beyond the last committed event.")

        async def follow() -> AsyncIterator[str]:
            cursor = after
            while True:
                try:
                    records, done = await asyncio.to_thread(
                        store.events, person.workspace, run_id, cursor
                    )
                except KeyError:
                    return
                for record in records:
                    cursor += 1
                    yield record + "\n"
                if done:
                    return
                if len(records) < 128:
                    await asyncio.sleep(_POLL)

        return StreamingResponse(
            follow(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post(base + "/{run_id}/cancel")
    async def cancel(run_id: str, person: Identity = operator) -> Any:
        with handled():
            state = await asyncio.to_thread(store.cancel, person, run_id)
        worker.start()
        return response(state)

    @app.delete(base + "/{run_id}")
    async def remove(run_id: str, person: Identity = admin) -> Any:
        with handled():
            await asyncio.to_thread(store.delete, person, run_id)
        return {"deleted": run_id}
