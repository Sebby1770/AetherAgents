"""Compare real saved runs and exercise mismatched historical snapshots on mobile."""

import argparse
import re
from uuid import uuid4

from playwright.sync_api import Page, expect, sync_playwright


def _run(page: Page, url: str, prompt: str) -> str:
    api = url + "api/runs"
    result = page.request.post(
        api,
        data={"workflow_id": "release-plan", "prompt": prompt, "request_key": uuid4().hex},
    )
    assert result.status == 202, result.text()
    rid = result.json()["id"]
    # The durable event stream ends when the final snapshot has been committed.
    assert page.request.get(f"{api}/{rid}/events").ok
    assert page.request.get(f"{api}/{rid}").json()["status"] == "completed"
    return rid


def verify(page: Page, url: str) -> None:
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    first = _run(page, url, "Release to the beta team at 5%")
    second = _run(page, url, "Release to the pilot team at 15%")
    page.goto(url + "#history")
    opener = page.get_by_role("button", name="Compare runs", exact=True)
    history = page.get_by_role("region", name="Run history")
    expect(
        history.get_by_text("Release to the pilot team at 15%", exact=True).first
    ).to_be_visible()
    opener.click()
    compare = page.get_by_role("dialog", name="Compare runs")
    run_a = compare.get_by_role("combobox", name="Run A")
    run_b = compare.get_by_role("combobox", name="Run B")
    expect(run_a).to_have_value(first)
    expect(run_b).to_have_value(second)
    expect(compare).to_contain_text("4 of 4 stages changed")
    expect(compare.locator("del").first).to_have_text("beta")
    expect(compare.locator("ins").first).to_have_text("pilot")
    assert (
        run_a.locator("option:checked").inner_text() != run_b.locator("option:checked").inner_text()
    )
    stages = compare.get_by_role("navigation", name="Comparison stages")
    stages.get_by_role("button", name=re.compile("Task prompt")).press("End")
    expect(compare.get_by_role("heading", name="Editor")).to_be_visible()
    expect(compare.locator("ins").first).to_have_text("pilot")
    compare.get_by_role("button", name="Swap runs").click()
    expect(run_a).to_have_value(second)
    expect(run_b).to_have_value(first)
    expect(compare.locator("ins").first).to_have_text("beta")
    compare.get_by_role("button", name="Identical", exact=True).click()
    expect(compare).to_contain_text("No identical stages")
    compare.get_by_role("button", name="Changed", exact=True).click()
    compare.get_by_label("Highlight changes").uncheck()
    expect(compare.get_by_label("Highlight changes")).not_to_be_checked()
    page.keyboard.press("Escape")
    expect(compare).to_have_count(0)
    expect(opener).to_be_focused()

    # A comparison launched from a run uses that snapshot as B.
    history.get_by_text("Release to the beta team at 5%", exact=True).first.click()
    detail = page.get_by_role("dialog", name="Release plan", exact=True)
    detail.get_by_role("button", name="Compare runs", exact=True).click()
    expect(run_b).to_have_value(first)
    page.keyboard.press("Escape")
    expect(detail).to_be_visible()
    page.keyboard.press("Escape")

    # Simulate an older workspace where the prior workflow version and cost
    # measurement are unavailable. No server records are modified by this part.
    known = {"status": "completed", "duration": 0.32, "tokens": 7, "cost_usd": None}
    template = {
        "workflow_id": "bp-" + "1" * 32 + "-v",
        "name": "Brief",
        "prompt": "Verify <em>markup</em>",
        "started": 1770000001000,
        "duration": 0.9,
        "status": "completed",
    }
    snapshots = [
        {
            **template,
            "id": str(version),
            "workflow_id": template["workflow_id"] + str(version),
            "started": template["started"] + version * 1000,
            "status": "completed" if version == 1 else "failed",
            "nodes": {
                "shared": {**known, "output": "Stable"},
                key: {**known, "output": "Only one run has this"},
                "large": {**known, "output": (key + " ") * 3000},
                "retained": {**known, "output": "x" * 13000},
                "quality": {**known, "output": "Accepted"}
                if version == 1
                else {"status": "failed", "error": "Missing input"},
            },
        }
        for version, key in [(1, "old"), (2, "new")]
    ]
    page.route("**/api/runs", lambda route: route.fulfill(json={"runs": snapshots}))
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    expect(history.get_by_text(template["prompt"], exact=True).first).to_be_visible()
    opener.click()
    expect(compare).to_contain_text("Stages are matched by ID")
    expect(compare).to_contain_text(template["prompt"])
    assert compare.locator("em").count() == 0
    expect(stages).to_contain_text("Partial")
    expect(compare.locator(".cmp-metric").last).to_contain_text("—")
    compare.get_by_role("button", name="Identical", exact=True).click()
    expect(stages.get_by_role("button")).to_have_count(2)
    compare.get_by_role("button", name="Changed", exact=True).click()
    expect(stages).to_contain_text("Only A")
    expect(stages).to_contain_text("Only B")
    expect(compare).to_contain_text("Stage absent")
    stages.get_by_role("button", name=re.compile("quality")).click()
    expect(compare).to_contain_text("Missing input")
    expect(compare).to_contain_text("Accepted")
    stages.get_by_role("button", name=re.compile("large")).click()
    expect(compare.locator("ins")).to_have_count(1)
    expect(compare.locator("del")).to_have_count(1)
    compare.get_by_role("button", name="Run B", exact=True).click()
    expect(compare.locator("ins")).to_be_visible()
    expect(compare.locator("del")).to_be_hidden()
    assert compare.evaluate("el => el.scrollWidth <= el.clientWidth")
    compare.get_by_role("button", name="Close comparison").click()
    expect(compare).to_have_count(0)
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--channel")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        verify(browser.new_page(), args.url.rstrip("/") + "/")
        browser.close()
    print("Run comparison and mobile diff checks passed.")
