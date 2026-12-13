"""Regression coverage for committed history, guarded streams and cancellation."""

import asyncio
import json

import pytest
from pydantic import BaseModel

from aetheragents import (
    Agent,
    GuardrailError,
    InMemoryVectorStore,
    LLMProvider,
    LLMResponse,
    MaxStepsExceeded,
    MemoryManager,
    Message,
    MockProvider,
    ProviderError,
    Session,
    StreamEvent,
    StructuredOutputError,
    ToolCall,
    ToolNotFoundError,
    ToolResult,
    blocklist,
    redact,
)
from aetheragents.core.memory import ChromaVectorStore


def test_timed_sync_tool_preserves_explicit_error_result():
    def reject() -> ToolResult:
        return ToolResult(content="rejected", summary="Rejected", ok=False, error="invalid state")

    agent = Agent("a", MockProvider([[('reject', {})], "done"]),
                  tools=[reject], tool_timeout_s=1)
    result = agent.run("go")
    tool_result = next(step for step in result.steps if step.type == "tool_result")
    assert tool_result.ok is False
    assert tool_result.content == "rejected"


def collect(stream):
    async def consume():
        return [event async for event in stream]

    return asyncio.run(consume())


def test_guarded_tool_narration_and_final_text_are_redacted_everywhere(tmp_path):
    def ping() -> str:
        return "pong"

    provider = MockProvider([
        LLMResponse(content="checking TOKEN", tool_calls=[ToolCall(id="1", name="ping")]),
        "TOKEN confirmed",
    ])
    memory = MemoryManager("a")
    session = Session(path=tmp_path / "session.json")
    agent = Agent("a", provider, tools=[ping], memory=memory, output_guardrails=[redact(["TOKEN"])])
    events = collect(agent.astream("check", session=session))
    assert [event.delta for event in events if event.type == "delta"] == [
        "checking [REDACTED]", "[REDACTED] confirmed",
    ]
    assert events[-1].result.output == "[REDACTED] confirmed"
    assert "TOKEN" not in json.dumps([event.model_dump(mode="json") for event in events])
    assert "TOKEN" not in session.path.read_text()
    assert "TOKEN" not in json.dumps(memory.get_recent_context())
    assert "checking [REDACTED]" in [m.content for m in provider.calls[1]]


def test_rejected_output_never_reaches_stream_or_history():
    memory = MemoryManager("a")
    session = Session()
    agent = Agent("a", MockProvider(["a forbidden answer"]), memory=memory,
                  output_guardrails=[blocklist(["forbidden"])])
    events = []

    async def consume():
        async for event in agent.astream("go", session=session):
            events.append(event)

    with pytest.raises(GuardrailError):
        asyncio.run(consume())
    assert events == []
    assert session.messages == []
    assert memory.short_term == []
    assert memory.store.count() == 0


class Answer(BaseModel):
    value: int


def test_structured_retry_only_streams_the_valid_answer():
    agent = Agent("a", MockProvider(["invalid answer", '{"value": 3}']))
    events = collect(agent.astream("go", response_model=Answer))
    assert [e.delta for e in events if e.type == "delta"] == ['{"value": 3}']
    assert events[-1].result.parsed == Answer(value=3)


@pytest.mark.parametrize("failure", ["provider", "steps", "structured"])
def test_failed_model_runs_leave_existing_history_untouched(failure):
    memory = MemoryManager("a")
    memory.add_message("user", "existing memory")
    session = Session()
    session.append(Message.user("existing session"))
    before = memory.get_recent_context()
    kwargs = {}
    if failure == "provider":
        def fail(messages):
            raise ProviderError("offline failure")
        agent = Agent("a", MockProvider(handler=fail), memory=memory)
        error = ProviderError
    elif failure == "steps":
        agent = Agent("a", MockProvider(), memory=memory, max_steps=0)
        error = MaxStepsExceeded
    else:
        agent = Agent("a", MockProvider(["not JSON"]), memory=memory)
        kwargs = {"response_model": Answer, "structured_retries": 0}
        error = StructuredOutputError
    with pytest.raises(error):
        agent.run("uncommitted", session=session, **kwargs)
    assert memory.get_recent_context() == before
    assert memory.store.count() == 1
    assert [m.content for m in session.messages] == ["existing session"]


def test_closing_agent_stream_closes_provider_before_returning():
    async def scenario():
        closed = False

        class Streaming(LLMProvider):
            async def complete(self, messages, **kwargs):
                raise AssertionError("stream must be used")

            async def stream(self, messages, **kwargs):
                nonlocal closed
                try:
                    yield StreamEvent(type="delta", delta="partial")
                    yield StreamEvent(type="done", response=LLMResponse(content="partial"))
                finally:
                    closed = True

        memory = MemoryManager("a")
        session = Session()
        stream = Agent("a", Streaming(), memory=memory).astream("go", session=session)
        assert (await anext(stream)).delta == "partial"
        await stream.aclose()
        assert closed
        assert memory.store.count() == 0
        assert session.messages == []

    asyncio.run(scenario())


def test_cancelled_run_drains_parallel_tools_and_commits_no_history():
    async def scenario():
        started = asyncio.Event()
        active = 0
        finished = []

        async def wait(name: str) -> str:
            nonlocal active
            active += 1
            if active == 2:
                started.set()
            try:
                await asyncio.Event().wait()
            finally:
                active -= 1
                finished.append(name)

        provider = MockProvider([[('wait', {"name": "first"}), ('wait', {"name": "second"})]])
        memory = MemoryManager("a")
        session = Session()
        agent = Agent("a", provider, tools=[wait], memory=memory, parallel_tools=True)
        task = asyncio.create_task(agent.arun("go", session=session))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert active == 0
        assert set(finished) == {"first", "second"}
        assert memory.short_term == session.messages == []

    asyncio.run(scenario())


def test_parallel_tool_failure_cancels_and_drains_sibling():
    async def scenario():
        finished = []

        async def wait() -> str:
            try:
                await asyncio.Event().wait()
            finally:
                finished.append(True)

        agent = Agent("a", MockProvider([[('wait', {}), ('missing', {})]]),
                      tools=[wait], parallel_tools=True)
        with pytest.raises(ToolNotFoundError):
            await agent.arun("go")
        assert finished == [True]

    asyncio.run(scenario())


def test_session_and_result_do_not_share_mutable_messages():
    session = Session()
    message = Message.user("original")
    session.append(message)
    message.content = "caller changed input"
    extra = Message.system("extra")
    result = Agent("a", MockProvider(["done"])).run("go", session=session, extra_messages=[extra])
    result.messages[0].content = "result mutation"
    result.messages[-1].content = "result mutation"
    extra.content = "caller mutation"
    assert session.messages[0].content == "original"
    assert session.messages[-1].content == "done"
    assert any(m.content == "extra" for m in result.messages)


def test_failed_session_replace_keeps_previous_file_and_history(tmp_path, monkeypatch):
    import aetheragents.core.session as session_module

    path = tmp_path / "session.json"
    session = Session(path=path)
    session.append(Message.user("original"))
    session.save()
    previous = path.read_bytes()
    memory = MemoryManager("a")

    def fail(source, target):
        raise OSError("disk error")

    monkeypatch.setattr(session_module.os, "replace", fail)
    agent = Agent("a", MockProvider(["answer"]), memory=memory)
    with pytest.raises(OSError, match="disk error"):
        agent.run("new prompt", session=session)
    assert path.read_bytes() == previous
    assert [m.content for m in session.messages] == ["original"]
    assert memory.store.count() == 0
    assert list(tmp_path.iterdir()) == [path]


def test_memory_window_is_bounded_but_long_term_recall_survives():
    memory = MemoryManager("a", window=2)
    for index in range(5):
        memory.add_message("user", f"message {index}")
    assert [m["content"] for m in memory.short_term] == ["message 3", "message 4"]
    assert memory.store.count() == 5
    assert memory.get_recent_context(0) == []
    assert memory.recall("message", k=0) == []
    with pytest.raises(ValueError):
        memory.get_recent_context(-1)
    with pytest.raises(ValueError):
        memory.recall("message", k=-1)
    with pytest.raises(ValueError):
        MemoryManager("a", window=-1)


def test_zero_window_preserves_only_long_term_memory():
    memory = MemoryManager("a", window=0)
    memory.add_message("user", "remember this")
    assert memory.short_term == []
    assert memory.recall("remember")[0]["document"] == "remember this"


def test_memory_metadata_is_copied_on_write_and_read():
    memory = MemoryManager("a")
    metadata = {"labels": ["original"]}
    memory.add_message("user", "important", context=metadata)
    metadata["labels"].append("caller mutation")
    recent = memory.get_recent_context()
    recent[0]["context"]["labels"].append("reader mutation")
    hits = memory.recall("important")
    hits[0]["metadata"]["context"]["labels"].append("reader mutation")
    assert memory.get_recent_context()[0]["context"] == {"labels": ["original"]}
    assert memory.recall("important")[0]["metadata"]["context"] == {"labels": ["original"]}


def test_falsey_custom_store_is_not_replaced():
    class EmptyStore(InMemoryVectorStore):
        def __bool__(self):
            return False

    store = EmptyStore()
    memory = MemoryManager("a", vector_store=store)
    memory.remember("kept")
    assert memory.store is store
    assert store.count() == 1


def test_chroma_recall_caps_count_and_skips_empty_collection():
    calls = []

    class Collection:
        size = 0

        def count(self):
            return self.size

        def query(self, **kwargs):
            calls.append(kwargs)
            return {"ids": [["one"]], "documents": [["value"]]}

    store = ChromaVectorStore.__new__(ChromaVectorStore)
    store._collection = Collection()
    assert store.query("q") == []
    store._collection.size = 1
    assert store.query("q", k=0) == []
    assert calls == []
    assert store.query("q", k=5)[0]["document"] == "value"
    assert calls == [{"query_texts": ["q"], "n_results": 1}]
