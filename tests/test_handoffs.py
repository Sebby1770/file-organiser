"""Sender tests against real projects, restart checkpoints and recipient checks."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from file_organiser import handoffs
from file_organiser.handoff_check import check_handoff
from file_organiser.handoffs import (
    CHUNK_BYTES,
    HandoffService,
    delivery_path,
    validate_paths,
)
from file_organiser.projects import ProjectStore

SELECTED = ["Masters/report.pdf", "Logos/logo.png"]


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "Private source"
    dest = tmp_path / "Drop"
    dest.mkdir()
    for path in [
        *SELECTED,
        "Backups/logo.png",
        ".hidden",
        "Masters/.secret",
        "Unused.txt",
    ]:
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(file.name.encode())
    store = ProjectStore(tmp_path / "state")
    project = store.register(root, "Unpublished")["id"]
    scan = store.scan(project)["id"]
    return HandoffService(store), project, scan, dest


def draft(project, paths=SELECTED, **options):
    service, key, scan, dest = project
    return service.prepare(
        key, scan, dest, paths, "Round 1", "A studio", "Feedback\r\nwelcome", **options
    )


def publish(service, plan, **options):
    return service.run(plan["id"], plan["plan_digest"], approve=True, **options)


@pytest.mark.parametrize("layout", ["folders", "flat", "grouped"])
def test_portable_handoff_is_private_and_independently_verifiable(project, layout):
    service, key, scan, dest = project
    plan = draft(project, layout=layout)
    assert plan["status"] == "planned" and not list(dest.iterdir())
    assert plan["files"] == 2 and service.history(key)[0]["id"] == plan["id"]
    assert service.history("unknown") == []
    progress = []
    result = publish(service, plan, progress=progress.append)
    assert result["status"] == "complete" and progress == [1, 2]
    target = Path(result["target"])
    assert {p.name for p in target.iterdir()} == {
        "Files",
        "Start here.html",
        "Delivery.json",
    }
    record = (target / "Delivery.json").read_bytes()
    assert hashlib.sha256(record).hexdigest() == plan["checksum"]
    data = json.loads(record)
    assert data["message"] == "Feedback\nwelcome" and data["sender"] == "A studio"
    for row in result["entries"]:
        original = Path(result["source"]) / row["source"]
        copy = target / "Files" / row["path"]
        assert (
            not copy.samefile(original) and copy.read_bytes() == original.read_bytes()
        )
        if layout == "folders":
            assert row["path"] == row["source"]
        elif layout == "flat":
            assert row["path"] == original.name
        else:
            category = service.store.query(
                "SELECT category FROM files WHERE scan=? AND path=?",
                (scan, row["source"]),
            )[0]["category"]
            assert row["path"] == category + "/" + original.name
    client = record.decode() + (target / "Start here.html").read_text(encoding="utf-8")
    for private in [
        "Unused.txt",
        "Private source",
        "Unpublished",
        key,
        scan,
        plan["plan_digest"],
        "Backups",
    ]:
        assert private not in client
    if layout != "folders":
        assert "Masters/report.pdf" not in client
    assert check_handoff(target, plan["checksum"])["status"] == "verified"


def test_block_digests_for_large_payloads_and_no_chunks_for_small(project):
    service, key, _, dest = project
    root = Path(service.store.project(key)["root"])
    payload = b"a" * CHUNK_BYTES + b"b"
    (root / "video.mov").write_bytes(payload)
    (root / "blank.txt").write_bytes(b"")
    scan = service.store.scan(key)["id"]
    plan = service.prepare(key, scan, dest, ["video.mov", "blank.txt"], "Large files")
    target = Path(publish(service, plan)["target"])
    blank, video = json.loads((target / "Delivery.json").read_bytes())["files"]
    assert blank["chunks"] == []
    assert video["chunks"] == [
        hashlib.sha256(part).hexdigest() for part in (payload[:-1], b"b")
    ]
    assert check_handoff(target, plan["checksum"])["matched"] == 2


@pytest.mark.parametrize(
    "paths",
    [
        [],
        "Unused.txt",
        ["Unused.txt"] * 2,
        ["nope"],
        [".hidden"],
        ["Masters/.secret"],
        ["../Unused.txt"],
        [str(i) for i in range(5001)],
    ],
)
def test_explicit_scan_selection_is_required(project, paths):
    with pytest.raises(ValueError):
        draft(project, paths)
    assert not list(project[-1].iterdir()) and project[0].history() == []


@pytest.mark.parametrize(
    "paths",
    [
        ["a", "a/x"],
        ["a/x", "A"],
        ["a/b", "A/c"],
        ["Video", "video"],
        ["Straße", "STRASSE"],
        ["é", "e\u0301"],
    ],
)
def test_reject_portable_file_directory_and_case_collisions(paths):
    with pytest.raises(ValueError):
        validate_paths(paths)


@pytest.mark.parametrize(
    "path",
    [
        "../draft",
        "a//b",
        "C:/evil",
        r"a\b",
        "abc.",
        " bad.txt",
        "a\u202etxt",
        "COM¹.txt",
        "con .png",
        "aux",
        "/etc/hosts",
        "a:b",
        "a" * 256,
    ],
)
def test_reject_nonportable_names_even_when_flattening(path):
    with pytest.raises(ValueError):
        delivery_path(path, "Images", "flat")


def test_conflicts_controls_and_cancellation_are_refused_during_planning(project):
    service, key, scan, dest = project
    with pytest.raises(ValueError, match="Conflicting"):
        draft(project, ["Logos/logo.png", "Backups/logo.png"], layout="flat")
    for title in ("", "A" * 121, "Hidden\x00text", "\u202eFalse"):
        with pytest.raises(ValueError):
            service.prepare(key, scan, dest, SELECTED, title)
    with pytest.raises(InterruptedError):
        draft(project, cancelled=lambda: True)
    assert not service.history() and not list(dest.iterdir())


@pytest.mark.parametrize("scan_kind", ["cancelled", "subtree", "newer"])
def test_only_the_latest_full_scan_can_be_approved(project, scan_kind):
    service, key, _, dest = project
    plan = draft(project)
    if scan_kind == "cancelled":
        with pytest.raises(InterruptedError):
            service.store.scan(key, cancelled=lambda: True)
    elif scan_kind == "subtree":
        partial = service.store.scan(key, subtree="Logos")
        with pytest.raises(ValueError, match="full scan"):
            draft((service, key, partial["id"], dest))
    else:
        service.store.scan(key)
    with pytest.raises(ValueError, match="full scan"):
        publish(service, plan)
    assert not list(dest.iterdir())


def test_approval_bound_to_scope_expiry_and_receipt(project, monkeypatch):
    service, _, _, dest = project
    plan = draft(project)
    for approve, digest in [
        (False, plan["plan_digest"]),
        (1, plan["plan_digest"]),
        (True, plan["checksum"]),
    ]:
        with pytest.raises(ValueError, match="approval"):
            service.run(plan["id"], digest, approve)
    with monkeypatch.context() as patch:
        patch.setattr(handoffs, "now", lambda: plan["expires"])
        with pytest.raises(ValueError, match="expired"):
            publish(service, plan)
    service.store.execute("UPDATE handoffs SET plan=replace(plan,'Round 1','Round 2')")
    with pytest.raises(ValueError, match="integrity"):
        publish(service, plan)
    assert not list(dest.iterdir())


def test_refuse_separate_or_occupied_destinations_and_source_changes(project):
    service, key, scan, dest = project
    root = Path(service.store.project(key)["root"])
    for path in [
        root / "Logos",
        service.store.directory,
        dest.parent,
        dest / "missing",
    ]:
        with pytest.raises(ValueError):
            draft((service, key, scan, path))
    plan = draft(project)
    target = Path(plan["target"])
    target.mkdir()
    with pytest.raises(FileExistsError):
        publish(service, plan)
    assert not list(target.iterdir())
    target.rmdir()
    dest.rename(dest.with_name("Offline"))
    dest.mkdir()
    with pytest.raises(ValueError, match="destination changed"):
        publish(service, plan)
    dest.rmdir()
    dest.with_name("Offline").rename(dest)
    (root / SELECTED[0]).write_bytes(b"replacement")
    with pytest.raises(ValueError, match="changed"):
        publish(service, plan)
    assert not list(dest.iterdir())


@pytest.mark.parametrize("damage", ["replace", "corrupt", "extra", "symlink", None])
def test_pause_resume_requires_fresh_approval_and_verified_prior_output(
    project, damage
):
    service, _, _, dest = project
    plan = draft(project)
    target = Path(plan["target"])
    seen = []
    result = publish(service, plan, progress=seen.append, cancelled=lambda: bool(seen))
    assert result["completed"] == 1 and result["status"] == "paused"
    assert (
        not (target / "Delivery.json").exists()
        and not (target / "Start here.html").exists()
    )
    restarted = HandoffService(ProjectStore(service.store.directory))
    with pytest.raises(ValueError, match="approval"):
        restarted.run(plan["id"], plan["plan_digest"])
    first = target / "Files" / plan["entries"][0]["path"]
    if damage == "replace":
        target.rename(dest / "prior")
        target.mkdir()
    elif damage == "corrupt":
        first.write_bytes(b"wrong")
    elif damage == "extra":
        (target / "private").write_bytes(b"extra")
    elif damage == "symlink":
        first.unlink()
        try:
            first.symlink_to(Path(plan["source"]) / plan["entries"][0]["source"])
        except OSError:
            pytest.skip("Cannot create a symlink")
    else:
        assert publish(restarted, plan)["status"] == "complete"
        return
    with pytest.raises(ValueError):
        publish(restarted, plan)
    assert restarted.detail(plan["id"])["status"] == "attention"
    assert not (target / "Start here.html").exists()


def test_process_exit_after_link_before_database_commit_recovers(project):
    service, *_ = project
    plan = draft(project)
    command = """
import os, sys
from file_organiser.handoffs import HandoffService
from file_organiser.projects import ProjectStore
from pathlib import Path
original=os.link
def crash(*args):
    original(*args)
    os._exit(21)
os.link=crash
HandoffService(ProjectStore(Path(sys.argv[1]))).run(sys.argv[2],sys.argv[3],True)
"""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            command,
            str(service.store.directory),
            plan["id"],
            plan["plan_digest"],
        ],
        cwd=Path(__file__).resolve().parents[1],
        timeout=30,
    )
    assert proc.returncode == 21
    assert service.detail(plan["id"])["status"] == "running"
    service.reconcile()
    assert service.detail(plan["id"])["status"] == "paused"
    assert publish(service, plan)["status"] == "complete"
    assert check_handoff(plan["target"], plan["checksum"])["status"] == "verified"


def test_each_checkpoint_visible_to_a_separate_reader(project):
    service, *_ = project
    plan = draft(project)
    seen = []

    def progress(count):
        row = service.history()[0]
        assert row["status"] == "running"
        assert row["completed"] == count
        seen.append(count)

    assert publish(service, plan, progress=progress)["status"] == "complete"
    assert seen == [1, 2]


def test_resume_single_table_preview_without_overwriting_progress(project):
    service, *_ = project
    plan = draft(project)
    progress = []
    result = publish(
        service, plan, progress=progress.append, cancelled=lambda: bool(progress)
    )
    assert result["status"] == "paused" and progress == [1]
    # Simulate the initial preview's schema and a checkpoint after one file.
    with service.store.connect() as db:
        db.executescript("""
            ALTER TABLE handoffs ADD COLUMN owner TEXT;
            ALTER TABLE handoffs ADD COLUMN pending TEXT;
            ALTER TABLE handoffs ADD COLUMN written INTEGER NOT NULL DEFAULT 0;
            UPDATE handoffs SET owner=(SELECT owner FROM handoff_checkpoints),written=1;
            DROP TABLE handoff_checkpoints;
        """)
    reopened = HandoffService(ProjectStore(service.store.directory))
    assert reopened.history()[0]["completed"] == 1
    assert publish(reopened, plan)["status"] == "complete"
    assert (
        HandoffService(ProjectStore(service.store.directory)).history()[0]["completed"]
        == 2
    )
