import asyncio
import json
from contextlib import aclosing

import pytest

from aetheragents import (
    Agent,
    LLMProvider,
    MockProvider,
    OrchestrationError,
    WorkflowGraph,
)


def test_workflow_stream_delivers_durable_detached_lifecycle_snapshots(tmp_path):
    async def scenario():
        graph = WorkflowGraph([Agent("a", MockProvider(["answer"]))], [{"id": "a", "agent": "a"}])
        checkpoint = tmp_path / "run.json"
        events = []
        async for event in graph.astream("go", checkpoint=checkpoint):
            events.append(event)
            if event.type == "started":
                event.result.nodes["a"].error = "consumer mutation"
            if event.type == "node_completed":
                saved = json.loads(checkpoint.read_text())
                assert saved["nodes"]["a"]["result"]["output"] == "answer"
                event.node.result.output = "consumer mutation"
        assert [e.type for e in events] == ["started", "node_started", "node_completed", "result"]
        assert events[-1].result.outputs == {"a": "answer"}
        assert events[-1].result.nodes["a"].error is None
        assert events[-1].result.to_dict()["ok"] is True
        resumed = [e async for e in graph.astream("go", checkpoint=checkpoint, resume=True)]
        assert [e.type for e in resumed] == ["started", "result"]
        assert resumed[0].result.outputs == {"a": "answer"}

    asyncio.run(scenario())


def test_failed_and_blocked_events_preserve_unrelated_results():
    def fail(messages):
        raise ValueError("failed task")

    graph = WorkflowGraph([
        Agent("bad", MockProvider(handler=fail)), Agent("ok", MockProvider(["answer"])),
    ], [
        {"id": "bad", "agent": "bad"}, {"id": "ok", "agent": "ok"},
        {"id": "child", "agent": "bad", "depends_on": ["bad"]},
    ])

    async def scenario():
        events = [e async for e in graph.astream("go")]
        assert [(e.type, e.node_id) for e in events if e.node] == [
            ("node_failed", "bad"), ("node_completed", "ok"), ("node_blocked", "child"),
        ]
        assert events[-1].result.outputs == {"ok": "answer"}

    asyncio.run(scenario())


def test_closing_stream_cancels_workers_and_releases_graph_for_resume(tmp_path):
    async def scenario():
        started = asyncio.Event()
        closed = asyncio.Event()

        class Wait(LLMProvider):
            async def complete(self, messages, **kwargs):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        agent = Agent("a", Wait())
        graph = WorkflowGraph([agent], [{"id": "a", "agent": "a"}])
        checkpoint = tmp_path / "run.json"
        async with aclosing(graph.astream("go", checkpoint=checkpoint)) as events:
            assert (await anext(events)).type == "started"
            assert (await anext(events)).type == "node_started"
            await asyncio.wait_for(started.wait(), 2)
            with pytest.raises(OrchestrationError, match="already running"):
                await graph.arun("concurrent")
        assert closed.is_set()
        assert json.loads(checkpoint.read_text())["nodes"]["a"]["status"] == "pending"
        agent.provider = MockProvider(["recovered"])
        assert (await graph.arun("go", checkpoint=checkpoint, resume=True)).ok

    asyncio.run(scenario())


def test_resume_validation_failure_does_not_leave_graph_locked(tmp_path):
    graph = WorkflowGraph([Agent("a", MockProvider(["ok"]))], [{"id": "a", "agent": "a"}])
    with pytest.raises(OrchestrationError):
        graph.run("go", checkpoint=tmp_path / "missing.json", resume=True)
    assert graph.run("go").ok


def test_closing_after_initial_event_does_not_start_agents():
    agent = Agent("a", MockProvider(["ok"]))
    graph = WorkflowGraph([agent], [{"id": "a", "agent": "a"}])

    async def scenario():
        async with aclosing(graph.astream("go")) as events:
            assert (await anext(events)).type == "started"
        assert agent.provider.calls == []
        assert (await graph.arun("go")).ok

    asyncio.run(scenario())
