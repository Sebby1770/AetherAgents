"""Provider regressions without SDK installations or network calls."""

import asyncio
from types import SimpleNamespace

import pytest

from aetheragents import (
    FallbackProvider,
    LLMProvider,
    LLMResponse,
    Message,
    ProviderError,
    RetryingProvider,
    StreamEvent,
)
from aetheragents.llm.litellm_provider import LiteLLMProvider


class ScriptedStream(LLMProvider):
    def __init__(self, attempts, name="scripted"):
        self.scripts = list(attempts)
        self.name = name
        self.calls = 0
        self.closed = 0
        self.kwargs = None

    async def complete(self, messages, **kwargs):
        raise AssertionError("wrapper must preserve native stream")

    async def stream(self, messages, **kwargs):
        self.kwargs = kwargs
        script = self.scripts[self.calls]
        self.calls += 1
        try:
            for item in script:
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            self.closed += 1


def done(text="hello world"):
    return StreamEvent(type="done", response=LLMResponse(content=text))


def collect(provider, **kwargs):
    async def run():
        return [event async for event in provider.stream([Message.user("hello")], **kwargs)]

    return asyncio.run(run())


def test_retry_preserves_native_deltas_after_pre_output_failure():
    inner = ScriptedStream([
        [ProviderError("unavailable")],
        [StreamEvent(type="delta", delta="hello "), StreamEvent(type="delta", delta="world"), done()],
    ])
    wrapped = RetryingProvider(inner, max_retries=1, base_delay=0)
    events = collect(wrapped, temperature=.2, model="test", tools=[{"tool": "schema"}])
    assert [event.delta for event in events[:-1]] == ["hello ", "world"]
    assert events[-1].response.content == "hello world"
    assert wrapped.retries_used == 1
    assert inner.calls == inner.closed == 2
    assert inner.kwargs == {"temperature": .2, "model": "test", "tools": [{"tool": "schema"}]}


@pytest.mark.parametrize("fallback", [False, True])
def test_no_retry_or_fallback_after_visible_output(fallback):
    primary = ScriptedStream([[StreamEvent(type="delta", delta="partial"), ProviderError("lost")]])
    secondary = ScriptedStream([[done()]], name="secondary")
    wrapped = FallbackProvider([primary, secondary]) if fallback else RetryingProvider(primary, base_delay=0)

    async def run():
        stream = wrapped.stream([Message.user("hello")])
        assert (await anext(stream)).delta == "partial"
        with pytest.raises(ProviderError, match="lost"):
            await anext(stream)

    asyncio.run(run())
    assert primary.calls == primary.closed == 1
    assert secondary.calls == 0


def test_fallback_preserves_secondary_native_stream():
    primary = ScriptedStream([[ProviderError("offline")]], name="primary")
    secondary = ScriptedStream([[StreamEvent(type="delta", delta="yes"), done("yes")]], name="secondary")
    wrapped = FallbackProvider([primary, secondary])
    assert collect(wrapped)[0].delta == "yes"
    assert wrapped.attempts == ["primary", "secondary"]
    assert wrapped.last_provider == "secondary"
    assert primary.closed == secondary.closed == 1


@pytest.mark.parametrize("fallback", [False, True])
def test_closing_wrapper_promptly_closes_inner_stream(fallback):
    inner = ScriptedStream([[StreamEvent(type="delta", delta="hello"), done()]])
    wrapped = FallbackProvider([inner]) if fallback else RetryingProvider(inner)

    async def run():
        stream = wrapped.stream([Message.user("hello")])
        await anext(stream)
        await stream.aclose()
        assert inner.closed == 1

    asyncio.run(run())


@pytest.mark.parametrize("fallback", [False, True])
def test_cancellation_is_not_retried(fallback):
    inner = ScriptedStream([[asyncio.CancelledError()]])
    wrapped = FallbackProvider([inner]) if fallback else RetryingProvider(inner)
    with pytest.raises(asyncio.CancelledError):
        collect(wrapped)
    assert inner.calls == inner.closed == 1


@pytest.mark.parametrize("fallback", [False, True])
def test_programming_errors_propagate_without_retry(fallback):
    inner = ScriptedStream([[ValueError("broken code")]])
    wrapped = FallbackProvider([inner]) if fallback else RetryingProvider(inner)
    with pytest.raises(ValueError, match="broken code"):
        collect(wrapped)
    assert inner.calls == inner.closed == 1


def test_empty_stream_retries_before_output_but_truncated_stream_does_not():
    empty = ScriptedStream([[], [done()]])
    assert collect(RetryingProvider(empty, base_delay=0))[-1].type == "done"
    assert empty.calls == 2
    truncated = ScriptedStream([[StreamEvent(type="delta", delta="hello")]])
    with pytest.raises(ProviderError, match="without a done event"):
        collect(RetryingProvider(truncated, base_delay=0))
    assert truncated.calls == 1


def fake_litellm_response(arguments):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[
            SimpleNamespace(id="call_1", function=SimpleNamespace(name="write", arguments=arguments)),
        ]), finish_reason="tool_calls")], model="test", usage=None,
    )


def litellm_without_sdk():
    provider = object.__new__(LiteLLMProvider)
    provider.model = "test"
    provider._default_kwargs = {}
    provider._api_key = None
    provider._api_base = None
    return provider


@pytest.mark.parametrize("arguments", ["{broken", "", None, "[]", "null", "3", '{"value": NaN}'])
def test_litellm_completion_rejects_invalid_tool_arguments(arguments):
    with pytest.raises(ProviderError):
        litellm_without_sdk()._parse(fake_litellm_response(arguments))


def test_litellm_completion_preserves_valid_arguments():
    response = litellm_without_sdk()._parse(fake_litellm_response('{"value": 3}'))
    assert response.tool_calls[0].arguments == {"value": 3}


@pytest.mark.parametrize("fragments, valid", [(['{"value":', '3}'], True), (["{broken"], False), (["[]"], False)])
def test_litellm_stream_validates_assembled_arguments(fragments, valid):
    async def chunks():
        for fragment in fragments:
            yield SimpleNamespace(model="test", usage=None, choices=[SimpleNamespace(
                finish_reason=None, delta=SimpleNamespace(content=None, tool_calls=[
                    SimpleNamespace(index=0, id="call_1", function=SimpleNamespace(name=None, arguments=fragment)),
                ]),
            )])

    async def completion(**kwargs):
        return chunks()

    provider = litellm_without_sdk()
    provider._litellm = SimpleNamespace(acompletion=completion)
    if valid:
        assert collect(provider)[-1].response.tool_calls[0].arguments == {"value": 3}
    else:
        with pytest.raises(ProviderError):
            collect(provider)
