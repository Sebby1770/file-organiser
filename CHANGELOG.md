# Changelog

## 5.0.0

### Safety

- Every apply writes a journal before it changes anything. If the process is killed or crashes, the next `apply`, `organize --apply` or `undo` in that folder recovers it into the undo history as an *interrupted* transaction, built from what is on disk, and an apply that finds one stops so it can be reviewed. This covers a process that stops unexpectedly, not power loss.
- Undo lists every conflict before changing anything, instead of stopping at the first. An undo that was interrupted can be run again; files already put back are recognised.
- Undo and rollback remove only the folders that transaction created, and only while they are empty. 4.x undo removed every empty folder under the target, which broke a `git init` repository and deleted the user's own empty folders. Undoing a 4.x history entry, which has no folder record, leaves its category folders in place and says how to review them.
- Moves never overwrite a destination, even one that appears after the checks. They use an atomic no-replace rename where the OS has one, then a hard link through a private quarantine folder, then a verified exclusive copy.
- The per-folder lock is an OS advisory lock. A crashed holder releases it at once, so there is no 30-second stale-lock wait, and a symlinked lock file is refused.
- Planned destinations are reserved case- and Unicode-insensitively, so `Report.pdf` and `report.pdf`, or NFC and NFD spellings of `café.pdf`, get distinct names instead of rolling back on macOS. Scans are sorted, so `(n)` numbering matches between preview and apply, and an existing counter continues: `notes (1).txt` is followed by `notes (2).txt`, not `notes (1) (1).txt`.
- An unreadable or malformed undo history fails closed. It is never reset or overwritten, and apply, undo and rename refuse with a pointer to `doctor`.
- Overwrite backups that age out of the history go to the OS Trash. If the Trash refuses them, the history entry is kept.
- `clean --apply` moves junk to the Trash and never deletes. It skips marker files (`__init__.py`, `py.typed`, `.gitkeep`, `.keep`, `.nojekyll`, `.gitignore`, `.npmignore`, `.localized`, `Icon\r`, `*.lock`, `LOCK`) and anything inside a project folder or app bundle/library, re-checks each file just before moving it, refuses the home folder or a drive root without `--i-mean-it`, and exits 1 if any item could not be trashed.
- `duplicates --delete-dupes` always uses the Trash. 4.x deleted permanently by default and fell back to permanent deletion when the Trash was missing. Each extra and its keeper are re-hashed right before the move; a changed file is skipped. If the Trash is unavailable or refuses a file, nothing more is moved and the command exits 1. `--trash` is kept as a no-op. Empty files are no longer reported as duplicates of each other, so two `__init__.py` files are never trashed as copies.
- `doctor` adds journal, lock and history rows, and exits 1 for an unreadable history or a pending interrupted transaction.

### Organising that leaves your work alone

- Organising never plans in-progress downloads or lock files (`*.crdownload`, `*.part`, `*.partial`, `*.download`, `*.opdownload`, `*.!ut`, `*.aria2`, `*.tmp`, `~$*`, `.~lock.*#`), a zero-byte placeholder next to one, or File Organiser's own plan files. A `tidy-plan.json` downloaded into Downloads is no longer planned as a move.
- A recursive scan never enters an app bundle, a library or a protected folder, and enters a project folder (`.git`, `pyproject.toml`, `package.json`, ...) only with `--include-projects`. `duplicates` also never looks inside bundles and libraries, so `--delete-dupes` cannot split one.
- `preview` and `organize --dry-run` print a Skipped table (reason, count, examples). Plans record `skip_summary` and, when cut short, `truncated`.
- New options for `organize`, `preview`, `plan` and `watch`: `--settle AGE`, `--include-projects`, `--keep-structure`, `--duplicates {keep,skip}` (skip leaves identical copies in place and never deletes) and `--max-files N`. `audit --save` accepts `--duplicates` and `--max-files`.
- `--prune-empty` removes only the source folders that move emptied. 4.x removed every empty folder under the target.

### Watch

- `watch` applies every option it accepts. 4.x ignored most of them, and `watch --symlink` moved files instead of linking them.
- A burst of changes is organised once the folder is quiet, and a change that arrives during a run gets its own run instead of being dropped. Files changed in the last 2 minutes (`--settle`) wait, and are looked at again when that time is up; polling mode revisits them too.
- `watch --dry-run` prints each burst's plan and moves nothing. A missing folder exits 1 in polling mode as well. Ctrl-C exits 130; with native events it first lets a run in progress finish.

### Rename, history and the CLI contract

- `rename` runs through the journalled transaction engine: the folder lock, fingerprints, no-overwrite moves, rollback and crash recovery. Names are reserved case-insensitively, and a rename that only changes letter case is skipped with a reason. `rename --apply` exits 1 on a refusal, and `rename` accepts `--i-mean-it`.
- New `file-organiser history PATH [--json] [--limit N]` lists transactions newest first with origin, mode, size and status, and whether the latest can be undone. `undo --list` shows the same table.
- `organize`, `apply`, `undo` and `rename` exit 1 for an invalid folder, a refusal, undo conflicts or a rollback, and 0 on success or nothing to do. `organize` used to exit 0 after a rollback, and `undo` exited 1 when there was no history.
- `--json` on `organize`, `apply`, `undo`, `rename` and `history` prints one `file-organiser/result` document on stdout and nothing else.

### Fixes

- `organize --interactive` crashed with a TypeError before asking anything.
- The "install watchdog" hint printed `pip install file-organiser` without `[watch]`.
- The duplicates progress line read "Deleteing".

## 4.6.0 — loose-file sizes

### Audit totals

- The clutter audit now reports how many bytes are loose in the folder root.
- Those bytes are split by category, largest first, in the text report and the Clutter tab.

### Fixes

- The text audit prints names literally. Square brackets in a file or plan path were read as Rich markup, which could hide part of a name or stop the report.
- If a file changes while the audit builds its plan, the tidy preview is still shown and the report says why the plan was not built.

## 4.5.0 — savable tidy plan

### Transaction plan

- `file-organiser audit --save plan.json` writes the tidy preview as a normal transaction plan.
- The desktop Clutter tab can download that same plan. Applying it still goes through the existing `file-organiser apply` command.
- Saving or downloading the plan does not create category folders or move files.
- Saved and downloaded tidy plans use SHA-256 fingerprints, like `file-organiser plan`. The desktop builds the download only when asked, so opening the Clutter tab does not hash files.
- A plan saved inside the audited folder is left out of its own moves, so saving again over an older plan still gives a plan that applies.
- `audit --save` refuses a save path that a planned move would use, and reports write errors instead of a traceback.

## 4.4.0 — tidy preview

### Dry-run tidy

- `file-organiser audit --preview` and the desktop Clutter tab list where loose, categorised files would move.
- The preview uses the same root-only plan as organise and does not create folders or move files.
- Loose files older than 180 days lower the clutter score by up to 10 points.

## 4.3.0 — clutter audit

### Read-only audit

- Added `file-organiser audit` and a desktop Clutter tab.
- Scores loose files in the folder root, copy-like names (`Report (1)`, `Report copy`, `Report final`), empty files, and how many files fall through to Other.
- Reports extensions that the active rules assign to more than one category. The first category still wins; the audit only makes the clash visible.
- The walk skips hidden names, cache directories, and symlinks. It does not move or delete anything.
- The desktop route audits only the folder already scanned in that session.

## 4.2.0 — verified desktop transactions

### Desktop organiser

- Bound preview and apply to one server-held, single-use plan id instead of
  rescanning and generating different moves after confirmation.
- Enabled SHA-256 source fingerprints for desktop plans and preserved hashes
  in undo history so same-size content replacements fail closed.
- Added Standard, Downloads, and Minimal layout selection to the desktop app.
- Added transaction status and exact-id undo controls to the desktop app,
  including preflight validation and clear disabled/error states.
- Blocked scans and overlapping organise operations while a filesystem
  transaction is active.
- Added end-to-end local HTTP tests covering session authorization, stale-plan
  rejection, exact apply, content-drift detection, and safe undo.

## 4.1.0 — commercial-launch candidate

### Desktop product

- Made all desktop Trash operations fail closed; no permanent-delete fallback.
- Enforced Delete-list and protected-path policy across destructive routes.
- Added duplicate-group state, explicit keeper validation, immediate re-hashing, and policy re-checks.
- Added per-launch API authentication, loopback Host enforcement, exact Origin checks, JSON-only mutation bodies, size limits, and browser security headers.
- Escaped filesystem-derived strings in the interface to prevent crafted filenames from becoming markup.
- Added explicit local JSON and CSV scan report exports.
- Corrected default scan wording from “this computer” to “home folder.”
- Moved empty files and installers to Review rather than treating age or zero bytes as universal proof of safe deletion.

### Launch and website

- Rebuilt the multi-page product site with release-aware CTAs, pricing, safety, guide, privacy, about, evidence template, thank-you flow, custom 404, breadcrumbs, internal links, FAQ schema, software schema, sitemap, robots file, and mobile CTA.
- Added unique page titles/descriptions plus absolute Open Graph and X image metadata.
- Added consent-gated GA4 wiring with analytics disabled until a valid measurement ID is configured.
- Added a real solo-maker section and explicitly declined to invent testimonials, team members, a local address, or customer results.
- Upgraded tag releases from expiring Actions artifacts to durable GitHub Releases with SHA-256 manifests.
- Added signing, publishing, and commercial launch gates.
