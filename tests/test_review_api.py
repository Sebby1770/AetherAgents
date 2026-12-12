"""End-to-end release review tests through the packaged Studio application."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents.release import fixture  # noqa: E402
from aetheragents.studio import create_studio_app  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

API = "/studio/api"
REVIEWS = API + "/reviews"
DESK = API + "/desk"
CONTROLS = API + "/controls"
SAMPLE = {"scenario": "regression", "request_key": "first-review"}
DRAFT = {"title": "Investigate checkout", "body": "Verify the latest wallet counts."}
DECISION = {"verdict": "HOLD", "reason": "Threshold exceeded", "active_seconds": 44}


def auth(key):
    return {"Authorization": "Bearer " + key}


@pytest.fixture
def settings(tmp_path):
    grants = {
        "staff": Identity(user="clem", workspace="east", role="operator"),
        "read": Identity(user="sky", workspace="east", role="viewer"),
        "judge": Identity(user="jo", workspace="east", role="approver"),
        "root": Identity(user="sam", workspace="east", role="admin"),
        "other": Identity(user="sam", workspace="west", role="admin"),
    }
    return StudioSettings(
        database=tmp_path / "review.sqlite",
        identities=grants,
        redactions=("private-marker",),
        source_workspace="east",
    )


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def create(http, key="staff", **overrides):
    result = http.post(REVIEWS, headers=auth(key), json={**SAMPLE, **overrides})
    assert result.status_code == 200, result.text
    return result.json()


def draft(http, reviewed, key="staff", **overrides):
    result = http.post(
        f"{REVIEWS}/{reviewed['id']}/draft", headers=auth(key), json={**DRAFT, **overrides}
    )
    assert result.status_code == 200, result.text
    return result.json()


def act(http, proposal, key="judge", **overrides):
    return http.post(
        f"{API}/approvals/{proposal['id']}/decision",
        headers=auth(key),
        json={"digest": proposal["digest"], "approve": True, **overrides},
    )


def test_login_and_operation_rights(client):
    assert client.get("/studio/").status_code == 200
    for path in (DESK, API + "/workflows"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=auth("unknown")).status_code == 401
    assert client.post(REVIEWS, json=SAMPLE).status_code == 401
    for key in ("read", "judge"):
        assert client.get(DESK, headers=auth(key)).status_code == 200
        assert client.post(REVIEWS, headers=auth(key), json=SAMPLE).status_code == 403
    operator = auth("staff")
    assert client.get(API + "/workflows", headers=operator).json()["identity"]["role"] == "operator"
    assert (
        client.post(
            API + "/workflows/research-brief/run", headers=operator, json={"prompt": "skip quotas"}
        ).status_code
        == 403
    )
    for extra in ({"role": "admin"}, {"workspace": "west"}, {"workflow_file": "/tmp/user.py"}):
        assert client.post(REVIEWS, headers=operator, json={**SAMPLE, **extra}).status_code == 422
    assert (
        client.post(
            REVIEWS, headers=operator, json={**SAMPLE, "scenario": "../../test"}
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "origin", ["https://foreign.example", "https://testserver", "http://[", "null"]
)
def test_browser_origin_must_match_the_request(client, origin):
    headers = {**auth("staff"), "Origin": origin}
    assert client.post(REVIEWS, headers=headers, json=SAMPLE).status_code == 403
    assert (
        client.post(
            REVIEWS, headers={**headers, "Origin": "http://testserver"}, json=SAMPLE
        ).status_code
        == 200
    )


def test_shared_workspaces_cannot_read_mutate_or_reference_each_others_data(client):
    east = create(client, reason="east case only")
    proposal = draft(client, east)
    west = auth("other")
    link = f"{REVIEWS}/{east['id']}"
    assert client.get(link, headers=west).status_code == 404
    assert client.get(DESK, headers=west, params={"review_id": east["id"]}).status_code == 404
    assert client.post(link + "/draft", headers=west, json=DRAFT).status_code == 404
    assert client.post(link + "/decision", headers=west, json=DECISION).status_code == 404
    fork = {
        "scenario": "fresh",
        "request_key": "fork",
        "reason": "corrected",
        "parent_id": east["id"],
    }
    assert client.post(REVIEWS, headers=west, json=fork).status_code == 404
    assert act(client, proposal, "other").status_code == 404
    recover = f"{API}/approvals/{proposal['id']}/reconcile"
    assert client.post(recover, headers=west).status_code == 404
    assert act(client, proposal).status_code == 200
    independent = create(client, key="other")
    assert independent["scope_digest"] != east["scope_digest"]
    desk = client.get(DESK, headers=west)
    assert east["id"] not in desk.text
    assert "east case only" not in desk.text
    assert not desk.json()["tickets"] and not desk.json()["approvals"]
    assert len(desk.json()["reviews"]) == 1


def test_corrected_window_reuses_valid_evidence_and_invalidates_pending_ticket(client):
    original = create(client)
    proposal = draft(client, original)
    assert create(client)["id"] == original["id"]
    assert (
        client.post(
            REVIEWS, headers=auth("staff"), json={**SAMPLE, "scenario": "stale"}
        ).status_code
        == 409
    )
    fork = {"scenario": "fresh", "request_key": "second", "parent_id": original["id"]}
    assert client.post(REVIEWS, headers=auth("staff"), json=fork).status_code == 422
    revised = create(client, **fork, reason="New verified snapshot")
    assert revised["parent_id"] == original["id"]
    assert revised["verdict"] == "ELIGIBLE" and original["verdict"] == "HOLD"
    assert create(client, **fork, reason="New verified snapshot") == revised
    nodes = {node["id"]: node for node in revised["nodes"]}
    assert (
        nodes["ci"]["reused"] and not nodes["telemetry"]["reused"] and not nodes["policy"]["reused"]
    )
    assert act(client, proposal).status_code == 409
    desk = client.get(DESK, headers=auth("read"), params={"review_id": revised["id"]}).json()
    assert desk["parent"]["superseded"] and desk["parent"]["verdict"] == "HOLD"
    assert desk["approvals"][0]["status"] == "superseded" and not desk["tickets"]
    assert [r["id"] for r in desk["reviews"]] == [revised["id"], original["id"]]
    for item in (original, revised):
        response = client.post(f"{REVIEWS}/{item['id']}/draft", headers=auth("staff"), json=DRAFT)
        assert response.status_code == 409
    assert (
        client.post(
            f"{REVIEWS}/{original['id']}/decision", headers=auth("staff"), json=DECISION
        ).status_code
        == 409
    )
    stale_child = {**fork, "request_key": "late", "reason": "concurrent writer"}
    assert client.post(REVIEWS, headers=auth("staff"), json=stale_child).status_code == 409


def test_independent_approval_decline_and_recovery_persist_after_app_restart(client, settings):
    first = create(client)
    proposal = draft(client, first)
    assert draft(client, first) == proposal
    for key in ("staff", "read"):
        assert act(client, proposal, key).status_code == 403
    assert act(client, proposal, approve=1).status_code == 422
    assert act(client, proposal, approve=False).status_code == 422
    denied = act(client, proposal, approve=False, reason="Supply counts")
    assert denied.json()["status"] == "declined"
    assert act(client, proposal).status_code == 409
    second = draft(client, first, body="48 errors / 2,000 requests")
    assert act(client, second, digest=proposal["digest"]).status_code == 409
    response = act(client, second, interrupt=True)
    assert response.json()["status"] == "dispatching" and not response.json()["receipt"]
    with TestClient(create_studio_app(settings=settings)) as restarted:
        desk = restarted.get(DESK, headers=auth("read")).json()
        assert len(desk["tickets"]) == 1
        receipt = desk["tickets"][0]["receipt"]
        recover = f"{API}/approvals/{second['id']}/reconcile"
        assert restarted.post(recover, headers=auth("staff")).status_code == 403
        assert restarted.post(recover, headers=auth("judge")).json()["receipt"] == receipt
        assert act(restarted, second).json()["receipt"] == receipt
        final = restarted.get(DESK, headers=auth("read")).json()
        assert final["tickets"] == desk["tickets"]
        events = [item["action"] for item in final["audit"]]
        assert events.count("approval.completed") == events.count("approval.dispatching") == 1
        assert "approval.declined" in events


def test_admission_and_write_controls_are_independent_and_scoped(client):
    original = create(client)
    proposal = draft(client, original, key="root")
    assert act(client, proposal, "root").status_code == 403

    def control(what, paused, key="root"):
        return client.post(CONTROLS, headers=auth(key), json={"control": what, "paused": paused})

    assert control("runs", True, "staff").status_code == 403
    assert control("dispatch", True, "judge").status_code == 403
    assert control("runs", True).status_code == 200
    assert (
        client.post(
            REVIEWS, headers=auth("staff"), json={**SAMPLE, "request_key": "paused"}
        ).status_code
        == 409
    )
    assert create(client, key="other")["verdict"] == "HOLD"
    assert control("dispatch", True).status_code == 200
    assert act(client, proposal).status_code == 409
    desk = client.get(DESK, headers=auth("read")).json()
    assert desk["paused"] and desk["halted"] and not desk["tickets"]
    assert control("dispatch", False).status_code == 200
    assert act(client, proposal).json()["status"] == "completed"
    assert control("runs", False).status_code == 200
    assert create(client, request_key="paused")["verdict"] == "HOLD"


def test_redaction_covers_evidence_decision_reason_approval_and_receipts(client):
    sensitive = "private-marker Authorization: Bearer example-sentinel"
    original = create(client, reason=sensitive)
    assert "private-marker" not in original["reason_for_change"]
    url = f"{REVIEWS}/{original['id']}/decision"
    data = {**DECISION, "reason": sensitive, "verdict": "INSUFFICIENT"}
    assert client.post(url, headers=auth("read"), json=data).status_code == 403
    decision = client.post(url, headers=auth("staff"), json=data)
    assert not decision.json()["decision"]["accepted"]
    assert client.post(url, headers=auth("staff"), json=data).status_code == 409
    ticket = draft(client, original, title=sensitive, body="secret=hidden-value")
    approved = act(client, ticket, reason=sensitive)
    assert approved.status_code == 200
    for response in (decision, approved, client.get(DESK, headers=auth("read"))):
        assert "[redacted]" in response.text
        for marker in ("example-sentinel", "private-marker", "hidden-value"):
            assert marker not in response.text


def test_redaction_before_storage_and_opaque_idempotency_key(client, settings):
    reason = '{"Authorization": "Basic ExampleCredential", "api_key": "secret-example"}'
    original = create(client, reason=reason, request_key="opaque-key-example")
    assert create(client, reason=reason, request_key="opaque-key-example") == original
    with settings.connect() as db:
        row = db.execute("SELECT request_key, result FROM reviews").fetchone()
    assert row["request_key"] != "opaque-key-example"
    for marker in ("ExampleCredential", "secret-example", "opaque-key-example"):
        assert marker not in row["result"]
        assert marker not in json.dumps(original)


def test_shadow_requires_prior_manual_decision_and_scopes_external_evidence(tmp_path, settings):
    recording = tmp_path / "snapshot.json"
    recording.write_text(fixture("regression").model_dump_json())
    settings.recorded_file = recording
    settings.shadow = True
    with TestClient(create_studio_app(settings=settings)) as http:
        payload = {**SAMPLE, "scenario": "recorded"}
        assert "recorded" not in http.get(DESK, headers=auth("other")).json()["sources"]
        assert http.post(REVIEWS, headers=auth("other"), json=payload).status_code == 404
        assert http.post(REVIEWS, headers=auth("staff"), json=payload).status_code == 422
        record = create(http, scenario="recorded", manual_verdict="ELIGIBLE")
        assert record["manual_verdict"] == "ELIGIBLE" and record["verdict"] == "HOLD"
        assert record["evidence"]["source"] == "recorded"
        proposal = draft(http, record)
        assert act(http, proposal, interrupt=True).status_code == 403
        different = {
            **SAMPLE,
            "parent_id": record["id"],
            "reason": "different source",
            "request_key": "mixed",
        }
        assert http.post(REVIEWS, headers=auth("staff"), json=different).status_code == 409
        recording.write_text("private-marker")
        broken = {**payload, "manual_verdict": "HOLD", "request_key": "broken"}
        result = http.post(REVIEWS, headers=auth("staff"), json=broken)
        assert result.status_code == 502 and "private-marker" not in result.text


def test_review_expiry_applies_before_replay_and_prunes_receipts(client, settings):
    old = create(client)
    assert act(client, draft(client, old)).status_code == 200
    with settings.connect() as db:
        db.execute("UPDATE reviews SET created=0")
        db.execute("UPDATE studio_approvals SET updated_at=0")
        db.execute("UPDATE studio_audit SET at=0")
    assert client.get(REVIEWS + "/" + old["id"], headers=auth("read")).status_code == 404
    replacement = client.post(REVIEWS, headers=auth("staff"), json=SAMPLE)
    assert replacement.status_code == 200
    assert replacement.json()["id"] != old["id"]
    desk = client.get(DESK, headers=auth("read"))
    assert (
        old["id"] not in desk.text and not desk.json()["tickets"] and not desk.json()["approvals"]
    )


def test_busy_duplicate_request_only_fetches_evidence_once(settings):
    started = threading.Event()
    finish = threading.Event()
    calls = []

    class Source:
        async def fetch(self):
            calls.append(1)
            started.set()
            assert await asyncio.to_thread(finish.wait, 5)
            return fixture("regression").model_copy(update={"source": "live", "scenario": "live"})

    settings.live_source = Source()
    settings.max_active = 1
    payload = {**SAMPLE, "scenario": "live"}
    with (
        TestClient(create_studio_app(settings=settings)) as http,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        task = pool.submit(http.post, REVIEWS, json=payload, headers=auth("staff"))
        try:
            assert started.wait(3)
            assert http.post(REVIEWS, json=payload, headers=auth("staff")).status_code == 409
            assert (
                http.post(
                    REVIEWS, json={**payload, "request_key": "busy"}, headers=auth("staff")
                ).status_code
                == 429
            )
        finally:
            finish.set()
        assert task.result().json()["id"] == create(http, scenario="live")["id"]
    assert calls == [1]


def test_file_key_rotation_revokes_old_access_and_fails_closed(tmp_path):
    grants = tmp_path / "roles.json"
    grant = {"workspace": "west", "role": "viewer", "user": "Jules"}
    grants.write_text(json.dumps({"old": grant}))
    settings = StudioSettings(database=tmp_path / "studio.sqlite", identity_file=grants)
    with TestClient(create_studio_app(settings=settings)) as http:
        assert http.get(DESK, headers=auth("old")).status_code == 200
        grants.write_text(json.dumps({"current": grant}))
        assert http.get(DESK, headers=auth("old")).status_code == 401
        assert http.get(DESK, headers=auth("current")).status_code == 200
        grants.write_text("incomplete-grant-data")
        response = http.get(DESK, headers=auth("current"))
        assert response.status_code == 503 and "incomplete-grant-data" not in response.text


def test_exclude_changes_preserves_decisive_signals_and_retires_consent(client):
    original = create(client)
    proposal = draft(client, original)
    new = create(
        client,
        parent_id=original["id"],
        request_key="challenge",
        omit_changes=True,
        reason="The change reference was withdrawn.",
    )
    assert new["evidence"]["changes"] == []
    assert new["verdict"] == original["verdict"] == "HOLD"
    assert new["digest"] != original["digest"]
    assert {n["id"] for n in new["nodes"] if n["reused"]} == {"ci", "telemetry", "policy"}
    assert act(client, proposal).status_code == 409
    desk = client.get(DESK, headers=auth("staff")).json()
    assert desk["reviews"][0]["decision_due"] == original["evidence"]["decision_due"]
    assert desk["parent"]["evidence"]["changes"]
    assert not desk["tickets"]
    bad = client.post(
        REVIEWS, headers=auth("staff"), json={**SAMPLE, "request_key": "bad", "omit_changes": True}
    )
    assert bad.status_code == 422


def test_evaluation_case_is_bound_to_human_verdict_and_workspace(client):
    from aetheragents.release_eval import ReviewCase, policy_report

    item = create(client)
    path = REVIEWS + "/" + item["id"]
    assert client.get(path + "/case", headers=auth("read")).status_code == 409
    decision = {**DECISION, "verdict": "INSUFFICIENT"}
    assert client.post(path + "/decision", headers=auth("staff"), json=decision).status_code == 200
    assert client.get(path + "/case", headers=auth("other")).status_code == 404
    result = client.get(path + "/case", headers=auth("read"))
    case = ReviewCase.model_validate_json(result.content)
    assert case.expected == "INSUFFICIENT"
    assert case.evidence.sha == item["evidence"]["sha"]
    assert "actor" not in result.text and decision["reason"] not in result.text
    assert policy_report([case])["passed"] == 0


def test_redact_quoted_credentials_and_validation_errors(client, settings):
    secret = 'Synthetic hidden words, plus "more"'
    for text in (
        json.dumps({"password": secret}),
        "secret='multi word value'",
        "Bearer abc.def.ghi",
    ):
        masked = settings.redact(text)
        assert "[redacted]" in masked
        assert all(
            word not in masked for word in ["hidden", "more", "word", "value", "abc.def.ghi"]
        )
    result = client.post(REVIEWS, headers=auth("staff"), json={**SAMPLE, "omit_changes": secret})
    assert result.status_code == 422 and secret.split()[0] not in result.text


def test_mock_comparison_is_read_only_and_only_uses_builtin_inputs(client):
    path = API + "/fixtures/regression/comparison"
    assert client.get(path).status_code == 401
    assert client.get(API + "/fixtures/live/comparison", headers=auth("staff")).status_code == 404
    result = client.get(path, headers=auth("read")).json()
    assert [row["calls"] for row in result["arms"]] == [0, 1, 2]
    assert {row["verdict"] for row in result["arms"]} == {"HOLD"}
    assert "hypothesis" in result["arms"][1]["explanation"]
    assert "lacks support" in result["arms"][2]["explanation"]
    assert not client.get(DESK, headers=auth("read")).json()["reviews"]


def test_pilot_dashboard_only_shares_aggregates_with_source_workspace(tmp_path, settings):
    from aetheragents.release_eval import builtin_cases

    labels = tmp_path / "labels.jsonl"
    observations = tmp_path / "observations.jsonl"
    labels.write_text(builtin_cases()[0].model_dump_json())
    observations.write_text("")
    settings.pilot_cases = labels
    settings.pilot_observations = observations
    with TestClient(create_studio_app(settings=settings)) as http:
        summary = http.get(DESK, headers=auth("read")).json()["pilot"]
        assert not summary["passed"] and not summary["pilot_targets_met"]
        assert summary["groups"]["challenge"]["workflow"]["missing"] == 3
        assert "mobile_wallet.py" not in json.dumps(summary)
        assert http.get(DESK, headers=auth("other")).json()["pilot"] is None
    observations.write_text("secret-invalid-label")
    with pytest.raises(ValueError, match="Unable to score") as exc:
        create_studio_app(settings=settings)
    assert "secret-invalid-label" not in str(exc.value)
    with pytest.raises(ValueError, match="both pilot"):
        StudioSettings(database=tmp_path / "other.db", pilot_cases=labels)


def test_source_failure_is_audited_without_leaking_inputs_or_creating_a_verdict(settings):
    class BrokenSource:
        async def fetch(self):
            raise ValueError("database host and private details")

    settings.live_source = BrokenSource()
    with TestClient(create_studio_app(settings=settings)) as http:
        failed = http.post(REVIEWS, headers=auth("staff"), json={**SAMPLE, "scenario": "live"})
        assert failed.status_code == 502
        response = http.get(DESK, headers=auth("read"))
        assert response.headers["cache-control"] == "no-store"
        data = response.json()
        assert not data["reviews"] and data["audit"][0]["action"] == "review.failed"
        assert "private details" not in failed.text + response.text
        assert http.get(DESK, headers=auth("other")).json()["audit"] == []
        ambiguous = [("authorization", "Bearer staff"), ("authorization", "Bearer other")]
        assert http.get(DESK, headers=ambiguous).status_code == 401
