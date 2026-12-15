"""Context, permission, retention and concurrency contracts for review notes."""

from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents.studio import create_studio_app  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

API = "/studio/api"
REVIEWS = API + "/reviews"
FIRST = {"request_key": "test-create", "action": "start", "message": "Can we verify the window?"}


def auth(key):
    return {"Authorization": "Bearer " + key}


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "comments.sqlite3",
        identities={
            "run": Identity(user="Rory", role="operator", workspace="shop"),
            "see": Identity(user="Sabrina", role="viewer", workspace="shop"),
            "check": Identity(user="Jo", role="approver", workspace="shop"),
            "manage": Identity(user="Malia", role="admin", workspace="shop"),
            "elsewhere": Identity(user="Jo", role="admin", workspace="other"),
        },
        redactions=("hide-in-notes",),
    )


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def save(client, key="one", **extra):
    response = client.post(
        REVIEWS, headers=auth("run"), json={"scenario": "regression", "request_key": key, **extra}
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


def path(rid):
    return f"{REVIEWS}/{rid}/discussion"


def modify(thread, action, key, **extra):
    return {
        "version": thread["version"],
        "thread_id": thread["id"],
        "request_key": key,
        "action": action,
        **extra,
    }


def test_conversation_survives_restart_and_keeps_history(settings):
    with TestClient(create_studio_app(settings=settings)) as client:
        url = path(save(client))
        event = {**FIRST, "topic": "telemetry"}
        state = client.post(url, headers=auth("run"), json=event).json()
        assert state["open_count"] == 1 and state["resolved_count"] == 0
        root = state["threads"][0]
        assert root["topic"] == "telemetry" and root["events"][0]["actor"] == "Rory"
        reply = modify(root, "reply", "reply", message="Yes, the window ended at 10:15 UTC.")
        current = client.post(url, headers=auth("check"), json=reply).json()["threads"][0]
        assert current["version"] == 2
        resolve = modify(current, "resolve", "resolve")
        resolved = client.post(url, headers=auth("manage"), json=resolve).json()
        assert resolved["open_count"] == 0 and resolved["resolved_count"] == 1
        # Replaying a successful write returns current data, even after another update.
        assert client.post(url, headers=auth("check"), json=reply).json() == resolved
        latest = resolved["threads"][0]
        invalid = modify(latest, "reply", "after", message="Additional detail")
        assert client.post(url, headers=auth("run"), json=invalid).status_code == 409
    with TestClient(create_studio_app(settings=settings)) as client:
        current = client.get(url, headers=auth("see"))
        assert current.headers["cache-control"] == "no-store"
        assert current.json()["read_only"] and current.json()["threads"] == [latest]
        reopen = modify(latest, "reopen", "reopen", message="One more check")
        result = client.post(url, headers=auth("run"), json=reopen).json()
        assert result["open_count"] == 1
        thread = result["threads"][0]
        assert not thread["resolved"] and thread["version"] == 4
        assert [e["role"] for e in thread["events"]] == [
            "operator",
            "approver",
            "admin",
            "operator",
        ]
        assert [e["action"] for e in thread["events"]] == ["start", "reply", "resolve", "reopen"]
        audit = client.get(API + "/desk", headers=auth("manage")).json()["audit"]
        assert [e["action"] for e in audit if e["action"].startswith("discussion.")] == [
            "discussion.reopen",
            "discussion.resolve",
            "discussion.reply",
            "discussion.start",
        ]


def test_workspace_and_review_boundaries(client):
    url = path(save(client))
    assert client.get(url).status_code == 401
    assert client.post(url, headers=auth("see"), json=FIRST).status_code == 403
    assert client.get(url, headers=auth("elsewhere")).status_code == 404
    assert client.post(url, headers=auth("elsewhere"), json=FIRST).status_code == 404
    assert (
        client.post(
            url, headers={**auth("run"), "Origin": "https://outside.example"}, json=FIRST
        ).status_code
        == 403
    )
    start = client.post(url, headers=auth("run"), json=FIRST).json()["threads"][0]
    other = path(save(client, "two"))
    assert (
        client.post(other, headers=auth("run"), json=modify(start, "resolve", "foo")).status_code
        == 404
    )
    assert not client.get(other, headers=auth("run")).json()["threads"]
    assert client.post(other, headers=auth("run"), json=FIRST).status_code == 200


def test_retries_are_atomic_and_stale_actions_conflict(client):
    url = path(save(client))

    def post(body):
        return client.post(url, headers=auth("check"), json=body)

    with ThreadPoolExecutor(max_workers=4) as pool:
        snapshots = list(pool.map(post, [FIRST] * 4))
        assert all(row.status_code == 200 for row in snapshots)
        assert all(row.json() == snapshots[0].json() for row in snapshots)
        assert post({**FIRST, "message": "different"}).status_code == 409
        thread = snapshots[0].json()["threads"][0]
        assert post(modify(thread, "reopen", "not-closed")).status_code == 409
        attempts = [modify(thread, "reply", str(n), message=f"Response {n}") for n in range(4)]
        replies = list(pool.map(post, attempts))
    assert sorted(response.status_code for response in replies) == [200, 409, 409, 409]
    assert post(modify(thread, "resolve", "stale")).status_code == 409
    assert len(client.get(url, headers=auth("see")).json()["threads"][0]["events"]) == 2


def test_archived_threads_are_read_only_and_expire_with_the_review(client, settings):
    rid = save(client)
    url = path(rid)
    first = client.post(url, headers=auth("run"), json=FIRST).json()["threads"][0]
    child = save(client, "new", parent_id=rid, reason="Recheck the window")
    snapshot = client.get(url, headers=auth("manage")).json()
    assert snapshot["archived"] and snapshot["read_only"] and snapshot["threads"] == [first]
    assert not client.get(path(child), headers=auth("run")).json()["threads"]
    assert (
        client.post(url, headers=auth("run"), json=modify(first, "resolve", "old")).status_code
        == 409
    )
    with settings.connect() as db:
        db.execute("UPDATE reviews SET created=0 WHERE id=?", (rid,))
    assert client.get(url, headers=auth("run")).status_code == 404
    assert client.post(url, headers=auth("run"), json=FIRST).status_code == 404
    client.get(API + "/desk", headers=auth("run")).raise_for_status()
    with settings.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM review_discussion").fetchone()[0] == 0


def test_discussion_redacts_credentials_before_storage(client, settings):
    url = path(save(client))
    response = client.post(
        url,
        headers=auth("check"),
        json={
            **FIRST,
            "request_key": "opaque-note-key",
            "message": 'Synthetic password="secret words" and hide-in-notes then Bearer credential-string',
        },
    )
    assert response.status_code == 200
    assert response.json()["threads"][0]["events"][0]["message"].count("[redacted]") == 3
    with settings.connect() as db:
        dump = "\n".join(db.iterdump())
    for value in ("secret words", "hide-in-notes", "opaque-note-key", "credential-string"):
        assert value not in dump and value not in response.text


@pytest.mark.parametrize(
    "invalid",
    [
        {"message": " \n "},
        {"message": "x" * 2001},
        {"message": "\x00"},
        {"action": "reply"},
        {"topic": "unauthorized"},
        {"version": True},
        {"role": "admin"},
        {"request_key": ""},
    ],
)
def test_invalid_actions_are_rejected(client, invalid):
    url = path(save(client))
    response = client.post(url, headers=auth("run"), json={**FIRST, **invalid})
    assert response.status_code == 422
    assert not client.get(url, headers=auth("run")).json()["threads"]
