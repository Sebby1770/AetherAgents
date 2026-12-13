"""Lightweight offline evaluation harness.

Run scripted cases against an agent (typically with :class:`MockProvider`)
without network access::

    from aetheragents import Agent, MockProvider
    from aetheragents.eval import run_cases

    agent = Agent("demo", MockProvider(["hello world"]))
    report = run_cases(agent, [
        {"prompt": "hi", "expect_contains": "hello"},
    ])
    assert report.passed == 1

Load cases from JSONL with :func:`load_cases` and render a self-contained
HTML report via :meth:`EvalReport.to_html` / :meth:`EvalReport.write_html`.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import re
from collections.abc import Callable, Sequence
from html import escape
from pathlib import Path
from time import perf_counter
from typing import Any
from weakref import WeakValueDictionary

from pydantic import BaseModel, ConfigDict, Field

from .core.agent import Agent, AgentResult
from .core.structured import extract_json


class EvalCase(BaseModel):
    """A single evaluation case."""

    model_config = ConfigDict(extra="forbid")

    prompt: str
    expect_exact: str | None = None
    expect_contains: str | list[str] | None = None
    expect_not_contains: str | list[str] | None = None
    expect_tool: str | list[str] | None = None
    expect_tool_success: str | list[str] | None = None
    expect_regex: str | None = None
    expect_json: bool = False
    expect_json_keys: str | list[str] | None = None
    max_tokens: int | None = Field(default=None, ge=0, strict=True)
    max_cost_usd: float | None = Field(default=None, ge=0, strict=True, allow_inf_nan=False)
    name: str | None = None


class CaseResult(BaseModel):
    """Outcome of one evaluation case."""

    name: str
    prompt: str
    passed: bool
    output: str | None = None
    expected: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    unexpected: list[str] = Field(default_factory=list)
    tools_expected: list[str] = Field(default_factory=list)
    tools_missing: list[str] = Field(default_factory=list)
    tools_success_expected: list[str] = Field(default_factory=list)
    tools_success_missing: list[str] = Field(default_factory=list)
    regex: str | None = None
    reasons: list[str] = Field(default_factory=list)
    error: str | None = None
    result: AgentResult | None = None
    duration_s: float = Field(default=0.0, ge=0, allow_inf_nan=False)

    @property
    def total_tokens(self) -> int:
        """Reported tokens; failed runs without a result cannot be measured."""
        return self.result.usage.total_tokens if self.result is not None else 0

    @property
    def cost_usd(self) -> float | None:
        return self.result.cost_usd if self.result is not None else None


class EvalReport(BaseModel):
    """Aggregate results from :func:`run_cases`."""

    total: int = 0
    passed: int = 0
    failed: int = 0
    cases: list[CaseResult] = Field(default_factory=list)
    #: Wall time for the suite, including setup and scoring; not summed latency.
    duration_s: float = Field(default=0.0, ge=0, allow_inf_nan=False)

    @property
    def ok(self) -> bool:
        return self.failed == 0 and self.total > 0

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0

    @property
    def total_tokens(self) -> int:
        return sum(case.total_tokens for case in self.cases)

    @property
    def unmeasured_cases(self) -> int:
        """Cases with no agent result, whose token usage is unavailable."""
        return sum(case.result is None for case in self.cases)

    @property
    def known_cost_usd(self) -> float:
        """Subtotal of available estimates, excluding unknown and failed runs."""
        return sum(case.cost_usd for case in self.cases if case.cost_usd is not None)

    @property
    def cost_usd(self) -> float | None:
        """Total estimate, or None if any case has missing cost information."""
        costs = [case.cost_usd for case in self.cases]
        if any(cost is None for cost in costs):
            return None
        return sum(cost for cost in costs if cost is not None)

    @property
    def mean_latency_s(self) -> float:
        return sum(case.duration_s for case in self.cases) / len(self.cases) if self.cases else 0.0

    @property
    def p95_latency_s(self) -> float:
        """Nearest-rank 95th percentile of all attempted case durations."""
        values = sorted(case.duration_s for case in self.cases)
        return values[math.ceil(len(values) * .95) - 1] if values else 0.0

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe report including aggregate and per-case measurements.

        Token totals and known costs include returned agent results only.
        ``unmeasured_cases`` counts failures with no returned usage information.
        This report is an evaluation summary, not a provider billing ledger.
        """
        data = self.model_dump(mode="json")
        data.update(
            ok=self.ok, pass_rate=self.pass_rate, total_tokens=self.total_tokens,
            cost_usd=self.cost_usd, known_cost_usd=self.known_cost_usd,
            unmeasured_cases=self.unmeasured_cases, mean_latency_s=self.mean_latency_s,
            p95_latency_s=self.p95_latency_s,
        )
        for serialized, case in zip(data["cases"], self.cases, strict=True):
            serialized.update(total_tokens=case.total_tokens, cost_usd=case.cost_usd)
        return data

    def write_json(self, path: str | Path) -> Path:
        """Write a machine-readable report, including metrics, to ``path``."""
        payload = json.dumps(self.to_dict(), indent=2, ensure_ascii=False, allow_nan=False)
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload, encoding="utf-8")
        return target

    def __str__(self) -> str:  # pragma: no cover - convenience
        return f"EvalReport(passed={self.passed}/{self.total})"

    def to_html(self) -> str:
        """Return a self-contained HTML report (no external CSS/JS/CDN)."""
        rows: list[str] = []
        for case in self.cases:
            status = "PASS" if case.passed else "FAIL"
            cls = "pass" if case.passed else "fail"
            details: list[str] = []
            if case.error:
                details.append(f"<div class='err'>error: {escape(case.error)}</div>")
            if case.missing:
                details.append(
                    "<div>missing: "
                    + escape(", ".join(case.missing))
                    + "</div>"
                )
            if case.unexpected:
                details.append(
                    "<div>unexpected: "
                    + escape(", ".join(case.unexpected))
                    + "</div>"
                )
            if case.tools_missing:
                details.append(
                    "<div>missing tools: "
                    + escape(", ".join(case.tools_missing))
                    + "</div>"
                )
            if case.regex and not case.passed and case.regex not in (case.error or ""):
                details.append(f"<div>regex: {escape(case.regex)}</div>")
            for reason in case.reasons:
                details.append(f"<div>{escape(reason)}</div>")
            output = case.output if case.output is not None else ""
            rows.append(
                "<tr class='{cls}'>"
                "<td><span class='badge {cls}'>{status}</span></td>"
                "<td>{name}</td>"
                "<td><pre>{prompt}</pre></td>"
                "<td><pre>{output}</pre>{details}</td>"
                "</tr>".format(
                    cls=cls,
                    status=status,
                    name=escape(case.name),
                    prompt=escape(case.prompt),
                    output=escape(output),
                    details="".join(details),
                )
            )
        summary_cls = "pass" if self.ok else "fail"
        body_rows = "\n".join(rows) or (
            "<tr><td colspan='4'>No cases.</td></tr>"
        )
        cost = "unknown" if self.cost_usd is None else f"${self.cost_usd:.6f}"
        return (
            "<!DOCTYPE html>\n"
            "<html lang='en'>\n"
            "<head>\n"
            "<meta charset='utf-8'/>\n"
            "<title>AetherAgents eval report</title>\n"
            "<style>\n"
            "body{font-family:system-ui,sans-serif;margin:24px;color:#122;background:#f7f7f4;}\n"
            "h1{font-size:1.4rem;margin:0 0 8px;}\n"
            ".summary{font-size:1rem;margin:0 0 16px;}\n"
            ".summary.pass{color:#0a6;}\n"
            ".summary.fail{color:#b20;}\n"
            "table{border-collapse:collapse;width:100%;background:#fff;}\n"
            "th,td{border:1px solid #ddd;padding:8px 10px;vertical-align:top;text-align:left;}\n"
            "th{background:#eef1ea;}\n"
            "tr.fail{background:#fff4f2;}\n"
            "tr.pass{background:#f3faf5;}\n"
            "pre{white-space:pre-wrap;margin:0;font-family:ui-monospace,monospace;font-size:0.9em;}\n"
            ".badge{display:inline-block;padding:2px 8px;border-radius:4px;font-weight:600;color:#fff;}\n"
            ".badge.pass{background:#0a6;}\n"
            ".badge.fail{background:#c33;}\n"
            ".err{color:#b20;margin-top:6px;}\n"
            "</style>\n"
            "</head>\n"
            "<body>\n"
            "<h1>AetherAgents eval report</h1>\n"
            f"<p class='summary {summary_cls}'>"
            f"{self.passed}/{self.total} passed"
            f"{'' if self.failed == 0 else f' · {self.failed} failed'}"
            "</p>\n"
            f"<p>{self.total_tokens} reported tokens · cost {cost} · "
            f"mean latency {self.mean_latency_s:.3f}s · p95 {self.p95_latency_s:.3f}s · "
            f"wall time {self.duration_s:.3f}s · {self.unmeasured_cases} unmeasured cases</p>\n"
            "<table>\n"
            "<thead><tr><th>Status</th><th>Name</th><th>Prompt</th><th>Output</th></tr></thead>\n"
            "<tbody>\n"
            f"{body_rows}\n"
            "</tbody>\n"
            "</table>\n"
            "</body>\n"
            "</html>\n"
        )

    def write_html(self, path: str | Path) -> Path:
        """Write :meth:`to_html` to ``path`` and return the path."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_html(), encoding="utf-8")
        return target


def _as_case(raw: EvalCase | dict[str, Any]) -> EvalCase:
    if isinstance(raw, EvalCase):
        return EvalCase.model_validate(raw.model_dump())
    return EvalCase.model_validate(raw)


def _check_json(output: str, required_keys: list[str]) -> tuple[bool, list[str]]:
    """Return (ok, reasons) after asserting JSON object/array shape."""
    try:
        parsed = extract_json(output)
    except ValueError:
        return False, ["output is not valid JSON"]
    if not isinstance(parsed, (dict, list)):
        return False, ["JSON must be an object or array"]
    if required_keys:
        if not isinstance(parsed, dict):
            return False, ["JSON must be an object to check keys"]
        missing_keys = [k for k in required_keys if k not in parsed]
        if missing_keys:
            return False, ["missing JSON keys: " + ", ".join(missing_keys)]
    return True, []


def _expected_list(expect: str | list[str] | None) -> list[str]:
    if expect is None:
        return []
    if isinstance(expect, str):
        return [expect]
    return list(expect)


def _tools_in_result(result: AgentResult) -> set[str]:
    names: set[str] = set()
    for step in result.steps:
        if step.name and step.type in {"tool_call", "tool_result"}:
            names.add(step.name)
    return names


def load_cases(path: str | Path) -> list[EvalCase]:
    """Load evaluation cases from a JSONL file.

    Each non-empty, non-comment line is a JSON object with at least
    ``prompt``, plus optional ``name``, ``expect_contains``,
    ``expect_exact``, ``expect_not_contains``, ``expect_tool``,
    ``expect_tool_success``, ``expect_regex``, ``expect_json``,
    ``expect_json_keys``, ``max_tokens`` and ``max_cost_usd``.
    """
    cases: list[EvalCase] = []
    text = Path(path).read_text(encoding="utf-8")
    for i, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{i}: invalid JSON: {exc}") from exc
        try:
            cases.append(EvalCase.model_validate(data))
        except Exception as exc:
            raise ValueError(f"{path}:{i}: invalid case: {exc}") from exc
    return cases


AgentFactory = Callable[[], Agent]


def _score_case(case: EvalCase, name: str, result: AgentResult) -> CaseResult:
    output = result.output or ""
    expected = _expected_list(case.expect_contains)
    forbidden = _expected_list(case.expect_not_contains)
    tools_expected = _expected_list(case.expect_tool)
    tools_success_expected = _expected_list(case.expect_tool_success)
    missing = [item for item in expected if item not in output]
    unexpected = [item for item in forbidden if item in output]
    tools_missing = [item for item in tools_expected if item not in _tools_in_result(result)]
    successful = {step.name for step in result.steps if step.type == "tool_result" and step.ok}
    tools_success_missing = [item for item in tools_success_expected if item not in successful]
    reasons: list[str] = []
    if case.expect_exact is not None and output != case.expect_exact:
        reasons.append("output did not match expect_exact")
    if case.expect_regex and re.search(case.expect_regex, output) is None:
        reasons.append(f"regex did not match: {case.expect_regex}")
    json_keys = _expected_list(case.expect_json_keys)
    if case.expect_json or json_keys:
        _, json_reasons = _check_json(output, json_keys)
        reasons.extend(json_reasons)
    if missing:
        reasons.append("missing: " + ", ".join(missing))
    if unexpected:
        reasons.append("unexpected: " + ", ".join(unexpected))
    if tools_missing:
        reasons.append("missing tools: " + ", ".join(tools_missing))
    if tools_success_missing:
        reasons.append("missing successful tools: " + ", ".join(tools_success_missing))
    if case.max_tokens is not None and result.usage.total_tokens > case.max_tokens:
        reasons.append(f"token limit exceeded: {result.usage.total_tokens} > {case.max_tokens}")
    if case.max_cost_usd is not None:
        cost = result.cost_usd
        if cost is None:
            reasons.append("cost unavailable; cannot verify max_cost_usd")
        elif cost > case.max_cost_usd:
            reasons.append(f"cost limit exceeded: {cost:.6f} > {case.max_cost_usd:.6f} USD")
    return CaseResult(
        name=name, prompt=case.prompt, passed=not reasons, output=output,
        expected=expected, missing=missing, unexpected=unexpected,
        tools_expected=tools_expected, tools_missing=tools_missing,
        tools_success_expected=tools_success_expected, tools_success_missing=tools_success_missing,
        regex=case.expect_regex, reasons=reasons, result=result,
    )


def _failed_case(case: EvalCase, name: str, error: str) -> CaseResult:
    return CaseResult(
        name=name, prompt=case.prompt, passed=False,
        expected=_expected_list(case.expect_contains),
        tools_expected=_expected_list(case.expect_tool),
        tools_success_expected=_expected_list(case.expect_tool_success),
        regex=case.expect_regex, reasons=[error], error=error,
    )


def _validate_run(
    agent: Agent | AgentFactory,
    max_concurrency: int,
    timeout_s: float | None,
    stop_on_fail: bool,
) -> None:
    if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
        raise ValueError("max_concurrency must be a positive integer")
    if timeout_s is not None and (
        isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s) or timeout_s <= 0
    ):
        raise ValueError("timeout_s must be finite and greater than zero")
    if not isinstance(stop_on_fail, bool):
        raise TypeError("stop_on_fail must be a boolean")
    if stop_on_fail and max_concurrency != 1:
        raise ValueError("stop_on_fail requires max_concurrency=1")
    if isinstance(agent, Agent):
        if max_concurrency != 1:
            raise ValueError("Concurrent evaluation requires an agent factory for isolated cases")
    elif not callable(agent):
        raise TypeError("agent must be an Agent or a synchronous factory returning an Agent")
    elif inspect.iscoroutinefunction(agent) or inspect.iscoroutinefunction(type(agent).__call__):
        raise TypeError("agent factory must be synchronous")


async def arun_cases(
    agent: Agent | AgentFactory,
    cases: Sequence[EvalCase | dict[str, Any]],
    *,
    max_concurrency: int = 1,
    timeout_s: float | None = None,
    stop_on_fail: bool = False,
) -> EvalReport:
    """Evaluate cases asynchronously, retaining their input order.

    A supplied Agent is reused sequentially. For isolated cases, pass a zero-
    argument synchronous factory returning a fresh Agent for each case. A factory
    is required for ``max_concurrency > 1``; it must also own independent mutable
    memory/provider state where appropriate. Reusing an Agent from a factory is
    reported as a failed case before that reused instance is invoked.

    Configuration and all case definitions are validated before any model call.
    Invalid regular expressions fail their case without calling a model. Provider,
    factory, timeout and scoring exceptions become failed cases. Cancellation
    propagates after active tasks are cancelled and drained.

    ``timeout_s`` limits each asynchronous agent run, excluding synchronous
    factory setup. ``stop_on_fail`` requires sequential execution and stops after
    the first failed case. Token and cost limits in EvalCase are assertions on
    completed runs, not provider spend caps. Unknown cost fails a cost assertion.
    """
    _validate_run(agent, max_concurrency, timeout_s, stop_on_fail)
    parsed = [_as_case(raw) for raw in cases]
    started = perf_counter()
    results: dict[int, CaseResult] = {}
    work = iter(enumerate(parsed))
    seen_agents: WeakValueDictionary[int, Agent] = WeakValueDictionary()
    stopped = False

    async def evaluate(index: int, case: EvalCase) -> CaseResult:
        case_started = perf_counter()
        name = case.name or f"case-{index + 1}"
        try:
            if case.expect_regex:
                try:
                    re.compile(case.expect_regex)
                except re.error as exc:
                    invalid = _failed_case(case, name, f"invalid regex: {exc}")
                    invalid.duration_s = max(0.0, perf_counter() - case_started)
                    return invalid
            if isinstance(agent, Agent):
                current = agent
            else:
                current = agent()
                if not isinstance(current, Agent):
                    # Avoid an unawaited-coroutine warning for an incorrectly
                    # synchronous factory that returns an async factory result.
                    if inspect.iscoroutine(current):
                        current.close()
                    raise TypeError("agent factory must return an Agent")
                if seen_agents.get(id(current)) is current:
                    raise ValueError("agent factory must return a fresh Agent for every case")
                seen_agents[id(current)] = current
            result = await asyncio.wait_for(current.arun(case.prompt), timeout=timeout_s)
            scored = _score_case(case, name, result)
        except asyncio.TimeoutError as exc:
            detail = str(exc) or (
                f"agent run timed out (limit {timeout_s}s)" if timeout_s is not None
                else "agent run timed out"
            )
            scored = _failed_case(case, name, f"TimeoutError: {detail}")
        except Exception as exc:
            scored = _failed_case(case, name, f"{type(exc).__name__}: {exc}")
        scored.duration_s = max(0.0, perf_counter() - case_started)
        return scored

    async def worker() -> None:
        nonlocal stopped
        while not stopped:
            item = next(work, None)
            if item is None:
                return
            index, case = item
            result = await evaluate(index, case)
            results[index] = result
            if stop_on_fail and not result.passed:
                stopped = True

    tasks = [asyncio.create_task(worker()) for _ in range(min(max_concurrency, len(parsed)))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    ordered = [results[index] for index in sorted(results)]
    passed = sum(case.passed for case in ordered)
    return EvalReport(
        total=len(ordered), passed=passed, failed=len(ordered) - passed,
        cases=ordered, duration_s=max(0.0, perf_counter() - started),
    )


def run_cases(
    agent: Agent | AgentFactory,
    cases: Sequence[EvalCase | dict[str, Any]],
    *,
    stop_on_fail: bool = False,
    max_concurrency: int = 1,
    timeout_s: float | None = None,
) -> EvalReport:
    """Synchronous wrapper for :func:`arun_cases` with the same assertions.

    Existing Agent-based evaluations remain sequential. Supply a factory to
    isolate cases or enable concurrent evaluations. From a running event loop,
    use ``await arun_cases(...)`` instead.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(arun_cases(
            agent, cases, stop_on_fail=stop_on_fail,
            max_concurrency=max_concurrency, timeout_s=timeout_s,
        ))
    raise RuntimeError("run_cases() cannot run inside an event loop; await arun_cases() instead")
