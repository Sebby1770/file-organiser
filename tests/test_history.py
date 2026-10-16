"""Tests for HistoryManager multi-level undo stack."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from file_organiser.history import (
    HISTORY_FILENAME,
    MAX_HISTORY_STACK,
    HistoryError,
    HistoryManager,
)
from file_organiser.transaction import build_plan, execute_plan, undo_latest


def test_save_load_clear(tmp_path: Path):
    hm = HistoryManager(tmp_path)
    src = tmp_path / "a.txt"
    dst = tmp_path / "Documents" / "a.txt"
    # Stored as (current, original)
    hm.save([(dst, src)], mode="move")

    assert (tmp_path / HISTORY_FILENAME).exists()
    moves = hm.load()
    assert len(moves) == 1
    assert moves[0][0] == dst
    assert moves[0][1] == src
    assert hm.load_mode() == "move"

    hm.clear()
    assert not (tmp_path / HISTORY_FILENAME).exists()
    assert hm.load() == []


def test_copy_mode_persisted(tmp_path: Path):
    hm = HistoryManager(tmp_path)
    hm.save([(tmp_path / "x", tmp_path / "y")], mode="copy")
    assert hm.load_mode() == "copy"


def test_load_missing_returns_empty(tmp_path: Path):
    hm = HistoryManager(tmp_path)
    assert hm.load() == []
    assert hm.load_mode() == "move"


def test_stack_push_and_pop(tmp_path: Path):
    hm = HistoryManager(tmp_path)
    a = tmp_path / "a"
    b = tmp_path / "b"
    c = tmp_path / "c"
    d = tmp_path / "d"

    hm.save([(b, a)], mode="move")
    hm.save([(d, c)], mode="copy")

    stack = hm.load_stack()
    assert len(stack) == 2
    assert stack[-1]["mode"] == "copy"
    assert hm.load_mode() == "copy"

    snap = hm.pop()
    assert snap is not None
    assert snap["mode"] == "copy"
    assert len(hm.load_stack()) == 1
    assert hm.load_mode() == "move"

    snap2 = hm.pop()
    assert snap2 is not None
    assert snap2["mode"] == "move"
    assert hm.load_stack() == []
    assert not (tmp_path / HISTORY_FILENAME).exists()


def test_legacy_single_dict_compatible(tmp_path: Path):
    """Old format: a single snapshot dict without 'stack' key."""
    legacy = {
        "timestamp": "2024-01-01T12:00:00",
        "mode": "move",
        "moves": [["/tmp/dest", "/tmp/src"]],
    }
    path = tmp_path / HISTORY_FILENAME
    path.write_text(json.dumps(legacy), encoding="utf-8")

    hm = HistoryManager(tmp_path)
    assert len(hm.load_stack()) == 1
    assert hm.load_mode() == "move"
    moves = hm.load()
    assert moves[0][0] == Path("/tmp/dest")
    assert moves[0][1] == Path("/tmp/src")

    # After pop, file gone
    hm.pop()
    assert hm.load_stack() == []


def test_list_snapshots_newest_first(tmp_path: Path):
    hm = HistoryManager(tmp_path)
    hm.save([(tmp_path / "1", tmp_path / "a")], mode="move")
    hm.save([(tmp_path / "2", tmp_path / "b")], mode="copy")
    snaps = hm.list_snapshots()
    assert len(snaps) == 2
    assert snaps[0]["index"] == 0
    assert snaps[0]["mode"] == "copy"
    assert snaps[1]["mode"] == "move"


def test_stack_capped_at_max(tmp_path: Path):
    hm = HistoryManager(tmp_path)
    for i in range(MAX_HISTORY_STACK + 5):
        hm.save([(tmp_path / f"d{i}", tmp_path / f"s{i}")], mode="move")
    assert len(hm.load_stack()) == MAX_HISTORY_STACK


# ---------------------------------------------------------------------------
# 5.0: fail-closed history, aged-out backups go to the Trash
# ---------------------------------------------------------------------------

def _overwrite_then_more(tmp_path: Path, more: int) -> Path:
    """Apply one overwrite transaction, then *more* plain ones. Returns the backup."""
    source = tmp_path / "report.txt"
    destination = tmp_path / "Documents" / "report.txt"
    destination.parent.mkdir()
    destination.write_text("old version", encoding="utf-8")
    source.write_text("new version", encoding="utf-8")
    first = execute_plan(
        build_plan(
            tmp_path,
            [(source, destination, "Documents")],
            on_conflict="overwrite",
            content_hash=True,
        ),
        dry_run=False,
    )
    assert first.ok, first.errors
    backup = Path(HistoryManager(tmp_path).peek()["operations"][0]["backup"])
    assert backup.read_text(encoding="utf-8") == "old version"
    for number in range(more):
        loose = tmp_path / f"n{number}.txt"
        loose.write_text(str(number), encoding="utf-8")
        result = execute_plan(
            build_plan(tmp_path, [(loose, tmp_path / "Documents" / loose.name, "Documents")]),
            dry_run=False,
        )
        assert result.ok, result.errors
    return backup


def test_aged_out_overwrite_backup_goes_to_trash(tmp_path: Path, monkeypatch, fake_trash):
    unlinked = []
    real_unlink = os.unlink

    def watching_unlink(path, *args, **kwargs):
        unlinked.append(os.fspath(path))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", watching_unlink)
    backup = _overwrite_then_more(tmp_path, MAX_HISTORY_STACK)

    assert fake_trash.calls == [str(backup)]
    assert not backup.exists()
    assert not any(".file-organiser/backups" in path.replace(os.sep, "/") for path in unlinked)
    stack = HistoryManager(tmp_path).load_stack()
    assert len(stack) == MAX_HISTORY_STACK
    assert all(snapshot["status"] == "applied" for snapshot in stack)


def test_backup_kept_when_trash_fails(tmp_path: Path, fake_trash):
    fake_trash.fail = True
    backup = _overwrite_then_more(tmp_path, MAX_HISTORY_STACK)

    assert backup.read_text(encoding="utf-8") == "old version"
    stack = HistoryManager(tmp_path).load_stack()
    # The snapshot that owns the backup stays, so the stack runs over the cap.
    assert len(stack) == MAX_HISTORY_STACK + 1
    assert stack[0]["operations"][0]["backup"] == str(backup)

    # Once the Trash works again, the next save sends it there.
    fake_trash.fail = False
    loose = tmp_path / "later.txt"
    loose.write_text("later", encoding="utf-8")
    assert execute_plan(
        build_plan(tmp_path, [(loose, tmp_path / "Documents" / loose.name, "Documents")]),
        dry_run=False,
    ).ok
    assert not backup.exists()
    assert len(HistoryManager(tmp_path).load_stack()) == MAX_HISTORY_STACK


def test_corrupt_history_fails_closed(tmp_path: Path):
    history_path = tmp_path / HISTORY_FILENAME
    history_path.write_text("{", encoding="utf-8")
    note = tmp_path / "note.txt"
    note.write_text("note", encoding="utf-8")
    plan = build_plan(tmp_path, [(note, tmp_path / "Documents" / "note.txt", "Documents")])

    for dry_run in (True, False):
        result = execute_plan(plan, dry_run=dry_run)
        assert not result.ok
        assert result.errors[0] == (
            f"undo history at {history_path} is unreadable; nothing was changed. "
            "Move it aside or run `file-organiser doctor`."
        )
    undone = undo_latest(tmp_path)
    assert not undone.ok and "is unreadable" in undone.errors[0]
    hm = HistoryManager(tmp_path)
    with pytest.raises(HistoryError):
        hm.save([(tmp_path / "x", tmp_path / "y")])
    with pytest.raises(HistoryError):
        hm.pop()

    assert note.read_text(encoding="utf-8") == "note"
    assert not (tmp_path / "Documents").exists()
    assert history_path.read_bytes() == b"{"


@pytest.mark.parametrize("content", ['{"version": 3}', '"text"', '{"stack": {}}', "[1, 2]"])
def test_wrong_shape_history_is_unreadable(tmp_path: Path, content: str):
    (tmp_path / HISTORY_FILENAME).write_text(content, encoding="utf-8")
    with pytest.raises(HistoryError):
        HistoryManager(tmp_path).load_stack()


def test_list_snapshots_reports_status_origin_and_bytes(tmp_path: Path):
    note = tmp_path / "note.txt"
    note.write_text("12345", encoding="utf-8")
    assert execute_plan(
        build_plan(tmp_path, [(note, tmp_path / "Documents" / "note.txt", "Documents")]),
        dry_run=False,
        origin="organize",
    ).ok
    (row,) = HistoryManager(tmp_path).list_snapshots()
    assert row["status"] == "applied" and row["origin"] == "organize"
    assert row["count"] == 1 and row["bytes"] == 5 and len(row["id"]) == 32


def test_doctor_fails_on_unreadable_history(tmp_path: Path):
    from rich.console import Console

    from file_organiser.doctor import doctor_folder

    (tmp_path / HISTORY_FILENAME).write_text("{", encoding="utf-8")
    console = Console(record=True, width=200, force_terminal=False)
    assert doctor_folder(tmp_path, console) == 1
    report = console.export_text()
    assert "unreadable" in report and "fail" in report
    assert (tmp_path / HISTORY_FILENAME).read_text(encoding="utf-8") == "{"
