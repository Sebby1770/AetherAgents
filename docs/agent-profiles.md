# Use a Python agent in Builder

A Studio operator can select agents that the host has explicitly made available. Each workflow stores a profile ID and revision. The factory, instructions and provider configuration stay on the server. Without a profile file, the six built-in text operations still work offline.

## Try the offline profile

From the checkout, start a local workspace with the [Action finder example](../examples/studio_agents.py).

```sh
python -m pip install -e '.[server]'
python -m aetheragents.studio --agent-file examples/studio_agents.py
```

1. In [Builder](http://127.0.0.1:8000/studio/#builder), choose **Meeting digest** from the workflow library.
2. Select **Action list** and change **Operation** to **Action finder · v1**. The new operation uses a Python agent with `MockProvider`.
3. Choose **Save & run → Start run**. Inspect **Action list** in **Workflow output**. The two sentences with “will” stay in the handoff. The other sentences remain available through **Notes**.

The `--agent-file` option can run alongside `--workflow-file`. The `--factory` option names the workflow factory only. A non-local `--workspace` requires `--identities` to provision profiles there.

To export this workflow, download its Python script from Builder. Run it with a trusted profile file as the first argument. Replace the script name below with your downloaded filename.

```sh
python meeting-digest.py examples/studio_agents.py
```

Both the downloaded script and the profile file execute Python code. Inspect them before running. Only load code from trusted sources. A profile may call external providers, use tools, send data outside your machine or incur charges.

## Define a profile

The file supplies a synchronous `build_profiles()` function returning a list of `AgentProfile` objects. The host loads the file and calls this function at startup. Each selected node calls its own synchronous, zero-argument `factory` at run time. Return a new `Agent` with its own mutable state. Studio sets its name to the node ID, so two nodes can use the same profile independently. Factories can run concurrently in worker threads. Keep imports of sibling modules at file scope.

For a model-backed example, install `python -m pip install -e '.[server,litellm]'` and configure the model and provider credentials in the server environment. Save this in a trusted local Python file and pass its path to `--agent-file`.

```python
import os

from aetheragents import Agent, LiteLLMProvider, max_length
from aetheragents.agent_profiles import AgentProfile

def reviewer() -> Agent:
    return Agent(
        "reviewer",
        LiteLLMProvider(model=os.environ["AETHER_REVIEW_MODEL"]),
        instructions="Extract only explicit commitments. Keep the owner and date.",
        output_guardrails=[max_length(6000)],
    )

def build_profiles() -> list[AgentProfile]:
    return [
        AgentProfile(
            id="commitments",
            name="Commitment reviewer",
            description="Extract commitments with owners and dates using the configured model.",
            revision="v1",
            factory=reviewer,
        )
    ]
```

Keep secrets out of public metadata, inputs, outputs and workflow definitions. Profile names and descriptions are visible to every authorized member of the workspace. Studio redacts recognized patterns in recorded outputs. Provider responses can still reveal sensitive information. Choose guardrails, approved tools and provider spending limits before enabling a shared workspace.

## Profile selection and versioning

`GET /studio/api/agent-profiles` returns a `profiles` array containing only `id`, `name`, `description` and `revision`. In shared mode the workspace selected by `--workspace` can use the catalog. Other workspaces receive an empty list. Viewers can read available profiles. Operators and admins can save and run workflows. Shared hosts should use `--identities` over HTTPS and restrict operator access to people who may use all registered capabilities.

```json
{
  "id": "actions",
  "name": "Action list",
  "operation": "agent",
  "profile_id": "action-items",
  "profile_revision": "v1",
  "depends_on": ["notes"]
}
```

- Each profile ID starts with a lowercase ASCII letter. Use up to 64 lowercase letters, numbers, hyphens or underscores. Each ID must be unique within the file.
- A revision starts with an ASCII letter or number. Use up to 80 ASCII letters, numbers, dots, hyphens or underscores. Update the revision whenever code, provider configuration, instructions, tools or behavior change. Studio relies on this explicit version. Keep every worker on the same configuration.
- A profile node receives the input prompt, or the ordered outputs of its dependencies separated by two newlines. Its optional `description` must be empty. Configure instructions and output limits in the factory.
- Studio verifies the exact ID and revision when publishing a workflow, submitting a run and starting or resuming execution. An unavailable profile blocks new publications or submissions with HTTP 409. Queued or interrupted runs requiring an unavailable revision fail before calling any provider. Select a replacement in Builder and save a new version.
- Built-in operations retain zero cost in mixed graphs. Profiles use the same [token and cost rules](durable-runs.md#limits-and-data-handling) as trusted Python workflows. A cost cap requires a recognized model price even for a custom offline profile. A missing cost estimate displays as unknown. Enforce separate limits for tool actions and external services.

## Embed or run from Python

`create_studio_app(agent_file="profiles.py", settings=settings)` loads the same registry. For an embedded HTTP server, pass `studio_agent_file="profiles.py"` to `aetheragents.server.create_app`. Set `StudioSettings.workflow_workspace` to the authorized workspace.

To use a [Builder JSON export](workflow-builder.md) directly, the core package and any dependencies of your trusted file are sufficient.

```python
import json
from pathlib import Path
from aetheragents.agent_profiles import load_agent_profiles

definition = json.loads(Path("meeting-digest.json").read_text(encoding="utf-8"))
profiles = load_agent_profiles("examples/studio_agents.py")
graph = profiles.build(definition)
print(graph.run(definition["prompt"]).outputs)
```

A standalone Python process uses its own configuration and permissions. Studio's workspace controls and run-wide limits apply only inside Studio. The lower-level `build_blueprint` API also allows [explicit bindings by node ID](workflow-builder.md#replace-an-operation-in-python). Missing bindings for profile nodes raise an error.
