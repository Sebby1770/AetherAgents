"""Portable, deterministic checks for Studio workflows. Requires only the core package."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from .blueprints import NodeId, build_blueprint
from .core.workflow import GraphResult

_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
_EVIDENCE_LIMIT = 6000


class Check(BaseModel):
    """An assertion on one node's text output."""

    model_config = ConfigDict(extra="forbid", strict=True)
    node: NodeId
    kind: Literal["contains", "excludes", "equals", "max_length", "nonempty"]
    value: str = Field(default="", max_length=6000)

    @model_validator(mode="after")
    def validate_check(self) -> Check:
        if self.node == "input":
            raise ValueError("Choose a node ID, not the workflow input.")
        if self.kind == "nonempty":
            if self.value:
                raise ValueError("Leave the expected text empty for a nonempty check.")
        elif self.kind == "max_length":
            if not (
                1 <= len(self.value) <= 4
                and self.value.isascii()
                and self.value.isdigit()
                and 1 <= int(self.value) <= 6000
            ):
                raise ValueError("Enter a maximum length from 1 to 6000 as a string.")
        elif not self.value.strip():
            raise ValueError("Provide the expected text for this check.")
        return self

    def failure(self, output: str | None) -> str:
        """Return an empty string on success, otherwise an explanation."""
        if output is None:
            return "No completed text output for this node."
        if self.kind == "contains" and self.value not in output:
            return "Expected text was missing."
        if self.kind == "excludes" and self.value in output:
            return "Found excluded text."
        if self.kind == "equals" and output != self.value:
            return "Output did not match exactly."
        if self.kind == "max_length" and len(output) > int(self.value):
            return f"Output contains {len(output)} characters."
        if self.kind == "nonempty" and not output.strip():
            return "Output was empty."
        return ""


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: _Name
    prompt: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    checks: list[Check] = Field(min_length=1, max_length=8)


class Suite(BaseModel):
    """Portable suite independent of workspace, workflow version and previous results."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: _Name
    cases: list[Case] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def unique_names(self) -> Suite:
        if len({case.name.casefold() for case in self.cases}) != len(self.cases):
            raise ValueError("Give each test case a distinct name.")
        return self


def _evidence(actual: str | None) -> dict[str, Any]:
    return {
        "actual": actual[:_EVIDENCE_LIMIT] if actual is not None else None,
        "truncated": actual is not None and len(actual) > _EVIDENCE_LIMIT,
    }


def _grade(
    suite: Suite,
    runs: Sequence[dict[str, Any]],
    baseline: list[bool] | None = None,
) -> dict[str, Any]:
    """Use the same grading rules for trusted run snapshots and SDK results."""
    cases: list[dict[str, Any]] = []
    checks_passed = checks_total = 0
    for index, (case, run) in enumerate(zip(suite.cases, runs, strict=True)):
        if run["prompt"] != case.prompt:
            raise ValueError(f"Prompt mismatch for test case {index + 1}.")
        checks = []
        for check in case.checks:
            actual = run["outputs"].get(check.node)
            reason = check.failure(actual)
            checks.append(
                {**check.model_dump(), **_evidence(actual), "passed": not reason, "reason": reason}
            )
            checks_total += 1
            checks_passed += int(not reason)

        passed = run["status"] == "completed" and all(c["passed"] for c in checks)
        change = None
        if baseline is not None:
            change = "unchanged"
            if passed != baseline[index]:
                change = "improvement" if passed else "regression"
        cases.append(
            {
                "name": case.name,
                "prompt": case.prompt,
                "run_id": run.get("id"),
                "status": run["status"],
                "error": run.get("error"),
                "passed": passed,
                "change": change,
                "checks": checks,
            }
        )
    passed_count = sum(c["passed"] for c in cases)
    return {
        "total": len(cases),
        "passed": passed_count,
        "failed": len(cases) - passed_count,
        "checks_passed": checks_passed,
        "checks_total": checks_total,
        "regressions": sum(c["change"] == "regression" for c in cases),
        "improvements": sum(c["change"] == "improvement" for c in cases),
        "cases": cases,
    }


def grade(suite: Suite | dict[str, Any], results: Sequence[GraphResult]) -> dict[str, Any]:
    """Check SDK graph results in case order. Inputs must exactly match the suite."""
    suite = Suite.model_validate(suite)
    if len(results) != len(suite.cases):
        raise ValueError("Supply one graph result per test case.")
    runs = [
        {
            "prompt": result.prompt,
            "outputs": result.outputs,
            "status": "completed" if result.ok else "failed",
            "error": None if result.ok else "The workflow did not complete.",
        }
        for result in results
    ]
    return _grade(suite, runs)


def main(argv: Sequence[str] | None = None) -> int:
    """Offline CI gate for portable Builder and test suite exports."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("definition", type=Path)
    parser.add_argument("suite", type=Path)
    args = parser.parse_args(argv)
    try:
        suite = Suite.model_validate_json(args.suite.read_bytes())
        definition = json.loads(args.definition.read_text(encoding="utf-8"))
        results = [build_blueprint(definition).run(case.prompt) for case in suite.cases]
    except ValidationError as exc:
        item = exc.errors(include_input=False, include_context=False)[0]
        location = ".".join(map(str, item["loc"])) or "file"
        parser.error(f"{location}: {item['msg']}")
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    report = grade(suite, results)
    print(json.dumps(report, indent=2))
    return int(report["failed"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
