# Workflow insights

Open **Insights** in [Studio](../README.md#try-aetheragents-studio). Select seven or
thirty days to see which workflows ran, how often they finished successfully,
and which stages consumed time or tokens. An empty workspace has no measured
completion rate or latency. Run an offline example from **Workflows** to get
the first measurements.

The dashboard reads the [durable run journal](durable-runs.md) in one SQLite
transaction. Any viewer can use the endpoint. Studio applies the same workspace
and workflow permissions as run history before counting records. Browser-only
history, release decisions and runs from other workspaces stay outside the
report. Deleting a run removes it from the next report.

```sh
curl -fsS 'http://127.0.0.1:8000/studio/api/insights?days=7'
```

The endpoint accepts `days=7` (default) and `days=30`. A shared runtime
requires the same bearer credentials as other Studio requests. The response
includes an `as_of` UTC timestamp. It omits prompts, outputs, actor names,
error text and provider traces.

## Reading the numbers

| Field | Meaning |
| --- | --- |
| `daily` | UTC creation dates from oldest to newest, including the elapsed part of today. Each run contributes once under its latest recorded status. |
| `summary.total` | All visible runs created during the period, including cancellations. |
| `summary.active` | Queued plus running records in that period. |
| `summary.completion_pct` | 100 times completed runs divided by completed plus failed runs. Cancellations and active runs stay outside this denominator. |
| `summary.median_s`, `summary.p95_s` | End-to-end seconds for completed runs, including time in the queue. P95 uses the nearest rank. |
| `previous`, `delta` | Same UTC window shifted back by seven or thirty days, ending at the same time of day. Changes are absolute counts, percentage points and seconds. |
| `workflows` | The ten busiest workflow IDs by total volume. A published blueprint version has its own ID. |
| `agents` | The ten busiest workflow and node ID pairs, ranked by completed plus failed nodes. Node duration covers completed nodes only. |
| `failures` | Up to five most recently submitted runs whose status is failed. The millisecond `started` value matches run history. |

For example, eight completed runs, two failed runs, one cancelled run and
one queued run mean 12 total, one active and an 80% completion rate. With no
completed or failed runs the rate is `null`. With only failures the rate is 0%
and both latency fields are `null`.

## Coverage and limits

- Each period uses the latest 10,000 permitted runs within retention.
  `partial` is true when retention or that limit cuts into the current
  period. Treat counts for affected dates as incomplete.
- `previous` and the delta values are `null` if either period is partial
  or no earlier observations exist. The default 30-day retention covers the
  current 30-day window alone. Set `--retention-days 60` ahead of time for
  30-day comparisons. Increasing retention cannot restore deleted data.
- Stage metrics and labels use up to 500 of the newest current runs, at most
  512 KiB per snapshot and 8 MiB in total. Unreadable or oversized snapshots
  still contribute to the run counts. Historical names fall back to workflow
  IDs if no sampled label is available.
- Compare `usage.sampled_runs` with `summary.total` to see the sample size.
  `usage.tokens` and `usage.cost_usd` sum reported values from completed
  nodes, including completed work within failed or cancelled runs. Totals
  include stages beyond the ten displayed groups. Compare `token_nodes` and
  `cost_nodes` with `completed_nodes` to judge coverage. Missing measurements
  yield `null` when no values are available. A recorded zero stays zero.
- Checkpoint reuse counts a saved node once. Provider retries, interrupted
  calls and work outside the graph can incur additional charges. Use the
  provider's billing records to reconcile actual spend.
