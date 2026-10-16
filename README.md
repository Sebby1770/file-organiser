# File Organiser

[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![CI](https://github.com/Sebby1770/file-organiser/actions/workflows/ci.yml/badge.svg)](https://github.com/Sebby1770/file-organiser/actions/workflows/ci.yml)

**Know what to delete. Keep what matters.**

File Organiser is a local desktop utility that scans a folder you choose and explains likely cleanup candidates in three buckets:

- **Delete:** known regenerable caches and known junk on the current advice list.
- **Review:** large, old, duplicate, empty, installer, build, or ambiguous items.
- **Keep:** personal libraries, documents, photos, code, mail, keys, roots, and protected paths.

The desktop app does not upload filenames or files. Review and Keep cannot move through its Trash endpoints. Delete rows move only after selection and confirmation, using the operating-system Trash; if Trash fails, nothing is permanently deleted as a fallback.

Product site: [sebby1770.github.io/file-organiser](https://sebby1770.github.io/file-organiser/)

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
2. Read the reason on every Delete / Review / Keep row.
3. Use the map and inspector to understand space, not as an automatic deletion score.
4. Select only Delete rows you recognise and confirm the OS Trash move.
5. Verify Trash before emptying it. Emptying Trash is a separate and potentially irreversible action.

“Scan my home folder” means readable home-folder content, not a raw whole-disk scan. Most hidden personal directories are skipped; recognised cache directories are included. Permission errors and files changing during a scan can make totals incomplete.

## Product features

- Sunburst and treemap views with folder zoom.
- Explainable Delete / Review / Keep advice.
- Protected-path locks enforced by the local server.
- Per-launch API token, loopback Host enforcement, exact-Origin checks, restrictive browser headers, and JSON-only mutations.
- Duplicate hashing with an explicit keeper and immediate pre-action revalidation.
- Content-fingerprinted desktop organisation: preview and apply are bound to the exact same single-use plan, with rollback on failure, recovery of an interrupted run, and guarded in-app undo.
- Read-only clutter audit: loose files and their sizes, copy-like names, stale loose files, and category rules that claim the same extension. `audit --preview` and the desktop Clutter tab add a dry-run tidy list, and `--save` writes that list as a transaction plan. Nothing is moved until that plan is applied separately.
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
python3 -m file_organiser audit ~/Downloads --save /tmp/tidy-plan.json
python3 -m file_organiser map ~/Downloads
python3 -m file_organiser preview ~/Downloads
python3 -m file_organiser duplicates ~/Downloads
python3 -m file_organiser doctor
```

Dry-run is the default for destructive CLI workflows. CLI flags can expose actions beyond the guarded desktop interface; read `--help` before applying them.

The CLI never deletes a file permanently. `clean --apply` and `duplicates --delete-dupes` move items to the operating-system Trash, one at a time. If the Trash is unavailable or refuses an item, that item stays where it is, the problem is listed, and the command exits with status 1. `clean` never treats marker files such as `__init__.py`, `.gitkeep` or `*.lock` as junk, never reaches inside a project folder (one with `.git`, `pyproject.toml`, `package.json` and similar) or an app bundle or library (`.app`, `.photoslibrary` and similar), and refuses your home folder or a drive root unless you pass `--i-mean-it`. `duplicates` hashes each extra copy, and the copy it keeps, again just before moving anything, and skips a file that changed.

### What organise leaves alone

`organize`, `preview`, `plan`, `watch` and `audit --save` never plan these, and
say why in a **Skipped** table (`preview`, `organize --dry-run`) or in the
plan's `skip_summary`:

- in-progress downloads and lock files (`*.crdownload`, `*.part`, `*.partial`,
  `*.download`, `*.opdownload`, `*.!ut`, `*.aria2`, `*.tmp`, `~$*`,
  `.~lock.*#`), and a zero-byte file next to a `.part`, `.crdownload` or
  `.download` file of the same name;
- app bundles and libraries (`.app`, `.photoslibrary` and similar) and
  protected folders: a recursive scan never goes inside them;
- project folders (`.git`, `pyproject.toml`, `package.json` and similar),
  unless you pass `--include-projects`;
- File Organiser's own plan files, such as a `tidy-plan.json` you downloaded.

Options that shape the plan:

```bash
file-organiser organize ~/Downloads --settle 2m          # skip files changed in the last 2 minutes
file-organiser organize ~/Inbox -r --keep-structure      # Documents/<subfolder>/<name>
file-organiser organize ~/Downloads --duplicates skip    # leave identical copies where they are
file-organiser organize ~/Downloads --max-files 200      # a fixed first batch; run again to continue
file-organiser organize ~/Inbox -r --prune-empty --apply # remove only the folders this move emptied
```

`--duplicates skip` hashes only files whose size matches another planned file
or a file already in the destination folder. It never deletes anything; use
`duplicates --delete-dupes` to send copies to the Trash. `--keep-structure`
needs `-r`.

`watch` accepts the same options and applies all of them (4.x ignored most,
and `watch --symlink` moved files). It organises once the folder has been quiet
for a moment, waits 2 minutes before filing a file that is still changing
(`--settle`), and looks again when that time is up. `watch --dry-run` prints
each plan and moves nothing.

### History, exit codes and JSON

```bash
file-organiser history ~/Downloads          # newest first; `undo --list` is the same
file-organiser history ~/Downloads --json --limit 5
```

`history` lists each transaction with its id, time, origin (`organize`,
`apply`, `rename` and so on), mode, file count, size and status, including an
*interrupted* run, and says whether the latest one can be undone right now.
`rename` runs through the same journalled engine as organise, so a rename is
recorded, can be undone, and never overwrites a file.

`organize`, `apply`, `undo` and `rename` exit 1 for a folder that does not
exist, a refusal, undo conflicts or a rollback, and 0 on success or when there
is nothing to do. With `--json`, those commands and `history` print exactly one
`file-organiser/result` document on stdout and nothing else.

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
per-folder lock is held. Overwritten destinations are kept as private backups
until undo; once a transaction ages out of the undo history (the last 10 are
kept), its backups go to the OS Trash rather than being deleted:

```bash
file-organiser plan ~/Downloads --profile downloads -o /tmp/downloads-plan.json
file-organiser apply /tmp/downloads-plan.json          # validate only
file-organiser apply /tmp/downloads-plan.json --apply  # commit
```

`audit --save` writes the root-only tidy preview in the same plan format, with
SHA-256 fingerprints, and the desktop Clutter tab can download the same plan.
A plan saved inside the audited folder is never one of its own moves. Check and
apply it with the same `apply` commands.

What happens if something goes wrong:

- **An error during apply** (a file changed, a disk error) rolls back the moves
  already made in that batch, in the same process.
- **A killed or crashed run** is recorded as it goes in a journal under
  `.file-organiser/journal/`. The next `apply`, `organize --apply` or `undo` in
  that folder recovers it into the undo history as an *interrupted* transaction
  that shows which files had moved. An apply that finds one stops there, so you
  can review it first, and `undo` puts those files back. This covers a process
  that stops unexpectedly. It is not a promise of durability across a power cut.
- **Moves never overwrite.** A file that appears at a destination after the
  checks is left alone and the batch rolls back.
- **Undo lists every conflict** (an edited file, an occupied original path)
  before changing anything, and can be run again if it was interrupted.
- **Undo removes only folders the transaction created**, and only when they are
  empty. Your own empty folders, and folders such as `.git/refs`, are left
  alone. History written by 4.x does not record which folders it created, so
  undoing one of those leaves the category folders in place; review them with
  `file-organiser prune PATH --dry-run`.
- **An unreadable undo history stops organise and undo.** They refuse and leave
  the file untouched; `file-organiser doctor PATH` explains the fix.
- **A crashed process never leaves the folder locked.** The per-folder lock is
  an operating-system lock, released the moment the process holding it exits.

Use `--fast-fingerprint` with `plan` only when scan speed matters more than
content-level drift detection; it records size and modification time instead.
JSON and Markdown reports include the transaction id and whether the result was
planned, committed, or rolled back; CSV keeps stable move columns. Paths,
categories, symlink components, and stale source/destination fingerprints are
revalidated before anything is changed.

The desktop Organize tab uses the same engine in its strongest mode. It hashes
the proposed files, holds the reviewed plan only in the local app session, and
applies it by an opaque single-use plan id. It never rebuilds a different plan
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
