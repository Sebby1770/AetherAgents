# Check workflow changes in Test lab

Before editing a workflow, capture an example of the behavior that should stay the same. Run those same checks against another version and inspect the first result that changed.

## Reproduce a regression locally

1. Start [Studio](workflow-builder.md#try-a-change). In **Builder**, open the **Meeting digest** starter. Choose **Test workflow** and **Save & open tests**.
2. [Test lab](http://127.0.0.1:8000/studio/#tests) suggests three cases. Read the input and checks for **Remove duplicates**, then select **Run 3 cases** and **Save & run tests**. The starter should pass all three.
3. Choose **Edit workflow**. Change the **Action list** operation from **Checklist** to **Clean text**. Save a new version and return to **Test lab**.
4. Select the new workflow version. Keep the same test suite and choose the previous report under **Baseline for next run**. Run the three cases again.
5. **Remove duplicates** should now fail. The new operation keeps both lines and drops the checklist formatting. Expand the failed check to see the actual output. **Compare outputs** opens the [side-by-side view](run-comparison.md). **Replay run** shows how the selected run unfolded.

Every case creates an ordinary [durable run](durable-runs.md). A suite of ten cases can invoke the full workflow ten times. Each case has its own execution limits. A [server agent](agent-profiles.md) can incur provider charges or use tools. Review test inputs and agent permissions before starting a batch.

![Test lab reporting a regression after switching the Action list operation to the offline Action finder profile](images/test-lab.png)

[Check the report on mobile](images/test-lab-mobile.png) · [Inspect recorded events](run-replay.md)

## Keep an example from Run history

Select a completed Builder run and choose **Create test**. Studio opens a draft with the recorded input and an equality check for each of the first eight final outputs. Blank outputs and those longer than 6,000 characters get a nonempty check. Review the expected values before saving, especially when using a provider whose wording can vary. Replace equality with a more specific check when different wordings are acceptable.

**Copy report link** opens the saved report and exact suite revision for another authorized workspace member. **Past reports** spans revisions. To change an older suite, choose **Copy as draft** or select the latest revision. Links stop working when the underlying runs expire.

The tab submits one case at a time. Leave it open until the report appears. **Stop tests** requests cancellation of the current case and prevents further submissions. If the connection fails, **Resume tests** in the same tab retries the pending request with its original key. A submitted run can continue after the tab closes. Check **Run history** before starting again. Retrying after the server has deleted or expired a run can create a new execution.

## Define a test suite

Select **Test suite → + New suite** to build your own. **Export tests** downloads a portable definition. **Test suite → Import JSON** lets you save a copy for another workflow. A portable definition includes the suite name and cases. Reports include observed evidence and are separate files.

A suite has 1–10 cases with distinct names, ignoring case. Suite and case names contain 1–80 characters. Each case has a nonblank prompt of up to 4,000 characters and 1–8 checks. A check targets the stable node ID shown in Builder. Renaming a node preserves that ID. Removing it causes the corresponding checks to fail.

| Condition | JSON kind | Rule |
| --- | --- | --- |
| Contains | `contains` | The output includes the supplied text. |
| Excludes | `excludes` | The output omits the supplied text. |
| Equals | `equals` | The entire output matches the supplied text. |
| Max characters | `max_length` | The output contains at most the given number of Unicode code points. Use a decimal string from `"1"` through `"6000"`. |
| Is not empty | `nonempty` | The output contains at least one non-whitespace character. Set `value` to `""` or omit it. |

Text comparisons are case-sensitive and preserve whitespace. Supply nonblank expected text of up to 6,000 characters. Missing text, failed nodes and blocked nodes fail every condition, including **Excludes**. A case passes only if the workflow completed and all checks passed. A regression means a previously passing case failed. An improvement means a failing case now passes. A changed output that still passes all checks leaves the verdict unchanged.

Reports compare the same suite revision, so changing a check starts a new baseline history. A report grades the entire text available to Studio after redaction. Evidence in each check shows the first 6,000 characters and flags longer outputs with `truncated`.

## Run an offline gate

Save this Builder definition as `workflow.json`.

```json
{
  "name": "Launch handoff",
  "nodes": [{"id": "tasks", "name": "Actions", "operation": "checklist"}]
}
```

Save this suite as `tests.json`.

```json
{
  "name": "Handoff checks",
  "cases": [{
    "name": "Deduplicate actions",
    "prompt": "Share the guide. Share the guide.",
    "checks": [
      {"node": "tasks", "kind": "equals", "value": "- [ ] Share the guide."},
      {"node": "tasks", "kind": "max_length", "value": "40"}
    ]
  }]
}
```

Run with the core Python package installed.

```sh
python -m aetheragents.workflow_tests workflow.json tests.json > report.json
```

The command exits with 0 for a passing suite, 1 for failed cases and 2 for invalid input. It builds a fresh local graph per case. It never loads a profile factory from the JSON. To check workflows that use custom agents, supply your trusted [Python bindings](workflow-builder.md#replace-an-operation-in-python) in the SDK. You can grade existing graph results without calling a provider again.

```python
import json
from pathlib import Path

from aetheragents.blueprints import build_blueprint
from aetheragents.workflow_tests import Suite, grade

definition = json.loads(Path("workflow.json").read_text(encoding="utf-8"))
suite = Suite.model_validate_json(Path("tests.json").read_bytes())
results = [build_blueprint(definition).run(case.prompt) for case in suite.cases]
report = grade(suite, results)
assert report["passed"] == 1 and report["checks_passed"] == 2
```

The SDK expects one result per case in the same order with matching prompts. Offline reports can contain unredacted inputs and outputs. Keep them private.

## Studio API

Paths are relative to `/studio/api`. All readers need access to the workspace. Saving and grading require operator or admin rights.

| Request | Purpose |
| --- | --- |
| `POST /test-suites` | Send the portable definition plus `blueprint_id`. To save a revision, add `suite_id` and the current `base_version`. A stale base returns 409. |
| `GET /test-suites?blueprint_id=…` | List the latest revision of each suite for a workflow. |
| `GET /test-suites/{id}?version=1` | Read a specific revision. Omit `version` for the latest. |
| `POST /test-reports` | Grade completed or failed run IDs against one suite revision. |
| `GET /test-reports?suite_id=…&suite_version=1` | List up to 50 recent summaries. Omit `suite_version` to include other revisions. |
| `GET /test-reports/{id}` | Read the verdicts and observed outputs. |

To create a report, first submit each case prompt through `POST /runs` for one published `workflow_id`. Wait for all runs to finish. Send `suite_id`, `suite_version`, `workflow_id` and the ordered array of distinct `run_ids`. Optionally include a `baseline_id` from the same suite revision. Studio verifies each input against its stored run and computes the verdicts itself. Retrying the same report request as the same user returns the same report.

Saved suites are immutable and visible to other members of the workspace. Keep sensitive data out of prompts and expected values. Suite definitions persist independently of run retention. Deleting or expiring any contributing run removes the associated report. If a baseline expires, later reports keep their original change counts and set `baseline_available` to false. The baseline outputs are no longer accessible.
