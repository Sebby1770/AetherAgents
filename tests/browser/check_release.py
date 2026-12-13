"""Browser regression covering release versions, approvals, recovery and mobile use."""

import argparse
import json
import re

from playwright.sync_api import Page, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(7000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    dialog = page.get_by_role("dialog")

    def click(name: str) -> None:
        page.get_by_role("button", name=name, exact=True).click()

    def current() -> None:
        expect(page.locator('[data-panel="review"]')).to_have_attribute("aria-busy", "false")

    expect(page.get_by_role("heading", name="Hold at 5%")).to_be_visible()
    click("Inspect evidence ↗")
    expect(dialog).to_contain_text("48 / 2,000")
    expect(dialog).to_contain_text("+1.90 pp")
    page.keyboard.press("Escape")
    click("+ New review")
    click("Run review")
    expect(page).to_have_url(re.compile(r"#review/[0-9a-f]+/evidence$"))
    current()
    original = page.url
    click("Record decision")
    dialog.get_by_label("Reason").fill("Verified the mobile-wallet regression.")
    dialog.get_by_label("Active review time in seconds").fill("120")
    dialog.get_by_role("button", name="Record decision").click()
    expect(page.get_by_text("Verified the mobile-wallet regression.", exact=False)).to_be_visible()
    with page.expect_download() as result:
        click("Export evaluation case")
    case = json.loads(result.value.path().read_text(encoding="utf-8"))
    assert case["expected"] == "HOLD" and case["evidence"]["decision_due"]
    click("Approvals")
    click("Draft issue")
    click("Request approval")
    proposal = page.get_by_role("button", name=re.compile("Investigate Mobile wallets"))
    proposal.click()
    click("Decline")
    dialog.get_by_label("Reason").fill("Add the updated observation window.")
    click("Confirm decline")
    click("Draft issue")
    dialog.get_by_label("Title", exact=True).fill("Recheck the wallet cohort")
    click("Request approval")
    revised = page.get_by_role("button", name=re.compile("Recheck the wallet cohort"))
    revised.click()
    click("Run recovery drill")
    click("Approve and interrupt")
    expect(revised).to_contain_text("dispatching", ignore_case=True)
    # A second context must find the durable proposal without local browser storage.
    browser = page.context.browser
    assert browser is not None
    other = browser.new_page()
    other.goto(page.url)
    other.get_by_role("button", name=re.compile("Recheck the wallet cohort")).click()
    other.get_by_role("button", name="Recover receipt").click()
    expect(other.locator(".rv-receipt")).to_have_count(1)
    other.close()
    page.reload()
    expect(revised).to_contain_text("completed", ignore_case=True)
    revised.click()
    click("Repeat approval")
    current()
    expect(page.locator(".rv-receipt")).to_have_count(1)
    click("Compare window")
    dialog.get_by_label("Evidence window").select_option("fresh")
    dialog.get_by_label("Why is the evidence changing?").fill("Fresh window after mitigation.")
    click("Compare versions")
    expect(page.get_by_role("heading", name="Eligible for human review")).to_be_visible()
    expect(page.get_by_text("Reused", exact=True).first).to_be_visible()
    expect(page.get_by_text("Recomputed", exact=True).first).to_be_visible()
    with page.expect_download() as result:
        click("Export JSON")
    report = json.loads(result.value.path().read_text(encoding="utf-8"))
    assert report["review"]["parent_id"] in original
    assert report["review"]["verdict"] == "ELIGIBLE"
    assert report["approvals"] == []
    click("Open parent")
    expect(page).to_have_url(original)
    expect(page.get_by_text("Superseded", exact=True).first).to_be_visible()
    click("Review inbox")
    expect(page.get_by_role("heading", name="Saved reviews")).to_be_visible()
    page.get_by_label("Sort releases").select_option("deadline")
    expect(page.get_by_role("columnheader", name="Decision due")).to_be_visible()
    click("Evaluations")
    expect(page.get_by_text("4 / 4", exact=True)).to_be_visible()
    click("Regression")
    expect(dialog).to_contain_text("scripted agent replies")
    expect(dialog).to_contain_text("The proposed explanation lacks support")
    expect(dialog).to_contain_text("checkout/mobile_wallet.py")
    page.keyboard.press("Escape")
    click("Operations")
    expect(page.get_by_text("review.forked")).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    click("Open navigation")
    click("Release review")
    click("Execution")
    expect(page.get_by_role("heading", name="Execution trace")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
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
    print("Release review, approval recovery and mobile checks passed.")
