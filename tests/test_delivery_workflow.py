"""Desktop handoff workflow across inventories, background operations and restarts."""

from pathlib import Path
import time

import pytest

from file_organiser.handoff_sources import review_reason, choices
from file_organiser.project_api import ProjectController


@pytest.fixture
def controller(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(tmp_path / "state"))
    view = ProjectController()
    yield view
    if view.sample:
        view._sample_folder.cleanup()


def finish(view, action, success=True, **fields):
    task = view.post(dict(action=action, **fields))["task"]
    deadline = time.monotonic() + 15
    while task["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.01)
        task = view.get({})["task"]
    if success:
        assert task["status"] == "complete", task
        return task["result"]
    assert task["status"] == "error"
    return task["error"]


def test_pagination_literal_filters_warning_bulk_exclusions(controller, tmp_path):
    root = tmp_path / "Client"
    folder = root / "Final"
    folder.mkdir(parents=True)
    for i in range(55):
        (folder / f"{i:02d}.jpg").write_bytes(b"content")
    for name in ["Invoice.pdf", "a%_b.txt", "draft-2.png", "open.cmd"]:
        (root / name).write_bytes(b"test")
    store = controller.store
    project = store.register(root)["id"]
    assert controller.handoff_data({})["projects"][0]["reason"] == "No scan"
    scan = store.scan(project)["id"]
    data = controller.handoff_data(dict(project=project, scan=scan))
    assert data["total"] == 59 and len(data["rows"]) == 50
    assert data["folders"] == [
        {"name": "Final", "files": 55},
        {"name": ".", "files": 4},
    ]
    assert sum(r["files"] for r in data["categories"]) == 59
    page = choices(store, project, scan, folder="Final", offset=50)
    assert page["total"] == 55 and len(page["rows"]) == 5
    assert choices(store, project, scan, search="%_")["total"] == 1
    result = choices(store, project, scan, search="INVOICE", folder=".")
    assert result["rows"][0]["warning"] and not result["rows"][0]["blocked"]
    selectable = choices(store, project, scan, bulk=True)
    assert selectable["total"] == 59 and len(selectable["rows"]) == 56
    assert not any(r["blocked"] or r["warning"] for r in selectable["rows"])
    store.scan(project, subtree="Final")
    with pytest.raises(ValueError, match="full scan"):
        choices(store, project, scan)
    assert controller.handoff_data({})["projects"][0]["reason"] == "Subfolder refresh"


def test_review_and_recheck_relocated_package(controller, tmp_path):
    source, out = tmp_path / "Project", tmp_path / "out"
    (source / "Private").mkdir(parents=True)
    out.mkdir()
    (source / "Private" / "final.jpg").write_bytes(b"original")
    (source / "work.txt").write_bytes(b"omit")
    project = controller.store.register(source)["id"]
    scan = controller.store.scan(project)["id"]
    plan = finish(
        controller,
        "handoff-plan",
        project=project,
        scan=scan,
        destination=str(out),
        title="The final",
        layout="flat",
        paths=["Private/final.jpg"],
    )
    assert set(plan) == {"id", "kind", "files", "bytes", "status", "completed"}
    assert not list(out.iterdir())
    review = controller.handoff_data({"id": plan["id"]})
    assert review["entries"][0]["warning"]
    assert review["entries"][0]["path"] == "final.jpg"
    run = dict(run=plan["id"], plan_digest=review["plan_digest"])
    assert "approval" in finish(controller, "handoff-run", False, approve=1, **run)
    assert not list(out.iterdir())
    assert (
        finish(controller, "handoff-run", approve=True, **run)["status"] == "complete"
    )
    reopened = ProjectController()
    assert reopened.handoff_data({})["history"][0]["id"] == plan["id"]
    assert finish(reopened, "handoff-check", run=plan["id"])["status"] == "verified"
    package = Path(review["target"]).rename(tmp_path / "moved")
    options = dict(path=str(package), checksum=review["checksum"])
    assert finish(reopened, "handoff-check", **options)["matched"] == 1
    (package / "Files" / "final.jpg").write_bytes(b"modified")
    (package / "Start here.html").write_bytes(b"replacement")
    result = finish(reopened, "handoff-check", **options)
    assert result["status"] == "attention" and result["changed"] == 2
    assert {i["path"] for i in result["issues"]} == {
        "Files/final.jpg",
        "Start here.html",
    }
    assert (source / "Private" / "final.jpg").read_bytes() == b"original"


def test_sample_boundary_and_task_scoped_pause(controller, tmp_path):
    with pytest.raises(ValueError, match="sample"):
        controller.handoff_data({"sample": "1"})
    controller.post({"action": "studio-sample"})
    for fields in (
        {"destination": str(tmp_path)},
        {"path": str(tmp_path)},
        {"sample": 1},
    ):
        with pytest.raises(ValueError):
            controller.post({"action": "handoff-plan", "sample": True, **fields})
    assert "folder" in finish(controller, "handoff-check", False, sample=True)
    assert controller.handoff_data({}) == {"projects": [], "history": []}
    assert not any(controller._delivery_target.iterdir())
    with pytest.raises(ValueError, match="no longer active"):
        controller.post({"action": "pause", "task": "stale"})
    assert not controller.stop.is_set()


@pytest.mark.parametrize(
    "name",
    [
        "WIP/reel.mp4",
        "client/Invoice-5.pdf",
        "contract.txt",
        "sign.key",
        "launch.sh",
        "drafts/img.jpg",
        "Annual/Confidential_review.pdf",
    ],
)
def test_review_labels(name):
    assert review_reason(name)
    assert not review_reason("Final/Surf.mov")


@pytest.mark.parametrize("action", ["feedback-preview", "feedback-save"])
@pytest.mark.parametrize(
    "payload, reason",
    [
        (None, "1 MiB"),
        ({"file": "/local/reply.json"}, "1 MiB"),
        ("A" * (4 * ((1024**2 + 2) // 3) + 1), "1 MiB"),
        ("!invalid", "read that review"),
        ("é", "read that review"),
    ],
)
def test_inbox_rejects_invalid_transport(controller, action, payload, reason):
    with pytest.raises(ValueError, match=reason):
        controller.post(dict(action=action, payload=payload))
    assert not controller.handoff_data({"inbox": "1"})["responses"]
