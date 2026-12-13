"""Regressions for bounded execution, cleanup, and side-effect-free validation."""

import asyncio

import pytest

from aetheragents import (
    Agent,
    Blackboard,
    LLMProvider,
    LLMResponse,
    MockProvider,
    OrchestrationError,
    Orchestrator,
    ProviderError,
)


async def run_pattern(team, pattern, names, *, max_concurrency=None):
    if pattern == "parallel":
        return await team.parallel("task", names, max_concurrency=max_concurrency)
    if pattern == "map_reduce":
        return await team.map_reduce(
            "task", names, "final", max_concurrency=max_concurrency
        )
    return await team.consensus(
        "task", names, judge="final", max_concurrency=max_concurrency
    )


@pytest.mark.parametrize("pattern", ["parallel", "map_reduce", "consensus"])
def test_bounded_patterns_keep_input_order_and_wait_for_workers(pattern):
    async def scenario():
        active = 0
        peak = 0
        started = []

        class Worker(LLMProvider):
            def __init__(self, name):
                self.name = name

            async def complete(self, messages, **kwargs):
                nonlocal active, peak
                started.append(self.name)
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                active -= 1
                return LLMResponse(content=self.name)

        class Final(LLMProvider):
            async def complete(self, messages, **kwargs):
                assert active == 0
                assert len(started) == 5
                return LLMResponse(content="PICK: a")

        names = ["a", "b", "c", "d", "e"]
        team = Orchestrator(
            [Agent(name, Worker(name)) for name in names] + [Agent("final", Final())]
        )
        result = await run_pattern(team, pattern, names, max_concurrency=2)
        assert peak == 2
        assert active == 0
        if pattern == "parallel":
            assert list(result) == names
        elif pattern == "map_reduce":
            assert list(result["workers"]) == names
        else:
            assert list(result.results) == names

    asyncio.run(scenario())


@pytest.mark.parametrize("pattern", ["parallel", "map_reduce", "consensus"])
def test_failed_worker_cancels_peers_and_never_starts_queued_work(pattern):
    async def scenario():
        peer_started = asyncio.Event()
        peer_cleaned = asyncio.Event()

        class Fails(LLMProvider):
            async def complete(self, messages, **kwargs):
                await asyncio.wait_for(peer_started.wait(), 2)
                raise ProviderError("worker failed")

        class Hangs(LLMProvider):
            async def complete(self, messages, **kwargs):
                peer_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    # Prove cleanup was awaited, not merely scheduled.
                    await asyncio.sleep(0)
                    peer_cleaned.set()

        queued = Agent("queued", MockProvider(["must not run"]))
        final = Agent("final", MockProvider(["must not run"]))
        team = Orchestrator([Agent("fails", Fails()), Agent("hangs", Hangs()), queued, final])
        with pytest.raises(ProviderError, match="worker failed"):
            await run_pattern(team, pattern, ["fails", "hangs", "queued"], max_concurrency=2)
        assert peer_cleaned.is_set()
        assert queued.provider.calls == []
        assert final.provider.calls == []

    asyncio.run(scenario())


def test_parent_cancellation_drains_parallel_workers():
    async def scenario():
        started = asyncio.Event()
        cleaned = []

        class Hangs(LLMProvider):
            async def complete(self, messages, **kwargs):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0)
                    cleaned.append(True)

        team = Orchestrator([Agent("a", Hangs()), Agent("b", Hangs())])
        task = asyncio.create_task(team.parallel("task"))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned == [True, True]

    asyncio.run(scenario())


@pytest.mark.parametrize("pattern", ["parallel", "map_reduce", "consensus"])
@pytest.mark.parametrize("limit", [0, -1, 2.5, True])
def test_invalid_concurrency_is_rejected_before_model_calls(pattern, limit):
    worker = Agent("a", MockProvider(["unused"]))
    final = Agent("final", MockProvider(["unused"]))
    with pytest.raises(OrchestrationError, match="max_concurrency"):
        asyncio.run(run_pattern(Orchestrator([worker, final]), pattern, ["a"], max_concurrency=limit))
    assert worker.provider.calls == final.provider.calls == []


@pytest.mark.parametrize("pattern", ["parallel", "map_reduce", "consensus"])
def test_duplicate_concurrent_names_are_rejected_before_model_calls(pattern):
    worker = Agent("a", MockProvider(["unused"]))
    final = Agent("final", MockProvider(["unused"]))
    with pytest.raises(OrchestrationError, match="unique"):
        asyncio.run(run_pattern(Orchestrator([worker, final]), pattern, ["a", "a"]))
    assert worker.provider.calls == final.provider.calls == []


def test_bad_judge_and_reducer_template_are_rejected_before_workers_run():
    worker = Agent("a", MockProvider(["unused"]))
    team = Orchestrator([worker])
    with pytest.raises(OrchestrationError, match="Unknown judge"):
        asyncio.run(team.consensus("task", judge="missing"))
    with pytest.raises(OrchestrationError, match="Invalid reducer_prompt"):
        asyncio.run(team.map_reduce("task", ["a"], "a", reducer_prompt="{unknown}"))
    assert worker.provider.calls == []


@pytest.mark.parametrize("late_step", [
    {"agent": "missing"},
    {"agent": "a", "save_as": "bad key"},
    {"agent": "a", "when": "bad key"},
    {"agent": "a", "equals": "missing condition"},
])
def test_workflow_validates_every_step_before_side_effects(late_step):
    worker = Agent("a", MockProvider(["unused"]))
    board = Blackboard()
    board.put("existing", "keep")
    with pytest.raises(OrchestrationError):
        asyncio.run(Orchestrator([worker]).workflow(
            "task", [{"agent": "a", "save_as": "output"}, late_step], blackboard=board
        ))
    assert worker.provider.calls == []
    assert board.snapshot() == {"existing": "keep"}


@pytest.mark.parametrize("budget", [-1, float("inf"), float("-inf"), float("nan")])
def test_workflow_rejects_nonfinite_or_negative_budgets(budget):
    worker = Agent("a", MockProvider(["unused"]))
    with pytest.raises(OrchestrationError, match="finite"):
        asyncio.run(Orchestrator([worker]).workflow(
            "task", [{"agent": "a"}], max_cost_usd=budget
        ))
    assert worker.provider.calls == []


def test_blackboard_expansion_does_not_reinterpret_model_output():
    board = Blackboard()
    board.put("first", "literal {second}")
    board.put("second", "expanded")
    worker = Agent("a", MockProvider(handler=lambda messages: messages[-1].content))
    result = asyncio.run(Orchestrator([worker]).workflow(
        "task", [{"agent": "a", "prompt": "{first} / {second} / {missing}"}], blackboard=board
    ))
    assert result.output == "literal {second} / expanded / {missing}"
