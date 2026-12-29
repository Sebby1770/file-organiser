"""Build the public press kit with the real delivery workflow, or verify it with --check."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from file_organiser.handoff_check import check_handoff
from file_organiser.handoff_receipt import receipt_html
from file_organiser.handoff_zip_check import check_zip
from file_organiser.handoffs import HandoffService
from file_organiser.projects import ProjectStore

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
NAME = "File-Organiser-Press-Kit"
ARCHIVE = NAME + ".zip"
PREVIEW = "handoff.html"
CHECKSUM = "press-kit.sha256"
STAMP = datetime(2026, 11, 6, 12, tzinfo=timezone.utc)
DETAILS = {
    "title": "File Organiser press kit",
    "sender": "Sebastian Forbes",
    "message": (
        "Inside you’ll find the app icon, a social preview and a short introduction.\n\n"
        "Unzip the press kit and choose its Files folder to check all three files. "
        "Preview the artwork and try a review. Your files stay on your device."
    ),
}
ABOUT = """File Organiser

File Organiser helps people who work with large folders keep track of their
projects. You can find an earlier edit, see which files depend on a single
archive and check that copied files still match. The desktop app runs locally.

This press kit doubles as a sample delivery. Open Start here.html in a browser
and select the Files folder to compare these three files with the receipt.
You can also compare the SHA-256 checksum of Delivery.json with the value
published on the project website.

icon.jpg    File Organiser app icon
og.png      Social preview image

Project website
https://sebby1770.github.io/file-organiser/

Source code
https://github.com/Sebby1770/file-organiser
"""


def sources():
    return {
        "About.txt": ABOUT.encode(),
        "icon.jpg": (DOCS / "icon.jpg").read_bytes(),
        "og.png": (DOCS / "og.png").read_bytes(),
    }


def build(workspace, files):
    source, destination = workspace / "source", workspace / "destination"
    source.mkdir()
    destination.mkdir()
    for name, data in files.items():
        (source / name).write_bytes(data)
    store = ProjectStore(workspace / "library")
    project = store.register(source)["id"]
    scan = store.scan(project)
    service = HandoffService(store)
    # Only freeze the sample's public date. The service still creates, approves
    # and checks a fresh plan each time, independent of any desktop library.
    with patch("file_organiser.handoffs.now", return_value=STAMP.isoformat()):
        plan = service.prepare(project, scan["id"], destination, list(files), **DETAILS)
    delivery = service.run(plan["id"], plan["plan_digest"], approve=True)
    root = Path(delivery["target"])
    with ZipFile(workspace / ARCHIVE, "w") as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                name = NAME + "/" + path.relative_to(root).as_posix()
                info = ZipInfo(name, STAMP.timetuple()[:6])
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)
    data = json.loads((root / "Delivery.json").read_bytes())
    (workspace / PREVIEW).write_bytes(receipt_html(data, demo=True).encode())
    (workspace / CHECKSUM).write_bytes((delivery["checksum"] + "\n").encode())


def check(site, folder, files):
    payload = {"Files/" + name: data for name, data in files.items()}
    members = [*payload, "Delivery.json", "Start here.html"]
    # Read only known members into a new temporary folder. Never use archive
    # paths supplied by a checked-in ZIP as local output paths.
    (folder / "Files").mkdir(parents=True)
    with ZipFile(site / ARCHIVE) as archive:
        if sorted(archive.namelist()) != sorted(NAME + "/" + p for p in members):
            raise ValueError("Unexpected press kit contents.")
        for name in members:
            info = archive.getinfo(NAME + "/" + name)
            if (
                not stat.S_ISREG(info.external_attr >> 16)
                or info.file_size > 4 * 1024**2
            ):
                raise ValueError(f"Invalid press kit entry {name}.")
            content = archive.read(info)
            if name in payload and content != payload[name]:
                raise ValueError(f"Stale press kit asset {name}.")
            (folder / name).write_bytes(content)

    raw = (folder / "Delivery.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if (site / CHECKSUM).read_text(encoding="ascii") != digest + "\n":
        raise ValueError("Published Delivery.json checksum differs from the ZIP.")
    checked = check_zip(site / ARCHIVE, digest)
    if checked["status"] != "verified" or checked["matched"] != len(files):
        raise ValueError("The in-place ZIP check failed.")
    result = check_handoff(folder, digest)
    if result["status"] != "verified" or result["matched"] != len(files):
        raise ValueError("The independent delivery check failed.")
    manifest = json.loads(raw)
    if any(
        manifest[k] != v for k, v in {**DETAILS, "created": STAMP.isoformat()}.items()
    ):
        raise ValueError("Stale press kit description or date.")
    expected = receipt_html(manifest)
    if (folder / "Start here.html").read_bytes() != expected.encode():
        raise ValueError("The offline receipt differs from the current renderer.")
    if (site / PREVIEW).read_text(encoding="utf-8") != receipt_html(
        manifest, demo=True
    ):
        raise ValueError("The public preview is stale.")
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Verify without regenerating files."
    )
    args = parser.parse_args()
    files = sources()
    with TemporaryDirectory(dir=ROOT) as temp:
        workspace = Path(temp)
        if not args.check:
            build(workspace, files)
        digest = check(DOCS if args.check else workspace, workspace / "verify", files)
        if not args.check:
            for name in (ARCHIVE, PREVIEW, CHECKSUM):
                (workspace / name).replace(DOCS / name)
    print(f"Verified {len(files)} press kit files. Delivery.json SHA-256 {digest}")


if __name__ == "__main__":
    main()
