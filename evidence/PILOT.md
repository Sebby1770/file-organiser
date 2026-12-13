# Studio pilot field guide

Use this guide with a consenting operator. Keep observations outside the repository. The project contains no customer results. The [sample](README.md) demonstrates software behaviour with generated files.

## Before the session

Ask the operator to describe the last project they delivered. Record how often they close projects, who signs off, what storage they use, what takes active attention, how they check a copy and how they retrieve it. Ask who buys their tools. Capture a baseline using their normal method before showing the new workflow. Do the first exercise on a spare working copy.

Use the same set of regular files for both workflows. Note the OS, local filesystem, approximate file count and size distribution. Record what happens to packages, sidecars, hidden files and metadata. If retained metadata or a live editing database is required, the current content-only workflow does not meet that need.

## Observation sheet

1. Ask the operator to start the app, add a project, scan and explain the coverage. Record the first place they ask for help.
2. Ask them to find a changed file and explain what evidence distinguishes a metadata change from a content change.
3. Give them a destination and an exclusion such as a render cache. Ask them to predict what will be copied and what remains on the source. Stop if they cannot explain the plan.
4. Have them approve the plan, pause, reopen the app and resume. Verify the destination, inspect the included files and export the private manifest. Keep all private exports with the operator.
5. Ask them to restore one named file into a separate location, verify it against the original and preview the handoff without a project name. Record incorrect or unexplained outcomes immediately.
6. Record the minutes of operator attention and elapsed I/O separately. Include the attention spent fixing mistakes and waiting for instructions. Invite a second eligible project within 30 days. Record whether a second opportunity actually arose.

## Local scorecard

Save a JSON list outside the checkout, using a different pseudonymous code for each team. Start with all unobserved outcomes set to `null`. Use only data approved for this study. Keep the mapping from team codes to identities separate. The analysis runs locally.

```json
[
  {
    "team": "study-001",
    "independent": null,
    "another_eligible_project": null,
    "repeated_within_30_days": null,
    "restore_passed": null,
    "paid": null,
    "refunded": null,
    "price_usd": null,
    "support_minutes": null,
    "paired_minutes": []
  }
]
```

Run `python scripts/pilot_scorecard.py /path/to/private-observations.json`. The program reports totals and denominators. Each timing entry is a pair of active minutes in the order `[previous workflow, File Organiser]`. Use matched work on the same project. A pair of `[20, 12]` records 40% less active time. Negative savings count. A payment only contributes to confirmed unrefunded sales after the refund field is explicitly false. This amount precedes costs, fees and taxes. Inspect all aggregates before sharing, especially with small cohorts.

## Decision record

Use the thresholds in [the investment plan](../PRODUCT_PLAN.md) as testable hypotheses. Track qualified interviews separately from pilot teams. After ten qualified interviews, revisit the segment if fewer than three describe recurring closeout problems. Seek five design partners, each with two real opportunities. Track the following for a cohort of ten teams.

| Observation | Working threshold | Response when missed |
| --- | --- | --- |
| Independent first closeout | 8 of 10 operators | Observe the first confusing step and redesign it |
| Second closeout within 30 days | 6 of 10 teams | Check how many had an opportunity before interpreting retention |
| Median reduction in active minutes | 30% across ten matched jobs | Separate waiting, corrections and setup from transfer duration |
| Paid uptake | 3 of 10 teams | Interview buyers and non-buyers about the same defined offer |
| False success | Zero | Halt distribution, preserve evidence and reproduce the fault |

## Purchase and support exercise

Start with one explicit offer from [the seller guide](../review-kit/SELLER.md). Record the price, supported platforms, delivery method, support period and download checksum. Use a seller-controlled test checkout and confirm delivery of the expected version, refund handling, invoice settings and support routing. The kit's included example should show +8 GiB between the first two snapshots. Keep payment and personal information out of GitHub. The existing checkout link is unconfigured.

For a suspected incorrect verification or lost file, stop changes to the affected folder. Keep the source, target, database and pending journal. Preserve the unmodified evidence locally and use synthetic files to reproduce the issue. Record the app version, platform, filesystem, failing transition and job state. Share redacted steps through the [issue tracker](https://github.com/Sebby1770/file-organiser/issues). Avoid attaching the database, private manifest or customer filenames. A false success or data loss blocks release. A recoverable error that prevents delivery needs a documented workaround. Cosmetic issues can wait for a normal update. No response-time commitment has been established.
