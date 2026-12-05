"""Per-completion prices remain accurate across models, retries and persistence."""

import asyncio
import json
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from aetheragents import (
    Agent,
    AgentResult,
    BudgetExceeded,
    MockProvider,
    Usage,
    register_model_cost,
)
from aetheragents.core.agent import CompletionUsage
from aetheragents.costs import estimate_cost
from aetheragents.llm.base import LLMProvider, LLMResponse


def mixed_agent(*, budget=None, expensive_first=True):
    register_model_cost("accounting-expensive", 10.0, 20.0)
    register_model_cost("accounting-cheap", 1.0, 2.0)
    first_model, second_model = "accounting-expensive", "accounting-cheap"
    if not expensive_first:
        first_model, second_model = second_model, first_model

    def ping() -> str:
        return "pong"

    from aetheragents import ToolCall

    provider = MockProvider([
        LLMResponse(model=first_model, tool_calls=[ToolCall(id="call", name="ping")],
                    usage=Usage(prompt_tokens=1_000_000, completion_tokens=1_000_000)),
        LLMResponse(model=second_model, content="done",
                    usage=Usage(prompt_tokens=1_000_000, completion_tokens=1_000_000)),
    ])
    return Agent("mixed", provider, tools=[ping], max_cost_usd=budget)


def test_cost_sums_each_model_instead_of_repricing_all_tokens():
    result = mixed_agent().run("go")
    assert result.cost_usd == 33.0
    assert result.model == "accounting-cheap"
    assert [item.cost_usd for item in result.completions] == [30.0, 3.0]
    assert [item.model for item in result.completions] == ["accounting-expensive", "accounting-cheap"]
    assert result.usage.total_tokens == 4_000_000
    assert result.usage.prompt_tokens == 2_000_000


def test_cheaper_final_model_cannot_hide_prior_spend_from_budget():
    # The first call costs $30 and the second $3. Repricing all tokens at the
    # final cheap rate incorrectly yielded $6, below the $32 budget.
    agent = mixed_agent(budget=32)
    with pytest.raises(BudgetExceeded) as caught:
        agent.run("go")
    assert caught.value.spent == 33
    assert len(agent.provider.calls) == 2


def test_expensive_final_model_does_not_overcharge_previous_calls():
    result = mixed_agent(budget=40, expensive_first=False).run("go")
    assert result.cost_usd == 33


def test_price_snapshot_survives_rate_updates_and_json_roundtrip():
    result = mixed_agent().run("go")
    restored = AgentResult.model_validate_json(result.model_dump_json())
    register_model_cost("accounting-expensive", 100.0, 200.0)
    register_model_cost("accounting-cheap", 100.0, 200.0)
    assert restored.cost_usd == result.cost_usd == 33
    assert restored.completions[0].cost_usd == 30


def test_each_completion_captures_rate_at_completion_time():
    register_model_cost("accounting-variable", 1.0, 0.0)

    def update_rate() -> str:
        register_model_cost("accounting-variable", 10.0, 0.0)
        return "updated"

    from aetheragents import ToolCall

    provider = MockProvider([
        LLMResponse(model="accounting-variable", tool_calls=[ToolCall(id="1", name="update_rate")],
                    usage=Usage(prompt_tokens=1_000_000)),
        LLMResponse(model="accounting-variable", content="done", usage=Usage(prompt_tokens=1_000_000)),
    ])
    result = Agent("a", provider, tools=[update_rate]).run("go")
    assert result.cost_usd == 11
    assert [item.cost_usd for item in result.completions] == [1, 10]


def test_unknown_cost_remains_unknown_even_when_prices_are_registered_later():
    name = "accounting-new-model-" + UUID(int=123).hex
    result = Agent("a", MockProvider(["done"], model=name)).run("go")
    assert result.cost_usd is None
    register_model_cost(name, 1.0, 1.0)
    assert result.cost_usd is None


def test_unknown_final_model_does_not_erase_known_budget_spend():
    register_model_cost("accounting-known", 10.0, 0.0)
    from aetheragents import ToolCall

    def ping() -> str:
        return "pong"

    provider = MockProvider([
        LLMResponse(model="accounting-known", usage=Usage(prompt_tokens=1_000_000),
                    tool_calls=[ToolCall(id="one", name="ping")]),
        LLMResponse(model="unpriced-accounting-model", usage=Usage(prompt_tokens=1_000_000),
                    tool_calls=[ToolCall(id="two", name="ping")]),
        LLMResponse(model="accounting-known", usage=Usage(prompt_tokens=1_000_000), content="done"),
    ])
    with pytest.raises(BudgetExceeded) as caught:
        Agent("a", provider, tools=[ping], max_cost_usd=15).run("go")
    assert caught.value.spent == 20


def test_missing_model_does_not_inherit_previous_response_model():
    register_model_cost("accounting-known", 1.0, 0.0)

    class Output(BaseModel):
        answer: int

    class MissingModel(LLMProvider):
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, **kwargs):
            self.calls += 1
            return LLMResponse(
                model="accounting-known" if self.calls == 1 else None,
                content="bad JSON" if self.calls == 1 else '{"answer": 42}',
                usage=Usage(prompt_tokens=1_000_000),
            )

    result = Agent("a", MissingModel()).run("go", response_model=Output)
    assert result.model is None
    assert result.cost_usd is None
    assert [item.cost_usd for item in result.completions] == [1.0, None]


def test_requested_model_is_used_when_provider_omits_model():
    register_model_cost("accounting-requested", 2.0, 0.0)

    class NoModel(LLMProvider):
        async def complete(self, messages, **kwargs):
            return LLMResponse(content="done", usage=Usage(prompt_tokens=1_000_000))

    result = Agent("a", NoModel(), model="accounting-requested").run("go")
    assert result.cost_usd == 2
    assert result.completions[0].model == result.model == "accounting-requested"


def test_legacy_results_without_completion_records_remain_supported():
    result = AgentResult(agent="legacy", output="done", model="gpt-4o",
                         usage=Usage(prompt_tokens=1_000_000))
    assert result.completions == []
    assert result.cost_usd == 2.5
    assert result.duration_s is None


def test_usage_snapshot_is_detached_from_provider_response():
    response = LLMResponse(content="done", usage=Usage(prompt_tokens=8))
    result = Agent("a", MockProvider([response])).run("go")
    response.usage.prompt_tokens = 800
    assert result.completions[0].usage.prompt_tokens == 8
    assert result.usage.prompt_tokens == 8


def test_run_metadata_and_completions_are_in_trace(tmp_path):
    agent = mixed_agent()
    result = agent.run("go")
    UUID(result.run_id)
    assert result.duration_s is not None and result.duration_s >= 0
    path = result.export_trace(tmp_path / "trace.json")
    trace = json.loads(path.read_text())
    assert trace["run_id"] == result.run_id
    assert trace["duration_s"] == result.duration_s
    assert trace["completions"][0]["cost_usd"] == 30
    assert Agent("a", MockProvider(["done"])).run("go").run_id != result.run_id


@pytest.mark.parametrize("budget", [-1, float("nan"), float("inf"), -float("inf"), True, "1"])
def test_invalid_budget_rejected_before_calls_or_input_guardrails(budget):
    provider = MockProvider(["unused"])
    with pytest.raises(ValueError, match="max_cost_usd"):
        Agent("a", provider, max_cost_usd=budget)
    guarded = []
    agent = Agent("a", provider, input_guardrails=[lambda text: guarded.append(text) or text])
    with pytest.raises(ValueError, match="max_cost_usd"):
        agent.run("go", max_cost_usd=budget)
    assert guarded == provider.calls == []


@pytest.mark.parametrize("rate", [-1, float("nan"), float("inf"), -float("inf"), True, "2"])
def test_invalid_prices_do_not_replace_registered_rates(rate):
    register_model_cost("accounting-validation", 1.0, 2.0)
    for input_rate, output_rate in [(rate, 2.0), (1.0, rate)]:
        with pytest.raises(ValueError, match="finite"):
            register_model_cost("accounting-validation", input_rate, output_rate)
    assert estimate_cost("accounting-validation", Usage(prompt_tokens=1_000_000)) == 1.0


@pytest.mark.parametrize("prefix", ["", " ", "litellm:", "openai/", None])
def test_empty_model_price_prefix_rejected(prefix):
    with pytest.raises(ValueError, match="model_prefix"):
        register_model_cost(prefix, 1.0, 2.0)


def test_registration_and_lookup_normalize_nested_prefixes():
    register_model_cost("  litellm:openai/accounting-nested  ", 3.0, 0.0)
    usage = Usage(prompt_tokens=1_000_000)
    assert estimate_cost("openai/litellm:accounting-nested-version", usage) == 3.0


def test_usage_fills_missing_totals_and_preserves_extra_reported_tokens():
    assert Usage(prompt_tokens=2, completion_tokens=3).total_tokens == 5
    assert Usage(prompt_tokens=2, completion_tokens=3, total_tokens=0).total_tokens == 5
    assert Usage(prompt_tokens=2, completion_tokens=3, total_tokens=8).total_tokens == 8
    assert (Usage(prompt_tokens=2) + Usage(completion_tokens=3)).total_tokens == 5


@pytest.mark.parametrize("field", ["prompt_tokens", "completion_tokens", "total_tokens"])
def test_negative_usage_rejected(field):
    with pytest.raises(ValidationError):
        Usage(**{field: -1})


def test_completion_cost_is_nonnegative_and_finite():
    for cost in (-1, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            CompletionUsage(cost_usd=cost)


def test_async_entrypoint_collects_accounting_identically():
    assert asyncio.run(mixed_agent().arun("go")).cost_usd == 33
