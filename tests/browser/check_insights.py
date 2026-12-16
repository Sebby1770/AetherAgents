"""Verify Studio metrics against actual completed workflow runs in Chromium."""

import argparse
from uuid import uuid4

from playwright.sync_api import Page, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    api = url + "api/"
    page.goto(url + "#insights")
    summary = page.locator(".ins-stat").first.locator("strong")
    expect(summary).to_be_visible()
    before = int(summary.inner_text().replace(",", ""))
    if before == 0:
        expect(page.get_by_text("No runs in this period")).to_be_visible()
    request = page.request.post(
        api + "runs",
        data={
            "workflow_id": "research-brief",
            "prompt": "First-party data readiness check",
            "request_key": uuid4().hex,
        },
    )
    assert request.status == 202
    assert page.request.get(api + "runs/" + request.json()["id"] + "/events").ok
    page.get_by_role("button", name="Refresh insights").click()
    expect(summary).to_have_text(f"{before + 1:,}")
    chart = page.locator(".ins-bar")
    expect(chart).to_have_count(7)
    chart.last.press("ArrowLeft")
    expect(chart.nth(5)).to_be_focused()
    expect(chart.nth(5)).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".ins-list")).to_contain_text("Research brief")
    page.get_by_role("button", name="Agents", exact=True).click()
    expect(page.locator(".ins-list")).to_contain_text("Tokens")
    page.get_by_label("Sort breakdown").select_option("duration")
    page.get_by_label("Reporting period").select_option("30")
    expect(chart).to_have_count(30)
    data = page.request.get(api + "insights?days=30").json()
    expect(summary).to_have_text(f"{data['summary']['total']:,}")
    expect(page.get_by_text("Reported usage")).to_be_visible()
    expect(page.locator(".ins-body")).not_to_contain_text("First-party data readiness check")
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for selector in (".ins-trend", ".ins-scroll", ".ins-ranking tbody tr:first-child"):
            assert page.locator(selector).evaluate("el => el.scrollWidth <= el.clientWidth")
        expect(page.locator(".ins-ranking tbody td").last).to_have_attribute(
            "data-field", "Completion"
        )
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--channel")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        check(browser.new_page(), args.url)
        browser.close()
    print("Workspace telemetry, keyboard and mobile checks passed.")
