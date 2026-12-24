"""Time a complete delivery with synthetic files in temporary storage."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from file_organiser.handoff_check import check_handoff
from file_organiser.handoff_sources import choices, repeat_choices
from file_organiser.handoffs import HandoffService, MAX_FILES
from file_organiser.projects import ProjectStore


def measure(root, count):
    source = root / "Source"
    destination = root / "Destination"
    destination.mkdir()
    for index in range(count):
        act, slide = divmod(index, 100)
        folder = source / f"Act-{act}"
        if not slide:
            folder.mkdir(parents=True)
        (folder / f"Slide-{act}-{slide:04}.txt").write_bytes(
            f"Card {act + 1} / {slide + 1}.\n".encode()
        )

    store = ProjectStore(root / "local")
    service = HandoffService(store)
    project = store.register(source)["id"]
    start = perf_counter()
    scan = store.scan(project)["id"]
    rows = choices(store, project, scan, bulk=True)["rows"]
    selected = perf_counter()
    plan = service.prepare(
        project,
        scan,
        destination,
        [r["path"] for r in rows],
        "Proof print",
        layout="flat",
    )
    planned = perf_counter()
    delivery = service.run(plan["id"], plan["plan_digest"], approve=True)
    published = perf_counter()
    report = check_handoff(delivery["target"], delivery["checksum"])
    repeated = repeat_choices(store, plan["id"])
    finished = perf_counter()
    if (
        delivery["status"] != "complete"
        or report["status"] != "verified"
        or report["matched"] != count
        or len(repeated["rows"]) != count
    ):
        raise RuntimeError("Incomplete or inconsistent delivery.")
    return {
        "files": count,
        "bytes": plan["bytes"],
        "scan_and_select_s": round(selected - start, 3),
        "prepare_s": round(planned - selected, 3),
        "copy_and_verify_s": round(published - planned, 3),
        "recheck_and_repeat_s": round(finished - published, 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=MAX_FILES)
    args = parser.parse_args()
    if not 1 <= args.files <= MAX_FILES:
        parser.error(f"Choose between 1 and {MAX_FILES} files.")
    with TemporaryDirectory(prefix="handoff-benchmark-") as folder:
        print(json.dumps(measure(Path(folder), args.files), indent=2))


if __name__ == "__main__":
    main()
