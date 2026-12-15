"""Workspace-scoped, versioned discussions attached to saved release reviews."""

from __future__ import annotations

import hashlib
import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .workspace import Identity, StudioSettings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_discussion (
    id INTEGER PRIMARY KEY,
    workspace TEXT NOT NULL,
    review_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    action TEXT NOT NULL,
    topic TEXT,
    actor TEXT NOT NULL,
    role TEXT NOT NULL,
    created REAL NOT NULL,
    message TEXT,
    request_hash TEXT NOT NULL,
    signature TEXT NOT NULL,
    UNIQUE(workspace,review_id,thread_id,version),
    UNIQUE(workspace,review_id,actor,request_hash)
);
CREATE INDEX IF NOT EXISTS review_discussion_history ON review_discussion(workspace,review_id,id);
CREATE TRIGGER IF NOT EXISTS purge_review_discussion AFTER DELETE ON reviews
BEGIN
    DELETE FROM review_discussion WHERE workspace=OLD.workspace AND review_id=OLD.id;
END;
"""


class DiscussionAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    request_key: str = Field(min_length=1, max_length=128)
    action: Literal["start", "reply", "resolve", "reopen"]
    topic: Literal["general", "telemetry", "checks", "policy", "actions"] | None = None
    thread_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    version: int | None = Field(default=None, ge=1, le=2**53 - 1)
    message: str | None = Field(default=None, min_length=1, max_length=2000)

    @model_validator(mode="after")
    def check_shape(self) -> DiscussionAction:
        if self.action == "start":
            if self.thread_id is not None or self.version is not None:
                raise ValueError("New threads receive their identity from the server.")
        elif self.thread_id is None or self.version is None or self.topic is not None:
            raise ValueError("Specify the thread ID and its current version.")
        if self.action in ("start", "reply") and not self.message:
            raise ValueError("A message is required.")
        if self.message and "\x00" in self.message:
            raise ValueError("A message cannot include a null character.")
        return self


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _review(db: sqlite3.Connection, who: Identity, rid: str, days: int) -> bool:
    row = db.execute(
        """SELECT superseded FROM reviews WHERE workspace=? AND id=? AND created>=?
           AND result IS NOT NULL""",
        (who.workspace, rid, time.time() - days * 86400),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Review unavailable.")
    return bool(row["superseded"])


def _snapshot(db: sqlite3.Connection, who: Identity, rid: str, archived: bool) -> dict:
    rows = db.execute(
        """SELECT thread_id,version,topic,actor,role,created,message,action
           FROM review_discussion WHERE workspace=? AND review_id=? ORDER BY id""",
        (who.workspace, rid),
    )
    threads: dict[str, dict] = {}
    for row in rows:
        tid = row["thread_id"]
        if row["action"] == "start":
            threads[tid] = {"id": tid, "topic": row["topic"], "events": []}
        thread = threads[tid]
        thread["version"] = row["version"]
        thread["resolved"] = row["action"] == "resolve"
        thread["updated"] = row["created"]
        thread["events"].append(
            {k: row[k] for k in ("actor", "role", "created", "message", "action")}
        )
    ordered = sorted(threads.values(), key=lambda thread: thread["updated"], reverse=True)
    resolved = sum(t["resolved"] for t in ordered)
    return {
        "read_only": archived or who.role == "viewer",
        "archived": archived,
        "threads": ordered,
        "open_count": len(ordered) - resolved,
        "resolved_count": resolved,
    }


def mount_discussion(app: Any, settings: StudioSettings, authorize: Callable) -> None:
    """Mount after release reviews so retention cleanup can follow their deletion."""
    with settings.connect() as db:
        db.executescript(_SCHEMA)
    viewer = Depends(authorize("viewer"))
    router = APIRouter(prefix="/studio/api/reviews/{rid}")

    @router.get("/discussion")
    def discussion(rid: str, who: Identity = viewer) -> dict:
        with settings.connect() as db:
            db.execute("BEGIN")
            archived = _review(db, who, rid, settings.retention_days)
            return _snapshot(db, who, rid, archived)

    @router.post("/discussion")
    def change(rid: str, body: DiscussionAction, who: Identity = viewer) -> dict:
        if who.role not in ("operator", "approver", "admin"):
            raise HTTPException(403, "Viewers have read-only access to discussions.")
        scope = (who.workspace, rid)
        key = _hash(body.request_key)
        signature = _hash(body.model_dump_json())
        with settings.connect() as db:
            # Bind the review, version check, event and audit record in one transaction.
            db.execute("BEGIN IMMEDIATE")
            archived = _review(db, who, rid, settings.retention_days)
            previous = db.execute(
                """SELECT signature FROM review_discussion
                   WHERE workspace=? AND review_id=? AND actor=? AND request_hash=?""",
                (*scope, who.user, key),
            ).fetchone()
            if previous:
                if previous["signature"] != signature:
                    raise HTTPException(409, "This request key was used for a different action.")
                return _snapshot(db, who, rid, archived)
            if archived:
                raise HTTPException(409, "This review was superseded. Its discussion is read-only.")

            tid = body.thread_id or uuid.uuid4().hex
            if body.action != "start":
                latest = db.execute(
                    """SELECT version, action FROM review_discussion
                       WHERE workspace=? AND review_id=? AND thread_id=?
                       ORDER BY version DESC LIMIT 1""",
                    (*scope, tid),
                ).fetchone()
                if not latest:
                    raise HTTPException(404, "Discussion thread unavailable.")
                if latest["version"] != body.version:
                    raise HTTPException(
                        409, "This thread changed. Refresh the discussion and try again."
                    )
                if (latest["action"] == "resolve") != (body.action == "reopen"):
                    raise HTTPException(
                        409, "Only a resolved thread can be reopened. Reopen it before replying."
                    )
            topic = (body.topic or "general") if body.action == "start" else None
            message = settings.redact(body.message) if body.message else None
            db.execute(
                """INSERT INTO review_discussion
                   (workspace,review_id,thread_id,version,action,topic,actor,role,created,message,
                    request_hash,signature) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    *scope,
                    tid,
                    (body.version or 0) + 1,
                    body.action,
                    topic,
                    who.user,
                    who.role,
                    time.time(),
                    message,
                    key,
                    signature,
                ),
            )
            settings.audit(db, who, f"discussion.{body.action}", rid)
            return _snapshot(db, who, rid, archived)

    app.include_router(router)
