"""rename runs through the crash-safe transaction engine."""
from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

import file_organiser.transaction as transaction
from file_organiser import fsops
from file_organiser.cli import main
from file_organiser.history import HISTORY_FILENAME, HistoryManager
from file_organiser.organizer import history_entries, undo_outcome
from file_organiser.rename import SKIP_CASE_ONLY, plan_renames, rename_outcome


def _console() -> Console:
    return Console(file=StringIO(), force_terminal=False, width=200)


def test_rename_records_history_with_origin_rename_and_undoes(tmp_path: Path):
    (tmp_path / "My Photo.JPG").write_bytes(b"one")
    (tmp_path / "Other File.txt").write_bytes(b"two")

    outcome = rename_outcome(tmp_path, _console(), slug=True, apply=True)

    assert outcome.ok and outcome.completed == 2
    assert (tmp_path / "my-photo.jpg").read_bytes() == b"one"
    entry = history_entries(tmp_path)[0]
    assert entry["origin"] == "rename" and entry["mode"] == "rename"
    assert entry["undo"] == "undo ready"
    snapshot = HistoryManager(tmp_path).peek()
    assert snapshot is not None and "result_state" in snapshot["operations"][0]

    assert undo_outcome(tmp_path, _console(), quiet=True).ok
    assert (tmp_path / "My Photo.JPG").read_bytes() == b"one"
    assert (tmp_path / "Other File.txt").read_bytes() == b"two"
    assert not (tmp_path / HISTORY_FILENAME).exists()


def test_rename_never_overwrites_concurrent_destination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "Report Final.pdf").write_bytes(b"mine")
    real_execute = transaction.execute_plan

    def racing_execute(plan, **kwargs):
        # Another program saves a file under the planned name in between.
        (tmp_path / "report-final.pdf").write_bytes(b"theirs")
        return real_execute(plan, **kwargs)

    monkeypatch.setattr(transaction, "execute_plan", racing_execute)
    outcome = rename_outcome(tmp_path, _console(), slug=True, apply=True)

    assert not outcome.ok
    assert (tmp_path / "Report Final.pdf").read_bytes() == b"mine"
    assert (tmp_path / "report-final.pdf").read_bytes() == b"theirs"
    assert not (tmp_path / HISTORY_FILENAME).exists()


def test_rename_rolls_back_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "A One.txt").write_bytes(b"1")
    (tmp_path / "B Two.txt").write_bytes(b"2")
    real_move = fsops.move_no_overwrite
    calls = []

    def fail_second(source, destination, **kwargs):
        calls.append(source)
        if len(calls) == 2:
            raise OSError("simulated disk failure")
        return real_move(source, destination, **kwargs)

    monkeypatch.setattr(fsops, "move_no_overwrite", fail_second)
    outcome = rename_outcome(tmp_path, _console(), slug=True, apply=True)

    assert not outcome.ok and outcome.result is not None and outcome.result.rolled_back
    assert sorted(p.name for p in tmp_path.iterdir() if not p.name.startswith(".")) == [
        "A One.txt",
        "B Two.txt",
    ]
    assert not (tmp_path / HISTORY_FILENAME).exists()
    monkeypatch.setattr(fsops, "move_no_overwrite", real_move)
    assert main(["rename", str(tmp_path), "--slug", "--apply", "-q"]) == 0


def _case_insensitive(folder: Path) -> bool:
    probe = folder / "CaseProbe"
    probe.write_text("x", encoding="utf-8")
    try:
        return (folder / "caseprobe").exists()
    finally:
        probe.unlink()


def test_case_only_rename_is_skipped_on_case_insensitive_volume(tmp_path: Path):
    if not _case_insensitive(tmp_path):
        pytest.skip("the temporary folder is on a case-sensitive volume")
    photo = tmp_path / "Photo.JPG"
    photo.write_bytes(b"img")
    skipped = []

    assert plan_renames(tmp_path, slug=True, skipped=skipped) == []
    assert skipped == [(photo, SKIP_CASE_ONLY)]
    outcome = rename_outcome(tmp_path, _console(), slug=True, apply=True)
    assert outcome.ok and outcome.completed == 0
    assert [p.name for p in tmp_path.iterdir()] == ["Photo.JPG"]


def test_rename_collisions_are_reserved_case_insensitively(tmp_path: Path):
    (tmp_path / "A.txt").write_bytes(b"a")
    (tmp_path / "b.txt").write_bytes(b"b")
    # {n} would give both "file.txt"; the second gets a counter.
    pairs = plan_renames(tmp_path, pattern="file{ext}")
    assert [dest.name for _src, dest in pairs] == ["file.txt", "file_1.txt"]
    (tmp_path / "FILE_2.txt").write_bytes(b"existing")
    (tmp_path / "c.txt").write_bytes(b"c")
    names = [dest.name for _src, dest in plan_renames(tmp_path, pattern="file_2{ext}", match="c.txt")]
    assert names == ["file_2_1.txt"]


def test_rename_apply_exits_1_on_refusal(tmp_path: Path):
    (tmp_path / "Some File.txt").write_bytes(b"x")
    (tmp_path / HISTORY_FILENAME).write_text("{not json", encoding="utf-8")
    assert main(["rename", str(tmp_path), "--slug", "--apply", "-q"]) == 1
    assert (tmp_path / "Some File.txt").exists()
