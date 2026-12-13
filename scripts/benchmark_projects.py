"""Measure actual project scans, filtered refresh, search, and verified copies."""

from __future__ import annotations

import argparse
import json
import math
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from file_organiser.projects import ProjectStore
from file_organiser.archives import ArchiveService, digest_file


def measured(operation):
    start = time.perf_counter()
    value = operation()
    return value, round(time.perf_counter() - start, 6)


def peak_rss():
    try:
        import resource
    except ImportError:
        return None
    high = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(high / (1048576 if sys.platform == "darwin" else 1024), 2)


def trial(base, count, mib):
    source, target, baseline = [
        base / name for name in ("source", "target", "baseline")
    ]
    for folder in (source, target, baseline):
        folder.mkdir()
    for group in range(100):
        (source / f"day-{group:02}").mkdir()
    for i in range(count):
        name = source / f"day-{i % 100:02}" / f"clip-{i:07}.txt"
        name.write_bytes(bytes([i % 251]) * (256 + (i % 8) * 128))
    # Use an additional single large file for both transfer methods.
    movie = source / "delivery.mov"
    with movie.open("wb") as stream:
        for i in range(mib):
            stream.write(bytes([i % 251]) * 1048576)
    store = ProjectStore(base / "data")
    project = store.register(source)["id"]
    archive = ArchiveService(store)
    feedback = []
    started = time.perf_counter()

    def progress(count):
        if not feedback:
            feedback.append(round(time.perf_counter() - started, 6))

    initial, scan_time = measured(lambda: store.scan(project, progress=progress))
    if initial["files"] != count + 1 or initial["status"] != "complete":
        raise RuntimeError("Fixture scan did not reconcile")
    for path in (source / "day-00").iterdir():
        path.write_bytes(b"updated")
    _, refresh_time = measured(lambda: store.scan(project, subtree="day-00"))
    _, reconcile_time = measured(lambda: store.scan(project))
    if store.changes(project)["rows"]:
        raise RuntimeError("Refreshed inventory differs from the full traversal")
    queries = [
        measured(lambda: store.files(project, f"day-{n:02}/clip-"))[1]
        for n in range(30)
    ]
    job, plan_time = measured(
        lambda: archive.plan(project, target, categories=["Videos"])
    )
    copied, copy_time = measured(lambda: archive.run(job["id"], approve=True))
    verified, verify_time = measured(lambda: archive.verify(job["id"]))

    def copy_and_check():
        destination = baseline / movie.name
        shutil.copyfile(movie, destination)
        if digest_file(destination) != digest_file(movie):
            raise RuntimeError("Baseline copy failed")

    _, baseline_time = measured(copy_and_check)
    if copied["completed"] != 1 or verified["status"] != "verified":
        raise RuntimeError("Verified transfer did not finish")
    return {
        "files": initial["files"],
        "logical_bytes": initial["bytes"],
        "first_file_s": feedback[0],
        "full_scan_s": scan_time,
        "subfolder_refresh_s": refresh_time,
        "reconcile_s": reconcile_time,
        "refresh_speedup": round(reconcile_time / refresh_time, 2),
        "inventory_reconciled": True,
        "search_s": queries,
        "search_p95_ms": round(
            sorted(queries)[math.ceil(len(queries) * 0.95) - 1] * 1000, 3
        ),
        "plan_s": plan_time,
        "transfer_and_check_s": copy_time,
        "repeat_verify_s": verify_time,
        "copy_and_compare_baseline_s": baseline_time,
        "peak_process_rss_mib": peak_rss(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=10000)
    parser.add_argument("--mib", type=int, default=64)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument(
        "--storage", required=True, help="Describe the fixture volume and device."
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.files < 100 or args.trials < 1 or args.mib < 1:
        parser.error("Use at least 100 files, 1 MiB and one trial")

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(ROOT), *args], text=True
        ).strip()

    result = {
        "schema": "file-organiser.benchmark.v1",
        "commit": git("rev-parse", "HEAD"),
        "core_modified": bool(git("status", "--porcelain", "--", "file_organiser")),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "storage": args.storage,
        "cache": "Warm after fixture creation. No cache flush.",
        "dataset": "100 folders, round-robin 256–1152 byte text files, one additional video fixture. Change day-00. Search 30 folders. Copy only the video.",
        "scope": "Elapsed seconds. Search includes total and first page. Peak RSS covers the process across trials. Baseline uses shutil.copyfile plus source and destination SHA-256. It lacks journaling, durability barriers and the staged read.",
        "video_mib": args.mib,
        "trials": [],
    }
    for _ in range(args.trials):
        with tempfile.TemporaryDirectory(prefix="organiser-benchmark-") as folder:
            result["trials"].append(trial(Path(folder), args.files, args.mib))
    payload = json.dumps(result, indent=2)
    if args.output:
        args.output.write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)


if __name__ == "__main__":
    main()
