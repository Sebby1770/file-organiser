"""Populate a temporary million-row index without creating one million files."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time

from benchmark_projects import ROOT, peak_rss
from file_organiser.projects import ProjectStore, now


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rows < 100:
        parser.error("Use at least 100 records")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "fixture"
        root.mkdir()
        store = ProjectStore(Path(tmp) / "local")
        project = store.register(root)["id"]
        started = time.perf_counter()
        with store.connect() as db:
            db.execute(
                "INSERT INTO scans VALUES (?,?,?,?,?)",
                (
                    "s",
                    project,
                    now(),
                    "complete",
                    json.dumps({"count": 0, "messages": []}),
                ),
            )
            db.executemany(
                "INSERT INTO files VALUES (?,?,?,?,?)",
                (
                    (
                        "s",
                        f"shoot-{i // 1000:04}/day-{i % 100:02}/take-{i:07}.mov",
                        1024,
                        json.dumps(
                            [1, i, 1024, 1700000000000000000, 1700000000000000000]
                        ),
                        "Videos",
                    )
                    for i in range(args.rows)
                ),
            )
            groups = [{"type": "Videos", "files": args.rows, "bytes": args.rows * 1024}]
            db.execute(
                "INSERT INTO scan_details VALUES (?,?,?,?,?)",
                ("s", str(root), "[1,1]", "", json.dumps(groups)),
            )
        setup = time.perf_counter() - started
        samples = []
        for index in range(30):
            i = index * args.rows // 30
            term = [
                f"take-{i:07}",
                f"day-{i % 100:02}/",
                "missing",
                f"shoot-{i // 1000:04}/",
                "mov",
            ][index % 5]
            started = time.perf_counter()
            result = store.files(project, term)
            elapsed = time.perf_counter() - started
            expected = [
                1,
                (args.rows + 99 - i % 100) // 100,
                0,
                min(1000, args.rows - (i // 1000) * 1000),
                args.rows,
            ][index % 5]
            if result["total"] != expected or len(result["rows"]) != min(100, expected):
                raise RuntimeError("Incorrect search results")
            samples.append(
                {"term": term, "total": expected, "ms": round(elapsed * 1000, 3)}
            )
        result = {
            "schema": "file-organiser.search-benchmark.v1",
            "commit": subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
            ).strip(),
            "core_modified": bool(
                subprocess.check_output(
                    [
                        "git",
                        "-C",
                        str(ROOT),
                        "status",
                        "--porcelain",
                        "--",
                        "file_organiser",
                    ]
                )
            ),
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "rows": args.rows,
            "method": "Generated metadata only. Warm database after insertion. 30 calls to ProjectStore.files, including exact counts and up to 100 records. Excludes GUI, network, filesystem traversal and content hashing.",
            "setup_s": round(setup, 3),
            "index_bytes": store.database.stat().st_size,
            "peak_process_rss_mib": peak_rss(),
            "p95_ms": sorted(sample["ms"] for sample in samples)[28],
            "samples": samples,
        }
        payload = json.dumps(result, indent=2)
        if args.output:
            args.output.write_text(payload + "\n", encoding="utf-8")
        else:
            print(payload)


if __name__ == "__main__":
    main()
