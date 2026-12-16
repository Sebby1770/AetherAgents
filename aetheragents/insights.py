"""Read-only workflow metrics from a single, workspace-scoped SQLite snapshot."""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import median
from typing import Any, Literal

from fastapi import Depends

from .workspace import Identity, StudioSettings

_DAY = 86400
_RUN_LIMIT = 10_000
_SAMPLE_LIMIT = 500
_SNAPSHOT_LIMIT = 512 * 1024
_SAMPLE_BYTES = 8 * 1024 * 1024
_STATUSES = ("completed", "failed", "cancelled", "queued", "running")


def _counts(rows: list[sqlite3.Row]) -> dict[str, int]:
    counts = Counter(row["status"] for row in rows)
    return {"total": len(rows), **{key: counts[key] for key in _STATUSES}}


def _summary(rows: list[sqlite3.Row]) -> dict[str, Any]:
    counts = _counts(rows)
    decided = counts["completed"] + counts["failed"]
    durations = sorted(
        row["finished"] - row["created"]
        for row in rows
        if row["status"] == "completed"
        and row["finished"] is not None
        and row["finished"] >= row["created"]
    )
    return {
        **counts,
        "active": counts["queued"] + counts["running"],
        "completion_pct": round(100 * counts["completed"] / decided, 2) if decided else None,
        "median_s": round(median(durations), 6) if durations else None,
        "p95_s": round(durations[math.ceil(0.95 * len(durations)) - 1], 6) if durations else None,
    }


@dataclass
class _Stage:
    completed: int = 0
    failed: int = 0
    durations: list[float] = field(default_factory=list)
    tokens: int = 0
    token_nodes: int = 0
    cost: float = 0.0
    cost_nodes: int = 0

    def add(self, node: dict[str, Any]) -> None:
        if node["status"] == "failed":
            self.failed += 1
            return
        self.completed += 1
        tokens, cost, elapsed = node.get("tokens"), node.get("cost_usd"), node.get("duration")
        if type(tokens) is int and tokens >= 0:
            self.tokens += tokens
            self.token_nodes += 1
        if isinstance(cost, (float, int)) and type(cost) is not bool and 0 <= cost <= 2**53 - 1:
            self.cost += cost
            self.cost_nodes += 1
        if (
            isinstance(elapsed, (float, int))
            and type(elapsed) is not bool
            and 0 <= elapsed <= 2**53 - 1
        ):
            self.durations.append(elapsed)

    def usage(self) -> dict[str, Any]:
        return {
            "tokens": self.tokens if self.token_nodes else None,
            "token_nodes": self.token_nodes,
            "cost_usd": self.cost if self.cost_nodes else None,
            "cost_nodes": self.cost_nodes,
        }


def _sample(
    db: sqlite3.Connection, settings: StudioSettings, workspace: str, rows: list[sqlite3.Row]
) -> tuple[dict[str, str], list[dict], dict]:
    """Read bounded snapshots for stage details. Never aggregate prompts, outputs or actors."""
    names: dict[str, str] = {}
    stages: dict[tuple[str, str], _Stage] = defaultdict(_Stage)
    count, remaining = 0, _SAMPLE_BYTES
    # Look up only IDs already authorized in this read transaction. The byte guard
    # also bounds the data returned to Python for very large custom agent outputs.
    for row in rows[:_SAMPLE_LIMIT]:
        record = db.execute(
            """SELECT CAST(snapshot AS BLOB) FROM workflow_runs
               WHERE id=? AND workspace=? AND length(CAST(snapshot AS BLOB))<=?""",
            (row["id"], workspace, min(remaining, _SNAPSHOT_LIMIT)),
        ).fetchone()
        if not record:
            continue
        remaining -= len(record[0])
        try:
            sample = json.loads(record[0])
        except (ValueError, RecursionError):
            continue
        if not isinstance(sample, dict) or not isinstance(sample.get("nodes"), dict):
            continue
        count += 1
        wid = row["workflow_id"]
        if isinstance(sample.get("name"), str):
            names.setdefault(wid, settings.redact(sample["name"])[:160])
        for key, node in sample["nodes"].items():
            if isinstance(node, dict) and node.get("status") in ("completed", "failed"):
                stages[wid, key].add(node)

    def activity(item: tuple[tuple[str, str], _Stage]) -> tuple[int, tuple[str, str]]:
        key, stage = item
        return (-(stage.completed + stage.failed), key)

    agents = [
        {
            "workflow_id": wid,
            "workflow_name": names.get(wid, wid),
            "node_id": settings.redact(key)[:160],
            "name": settings.redact(key)[:160],
            "completed": stage.completed,
            "failed": stage.failed,
            "median_s": round(median(stage.durations), 6) if stage.durations else None,
            **stage.usage(),
        }
        for (wid, key), stage in sorted(stages.items(), key=activity)[:10]
    ]
    # Include every sampled stage, even those outside the ten displayed groups.
    totals = _Stage(
        tokens=sum(stage.tokens for stage in stages.values()),
        token_nodes=sum(stage.token_nodes for stage in stages.values()),
        cost=math.fsum(stage.cost for stage in stages.values()),
        cost_nodes=sum(stage.cost_nodes for stage in stages.values()),
    )
    usage = {
        "sampled_runs": count,
        "completed_nodes": sum(stage.completed for stage in stages.values()),
        **totals.usage(),
    }
    return names, agents, usage


def _insights(settings: StudioSettings, workspace: str, days: int, now: datetime) -> dict:
    end = now.timestamp()
    start = end // _DAY * _DAY - (days - 1) * _DAY
    cutoff = end - settings.retention_days * _DAY
    previous = None
    with settings.connect() as db:
        db.execute("BEGIN")
        db.create_function("allowed", 1, lambda wid: settings.workflow_allowed(workspace, wid))

        def period(lo: float, hi: float) -> list[sqlite3.Row]:
            # Scope before applying the cap. Revoked workflows must have no
            # effect on the summary, the sample or the truncation indicator.
            return db.execute(
                """SELECT id, workflow_id, created, finished, status FROM workflow_runs
                   WHERE workspace=? AND created BETWEEN ? AND ?
                   AND (finished IS NULL OR finished>=?) AND allowed(workflow_id)
                   ORDER BY created DESC LIMIT ?""",
                (workspace, max(lo, cutoff), hi, cutoff, _RUN_LIMIT + 1),
            ).fetchall()

        rows = period(start, end)
        partial = start < cutoff or len(rows) > _RUN_LIMIT
        rows = rows[:_RUN_LIMIT]
        if not partial and start - days * _DAY >= cutoff:
            # Include the same elapsed fraction of the last UTC day in each period.
            prior = period(start - days * _DAY, end - days * _DAY)
            if 0 < len(prior) <= _RUN_LIMIT:
                previous = _summary(prior)
        names, agents, usage = _sample(db, settings, workspace, rows)

    by_day: dict[int, list] = defaultdict(list)
    by_workflow: dict[str, list] = defaultdict(list)
    failures: list[dict] = []
    for row in rows:
        wid = row["workflow_id"]
        by_workflow[wid].append(row)
        by_day[int((row["created"] - start) // _DAY)].append(row)
        if row["status"] == "failed" and len(failures) < 5:
            failures.append(
                {
                    "id": row["id"],
                    "workflow_id": wid,
                    "name": names.get(wid, wid),
                    "started": int(row["created"] * 1000),
                }
            )

    summary = _summary(rows)

    def difference(key: str) -> float | None:
        if previous is None or previous[key] is None or summary[key] is None:
            return None
        return round(summary[key] - previous[key], 6)

    return {
        "as_of": now.isoformat(),
        "days": days,
        "partial": partial,
        "summary": summary,
        "previous": previous,
        "delta": {
            "total": difference("total"),
            "completion_pp": difference("completion_pct"),
            "median_s": difference("median_s"),
        },
        "daily": [
            {
                "date": datetime.fromtimestamp(start + i * _DAY, timezone.utc).date().isoformat(),
                **_counts(by_day[i]),
            }
            for i in range(days)
        ],
        "workflows": [
            {"workflow_id": wid, "name": names.get(wid, wid), **_summary(group)}
            for wid, group in sorted(by_workflow.items(), key=lambda x: (-len(x[1]), x[0]))[:10]
        ],
        "agents": agents,
        "usage": usage,
        "failures": failures,
    }


def mount_insights(app: Any, settings: StudioSettings, authorize: Callable) -> None:
    viewer = Depends(authorize("viewer"))

    @app.get("/studio/api/insights")
    def insights(days: Literal["7", "30"] = "7", person: Identity = viewer) -> dict:
        """Report durable workflow activity in this workspace for seven or thirty UTC dates."""
        return _insights(settings, person.workspace, int(days), datetime.now(timezone.utc))
