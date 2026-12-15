"""Read-only, operator-configured GitHub and telemetry inputs for release review.

Telemetry returns a JSON object shaped like ReleaseEvidence with release, sha,
owner, cohort, rollout_pct, window_start, window_end, complete, matched and
the observation fields. Optional query_revision and changes are allowlisted.
The server supplies capture time, identity, check results and source metadata.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .release import ReleaseEvidence

_MAX_RESPONSE = 2_000_000
_TELEMETRY_FIELDS = {
    "release",
    "owner",
    "cohort",
    "rollout_pct",
    "sha",
    "window_start",
    "window_end",
    "decision_due",
    "matched",
    "complete",
    "control",
    "canary",
    "other_control",
    "other_canary",
    "query_revision",
    "series",
    "changes",
}


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def _read_json(url: str, token: str | None) -> dict[str, Any]:
    headers = {"Accept": "application/json", "User-Agent": "AetherAgents/Studio"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = Request(url, headers=headers, method="GET")
    context = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    # Some Python.org macOS installations ship without any installed trust roots.
    # Only fall back on an available CA bundle when no trust store was configured.
    if (
        not paths.cafile
        and not paths.capath
        and not context.cert_store_stats()["x509_ca"]
        and paths.openssl_cafile_env not in os.environ
        and paths.openssl_capath_env not in os.environ
    ):
        try:
            import certifi
        except ImportError:
            pass
        else:
            context.load_verify_locations(cafile=certifi.where())
    with build_opener(_NoRedirects, HTTPSHandler(context=context)).open(req, timeout=8) as resp:
        body = resp.read(_MAX_RESPONSE + 1)
    if len(body) > _MAX_RESPONSE:
        raise ValueError("Source response too large")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


@dataclass(frozen=True)
class LiveSource:
    """One server-bound commit and allowlisted check set. No client-provided URLs."""

    repository: str
    sha: str
    checks: tuple[str, ...]
    telemetry_url: str = field(repr=False)
    github_token: str | None = field(default=None, repr=False)
    telemetry_token: str | None = field(default=None, repr=False)
    github_app_id: int | None = None

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*", self.repository):
            raise ValueError("Expected an owner/repository pair")
        if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
            raise ValueError("A full commit SHA is required")
        parts = urlsplit(self.telemetry_url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.fragment
        ):
            raise ValueError("Use a fixed HTTPS telemetry endpoint without embedded credentials")
        if (
            not self.checks
            or len(self.checks) > 50
            or not all(name.strip() for name in self.checks)
        ):
            raise ValueError("Expected between 1 and 50 required checks")
        if self.github_app_id is not None and self.github_app_id < 1:
            raise ValueError("Expected a positive GitHub App ID")

    @classmethod
    def from_env(cls) -> LiveSource | None:
        """Read operator settings. Workspace authorization belongs to the caller."""
        repo = os.getenv("AETHER_RELEASE_REPOSITORY", "")
        sha = os.getenv("AETHER_RELEASE_SHA", "")
        checks = os.getenv("AETHER_RELEASE_CHECKS", "")
        endpoint = os.getenv("AETHER_RELEASE_TELEMETRY_URL", "")
        if not any((repo, sha, checks, endpoint)):
            return None
        app = os.getenv("AETHER_RELEASE_GITHUB_APP_ID")
        names = json.loads(checks) if checks.lstrip().startswith("[") else checks.split(",")
        if not isinstance(names, list) or not all(isinstance(c, str) for c in names):
            raise ValueError("Invalid list of check names")
        return cls(
            repository=repo,
            sha=sha,
            checks=tuple(c.strip() for c in names),
            telemetry_url=endpoint,
            github_token=os.getenv("AETHER_RELEASE_GITHUB_TOKEN"),
            telemetry_token=os.getenv("AETHER_RELEASE_TELEMETRY_TOKEN"),
            github_app_id=int(app) if app else None,
        )

    def _check_status(self) -> str:
        base = f"https://api.github.com/repos/{self.repository}/commits/{self.sha}/check-runs"
        results: dict[str, list[bool]] = {name: [] for name in self.checks}
        params = {"filter": "latest", "per_page": 100}
        if self.github_app_id is not None:
            params["app_id"] = self.github_app_id
        for page in range(1, 11):
            query = urlencode({**params, "page": page})
            data = _read_json(f"{base}?{query}", self.github_token)
            runs = data["check_runs"]
            if not isinstance(runs, list):
                raise ValueError("Invalid check response")
            for run in runs:
                name = run.get("name")
                if name not in results or run.get("head_sha") != self.sha:
                    continue
                if (
                    self.github_app_id is not None
                    and (run.get("app") or {}).get("id") != self.github_app_id
                ):
                    continue
                completed = run.get("status") == "completed"
                if completed and run.get("conclusion") in {
                    "failure",
                    "timed_out",
                    "cancelled",
                    "action_required",
                    "startup_failure",
                }:
                    return "failed"
                results[name].append(completed and run.get("conclusion") == "success")
            if page * 100 >= data.get("total_count", len(runs)):
                break
            if len(runs) != 100:
                return "unknown"
        else:
            return "unknown"
        # Ambiguous duplicate names require a tighter app filter.
        return "passed" if all(values == [True] for values in results.values()) else "unknown"

    async def fetch(self) -> ReleaseEvidence:
        """Fetch read-only snapshots and strip untrusted metadata and exception details."""
        try:
            raw, ci = await asyncio.wait_for(
                asyncio.gather(
                    asyncio.to_thread(_read_json, self.telemetry_url, self.telemetry_token),
                    asyncio.to_thread(self._check_status),
                ),
                timeout=20,
            )
            if raw.get("sha") != self.sha:
                raise ValueError("Telemetry commit mismatch")
            snapshot = {key: raw[key] for key in _TELEMETRY_FIELDS if key in raw}
            return ReleaseEvidence.model_validate(
                {
                    **snapshot,
                    "source": "live",
                    "scenario": "live",
                    "repository": self.repository,
                    "ci_sha": self.sha,
                    "ci": ci,
                    "checks": self.checks,
                    "captured_at": datetime.now(timezone.utc),
                }
            )
        except Exception:
            raise ValueError("Unable to verify live release evidence for this commit.") from None
