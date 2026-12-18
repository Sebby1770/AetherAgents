"""Immutable, workspace-scoped Studio workflow publications."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .agent_profiles import ProfileCatalog
from .blueprints import ENGINE_REVISION, AgentNode, Blueprint
from .core.workflow import WorkflowGraph
from .runstore import RunConflict, digest
from .workspace import Identity, StudioSettings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_blueprints (
    workspace TEXT NOT NULL, blueprint_id TEXT NOT NULL, version INTEGER NOT NULL,
    workflow_id TEXT NOT NULL UNIQUE,
    author TEXT NOT NULL, created REAL NOT NULL,
    definition TEXT NOT NULL, request_hash TEXT NOT NULL, signature TEXT NOT NULL,
    PRIMARY KEY(workspace, blueprint_id, version),
    UNIQUE(workspace, author, request_hash)
);
"""


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_key: str = Field(min_length=1, max_length=160, pattern=r"^\S+$")
    blueprint_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    base_version: int = Field(default=0, ge=0, le=2**31 - 1)
    definition: Blueprint

    @model_validator(mode="after")
    def check_parent(self) -> PublishRequest:
        if bool(self.blueprint_id) != bool(self.base_version):
            raise ValueError("A revision needs both a blueprint ID and its current version.")
        return self


def _entry(row: sqlite3.Row) -> dict[str, Any]:
    entry = json.loads(row["definition"])
    for node in entry["nodes"]:
        node["role"] = node["operation"].capitalize()
    return {
        **entry,
        "id": row["workflow_id"],
        "source": "blueprint",
        # Include the engine in the catalog digest so recovery fails closed if
        # the behavior of these local transforms changes in a future release.
        "revision": ENGINE_REVISION,
        **{field: row[field] for field in ("blueprint_id", "author", "created", "version")},
    }


class BlueprintStore:
    def __init__(self, settings: StudioSettings, profiles: ProfileCatalog | None = None) -> None:
        self.settings = settings
        self._empty = ProfileCatalog()
        self._profiles = profiles or self._empty
        if any(
            settings.redact(value) != value
            for profile in self._profiles.metadata()
            for value in profile.values()
        ):
            raise ValueError("Remove sensitive values from public agent profile metadata.")
        with settings.connect() as db:
            db.executescript(_SCHEMA)

    def profiles(self, workspace: str) -> ProfileCatalog:
        return self._profiles if workspace == self.settings.workflow_workspace else self._empty

    def publish(self, person: Identity, request: PublishRequest) -> dict[str, Any]:
        definition = request.definition
        values = [definition.name, definition.description, definition.prompt]
        for node in definition.nodes:
            values.extend((node.id, node.name, node.description))
            if isinstance(node, AgentNode):
                values.extend((node.profile_id, node.profile_revision))
        # Redacting an identifier could break its edges. Reject sensitive input
        # instead of persisting it or silently changing what the operator tested.
        if any(self.settings.redact(value) != value for value in values):
            raise HTTPException(422, "Remove sensitive values from the workflow before publishing.")

        scope = person.workspace
        request_hash = digest(request.request_key)
        signature = digest(request.model_dump(mode="json"))
        with self.settings.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                """SELECT * FROM studio_blueprints
                   WHERE workspace=? AND author=? AND request_hash=?""",
                (scope, person.user, request_hash),
            ).fetchone()
            if prior:
                if prior["signature"] != signature:
                    raise HTTPException(409, "This request key belongs to different inputs.")
                return _entry(prior)

            try:
                self.profiles(scope).require(definition)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

            key = request.blueprint_id or uuid4().hex
            if request.blueprint_id:
                current = db.execute(
                    "SELECT MAX(version) FROM studio_blueprints WHERE workspace=? AND blueprint_id=?",
                    (scope, key),
                ).fetchone()[0]
                if current is None:
                    raise HTTPException(404, "Workflow unavailable.")
                if current != request.base_version:
                    raise HTTPException(409, "A newer version exists. Reopen it before publishing.")

            version = request.base_version + 1
            workflow_id = f"bp-{key}-v{version}"
            db.execute(
                """INSERT INTO studio_blueprints
                   (workspace, blueprint_id, version, workflow_id, author, created,
                    definition, request_hash, signature)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    scope,
                    key,
                    version,
                    workflow_id,
                    person.user,
                    time.time(),
                    definition.model_dump_json(),
                    request_hash,
                    signature,
                ),
            )
            self.settings.audit(db, person, "blueprint.published", workflow_id)
            row = db.execute(
                "SELECT * FROM studio_blueprints WHERE workspace=? AND workflow_id=?",
                (scope, workflow_id),
            ).fetchone()
            return _entry(row)

    def latest(self, workspace: str) -> list[dict[str, Any]]:
        with self.settings.connect() as db:
            rows = db.execute(
                """SELECT current.* FROM studio_blueprints current JOIN (
                       SELECT blueprint_id, MAX(version) AS version
                       FROM studio_blueprints WHERE workspace=? GROUP BY blueprint_id
                   ) latest USING(blueprint_id, version)
                   WHERE current.workspace=? ORDER BY current.created DESC, current.blueprint_id""",
                (workspace, workspace),
            )
            return [_entry(row) for row in rows]

    def history(self, workspace: str, blueprint_id: str) -> list[dict[str, Any]]:
        with self.settings.connect() as db:
            rows = db.execute(
                """SELECT * FROM studio_blueprints WHERE workspace=? AND blueprint_id=?
                   ORDER BY version DESC""",
                (workspace, blueprint_id),
            )
            return [_entry(row) for row in rows]

    def resolve(
        self, workspace: str, workflow_id: str
    ) -> tuple[dict[str, Any], Callable[[], WorkflowGraph]]:
        """Resolve the pinned version on every worker, including after a restart."""
        with self.settings.connect() as db:
            row = db.execute(
                "SELECT * FROM studio_blueprints WHERE workspace=? AND workflow_id=?",
                (workspace, workflow_id),
            ).fetchone()
        if not row:
            raise KeyError(workflow_id)
        definition = Blueprint.model_validate_json(row["definition"])
        profiles = self.profiles(workspace)
        try:
            profiles.require(definition)
        except ValueError as exc:
            raise RunConflict(str(exc)) from exc
        return _entry(row), partial(profiles.build, definition.model_dump())


def mount_blueprints(
    app: Any, settings: StudioSettings, authorize: Callable, profiles: ProfileCatalog | None = None
) -> BlueprintStore:
    store = BlueprintStore(settings, profiles)
    router = APIRouter(prefix="/studio/api/blueprints")
    operator = Depends(authorize("operator"))
    viewer = Depends(authorize("viewer"))

    @app.get("/studio/api/agent-profiles")
    def agent_profiles(person: Identity = viewer) -> dict:
        return {"profiles": store.profiles(person.workspace).metadata()}

    @router.post("", status_code=201)
    def publish(request: PublishRequest, person: Identity = operator) -> dict:
        return store.publish(person, request)

    @router.get("/{blueprint_id}")
    def versions(blueprint_id: str, person: Identity = viewer) -> dict:
        entries = store.history(person.workspace, blueprint_id)
        if not entries:
            raise HTTPException(404, "Workflow unavailable.")
        return {"versions": entries}

    app.include_router(router)
    return store
