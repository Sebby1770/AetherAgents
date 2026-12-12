# Run, observe and evaluate agents

All commands below work offline after installing `pip install -e '.[dev,server]'`.
Python factory files are trusted application code: loading a factory executes
that file and calls its factory function.

## AetherAgents Studio

From the source checkout, install the server extra and start the bundled web
interface. The Python package includes its JavaScript, styles and font.

```bash
python -m pip install -e '.[server]'
python -m aetheragents.studio
```

The command prints the address and binds to the loopback interface on port 8000.
Use `--port 8001` to choose another port. The standalone runtime accepts four
concurrent workflows and applies a 30-second deadline to each run.
[Open the local Studio](http://127.0.0.1:8000/studio/).

| Workflow | What the specialists hand to the editor |
| --- | --- |
| Research brief | A plan for gathering evidence and criteria for judging it |
| Release plan | Pilot and rollout milestones, acceptance checks and rollback criteria |
| Incident review | A timeline outline, comparison groups and questions for follow-up |

Start with the [release review walkthrough](release-studio.md) for a synthetic
checkout release, role-based approvals, shadow mode and receipt recovery.
For the graph editor's inputs and outputs, choose **Workflows**, then **Run
workflow**. Edit the prompt and select **Start run**. Each template uses a fresh
graph with offline providers. After intake, both specialists can run in parallel.
Select a node to inspect its dependencies, current state and output.

**Run history** reads the server journal. Closing a tab detaches the viewer.
**Cancel run** explicitly stops work. Filter history by status, workflow or task
text. Open a run and select **Download run JSON** to save its results.
An unauthenticated local session can also show legacy browser entries.

The CLI stores local history in `~/.local/share/aetheragents/studio.sqlite3`,
or `team.sqlite3` with `--identities`. Use `--database` to select the file and
`--retention-days` to change the default 30-day retention. Embedded apps
need a configured path for persistence across process restarts. See the
[durable run guide](durable-runs.md) for API examples, retention and recovery.

### Open a workflow from the repository

Pass a trusted Python workflow file to the launcher to inspect your own graph.
The included example runs offline and shows two agents feeding a third.

```bash
python -m aetheragents.studio --workflow-file examples/workflow_cli.py
```

Studio lists the local workflow alongside the bundled templates. The file must
export a synchronous `build_workflow()` function that returns a fresh
`WorkflowGraph` for each run. Use `--factory NAME` for a different function.
Studio calls the factory once at startup to discover the graph and once per run
to create the agents. Keep the node IDs, agents and dependencies consistent
between calls. The file executes on the server. Runs use the providers and
tools configured by the factory, including any external calls they make.

### Host Studio with an existing agent API

Set `studio=True` when building the FastAPI app to add the same catalog and UI
under `/studio/`. To include a trusted workflow from disk, pass
`studio_workflow_file="examples/workflow_cli.py"` to `create_app`. Its optional
`studio_factory` argument defaults to `"build_workflow"`. Registered agents
remain available through the agent API. To require a key, set `AETHER_HTTP_TOKEN` in the server environment and pass it
when constructing the app.

```python
import os

from aetheragents import Agent, MockProvider
from aetheragents.server import create_app

app = create_app(
    {"assistant": Agent("assistant", MockProvider())},
    studio=True,
    api_key=os.environ["AETHER_HTTP_TOKEN"],
    max_concurrency=4,
    request_timeout_s=60,
)
```

The browser can load the static interface before authentication. Enter the
server's API key in **Connect to runtime** to load workflows and run them.
Studio keeps the key in the page's memory and sends it as a Bearer token to
the Studio API. Reloading the page requires entering it again. Studio runs
share the server's active-request limit and whole-run deadline with agent runs. A protected Studio shows saved runs after the browser connects
to the catalog.

### Stream a workflow from the command line

The browser uses [server-managed runs](durable-runs.md#submit-reconnect-and-cancel).
Use that API for team workspaces and when a cost or token cap is configured.
For compatibility, a local runtime without those caps also supports the direct
stream below. This stream ends with its connection and has no saved run ID.
`GET /studio/api/workflows` lists available IDs, prompts and dependencies.

```bash
curl -N -H 'Content-Type: application/json' \
  -d '{"prompt":"Plan the pilot launch for a shared workspace."}' \
  http://127.0.0.1:8000/studio/api/workflows/release-plan/run
```

For a protected server, add `-H "Authorization: Bearer ${AETHER_HTTP_TOKEN}"`.
The NDJSON stream carries `GraphEvent` snapshots and ends with a `result`
containing the per-node outputs and statuses. For a local workflow factory,
Studio exposes node status, output, duration and token totals. A runtime
failure or deadline can end the stream with an `error` record after HTTP 200
has already been sent.

## CLI sessions and traces

```bash
aetheragents run "hello" --session runs/conversation.json --stream
aetheragents run "continue" --session runs/conversation.json --json --trace runs/trace.json
aetheragents run --agent-file examples/quickstart.py "Multiply 6 by 7" --html-trace runs/trace.html
```

`--session` loads existing history and saves accepted turns. `--stream` prints
text as it arrives; guardrails and structured output can buffer it until
validation. `--json` writes one result object to stdout, including run ID,
elapsed seconds, usage, completion costs and tool traces. Diagnostic output from
factories and tools goes to stderr in JSON mode. `--trace` saves the JSON result
while `--html-trace` writes an HTML view.

Use `--max-cost-usd 0.25` to override the agent's estimated budget for one run.
Budget checks happen after completed provider responses, so they can overshoot
by one completion. Unknown prices and attempts without returned usage are not
included in budget enforcement.

## Workflow commands and live progress

```bash
# Validate the factory's graph and render its dependencies; no agent calls.
aetheragents workflow --workflow-file examples/workflow_cli.py --dry-run

# Run the graph and save completed tasks.
aetheragents workflow "Plan a release" --workflow-file examples/workflow_cli.py \
  --checkpoint runs/release.json --json

# Resume the same input; completed tasks are reused.
aetheragents workflow "Plan a release" --workflow-file examples/workflow_cli.py \
  --checkpoint runs/release.json --resume --events
```

The factory defaults to `build_workflow`; use `--factory` to choose another
name. It must synchronously return a `WorkflowGraph`. `--events` emits one JSON
object per line, suitable for a UI or log consumer. It includes `started`,
`node_started`, `node_completed`, `node_failed`, `node_blocked`, and a terminal
`result` event. `--verbose` writes human-readable progress to stderr instead.

In Python, use the same event stream directly:

```python
from contextlib import aclosing

async with aclosing(graph.astream("Plan a release", checkpoint="runs/release.json")) as events:
    async for event in events:
        if event.node_id:
            print(event.type, event.node_id)
        if event.type == "result":
            result = event.result
```

The `started` snapshot includes nodes reused from a checkpoint. Node snapshots
are detached: editing an event cannot change the running workflow. Checkpoints
are saved before terminal node events are emitted. Closing the stream cancels
and drains active async tasks. Use `aclosing` when breaking out early. A graph
instance accepts one run at a time; separate instances still need separate
checkpoint paths and independent mutable agent state.

CLI exit codes are `0` for success, `1` for a failed run/evaluation, `2` for
argument/loading errors, and `130` for interruption. See [workflows.md](workflows.md)
for checkpoint boundaries and why interrupted side effects may repeat.

## Concurrent evaluation

```python
from aetheragents import Agent, MockProvider, arun_cases

def build_agent():
    return Agent("echo", MockProvider(handler=lambda messages: messages[-1].content))

report = await arun_cases(build_agent, [
    {"name": "exact", "prompt": "hello", "expect_exact": "hello"},
    {"name": "small", "prompt": "short", "max_tokens": 20},
], max_concurrency=2, timeout_s=10)

print(report.passed, report.total_tokens, report.p95_latency_s)
report.write_json("runs/evaluation.json")
report.write_html("runs/evaluation.html")
```

Concurrency requires a synchronous factory that creates a fresh agent for each
case. The factory must also provide independent provider/memory state when
needed. Supplying an agent directly preserves sequential evaluation behavior.
For a synchronous application, call `run_cases` with the same options.

Assertions support exact text, included/excluded text, regular expressions,
JSON shape, requested tools, successful tools (`expect_tool_success`), maximum
tokens and maximum estimated cost. A requested cost assertion fails when cost
is unknown. Token/cost assertions assess completed runs; they are not execution
budgets. Per-case timeouts cover the asynchronous run, excluding synchronous
factory setup. `stop_on_fail=True` requires concurrency 1.

```bash
aetheragents eval examples/eval_cases.jsonl --concurrency 4 --timeout 10 \
  --json runs/evaluation.json --html runs/evaluation.html
aetheragents eval my_cases.jsonl --agent-file my_agent.py --isolate --stop-on-fail
python examples/async_evaluation.py
```

Reports retain input order even when cases finish out of order. They include
elapsed wall time, mean/p95 per-case latency, total reported tokens, pass rate,
known cost and the count of unmeasured cases. Failed attempts without results
remain unmeasured; a total that includes them is unknown rather than zero.

## Completion accounting

`AgentResult.completions` records each successful provider response's model,
usage and captured estimate. The final cost is the sum of these records, so
switching models during a run does not reprice earlier tokens. Registering new
prices later does not alter captured estimates or restored checkpoints.

```python
for completion in result.completions:
    print(completion.model, completion.usage.total_tokens, completion.cost_usd)
print(result.run_id, result.duration_s, result.cost_usd)
```

An unknown completion price makes `result.cost_usd` unknown. Built-in prices are
estimates; register your own with `register_model_cost`. Calls that fail without
returning usage cannot be measured. This is observability, not a billing ledger.

## HTTP service

```python
import os
from aetheragents import Agent, MockProvider
from aetheragents.server import create_app

app = create_app(
    {"assistant": Agent("assistant", MockProvider())},
    api_key=os.environ["AETHER_HTTP_TOKEN"],
    max_concurrency=4,
    request_timeout_s=60,
)
```

With `api_key`, agent routes require `Authorization: Bearer <token>`. `/health`
stays public. `GET /agents/{name}` exposes tool schemas and configured limits,
excluding instructions and credentials. Authentication is optional for local
use; the application does not terminate TLS.

POST to `/agents/{name}/run` or `/agents/{name}/stream` with a `prompt` and
optional `timeout_s` and `max_cost_usd`. The request timeout overrides the app's
default and covers the whole run, not each token separately. Concurrency limits
apply to one app instance; excess requests receive 429 without calling agents.
Shared mutable agents still require application-level state isolation.

Run failures return `{"error":{"type":"...","message":"..."}}` with an
appropriate HTTP status. Stream failures send a terminal SSE `error` event;
clients must check for it because headers may already have committed HTTP 200.
Successful streams end with `result`. Public errors omit raw provider and tool
exception text. Deadlines and cancellation stop async work; synchronous tools
already running in threads may still finish their side effects.
