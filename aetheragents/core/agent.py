"""The :class:`Agent`: a reasoning loop over an LLM provider, tools and memory.

An agent takes a prompt, lets the model think and call tools in a loop, and
returns a structured :class:`AgentResult`. The loop itself is exposed as an
async event stream (:meth:`Agent.astream`) so callers can render text deltas
and tool activity live; :meth:`Agent.arun` is the buffered form built on top of
it. Agents can also be exposed *as tools* (:meth:`Agent.as_tool`) so one agent
can delegate to another - the basis for the multi-agent orchestration in
:mod:`aetheragents.core.orchestrator`.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from html import escape
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_jsonable_python

from ..llm.base import LLMProvider, LLMResponse, Usage
from ..telemetry import span
from .errors import (
    BudgetExceeded,
    MaxStepsExceeded,
    ProviderError,
    StructuredOutputError,
    ToolError,
)
from .guardrails import Guardrail, apply_guardrails
from .messages import Message, Role, ToolCall
from .session import Session
from .structured import parse_structured, schema_instruction
from .tools import Tool, ToolRegistry, ToolResult, make_tool

StepCallback = Callable[["Step"], None]
ToolApproval = Callable[[str, dict[str, Any]], bool | Awaitable[bool]]


@asynccontextmanager
async def _managed_stream(stream: AsyncIterator[Any]) -> AsyncIterator[AsyncIterator[Any]]:
    """Close provider streams promptly when a consumer cancels or closes a run."""
    try:
        yield stream
    finally:
        close = getattr(stream, "aclose", None)
        if close is not None:
            await close()


class Step(BaseModel):
    """One observable event in an agent run (tool call, result, or final answer)."""

    type: str  # "tool_call" | "tool_result" | "final"
    name: str | None = None
    content: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    ok: bool = True


class CompletionUsage(BaseModel):
    """Usage and price captured for one completed provider response.

    Failed provider attempts that return no usage cannot be accounted for here.
    ``cost_usd=None`` means no price estimate was available for this completion.
    """

    model_config = ConfigDict(frozen=True)

    model: str | None = None
    usage: Usage = Field(default_factory=Usage)
    cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class AgentResult(BaseModel):
    """The result of :meth:`Agent.arun`."""

    agent: str
    output: str | None
    steps: list[Step] = Field(default_factory=list)
    messages: list[Message] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    #: The model that produced the final answer (as reported by the provider).
    model: str | None = None
    #: The validated ``response_model`` instance when structured output was requested.
    parsed: Any = None
    #: Captured usage and estimated cost for every successful provider response.
    completions: list[CompletionUsage] = Field(default_factory=list)
    #: Unique identifier for this invocation, retained in exported traces.
    run_id: str = Field(default_factory=lambda: uuid4().hex)
    #: Elapsed wall time, or None for results built outside the agent runtime.
    duration_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @property
    def tool_calls(self) -> list[Step]:
        return [s for s in self.steps if s.type == "tool_call"]

    @property
    def cost_usd(self) -> float | None:
        """Sum captured completion costs, or None if any estimate is unknown.

        Legacy/manual results without completion records use ``model`` and
        aggregate usage to retain compatibility with existing saved traces.
        """
        if self.completions:
            if any(completion.cost_usd is None for completion in self.completions):
                return None
            return math.fsum(completion.cost_usd for completion in self.completions if completion.cost_usd is not None)
        from ..costs import estimate_cost

        return estimate_cost(self.model, self.usage)

    def to_trace_dict(self) -> dict[str, Any]:
        """Serialise this result as a plain dict suitable for JSON export.

        Includes agent name, final output, step-by-step trace, token usage,
        model, estimated cost and a simplified message log.
        """
        cost = self.cost_usd
        return {
            "agent": self.agent,
            "run_id": self.run_id,
            "duration_s": self.duration_s,
            "output": self.output,
            "model": self.model,
            "cost_usd": cost,
            "usage": self.usage.model_dump(),
            "completions": [completion.model_dump(mode="json") for completion in self.completions],
            "steps": [s.model_dump(mode="json") for s in self.steps],
            "messages": [
                m.model_dump(mode="json", exclude_none=True) for m in self.messages
            ],
            "parsed": (
                self.parsed.model_dump(mode="json")
                if isinstance(self.parsed, BaseModel)
                else self.parsed
            ),
        }

    def export_trace(self, path: str | Path) -> Path:
        """Write :meth:`to_trace_dict` as pretty-printed JSON to ``path``."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_trace_dict(), indent=2), encoding="utf-8")
        return target

    def to_trace_html(self) -> str:
        """Return a self-contained HTML rendering of this result's trace."""
        return render_trace_html(self.to_trace_dict())

    def write_trace_html(self, path: str | Path) -> Path:
        """Write :meth:`to_trace_html` to ``path`` and return the path."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_trace_html(), encoding="utf-8")
        return target

    def __str__(self) -> str:  # pragma: no cover - convenience only
        return self.output or ""


def render_trace_html(data: dict[str, Any]) -> str:
    """Render a :meth:`AgentResult.to_trace_dict` payload as self-contained HTML.

    All dynamic text is HTML-escaped (including tool names, outputs and
    ``<script>`` snippets). No external CSS/JS/CDN.
    """
    agent = escape(str(data.get("agent") or ""))
    output = escape("" if data.get("output") is None else str(data.get("output")))
    model = escape(str(data.get("model") or "—"))
    cost = data.get("cost_usd")
    cost_s = escape("—" if cost is None else f"{cost}")
    usage = data.get("usage") or {}
    if isinstance(usage, dict):
        tokens = usage.get("total_tokens", 0)
    else:
        tokens = getattr(usage, "total_tokens", 0)
    steps = data.get("steps") or []
    messages = data.get("messages") or []

    step_rows: list[str] = []
    for i, raw in enumerate(steps, start=1):
        step = raw if isinstance(raw, dict) else {}
        stype = escape(str(step.get("type") or ""))
        name = escape(str(step.get("name") or ""))
        content = escape("" if step.get("content") is None else str(step.get("content")))
        ok = step.get("ok", True)
        args = step.get("arguments") or {}
        args_html = ""
        if args:
            args_html = (
                f"<div class='args'><code>{escape(json.dumps(args, default=str))}</code></div>"
            )
        status = "" if ok else " <span class='badge fail'>error</span>"
        name_bit = f" · {name}" if name else ""
        step_rows.append(
            "<tr>"
            f"<td>{i}</td>"
            f"<td><span class='badge'>{stype}</span>{name_bit}{status}</td>"
            f"<td><pre>{content}</pre>{args_html}</td>"
            "</tr>"
        )
    if not step_rows:
        step_rows.append("<tr><td colspan='3'>No steps.</td></tr>")

    msg_rows: list[str] = []
    for raw in messages:
        msg = raw if isinstance(raw, dict) else {}
        role = escape(str(msg.get("role") or ""))
        content = escape("" if msg.get("content") is None else str(msg.get("content")))
        tname = escape(str(msg.get("name") or ""))
        extra = f" · {tname}" if tname else ""
        msg_rows.append(
            f"<tr><td>{role}{extra}</td><td><pre>{content}</pre></td></tr>"
        )
    if not msg_rows:
        msg_rows.append("<tr><td colspan='2'>No messages.</td></tr>")

    return (
        "<!DOCTYPE html>\n"
        "<html lang='en'>\n"
        "<head>\n"
        "<meta charset='utf-8'/>\n"
        f"<title>AetherAgents trace — {agent}</title>\n"
        "<style>\n"
        "body{font-family:system-ui,sans-serif;margin:24px;color:#122;background:#f7f7f4;}\n"
        "h1{font-size:1.4rem;margin:0 0 8px;}\n"
        "h2{font-size:1.05rem;margin:20px 0 8px;}\n"
        ".meta{color:#456;margin:0 0 16px;}\n"
        "table{border-collapse:collapse;width:100%;background:#fff;margin:0 0 16px;}\n"
        "th,td{border:1px solid #ddd;padding:8px 10px;vertical-align:top;text-align:left;}\n"
        "th{background:#eef1ea;}\n"
        "pre{white-space:pre-wrap;margin:0;font-family:ui-monospace,monospace;font-size:0.9em;}\n"
        "code{font-family:ui-monospace,monospace;font-size:0.9em;}\n"
        ".badge{display:inline-block;padding:2px 8px;border-radius:4px;"
        "font-weight:600;background:#345;color:#fff;font-size:0.85em;}\n"
        ".badge.fail{background:#c33;}\n"
        ".args{margin-top:6px;color:#345;}\n"
        ".final{background:#fff;border:1px solid #ddd;padding:12px;}\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        f"<h1>Trace · {agent}</h1>\n"
        f"<p class='meta'>model {model} · tokens {escape(str(tokens))} · cost {cost_s}</p>\n"
        "<h2>Output</h2>\n"
        f"<div class='final'><pre>{output}</pre></div>\n"
        "<h2>Steps</h2>\n"
        "<table>\n"
        "<thead><tr><th>#</th><th>Step / tool</th><th>Content</th></tr></thead>\n"
        "<tbody>\n"
        + "\n".join(step_rows)
        + "\n</tbody>\n</table>\n"
        "<h2>Messages</h2>\n"
        "<table>\n"
        "<thead><tr><th>Role</th><th>Content</th></tr></thead>\n"
        "<tbody>\n"
        + "\n".join(msg_rows)
        + "\n</tbody>\n</table>\n"
        "</body>\n"
        "</html>\n"
    )


class AgentEvent(BaseModel):
    """A live event yielded by :meth:`Agent.astream`.

    * ``delta``  - a fragment of assistant text as it is generated
    * ``step``   - a completed :class:`Step` (tool call / tool result / final)
    * ``result`` - the terminal event, carrying the full :class:`AgentResult`
    """

    type: str  # "delta" | "step" | "result"
    delta: str | None = None
    step: Step | None = None
    result: AgentResult | None = None


def _as_registry(tools: Any) -> ToolRegistry:
    if tools is None:
        return ToolRegistry()
    if isinstance(tools, ToolRegistry):
        return tools
    return ToolRegistry(list(tools))


def _timeout_tool_result(name: str, timeout: float) -> ToolResult:
    return ToolResult(
        content=f"Error: tool '{name}' timed out after {timeout}s",
        summary="Timeout",
        ok=False,
        error="timeout",
    )


def _validate_budget(budget: float | None) -> None:
    if budget is not None and (
        isinstance(budget, bool)
        or not isinstance(budget, (int, float))
        or not math.isfinite(budget)
        or budget < 0
    ):
        raise ValueError("max_cost_usd must be finite and >= 0")


class Agent:
    """A single autonomous agent."""

    def __init__(
        self,
        name: str,
        provider: LLMProvider,
        *,
        instructions: str = "",
        tools: ToolRegistry | list[Tool | Callable[..., Any]] | None = None,
        memory: Any | None = None,
        model: str | None = None,
        max_steps: int = 8,
        temperature: float | None = None,
        recall_k: int = 4,
        history_k: int = 10,
        on_step: StepCallback | None = None,
        input_guardrails: list[Guardrail] | None = None,
        output_guardrails: list[Guardrail] | None = None,
        max_cost_usd: float | None = None,
        tool_approval: ToolApproval | None = None,
        parallel_tools: bool = False,
        tool_timeout_s: float | None = None,
    ) -> None:
        _validate_budget(max_cost_usd)
        self.name = name
        self.provider = provider
        self.instructions = instructions
        self.tools = _as_registry(tools)
        self.memory = memory
        self.model = model
        self.max_steps = max_steps
        self.temperature = temperature
        self.recall_k = recall_k
        self.history_k = history_k
        self.on_step = on_step
        self.input_guardrails = input_guardrails or []
        self.output_guardrails = output_guardrails or []
        self.max_cost_usd = max_cost_usd
        self.tool_approval = tool_approval
        self.parallel_tools = parallel_tools
        self.tool_timeout_s = tool_timeout_s

    # -- execution --------------------------------------------------------------
    async def astream(
        self,
        prompt: str,
        *,
        extra_messages: list[Message] | None = None,
        session: Session | None = None,
        response_model: type[BaseModel] | None = None,
        structured_retries: int = 2,
        max_cost_usd: float | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Run the agent, yielding :class:`AgentEvent`s as they happen.

        The stream ends with exactly one ``result`` event. When
        ``response_model`` is set, schema-violating answers are fed back to the
        model up to ``structured_retries`` times; every model call (including
        those retries) counts against ``max_steps``.

        ``max_cost_usd`` overrides the agent-level budget for this run only.
        Budgets sum known completion prices, checked after each response;
        unknown model costs contribute zero to the budget but leave the final
        result's total cost unknown. Failed attempts without usage are excluded.
        When output guardrails or structured output are configured, text is
        buffered until it passes validation, then emitted as a single delta.
        Model/validation failures and abandoned streams do not add turns to
        memory or the session. External memory stores manage their own writes.
        """
        from ..costs import estimate_cost

        budget = max_cost_usd if max_cost_usd is not None else self.max_cost_usd
        _validate_budget(budget)
        started = time.perf_counter()
        run_id = uuid4().hex
        prompt = apply_guardrails(prompt, self.input_guardrails)
        messages = self._build_messages(prompt, extra_messages, session, response_model)
        session_start = len(messages) - 1  # the user prompt onwards is new history
        buffer_output = bool(self.output_guardrails) or response_model is not None

        schemas = self.tools.get_schemas() or None
        steps: list[Step] = []
        usage = Usage()
        completions: list[CompletionUsage] = []
        output: str | None = None
        model_used: str | None = None
        parsed: BaseModel | None = None
        parse_failures = 0
        finished = False

        with span("agent.run", agent=self.name):
            for _ in range(self.max_steps):
                resp: LLMResponse | None = None
                stream = self.provider.stream(
                    messages,
                    tools=schemas,
                    model=self.model,
                    temperature=self.temperature,
                )
                async with _managed_stream(stream):
                    async for event in stream:
                        if event.type == "delta" and event.delta and not buffer_output:
                            yield AgentEvent(type="delta", delta=event.delta)
                        elif event.type == "done":
                            resp = event.response
                if resp is None:
                    raise ProviderError(
                        f"Provider '{self.provider.name}' stream ended without a 'done' event."
                    )

                usage = usage + resp.usage
                model_used = resp.model or self.model
                completions.append(CompletionUsage(
                    model=model_used,
                    usage=resp.usage.model_copy(deep=True),
                    cost_usd=estimate_cost(model_used, resp.usage),
                ))
                spent = math.fsum(c.cost_usd for c in completions if c.cost_usd is not None)
                self._check_budget(budget, spent)
                final_text = resp.content
                if final_text is not None and self.output_guardrails:
                    final_text = apply_guardrails(final_text, self.output_guardrails)
                messages.append(
                    Message.assistant(content=final_text, tool_calls=resp.tool_calls)
                )

                if resp.has_tool_calls:
                    # Intermediate narration is not a structured final answer.
                    if buffer_output and response_model is None and final_text:
                        yield AgentEvent(type="delta", delta=final_text)
                    async with aclosing(
                        self._handle_tool_calls(resp.tool_calls, steps, messages)
                    ) as tool_events:
                        async for tool_event in tool_events:
                            yield tool_event
                    continue

                if response_model is not None:
                    try:
                        parsed = parse_structured(final_text, response_model)
                    except StructuredOutputError as exc:
                        parse_failures += 1
                        if parse_failures > structured_retries:
                            raise
                        messages.append(
                            Message.user(
                                f"Your previous answer was rejected: {exc} "
                                "Answer again with ONLY a valid JSON object matching the schema."
                            )
                        )
                        continue

                output = final_text
                if buffer_output and output:
                    yield AgentEvent(type="delta", delta=output)
                step = Step(type="final", content=output)
                self._record(steps, step)
                yield AgentEvent(type="step", step=step)
                finished = True
                break

            if not finished:
                raise MaxStepsExceeded(
                    f"Agent '{self.name}' exceeded max_steps={self.max_steps}"
                )

        if session is not None:
            previous_length = len(session.messages)
            session.extend(messages[session_start:])
            try:
                session.maybe_autosave()
            except Exception:
                # A failed write must not leave an apparently committed turn
                # in memory when the caller retries the run.
                del session.messages[previous_length:]
                raise
        if self.memory is not None:
            self.memory.add_message("user", prompt)
            if output is not None:
                self.memory.add_message("assistant", output)

        yield AgentEvent(
            type="result",
            result=AgentResult(
                agent=self.name,
                output=output,
                steps=steps,
                messages=messages,
                usage=usage,
                model=model_used,
                parsed=parsed,
                completions=completions,
                run_id=run_id,
                duration_s=time.perf_counter() - started,
            ),
        )

    async def arun(self, prompt: str, **kwargs: Any) -> AgentResult:
        """Run the agent to completion and return a structured result.

        Accepts the same keyword arguments as :meth:`astream`
        (``extra_messages``, ``session``, ``response_model``,
        ``structured_retries``, ``max_cost_usd``).
        """
        result: AgentResult | None = None
        async for event in self.astream(prompt, **kwargs):
            if event.type == "result":
                result = event.result
        if result is None:  # pragma: no cover - astream always ends with result
            raise ProviderError("Agent stream ended without a result event.")
        return result

    def run(self, prompt: str, **kwargs: Any) -> AgentResult:
        """Synchronous wrapper around :meth:`arun`.

        Raises if called from within a running event loop - use ``await
        agent.arun(...)`` there instead.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.arun(prompt, **kwargs))
        raise RuntimeError(
            "Agent.run() cannot be called from a running event loop; use 'await agent.arun(...)'."
        )

    async def areplay(
        self,
        session: Session,
        prompt: str | None = None,
        **kwargs: Any,
    ) -> AgentResult:
        """Re-run the last user turn (or ``prompt``) against current tools."""
        text = prompt if prompt is not None else session.replay_prompt()
        kwargs.setdefault("session", session)
        return await self.arun(text, **kwargs)

    def replay(
        self,
        session: Session,
        prompt: str | None = None,
        **kwargs: Any,
    ) -> AgentResult:
        """Synchronous wrapper around :meth:`areplay`."""
        text = prompt if prompt is not None else session.replay_prompt()
        kwargs.setdefault("session", session)
        return self.run(text, **kwargs)

    # -- tools ------------------------------------------------------------------
    async def _handle_tool_calls(
        self,
        tool_calls: list[ToolCall],
        steps: list[Step],
        messages: list[Message],
    ) -> AsyncGenerator[AgentEvent, None]:
        """Execute tool calls (serial or parallel) and yield step events."""
        # Always emit tool_call steps first (in order) so the trace is stable.
        for call in tool_calls:
            step = Step(type="tool_call", name=call.name, arguments=call.arguments)
            self._record(steps, step)
            yield AgentEvent(type="step", step=step)

        if self.parallel_tools and len(tool_calls) > 1:
            tasks = [
                asyncio.create_task(self._execute_tool(call.name, call.arguments))
                for call in tool_calls
            ]
            try:
                results = await asyncio.gather(*tasks)
            finally:
                # gather() alone propagates the first exception while leaving
                # sibling tools running. Drain them before the run exits.
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        else:
            results = [
                await self._execute_tool(call.name, call.arguments) for call in tool_calls
            ]

        for call, result in zip(tool_calls, results, strict=False):
            step = Step(
                type="tool_result", name=call.name, content=result.content, ok=result.ok
            )
            self._record(steps, step)
            yield AgentEvent(type="step", step=step)
            messages.append(
                Message.tool(content=result.content, tool_call_id=call.id, name=call.name)
            )

    async def _execute_tool(self, name: str, args: dict[str, Any]) -> ToolResult:
        """Approve the validated payload once, then invoke that exact operation."""
        timeout = self.tool_timeout_s
        if self.tool_approval is None and timeout is None:
            return await self.tools.execute(name, args)

        # The registry can be edited while a human is deciding. Capture the
        # callable and arguments now, including any validator-generated defaults.
        tool = replace(self.tools.get(name))
        try:
            arguments = tool.validate_arguments(args)
        except ToolError as exc:
            return ToolResult(content=f"Error: {exc}", summary="Tool error", ok=False, error=str(exc))
        except Exception as exc:
            return ToolResult(
                content=f"Error: {exc}", summary="Execution failed", ok=False, error=str(exc)
            )
        if self.tool_approval is not None:
            try:
                arguments = deepcopy(arguments)
                proposal = to_jsonable_python(arguments)
                snapshot = json.dumps(proposal, sort_keys=True, allow_nan=False)
                approved = self.tool_approval(name, proposal)
                if inspect.isawaitable(approved):
                    approved = await approved
                unchanged = json.dumps(proposal, sort_keys=True, allow_nan=False) == snapshot
            except Exception:
                return ToolResult(
                    content="Error: tool approval failed",
                    summary="Approval error",
                    ok=False,
                    error="approval_failed",
                )
            if approved is not True or not unchanged:
                return ToolResult(
                    content="User denied tool execution",
                    summary="Denied",
                    ok=False,
                    error="denied",
                )
        if timeout is None:
            return await self.tools._invoke(tool, arguments)
        if tool.is_async:
            try:
                return await asyncio.wait_for(self.tools._invoke(tool, arguments), timeout=timeout)
            except asyncio.TimeoutError:
                return _timeout_tool_result(name, timeout)

        # A synchronous callable may continue in its thread after the deadline.
        return await asyncio.to_thread(self._invoke_sync_tool_timed, tool, arguments, timeout)

    def _invoke_sync_tool_timed(
        self, tool: Tool, arguments: dict[str, Any], timeout: float
    ) -> ToolResult:
        box: list[ToolResult] = []

        def target() -> None:
            box.append(self._invoke_sync_tool(tool, arguments))

        worker = threading.Thread(target=target, daemon=True)
        worker.start()
        worker.join(timeout)
        if worker.is_alive() or not box:
            return _timeout_tool_result(tool.name, timeout)
        return box[0]

    @staticmethod
    def _invoke_sync_tool(tool: Tool, arguments: dict[str, Any]) -> ToolResult:
        """Execute a sync tool without touching the agent event loop."""
        try:
            result = tool.func(**arguments)
        except ToolError as exc:
            return ToolResult(
                content=f"Error: {exc}", summary="Tool error", ok=False, error=str(exc)
            )
        except Exception as exc:
            return ToolResult(
                content=f"Error: {exc}",
                summary="Execution failed",
                ok=False,
                error=str(exc),
            )
        if isinstance(result, ToolResult):
            return result
        text = str(result)
        return ToolResult(content=text, summary=text[:300], ok=True)

    # -- budget -----------------------------------------------------------------
    def _check_budget(
        self, budget: float | None, spent: float
    ) -> None:
        if budget is None:
            return
        if spent > budget:
            raise BudgetExceeded(
                f"Agent '{self.name}' exceeded budget "
                f"${budget:.6f} (spent ${spent:.6f})",
                spent=spent,
                budget=budget,
                agent=self.name,
            )

    # -- delegation -------------------------------------------------------------
    def as_tool(self, name: str | None = None, description: str | None = None) -> Tool:
        """Expose this agent as a :class:`Tool` so another agent can delegate to it."""
        agent = self

        async def delegate(input: str) -> str:
            result = await agent.arun(input)
            return result.output or ""

        return make_tool(
            delegate,
            name=name or self.name,
            description=description
            or self.instructions
            or f"Delegate a sub-task to the '{self.name}' agent.",
        )

    # -- internals --------------------------------------------------------------
    def _build_messages(
        self,
        prompt: str,
        extra_messages: list[Message] | None,
        session: Session | None = None,
        response_model: type[BaseModel] | None = None,
    ) -> list[Message]:
        messages: list[Message] = []
        system_text = self.instructions
        if response_model is not None:
            system_text = f"{system_text}\n\n{schema_instruction(response_model)}".strip()
        if self.memory is not None:
            hits = self.memory.recall(prompt, k=self.recall_k)
            if hits:
                recalled = "\n".join(f"- {h['document']}" for h in hits)
                system_text = f"{system_text}\n\nRelevant memory:\n{recalled}".strip()
        if system_text:
            messages.append(Message.system(system_text))
        if session is not None:
            # The session owns the verbatim history; memory then only
            # contributes semantic recall (above), never duplicate turns.
            messages.extend(
                m.model_copy(deep=True) for m in session.messages if m.role is not Role.SYSTEM
            )
        elif self.memory is not None:
            for entry in self.memory.get_recent_context(self.history_k):
                if entry.get("role") in ("user", "assistant") and entry.get("content"):
                    messages.append(Message(role=Role(entry["role"]), content=entry["content"]))
        if extra_messages:
            messages.extend(m.model_copy(deep=True) for m in extra_messages)
        messages.append(Message.user(prompt))
        return messages

    def _record(self, steps: list[Step], step: Step) -> None:
        steps.append(step)
        if self.on_step is not None:
            try:
                self.on_step(step)
            except Exception:  # callbacks must never break the run
                pass
