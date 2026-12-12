"""Dependency-aware workflows with bounded execution and resumable checkpoints.

Checkpoints record completed nodes, not in-flight tool transactions. A node that
was interrupted can run again on resume: use idempotent tools for side effects.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import threading
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import aclosing
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .agent import Agent, AgentResult
from .errors import OrchestrationError

_PLACEHOLDER = re.compile(r"\{([A-Za-z][A-Za-z0-9_-]*)\}")


class WorkflowNode(BaseModel):
    """An agent task whose dependencies must complete before it can start.

    ``prompt`` accepts ``{input}`` and ``{dependency_id}`` placeholders. With
    no template, the agent receives the original input and dependency outputs.
    Reusing an agent across nodes is supported; those nodes run one at a time.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    agent: str = Field(min_length=1)
    depends_on: tuple[str, ...] = ()
    prompt: str | None = None
    timeout_s: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _check_dependencies(self) -> WorkflowNode:
        if self.id == "input":
            raise ValueError("node id 'input' is reserved for the original prompt")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("depends_on must not contain duplicates")
        if self.id in self.depends_on:
            raise ValueError("a node cannot depend on itself")
        if self.prompt is not None:
            allowed = {"input", *self.depends_on}
            unknown = set(_PLACEHOLDER.findall(self.prompt)) - allowed
            if unknown:
                raise ValueError(f"prompt references undeclared dependencies: {sorted(unknown)}")
        return self


class NodeResult(BaseModel):
    """Status and optional agent result of a single workflow node."""

    model_config = ConfigDict(extra="forbid")

    agent: str
    status: Literal["pending", "completed", "failed", "blocked"] = "pending"
    result: AgentResult | None = None
    error: str | None = None

    @model_validator(mode="after")
    def _check_result(self) -> NodeResult:
        if (self.status == "completed") != (self.result is not None):
            raise ValueError("only completed nodes must have a result")
        if self.result is not None and self.result.agent != self.agent:
            raise ValueError("result agent does not match node agent")
        return self


class GraphResult(BaseModel):
    """A serializable workflow snapshot, ordered by the graph's node definitions."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    fingerprint: str
    prompt: str
    nodes: dict[str, NodeResult]

    @property
    def ok(self) -> bool:
        return bool(self.nodes) and all(n.status == "completed" for n in self.nodes.values())

    @property
    def outputs(self) -> dict[str, str | None]:
        return {
            key: node.result.output
            for key, node in self.nodes.items()
            if node.result is not None
        }

    @property
    def failures(self) -> dict[str, str]:
        return {
            key: node.error or "Unknown error"
            for key, node in self.nodes.items()
            if node.status == "failed"
        }

    @property
    def cost_usd(self) -> float | None:
        """Total completed-node cost; unknown model costs remain unknown."""
        costs = [n.result.cost_usd for n in self.nodes.values() if n.result is not None]
        if any(cost is None for cost in costs):
            return None
        return sum(cost for cost in costs if cost is not None)

    def to_dict(self) -> dict[str, Any]:
        """Export results and computed summaries (not a resumable checkpoint)."""
        return {
            **self.model_dump(mode="json"),
            "ok": self.ok,
            "outputs": self.outputs,
            "failures": self.failures,
            "cost_usd": self.cost_usd,
        }


class GraphEvent(BaseModel):
    """A live workflow lifecycle event with detached result snapshots.

    ``started`` carries the initial snapshot (including reused checkpoint
    nodes); ``node_started`` identifies scheduled work; terminal node events
    carry a ``node`` snapshot. A fully consumed stream ends with ``result``.
    """

    type: Literal["started", "node_started", "node_completed", "node_failed", "node_blocked", "result"]
    node_id: str | None = None
    node: NodeResult | None = None
    result: GraphResult | None = None


class WorkflowGraph:
    """Run a validated directed acyclic graph of agent tasks.

    Independent nodes run concurrently, up to ``max_concurrency``. Failures
    block descendants while unrelated branches finish. Calling ``arun`` with
    ``resume=True`` reuses successful checkpoint nodes and retries everything
    else. No automatic retries of potentially side-effecting nodes occur.

    A checkpoint path belongs to one running workflow at a time. Checkpoints
    bind the node definitions and input, not external provider/tool state.
    """

    def __init__(
        self,
        agents: Sequence[Agent] | Mapping[str, Agent],
        nodes: Sequence[WorkflowNode | dict[str, Any]],
        *,
        max_concurrency: int = 4,
    ) -> None:
        if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
            raise OrchestrationError("max_concurrency must be a positive integer")
        values = list(agents.values()) if isinstance(agents, Mapping) else list(agents)
        self._agents = {agent.name: agent for agent in values}
        if len(self._agents) != len(values):
            raise OrchestrationError("Duplicate agent names in workflow")
        try:
            self.nodes = tuple(WorkflowNode.model_validate(node) for node in nodes)
        except ValidationError as exc:
            raise OrchestrationError(f"Invalid workflow node: {exc}") from exc
        self.max_concurrency = max_concurrency
        self._running = threading.Lock()
        self._validate_graph()

    def _validate_graph(self) -> None:
        if not self.nodes:
            raise OrchestrationError("workflow graph requires at least one node")
        known: set[str] = set()
        for node in self.nodes:
            if node.id in known:
                raise OrchestrationError(f"Duplicate node id: {node.id!r}")
            known.add(node.id)
            if node.agent not in self._agents:
                raise OrchestrationError(f"Unknown agent: {node.agent!r}")
        for node in self.nodes:
            missing = set(node.depends_on) - known
            if missing:
                raise OrchestrationError(f"Node {node.id!r} has unknown dependencies: {sorted(missing)}")
        # Validate the entire graph before the first provider call or file write.
        resolved: set[str] = set()
        while len(resolved) < len(known):
            ready = {
                node.id for node in self.nodes
                if node.id not in resolved and set(node.depends_on) <= resolved
            }
            if not ready:
                raise OrchestrationError("Workflow graph contains a dependency cycle")
            resolved.update(ready)

    def _fingerprint(self, prompt: str) -> str:
        data = {"nodes": [n.model_dump(mode="json") for n in self.nodes], "prompt": prompt}
        payload = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _initial_state(
        self, prompt: str, checkpoint: Path | GraphResult | None, resume: bool
    ) -> GraphResult:
        state = GraphResult(
            fingerprint=self._fingerprint(prompt),
            prompt=prompt,
            nodes={n.id: NodeResult(agent=n.agent) for n in self.nodes},
        )
        if not resume:
            return state
        if checkpoint is None:
            raise OrchestrationError("resume=True requires a checkpoint path")
        if isinstance(checkpoint, GraphResult):
            previous = checkpoint.model_copy(deep=True)
        else:
            try:
                previous = GraphResult.model_validate_json(checkpoint.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise OrchestrationError(f"Cannot load workflow checkpoint: {exc}") from exc
        if previous.fingerprint != state.fingerprint or previous.prompt != prompt:
            raise OrchestrationError("Checkpoint does not match this workflow and input")
        if set(previous.nodes) != set(state.nodes):
            raise OrchestrationError("Checkpoint node ids do not match this workflow")
        for node in self.nodes:
            saved = previous.nodes[node.id]
            if saved.agent != node.agent:
                raise OrchestrationError(f"Checkpoint agent mismatch for {node.id!r}")
            if saved.status == "completed":
                if any(previous.nodes[dep].status != "completed" for dep in node.depends_on):
                    raise OrchestrationError(f"Checkpoint has incomplete dependencies for {node.id!r}")
                state.nodes[node.id] = saved
        return state

    @staticmethod
    def _save(state: GraphResult, target: Path | None) -> None:
        if target is None:
            return
        # Serialize first: a serialization failure must not damage the old file.
        payload = state.model_dump_json(indent=2)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=target.parent,
                prefix=f".{target.name}.", suffix=".tmp", delete=False,
            ) as stream:
                temporary = stream.name
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if temporary is not None and os.path.exists(temporary):
                os.unlink(temporary)

    @staticmethod
    def _prompt(node: WorkflowNode, state: GraphResult) -> str:
        values = {"input": state.prompt}
        for dependency in node.depends_on:
            result = state.nodes[dependency].result
            assert result is not None
            values[dependency] = result.output or ""
        if node.prompt is not None:
            # One pass: braces in model outputs are data, never new templates.
            return _PLACEHOLDER.sub(lambda match: values[match.group(1)], node.prompt)
        if not node.depends_on:
            return state.prompt
        context = "\n\n".join(f"### {key}\n{values[key]}" for key in node.depends_on)
        return f"Original task:\n{state.prompt}\n\nDependency outputs:\n{context}"

    async def _execute(self, node: WorkflowNode, prompt: str) -> NodeResult:
        try:
            operation = self._agents[node.agent].arun(prompt)
            result = await asyncio.wait_for(operation, node.timeout_s)
            return NodeResult(agent=node.agent, status="completed", result=result)
        except asyncio.TimeoutError:
            return NodeResult(agent=node.agent, status="failed", error=f"Timeout after {node.timeout_s}s")
        except Exception as exc:
            return NodeResult(agent=node.agent, status="failed", error=f"{type(exc).__name__}: {exc}")

    async def astream(
        self,
        prompt: str,
        *,
        checkpoint: str | Path | GraphResult | None = None,
        resume: bool = False,
    ) -> AsyncGenerator[GraphEvent, None]:
        """Execute the graph while yielding live lifecycle events.

        File checkpoints are written before terminal node events are published.
        With ``resume=True``, a ``GraphResult`` snapshot can also serve as the
        initial checkpoint. The caller owns storage of subsequent events.
        Closing/cancelling the stream cancels and drains unfinished nodes and
        preserves completed results. Consumers stopping early should use
        ``contextlib.aclosing``. A graph instance runs one workflow at a time.
        """
        # A transactional consumer can resume from its own committed snapshot
        # and persist new events without two independent checkpoint writers.
        if isinstance(checkpoint, GraphResult) and not resume:
            raise OrchestrationError("An in-memory checkpoint requires resume=True")
        target = None if checkpoint is None or isinstance(checkpoint, GraphResult) else Path(checkpoint)
        if not self._running.acquire(blocking=False):
            raise OrchestrationError("This workflow graph is already running")
        state: GraphResult | None = None
        active: dict[asyncio.Task[NodeResult], WorkflowNode] = {}
        try:
            state = self._initial_state(
                prompt, checkpoint if isinstance(checkpoint, GraphResult) else target, resume
            )
            self._save(state, target)
            pending = {key for key, value in state.nodes.items() if value.status != "completed"}
            yield GraphEvent(type="started", result=state.model_copy(deep=True))
            while pending or active:
                busy_agents = {node.agent for node in active.values()}
                for node in self.nodes:
                    if node.id not in pending:
                        continue
                    dependencies = [state.nodes[key].status for key in node.depends_on]
                    if any(status in {"failed", "blocked"} for status in dependencies):
                        state.nodes[node.id] = NodeResult(
                            agent=node.agent, status="blocked", error="A dependency did not complete",
                        )
                        pending.remove(node.id)
                        self._save(state, target)
                        yield GraphEvent(
                            type="node_blocked", node_id=node.id,
                            node=state.nodes[node.id].model_copy(deep=True),
                        )
                        continue
                    if len(active) >= self.max_concurrency or node.agent in busy_agents:
                        continue
                    if not all(status == "completed" for status in dependencies):
                        continue
                    task = asyncio.create_task(self._execute(node, self._prompt(node, state)))
                    active[task] = node
                    pending.remove(node.id)
                    busy_agents.add(node.agent)
                    yield GraphEvent(type="node_started", node_id=node.id)
                if not active:
                    # A reverse-declared chain of blocked nodes may need another pass.
                    if pending:
                        continue
                    break
                done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                # Keep a deterministic order when a batch completes together.
                finished = []
                for task in list(active):
                    if task not in done:
                        continue
                    node = active.pop(task)
                    state.nodes[node.id] = task.result()
                    finished.append(node.id)
                self._save(state, target)
                for node_id in finished:
                    node_result = state.nodes[node_id]
                    yield GraphEvent(
                        type="node_completed" if node_result.status == "completed" else "node_failed",
                        node_id=node_id, node=node_result.model_copy(deep=True),
                    )
        finally:
            try:
                for task in active:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*active, return_exceptions=True)
                if state is not None:
                    # Capture nodes that finished just before cancellation.
                    for task, node in active.items():
                        if not task.cancelled() and task.exception() is None:
                            state.nodes[node.id] = task.result()
                    self._save(state, target)
            finally:
                self._running.release()
        yield GraphEvent(type="result", result=state)

    async def arun(
        self, prompt: str, *, checkpoint: str | Path | None = None, resume: bool = False,
    ) -> GraphResult:
        """Consume the live workflow and return its final result."""
        async with aclosing(self.astream(prompt, checkpoint=checkpoint, resume=resume)) as events:
            async for event in events:
                if event.type == "result":
                    assert event.result is not None
                    return event.result
        raise OrchestrationError("Workflow stream ended without a result")

    def run(
        self, prompt: str, *, checkpoint: str | Path | None = None, resume: bool = False,
    ) -> GraphResult:
        """Synchronous entry point; use ``arun`` from an active event loop."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.arun(prompt, checkpoint=checkpoint, resume=resume))
        raise RuntimeError("WorkflowGraph.run() cannot run inside an event loop; await arun() instead")

    def to_mermaid(self) -> str:
        """Render actual dependency edges with stable, escaped node labels."""
        lines = ["flowchart TD"]
        ids = {node.id: f"n{index}" for index, node in enumerate(self.nodes)}
        for node in self.nodes:
            # Mermaid supports numeric character entities in quoted labels.
            label = f"{node.id}: {node.agent}"
            label = "".join(c if c.isalnum() or c in " _-:" else f"#{ord(c)};" for c in label)
            lines.append(f'    {ids[node.id]}["{label}"]')
            for dependency in node.depends_on:
                lines.append(f"    {ids[dependency]} --> {ids[node.id]}")
        return "\n".join(lines)
