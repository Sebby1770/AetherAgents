"""Exercise the installed Studio in Chromium against a running local server."""

import argparse
import json
import re

from playwright.sync_api import Page, expect, sync_playwright


def verify(page: Page, url: str) -> None:
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    page.get_by_role("button", name="Workflows", exact=True).click()
    page.get_by_role("combobox", name="Select workflow").select_option("release-plan")
    planner = page.get_by_role("button", name=re.compile(r"^Planner,"))
    planner.click()
    expect(page.get_by_role("dialog")).to_have_accessible_name("Planner")
    page.keyboard.press("Escape")

    prompt = "Stage a reporting dashboard release for our pilot team"
    page.get_by_role("button", name="Run workflow").click()
    page.get_by_label("Task prompt").fill(prompt)
    page.get_by_role("button", name="Start run").click()
    expect(planner).to_have_accessible_name("Planner, Completed. Inspect agent")
    recent = page.get_by_role("region", name="Recent runs")
    recent.get_by_role("button", name="Inspect Release plan run details").click()
    details = page.get_by_role("dialog")
    expect(details.get_by_role("heading", name="Editor · Completed", exact=False)).to_be_visible()
    with page.expect_download() as result:
        details.get_by_role("button", name="Download run JSON").click()
    record = json.loads(result.value.path().read_text(encoding="utf-8"))
    assert record["prompt"] == prompt
    assert record["status"] == "completed"
    assert prompt in record["nodes"]["editor"]["output"]
    page.keyboard.press("Escape")

    page.get_by_role("button", name="Run workflow").click()
    page.get_by_role("button", name="Start run").click()
    page.get_by_role("button", name="Cancel run").click()
    expect(recent.get_by_text("Cancelled", exact=True)).to_be_visible()
    page.get_by_role("button", name="View history").click()
    page.reload()
    page.get_by_label("Status", exact=True).select_option("completed")
    page.get_by_role("searchbox").fill("pilot team")
    history = page.get_by_role("region", name="Run history")
    expect(history.locator("tbody tr")).to_have_count(1)
    expect(history.get_by_text(prompt, exact=True)).to_be_visible()

    page.set_viewport_size({"width": 390, "height": 844})
    page.get_by_role("button", name="Open navigation").click()
    page.get_by_role("button", name="Agent directory").click()
    expect(page.get_by_role("heading", name="Agent directory")).to_be_visible()
    page.get_by_role("button", name=re.compile(r"Research brief Researcher")).click()
    expect(page.get_by_role("dialog")).to_have_accessible_name("Researcher")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Open navigation").click()
    page.get_by_role("button", name="Workflows", exact=True).click()
    expect(page.get_by_role("group", name="Workflow dependency graph")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--channel", help="Use an installed Chromium channel, such as chrome")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        verify(browser.new_page(), args.url)
        browser.close()
    print("Studio desktop and mobile browser checks passed.")
