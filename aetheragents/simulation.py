"""Read-only counterfactuals. The source snapshot and release policy stay server-owned."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import timedelta
from fractions import Fraction
from typing import Any, Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .release import DEFAULT_POLICY, Observation, ReleaseEvidence, ReleasePolicy, decide, fixture
from .release_api import ReviewStore
from .workspace import Identity, StudioSettings


class SimulationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    review_id: str | None = Field(default=None, min_length=1, max_length=64)
    control: Observation | None = None
    canary: Observation | None = None
    checks: Literal["passed", "failed", "unknown", "mismatch"] | None = None
    age_minutes: float | None = Field(default=None, ge=0, le=5_256_000)
    matched: bool | None = None
    complete: bool | None = None


def _boundary(evidence: ReleaseEvidence, policy: ReleasePolicy) -> dict[str, Any] | None:
    """Return exact integer cutoffs for the rate rule, independent of other gates."""
    arm, reference = evidence.canary, evidence.control
    if not arm or not arm.requests or not reference or reference.percent is None:
        return None
    limit = reference.percent + Fraction(str(policy.max_delta_pp))
    # Equality is already a hold. Rounding a displayed rate can move the boundary.
    cutoff = math.ceil(limit * arm.requests / 100)
    return {
        "rate_pct": float(limit),
        "first_hold_errors": cutoff if cutoff <= arm.requests else None,
        "max_below_errors": min(cutoff - 1, arm.requests) if cutoff > 0 else None,
    }


def simulate(
    baseline: ReleaseEvidence, policy: ReleasePolicy, changes: SimulationInput
) -> dict[str, Any]:
    fields = changes.model_dump(exclude_none=True, include={"matched", "complete"})
    for key in ("control", "canary"):
        arm = getattr(changes, key)
        if arm is not None:
            fields[key] = arm
    if changes.age_minutes is not None:
        fields["captured_at"] = baseline.window_end + timedelta(minutes=changes.age_minutes)
    if changes.checks == "mismatch":
        fields.update(ci="passed", ci_sha=None)
    elif changes.checks is not None:
        fields.update(ci=changes.checks, ci_sha=baseline.sha)
    candidate = ReleaseEvidence.model_validate(
        {**baseline.model_dump(exclude={"series"}), **fields}
    )
    return {
        "simulation": True,
        "baseline": decide(baseline, policy),
        "candidate": decide(candidate, policy),
        "boundary": _boundary(candidate, policy),
        "policy": policy.model_dump(),
    }


def mount_simulation(app: Any, settings: StudioSettings, authorize: Callable) -> None:
    """Apply the review's own policy, with no storage mutation, provider or connector."""
    store = ReviewStore(settings)
    viewer = Depends(authorize("viewer"))

    @app.post("/studio/api/simulate")
    def preview(changes: SimulationInput, who: Identity = viewer) -> dict:
        try:
            if changes.review_id is None:
                baseline = fixture("regression")
                policy = DEFAULT_POLICY
            else:
                saved = store.get(who.workspace, changes.review_id)
                baseline = ReleaseEvidence.model_validate(saved["evidence"])
                policy = ReleasePolicy.model_validate(saved["policy"])
            return simulate(baseline, policy, changes)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(
                422, "This snapshot cannot support the requested simulation."
            ) from exc
