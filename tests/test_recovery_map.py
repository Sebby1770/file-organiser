"""Portable recovery with an empty database, relocated drives and a missing source."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from file_organiser.archives import ArchiveService
from file_organiser.project_cli import add_commands, run_command
from file_organiser.projects import ProjectStore
from file_organiser.recovery_map import RecoveryMap, export_map


@pytest.fixture
def portable(tmp_path):
    home, media, extra, out = (
        tmp_path / item for item in ("original", "camera", "edits", "output")
    )
    for folder in (home, media, extra, out):
        folder.mkdir()
    (home / "reels").mkdir()
    (home / "reels" / "first.mov").write_bytes(b"cut one")
    (home / "still.jpg").write_bytes(b"same")
    (home / "unused").touch()
    old = ProjectStore(tmp_path / "old")
    project = old.register(home, "Private campaign")["id"]
    earlier = old.scan(project)["id"]
    service = ArchiveService(old)

    def copy(drive, **options):
        draft = service.plan(project, drive, **options)
        return service.run(draft["id"], approve=True)

    original = copy(media)
    (home / "reels" / "first.mov").write_bytes(b"final edit")
    (home / "unused").unlink()
    (home / "empty").touch()
    final = old.scan(project)["id"]
    old.milestone(project, final, "Private name", "client secret")
    with pytest.raises(ValueError, match="missing"):
        export_map(old, project, final)
    delta = copy(extra, since=earlier)
    duplicate = copy(media, categories=None, exclude=["reels/*", "empty"])
    private = tmp_path / "delivery.json"
    home.rename(tmp_path / "gone")
    private.write_bytes(export_map(old, project, final))
    media = media.rename(tmp_path / "new location")
    edit = Path(delta["target"]).rename(extra / "renamed")
    fresh = ProjectStore(tmp_path / "fresh")
    return (
        private,
        [media, edit],
        out,
        fresh,
        original["id"],
        delta["id"],
        duplicate["id"],
    )


def test_portable_recovery_on_clean_machine(portable):
    private, roots, out, new, first, delta, duplicate = portable
    raw = private.read_text()
    assert all(
        x not in raw
        for x in (
            "client secret",
            "Private",
            str(out.parent),
            "unused",
            "fingerprint",
            "destination",
        )
    )
    assert not new.projects()
    view = RecoveryMap(private, roots)
    before = view.inspect()
    assert before["matched"] == before["files"] == 3 and before["redundant"] == 1
    assert sum(s["unique"] for s in before["archives"]) == 2
    check = view.check()
    assert check["report"]["checked_copies"] == 4
    assert len(check["suggested"]) == 2 and delta in check["suggested"]
    excluded = {first, delta, duplicate} - set(check["suggested"])
    assert (
        RecoveryMap(private, roots, omit=list(excluded)).check()["report"][
            "recoverable"
        ]
        == 3
    )
    assert check["report"]["recoverable"] == 3 and not check["issues"]
    assert first not in json.dumps(check["report"]) and "first.mov" not in json.dumps(
        check["report"]
    )
    assert not new.projects() and not list(out.iterdir())
    plan = view.plan(new, out)
    assert plan["files"] == 3 and not list(out.iterdir())
    a = ArchiveService(new)
    with pytest.raises(ValueError, match="explicitly approve"):
        a.run(plan["id"])
    assert not list(out.iterdir())
    private.unlink()
    job = a.run(plan["id"], approve=True, expected_digest=plan["plan_digest"])
    assert job["verified"] and a.verify(job["id"])["verified"]
    target = Path(job["target"])
    assert Path(new.project(job["project"])["root"]) == target
    assert (target / "reels" / "first.mov").read_bytes() == b"final edit"
    assert (target / "still.jpg").read_bytes() == b"same" and (
        target / "empty"
    ).is_file()
    assert not (target / "unused").exists()
    assert "first.mov" not in a.receipt(job["id"], include_label=False)


def test_disconnected_drive_and_explicit_partial_recovery(portable):
    private, roots, out, new, first, delta, duplicate = portable
    view = RecoveryMap(private, roots, omit=[delta])
    assert view.inspect()["matched"] == 1
    assert view.check()["report"]["recoverable"] == 1
    with pytest.raises(ValueError, match="Full recovery blocked"):
        view.plan(new, out)
    assert not new.projects() and not list(out.iterdir())
    plan = view.plan(new, out, allow_partial=True)
    service = ArchiveService(new)
    assert (
        plan["files"] == 1 and service.review(plan["id"], excluded=True)["total"] == 2
    )
    result = service.run(plan["id"], approve=True)
    assert result["verified"] and "Partial recovery" in service.receipt(result["id"])
    assert "All recorded regular" not in service.receipt(result["id"])
    manifest = out / "manifest.json"
    manifest.write_text(json.dumps(service.manifest(result["id"])), encoding="utf-8")
    reopened = service.import_archive(manifest, result["target"])
    assert "Partial recovery" in service.receipt(reopened["id"])


def test_one_corrupt_copy_uses_alternate_file(portable):
    private, roots, out, new, first, delta, duplicate = portable
    bad, good = sorted([first, duplicate])
    (roots[0] / ("FileOrganiser-" + bad) / "still.jpg").write_bytes(b"oops")
    recovery = RecoveryMap(private, roots)
    result = recovery.check()
    assert result["report"]["failed_copies"] == 1
    assert set(result["suggested"]) == {good, delta}
    assert result["report"]["recoverable"] == 3
    assert result["issues"] == [
        {"path": "still.jpg", "failed": [bad], "recoverable": True}
    ]
    plan = recovery.plan(new, out)
    service = ArchiveService(new)
    assert service.review(plan["id"], "still")["rows"][0]["archive"] == good
    assert service.run(plan["id"], approve=True)["verified"]


def test_wrong_marker_changed_source_and_invalid_destination(portable):
    private, roots, out, new, first, delta, duplicate = portable
    recovery = RecoveryMap(private, roots)
    for target in (new.directory, roots[1], roots[1] / "reels"):
        with pytest.raises(ValueError, match="separate"):
            recovery.plan(new, target)
    plan = recovery.plan(new, out)
    marker = roots[1] / ".file-organiser-owner"
    marker.write_text("0" * 32)
    assert RecoveryMap(private, roots).inspect()["matched"] == 1
    with pytest.raises(ValueError, match="ownership"):
        ArchiveService(new).run(plan["id"], approve=True)
    assert not list(out.iterdir())
    marker.write_text(delta)
    (roots[1] / "reels" / "first.mov").write_bytes(b"not the original")
    with pytest.raises(ValueError, match="changed"):
        ArchiveService(new).run(plan["id"])
    assert not (Path(plan["target"]) / "reels" / "first.mov").exists()


def test_map_integrity_selection_and_cancellation(portable):
    private, roots, out, new, first, delta, duplicate = portable
    recovery = RecoveryMap(private, roots)
    with pytest.raises(ValueError, match="changed"):
        RecoveryMap(private, roots, expected="0" * 64)
    with pytest.raises(ValueError, match="Unknown archive"):
        RecoveryMap(private, roots, omit=["unknown"])
    with pytest.raises(InterruptedError):
        recovery.plan(new, out, cancelled=lambda: True)
    with pytest.raises(InterruptedError):
        recovery.check(cancelled=lambda: True)
    assert not list(out.iterdir()) and not new.projects()
    private.write_text(private.read_text().replace("still.jpg", "wrong.jpg"))
    with pytest.raises(ValueError, match="checksum"):
        RecoveryMap(private, roots)


@pytest.mark.parametrize(
    "path",
    [
        "../escape",
        "/outside",
        "a//b",
        "a/./b",
        "x\\y",
        "X:foo",
        "name:stream",
        "a/CON.txt",
        "a. ",
        ".file-organiser-owner",
        ".File-Organiser-Staging/data",
        "still.JPG",
        "reels",
    ],
)
def test_invalid_paths_even_with_recomputed_checksum(tmp_path, path):
    data = {
        "schema": "file-organiser.recovery-map.v1",
        "scan": "a" * 32,
        "observed": "2026-01-01T00:00:00+00:00",
        "files": [
            {"path": name, "size": 1, "digest": "0" * 64, "archives": ["b" * 32]}
            for name in ["still.jpg", "reels/one", path]
        ],
    }
    data["checksum"] = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    private = tmp_path / "bad.json"
    private.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="path|folder"):
        RecoveryMap(private)


def test_duplicate_owner_and_symlink_rejected(portable, tmp_path):
    private, roots, out, new, first, delta, duplicate = portable
    clone = tmp_path / "copy"
    shutil.copytree(roots[1], clone)
    with pytest.raises(ValueError, match="same archive"):
        RecoveryMap(private, [*roots, clone])
    content = roots[1] / "reels" / "first.mov"
    content.unlink()
    try:
        content.symlink_to(clone / "reels" / "first.mov")
    except OSError:
        pytest.skip("Symlinks unavailable")
    view = RecoveryMap(private, roots)
    assert view.check()["report"]["failed_copies"] == 1
    with pytest.raises(ValueError, match="blocked"):
        view.plan(new, out)


def test_cli_and_restart_with_no_map_after_approval(
    portable, tmp_path, capsys, monkeypatch
):
    private, roots, out, new, first, delta, duplicate = portable
    old = ProjectStore(tmp_path / "old")
    project = old.projects()[0]["id"]
    scan = old.latest_scan(project)["id"]
    parser = argparse.ArgumentParser()
    add_commands(parser.add_subparsers())

    def cli(db, *args):
        run_command(
            parser.parse_args(["project", "--data-dir", str(db.directory), *args])
        )
        return json.loads(capsys.readouterr().out)

    other = tmp_path / "backup.json"
    report = cli(old, "map-export", project, scan, str(other))
    assert other.read_bytes() == private.read_bytes()
    with pytest.raises(FileExistsError):
        cli(old, "map-export", project, scan, str(other))
    args = [
        str(other),
        "--folder",
        str(roots[0]),
        "--folder",
        str(roots[1]),
        "--checksum",
        report["checksum"],
    ]
    assert cli(new, "map-inspect", *args)["matched"] == 3
    assert cli(new, "map-check", *args, "--redact")["recoverable"] == 3
    plan = cli(new, "map-plan", *args, str(out))
    other.unlink()
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(new.directory))
    code = """
import os,sys
from file_organiser.archives import ArchiveService
def checkpoint(stage,path):
    if stage=='published': os._exit(72)
ArchiveService().run(sys.argv[1],approve=True,checkpoint=checkpoint)
"""
    child = subprocess.run(
        [sys.executable, "-c", code, plan["id"]],
        cwd=Path(__file__).resolve().parents[1],
        timeout=40,
    )
    assert child.returncode == 72
    assert ArchiveService(new).run(plan["id"])["verified"]


def test_recovered_project_can_be_archived_again_without_internal_files(
    portable, tmp_path
):
    private, roots, out, new, first, delta, duplicate = portable
    plan = RecoveryMap(private, roots).plan(new, out)
    a = ArchiveService(new)
    job = a.run(plan["id"], approve=True)
    scan = new.scan(job["project"])
    assert scan["files"] == 3
    target = tmp_path / "another drive"
    target.mkdir()
    second = a.plan(job["project"], target)
    assert second["files"] == 3
    assert a.run(second["id"], approve=True)["verified"]
    (Path(job["target"]) / ".file-organiser-owner").write_bytes(b"someone else")
    assert new.scan(job["project"])["files"] == 4
    with pytest.raises(ValueError, match="reserved"):
        a.plan(job["project"], target)


def test_report_excludes_identifiers_and_paths(portable):
    from file_organiser.recovery_map import check_report

    private, roots, out, new, first, delta, duplicate = portable
    report = RecoveryMap(private, roots, omit=[delta]).check()["report"]
    html = check_report(report)
    assert "Incomplete coverage" in html and "1 of 3 files" in html
    assert all(
        value not in html
        for value in (first, delta, duplicate, "still.jpg", str(roots[0]), "<script")
    )
