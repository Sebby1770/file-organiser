"""Build a synthetic studio closeout, including a real interrupted transfer."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from file_organiser.archives import ArchiveService
from file_organiser.projects import ProjectStore
from file_organiser.coverage import Coverage
from file_organiser.rebuild import plan_rebuild
from file_organiser.recovery_map import RecoveryMap, export_map, check_report

CRASH = """
import os, sys
from file_organiser.archives import ArchiveService
def pause_after_publish(stage,path):
    if stage == 'published':
        os._exit(91)
ArchiveService().run(sys.argv[1],approve=True,checkpoint=pause_after_publish)
"""


def exercise_recovery(service, project, scan, source, drive, original_job):
    store = service.store
    review = Coverage(store, project, scan).review(state="missing")
    if [r["path"] for r in review["rows"]] != ["Cache/Render.tmp"]:
        raise RuntimeError("Unexpected coverage for the sample delivery")
    partial = service.plan(project, drive, expected_scan=scan, gaps_only=True)
    service.run(partial["id"], approve=True, expected_digest=partial["plan_digest"])
    destination = source.parent / "Rebuilt"
    destination.mkdir()
    private = source.parent / "Private recovery map.json"
    private.write_bytes(export_map(store, project, scan))
    offline = source.rename(source.parent / "Offline sample")
    try:
        plan = plan_rebuild(store, project, scan, destination)
        providers = json.loads(plan["policy"])["sources"]
        if set(providers) != {original_job, partial["id"]}:
            raise RuntimeError("Expected both verified sample archives")
        result = service.run(
            plan["id"], approve=True, expected_digest=plan["plan_digest"]
        )
        clean = ProjectStore(source.parent / "Fresh installation")
        recovery = RecoveryMap(private, [drive])
        check = recovery.check()
        if check["report"]["recoverable"] != 5 or clean.projects():
            raise RuntimeError("Unexpected portable check")
        (source.parent / "Recovery check.html").write_text(
            check_report(check["report"]), encoding="utf-8"
        )
        portable = recovery.plan(clean, destination)
        restored = ArchiveService(clean).run(
            portable["id"], approve=True, expected_digest=portable["plan_digest"]
        )
    finally:
        offline.rename(source)

    def hashes(folder):
        return {
            file.relative_to(folder): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in folder.rglob("*")
            if file.is_file() and file != folder / ".file-organiser-owner"
        }

    if (
        not result["verified"]
        or result["files"] != 5
        or hashes(Path(result["target"])) != hashes(source)
        or not restored["verified"]
        or hashes(Path(restored["target"])) != hashes(source)
    ):
        raise RuntimeError("Rebuilt delivery differs from the sample source")
    print(
        "Portable recovery passed with a new database and no working folder. Open Recovery check.html for the results."
    )
    (source.parent / "Rebuild report.html").write_text(
        service.receipt(result["id"], include_label=False), encoding="utf-8"
    )
    print(
        "Offline rebuild passed. All five sample file paths and SHA-256 hashes match across two archives."
    )


def fixture(folder, rebuild=False):
    folder.mkdir(parents=True, exist_ok=False)
    source = folder / "South Coast"
    drive = folder / "Archive"
    restore = folder / "Retrieval"
    for directory in (
        drive,
        restore,
        source / "Delivery",
        source / "Source",
        source / "Cache",
    ):
        directory.mkdir(parents=True)
    os.environ["FILE_ORGANISER_DATA_DIR"] = str(folder / "Local records")
    store = ProjectStore()
    project = store.register(source, "South Coast · Sample campaign")["id"]
    for name, size in [
        ("Delivery/Trailer.mov", 8),
        ("Delivery/Poster.jpg", 2),
        ("Source/Interview.wav", 5),
        ("Cache/Render.tmp", 3),
    ]:
        (source / name).write_bytes(b"sample data only" * (size * 65536))
    first = store.scan(project)
    store.milestone(
        project, first["id"], "Rough cut", "Synthetic project with placeholder media."
    )
    (source / "Delivery" / "Credits.txt").write_text(
        "Sample campaign credits", encoding="utf-8"
    )
    (source / "Delivery" / "Trailer.mov").write_bytes(b"final cut" * 1048576)
    final = store.scan(project)
    store.milestone(
        project, final["id"], "Client delivery", "Final trailer and credits added."
    )
    service = ArchiveService(store)
    first_copy = service.plan(project, drive, exclude=["Cache/*"])
    child = subprocess.run(
        [sys.executable, "-c", CRASH, first_copy["id"]], cwd=ROOT, timeout=45
    )
    if child.returncode != 91:
        raise RuntimeError("The fault injection did not reach publication.")
    resumed = service.run(first_copy["id"])
    if not resumed["verified"]:
        raise RuntimeError("Recovery failed")
    # Only the new synthetic fixture can reach this point.
    (Path(resumed["target"]) / "Delivery" / "Credits.txt").write_bytes(
        b"deliberate corruption"
    )
    try:
        service.verify(resumed["id"])
    except ValueError as error:
        if (
            "failed verification" not in str(error)
            or service.job(resumed["id"])["verified"]
        ):
            raise
    else:
        raise RuntimeError("Corruption was accepted")
    second = service.plan(project, drive, exclude=["Cache/*"])
    completed = service.run(second["id"], approve=True)
    restore_plan = service.plan(
        project, restore, parent=completed["id"], paths=["Delivery/Trailer.mov"]
    )
    retrieved = service.run(restore_plan["id"], approve=True)
    if (Path(retrieved["target"]) / "Delivery" / "Trailer.mov").read_bytes() != (
        source / "Delivery" / "Trailer.mov"
    ).read_bytes():
        raise RuntimeError("Restored trailer differs from original")
    (folder / "Handoff.html").write_text(
        service.receipt(completed["id"]), encoding="utf-8"
    )
    (folder / "Private manifest.json").write_text(
        json.dumps(service.manifest(completed["id"]), indent=2), encoding="utf-8"
    )
    for name, scan in (("01-rough-cut", first), ("02-delivery", final)):
        (folder / (name + ".json")).write_text(
            json.dumps(store.storage_snapshot(project, scan["id"]), indent=2),
            encoding="utf-8",
        )
    print(
        "Synthetic closeout passed. Recovered after process exit, detected corruption, verified a second archive, and restored the trailer."
    )
    print("Open the handoff and both Review Kit snapshots in", folder)
    if rebuild:
        exercise_recovery(service, project, final["id"], source, drive, completed["id"])
    return source


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory",
        type=Path,
        help="A new folder for the demo. Existing folders are refused.",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Open the isolated project in the desktop workspace.",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Archive the uncovered sample file and rebuild the delivery with the sample folder offline.",
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    source = fixture(args.directory.expanduser().resolve(), rebuild=args.rebuild)
    if args.serve:
        from file_organiser.app_server import serve_app

        serve_app(folder=source, port=args.port, open_browser=not args.no_browser)
