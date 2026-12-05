# Dependency workflows and recovery

Use `Orchestrator.workflow` for a simple ordered pipeline. Use `WorkflowGraph`
when tasks depend on multiple results, independent branches can run in
parallel, or completed work should survive an interrupted run.

```python
from aetheragents import Agent, MockProvider, WorkflowGraph

graph = WorkflowGraph(
    agents=[
        Agent("researcher", MockProvider(["Research findings"])),
        Agent("reviewer", MockProvider(["Risks and constraints"])),
        Agent("writer", MockProvider(["Final report"])),
    ],
    nodes=[
        {"id": "research", "agent": "researcher"},
        {"id": "risks", "agent": "reviewer"},
        {
            "id": "report",
            "agent": "writer",
            "depends_on": ["research", "risks"],
            "prompt": "{input}\nResearch: {research}\nRisks: {risks}",
            "timeout_s": 60,
        },
    ],
    max_concurrency=2,
)

result = graph.run("Prepare a launch plan", checkpoint="runs/launch.json")
assert result.ok
print(result.outputs["report"])
print(graph.to_mermaid())
```

```mermaid
flowchart TD
    research[Research] --> report[Report]
    risks[Risks] --> report
```

Inside an event loop, use `await graph.arun(...)`. Node definitions can also be
`WorkflowNode` instances. Nodes may appear in any order; the graph rejects
cycles, duplicate IDs, unknown agents and missing dependencies before any
model call. Independent nodes start as soon as their dependencies complete,
without waiting for unrelated branches. The concurrency limit applies to
active nodes; nodes using the same agent are serialized within a run.

## Prompts

Without a `prompt`, root nodes receive the original input. Other nodes receive
the original input plus their direct dependencies' labeled outputs.

Templates support `{input}` and `{node_id}` for declared direct dependencies.
Unknown named placeholders are rejected during graph construction. Substitution
happens once, so braces in model outputs never become templates. JSON objects
such as `{"answer": true}` pass through unchanged. The node ID `input` is reserved.

## Failure and cancellation

An agent exception or node timeout produces `status="failed"` and an error
message. Descendants become `blocked`, while independent branches continue.
Inspect `result.failures`, `result.nodes[id].status`, and `result.outputs` to
decide whether the run met your requirements. Results remain in definition
order regardless of completion order.

Cancellation propagates to the caller after in-flight async tasks are cancelled
and drained. Completed results are saved. Cancelling a thread-backed synchronous
tool cannot stop Python code already running in that thread; it may still finish
its side effects. Timeouts therefore do not provide transaction rollback.

## Resume a run

```python
result = graph.run(
    "Prepare a launch plan",
    checkpoint="runs/launch.json",
    resume=True,
)
```

The engine reuses completed nodes and reruns failed, blocked, or interrupted
nodes. Resuming a fully completed checkpoint makes no model calls. Checkpoints
are written with a temporary file and atomic replacement, so a failed write
does not truncate the previous checkpoint. I/O errors are surfaced to callers.

Checkpoint files contain prompts, outputs, messages and tool traces: store
them with the same care as conversation history. Only one run should write a
given checkpoint path. `resume=False` starts fresh and replaces that path.

The graph definition and input must match the saved fingerprint. Checkpoints
do **not** capture external tool state, provider configuration or agent memory.
After changing instructions, models, tools or external inputs, start a fresh
checkpoint. Pydantic structured outputs reload as plain JSON data.

Recovery happens at node boundaries. A tool may finish a side effect before its
node result is saved, so an interrupted node may repeat that tool on resume.
Use idempotency keys or an external transaction store for writes that must not
be repeated. Nodes are never automatically retried during the initial run.

`result.cost_usd` sums completed-node estimates and returns `None` if any model
cost is unknown. It excludes failed attempts and is not a billing ledger.

Run `python examples/durable_workflow.py` for an offline failure-and-recovery demo.
