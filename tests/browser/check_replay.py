"""Exercise read-only replay with the durable event journal, including mobile and recovery."""

import argparse
import json
from uuid import uuid4

from playwright.sync_api import Page, Route, expect, sync_playwright


def verify(page: Page, url: str) -> None:
    page.set_default_timeout(8000)
    errors, writes = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    api = url + "api/runs"
    prompt = f"Send pilot notes by Friday. Ref {uuid4().hex[:8]}"
    response = page.request.post(
        api, data={"workflow_id": "release-plan", "prompt": prompt, "request_key": uuid4().hex}
    )
    assert response.status == 202, response.text()
    run_id = response.json()["id"]
    history = page.request.get(f"{api}/{run_id}/events")
    assert history.ok
    events = [json.loads(line) for line in history.text().splitlines()]
    assert events[-1]["type"] == "result"
    # Any subsequent action in a replay should operate on the recording.
    page.on("request", lambda r: writes.append(r.url) if r.method != "GET" else None)
    page.goto(url + "#history")
    rows = page.get_by_role("region", name="Run history")
    rows.get_by_text(prompt, exact=True).click()
    opener = page.get_by_role("button", name="Replay run", exact=True)
    opener.click()
    dialog = page.get_by_role("dialog", name="Run replay")
    slider = dialog.get_by_role("slider", name="Replay event")
    detail = dialog.locator(".rp-detail")
    event_log = dialog.get_by_role("group", name="Recorded events")
    expect(slider).to_have_value(str(len(events)))
    expect(event_log.get_by_role("button")).to_have_count(len(events))
    expect(dialog.locator(".rp-bar")).to_have_count(4)
    expect(dialog.locator(".rp-grid path")).to_have_count(4)
    expect(dialog.get_by_text("0 running · 2 at peak")).to_be_visible()
    expect(detail.get_by_role("heading", name="Editor")).to_be_visible()
    expect(detail).to_contain_text(prompt)
    detail.get_by_role("button", name="Planner").click()
    expect(detail.get_by_role("heading", name="Planner")).to_be_visible()
    expect(dialog.get_by_role("button", name="Inspect Planner")).to_be_focused()
    slider.press("Home")
    expect(slider).to_have_value("1")
    expect(detail.get_by_role("heading", name="Task prompt")).to_be_visible()
    dialog.get_by_role("button", name="Next event").click()
    expect(slider).to_have_value("2")
    expect(detail).to_contain_text("Waiting for output.")
    dialog.get_by_role("button", name="Previous event").click()
    expect(slider).to_have_value("1")
    dialog.get_by_role("button", name="Inspect Intake").click()
    expect(slider).to_have_value("3")
    expect(detail.locator("pre")).to_have_text(prompt)
    slider.press("ArrowRight")
    slider.press("ArrowRight")
    expect(dialog.get_by_text("2 running · 2 at peak")).to_be_visible()
    event_log.get_by_role("button").first.press("End")
    expect(slider).to_have_value(str(len(events)))
    dialog.get_by_role("button", name="Play replay").click()
    expect(dialog.get_by_role("button", name="Pause replay")).to_be_visible()
    expect(slider).not_to_have_value(str(len(events)))
    dialog.get_by_role("button", name="Pause replay").click()
    expect(dialog.get_by_role("button", name="Play replay")).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()
    page.keyboard.press("Escape")

    # The unavailable definition belongs to an older version. Its two attempts
    # include recovery, a blocked stage and a missing timestamp.
    run = {
        "id": "old-run",
        "name": "Old graph",
        "started": 1_750_000_000_000,
        "duration": 1.2,
        "workflow_id": "bp-" + "a" * 32 + "-v3",
        "prompt": "Review an older run",
        "status": "failed",
        "nodes": {
            "source": {"status": "completed"},
            "writer": {"status": "failed"},
            "editor": {"status": "blocked"},
        },
    }
    legacy = [
        {"type": "started"},
        {"type": "node_started", "node_id": "source"},
        {
            "type": "node_completed",
            "node_id": "source",
            "node": {"result": {"output": "<em>raw</em>"}},
        },
        {"type": "node_started", "node_id": "writer"},
        {"type": "started", "reused": ["source"]},
        {"type": "node_started", "node_id": "writer"},
        {"type": "node_failed", "node_id": "writer", "node": {"error": "Review failed"}},
        {"type": "node_blocked", "node_id": "editor", "node": {"error": "Dependency failed"}},
        {"type": "result"},
    ]
    run["seq"] = len(legacy)
    for seq, event in enumerate(legacy, start=1):
        event.update(run_id=run["id"], seq=seq, attempt=1 if seq <= 4 else 2)
        if seq != 5:
            event["at"] = run["started"] + seq * 20

    def recording(route: Route) -> None:
        route.fulfill(body="\n".join(map(json.dumps, legacy)), content_type="application/x-ndjson")

    page.route("**/api/runs", lambda route: route.fulfill(json={"runs": [run]}))
    page.route("**/old-run/events", recording)
    page.route(
        "**/old-run/events",
        lambda route: route.fulfill(status=404, json={"detail": "Run expired"}),
        times=1,
    )
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(reduced_motion="reduce")
    page.reload()
    rows.get_by_text(run["prompt"], exact=True).click()
    opener.click()
    expect(dialog).to_contain_text("Run expired")
    dialog.get_by_role("button", name="Retry replay").click()
    expect(dialog).to_contain_text("Positions follow event order")
    expect(dialog).to_contain_text("v3")
    expect(detail).to_contain_text("Review failed")
    expect(detail).to_contain_text("Attempt 2")
    expect(dialog.locator(".rp-bar")).to_have_count(4)
    event_log.get_by_role("button").nth(4).click()
    expect(detail).to_contain_text("Reused source")
    dialog.get_by_role("button", name="Inspect source").click()
    expect(detail).to_contain_text("<em>raw</em>")
    expect(detail.locator("em")).to_have_count(0)
    dialog.get_by_role("button", name="Inspect editor").click()
    expect(detail).to_contain_text("Dependency failed")
    for width in (390, 320, 700):
        page.set_viewport_size({"width": width, "height": 844})
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert dialog.locator(".rp-graph").evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_role("button", name="Close replay").click()
    expect(dialog).to_have_count(0)
    # Reject out-of-order events before displaying any partial output.
    legacy[1]["seq"] = 99
    opener.click()
    expect(dialog).to_contain_text("The recorded sequence has a gap")
    expect(slider).to_have_count(0)
    page.keyboard.press("Escape")

    # Cancellation before a worker can start produces one event and no stage bars.
    run.update(
        status="cancelled",
        seq=1,
        error="Stopped in queue",
        nodes={"source": {"status": "cancelled"}},
    )
    legacy[:] = [
        {
            "type": "error",
            "seq": 1,
            "attempt": 0,
            "run_id": run["id"],
            "at": run["started"],
            "error": {"type": "cancelled", "message": run["error"]},
        }
    ]
    page.reload()
    rows.get_by_text(run["prompt"], exact=True).click()
    opener.click()
    expect(slider).to_be_disabled()
    expect(dialog.get_by_role("button", name="Play replay")).to_be_disabled()
    expect(detail).to_contain_text("Stopped in queue")
    expect(detail).to_contain_text("In queue")
    dialog.get_by_role("button", name="Inspect source").click()
    expect(detail).to_contain_text("No stage events recorded")
    page.keyboard.press("Escape")
    assert not writes, writes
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
    print("Read-only run replay, recovery, keyboard and mobile checks passed.")
