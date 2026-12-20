"""Exercise the studio library against real checksums in a fresh sample folder."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from file_organiser.studio_sample import create_demo
from file_organiser.checks import ArchiveChecks
from file_organiser.studio import Studio, studio_report


def exercise(folder):
    store, first, latest, key = create_demo(folder)
    studio = Studio(store)
    view = studio.overview()
    if view["totals"]["projects"] != 6 or view["totals"]["missing"] != 6:
        raise RuntimeError("Coverage mismatch")
    location = next(
        l["id"] for l in view["locations"] if l["folder"] == first["destination"]
    )
    study = studio.overview(location)
    if len(studio.search(state="lost", without=location)["rows"]) != 10:
        raise RuntimeError("File-level impact differs from the sample")
    if not study["totals"]["lost"]:
        raise RuntimeError("Expected an impact from losing this location")
    entries = studio.versions(key, "Delivery/Trailer.mov")["versions"]
    if len(entries) != 2 or entries[-1]["copies"][0]["id"] != first["id"]:
        raise RuntimeError("Missing historical version")
    checks = ArchiveChecks(store)
    run = checks.create(
        [{"job": j["id"], "plan_digest": j["plan_digest"]} for j in (first, latest)]
    )
    if checks.run(run)["status"] != "complete":
        raise RuntimeError("Verification failed")
    (folder / "Studio report.html").write_text(
        studio_report(studio.overview()), encoding="utf-8"
    )
    print(
        "Studio demonstration passed with six projects, a simulated outage, two archived cuts and a verification batch."
    )
    return store


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    store = exercise(args.directory.expanduser().resolve())
    if args.serve:
        os.environ["FILE_ORGANISER_DATA_DIR"] = str(store.directory)
        from file_organiser.app_server import serve_app

        serve_app(port=args.port, open_browser=not args.no_browser)
