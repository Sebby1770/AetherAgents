# Release review in Studio

The example asks a specific question. Should the checkout team expand a 5%
rollout? Matching checks passed for this commit. The overall error rate moved
from 0.500% to 0.519%. The mobile-wallet cohort moved from 0.50% to 2.40%.
Rule 7 holds the rollout when the increase reaches 0.50 percentage points.
A release lead can verify that conclusion from four counts.

## Six-minute walkthrough

From a Python 3.10+ checkout, run the following in a virtual environment.
Choose a fresh database path for a clean rehearsal.

```sh
python -m pip install -e '.[server]'
python -m aetheragents.release_eval --gate
python -m aetheragents.studio --database "$HOME/.local/share/aetheragents/rehearsal.sqlite3"
```

Open [Release review](http://127.0.0.1:8000/studio/#review). The preview is synthetic.
The release review has no deployment credentials. All issues go to a local
SQLite sandbox. Each saved review has a shareable link within its workspace.

| Time | Action | What to check |
| --- | --- | --- |
| 0:00 | Select **Start review** and run **Regression**. | The owner, deadline, rollout, input window and commit stay visible. |
| 0:35 | Choose **First crossing**, then **Totals** and **Inspect evidence**. | Divide 48 and 10 by 2,000. The difference is 1.90 points. The dashed line marks the absolute canary threshold, 0.50% plus 0.50 points. |
| 1:15 | Under **Execution**, open **Change review**. Compare the same regression with **Exclude changed files** selected and record a reason. | The source file link disappears. The prior review remains intact. Commit checks and telemetry are reusable. The hold still applies. |
| 2:00 | In **Approvals**, draft an issue. Open it, decline with a reason, then submit a revised title and body. | Review the destination, owner, exact payload, digest, operation key and expiry. Declining produced no ticket. |
| 2:45 | Open the revision. Select **Run recovery drill**, then **Approve and interrupt**. Copy the link to a second browser. Open the proposal and select **Recover receipt**. | The drill interrupts local confirmation after the sandbox accepts the issue. Refresh the first browser and repeat the approval. Both browsers show the same single receipt. |
| 3:45 | Select **Compare window** and choose **Fresh window**, **Too little data** or **Stale signal**. Supply a reason. | **Versions** shows the decision change, reuse, changed inputs and cost. Eligibility still requires human review. |
| 4:45 | Return to **Evidence**, record the human decision and active time, then **Export evaluation case**. In **Evaluations**, open **Regression**. | Compare rules, a single agent and a challenger. Scripted replies illustrate why a proposed explanation can be withdrawn without changing the verdict. |
| 5:30 | Open **Operations**, then **Review inbox**. | Inspect the audit events, pause switches, unresolved approvals and deadline ordering. Name the responsible release lead and the conditions for pausing a pilot. |

Use **Review inbox → + New review** to start another independent case. The
synthetic clock is frozen at capture. Live and recorded evidence can supply
an optional timezone-aware `decision_due`. The deadline is informational.
The source window and policy determine freshness.

[Desktop preview](images/studio.png) · [Mobile preview](images/studio-mobile.png)

## Investigate the hold

**First crossing** moves the chart to 10:08 UTC. At that point the canary had
11 errors in 1,074 requests, compared to 5 in the control. Use the arrow keys,
a pointer or touch to inspect each cumulative reading. Press Escape to return to
the full window. At 10:07 neither arm had the 1,000 requests needed for a
decision. The chart leaves missing observations blank. **Totals** is available
even when the source provides no intervals.

Open **[What if?](scenario-lab.md)**. **Just below** and **At limit** differ
by one error. **Stale window** shows why improving the counts alone may
still leave the release owner without enough evidence.

![Checking the last eligible count against the original hold](images/what-if.png)

Use [a JSON snapshot](release-evaluation.md#replay-a-json-snapshot) to try
another cohort. On a saved review, open [Discussion](discussion.md) to
resolve a question or [Download brief](brief.md) to print the decision.
Press **⌘K** or **Ctrl+K** to search pages, agents, recent workflow runs
and the latest 100 saved reviews. Try a cohort name, owner or commit prefix.
Use **↑** and **↓** to move, **Enter** to open a result and **Escape** to close.
Search terms stay in the browser.

## Connect a team

Keep local mode on loopback. The default local administrator can perform
both roles for a demonstration. A shared workspace requires another person
to approve a proposal, including proposals from administrators. Use a private
directory for the identity file and databases. This local example creates
random keys and refuses to overwrite an existing identity file.

```sh
export STUDIO_DIR="$HOME/.local/share/aetheragents/pilot"
python - <<'PY'
import json, os, secrets
from pathlib import Path

folder = Path(os.environ["STUDIO_DIR"])
folder.mkdir(parents=True, exist_ok=True, mode=0o700)
grants = {
    secrets.token_urlsafe(32): {"workspace": "checkout", "user": user, "role": role}
    for user, role in [("alex", "operator"), ("jo", "approver"),
                       ("lee", "viewer"), ("robin", "admin")]
}
with os.fdopen(os.open(folder / "keys.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
    json.dump(grants, out, indent=2)
PY
python -m aetheragents.studio --identities "$STUDIO_DIR/keys.json" \
  --workspace checkout --database "$STUDIO_DIR/studio.sqlite3" \
  --shadow --retention-days 30 --max-tokens 20000 --max-cost-usd 0.50
```

Use separate browser profiles. In **Connect to runtime**, enter just the
token for that user, without the Bearer prefix. Distribute keys privately.
The file is read again on authenticated requests. Replace it atomically to
revoke a grant. A malformed file fails closed. Keys live in browser memory
and are cleared on reload. Place a shared service behind HTTPS. Preserve the
public scheme and host, restrict allowed hosts and disable proxy caching and
buffering for the API. Restrict filesystem, network and provider access at
the host. Workflow factories are trusted Python code running in the same
process. Use separate hosts for different code trust boundaries.

| Role | Capabilities within the assigned workspace |
| --- | --- |
| Viewer | Inspect runs, evidence, proposals, audit events and exports. |
| Operator | Also run or cancel workflows, compare evidence, record a decision and request approval. |
| Approver | Also decide proposals and recover receipts. |
| Admin | All of the above, plus pause controls and terminal run deletion. Shared self-approval remains disabled. |

The browser cannot select a workspace or supply file paths or source URLs.
`--workspace` grants one workspace access to server-configured evidence,
pilot aggregates and the custom workflow. Other workspaces get the bundled
examples. Use a separate key for the host agent API if mounting Studio beside
a nonempty agent registry.

### Signed access tokens

Install `python -m pip install -e '.[sso]'`. The following ASGI configuration
illustrates a single issuer. Replace the example audience, issuer, public key
endpoint and subject IDs with values from your access service.

```python
from pathlib import Path
from aetheragents.studio import create_studio_app
from aetheragents.studio_sso import OIDCResolver
from aetheragents.workspace import Identity, StudioSettings

resolver = OIDCResolver(
    issuer="https://id.example.org/",
    audience="studio-api",
    jwks_url="https://id.example.org/keys",
    subjects={
        "subject-001": Identity(workspace="checkout", user="alex", role="operator"),
        "subject-002": Identity(workspace="checkout", user="jo", role="approver"),
    },
)
app = create_studio_app(settings=StudioSettings(
    database=Path("private/studio.sqlite3"), identity_resolver=resolver,
    source_workspace="checkout", workflow_workspace="checkout", shadow=True,
))
```

The resolver verifies RS256 access tokens, issuer, audience, validity and
key ID. Tokens need an access marker such as `typ=at+jwt` or
`token_use=access`. Server-side grants determine roles. Your identity system
handles interactive sign-in and token issuance. Keep overlapping signing keys
available through rotation. The default key cache lifetime is five minutes.

## Connect sources and evaluate the pilot

The [evaluation guide](release-evaluation.md) covers recorded JSON, the read-only
GitHub and telemetry adapters, pinned optional agents and the scoring protocol.
Shadow mode requires an independent verdict before running a recorded or live
review. Saved results remain visible to other authorized workspace members.
Run blind comparisons separately from that shared view.

An exported JSONL case uses the recorded human verdict as its provisional label.
Remove sensitive fields and have independent reviewers adjudicate it before
including it in the reference set. Keep reference labels separate from the
blinded pack. With the guide's files, run

```sh
python -m aetheragents.release_eval --cases labels.jsonl --observations observations.jsonl \
  --require-id regression --require-id fresh --gate --json comparison.json
python -m aetheragents.studio --pilot-cases labels.jsonl --pilot-observations observations.jsonl
```

Use the case IDs from your locked manifest for a real study. Studio scores
the two files at startup using three replicates per model arm. Only aggregate
statistics reach the configured workspace. Restart to load a revised study.
A successful fixture check says nothing about the size or quality of a pilot.
Track the challenge set and consecutive reviews separately. Pause for a critical
miss, fabricated decisive evidence, data boundary failure or duplicate effect.
The pilot needs independent service-owner review, at least 60 challenge holds
and 100 consecutive cases. A timing or cost claim needs measured observations.

## Recovery and rollback

- A proposal expires after 15 minutes. A new review version retires pending
  consent on its parent. Only the original approver can resume an approved
  but unclaimed delivery. Once dispatch begins, recovery only looks up the
  operation key. An unknown result needs investigation. Do not resend it.
- **Operations** controls new runs and sandbox dispatch independently.
  Pausing blocks new claims. In-flight work may finish. Reconciliation stays
  available. Cancel active workflows explicitly if needed.
- Keep the database and the adjacent `.tickets` database private, including
  WAL files, exports and backups. Stop admission and dispatch, drain or cancel
  work, reconcile ambiguous receipts and stop workers. Capture both databases
  with the SQLite backup API or copy a cleanly stopped set including sidecars.
  Record the application revision with the backup.
- Restore into an isolated directory with outbound calls disabled. Start the
  matching application revision with test identities. Verify both pause flags,
  compare approval and ticket keys, replay a completed run and test a lookup.
  Resolve missing effects against the destination before resuming. Keep
  dispatch paused through a rollback until the operator has reconciled all
  actions. Never connect an old snapshot to an active destination for testing.
- Review and audit cleanup runs when the desk is read. Terminal approvals
  are pruned by their final timestamps. Unresolved operations and opaque
  replay protections need separate reconciliation. The [run journal](durable-runs.md)
  expires terminal history on its own schedule. Operators manage exported files,
  backups and decommissioned databases. Redaction is best effort.
- This release targets SQLite on one host. See the [HTTP load test](studio-benchmark.md)
  for the workload and limits. Multi-host failover and production deployment
  changes are outside this configuration.

## Verification

```sh
python -m pip install -e '.[dev,server,sso]'
python -m pytest
python -m aetheragents.release_eval --gate
python -m scripts.benchmark_studio
```

CI also builds the wheel and source archive, checks a core-only installation,
and exercises both Studio workflows and the review desk in Chromium outside
the source checkout. The automated fault suite covers approval expiry,
duplicate requests, revocation, process exit, receipt lookup and isolated restore.
