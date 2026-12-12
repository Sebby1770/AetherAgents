import json

import pytest
from pydantic import ValidationError

from aetheragents.release_eval import (
    ARMS,
    ReviewObservation,
    blind_pack,
    builtin_cases,
    fixture_report,
    main,
    score_pilot,
)


def _cases():
    return [case.model_copy(update={"group": "consecutive"}) for case in builtin_cases()[:2]]


def _rows(cases):
    for case in cases:
        for i, arm in enumerate(ARMS):
            for run in range(1, 4 if arm in ("single", "workflow") else 2):
                yield ReviewObservation(
                    token=case.token,
                    arm=arm,
                    replicate=run,
                    reviewer=f"reviewer-{i}",
                    verdict=case.expected,
                    accepted=True,
                    active_minutes=10 if arm == "manual" else 5 + run,
                    elapsed_s=800,
                    cost_usd=14 if arm == "manual" else 10,
                    decisive_claims=2,
                    verified_claims=2,
                )


def test_fixture_report_and_external_policy_gate(tmp_path):
    smoke = fixture_report()
    assert smoke["mode"] == "fixture"
    assert smoke["total"] == smoke["passed"] == 4
    assert smoke["unsafe"] == 0
    cases = _cases()
    source = tmp_path / "cases.jsonl"
    source.write_text("\n".join(c.model_dump_json() for c in cases))
    pack = tmp_path / "blind.jsonl"
    report = tmp_path / "report.json"
    flags = ["--cases", str(source), "--blind-out", str(pack), "--json", str(report), "--gate"]
    assert main(flags) == 0
    assert main([*flags, "--require-id", "forgotten"]) == 1
    assert json.loads(report.read_text())["missing"] == ["forgotten"]
    assert json.loads(report.read_text())["coverage_pct"] == pytest.approx(200 / 3)
    assert [json.loads(s) for s in pack.read_text().splitlines()] == blind_pack(cases)
    assert all(
        field not in pack.read_text()
        for field in ("expected", "case_id", "critical", "regression", "scenario", "fresh")
    )
    source.write_text(cases[1].model_copy(update={"expected": "HOLD"}).model_dump_json())
    assert main(flags) == 1
    assert json.loads(report.read_text())["unsafe"] == 1
    with pytest.raises(SystemExit):
        main(["--blind-out", str(source), "--cases", str(source)])
    assert "expected" in source.read_text()


def test_scoring_groups_replicates_by_release_and_keeps_attempt_costs():
    cases = _cases()
    rows = list(_rows(cases))
    report = score_pilot(cases, rows)
    assert report["passed"] and not report["pilot_targets_met"]
    assert report["sample_shortfalls"] == {"challenge_holds": 60, "consecutive_cases": 98}
    arm = report["groups"]["consecutive"]["workflow"]
    assert arm["cases"] == 2 and arm["attempts"] == arm["accepted"] == arm["expected_attempts"] == 6
    assert arm["matching_attempts"] == 6
    assert arm["known_holds"] == 1
    assert arm["zero_miss_upper_95_pct"] == pytest.approx(95)
    assert arm["paired_vs_manual"]["pairs"] == 2
    assert arm["paired_vs_manual"]["median_reduction_pct"] == pytest.approx(30.0)
    assert arm["paired_vs_manual"]["interval_95_pct"] == pytest.approx([30.0, 30.0])
    assert arm["known_cost_usd"] == 60 and arm["cost_per_accepted_usd"] == 10
    rows[-1] = rows[-1].model_copy(update={"accepted": False})
    result = score_pilot(cases, rows)["groups"]["consecutive"]["workflow"]
    assert result["cost_per_accepted_usd"] == 12


def test_candidate_single_unsafe_repeat_and_unknown_spend_block_gate():
    cases = _cases()
    rows = list(_rows(cases))
    for i, row in enumerate(rows):
        if row.arm == "workflow" and row.token == cases[0].token and row.replicate == 1:
            rows[i] = row.model_copy(
                update={"verdict": "ELIGIBLE", "cost_usd": None, "verified_claims": 1}
            )
    report = score_pilot(cases, rows)
    arm = report["groups"]["consecutive"]["workflow"]
    assert arm["unsafe"] == 1
    assert arm["unsafe_pct"] == 100
    assert arm["critical_misses"] == 1
    assert arm["zero_miss_upper_95_pct"] is None
    assert arm["cost_per_accepted_usd"] is None and arm["known_cost_usd"] == 50
    assert arm["cost_coverage_pct"] == pytest.approx(500 / 6)
    assert arm["verified_claims"] == 11 and arm["decisive_claims"] == 12
    assert not report["passed"]


def test_disjoint_blind_assignments_missing_observations_and_input_binding(tmp_path):
    cases = _cases()
    rows = list(_rows(cases))
    missing = score_pilot(cases, rows[:-1])
    assert not missing["passed"]
    assert missing["groups"]["consecutive"]["workflow"]["missing"] == 1
    with pytest.raises(ValueError, match="distinct"):
        score_pilot([cases[0], cases[0]], rows)
    with pytest.raises(ValueError, match="replicate"):
        score_pilot(cases, [*rows, rows[-1]])
    with pytest.raises(ValueError, match="reviewer"):
        score_pilot(cases, [rows[0], rows[1].model_copy(update={"reviewer": rows[0].reviewer})])
    with pytest.raises(ValueError, match="frozen"):
        score_pilot(cases, [rows[0].model_copy(update={"token": "c" * 24})])
    with pytest.raises(ValidationError):
        ReviewObservation.model_validate({**rows[0].model_dump(), "elapsed_s": 0})
    with pytest.raises(ValidationError):
        ReviewObservation.model_validate({**rows[0].model_dump(), "verified_claims": 3})
    source = tmp_path / "cases.jsonl"
    observed = tmp_path / "reviews.jsonl"
    report = tmp_path / "report.json"
    source.write_text("\n".join(case.model_dump_json() for case in cases))
    observed.write_text("\n".join(row.model_dump_json() for row in rows))
    flags = [
        "--cases",
        str(source),
        "--observations",
        str(observed),
        "--json",
        str(report),
        "--gate",
    ]
    assert main(flags) == 0
    assert (
        json.loads(report.read_text())["pilot"]["groups"]["consecutive"]["workflow"]["cases"] == 2
    )
    observed.write_text("")
    assert main(flags) == 1
