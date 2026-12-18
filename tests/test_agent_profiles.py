"""Host-provisioned agent profiles in Studio's versioned workflow builder."""

import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from aetheragents import Agent, MockProvider, OrchestrationError
from aetheragents.agent_profiles import AgentProfile, ProfileCatalog, load_agent_profiles
from aetheragents.blueprints import Blueprint, build_blueprint

SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "studio_agents.py"
PROFILE = {
    "id": "action-items",
    "name": "Action finder",
    "description": "Test agent",
    "revision": "v1",
}
NODE = {
    "id": "extract",
    "name": "Review",
    "operation": "agent",
    "profile_id": "action-items",
    "profile_revision": "v1",
    "depends_on": ["clean"],
}
FLOW = {
    "name": "Review actions",
    "nodes": [
        {"id": "clean", "name": "Clean", "operation": "clean"},
        NODE,
        {"id": "end", "name": "Size", "operation": "stats", "depends_on": ["extract"]},
    ],
}
PROMPT = "The team met. Maya   will draft a summary."
API = "/studio/api"
PROFILES = API + "/agent-profiles"
PUBLISH = API + "/blueprints"
RUNS = API + "/runs"
OP = {"Authorization": "Bearer operator"}
VIEW = {"Authorization": "Bearer viewer"}
OTHER = {"Authorization": "Bearer other"}


def test_core_only_example_and_explicit_python_binding(tmp_path):
    profiles = load_agent_profiles(SAMPLE)
    (metadata,) = profiles.metadata()
    assert set(metadata) == {"id", "name", "description", "revision"}
    assert metadata["id"] == NODE["profile_id"]
    first = profiles.build(FLOW)
    result = first.run(PROMPT, checkpoint=tmp_path / "result.json")
    assert result.outputs["extract"] == "- Maya will draft a summary."
    assert result.outputs["end"].startswith("Words: 5")
    with pytest.raises(ValueError, match="trusted Agent binding"):
        build_blueprint(FLOW)
    manual = build_blueprint(
        FLOW, agents={"extract": Agent("python", MockProvider(["custom"]))}, revision="override"
    )
    assert manual.run("Input").outputs["extract"] == "custom"
    revised = {
        "name": FLOW["name"],
        "nodes": [FLOW["nodes"][0], {**NODE, "profile_revision": "v2"}, FLOW["nodes"][2]],
    }
    replacement = AgentProfile(
        **{**PROFILE, "revision": "v2"}, factory=lambda: Agent("new", MockProvider())
    )
    with pytest.raises(OrchestrationError, match="Checkpoint does not match"):
        ProfileCatalog([replacement]).build(revised).run(
            PROMPT, checkpoint=tmp_path / "result.json", resume=True
        )


def test_replacing_same_length_profile_file_loads_new_revision(tmp_path):
    path = tmp_path / "changed.py"
    source = SAMPLE.read_text(encoding="utf-8")
    for revision in ("v1", "v2"):
        path.write_text(source.replace('"v1"', f'"{revision}"'), encoding="utf-8")
        # A timestamp-based import cache cannot distinguish these two modules.
        os.utime(path, (1_700_000_000, 1_700_000_000))
        assert load_agent_profiles(path).metadata()[0]["revision"] == revision


def test_invalid_factory_signatures_fail_before_registration():
    async def asynchronous():
        return Agent("unavailable", MockProvider())

    with pytest.raises(ValidationError, match="synchronous"):
        AgentProfile(**PROFILE, factory=asynchronous)
    with pytest.raises(ValidationError, match="zero arguments"):
        AgentProfile(**PROFILE, factory=lambda name: Agent(name, MockProvider()))


def test_each_node_and_run_gets_its_own_factory_product():
    seen = []

    def fresh():
        agent = Agent("same-name", MockProvider(["response"]))
        seen.append(agent)
        return agent

    profile = AgentProfile(**PROFILE, factory=fresh)
    repeated = {"name": "Repeat", "nodes": [*FLOW["nodes"], {**NODE, "id": "other"}]}
    catalog = ProfileCatalog([profile])
    assert catalog.metadata() == [PROFILE]
    assert not seen
    for _ in range(2):
        assert catalog.build(repeated).run(PROMPT).ok
    assert len(seen) == 4
    assert all(len(agent.provider.calls) == 1 for agent in seen)
    with pytest.raises(ValueError, match="unique"):
        ProfileCatalog([profile, profile])
    singleton = AgentProfile(**PROFILE, factory=lambda: seen[0])
    with pytest.raises(ValueError, match="fresh Agent"):
        ProfileCatalog([singleton]).build(repeated)
    with pytest.raises(TypeError, match="return an Agent"):
        ProfileCatalog([AgentProfile(**PROFILE, factory=lambda: "invalid")]).build(FLOW)


@pytest.mark.parametrize(
    "changes",
    [
        {"profile_id": "bad name"},
        {"profile_revision": ""},
        {"profile_revision": None},
        {"operation": "combine"},
        {"description": "Untrusted instructions"},
        {"instructions": "prompt"},
        {"tools": []},
        {"provider": "host"},
        {"factory": "execute"},
        {"api_key": "unknown"},
    ],
)
def test_profile_references_are_closed_and_versioned(changes):
    with pytest.raises(ValidationError):
        Blueprint.model_validate({"name": "Flow", "nodes": [FLOW["nodes"][0], {**NODE, **changes}]})


def test_unchanged_portable_graph_preserves_legacy_serialization():
    definition = {"name": "Test", "nodes": [{"id": "a", "name": "Original", "operation": "clean"}]}
    assert Blueprint.model_validate(definition).model_dump_json() == (
        '{"name":"Test","description":"","prompt":"","nodes":[{"id":"a","name":"Original",'
        '"operation":"clean","description":"","depends_on":[]}]}'
    )


@pytest.fixture
def settings(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from aetheragents.workspace import Identity, StudioSettings

    return StudioSettings(
        database=tmp_path / "profiles.db",
        workflow_workspace="east",
        identities={
            "operator": Identity(user="Alex", workspace="east", role="operator"),
            "viewer": Identity(user="Sam", workspace="east", role="viewer"),
            "other": Identity(user="Tao", workspace="west", role="admin"),
        },
    )


def connect(settings, path=SAMPLE):
    from fastapi.testclient import TestClient

    from aetheragents.studio import create_studio_app

    return TestClient(create_studio_app(settings=settings, agent_file=path))


def publish(client):
    result = client.post(PUBLISH, headers=OP, json={"definition": FLOW, "request_key": "publish"})
    assert result.status_code == 201, result.text
    return result.json()


def payload(entry):
    return {"request_key": "execute", "prompt": PROMPT, "workflow_id": entry["id"]}


def finished(client, rid):
    path = f"{RUNS}/{rid}"
    journal = client.get(path + "/events", headers=VIEW)
    assert journal.status_code == 200
    result = client.get(path, headers=VIEW).json()
    assert result["status"] in ("completed", "failed")
    return result


def run(client):
    entry = publish(client)
    response = client.post(RUNS, json=payload(entry), headers=OP)
    assert response.status_code == 202, response.text
    return finished(client, response.json()["id"])


def test_only_workspace_members_see_profiles_and_only_operators_can_execute(settings):
    with connect(settings) as client:
        assert client.get(PROFILES).status_code == 401
        metadata = client.get(PROFILES, headers=VIEW)
        assert metadata.headers["Cache-Control"] == "no-store"
        assert metadata.json()["profiles"] == load_agent_profiles(SAMPLE).metadata()
        assert client.get(PROFILES, headers=OTHER).json() == {"profiles": []}
        body = {"request_key": "draft", "definition": FLOW}
        assert client.post(PUBLISH, headers=OTHER, json=body).status_code == 409
        assert client.post(PUBLISH, headers=VIEW, json=body).status_code == 403
        entry = publish(client)
        assert entry["nodes"][1]["profile_revision"] == "v1"
        assert client.post(RUNS, headers=OTHER, json=payload(entry)).status_code == 404
        assert client.post(RUNS, headers=VIEW, json=payload(entry)).status_code == 403
        assert (
            client.post(
                RUNS, headers=OP, json={**payload(entry), "profile_id": "actor"}
            ).status_code
            == 422
        )
        assert (
            client.post(PUBLISH, headers=OP, json={**body, "agent_file": "no.py"}).status_code
            == 422
        )
        assert run(client)["nodes"]["extract"]["output"] == "- Maya will draft a summary."


def agent_file(tmp_path, revision="v1", model="gpt-4o", factory=None):
    file = tmp_path / f"profiles_{revision}.py"
    file.write_text(
        f"""
from aetheragents import Agent, MockProvider
from aetheragents.agent_profiles import AgentProfile

def create():
    {factory or f'return Agent("custom", MockProvider(["upper bound"], model="{model}"), instructions="internal-only")'}

def build_profiles():
    return [AgentProfile(id="action-items", name="Review", revision="{revision}", factory=create)]
""",
        encoding="utf-8",
    )
    return file


@pytest.mark.parametrize("change", ["missing", "revision", "scope"])
def test_profile_rechecked_on_submission_and_worker_restart(settings, tmp_path, change):
    from aetheragents.runstore import RunStore

    with connect(settings) as client:
        entry = publish(client)
    queued = RunStore(settings).create(settings.identities["operator"], entry, PROMPT, "queued")
    profile = None
    if change == "revision":
        profile = agent_file(tmp_path, revision="v2")
    if change == "scope":
        settings.workflow_workspace = "west"
        profile = SAMPLE
    with connect(settings, profile) as client:
        assert client.post(RUNS, json=payload(entry), headers=OP).status_code == 409
        assert (
            client.post(
                PUBLISH, json={"definition": FLOW, "request_key": "missing"}, headers=OP
            ).status_code
            == 409
        )
        result = finished(client, queued["id"])
        assert result["status"] == "failed" and "profile" in result["error"]
        assert all(node["status"] == "interrupted" for node in result["nodes"].values())


@pytest.mark.parametrize("cap", [None, 1.0])
def test_mixed_graph_charges_only_the_profile(settings, tmp_path, cap):
    settings.max_cost_usd = cap
    with connect(settings, agent_file(tmp_path)) as client:
        result = run(client)
        assert result["status"] == "completed"
        nodes = result["nodes"]
        assert nodes["extract"]["cost_usd"] == pytest.approx(2 * 10 / 1_000_000)
        assert nodes["clean"]["cost_usd"] == nodes["end"]["cost_usd"] == 0
        if cap is not None:
            assert result["metered_cost_usd"] == nodes["extract"]["cost_usd"]
            assert result["metered_tokens"] == sum(n["tokens"] for n in nodes.values())
        assert "internal-only" not in json.dumps(result)
        assert "internal-only" not in client.get(PROFILES, headers=OP).text


@pytest.mark.parametrize(
    "model,cap,reason",
    [
        ("gpt-4o", 0.0, "Cost allowance"),
        ("gpt-4o", 0.000001, "exceeded"),
        ("unpriced", 1.0, "priced model"),
    ],
)
def test_mixed_budget_is_enforced_after_the_free_step(settings, tmp_path, model, cap, reason):
    settings.max_cost_usd = cap
    with connect(settings, agent_file(tmp_path, model=model)) as client:
        result = run(client)
        assert result["status"] == "failed" and reason in result["error"]
        assert result["nodes"]["clean"]["status"] == "completed"
        assert result["nodes"]["end"]["status"] == "interrupted"


def test_factory_errors_and_profile_secrets_stay_private(settings, tmp_path):
    with connect(
        settings, agent_file(tmp_path, factory='raise RuntimeError("private-info")')
    ) as client:
        result = run(client)
        assert result["status"] == "failed"
        assert "private-info" not in json.dumps(result)
    settings.redactions = ("Action finder",)
    with pytest.raises(ValueError, match="sensitive"):
        connect(settings)


def test_host_auth_and_local_workflow_can_coexist_with_profiles(settings):
    from fastapi.testclient import TestClient

    from aetheragents.server import create_app

    app = create_app(
        {},
        api_key="key",
        studio_agent_file=SAMPLE,
        studio_workflow_file=SAMPLE.with_name("workflow_cli.py"),
    )
    with TestClient(app) as client:
        assert client.get(PROFILES).status_code == 401
        client.headers.update({"Authorization": "Bearer key"})
        assert client.get(PROFILES).json()["profiles"][0]["id"] == "action-items"
        assert any(
            w["source"] == "local" for w in client.get(API + "/workflows").json()["workflows"]
        )


def test_cli_registers_agent_file_only_when_requested(settings, monkeypatch):
    uvicorn = pytest.importorskip("uvicorn")
    from fastapi.testclient import TestClient

    from aetheragents import studio

    seen = []

    def start(app, **kwargs):
        with TestClient(app) as client:
            seen.append(client.get(PROFILES).json()["profiles"])

    monkeypatch.setattr(uvicorn, "run", start)
    for args in [[], ["--agent-file", str(SAMPLE)]]:
        studio.main(["--database", str(settings.database), *args])
    assert seen == [[], load_agent_profiles(SAMPLE).metadata()]


@pytest.mark.parametrize("field", ["profile_id", "profile_revision"])
def test_unrecognized_secret_reference_never_reaches_storage_or_errors(settings, field):
    with connect(settings) as client:
        flow = {
            "name": "Redaction",
            "nodes": [FLOW["nodes"][0], {**NODE, field: "sk-notarealexamplekey"}],
        }
        response = client.post(
            PUBLISH, json={"definition": flow, "request_key": "reject"}, headers=OP
        )
        assert response.status_code == 422 and "sk-notarealexamplekey" not in response.text
        with settings.connect() as db:
            assert not db.execute("SELECT 1 FROM studio_blueprints").fetchall()


@pytest.mark.parametrize(
    "flags,reason",
    [
        (["--factory", "unknown"], "--factory requires --workflow-file"),
        (["--workspace", "other"], "requires --identities"),
    ],
)
def test_profile_cli_rejects_ambiguous_setup(settings, capsys, flags, reason):
    from aetheragents import studio

    with pytest.raises(SystemExit) as exc:
        studio.main(["--agent-file", str(SAMPLE), *flags])
    assert exc.value.code == 2
    assert reason in capsys.readouterr().err
