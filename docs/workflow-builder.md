# Compose a workflow in Studio

Turn meeting notes into a short brief, a checklist and a list of recurring topics. Each branch reads the same notes, then the final agent combines all three results. You can run this graph offline from Studio or from a Python script.

[Desktop preview](images/builder.png) · [Mobile preview](images/builder-mobile.png)

## Try a change

From the repository root in a Python 3.10+ virtual environment, install the Studio extra and start a local workspace.

```sh
python -m pip install -e '.[server]'
python -m aetheragents.studio --database ./studio.sqlite3
```

1. Open [Builder](http://127.0.0.1:8000/studio/#builder). Select the workflow name to open the library and choose **Meeting digest**.
2. Choose **Sample input**. Enter a few lines of notes, including at least two sentences that share a topic. Choose **Apply input**.
3. Select **Digest**. In **Receives from**, move **Action list** up to put the checklist first. You can also disconnect inputs or add an agent to the selected branch.
4. Choose **Save & run** and then **Start run**. The task prompt is editable for this run. When the run completes, **Workflow output** shows the final digest. Choose another agent from **Show agent output** to inspect its text, then use **Copy output** or **Save text**.
5. Go back to **Builder**, select **Digest** and add an **Output note**, such as “Confirm the owners at the next standup.” Choose **Save version**. **Version history** lets you run the earlier version or restore its definition as a draft.

Drag agents to rearrange the canvas. Select the plus on a source and then another agent to connect them. Use **Auto arrange** to reset the layout. Versions store the connections and their order. Screen positions and zoom are local to the current view.

Draft edits live in the browser tab. A saved version is immutable. Restoring an older version and saving your changes creates another version. **Workflow → Make a draft copy** starts a separate draft. Other workspace members can see published workflows, including sample input and output notes. Keep confidential text out of these fields. Workflow definitions persist independently of the [run history retention period](durable-runs.md#limits-and-data-handling).

Choose **Test workflow** to run a [test suite](workflow-tests.md) against a saved version. After a successful run, **Create test** drafts checks from the final outputs. Use **Replay run** to [inspect the recorded execution](run-replay.md).

## What each agent does

The six built-in operations run locally and give deterministic results. A step without dependencies receives the run prompt. A step with dependencies receives their outputs in the listed order, separated by two newlines. **Output note** appends literal guidance to the result, so the next agent also sees it. No language model interprets the note.

| Operation | Definition value | Result |
| --- | --- | --- |
| Clean text | `clean` | Collapse repeated whitespace within each line and remove blank lines. |
| Brief | `brief` | Select up to three distinct sentences that contain recurring terms and keep them in source order. |
| Checklist | `checklist` | Convert each distinct sentence or line into an unchecked item, stripping common list markers. |
| Keywords | `keywords` | Rank up to eight frequent terms with counts. Brief and Keywords skip short terms and common English words. |
| Statistics | `stats` | Count words, case-insensitive distinct words, nonblank lines and characters in the incoming text. |
| Combine | `combine` | Join paragraphs in input order, keeping the first of each case-insensitive duplicate. |

Keep an eye on long branches. Each built-in operation emits at most 6,000 characters, including the optional note. A shortened result includes an explicit marker. Studio records zero provider cost for these operations. Token counts are estimates from the offline provider and count towards a configured token cap. For a provider-backed graph with tools, see [trusted Python workflows](workflows.md).

### Use your own agent in the canvas

With [server profiles](agent-profiles.md) enabled, **Add agent** and **Operation** also list trusted Python agents. A server step stores the selected profile ID and revision. Its factory controls its behavior, output limits, instructions and tools. Switching to a profile clears the local output note. If a profile is missing or has changed, select the available revision and save a new workflow version.

## Take a workflow into Python

Choose **Export workflow**. **Download JSON** saves the portable definition, including sample input. **Python** creates a script that embeds it and runs the graph. Both exports leave out the workspace, version history and previous run results. Choose **Import JSON** in the workflow library to open a local definition of up to 128 KiB as a draft.

A Python export with server steps expects the path to a trusted profile file as its first argument. See the [profile example](agent-profiles.md#try-the-offline-profile).

The compiler works with the core package and requires no server dependencies. This example runs a checklist and word count independently, then combines their results.

```python
from aetheragents.blueprints import build_blueprint

definition = {
    "name": "Launch handoff",
    "prompt": "Confirm the owner. Review launch metrics.",
    "nodes": [
        {"id": "todo", "name": "Actions", "operation": "checklist"},
        {"id": "size", "name": "Size", "operation": "stats"},
        {
            "id": "report",
            "name": "Report",
            "operation": "combine",
            "depends_on": ["todo", "size"],
        },
    ],
}
graph = build_blueprint(definition)
result = graph.run(definition["prompt"])
print(result.outputs["report"])
```

The report begins with two unchecked items and includes a count of six words. To use your exported JSON, read it with `json.loads(Path("workflow.json").read_text(encoding="utf-8"))` after adding `import json` and `from pathlib import Path`. Pass the resulting dictionary to `build_blueprint`. Use `await graph.arun(text)` inside an active event loop. Checkpoints are tied to the input, definition and operation revision.

### Replace an operation in Python

The exported graph can mix local operations with trusted Python agents. For example, keep the two branches from **Launch handoff** and replace the final combine operation. This version uses an offline provider so you can inspect exactly what the editor received.

```python
from aetheragents import Agent, MockProvider, max_length

provider = MockProvider(handler=lambda messages: "Handoff\n" + messages[-1].content)
editor = Agent("editor", provider, output_guardrails=[max_length(6000)])
graph = build_blueprint(definition, agents={"report": editor}, revision="editor-v1")
result = graph.run(definition["prompt"])

context = result.outputs["todo"] + "\n\n" + result.outputs["size"]
assert provider.calls[0][-1].content == context
assert result.outputs["report"] == "Handoff\n" + context
assert result.nodes["report"].agent == "editor"
```

Use the exported **node ID** as the key in `agents`. Results keep that ID. The graph schedules work by `Agent.name`, which can differ from the node ID and display name. Give each distinct instance a unique, nonblank name. Unchanged operations already use their node IDs as names. If two nodes share the same agent instance, they run one at a time.

A replacement receives the run prompt for a root node or the ordered dependency outputs joined by two newlines for a downstream node. The downstream prompt omits the original task unless an upstream agent passes it along. The replacement controls its own instructions and output. Its local operation and **Output note** are skipped. Other nodes still pass along their own notes.

The SDK passes the supplied run prompt and custom outputs through in full. The 4,000-character limit applies to the definition's sample input and Studio run requests. The example uses `max_length(6000)` to reject oversized custom outputs, which blocks dependent nodes. Choose input and output guardrails and budgets for your own provider.

Supply a nonblank `revision` whenever you bind agents. Checkpoints include the bound node IDs, agent names and revision in their fingerprint. Change the revision when provider settings, instructions, tools or implementation change. The compiler cannot infer these changes from the agent name. Bindings live only in your Python process. Studio's publication and run endpoints reject `agents` and `revision` fields. Use `profile_id` and `profile_revision` with `operation="agent"` to refer to a host-configured agent in Studio.

### Definition limits

Give the workflow and each agent a name of 1–80 characters. A workflow can have an optional `description` of up to 400 characters, an optional example `prompt` of up to 4,000 characters and 1–12 `nodes`. Each node needs an `id`, `name` and `operation`. A node's optional `description` holds its output note of up to 500 characters.

IDs must be unique within a workflow. Start with a lowercase ASCII letter and use up to 32 lowercase letters, digits or underscores. The ID `input` is reserved. Each `depends_on` array can reference up to six distinct nodes, in any order. The graph must be acyclic. The server rejects unknown operations, code, tool configurations and other unexpected fields.

## Publish and run through the API

The following paths are relative to `/studio/api`. A shared runtime derives the workspace and role from the authenticated identity.

| Endpoint | Who can use it | Response |
| --- | --- | --- |
| `POST /blueprints` | Operator or admin | Save a version and return its catalog entry with HTTP 201. |
| `GET /workflows` | All workspace members | Built-ins, allowed local workflows and the latest version of each publication. |
| `GET /blueprints/{blueprint_id}` | All workspace members | A `versions` array ordered newest first. |
| `POST /runs` | Operator or admin | Queue a [durable run](durable-runs.md#submit-reconnect-and-cancel) of the selected version. |

For the first publication, send a JSON object containing `definition` and a unique `request_key` of 1–160 characters without whitespace. For revisions also send `blueprint_id` and set `base_version` to the current version number. A stale edit returns HTTP 409. Reopen the latest version and reapply your changes. Retrying the same payload with the same key and user returns the original entry, even after another version has been published.

Use the catalog entry's **`id`** as the run's `workflow_id`. The **`blueprint_id`** identifies the whole version history. A queued run keeps the specific version requested, including when workers restart. Pausing a workspace blocks new executions while still allowing edits.
