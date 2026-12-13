# Studio HTTP load check

From the repository root, use a Python 3.10+ virtual environment and run

```sh
python -m pip install -e '.[dev,server]'
python -m scripts.benchmark_studio
```

The command starts a temporary Uvicorn server on a free loopback port. It sets
both admission limits to five, generates separate operator and viewer keys,
and creates an isolated SQLite database. One operator submits five unique
release-plan workflows using the bundled offline provider. Each of twenty
viewer identities opens its own HTTP event stream, four per run. The server
and temporary data are removed when the test exits.

The check verifies a common interval with all five runs executing and all
twenty streams open. Each viewer must receive ten contiguous events, agree
with the other viewers on its run, and match the final editor output to the
submitted prompt and the saved snapshot. A missing event, incorrect output,
stream failure or unconfirmed overlap produces a nonzero exit status.

## Reading the JSON report

| Field | Measurement |
| --- | --- |
| `first_event_p95_ms` | Time from opening the GET request through parsing its first event, across 20 viewers. |
| `event_delivery_p95_ms` | Time from the server's journal timestamp through parsing each event, including any initial replay. A complete pass measures 200 deliveries. |
| `failures` | Number of failed submissions, viewer checks and overlap checks. The errors array gives each reason. |

Both percentiles use nearest rank. The journal timestamp precedes transaction
commit, so this measure includes persistence overhead. Clients and server
share a machine, clock and event loop. The check exercises real HTTP, local
storage, authorization and scheduling. It excludes browser rendering, remote
network latency and paid providers. Use a browser trace in the deployment
environment to validate a two-second event-to-display target. Timings are
reported without a machine-dependent pass threshold.

## Example run

On an Apple M4 Pro running macOS on arm64 with Python 3.13.5, one local run
verified all five workflows, twenty concurrent viewers and 200 deliveries
with zero failures. First-event p95 was 58.51 ms and event-delivery p95 was
156.56 ms. Repeat the command on the intended host before setting a service
objective.
