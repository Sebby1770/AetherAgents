# Simulate a release review

Open a review in [Studio](../README.md#try-aetheragents-studio) and choose **What if**.
Viewers can explore changes even while new runs are paused. The simulator
compares the original release decision with a hypothetical one. Neither a
simulation nor an eligible verdict authorizes a rollout.

## Find the one error that changes the decision

Start with Studio's built-in regression example. The mobile wallet canary has
48 errors in 2,000 requests. The control has 10 in 2,000. That is a gap of
1.90 percentage points. Policy 7 holds when the gap reaches 0.50 points.

1. Choose **Just below**. The canary drops to 19 errors, or 0.95%. The
   gap is now 0.45 points and the release is eligible for human review.
2. Choose **At limit**. One more error raises the rate to 1.00%. The
   0.50-point gap triggers a hold. The comparison chart always keeps the
   original sample in view.
3. Choose **Just below** again, then **Stale window**. A six-minute-old
   sample exceeds this policy's five-minute limit. Even with 19 errors the
   evidence is now insufficient.
4. Choose **Reset** to restore the original inputs. Try fewer than 1,000
   requests in either cohort, an incomplete window, or a required check
   from the wrong commit. **Done** or Escape discards your changes.

The marked boundary covers the error-rate rule alone. Studio recomputes
the entire decision, including the check results, sample size, matching,
completeness and age at capture. It compares exact fractions before
rounding values for display. The simulator works with totals and leaves
any recorded intervals intact.

## Use the API

Send a JSON object to `POST /studio/api/simulate` using the same access
credentials as Studio. This local example uses the default preview.

```sh
curl --fail --silent --show-error http://127.0.0.1:8000/studio/api/simulate \
  -H 'Content-Type: application/json' \
  -d '{"canary":{"requests":2000,"errors":19}}'
```

Add `review_id` to use a retained review and its saved policy in your
workspace. Omitted inputs keep their original values.

| Input | Allowed values |
| --- | --- |
| `canary`, `control` | A pair of nonnegative integer `errors` and `requests`, with errors no higher than requests |
| `age_minutes` | Minutes from the end of the observed window to capture, from 0 to 5,256,000 |
| `checks` | `passed`, `failed`, `unknown`, `mismatch` |
| `matched`, `complete` | Boolean flags for matching cohorts and a complete telemetry window |

The response includes `simulation: true`, both `baseline` and `candidate`
decisions, the applied `policy`, and the rate `boundary`. The boundary is
`null` when a cohort has no measurable rate. Either cutoff can be `null`
when no possible count falls on that side of the threshold.

Studio makes no model or connector calls for this operation. It saves no
simulated evidence, approvals or review history. Missing, expired and
out-of-workspace review IDs return the same 404 response.
