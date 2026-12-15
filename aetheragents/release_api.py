"""Authenticated release decisions, version history and sandbox handoffs for Studio."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .approvals import ApprovalError, ApprovalStore
from .release import FIXTURES, ReleaseEvidence, fixture, review
from .release_eval import ReviewCase, compare_fixture, fixture_report, pilot_summary
from .workspace import Identity, StudioSettings

Verdict = Literal["HOLD", "ELIGIBLE", "INSUFFICIENT"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class ReviewRequest(Input):
    scenario: str = Field(min_length=1, max_length=40)
    request_key: str = Field(min_length=1, max_length=128)
    parent_id: str | None = Field(default=None, max_length=64)
    reason: str = Field(default="", max_length=400)
    manual_verdict: Verdict | None = None
    omit_changes: bool = False
    replay: str | None = Field(default=None, max_length=131072)


class Decision(Input):
    verdict: Verdict
    reason: str = Field(min_length=1, max_length=600)
    active_seconds: int = Field(ge=0, le=86400)


class Draft(Input):
    title: str = Field(min_length=1, max_length=140)
    body: str = Field(min_length=1, max_length=2000)


class Approve(Input):
    digest: str = Field(min_length=1, max_length=128)
    approve: bool
    reason: str = Field(default="", max_length=400)
    interrupt: bool = False


class Switch(Input):
    control: Literal["runs", "dispatch"]
    paused: bool


def _public(value: Any, settings: StudioSettings) -> Any:
    if isinstance(value, str):
        return settings.redact(value)
    if isinstance(value, list):
        return [_public(item, settings) for item in value]
    if isinstance(value, dict):
        return {key: _public(item, settings) for key, item in value.items()}
    return value


class ReviewStore:
    def __init__(self, settings: StudioSettings) -> None:
        self.settings = settings
        self.approvals = ApprovalStore(settings.database, separate_approver=settings.shared)
        with settings.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS reviews (
                    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, actor TEXT NOT NULL,
                    created REAL NOT NULL, request_key TEXT NOT NULL, signature TEXT NOT NULL,
                    parent_id TEXT, result TEXT, decision TEXT, superseded INTEGER DEFAULT 0,
                    UNIQUE (workspace,actor,request_key)
                );
                CREATE INDEX IF NOT EXISTS review_scope ON reviews(workspace,created);
            """)

    def cutoff(self) -> float:
        return time.time() - self.settings.retention_days * 86400

    def prune(self, workspace: str) -> None:
        before = self.cutoff()
        with self.settings.connect() as db:
            for table, stamp in (("reviews", "created"), ("studio_audit", "at")):
                db.execute(
                    f"DELETE FROM {table} WHERE workspace=? AND {stamp}<?", (workspace, before)
                )
        self.approvals.purge(workspace, before)

    @staticmethod
    def expand(row: sqlite3.Row) -> dict[str, Any]:
        return {
            **json.loads(row["result"]),
            "id": row["id"],
            "created": row["created"],
            "actor": row["actor"],
            "parent_id": row["parent_id"],
            "superseded": bool(row["superseded"]),
            "decision": json.loads(row["decision"]) if row["decision"] else None,
        }

    def get(self, workspace: str, rid: str) -> dict[str, Any]:
        with self.settings.connect() as db:
            row = db.execute(
                "SELECT * FROM reviews WHERE workspace=? AND id=? AND created>=? AND result IS NOT NULL",
                (workspace, rid, self.cutoff()),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Review unavailable.")
            return self.expand(row)

    def reserve_review(
        self, who: Identity, body: ReviewRequest, rid: str, ttl: float
    ) -> dict | None:
        signature = hashlib.sha256(
            body.model_dump_json(exclude={"replay"} if body.replay is None else set()).encode()
        ).hexdigest()
        request_digest = hashlib.sha256(body.request_key.encode()).hexdigest()
        key = (who.workspace, who.user, request_digest)
        with self.settings.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "DELETE FROM reviews WHERE workspace=? AND created<?",
                (who.workspace, self.cutoff()),
            )
            row = db.execute(
                "SELECT * FROM reviews WHERE workspace=? AND actor=? AND request_key=?",
                key,
            ).fetchone()
            if row:
                if row["signature"] != signature:
                    raise HTTPException(409, "This request key belongs to different input.")
                if row["result"]:
                    return self.expand(row)
                if row["created"] + ttl > time.time():
                    raise HTTPException(409, "This review is still running.")
                db.execute("DELETE FROM reviews WHERE id=?", (row["id"],))
            pending = db.execute(
                "SELECT COUNT(*) FROM reviews WHERE workspace=? AND result IS NULL AND created>?",
                (who.workspace, time.time() - ttl),
            ).fetchone()[0]
            if pending >= self.settings.max_active:
                raise HTTPException(429, "Workspace at capacity.")
            db.execute(
                "INSERT INTO reviews(id,workspace,actor,created,request_key,signature,parent_id) VALUES(?,?,?,?,?,?,?)",
                (
                    rid,
                    who.workspace,
                    who.user,
                    time.time(),
                    request_digest,
                    signature,
                    body.parent_id,
                ),
            )
            return None

    def finish(self, who: Identity, rid: str, parent: str | None, result: dict) -> dict:
        with self.settings.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute(
                "UPDATE reviews SET result=? WHERE workspace=? AND id=? AND result IS NULL",
                (json.dumps(result, allow_nan=False), who.workspace, rid),
            )
            if saved.rowcount != 1:
                raise HTTPException(409, "This review attempt expired.")
            if parent:
                changed = db.execute(
                    "UPDATE reviews SET superseded=1 WHERE workspace=? AND id=? AND superseded=0",
                    (who.workspace, parent),
                )
                if not changed.rowcount:
                    raise HTTPException(
                        409, "A newer version already exists. Refresh before comparing."
                    )
                self.approvals.invalidate(who.workspace, who.user, parent, db=db)
            self.settings.audit(db, who, "review.forked" if parent else "review.created", rid)
        return self.get(who.workspace, rid)


def mount_reviews(
    app: Any,
    settings: StudioSettings,
    authorize: Callable,
    timeout_s: float | None,
    reserve: Callable,
) -> None:
    pilot = None
    if settings.pilot_cases is not None and settings.pilot_observations is not None:
        pilot = pilot_summary(settings.pilot_cases, settings.pilot_observations)
    store = ReviewStore(settings)
    tickets = store.approvals
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))
    approver = Depends(authorize("approver"))
    admin = Depends(authorize("admin"))
    router = APIRouter(prefix="/studio/api")

    @app.exception_handler(ApprovalError)
    async def approval_error(request: Request, exc: ApprovalError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)

    def sources(workspace: str) -> dict[str, str]:
        choices = {**FIXTURES, "replay": "Import JSON"}
        if workspace == settings.source_workspace:
            if settings.recorded_file:
                choices["recorded"] = "Recorded snapshot"
            if settings.live_source:
                choices["live"] = "Live telemetry and GitHub"
        return choices

    async def compute(who: Identity, body: ReviewRequest, parent: dict | None) -> dict:
        began = time.monotonic()
        source = body.scenario
        source_kind = "fixture" if source in FIXTURES else source
        if parent and parent["evidence"]["source"] != source_kind:
            # Reject a source change before touching a file, connector or provider.
            raise HTTPException(409, "Start a new review for a different source or release.")
        if source == "replay":
            assert body.replay is not None
            try:
                # Accept only the typed snapshot. Ignore all supplied provenance and
                # make it impossible to replay a prior decision or dispatch authority.
                raw = json.loads(body.replay)
                if not isinstance(raw, dict):
                    raise ValueError
                evidence = ReleaseEvidence.model_validate(
                    {**raw, "source": "replay", "scenario": "replay"}
                )
            except ValidationError as exc:
                problem = exc.errors(include_input=False, include_context=False)[0]
                field = ".".join(map(str, problem["loc"]))
                message = problem["msg"].removeprefix("Value error, ")
                # Only name fields belonging to our model, never echo unknown input keys.
                if problem["type"] == "extra_forbidden":
                    hint = "Remove extra fields and import only the evidence object."
                elif field:
                    hint = f"Check {field}. {message}"
                else:
                    hint = message
                raise HTTPException(422, f"Invalid snapshot. {hint}") from exc
            except (ValueError, RecursionError) as exc:
                raise HTTPException(
                    422,
                    "Invalid snapshot. Check the commit, UTC window, counts and interval totals.",
                ) from exc
        elif source == "recorded" and settings.recorded_file:
            raw = json.loads(settings.recorded_file.read_text(encoding="utf8"))
            evidence = ReleaseEvidence.model_validate(
                {**raw, "source": "recorded", "scenario": source}
            )
        elif source == "live":
            evidence = await settings.live_source.fetch()
        else:
            evidence = fixture(source, with_series=True)
        if body.omit_changes:
            if not parent or evidence.source != "fixture":
                raise HTTPException(422, "Only a synthetic comparison can omit change evidence.")
            evidence = evidence.model_copy(update={"changes": ()})
        if parent:
            previous = parent["evidence"]
            if previous["source"] != evidence.source or previous["release"] != evidence.release:
                raise HTTPException(409, "Start a new review for a different source or release.")
        use_models = source != "replay" and who.workspace == settings.source_workspace
        result = await review(
            evidence,
            scope=who.workspace,
            parent=parent,
            agent_factory=settings.agent_factory if use_models else None,
            model_revision=settings.model_revision if use_models else "",
            max_tokens=settings.max_tokens,
            max_cost_usd=settings.max_cost_usd,
        )
        result.update(
            manual_verdict=body.manual_verdict,
            reason_for_change=body.reason,
            duration_s=round(time.monotonic() - began, 4),
        )
        return _public(result, settings)

    @router.post("/reviews")
    async def create_review(body: ReviewRequest, who: Identity = operator) -> dict:
        if (body.scenario == "replay") != (body.replay is not None):
            raise HTTPException(422, "A snapshot belongs only to an imported replay.")
        if body.scenario not in sources(who.workspace):
            raise HTTPException(404, "Source unavailable.")
        if settings.shadow and body.scenario not in FIXTURES and not body.manual_verdict:
            raise HTTPException(422, "Record the independent decision before revealing the review.")
        if not settings.can_run(who.workspace):
            raise HTTPException(409, "New runs are paused.")
        parent = store.get(who.workspace, body.parent_id) if body.parent_id else None
        if parent and not body.reason:
            raise HTTPException(422, "Record why the evidence changed.")
        rid = uuid.uuid4().hex
        timeout = timeout_s or 60
        release = reserve()
        try:
            existing = store.reserve_review(who, body, rid, timeout + 10)
            if existing:
                return existing
            try:
                if parent and parent["superseded"]:
                    raise HTTPException(409, "Select the latest version to continue.")
                result = await asyncio.wait_for(compute(who, body, parent), timeout=timeout)
                return store.finish(who, rid, body.parent_id, result)
            except HTTPException:
                raise
            except asyncio.TimeoutError as exc:
                with settings.connect() as db:
                    settings.audit(db, who, "review.timeout", rid)
                raise HTTPException(504, "Evidence collection timed out.") from exc
            except Exception as exc:
                with settings.connect() as db:
                    settings.audit(db, who, "review.failed", rid)
                raise HTTPException(
                    502, "Review failed. Check the source configuration and evidence."
                ) from exc
            finally:
                with settings.connect() as db:
                    db.execute("DELETE FROM reviews WHERE id=? AND result IS NULL", (rid,))
        finally:
            release()

    @router.get("/reviews")
    def recent_reviews(who: Identity = viewer) -> list[dict]:
        """Workspace search needs only recent labels. Exclude counts, prompts and decisions' text."""
        with settings.connect() as db:
            rows = db.execute(
                """SELECT * FROM reviews WHERE workspace=? AND created>=? AND result IS NOT NULL
                   ORDER BY created DESC LIMIT 100""",
                (who.workspace, store.cutoff()),
            )
            results = []
            for row in rows:
                item = store.expand(row)
                summary = {key: item[key] for key in ("id", "created", "actor", "verdict", "title")}
                summary.update(
                    {
                        key: item["evidence"][key]
                        for key in ("release", "source", "scenario", "owner", "sha", "cohort")
                    }
                )
                if item["decision"]:
                    summary["decision"] = {"verdict": item["decision"]["verdict"]}
                results.append(summary)
            return results

    @router.get("/reviews/{rid}")
    def get_review(rid: str, who: Identity = viewer) -> dict:
        return store.get(who.workspace, rid)

    @router.get("/reviews/{rid}/case")
    def evaluation_case(rid: str, who: Identity = viewer) -> ReviewCase:
        item = store.get(who.workspace, rid)
        if not item["decision"]:
            raise HTTPException(409, "Record a human verdict before exporting an evaluation case.")
        try:
            evidence = ReleaseEvidence.model_validate(item["evidence"])
        except ValueError as exc:
            raise HTTPException(409, "Redacted evidence cannot be replayed.") from exc
        return ReviewCase(
            case_id="review-" + rid, evidence=evidence, expected=item["decision"]["verdict"]
        )

    @router.post("/reviews/{rid}/decision")
    def record(rid: str, body: Decision, who: Identity = operator) -> dict:
        current = store.get(who.workspace, rid)
        value = _public({**body.model_dump(), "actor": who.user, "at": time.time()}, settings)
        value["accepted"] = body.verdict == current["verdict"]
        with settings.connect() as db:
            updated = db.execute(
                "UPDATE reviews SET decision=? WHERE workspace=? AND id=? AND decision IS NULL AND superseded=0",
                (json.dumps(value), who.workspace, rid),
            )
            if not updated.rowcount:
                raise HTTPException(409, "Decision already recorded or superseded.")
            settings.audit(db, who, "review.decided", rid)
        return store.get(who.workspace, rid)

    @router.post("/reviews/{rid}/draft")
    def draft(rid: str, body: Draft, who: Identity = operator) -> dict:
        item = store.get(who.workspace, rid)
        if item["evidence"]["source"] not in {"fixture", "live", "recorded"}:
            raise HTTPException(409, "Imported replays cannot create issues.")
        if item["verdict"] != "HOLD" or item["superseded"]:
            raise HTTPException(409, "Only the current hold can open a sandbox issue.")
        return tickets.request(
            who.workspace,
            who.user,
            who.role,
            review_id=rid,
            revision=item["digest"],
            policy=str(item["policy"]["version"]),
            title=settings.redact(body.title),
            body=settings.redact(body.body),
            owner=item["evidence"]["owner"],
        )

    @router.post("/approvals/{aid}/decision")
    def decide(aid: str, body: Approve, who: Identity = approver) -> dict:
        pending = tickets.get(who.workspace, aid)
        current = store.get(who.workspace, pending["review_id"])
        if body.interrupt and current["evidence"]["source"] != "fixture":
            raise HTTPException(403, "Recovery drills require synthetic evidence.")
        return tickets.decide(
            who.workspace,
            who.user,
            who.role,
            aid,
            digest=body.digest,
            approve=body.approve,
            reason=settings.redact(body.reason),
            interrupt=body.interrupt,
        )

    @router.post("/approvals/{aid}/reconcile")
    def reconcile(aid: str, who: Identity = approver) -> dict:
        return tickets.reconcile(who.workspace, who.user, who.role, aid)

    @router.post("/controls")
    def control(body: Switch, who: Identity = admin) -> dict:
        if body.control == "runs":
            settings.pause(who, body.paused)
        else:
            tickets.set_halted(who.workspace, who.user, who.role, body.paused)
        return body.model_dump()

    @router.get("/fixtures/regression/snapshot")
    def sample_snapshot(who: Identity = viewer) -> dict:
        return fixture("regression", with_series=True).snapshot()

    @router.get("/fixtures/{name}/comparison")
    async def comparison(name: str, who: Identity = viewer) -> dict:
        if name not in FIXTURES:
            raise HTTPException(404, "Unknown fixture.")
        return await compare_fixture(name)

    @router.get("/desk")
    async def desk(who: Identity = viewer, review_id: str | None = None) -> dict:
        ws = who.workspace
        await asyncio.to_thread(store.prune, ws)
        with settings.connect() as db:
            rows = db.execute(
                "SELECT * FROM reviews WHERE workspace=? AND result IS NOT NULL ORDER BY created DESC LIMIT 100",
                (ws,),
            ).fetchall()
            log = db.execute(
                "SELECT actor,at,action,subject FROM studio_audit WHERE workspace=? ORDER BY id DESC LIMIT 100",
                (ws,),
            ).fetchall()
        items = [store.expand(row) for row in rows]
        selected = store.get(ws, review_id) if review_id else items[0] if items else None
        if selected is None:
            selected = await review(fixture("regression", with_series=True), scope=ws)
        parent = None
        if selected.get("parent_id"):
            parent = next((r for r in items if r["id"] == selected["parent_id"]), None)
            if not parent:
                try:
                    parent = store.get(ws, selected["parent_id"])
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
        summaries = [
            {
                key: r.get(key)
                for key in (
                    "id",
                    "created",
                    "actor",
                    "parent_id",
                    "superseded",
                    "verdict",
                    "title",
                    "reason",
                    "decision",
                    "duration_s",
                    "cost_usd",
                    "tokens",
                    "manual_verdict",
                    "metrics",
                )
            }
            | {
                key: r["evidence"].get(key)
                for key in (
                    "source",
                    "scenario",
                    "release",
                    "owner",
                    "cohort",
                    "window_end",
                    "decision_due",
                    "sha",
                )
            }
            for r in items
        ]
        proposals, receipts = await asyncio.gather(
            asyncio.to_thread(tickets.list, ws), asyncio.to_thread(tickets.tickets, ws)
        )
        return {
            "selected": selected,
            "parent": parent,
            "reviews": summaries,
            "sources": sources(ws),
            "pilot": pilot if ws == settings.source_workspace else None,
            "shadow": settings.shadow,
            "approvals": proposals,
            "tickets": receipts,
            "audit": [dict(row) for row in log],
            "report": fixture_report(),
            "paused": not settings.can_run(ws),
            "halted": tickets.halted(ws),
            "limits": {
                "retention_days": settings.retention_days,
                "max_active": settings.max_active,
                "max_tokens": settings.max_tokens,
                "max_cost_usd": settings.max_cost_usd,
            },
        }

    app.include_router(router)
