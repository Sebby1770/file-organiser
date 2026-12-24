# Client handoffs

Send a client the finished cut and credits while keeping the rest of the project private. File Organiser copies the files you select, checks the copies and adds a receipt. You choose how to send the finished folder.

[Preview the receipt](https://sebby1770.github.io/file-organiser/handoff.html) · [Download the press kit](https://sebby1770.github.io/file-organiser/File-Organiser-Press-Kit.zip) · [View the sample Delivery.json checksum](https://sebby1770.github.io/file-organiser/press-kit.sha256)

**Try it in a minute.** Extract the press kit. Open the preview, click **Choose Files folder** and select the extracted `Files` folder. All three files should match. To see a difference, edit the extracted `About.txt`, save it and choose **Check again**. Expand the changed row to see the expected size and checksum. The sample and its checksum share a website. For a real delivery, get the checksum through a separate trusted channel.

## Make a delivery

1. Under **Projects**, add your project and choose **Scan project**. Open **New handoff**. To practise with temporary files, use **Handoffs → Explore sample**.
2. Search or filter the inventory. **Select matches** skips flagged and blocked names. Use **Selected** to review everything you included. Warnings come from names alone. Check file contents and embedded metadata yourself.
3. Give the package a title. Add an optional sender and note. Keep the project folders, group files by type or use file names only. Check which folder names the client will see.
4. Choose an existing destination separate from all projects, application data, archives and deliveries. **Prepare for review** reads the selected files to calculate SHA-256 checksums and saves a local plan. Check each source and output path, the total size and destination.
5. Click **Create package** and approve with **Copy and verify**. Wait for completion. Send the entire finished `Handoff-…` folder, or zip that folder yourself. Share its **Delivery.json checksum** separately, for example by calling a known contact.

The package includes the selected files, their delivery paths, sizes and checksums, the title, sender, note and creation time. File Organiser leaves the originals in place. Keep the plan and CLI review output private. They include local paths.

## Send a revision

Run a new full scan in **Projects** after editing the originals. Open a completed package in **Handoffs → Recent**, choose **Reuse selection** and review any paths left out. Confirm with **Use current files** to replace the current draft. This keeps the layout and selects current versions of eligible paths. Newly added files and flagged names require individual review. Prepare a fresh plan and check the title, note and destination.

In the review, choose an earlier completed handoff from the same project. Compare outgoing paths and checksums, then filter by added, changed, unchanged or omitted files. A renamed output appears as one omission and one addition. Filtering never changes the approved selection. Each revision goes into a new folder.

## Check a delivery

Extract the package first. Which folder you select depends on how you check it.

| Method | Choose | What it checks |
| --- | --- | --- |
| **Handoffs → Verify a package** or CLI | The folder containing `Delivery.json`, `Start here.html` and `Files` | Compares the manifest with the separately supplied checksum, then checks listed files and looks for unexpected files throughout the package. |
| **Start here.html → Choose Files folder** | The adjacent `Files` folder | Compares browser-visible files with the list embedded in the receipt. Files up to 8 MiB use a whole-file hash. Larger files use ordered 8 MiB block hashes. |

**For an unfamiliar package, use the desktop or CLI before opening files.** Paste the sender’s 64-character checksum and choose **Verify files**. The checker never runs package code. It verifies the exact HTML receipt bytes against the manifest without rendering the page. A match cannot prove who sent the files or whether they are safe to open.

For a trusted receipt, the browser check works offline. **Save summary** exports totals and check time without filenames. A printed receipt includes all paths and expected checksums, even when you filter the list. If folder selection or Web Crypto is unavailable, use the desktop or CLI.

## Use the command line

From a [source checkout](README.md#run-the-source-preview), substitute your paths and IDs. Skip `add` for a registered project. Create the destination folder first.

```bash
python -m file_organiser project add ./campaign
python -m file_organiser project scan PROJECT_ID
python -m file_organiser project handoff projects
python -m file_organiser project handoff files PROJECT_ID SCAN_ID --folder Final
python -m file_organiser project handoff plan PROJECT_ID SCAN_ID ./outgoing \
  --title "Campaign finals" --layout folders \
  --file "Final/Trailer.mov" --file "Final/Credits.txt"
python -m file_organiser project handoff review PLAN_ID
```

Use exact project-relative paths from `files`. For a longer selection, replace the repeated `--file` options with `--files-from selection.txt` using one path per line in UTF-8. Layouts are `folders`, `grouped` and `flat`.

Use the reviewed **`plan_digest`** to approve the copy. When the status is `complete`, share the folder at `target` and send the **`checksum`** separately.

```bash
python -m file_organiser project handoff run PLAN_ID --approve --plan-digest PLAN_DIGEST
```

Recipients can verify without a project database. Exit code zero means the package verified.

```bash
python -m file_organiser project handoff verify ./received/Handoff-ID --checksum CHECKSUM
```

## If a check or copy stops

| Symptom | What to do |
| --- | --- |
| Inventory changed, incomplete scan or modified source | Run a fresh full scan and prepare a new plan. Even a newer subfolder scan invalidates the previous selection. |
| Name conflict or unsupported output | Keep project folders to separate duplicate names. Resolve case and Unicode collisions, hidden paths and reserved names. Split deliveries exceeding 5,000 files or a 32 MiB manifest. |
| Copy interrupted | Keep the partial folder intact and reconnect both locations. Open **Handoffs → Recent** or use `project handoff list`. Review the same plan and approve it again. File Organiser rechecks earlier copies. |
| Plan expired, receipt changed after an update or partial output changed | Prepare a new delivery. Plans expire after seven days, including paused plans. Leave incomplete folders unshared. |
| Destination cannot create hard links | Choose a local filesystem that supports hard links and has room for the complete package. |
| Checksum mismatch, missing, changed, unreadable or extra files | Confirm the checksum with the sender. Extract a fresh copy into a new folder and check again. If differences remain, ask for a replacement. |

Handoffs cover regular file contents. Empty folders, timestamps, permissions, extended attributes and resource forks are outside the copy contract. Keep your originals and backups.
