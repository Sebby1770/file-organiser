# Changelog

## Unreleased

- Export verified ZIPs from completed deliveries, recover interrupted exports and check ZIPs in place using the original Delivery.json checksum.
- Preview verified media, approve individual files and download comments from the offline receipt. Existing plans retain their original receipts.
- Preview and save returned reviews in the local library. Start a new draft from just the requested changes in the latest full scan.
- Added a complete Chrome test covering ZIP delivery, offline feedback and a revision after restarting the desktop app.

- Added client handoffs in the desktop app and CLI. Select deliverables from a full scan, review paths and approve a resumable copy to a separate folder.
- Added an offline browser receipt, independent package checks using a separately shared manifest checksum, and a downloadable press kit.
- Marked targeted protection selections on archive receipts, including when reopened from a manifest.

- Added Studio protection plans for missing archive matches, simultaneous folder and volume failures, and copies away from the source volume.
- Preview storage costs, choose projects within a budget, inspect included and excluded paths, approve a plan and resume interrupted copies.
- Compare the same inventories before and after verification. Export aggregate summaries without file paths or project identifiers.
- Added `project protect` commands, an isolated sample vault, and a public demo that tests a spare copy against changing outage scenarios.

- Added Studio with multi-project archive coverage, simulated folder and volume outages, file-level impact and private HTML reports.
- Search saved inventories, earlier versions and identical archived contents across projects. Prepare a single-file restore from a selected copy.
- Queue archive checks by age or selection. Pause, reconnect offline destinations and resume unfinished work after a restart.
- Explore six synthetic projects from the desktop, run the same workflows through the CLI or try the public storage simulator.

- Export a private recovery map and rebuild on a new installation from relocated archive folders.
- Test all selected copies, simulate losing an archive, try a smaller verified selection and save a printable report without filenames or IDs.
- Recover a verified subset with explicit consent when a full recovery is impossible. Review every exclusion and resume interrupted transfers.
- Added `project map-export`, `project map-inspect`, `project map-check` and `project map-plan`.

- Inspect coverage for a complete project scan and open the archive behind each file.
- Prepare a partial archive of uncovered files in the latest scan.
- Rebuild a saved version from multiple verified archives while the original folder is offline. Review the sources and destination before copying and resume after interruptions.
- Added `project coverage`, `project fill-gaps`, `project rebuild-plan` and a reproducible offline recovery demonstration.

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
