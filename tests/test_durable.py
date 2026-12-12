"""Studio clients can detach without owning server work or its checkpoint."""

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents import Agent, MockProvider, WorkflowGraph, studio  # noqa: E402
from aetheragents.runstore import LostLease, RunStore  # noqa: E402
from aetheragents.server import create_app  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

BASE = "/studio/api/runs"
TASK = {"workflow_id": "release-plan", "prompt": "First deployment", "request_key": "abc"}
OWNER = Identity(user="alice", workspace="acme", role="admin")
OTHER = Identity(user="bob", workspace="beta", role="operator")
DEMO = studio._catalog_entry(studio._TEMPLATES[1])


def headers(key):
    return {"Authorization": f"Bearer {key}"}


def events(client, path):
    response = client.get(path + "/events")
    assert response.status_code == 200
    return [json.loads(line) for line in response.iter_lines()]


def wait_until(check, timeout=3):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= deadline:
            pytest.fail("Timed out waiting for the durable worker.")
        time.sleep(0.01)


@pytest.fixture
def fast_demos(monkeypatch):
    monkeypatch.setattr(studio, "_STAGE_LATENCY_S", dict.fromkeys(studio._STAGE_LATENCY_S, 0))


def test_deduplication_and_exact_journal_tail(tmp_path, fast_demos):
    settings = StudioSettings(database=tmp_path / "runs.db", redactions=("private-test-value",))
    task = {**TASK, "prompt": "Plan private-test-value"}
    with TestClient(studio.create_studio_app(settings=settings)) as client:
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: client.post(BASE, json=task), range(4)))
        assert {r.status_code for r in responses} == {202}
        (run_id,) = {r.json()["id"] for r in responses}
        assert client.post(BASE, json=TASK).status_code == 409
        path = f"{BASE}/{run_id}"
        journal = events(client, path)
        assert [e["seq"] for e in journal] == list(range(1, 11))
        assert {e["run_id"] for e in journal} == {run_id}
        assert journal[0]["type"] == "started" and journal[-1]["type"] == "result"
        assert "private-test-value" not in json.dumps(journal)
        for cursor in range(11):
            lines = client.get(path + f"/events?after={cursor}").iter_lines()
            assert [json.loads(line) for line in lines] == journal[cursor:]
        assert client.get(path + "/events?after=11").status_code == 409
        result = client.get(path).json()
        assert result["status"] == "completed" and result["attempt"] == 1
        assert result["prompt"] == "Plan [redacted]"
        assert result["nodes"]["editor"]["cost_usd"] == 0.0
        assert client.get(BASE).json() == {"runs": [result]}
    with TestClient(studio.create_studio_app(settings=settings)) as client:
        assert client.get(path).json() == result
        assert events(client, path) == journal


def test_workspace_roles_pause_and_retention(tmp_path, fast_demos):
    settings = StudioSettings(
        database=tmp_path / "runs.db",
        identities={
            "alice": OWNER,
            "bob": OTHER,
            "viewer": Identity(workspace="acme", user="eve", role="viewer"),
        },
    )
    with TestClient(studio.create_studio_app(settings=settings)) as client:
        assert client.get(BASE).status_code == 401
        client.headers.update(headers("alice"))
        path = BASE + "/" + client.post(BASE, json=TASK).json()["id"]
        events(client, path)
        assert client.get(BASE, headers=headers("bob")).json() == {"runs": []}
        for url in (path, path + "/events"):
            assert client.get(url, headers=headers("bob")).status_code == 404
        assert client.post(path + "/cancel", headers=headers("bob")).status_code == 404
        assert client.get(path, headers=headers("viewer")).status_code == 200
        assert client.post(BASE, headers=headers("viewer"), json=TASK).status_code == 403
        assert client.post(path + "/cancel", headers=headers("viewer")).status_code == 403
        assert client.delete(path, headers=headers("viewer")).status_code == 403
        settings.pause(OWNER, True)
        assert client.post(BASE, json={**TASK, "request_key": "paused"}).status_code == 403
        assert client.post(BASE, json=TASK).json()["status"] == "completed"
        assert client.delete(path).status_code == 200
        assert client.get(path).status_code == 404
        with settings.connect() as db:
            assert not db.execute("SELECT 1 FROM workflow_events").fetchall()
            assert {r["action"] for r in db.execute("SELECT * FROM studio_audit")} >= {
                "run.created",
                "run.deleted",
                "admission.paused",
            }


def test_forced_interruption_reuses_committed_nodes_on_boot(tmp_path, monkeypatch):
    settings = StudioSettings(database=tmp_path / "runs.db")
    seen = []
    entered = threading.Event()
    original = studio._StudioProvider.complete

    async def interrupted(self, messages, **kwargs):
        seen.append(self._stage)
        if self._stage == "researcher" and not entered.is_set():
            entered.set()
            await asyncio.Event().wait()
        return await original(self, messages, **kwargs)

    monkeypatch.setattr(studio, "_STAGE_LATENCY_S", dict.fromkeys(studio._STAGE_LATENCY_S, 0))
    monkeypatch.setattr(studio._StudioProvider, "complete", interrupted)
    with TestClient(studio.create_studio_app(settings=settings)) as client:
        path = BASE + "/" + client.post(BASE, json=TASK).json()["id"]
        assert entered.wait(3)
        wait_until(lambda: client.get(path).json()["nodes"]["analyst"]["status"] == "completed")
    # No client reconnect required. Lifespan startup alone reclaims the job.
    with TestClient(studio.create_studio_app(settings=settings)) as client:
        wait_until(lambda: seen.count("editor") == 1)
        journal = events(client, path)
        starts = [e for e in journal if e["type"] == "started"]
        assert [e["attempt"] for e in starts] == [1, 2]
        assert set(starts[1]["reused"]) == {"intake", "analyst"}
        assert seen.count("analyst") == seen.count("intake") == 1
        assert seen.count("researcher") == 2
        assert client.get(path).json()["status"] == "completed"


def test_expired_generation_cannot_publish_and_queued_jobs_are_scoped(tmp_path):
    settings = StudioSettings(database=tmp_path / "runs.db", max_active=1)
    store = RunStore(settings)
    store.create(OWNER, DEMO, "first", "one")
    store.create(OWNER, DEMO, "second", "two")
    store.create(OTHER, DEMO, "third", "one")
    with ThreadPoolExecutor(max_workers=3) as pool:
        claims = [job for job in pool.map(lambda _: store.claim(), range(3)) if job]
    assert len(claims) == 2
    assert {j["workspace"] for j in claims} == {"acme", "beta"}
    job = next(j for j in claims if j["workspace"] == "acme")
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET lease=0 WHERE id=?", (job["id"],))
    next_job = store.claim()
    assert next_job["generation"] == 2 and next_job["id"] == job["id"]
    with pytest.raises(LostLease):
        store.publish(job, {"type": "node_started", "node_id": "intake"}, "revision")
    with pytest.raises(LostLease):
        store.fail(job, "stale", "This must not be recorded.")
    assert store.events(OWNER.workspace, job["id"], 0) == ([], False)
    store.cancel(OWNER, job["id"])
    settings.pause(OWNER, True)
    assert store.claim() is None
    assert store.recent(OWNER.workspace, 1)[0]["error"] == "The workspace is paused."
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET finished=0 WHERE status='cancelled'")
    store.purge()
    with pytest.raises(KeyError):
        store.get(OWNER.workspace, job["id"])


def test_explicit_cancellation_fences_worker_and_drains_active_node(tmp_path, monkeypatch):
    settings = StudioSettings(database=tmp_path / "runs.db")
    started, cleaned = threading.Event(), threading.Event()

    async def pause(self, messages, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(studio._StudioProvider, "complete", pause)
    with TestClient(studio.create_studio_app(settings=settings)) as client:
        path = BASE + "/" + client.post(BASE, json=TASK).json()["id"]
        assert started.wait(3)
        assert client.delete(path).status_code == 409
        cancelled = client.post(path + "/cancel").json()
        assert cancelled["status"] == "cancelled"
        assert client.post(path + "/cancel").json() == cancelled
        assert cleaned.wait(3)
        assert events(client, path)[-1]["error"]["type"] == "cancelled"
        assert client.get(path).json() == cancelled


def test_custom_factory_leakage_and_unknown_price_rejection(tmp_path, monkeypatch):
    calls = []

    def reply(messages):
        calls.append(1)
        return "output secret=never-present"

    def build():
        agent = Agent("worker", MockProvider(handler=reply), instructions="private-instruction")
        return WorkflowGraph([agent], [{"id": "first", "agent": "worker"}])

    monkeypatch.setattr(studio, "_load_factory", lambda *_: build)
    settings = StudioSettings(database=tmp_path / "runs.db", max_cost_usd=1)
    app = studio.create_studio_app("workflow.py", settings=settings)
    with TestClient(app) as client:
        workflow = client.get("/studio/api/workflows").json()["workflows"][0]
        task = {**TASK, "workflow_id": workflow["id"]}
        path = BASE + "/" + client.post(BASE, json=task).json()["id"]
        assert events(client, path)[-1]["error"]["type"] == "budget_exceeded"
        assert calls == []
        settings.max_cost_usd = None
        task["request_key"] = "second"
        path = BASE + "/" + client.post(BASE, json=task).json()["id"]
        journal = json.dumps(events(client, path))
        assert "private-instruction" not in journal and "never-present" not in journal
        assert calls == [1]
        assert "output [redacted]" in journal


def test_queue_timeout_execution_timeout_and_run_wide_token_cap(tmp_path, fast_demos):
    settings = StudioSettings(database=tmp_path / "runs.db", max_tokens=1)
    store = RunStore(settings)
    state = store.create(OWNER, DEMO, "expired", "expiring")
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET created=0")
    assert store.claim() is None
    assert "queue" in store.get(OWNER.workspace, state["id"])["error"]
    with TestClient(create_app({}, studio_settings=settings, request_timeout_s=2)) as client:
        path = BASE + "/" + client.post(BASE, json=TASK).json()["id"]
        assert events(client, path)[-1]["error"]["type"] == "budget_exceeded"
        assert client.get(path).json()["metered_tokens"] > 1
    with TestClient(create_app({}, studio_settings=settings, request_timeout_s=1e-8)) as client:
        path = BASE + "/" + client.post(BASE, json={**TASK, "request_key": "timeout"}).json()["id"]
        assert events(client, path)[-1]["error"]["type"] == "timeout"


def test_queued_run_with_changed_catalog_fails_without_execution(tmp_path, monkeypatch):
    settings = StudioSettings(database=tmp_path / "runs.db")
    store = RunStore(settings)
    local = Identity(user="local", workspace="local", role="admin")
    key = "credential-must-never-appear-in-history"
    run = store.create(local, {**DEMO, "revision": "outdated"}, "verify revision", key)
    calls = []

    def unexpected(*args, **kwargs):
        calls.append(1)
        raise AssertionError("An unapproved revision was executed")

    monkeypatch.setattr(studio, "_build_graph", unexpected)
    with TestClient(studio.create_studio_app(settings=settings)) as client:
        path = BASE + "/" + run["id"]
        journal = events(client, path)
        assert len(journal) == 1
        assert journal[0]["error"]["type"] == "reconcile"
        assert "catalog changed" in journal[0]["error"]["message"]
        assert client.get(path).json()["status"] == "failed"
        assert calls == []
    with settings.connect() as db:
        request_key = db.execute("SELECT request_key FROM workflow_runs").fetchone()[0]
        assert len(request_key) == 64 and key not in request_key
        assert key not in "\n".join(db.iterdump())


def test_interrupted_run_with_redacted_dependency_requires_manual_review(tmp_path):
    settings = StudioSettings(database=tmp_path / "runs.db")
    store = RunStore(settings)
    run = store.create(OWNER, DEMO, "safe", "redacted")
    job = store.claim()
    store.publish(
        job,
        {
            "type": "node_completed",
            "node_id": "intake",
            "node": {
                "status": "completed",
                "result": {
                    "output": "[redacted]",
                    "usage": {"total_tokens": 1},
                    "duration_s": 0.1,
                    "cost_usd": 0.0,
                },
            },
        },
        "initial",
        recoverable=False,
    )
    store.renew(job, relinquish=True)
    assert store.claim() is None
    assert store.get(OWNER.workspace, run["id"])["status"] == "failed"
    tail, done = store.events(OWNER.workspace, run["id"], 1)
    assert done and len(tail) == 1
    assert json.loads(tail[0])["error"]["type"] == "reconcile"


def test_shutdown_wins_when_dispatcher_wakes_in_same_loop_turn(tmp_path):
    """A job completion may wake the scheduler just as the ASGI lifespan closes."""
    from aetheragents.durable import RunWorker

    async def exercise():
        waiting = asyncio.Event()

        class ObservedEvent(asyncio.Event):
            async def wait(self):
                waiting.set()
                return await super().wait()

        store = RunStore(StudioSettings(database=tmp_path / "shutdown.db"))
        worker = RunWorker(store, {}, None, lambda: lambda: None)
        worker.wakeup = ObservedEvent()
        worker.scheduler = asyncio.create_task(worker._dispatch())
        await asyncio.wait_for(waiting.wait(), timeout=3)
        worker.wakeup.set()
        shutdown = asyncio.create_task(worker.shutdown())
        done, _ = await asyncio.wait({shutdown}, timeout=1)
        try:
            assert shutdown in done, "a simultaneous wakeup swallowed scheduler cancellation"
            await shutdown
            assert worker.scheduler.done()
        finally:
            if not shutdown.done():
                shutdown.cancel()
                await asyncio.gather(shutdown, return_exceptions=True)

    asyncio.run(exercise())
