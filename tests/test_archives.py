from pathlib import Path
import json
import os
import subprocess
import sys

import pytest
from file_organiser.projects import ProjectStore
from file_organiser.archives import ArchiveService


@pytest.fixture
def workspace(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "sub").mkdir()
    (source / "sub" / "film.mp4").write_bytes(b"footage" * 2000)
    (source / "invoice.txt").write_text("receipt")
    destination = tmp_path / "archive"
    destination.mkdir()
    store = ProjectStore(tmp_path / "state")
    project = store.register(source, "Studio")
    store.scan(project["id"])
    return store, ArchiveService(store), project, source, destination


def test_archive_restore_and_reopen(workspace, tmp_path):
    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination)
    assert job["files"] == 2 and not Path(job["target"]).exists()
    with pytest.raises(ValueError, match="approve"):
        service.run(job["id"])
    completed = service.run(job["id"], approve=True)
    assert completed["status"] == "verified"
    assert (Path(job["target"]) / "sub" / "film.mp4").read_bytes() == (
        source / "sub" / "film.mp4"
    ).read_bytes()
    assert source.exists()
    reopened = ArchiveService(ProjectStore(store.directory))
    assert reopened.verify(job["id"])["completed"] == 2
    restore = tmp_path / "restore"
    restore.mkdir()
    plan = reopened.plan(project["id"], restore, parent=job["id"])
    restored = reopened.run(plan["id"], approve=True)
    assert restored["kind"] == "restore" and restored["status"] == "verified"
    assert (Path(restored["target"]) / "invoice.txt").read_text() == "receipt"
    assert "invoice.txt" not in reopened.receipt(job["id"])
    assert "Latest verified restore" in reopened.receipt(job["id"])
    assert "Studio" not in reopened.receipt(job["id"], include_label=False)
    assert str(source) not in reopened.receipt(job["id"])


@pytest.mark.parametrize(
    "checkpoint", ["copying", "publishing", "published", "verified"]
)
def test_process_death_and_resume(workspace, checkpoint):
    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination)
    script = """import os,sys
from file_organiser.projects import ProjectStore
from file_organiser.archives import ArchiveService
service=ArchiveService(ProjectStore(sys.argv[1]))
def crash(stage,path):
    if stage==sys.argv[3]: os._exit(91)
service.run(sys.argv[2],approve=True,checkpoint=crash)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(store.directory), job["id"], checkpoint],
        capture_output=True,
    )
    assert result.returncode == 91, result.stderr
    resumed = service.run(job["id"])
    assert resumed["status"] == "verified" and resumed["completed"] == 2
    assert service.verify(job["id"])["status"] == "verified"


def test_changes_corruption_and_conflicts_fail_closed(workspace):
    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination)
    (source / "invoice.txt").write_text("edited")
    with pytest.raises(ValueError, match="changed"):
        service.run(job["id"], approve=True)
    assert service.job(job["id"])["status"] == "attention"
    store.scan(project["id"])
    job = service.plan(project["id"], destination)
    service.run(job["id"], approve=True)
    (Path(job["target"]) / "invoice.txt").write_text("damaged")
    with pytest.raises(ValueError, match="failed verification"):
        service.verify(job["id"])
    assert service.job(job["id"])["verified"] is None
    assert service.job(job["id"])["completed"] == 1
    with pytest.raises(ValueError, match="verification failed"):
        service.run(job["id"])
    assert (Path(job["target"]) / "invoice.txt").read_text() == "damaged"


def test_inventory_pagination_scope_and_literal_search(workspace):
    store, service, project, source, destination = workspace
    for n in range(106):
        (source / f"file-{n}.txt").write_text(str(n))
    (source / "100%.txt").write_text("percent")
    (source / "invoice.txt").unlink()
    result = store.scan(project["id"])
    assert result["files"] == 108
    assert len(store.files(project["id"])["rows"]) == 100
    assert len(store.files(project["id"], offset=100)["rows"]) == 8
    assert store.files(project["id"], search="%")["total"] == 1
    changes = store.changes(project["id"])
    assert changes["more"]
    with pytest.raises(ValueError, match="separate"):
        service.plan(project["id"], source / "sub")
    scoped = service.plan(project["id"], destination, categories=["Videos"])
    assert scoped["files"] == 1


def test_symlinks_and_destination_identity(workspace, tmp_path):
    store, service, project, source, destination = workspace
    try:
        (source / "linked").symlink_to(source / "invoice.txt")
    except OSError:
        pytest.skip("Symlink creation unavailable")
    assert store.scan(project["id"])["status"] == "partial"
    with pytest.raises(ValueError, match="full coverage"):
        service.plan(project["id"], destination)
    (source / "linked").unlink()
    store.scan(project["id"])
    job = service.plan(project["id"], destination)
    destination.rename(tmp_path / "original-volume")
    destination.mkdir()
    with pytest.raises(ValueError, match="identity"):
        service.run(job["id"], approve=True)


def test_pause_resume_and_invalid_scope(workspace):
    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination)
    with pytest.raises(InterruptedError):
        service.run(job["id"], approve=True, cancelled=lambda: True)
    assert service.job(job["id"])["status"] == "paused"
    assert service.run(job["id"])["status"] == "verified"
    with pytest.raises(ValueError, match="no regular files"):
        service.plan(project["id"], destination, categories=["Unknown"])


def test_corruption_during_publication_is_detected(workspace):
    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination)

    def corrupt(stage, path):
        if stage == "published":
            (Path(job["target"]) / path).write_bytes(b"damaged during publication")

    with pytest.raises(ValueError, match="Published file verification failed"):
        service.run(job["id"], approve=True, checkpoint=corrupt)
    assert service.job(job["id"])["verified"] is None


def test_unexpected_existing_destination_is_preserved(workspace):
    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination)
    target = service._location(job, create=True)
    (target / "invoice.txt").write_text("keep me")
    with pytest.raises(ValueError, match="Unexpected destination"):
        service.run(job["id"], approve=True)
    assert (target / "invoice.txt").read_text() == "keep me"


def test_project_snapshot_omits_local_paths(workspace):
    store, service, project, source, destination = workspace
    snapshot = store.storage_snapshot(project["id"])
    assert sum(row["files"] for row in snapshot["groups"]) == 2
    assert "invoice" not in json.dumps(snapshot)
    assert str(source) not in json.dumps(snapshot)


def test_cli_full_workflow_without_original_source(tmp_path):
    root = tmp_path / "source"
    destination = tmp_path / "archive"
    restore = tmp_path / "restore"
    for path in (root, destination, restore):
        path.mkdir()
    (root / "film.mov").write_bytes(b"footage")
    (root / "client.txt").write_text("approved")
    (root / "temp.tmp").touch()

    def cli(*args):
        process = subprocess.run(
            [sys.executable, "-m", "file_organiser", "project", *map(str, args)],
            capture_output=True,
            text=True,
            timeout=25,
        )
        assert process.returncode == 0, process.stdout + process.stderr
        return json.loads(process.stdout)

    project = cli("add", root, "--label", "Campaign")
    assert cli("scan", project["id"])["files"] == 3
    job = cli("plan", project["id"], destination, "--exclude", "*.tmp")
    assert cli("review", job["id"], "--excluded")["rows"] == [
        {"path": "temp.tmp", "reason": "Excluded by *.tmp"}
    ]
    copied = cli("run", job["id"], "--approve", "--plan-digest", job["plan_digest"])
    assert copied["completed"] == 2
    root.rename(tmp_path / "offline")
    assert cli("verify", job["id"])["verified"]
    plan = cli("restore-plan", job["id"], restore, "--path", "client.txt")
    assert cli("run", plan["id"], "--approve")["completed"] == 1
    assert (Path(plan["target"]) / "client.txt").read_text() == "approved"
    assert not (Path(plan["target"]) / "film.mov").exists()


def test_subfolder_refresh_reconciles_and_requires_full_scan(workspace):
    store, service, project, source, destination = workspace
    (source / "sub" / "film.mp4").unlink()
    (source / "sub" / "take.wav").write_bytes(b"sound")
    scan = store.scan(project["id"], subtree="sub")
    incremental = store.files(project["id"])["rows"]
    assert scan["scope"] == "sub"
    assert {row["change"] for row in store.changes(project["id"])["rows"]} == {
        "added",
        "removed",
    }
    with pytest.raises(ValueError, match="full scan"):
        service.plan(project["id"], destination)
    with pytest.raises(ValueError, match="full traversal"):
        store.storage_snapshot(project["id"])
    store.scan(project["id"])
    assert incremental == store.files(project["id"])["rows"]
    assert store.changes(project["id"])["rows"] == []
    with pytest.raises(ValueError, match="relative"):
        store.scan(project["id"], subtree="../archive")


def test_milestones_and_relocation_are_persistent(workspace, tmp_path):
    store, service, project, source, destination = workspace
    scan = store.latest_scan(project["id"])
    store.milestone(project["id"], scan["id"], "Delivery", "private note")
    moved = source.rename(tmp_path / "new")
    store.update_project(project["id"], "New label", moved)
    reopened = ProjectStore(store.directory)
    assert reopened.project(project["id"])["label"] == "New label"
    assert reopened.timeline(project["id"])[0]["note"] == "private note"
    with pytest.raises(ValueError, match="full scan"):
        service.plan(project["id"], destination)
    store.scan(project["id"])
    assert service.plan(project["id"], destination)["files"] == 2


def test_modified_approval_and_manifest_are_rejected(workspace):
    store, service, project, source, destination = workspace
    plan = service.plan(project["id"], destination)
    with pytest.raises(ValueError, match="differs"):
        service.run(plan["id"], approve=True, expected_digest="stale")
    assert service.job(plan["id"])["approved"] is None
    store.execute("UPDATE jobs SET policy='{}' WHERE id=?", (plan["id"],))
    with pytest.raises(ValueError, match="integrity"):
        service.run(plan["id"], approve=True)
    assert not Path(plan["target"]).exists()
    plan = service.plan(project["id"], destination)
    service.run(plan["id"], approve=True)
    store.execute(
        "DELETE FROM operations WHERE job=? AND path='invoice.txt'", (plan["id"],)
    )
    with pytest.raises(ValueError, match="integrity"):
        service.verify(plan["id"])
    assert not service.job(plan["id"])["verified"]


def test_rescan_invalidates_unapproved_plan(workspace):
    store, service, project, source, destination = workspace
    plan = service.plan(project["id"], destination)
    store.scan(project["id"])
    with pytest.raises(ValueError, match="updated"):
        service.run(plan["id"], approve=True)
    assert not Path(plan["target"]).exists()


def test_full_disk_and_unsupported_publication_preserve_source(workspace, monkeypatch):
    import shutil

    store, service, project, source, destination = workspace
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(1, 1, 0))
        with pytest.raises(ValueError, match="enough free space"):
            service.plan(project["id"], destination)
    plan = service.plan(project["id"], destination)

    def fail(*args):
        raise PermissionError("hard links unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail)
        with pytest.raises(PermissionError):
            service.run(plan["id"], approve=True)
    assert not service.job(plan["id"])["verified"]
    assert (source / "invoice.txt").read_text() == "receipt"
    assert service.run(plan["id"])["verified"]


def test_database_failure_at_publish_is_recoverable(workspace, monkeypatch):
    import sqlite3

    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination)
    original = service._state

    def fail(job_id, path, state):
        if state == "verified":
            raise sqlite3.OperationalError("database or disk is full")
        original(job_id, path, state)

    with monkeypatch.context() as patch:
        patch.setattr(service, "_state", fail)
        with pytest.raises(sqlite3.OperationalError):
            service.run(job["id"], approve=True)
    assert service.job(job["id"])["status"] == "attention"
    assert service.run(job["id"])["completed"] == 2


def test_migration_preserves_projects_and_rejects_future_versions(tmp_path):
    import sqlite3

    directory = tmp_path / "db"
    directory.mkdir()
    db = sqlite3.connect(directory / "projects.sqlite3")
    db.executescript("""CREATE TABLE projects(id TEXT PRIMARY KEY,label TEXT,root TEXT UNIQUE,created TEXT);
        INSERT INTO projects VALUES ('p','V1 project','/example','2026-01-01');
        CREATE TABLE jobs(id TEXT PRIMARY KEY,project TEXT,created TEXT);
        PRAGMA user_version=1;""")
    db.close()
    store = ProjectStore(directory)
    assert store.project("p")["label"] == "V1 project"
    assert {"policy", "plan_digest", "expires"} <= {
        row["name"] for row in store.query("PRAGMA table_info(jobs)")
    }
    store.execute("PRAGMA user_version=100")
    with pytest.raises(ValueError, match="newer"):
        ProjectStore(directory)


def test_report_escapes_label_and_excludes_paths_and_private_notes(workspace):
    store, service, project, source, destination = workspace
    store.update_project(project["id"], '<script>alert("bad")</script>')
    store.milestone(
        project["id"],
        store.latest_scan(project["id"])["id"],
        "first",
        "private billing",
    )
    job = service.plan(project["id"], destination, exclude=["sub/*"])
    receipt = service.receipt(job["id"])
    assert "<script>" not in receipt and "&lt;script&gt;" in receipt
    assert "private billing" not in receipt and "sub/" not in receipt
    assert "Verification incomplete" in receipt and "Excluded files" in receipt
    assert service.review(job["id"], search="film", excluded=True)["total"] == 1
    assert service.review(job["id"], search="film")["total"] == 0


def test_portable_manifest_restores_without_old_database_or_source(workspace, tmp_path):
    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination, exclude=["*.txt"])
    service.run(job["id"], approve=True)
    manifest = tmp_path / "private.json"
    manifest.write_text(json.dumps(service.manifest(job["id"])))
    source.rename(tmp_path / "disconnected")
    relocated = Path(job["target"]).rename(tmp_path / "reconnected")
    fresh = ArchiveService(ProjectStore(tmp_path / "new-computer"))
    imported = fresh.import_archive(manifest, relocated)
    assert imported["kind"] == "imported"
    assert fresh.verify(imported["id"])["completed"] == 1
    with pytest.raises(ValueError, match="read-only"):
        fresh.run(imported["id"], approve=True)
    restore = tmp_path / "retrieval"
    restore.mkdir()
    proposed = fresh.plan(imported["project"], restore, parent=imported["id"])
    result = fresh.run(proposed["id"], approve=True)
    assert (
        Path(result["target"]) / "sub" / "film.mp4"
    ).read_bytes() == b"footage" * 2000
    assert not (Path(result["target"]) / "invoice.txt").exists()
    (relocated / "sub" / "film.mp4").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="failed"):
        fresh.import_archive(manifest, relocated)


@pytest.mark.parametrize(
    "invalid",
    [
        "../outside.txt",
        "/absolute",
        "C:/outside",
        "a/../../outside",
        ".file-organiser-owner",
    ],
)
def test_import_rejects_unsafe_paths_even_with_recomputed_digest(
    workspace, tmp_path, invalid
):
    store, service, project, source, destination = workspace
    job = service.plan(project["id"], destination)
    service.run(job["id"], approve=True)
    data = service.manifest(job["id"])
    data["files"][0]["path"] = invalid
    data["job"]["plan_digest"] = service._digest(
        data["job"], data["files"], data["exclusions"]
    )
    manifest = tmp_path / "invalid.json"
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="manifest path"):
        service.import_archive(manifest, job["target"])
