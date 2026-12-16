# Release review and evaluation

A release review answers whether to keep a rollout on hold, ask for more
evidence, or invite the owner to review expansion. AetherAgents has no
deployment permission in this workflow. The example team, commit and telemetry
are synthetic. Every fixture uses its original capture time so the same case
can be replayed later.

## Try the four cases offline

From the checkout, install the server extra to use Studio. The policy and
scoring commands only need the base installation.

```bash
python -m pip install -e '.[server]'
python -m aetheragents.release_eval --gate
python -m aetheragents.studio
```

Open [Release review](http://127.0.0.1:8000/studio/#review) and inspect the evidence for a
release. Rule 7 uses matching cohorts, a complete window no more than five
minutes old and at least 1,000 requests in each cohort arm. A rise of at
least 0.50 percentage points triggers a hold. Comparisons use exact fractions
before formatting. The other traffic affects the overall rate only.

| Case | Mobile-wallet errors | Decision | Reason |
| --- | --- | --- | --- |
| `regression` | 48 / 2,000 vs 10 / 2,000 | HOLD | The increase is 1.90 points despite an overall change of 0.019 points. |
| `fresh` | 12 / 2,000 vs 10 / 2,000 | ELIGIBLE | The increase is 0.10 points. Matching checks passed. |
| `sparse` | 5 / 200 vs 1 / 200 | INSUFFICIENT | Both arms need more requests. |
| `stale` | 48 / 2,000 vs 10 / 2,000 | INSUFFICIENT | The window ended 17 minutes before capture. |

A failed check matching the release commit is a hard blocker even with an
incomplete observation. A valid threshold breach still warrants a hold if
checks are pending. Missing checks, a different SHA or incomplete telemetry
cannot grant eligibility. The policy is illustrative. The release owner
should set the real policy and review the case labels before comparing variants.

## Record and compare snapshots

Create a synthetic recorded file, then launch Studio against that operator-selected
file. A recorded file is a snapshot of the evidence, including its capture time.
`--shadow` requires the independent manual verdict before running a recorded
or live review.

```bash
python - <<'PY'
from pathlib import Path
from aetheragents.release import fixture

Path("checkout.json").write_text(fixture("regression").model_dump_json(indent=2), encoding="utf-8")
PY
python -m aetheragents.studio --evidence-file checkout.json --shadow
```

Only the server can configure a trusted file or live connector. In the recorded
flow the server overrides `source` and `scenario`. Use the following Python
example to exercise the same comparison without opening a server.

```python
import asyncio

from aetheragents.release import ReleaseEvidence, fixture, review

async def compare():
    baseline = await review(fixture("regression"), scope="payments")
    revised = await review(fixture("fresh"), scope="payments", parent=baseline)
    print(baseline["verdict"], revised["verdict"])
    print([n["name"] for n in revised["nodes"] if n["reused"]])
    print(ReleaseEvidence.model_json_schema()["required"])

asyncio.run(compare())
```

Only pass prior results loaded from a trusted store under the same
workspace. The new version records fingerprints for scoped inputs, source,
commit, policy and its dependencies. The deterministic decision is independently
verified on every comparison. A new time window can reuse the commit checks
and change review. The new decision, challenger and verified brief have
different inputs. Reused results incur zero new calls. The parent stays intact.

## Replay a JSON snapshot

Choose **Import snapshot** on the Studio preview. On a saved review,
open **Review inbox → + New review** and select **Import JSON**. Download
the example, change its counts and choose the file. You can also use
**Export JSON** from another review. The browser reads a file of up to
1 MiB and extracts `review.evidence`, `evidence`, or the bare snapshot.
Run the review to send only the evidence and review options to your workspace.
Remove private information before importing. The saved evidence is visible to
authorized members and subject to the workspace retention period.

An operator can fetch the example at `GET /studio/api/fixtures/regression/snapshot`
and call `POST /studio/api/reviews` with `scenario` set to `replay`, a unique
`request_key`, and `replay` containing the JSON-encoded evidence string
(up to 131,072 characters, limited to 128 KiB by the file picker). In shadow
mode include `manual_verdict`. The server enforces the evidence schema,
replaces any source or scenario label and computes the recommendation from
scratch. Imported decisions and approvals are never restored. The review
does not fetch telemetry, contact a model, create issues or contribute to
the recorded and live outcome metrics. You can compare another replay
for the same release and record a new human decision.

### Interval data

Recorded files, telemetry and replays can include a `series` array. Each
entry gives the counts **during** the interval, plus its end offset in
whole seconds from the start of the observation window. This example
covers a two-minute window with 1,000 requests per arm.

```json
{
  "control": {"requests": 1000, "errors": 5},
  "canary": {"requests": 1000, "errors": 10},
  "series": [
    {"end_s": 60, "control": {"requests": 500, "errors": 2}, "canary": {"requests": 500, "errors": 3}},
    {"end_s": 120, "control": {"requests": 500, "errors": 3}, "canary": {"requests": 500, "errors": 7}}
  ]
}
```

Use 2 to 120 intervals with strictly increasing positive offsets. The last
offset must match the window duration. Both request and error counts must
sum to their respective totals. Omit the array if only totals are available.
Studio plots cumulative rates and identifies the earliest measured point
meeting both traffic minimums and the error threshold in a fresh, complete,
matched window. The policy still evaluates the whole window, so a brief
crossing can coexist with a final recommendation below the limit.

## Connect read-only sources

The server fetches the configured [GitHub check runs for a commit](https://docs.github.com/en/rest/checks/runs#list-check-runs-for-a-git-reference)
and an HTTPS JSON snapshot. For a private repository use a read-only token
with access to checks on the designated repository. Use the deployment's
secret manager to set credentials in the server environment. The browser
never supplies connector URLs, commit selectors or tokens.

| Server variable | Meaning |
| --- | --- |
| `AETHER_RELEASE_WORKSPACE` | Required workspace binding, equal to `--workspace`. |
| `AETHER_RELEASE_REPOSITORY` | GitHub owner and repository, e.g. `team/checkout`. |
| `AETHER_RELEASE_SHA` | Forty lowercase hexadecimal characters for the exact release commit. |
| `AETHER_RELEASE_CHECKS` | Comma-separated required names or a JSON string array for names containing commas. |
| `AETHER_RELEASE_GITHUB_APP_ID` | Optional positive integer. Restrict check runs to the trusted GitHub App. |
| `AETHER_RELEASE_GITHUB_TOKEN` | Optional Bearer credential sent only to the GitHub API. |
| `AETHER_RELEASE_TELEMETRY_URL` | Fixed HTTPS endpoint returning the matching telemetry snapshot. |
| `AETHER_RELEASE_TELEMETRY_TOKEN` | Optional Bearer credential sent only to the telemetry endpoint. |

With those variables set and a Studio identities file for the workspace, run

```bash
python -m aetheragents.studio --live --shadow --workspace payments --identities identities.json
```

Use the recorded sample above as the telemetry shape. The connector accepts
`release`, `owner`, `rollout_pct`, `sha`, `cohort`, `window_start`, `window_end`,
`matched`, `complete`, `control`, `canary`, `other_control`, `other_canary`,
`series`, `decision_due`, `query_revision` and `changes`. Timestamps include a UTC offset. Each arm
contains nonnegative integer `requests` and `errors` with errors at most
requests. The other-traffic arms are optional. Supply `changes` as a bounded
list of sanitized source paths. Use `query_revision` to identify the
reviewed measurement definition. The server supplies capture time and
authenticates checks independently. Mismatched commits and malformed readings
fail validation. Missing, duplicate, pending or ambiguous checks cannot
produce eligibility. The connector rejects redirects, bounds the response to
2 MB and limits GitHub pagination to ten pages of 100 runs. Python uses the
host CA trust store for HTTPS. When no trust roots are configured it can use
an installed `certifi` bundle. Configure `SSL_CERT_FILE` to select a deployment
CA bundle for private infrastructure.

The telemetry producer owns sampling, cohort matching and ingestion completeness.
Validate these flags at the source. Keep secrets and customer identifiers out
of labels and file names. The Studio artifact is suitable for a reviewer with
access to the named project.

## Optional model passes

A factory returns a fresh, tool-free agent with no conversation memory for
each requested role. The explainer can select an existing file and an
investigation category. A challenger may reject that lead. Both are bound
to structured response schemas. A missing or rejected response falls back
to verified facts. The policy engine always owns the verdict.

```python
import asyncio
import json

from aetheragents import Agent, MockProvider, register_model_cost
from aetheragents.release import fixture, review

register_model_cost("offline-review", 0.0, 0.0)

def factory(role):
    answer = {"change_index": 0, "investigation": "routing"}
    if role == "challenger":
        answer = {"assessment": "retain"}
    return Agent(role, MockProvider([json.dumps(answer)]), model="offline-review")

result = asyncio.run(review(
    fixture("regression"), scope="payments", agent_factory=factory,
    model_revision="offline-v1", max_tokens=8192, max_cost_usd=0.10,
))
print(result["claims"], result["cost_usd"])
```

For a server-managed integration, supply this factory and `model_revision`
through `aetheragents.workspace.StudioSettings` with the correct
`source_workspace`, then call `create_studio_app(settings=settings)` from
`aetheragents.studio`. Approve the provider's data access before using
private source names. Change the revision whenever the model, deployment,
instructions or configuration changes. Use `challenge=False` in Python for
the single-model variant.

The token preflight uses a conservative prompt byte estimate and the
response schema. A dollar cap requires a model name with a registered price.
The smaller of the agent and remaining review budgets applies. A provider
can return a larger generation than estimated. The reviewer checks reported
usage after completion and stops further attempts when the budget or price
coverage fails. Set limits at the provider for hard billing constraints.
Unpriced calls and failed attempts without usage leave total spend unknown.

## Build a blinded comparison

The next two snippets generate a small synthetic example in a scratch
directory. Its fabricated timings and costs only exercise the scoring logic.
For a pilot, have separate reviewers adjudicate each expected decision
before freezing the case file. Keep related releases in one split and
separate challenging cases from a consecutive sample. Hold the evidence
cutoff constant across all four arms.

```python
from pathlib import Path
from aetheragents.release_eval import builtin_cases

cases = [c.model_copy(update={"group": "consecutive"}) for c in builtin_cases()[:2]]
Path("labels.jsonl").write_text(
    "".join(c.model_dump_json() + "\n" for c in cases), encoding="utf-8"
)
```

```bash
python -m aetheragents.release_eval --cases labels.jsonl --blind-out pack.jsonl --json owner-report.json
```

Give reviewers the blinded pack. It contains tokenized evidence without
case IDs, selected groups, scenario names or labels. Keep the owner report and
labels private. Randomize assignments so a person sees a case under only one
arm. Each token binds the original case ID to its snapshot. Preserve that
token when recording the actual outcome. Use one observation each for
`manual` and `rules` and three independent replicates each for `single`
and `workflow` by default.

For the synthetic round trip only, generate the corresponding observations.

```python
from pathlib import Path
from aetheragents.release_eval import ARMS, ReviewCase, ReviewObservation

labels = Path("labels.jsonl").read_text(encoding="utf-8").splitlines()
with Path("observations.jsonl").open("w", encoding="utf-8") as stream:
    for line in labels:
        case = ReviewCase.model_validate_json(line)
        for arm in ARMS:
            repeats = 3 if arm in ("single", "workflow") else 1
            for replicate in range(1, repeats + 1):
                row = ReviewObservation(
                    token=case.token, arm=arm, reviewer=f"synthetic-{arm}",
                    replicate=replicate, verdict=case.expected, accepted=True,
                    active_minutes=10 if arm == "manual" else 7, elapsed_s=800,
                    cost_usd=14 if arm == "manual" else 10,
                    decisive_claims=2, verified_claims=2,
                )
                stream.write(row.model_dump_json() + "\n")
```

```bash
python -m aetheragents.release_eval --cases labels.jsonl --observations observations.jsonl \
  --require-id regression --require-id fresh --gate --json comparison.json
```

`--gate` exits 1 on a policy mismatch, a missing required case, or a failed
comparison. Malformed input exits 2. Use repeated `--require-id` arguments
from a locked manifest to detect a shortened dataset. The smoke report's
`coverage_pct` is evaluated IDs divided by the union of evaluated and
required IDs. It measures case coverage. The separate claim-verification
metric comes from review observations.

### Read the scorecard

- Keep unanswered attempts as `verdict: null` with `accepted: false`.
  Missing rows, duplicate attempts and cross-arm reviewer reuse are flagged.
  Each replicating arm needs one row per token and replicate number.
- Count a release once in the denominator for unsafe recommendations,
  unnecessary holds and abstentions. One unsafe repeat is enough to count
  that release as missed. The zero-miss upper bound assumes independent
  known holds and is suppressed on incomplete data.
- For each release use the median accepted reviewer time. Pair that with the
  positive manual baseline, then report the median relative reduction across
  pairs. The 95% interval resamples whole releases. The p95 elapsed time uses
  all observed attempts, including failed attempts.
- Supply all-in per-attempt costs including labor, support allocation and
  retries. The numerator includes unaccepted attempts. The denominator counts
  accepted attempts. A missing cost makes the overall ratio unknown.
- Inspect `pilot.sample_shortfalls` and `pilot.pilot_targets_met` separately.
  The minimum design includes 60 known holds in the challenge set and 100
  consecutive cases. A tiny regression fixture can pass CI while these
  sample requirements remain unmet. Manual review of the sampling method,
  access boundaries and operational failure tests remains necessary.
