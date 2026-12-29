"""Verified sender archives with independent checks, interruptions and races."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import zipfile

import pytest

from file_organiser import handoff_check, handoff_zip
from file_organiser.handoff_zip import export_zip
from file_organiser.handoff_zip_check import check_zip
from file_organiser.handoffs import CHUNK_BYTES, HandoffService
from file_organiser.projects import ProjectStore


@pytest.fixture
def delivery(tmp_path):
    source = tmp_path / "Unpublished project"
    (source / "Cuts").mkdir(parents=True)
    (source / "Cuts" / "Final.mov").write_bytes(b"first cut" * 500)
    (source / "Notes.txt").write_bytes(b"")
    (source / "Photo—1.jpg").write_bytes(b"photo")
    (source / "Invoice.pdf").write_bytes(b"omit from delivery")
    dest = tmp_path / "Delivery"
    dest.mkdir()
    store = ProjectStore(tmp_path / "state")
    project = store.register(source)["id"]
    scan = store.scan(project)["id"]
    service = HandoffService(store)
    plan = service.prepare(
        project, scan, dest, ["Cuts/Final.mov", "Notes.txt", "Photo—1.jpg"], "Final cut"
    )
    service.run(plan["id"], plan["plan_digest"], approve=True)
    root = Path(plan["target"])
    return store, plan, root


def export(delivery, **kwargs):
    store, plan, _ = delivery
    return export_zip(store, plan["id"], plan["checksum"], **kwargs)


@pytest.mark.parametrize("use_fds", sorted({False, handoff_zip._USE_FDS}))
def test_portable_verified_zip_with_disconnected_source(delivery, monkeypatch, use_fds):
    monkeypatch.setattr(handoff_check, "_USE_FDS", use_fds)
    monkeypatch.setattr(handoff_zip, "_USE_FDS", use_fds)
    store, plan, root = delivery
    Path(plan["source"]).rename(root.parent.parent / "offline")
    progress = []
    result = export(delivery, progress=progress.append)
    assert progress == [1, 2, 3]
    final = root.with_suffix(".zip")
    assert result == dict(
        kind="handoff-zip",
        status="complete",
        id=plan["id"],
        title="Final cut",
        path=str(final),
        files=3,
        bytes=4505,
        checksum=plan["checksum"],
        archive_bytes=final.stat().st_size,
        archive_sha256=hashlib.sha256(final.read_bytes()).hexdigest(),
        reused=False,
    )
    assert check_zip(final, result["checksum"])["matched"] == 3
    assert set(root.parent.iterdir()) == {final, root}
    expected = {
        root.name + "/" + f.relative_to(root).as_posix(): f.read_bytes()
        for f in root.rglob("*")
        if f.is_file()
    }
    with zipfile.ZipFile(final) as archive:
        assert archive.testzip() is None and len(archive.namelist()) == 5
        assert {name: archive.read(name) for name in archive.namelist()} == expected
        for entry in archive.infolist():
            assert entry.date_time == (1980, 1, 1, 0, 0, 0)
            assert not entry.comment and not entry.extra
            assert entry.compress_type == zipfile.ZIP_STORED
            assert entry.external_attr >> 16 == 0o100644
    for private in (
        "Invoice.pdf",
        "Unpublished project",
        plan["scan"],
        plan["plan_digest"],
    ):
        assert private.encode() not in final.read_bytes()
    assert HandoffService(store).detail(plan["id"])["status"] == "complete"


def test_deterministic_output_and_existing_zip_is_rechecked(delivery, monkeypatch):
    _, _, root = delivery
    result = export(delivery)
    final = root.with_suffix(".zip")
    digest = final.read_bytes()
    final.unlink()
    for path in root.rglob("*"):
        if path.is_file():
            os.utime(path, (1234567890, 1234567890))
    assert export(delivery) == result
    assert digest == final.read_bytes()
    before = final.stat()
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    assert export(delivery) == {**result, "reused": True}
    assert (
        os.path.samestat(before, final.stat())
        and before.st_mtime_ns == final.stat().st_mtime_ns
    )
    (root / "Files/Photo—1.jpg").write_bytes(b"oops!")
    with pytest.raises(ValueError):
        export(delivery)
    assert final.read_bytes() == digest


def test_requires_complete_and_matching_review(delivery):
    store, plan, root = delivery
    for invalid in ("", None, "0" * 64, plan["plan_digest"]):
        with pytest.raises(ValueError, match="checksum"):
            export_zip(store, plan["id"], invalid)
    with pytest.raises(ValueError):
        export_zip(store, "../path", plan["checksum"])
    store.execute("UPDATE handoffs SET status='paused'")
    with pytest.raises(ValueError, match="Finish"):
        export(delivery)
    assert list(root.parent.iterdir()) == [root]


def test_requires_capacity_before_staging(delivery, monkeypatch):
    _, _, root = delivery
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    with pytest.raises(ValueError, match="space"):
        export(delivery)
    assert list(root.parent.iterdir()) == [root]


@pytest.mark.parametrize(
    "damage",
    [
        "receipt",
        "manifest",
        "missing",
        "folder",
        "changed",
        "extra",
        "hardlink",
        "symlink",
        "replaced",
    ],
)
def test_rejects_changed_or_substituted_packages(delivery, damage):
    _, _, root = delivery
    photo = root / "Files/Photo—1.jpg"
    elsewhere = root.parent.parent
    if damage == "receipt":
        (root / "Start here.html").write_bytes(b"changed")
    elif damage == "manifest":
        (root / "Delivery.json").write_bytes(b"{}")
    elif damage == "changed":
        photo.write_bytes(b"PHOTO")
    elif damage == "extra":
        (root / "private.txt").write_bytes(b"secret")
    elif damage == "folder":
        (root / "unlisted").mkdir()
    elif damage == "missing":
        photo.unlink()
    elif damage == "hardlink":
        os.link(photo, elsewhere / "same")
    elif damage == "symlink":
        photo.rename(elsewhere / "same")
        try:
            photo.symlink_to(elsewhere / "same")
        except OSError:
            pytest.skip("Cannot create symlinks")
    else:
        copy = root.rename(elsewhere / "old")
        shutil.copytree(copy, root)
    with pytest.raises(ValueError):
        export(delivery)
    assert list(root.parent.iterdir()) == [root]


def test_zip64_including_small_members_beyond_32_bit_offsets(delivery, monkeypatch):
    # Force ZIP64 records for both the first member and later offsets on small fixtures.
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 2000)
    result = export(delivery)
    assert check_zip(result["path"], result["checksum"])["status"] == "verified"
    assert export(delivery)["reused"]


def test_streams_large_payload_and_checks_chunks(tmp_path):
    source = tmp_path / "project"
    output = tmp_path / "output"
    source.mkdir()
    output.mkdir()
    (source / "clip.mov").write_bytes(b"A" * CHUNK_BYTES + b"B")
    store = ProjectStore(tmp_path / "db")
    key = store.register(source)["id"]
    scan = store.scan(key)["id"]
    service = HandoffService(store)
    plan = service.prepare(key, scan, output, ["clip.mov"], "Preview")
    service.run(plan["id"], plan["plan_digest"], approve=True)
    result = export_zip(store, plan["id"], plan["checksum"])
    assert result["bytes"] == CHUNK_BYTES + 1
    assert check_zip(result["path"], result["checksum"])["status"] == "verified"


def test_cancel_after_first_member_removes_only_our_part(delivery):
    _, _, root = delivery
    progress = []
    other = root.parent / ".handoff-unknown.part"
    other.write_bytes(b"existing")
    with pytest.raises(InterruptedError):
        export(delivery, progress=progress.append, cancelled=lambda: bool(progress))
    assert progress == [1]
    assert set(root.parent.iterdir()) == {root, other}
    assert other.read_bytes() == b"existing"
    assert export(delivery)["status"] == "complete"


@pytest.mark.parametrize("cause", ["bad", "path", "metadata", "directory", "hardlink"])
def test_conflicts_never_overwrite_existing_files(delivery, cause):
    _, _, root = delivery
    final = root.with_suffix(".zip")
    if cause == "directory":
        final.mkdir()
    elif cause == "hardlink":
        os.link(root / "Delivery.json", final)
    elif cause == "bad":
        final.write_bytes(b"another archive")
    else:
        with zipfile.ZipFile(final, "w") as archive:
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                prefix = "Another" if cause == "path" else root.name
                archive.write(path, prefix + "/" + path.relative_to(root).as_posix())
    before = final.read_bytes() if final.is_file() else None
    with pytest.raises(ValueError):
        export(delivery)
    assert set(root.parent.iterdir()) == {root, final}
    if before is not None:
        assert final.read_bytes() == before
    else:
        assert final.is_dir()


@pytest.mark.parametrize(
    "change",
    ["cancel", "readback", "stage", "source", "collision", "extra", "replacement"],
)
def test_changes_during_zip_verification(delivery, monkeypatch, change):
    _, plan, root = delivery
    final = root.with_suffix(".zip")
    stopped = False

    def inspect(stage, checksum, **kwargs):
        nonlocal stopped
        assert not final.exists() and stage.exists()
        assert checksum == plan["checksum"]
        result = check_zip(stage, checksum, **kwargs)
        if change == "readback":
            result["status"] = "attention"
        elif change == "source":
            (root / "Files/Photo—1.jpg").write_bytes(b"other")
        elif change == "extra":
            (root / "private.txt").write_bytes(b"secret")
        elif change == "collision":
            final.write_bytes(b"arrived first")
        elif change == "stage":
            with stage.open("ab") as file:
                file.write(b"corrupt")
        elif change == "replacement":
            stage.rename(root.parent.parent / "original.part")
            stage.write_bytes(b"unrelated")
        else:
            stopped = True
        return result

    monkeypatch.setattr(handoff_zip, "check_zip", inspect)
    with pytest.raises(InterruptedError if change == "cancel" else ValueError):
        export(delivery, cancelled=lambda: stopped)
    if change == "collision":
        assert final.read_bytes() == b"arrived first"
    else:
        assert not final.exists()
    parts = list(root.parent.glob(".handoff-*.part"))
    if change == "replacement":
        assert len(parts) == 1 and parts[0].read_bytes() == b"unrelated"
    else:
        assert not parts


def _stop_export(delivery, checkpoint):
    """Exit without Python cleanup at a real filesystem boundary."""
    store, plan, root = delivery
    program = """
import os, sys
from pathlib import Path
from file_organiser.projects import ProjectStore
from file_organiser.handoff_zip import export_zip
link = os.link
def stop(*args, **kwargs):
    if sys.argv[4] == "after":
        link(*args,**kwargs)
    os._exit(41)
def progress(count):
    if sys.argv[4] == "copying":
        os._exit(41)
os.link = stop
export_zip(ProjectStore(Path(sys.argv[1])), sys.argv[2], sys.argv[3], progress=progress)
"""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            program,
            str(store.directory),
            plan["id"],
            plan["checksum"],
            checkpoint,
        ],
        cwd=Path(__file__).resolve().parents[1],
        timeout=30,
    )
    assert proc.returncode == 41
    pending = store.query("SELECT * FROM handoff_zip_checkpoints")
    assert len(pending) == 1
    stage = root.parent / pending[0]["stage"]
    assert stage.is_file()
    if checkpoint != "copying":
        assert hashlib.sha256(stage.read_bytes()).hexdigest() == pending[0]["digest"]
    return stage


@pytest.mark.parametrize("checkpoint", ["copying", "before", "after"])
def test_process_exit_recovery_never_replaces_published_zip(delivery, checkpoint):
    store, plan, root = delivery
    stage = _stop_export(delivery, checkpoint)
    path = root.with_suffix(".zip")
    was_published = checkpoint == "after"
    assert path.exists() == was_published
    if was_published:
        assert stage.samefile(path) and path.stat().st_nlink == 2
        before = path.stat()
    result = export((ProjectStore(store.directory), plan, root))
    assert result["reused"] == was_published
    assert not stage.exists() and path.stat().st_nlink == 1
    assert not store.query("SELECT * FROM handoff_zip_checkpoints")
    if was_published:
        assert os.path.samestat(before, path.stat())
    assert check_zip(path, plan["checksum"])["status"] == "verified"


@pytest.mark.parametrize(
    "damage",
    [
        "replaced",
        "corrupt",
        "third_link",
        "occupied",
        "owner",
        "checkpoint",
        "missing_digest",
    ],
)
def test_recovery_never_removes_changed_staging_or_foreign_paths(delivery, damage):
    store, _, root = delivery
    stage = _stop_export(delivery, "before" if damage == "occupied" else "after")
    final = root.with_suffix(".zip")
    if damage == "replaced":
        stage.unlink()
        stage.write_bytes(b"another file")
    elif damage == "corrupt":
        final.write_bytes(b"changed")
    elif damage == "third_link":
        os.link(stage, root.parent / "third.zip")
    elif damage == "occupied":
        final.write_bytes(b"existing")
    elif damage == "owner":
        store.execute("UPDATE handoff_zip_checkpoints SET owner='wrong'")
    elif damage == "checkpoint":
        store.execute("UPDATE handoff_zip_checkpoints SET stage='../file'")
    else:
        store.execute("UPDATE handoff_zip_checkpoints SET digest=NULL")
    contents = {p: p.read_bytes() for p in root.parent.iterdir() if p.is_file()}
    with pytest.raises(ValueError, match="Interrupted ZIP|ZIP checkpoint"):
        export(delivery)
    assert all(path.read_bytes() == data for path, data in contents.items())
    assert store.query("SELECT * FROM handoff_zip_checkpoints")


def test_recovery_after_unlink_before_database_commit(delivery):
    store, _, _ = delivery
    stage = _stop_export(delivery, "after")
    stage.unlink()
    assert export(delivery)["reused"]
    assert not store.query("SELECT * FROM handoff_zip_checkpoints")


def test_interrupted_partial_must_still_identify_this_package(delivery):
    stage = _stop_export(delivery, "copying")
    stage.write_bytes(b"unrelated contents")
    with pytest.raises(ValueError, match="Interrupted ZIP"):
        export(delivery)
    assert stage.read_bytes() == b"unrelated contents"
