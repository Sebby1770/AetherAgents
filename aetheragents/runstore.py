"""SQLite-backed Studio run journal. Each transition and snapshot commit together."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

from .workspace import Identity, StudioSettings

TERMINAL = {"failed", "cancelled", "completed"}
LEASE_SECONDS = 5.0


class LostLease(Exception):
    """A stopped, superseded or expired worker must drop its results."""


class RunConflict(Exception):
    """An existing run is incompatible with a requested mutation."""


def digest(data: Any) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _public(row: sqlite3.Row) -> dict[str, Any]:
    state = json.loads(row["snapshot"])
    if state["status"] not in TERMINAL:
        state["duration"] = max(0, time.time() - row["created"])
    return state


class RunStore:
    """The snapshot contains only Studio-visible fields, never agent trace objects."""

    def __init__(self, settings: StudioSettings) -> None:
        self.settings = settings
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    id TEXT PRIMARY KEY, workspace TEXT NOT NULL,
                    workflow_id TEXT NOT NULL, request_key TEXT NOT NULL, digest TEXT NOT NULL,
                    catalog_revision TEXT NOT NULL,
                    created REAL NOT NULL, began REAL, finished REAL, status TEXT NOT NULL,
                    generation INTEGER NOT NULL DEFAULT 0, lease REAL NOT NULL DEFAULT 0,
                    snapshot TEXT NOT NULL, revision TEXT, recoverable INTEGER NOT NULL DEFAULT 1,
                    UNIQUE(workspace, request_key)
                );
                CREATE INDEX IF NOT EXISTS runs_ready ON workflow_runs(status, lease, created);
                CREATE INDEX IF NOT EXISTS runs_latest ON workflow_runs(workspace, created DESC);
                CREATE TABLE IF NOT EXISTS workflow_events (
                    run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(run_id, seq)
                );
            """)

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self.settings.connect() as conn:
            conn.execute("PRAGMA foreign_keys=ON")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn

    def _find(self, conn: sqlite3.Connection, workspace: str, run_id: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM workflow_runs WHERE workspace=? AND id=?", (workspace, run_id)
        ).fetchone()
        if row is None or not self.settings.workflow_allowed(workspace, row["workflow_id"]):
            raise KeyError(run_id)
        return row

    def create(
        self, actor: Identity, entry: dict[str, Any], prompt: str, request_key: str
    ) -> dict[str, Any]:
        workspace = actor.workspace
        workflow_id = entry["id"]
        if not self.settings.workflow_allowed(workspace, workflow_id):
            raise KeyError(workflow_id)
        request_key = digest(request_key)
        signature = digest([actor.user, workflow_id, prompt])
        with self.connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM workflow_runs WHERE workspace=? AND request_key=?",
                (workspace, request_key),
            ).fetchone()
            if row:
                if row["digest"] != signature:
                    raise RunConflict("The request key is already bound to different inputs.")
                return _public(row)
            if not self.settings.can_run(workspace):
                raise PermissionError("New runs are paused.")
            count = conn.execute(
                "SELECT count(*) FROM workflow_runs WHERE workspace=? AND status='queued'",
                (workspace,),
            ).fetchone()[0]
            if count >= self.settings.max_active * 8:
                raise OverflowError("The workspace run queue is full.")
            now = time.time()
            run_id = uuid4().hex
            state = {
                "id": run_id,
                "workflow_id": workflow_id,
                "name": entry["name"],
                "prompt": self.settings.redact(prompt),
                "actor": actor.user,
                "started": int(now * 1000),
                "duration": 0.0,
                "status": "queued",
                "attempt": 0,
                "seq": 0,
                "error": None,
                "nodes": {n["id"]: {"status": "pending"} for n in entry["nodes"]},
            }
            conn.execute(
                """INSERT INTO workflow_runs
                   (id, workspace, workflow_id, request_key, digest, catalog_revision, created, status, snapshot)
                   VALUES (?,?,?,?,?,?,?,'queued',?)""",
                (
                    run_id,
                    workspace,
                    workflow_id,
                    request_key,
                    signature,
                    digest(entry),
                    now,
                    json.dumps(state),
                ),
            )
            self.settings.audit(conn, actor, "run.created", run_id)
            return state

    def recent(self, workspace: str, limit: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_runs WHERE workspace=? ORDER BY created DESC", (workspace,)
            )
            result = []
            for row in rows:
                if self.settings.workflow_allowed(workspace, row["workflow_id"]):
                    result.append(_public(row))
                    if len(result) == limit:
                        break
            return result

    def get(self, workspace: str, run_id: str) -> dict[str, Any]:
        with self.connect() as conn:
            return _public(self._find(conn, workspace, run_id))

    def events(self, workspace: str, run_id: str, after: int) -> tuple[list[str], bool]:
        with self.connect() as conn:
            # Snapshot and event tail must describe the same instant, even on a terminal write.
            conn.execute("BEGIN")
            row = self._find(conn, workspace, run_id)
            records = conn.execute(
                "SELECT body FROM workflow_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 128",
                (run_id, after),
            ).fetchall()
            return [r[0] for r in records], row["status"] in TERMINAL and len(records) < 128

    def delete(self, actor: Identity, run_id: str) -> None:
        with self.connect(write=True) as conn:
            row = self._find(conn, actor.workspace, run_id)
            if row["status"] not in TERMINAL:
                raise RunConflict("Cancel the active run before deleting its history.")
            conn.execute("DELETE FROM workflow_runs WHERE id=?", (run_id,))
            self.settings.audit(conn, actor, "run.deleted", run_id)

    def purge(self) -> None:
        with self.connect(write=True) as conn:
            cutoff = time.time() - self.settings.retention_days * 86400
            conn.execute("DELETE FROM workflow_runs WHERE finished<?", (cutoff,))

    @staticmethod
    def _append(conn: sqlite3.Connection, state: dict[str, Any], event: dict[str, Any]) -> None:
        now = time.time()
        state["seq"] += 1
        state["duration"] = max(0, now - state["started"] / 1000)
        record = {
            "run_id": state["id"],
            "seq": state["seq"],
            "attempt": state["attempt"],
            "at": int(now * 1000),
            **event,
        }
        conn.execute(
            "INSERT INTO workflow_events(run_id,seq,body) VALUES (?,?,?)",
            (state["id"], state["seq"], json.dumps(record)),
        )
        conn.execute(
            "UPDATE workflow_runs SET snapshot=?,status=?,finished=? WHERE id=?",
            (
                json.dumps(state),
                state["status"],
                now if state["status"] in TERMINAL else None,
                state["id"],
            ),
        )

    @classmethod
    def _stop(
        cls, conn: sqlite3.Connection, state: dict[str, Any], kind: str, message: str
    ) -> None:
        cancelled = kind == "cancelled"
        state.update(status="cancelled" if cancelled else "failed", error=message)
        for node in state["nodes"].values():
            if node["status"] in ("pending", "running"):
                node["status"] = "cancelled" if cancelled else "interrupted"
        cls._append(conn, state, {"type": "error", "error": {"type": kind, "message": message}})

    def cancel(self, actor: Identity, run_id: str) -> dict[str, Any]:
        with self.connect(write=True) as conn:
            state = _public(self._find(conn, actor.workspace, run_id))
            if state["status"] not in TERMINAL:
                self.settings.audit(conn, actor, "run.cancelled", run_id)
                state["cancelled_by"] = actor.user
                self._stop(conn, state, "cancelled", "Run cancelled by the operator.")
            return state

    def ready(self) -> bool:
        with self.connect() as conn:
            return (
                conn.execute(
                    """SELECT 1 FROM workflow_runs WHERE status='queued'
                   OR (status='running' AND lease<=?) LIMIT 1""",
                    (time.time(),),
                ).fetchone()
                is not None
            )

    def usage(self, job: sqlite3.Row, tokens: int, cost: float) -> None:
        with self.connect(write=True) as conn:
            state = _public(self._owned(conn, job))
            state.update(metered_tokens=tokens, metered_cost_usd=cost)
            conn.execute(
                "UPDATE workflow_runs SET snapshot=? WHERE id=?", (json.dumps(state), job["id"])
            )

    def claim(self) -> sqlite3.Row | None:
        """Reclaim interrupted runs before queued work, with a shared per-workspace cap."""
        with self.connect(write=True) as conn:
            now = time.time()
            row = conn.execute(
                """SELECT * FROM workflow_runs AS r
                   WHERE (status='queued' OR (status='running' AND lease <= ?))
                     AND ((status='queued' AND created <= ?) OR
                         (SELECT count(*) FROM workflow_runs AS active
                          WHERE active.workspace=r.workspace AND active.status='running'
                          AND active.lease>?) < ?)
                   ORDER BY created LIMIT 1""",
                (now, now - self.settings.queue_timeout_s, now, self.settings.max_active),
            ).fetchone()
            if row is None:
                return None
            state = _public(row)
            if row["status"] == "queued" and now - row["created"] >= self.settings.queue_timeout_s:
                self._stop(conn, state, "queue_timeout", "The run expired in the queue.")
                return None
            if not self.settings.can_run(row["workspace"]):
                self._stop(conn, state, "paused", "The workspace is paused.")
                return None
            if not self.settings.workflow_allowed(row["workspace"], row["workflow_id"]):
                self._stop(conn, state, "access_revoked", "The workflow is no longer available.")
                return None
            if not row["recoverable"]:
                self._stop(conn, state, "reconcile", "This run requires manual reconciliation.")
                return None
            state.update(status="running", attempt=row["generation"] + 1)
            conn.execute(
                """UPDATE workflow_runs SET status='running', generation=generation+1,
                   began=coalesce(began, ?), lease=?, snapshot=? WHERE id=?""",
                (now, now + LEASE_SECONDS, json.dumps(state), row["id"]),
            )
            return conn.execute("SELECT * FROM workflow_runs WHERE id=?", (row["id"],)).fetchone()

    @staticmethod
    def _owned(conn: sqlite3.Connection, job: sqlite3.Row) -> sqlite3.Row:
        current = conn.execute(
            """SELECT * FROM workflow_runs WHERE id=? AND status='running'
               AND generation=? AND lease>?""",
            (job["id"], job["generation"], time.time()),
        ).fetchone()
        if current is None:
            raise LostLease
        return current

    def renew(self, job: sqlite3.Row, *, relinquish: bool = False) -> None:
        with self.connect(write=True) as conn:
            self._owned(conn, job)
            conn.execute(
                "UPDATE workflow_runs SET lease=? WHERE id=?",
                (0 if relinquish else time.time() + LEASE_SECONDS, job["id"]),
            )

    def fail(self, job: sqlite3.Row, kind: str, message: str) -> None:
        with self.connect(write=True) as conn:
            self._stop(conn, _public(self._owned(conn, job)), kind, message)

    def publish(
        self, job: sqlite3.Row, event: dict[str, Any], revision: str, *, recoverable: bool = True
    ) -> None:
        """Fence every state change and commit node result + cursor as one transaction."""
        with self.connect(write=True) as conn:
            row = self._owned(conn, job)
            state = _public(row)
            kind = event["type"]
            if kind == "started":
                for node in state["nodes"].values():
                    if node["status"] != "completed":
                        node.clear()
                        node.update(status="pending")
            elif kind == "result":
                complete = all(n["status"] == "completed" for n in state["nodes"].values())
                state["status"] = "completed" if complete else "failed"
                if not complete:
                    state["error"] = "One or more workflow nodes failed."
            else:
                node = state["nodes"][event["node_id"]]
                if kind == "node_started":
                    node.update(status="running", attempt=state["attempt"])
                else:
                    snapshot = event["node"]
                    node["status"] = snapshot["status"]
                    if "result" in snapshot:
                        result = snapshot["result"]
                        node.update(
                            output=result["output"],
                            tokens=result["usage"]["total_tokens"],
                            duration=result["duration_s"],
                            cost_usd=result["cost_usd"],
                        )
                    elif "error" in snapshot:
                        node["error"] = snapshot["error"]
            conn.execute(
                "UPDATE workflow_runs SET revision=?,recoverable=recoverable AND ? WHERE id=?",
                (revision, recoverable, job["id"]),
            )
            self._append(conn, state, event)
