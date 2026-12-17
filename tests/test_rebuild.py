"""Recover a specific historical inventory across independent archive jobs."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

import pytest

from file_organiser.archives import ArchiveService
from file_organiser.coverage import Coverage
from file_organiser.project_cli import add_commands, run_command
from file_organiser.projects import ProjectStore
from file_organiser.rebuild import plan_rebuild


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(tmp_path / "local"))
    source, drive, out = [tmp_path / name for name in ("Studio", "Archive", "Rebuilt")]
    for folder in (source, drive, out):
        folder.mkdir()
    (source / "Design").mkdir()
    (source / "Design" / "first.txt").write_bytes(b"old")
    (source / "retired.mov").write_bytes(b"removed")
    (source / "notes.txt").write_bytes(b"unchanged")
    store = ProjectStore()
    archives = ArchiveService(store)
    project = store.register(source, "Sensitive project")["id"]
    first = store.scan(project)["id"]
    store.milestone(project, first, "Rough cut", "Private note")
    full = publish(archives, project, drive)
    (source / "retired.mov").unlink()
    (source / "Design" / "first.txt").write_bytes(b"revised design")
    (source / "100%_new.bin").write_bytes(b"")
    second = store.scan(project)["id"]
    store.milestone(project, second, "Delivery", "Private delivery")
    return store, archives, project, source, drive, out, first, second, full


def publish(archives, project, drive, **kwargs):
    plan = archives.plan(project, drive, **kwargs)
    return archives.run(plan["id"], approve=True)


def test_recorded_coverage_tracks_missing_and_overlapping_versions(sample):
    store, a, p, src, drive, out, first, second, full = sample
    coverage = Coverage(store, p, second)
    result = coverage.review()
    assert result["counts"] == {"missing": 2, "single": 1, "multiple": 0, "conflict": 0}
    assert result["sizes"]["missing"] == len(b"revised design")
    assert coverage.review("100%_", state="missing")["total"] == 1
    assert coverage.review("100%_", state="missing")["rows"][0]["size"] == 0
    assert coverage.review("notes", state="single")["rows"][0]["sources"] == [
        full["id"]
    ]
    with pytest.raises(ValueError, match="No recorded"):
        plan_rebuild(store, p, second, out)
    extra = publish(a, p, drive)
    report = Coverage(store, p, second).review(state="multiple")
    assert report["total"] == 1 and report["recorded_complete"]
    assert set(report["rows"][0]["sources"]) == {extra["id"], full["id"]}
    with pytest.raises(ValueError, match="no regular files"):
        a.plan(p, drive, gaps_only=True, expected_scan=second)
    assert not list(out.iterdir())


def test_changes_and_baseline_rebuild_both_versions_offline(sample, tmp_path):
    store, a, p, src, drive, out, first, second, full = sample
    delta = publish(a, p, drive, since=first)
    src.rename(tmp_path / "offline")
    plan = plan_rebuild(store, p, second, out)
    assert plan["kind"] == "rebuild" and plan["files"] == 3
    assert not list(out.iterdir())
    assert set(json.loads(plan["policy"])["sources"]) == {full["id"], delta["id"]}
    assert {r["path"]: r["archive"] for r in a.review(plan["id"])["rows"]} == {
        "100%_new.bin": delta["id"],
        "Design/first.txt": delta["id"],
        "notes.txt": full["id"],
    }
    with pytest.raises(ValueError, match="explicitly approve"):
        a.run(plan["id"])
    with pytest.raises(ValueError, match="differs"):
        a.run(plan["id"], approve=True, expected_digest="bad")
    assert not list(out.iterdir())
    complete = a.run(plan["id"], approve=True, expected_digest=plan["plan_digest"])
    root = Path(complete["target"])
    assert (
        complete["verified"]
        and (root / "Design" / "first.txt").read_bytes() == b"revised design"
    )
    assert (root / "notes.txt").read_bytes() == b"unchanged"
    assert (
        not (root / "retired.mov").exists()
        and (root / "100%_new.bin").read_bytes() == b""
    )
    assert a.verify(plan["id"])["verified"]
    report = a.receipt(plan["id"], include_label=False)
    assert "Source archives" in report and "selected scan" in report
    for private in (
        "notes.txt",
        "Sensitive project",
        str(drive),
        "Private delivery",
        delta["id"],
    ):
        assert private not in report
    earlier = plan_rebuild(store, p, first, out)
    older = Path(a.run(earlier["id"], approve=True)["target"])
    assert (older / "retired.mov").read_bytes() == b"removed"
    assert (older / "Design" / "first.txt").read_bytes() == b"old"
    assert not (older / "100%_new.bin").exists()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(a.manifest(plan["id"])), encoding="utf-8")
    recovered = ArchiveService(ProjectStore(tmp_path / "fresh"))
    assert recovered.import_archive(manifest, root)["verified"]


def test_only_latest_full_inventory_can_fill_gaps(sample):
    store, a, p, src, drive, out, first, second, full = sample
    with pytest.raises(ValueError, match="inventory changed"):
        a.plan(p, drive, gaps_only=True, expected_scan=first)
    with pytest.raises(ValueError, match="without other filters"):
        a.plan(p, drive, gaps_only=True, expected_scan=second, exclude=["*"])
    gaps = publish(a, p, drive, gaps_only=True, expected_scan=second)
    assert gaps["files"] == 2 and "partial archive" in a.receipt(gaps["id"])
    assert a.review(gaps["id"], excluded=True)["rows"] == [
        {"path": "notes.txt", "reason": "Matching archive already recorded"}
    ]
    assert Coverage(store, p, second).review()["recorded_complete"]
    assert plan_rebuild(store, p, second, out)["files"] == 3


def test_fallback_restarts_without_the_damaged_archive(sample):
    store, a, p, src, drive, out, first, second, full = sample
    backup = publish(a, p, drive)
    broken = publish(a, p, drive)
    (Path(broken["target"]) / "notes.txt").write_bytes(b"corrupted")
    plan = plan_rebuild(store, p, second, out)
    policy = json.loads(plan["policy"])
    assert policy["skipped"] == [broken["id"]]
    assert list(policy["sources"]) == [backup["id"]]
    assert (
        a.job(broken["id"])["status"] == "attention"
        and not a.job(broken["id"])["verified"]
    )
    assert all(r["archive"] == backup["id"] for r in a.review(plan["id"])["rows"])
    assert a.run(plan["id"], approve=True)["verified"]


def test_missing_drive_without_replacement_and_ownership_change_block(sample):
    store, a, p, src, drive, out, first, second, full = sample
    partial = publish(a, p, drive, since=first)
    marker = Path(partial["target"]) / ".file-organiser-owner"
    marker.write_text("0" * 32)
    with pytest.raises(ValueError, match="No readable"):
        plan_rebuild(store, p, second, out)
    assert not list(out.iterdir())
    marker.write_text(partial["id"])
    job = plan_rebuild(store, p, second, out)
    marker.write_text("0" * 32)
    with pytest.raises(ValueError, match="ownership"):
        a.run(job["id"], approve=True)
    assert not list(out.iterdir())
    assert not a.job(job["id"])["verified"]


def test_missing_file_in_online_archive_needs_attention_and_can_be_replaced(sample):
    store, a, p, src, drive, out, first, second, full = sample
    partial = publish(a, p, drive, since=first)
    (Path(partial["target"]) / "Design" / "first.txt").unlink()
    with pytest.raises(ValueError, match="No recorded|No readable"):
        plan_rebuild(store, p, second, out)
    assert not list(out.iterdir())
    assert a.job(partial["id"])["status"] == "attention"
    assert Coverage(store, p, second).review()["counts"]["missing"] == 2
    replacement = publish(a, p, drive, gaps_only=True, expected_scan=second)
    rebuilt = plan_rebuild(store, p, second, out)
    assert set(json.loads(rebuilt["policy"])["sources"]) == {
        full["id"],
        replacement["id"],
    }
    assert a.run(rebuilt["id"], approve=True)["verified"]


def test_offline_drive_can_be_reconnected_without_losing_coverage(sample):
    store, a, p, src, drive, out, first, second, full = sample
    offline = drive.rename(drive.with_name("Unplugged"))
    with pytest.raises(ValueError, match="No readable"):
        plan_rebuild(store, p, first, out)
    assert not list(out.iterdir())
    assert a.job(full["id"])["verified"]
    offline.rename(drive)
    assert plan_rebuild(store, p, first, out)["files"] == 3


def test_approved_rebuild_cannot_silently_substitute_new_source(sample):
    store, a, p, src, drive, out, first, second, full = sample
    current = publish(a, p, drive)
    plan = plan_rebuild(store, p, second, out)
    publish(a, p, drive)
    (Path(current["target"]) / "notes.txt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        a.run(plan["id"], approve=True)
    assert not a.job(plan["id"])["verified"]
    assert not (Path(plan["target"]) / "notes.txt").exists()


def test_conflicting_digests_and_altered_plans_fail_closed(sample):
    store, a, p, src, drive, out, first, second, full = sample
    other = publish(a, p, drive)
    store.execute(
        "UPDATE operations SET digest=? WHERE job=? AND path='notes.txt'",
        ("a" * 64, other["id"]),
    )
    assert Coverage(store, p, second).review()["counts"]["conflict"] == 1
    with pytest.raises(ValueError, match="Conflicting|No readable"):
        plan_rebuild(store, p, second, out)
    with pytest.raises(ValueError, match="Conflicting"):
        a.plan(p, drive, gaps_only=True, expected_scan=second)
    assert not list(out.iterdir())


def test_reject_unrelated_scan_partial_scope_and_overlapping_destinations(
    sample, tmp_path
):
    store, a, p, src, drive, out, first, second, full = sample
    other = store.register(out)["id"]
    with pytest.raises(ValueError, match="complete scan"):
        Coverage(store, other, first)
    scope = store.scan(p, subtree="Design")
    with pytest.raises(ValueError, match="complete scan"):
        plan_rebuild(store, p, scope["id"], out)
    for dest in (src, src / "Design", store.directory, Path(full["target"]), tmp_path):
        with pytest.raises(ValueError, match="separate|outside"):
            plan_rebuild(store, p, first, dest)
    assert not list(out.iterdir())


def test_cancellation_does_not_invalidate_sources(sample):
    store, a, p, src, drive, out, first, second, full = sample
    with pytest.raises(InterruptedError):
        plan_rebuild(store, p, first, out, cancelled=lambda: True)
    assert a.job(full["id"])["verified"] and not list(out.iterdir())


def test_rebuild_process_exit_reconciles_and_resumes(sample):
    store, a, p, src, drive, out, first, second, full = sample
    publish(a, p, drive, since=first)
    plan = plan_rebuild(store, p, second, out)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os, sys
from file_organiser.archives import ArchiveService
def stop(stage, path):
    if stage=='published': os._exit(84)
ArchiveService().run(sys.argv[1],approve=True,checkpoint=stop)
""",
            plan["id"],
        ],
        cwd=Path(__file__).resolve().parents[1],
        timeout=40,
    )
    assert result.returncode == 84
    assert not a.job(plan["id"])["verified"]
    resumed = ArchiveService(ProjectStore()).run(plan["id"])
    assert resumed["completed"] == 3 and resumed["verified"]


def test_paginated_inventory_and_cli(sample, capsys):
    store, a, p, src, drive, out, first, second, full = sample
    for n in range(105):
        (src / f"item_{n}.txt").write_bytes(b"x")
    latest = store.scan(p)["id"]
    parser = argparse.ArgumentParser()
    add_commands(parser.add_subparsers())

    def cli(*args):
        run_command(parser.parse_args(["project", *args]))
        return json.loads(capsys.readouterr().out)

    result = cli(
        "coverage",
        p,
        latest,
        "--state",
        "missing",
        "--offset",
        "100",
        "--search",
        "item_",
    )
    assert result["total"] == 105 and len(result["rows"]) == 5
    assert result["counts"]["missing"] == 107
    gap = cli("fill-gaps", p, latest, str(drive))
    a.run(gap["id"], approve=True)
    assert cli("rebuild-plan", p, latest, str(out))["files"] == 108


def test_rebuild_refuses_unexpected_target_contents(sample):
    store, a, p, src, drive, out, first, second, full = sample
    plan = plan_rebuild(store, p, first, out)
    root = Path(plan["target"])
    root.mkdir()
    sentinel = root / "notes.txt"
    sentinel.write_bytes(b"keep mine")
    with pytest.raises(ValueError, match="unrecognized data"):
        a.run(plan["id"], approve=True)
    assert list(root.iterdir()) == [sentinel] and sentinel.read_bytes() == b"keep mine"
    assert not a.job(plan["id"])["verified"]


def test_changed_provider_plan_blocks_execution_before_any_copy(sample):
    store, a, p, src, drive, out, first, second, full = sample
    plan = plan_rebuild(store, p, first, out)
    store.execute("UPDATE jobs SET policy='{}' WHERE id=?", (full["id"],))
    with pytest.raises(ValueError, match="selected archive changed"):
        a.run(plan["id"], approve=True)
    assert not list(out.iterdir())


def test_missing_preferred_drive_falls_back_to_another_location(sample, tmp_path):
    store, a, p, src, drive, out, first, second, full = sample
    older = publish(a, p, drive)
    alternate = tmp_path / "Second drive"
    alternate.mkdir()
    newer = publish(a, p, alternate)
    alternate.rename(tmp_path / "Disconnected")
    plan = plan_rebuild(store, p, second, out)
    policy = json.loads(plan["policy"])
    assert policy["skipped"] == [newer["id"]]
    assert list(policy["sources"]) == [older["id"]]
    assert a.job(newer["id"])["verified"]
    assert a.run(plan["id"], approve=True)["verified"]
