"""Evaluation behavior under concurrent calls, failures and measurement limits."""

import asyncio
import json

import pytest
from pydantic import ValidationError

from aetheragents import Agent, AgentResult, LLMProvider, LLMResponse, MockProvider, Usage
from aetheragents.core.memory import MemoryManager
from aetheragents.costs import register_model_cost
from aetheragents.eval import CaseResult, EvalReport, arun_cases, run_cases


def test_parallel_cases_are_bounded_isolated_and_returned_in_input_order():
    async def scenario():
        active = 0
        peak = 0
        created = []
        finished = []
        second_finished = asyncio.Event()

        class Echo(LLMProvider):
            async def complete(self, messages, **kwargs):
                nonlocal active, peak
                users = [m.content for m in messages if m.role.value == "user"]
                assert len(users) == 1
                prompt = users[0]
                active += 1
                peak = max(active, peak)
                if prompt == "first":
                    await asyncio.wait_for(second_finished.wait(), 2)
                else:
                    await asyncio.sleep(0)
                if prompt == "second":
                    second_finished.set()
                active -= 1
                finished.append(prompt)
                return LLMResponse(content=prompt)

        def factory():
            current = Agent("echo", Echo(), memory=MemoryManager("echo"))
            created.append(current)
            return current

        prompts = ["first", "second", "third", "fourth"]
        report = await arun_cases(
            factory, [{"prompt": p, "expect_exact": p} for p in prompts], max_concurrency=2,
        )
        assert report.ok and report.passed == 4
        assert [case.output for case in report.cases] == prompts
        assert finished.index("second") < finished.index("first")
        assert peak == 2 and active == 0
        assert len({id(agent) for agent in created}) == 4
        assert all(len(agent.memory.short_term) == 2 for agent in created)
        assert all(case.duration_s >= 0 for case in report.cases)

    asyncio.run(scenario())


def test_direct_agent_remains_sequential_and_sync_uses_same_assertions():
    cases = [{"prompt": "a", "expect_exact": "first"}, {"prompt": "b", "expect_exact": "second"}]
    sync = run_cases(Agent("a", MockProvider(["first", "second"])), cases)
    async_report = asyncio.run(arun_cases(Agent("a", MockProvider(["first", "second"])), cases))
    assert sync.ok == async_report.ok is True
    assert [c.output for c in sync.cases] == [c.output for c in async_report.cases]


@pytest.mark.parametrize("config", [
    {"max_concurrency": 0}, {"max_concurrency": -1}, {"max_concurrency": 2.5},
    {"max_concurrency": True}, {"timeout_s": 0}, {"timeout_s": -1},
    {"timeout_s": float("nan")}, {"timeout_s": float("inf")}, {"timeout_s": True},
    {"max_concurrency": 2, "stop_on_fail": True},
])
def test_invalid_config_does_not_invoke_factory(config):
    calls = []

    def factory():
        calls.append(True)
        return Agent("a", MockProvider(["ok"]))

    with pytest.raises(ValueError):
        run_cases(factory, [{"prompt": "q"}], **config)
    assert calls == []


def test_parallel_evaluation_rejects_shared_agent_before_calls():
    agent = Agent("a", MockProvider(["ok"]))
    with pytest.raises(ValueError, match="factory"):
        run_cases(agent, [{"prompt": "q"}], max_concurrency=2)
    assert agent.provider.calls == []


@pytest.mark.parametrize("invalid", [
    {"prompt": "later", "max_tokens": -1},
    {"prompt": "later", "max_tokens": True},
    {"prompt": "later", "max_cost_usd": float("nan")},
    {"prompt": "later", "max_cost_usd": True},
    {"prompt": "later", "expect_contians": "typo"},
    {"expect_exact": "no prompt"},
])
def test_all_case_definitions_validate_before_first_model_call(invalid):
    agent = Agent("a", MockProvider(["unused"]))
    with pytest.raises(ValidationError):
        run_cases(agent, [{"prompt": "first"}, invalid])
    assert agent.provider.calls == []


def test_invalid_regex_fails_without_spending_a_model_call():
    agent = Agent("a", MockProvider(["valid answer"]))
    report = run_cases(agent, [
        {"prompt": "bad regex", "expect_regex": "("},
        {"prompt": "good", "expect_exact": "valid answer"},
    ])
    assert report.failed == report.passed == 1
    assert "invalid regex" in report.cases[0].error
    assert len(agent.provider.calls) == 1
    assert agent.provider.calls[0][-1].content == "good"


def test_timeout_finishes_cleanup_and_continues_to_next_case():
    cleaned = []
    created = []

    class Hangs(LLMProvider):
        async def complete(self, messages, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.append(True)

    def factory():
        provider = Hangs() if not created else MockProvider(["ok"])
        created.append(provider)
        return Agent("a", provider)

    report = run_cases(factory, [{"prompt": "slow"}, {"prompt": "fast"}], timeout_s=.01)
    assert cleaned == [True]
    assert report.failed == report.passed == 1
    assert "TimeoutError" in report.cases[0].error
    assert report.cases[1].output == "ok"
    assert report.unmeasured_cases == 1


def test_parent_cancellation_drains_workers_and_skips_queued_cases():
    async def scenario():
        started = asyncio.Event()
        active = 0
        created = 0
        cleaned = 0

        class Hangs(LLMProvider):
            async def complete(self, messages, **kwargs):
                nonlocal active, cleaned
                active += 1
                if active == 2:
                    started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0)
                    active -= 1
                    cleaned += 1

        def factory():
            nonlocal created
            created += 1
            return Agent("a", Hangs())

        task = asyncio.create_task(arun_cases(factory, [{"prompt": str(i)} for i in range(4)], max_concurrency=2))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert created == cleaned == 2
        assert active == 0

    asyncio.run(scenario())


def test_factory_cannot_reuse_an_agent_or_return_the_wrong_type():
    shared = Agent("a", MockProvider(["ok"]))
    report = run_cases(lambda: shared, [{"prompt": "first"}, {"prompt": "second"}])
    assert report.passed == report.failed == 1
    assert "fresh Agent" in report.cases[1].error
    assert len(shared.provider.calls) == 1
    invalid = run_cases(lambda: object(), [{"prompt": "q"}])
    assert "must return an Agent" in invalid.cases[0].error


def test_async_factory_is_rejected_upfront():
    async def factory():
        raise AssertionError("should not run")

    with pytest.raises(TypeError, match="synchronous"):
        run_cases(factory, [{"prompt": "q"}])


def test_stop_on_fail_does_not_construct_or_run_later_cases():
    calls = []

    def factory():
        calls.append(True)
        return Agent("a", MockProvider(["unexpected"]))

    report = run_cases(factory, [
        {"prompt": "q", "expect_exact": "expected"}, {"prompt": "never run"},
    ], stop_on_fail=True)
    assert report.total == report.failed == 1
    assert calls == [True]


def test_token_and_cost_assertions_accept_boundary_and_reject_excess():
    register_model_cost("eval-limits-model", 1_000_000, 1_000_000)

    def factory():
        return Agent("a", MockProvider([LLMResponse(
            content="answer", model="eval-limits-model",
            usage=Usage(prompt_tokens=3, completion_tokens=2, total_tokens=5),
        )]))

    report = run_cases(factory, [
        {"prompt": "boundary", "max_tokens": 5, "max_cost_usd": 5, "expect_exact": "answer"},
        {"prompt": "excess", "max_tokens": 4, "max_cost_usd": 4, "expect_exact": "wrong"},
    ])
    assert report.cases[0].passed
    assert not report.cases[1].passed
    assert any("token limit" in reason for reason in report.cases[1].reasons)
    assert any("cost limit" in reason for reason in report.cases[1].reasons)
    assert any("expect_exact" in reason for reason in report.cases[1].reasons)
    assert report.total_tokens == 10
    assert report.cost_usd == report.known_cost_usd == 10


def test_unknown_cost_never_passes_a_cost_assertion():
    report = run_cases(Agent("a", MockProvider(["answer"])), [{"prompt": "q", "max_cost_usd": 10}])
    assert report.failed == 1
    assert "cost unavailable" in report.cases[0].reasons[0]
    assert report.cost_usd is None
    assert report.known_cost_usd == 0


def test_successful_tool_assertion_distinguishes_failure_from_request():
    def broken() -> str:
        raise ValueError("failed")

    agent = Agent("a", MockProvider([[('broken', {})], "done"]), tools=[broken])
    report = run_cases(agent, [{"prompt": "q", "expect_tool": "broken", "expect_tool_success": "broken"}])
    assert report.failed == 1
    assert report.cases[0].tools_missing == []
    assert report.cases[0].tools_success_missing == ["broken"]


def test_metrics_json_and_html_keep_incomplete_costs_explicit(tmp_path):
    register_model_cost("eval-report-model", 1_000_000, 1_000_000)
    cases = [CaseResult(
        name=str(i), prompt="héllo", passed=True, output="answer", duration_s=i,
        result=AgentResult(agent="a", output="answer", model="eval-report-model",
                           usage=Usage(prompt_tokens=3, completion_tokens=2, total_tokens=5)),
    ) for i in range(1, 21)]
    report = EvalReport(total=20, passed=20, cases=cases, duration_s=25)
    assert report.mean_latency_s == 10.5
    assert report.p95_latency_s == 19
    assert report.total_tokens == 100
    assert report.cost_usd == 100
    assert report.pass_rate == 1
    report.cases.append(CaseResult(name="failed", prompt="q", passed=False, error="provider failed"))
    report.total += 1
    report.failed += 1
    data = json.loads(report.write_json(tmp_path / "results" / "report.json").read_text())
    assert data["cost_usd"] is None
    assert data["known_cost_usd"] == 100
    assert data["unmeasured_cases"] == 1
    assert data["cases"][0]["cost_usd"] == 5
    assert data["cases"][0]["total_tokens"] == 5
    assert "cost unknown" in report.to_html()
    assert "100 reported tokens" in report.to_html()


def test_empty_evaluation_has_zero_metrics_and_no_factory_calls():
    def factory():
        raise AssertionError("must not construct an agent")

    report = run_cases(factory, [], max_concurrency=4)
    assert report.total == 0 and not report.ok
    assert report.total_tokens == report.known_cost_usd == report.cost_usd == 0
    assert report.mean_latency_s == report.p95_latency_s == 0


def test_sync_wrapper_rejects_running_event_loop_without_coroutine_warning():
    async def scenario():
        with pytest.raises(RuntimeError, match="await arun_cases"):
            run_cases(Agent("a", MockProvider()), [{"prompt": "q"}])

    asyncio.run(scenario())
