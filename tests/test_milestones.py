"""Milestone review, changes-only planning and explicit restore scope."""

import argparse
import json
from pathlib import Path

import pytest

from file_organiser.archives import ArchiveService
from file_organiser.project_api import ProjectController
from file_organiser.project_cli import add_commands, run_command
from file_organiser.projects import ProjectStore


@pytest.fixture
def studio(tmp_path, monkeypatch):
    source = tmp_path / "images"
    drive = tmp_path / "drive"
    source.mkdir()
    drive.mkdir()
    (source / "base.txt").write_bytes(b"original")
    (source / "unchanged.mov").write_bytes(b"footage")
    (source / "discard.txt").write_bytes(b"discard")
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(tmp_path / "local"))
    store = ProjectStore()
    project = store.register(source, "Our studio")["id"]
    first = store.scan(project)["id"]
    store.milestone(project, first, "First edit", "Client reference")
    (source / "base.txt").write_bytes(b"version two")
    (source / "100%_new.txt").write_bytes(b"")
    (source / "discard.txt").unlink()
    second = store.scan(project)["id"]
    return store, project, source, drive, first, second


def test_compare_sizes_across_nonadjacent_scans(studio):
    store, project, source, _, first, second = studio
    (source / "final.txt").write_bytes(b"final")
    last = store.scan(project)["id"]
    changes = store.changes(project, first, last)
    assert changes["counts"] == {"added": 2, "removed": 1, "metadata changed": 1}
    assert changes["net_bytes"] == 1
    assert changes["copy_bytes"] == 16
    assert changes["total"] == 4 and changes["full_pair"]
    assert store.changes(project)["since"] == second
    assert store.changes(project, until=second)["total"] == 3
    added = store.changes(project, first, second, search="%_NEW")
    assert added["rows"] == [
        {
            "path": "100%_new.txt",
            "change": "added",
            "before_size": None,
            "after_size": 0,
        }
    ]
    removed = store.changes(project, first, kind="removed")
    assert removed["rows"][0]["after_size"] is None
    assert removed["total"] == 1
    changes["counts"]["added"] = 999
    changes["rows"][0]["path"] = "mutated"
    fresh = store.changes(project, first, last)
    assert fresh["counts"]["added"] == 2
    assert fresh["rows"][0]["path"] == "100%_new.txt"


def test_pagination_keeps_full_totals_and_order(studio):
    store, project, source, _, first, _ = studio
    for n in range(218):
        (source / f"sample{n:03}.bin").write_bytes(b"abc")
    store.scan(project)
    pages = [
        store.changes(project, first, kind="added", search="sample", offset=i)
        for i in (0, 100, 200, 300)
    ]
    assert [p["more"] for p in pages] == [True, True, False, False]
    assert all(p["total"] == 218 and p["copy_bytes"] == 654 for p in pages)
    assert [r["path"] for p in pages for r in p["rows"]] == [
        f"sample{n:03}.bin" for n in range(218)
    ]


def test_comparison_rejects_wrong_project_reversed_or_incomplete_scans(studio):
    store, project, _, drive, first, second = studio
    other = store.register(drive)["id"]
    foreign = store.scan(other)["id"]
    store.execute("UPDATE scans SET status='interrupted' WHERE id=?", (first,))
    for invalid in (foreign, first, "", "unknown"):
        with pytest.raises(ValueError, match="completed scan"):
            store.changes(project, invalid, second)
    with pytest.raises(ValueError, match="earlier"):
        store.changes(project, second, second)
    third = store.scan(project)["id"]
    with pytest.raises(ValueError, match="earlier"):
        store.changes(project, third, second)
    with pytest.raises(ValueError, match="completed scan"):
        store.changes(project, second, foreign)
    with pytest.raises(ValueError, match="Choose added"):
        store.changes(project, kind="unknown")
    with pytest.raises(ValueError, match="completed scan"):
        ArchiveService(store).plan(project, drive, since=foreign)


def test_changes_only_verified_restore_and_manifest_roundtrip(studio, tmp_path):
    store, project, source, drive, first, second = studio
    archive = ArchiveService(store)
    plan = archive.plan(project, drive, since=first, expected_scan=second)
    policy = json.loads(plan["policy"])
    assert policy["since"] == first and policy["scan"] == second
    assert plan["files"] == 2 and plan["bytes"] == 11
    assert archive.review(plan["id"], excluded=True)["rows"] == [
        {"path": "unchanged.mov", "reason": "Same metadata as baseline scan"}
    ]
    job = archive.run(plan["id"], approve=True, expected_digest=plan["plan_digest"])
    target = Path(job["target"])
    assert job["verified"] and (target / "base.txt").read_bytes() == b"version two"
    assert (target / "100%_new.txt").is_file()
    assert not (target / "unchanged.mov").exists()
    assert not (target / "discard.txt").exists()
    assert (source / "unchanged.mov").read_bytes() == b"footage"
    report = archive.receipt(job["id"], include_label=False)
    assert (
        "partial archive" in report
        and "Client reference" not in report
        and "base.txt" not in report
    )
    manifest = tmp_path / "private.json"
    manifest.write_text(json.dumps(archive.manifest(job["id"])), encoding="utf-8")
    fresh = ArchiveService(ProjectStore(tmp_path / "new"))
    reopened = fresh.import_archive(manifest, target)
    assert "partial archive" in fresh.receipt(reopened["id"])
    dest = tmp_path / "retrieve"
    dest.mkdir()
    restore = fresh.plan(
        reopened["project"], dest, parent=reopened["id"], paths=["base.txt"]
    )
    restored = fresh.run(restore["id"], approve=True)
    assert restored["files"] == 1 and restored["verified"]
    assert (Path(restored["target"]) / "base.txt").read_bytes() == b"version two"


def test_reference_scope_is_bound_and_rechecked(studio):
    store, project, _, drive, first, second = studio
    archive = ArchiveService(store)
    planned = archive.plan(project, drive, since=first, exclude=["100*"])
    assert planned["files"] == 1
    assert archive.review(planned["id"], excluded=True)["total"] == 2
    tampered = json.loads(planned["policy"])
    tampered.pop("since")
    store.execute(
        "UPDATE jobs SET policy=? WHERE id=?", (json.dumps(tampered), planned["id"])
    )
    with pytest.raises(ValueError, match="integrity"):
        archive.run(planned["id"], approve=True)
    another = archive.plan(project, drive, since=first)
    store.scan(project)
    with pytest.raises(ValueError, match="updated"):
        archive.run(another["id"], approve=True)
    with pytest.raises(ValueError, match="inventory changed"):
        archive.plan(project, drive, since=first, expected_scan=second)
    assert not list(drive.iterdir())


def test_changed_roots_partial_and_subfolder_baselines_cannot_authorize_copy(
    studio, tmp_path
):
    store, project, source, drive, first, second = studio
    archive = ArchiveService(store)
    (source / "folder").mkdir()
    sub = store.scan(project, subtree="folder")["id"]
    store.scan(project)
    store.execute("UPDATE scans SET status='partial' WHERE id=?", (second,))
    for baseline in (sub, second):
        assert not store.changes(project, baseline)["full_pair"]
        with pytest.raises(ValueError, match="complete full scans"):
            archive.plan(project, drive, since=baseline)
    moved = tmp_path / "another"
    moved.mkdir()
    store.update_project(project, "New folder", moved)
    store.scan(project)
    assert not store.changes(project, first)["full_pair"]
    with pytest.raises(ValueError, match="same location"):
        archive.plan(project, drive, since=first)


def test_no_changes_never_falls_back_to_full_copy(studio):
    store, project, _, drive, _, second = studio
    store.scan(project)
    with pytest.raises(ValueError, match="no regular files"):
        ArchiveService(store).plan(project, drive, since=second)
    assert not list(drive.iterdir())


def test_desktop_requires_explicit_restore_and_reviewed_digest(studio):
    controller = ProjectController()
    for bad in [
        {},
        {"paths": []},
        {"paths": None},
        {"paths": ["a"], "all_files": True},
        {"all_files": "true"},
    ]:
        with pytest.raises(ValueError, match="Select files|Choose selected"):
            controller.post({"action": "restore", **bad})
    with pytest.raises(ValueError, match="fingerprint"):
        controller.post({"action": "run", "approve": True})
    with pytest.raises(ValueError, match="since must be text"):
        controller.post({"action": "plan", "since": 1})


def test_cli_review_and_plan(studio, capsys):
    _, project, _, drive, first, second = studio
    parser = argparse.ArgumentParser()
    add_commands(parser.add_subparsers())
    args = parser.parse_args(
        [
            "project",
            "changes",
            project,
            "--since",
            first,
            "--until",
            second,
            "--kind",
            "changed",
        ]
    )
    assert run_command(args) == 0
    assert json.loads(capsys.readouterr().out)["rows"][0]["path"] == "base.txt"
    args = parser.parse_args(["project", "plan", project, str(drive), "--since", first])
    assert run_command(args) == 0
    assert json.loads(capsys.readouterr().out)["files"] == 2


def test_named_milestones_survive_recent_activity_limit(studio):
    store, project, _, _, first, second = studio
    with store.connect() as db:
        db.executemany(
            "INSERT INTO scans(id,project,created,status) VALUES(?,?,?,?)",
            [(str(i), project, "9999", "interrupted") for i in range(110)],
        )
    timeline = store.timeline(project)
    assert {first, second}.issubset({row["id"] for row in timeline})
    assert store.changes(project)["since"] == first
