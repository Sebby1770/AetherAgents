"""Offline workflow tests exercise scheduling, recovery and side-effect boundaries."""

import asyncio
import json

import pytest

from aetheragents import (
    Agent,
    LLMProvider,
    LLMResponse,
    MockProvider,
    OrchestrationError,
    ProviderError,
    WorkflowGraph,
    WorkflowNode,
)


def echo_agent(name):
    return Agent(name, MockProvider(handler=lambda messages: messages[-1].content))


def test_dependency_outputs_templates_and_deterministic_result_order():
    graph = WorkflowGraph(
        [echo_agent("writer")],
        [
            {"id": "final", "agent": "writer", "depends_on": ["research"],
             "prompt": "Task {input}; research {research}; JSON: {\"ok\":true}"},
            {"id": "research", "agent": "writer"},
        ],
    )
    result = graph.run("literal {research}")
    assert result.ok
    assert list(result.nodes) == ["final", "research"]
    assert result.outputs["final"] == (
        'Task literal {research}; research literal {research}; JSON: {"ok":true}'
    )
    assert result.cost_usd is None
    assert 'n1 --> n0' in graph.to_mermaid()


@pytest.mark.parametrize("nodes", [
    [],
    [{"id": "a", "agent": "missing"}],
    [{"id": "a", "agent": "writer"}, {"id": "a", "agent": "writer"}],
    [{"id": "a", "agent": "writer", "depends_on": ["missing"]}],
    [{"id": "a", "agent": "writer", "depends_on": ["a"]}],
    [{"id": "a", "agent": "writer", "depends_on": ["b"]},
     {"id": "b", "agent": "writer", "depends_on": ["a"]}],
    [{"id": "a", "agent": "writer", "prompt": "{typo}"}],
    [{"id": "input", "agent": "writer"}],
    [{"id": "a", "agent": "writer", "timeout_s": float("nan")}],
    [{"id": "a", "agent": "writer", "timeot_s": 1}],
])
def test_invalid_graphs_never_call_providers(nodes):
    agent = echo_agent("writer")
    with pytest.raises(OrchestrationError):
        WorkflowGraph([agent], nodes)
    assert agent.provider.calls == []


@pytest.mark.parametrize("limit", [0, -1, 1.5, True])
def test_invalid_concurrency(limit):
    with pytest.raises(OrchestrationError):
        WorkflowGraph([echo_agent("a")], [{"id": "a", "agent": "a"}], max_concurrency=limit)


def test_ready_nodes_start_without_waiting_for_unrelated_branches():
    async def scenario():
        child_started = asyncio.Event()

        class Slow(LLMProvider):
            async def complete(self, messages, **kwargs):
                await asyncio.wait_for(child_started.wait(), 2)
                return LLMResponse(content="slow done")

        class Child(LLMProvider):
            async def complete(self, messages, **kwargs):
                assert "fast result" in messages[-1].content
                child_started.set()
                return LLMResponse(content="joined")

        graph = WorkflowGraph(
            [Agent("slow", Slow()), Agent("fast", MockProvider(["fast result"])), Agent("child", Child())],
            [{"id": "slow", "agent": "slow"}, {"id": "fast", "agent": "fast"},
             {"id": "child", "agent": "child", "depends_on": ["fast"]}],
            max_concurrency=2,
        )
        result = await graph.arun("go")
        assert result.ok
        assert result.outputs["child"] == "joined"

    asyncio.run(scenario())


def test_concurrency_is_bounded_and_same_agent_is_serialized():
    async def scenario():
        active = 0
        peak = 0
        per_agent = {}

        class Track(LLMProvider):
            def __init__(self, name):
                self.name = name

            async def complete(self, messages, **kwargs):
                nonlocal active, peak
                assert per_agent.get(self.name, 0) == 0
                per_agent[self.name] = 1
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0)
                active -= 1
                per_agent[self.name] = 0
                return LLMResponse(content="ok")

        agents = [Agent(str(i), Track(str(i))) for i in range(4)]
        graph = WorkflowGraph(agents, [
            {"id": f"task{i}", "agent": str(i % 4)} for i in range(12)
        ], max_concurrency=2)
        assert (await graph.arun("go")).ok
        assert peak == 2
        assert active == 0

    asyncio.run(scenario())


def test_failure_blocks_only_descendants_and_resume_skips_successes(tmp_path):
    attempts = 0

    def flaky(messages):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ProviderError("temporary failure")
        return "recovered"

    first = Agent("first", MockProvider(["expensive research"]))
    flaky_agent = Agent("flaky", MockProvider(handler=flaky))
    last = echo_agent("last")
    graph = WorkflowGraph([first, flaky_agent, last], [
        {"id": "last", "agent": "last", "depends_on": ["flaky"]},
        {"id": "flaky", "agent": "flaky", "depends_on": ["first"]},
        {"id": "first", "agent": "first"},
    ])
    checkpoint = tmp_path / "runs" / "checkpoint.json"
    failed = graph.run("task", checkpoint=checkpoint)
    assert not failed.ok
    assert failed.nodes["last"].status == "blocked"
    assert "temporary failure" in failed.failures["flaky"]
    assert last.provider.calls == []
    resumed = graph.run("task", checkpoint=checkpoint, resume=True)
    assert resumed.ok
    assert len(first.provider.calls) == 1
    assert attempts == 2
    assert "recovered" in resumed.outputs["last"]
    # A completed checkpoint is a no-op, including after constructing a new graph.
    fresh_agent = echo_agent("first")
    fresh = WorkflowGraph([fresh_agent, flaky_agent, last], graph.nodes)
    assert fresh.run("task", checkpoint=checkpoint, resume=True).ok
    assert fresh_agent.provider.calls == []
    assert attempts == 2
    assert not list(checkpoint.parent.glob("*.tmp"))


def test_independent_branch_finishes_after_failure():
    def fail(messages):
        raise ProviderError("broken")

    graph = WorkflowGraph([Agent("bad", MockProvider(handler=fail)), echo_agent("good")], [
        {"id": "bad", "agent": "bad"}, {"id": "good", "agent": "good"},
        {"id": "dependent", "agent": "good", "depends_on": ["bad"]},
    ])
    result = graph.run("ok")
    assert result.outputs == {"good": "ok"}
    assert result.nodes["dependent"].status == "blocked"


def test_checkpoint_rejects_changed_input_graph_and_corrupt_state(tmp_path):
    agent = echo_agent("a")
    graph = WorkflowGraph([agent], [{"id": "a", "agent": "a"}])
    checkpoint = tmp_path / "run.json"
    graph.run("one", checkpoint=checkpoint)
    original = checkpoint.read_text()
    with pytest.raises(OrchestrationError, match="does not match"):
        graph.run("two", checkpoint=checkpoint, resume=True)
    changed = WorkflowGraph([agent], [{"id": "a", "agent": "a", "prompt": "changed"}])
    with pytest.raises(OrchestrationError, match="does not match"):
        changed.run("one", checkpoint=checkpoint, resume=True)
    assert checkpoint.read_text() == original
    data = json.loads(original)
    data["nodes"]["a"]["result"] = None
    checkpoint.write_text(json.dumps(data))
    with pytest.raises(OrchestrationError, match="Cannot load"):
        graph.run("one", checkpoint=checkpoint, resume=True)
    assert len(agent.provider.calls) == 1


def test_resume_requires_existing_checkpoint(tmp_path):
    graph = WorkflowGraph([echo_agent("a")], [{"id": "a", "agent": "a"}])
    with pytest.raises(OrchestrationError, match="requires a checkpoint"):
        graph.run("go", resume=True)
    with pytest.raises(OrchestrationError, match="Cannot load"):
        graph.run("go", checkpoint=tmp_path / "missing.json", resume=True)


def test_timeout_cancels_node_and_blocks_dependents():
    cleaned_up = []

    class Hang(LLMProvider):
        async def complete(self, messages, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cleaned_up.append(True)

    graph = WorkflowGraph([Agent("a", Hang())], [
        {"id": "a", "agent": "a", "timeout_s": .01},
        {"id": "b", "agent": "a", "depends_on": ["a"]},
    ])
    result = graph.run("go")
    assert cleaned_up == [True]
    assert "Timeout" in result.failures["a"]
    assert result.nodes["b"].status == "blocked"


def test_cancellation_drains_tasks_and_keeps_completed_checkpoint(tmp_path):
    async def scenario():
        started = asyncio.Event()
        cleaned_up = asyncio.Event()

        class Hang(LLMProvider):
            async def complete(self, messages, **kwargs):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaned_up.set()

        first = echo_agent("first")
        graph = WorkflowGraph([first, Agent("hang", Hang())], [
            {"id": "first", "agent": "first"},
            {"id": "hang", "agent": "hang", "depends_on": ["first"]},
        ])
        checkpoint = tmp_path / "run.json"
        task = asyncio.create_task(graph.arun("go", checkpoint=checkpoint))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned_up.is_set()
        saved = json.loads(checkpoint.read_text())
        assert saved["nodes"]["first"]["status"] == "completed"
        assert saved["nodes"]["hang"]["status"] == "pending"
        recovered = WorkflowGraph([first, echo_agent("hang")], graph.nodes)
        assert (await recovered.arun("go", checkpoint=checkpoint, resume=True)).ok
        assert len(first.provider.calls) == 1

    asyncio.run(scenario())


def test_checkpoint_replace_failure_preserves_previous_file(tmp_path, monkeypatch):
    import aetheragents.core.workflow as module

    graph = WorkflowGraph([echo_agent("a")], [WorkflowNode(id="a", agent="a")])
    target = tmp_path / "run.json"
    graph.run("go", checkpoint=target)
    previous = target.read_bytes()

    def fail_replace(source, destination):
        raise OSError("disk failed")

    monkeypatch.setattr(module.os, "replace", fail_replace)
    with pytest.raises(OSError, match="disk failed"):
        graph.run("new", checkpoint=target)
    assert target.read_bytes() == previous
    assert list(tmp_path.iterdir()) == [target]


def test_sync_entry_point_rejects_active_event_loop():
    graph = WorkflowGraph([echo_agent("a")], [{"id": "a", "agent": "a"}])

    async def scenario():
        with pytest.raises(RuntimeError, match="await arun"):
            graph.run("go")

    asyncio.run(scenario())
