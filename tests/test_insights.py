"""Workflow insights reflect the authorized journal, including gaps in coverage."""

import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents import insights, studio  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

API = "/studio/api/insights"
NOW = datetime(2026, 1, 4, 15, 30, tzinfo=timezone.utc)
T = NOW.timestamp()
DAY = 86400
FIRST = T // DAY * DAY - 6 * DAY
VIEWER = {"Authorization": "Bearer analyst"}
WEST = {"Authorization": "Bearer operator"}


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "insights.db",
        workflow_workspace="west",
        identities={
            "analyst": Identity(user="reader", workspace="east", role="viewer"),
            "operator": Identity(user="owner", workspace="west", role="operator"),
        },
        redactions=("private-name",),
    )


@pytest.fixture
def client(settings):
    # Do not start a scheduler against manually seeded queued and running rows.
    return TestClient(studio.create_studio_app(settings=settings))


def add(
    settings,
    status="completed",
    *,
    created=T - 500,
    duration=1.25,
    workspace="east",
    wid="research-brief",
    name="Research brief",
    nodes=None,
    raw=None,
):
    rid = uuid4().hex
    snapshot = {
        "id": rid,
        "workflow_id": wid,
        "name": name,
        "actor": "sensitive-user",
        "prompt": "sensitive-prompt",
        "error": "sensitive-diagnostics",
        "nodes": nodes or {},
        "status": status,
    }
    finished = None if status in ("running", "queued") else created + duration
    with settings.connect() as db:
        db.execute(
            """INSERT INTO workflow_runs (id, workspace, workflow_id, request_key, digest,
               catalog_revision,created,finished,status,snapshot) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                rid,
                workspace,
                wid,
                rid,
                "test",
                "v1",
                created,
                finished,
                status,
                raw if raw is not None else json.dumps(snapshot),
            ),
        )
    return rid


def test_auth_empty_and_accepted_ranges(client):
    assert client.get(API).status_code == 401
    for query in ("?days=-1", "?days=0", "?days=29", "?days=365", "?days=7.0"):
        assert client.get(API + query, headers=VIEWER).status_code == 422
    for query, expected in (("", 7), ("?days=7", 7), ("?days=30", 30)):
        response = client.get(API + query, headers=VIEWER)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        report = response.json()
        assert report["days"] == len(report["daily"]) == expected
        assert all(day["total"] == 0 for day in report["daily"])
        assert report["previous"] is None and not report["partial"]
        assert all(value is None for value in report["delta"].values())
        assert report["summary"]["total"] == report["summary"]["active"] == 0
        for key in ("median_s", "p95_s", "completion_pct"):
            assert report["summary"][key] is None
        assert report["usage"]["tokens"] is None and report["usage"]["cost_usd"] is None


def test_live_journal_with_useful_zero_cost_and_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "_STAGE_LATENCY_S", dict.fromkeys(studio._STAGE_LATENCY_S, 0))
    settings = StudioSettings(database=tmp_path / "actual.db")
    with TestClient(studio.create_studio_app(settings=settings)) as client:
        body = {
            "workflow_id": "release-plan",
            "prompt": "sensitive-prompt",
            "request_key": "unique",
        }
        response = client.post("/studio/api/runs", json=body)
        assert response.status_code == 202
        path = "/studio/api/runs/" + response.json()["id"]
        assert client.get(path + "/events").status_code == 200
        before = client.get(path).json()
        report = client.get(API).json()
        assert client.get(path).json() == before
        assert "sensitive-prompt" not in json.dumps(report)
        assert report["summary"]["completion_pct"] == 100
        assert report["usage"]["cost_usd"] == 0
        assert report["usage"]["completed_nodes"] == report["usage"]["cost_nodes"] == 4
        assert {agent["node_id"] for agent in report["agents"]} == set(before["nodes"])
        assert client.delete(path).status_code == 200
        assert client.get(API).json()["summary"]["total"] == 0


def test_workspace_and_workflow_scope_before_limiting(client, settings, monkeypatch):
    monkeypatch.setattr(insights, "_RUN_LIMIT", 1)
    now = datetime.now(timezone.utc).timestamp()
    add(settings, created=now - 30, name="private-name report")
    forbidden = add(settings, "failed", created=now - 20, wid="local-offlimits", name="forbidden")
    west = add(settings, "failed", created=now - 10, workspace="west", wid="local-allowed")
    report = client.get(API + "?workspace=west", headers=VIEWER).json()
    assert not report["partial"] and report["summary"]["completed"] == 1
    assert report["workflows"][0]["name"] == "[redacted] report"
    assert not report["failures"]
    for secret in ("forbidden", "offlimits", "private-name", forbidden, west, "sensitive"):
        assert secret not in json.dumps(report)
    other = client.get(API, headers=WEST).json()
    assert other["summary"]["total"] == 1
    assert other["failures"] == [
        {
            "id": west,
            "workflow_id": "local-allowed",
            "name": "Research brief",
            "started": int((now - 10) * 1000),
        }
    ]


def test_utc_boundaries_and_same_elapsed_period(client, settings):
    add(settings, created=FIRST, duration=0)
    add(settings, created=T - 10, duration=4)
    add(settings, "queued", created=T)
    add(settings, created=T + 1)
    add(settings, created=FIRST - 1)
    add(settings, created=FIRST - 7 * DAY, duration=5)
    add(settings, "failed", created=T - 7 * DAY)
    add(settings, created=T - 7 * DAY + 1)
    add(settings, created=FIRST - 7 * DAY - 1)
    report = insights._insights(settings, "east", 7, NOW)
    assert report["daily"][0]["date"] == "2025-12-29"
    assert report["daily"][-1]["date"] == "2026-01-04"
    assert [d["total"] for d in report["daily"]] == [1, 0, 0, 0, 0, 0, 2]
    assert report["previous"]["total"] == 2
    assert report["delta"] == {"total": 1, "completion_pp": 50, "median_s": -3}


def test_status_denominators_and_p95(client, settings):
    for i in range(1, 21):
        add(settings, duration=i)
    for status in ("failed", "failed", "cancelled", "queued", "running"):
        add(settings, status, duration=100)
    report = insights._insights(settings, "east", 7, NOW)
    assert report["summary"] == {
        "total": 25,
        "completed": 20,
        "failed": 2,
        "cancelled": 1,
        "queued": 1,
        "running": 1,
        "active": 2,
        "completion_pct": 90.91,
        "median_s": 10.5,
        "p95_s": 19,
    }
    assert report["workflows"] == [
        {"workflow_id": "research-brief", "name": "Research brief", **report["summary"]}
    ]
    assert len(report["failures"]) == 2


def test_stage_metrics_independent_of_status_and_bounded(client, settings):
    add(
        settings,
        "failed",
        nodes={
            "planner": {
                "status": "completed",
                "cost_usd": 0.001,
                "tokens": 30,
                "output": "sensitive-output",
                "duration": 0.1,
            },
            "checker": {"status": "failed", "error": "sensitive-stack"},
            "fan_in": {"status": "blocked"},
        },
    )
    add(
        settings,
        nodes={
            "planner": {"status": "completed", "cost_usd": None, "tokens": 0, "duration": 0.5},
            "private-name": {"status": "completed", "cost_usd": 0},
        },
    )
    add(
        settings,
        wid="other",
        name="Other",
        nodes={
            "planner": {"status": "completed", "cost_usd": None, "tokens": None},
        },
    )
    report = insights._insights(settings, "east", 7, NOW)
    assert "sensitive" not in json.dumps(report) and "private-name" not in json.dumps(report)
    assert report["usage"] == {
        "sampled_runs": 3,
        "completed_nodes": 4,
        "tokens": 30,
        "token_nodes": 2,
        "cost_usd": 0.001,
        "cost_nodes": 2,
    }
    assert len(report["agents"]) == 4
    first = report["agents"][0]
    assert first["node_id"] == "planner" and first["workflow_id"] == "research-brief"
    assert first["completed"] == 2 and first["median_s"] == 0.3
    assert first["tokens"] == 30 and first["token_nodes"] == 2
    assert first["cost_usd"] == 0.001 and first["cost_nodes"] == 1
    assert next(a for a in report["agents"] if a["node_id"] == "checker")["failed"] == 1
    assert next(a for a in report["agents"] if a["workflow_id"] == "other")["tokens"] is None


def test_partial_period_and_incomplete_retention(client, settings):
    settings.retention_days = 2
    add(settings, created=T - 2 * DAY)
    add(settings, created=T - 2 * DAY - 1)
    add(settings, created=T - 7 * DAY)
    report = insights._insights(settings, "east", 7, NOW)
    assert report["partial"] and report["summary"]["total"] == 1
    assert report["previous"] is None
    settings.retention_days = 30
    report = insights._insights(settings, "east", 30, NOW)
    assert not report["partial"] and report["summary"]["total"] == 3
    assert report["previous"] is None


def test_limit_flags_and_no_partial_comparison(client, settings, monkeypatch):
    monkeypatch.setattr(insights, "_RUN_LIMIT", 3)
    monkeypatch.setattr(insights, "_SAMPLE_LIMIT", 1)
    for i in range(4):
        add(settings, created=T - 8 * DAY - i)
    for i in range(3):
        add(settings, created=T - 120 + i, nodes={"work": {"status": "completed", "tokens": i}})
    report = insights._insights(settings, "east", 7, NOW)
    assert report["previous"] is None and not report["partial"]
    assert report["summary"]["total"] == 3 and report["usage"]["sampled_runs"] == 1
    assert report["usage"]["tokens"] == 2
    add(settings, "cancelled", created=T - 10)
    partial = insights._insights(settings, "east", 7, NOW)
    assert partial["partial"] and partial["summary"]["completed"] == 2
    assert partial["usage"]["tokens"] is None


def test_leaderboards_preserve_global_totals_and_latest_failures(client, settings):
    ids = []
    for i in range(15):
        ids.append(
            add(
                settings,
                "failed",
                created=T - 100 + i,
                wid=f"v{i:02d}",
                nodes={"work": {"status": "completed", "tokens": 7}},
            )
        )
    report = insights._insights(settings, "east", 7, NOW)
    assert len(report["workflows"]) == len(report["agents"]) == 10
    assert report["usage"]["completed_nodes"] == 15
    assert report["usage"]["tokens"] == 15 * 7
    assert [item["id"] for item in report["failures"]] == list(reversed(ids[-5:]))


def test_unreadable_and_oversized_snapshots_preserve_run_counts(client, settings, monkeypatch):
    monkeypatch.setattr(insights, "_SNAPSHOT_LIMIT", 1024)
    add(settings, raw="x" * 1025)
    add(settings, raw="{")
    add(settings, raw="[]")
    add(
        settings,
        nodes={
            "unknown": {
                "status": "completed",
                "duration": -1,
                "cost_usd": float("nan"),
                "tokens": True,
            }
        },
    )
    report = insights._insights(settings, "east", 7, NOW)
    assert report["summary"]["total"] == 4 and report["usage"]["sampled_runs"] == 1
    assert report["usage"]["tokens"] is None and report["usage"]["cost_usd"] is None
    assert report["agents"][0]["median_s"] is None
