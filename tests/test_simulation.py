"""A simulation reuses the bounded, workspace-scoped snapshot and policy."""

import json
from datetime import datetime, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents.release import Observation, ReleasePolicy, fixture  # noqa: E402
from aetheragents.simulation import SimulationInput, simulate  # noqa: E402
from aetheragents.studio import create_studio_app  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

API = "/studio/api"
LAB = API + "/simulate"
VIEW = {"Authorization": "Bearer observer"}
OPERATE = {"Authorization": "Bearer operator"}
OTHER = {"Authorization": "Bearer other"}


@pytest.fixture
def runtime(tmp_path):
    settings = StudioSettings(
        database=tmp_path / "studio.db",
        identities={
            "observer": Identity(workspace="payments", user="a", role="viewer"),
            "operator": Identity(workspace="payments", user="b", role="admin"),
            "other": Identity(workspace="commerce", user="c", role="admin"),
        },
    )
    with TestClient(create_studio_app(settings=settings)) as client:
        yield client, settings


def test_preview_uses_exact_threshold_and_freshness(runtime):
    client, _ = runtime
    assert client.post(LAB, json={}).status_code == 401
    assert (
        client.post(LAB, headers={**VIEW, "Origin": "https://other.site"}, json={}).status_code
        == 403
    )

    def run(errors, **overrides):
        body = {"canary": {"requests": 2000, "errors": errors}, **overrides}
        response = client.post(LAB, headers=VIEW, json=body)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    sample = run(19, age_minutes=5)
    assert sample["simulation"]
    assert sample["baseline"]["verdict"] == "HOLD"
    assert sample["candidate"]["verdict"] == "ELIGIBLE"
    assert sample["boundary"] == {"first_hold_errors": 20, "max_below_errors": 19, "rate_pct": 1}
    assert run(20)["candidate"]["verdict"] == "HOLD"
    assert run(19, age_minutes=5.01)["candidate"]["verdict"] == "INSUFFICIENT"
    assert run(0, checks="failed")["candidate"]["verdict"] == "HOLD"
    for change in (
        {"checks": "mismatch"},
        {"checks": "unknown"},
        {"matched": False},
        {"complete": False},
    ):
        assert run(0, **change)["candidate"]["verdict"] == "INSUFFICIENT"
    assert run(0, control={"requests": 0, "errors": 0})["boundary"] is None
    assert not client.get(API + "/desk", headers=VIEW).json()["reviews"]


def test_rate_cutoffs_use_integer_arithmetic_even_when_display_rounds():
    baseline = fixture("regression")
    rule = ReleasePolicy(max_delta_pp=0.5)
    for errors, expected in ((20, "ELIGIBLE"), (21, "HOLD")):
        result = simulate(
            baseline, rule, SimulationInput(canary=Observation(requests=2001, errors=errors))
        )
        assert result["boundary"]["max_below_errors"] == 20
        assert result["candidate"]["verdict"] == expected
    all_errors = SimulationInput(control=Observation(requests=1000, errors=1000))
    assert simulate(baseline, rule, all_errors)["boundary"]["first_hold_errors"] is None
    zero = SimulationInput(control=Observation(requests=1000, errors=0))
    assert (
        simulate(baseline, ReleasePolicy(max_delta_pp=0), zero)["boundary"]["max_below_errors"]
        is None
    )


def test_saved_review_preserves_its_policy_scope_retention_and_history(runtime):
    client, settings = runtime
    created = client.post(
        API + "/reviews", headers=OPERATE, json={"request_key": "sample", "scenario": "fresh"}
    )
    assert created.status_code == 200
    original = created.json()
    key = original["id"]
    # A historical policy may differ from today's default.
    with settings.connect() as db:
        doc = json.loads(db.execute("SELECT result FROM reviews WHERE id=?", (key,)).fetchone()[0])
        doc["policy"].update(max_delta_pp=1.0, version="earlier")
        db.execute("UPDATE reviews SET result=? WHERE id=?", (json.dumps(doc), key))
    body = {"review_id": key, "canary": {"requests": 2000, "errors": 26}}
    assert client.post(LAB, headers=OTHER, json=body).status_code == 404
    client.post(API + "/controls", headers=OPERATE, json={"control": "runs", "paused": True})
    before = client.get(API + "/desk", headers=VIEW).json()
    response = client.post(LAB, headers=VIEW, json=body)
    assert response.status_code == 200
    result = response.json()
    assert result["baseline"]["metrics"] == original["metrics"]
    assert result["policy"]["version"] == "earlier"
    assert result["candidate"]["verdict"] == "ELIGIBLE"
    assert result["boundary"]["first_hold_errors"] == 30
    assert client.get(API + "/desk", headers=VIEW).json() == before
    with settings.connect() as db:
        db.execute("UPDATE reviews SET created=0 WHERE id=?", (key,))
    assert client.post(LAB, headers=VIEW, json=body).status_code == 404


@pytest.mark.parametrize(
    "invalid",
    [
        {"canary": {"requests": 100, "errors": 101}},
        {"canary": {"requests": 1.5, "errors": 0}},
        {"control": {"requests": -1, "errors": 0}},
        {"age_minutes": -1},
        {"age_minutes": True},
        {"age_minutes": "2"},
        {"checks": "approved"},
        {"complete": "yes"},
        {"workspace": "commerce"},
        {"review_id": ""},
        {"policy": {"max_delta_pp": 3}},
        {"source": "live"},
        {"preview": "fresh"},
    ],
)
def test_invalid_simulation_requests_are_rejected_without_writes(runtime, invalid):
    client, _ = runtime
    assert client.post(LAB, headers=OPERATE, json=invalid).status_code == 422


def test_redacted_or_unusable_saved_evidence_fails_closed(runtime):
    client, settings = runtime
    item = client.post(
        API + "/reviews", headers=OPERATE, json={"scenario": "fresh", "request_key": "base"}
    ).json()
    key = item["id"]
    with settings.connect() as db:
        doc = json.loads(db.execute("SELECT result FROM reviews WHERE id=?", (key,)).fetchone()[0])
        doc["evidence"]["window_end"] = datetime.max.replace(tzinfo=timezone.utc).isoformat()
        doc["evidence"]["captured_at"] = doc["evidence"]["window_end"]
        db.execute("UPDATE reviews SET result=? WHERE id=?", (json.dumps(doc), key))
    response = client.post(LAB, headers=VIEW, json={"review_id": key, "age_minutes": 1})
    assert response.status_code == 422
    assert "window_end" not in response.text


def test_simulation_leaves_recorded_intervals_intact():
    original = fixture("regression", with_series=True).model_copy(update={"source": "replay"})
    before = original.snapshot()
    result = simulate(
        original, ReleasePolicy(), SimulationInput(canary=Observation(requests=2000, errors=19))
    )
    assert result["baseline"]["verdict"] == "HOLD"
    assert result["candidate"]["verdict"] == "ELIGIBLE"
    assert original.series and original.snapshot() == before
