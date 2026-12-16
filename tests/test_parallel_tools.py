"""Parallel tool execution within a single agent step."""

import asyncio

from aetheragents import Agent, MockProvider, tool


def test_parallel_tools_run_concurrently():
    started: set[str] = set()
    both_started = asyncio.Event()

    @tool()
    async def meet(label: str) -> str:
        """Return only when both invocations are in flight."""
        started.add(label)
        if started == {"A", "B"}:
            both_started.set()
        # The timeout prevents a hang if the agent regresses to serial dispatch.
        await asyncio.wait_for(both_started.wait(), timeout=5)
        return label

    calls = [("meet", {"label": label}) for label in ("A", "B")]
    provider = MockProvider([calls, "both done"])
    agent = Agent("p", provider, tools=[meet], parallel_tools=True)
    result = agent.run("go")
    results = [s for s in result.steps if s.type == "tool_result"]
    assert [s.content for s in results] == ["A", "B"]
    assert result.output == "both done"


def test_serial_tools_default():
    events: list[str] = []

    @tool()
    async def record(label: str) -> str:
        """Track execution order across an event loop turn."""
        events.append(f"start {label}")
        await asyncio.sleep(0)
        events.append(f"end {label}")
        return label

    calls = [("record", {"label": label}) for label in ("A", "B")]
    provider = MockProvider([calls, "serial done"])
    agent = Agent("s", provider, tools=[record])
    result = agent.run("go")
    assert events == ["start A", "end A", "start B", "end B"]
    results = [s for s in result.steps if s.type == "tool_result"]
    assert [s.content for s in results] == ["A", "B"]
    assert result.output == "serial done"
