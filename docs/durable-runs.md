# Durable workflow runs

A Studio workflow continues when you close the tab. Reopen **Workflows** to follow your latest active run, or open **Run history** to inspect another run in your workspace. A finished run has an **Execution timeline** and a JSON download. **Cancel run** is a separate action that stops the server job.

Use [Replay run](run-replay.md) to step through a terminal recording. [Test lab](workflow-tests.md) uses the same journal to verify outputs and compare versions. Deleting or expiring a run also removes reports that depend on that run. Saved test inputs and expectations have their own lifetime.

## Start a local runtime

```sh
python -m aetheragents.studio --database ./studio.sqlite3 --retention-days 30
```

Runs created in [Builder](workflow-builder.md) use this same journal. Each run keeps the ID of the exact published version that was selected. Later edits leave queued jobs unchanged. [Compare two runs](run-comparison.md) to trace a change across agents or open [Insights](workspace-insights.md) for workspace totals.

Visit [Studio](http://127.0.0.1:8000/studio/#workflows). The built-in graphs use an offline provider. To add a graph, pass `--workflow-file` pointing to [trusted Python code](workflows.md). The factory runs in the server process and must return a fresh graph each time. Give it the same dependencies, configuration and credentials on every worker.

The CLI defaults to `~/.local/share/aetheragents/studio.sqlite3` for local use or `team.sqlite3` in that directory with `--identities`. For an embedded runtime, pass an explicit path to keep history across restarts.

```python
from pathlib import Path

from aetheragents.studio import create_studio_app
from aetheragents.workspace import StudioSettings

app = create_studio_app(
    settings=StudioSettings(
        database=Path("studio.sqlite3"),
        max_active=2,
        queue_timeout_s=60,
        max_tokens=20_000,
        max_cost_usd=0.50,
    )
)
```

Use a local filesystem with SQLite locking and WAL support. Keep the database, its sidecar files and backups private. Use separate databases for different trust boundaries. Multiple processes on one host can share the journal. They must agree on workflow definitions and permissions. This configuration does not provide a distributed queue or cross-host failover.

## Submit, reconnect and cancel

The examples use the default loopback service. On a shared runtime add an `Authorization: Bearer …` header to every request over HTTPS. Studio derives the workspace from the authenticated identity. Use `GET /studio/api/workflows` to discover accessible workflow IDs.

```sh
base=http://127.0.0.1:8000/studio/api/runs
curl -sS -X POST "$base" -H 'Content-Type: application/json' \
  -d '{"workflow_id":"release-plan","prompt":"Plan a staged release","request_key":"pilot-001"}'
```

The response is HTTP 202 with a server-generated `id`, current `status`, event cursor `seq` and node snapshots. A lost response is safe to retry with the same key, user, workflow and prompt. Changing any of those inputs while reusing the key in the same workspace returns HTTP 409. Choose a fresh key for a new execution. Keys are hashed and deduplicated for the lifetime of the run record. Deletion or retention expiry frees the key.

| Endpoint relative to `/studio/api/runs` | Permission | Behavior |
| --- | --- | --- |
| `POST /` | Operator | Submit a prompt of 1–4,000 characters and a non-whitespace request key of 1–160 characters. |
| `GET /?limit=30` | Viewer | Newest accessible snapshots first, up to 100 per request. |
| `GET /{id}` | Viewer | Read a snapshot and its last committed event sequence. |
| `GET /{id}/events?after=0` | Viewer | Replay subsequent events as newline-delimited JSON and follow the run through termination. |
| `POST /{id}/cancel` | Operator | Cancel queued or running work. Repeating this request returns the terminal snapshot. |
| `DELETE /{id}` | Admin | Remove a terminal run and its events. Active runs return HTTP 409. |

All roles can read their permitted workflows. Admins also have operator permissions. Inaccessible IDs return HTTP 404. Operator rights cover the workspace, including runs started by another operator.

```sh
id=REPLACE_WITH_RUN_ID
curl -sS "$base/$id"
curl -sS -N "$base/$id/events?after=0"
```

Start from zero to see the full timeline. After applying a snapshot or event, save its `seq` and use that number as `after` on reconnect. The next record has sequence `after + 1`. A cursor beyond the last commit returns HTTP 409. A terminal cursor returns an empty stream. Events include `run_id`, `attempt` and `at` in Unix milliseconds. A `started` event lists previously completed nodes under `reused`. A `result` event can contain failed or blocked nodes. Check the final snapshot for the overall outcome. An `error` event closes a cancelled or interrupted run.

## Recovery and side effects

Workers claim jobs with a renewable five-second lease. Each claim increases the attempt number. SQLite checks both the lease and the attempt before accepting a write. A node result, snapshot and event sequence commit in one transaction. On startup a worker can reclaim expired jobs, reuse committed outputs and retry unfinished steps. The initial start time still counts toward the run timeout. With mounted ASGI apps that do not run the Studio lifespan, the first run API request also starts scheduling.

A provider call in progress when a process dies can be repeated and billed again. Cancellation immediately prevents further result commits. It cannot retract a remote request, undo an external side effect or forcibly kill synchronous Python code. Use idempotent external actions and check the destination before retrying an ambiguous operation.

Studio fails recovery when the workflow revision changes, a completed output was redacted, or an interrupted node used an agent with tools or memory. Review those cases manually before starting a new run. A workspace pause blocks new submissions and prevents queued or interrupted work from starting. Previously running jobs can finish. Use cancellation to stop them.

## Limits and data handling

- The default workspace limit is four active runs and up to eight queued jobs per active slot. The host also controls concurrent execution. A full queue returns HTTP 429. Jobs that wait longer than the queue timeout fail when next considered for execution. The standalone app allows 30 seconds of execution starting with the first claim.
- `--max-tokens` and `--max-cost-usd` apply across the run. With a cap enabled, the runtime serializes provider streams within that graph, checks allowance before each call and records reported usage when a response completes. One response can exceed the remaining allowance. It stops further calls and tool handling once an overrun is detected. A cost cap requires a recognized model price for custom providers. Demo runs cost zero.
- Token and cost estimates depend on provider usage reports and the bundled price table. A crash before usage is recorded can lose that charge. External tools and independent requests inside trusted Python code fall outside these estimates. For a hard spending ceiling, also enforce limits at the provider.
- The runtime redacts recognized credential patterns and configured literal secrets before saving and executing prompts. It redacts visible outputs before recording them. The journal omits internal messages, tool traces and provider error details. Redaction cannot identify every sensitive value. Treat all prompts and final outputs as visible to authorized workspace members.
- History lives on the server. Shared Studio sessions keep credentials in memory. An unprotected local session can also show legacy browser records. The worker checks terminal history for expiry on startup and hourly. The default retention period is 30 days. Run deletion leaves the workspace audit record in place.
