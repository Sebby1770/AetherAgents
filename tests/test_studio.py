"""Bundled workflow console, offline execution and integration with server limits."""

import asyncio
import json
import threading
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from aetheragents import Agent, GraphEvent, MockProvider, WorkflowGraph, studio  # noqa: E402
from aetheragents.server import create_app  # noqa: E402

CATALOG = "/studio/api/workflows"
RESEARCH_RUN = f"{CATALOG}/research-brief/run"
WORKFLOWS = ["research-brief", "release-plan", "incident-review"]
WORKFLOW_EXAMPLE = Path(__file__).resolve().parents[1] / "examples/workflow_cli.py"


def test_catalog_and_assets_work_under_a_path_prefix():
    parent = FastAPI()
    parent.mount("/tools", studio.create_studio_app())
    with TestClient(parent) as client:
        page = client.get("/tools/")
        assert page.url.path == "/tools/studio/"
        assert page.status_code == 200
        assert "AetherAgents Studio" in page.text
        assert client.get(page.url.join("assets/studio.js")).status_code == 200

        workflows = client.get(page.url.join("api/workflows")).json()["workflows"]
        assert [flow["id"] for flow in workflows] == WORKFLOWS
        for flow in workflows:
            assert flow["prompt"] and flow["description"]
            assert {node["id"]: node["depends_on"] for node in flow["nodes"]} == {
                "intake": [],
                "researcher": ["intake"],
                "analyst": ["intake"],
                "editor": ["researcher", "analyst"],
            }


@pytest.mark.parametrize("workflow_id", WORKFLOWS)
def test_runs_real_graph_with_parallel_specialists_and_joined_output(workflow_id, monkeypatch):
    monkeypatch.setattr(studio, "_STAGE_LATENCY_S", dict.fromkeys(studio._STAGE_LATENCY_S, 0))
    client = TestClient(studio.create_studio_app())
    prompt = "Review a  Unicode → {input} handoff"
    response = client.post(f"{CATALOG}/{workflow_id}/run", json={"prompt": prompt})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    events = [GraphEvent.model_validate_json(line) for line in response.iter_lines()]
    timeline = [(event.type, event.node_id) for event in events]
    assert timeline[:3] == [
        ("started", None),
        ("node_started", "intake"),
        ("node_completed", "intake"),
    ]
    assert set(timeline[3:5]) == {("node_started", "researcher"), ("node_started", "analyst")}
    assert set(timeline[5:7]) == {("node_completed", "researcher"), ("node_completed", "analyst")}
    assert timeline[7:] == [
        ("node_started", "editor"),
        ("node_completed", "editor"),
        ("result", None),
    ]
    result = events[-1].result
    assert result.ok and result.prompt == prompt
    assert result.outputs["intake"] == "Review a Unicode → {input} handoff"
    for key in ("researcher", "analyst"):
        assert result.outputs["intake"] in result.outputs[key]
        assert result.outputs[key] in result.outputs["editor"]
    assert all(node.result.usage.total_tokens > 0 for node in result.nodes.values())
    assert len({node.result.run_id for node in result.nodes.values()}) == 4


def test_studio_is_opt_in_and_uses_the_host_api_key():
    assert TestClient(create_app({})).get(CATALOG).status_code == 404
    client = TestClient(create_app({}, studio=True, api_key="secret"))
    assert client.get(CATALOG).status_code == 401
    assert client.post(RESEARCH_RUN, json={"prompt": "go"}).status_code == 401
    authorized = {"Authorization": "Bearer secret"}
    assert client.get(CATALOG, headers=authorized).status_code == 200
    assert (
        client.post(f"{CATALOG}/missing/run", headers=authorized, json={"prompt": "go"}).status_code
        == 404
    )
    for invalid in (" \t\n", "a" * 4001):
        response = client.post(RESEARCH_RUN, headers=authorized, json={"prompt": invalid})
        assert (
            response.status_code == 422 and response.json()["error"]["type"] == "validation_error"
        )


def test_studio_obeys_timeout_and_releases_capacity():
    agent = Agent("echo", MockProvider())
    client = TestClient(
        create_app({"echo": agent}, studio=True, request_timeout_s=0.01, max_concurrency=1)
    )
    response = client.post(RESEARCH_RUN, json={"prompt": "go"})
    assert json.loads(response.text.splitlines()[-1])["error"]["type"] == "timeout"
    assert (
        client.post("/agents/echo/run", json={"prompt": "another", "timeout_s": 1}).status_code
        == 200
    )


def test_studio_cancellation_drains_active_nodes_and_shares_host_capacity(monkeypatch):
    async def scenario():
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def slow(self, messages, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        monkeypatch.setattr(studio._StudioProvider, "complete", slow)
        agent = Agent("echo", MockProvider())
        factory_calls = 0

        def custom_factory():
            nonlocal factory_calls
            factory_calls += 1
            return WorkflowGraph([agent], [{"id": "reply", "agent": "echo"}])

        monkeypatch.setattr(studio, "_load_factory", lambda path, name: custom_factory)
        app = create_app({"echo": agent}, studio_workflow_file="example.py", max_concurrency=1)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            run = asyncio.create_task(client.post(RESEARCH_RUN, json={"prompt": "go"}))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                rejected = await client.post("/agents/echo/run", json={"prompt": "go"})
                assert rejected.status_code == 429
                workflow_id = (await client.get(CATALOG)).json()["workflows"][0]["id"]
                rejected = await client.post(f"{CATALOG}/{workflow_id}/run", json={"prompt": "go"})
                assert rejected.status_code == 429 and factory_calls == 1
            finally:
                run.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await run
            assert cleaned.is_set()
            assert (await client.post("/agents/echo/run", json={"prompt": "go"})).status_code == 200

    asyncio.run(scenario())


def test_studio_cli_runs_example_factory_with_fresh_providers(monkeypatch):
    uvicorn = pytest.importorskip("uvicorn")
    launched = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: launched.append(app))
    assert studio.main(["--workflow-file", str(WORKFLOW_EXAMPLE)]) == 0
    client = TestClient(launched[0])
    local, *demos = client.get(CATALOG).json()["workflows"]
    assert local["source"] == "local" and not local["prompt"]
    assert [entry["id"] for entry in demos] == WORKFLOWS
    assert all(entry["source"] == "demo" for entry in demos)
    assert [(n["id"], n["role"], n["depends_on"]) for n in local["nodes"]] == [
        ("research", "researcher", []),
        ("review", "reviewer", []),
        ("plan", "writer", ["research", "review"]),
    ]
    for task in ["Plan a release", "Plan a preview"]:
        response = client.post(f"{CATALOG}/{local['id']}/run", json={"prompt": task})
        events = [json.loads(line) for line in response.iter_lines()]
        assert events[0]["type"] == "started" and events[-1]["type"] == "result"
        assert [event["node_id"] for event in events if event["type"] == "node_started"] == [
            "research",
            "review",
            "plan",
        ]
        nodes = events[-1]["result"]["nodes"]
        for snapshot in nodes.values():
            assert set(snapshot) == {"status", "result"}
            assert set(snapshot["result"]) == {"duration_s", "usage", "output"}
            assert snapshot["result"]["usage"]["total_tokens"] > 0
        plan = nodes["plan"]["result"]["output"]
        assert task in plan and "Validate the core package" in plan and "Check interrupted" in plan


def test_custom_factory_validates_shape_and_hides_private_data(monkeypatch):
    attempts = 0

    def failing_response(_):
        raise RuntimeError("private key in provider detail")

    def factory():
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise RuntimeError("private key in factory")
        child = "renamed" if attempts == 3 else "review"
        agent = Agent("test", MockProvider(handler=failing_response))
        return WorkflowGraph(
            [agent],
            [
                {"id": "start", "agent": "test", "prompt": "private key in instructions"},
                {"id": child, "agent": "test", "depends_on": ["start"]},
            ],
        )

    monkeypatch.setattr(studio, "_load_factory", lambda path, name: factory)
    client = TestClient(
        create_app(
            {},
            studio_workflow_file="local.py",
            studio_factory="custom",
            api_key="test-token",
            max_concurrency=1,
        )
    )
    assert client.get(CATALOG).status_code == 401
    client.headers.update({"Authorization": "Bearer test-token"})
    catalog = client.get(CATALOG)
    assert "private key" not in catalog.text
    workflow_id = catalog.json()["workflows"][0]["id"]
    url = f"{CATALOG}/{workflow_id}/run"
    assert (
        client.post(url, headers={"Authorization": ""}, json={"prompt": "run"}).status_code == 401
    )
    assert attempts == 1
    for _ in range(2):
        response = client.post(url, json={"prompt": "run"})
        assert "private key" not in response.text
        assert response.json()["type"] == "error"
    response = client.post(url, json={"prompt": "run"})
    assert "private key" not in response.text
    events = [json.loads(line) for line in response.iter_lines()]
    assert [e["type"] for e in events] == [
        "started",
        "node_started",
        "node_failed",
        "node_blocked",
        "result",
    ]
    assert events[-1]["result"]["nodes"]["start"]["error"] == "The agent run failed."


def test_cancelling_a_factory_keeps_its_slot_until_python_returns(monkeypatch):
    started = threading.Event()
    finish = threading.Event()
    count = 0

    def build():
        nonlocal count
        count += 1
        if count == 2:
            started.set()
            assert finish.wait(3)
        return WorkflowGraph([Agent("echo", MockProvider())], [{"id": "reply", "agent": "echo"}])

    monkeypatch.setattr(studio, "_load_factory", lambda path, name: build)
    app = create_app({}, studio_workflow_file="example.py", max_concurrency=1)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            local = (await client.get(CATALOG)).json()["workflows"][0]["id"]
            run = asyncio.create_task(client.post(f"{CATALOG}/{local}/run", json={"prompt": "go"}))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                run.cancel()
                # Let cancellation propagate without waiting for synchronous Python.
                await asyncio.wait({run}, timeout=0.05)
                assert (
                    await client.post(RESEARCH_RUN, json={"prompt": "another"})
                ).status_code == 429
            finally:
                finish.set()
                with pytest.raises(asyncio.CancelledError):
                    await run

    asyncio.run(scenario())


def test_studio_custom_factory_name_and_startup_errors(tmp_path, monkeypatch, capsys):
    pytest.importorskip("uvicorn")
    path = tmp_path / "alternate.py"
    path.write_text("def make():\n    return 42\n")
    with pytest.raises(SystemExit) as error:
        studio.main(["--workflow-file", str(path), "--factory", "make"])
    assert error.value.code == 2 and "must return a WorkflowGraph" in capsys.readouterr().err
    with pytest.raises(SystemExit) as error:
        studio.main(["--factory", "make"])
    assert error.value.code == 2 and "--factory requires --workflow-file" in capsys.readouterr().err
