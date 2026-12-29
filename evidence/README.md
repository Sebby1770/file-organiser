# Verified project handoff

A studio can review what changed, choose a set of deliverables, approve a new archive, check it against the source digests and retrieve individual files. The evidence here uses synthetic data. It demonstrates the workflow and its failure handling. No customer adoption or sales results have been recorded.

[Project overview](project-overview.png) · [Compare milestones](milestone-changes.png) · [Watch the earlier 28-second desktop walkthrough](closeout.mp4) · [English captions](closeout.srt) · [Sample handoff](sample-handoff.html) · [Pilot guide](PILOT.md)

## Client delivery

[Compose a handoff](handoff-compose.png) · [Review the artwork](client-review.png) · [Feedback inbox](feedback-inbox.png) · [Try the press kit](https://sebby1770.github.io/file-organiser/handoff.html)

The gallery and inbox show opposite ends of one test delivery. Two files were approved. The client asked for a wider crop of `og.png`. After a restart, the sender opened the saved reply and prepared a draft with only that file. The [public receipt](https://sebby1770.github.io/file-organiser/handoff.html) uses a separate sample. Run `python scripts/build_handoff_demo.py --check` to check the public ZIP, its extracted files, the receipt and the original assets.

To reproduce the desktop and offline browser test, use the [source setup](../README.md#run-the-source-preview), Node.js 22 or later and Chrome. From the repository root in a POSIX shell, run

```sh
test_dir="$(mktemp -d)"
npm install --prefix "$test_dir" --no-package-lock --no-save --ignore-scripts playwright@1.66.1
NODE_PATH="$test_dir/node_modules" CHROME_CHANNEL=chrome CAPTURE_EXCHANGE=1 node scripts/smoke_exchange.cjs
```

The test uses a temporary project and library. It captures the gallery and inbox under `output/playwright/` and fails if the offline receipt requests a network resource.

## Explore six projects

[Studio library screenshot](studio-library.png) · [Interactive outage demo](https://sebby1770.github.io/file-organiser/studio.html)

Run `python scripts/demo_studio.py ./sample-library --serve` with a new directory. The example starts with 21 matches among 27 scanned files. Losing Archive bay removes ten matches. Losing Edit suite alone removes none, because Field kit also contains the field recordings. The public demo can combine folder outages. Its fixture comes from `python scripts/studio_example.py`, which always uses fresh synthetic projects. Automated tests compare the public paths and folder assignments with verified local archives.

## Verify a protection plan

In **Studio → Explore sample**, choose **Archive bay** and **Protect these files**. The [planner](protection-planner.png) should select five files each from Atlantic light and Ceramics catalogue. Prepare the plan, inspect both projects and confirm the copy. The result should show ten verified files and a simulated increase from 11 to 21 matches among 27 files. The destination is isolated temporary storage. To cover the remaining six files, choose **New plan → Fill archive gaps**.

The [browser demo](https://sebby1770.github.io/file-organiser/studio.html) models a spare on another volume. Switch off Archive bay, protect the ten exposed files, then fill the six existing gaps. Simulating a whole-volume outage now leaves the 16 planned files matched. The demo uses synthetic paths and byte counts. It never copies files.

## Rebuild a delivery

Run `python scripts/demo_closeout.py ./recovery-demo --rebuild --serve` with a new folder. The demo deliberately leaves a cache file out of the first usable archive. It then identifies this single gap, copies that file separately and temporarily renames its synthetic working folder. With the original path unavailable, the app rebuilds the delivery from the two verified archives. The script restores the sample folder name and independently compares the relative paths and SHA-256 hashes of all five files. Open **Projects → Recovery** to inspect the result or read `Rebuild report.html` in the demo directory.

The same command writes `Private recovery map.json` and `Recovery check.html`, then repeats recovery using a fresh database and checks the five restored paths and hashes. To try it yourself, open **Recover from map**, choose the demo map, point it at the demo's `Archive` directory and select **Test recovery**.

A separate desktop test added a third archive with two extra copies. One copy was deliberately damaged. The app detected one failure among seven copies, found an alternate version with the expected checksum and recovered all five files. The [sample report](sample-recovery-check.html) contains only aggregate results. The [portable recovery tests](../tests/test_recovery_map.py) also exercise relocated folders, partial recovery, unsafe names, resumed transfers and creating a new archive from a recovered project.

![Portable recovery check with a failed copy and a verified alternate](portable-recovery.png)

![Recovery screen with five recorded files matched across two archives](milestone-recovery.png)

The [recovery tests](../tests/test_rebuild.py) cover historical versions, conflicting hashes, missing drives, corruption, plan changes, interruption and resume. The [packaged app check](../scripts/smoke_app.py) performs a separate three-file rebuild through the local API. Renaming a test directory simulates an unavailable path. It does not test physically removing a drive during a transfer.

## Reproduce the demonstration

From a source installation, run `python scripts/demo_closeout.py ./studio-demo --serve`. Choose a new folder for each run. The script refuses existing folders. It creates a private demo database, synthetic files, two aggregate Review Kit snapshots, a private manifest and a printable handoff. The sample media contains placeholder bytes.

1. Two scans show a new credits file and a changed trailer. Open **Changes** to inspect them.
2. The script excludes `Cache/*`, approves the first copy in a child process and deliberately exits after a file becomes visible but before progress is saved. The next process reconciles it and finishes copying.
3. The script damages the copied credits file. **Archive · attention** identifies the failed check. The source remains intact.
4. A separate copy verifies four included files. Expand the review, select excluded files and inspect the reason for omitting a render.
5. The script restores one trailer and compares its bytes with the source. Open **Preview verification report** on the successful archive. It records the one-file restore separately from the four-file archive.
6. Import the two JSON snapshots into the Storage Review Kit for the delivery comparison. To repeat the restore on another installation, use the private manifest and the corresponding archive directory.

The video shows the resulting desktop records. The script performs the interruption and corruption before opening the browser. Only the generated demo folder is used for the demonstration. The desktop still supports choosing other local folders. Stop the server before removing the demo.

## Repeat delivery

The two screenshots use the same synthetic studio fixture in the updated Projects workspace. The video shows the earlier interface. In **Changes**, compare **Rough cut** to **Client delivery**. The credits are new and the trailer grew from 8 MiB to 9 MiB. Select **Archive changes** and choose the generated Archive folder. Inspect the new plan before copying. It includes two files totalling 9,437,207 bytes and omits three with matching metadata. Check the partial-archive disclosure in the report preview. Restore just the credits to the Retrieval folder and compare them with the original. The earlier archive remains separate.

The [milestone tests](../tests/test_milestones.py) exercise comparisons beyond 100 changes, stale plans, invalid baselines, explicit restore scope and reimport. The [packaged app check](../scripts/smoke_app.py) exercises both a changes-only plan and a full copy through the local API.

## Measurements

The [three full workflow trials](projects-fa5d827.json) used an Apple M4 Pro, internal APFS SSD, Python 3.13.5, warm cache after generation and commit `fa5d827`. They include 10,000 text files in 100 directories and a 64 MiB transfer fixture. Each run changed only one directory. The incremental result matched the next complete traversal in all three trials.

| Measure | Observed | Interpretation |
| --- | --- | --- |
| First file callback | 2–27 ms | Internal feedback, before the desktop polling interval |
| Full initial metadata scan | 1.30–1.89 s | 10,001 files on the local fixture |
| Refresh of the changed subfolder | 41–46 ms | 34–52× faster than full reconciliation when the changed scope is known |
| 64 MiB copy plus independent checks | 125–174 ms | Separate planning took 100–153 ms |
| Basic copy and SHA-256 comparison | 68–93 ms | The verified workflow took about 1.8× as long and missed the 20% target. The basic copy omits staging reads, durability barriers and journaling. |
| Peak process memory | 36.78 MiB | Includes fixture generation and all trials in one process |

The separate search benchmark inserts **one million generated metadata rows** into a temporary SQLite database. It runs 30 searches including matches near the end, common terms and absent names. Each query checks the exact count and returns up to 100 files. P95 took [337.6 ms before optimisation](search-0897153.json) and [277.9 ms on the recorded follow-up](search-5da1b5b.json). This is one warm run per revision. It excludes desktop rendering and the time and memory needed to walk a million real files. Both measurements are sensitive to machine load and dataset shape.

```sh
python scripts/benchmark_projects.py --storage "describe the device and filesystem" --output workflow.json
python scripts/benchmark_search.py --output search.json
python -m pytest -q
node --test tests/storage_project.test.cjs
python scripts/check_site.py
python scripts/build_review_kit.py
```

## Runtime and recovery

The desktop and CLI share the [local store](../file_organiser/projects.py), [archive engine](../file_organiser/archives.py) and [organise recovery code](../file_organiser/recovery.py). The SQLite index and journal stay on a local volume. The desktop API checks the local session token, host and origin. The archive plan binds the recorded source state, policy, selected and excluded paths, location identities, expiry and content hashes. Ordinary scans do not hash every file. Prepare a new plan after a new scan or a changed source.

| Trigger | Expected result | Evidence |
| --- | --- | --- |
| Exit while copying, about to publish, just published or recorded verified | Resume the approved job, re-read existing files and finish remaining work | [Archive fault tests](../tests/test_archives.py) |
| Source drift, stale scope, changed destination identity or unexpected file | Stop and preserve existing data | [Archive tests](../tests/test_archives.py) |
| Corruption during publication or later verification | No successful job verification time, attention required | [Corruption fixtures](../tests/test_archives.py) |
| Insufficient capacity, permission failure or failed database write | Do not claim success. Resolve the condition and resume or replan. | [Injected failures](../tests/test_archives.py) |
| Lost database and disconnected source | Verify the user-chosen directory against the saved manifest, then approve a new restore plan | [Portable restore fixture](../tests/test_archives.py) |
| Exit around overwrite backup, moves, copies or the undo history commit | Inspect recovery actions, reject changed paths and restore the appropriate side of the history commit | [Organise and Undo process tests](../tests/test_recovery.py) |

These are process-exit and injected-failure tests. They do not establish power-loss behaviour, safe removal during real drive failure, or support for concurrent external writers. The local account name is an attribution hint. The journal and manifest have no independent witness or digital signature.

## Release scope and remaining gates

[GitHub's packaged build run](https://github.com/Sebby1770/file-organiser/actions/runs/48935813057) built commit `5da1b5b` on macOS, Windows and Linux. Each job launched the actual packaged executable and exercised scan, plan, approval, copy, verification, receipt and restore on temporary storage. Local Chromium checks covered filtering, exclusions, selective restore, a 380-pixel layout, download privacy, manifest import and reload. The [release workflow](../.github/workflows/release.yml) also requires this packaged smoke test. Manual branch builds produce temporary evaluator artifacts. A tagged release is separate.

| Investment plan | Current evidence and outstanding work |
| --- | --- |
| P1–P2 · discovery and first target | Local regular files and hard-link-capable destinations are the engineering scope. Validate the actual OS, devices and metadata needs with consenting studios. |
| P3–P5 · measurements and inventory | Local history, indexed paths, targeted subfolder refresh, comparison, migration tests and reproducible measurements. Full traversal remains necessary for coverage. Automatic filesystem event tracking and million-file traversal are outstanding. |
| P6–P10 · execution and handoff | Copy, approval, resume, verification, client reports, manifest recovery and selective restore implemented. Further work includes real drive removal, very large manifests, metadata preservation, throughput and pilot observations. |
| P11 · distribution | Packaged smoke checks pass across the three runner operating systems. Builds lack trusted publisher signing. Clean-device install, notarisation, updater and upgrade recovery require separate qualification. See [signing](../SIGNING.md). |
| P12 · adoption and payment | [Pilot script and local scorecard](PILOT.md) are ready. No interviews, test checkout, paid deliveries or conversion measurements have been completed. |
| P13 and expansion | Versioned policy snapshots, local approval events and opt-in exports exist. Multi-user identities, access revocation, shared services, hosted AI and cloud adapters remain outside this build. Their demand and consent gates are in the [product plan](../PRODUCT_PLAN.md). |

The current archive workflow retains sources and never claims reclaimed space. Verification covers the listed regular file contents at the recorded time. It excludes file permissions, ACLs, resource forks, extended attributes, timestamps, empty directories and unlisted extra files. ExFAT and destinations lacking hard-link support cannot publish copies through this adapter. Remote storage, placeholders, live application databases and archival compliance need separate validation.

## Measure a batch of small files

Run `python scripts/benchmark_handoffs.py --files 5000` to create an isolated, temporary project and measure each stage through rechecking and reusing a selection. The script fails if any file is missing from the final check or repeated selection. The small text files emphasise the cost of recording progress. Results depend on the machine and filesystem and do not predict transfer speeds for large media files.
