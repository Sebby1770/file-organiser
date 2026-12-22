"""Generate the public simulator fixture only from a fresh synthetic library."""

from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from file_organiser.studio import Studio
from file_organiser.studio_sample import create_demo


def example():
    with TemporaryDirectory() as tmp:
        store, *_ = create_demo(Path(tmp) / "Studio")
        studio = Studio(store)
        view = studio.overview()
        sites = sorted(Path(s["folder"]).name for s in view["locations"])
        projects = []
        for project in view["projects"]:
            files = []
            if not project["reason"]:
                for item in studio.search(project=project["id"])["rows"]:
                    if item["current_size"] is None:
                        continue
                    versions = studio.versions(project["id"], item["path"])["versions"]
                    # Each revision of a given sample file has a distinct size.
                    current = [v for v in versions if v["size"] == item["current_size"]]
                    assert len(current) <= 1
                    locations = sorted(
                        sites.index(Path(c["destination"]).parent.name)
                        for v in current
                        for c in v["copies"]
                    )
                    files.append(
                        [Path(item["path"]).as_posix(), locations, item["current_size"]]
                    )
            projects.append({"name": project["label"], "files": sorted(files)})
        return {"sites": sites, "projects": projects}


if __name__ == "__main__":
    (ROOT / "docs/studio.json").write_text(
        json.dumps(example(), indent=2) + "\n", encoding="utf-8"
    )
