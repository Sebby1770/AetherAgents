"""Fault injection against a separately committed SQLite sandbox destination."""

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from aetheragents.approvals import ApprovalError, ApprovalStore


def draft(store, workspace="east", review_id="review-1", **changes):
    args = dict(
        review_id=review_id,
        revision="v1",
        policy="rule-7",
        title="Investigate",
        body="Check mobile wallets",
        owner="Checkout",
    )
    args.update(changes)
    return store.request(workspace, "builder", "operator", **args)


def approve(store, item, workspace="east", **changes):
    args = {"approve": True, "digest": item["digest"]}
    args.update(changes)
    return store.decide(workspace, "reviewer", "approver", item["id"], **args)


def test_stale_review_decline_edit_and_expiry_never_issue_a_ticket(tmp_path):
    clock = [2.0]
    store = ApprovalStore(tmp_path / "actions.sqlite", clock=lambda: clock[0])
    old = draft(store)
    assert draft(store) == old
    updated = draft(store, title="Review this instead")
    assert updated["digest"] != old["digest"]
    assert store.get("east", old["id"])["status"] == "superseded"
    with pytest.raises(ApprovalError):
        approve(store, old)
    with pytest.raises(ApprovalError):
        approve(store, updated, digest=old["digest"])
    with pytest.raises(ApprovalError):
        approve(store, updated, approve=False)
    decline = approve(store, updated, approve=False, reason="Needs source counts")
    assert decline["status"] == "declined" and decline["reason"] == "Needs source counts"
    with pytest.raises(ApprovalError):
        approve(store, updated)
    later = draft(store, ttl_s=5)
    clock[0] += 5
    with pytest.raises(ApprovalError):
        approve(store, later)
    assert store.get("east", later["id"])["status"] == "expired"
    live = draft(store, revision="v2")
    store.invalidate("east", "owner", live["review_id"])
    with pytest.raises(ApprovalError):
        approve(store, live)
    with pytest.raises(ApprovalError):
        draft(store)
    assert not store.tickets("east")
    assert "approval.expired" in {row["action"] for row in store.audit("east")}


def test_unauthorized_views_decisions_and_halted_dispatch(tmp_path):
    store = ApprovalStore(tmp_path / "state", separate_approver=True)
    item = draft(store)
    for actor, role in (
        ("viewer", "viewer"),
        ("builder", "admin"),
        ("builder", "approver"),
        ("other", "operator"),
    ):
        with pytest.raises(ApprovalError) as denied:
            store.decide("east", actor, role, item["id"], digest=item["digest"], approve=True)
        assert denied.value.status_code == 403
    with pytest.raises(ApprovalError) as missing:
        approve(store, item, "west")
    assert missing.value.status_code == 404
    assert not store.list("west") and not store.audit("west")
    with pytest.raises(ApprovalError):
        store.set_halted("east", "operator", "operator", True)
    store.set_halted("east", "admin", "admin", True)
    with pytest.raises(ApprovalError):
        approve(store, item)
    assert not store.tickets("east")
    assert not store.halted("west")
    store.set_halted("east", "admin", "admin", False)
    approve(store, item, interrupt=True)
    store.set_halted("east", "admin", "admin", True)
    assert store.reconcile("east", "manager", "approver", item["id"])["status"] == "completed"
    assert len(store.tickets("east")) == 1 and not store.tickets("west")


def test_mutated_database_draft_cannot_be_approved(tmp_path):
    database = tmp_path / "state"
    store = ApprovalStore(database)
    item = draft(store)
    with sqlite3.connect(database) as db:
        db.execute("UPDATE studio_approvals SET payload='{}'")
    with pytest.raises(ApprovalError):
        approve(store, item)
    assert not store.tickets("east")


def test_only_one_claim_wins_across_workers(tmp_path):
    path = tmp_path / "actions.sqlite"
    stores = [ApprovalStore(path) for _ in range(4)]
    item = draft(stores[0])
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda store: approve(store, item), stores * 3))
    tickets = stores[0].tickets("east")
    assert len(tickets) == 1
    assert approve(stores[0], item)["receipt"] == tickets[0]["receipt"]
    events = [row["action"] for row in stores[0].audit("east")]
    assert events.count("approval.dispatching") == events.count("approval.completed") == 1


def test_purge_removes_private_content_and_prevents_acknowledged_duplicates(tmp_path):
    store = ApprovalStore(tmp_path / "actions.sqlite")
    item = draft(store)
    approve(store, item)
    later = draft(store, review_id="pending")
    assert store.purge("west", float("inf")) == 0
    assert store.purge("east", float("inf")) == 1
    assert store.list("east") == [later]
    assert not store.tickets("east")
    with pytest.raises(ApprovalError):
        draft(store)
    assert "mobile wallets" not in str(store.audit("east"))


def test_first_visit_after_retention_does_not_restart_expired_draft_lifetime(tmp_path):
    now = [10.0]
    store = ApprovalStore(tmp_path / "state", clock=lambda: now[0])
    draft(store, ttl_s=5)
    now[0] = 100.0
    assert store.purge("east", before=50.0) == 1
    assert not store.list("east")
    assert not store.tickets("east")


def test_failure_campaign_restarts_retries_and_unknown_receipts(tmp_path, monkeypatch):
    """100 independent runs across four crash windows, checked against the destination."""
    path = tmp_path / "actions.sqlite"
    store = ApprovalStore(path)
    for i in range(100):
        item = draft(store, review_id=f"review-{i}")
        window = i % 4
        with monkeypatch.context() as patch:
            if window == 0:
                # Terminate after durable consent but before claiming dispatch.
                def stopped(*args, **kwargs):
                    raise SystemExit

                patch.setattr(store, "_dispatch", stopped)
                with pytest.raises(SystemExit):
                    approve(store, item)
            elif window == 1:
                # Connector accepted the operation but no local receipt was saved.
                assert approve(store, item, interrupt=True)["status"] == "dispatching"
            elif window == 2:
                # The remote lookup timed out. An automatic resend would be unsafe.
                patch.setattr(store.connector, "lookup", lambda *args: None)
                assert approve(store, item)["status"] == "unknown"
                assert approve(store, item)["status"] == "unknown"
            else:
                # Lost caller acknowledgement after the local commit.
                assert approve(store, item)["status"] == "completed"
        store.close()
        store = ApprovalStore(path)
        restored = approve(store, item)
        assert restored["status"] == "completed"
        assert approve(store, item)["receipt"] == restored["receipt"]
    tickets = store.tickets("east")
    assert len(tickets) == len({row["operation_key"] for row in tickets}) == 100
    assert {t["receipt"] for t in tickets} == {r["receipt"] for r in store.list("east")}


def test_missing_receipt_never_redispatches_even_after_restart(tmp_path, monkeypatch):
    path = tmp_path / "actions.sqlite"
    store = ApprovalStore(path)
    item = draft(store)

    def unavailable(*args):
        raise TimeoutError("secret provider data")

    monkeypatch.setattr(store.connector, "send", unavailable)
    assert approve(store, item)["status"] == "unknown"
    store = ApprovalStore(path)
    assert approve(store, item)["status"] == "unknown"
    assert not store.tickets("east")
    with pytest.raises(ApprovalError):
        draft(store, title="Replacement")
    assert "secret provider data" not in str(store.audit("east"))


def test_actual_process_exit_after_remote_commit(tmp_path):
    path = tmp_path / "process.sqlite"
    store = ApprovalStore(path)
    item = draft(store)
    code = """
import os
import sys

from aetheragents.approvals import ApprovalStore

store = ApprovalStore(sys.argv[1])
send = store.connector.send

def stop_after_acceptance(*args):
    send(*args)
    os._exit(71)

store.connector.send = stop_after_acceptance
store.decide("east", "reviewer", "approver", sys.argv[2], digest=sys.argv[3], approve=True)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(path), item["id"], item["digest"]], timeout=15
    )
    assert result.returncode == 71
    assert store.get("east", item["id"])["status"] == "dispatching"
    accepted = store.tickets("east")
    assert len(accepted) == 1
    assert approve(store, item)["receipt"] == accepted[0]["receipt"]
    assert store.tickets("east") == accepted


def test_isolated_backup_restore_recovers_acknowledged_effect_by_operation_key(tmp_path):
    """Restore the intent journal while keeping the destination's newer receipt."""
    path = tmp_path / "actions.sqlite"
    archive = tmp_path / "at-dispatch.sqlite"
    store = ApprovalStore(path)
    item = draft(store)
    assert approve(store, item, interrupt=True)["status"] == "dispatching"
    with sqlite3.connect(path) as source, sqlite3.connect(archive) as snapshot:
        source.backup(snapshot)
    ticket = store.tickets("east")[0]
    assert approve(store, item)["receipt"] == ticket["receipt"]
    restored = ApprovalStore(archive, sandbox_path=tmp_path / "actions.sqlite.tickets")
    assert approve(restored, item)["receipt"] == ticket["receipt"]
    assert restored.tickets("east") == [ticket]


def test_halt_while_in_flight_preserves_receipt_and_blocks_next_dispatch(tmp_path, monkeypatch):
    import threading

    path = tmp_path / "actions.sqlite"
    worker = ApprovalStore(path)
    operator = ApprovalStore(path)
    first = draft(worker)
    second = draft(worker, review_id="second")
    claimed = threading.Event()
    release = threading.Event()
    send = worker.connector.send

    def delayed(*args):
        claimed.set()
        assert release.wait(10)
        return send(*args)

    monkeypatch.setattr(worker.connector, "send", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(approve, worker, first)
        try:
            assert claimed.wait(5)
            operator.set_halted("east", "incident-lead", "admin", True)
            with pytest.raises(ApprovalError):
                approve(operator, second)
        finally:
            release.set()
        assert future.result()["status"] == "completed"
    assert len(operator.tickets("east")) == 1
    assert operator.get("east", second["id"])["status"] == "pending"


def test_pre_dispatch_recovery_rechecks_reviewer_permission_and_expiry(tmp_path, monkeypatch):
    now = [10.0]
    store = ApprovalStore(tmp_path / "state", clock=lambda: now[0])
    proposal = draft(store, ttl_s=5)

    def stop(*args, **kwargs):
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(store, "_dispatch", stop)
        with pytest.raises(SystemExit):
            approve(store, proposal)
    assert store.get("east", proposal["id"])["status"] == "approved"
    for actor, role in (("reviewer", "viewer"), ("other", "approver")):
        with pytest.raises(ApprovalError) as error:
            store.decide(
                "east", actor, role, proposal["id"], digest=proposal["digest"], approve=True
            )
        assert error.value.status_code == 403
    now[0] += 6
    with pytest.raises(ApprovalError):
        approve(store, proposal)
    assert not store.tickets("east")
