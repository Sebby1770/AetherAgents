"""Portable workflow compilation, publication and durable execution."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from pydantic import ValidationError

from aetheragents import Agent, MockProvider, OrchestrationError, WorkflowGraph, max_length
from aetheragents.blueprints import build_blueprint

API = "/studio/api"
PUBLISH = API + "/blueprints"
CATALOG = API + "/workflows"
RUNS = API + "/runs"
OP = {"Authorization": "Bearer editor"}
VIEW = {"Authorization": "Bearer read"}
OTHER = {"Authorization": "Bearer west"}


def node(key, op="clean", deps=(), **extra):
    return {"id": key, "name": key.title(), "operation": op, "depends_on": list(deps), **extra}


def example():
    return {
        "name": "Release checks",
        "prompt": "Publish the dashboard. Review the change.",
        "nodes": [
            node("finish", "combine", ["words", "tasks"]),
            node("tasks", "checklist", ["start"]),
            node("start"),
            node("words", "stats", ["start"]),
        ],
    }


def test_portable_graph_uses_real_text_and_dependencies_in_declared_order():
    graph = build_blueprint(example())
    assert isinstance(graph, WorkflowGraph)
    result = graph.run("Review   the plan.\n\n Review the plan.\nPublish {input}.")
    assert result.ok
    outputs = result.outputs
    assert outputs["start"] == "Review the plan.\nReview the plan.\nPublish {input}."
    assert outputs["tasks"] == "- [ ] Review the plan.\n- [ ] Publish {input}."
    assert (
        outputs["words"]
        == f"Words: 8\nDistinct words: 5\nNonblank lines: 3\nCharacters: {len(outputs['start'])}"
    )
    assert outputs["finish"] == outputs["words"] + "\n\n" + outputs["tasks"]


def test_sdk_resume_detects_operation_changes_with_identical_edges(tmp_path):
    saved = tmp_path / "digest.json"
    result = build_blueprint(example()).run("Inspect this note.", checkpoint=saved)
    resumed = build_blueprint(example()).run("Inspect this note.", checkpoint=saved, resume=True)
    assert resumed.outputs == result.outputs
    revised = example()
    revised["nodes"][1]["operation"] = "keywords"
    with pytest.raises(OrchestrationError, match="Checkpoint does not match"):
        build_blueprint(revised).run("Inspect this note.", checkpoint=saved, resume=True)


def test_python_agent_replaces_one_operation_with_ordered_dependency_input():
    definition = example()
    definition["nodes"][0]["description"] = "Local note"
    provider = MockProvider(handler=lambda messages: "Handoff\n" + messages[-1].content)
    editor = Agent("editor", provider, output_guardrails=[max_length(6000)])
    graph = build_blueprint(definition, agents={"finish": editor}, revision="editor-v1")
    assert not provider.calls
    result = graph.run("Confirm the owner. Review launch metrics.")
    context = result.outputs["words"] + "\n\n" + result.outputs["tasks"]
    assert result.ok and result.nodes["finish"].agent == "editor"
    assert provider.calls[0][-1].content == context
    assert result.outputs["finish"] == "Handoff\n" + context
    assert "Words: 6" in context and "- [ ] Confirm the owner." in context
    assert result.nodes["finish"].result.completions
    assert build_blueprint(definition).run("x").outputs["finish"].endswith("Guidance · Local note")


def test_custom_agent_controls_limits_and_receives_the_original_prompt():
    provider = MockProvider(["x" * 6200])
    agent = Agent("reader", provider)
    prompt = "  Review {input}.\n" * 300
    graph = build_blueprint(example(), agents={"start": agent}, revision="reader-v1")
    result = graph.run(prompt)
    assert result.ok and provider.calls[0][-1].content == prompt
    assert len(result.outputs["start"]) == 6200
    assert "Characters: 6200" in result.outputs["words"]
    assert len(result.outputs["tasks"]) == 6000

    limited = Agent("reader", MockProvider(["x" * 6200]), output_guardrails=[max_length(6000)])
    second = build_blueprint(example(), agents={"start": limited}, revision="reader-v2").run(prompt)
    assert "GuardrailError" in second.failures["start"]
    assert second.nodes["finish"].status == "blocked"


def test_checkpoint_binds_agent_revision_and_node_ids_even_when_names_match(tmp_path):
    saved = tmp_path / "override.json"
    agent = Agent("start", MockProvider(["Override"]))
    bindings = {"start": agent, "tasks": Agent("tasks", MockProvider())}
    graph = build_blueprint(example(), agents=bindings, revision="1")
    result = graph.run("resume", checkpoint=saved)
    assert result.ok
    reordered = {"tasks": bindings["tasks"], "start": agent}
    restored = build_blueprint(example(), agents=reordered, revision="1")
    assert restored.run("resume", checkpoint=saved, resume=True).outputs == result.outputs
    assert len(agent.provider.calls) == 1
    for changed in [
        build_blueprint(example()),
        build_blueprint(example(), agents=bindings, revision="2"),
        build_blueprint(example(), agents={"start": agent}, revision="1"),
    ]:
        with pytest.raises(OrchestrationError, match="Checkpoint does not match"):
            changed.run("resume", checkpoint=saved, resume=True)


def test_python_agents_can_be_shared_but_distinct_agents_need_distinct_names():
    provider = MockProvider(default="Approved")
    shared = Agent("reviewer", provider)
    result = build_blueprint(
        example(), agents={"tasks": shared, "words": shared}, revision="one"
    ).run("Write a summary.")
    assert result.ok and len(provider.calls) == 2
    assert result.outputs["words"] == result.outputs["tasks"] == "Approved"

    for invalid in [
        {"tasks": shared, "words": Agent("reviewer", provider)},
        {"tasks": Agent("start", provider)},
        {"tasks": Agent(" ", provider)},
    ]:
        with pytest.raises(ValueError, match="name"):
            build_blueprint(example(), agents=invalid, revision="one")
    assert len(provider.calls) == 2


def test_python_bindings_validate_before_execution():
    agent = Agent("custom", MockProvider())
    for revision in ["", " \t", 1, None]:
        with pytest.raises(ValueError, match="revision"):
            build_blueprint(example(), agents={"start": agent}, revision=revision)
    with pytest.raises(ValueError, match="Unknown blueprint node ID"):
        build_blueprint(example(), agents={"Start": agent}, revision="v1")
    for invalid in [[], {"start": None}, {"start": "custom"}]:
        with pytest.raises(TypeError, match="Agent"):
            build_blueprint(example(), agents=invalid, revision="v1")
    assert not agent.provider.calls


def test_extractive_brief_keyword_counts_and_guidance_are_deterministic():
    definition = {
        "name": "Brief",
        "nodes": [
            node("summary", "brief"),
            node("terms", "keywords", description="Check {input} and {summary}."),
        ],
    }
    text = "Rain. Plan a launch. Set launch metrics. Review the launch plan."
    expected = {
        "summary": "Plan a launch.\nSet launch metrics.\nReview the launch plan.",
        "terms": "launch × 3\nplan × 2\nrain × 1\nset × 1\nmetrics × 1\nreview × 1"
        "\n\nGuidance · Check {input} and {summary}.",
    }
    for _ in range(2):
        assert build_blueprint(definition).run(text).outputs == expected


def test_output_growth_is_bounded_even_with_repeated_fan_in():
    sources = [node("agent" + str(i), description="A" * 499 + str(i)) for i in range(6)]
    graph = build_blueprint(
        {
            "name": "Fan in",
            "nodes": [
                *sources,
                node("merge", "combine", [n["id"] for n in sources], description="Please review."),
            ],
        }
    )
    result = graph.run("x" * 4000)
    assert result.ok
    assert all(len(output) <= 6000 for output in result.outputs.values())
    assert result.outputs["merge"].endswith("[Output shortened]\n\nGuidance · Please review.")


@pytest.mark.parametrize(
    "nodes",
    [
        [],
        [node("n" + str(i)) for i in range(13)],
        [node("input")],
        [node("bad.id")],
        [node("bad-key")],
        [node("x" * 33)],
        [node("1x")],
        [node("a"), node("a")],
        [node("a", deps=["b"])],
        [node("a", deps=["a"])],
        [node("a", deps=["b", "b"]), node("b")],
        [node("a", deps=["b"]), node("b", deps=["a"])],
        [node("a", "python")],
        [node("a", tools=["http"])],
        [node("a", description="x" * 501)],
        [node("a", name=" ")],
        [node("a", depends_on="a")],
        [node("a", deps=list("bcdefgh")), *(node(k) for k in "bcdefgh")],
    ],
)
def test_invalid_definitions_never_compile(nodes):
    with pytest.raises(ValidationError):
        build_blueprint({"name": "Rejected", "nodes": nodes})


@pytest.fixture
def settings(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from aetheragents.workspace import Identity, StudioSettings

    return StudioSettings(
        database=tmp_path / "blueprints.sqlite",
        identities={
            "editor": Identity(user="Dana", workspace="east", role="operator"),
            "admin": Identity(user="Taylor", workspace="east", role="admin"),
            "read": Identity(user="Alex", workspace="east", role="viewer"),
            "approve": Identity(user="Casey", workspace="east", role="approver"),
            "west": Identity(user="Dana", workspace="west", role="admin"),
        },
        redactions=("private-text",),
    )


def connect(settings):
    from fastapi.testclient import TestClient

    from aetheragents.studio import create_studio_app

    return TestClient(create_studio_app(settings=settings))


@pytest.fixture
def client(settings):
    with connect(settings) as http:
        yield http


def payload(key="draft", parent=None):
    return {
        "definition": example(),
        "request_key": key,
        "blueprint_id": parent["blueprint_id"] if parent else None,
        "base_version": parent["version"] if parent else 0,
    }


def publish(client, body):
    response = client.post(PUBLISH, json=body, headers=OP)
    assert response.status_code == 201, response.text
    return response.json()


def task(workflow, key="run"):
    return {
        "workflow_id": workflow["id"],
        "request_key": key,
        "prompt": "Ship the app. Check the app.",
    }


def completed(client, rid, expected_status="completed"):
    path = f"{RUNS}/{rid}"
    response = client.get(path + "/events", headers=VIEW)
    assert response.status_code == 200
    events = [json.loads(line) for line in response.iter_lines()]
    result = client.get(path, headers=VIEW).json()
    assert [event["seq"] for event in events] == list(range(1, result["seq"] + 1))
    assert result["status"] == expected_status
    return result


def test_only_latest_version_is_listed_and_retries_do_not_republish(client, settings):
    first = publish(client, payload())
    assert first["version"] == 1 and first["source"] == "blueprint"
    assert first["author"] == "Dana" and first["description"] == ""
    assert first["nodes"][0]["role"] == "Combine" and first["nodes"][0]["description"] == ""
    next_body = payload("revision", first)
    next_body["definition"]["name"] = "Revised checks"
    second = publish(client, next_body)
    assert first["blueprint_id"] == second["blueprint_id"]
    assert first["id"] != second["id"] and second["version"] == 2
    assert publish(client, payload()) == first
    assert publish(client, next_body) == second
    stale = client.post(PUBLISH, headers=OP, json=payload("late", first))
    assert stale.status_code == 409
    changed = payload()
    changed["definition"]["name"] = "New name with previous request key"
    assert client.post(PUBLISH, headers=OP, json=changed).status_code == 409
    workflows = client.get(CATALOG, headers=VIEW).json()["workflows"]
    assert [w for w in workflows if w["source"] == "blueprint"] == [second]
    history = client.get(PUBLISH + "/" + first["blueprint_id"], headers=VIEW).json()
    assert history == {"versions": [second, first]}
    with settings.connect() as db:
        rows = db.execute(
            "SELECT actor,subject FROM studio_audit WHERE action='blueprint.published' ORDER BY id"
        )
        assert [tuple(row) for row in rows] == [("Dana", first["id"]), ("Dana", second["id"])]


def test_concurrent_retry_and_conflicting_revision_are_atomic(client):
    with ThreadPoolExecutor(max_workers=4) as pool:
        created = list(pool.map(lambda _: publish(client, payload()), range(4)))
        assert len({entry["id"] for entry in created}) == 1
        updates = list(
            pool.map(
                lambda n: (
                    client.post(
                        PUBLISH, headers=OP, json=payload("v" + str(n), created[0])
                    ).status_code
                ),
                range(4),
            )
        )
    assert sorted(updates) == [201, 409, 409, 409]


def test_roles_and_opaque_workflow_ids_do_not_confer_workspace_access(client):
    assert client.post(PUBLISH, json=payload()).status_code == 401
    first = publish(client, payload())
    history = PUBLISH + "/" + first["blueprint_id"]
    assert client.get(history).status_code == 401
    assert client.get(history, headers=OTHER).status_code == 404
    assert client.post(PUBLISH, json=payload("v2", first), headers=OTHER).status_code == 404
    assert client.post(RUNS, json=task(first), headers=OTHER).status_code == 404
    assert all(
        w["source"] != "blueprint" for w in client.get(CATALOG, headers=OTHER).json()["workflows"]
    )
    for headers in [VIEW, {"Authorization": "Bearer approve"}]:
        assert client.get(history, headers=headers).status_code == 200
        assert client.post(PUBLISH, json=payload(), headers=headers).status_code == 403
        assert client.post(RUNS, json=task(first), headers=headers).status_code == 403
    west = client.post(PUBLISH, json=payload(), headers=OTHER).json()
    assert west["id"] != first["id"]
    assert client.get(PUBLISH + "/" + west["blueprint_id"], headers=VIEW).status_code == 404


def test_http_clients_cannot_supply_python_agent_bindings(client):
    entry = publish(client, payload())
    for extra in [{"agents": {"start": "custom"}}, {"revision": "override"}]:
        for body in [
            {**payload(), **extra},
            {**payload(), "definition": {**example(), **extra}},
        ]:
            assert client.post(PUBLISH, json=body, headers=OP).status_code == 422
        assert client.post(RUNS, json={**task(entry), **extra}, headers=OP).status_code == 422
    assert client.get(PUBLISH + "/" + entry["blueprint_id"], headers=VIEW).json()["versions"] == [
        entry
    ]


def test_rejected_data_never_enters_storage_or_validation_messages(client, settings):
    for body in [
        {**payload(), "base_version": True},
        {**payload(), "base_version": 1},
        {**payload(), "blueprint_id": "a" * 32},
        {**payload(), "workspace": "east"},
        {**payload(), "definition": {**example(), "prompt": "sk-sample-secret-value"}},
        {**payload(), "definition": {**example(), "name": "private-text"}},
        {
            **payload(),
            "definition": {**example(), "nodes": [node("bad", description="private-text")]},
        },
        {**payload(), "definition": {**example(), "nodes": [node("bad", "private-text")]}},
    ]:
        response = client.post(PUBLISH, json=body, headers=OP)
        assert response.status_code == 422
        assert "private-text" not in response.text and "sk-sample-secret-value" not in response.text
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM studio_blueprints").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM studio_audit").fetchone()[0] == 0


def test_queue_and_retry_stay_pinned_across_publications_and_restart(settings):
    from aetheragents.runstore import RunStore

    with connect(settings) as client:
        first = publish(client, payload())
    store = RunStore(settings)
    previous = store.create(settings.identities["editor"], first, "A private-text plan.", "queued")
    # The second version is published while the first is still waiting for a worker.
    with closing(connect(settings)) as publisher:
        revised = payload("revision", first)
        revised["definition"]["nodes"] = [node("new", "keywords")]
        latest = publish(publisher, revised)
    with connect(settings) as client:
        saved = completed(client, previous["id"])
        assert "private-text" not in json.dumps(saved)
        assert saved["nodes"]["finish"]["output"].endswith("- [ ] A [redacted] plan.")
        assert saved["workflow_id"] == first["id"]
        assert {step["cost_usd"] for step in saved["nodes"].values()} == {0.0}
        run = client.post(RUNS, headers=OP, json=task(first)).json()
        assert completed(client, run["id"])["name"] == first["name"]
        assert client.post(RUNS, headers=OP, json=task(first)).json()["id"] == run["id"]
        assert client.post(RUNS, headers=OP, json=task(latest)).status_code == 409
        next_run = client.post(RUNS, headers=OP, json=task(latest, "new")).json()
        assert completed(client, next_run["id"])["nodes"]["new"]["output"].startswith("app × 2")


def test_paused_workspace_can_design_but_cannot_start_a_run(client, settings):
    settings.pause(settings.identities["admin"], True)
    entry = publish(client, payload())
    assert client.post(RUNS, headers=OP, json=task(entry)).status_code == 403
    assert client.get(RUNS, headers=VIEW).json()["runs"] == []


def test_offline_workflows_respect_runtime_allowances(client, settings):
    settings.max_cost_usd = 0
    entry = publish(client, payload())
    run = client.post(RUNS, headers=OP, json=task(entry)).json()
    assert completed(client, run["id"])["metered_cost_usd"] == 0
    settings.max_tokens = 1
    limited = client.post(RUNS, headers=OP, json=task(entry, "second")).json()
    stopped = completed(client, limited["id"], "failed")
    assert "Token allowance" in stopped["error"]
