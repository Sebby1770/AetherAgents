# Printable release briefs

Open a saved [Studio review](release-studio.md) and download its brief.
Open the HTML file in a browser, then choose **Print → Save as PDF** for a
meeting packet. The file works offline with scripts disabled. The print
layout keeps the counts and labels readable even without background colors.

## Read the decision

- Check the source at the top first. **Synthetic example** uses frozen demo
  data. **Recorded snapshot** and **Live snapshot** describe how Studio
  obtained the evidence at capture time. **Unverified replay** uses imported
  counts and reported commit checks. Confirm those inputs independently.
- Compare the canary and control error rates in the named cohort. The dashed
  line adds the policy limit to the control rate. For example, a control rate
  of 0.50% and a limit of 0.50 percentage points give a threshold of 1.00%.
  Studio evaluates the original counts before rounding for display.
- Check the observation window, capture time and decision deadline in UTC.
  Window age is measured at capture. **Unknown** means a rate or change
  could not be calculated. A missing count is never treated as a measured zero.
- Read the human decision separately from the policy result. Only the release
  owner can decide whether to expand. A sandbox receipt confirms a local
  issue in Studio and grants no deployment authority.
- Use the review ID, commit, policy version and evidence digest to match
  the brief to the saved record. The digest identifies the evidence and
  does not authenticate the exported file. A superseded review carries a
  warning. A revision can show the previous verdict while that version
  remains available.

## Access and sharing

`GET /studio/api/reviews/{rid}/brief` returns an HTML attachment for a viewer
or higher in the same workspace. A shared workspace requires a bearer token.
An unsaved preview, incomplete review, expired review or another workspace's
review returns `404`. Export reads the latest proposal status for this version
and any confirmed receipt. It never sends a proposal or recovers a receipt.

Studio applies configured redactions and omits actor identities, agent traces,
issue text and operation keys. **Inspect the file before sharing.** It includes
the release owner, cohort, commit, decision rationale and any reason for
changing the review. Restrict access to downloaded copies and delete them
according to your team's retention policy. Revoking access or deleting a
review in Studio cannot recall a downloaded file. Download a fresh copy
after a new decision or revision.
