"""Workspace test suites and server-side reports over durable Studio run snapshots."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Iterable
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .runstore import digest
from .workflow_tests import Suite, _evidence, _grade
from .workspace import Identity, StudioSettings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_test_suites (
    workspace TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
    blueprint_id TEXT NOT NULL, author TEXT NOT NULL, created REAL NOT NULL,
    definition TEXT NOT NULL, PRIMARY KEY (workspace, id, version)
);
CREATE INDEX IF NOT EXISTS test_suite_lookup
    ON studio_test_suites(workspace, blueprint_id, id, version);
CREATE TABLE IF NOT EXISTS studio_test_reports (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, suite_id TEXT NOT NULL,
    suite_version INTEGER NOT NULL, workflow_id TEXT NOT NULL, created REAL NOT NULL,
    summary TEXT NOT NULL, verdicts TEXT NOT NULL, signature TEXT UNIQUE NOT NULL
);
CREATE INDEX IF NOT EXISTS test_report_history
    ON studio_test_reports(workspace, suite_id, created DESC);
CREATE TABLE IF NOT EXISTS studio_test_evidence (
    report_id TEXT NOT NULL REFERENCES studio_test_reports(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL REFERENCES workflow_runs(id), position INTEGER NOT NULL,
    PRIMARY KEY(report_id, position)
);
CREATE INDEX IF NOT EXISTS test_evidence_run ON studio_test_evidence(run_id);
CREATE TRIGGER IF NOT EXISTS test_report_expiry BEFORE DELETE ON workflow_runs
BEGIN
    DELETE FROM studio_test_reports WHERE id IN (
        SELECT report_id FROM studio_test_evidence WHERE run_id=OLD.id
    );
END;
"""

# Lookups also apply retention before the worker next runs its purge.
_VISIBLE = """
    FROM studio_test_reports AS r WHERE r.workspace=?
    AND NOT EXISTS (
        SELECT 1 FROM studio_test_evidence AS e JOIN workflow_runs AS w ON w.id=e.run_id
        WHERE e.report_id=r.id AND w.finished < ?
    )
"""
_Id = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
_Version = Annotated[int, Field(ge=1, le=2**31 - 1)]


class SaveSuite(Suite):
    blueprint_id: _Id
    suite_id: _Id | None = None
    base_version: int = Field(default=0, ge=0, le=2**31 - 1)

    @model_validator(mode="after")
    def check_parent(self) -> SaveSuite:
        if bool(self.suite_id) != bool(self.base_version):
            raise ValueError("A revision needs both a suite ID and its current version.")
        return self


class GradeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    suite_id: _Id
    suite_version: _Version
    workflow_id: str = Field(pattern=r"^bp-[a-f0-9]{32}-v[1-9][0-9]{0,9}$")
    run_ids: list[_Id] = Field(min_length=1, max_length=10)
    baseline_id: _Id | None = None

    @model_validator(mode="after")
    def separate_runs(self) -> GradeRequest:
        if len(set(self.run_ids)) != len(self.run_ids):
            raise ValueError("Use a separate run for each test case.")
        return self


def _suite(row: sqlite3.Row) -> dict[str, Any]:
    return {
        **json.loads(row["definition"]),
        **{key: row[key] for key in ("id", "version", "blueprint_id", "author", "created")},
    }


def _find_suite(
    db: sqlite3.Connection, scope: str, suite_id: str, version: int | None = None
) -> sqlite3.Row:
    row = db.execute(
        """SELECT * FROM studio_test_suites WHERE workspace=? AND id=?
           AND (? IS NULL OR version=?) ORDER BY version DESC LIMIT 1""",
        (scope, suite_id, version, version),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Test suite unavailable.")
    return row


def _publish(settings: StudioSettings, person: Identity, request: SaveSuite) -> dict:
    definition = Suite(name=request.name, cases=request.cases)
    values = [definition.name]
    for case in definition.cases:
        values.extend([case.name, case.prompt])
        for check in case.checks:
            values.extend([check.node, check.value])
    if any(settings.redact(text) != text for text in values):
        raise HTTPException(422, "Remove sensitive values before saving the test suite.")

    scope = person.workspace
    key = request.suite_id or uuid4().hex
    version = request.base_version + 1
    with settings.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            "SELECT 1 FROM studio_blueprints WHERE workspace=? AND blueprint_id=? LIMIT 1",
            (scope, request.blueprint_id),
        ).fetchone():
            raise HTTPException(404, "Workflow unavailable.")
        if request.suite_id:
            current = _find_suite(db, scope, key)
            if current["blueprint_id"] != request.blueprint_id:
                raise HTTPException(409, "This suite belongs to another workflow.")
            if current["version"] != request.base_version:
                raise HTTPException(409, "A newer test suite exists. Reopen it before saving.")
        db.execute(
            """INSERT INTO studio_test_suites
               (workspace,id,version,blueprint_id,author,created,definition)
               VALUES (?,?,?,?,?,?,?)""",
            (
                scope,
                key,
                version,
                request.blueprint_id,
                person.user,
                time.time(),
                definition.model_dump_json(),
            ),
        )
        settings.audit(db, person, "test_suite.published", f"{key}-v{version}")
        return _suite(_find_suite(db, scope, key))


def _find_report(
    db: sqlite3.Connection, settings: StudioSettings, scope: str, key: str, cutoff: float
) -> sqlite3.Row:
    row = db.execute("SELECT r.* " + _VISIBLE + " AND r.id=?", (scope, cutoff, key)).fetchone()
    if row is None or not settings.workflow_allowed(scope, row["workflow_id"]):
        raise HTTPException(404, "Test report unavailable.")
    return row


def _observed(state: dict) -> dict:
    """Only completed node outputs from the durable, redacted snapshot are eligible."""
    return {
        "id": state["id"],
        "prompt": state["prompt"],
        "status": state["status"],
        "error": state["error"],
        "outputs": {
            key: node.get("output")
            for key, node in state["nodes"].items()
            if node["status"] == "completed"
        },
    }


def _summaries(
    db: sqlite3.Connection,
    settings: StudioSettings,
    scope: str,
    cutoff: float,
    rows: Iterable[sqlite3.Row],
) -> list[dict]:
    """Keep saved verdicts stable while hiding comparisons when evidence expires."""
    summaries = [
        json.loads(row["summary"])
        for row in rows
        if settings.workflow_allowed(scope, row["workflow_id"])
    ]
    ids = {s["baseline_id"] for s in summaries if s["baseline_id"]}
    available = set()
    if ids:
        placeholders = ",".join("?" for _ in ids)
        available = {
            row["id"]
            for row in db.execute(
                "SELECT r.id, r.workflow_id " + _VISIBLE + f" AND r.id IN ({placeholders})",
                (scope, cutoff, *ids),
            )
            if settings.workflow_allowed(scope, row["workflow_id"])
        }
    for summary in summaries:
        summary["baseline_available"] = summary["baseline_id"] in available
    return summaries


def _detail(
    db: sqlite3.Connection, row: sqlite3.Row, settings: StudioSettings, cutoff: float
) -> dict:
    """Reattach evidence under one read lock without retaining a second copy of outputs."""
    runs = db.execute(
        """SELECT w.snapshot FROM studio_test_evidence AS e
           JOIN workflow_runs AS w ON w.id=e.run_id
           WHERE e.report_id=? AND w.workspace=? ORDER BY e.position""",
        (row["id"], row["workspace"]),
    )
    verdicts = json.loads(row["verdicts"])
    suite = _suite(_find_suite(db, row["workspace"], row["suite_id"], row["suite_version"]))
    for case, verdict, run in zip(suite["cases"], verdicts, runs, strict=True):
        observed = _observed(json.loads(run["snapshot"]))
        verdict.update(name=case["name"], prompt=case["prompt"], error=observed["error"])
        for rule, check in zip(case["checks"], verdict["checks"], strict=True):
            check.update(rule, **_evidence(observed["outputs"].get(rule["node"])))
    (summary,) = _summaries(db, settings, row["workspace"], cutoff, [row])
    return {**summary, "cases": verdicts}


def _report(
    settings: StudioSettings, person: Identity, request: GradeRequest, cutoff: float
) -> dict:
    scope = person.workspace
    if not settings.workflow_allowed(scope, request.workflow_id):
        raise HTTPException(404, "Workflow unavailable.")
    signature = digest([scope, person.user, request.model_dump()])
    with settings.connect() as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute(
            "SELECT r.* " + _VISIBLE + " AND r.signature=?", (scope, cutoff, signature)
        ).fetchone()
        if prior:
            return _detail(db, prior, settings, cutoff)

        row = _find_suite(db, scope, request.suite_id, request.suite_version)
        suite = Suite.model_validate_json(row["definition"])
        workflow = db.execute(
            """SELECT version FROM studio_blueprints
               WHERE workspace=? AND blueprint_id=? AND workflow_id=?""",
            (scope, row["blueprint_id"], request.workflow_id),
        ).fetchone()
        if not workflow:
            raise HTTPException(404, "Workflow version unavailable for this suite.")
        if len(suite.cases) != len(request.run_ids):
            raise HTTPException(422, "Supply one run per case in suite order.")

        baseline = None
        if request.baseline_id:
            reference = _find_report(db, settings, scope, request.baseline_id, cutoff)
            if (reference["suite_id"], reference["suite_version"]) != (
                request.suite_id,
                request.suite_version,
            ):
                raise HTTPException(409, "Use a baseline from this exact suite version.")
            baseline = [case["passed"] for case in json.loads(reference["verdicts"])]

        runs = []
        for index, (case, key) in enumerate(zip(suite.cases, request.run_ids, strict=True), 1):
            run = db.execute(
                """SELECT * FROM workflow_runs WHERE workspace=? AND id=? AND workflow_id=?
                   AND (finished IS NULL OR finished>=?)""",
                (scope, key, request.workflow_id, cutoff),
            ).fetchone()
            if not run:
                raise HTTPException(404, f"Run unavailable for case {index} on this version.")
            if run["status"] not in ("completed", "failed"):
                raise HTTPException(409, f"Case {index} requires a completed or failed run.")
            state = json.loads(run["snapshot"])
            # A redacted prompt can look identical to a literal "[redacted]" case.
            # Require the original request and the effective prompt to match.
            expected = digest([state["actor"], request.workflow_id, case.prompt])
            if run["digest"] != expected or state["prompt"] != case.prompt:
                raise HTTPException(409, f"The run prompt does not match case {index}.")
            runs.append(_observed(state))

        scores = _grade(suite, runs, baseline)
        cases = scores.pop("cases")
        summary = {
            "id": uuid4().hex,
            "suite_id": row["id"],
            "suite_version": row["version"],
            "workflow_id": request.workflow_id,
            "workflow_version": workflow["version"],
            "author": person.user,
            "created": time.time(),
            "baseline_id": request.baseline_id,
            **scores,
        }
        verdicts = [
            {
                "run_id": c["run_id"],
                "status": c["status"],
                "change": c["change"],
                "passed": c["passed"],
                "checks": [{"passed": ck["passed"], "reason": ck["reason"]} for ck in c["checks"]],
            }
            for c in cases
        ]
        db.execute(
            """INSERT INTO studio_test_reports
               (id,workspace,suite_id,suite_version,workflow_id,created,summary,verdicts,signature)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                summary["id"],
                scope,
                row["id"],
                row["version"],
                request.workflow_id,
                summary["created"],
                json.dumps(summary),
                json.dumps(verdicts),
                signature,
            ),
        )
        db.executemany(
            "INSERT INTO studio_test_evidence(report_id,run_id,position) VALUES(?,?,?)",
            [(summary["id"], run_id, i) for i, run_id in enumerate(request.run_ids)],
        )
        settings.audit(db, person, "test_report.graded", summary["id"])
        return {**summary, "baseline_available": baseline is not None, "cases": cases}


def mount_test_lab(app: Any, settings: StudioSettings, authorize: Callable) -> None:
    with settings.connect() as db:
        db.executescript(_SCHEMA)
    router = APIRouter(prefix="/studio/api")
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))

    def cutoff() -> float:
        return time.time() - settings.retention_days * 86400

    @router.post("/test-suites", status_code=201)
    def save(request: SaveSuite, person: Identity = operator) -> dict:
        return _publish(settings, person, request)

    @router.get("/test-suites")
    def suites(blueprint_id: str, person: Identity = viewer) -> dict:
        with settings.connect() as db:
            rows = db.execute(
                """SELECT s.* FROM studio_test_suites s JOIN (
                       SELECT id, MAX(version) AS version FROM studio_test_suites
                       WHERE workspace=? AND blueprint_id=? GROUP BY id
                   ) latest USING(id, version)
                   WHERE s.workspace=? ORDER BY s.created DESC""",
                (person.workspace, blueprint_id, person.workspace),
            )
            return {"suites": [_suite(row) for row in rows]}

    @router.get("/test-suites/{suite_id}")
    def suite(
        suite_id: str,
        version: int | None = Query(None, ge=1, le=2**31 - 1),
        person: Identity = viewer,
    ) -> dict:
        with settings.connect() as db:
            return _suite(_find_suite(db, person.workspace, suite_id, version))

    @router.post("/test-reports", status_code=201)
    def grade(request: GradeRequest, person: Identity = operator) -> dict:
        return _report(settings, person, request, cutoff())

    @router.get("/test-reports")
    def reports(
        suite_id: str,
        suite_version: int | None = Query(None, ge=1, le=2**31 - 1),
        person: Identity = viewer,
    ) -> dict:
        with settings.connect() as db:
            db.execute("BEGIN")
            since = cutoff()
            rows = db.execute(
                "SELECT r.workflow_id, r.summary "
                + _VISIBLE
                + """ AND r.suite_id=? AND (? IS NULL OR r.suite_version=?)
                    ORDER BY r.created DESC LIMIT 50""",
                (person.workspace, since, suite_id, suite_version, suite_version),
            )
            return {"reports": _summaries(db, settings, person.workspace, since, rows)}

    @router.get("/test-reports/{report_id}")
    def report(report_id: str, person: Identity = viewer) -> dict:
        with settings.connect() as db:
            db.execute("BEGIN")
            since = cutoff()
            row = _find_report(db, settings, person.workspace, report_id, since)
            return _detail(db, row, settings, since)

    app.include_router(router)
