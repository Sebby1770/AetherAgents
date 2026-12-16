# Compare workflow runs

To see how a change in the task reaches the final output, run the same
workflow twice with a small prompt change. In **Release plan**, try
“Release to the beta team at 5%” and “Release to the pilot team at 15%.”
Open **Run history → Compare runs**. Select **Editor** to see where the
new rollout and audience appear in the handoff.

![Two runs of Meeting digest with changed dates and tasks highlighted in the prompts](images/run-comparison.png)

## Choose the pair

- **Run B** starts with the latest finished run, or the one you opened from
  run details. **Run A** defaults to an earlier run of that workflow when
  available. Choose any other pair or use **Swap runs** to reverse direction.
- The comparison uses the recent snapshots available to this Studio
  workspace and the selected run. Completed, failed and cancelled runs are
  eligible. Examples, queued jobs and active runs are excluded.
- If workflows or versions differ, compare stage IDs. A reused ID may serve
  a different purpose in another workflow. **Only A** and **Only B** indicate
  that a stage is missing on the other side.

## Read the comparison

**Changed** includes differences in retained text, errors, stage status or
stage membership. **Identical** compares those same fields. Timing and cost
alone never mark a stage as changed. The stage count excludes the task prompt.
Run-level errors appear with the prompt. Timing bars use the longest measured
stage across both runs as their common scale, with A above B.

The duration change is the difference between the two recorded elapsed
times. Parallel stages can overlap. Stage token and cost totals sum the
final snapshots only and can exclude retries. Treat those numbers as
comparison aids. A dash indicates an incomplete total or missing measurement.
Each change is B minus A.

Select a stage or focus its button and use the arrow keys, Home or End.
On a phone, swipe across the stage list and choose **Run A**, **Run B** or
**Both** to read long outputs. Turn off **Highlight changes** to read plain
text. Escape closes the comparison and returns to the previous view.

Comparison runs in the browser without dispatching work. The view shows
up to 12,000 characters per text field, using only the text Studio retained.
A matching prefix with missing text is marked **Partial**. Long replacements
can be highlighted as one block to keep the browser responsive.
