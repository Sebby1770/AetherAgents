"""Run the Studio Builder regression against a fresh local Studio workspace."""

import argparse
import ast
import json
import re

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(7000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    dialog = page.get_by_role("dialog")
    graph = page.get_by_role("group", name="Editable workflow graph")
    library = page.get_by_role("button", name="Open workflow library")
    name = page.get_by_label("Agent name", exact=True)
    note = page.get_by_label("Output note", exact=True)

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def download(label: str) -> str:
        with page.expect_download() as saved:
            click(label)
        return saved.value.path().read_text(encoding="utf-8")

    def save() -> dict:
        with page.expect_response("**/studio/api/blueprints") as saved:
            click("Save version")
        assert saved.value.status == 201
        entry = saved.value.json()
        expect(page.get_by_text("v" + str(entry["version"]), exact=True)).to_be_visible()
        return entry

    def start(prompt: str, version: int, output_note: str) -> dict:
        dialog.get_by_label("Task prompt").fill(prompt)
        click("Start run")
        recent = page.get_by_role("region", name="Recent runs")
        row = recent.get_by_role("row").filter(has_text=prompt)
        expect(row.get_by_text("Completed", exact=True)).to_be_visible()
        output = page.get_by_role("region", name="Workflow output")
        expect(output).to_contain_text(output_note)
        expect(output).to_contain_text("Words: 6")
        select = output.get_by_label("Show agent output")
        expect(select).to_have_value("digest")
        saved_text = download("Save text")
        select.select_option(label="Source text")
        expect(output.locator("pre")).to_have_text(prompt)
        row.get_by_role("button", name="Inspect Pilot handoff run details").click()
        expect(dialog).to_contain_text(output_note)
        record = json.loads(download("Download run JSON"))
        page.keyboard.press("Escape")
        assert record["workflow_id"].endswith(f"-v{version}")
        assert record["status"] == "completed"
        digest = record["nodes"]["digest"]["output"]
        assert saved_text == digest
        assert output_note in digest and "Words: 6" in digest
        assert "- [ ] Review the pilot." in digest
        return record

    expect(library).to_have_text("Meeting digest")
    expect(graph.get_by_role("button", name=re.compile("^Edit "))).to_have_count(5)
    click("Edit Notes")
    name.fill("Source text")
    click("Connect from Digest")
    click("Edit Source text")
    expect(page.get_by_text("That connection would create a loop.")).to_be_visible()
    click("Add agent")
    dialog.get_by_role("button", name=re.compile("^Statistics")).click()
    expect(name).to_have_value("Statistics")
    click("Undo")
    expect(name).to_have_value("Source text")
    click("Redo")
    expect(name).to_have_value("Statistics")
    click("Disconnect Source text")
    page.get_by_label("Connect input").select_option(label="Source text")
    click("Connect from Statistics")
    click("Edit Digest")
    click("Move Statistics up")
    guidance = 'Review "quality" and {input} → sign off.'
    note.fill(guidance)

    click("Export workflow")
    exported = download("Download JSON")
    definition = json.loads(exported)
    steps = {n["name"]: n for n in definition["nodes"]}
    assert steps["Source text"]["depends_on"] == []
    assert steps["Statistics"]["depends_on"] == ["notes"]
    assert steps["Digest"]["depends_on"] == [
        "summary",
        "actions",
        steps["Statistics"]["id"],
        "topics",
    ]
    click("Python")
    # Validate the exported script and literal definition without executing downloaded code.
    script = ast.parse(download("Download Python"))
    embedded = next(
        n
        for n in ast.walk(script)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith("{")
    )
    assert json.loads(embedded.value) == definition
    assert any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "build_blueprint"
        for n in ast.walk(script)
    )
    page.keyboard.press("Escape")

    library.click()
    click("New workflow")
    click("Discard and open")
    library.click()
    with page.expect_file_chooser() as upload:
        click("Import JSON")
    unknown = json.loads(exported)
    unknown["nodes"][0]["tools"] = ["example"]
    upload.value.set_files(
        {
            "name": "unknown.json",
            "mimeType": "application/json",
            "buffer": json.dumps(unknown).encode(),
        }
    )
    expect(dialog.get_by_role("alert")).to_contain_text("only supported fields")
    with page.expect_file_chooser() as upload:
        click("Import JSON")
    cyclic = json.loads(exported)
    cyclic["nodes"][0]["depends_on"] = ["digest"]
    upload.value.set_files(
        {
            "name": "cycle.json",
            "mimeType": "application/json",
            "buffer": json.dumps(cyclic).encode(),
        }
    )
    expect(dialog.get_by_role("alert")).to_contain_text("would create a loop")
    with page.expect_file_chooser() as upload:
        click("Import JSON")
    upload.value.set_files(
        {"name": "portable.json", "mimeType": "application/json", "buffer": exported.encode()}
    )
    expect(library).to_have_text("Meeting digest")
    click("Workflow")
    page.get_by_label("Workflow name", exact=True).fill("Pilot handoff")
    initial = save()
    assert initial["version"] == 1
    click("Edit Digest")
    expect(note).to_have_value(guidance)
    note.fill("Second edition")
    revised = save()
    assert revised["version"] == 2 and revised["blueprint_id"] == initial["blueprint_id"]
    page.reload()
    expect(library).to_have_text("Pilot handoff")
    click("Edit Digest")
    expect(note).to_have_value("Second edition")

    # Restoring through the unsaved-edits prompt must still produce a new revision.
    note.fill("Discard me")
    click("Version history")
    click("Restore v1")
    click("Discard and open")
    click("Edit Digest")
    expect(note).to_have_value(guidance)
    click("Save & run")
    restored = start("Review the pilot. Send release notes.", 3, guidance)
    assert restored["workflow_id"] == "bp-" + initial["blueprint_id"] + "-v3"

    click("Builder")
    click("Version history")
    click("Run v2")
    pinned = start("Review the pilot. Verify pilot metrics.", 2, "Second edition")
    assert pinned["workflow_id"] == revised["id"]

    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(url + "#builder")
    page.reload()
    expect(library).to_have_text("Pilot handoff")
    expect(page.get_by_text("v3", exact=True)).to_be_visible()
    click("Edit Digest")
    expect(note).to_have_value(guidance)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    click("Version history")
    expect(dialog.get_by_role("button", name="Restore v2")).to_be_visible()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.keyboard.press("Escape")

    # Exercise the client-side read-only presentation. The API suite tests real credentials.
    def viewer(route: Route) -> None:
        response = route.fetch()
        catalog = response.json()
        catalog["identity"]["role"] = "viewer"
        route.fulfill(response=response, json=catalog)

    page.route("**/studio/api/workflows", viewer)
    page.reload()
    expect(library).to_have_text("Pilot handoff")
    expect(page.get_by_text("View only", exact=False)).to_be_visible()
    for action in ("Save version", "Run workflow", "Save & run"):
        expect(page.get_by_role("button", name=action, exact=True)).to_have_count(0)
    click("Version history")
    expect(dialog.get_by_role("button", name="Restore v1")).to_be_visible()
    expect(dialog.get_by_role("button", name=re.compile("^Run v"))).to_have_count(0)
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
    print("Builder editing, exports, versioned runs, mobile and viewer checks passed.")
