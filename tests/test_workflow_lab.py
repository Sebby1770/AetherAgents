"""Regression checks for portable suites and server-issued test reports."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from aetheragents import Agent, MockProvider
from aetheragents.blueprints import build_blueprint
from aetheragents.workflow_tests import Suite, grade, main

API = "/studio/api"
SUITES = API + "/test-suites"
REPORTS = API + "/test-reports"
RUNS = API + "/runs"
OP = {"Authorization": "Bearer editor"}
READ = {"Authorization": "Bearer viewer"}
ADMIN = {"Authorization": "Bearer owner"}
WEST = {"Authorization": "Bearer west"}


def workflow(operation="clean"):
    return {
        "name": "Handoff",
        "nodes": [{"id": "tasks", "name": "Actions", "operation": operation}],
    }


def check(kind="contains", value="pilot", node="tasks"):
    return {"node": node, "kind": kind, "value": value}


def suite():
    return {
        "name": "Launch assurance",
        "cases": [
            {
                "name": "Owner",
                "prompt": "  Review   the pilot.  ",
                "checks": [check(), check("equals", "Review the pilot.")],
            },
            {
                "name": "Checklist",
                "prompt": "Contact Riley.",
                "checks": [check("contains", "- [ ]"), check("excludes", "private")],
            },
            {
                "name": "Short",
                "prompt": "Go",
                "checks": [check("nonempty", ""), check("max_length", "8")],
            },
        ],
    }


def test_sdk_checks_exact_outputs_missing_nodes_length_and_prompt_order():
    spec = suite()
    graph = build_blueprint(workflow())
    runs = [graph.run(case["prompt"]) for case in spec["cases"]]
    report = grade(spec, runs)
    assert (report["passed"], report["failed"], report["checks_passed"]) == (2, 1, 5)
    assert report["cases"][0]["checks"][1]["actual"] == "Review the pilot."
    assert report["cases"][1]["checks"][0]["reason"]
    with pytest.raises(ValueError, match="one graph"):
        grade(spec, runs[:-1])
    with pytest.raises(ValueError, match="Prompt mismatch"):
        grade(spec, runs[::-1])
    spec["cases"][0]["checks"] = [
        check("excludes", "anything", "removed"),
        check("contains", "Pilot"),
        check("equals", "Review the pilot. "),
        check("max_length", "16"),
        check("excludes", "Review"),
    ]
    checks = grade(spec, runs)["cases"][0]["checks"]
    assert not any(c["passed"] for c in checks)
    assert checks[0]["actual"] is None
    assert "17 characters" in checks[3]["reason"]


def test_grade_uses_full_text_but_limits_output_evidence():
    spec = suite()
    spec["cases"] = spec["cases"][:1]
    spec["cases"][0]["checks"] = [check(), check("max_length", "6000")]
    agent = Agent("writer", MockProvider(["ö" * 6000 + "pilot", "   "]))
    graph = build_blueprint(workflow(), agents={"tasks": agent}, revision="example")
    prompt = spec["cases"][0]["prompt"]
    checks = grade(spec, [graph.run(prompt)])["cases"][0]["checks"]
    assert checks[0]["passed"] and not checks[1]["passed"]
    assert all(c["truncated"] and c["actual"] == "ö" * 6000 for c in checks)
    spec["cases"][0]["checks"] = [check("nonempty", "")]
    assert grade(spec, [graph.run(prompt)])["failed"] == 1


@pytest.mark.parametrize(
    "invalid",
    [
        check("contains", " "),
        check("equals", ""),
        check("max_length", "0"),
        check("max_length", "6001"),
        check("max_length", "2.5"),
        check("max_length", "²"),
        check("max_length", 5),
        check("nonempty", "true"),
        check("regex", "arbitrary"),
        check(node="input"),
        check(node="NO"),
        check(node=""),
        check(value="x" * 6001),
        dict(check(), actual="forged"),
    ],
)
def test_invalid_check_rejected(invalid):
    spec = suite()
    spec["cases"][0]["checks"] = [invalid]
    with pytest.raises(ValidationError):
        Suite.model_validate(spec)


@pytest.mark.parametrize(
    "bad_case",
    [
        {"name": "   "},
        {"name": "  CHECKLIST  "},
        {"prompt": "  \n "},
        {"prompt": "x" * 4001},
        {"checks": []},
        {"checks": [check()] * 9},
        {"result": "forged"},
    ],
)
def test_invalid_case_rejected(bad_case):
    spec = suite()
    spec["cases"][0].update(bad_case)
    with pytest.raises(ValidationError):
        Suite.model_validate(spec)


def test_cli_returns_counters_and_exit_status(tmp_path, capsys):
    definition = tmp_path / "workflow.json"
    spec = tmp_path / "tests.json"
    definition.write_text(json.dumps(workflow()), encoding="utf-8")
    data = suite()
    spec.write_text(json.dumps(data), encoding="utf-8")
    args = [str(definition), str(spec)]
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["failed"] == 1
    data["cases"] = data["cases"][:1]
    spec.write_text(json.dumps(data), encoding="utf-8")
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["passed"] == 1
    spec.write_text('{"name":"private-case", "cases":[]}', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2
    assert "private-case" not in capsys.readouterr().err


@pytest.fixture
def settings(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from aetheragents.workspace import Identity, StudioSettings

    return StudioSettings(
        database=tmp_path / "lab.sqlite",
        identities={
            "editor": Identity(user="Dana", workspace="east", role="operator"),
            "viewer": Identity(user="Taylor", workspace="east", role="viewer"),
            "owner": Identity(user="Riley", workspace="east", role="admin"),
            "west": Identity(user="Dana", workspace="west", role="admin"),
        },
        redactions=("sensitive-field",),
    )


@pytest.fixture
def client(settings):
    from fastapi.testclient import TestClient

    from aetheragents.studio import create_studio_app

    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def created(http, path, data, headers=OP):
    response = http.post(path, headers=headers, json=data)
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def publish(http, previous=None, headers=OP):
    body = {"request_key": uuid4().hex, "definition": workflow()}
    if previous:
        body.update(
            blueprint_id=previous["blueprint_id"],
            base_version=previous["version"],
            definition=workflow("checklist"),
        )
    return created(http, API + "/blueprints", body, headers)


def execute(http, entry, prompt, headers=OP):
    response = http.post(
        RUNS,
        headers=headers,
        json={"workflow_id": entry["id"], "request_key": uuid4().hex, "prompt": prompt},
    )
    assert response.status_code == 202
    run_id = response.json()["id"]
    assert http.get(f"{RUNS}/{run_id}/events", headers=headers).status_code == 200
    return run_id


def batch(http, entry, saved, headers=OP):
    return {
        "suite_id": saved["id"],
        "suite_version": saved["version"],
        "workflow_id": entry["id"],
        "run_ids": [execute(http, entry, c["prompt"], headers) for c in saved["cases"]],
    }


def test_suite_versions_immutable_conflicts_and_concurrent_writes(client, settings):
    bp = publish(client)
    body = {**suite(), "blueprint_id": bp["blueprint_id"]}
    first = created(client, SUITES, body)
    key = first["id"]
    assert first["version"] == 1 and first["author"] == "Dana"
    revision = {**body, "name": "Revised", "suite_id": key, "base_version": 1}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(lambda _: client.post(SUITES, headers=OP, json=revision), range(2))
        )
    assert sorted(r.status_code for r in responses) == [201, 409]
    second = client.get(f"{SUITES}/{key}", headers=READ).json()
    assert second["version"] == 2 and second["name"] == "Revised"
    assert client.get(f"{SUITES}/{key}?version=1", headers=READ).json() == first
    assert client.get(f"{SUITES}?blueprint_id={bp['blueprint_id']}", headers=READ).json() == {
        "suites": [second]
    }
    moved = {**revision, "base_version": 2, "blueprint_id": publish(client)["blueprint_id"]}
    assert client.post(SUITES, headers=OP, json=moved).status_code == 409
    assert client.post(SUITES, headers=OP, json={**body, "suite_id": key}).status_code == 422
    with settings.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM studio_audit WHERE action='test_suite.published'"
            ).fetchone()[0]
            == 2
        )


def test_report_provenance_baseline_and_summary_history(client, settings):
    bp = publish(client)
    body = {**suite(), "blueprint_id": bp["blueprint_id"]}
    saved = created(client, SUITES, body)
    baseline = created(client, REPORTS, batch(client, bp, saved))
    assert (baseline["passed"], baseline["checks_total"]) == (2, 6)
    revised = publish(client, bp)
    payload = dict(batch(client, revised, saved), baseline_id=baseline["id"])
    report = created(client, REPORTS, payload)
    assert report["workflow_version"] == 2
    assert report["baseline_available"] and not baseline["baseline_available"]
    assert report["regressions"] == report["improvements"] == 1
    assert [c["change"] for c in report["cases"]] == ["regression", "improvement", "unchanged"]
    assert report["cases"][0]["checks"][1]["actual"] == "- [ ] Review   the pilot."
    assert client.get(f"{REPORTS}/{report['id']}", headers=READ).json() == report
    assert created(client, REPORTS, payload) == report
    history = f"{REPORTS}?suite_id={saved['id']}"
    listing = client.get(history, headers=READ).json()["reports"]
    assert [r["id"] for r in listing] == [report["id"], baseline["id"]]
    assert all("cases" not in r for r in listing)
    created(client, SUITES, dict(body, suite_id=saved["id"], base_version=1))
    assert client.get(history + "&suite_version=2", headers=READ).json() == {"reports": []}
    assert client.post(REPORTS, headers=OP, json={**payload, "suite_version": 2}).status_code == 409
    with settings.connect() as db:
        rows = db.execute("SELECT summary,verdicts FROM studio_test_reports").fetchall()
        assert len(rows) == 2 and "pilot" not in str([tuple(r) for r in rows])
        assert (
            db.execute(
                "SELECT count(*) FROM studio_audit WHERE action='test_report.graded'"
            ).fetchone()[0]
            == 2
        )
    removed = baseline["cases"][0]["run_id"]
    assert client.delete(f"{RUNS}/{removed}", headers=ADMIN).status_code == 200
    assert client.get(history, headers=READ).json()["reports"] == [
        dict(listing[0], baseline_available=False)
    ]
    assert client.get(f"{REPORTS}/{report['id']}", headers=READ).json() == dict(
        report, baseline_available=False
    )


def test_validation_and_secret_rejection(client):
    bp = publish(client)
    body = {**suite(), "blueprint_id": bp["blueprint_id"]}
    for field, value in [("name", "sensitive-field"), ("prompt", "api_key=hidden-text")]:
        body["cases"][0][field] = value
        response = client.post(SUITES, headers=OP, json=body)
        assert response.status_code == 422 and value not in response.text
        body["cases"] = suite()["cases"]
    body["cases"][0]["checks"] = [check(value="sensitive-field")]
    assert client.post(SUITES, headers=OP, json=body).status_code == 422
    for invalid in [[], suite()["cases"] * 4]:
        assert client.post(SUITES, headers=OP, json=dict(body, cases=invalid)).status_code == 422
    assert client.post(SUITES, headers=OP, json=dict(body, author="x")).status_code == 422


def test_viewer_and_cross_workspace_boundaries(client):
    bp = publish(client)
    body = {**suite(), "blueprint_id": bp["blueprint_id"], "cases": suite()["cases"][:1]}
    assert client.post(SUITES, json=body).status_code == 401
    assert client.post(SUITES, headers=READ, json=body).status_code == 403
    assert client.post(SUITES, headers=WEST, json=body).status_code == 404
    saved = created(client, SUITES, body)
    payload = batch(client, bp, saved)
    assert client.post(REPORTS, headers=READ, json=payload).status_code == 403
    assert client.post(REPORTS, headers=WEST, json=payload).status_code == 404
    report = created(client, REPORTS, payload)
    for path in (f"{SUITES}/{saved['id']}", f"{REPORTS}/{report['id']}"):
        assert client.get(path, headers=WEST).status_code == 404
        assert client.get(path, headers=READ).status_code == 200
    assert client.get(SUITES + "?blueprint_id=" + bp["blueprint_id"], headers=WEST).json() == {
        "suites": []
    }
    assert client.get(REPORTS + "?suite_id=" + saved["id"], headers=WEST).json() == {"reports": []}
    other = publish(client, headers=WEST)
    foreign = execute(client, other, body["cases"][0]["prompt"], headers=WEST)
    assert (
        client.post(REPORTS, headers=OP, json=dict(payload, run_ids=[foreign])).status_code == 404
    )
    assert (
        client.post(REPORTS, headers=OP, json=dict(payload, baseline_id=uuid4().hex)).status_code
        == 404
    )


def test_grading_rejects_supplied_scores_prompt_mismatch_duplicate_and_wrong_version(client):
    bp = publish(client)
    saved = created(client, SUITES, dict(suite(), blueprint_id=bp["blueprint_id"]))
    payload = batch(client, bp, saved)
    ids = payload["run_ids"]
    for changes, code in [
        ({"passed": 3}, 422),
        ({"run_ids": ids[:2]}, 422),
        ({"run_ids": ids[::-1]}, 409),
        ({"run_ids": [ids[0]] * 3}, 422),
        ({"workflow_id": publish(client, bp)["id"]}, 404),
        ({"workflow_id": publish(client)["id"]}, 404),
    ]:
        assert client.post(REPORTS, headers=OP, json=dict(payload, **changes)).status_code == code
    first = dict(suite()["cases"][0], prompt="[redacted]")
    other = created(client, SUITES, dict(suite(), blueprint_id=bp["blueprint_id"], cases=[first]))
    run_id = execute(client, bp, "sensitive-field")
    forged = dict(payload, suite_id=other["id"], run_ids=[run_id])
    assert client.post(REPORTS, headers=OP, json=forged).status_code == 409


def test_failed_and_unavailable_nodes_do_not_pass(client, settings):
    bp = publish(client)
    body = dict(suite(), blueprint_id=bp["blueprint_id"], cases=suite()["cases"][:1])
    body["cases"][0]["checks"].append(check("excludes", "forbidden", "missing"))
    saved = created(client, SUITES, body)
    report = created(client, REPORTS, batch(client, bp, saved))
    assert report["failed"] == 1 and report["checks_passed"] == 2
    assert report["cases"][0]["checks"][-1]["actual"] is None
    settings.max_tokens = 1
    failed = created(client, REPORTS, batch(client, bp, saved))
    assert failed["failed"] == 1
    assert failed["cases"][0]["status"] == "failed" and failed["cases"][0]["error"]


def test_unfinished_and_cancelled_run_rejected(settings):
    from fastapi.testclient import TestClient

    from aetheragents.runstore import RunStore
    from aetheragents.studio import create_studio_app

    # Without an ASGI lifespan we can claim each state explicitly, avoiding a
    # scheduling race with the worker.
    with closing(TestClient(create_studio_app(settings=settings))) as client:
        bp = publish(client)
        saved = created(
            client,
            SUITES,
            dict(suite(), blueprint_id=bp["blueprint_id"], cases=suite()["cases"][:1]),
        )
        store = RunStore(settings)
        actor = settings.identities["editor"]
        run = store.create(actor, bp, saved["cases"][0]["prompt"], "queued")
        payload = dict(
            workflow_id=bp["id"], suite_id=saved["id"], suite_version=1, run_ids=[run["id"]]
        )
        assert client.post(REPORTS, headers=OP, json=payload).status_code == 409
        assert store.claim()["id"] == run["id"]
        assert client.post(REPORTS, headers=OP, json=payload).status_code == 409
        store.cancel(actor, run["id"])
        assert client.post(REPORTS, headers=OP, json=payload).status_code == 409


@pytest.mark.parametrize("purge", [False, True])
def test_deleting_or_expiring_one_run_removes_its_report_and_links(client, settings, purge):
    from aetheragents.runstore import RunStore

    bp = publish(client)
    saved = created(client, SUITES, dict(suite(), blueprint_id=bp["blueprint_id"]))
    report = created(client, REPORTS, batch(client, bp, saved))
    detail = f"{REPORTS}/{report['id']}"
    run_id = report["cases"][1]["run_id"]
    if purge:
        with settings.connect() as db:
            db.execute(
                "UPDATE workflow_runs SET finished=? WHERE id=?",
                (time.time() - 86400 * (settings.retention_days + 1), run_id),
            )
        assert client.get(detail, headers=READ).status_code == 404
        RunStore(settings).purge()
    else:
        assert client.delete(f"{RUNS}/{run_id}", headers=ADMIN).status_code == 200
    assert client.get(detail, headers=READ).status_code == 404
    assert client.get(REPORTS + "?suite_id=" + saved["id"], headers=READ).json() == {"reports": []}
    assert client.get(f"{SUITES}/{saved['id']}", headers=READ).status_code == 200
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM studio_test_evidence").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM studio_test_reports").fetchone()[0] == 0


def test_mount_preserves_existing_publications_and_run_evidence(settings):
    from fastapi.testclient import TestClient

    from aetheragents.blueprint_api import BlueprintStore, PublishRequest
    from aetheragents.runstore import RunStore
    from aetheragents.studio import create_studio_app

    actor = settings.identities["editor"]
    bp = BlueprintStore(settings).publish(
        actor, PublishRequest(request_key="legacy", definition=workflow())
    )
    journal = RunStore(settings)
    prompt = suite()["cases"][0]["prompt"]
    old_run = journal.create(actor, bp, prompt, "legacy")
    job = journal.claim()
    journal.fail(job, "timeout", "The run timed out.")
    snapshot = journal.get(actor.workspace, old_run["id"])
    with settings.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM sqlite_master WHERE name='studio_test_suites'"
            ).fetchone()[0]
            == 0
        )

    with TestClient(create_studio_app(settings=settings)) as http:
        saved = created(
            http, SUITES, dict(suite(), blueprint_id=bp["blueprint_id"], cases=suite()["cases"][:1])
        )
        payload = dict(
            suite_id=saved["id"], suite_version=1, workflow_id=bp["id"], run_ids=[old_run["id"]]
        )
        report = created(http, REPORTS, payload)
        assert report["cases"][0]["error"] == "The run timed out."
    with TestClient(create_studio_app(settings=settings)) as http:
        assert http.get(f"{REPORTS}/{report['id']}", headers=READ).json() == report
        assert http.get(f"{RUNS}/{old_run['id']}", headers=READ).json() == snapshot


def test_pinned_profile_results_survive_agent_removal_without_execution(settings):
    from fastapi.testclient import TestClient

    from aetheragents.studio import create_studio_app

    settings.workflow_workspace = "east"
    example = Path(__file__).resolve().parents[1] / "examples" / "studio_agents.py"
    definition = workflow("agent")
    definition["nodes"][0].update(profile_id="action-items", profile_revision="v1")
    case = {
        "name": "Actions only",
        "prompt": "The team met. Maya will draft a summary.",
        "checks": [check("equals", "- Maya will draft a summary.")],
    }
    with TestClient(create_studio_app(settings=settings, agent_file=example)) as http:
        bp = created(http, API + "/blueprints", {"definition": definition, "request_key": "agent"})
        saved = created(
            http, SUITES, dict(name="Actions", cases=[case], blueprint_id=bp["blueprint_id"])
        )
        payload = batch(http, bp, saved)
    with TestClient(create_studio_app(settings=settings)) as http:
        report = created(http, REPORTS, payload)
        assert (
            report["passed"] == 1
            and report["cases"][0]["checks"][0]["actual"] == "- Maya will draft a summary."
        )
        assert http.get(f"{REPORTS}/{report['id']}", headers=READ).json() == report
        with settings.connect() as db:
            assert db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] == 1
