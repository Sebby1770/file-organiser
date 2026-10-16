"""--keep-structure, --duplicates skip, --max-files and --prune-empty."""
from __future__ import annotations

from io import StringIO
from pathlib import Path

from rich.console import Console

from file_organiser.organizer import (
    SKIP_DUPLICATE,
    organize_outcome,
    plan_moves_detailed,
    undo_outcome,
)
from file_organiser.rules import DEFAULT_RULES


def _console() -> Console:
    return Console(file=StringIO(), force_terminal=False, width=200)


def _output(console: Console) -> str:
    return console.file.getvalue()  # type: ignore[attr-defined]


def test_keep_structure_nests_relative_parent(tmp_path: Path):
    (tmp_path / "work" / "2026").mkdir(parents=True)
    (tmp_path / "work" / "2026" / "invoice.pdf").write_bytes(b"%PDF")
    (tmp_path / "top.pdf").write_bytes(b"%PDF top")

    outcome = organize_outcome(
        tmp_path, DEFAULT_RULES, _console(), recursive=True, keep_structure=True
    )

    assert outcome.ok and outcome.completed == 2
    assert (tmp_path / "Documents" / "work" / "2026" / "invoice.pdf").exists()
    assert (tmp_path / "Documents" / "top.pdf").exists()
    # Undo puts both back and removes only the folders it made.
    assert undo_outcome(tmp_path, _console(), quiet=True).ok
    assert (tmp_path / "work" / "2026" / "invoice.pdf").exists()
    assert not (tmp_path / "Documents").exists()


def test_keep_structure_without_recursive_is_noop(tmp_path: Path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "nested.pdf").write_bytes(b"%PDF")
    (tmp_path / "top.pdf").write_bytes(b"%PDF")
    console = _console()

    outcome = organize_outcome(tmp_path, DEFAULT_RULES, console, keep_structure=True)

    assert outcome.ok
    assert "--keep-structure only applies with --recursive" in _output(console)
    assert (tmp_path / "Documents" / "top.pdf").exists()
    assert (tmp_path / "sub" / "nested.pdf").exists()


def test_duplicates_skip_leaves_identical_copy_in_place(tmp_path: Path):
    (tmp_path / "a.txt").write_text("same words", encoding="utf-8")
    (tmp_path / "b.txt").write_text("same words", encoding="utf-8")
    (tmp_path / "c.txt").write_text("other text", encoding="utf-8")  # same size
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "filed.txt").write_text("already in", encoding="utf-8")
    (tmp_path / "d.txt").write_text("already in", encoding="utf-8")
    # Empty files are never treated as copies of each other.
    (tmp_path / "e1.txt").write_text("", encoding="utf-8")
    (tmp_path / "e2.txt").write_text("", encoding="utf-8")

    plan = plan_moves_detailed(tmp_path, DEFAULT_RULES, duplicates="skip")
    reasons = {path.name: reason for path, reason in plan.skipped}
    assert reasons == {
        "b.txt": "duplicate of a.txt",
        "d.txt": "duplicate of Documents/filed.txt",
    }
    assert plan.skip_summary == {SKIP_DUPLICATE: 2}

    outcome = organize_outcome(tmp_path, DEFAULT_RULES, _console(), duplicates="skip")
    assert outcome.ok and outcome.completed == 4
    # The copies stay exactly where they were; nothing is deleted.
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "same words"
    assert (tmp_path / "d.txt").read_text(encoding="utf-8") == "already in"
    assert (tmp_path / "Documents" / "a.txt").exists()
    assert (tmp_path / "Documents" / "c.txt").exists()
    assert (tmp_path / "Documents" / "e2.txt").exists()

    # The default still files every copy.
    (tmp_path / "x.txt").write_text("same words", encoding="utf-8")
    assert organize_outcome(tmp_path, DEFAULT_RULES, _console()).completed == 3


def test_max_files_truncates_deterministically_and_records_total(tmp_path: Path):
    for name in ("e.pdf", "B.pdf", "a.pdf", "d.pdf", "c.pdf"):
        (tmp_path / name).write_bytes(b"%PDF " + name.encode())
    console = _console()

    first = plan_moves_detailed(tmp_path, DEFAULT_RULES, max_files=2)
    again = plan_moves_detailed(tmp_path, DEFAULT_RULES, max_files=2)
    assert [s.name for s, _d, _c in first.rows] == ["a.pdf", "B.pdf"]
    assert first.pairs == again.pairs
    assert first.truncated == {"limit": 2, "total": 5}

    outcome = organize_outcome(tmp_path, DEFAULT_RULES, console, max_files=2)
    assert outcome.completed == 2 and outcome.truncated == {"limit": 2, "total": 5}
    assert "Planned 2 of 5 files; run again to continue." in _output(console)

    second = organize_outcome(tmp_path, DEFAULT_RULES, _console(), max_files=2)
    assert [src.name for src, _d, _c in second.rows] == ["c.pdf", "d.pdf"]
    last = organize_outcome(tmp_path, DEFAULT_RULES, _console(), max_files=2)
    assert last.truncated is None and last.completed == 1


def test_prune_empty_keeps_preexisting_empty_dirs(tmp_path: Path):
    (tmp_path / "inbox" / "sub").mkdir(parents=True)
    (tmp_path / "inbox" / "sub" / "photo.png").write_bytes(b"\x89PNG")
    (tmp_path / "inbox" / "keep-me").mkdir()  # empty before the run
    (tmp_path / "empty-top").mkdir()  # empty before the run
    (tmp_path / "solo").mkdir()
    (tmp_path / "solo" / "song.mp3").write_bytes(b"ID3")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "x.txt").write_text("x", encoding="utf-8")

    outcome = organize_outcome(
        tmp_path, DEFAULT_RULES, _console(), recursive=True, prune_empty=True
    )

    assert outcome.ok and outcome.completed == 2
    assert not (tmp_path / "inbox" / "sub").exists()
    assert not (tmp_path / "solo").exists()
    assert (tmp_path / "inbox" / "keep-me").is_dir()
    assert (tmp_path / "inbox").is_dir()
    assert (tmp_path / "empty-top").is_dir()
    assert (tmp_path / ".hidden" / "x.txt").exists()
    assert tmp_path.is_dir()


def test_prune_empty_does_nothing_on_a_dry_run(tmp_path: Path):
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "photo.png").write_bytes(b"\x89PNG")
    outcome = organize_outcome(
        tmp_path, DEFAULT_RULES, _console(), recursive=True, prune_empty=True, dry_run=True
    )
    assert outcome.ok
    assert (tmp_path / "inbox" / "photo.png").exists()
