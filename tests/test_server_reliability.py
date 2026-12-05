"""HTTP limits and failure contracts, tested without provider SDKs or network."""

import asyncio
import json

import pytest

pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents import (  # noqa: E402
    Agent,
    BudgetExceeded,
    CircuitOpenError,
    ConfigError,
    GuardrailError,
    LLMProvider,
    LLMResponse,
    MaxStepsExceeded,
    MockProvider,
    ProviderError,
    StreamEvent,
    StructuredOutputError,
    ToolError,
    register_model_cost,
)
from aetheragents.server import create_app  # noqa: E402


def events(response):
    result = []
    for frame in response.text.strip().split("\n\n"):
        kind, data = frame.split("\n", 1)
        result.append((kind.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return result


@pytest.mark.parametrize("error,status,kind", [
    (ProviderError, 502, "provider_error"),
    (CircuitOpenError, 503, "provider_unavailable"),
    (BudgetExceeded, 429, "budget_exceeded"),
    (GuardrailError, 422, "guardrail_rejected"),
    (StructuredOutputError, 422, "invalid_output"),
    (MaxStepsExceeded, 422, "max_steps_exceeded"),
    (ToolError, 502, "tool_error"),
    (ConfigError, 500, "configuration_error"),
    (ValueError, 500, "internal_error"),
])
def test_json_and_stream_failures_have_sanitized_stable_errors(error, status, kind):
    def fail(messages):
        raise error("provider key=TOP_SECRET; sensitive internal details")

    client = TestClient(create_app({"a": Agent("a", MockProvider(handler=fail))}))
    response = client.post("/agents/a/run", json={"prompt": "go"})
    assert response.status_code == status
    assert response.json()["error"]["type"] == kind
    assert "TOP_SECRET" not in response.text
    response = client.post("/agents/a/stream", json={"prompt": "go"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    parsed = events(response)
    assert len(parsed) == 1
    assert parsed[0][0] == "error"
    assert parsed[0][1]["error"]["type"] == kind
    assert "TOP_SECRET" not in response.text


def test_failure_after_deltas_ends_with_error_not_result_and_closes_provider():
    closed = []

    class BrokenStream(LLMProvider):
        async def complete(self, messages, **kwargs):
            raise AssertionError("use stream")

        async def stream(self, messages, **kwargs):
            try:
                yield StreamEvent(type="delta", delta="partial")
                raise ProviderError("connection secret")
            finally:
                closed.append(True)

    response = TestClient(create_app({"a": Agent("a", BrokenStream())})).post(
        "/agents/a/stream", json={"prompt": "go"},
    )
    parsed = events(response)
    assert [kind for kind, _ in parsed] == ["delta", "error"]
    assert parsed[0][1] == {"text": "partial"}
    assert closed == [True]


def test_premature_agent_stream_end_is_reported_as_error():
    class Truncated(Agent):
        async def astream(self, prompt, **kwargs):
            if False:
                yield

    client = TestClient(create_app({"a": Truncated("a", MockProvider())}))
    parsed = events(client.post("/agents/a/stream", json={"prompt": "go"}))
    assert parsed[0][0] == "error"
    assert parsed[0][1]["error"]["type"] == "provider_error"


def test_whole_stream_deadline_is_not_restarted_for_each_delta():
    closed = []

    class SlowStream(LLMProvider):
        async def complete(self, messages, **kwargs):
            raise AssertionError("use stream")

        async def stream(self, messages, **kwargs):
            try:
                for _ in range(10):
                    await asyncio.sleep(.02)
                    yield StreamEvent(type="delta", delta="tick")
                yield StreamEvent(type="done", response=LLMResponse(content="all done"))
            finally:
                closed.append(True)

    client = TestClient(create_app({"a": Agent("a", SlowStream())}, request_timeout_s=.055))
    parsed = events(client.post("/agents/a/stream", json={"prompt": "go"}))
    assert parsed[-1] == ("error", {"error": {"type": "timeout", "message": "The agent run timed out."}})
    assert "result" not in [kind for kind, _ in parsed]
    assert len(parsed) < 10
    assert closed == [True]


def test_request_deadline_override_and_json_timeout_cleanup():
    cleaned = []

    class Slow(LLMProvider):
        async def complete(self, messages, **kwargs):
            try:
                await asyncio.sleep(.03)
                return LLMResponse(content="done")
            finally:
                cleaned.append(True)

    client = TestClient(create_app({"a": Agent("a", Slow())}, request_timeout_s=.001))
    timed_out = client.post("/agents/a/run", json={"prompt": "go"})
    assert timed_out.status_code == 504
    assert timed_out.json()["error"]["type"] == "timeout"
    assert cleaned == [True]
    accepted = client.post("/agents/a/run", json={"prompt": "go", "timeout_s": 1})
    assert accepted.status_code == 200
    assert accepted.json()["output"] == "done"
    assert len(cleaned) == 2


@pytest.mark.parametrize("field,value", [
    ("timeout_s", 0), ("timeout_s", -1), ("timeout_s", "1"), ("timeout_s", True),
    ("max_cost_usd", -1), ("max_cost_usd", "1"), ("max_cost_usd", False),
    ("timeout_s", float("nan")), ("max_cost_usd", float("inf")),
])
def test_invalid_request_limits_do_not_call_provider(field, value):
    provider = MockProvider(["must not run"])
    client = TestClient(create_app({"a": Agent("a", provider)}))
    # Send raw JSON to cover non-finite values that some clients produce.
    response = client.post("/agents/a/run", content=json.dumps({"prompt": "go", field: value}),
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["error"]["type"] == "validation_error"
    assert provider.calls == []


@pytest.mark.parametrize("options", [
    {"request_timeout_s": 0}, {"request_timeout_s": float("nan")},
    {"request_timeout_s": True}, {"request_timeout_s": "1"},
    {"max_concurrency": 0}, {"max_concurrency": 1.5}, {"max_concurrency": True},
    {"api_key": ""}, {"api_key": 42},
])
def test_invalid_server_configuration(options):
    with pytest.raises(ValueError):
        create_app({}, **options)


def test_request_budget_reaches_agent_and_is_reflected_in_success_metrics():
    register_model_cost("http-budget-test", 0, 1_000_000)
    agent = Agent("a", MockProvider(["done", "done"], model="http-budget-test"))
    client = TestClient(create_app({"a": agent}))
    denied = client.post("/agents/a/run", json={"prompt": "go", "max_cost_usd": .5})
    assert denied.status_code == 429
    assert denied.json()["error"]["type"] == "budget_exceeded"
    accepted = client.post("/agents/a/run", json={"prompt": "go", "max_cost_usd": 10})
    assert accepted.status_code == 200
    assert accepted.json()["cost_usd"] == 1
    assert accepted.json()["completions"][0]["cost_usd"] == 1
    assert accepted.json()["duration_s"] >= 0
    assert accepted.json()["run_id"]


def test_auth_protects_agent_routes_and_discovery_hides_instructions():
    def add(a: int, b: int = 1) -> int:
        """Add two integers."""
        return a + b

    provider = MockProvider(["ok"])
    agent = Agent("a", provider, tools=[add], instructions="PRIVATE_INSTRUCTIONS", model="my-model")
    client = TestClient(create_app({"a": agent}, api_key="SERVER_SECRET", max_concurrency=2))
    assert client.get("/health").json() == {"status": "ok"}
    for path in ["/agents", "/agents/a", "/agents/missing"]:
        response = client.get(path)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        assert "SERVER_SECRET" not in response.text
    for path in ["/agents/a/run", "/agents/a/stream"]:
        response = client.post(path, json={"prompt": "go"}, headers={"Authorization": "Bearer wrong"})
        assert response.status_code == 401
    assert provider.calls == []
    headers = {"Authorization": "bEaReR SERVER_SECRET"}
    descriptor = client.get("/agents/a", headers=headers)
    assert descriptor.status_code == 200
    assert descriptor.json()["model"] == "my-model"
    assert descriptor.json()["tools"][0]["function"]["name"] == "add"
    assert descriptor.json()["limits"]["max_concurrency"] == 2
    assert "PRIVATE_INSTRUCTIONS" not in descriptor.text
    assert "SERVER_SECRET" not in descriptor.text
    assert client.post("/agents/a/run", json={"prompt": "go"}, headers=headers).status_code == 200


@pytest.mark.parametrize("path", ["run", "stream"])
def test_capacity_rejects_immediately_and_cancellation_releases_slot(path):
    async def scenario():
        started = asyncio.Event()
        cleaned = asyncio.Event()

        class HangOnce(LLMProvider):
            calls = 0

            async def complete(self, messages, **kwargs):
                self.calls += 1
                if self.calls > 1:
                    return LLMResponse(content="recovered")
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0)
                    cleaned.set()

        provider = HangOnce()
        app = create_app({"a": Agent("a", provider)}, max_concurrency=1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = asyncio.create_task(client.post(f"/agents/a/{path}", json={"prompt": "go"}))
            await asyncio.wait_for(started.wait(), 2)
            rejected = await client.post("/agents/a/run", json={"prompt": "do not run"})
            assert rejected.status_code == 429
            assert provider.calls == 1
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert cleaned.is_set()
            recovered = await client.post("/agents/a/run", json={"prompt": "try again"})
            assert recovered.status_code == 200
            assert recovered.json()["output"] == "recovered"

    asyncio.run(scenario())


def test_disconnect_while_sending_delta_closes_provider_and_releases_capacity():
    from starlette.requests import ClientDisconnect

    async def scenario():
        closed = asyncio.Event()

        class LiveStream(LLMProvider):
            async def complete(self, messages, **kwargs):
                return LLMResponse(content="done")

            async def stream(self, messages, **kwargs):
                try:
                    yield StreamEvent(type="delta", delta="first chunk")
                    yield StreamEvent(type="done", response=LLMResponse(content="done"))
                finally:
                    await asyncio.sleep(0)
                    closed.set()

        app = create_app({"a": Agent("a", LiveStream())}, max_concurrency=1)
        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b'{"prompt":"go"}', "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                raise OSError("client disconnected during write")

        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": "/agents/a/stream", "raw_path": b"/agents/a/stream", "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "server": ("test", 80), "client": ("test", 1234), "root_path": "",
        }
        with pytest.raises(Exception) as failure:
            await app(scope, receive, send)
        # Older Starlette versions wrap send errors in an AnyIO task group;
        # newer ASGI 2.4 paths raise ClientDisconnect directly.
        def leaves(exc):
            nested = getattr(exc, "exceptions", None)
            return [item for child in nested for item in leaves(child)] if nested else [exc]

        assert all(isinstance(exc, (OSError, ClientDisconnect)) for exc in leaves(failure.value))
        assert closed.is_set()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/agents/a/run", json={"prompt": "go"})
            assert response.status_code == 200

    asyncio.run(scenario())
