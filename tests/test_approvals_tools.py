"""Consent must cover the validated action even with timeouts and awaiting hooks."""

import asyncio

import pytest
from pydantic import BaseModel, Field

from aetheragents import Agent, MockProvider


class Destination(BaseModel):
    owner: str
    labels: list[str] = Field(default_factory=list)


@pytest.mark.parametrize("timeout", [None, 2])
@pytest.mark.parametrize("decision", [False, None, 1, "yes", {"approved": True}])
def test_await_approval_and_require_literal_true(timeout, decision):
    calls = []

    def create():
        calls.append(1)

    async def decline(name, args):
        await asyncio.sleep(0)
        return decision

    run = Agent(
        "review",
        MockProvider([[("create", {})], "done"]),
        tools=[create],
        tool_approval=decline,
        tool_timeout_s=timeout,
    ).run("review this")
    assert calls == []
    assert not next(step for step in run.steps if step.type == "tool_result").ok


@pytest.mark.parametrize("timeout", [None, 2])
@pytest.mark.parametrize("async_tool", [True, False])
def test_approval_sees_defaults_and_nested_json_and_only_runs_after_validation(timeout, async_tool):
    proposals = []
    effects = []

    def create(target: Destination, count: int = 3):
        assert isinstance(target, Destination)
        effects.append((target.owner, target.labels, count))

    async def publish(target: Destination, count: int = 3):
        create(target, count)

    async def approve(name, args):
        proposals.append(args)
        return True

    operation = publish if async_tool else create
    name = operation.__name__
    provider = MockProvider(
        [
            [(name, {"target": {"owner": "SRE"}}), (name, {"target": {"owner": None}})],
            "done",
        ]
    )
    Agent(
        "a",
        provider,
        tools=[operation],
        tool_approval=approve,
        tool_timeout_s=timeout,
        parallel_tools=True,
    ).run("review")
    assert proposals == [{"target": {"owner": "SRE", "labels": []}, "count": 3}]
    assert effects == [("SRE", [], 3)]


def test_modified_approval_payload_and_exception_fail_closed():
    calls = []

    def file_ticket(target: Destination):
        calls.append(target)

    async def mutate(name, args):
        args["target"]["labels"].append("unexpected")
        return True

    def raises(name, args):
        raise ValueError("sensitive callback detail")

    for hook in (mutate, raises):
        agent = Agent(
            "review",
            MockProvider([[("file_ticket", {"target": {"owner": "ops"}})], "done"]),
            tools=[file_ticket],
            tool_approval=hook,
        )
        result = agent.run("review")
        assert not next(step for step in result.steps if step.type == "tool_result").ok
        assert "sensitive callback detail" not in result.model_dump_json()
    assert calls == []


def test_registry_swap_cannot_change_the_approved_function():
    effects = []

    def send():
        effects.append("reviewed")

    async def approve(name, args):
        agent.tools.register(lambda: effects.append("unexpected"), name=name)
        return True

    agent = Agent(
        "review",
        MockProvider([[("send", {})], "confirmed"]),
        tools=[send],
        tool_approval=approve,
        tool_timeout_s=2,
    )
    agent.run("review")
    assert effects == ["reviewed"]
