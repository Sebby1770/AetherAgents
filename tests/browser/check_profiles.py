"""Exercise Builder against Studio with --agent-file examples/studio_agents.py."""

import argparse
import ast
import json
import re

from playwright.sync_api import Page, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url + "#builder")
    dialog = page.get_by_role("dialog")
    library = page.get_by_role("button", name="Open workflow library")
    operation = page.get_by_role("combobox", name="Operation", exact=True)

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def download(label: str) -> str:
        with page.expect_download() as saved:
            click(label)
        return saved.value.path().read_text(encoding="utf-8")

    # Saved workflows appear above starters, including any with this same title.
    library.click()
    dialog.get_by_role("button", name=re.compile("^Meeting digest")).last.click()
    click("Edit Action list")
    page.get_by_label("Output note", exact=True).fill("Local note")
    operation.select_option(label="Action finder · v1")
    expect(page.get_by_label("Output note", exact=True)).to_have_count(0)
    click("Edit Notes")
    click("Add agent")
    dialog.get_by_role("button", name=re.compile("^Action finder")).click()
    expect(page.get_by_label("Agent name", exact=True)).to_have_value("Action finder")
    expect(operation).to_have_value("agent:action-items")
    click("Workflow")
    page.get_by_label("Workflow name", exact=True).fill("Commitment review")
    with page.expect_response("**/studio/api/blueprints") as saved:
        click("Save version")
    assert saved.value.status == 201
    entry = saved.value.json()
    assert entry["version"] == 1
    expect(page.get_by_role("button", name="Run workflow", exact=True)).to_be_enabled()

    page.reload()
    expect(library).to_have_text("Commitment review")
    for name in ("Action list", "Action finder"):
        click("Edit " + name)
        expect(operation).to_have_value("agent:action-items")

    click("Export workflow")
    definition = json.loads(download("Download JSON"))
    assert definition["nodes"] == [
        {key: value for key, value in node.items() if key != "role"} for node in entry["nodes"]
    ]
    profiles = {node["name"]: node for node in definition["nodes"] if node["operation"] == "agent"}
    assert set(profiles) == {"Action list", "Action finder"}
    for node in profiles.values():
        assert node["profile_id"] == "action-items" and node["profile_revision"] == "v1"
        assert node["depends_on"] == ["notes"] and node["description"] == ""
    extra = profiles["Action finder"]["id"]
    assert extra != "actions"
    click("Python")
    # Inspect the exported script's syntax and embedded data without running it.
    script = ast.parse(download("Download Python"))
    literals = [
        node.value
        for node in ast.walk(script)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.startswith("{")
    ]
    assert len(literals) == 1 and json.loads(literals[0]) == definition
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "load_agent_profiles"
        and len(node.args) == 1
        and ast.unparse(node.args[0]) == "sys.argv[1]"
        for node in ast.walk(script)
    )
    page.keyboard.press("Escape")

    click("Run workflow")
    expect(dialog).to_contain_text("server agents")
    dialog.get_by_label("Task prompt").fill("Team met. Maya   will review. Luca must reply.")
    with page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith("/studio/api/runs")
        )
    ) as started:
        click("Start run")
    assert started.value.status == 202 and started.value.json()["workflow_id"] == entry["id"]
    output = page.get_by_role("region", name="Workflow output")
    expect(output).to_be_visible()
    for node_id in ("actions", extra):
        output.get_by_label("Show agent output").select_option(value=node_id)
        assert output.locator("pre").text_content() == "- Maya will review.\n- Luca must reply."
    # Simulate a removed profile. The API suite also covers server-side enforcement.
    page.route("**/studio/api/agent-profiles", lambda route: route.fulfill(json={"profiles": []}))
    page.goto(url + "#builder")
    page.reload()
    expect(library).to_have_text("Commitment review")
    click("Edit Action list")
    expect(operation).to_have_value("unavailable")
    click("Run workflow")
    expect(page.get_by_role("alert")).to_contain_text("unavailable")
    expect(dialog).to_have_count(0)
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
    print("Server agent selection, pinned exports and workflow execution checks passed.")
