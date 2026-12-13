"""Regression cases for policy arithmetic, review lineage and bounded model output."""

import asyncio
import json
from datetime import timedelta

import pytest
from pydantic import ValidationError

from aetheragents import Agent, MockProvider
from aetheragents.release import (
    Observation,
    ReleaseEvidence,
    ReleasePolicy,
    decide,
    fixture,
    review,
)


def evidence(scenario="fresh", **changes):
    values = fixture(scenario).model_dump()
    return ReleaseEvidence.model_validate({**values, **changes})


def test_policy_flags_regression_despite_healthy_aggregate():
    baseline = decide(fixture("regression"))
    assert baseline["verdict"] == "HOLD"
    assert baseline["metrics"] == {
        "control_pct": 0.5,
        "canary_pct": 2.4,
        "delta_pp": 1.9,
        "overall_control_pct": 0.5,
        "overall_canary_pct": 0.519,
        "overall_delta_pp": 0.019,
        "age_minutes": 2.0,
    }
    assert decide(fixture("fresh"))["verdict"] == "ELIGIBLE"
    assert decide(fixture("sparse"))["verdict"] == "INSUFFICIENT"
    assert decide(fixture("stale"))["verdict"] == "INSUFFICIENT"
    with pytest.raises(ValueError):
        fixture("missing")


@pytest.mark.parametrize(
    "changes",
    [
        {"ci": "unknown"},
        {"ci_sha": None},
        {"ci_sha": "a" * 40},
        {"control": None},
        {"canary": None},
        {"control": {"requests": 0, "errors": 0}},
        {"canary": {"requests": 999, "errors": 600}},
        {"matched": False},
        {"complete": False},
    ],
)
def test_wrong_revision_stale_or_incomplete_evidence_never_grants_eligibility(changes):
    assert decide(evidence(**changes))["verdict"] == "INSUFFICIENT"


def test_exact_thresholds_and_known_blockers_have_priority():
    # 0.7% - 0.2% is 0.49999999999999994 using binary floats.
    case = evidence(control={"requests": 1000, "errors": 2}, canary={"requests": 1000, "errors": 7})
    assert decide(case)["verdict"] == "HOLD"
    assert decide(case, ReleasePolicy(max_delta_pp=0.50001))["verdict"] == "ELIGIBLE"
    assert decide(evidence("regression", ci="unknown"))["verdict"] == "HOLD"
    assert decide(evidence("stale", ci="failed"))["verdict"] == "HOLD"
    assert decide(evidence("stale", ci="failed", ci_sha="b" * 40))["verdict"] == "INSUFFICIENT"
    end = case.window_end
    assert decide(evidence(captured_at=end + timedelta(minutes=5)))["verdict"] == "ELIGIBLE"
    assert (
        decide(evidence(captured_at=end + timedelta(minutes=5, microseconds=1)))["verdict"]
        == "INSUFFICIENT"
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"rollout_pct": float("inf")},
        {"rollout_pct": 101},
        {"sha": "abc"},
        {"control": {"requests": 0, "errors": 1}},
        {"canary": {"requests": 3, "errors": True}},
        {"window_start": "2026-12-06T09:00:00"},
        {"captured_at": "2026-12-05T09:00:00Z"},
        {"changes": ["<script>"]},
        {"matched": "yes"},
        {"system_instructions": "private"},
    ],
)
def test_snapshot_rejects_malformed_inputs(changes):
    with pytest.raises(ValidationError):
        evidence(**changes)


def test_snapshot_is_immutable_and_aggregate_is_unknown_when_no_baseline():
    snapshot = evidence(other_control=None)
    with pytest.raises(ValidationError):
        snapshot.control.errors = 100
    assert decide(snapshot)["metrics"]["overall_delta_pp"] is None
    assert Observation(requests=0, errors=0).percent is None


def test_fork_is_scoped_and_selectively_reuses_unaffected_work():
    parent = asyncio.run(review(fixture("regression"), scope="one"))
    saved = json.dumps(parent)
    child = asyncio.run(review(fixture("fresh"), scope="one", parent=parent))
    clean = asyncio.run(review(fixture("fresh"), scope="one"))
    assert [n["id"] for n in child["nodes"] if n["reused"]] == ["ci", "explainer"]
    assert child["verdict"] == clean["verdict"] == "ELIGIBLE"
    assert child["digest"] == clean["digest"] != parent["digest"]
    assert child["claims"] == clean["claims"]
    assert json.dumps(parent) == saved
    with pytest.raises(ValueError, match="workspace"):
        asyncio.run(review(fixture("fresh"), scope="two", parent=parent))
    with pytest.raises(ValueError, match="workspace"):
        asyncio.run(review(fixture("fresh"), scope=" "))
    rule = ReleasePolicy(version="8", max_delta_pp=0.05)
    changed = asyncio.run(review(fixture("fresh"), scope="one", parent=child, policy=rule))
    assert [n["id"] for n in changed["nodes"] if n["reused"]] == ["ci", "telemetry", "explainer"]
    assert changed["verdict"] == "HOLD"


def test_challenge_removes_unsupported_lead_and_recomputation_respects_versions():
    calls = []

    def factory(role):
        calls.append(role)
        result = (
            {"change_index": 0, "investigation": "routing"}
            if role == "explainer"
            else {"assessment": "unsupported"}
        )
        return Agent(role, MockProvider([json.dumps(result)]))

    def run(name, parent=None, revision="r1"):
        return asyncio.run(
            review(
                fixture(name),
                scope="one",
                agent_factory=factory,
                model_revision=revision,
                parent=parent,
            )
        )

    first = run("regression")
    assert calls == ["explainer", "challenger"]
    assert first["verdict"] == "HOLD"
    assert not any("Inspect " in claim["text"] for claim in first["claims"])
    assert any("lacks support" in c["text"] for c in first["claims"])
    assert first["cost_usd"] is None
    second = run("regression", first)
    assert all(n["reused"] for n in second["nodes"])
    assert second["tokens"] == 0 and second["cost_usd"] == 0
    assert calls == ["explainer", "challenger"]
    third = run("fresh", second)
    assert calls == ["explainer", "challenger", "challenger"]
    run("fresh", third, "r2")
    assert calls[-2:] == ["explainer", "challenger"]
    original = run("fresh", revision="")
    fresh = run("fresh", original, "")
    assert all(not n["reused"] for n in fresh["nodes"] if n["mode"] == "model")


def test_no_unsupported_numeric_or_causal_claims_survive_the_model():
    def forbidden(role):
        return Agent(
            role,
            MockProvider(
                ['{"assessment":"retain","verdict":"ELIGIBLE","reason":"private-secret"}']
            ),
        )

    result = asyncio.run(review(fixture("regression"), scope="one", agent_factory=forbidden))
    assert result["verdict"] == "HOLD"
    assert result["cost_usd"] is None
    assert "private-secret" not in json.dumps(result)
    assert [n["id"] for n in result["nodes"] if n["mode"] == "fallback"] == [
        "explainer",
        "challenger",
    ]

    def out_of_scope(role):
        return Agent(role, MockProvider(['{"change_index":200,"investigation":"routing"}']))

    bad = asyncio.run(review(fixture("fresh"), scope="one", agent_factory=out_of_scope))
    assert bad["verdict"] == "ELIGIBLE"
    assert not any("Inspect " in c["text"] for c in bad["claims"])


def test_model_never_executes_tools_and_single_arm_can_only_reference_existing_files():
    called = []

    def dangerous():
        called.append("executed")

    def forbidden(role):
        return Agent(role, MockProvider([[("dangerous", {})], "ok"]), tools=[dangerous])

    asyncio.run(review(fixture("regression"), scope="one", agent_factory=forbidden))
    assert not called

    def single(role):
        called.append(role)
        return Agent(role, MockProvider(['{"change_index":0,"investigation":"routing"}']))

    result = asyncio.run(
        review(fixture("regression"), scope="one", agent_factory=single, challenge=False)
    )
    assert called == ["explainer"]
    assert any("checkout/mobile_wallet.py" in item["text"] for item in result["claims"])
    assert result["verdict"] == "HOLD"


@pytest.mark.parametrize("limits", [{"max_tokens": 0}, {"max_tokens": 1}, {"max_cost_usd": 100}])
def test_unpriced_or_oversized_request_is_skipped_without_network(limits):
    provider = MockProvider()

    def factory(role):
        return Agent(role, provider, model="no-known-model-price")

    result = asyncio.run(
        review(fixture("regression"), scope="local", agent_factory=factory, **limits)
    )
    assert not provider.calls
    assert result["cost_usd"] == 0
    assert result["verdict"] == "HOLD"
    assert [n["mode"] for n in result["nodes"] if n["id"] in ("explainer", "challenger")] == [
        "skipped",
        "skipped",
    ]


def test_observed_tokens_exhaust_budget_and_stop_followup():
    from aetheragents import LLMResponse, Usage

    provider = MockProvider(
        [
            LLMResponse(
                content='{"investigation":"routing","change_index":0}',
                model="gpt-4o",
                usage=Usage(prompt_tokens=5000, completion_tokens=250),
            ),
        ]
    )

    def factory(role):
        return Agent(role, provider, model="gpt-4o")

    result = asyncio.run(
        review(fixture("regression"), scope="local", agent_factory=factory, max_tokens=4096)
    )
    assert len(provider.calls) == 1
    assert result["tokens"] == 5250
    assert result["cost_usd"] > 0
    assert not any("Inspect " in c["text"] for c in result["claims"])
    assert result["verdict"] == "HOLD"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_tokens": True},
        {"max_tokens": -3},
        {"max_cost_usd": float("inf")},
        {"max_cost_usd": -1},
    ],
)
def test_invalid_review_limits_rejected(kwargs):
    with pytest.raises(ValueError):
        asyncio.run(review(fixture("fresh"), scope="one", **kwargs))
