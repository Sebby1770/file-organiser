# File Organiser

[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![CI](https://github.com/Sebby1770/file-organiser/actions/workflows/ci.yml/badge.svg)](https://github.com/Sebby1770/file-organiser/actions/workflows/ci.yml)

**Find earlier edits, protect your projects and get client feedback on verified files. Everything runs locally.**

[Try a client handoff](https://sebby1770.github.io/file-organiser/handoff.html) · [Download the sample press kit](https://sebby1770.github.io/file-organiser/File-Organiser-Press-Kit.zip) · [Delivery guide](HANDOFFS.md)

[Try the interactive storage loss demo](https://sebby1770.github.io/file-organiser/studio.html) · [Plan protection](#protection-planner) · [Use Studio](#studio-library) · [Run the desktop preview](#run-the-source-preview)

![Studio showing six synthetic projects, storage locations and recorded coverage for 27 files](evidence/studio-library.png)

[Recover on a new computer](#recover-on-a-new-computer) · [Rebuild a saved version](#rebuild-a-saved-version) · [Compare milestones](#compare-milestones) · [Make a verified archive](#verified-project-archives) · [Try the sample project](#verified-project-archives)

File Organiser is a local desktop utility that scans a folder you choose and explains likely cleanup candidates in three buckets:

- **Delete:** known regenerable caches and known junk on the current advice list.
- **Review:** large, old, duplicate, empty, installer, build, or ambiguous items.
- **Keep:** personal libraries, documents, photos, code, mail, keys, roots, and protected paths.

The desktop app does not upload filenames or files. Review and Keep cannot move through its Trash endpoints. Delete rows move only after selection and confirmation, using the operating-system Trash; if Trash fails, nothing is permanently deleted as a fallback.

Product site: [sebby1770.github.io/file-organiser](https://sebby1770.github.io/file-organiser/)

## Client handoffs

Your client approves the credits and the cover image, but asks for a wider crop of one photo. File Organiser turns that request into a new draft with just the photo. The original delivery stays intact.

![A client reviewing a local image and requesting a wider crop](evidence/client-review.png)

1. **Send a verified ZIP.** In the [desktop source preview](#run-the-source-preview), open **Handoffs → Explore sample** or select a scanned project. Review the outgoing paths, approve a copy and choose **Create verified ZIP**. Share the package yourself and send the Delivery.json checksum separately.
2. **Review it offline.** [Open the sample receipt](https://sebby1770.github.io/file-organiser/handoff.html) and unzip the [press kit](https://sebby1770.github.io/file-organiser/File-Organiser-Press-Kit.zip). Choose the extracted **Files** folder. Preview the artwork, approve individual files or request changes and download a small JSON reply. No account or upload is required.
3. **Prepare the next cut.** In [Feedback](evidence/feedback-inbox.png), preview a returned reply against the original delivery before saving it. After editing, run a full scan. Choose **Prepare requested changes** to select the eligible files for a fresh approval. To try this with temporary files, finish a sample delivery and choose **Try sample feedback**.

For unfamiliar packages, use **Handoffs → Verify a package** with the trusted checksum before opening the receipt. It checks folders and ZIPs without executing package code or extracting the ZIP. Files retain their embedded metadata. Packages are unencrypted and reviewer names are self-reported.

[Delivery guide and CLI](HANDOFFS.md) · [Sender screenshot](evidence/handoff-compose.png) · [How to reproduce the walkthrough](evidence/README.md#client-delivery)

## Studio library

Open **Studio → Explore sample** to try six small projects in a separate temporary library. The app creates synthetic files and verifies real archives. Choose **Return to my library** to switch back. Sample mode can also prepare and verify protection plans in a temporary folder. Restoring files requires a regular project or the separate demo below.

1. Select **Archive bay** in the simulator. Ten files across two projects lose their last recorded match. **See files at risk** opens those paths directly. Reset the simulation and try losing the whole volume. All three folders share it.
2. Choose **Find files** or press **⌘K** or **Ctrl+K** in Studio. Search for `Trailer.mov` to compare two archived cuts. Open `Credits.txt` and choose **Find identical contents** to locate archived copies by SHA-256 across projects.
3. To retrieve a version in your own library, select a copy and a separate destination folder. **Prepare restore** checks the selected file. Review the proposed path, then approve the copy. The app writes into a new folder and verifies the result.
4. In **Archive checks**, set an age threshold or select copies manually. Review the total bytes before starting. A batch re-reads the archive contents, can be paused, and keeps its results across restarts. Reconnect missing destinations and retry outstanding checks. Completed checks are skipped on retry.
5. **Save report** exports aggregate counts without paths, project names or identifiers. A simulated outage is labelled in the report.

**How to read the numbers.** The overview compares saved paths, sizes and metadata fingerprints with verified archives from the same project and source identity. A newer incomplete scan, subfolder refresh or changed project root excludes a project until its next full scan. Conflicting hashes count as a gap. The catalogue keeps older verified versions searchable, including imported archives and rebuilds. An earlier edit can appear in history while the latest file still has a coverage gap.

Coverage is a historical observation. A disconnected destination retains its last successful observation and its failed connection appears in the check history. Rescan the source after changes and run archive checks before relying on the copies. Recorded filesystem IDs can change, and several volumes can share one physical device. The simulator only changes the calculation.

### Protection planner

Try **Studio → Explore sample → Overview → Archive bay → Protect these files**. The sample starts with 21 matches among 27 scanned files. Losing Archive bay would leave 11. A plan for ten files across two projects brings the simulated result back to 21. The six original gaps remain visible.

![Protection planner for the sample archive outage showing 11 existing matches and 10 proposed copies](evidence/protection-planner.png)

Choose **Studio → Protect** with your own projects after a full scan. You can include several projects in one plan.

| Goal | Files selected |
| --- | --- |
| Fill archive gaps | Current files without a matching archive, including changed edits |
| Protect against an outage | Files that would lose their last match if the chosen folders or volumes disappeared together |
| Keep a copy on another volume | Files without a matching archive away from their source volume, including files with no archive |

1. Choose an existing destination outside all registered projects and application data. Keep the original projects connected. The planner reads the selected source files. If a source has already been lost, use [recovery](#rebuild-a-saved-version) instead.
2. Set an optional limit in MiB. **Fit smallest first** selects whole project scopes, starting with the fewest bytes. You can adjust the selection. Filesystem overhead can require additional space.
3. Choose **Prepare plan** to hash the selected files. Check the file list, exclusions, source paths, destination and digest. Conflicting archive checksums require separate review. Preparing a plan writes local records and leaves the destination untouched.
4. Choose **Review and copy** and confirm. The app checks the plan, space and source metadata before starting. Each project gets its own folder. The app retains the original files and independently verifies the copies.
5. Open **Recent plans** to resume or export an aggregate HTML summary. Completed archives are retained if a later project fails. Resume skips completed projects and requires approval again. Unapproved jobs expire after seven days. A changed inventory requires a fresh plan.

Results compare recorded matches for the chosen goal using the same source scans. A new scan or unavailable scenario can prevent comparison. A folder on the source volume can protect against a folder loss while remaining vulnerable to a volume failure. The sample vault shares the source volume. Choose a separate physical device for independent storage.

### Studio from the command line

Use `project studio` to look up location IDs and archive job IDs. Replace the uppercase placeholders below. The catalogue returns up to 50 paths per page and accepts `--offset`, `--project` and `--digest`. The `gaps` filter includes changed files that have an older archived version. The `unarchived` filter finds paths with no verified version.

```bash
python -m file_organiser project studio --days 30
python -m file_organiser project studio --without LOCATION_ID --report > simulation.html
python -m file_organiser project catalog --state lost --without LOCATION_ID
python -m file_organiser project catalog --state gaps
python -m file_organiser project catalog Trailer --state versions
python -m file_organiser project versions PROJECT_ID Delivery/Trailer.mov
python -m file_organiser project check-archives JOB_ID ANOTHER_JOB_ID
python -m file_organiser project check-runs
python -m file_organiser project resume-checks RUN_ID
```

The planner also works from the CLI. Replace the example path and uppercase identifiers with your own. The CLI budget is in bytes. Replace `--all` with one or more `--project PROJECT_ID` arguments to narrow the plan. Use the original plan ID and digest to resume.

```bash
python -m file_organiser project protect preview ./vault --goal gaps
python -m file_organiser project protect preview ./vault --goal loss --without FOLDER_ID,OTHER_FOLDER_ID
python -m file_organiser project protect plan ./vault --goal gaps --all --budget 1073741824
python -m file_organiser project protect list
python -m file_organiser project protect review PLAN_ID
python -m file_organiser project protect review PLAN_ID --job JOB_ID --excluded
python -m file_organiser project protect run PLAN_ID --approve --plan-digest DIGEST
python -m file_organiser project protect review PLAN_ID --report > protection-summary.html
```

To try the full restore flow with disposable data, run `python scripts/demo_studio.py ./sample-library --serve` in a source checkout. Use a new directory. The script writes a printable report and starts the desktop with a separate library. Select the first cut of the trailer and use the generated `Retrieval` folder as the destination. The sample files contain test bytes.

## Recover on a new computer

A **private recovery map** tells File Organiser which archive copies can reconstruct a saved project. Prepare it while you still have the original project database. Take the map and your archive folders to another installation, even if the drives have changed names and the original computer is unavailable.

1. **Save the map.** In **Projects → Recovery**, select a full scan with complete recorded coverage and choose **Save private map**. Export again after adding new archives. Keep the map separately from the archive drives.
2. **Find the copies.** On the receiving computer, choose **Projects → Recover from map**. Select the JSON map and one or more archive folders or their immediate parents. Keep each hidden `.file-organiser-owner` marker intact. Select a renamed archive directly. The app checks only the supplied folders and expected child names.
3. **Rehearse a loss.** Uncheck an archive to see which files depend on it. Initial matches use folder markers. Choose **Test recovery** to read every selected copy and compare SHA-256. Inspect failures, try the suggested smaller selection and test again. The suggestion preserves the observed coverage but may use more archives than the mathematical minimum. Keep redundant backups.
4. **Share the result.** Save a printable HTML report with counts, bytes, method and check time. It excludes filenames, folder paths and archive IDs. Copies can share a drive. A check describes the files at that moment.
5. **Recover.** Choose a separate destination and prepare a plan. Review the included files, source folders and exclusions before approval. A full recovery stops if any file lacks a good copy. To retrieve what remains, explicitly allow partial recovery. The plan and receipt identify the incomplete result. After copying, scan the new project to continue working.

[See a recovery check with a damaged copy](evidence/portable-recovery.png) · [Download the sample report](evidence/sample-recovery-check.html) · [Reproduce the offline test](evidence/README.md#rebuild-a-delivery)

**Keep maps private.** A map contains relative filenames, file sizes, checksums, archive IDs and scan information. It contains no file contents, absolute paths, project labels or notes. Its checksum detects changes. It cannot authenticate who created the map. Obtain a trusted map and, where possible, compare the checksum with a separately stored original. Recovery still requires the actual archive files.

Maps support up to 128 MiB of JSON, 500,000 files, 2,048 archive IDs and 64 selected locations. Export rejects ambiguous or non-portable names, including case and Unicode normalisation collisions, Windows device names and reserved metadata paths. The [regular-file and filesystem limits](#verified-project-archives) apply.

## Rebuild a saved version

Suppose the first archive holds the camera originals and a later one holds the edited trailer and new credits. In **Projects → Recovery**, select the delivery scan. File Organiser can assemble the recorded version in a new folder even while the working drive is disconnected. Files removed before delivery stay out of the rebuild.

[See the recovery screen](evidence/milestone-recovery.png) · [Run the offline demonstration](evidence/README.md#rebuild-a-delivery)

1. **Check coverage.** Choose a complete, full-folder scan. Filter by missing files, single copies, multiple copies or conflicting checksums. Select an archive ID to inspect the job. Counts reflect local records. Two copies can share a drive.
2. **Fill missing copies.** For the latest full scan, connect the working folder and choose **Prepare partial archive**. Review every unmatched file before approval, including anything you excluded earlier. Search filters only affect the display. An older scan with missing versions needs matching archives of those versions.
3. **Prepare a rebuild.** Connect the archive drives and choose an existing destination outside the project. File Organiser checks the contributing plans and ownership markers and reads each selected file to verify its SHA-256. If a copy fails, planning retries without that archive. An unresolved gap or conflicting checksums block the plan.
4. **Review and approve.** Check the list of source archives, file counts, space and destination. Each file is tied to a specific copy. Approval starts the transfer into a new folder. Interrupted jobs can resume. A different source requires a new plan.

**Keep the local project database and your backups.** Coverage uses relative paths, file identity, size and timestamps from the same project folder. A metadata match cannot prove the bytes present at scan time. Verification checks against the recorded archive checksums. Only verified archive jobs created for that project contribute to coverage. Reopened archives, restores and rebuilds remain independently usable for retrieval. The [regular-file and filesystem limits](#verified-project-archives) also apply here.

## Compare milestones

Open **Projects**, add a folder and scan it. In **Activity**, name the scan and add a private note. After editing the project, scan again. The overview shows file sizes by category, additions, metadata changes, removals and recent copy results. Select a change count to inspect those paths. **Storage cleanup** still opens the folder map and cleanup tools.

In **Changes**, select two scans in chronological order. Named milestones remain available beyond the 100 most recent scans. Search by literal path text and filter by change type. Results are paged in groups of 100. The net size change includes removals. The potential copy size counts the current size of added and metadata-changed files. For example, changing an 8 MiB file into a 9 MiB file increases the inventory by 1 MiB and needs 9 MiB for a new copy.

[See the comparison screen](evidence/milestone-changes.png)

**Archive changes** prepares a partial archive from an earlier scan to the latest full scan of the same folder. Clear comparison filters first. Choose any file-type and path exclusions in the archive plan. Inspect the exact scope, source, destination and counts before starting. The baseline is bound to the plan, and a newer scan invalidates an unapproved plan. If nothing matches, planning stops.

Keep the original project and your earlier backup. Selection uses recorded filesystem metadata, including size, timestamps and file identity. A rename can appear as a removal and an addition. Files with matching metadata can still have different contents. Only included files are hashed and independently verified. Removed paths are never deleted from earlier archives. Restoring a changes-only archive retrieves just its included files. Use **Recovery** to combine it with earlier verified copies.

## Verified project archives

[Watch the 28-second walkthrough](evidence/closeout.mp4) · [Inspect the measured results and failure tests](evidence/README.md) · [Run a studio pilot](evidence/PILOT.md)

To try a complete synthetic handoff, run `python scripts/demo_closeout.py ./studio-demo --serve` after installing from source. It creates a fresh sample project, interrupts a transfer, detects a deliberately corrupted copy, verifies a second archive and restores one file. The example uses a separate project database.

Open **Projects** in the desktop workspace. Register a folder, scan it, then choose an existing destination outside the source tree. You can narrow the plan by file type or exclude relative paths with patterns such as `cache/*`. Review the included files, exclusions and capacity before approving. The source stays in place.

Each job creates a dedicated directory. File Organiser hashes the selected files with SHA-256, stages each copy, reads it independently, publishes it without replacing an existing file, then checks the published contents. Pause and resume a job or reopen the app after interruption. Select **Verify destination** to make a fresh observation. To retrieve files, search the manifest, tick the desired files, enter a restore destination and approve the new plan. For a full restore, explicitly select **Restore all**. With nothing selected the desktop keeps restore disabled.

The preview is for local folders on filesystems that support hard links. It copies regular file contents, including hidden files. Empty folders, timestamps, permissions, extended attributes, resource forks and ACLs are outside the copy contract. Keep your original project and backups. Cloud placeholders may download when read. A partial scan with unreadable entries or symlinks blocks archiving. A subfolder refresh retains older observations elsewhere and requires a full scan before archiving.

The **private manifest** includes paths, fingerprints, checksums and activity. The **verification report** includes counts, IDs, method and observation time. The desktop omits the project name unless you opt in. The CLI receipt includes it. The **aggregate snapshot** contains only grouped counts, sizes, capture time, error count and format information. Project data stays in `~/.local/share/file-organiser` or `%LOCALAPPDATA%\FileOrganiser` on Windows. Set `FILE_ORGANISER_DATA_DIR` to choose another local database directory. Back it up while File Organiser is closed.

Save the private manifest separately from the archive. To recover without the original database, choose **Reopen archive** or run `python -m file_organiser project import-archive private.json /path/to/FileOrganiser-ID`. Keep the hidden ownership marker inside the archive. The importer accepts trusted manifests up to 128 MiB, checks their internal consistency and reads each included file again. The manifest is unsigned. Its checksum cannot establish the author's identity.

## Interrupted Organise or Undo operations

Reopen the same working folder on the original computer with the same data directory. Choose **File tools → Organise** to inspect the proposed recovery. From the CLI, run `python -m file_organiser recover FOLDER` to preview, then `python -m file_organiser recover FOLDER --apply TRANSACTION_ID` after reviewing the paths. The journal is kept under the local data directory in `pending`. If history was already committed, recovery clears the pending record. Otherwise it reverses the interrupted changes and retains interrupted copies in `.file-organiser/recovered`. Conflicts, missing backups, damaged journals or changed files may need manual review. Leave all versions in place while investigating.

The CLI uses the same database and job IDs. Replace the example paths and IDs with your own. New plans expire after seven days. Approved jobs can resume with the same ID.

```bash
python -m file_organiser project add ./campaign --label "Spring delivery"
python -m file_organiser project scan PROJECT_ID
# After two scans, compare them or prepare a changes-only copy.
python -m file_organiser project timeline PROJECT_ID
python -m file_organiser project changes PROJECT_ID --since EARLIER_SCAN_ID --until LATER_SCAN_ID
python -m file_organiser project changes PROJECT_ID --kind changed --search Trailer --offset 0
python -m file_organiser project plan PROJECT_ID /Volumes/Archive --since EARLIER_SCAN_ID
# Alternatively, prepare a full-scope plan with a path exclusion.
python -m file_organiser project plan PROJECT_ID /Volumes/Archive --exclude '*.tmp'
python -m file_organiser project review JOB_ID
python -m file_organiser project review JOB_ID --excluded
python -m file_organiser project run JOB_ID --approve --plan-digest REVIEWED_DIGEST
python -m file_organiser project verify JOB_ID
python -m file_organiser project receipt JOB_ID > handoff.html
python -m file_organiser project restore-plan JOB_ID ./retrieval --path 'Final/Trailer.mov'
python -m file_organiser project run RESTORE_JOB_ID --approve
```

For recovery, use a full scan ID from `project timeline`. Skip the partial archive when coverage is complete. Review the plan and use the digest returned by each planning command.

```bash
python -m file_organiser project coverage PROJECT_ID SCAN_ID --state missing
python -m file_organiser project fill-gaps PROJECT_ID SCAN_ID /Volumes/Archive
python -m file_organiser project review PARTIAL_JOB_ID
python -m file_organiser project run PARTIAL_JOB_ID --approve --plan-digest PARTIAL_DIGEST
python -m file_organiser project rebuild-plan PROJECT_ID SCAN_ID /Volumes/Recovery
python -m file_organiser project review REBUILD_JOB_ID
python -m file_organiser project run REBUILD_JOB_ID --approve --plan-digest REBUILD_DIGEST
```

### Portable recovery from the command line

Save the map before losing access to the database. The export command refuses to overwrite an existing file. Copy the map to the receiving machine and replace `CHECKSUM` with the value printed on export.

```bash
python -m file_organiser project map-export PROJECT_ID SCAN_ID delivery.json
python -m file_organiser project map-inspect delivery.json --folder ./archives --checksum CHECKSUM
python -m file_organiser project map-check delivery.json --folder ./archives --checksum CHECKSUM --redact
python -m file_organiser project map-plan delivery.json ./retrieval --folder ./archives --checksum CHECKSUM
python -m file_organiser project review JOB_ID
python -m file_organiser project review JOB_ID --excluded
python -m file_organiser project run JOB_ID --approve --plan-digest REVIEWED_DIGEST
```

Repeat `--folder` to check multiple drives. Use `--omit ARCHIVE_ID` to simulate an unavailable archive. The default check returns per-archive results, suggested IDs and up to 20 sample issues. Use `--redact` for aggregate JSON. Only use `map-plan --allow-partial` when you are prepared to accept missing files.

## Storage Review Kit

[Try a project handoff with sample data](https://sebby1770.github.io/file-organiser/review-kit/). The separate offline kit keeps a local delivery history, compares any two milestones, checks an archive budget, plans capacity for multiple archive copies, and exports a printable HTML report without filenames or local paths. It works directly from a folder in desktop Chromium or from the desktop app’s **Export storage snapshot** action. Downloading a snapshot is explicit, and a comparison uses two scans from the same method.

Build the standalone delivery ZIP with `python3 scripts/build_review_kit.py`, extract it and open **Storage Review Kit.html**. It includes a worked three-delivery project, example snapshots, a quick start and the licence. See the [seller setup](review-kit/SELLER.md) for delivery and checkout configuration.

## Current distribution status

The website checks GitHub Releases live. Do not assume a packaged download exists merely because CI built an artifact.

Any current workflow-produced binaries are **unsigned technical-evaluator builds**. Gatekeeper or SmartScreen may warn or block them. Do not disable operating-system security globally. Verify the Release checksum and use the source preview if you are comfortable evaluating it.

The macOS runner asset is not claimed to be universal; supported architecture must be stated and tested per Release. See [SIGNING.md](SIGNING.md) for the trusted-release gate.

## Run the source preview

Python 3.9 or newer is required.

```bash
git clone https://github.com/Sebby1770/file-organiser.git
cd file-organiser
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
python3 -m file_organiser
```

On Windows PowerShell, activate with `.\.venv\Scripts\Activate.ps1` and use `python` instead of `python3`.

Do **not** run `pip install file-organizer`: that US-spelled PyPI name belongs to an unrelated project. This project is not advertising a PyPI install until its exact distribution name has been published and verified.

## Desktop workflow

1. Choose Downloads, your home folder, or another folder.
2. Check the folder overview for scanned size, file count, free space, and unreadable items. Stopping a scan discards its partial results.
3. Explore the map by clicking segments or by opening **Folder contents** with the keyboard.
4. Search the advice board by name, path, or reason and sort by size or name. Delete starts with nothing selected. Review the complete list of selected paths before confirming the move to Trash.
5. Verify Trash before emptying it. Emptying Trash is a separate and potentially irreversible action.

“Scan my home folder” means readable home-folder content, not a raw whole-disk scan. Most hidden personal directories are skipped; recognised cache directories are included. Permission errors and files changing during a scan can make totals incomplete.

## Product features

- Sunburst and treemap views with folder zoom.
- Explainable Delete / Review / Keep advice.
- Protected-path locks enforced by the local server.
- Per-launch API token, loopback Host enforcement, exact-Origin checks, restrictive browser headers, and JSON-only mutations.
- Duplicate comparison by content, with relative paths, a selectable keeper, and individual Trash selections. Choose a minimum size under **File tools → Duplicates**, then click **Find duplicates**. Hard-linked paths count as one copy. Only Delete-list files with a single hard link can be selected. Desktop searches leave no hash cache in the scanned folder.
- Content-fingerprinted desktop organisation: preview and apply are bound to the exact same single-use plan, with all-or-nothing rollback and guarded in-app undo.
- Read-only clutter audit: loose files, copy-like names, stale loose files, and category rules that claim the same extension. `audit --preview` and the desktop Clutter tab add a dry-run tidy list. Nothing is moved.
- Explicit local JSON and CSV scan-report export.
- Native folder picker, reveal, path copy, stop, and keyboard shortcuts.
- Power-user CLI for advice, maps, organise previews, duplicates, clean, undo, why, doctor, and watch.

Recommendations are evidence, not guarantees. Keep tested backups of irreplaceable data and start with a small folder you understand.

## CLI for power users

Running with no arguments opens the desktop app:

```bash
python3 -m file_organiser
```

Common explicit commands:

```bash
python3 -m file_organiser advise ~/Downloads
python3 -m file_organiser audit ~/Downloads
python3 -m file_organiser audit ~/Downloads --preview
python3 -m file_organiser map ~/Downloads
python3 -m file_organiser preview ~/Downloads
python3 -m file_organiser duplicates ~/Downloads
python3 -m file_organiser doctor
```

For duplicate cleanup, preview explicitly with `duplicates FOLDER --delete-dupes --trash --dry-run`. Removing `--dry-run` requests OS Trash and returns an error if Trash is unavailable. The command rechecks file contents before removal and preserves files with multiple hard links. CLI flags can expose actions beyond the guarded desktop interface; read `--help` before applying them.

## Safe transaction workflow

Organising is now a validated transaction. A normal `organize` command is a
dry-run unless you explicitly pass `--apply`:

```bash
file-organiser profiles
file-organiser organize ~/Downloads --profile downloads --dry-run
file-organiser organize ~/Downloads --profile downloads --apply
file-organiser undo ~/Downloads --dry-run
file-organiser undo ~/Downloads
```

For a reviewable, repeatable workflow, create a plan first. Plans use SHA-256
fingerprints by default, are written atomically, and are checked again while a
per-folder lock is held. Any failure rolls back moves already made in that
batch; overwritten destinations are kept as private backups until undo:

```bash
file-organiser plan ~/Downloads --profile downloads -o /tmp/downloads-plan.json
file-organiser apply /tmp/downloads-plan.json          # validate only
file-organiser apply /tmp/downloads-plan.json --apply  # commit
```

Use `--fast-fingerprint` with `plan` only when scan speed matters more than
content-level drift detection; it records size and modification time instead.
JSON and Markdown reports include the transaction id and whether the result was
planned, committed, or rolled back; CSV keeps stable move columns. Paths,
categories, symlink components, and stale source/destination fingerprints are
revalidated before anything is changed.

The desktop Organize tab uses the same engine in its strongest mode. It hashes
the proposed files, holds the reviewed plan only in the local app session, and
applies it by an opaque single-use plan id. The preview shows both the current location and destination for every move, with paging for larger plans. It never rebuilds a different plan
after confirmation. The latest transaction appears with an Undo button only
when its files still match the recorded post-apply fingerprints; a changed file
disables undo and explains why.

Built-in profiles are `standard`, `downloads`, and `minimal`. A custom rules
file can expose named profiles with this shape:

```json
{
  "version": 1,
  "default_profile": "work",
  "profiles": {
    "work": {
      "description": "Project files",
      "rules": {"Documents": [".pdf"], "Code": [".py", ".ts"]}
    }
  }
}
```

## Build and test

```bash
python3 -m pip install -e ".[test]"
python3 -m pytest -q
python3 -m pip install pyinstaller
python3 scripts/build_app.py
```

The tag-triggered `release-app` workflow tests, packages each runner output, creates `SHA256SUMS.txt`, and publishes durable assets to a GitHub Release. Signing and notarisation credentials are intentionally not included.

## Commercial direction

The current source preview remains MIT licensed. The planned Founding Supporter offer is US$19 one time (intended US$29 later), but checkout is not live. Paid value must exist before sale: signed delivery, managed updates, scan history, reminders, and a support response target.

See [COMMERCIAL.md](COMMERCIAL.md) for launch gates, [PUBLISHING.md](PUBLISHING.md) for safe Python publishing preparation, and the public [pricing page](https://sebby1770.github.io/file-organiser/pricing.html) for the customer-facing boundary.

## Privacy and responsible reports

The public site ships with a blank GA4 measurement ID. No Google Analytics request is made until a valid ID is configured and the visitor explicitly opts in. Desktop file data is excluded from website analytics.

Bug reports and early-access requests are public GitHub issues. Never paste filenames, home paths, exported reports, credentials, payment information, or employer data.

## Licence

[MIT](LICENSE) © Sebastian Forbes.

Site and source: [GitHub](https://github.com/Sebby1770/file-organiser). MIT.
