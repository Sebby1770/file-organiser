"""Crash safety: a killed apply or undo is journalled, recovered and undoable.

The crashes are real: a second interpreter runs the transaction and calls
``os._exit(9)`` from inside the move primitive, so no cleanup code runs.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Dict

import pytest

from file_organiser import journal
from file_organiser.history import HISTORY_FILENAME, HistoryManager
from file_organiser.journal import JournalError, find_interrupted, recover
from file_organiser.organizer import build_preview_plan
from file_organiser.rules import DEFAULT_RULES
from file_organiser.transaction import FolderLock, execute_plan, undo_latest
from tests.helpers import run_python

FILES = {"a.pdf": b"%PDF-1.4 a", "b.jpg": b"\xff\xd8 b", "c.mp3": b"ID3 c"}
CATEGORY_DIRS = ("Documents", "Images", "Audio")

CRASH_APPLY = """
import os, sys
from pathlib import Path
from file_organiser import fsops
from file_organiser.organizer import build_preview_plan
from file_organiser.rules import DEFAULT_RULES
from file_organiser.transaction import execute_plan

root, crash_after = Path(sys.argv[1]), int(sys.argv[2])
real = fsops.move_no_overwrite
done = []

def crashing(src, dst, **kwargs):
    real(src, dst, **kwargs)
    done.append(dst)
    if len(done) == crash_after:
        os._exit(9)  # no rollback, no history write, no lock release

fsops.move_no_overwrite = crashing
execute_plan(build_preview_plan(root, DEFAULT_RULES, content_hash=True), dry_run=False)
os._exit(0)
"""

CRASH_UNDO = """
import os, sys
from pathlib import Path
from file_organiser import fsops
from file_organiser.transaction import undo_latest

root, crash_after = Path(sys.argv[1]), int(sys.argv[2])
real = fsops.move_no_overwrite
done = []

def crashing(src, dst, **kwargs):
    real(src, dst, **kwargs)
    done.append(dst)
    if len(done) == crash_after:
        os._exit(9)

fsops.move_no_overwrite = crashing
undo_latest(root)
os._exit(0)
"""

CRASH_BEFORE_COMMIT = """
import os, sys
from pathlib import Path
from file_organiser import journal
from file_organiser.organizer import build_preview_plan
from file_organiser.rules import DEFAULT_RULES
from file_organiser.transaction import execute_plan

def stop(self):
    os._exit(9)  # history is saved, the commit record is not

journal.JournalWriter.commit = stop
root = Path(sys.argv[1])
execute_plan(build_preview_plan(root, DEFAULT_RULES, content_hash=True), dry_run=False)
os._exit(0)
"""


def _make_files(root: Path) -> None:
    for name, data in FILES.items():
        (root / name).write_bytes(data)


def _crash(script: str, root: Path, after: int) -> None:
    proc = run_python(script, str(root), str(after))
    assert proc.returncode == 9, proc.stderr


def _tree(root: Path) -> Dict[str, object]:
    """Every entry below *root* with its bytes, hidden files included."""
    seen: Dict[str, object] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames:
            seen[os.path.relpath(os.path.join(dirpath, name), root)] = "dir"
        for name in filenames:
            path = os.path.join(dirpath, name)
            with open(path, "rb") as handle:
                seen[os.path.relpath(path, root)] = handle.read()
    return seen


def test_crash_mid_apply_is_recovered_and_undone(tmp_path: Path):
    _make_files(tmp_path)
    _crash(CRASH_APPLY, tmp_path, 2)

    # The kill left two files moved, no history and one journal behind.
    assert (tmp_path / "Documents" / "a.pdf").exists()
    assert (tmp_path / "Images" / "b.jpg").exists()
    assert (tmp_path / "c.mp3").exists()
    assert not (tmp_path / HISTORY_FILENAME).exists()
    assert len(find_interrupted(tmp_path)) == 1

    result = undo_latest(tmp_path)
    assert result.ok, result.errors
    assert result.recovered
    assert result.completed == 2 and result.skipped == 1

    for name, data in FILES.items():
        assert (tmp_path / name).read_bytes() == data
    for name in CATEGORY_DIRS:
        assert not (tmp_path / name).exists()
    assert find_interrupted(tmp_path) == []
    assert not list(tmp_path.rglob("*.jsonl"))
    assert HistoryManager(tmp_path).load_stack() == []
    # Nothing of ours is left behind: no private folder, no stale lock file.
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(FILES)

    # The dead process's lock is free at once; there is no stale-lock wait.
    started = time.monotonic()
    with FolderLock(tmp_path):
        pass
    assert time.monotonic() - started < 2


def test_apply_refuses_until_interrupted_transaction_reviewed(tmp_path: Path):
    _make_files(tmp_path)
    _crash(CRASH_APPLY, tmp_path, 2)
    (tmp_path / "d.txt").write_text("new file", encoding="utf-8")
    plan = build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True)
    before = _tree(tmp_path)

    preview = execute_plan(plan, dry_run=True)
    assert not preview.ok
    assert preview.errors[0].startswith("Interrupted transaction")

    refused = execute_plan(plan, dry_run=False)
    assert not refused.ok and not refused.rolled_back
    message = refused.errors[0]
    assert message.startswith(f"Recovered interrupted transaction {refused.recovered[:8]}")
    assert "2 file(s) had moved" in message
    assert f"file-organiser history {tmp_path}" in message

    # Only the record changed: the journal became an interrupted history entry.
    after = _tree(tmp_path)
    changed = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
    assert all(
        key == HISTORY_FILENAME or key.startswith(".file-organiser")
        for key in changed
    ), changed
    snapshot = HistoryManager(tmp_path).peek()
    assert snapshot["status"] == "interrupted" and snapshot["id"] == refused.recovered
    assert [row["state"] for row in snapshot["operations"]] == ["moved", "moved", "pending"]
    assert HistoryManager(tmp_path).list_snapshots()[0]["status"] == "interrupted"

    # Once it is on record, the next run goes ahead, and both undo cleanly.
    applied = execute_plan(plan, dry_run=False)
    assert applied.ok, applied.errors
    assert undo_latest(tmp_path).ok
    assert undo_latest(tmp_path).ok
    for name, data in FILES.items():
        assert (tmp_path / name).read_bytes() == data
    assert (tmp_path / "d.txt").read_text(encoding="utf-8") == "new file"
    for name in CATEGORY_DIRS:
        assert not (tmp_path / name).exists()


def test_crash_mid_undo_is_retryable(tmp_path: Path):
    _make_files(tmp_path)
    assert execute_plan(
        build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True), dry_run=False
    ).ok
    _crash(CRASH_UNDO, tmp_path, 2)

    # Two files are back; the history still holds the transaction.
    assert len(HistoryManager(tmp_path).load_stack()) == 1
    assert sum((tmp_path / name).exists() for name in FILES) == 2

    retry = undo_latest(tmp_path)
    assert retry.ok, retry.errors
    assert retry.completed == 1 and retry.skipped == 2
    for name, data in FILES.items():
        assert (tmp_path / name).read_bytes() == data
    for name in CATEGORY_DIRS:
        assert not (tmp_path / name).exists()
    assert HistoryManager(tmp_path).load_stack() == []


def test_stale_journal_for_committed_transaction_is_discarded(tmp_path: Path):
    _make_files(tmp_path)
    _crash(CRASH_BEFORE_COMMIT, tmp_path, 0)
    history = HistoryManager(tmp_path)
    assert len(history.load_stack()) == 1
    assert len(find_interrupted(tmp_path)) == 1

    # Already in history: nothing to recover, and the dry run says so.
    assert recover(tmp_path, history, dry_run=True) is None
    preview = undo_latest(tmp_path, dry_run=True)
    assert preview.ok and not preview.recovered

    result = undo_latest(tmp_path)
    assert result.ok and not result.recovered
    assert find_interrupted(tmp_path) == []
    assert history.load_stack() == []
    for name, data in FILES.items():
        assert (tmp_path / name).read_bytes() == data


def _write_journal(root: Path, operations, extra=()) -> Path:
    transaction_id = "0" * 31 + "1"
    path = root / ".file-organiser" / "journal" / f"{transaction_id}.jsonl"
    path.parent.mkdir(parents=True)
    begin = {
        "type": "begin",
        "schema": journal.JOURNAL_SCHEMA,
        "version": journal.JOURNAL_VERSION,
        "kind": "apply",
        "transaction_id": transaction_id,
        "plan_id": "crafted",
        "mode": "move",
        "on_conflict": "rename",
        "origin": "apply",
        "created_at": "2026-10-01T10:00:00+00:00",
        "operations": operations,
    }
    lines = [json.dumps(begin)] + [json.dumps(record) for record in extra]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "destination, extra",
    [
        ("{outside}/x.txt", []),
        ("../outside/x.txt", []),
        ("Documents/x.txt", [{"type": "dir", "index": 0, "path": "../outside"}]),
    ],
)
def test_journal_paths_outside_root_are_rejected(tmp_path: Path, destination, extra):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "x.txt").write_text("outside data", encoding="utf-8")
    (root / "note.txt").write_text("note", encoding="utf-8")
    state = {"kind": "file", "size": 12, "mtime_ns": 1}
    path = _write_journal(
        root,
        [
            {
                "index": 0,
                "source": str(root / "x.txt"),
                "destination": destination.format(outside=outside),
                "category": "Documents",
                "source_state": state,
                "destination_state": None,
                "backup": None,
            }
        ],
        extra,
    )
    journal_bytes = path.read_bytes()

    with pytest.raises(JournalError):
        recover(root, HistoryManager(root))
    plan = build_preview_plan(root, DEFAULT_RULES)
    refused = execute_plan(plan, dry_run=False)
    assert not refused.ok and "journal" in refused.errors[0]
    undone = undo_latest(root)
    assert not undone.ok and "journal" in undone.errors[0]

    # Nothing moved anywhere, and the suspicious journal is kept for review.
    assert (outside / "x.txt").read_text(encoding="utf-8") == "outside data"
    assert sorted(p.name for p in outside.iterdir()) == ["x.txt"]
    assert (root / "note.txt").exists() and not (root / "Documents").exists()
    assert path.read_bytes() == journal_bytes
    assert not (root / HISTORY_FILENAME).exists()


def test_dry_run_recovery_writes_nothing(tmp_path: Path):
    _make_files(tmp_path)
    _crash(CRASH_APPLY, tmp_path, 2)
    (tmp_path / "d.txt").write_text("new", encoding="utf-8")
    before = _tree(tmp_path)

    snapshot = recover(tmp_path, HistoryManager(tmp_path), dry_run=True)
    assert snapshot is not None and snapshot["status"] == "interrupted"
    assert len(snapshot["moves"]) == 2

    preview = undo_latest(tmp_path, dry_run=True)
    assert preview.ok, preview.errors
    assert preview.recovered == snapshot["id"]
    assert preview.completed == 2 and preview.skipped == 1

    plan = build_preview_plan(tmp_path, DEFAULT_RULES)
    assert not execute_plan(plan, dry_run=True).ok

    assert _tree(tmp_path) == before


def test_doctor_reports_interrupted_journal_lock_and_history(tmp_path: Path):
    from rich.console import Console

    from file_organiser.doctor import doctor_folder

    _make_files(tmp_path)
    _crash(CRASH_APPLY, tmp_path, 2)
    console = Console(record=True, width=200, force_terminal=False)
    assert doctor_folder(tmp_path, console) == 1
    report = console.export_text()
    for row in ("history", "journal", "lock"):
        assert row in report
    assert "interrupted transaction" in report and "2 file(s) had moved" in report
    assert "file-organiser undo" in report and "--dry-run" in report
    assert "free" in report

    assert undo_latest(tmp_path).ok
    console = Console(record=True, width=200, force_terminal=False)
    assert doctor_folder(tmp_path, console) == 0
    assert "no interrupted transaction" in console.export_text()


def test_desktop_payload_exposes_conflicts_skipped_and_recovered(tmp_path: Path):
    from file_organiser.app_server import _transaction_payload

    _make_files(tmp_path)
    _crash(CRASH_APPLY, tmp_path, 2)
    payload = _transaction_payload(undo_latest(tmp_path, dry_run=True))
    assert payload["ok"] and payload["conflicts"] == []
    assert payload["skipped"] == 1 and len(payload["recovered"]) == 32


def test_done_record_is_trusted_only_when_the_filesystem_agrees(tmp_path: Path):
    # The file did move, but the journal's done record describes something
    # else (a torn or hand-edited journal). Recovery fingerprints the disk.
    (tmp_path / "Documents").mkdir()
    moved = tmp_path / "Documents" / "x.pdf"
    moved.write_bytes(b"%PDF x")
    info = moved.stat()
    state = {"kind": "file", "size": info.st_size, "mtime_ns": info.st_mtime_ns}
    _write_journal(
        tmp_path,
        [
            {
                "index": 0,
                "source": str(tmp_path / "x.pdf"),
                "destination": str(moved),
                "category": "Documents",
                "source_state": state,
                "destination_state": None,
                "backup": None,
            }
        ],
        [
            {"type": "dir", "index": 0, "path": "Documents"},
            {"type": "done", "index": 0, "result_state": dict(state, size=999)},
        ],
    )

    snapshot = recover(tmp_path, HistoryManager(tmp_path), dry_run=True)
    assert snapshot is not None
    assert snapshot["operations"][0]["result_state"] == state

    result = undo_latest(tmp_path)
    assert result.ok, result.errors
    assert (tmp_path / "x.pdf").read_bytes() == b"%PDF x"
    assert not (tmp_path / "Documents").exists()
