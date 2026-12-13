"""Studio identities, data boundaries and per-workspace operating controls."""

from __future__ import annotations

import atexit
import hmac
import inspect
import json
import math
import re
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import Response

Role = Literal["viewer", "operator", "approver", "admin"]


class Identity(BaseModel):
    """Trusted principal. Roles grant independent operating and approval rights."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    workspace: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")
    user: str = Field(min_length=1, max_length=160, pattern=r"^[^\s][^\r\n]*$")
    role: Role

    def can(self, role: Role) -> bool:
        return self.role == "admin" or role == "viewer" or self.role == role


def _temporary_db() -> Path:
    directory = Path(tempfile.mkdtemp(prefix="aether-studio-"))
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    return directory / "studio.sqlite3"


_SECRET = re.compile(
    r"(?ix)\b(?:"
    r"(?:api[_-]?key|password|secret|access[_-]?token|authorization)"
    r"""['"]?\s*[:=]\s*(?:"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)|"""
    r"""(?:bearer|basic)\s+[^\s,'"}]+|[^\s,'"}]+)"""
    r"""|(?:bearer|basic)\s+[^\s,'"}]+|(?:sk-|ghp_|github_pat_)[\w-]{8,})"""
)


@dataclass
class StudioSettings:
    """Server-managed configuration. The browser never selects a tenant or a factory."""

    database: Path = field(default_factory=_temporary_db)
    identities: Mapping[str, Identity] | None = field(default=None, repr=False)
    identity_file: Path | None = None
    identity_resolver: Callable[[Request], Identity | None | Awaitable[Identity | None]] | None = (
        None
    )
    max_active: int = 4
    retention_days: int = 30
    queue_timeout_s: float = 60
    max_cost_usd: float | None = None
    max_tokens: int | None = None
    source_workspace: str = "local"
    workflow_workspace: str = "local"
    live_source: Any = field(default=None, repr=False)
    recorded_file: Path | None = None
    pilot_cases: Path | None = None
    pilot_observations: Path | None = None
    agent_factory: Callable[[str], Any] | None = field(default=None, repr=False)
    model_revision: str = ""
    redactions: tuple[str, ...] = field(default=(), repr=False)
    shadow: bool = False

    def __post_init__(self) -> None:
        self.database = Path(self.database).expanduser().resolve()
        if (
            sum(
                v is not None for v in (self.identities, self.identity_file, self.identity_resolver)
            )
            > 1
        ):
            raise ValueError("Use one Studio identity source.")
        if self.identities is not None:
            self.identities = self._validate_keys(self.identities)
        if self.identity_file is not None:
            self.identity_file = Path(self.identity_file).resolve()
            self._file_keys()
        for value in (self.max_active, self.retention_days, self.max_tokens):
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError("Studio limits must be positive integers.")
        if self.queue_timeout_s <= 0 or not math.isfinite(self.queue_timeout_s):
            raise ValueError("Studio queue timeout must be finite and positive.")
        if self.max_cost_usd is not None and (
            not math.isfinite(self.max_cost_usd) or self.max_cost_usd < 0
        ):
            raise ValueError("Studio cost limit must be finite and nonnegative.")
        if (self.pilot_cases is None) != (self.pilot_observations is None):
            raise ValueError("Configure both pilot cases and pilot observations.")
        if self.agent_factory is not None and not self.model_revision.strip():
            raise ValueError("Configure a pinned model revision with a release agent factory.")
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database.touch(mode=0o600, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS studio_controls(
                    workspace TEXT PRIMARY KEY, paused INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS studio_audit(
                    id INTEGER PRIMARY KEY, workspace TEXT NOT NULL, actor TEXT NOT NULL,
                    at REAL NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS studio_audit_scope ON studio_audit(workspace, at);
            """)

    @property
    def shared(self) -> bool:
        return any(
            v is not None for v in (self.identity_file, self.identities, self.identity_resolver)
        )

    @staticmethod
    def _validate_keys(keys: Any) -> dict[str, Identity]:
        if not isinstance(keys, Mapping) or not keys:
            raise ValueError("An identity source must contain at least one token.")
        if any(not isinstance(k, str) or not k or k.strip() != k for k in keys):
            raise ValueError("Invalid Studio identity token.")
        return {token: Identity.model_validate(person) for token, person in keys.items()}

    def _file_keys(self) -> dict[str, Identity]:
        assert self.identity_file is not None
        try:
            return self._validate_keys(json.loads(self.identity_file.read_text(encoding="utf8")))
        except (ValueError, OSError) as exc:
            raise ValueError("Cannot load Studio identities.") from exc

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.database, timeout=8)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            yield db

    def workflow_allowed(self, workspace: str, workflow_id: str) -> bool:
        return not workflow_id.startswith("local-") or workspace == self.workflow_workspace

    def can_run(self, workspace: str) -> bool:
        with self.connect() as db:
            row = db.execute(
                "SELECT paused FROM studio_controls WHERE workspace=?", (workspace,)
            ).fetchone()
            return not row or not row["paused"]

    def audit(self, db: sqlite3.Connection, person: Identity, action: str, subject: str) -> None:
        db.execute(
            "INSERT INTO studio_audit(workspace,actor,at,action,subject) VALUES (?,?,?,?,?)",
            (person.workspace, person.user, time.time(), action, subject),
        )

    def pause(self, person: Identity, paused: bool) -> None:
        if not person.can("admin"):
            raise PermissionError("An administrator is required.")
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO studio_controls VALUES (?,?)", (person.workspace, paused)
            )
            self.audit(db, person, "admission.paused" if paused else "admission.open", "runs")

    def redact(self, text: str) -> str:
        for secret in self.redactions:
            if secret:
                text = text.replace(secret, "[redacted]")
        return _SECRET.sub("[redacted]", text)


def authorizer(settings: StudioSettings, host_auth: Callable) -> Callable:
    from fastapi import Depends, HTTPException

    async def identity(request: Request, response: Response) -> Identity:
        response.headers["Cache-Control"] = "no-store"
        if len(request.headers.getlist("authorization")) > 1:
            raise HTTPException(401, "Provide one authorization header.")
        if request.method not in {"HEAD", "GET"}:
            origin = request.headers.get("origin")
            try:
                matching = not origin or (
                    urlsplit(origin).scheme == request.url.scheme
                    and urlsplit(origin).netloc == request.url.netloc
                )
            except ValueError:
                matching = False
            if not matching or request.headers.get("sec-fetch-site") == "cross-site":
                raise HTTPException(403, "Cross-site changes are disabled.")
        if settings.identity_resolver is not None:
            person = settings.identity_resolver(request)
            if inspect.isawaitable(person):
                person = await person
            if isinstance(person, Identity):
                return person
        elif settings.shared:
            try:
                keys = settings._file_keys() if settings.identity_file else settings.identities
            except ValueError as exc:
                raise HTTPException(503, "Studio identity service unavailable.") from exc
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() == "bearer" and keys:
                for key, person in keys.items():
                    if hmac.compare_digest(key.encode(), token.encode()):
                        return person
        else:
            # Retain the host's original API-key dependency in single-principal mode.
            await host_auth(authorization=request.headers.get("authorization"))
            return Identity(user="local", workspace="local", role="admin")
        raise HTTPException(
            401, "Sign in to this workspace.", headers={"WWW-Authenticate": "Bearer"}
        )

    def authorize(required: Role = "viewer") -> Callable:
        async def check(person: Identity = Depends(identity)) -> Identity:  # noqa: B008
            if not person.can(required):
                raise HTTPException(403, f"Requires the {required} role.")
            return person

        return check

    return authorize
