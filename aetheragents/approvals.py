"""Durable approval inbox and a local sandbox with independent ticket receipts.

The HTTP layer supplies the authenticated workspace, actor and role. Creating a
proposal never calls the connector. A positive decision is committed before
dispatch, and a dispatched operation is only ever reconciled by key.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any
from uuid import uuid4


class ApprovalError(Exception):
    """A public, payload-free error suitable for use by the Studio API."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _check_role(actor: str, role: str, required: str) -> None:
    if not actor.strip() or role not in {required, "admin"}:
        raise ApprovalError(403, f"Requires the {required} role.")


def _text(value: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ApprovalError(422, "Invalid ticket or review fields.")
    return value.strip()


def _encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_encode(value).encode()).hexdigest()


class _Database:
    """Serialize short writes locally and across processes, including first claim."""

    def __init__(self, database: str | Path, schema: str):
        self.path = str(database)
        self._memory = None
        self._lock = threading.RLock()
        if self.path == ":memory:":
            self._memory = sqlite3.connect(":memory:", check_same_thread=False)
        else:
            path = Path(database)
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.touch(mode=0o600, exist_ok=True)
        with self.transaction() as db:
            db.executescript(schema)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            db = self._memory or sqlite3.connect(self.path, timeout=8)
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA secure_delete=ON")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    yield db
            finally:
                if db is not self._memory:
                    db.close()

    def close(self) -> None:
        if self._memory is not None:
            self._memory.close()


class SandboxTickets:
    """A separate local destination with a stable receipt per operation key."""

    def __init__(self, database: str | Path):
        self._store = _Database(
            database,
            """
            CREATE TABLE IF NOT EXISTS sandbox_tickets (
                workspace TEXT NOT NULL, operation_key TEXT NOT NULL,
                digest TEXT NOT NULL, receipt TEXT NOT NULL UNIQUE,
                created_at REAL NOT NULL, payload TEXT,
                PRIMARY KEY (workspace, operation_key)
            );
        """,
        )

    def send(self, workspace: str, operation_key: str, digest: str, payload: dict) -> str:
        with self._store.transaction() as db:
            db.execute(
                """INSERT INTO sandbox_tickets VALUES (?,?,?,?,?,?)
                   ON CONFLICT(workspace, operation_key) DO NOTHING""",
                (
                    workspace,
                    operation_key,
                    digest,
                    f"TEST-{uuid4().hex}",
                    time.time(),
                    _encode(payload),
                ),
            )
            row = db.execute(
                "SELECT digest, receipt FROM sandbox_tickets WHERE workspace=? AND operation_key=?",
                (workspace, operation_key),
            ).fetchone()
            if row["digest"] != digest:
                raise ApprovalError(409, "Operation key is bound to a different payload.")
            return row["receipt"]

    def lookup(self, workspace: str, operation_key: str, digest: str) -> str | None:
        with self._store.transaction() as db:
            row = db.execute(
                """SELECT receipt FROM sandbox_tickets
                   WHERE workspace=? AND operation_key=? AND digest=?""",
                (workspace, operation_key, digest),
            ).fetchone()
            return row["receipt"] if row else None

    def tickets(self, workspace: str) -> list[dict]:
        with self._store.transaction() as db:
            rows = db.execute(
                """SELECT operation_key, receipt, created_at, payload FROM sandbox_tickets
                   WHERE workspace=? AND payload IS NOT NULL ORDER BY created_at DESC""",
                (workspace,),
            )
            return [{**row, "payload": json.loads(row["payload"])} for row in rows]

    def redact(self, workspace: str, keys: list[str]) -> None:
        # Retain the deduplication key and receipt even if an old backup is restored.
        with self._store.transaction() as db:
            db.executemany(
                "UPDATE sandbox_tickets SET payload=NULL WHERE workspace=? AND operation_key=?",
                ((workspace, key) for key in keys),
            )

    def close(self) -> None:
        self._store.close()


_SCHEMA = """
    CREATE TABLE IF NOT EXISTS studio_approvals (
        workspace TEXT NOT NULL, id TEXT PRIMARY KEY, review_id TEXT NOT NULL,
        revision TEXT NOT NULL, policy TEXT NOT NULL, operation_key TEXT UNIQUE NOT NULL,
        digest TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
        created_by TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL,
        decided_by TEXT, reason TEXT, receipt TEXT, updated_at REAL NOT NULL,
        consent TEXT
    );
    CREATE INDEX IF NOT EXISTS approval_review ON studio_approvals(workspace,review_id,created_at);
    CREATE TABLE IF NOT EXISTS approval_invalidations (
        workspace TEXT NOT NULL, review_id TEXT NOT NULL, PRIMARY KEY(workspace,review_id)
    );
    CREATE TABLE IF NOT EXISTS approval_controls (
        workspace TEXT PRIMARY KEY, halted INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS studio_audit (
        id INTEGER PRIMARY KEY, workspace TEXT NOT NULL, actor TEXT NOT NULL,
        at REAL NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL
    );
"""


def _binding(row: dict | sqlite3.Row) -> str:
    """Bind the destination, normalized body and scope before a reviewer sees them."""
    return _digest(
        [
            "create_sandbox_ticket",
            row["workspace"],
            row["id"],
            row["review_id"],
            row["revision"],
            row["policy"],
            row["created_by"],
            row["expires_at"],
            row["operation_key"],
            row["payload"],
        ]
    )


def _public(row: sqlite3.Row) -> dict:
    value = dict(row)
    del value["workspace"], value["consent"]
    value["payload"] = json.loads(value["payload"])
    return value


class ApprovalStore:
    """Workspace-scoped immutable ticket proposals with one-use approval."""

    def __init__(
        self,
        database: str | Path,
        *,
        sandbox_path: str | Path | None = None,
        separate_approver: bool = False,
        clock: Callable[[], float] = time.time,
    ):
        self._store = _Database(database, _SCHEMA)
        if sandbox_path is None:
            sandbox_path = ":memory:" if str(database) == ":memory:" else str(database) + ".tickets"
        if str(database) != ":memory:" and Path(database).resolve() == Path(sandbox_path).resolve():
            raise ValueError("Use a separate SQLite file for the sandbox destination.")
        self.connector = SandboxTickets(sandbox_path)
        self.separate_approver = separate_approver
        self._clock = clock

    def close(self) -> None:
        self._store.close()
        self.connector.close()

    def _audit(
        self, db: sqlite3.Connection, workspace: str, actor: str, action: str, subject: str
    ) -> None:
        db.execute(
            "INSERT INTO studio_audit(workspace,actor,at,action,subject) VALUES (?,?,?,?,?)",
            (workspace, actor, self._clock(), "approval." + action, subject),
        )

    def audit(self, workspace: str) -> list[dict]:
        with self._store.transaction() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,actor,at,action,subject FROM studio_audit
                   WHERE workspace=? AND action LIKE 'approval.%' ORDER BY id DESC""",
                    (workspace,),
                )
            ]

    @staticmethod
    def _halted(db: sqlite3.Connection, workspace: str) -> bool:
        row = db.execute(
            "SELECT halted FROM approval_controls WHERE workspace=?", (workspace,)
        ).fetchone()
        return bool(row and row["halted"])

    def halted(self, workspace: str) -> bool:
        with self._store.transaction() as db:
            return self._halted(db, workspace)

    def set_halted(self, workspace: str, actor: str, role: str, halted: bool) -> None:
        _check_role(actor, role, "admin")
        if type(halted) is not bool:
            raise ApprovalError(422, "Expected a boolean control value.")
        with self._store.transaction() as db:
            db.execute("INSERT OR REPLACE INTO approval_controls VALUES (?,?)", (workspace, halted))
            self._audit(db, workspace, actor, "halted" if halted else "open", "sandbox")

    def _transition(
        self, db: sqlite3.Connection, row: sqlite3.Row, actor: str, status: str
    ) -> None:
        db.execute(
            "UPDATE studio_approvals SET status=?, updated_at=? WHERE id=?",
            (status, self._clock(), row["id"]),
        )
        self._audit(db, row["workspace"], actor, status, row["id"])

    def _expire(self, db: sqlite3.Connection, workspace: str) -> None:
        rows = db.execute(
            """SELECT * FROM studio_approvals WHERE workspace=?
               AND status IN ('pending','approved') AND expires_at<=?""",
            (workspace, self._clock()),
        ).fetchall()
        for row in rows:
            self._transition(db, row, "system", "expired")

    @staticmethod
    def _find(db: sqlite3.Connection, workspace: str, approval_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM studio_approvals WHERE workspace=? AND id=?", (workspace, approval_id)
        ).fetchone()
        if row is None:
            raise ApprovalError(404, "Ticket proposal unavailable.")
        if _binding(row) != row["digest"]:
            raise ApprovalError(409, "This proposal no longer matches its original contents.")
        return row

    def get(self, workspace: str, approval_id: str) -> dict:
        with self._store.transaction() as db:
            self._expire(db, workspace)
            return _public(self._find(db, workspace, approval_id))

    def tickets(self, workspace: str) -> list[dict]:
        return self.connector.tickets(workspace)

    def list(self, workspace: str, review_id: str | None = None) -> list[dict]:
        with self._store.transaction() as db:
            self._expire(db, workspace)
            rows = db.execute(
                """SELECT * FROM studio_approvals WHERE workspace=? AND (? IS NULL OR review_id=?)
                   ORDER BY created_at DESC, rowid DESC""",
                (workspace, review_id, review_id),
            )
            return [_public(row) for row in rows]

    def invalidate(
        self, workspace: str, actor: str, review_id: str, *, db: sqlite3.Connection | None = None
    ) -> None:
        """Retire a review in the same transaction that creates its successor."""
        with self._store.transaction() if db is None else nullcontext(db) as tx:
            tx.execute(
                "INSERT OR IGNORE INTO approval_invalidations VALUES (?,?)", (workspace, review_id)
            )
            rows = tx.execute(
                """SELECT * FROM studio_approvals WHERE workspace=? AND review_id=?
                   AND status IN ('pending','approved')""",
                (workspace, review_id),
            ).fetchall()
            for row in rows:
                self._transition(tx, row, actor, "superseded")

    def request(
        self,
        workspace: str,
        actor: str,
        role: str,
        *,
        review_id: str,
        revision: str,
        policy: str,
        title: str,
        body: str,
        owner: str,
        ttl_s: float = 900,
    ) -> dict:
        _check_role(actor, role, "operator")
        if isinstance(ttl_s, bool) or not math.isfinite(ttl_s) or not 0 < ttl_s <= 86400:
            raise ApprovalError(422, "The approval lifetime must be between 0 and 86400 seconds.")
        payload = _encode(
            {
                "destination": "sandbox",
                "title": _text(title, 240),
                "body": _text(body, 8000),
                "owner": _text(owner, 160),
            }
        )
        proposal: dict[str, Any] = {
            "workspace": workspace,
            "id": uuid4().hex,
            "created_by": actor,
            "review_id": _text(review_id, 256),
            "revision": _text(revision, 256),
            "policy": _text(policy, 256),
            "payload": payload,
            "operation_key": uuid4().hex,
        }
        with self._store.transaction() as db:
            now = float(self._clock())
            proposal.update(created_at=now, expires_at=now + ttl_s)
            proposal["digest"] = _binding(proposal)
            review_id = proposal["review_id"]
            if db.execute(
                "SELECT 1 FROM approval_invalidations WHERE workspace=? AND review_id=?",
                (workspace, review_id),
            ).fetchone():
                raise ApprovalError(409, "A newer review is required.")
            self._expire(db, workspace)
            prior = db.execute(
                """SELECT * FROM studio_approvals WHERE workspace=? AND review_id=?
                   AND status IN ('pending','approved','dispatching','unknown','completed')""",
                (workspace, review_id),
            ).fetchone()
            if prior:
                if all(prior[k] == proposal[k] for k in ("revision", "policy", "payload")):
                    return _public(prior)
                if prior["status"] not in {"pending", "approved"}:
                    raise ApprovalError(409, "This review already has a dispatched operation.")
                self._transition(db, prior, actor, "superseded")
            db.execute(
                """INSERT INTO studio_approvals
                   (workspace,id,review_id,revision,policy,operation_key,digest,payload,status,
                    created_by,created_at,expires_at,updated_at)
                   VALUES (:workspace,:id,:review_id,:revision,:policy,:operation_key,:digest,:payload,
                           'pending',:created_by,:created_at,:expires_at,:created_at)""",
                proposal,
            )
            self._audit(db, workspace, actor, "requested", proposal["id"])
            return _public(self._find(db, workspace, proposal["id"]))

    def decide(
        self,
        workspace: str,
        actor: str,
        role: str,
        approval_id: str,
        *,
        digest: str,
        approve: bool,
        reason: str = "",
        interrupt: bool = False,
    ) -> dict:
        """Commit consent and the operation key before attempting a sandbox write.

        interrupt leaves the receipt unrecorded after the sandbox accepts the ticket.
        It exercises the same recovery path as a process exit in that interval.
        """
        _check_role(actor, role, "approver")
        if type(approve) is not bool:
            raise ApprovalError(422, "Expected a boolean decision.")
        reason = _text(reason, 1000) if reason or not approve else ""
        with self._store.transaction() as db:
            self._expire(db, workspace)
            row = self._find(db, workspace, approval_id)
            if digest != row["digest"]:
                raise ApprovalError(409, "Refresh the proposal before deciding.")
            if self.separate_approver and actor == row["created_by"]:
                raise ApprovalError(403, "A different reviewer is required.")
            if row["status"] == "pending":
                if approve and self._halted(db, workspace):
                    raise ApprovalError(409, "Sandbox writes are paused.")
                consent = _digest([digest, actor, reason]) if approve else None
                db.execute(
                    "UPDATE studio_approvals SET decided_by=?,reason=?,consent=? WHERE id=?",
                    (actor, reason, consent, approval_id),
                )
                self._transition(db, row, actor, "approved" if approve else "declined")
                if not approve:
                    return _public(self._find(db, workspace, approval_id))
            elif row["status"] == "declined" and not approve:
                return _public(row)
            elif not approve or row["status"] not in {
                "approved",
                "dispatching",
                "unknown",
                "completed",
            }:
                raise ApprovalError(409, "The proposal is no longer awaiting a decision.")
            elif row["status"] == "completed":
                return _public(row)
        return self._dispatch(workspace, actor, approval_id, interrupt=interrupt)

    def _dispatch(self, workspace: str, actor: str, approval_id: str, *, interrupt: bool) -> dict:
        # Only the worker winning the approved -> dispatching transition can
        # issue a write. All other callers may look up its outcome by key.
        with self._store.transaction() as db:
            self._expire(db, workspace)
            row = self._find(db, workspace, approval_id)
            if row["status"] == "approved":
                if row["decided_by"] != actor or row["consent"] != _digest(
                    [row["digest"], actor, row["reason"]]
                ):
                    raise ApprovalError(403, "Resubmit the original reviewer decision.")
                if self._halted(db, workspace):
                    raise ApprovalError(409, "Sandbox writes are paused.")
                self._transition(db, row, actor, "dispatching")
                send = True
            elif row["status"] in {"dispatching", "unknown", "completed"}:
                send = False
            else:
                raise ApprovalError(409, "The approval is no longer valid.")

        if send:
            try:
                self.connector.send(
                    workspace, row["operation_key"], row["digest"], json.loads(row["payload"])
                )
            except Exception:
                # An exception does not prove that the connector skipped the write.
                return self._lookup(workspace, actor, approval_id)
            if interrupt:
                return self.get(workspace, approval_id)
        return self._lookup(workspace, actor, approval_id)

    def reconcile(self, workspace: str, actor: str, role: str, approval_id: str) -> dict:
        """Resolve an attempted operation without issuing another write."""
        _check_role(actor, role, "approver")
        return self._lookup(workspace, actor, approval_id)

    def _lookup(self, workspace: str, actor: str, approval_id: str) -> dict:
        with self._store.transaction() as db:
            row = self._find(db, workspace, approval_id)
            if row["status"] == "completed":
                return _public(row)
            if row["status"] not in {"dispatching", "unknown"}:
                raise ApprovalError(409, "No dispatched operation to reconcile.")
            try:
                receipt = self.connector.lookup(workspace, row["operation_key"], row["digest"])
            except Exception:
                receipt = None
            if receipt:
                db.execute(
                    "UPDATE studio_approvals SET receipt=? WHERE id=?", (receipt, approval_id)
                )
                self._transition(db, row, actor, "completed")
            elif row["status"] != "unknown":
                self._transition(db, row, actor, "unknown")
            return _public(self._find(db, workspace, approval_id))

    def purge(self, workspace: str, before: float) -> int:
        """Remove terminal content, leaving opaque identifiers for replay protection."""
        with self._store.transaction() as db:
            self._expire(db, workspace)
            rows = db.execute(
                """SELECT id,operation_key,review_id,status FROM studio_approvals WHERE workspace=?
                   AND ((status IN ('completed','declined','superseded') AND updated_at<?)
                        OR (status='expired' AND expires_at<?))""",
                (workspace, before, before),
            ).fetchall()
            if not rows:
                return 0
            self.connector.redact(workspace, [row["operation_key"] for row in rows])
            db.executemany(
                "INSERT OR IGNORE INTO approval_invalidations VALUES (?,?)",
                ((workspace, row["review_id"]) for row in rows if row["status"] == "completed"),
            )
            db.executemany(
                "DELETE FROM studio_approvals WHERE id=?", ((row["id"],) for row in rows)
            )
            return len(rows)
