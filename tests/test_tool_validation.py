"""Schemas and execution must agree before any tool side effects occur."""

import asyncio
from enum import Enum
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, Field

from aetheragents import Agent, MockProvider, ToolCache, ToolRegistry, make_tool


class Priority(str, Enum):
    LOW = "low"
    HIGH = "high"


class Request(BaseModel):
    labels: list[str]
    priority: Priority


def test_schema_preserves_nested_models_literals_and_constraints():
    def create(request: Request, mode: Literal["draft", "publish"], count: Annotated[int, Field(gt=0)] = 1):
        return request, mode, count

    schema = make_tool(create).parameters
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["request", "mode"]
    assert schema["properties"]["mode"]["enum"] == ["draft", "publish"]
    assert schema["properties"]["count"]["exclusiveMinimum"] == 0
    assert schema["properties"]["count"]["default"] == 1
    request_schema = schema["$defs"]["Request"]
    assert request_schema["properties"]["labels"]["items"] == {"type": "string"}
    assert schema["$defs"]["Priority"]["enum"] == ["low", "high"]


def test_nested_arguments_arrive_as_declared_python_types():
    captured = []

    def create(request: Request, priority: Priority, coordinates: tuple[int, int]):
        captured.append((request, priority, coordinates))
        return "created"

    registry = ToolRegistry([create])
    result = asyncio.run(registry.execute("create", {
        "request": {"labels": ["research"], "priority": "low"},
        "priority": "high", "coordinates": [3, 4],
    }))
    assert result.ok
    request, priority, coordinates = captured[0]
    assert isinstance(request, Request)
    assert request.priority is Priority.LOW
    assert priority is Priority.HIGH
    assert coordinates == (3, 4)


def test_required_nullable_parameter_is_not_optional():
    calls = []

    def save(value: str | None):
        calls.append(value)
        return "saved"

    wrapped = make_tool(save)
    assert wrapped.parameters["required"] == ["value"]
    registry = ToolRegistry([wrapped])
    missing = asyncio.run(registry.execute("save", {}))
    assert not missing.ok
    assert calls == []
    assert asyncio.run(registry.execute("save", {"value": None})).ok
    assert calls == [None]


@pytest.mark.parametrize("arguments", [
    {"count": "2"}, {"count": True}, {"count": 2.5}, {"count": 0},
    {"count": 2, "unexpected": "value"}, {}, {"count": float("nan")},
])
def test_invalid_arguments_never_invoke_the_tool(arguments):
    calls = []

    def write(count: Annotated[int, Field(gt=0)]):
        calls.append(count)
        return "written"

    result = asyncio.run(ToolRegistry([write]).execute("write", arguments))
    assert not result.ok
    assert result.error
    assert calls == []


def test_reserved_pydantic_and_private_parameter_names_keep_python_signature():
    def configure(model_config: str, _value: int):
        return f"{model_config}:{_value}"

    wrapped = make_tool(configure)
    assert set(wrapped.parameters["properties"]) == {"model_config", "_value"}
    registry = ToolRegistry([wrapped])
    assert asyncio.run(registry.execute("configure", {"model_config": "test", "_value": 3})).content == "test:3"
    assert not asyncio.run(registry.execute("configure", {"argument_0": "test", "_value": 3})).ok


def test_typed_kwargs_are_validated_and_passed_through():
    calls = []

    def total(**amounts: int):
        calls.append(amounts)
        return sum(amounts.values())

    wrapped = make_tool(total)
    assert wrapped.parameters["additionalProperties"] == {"type": "integer"}
    registry = ToolRegistry([wrapped])
    assert asyncio.run(registry.execute("total", {"a": 2, "b": 3})).content == "5"
    assert not asyncio.run(registry.execute("total", {"a": "2"})).ok
    assert calls == [{"a": 2, "b": 3}]


def test_async_callable_object_has_schema_and_is_awaited():
    class Fetch:
        async def __call__(self, url: str):
            return f"fetched {url}"

    wrapped = make_tool(Fetch())
    assert wrapped.is_async
    assert wrapped.name == "Fetch"
    assert asyncio.run(ToolRegistry([wrapped]).execute("Fetch", {"url": "example"})).content == "fetched example"


def test_cached_tools_retain_validation_and_default_normalization():
    calls = []

    def add(a: int, b: int = 2):
        calls.append((a, b))
        return a + b

    cache = ToolCache()
    registry = ToolRegistry([cache.wrap(add)])
    assert not asyncio.run(registry.execute("add", {"a": "3"})).ok
    assert asyncio.run(registry.execute("add", {"a": 3})).content == "5"
    assert asyncio.run(registry.execute("add", {"a": 3, "b": 2})).content == "5"
    assert calls == [(3, 2)]
    assert (cache.hits, cache.misses) == (1, 1)


@pytest.mark.parametrize("timeout", [None, 1.0])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_agent_tool_validation_applies_with_and_without_timeout(timeout, asynchronous):
    calls = []

    def write(value: int):
        calls.append(value)
        return "written"

    async def awrite(value: int):
        return write(value)

    callable_tool = awrite if asynchronous else write
    agent = Agent(
        "writer", MockProvider([[(callable_tool.__name__, {"value": "invalid"})], "finished"]),
        tools=[callable_tool], tool_timeout_s=timeout,
    )
    result = agent.run("write")
    assert result.output == "finished"
    assert calls == []
    assert any(step.type == "tool_result" and not step.ok for step in result.steps)


def test_sync_tool_does_not_block_async_event_loop():
    import threading

    async def scenario():
        release = threading.Event()

        def wait_for_release():
            assert release.wait(timeout=1), "event loop was blocked by sync tool"
            return "released"

        async def unblock():
            await asyncio.sleep(0)
            release.set()

        result, _ = await asyncio.gather(ToolRegistry([wait_for_release]).execute("wait_for_release", {}), unblock())
        assert result.ok

    asyncio.run(scenario())


def test_unsupported_positional_signature_fails_at_registration():
    def positional(value: int, /):
        return value

    with pytest.raises(TypeError, match="keyword arguments"):
        make_tool(positional)
