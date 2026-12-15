"""Regression coverage for release intervals and untrusted snapshot replays."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from aetheragents import release_sources
from aetheragents.release import ReleaseEvidence, decide, fixture
from aetheragents.release_eval import ReviewCase, blind_pack, builtin_cases

API = "/studio/api"
REVIEWS = API + "/reviews"
DESK = API + "/desk"
SAMPLE = API + "/fixtures/regression/snapshot"
OPERATOR = {"Authorization": "Bearer east"}
VIEWER = {"Authorization": "Bearer reader"}
OTHER = {"Authorization": "Bearer west"}


def snapshot(name="regression"):
    return fixture(name, with_series=True).snapshot()


@pytest.mark.parametrize("name", ["regression", "fresh", "stale"])
def test_intervals_cover_the_window_and_preserve_the_aggregate_verdict(name):
    evidence = ReleaseEvidence.model_validate_json(json.dumps(snapshot(name)))
    assert [bucket.end_s for bucket in evidence.series] == list(range(60, 901, 60))
    for arm in ("control", "canary"):
        parts = [getattr(bucket, arm) for bucket in evidence.series]
        assert sum(p.requests for p in parts) == getattr(evidence, arm).requests
        assert sum(p.errors for p in parts) == getattr(evidence, arm).errors
    assert decide(evidence) == decide(fixture(name))


@pytest.mark.parametrize(
    ("idx", "end_s"), [(0, 0), (0, -1), (0, 1.5), (0, True), (1, 60), (1, 59), (-1, 899), (-1, 901)]
)
def test_interval_offsets_must_increase_and_reach_window_end(idx, end_s):
    data = snapshot()
    data["series"][idx]["end_s"] = end_s
    with pytest.raises(ValidationError):
        ReleaseEvidence.model_validate(data)


def test_series_length_is_bounded_and_counts_are_checked_per_interval():
    data = snapshot()
    # Each example matches both totals and reaches the end of the window.
    total = {"end_s": 900, "control": data["control"], "canary": data["canary"]}
    empty = {"requests": 0, "errors": 0}
    prefix = [{"end_s": i, "control": empty, "canary": empty} for i in range(1, 121)]
    for series in ([total], [*prefix, total]):
        with pytest.raises(ValidationError):
            ReleaseEvidence.model_validate({**data, "series": series})
    valid = ReleaseEvidence.model_validate({**data, "series": [*prefix[:-1], total]})
    assert len(valid.series) == 120
    first, second = data["series"][:2]
    second["canary"]["requests"] += first["canary"]["requests"]
    first["canary"]["requests"] = 0  # Its one error is impossible even though totals match.
    with pytest.raises(ValidationError):
        ReleaseEvidence.model_validate(data)


@pytest.mark.parametrize("arm", ["control", "canary"])
@pytest.mark.parametrize("field", ["requests", "errors", None])
def test_interval_counts_must_match_both_complete_totals(arm, field):
    data = snapshot()
    if field:
        data["series"][0][arm][field] += 1
    else:
        data[arm] = None
    with pytest.raises(ValidationError):
        ReleaseEvidence.model_validate(data)


def test_pre_interval_cases_preserve_their_blind_tokens_and_wire_format():
    cases = builtin_cases()
    # Frozen tokens from the original four pre-interval evaluation cases.
    assert {case.case_id: case.token for case in cases} == {
        "regression": "bc95d88ba2f6b83975835da2",
        "fresh": "ca50b651bf052feaf5427fff",
        "sparse": "e5b8102e5bf0995f26064c49",
        "stale": "3d8697ac445544b525b6a93c",
    }
    for row in blind_pack(cases):
        assert not {"source", "scenario", "series"}.intersection(row["evidence"])
    old = next(case for case in cases if case.case_id == "regression")
    enriched = ReviewCase(
        case_id=old.case_id, evidence=fixture("regression", with_series=True), expected=old.expected
    )
    assert enriched.token != old.token
    assert blind_pack([enriched])[0]["evidence"]["series"] == snapshot()["series"]


def test_live_source_keeps_only_valid_intervals(monkeypatch):
    data = snapshot()
    end = datetime.now(timezone.utc) - timedelta(minutes=1)
    data.update(window_start=end - timedelta(minutes=15), window_end=end)
    source = release_sources.LiveSource(
        "team/checkout", data["sha"], ("Build",), "https://example.org/metrics"
    )
    monkeypatch.setattr(release_sources, "_read_json", lambda *_: data)
    monkeypatch.setattr(release_sources.LiveSource, "_check_status", lambda _: "passed")
    actual = asyncio.run(source.fetch())
    assert actual.snapshot()["series"] == data["series"]
    assert actual.source == "live"
    data["series"][1]["control"]["errors"] += 1
    with pytest.raises(ValueError):
        asyncio.run(source.fetch())


@pytest.fixture
def settings(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from aetheragents.workspace import Identity, StudioSettings

    return StudioSettings(
        database=tmp_path / "intelligence.db",
        source_workspace="east",
        identities={
            "east": Identity(workspace="east", user="lee", role="operator"),
            "west": Identity(workspace="west", user="lee", role="operator"),
            "reader": Identity(workspace="east", user="pat", role="viewer"),
        },
        redactions=("private-note",),
    )


@pytest.fixture
def client(settings):
    from fastapi.testclient import TestClient

    from aetheragents.studio import create_studio_app

    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def replay(data=None, **fields):
    return {
        "scenario": "replay",
        "replay": json.dumps(snapshot() if data is None else data),
        "request_key": "import",
        **fields,
    }


def create(client, body, headers=OPERATOR):
    result = client.post(REVIEWS, headers=headers, json=body)
    assert result.status_code == 200, result.text
    return result.json()


def test_preview_download_and_sparse_reviews_use_only_supplied_intervals(client):
    assert client.get(SAMPLE).status_code == 401
    preview = client.get(DESK, headers=VIEWER).json()
    assert not preview["reviews"]
    assert "replay" in preview["sources"]
    assert preview["selected"]["evidence"] == snapshot()
    assert preview["selected"]["first_crossing_s"] == 480
    download = client.get(SAMPLE, headers=VIEWER)
    assert download.status_code == 200
    assert download.json() == preview["selected"]["evidence"]
    assert len(download.json()["series"]) == 15
    assert not client.get(DESK, headers=VIEWER).json()["reviews"]
    sparse = create(client, {"scenario": "sparse", "request_key": "sparse"})
    assert "series" not in sparse["evidence"]
    assert sparse["first_crossing_s"] is None
    for scenario in ("stale", "fresh"):
        review = create(client, {"scenario": scenario, "request_key": scenario})
        assert review["first_crossing_s"] is None
    imported = create(client, replay(fixture("fresh").snapshot()))
    assert "series" not in imported["evidence"]


def test_replay_never_calls_a_provider_or_connector_or_opens_an_issue(client, settings):
    settings.agent_factory = Mock(side_effect=AssertionError("Model called"))
    settings.model_revision = "server-only"
    settings.live_source = AsyncMock()
    data = {**snapshot(), "source": "live", "scenario": "fresh", "owner": "private-note"}
    result = create(client, replay(data))
    settings.agent_factory.assert_not_called()
    forbidden = {
        "parent_id": result["id"],
        "reason": "Attempt a source change",
        "request_key": "mix",
        "scenario": "live",
    }
    assert client.post(REVIEWS, json=forbidden, headers=OPERATOR).status_code == 409
    settings.live_source.fetch.assert_not_called()
    assert result["evidence"]["source"] == result["evidence"]["scenario"] == "replay"
    assert result["decision"] is None and result["verdict"] == "HOLD"
    assert not result["model_revision"]
    assert result["tokens"] == result["cost_usd"] == 0
    assert {node["mode"] for node in result["nodes"]} == {"rules"}
    assert "private-note" not in json.dumps(result)
    with settings.connect() as db:
        assert "private-note" not in db.execute("SELECT result FROM reviews").fetchone()[0]
    path = f"{REVIEWS}/{result['id']}"
    draft = client.post(
        path + "/draft", headers=OPERATOR, json={"title": "Hold", "body": "Investigate"}
    )
    assert draft.status_code == 409
    desk = client.get(DESK, headers=VIEWER).json()
    assert not desk["approvals"] and not desk["tickets"]
    assert desk["reviews"][0]["source"] == "replay"


def test_replay_is_scoped_and_idempotent_per_actor_and_workspace(client):
    body = replay()
    assert client.post(REVIEWS, json=body).status_code == 401
    assert client.post(REVIEWS, headers=VIEWER, json=body).status_code == 403
    east = create(client, body)
    assert create(client, body) == east
    original = f"{REVIEWS}/{east['id']}"
    assert client.get(original, headers=VIEWER).json() == east
    assert client.get(original, headers=OTHER).status_code == 404
    amended = replay(snapshot("fresh"))
    assert client.post(REVIEWS, headers=OPERATOR, json=amended).status_code == 409
    forged = replay(parent_id=east["id"], reason="Other workspace")
    assert client.post(REVIEWS, headers=OTHER, json=forged).status_code == 404
    west = create(client, amended, headers=OTHER)
    assert west["id"] != east["id"] and west["verdict"] == "ELIGIBLE"
    desk = client.get(DESK, headers=VIEWER).json()
    assert [row["id"] for row in desk["reviews"]] == [east["id"]]
    assert [event["action"] for event in desk["audit"]] == ["review.created"]


def test_invalid_replay_cannot_supply_a_decision_or_leave_a_reservation(client, settings):
    sample = snapshot()
    bad_series = snapshot()
    bad_series["series"][0]["canary"]["requests"] += 1
    invalid = [
        {"scenario": "replay", "request_key": "import"},
        replay(scenario="fresh"),
        replay(replay="malformed private-note"),
        replay(replay="[]"),
        replay(replay=" " * 10),
        replay(replay="private-note" + "x" * 131073),
        replay(replay={"private-note": "wrong type"}),
        replay({**sample, "private-note": "unknown field"}),
        replay({**sample, "sha": "invalid"}),
        replay({**sample, "decision": {"verdict": "HOLD"}}),
        replay({**sample, "verdict": "ELIGIBLE"}),
        replay({**sample, "policy": {"max_delta_pp": 3}}),
        replay({**sample, "workspace": "west"}),
        replay(bad_series),
    ]
    for body in invalid:
        response = client.post(REVIEWS, headers=OPERATOR, json=body)
        assert response.status_code == 422
        assert "private-note" not in response.text
    with settings.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 0
    assert create(client, replay())["verdict"] == "HOLD"


def test_fork_cannot_relabel_or_supersede_a_different_source(client):
    demo = {"scenario": "regression", "request_key": "demo"}
    synthetic = create(client, demo)
    imported = create(client, replay())
    for parent, change in (
        (synthetic, replay()),
        (imported, demo),
        (imported, replay({**snapshot(), "release": "Another release"})),
    ):
        body = {**change, "parent_id": parent["id"], "reason": "New data", "request_key": "fork"}
        assert client.post(REVIEWS, headers=OPERATOR, json=body).status_code == 409
        current = client.get(f"{REVIEWS}/{parent['id']}", headers=VIEWER).json()
        assert not current["superseded"]
    assert len(client.get(DESK, headers=VIEWER).json()["reviews"]) == 2


def test_changing_only_the_intervals_recomputes_dependent_steps(client):
    parent = create(client, replay())
    updated = snapshot()
    updated["series"][0]["canary"]["errors"] -= 1
    updated["series"][1]["canary"]["errors"] += 1
    body = replay(
        updated, parent_id=parent["id"], reason="Correct time attribution", request_key="follow-up"
    )
    child = create(client, body)
    assert child["metrics"] == parent["metrics"]
    assert child["digest"] != parent["digest"]
    assert child["evidence"]["series"] == updated["series"]
    assert {node["id"] for node in child["nodes"] if node["reused"]} == {"ci", "explainer"}
    assert create(client, body) == child
    assert client.get(f"{REVIEWS}/{parent['id']}", headers=VIEWER).json()["superseded"]


def test_shadow_requires_independent_verdict_and_keeps_it_separate(client, settings):
    settings.shadow = True
    assert client.post(REVIEWS, headers=OPERATOR, json=replay()).status_code == 422
    assert not client.get(DESK, headers=VIEWER).json()["reviews"]
    reviewed = create(client, replay(manual_verdict="ELIGIBLE"))
    assert reviewed["manual_verdict"] == "ELIGIBLE"
    assert reviewed["verdict"] == "HOLD" and reviewed["decision"] is None
    url = f"{REVIEWS}/{reviewed['id']}"
    assert client.get(url + "/case", headers=VIEWER).status_code == 409
    decision = {"verdict": "HOLD", "reason": "Independent check", "active_seconds": 35}
    assert client.post(url + "/decision", headers=OPERATOR, json=decision).status_code == 200
    case = ReviewCase.model_validate(client.get(url + "/case", headers=VIEWER).json())
    assert case.expected == "HOLD" and case.evidence.source == "replay"
    assert case.evidence.snapshot()["series"] == snapshot()["series"]


def test_search_only_includes_workspace_labels_and_available_reviews(client, settings):
    assert client.get(REVIEWS).status_code == 401
    review = create(client, replay())
    rid = review["id"]
    assert (
        client.post(
            f"{REVIEWS}/{rid}/decision",
            headers=OPERATOR,
            json={"verdict": "HOLD", "reason": "private details", "active_seconds": 12},
        ).status_code
        == 200
    )
    assert client.get(REVIEWS, headers=OTHER).json() == []
    rows = client.get(REVIEWS, headers=VIEWER).json()
    assert len(rows) == 1 and rows[0]["id"] == rid
    assert rows[0]["decision"] == {"verdict": "HOLD"}
    assert "evidence" not in rows[0] and "private details" not in json.dumps(rows)
    with settings.connect() as db:
        db.execute("UPDATE reviews SET created=0 WHERE id=?", (rid,))
    assert client.get(REVIEWS, headers=VIEWER).json() == []
