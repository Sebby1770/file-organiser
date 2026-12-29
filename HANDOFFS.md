# Client handoffs

Send verified files, collect comments and prepare a revision. You choose how to transfer the package and return feedback. Clients can review files offline without installing the app.

[Preview the receipt](https://sebby1770.github.io/file-organiser/handoff.html) · [Download the press kit](https://sebby1770.github.io/file-organiser/File-Organiser-Press-Kit.zip) · [View the sample Delivery.json checksum](https://sebby1770.github.io/file-organiser/press-kit.sha256)

**Try the client side.** Unzip the press kit. In the preview, click **Choose Files folder** and select the extracted `Files` folder. All three files should match. Preview the images and download a review. This reply belongs to the public demo and cannot match your own deliveries.

**Try the sender side.** Under **Handoffs → Explore sample**, complete a handoff and choose **Try sample feedback**. The sample library is temporary.

## Make a delivery

1. In **Projects**, add a project, choose **Scan project** and open **New handoff**.
2. Filter and select files. **Select matches** skips flagged and blocked names. Inspect **Selected**. Warnings rely on names alone. Check contents and embedded metadata yourself.
3. Enter a title and optional sender and note. Keep the folders, group by type or use file names only.
4. Choose a destination outside projects, archives, deliveries and app data. **Prepare for review** calculates SHA-256 checksums. Check outgoing names, size and destination.
5. Choose **Create package → Copy and verify**. Send the completed `Handoff-…` folder or choose **Create verified ZIP → Create and check ZIP**. The app verifies the ZIP before publishing it beside the folder.
6. Share the **Delivery.json checksum** separately through a trusted channel. Both formats use this same value. The ZIP’s own hash identifies the archive bytes.

Both formats are unencrypted. They include selected contents, delivery paths, sizes, checksums, title, sender, note and creation time. Keep local plans, the database and CLI output private. They can include original paths and client comments.

## Check a delivery

**Check unfamiliar packages before opening files.** In **Handoffs → Verify a package**, choose a ZIP or folder, paste the trusted Delivery.json checksum and choose **Verify files**. The desktop and CLI verify the manifest, HTML receipt bytes and delivered files without executing package code. A match cannot establish who sent the files or whether they are safe.

| Method | What to select |
| --- | --- |
| **Choose ZIP** | The original File Organiser ZIP. Verification works without extraction. |
| **Choose folder** | The folder containing `Delivery.json`, `Start here.html` and `Files`. |
| Trusted **Start here.html → Choose Files folder** | The adjacent `Files` folder. This checks browser-visible files against the embedded list. |

The browser checks files over 8 MiB in ordered 8 MiB blocks. **Save summary** omits filenames. Printed receipts include paths and checksums. If folder selection or Web Crypto is unavailable, use the desktop or CLI.

## Return feedback

1. Extract a trusted ZIP first. Open `Start here.html` in a browser. A successful folder check unlocks previews of supported images up to 32 MiB, audio and video. Use the arrow keys or the preview buttons to move between supported files and record decisions in the viewer.
2. In **Review files**, choose **Approve** or **Request changes** for at least one file. Add optional comments of up to 500 characters each. Every commented file needs a decision.
3. Enter **Your name** and an optional overall note. Choose **Download review** and send the JSON file back yourself. Closing the page clears your draft.

The reply contains a delivery token, file positions, decisions, name, notes and a reported check result. It omits filenames and contents unless you include them in notes. The token connects feedback to a delivery. Neither the reviewer’s identity nor the check result is independently verified.

## Send a revision

Choose **Handoffs → Feedback → Open review file** or drop the JSON into the inbox. Check the matched delivery and comments before choosing **Save review**. Importing identical bytes again keeps the original entry.

After editing the originals, run a full scan in **Projects**. Open the saved response and choose **Prepare requested changes → Use current files**. This replaces your draft with eligible files marked for changes. Review skipped paths. To repeat the wider selection, open the delivery in **Recent** and choose **Reuse selection**.

Prepare a fresh plan. Compare outgoing paths and checksums against an earlier delivery from the same project. Renames appear as an omission and an addition. Filters only change the view. Each revision gets a new folder.

## Use the command line

From a [source checkout](README.md#run-the-source-preview), substitute your paths and IDs. Create the destination folder first.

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

Use exact relative paths or `--files-from selection.txt` with one UTF-8 path per line. Layouts are `folders`, `grouped` and `flat`. Approve with `plan_digest` and use `checksum` for export and verification.

```bash
python -m file_organiser project handoff run PLAN_ID --approve --plan-digest PLAN_DIGEST
python -m file_organiser project handoff zip PLAN_ID --checksum CHECKSUM
```

Recipients can verify either format without a database. Exit code zero means the package verified.

```bash
python -m file_organiser project handoff verify ./received/Handoff-ID.zip --checksum CHECKSUM
python -m file_organiser project handoff verify ./received/Handoff-ID --checksum CHECKSUM
```

Use the preview’s `id` for `REVIEW_ID`. Omit `--run PLAN_ID` to match automatically. The last command lists eligible and skipped paths.

```bash
python -m file_organiser project handoff feedback reply.json --run PLAN_ID
python -m file_organiser project handoff feedback reply.json --run PLAN_ID --save REVIEW_ID
python -m file_organiser project handoff responses PLAN_ID
python -m file_organiser project handoff responses PLAN_ID --review REVIEW_ID
python -m file_organiser project handoff responses PLAN_ID --review REVIEW_ID --changes
```

## If a check or copy stops

| Symptom | What to do |
| --- | --- |
| Inventory changed or partial scan | Run a full scan and prepare a fresh plan. Even a newer subfolder scan invalidates the previous selection. |
| Unsupported paths or oversized plan | Resolve case and Unicode collisions, hidden paths and reserved names. Split deliveries exceeding 5,000 files or a 32 MiB manifest. |
| Copy interrupted | Keep the partial folder intact. Reconnect both locations and approve the same plan again under **Recent**. Plans expire after seven days. Leave incomplete folders unshared. |
| ZIP export stops | Keep the completed folder in its original location. Allow space for another full copy on a filesystem supporting hard links. Retry the same export to recheck the ZIP and recover a recorded temporary copy. If the app cannot identify a partial file safely, move the named part aside and retry. The app never overwrites a conflicting ZIP. |
| Unsupported ZIP | Request the original File Organiser ZIP. The checker accepts a limited single-volume ZIP and ZIP64 format. Repacked archives, extra metadata, links, encryption or excessive expansion can cause rejection. |
| Missing or changed files | Confirm the checksum with the sender and ask for a fresh copy. |
| Missing review tools or unmatched reply | Earlier receipts still support file checks. Create a new delivery for interactive feedback. Open the original sender library and use the exact review JSON, up to 1 MiB. |

Handoffs preserve regular file contents. Empty folders, timestamps, permissions, extended attributes and resource forks are outside the copy contract. Keep the original project and backups.
