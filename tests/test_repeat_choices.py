"""Repeat only safe prior paths against a current full inventory."""

from pathlib import Path

import pytest

from file_organiser import handoffs
from file_organiser.handoff_sources import repeat_choices
from file_organiser.handoffs import HandoffService
from file_organiser.projects import ProjectStore


@pytest.fixture
def delivered(tmp_path):
    root = tmp_path / "source"
    destination = tmp_path / "drop"
    destination.mkdir()
    paths = [
        "prints/cover.jpg",
        "cut.mov",
        "older.pdf",
        "private/invoice.pdf",
        "draft.pdf",
        "run.js",
    ]
    for path in [*paths, "other.txt"]:
        file = root / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(b"v1")
    store = ProjectStore(tmp_path / "state")
    project = store.register(root)["id"]
    scan = store.scan(project)["id"]
    sender = HandoffService(store)
    plan = sender.prepare(
        project, scan, destination, paths, "First proofs", layout="flat"
    )
    sender.run(plan["id"], plan["plan_digest"], approve=True)
    return store, root, project, plan


def test_repeat_matches_only_explicit_original_paths_in_latest_inventory(
    delivered, tmp_path, monkeypatch
):
    store, root, project, plan = delivered
    (root / "prints/cover.jpg").write_bytes(b"v2 updated")
    (root / "older.pdf").rename(root / "newer.pdf")
    (root / "cover.jpg").write_bytes(b"new file matching the flat output path")
    scan = store.scan(project)["id"]
    other = tmp_path / "other"
    other.mkdir()
    (other / "older.pdf").write_bytes(b"wrong project")
    store.scan(store.register(other)["id"])
    # No access to either source or destination is needed to review saved paths.
    root.rename(tmp_path / "offline")
    Path(plan["target"]).rename(tmp_path / "delivered")
    original = handoffs.source_path_error
    monkeypatch.setattr(
        handoffs,
        "source_path_error",
        lambda path: "Blocked by new rule" if path == "cut.mov" else original(path),
    )
    repeat = repeat_choices(store, plan["id"])
    assert repeat["project"] == project and repeat["scan"] == scan
    category = store.query(
        "SELECT category FROM files WHERE scan=? AND path='prints/cover.jpg'", (scan,)
    )[0]["category"]
    assert repeat["rows"] == [
        {
            "path": "prints/cover.jpg",
            "category": category,
            "size": 10,
            "warning": "",
            "blocked": "",
        }
    ]
    assert {r["path"]: r["reason"] for r in repeat["skipped"]} == {
        "cut.mov": "Blocked by new rule",
        "older.pdf": "Missing or moved since delivery",
        "draft.pdf": "May be a working file",
        "private/invoice.pdf": "May contain private information",
        "run.js": "May run code when opened",
    }
    assert len(HandoffService(store).history()) == 1


def test_repeat_only_accepts_completed_delivery(delivered):
    store, _, project, delivery = delivered
    preview = HandoffService(store).prepare(
        project, delivery["scan"], delivery["destination"], ["other.txt"], "Unapproved"
    )
    with pytest.raises(ValueError, match="completed"):
        repeat_choices(store, preview["id"])
    assert repeat_choices(store, delivery["id"])["scan"] == delivery["scan"]


@pytest.mark.parametrize("newer", ["interrupted", "subfolder"])
def test_repeat_cannot_fall_back_to_an_older_full_scan(delivered, newer):
    store, _, project, delivery = delivered
    if newer == "interrupted":
        with pytest.raises(InterruptedError):
            store.scan(project, cancelled=lambda: True)
    else:
        store.scan(project, subtree="prints")
    with pytest.raises(ValueError, match="full scan"):
        repeat_choices(store, delivery["id"])


@pytest.mark.parametrize("repoint", [True, False])
def test_previously_delivered_names_in_a_replacement_project_are_not_selected(
    delivered, tmp_path, repoint
):
    store, root, project, plan = delivered
    if repoint:
        root = tmp_path / "replacement"
    else:
        root.rename(tmp_path / "retired")
    root.mkdir()
    (root / "cut.mov").write_bytes(b"unrelated")
    if repoint:
        store.update_project(project, "Replacement", root)
    store.scan(project)
    with pytest.raises(ValueError, match="folder changed"):
        repeat_choices(store, plan["id"])
