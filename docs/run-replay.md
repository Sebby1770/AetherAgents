# Replay a recorded workflow

Open [Run history](http://127.0.0.1:8000/studio/#history) and select a finished
run. Choose **Replay run** to inspect how it unfolded. Replay reads the
[durable event log](durable-runs.md#submit-reconnect-and-cancel). It performs
no model calls, tool invocations or writes. **Run again** starts a separate
execution when the workflow and permissions allow it.

![The Release plan recording showing the Planner and Reviewer running in parallel](images/run-replay.png)

[Mobile replay](images/run-replay-mobile.png) · [Start with a failed test](workflow-tests.md)

## Follow two branches

Run **Release plan** once from **Workflows** and open its replay.

1. Select **Intake** to inspect the input passed to the two specialists.
2. Advance two events. The cursor reaches the second specialist's start.
   Both branches are in flight, and their timing bars overlap.
3. Select **Editor** to inspect the handoff. Choose a stage under **Inputs**
   to go directly to the result of that dependency.
4. Choose **Play replay** at the last event to play from the beginning.
   Use the slider for individual events or select a row in the event list.
   Moving to another event manually pauses playback.

Use Left or Right to step. On the slider, Home and End jump to the first
and last event. In the event list, use Up or Down to move between entries.
Escape closes the replay.

## Read the timing

The chart measures elapsed time from submission, including any queue wait.
A bar runs from a recorded stage start to its recorded end. Its displayed
duration follows the cursor. The **Agent** duration in the detail panel
comes from the agent result and can differ from the interval between journal
writes. Parallel stages overlap, so summing their durations overstates elapsed
time. The running count measures stages with outstanding starts at each event.
The peak is the highest count in the recording.

The slider moves by event number. Playback advances at a steady pace so fast
runs are readable. The chart retains the recorded timing. For missing,
reversed or indistinguishable timestamps, the chart switches to event order.
Stages with only one timestamp appear as a marker. Grey stripes indicate
blocked or interrupted work, including cancellations. A resumed run can reuse
outputs from a previous attempt. Select **Resumed** to see which stages were
reused. A gap between attempts does not count as measured stage execution.

## Limits

- Replay is available to authorized viewers for completed, failed and cancelled
  durable runs. Example runs and older browser-only records have no server
  journal.
- Names and dependency lines use the workflow definition available in Studio.
  If an older definition is unavailable, the chart uses recorded stage IDs.
- Each stage shows up to 12,000 characters of its recorded output. Model
  usage and costs appear only when the corresponding result reported them.
- Replay checks run IDs and event order, requires a terminal event, and accepts
  up to 5,000 events per run. Retry a stalled download from **Retry replay**.
  Deleting a run or reaching its [retention limit](durable-runs.md#limits-and-data-handling)
  removes its recording.
