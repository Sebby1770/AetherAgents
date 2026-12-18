"""Exercise Test lab with a real baseline, a regression and an edited suite."""

import argparse
import json
import re

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(9000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def download(label: str) -> dict:
        with page.expect_download() as saved:
            click(label)
        return json.loads(saved.value.path().read_text(encoding="utf-8"))

    def publish() -> dict:
        click("Test workflow")
        with page.expect_response("**/studio/api/blueprints") as published:
            click("Save & open tests")
        assert published.value.status == 201
        entry = published.value.json()
        expect(version).to_have_value(entry["id"])
        return entry

    def run(*, save: bool) -> dict:
        with page.expect_response("**/studio/api/test-reports", timeout=25000) as graded:
            click("Run 3 cases")
            if save:
                click("Save & run tests")
        assert graded.value.status == 201, graded.value.text()
        result = graded.value.json()
        assert download("Download report") == result
        assert result["total"] == 3
        return result

    # The library may already contain published workflows from other browser checks.
    click("Open workflow library")
    page.get_by_role("dialog").get_by_role("button", name="Meeting digest").last.click()
    lab = page.get_by_role("region", name="Workflow tests")
    version = lab.get_by_role("combobox", name="Workflow version")
    reference = lab.get_by_role("combobox", name="Baseline for next run")
    initial = publish()
    assert initial["version"] == 1
    portable = download("Export tests")
    assert set(portable) == {"name", "cases"} and len(portable["cases"]) == 3
    first = run(save=True)
    assert first["passed"] == 3 and first["checks_passed"] == first["checks_total"]
    assert first["baseline_id"] is None
    expect(lab.get_by_text("All 3 cases passed")).to_be_visible()

    # Replacing Checklist with Clean text keeps the duplicate line in case two.
    click("Edit workflow")
    click("Edit Action list")
    page.get_by_label("Operation", exact=True).select_option("clean")
    revised = publish()
    assert revised["blueprint_id"] == initial["blueprint_id"] and revised["version"] == 2
    expect(reference).to_have_value(first["id"])
    second = run(save=False)
    assert second["baseline_id"] == first["id"] and second["regressions"] == 1
    assert second["passed"] == 2 and second["suite_id"] == first["suite_id"]
    failed = second["cases"][1]
    assert failed["change"] == "regression"
    assert failed["checks"][0]["actual"] == "Review the pilot.\nReview the pilot."
    expect(lab.get_by_role("heading", name="Remove duplicates")).to_be_visible()
    expect(lab.get_by_text(failed["checks"][0]["reason"], exact=True)).to_be_visible()

    click("Compare outputs")
    compare = page.get_by_role("dialog", name="Compare runs")
    expect(compare.get_by_role("combobox", name="Run A")).to_have_value(first["cases"][1]["run_id"])
    expect(compare.get_by_role("combobox", name="Run B")).to_have_value(failed["run_id"])
    stages = compare.get_by_role("navigation", name="Comparison stages")
    expect(stages.get_by_role("button", name=re.compile("Action list"))).to_have_attribute(
        "aria-current", "true"
    )
    expect(compare.get_by_role("heading", name="Action list")).to_be_visible()
    expect(compare.locator("del").first).to_be_visible()
    page.keyboard.press("Escape")
    expect(compare).to_have_count(0)

    click("Replay run")
    replay = page.get_by_role("dialog", name="Run replay")
    expect(replay.get_by_role("button", name="Inspect Action list")).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(replay.locator(".rp-detail pre")).to_have_text(failed["checks"][0]["actual"])
    page.keyboard.press("Escape")
    expect(replay).to_have_count(0)

    for width in (320, 390):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    click("Past reports")
    past = page.get_by_role("dialog", name="Past reports")
    expect(past.get_by_role("button", name=re.compile("^Workflow v"))).to_have_count(2)
    assert past.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.keyboard.press("Escape")

    # Keep both checks for the old version. Saving the edit starts a new baseline.
    click("Edit case")
    editor = page.get_by_role("dialog", name="Edit case")
    click("Add check")
    editor.get_by_label("Check 2 agent").select_option("digest")
    editor.get_by_label("Check 2 condition").select_option("contains")
    editor.get_by_label("Check 2 value").fill("pilot")
    assert editor.evaluate("el => el.scrollWidth <= el.clientWidth")
    click("Apply changes")
    expect(editor).to_be_hidden()
    expect(reference).to_be_disabled()
    version.select_option(initial["id"])
    expect(version).to_have_value(initial["id"])
    updated = download("Export tests")
    assert updated["cases"][1]["checks"] == [
        *portable["cases"][1]["checks"],
        {"node": "digest", "kind": "contains", "value": "pilot"},
    ]
    third = run(save=True)
    assert third["suite_version"] == 2 and third["suite_id"] == first["suite_id"]
    assert third["workflow_id"] == initial["id"] and third["baseline_id"] is None
    assert third["passed"] == 3 and third["checks_total"] == first["checks_total"] + 1
    # A shared link must load the original evidence even after editing the suite.
    page.goto(url + "#tests/report/" + second["id"])
    expect(lab.get_by_text("1 regression")).to_be_visible()
    expect(lab.get_by_role("button", name="Copy as draft")).to_be_visible()
    assert download("Download report")["id"] == second["id"]
    assert download("Export tests") == portable
    page.set_viewport_size({"width": 1440, "height": 960})
    click("Run history")
    page.locator("#history-runs .row-detail").first.click()
    click("Create test")
    expect(lab.get_by_text("Recorded output", exact=True)).to_be_visible()
    saved = download("Export tests")
    assert saved["cases"][0]["checks"][0]["kind"] == "equals"
    assert saved["cases"][0]["checks"][0]["node"] == "digest"
    assert saved["cases"][0]["prompt"] in {case["prompt"] for case in updated["cases"]}
    click("Save suite")
    expect(lab.get_by_text("Suite v1 saved")).to_be_visible()

    # Simulate losing the response after the server has accepted the case.
    created = []

    def drop_response(route: Route) -> None:
        if route.request.method != "POST":
            route.continue_()
            return
        response = route.fetch()
        created.append(response.json()["id"])
        if len(created) == 1:
            route.abort()
        else:
            route.fulfill(response=response)

    page.route("**/studio/api/runs", drop_response)
    click("Run 1 case")
    click("Resume tests")
    expect(lab.get_by_text("Case passed")).to_be_visible()
    page.unroute("**/studio/api/runs", drop_response)
    assert len(created) == 2 and created[0] == created[1]
    assert download("Download report")["cases"][0]["run_id"] == created[0]
    with page.expect_file_chooser() as chooser:
        lab.get_by_label("Test suite", exact=True).select_option("import")
        page.get_by_role("dialog").locator("input[type=file]").click()
    chooser.value.set_files(
        {
            "name": "suite.json",
            "mimeType": "application/json",
            "buffer": json.dumps(portable).encode(),
        }
    )
    click("Import & save")
    expect(lab.get_by_role("button", name="Run 3 cases")).to_be_visible()
    assert download("Export tests") == portable
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--channel")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        check(browser.new_page(viewport={"width": 1440, "height": 960}), args.url)
        browser.close()
    print("Test lab regression, evidence, mobile editing and suite rerun checks passed.")
