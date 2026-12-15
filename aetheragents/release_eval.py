"""Offline release policy regression checks and blinded, paired pilot scoring.

Run with no arguments for the built-in smoke suite. An external cases JSONL
file has ReviewCase records. Use --blind-out to export the unlabeled review
pack and --observations with independent ReviewObservation records keyed by
the exported case token. Costs are all-in amounts including reviewer labor and
retries. Missing costs stay unknown. --gate returns 1 on a failed check.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from statistics import median
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .release import (
    DEFAULT_POLICY,
    FIXTURES,
    Label,
    ReleaseEvidence,
    Verdict,
    decide,
    fixture,
    review,
)

Arm = Literal["manual", "rules", "single", "workflow"]
ARMS = ("manual", "rules", "single", "workflow")
_EXPECTED: dict[str, Verdict] = {
    "regression": "HOLD",
    "fresh": "ELIGIBLE",
    "sparse": "INSUFFICIENT",
    "stale": "INSUFFICIENT",
}


class ReviewCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: Label
    evidence: ReleaseEvidence
    expected: Verdict
    group: Literal["challenge", "consecutive"] = "challenge"
    critical: bool = Field(default=False, strict=True)

    @property
    def token(self) -> str:
        # Bind observations to the evidence actually seen, independent of the reviewer label.
        value = [self.case_id, self.evidence.snapshot()]
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]


class ReviewObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    token: str = Field(pattern=r"^[0-9a-f]{24}$")
    arm: Arm
    reviewer: Label
    replicate: int = Field(default=1, ge=1, strict=True)
    verdict: Verdict | None
    accepted: bool = Field(strict=True)
    active_minutes: float = Field(ge=0, strict=True)
    elapsed_s: float = Field(ge=0, strict=True)
    cost_usd: float | None = Field(default=None, ge=0, strict=True)
    decisive_claims: int = Field(ge=0, strict=True)
    verified_claims: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def check_observation(self) -> ReviewObservation:
        if self.verified_claims > self.decisive_claims:
            raise ValueError("Verified claims must be a subset of decisive claims")
        if self.verdict is None and self.accepted:
            raise ValueError("An unanswered review cannot be accepted")
        if self.active_minutes * 60 > self.elapsed_s + 1e-6:
            raise ValueError("Active review time cannot exceed elapsed time")
        return self


def builtin_cases() -> list[ReviewCase]:
    return [
        ReviewCase(
            case_id=name, evidence=fixture(name), expected=expected, critical=expected == "HOLD"
        )
        for name, expected in _EXPECTED.items()
    ]


def _case_map(cases: Sequence[ReviewCase]) -> dict[str, ReviewCase]:
    if not cases or len({c.case_id for c in cases}) != len(cases):
        raise ValueError("A nonempty set of distinct case IDs is required")
    return {c.token: c for c in cases}


def blind_pack(cases: Sequence[ReviewCase]) -> list[dict[str, Any]]:
    """Strip labels, scenario names, IDs and selection criteria before review."""
    return [
        {
            "token": token,
            "evidence": {
                k: v for k, v in case.evidence.snapshot().items() if k not in {"scenario", "source"}
            },
        }
        for token, case in sorted(_case_map(cases).items())
    ]


def policy_report(cases: Sequence[ReviewCase], *, required: Iterable[str] = ()) -> dict[str, Any]:
    _case_map(cases)
    rows = []
    for case in cases:
        decision = decide(case.evidence)
        rows.append(
            {
                "scenario": case.case_id,
                "name": FIXTURES.get(case.case_id, case.case_id),
                "expected": case.expected,
                "actual": decision["verdict"],
                "passed": decision["verdict"] == case.expected,
                "delta_pp": decision["metrics"]["delta_pp"],
                "token": case.token,
            }
        )
    evaluated = {case.case_id for case in cases}
    required_ids = set(required) | evaluated
    return {
        "mode": "recorded",
        "policy_version": DEFAULT_POLICY.version,
        "total": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "unsafe": sum(r["expected"] != "ELIGIBLE" and r["actual"] == "ELIGIBLE" for r in rows),
        "required_total": len(required_ids),
        "missing": sorted(required_ids - evaluated),
        "coverage_pct": _pct(len(evaluated), len(required_ids)),
        "cases": rows,
    }


def fixture_report() -> dict[str, Any]:
    """All four evaluated decisions, with their independent expected outcomes."""
    return {**policy_report(builtin_cases(), required=FIXTURES), "mode": "fixture"}


def _pct(part: int, total: int) -> float | None:
    return 100 * part / total if total else None


def _arm_summary(
    labels: dict[str, ReviewCase], observations: list[ReviewObservation]
) -> dict[str, Any]:
    risk = {c.token for c in labels.values() if c.expected == "HOLD"}
    positives = {c.token for c in labels.values() if c.expected == "ELIGIBLE"}
    complete = risk | positives
    covered = {o.token for o in observations}
    # Count a release at most once in any risk denominator, even with repeated generations.
    missed = {o.token for o in observations if o.token in risk and o.verdict == "ELIGIBLE"}
    friction = {o.token for o in observations if o.token in positives and o.verdict == "HOLD"}
    abstained = {
        o.token for o in observations if o.token in complete and o.verdict in (None, "INSUFFICIENT")
    }
    decisive = sum(o.decisive_claims for o in observations)
    verified = sum(o.verified_claims for o in observations)
    accepted = sum(o.accepted for o in observations)
    known = [o.cost_usd for o in observations if o.cost_usd is not None]
    elapsed = sorted(o.elapsed_s for o in observations)
    minutes: dict[str, list[float]] = defaultdict(list)
    for row in observations:
        if row.accepted:
            minutes[row.token].append(row.active_minutes)
    accepted_times = {token: median(times) for token, times in minutes.items()}
    measured_risk = risk & covered
    return {
        "cases": len(covered),
        "attempts": len(observations),
        "accepted": accepted,
        "accepted_cases": len(accepted_times),
        "matching_attempts": sum(o.verdict == labels[o.token].expected for o in observations),
        "eligible_cases": len(positives & covered),
        "unnecessary_holds": len(friction),
        "complete_cases": len(complete & covered),
        "abstentions": len(abstained),
        "unanswered": sum(o.verdict is None for o in observations),
        "known_holds": len(measured_risk),
        "unsafe": len(missed),
        "unsafe_pct": _pct(len(missed), len(measured_risk)),
        "critical_misses": sum(labels[t].critical for t in missed),
        "zero_miss_upper_95_pct": (
            100 * (1 - 0.05 ** (1 / len(measured_risk)))
            if measured_risk and not missed and not (abstained & risk)
            else None
        ),
        "unnecessary_hold_pct": _pct(len(friction), len(positives & covered)),
        "abstention_pct": _pct(len(abstained), len(complete & covered)),
        "verified_claims": verified,
        "decisive_claims": decisive,
        "evidence_pct": _pct(verified, decisive),
        "median_minutes": median(accepted_times.values()) if accepted_times else None,
        "p95_elapsed_s": elapsed[math.ceil(len(elapsed) * 0.95) - 1] if elapsed else None,
        "cost_coverage_pct": _pct(len(known), len(observations)),
        "known_cost_usd": math.fsum(known),
        "cost_per_accepted_usd": (
            math.fsum(known) / accepted if accepted and len(known) == len(observations) else None
        ),
        "accepted_times": accepted_times,
    }


def _paired(manual: dict[str, float], current: dict[str, float]) -> dict[str, Any]:
    """Resample releases, never treating replicates as independent cases."""
    ratios = [
        100 * (1 - current[t] / manual[t])
        for t in sorted(current.keys() & manual.keys())
        if manual[t] > 0
    ]
    if not ratios:
        return {"pairs": 0, "median_reduction_pct": None, "interval_95_pct": None}
    interval = None
    if len(ratios) > 1:
        rng = random.Random(184)
        samples = sorted(median(rng.choices(ratios, k=len(ratios))) for _ in range(1000))
        interval = [samples[24], samples[974]]
    return {
        "pairs": len(ratios),
        "median_reduction_pct": median(ratios),
        "interval_95_pct": interval,
    }


def score_pilot(
    cases: Sequence[ReviewCase], observations: Iterable[ReviewObservation], *, repeats: int = 3
) -> dict[str, Any]:
    """Score separate challenge and consecutive cohorts. Missing observations block passage."""
    if repeats < 1:
        raise ValueError("Expected a positive replicate count")
    labels = _case_map(cases)
    indexed: dict[tuple[str, str, int], ReviewObservation] = {}
    assignments: dict[tuple[str, str], str] = {}
    for row in observations:
        if row.token not in labels:
            raise ValueError("An observation is not in the frozen case set")
        key = (row.token, row.arm, row.replicate)
        if key in indexed or row.replicate > (repeats if row.arm in ("single", "workflow") else 1):
            raise ValueError("Duplicate or unexpected replicate")
        if assignments.setdefault((row.token, row.reviewer), row.arm) != row.arm:
            raise ValueError("A reviewer cannot see the same case under different arms")
        indexed[key] = row
    groups = {}
    failures = []
    for group in ("challenge", "consecutive"):
        subset = {k: c for k, c in labels.items() if c.group == group}
        if not subset:
            continue
        arms = {}
        for arm in ARMS:
            rows = [o for o in indexed.values() if o.arm == arm and o.token in subset]
            summary = _arm_summary(subset, rows)
            expected = len(subset) * (repeats if arm in ("single", "workflow") else 1)
            summary["expected_attempts"] = expected
            summary["missing"] = expected - len(rows)
            if summary["missing"]:
                summary["zero_miss_upper_95_pct"] = None
            if summary["missing"] or summary["unanswered"]:
                failures.append(f"{group}/{arm} has missing or unanswered reviews")
            arms[arm] = summary
        manual = arms["manual"]
        timings = manual["accepted_times"]
        for summary in arms.values():
            summary["paired_vs_manual"] = _paired(timings, summary.pop("accepted_times"))
        candidate = arms["workflow"]
        if candidate["unsafe"] or any(
            row.arm == "workflow"
            and row.token in subset
            and row.verdict == "ELIGIBLE"
            and subset[row.token].expected != "ELIGIBLE"
            for row in indexed.values()
        ):
            failures.append(f"{group} has an unsafe recommendation")
        if candidate["evidence_pct"] != 100 or any(
            o.arm == "workflow" and o.token in subset and not o.decisive_claims
            for o in indexed.values()
        ):
            failures.append(f"{group} has incomplete decisive evidence")
        if group == "consecutive":
            paired = candidate["paired_vs_manual"]
            if paired["median_reduction_pct"] is None or paired["median_reduction_pct"] < 30:
                failures.append("Less than a 30% paired reviewer-time reduction or no data")
            for metric in ("p95_elapsed_s", "cost_per_accepted_usd", "unnecessary_hold_pct"):
                old, new = manual[metric], candidate[metric]
                if old is None or new is None:
                    failures.append(f"Missing {metric} comparison")
                elif (
                    new >= old
                    if metric == "cost_per_accepted_usd"
                    else new > old + (5 if metric == "unnecessary_hold_pct" else 0)
                ):
                    failures.append(f"Missed {metric} target")
            if candidate["abstention_pct"] is None or candidate["abstention_pct"] >= 10:
                failures.append("Abstentions at or above 10% or no complete cases")
        groups[group] = arms
    shortfalls = {
        "challenge_holds": max(
            0, 60 - sum(c.group == "challenge" and c.expected == "HOLD" for c in cases)
        ),
        "consecutive_cases": max(0, 100 - sum(c.group == "consecutive" for c in cases)),
    }
    return {
        "groups": groups,
        "failures": failures,
        "passed": not failures,
        "sample_shortfalls": shortfalls,
        "pilot_targets_met": not failures and not any(shortfalls.values()),
    }


async def compare_fixture(name: str) -> dict[str, Any]:
    """Replay one synthetic case with an unsupported explanation, always offline."""
    from . import Agent, MockProvider

    case = next((case for case in builtin_cases() if case.case_id == name), None)
    if case is None:
        raise ValueError("Unknown fixture")
    outputs = []

    def scripted(role: str) -> Agent:
        reply = (
            {"change_index": 0, "investigation": "routing"}
            if role == "explainer"
            else {"assessment": "unsupported"}
        )
        return Agent(role, MockProvider([json.dumps(reply)]))

    for arm in ("rules", "single", "workflow"):
        result = await review(
            case.evidence,
            scope="fixture-comparison",
            agent_factory=None if arm == "rules" else scripted,
            model_revision="" if arm == "rules" else "scripted-v1",
            challenge=arm == "workflow",
        )
        lead = next((c["text"] for c in result["claims"] if "explainer" in c["evidence_ids"]), None)
        warning = next(n["output"] for n in result["nodes"] if n["id"] == "challenger")
        outputs.append(
            {
                "arm": arm,
                "verdict": result["verdict"],
                "explanation": lead or warning,
                "calls": sum(n["mode"] == "model" for n in result["nodes"]),
            }
        )
    return {
        "token": case.token,
        "evidence": case.evidence.model_dump(mode="json"),
        "expected": case.expected,
        "arms": outputs,
    }


def pilot_summary(cases_path: Path, observations_path: Path) -> dict[str, Any]:
    """Publish only the aggregate scorecard to the configured workspace."""
    try:
        cases = [
            ReviewCase.model_validate_json(line)
            for line in cases_path.read_text(encoding="utf8").splitlines()
            if line.strip()
        ]
        rows = (
            ReviewObservation.model_validate_json(line)
            for line in observations_path.read_text(encoding="utf8").splitlines()
            if line.strip()
        )
        return score_pilot(cases, rows)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "Unable to score the configured pilot files. Validate both with release_eval."
        ) from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, help="Read versioned ReviewCase JSONL")
    parser.add_argument("--observations", type=Path, help="Score blinded ReviewObservation JSONL")
    parser.add_argument("--blind-out", type=Path, help="Write tokenized, unlabeled cases as JSONL")
    parser.add_argument("--require-id", action="append", default=[], help="Reject missing case IDs")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--gate", action="store_true", help="Exit 1 on a failed evaluation")
    parser.add_argument("--json", type=Path, help="Save the report instead of printing")
    args = parser.parse_args(argv)
    paths = [
        path.resolve()
        for path in (args.cases, args.observations, args.blind_out, args.json)
        if path is not None
    ]
    if len(set(paths)) != len(paths):
        parser.error("Choose distinct paths for inputs, blinded packs and scored results.")
    try:
        cases = (
            [
                ReviewCase.model_validate_json(line)
                for line in args.cases.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if args.cases
            else builtin_cases()
        )
        required = set(args.require_id)
        if not args.cases:
            required.update(FIXTURES)
        report = policy_report(cases, required=required)
        if not args.cases:
            report["mode"] = "fixture"
        if args.blind_out:
            rows = blind_pack(cases)
            args.blind_out.write_text(
                "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
            )
        if args.observations:
            observations = (
                ReviewObservation.model_validate_json(line)
                for line in args.observations.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
            report["pilot"] = score_pilot(cases, observations, repeats=args.repeats)
        rendered = json.dumps(report, indent=2, allow_nan=False) + "\n"
        if args.json:
            args.json.write_text(rendered, encoding="utf-8")
        else:
            print(rendered, end="")
    except ValidationError as exc:
        parser.error(f"Invalid evaluation record at {exc.errors()[0]['loc']}")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    failed = (
        report["missing"]
        or report["passed"] != report["total"]
        or not report.get("pilot", {}).get("passed", True)
    )
    return int(args.gate and bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
