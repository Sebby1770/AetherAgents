# Discuss a release review

Open **Discussion** on a saved [Studio review](release-studio.md). If you're
looking at a preview, start a review first. Choose a topic and start a
thread with a question other reviewers can answer. For example, ask
whether the canary and control cohorts use the same observation window.

- Choose **New discussion** for a separate question. Select an existing
  thread to reply. Press **Ctrl+Enter** or **⌘+Enter** to send.
- Use **Open** or **Resolved** to filter threads. Search by topic, author
  or message. Threads with the latest activity appear first.
- Choose **Resolve** when a question has been answered. **Reopen** lets
  anyone with write access resume the conversation. Both actions appear
  in the thread history. Resolving a thread leaves the policy result,
  release decision and proposed actions unchanged.
- Choose **Refresh discussion** to see other reviewers' updates. If
  someone posts while you're writing, refresh, read their update and
  submit again if needed. Drafts survive this in-panel refresh. They live
  only in memory and can be lost when you navigate away or reload the page.

## Access and retention

Viewers can read discussions. Operators, approvers and admins can start,
reply to, resolve and reopen threads within their workspace. Superseded
reviews become read-only. Every new review version starts with an empty
discussion so questions stay attached to the evidence that prompted them.

Treat each message as visible to the entire workspace. Keep sensitive data
out of the discussion. Studio applies its configured redactions and common
credential patterns before saving plain text in SQLite. The audit log
records each action against the review ID and omits the message body.
Discussions expire with the review, even if a reply was posted recently.
Deleting the review during retention cleanup also deletes its threads.

## API

Use `GET /studio/api/reviews/{rid}/discussion` to fetch the discussion.
For shared workspaces, use the same bearer token as the rest of Studio.
The response includes `read_only`, `archived`, `open_count`, `resolved_count`
and `threads`. Each thread has an `id`, `version`, `topic`, `resolved` flag,
`updated` timestamp and chronological `events`. Event fields include
`actor`, `role`, `action`, `message` and `created`. Timestamps are Unix seconds.

Send JSON with `POST` to the same URL to make a change. For example,
start a telemetry thread with the following body.

```json
{
  "action": "start",
  "topic": "telemetry",
  "message": "Do both cohorts cover the same observation window?",
  "request_key": "f1a0db41d90d45b28ebfd63c494719c1"
}
```

The topic defaults to `general`. Other options are `telemetry`, `checks`,
`policy` and `actions`. For `reply`, `resolve` or `reopen`, omit the topic
and supply the thread's current `id` as `thread_id` and its current
`version` as an integer. A message of 1–2,000 characters is required to
start a thread or reply. Resolution and reopening messages are optional.

```json
{
  "action": "reply",
  "thread_id": "59bc1dad1c19475f830c45c8870c960c",
  "version": 1,
  "message": "Yes. Both windows end at 10:15 UTC.",
  "request_key": "5f4eb75cdb2440048c8e0061f368f08c"
}
```

Use a fresh request key of 1–128 characters per action. After a timeout,
retry the identical body with the same key. Within a workspace, review
and actor, retries return the current discussion without creating duplicate
events or audit entries. Every accepted change increments the thread
version. A stale version, incompatible action, superseded review or key
reused with different data returns `409`. Fetch the latest discussion
before issuing a new action. Missing, expired, incomplete or out-of-workspace
reviews return `404` to authorized callers.
