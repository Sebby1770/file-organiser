# Storage Review Kit
Unzip the kit, then open **Storage Review Kit.html** in desktop Chrome or Edge. It runs locally, including offline. No installation or account is required.

## Prepare a project handoff
1. Choose **Scan a folder**, or **Open snapshot** to load the JSON created by File Organiser's **Export storage snapshot** button. Use a project folder you can read. Folder selection depends on the browser. Snapshot import also works for an empty desktop scan.
2. Enter the project label and, optionally, your studio name and archive budget in GiB. These labels appear in the final report.
3. Under **Delivery history**, give this milestone an internal name. Choose **Save project** to download the history, project and studio labels, budget and selected comparison. Keep this file outside the folder you measure.
4. At the next delivery, choose **Open saved project**, then scan the folder again or open a new snapshot. The kit compares it with the closest earlier milestone. **Report milestone** and **Compare with** let you revisit any earlier handoff. Choose **No comparison** to report a single delivery. Save the updated project after making changes.
5. **Download report** creates a self-contained HTML handoff with no scripts, file names, or paths. Review it before sharing. **Print / PDF** opens the browser's print dialog. Turn off browser headers and footers if you want to omit the page URL or local location.

**Try the worked project.** Open **Examples/Film project.json** with **Open saved project**. The final delivery totals 78 GiB against an 80 GiB budget. Comparing it with Assembly shows +14 GiB. Switch the baseline to Rough cut to see +6 GiB. Internal milestone names and the history chart stay out of the HTML and printed handoff.

**Existing snapshots.** Use **Open snapshot** or **Compare with saved snapshot** to add a snapshot you already have. **Save current snapshot** still exports one milestone. Track one project and scan method per history. Because snapshots omit paths, pick the same project folder at each delivery. A project file supports 200 milestones.

## Measurements
Sizes sum the logical lengths of visible files. Compression, hard links and files moved to a different folder can affect how these totals relate to free disk space. Browser scans count the files the picker supplies and skip hidden entries. Browser permission omissions may be silent. Desktop snapshots include the number of unreadable items reported by the scanner. Category changes do not establish which individual files changed.

Open the two included example snapshots as current and baseline to try a comparison without using a real folder. Reset clears the current session. Copies you explicitly save remain on disk. The kit itself does not upload anything, read file contents during a folder scan, or save session data to browser storage.
