"""Adversarial coverage for fingerprinted plans and filesystem transactions."""
from __future__ import annotations

import errno
import os
import time
import unicodedata
from pathlib import Path

import pytest
from rich.console import Console

from file_organiser import fsops
from file_organiser.organizer import build_preview_plan
from file_organiser.rules import DEFAULT_RULES, available_profiles, load_rules
from file_organiser.transaction import (
    FolderBusyError,
    FolderLock,
    PlanError,
    build_plan,
    execute_plan,
    read_plan,
    undo_latest,
    write_plan,
)
from tests.helpers import HOLD_LOCK, run_python, spawn_python


def _plan_for(folder: Path, *, content_hash: bool = True, on_conflict: str = "rename"):
    source = folder / "note.txt"
    source.write_text("original", encoding="utf-8")
    return build_preview_plan(
        folder,
        DEFAULT_RULES,
        content_hash=content_hash,
        on_conflict=on_conflict,
    )


def test_fingerprinted_plan_apply_and_undo_roundtrip(tmp_path: Path):
    plan = _plan_for(tmp_path)
    assert plan["schema"] == "file-organiser/plan"
    assert plan["version"] == 2
    assert plan["verification"] == "sha256"

    plan_path = tmp_path.parent / "note-plan.json"
    write_plan(plan_path, plan)
    persisted = read_plan(plan_path)

    dry = execute_plan(persisted, dry_run=True)
    assert dry.ok and dry.completed == 1
    assert (tmp_path / "note.txt").exists()

    applied = execute_plan(persisted, dry_run=False)
    assert applied.ok and applied.completed == 1
    destination = tmp_path / "Documents" / "note.txt"
    assert destination.read_text(encoding="utf-8") == "original"
    assert not (tmp_path / "note.txt").exists()

    from file_organiser.history import HistoryManager

    history = HistoryManager(tmp_path).peek()
    assert history and history["id"] == applied.transaction_id

    from file_organiser.transaction import undo_latest

    undone = undo_latest(tmp_path)
    assert undone.ok and undone.completed == 1
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "original"
    assert not destination.exists()


def test_plan_rejects_content_drift_before_mutation(tmp_path: Path):
    plan = _plan_for(tmp_path, content_hash=True)
    (tmp_path / "note.txt").write_text("changed", encoding="utf-8")

    result = execute_plan(plan, dry_run=False)
    assert not result.ok
    assert "changed since plan" in result.errors[0]
    assert (tmp_path / "note.txt").exists()
    assert not (tmp_path / "Documents" / "note.txt").exists()


def test_plan_rejects_destination_traversal(tmp_path: Path):
    plan = _plan_for(tmp_path)
    plan["files"][0]["destination"] = str(tmp_path.parent / "escaped.txt")

    result = execute_plan(plan, dry_run=True)
    assert not result.ok
    assert "outside selected folder" in result.errors[0]
    assert not (tmp_path.parent / "escaped.txt").exists()


def test_failed_batch_rolls_back_completed_moves(tmp_path: Path, monkeypatch):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("1", encoding="utf-8")
    second.write_text("2", encoding="utf-8")
    plan = build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True)

    from file_organiser import fsops

    # Moves go through the engine's no-overwrite primitive.
    real_move = fsops.move_no_overwrite
    calls = 0

    def fail_second_move(source, destination, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated disk failure")
        return real_move(source, destination, **kwargs)

    monkeypatch.setattr(fsops, "move_no_overwrite", fail_second_move)
    result = execute_plan(plan, dry_run=False)

    assert not result.ok and result.rolled_back
    assert all(path.exists() for path in (first, second))
    assert not (tmp_path / "Documents" / "first.txt").exists()
    assert not (tmp_path / "Documents" / "second.txt").exists()
    assert not (tmp_path / ".organizer_history.json").exists()


def test_overwrite_keeps_backup_for_safe_undo(tmp_path: Path):
    source = tmp_path / "source.txt"
    destination = tmp_path / "Documents" / "source.txt"
    source.write_text("new", encoding="utf-8")
    destination.parent.mkdir()
    destination.write_text("old", encoding="utf-8")
    plan = build_plan(
        tmp_path,
        [(source, destination, "Documents")],
        mode="move",
        on_conflict="overwrite",
        content_hash=True,
    )

    applied = execute_plan(plan, dry_run=False)
    assert applied.ok
    assert destination.read_text(encoding="utf-8") == "new"

    from file_organiser.transaction import undo_latest

    undone = undo_latest(tmp_path)
    assert undone.ok
    assert source.read_text(encoding="utf-8") == "new"
    assert destination.read_text(encoding="utf-8") == "old"


def test_named_profiles_are_discoverable_and_complete():
    profiles = available_profiles()
    names = {profile["name"] for profile in profiles}
    assert {"standard", "downloads", "minimal"}.issubset(names)
    minimal = load_rules(profile="minimal")
    assert ".pdf" in minimal["Documents"]
    assert ".png" in minimal["Media"]


def test_folder_lock_is_valid_and_excludes_concurrent_transactions(tmp_path: Path):
    with FolderLock(tmp_path):
        lock_data = (tmp_path / ".file-organiser.lock").read_text(encoding="utf-8")
        assert '"pid"' in lock_data and '"created_at"' in lock_data
        try:
            with FolderLock(tmp_path):
                raise AssertionError("a second transaction acquired the lock")
        except FolderBusyError:
            pass
    assert not (tmp_path / ".file-organiser.lock").exists()

    # A lock file that no process holds is reclaimed at once, whatever it
    # contains: the OS lock, not the file, is what excludes others.
    (tmp_path / ".file-organiser.lock").write_text("{", encoding="utf-8")
    with FolderLock(tmp_path):
        pass
    assert not (tmp_path / ".file-organiser.lock").exists()

    # A lock held by another process is busy.
    holder = spawn_python(HOLD_LOCK, str(tmp_path))
    try:
        assert holder.stdout.readline().strip() == "locked"
        try:
            with FolderLock(tmp_path):
                raise AssertionError("acquired a lock another process holds")
        except FolderBusyError:
            pass
    finally:
        holder.stdin.close()
        holder.wait(timeout=30)
    with FolderLock(tmp_path):
        pass


def test_empty_plan_is_a_successful_noop_without_history(tmp_path: Path):
    plan = build_plan(tmp_path, [])
    result = execute_plan(plan, dry_run=False)
    assert result.ok and result.completed == 0
    assert not (tmp_path / ".organizer_history.json").exists()


def test_cli_plan_validate_then_commit(tmp_path: Path, capsys):
    from file_organiser.cli import main

    source = tmp_path / "invoice.pdf"
    source.write_text("invoice", encoding="utf-8")
    plan_path = tmp_path.parent / "invoice-plan.json"

    assert main([
        "plan",
        str(tmp_path),
        "--profile",
        "standard",
        "--output",
        str(plan_path),
    ]) == 0
    assert plan_path.exists()
    assert main(["apply", str(plan_path)]) == 0
    assert source.exists()
    assert main(["apply", str(plan_path), "--apply"]) == 0
    assert (tmp_path / "Documents" / "invoice.pdf").exists()
    assert not source.exists()
    capsys.readouterr()


# ---------------------------------------------------------------------------
# 5.0: crash-safe engine
# ---------------------------------------------------------------------------

THREE = {"a.pdf": b"%PDF a", "b.jpg": b"jpg b", "c.mp3": b"ID3 c"}


def _three(folder: Path) -> None:
    for name, data in THREE.items():
        (folder / name).write_bytes(data)


def _fail_on_call(monkeypatch, number: int) -> None:
    real = fsops.move_no_overwrite
    calls = []

    def failing(source, destination, **kwargs):
        calls.append(destination)
        if len(calls) == number:
            raise OSError("simulated failure")
        return real(source, destination, **kwargs)

    monkeypatch.setattr(fsops, "move_no_overwrite", failing)


def test_undo_keeps_user_empty_dirs_and_git_repo(tmp_path: Path):
    from file_organiser.cli import main

    (tmp_path / "EmptyPlaceholder").mkdir()
    (tmp_path / "proj" / ".git" / "refs").mkdir(parents=True)
    (tmp_path / "proj" / ".git" / "objects").mkdir()
    _three(tmp_path)

    assert main(["organize", str(tmp_path), "--apply", "-q"]) == 0
    assert (tmp_path / "Documents" / "a.pdf").exists()
    assert main(["undo", str(tmp_path), "-q"]) == 0

    for name, data in THREE.items():
        assert (tmp_path / name).read_bytes() == data
    assert (tmp_path / "EmptyPlaceholder").is_dir()
    assert (tmp_path / "proj" / ".git" / "refs").is_dir()
    assert (tmp_path / "proj" / ".git" / "objects").is_dir()
    for name in ("Documents", "Images", "Audio"):
        assert not (tmp_path / name).exists()


def test_rollback_removes_only_created_dirs(tmp_path: Path, monkeypatch):
    (tmp_path / "Images").mkdir()  # the user's own, empty
    _three(tmp_path)
    plan = build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True)
    _fail_on_call(monkeypatch, 3)

    result = execute_plan(plan, dry_run=False)
    assert not result.ok and result.rolled_back
    for name, data in THREE.items():
        assert (tmp_path / name).read_bytes() == data
    assert (tmp_path / "Images").is_dir()
    assert not (tmp_path / "Documents").exists()
    assert not (tmp_path / "Audio").exists()
    assert not (tmp_path / ".organizer_history.json").exists()
    assert not (tmp_path / ".file-organiser").exists()


@pytest.mark.parametrize("strategy", sorted(fsops.STRATEGY_NAMES))
def test_concurrent_destination_is_never_overwritten(tmp_path: Path, monkeypatch, strategy):
    if strategy == "rename-noreplace" and not fsops.noreplace_rename_available():
        pytest.skip("no atomic no-replace rename on this platform")
    note = tmp_path / "note.txt"
    note.write_text("mine", encoding="utf-8")
    plan = build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True)
    real = fsops.STRATEGY_NAMES[strategy]

    def racing(src, dst, *args):
        # Another program writes the destination after every check passed.
        dst.write_text("theirs", encoding="utf-8")
        return real(src, dst, *args)

    monkeypatch.setattr(fsops, "_STRATEGIES", (racing,))
    result = execute_plan(plan, dry_run=False)
    assert not result.ok and result.rolled_back
    assert note.read_text(encoding="utf-8") == "mine"
    assert (tmp_path / "Documents" / "note.txt").read_text(encoding="utf-8") == "theirs"


@pytest.mark.parametrize("strategy", sorted(fsops.STRATEGY_NAMES))
def test_each_move_strategy_round_trips(tmp_path: Path, monkeypatch, strategy):
    if strategy == "rename-noreplace" and not fsops.noreplace_rename_available():
        pytest.skip("no atomic no-replace rename on this platform")
    real = fsops.STRATEGY_NAMES[strategy]
    used = []

    def counted(*args):
        used.append(args[1])
        return real(*args)

    monkeypatch.setattr(fsops, "_STRATEGIES", (counted,))
    _three(tmp_path)
    mtimes = {name: (tmp_path / name).stat().st_mtime_ns for name in THREE}
    plan = build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True)

    applied = execute_plan(plan, dry_run=False)
    assert applied.ok, applied.errors
    assert (tmp_path / "Images" / "b.jpg").read_bytes() == THREE["b.jpg"]
    undone = undo_latest(tmp_path)
    assert undone.ok, undone.errors
    assert len(used) == 6  # three moves out, three back
    for name, data in THREE.items():
        assert (tmp_path / name).read_bytes() == data
        assert (tmp_path / name).stat().st_mtime_ns == mtimes[name]
    assert not (tmp_path / ".file-organiser").exists()


def test_hardlink_unsupported_falls_back_to_verified_copy(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        fsops, "_STRATEGIES", (fsops._strategy_link, fsops._strategy_copy)
    )

    def no_links(*_args, **_kwargs):
        raise OSError(errno.EPERM, "hard links are not supported here")

    monkeypatch.setattr(os, "link", no_links)
    note = tmp_path / "note.txt"
    note.write_text("original", encoding="utf-8")
    inode = note.stat().st_ino
    plan = build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True)

    result = execute_plan(plan, dry_run=False)
    assert result.ok, result.errors
    moved = tmp_path / "Documents" / "note.txt"
    assert moved.read_text(encoding="utf-8") == "original"
    assert moved.stat().st_ino != inode  # a verified copy, not a rename
    assert not note.exists()
    assert undo_latest(tmp_path).ok
    assert note.read_text(encoding="utf-8") == "original"


def test_source_replaced_during_move_is_preserved(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(fsops, "_STRATEGIES", (fsops._strategy_link,))
    note = tmp_path / "note.txt"
    note.write_text("original", encoding="utf-8")
    plan = build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True)
    real_link = fsops._hardlink

    def link_then_swap(src, dst):
        real_link(src, dst)
        replacement = tmp_path / "incoming.tmp"
        replacement.write_text("replacement", encoding="utf-8")
        os.replace(replacement, src)  # another program swaps the source

    monkeypatch.setattr(fsops, "_hardlink", link_then_swap)
    result = execute_plan(plan, dry_run=False)
    assert not result.ok
    assert "was replaced while it was being moved" in result.errors[0]
    # Neither version is lost: the new file stays put, the planned one moved.
    assert note.read_text(encoding="utf-8") == "replacement"
    assert (tmp_path / "Documents" / "note.txt").read_text(encoding="utf-8") == "original"
    assert not (tmp_path / ".file-organiser" / "quarantine").exists()


def test_undo_dry_run_lists_every_conflict(tmp_path: Path):
    for name in ("one.txt", "two.txt", "three.txt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    assert execute_plan(
        build_preview_plan(tmp_path, DEFAULT_RULES, content_hash=True), dry_run=False
    ).ok
    (tmp_path / "Documents" / "one.txt").write_text("edited", encoding="utf-8")
    (tmp_path / "Documents" / "three.txt").write_text("edited too", encoding="utf-8")

    preview = undo_latest(tmp_path, dry_run=True)
    assert not preview.ok
    assert sorted(preview.conflicts) == [
        "Documents/one.txt: organized file changed since apply",
        "Documents/three.txt: organized file changed since apply",
    ]

    refused = undo_latest(tmp_path)
    assert not refused.ok and not refused.rolled_back
    assert len(refused.conflicts) == 2
    assert (tmp_path / "Documents" / "two.txt").exists()  # nothing was undone
    assert not (tmp_path / "two.txt").exists()


def test_casefold_and_nfc_destinations_are_reserved(tmp_path: Path):
    nfc = unicodedata.normalize("NFC", "caf\u00e9.pdf")
    nfd = unicodedata.normalize("NFD", "caf\u00e9.pdf")
    for folder, name, data in (
        ("a", "Report.pdf", b"A"),
        ("b", "report.pdf", b"B"),
        ("c", nfc, b"C"),
        ("d", nfd, b"D"),
    ):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).write_bytes(data)

    plan = build_preview_plan(tmp_path, DEFAULT_RULES, recursive=True, content_hash=True)
    names = [Path(row["destination"]).name for row in plan["files"]]
    keys = {unicodedata.normalize("NFC", name).casefold() for name in names}
    assert len(keys) == 4, names
    assert names[:2] == ["Report.pdf", "report (1).pdf"]

    result = execute_plan(plan, dry_run=False)
    assert result.ok, result.errors
    contents = sorted(path.read_bytes() for path in (tmp_path / "Documents").iterdir())
    assert contents == [b"A", b"B", b"C", b"D"]

    # A hand-written plan cannot ask for two names a volume would merge.
    (tmp_path / "x.pdf").write_bytes(b"x")
    (tmp_path / "y.pdf").write_bytes(b"y")
    with pytest.raises(PlanError, match="more than once"):
        build_plan(
            tmp_path,
            [
                (tmp_path / "x.pdf", tmp_path / "Out" / "Same.pdf", "Out"),
                (tmp_path / "y.pdf", tmp_path / "Out" / "same.pdf", "Out"),
            ],
        )


def test_collision_counter_continues_existing_suffix(tmp_path: Path):
    docs = tmp_path / "Documents"
    docs.mkdir()
    (docs / "notes (1).txt").write_text("existing", encoding="utf-8")
    (docs / "plan.txt").write_text("existing", encoding="utf-8")
    (docs / "plan (1).txt").write_text("existing", encoding="utf-8")
    (tmp_path / "notes (1).txt").write_text("incoming", encoding="utf-8")
    (tmp_path / "plan.txt").write_text("incoming", encoding="utf-8")

    plan = build_preview_plan(tmp_path, DEFAULT_RULES)
    names = sorted(Path(row["destination"]).name for row in plan["files"])
    assert names == ["notes (2).txt", "plan (2).txt"]


def test_lock_released_when_holder_process_dies(tmp_path: Path):
    proc = run_python(
        """
        import os, sys
        from pathlib import Path
        from file_organiser.transaction import FolderLock
        lock = FolderLock(Path(sys.argv[1]))
        lock.__enter__()
        os._exit(9)  # killed while holding the lock
        """,
        str(tmp_path),
    )
    assert proc.returncode == 9, proc.stderr
    assert (tmp_path / ".file-organiser.lock").exists()

    started = time.monotonic()
    with FolderLock(tmp_path):
        pass
    assert time.monotonic() - started < 2
    assert not (tmp_path / ".file-organiser.lock").exists()


def test_symlinked_lock_file_is_refused(tmp_path: Path):
    target = tmp_path / "elsewhere"
    target.write_text("keep", encoding="utf-8")
    try:
        os.symlink(target, tmp_path / ".file-organiser.lock")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    from file_organiser.safety import SafetyError

    with pytest.raises(SafetyError, match="symlinked lock file"):
        with FolderLock(tmp_path):
            pass
    assert target.read_text(encoding="utf-8") == "keep"


def test_interactive_organize_accepts_age_filters(tmp_path: Path, monkeypatch):
    from file_organiser.organizer import organize

    (tmp_path / "mystery.zzz").write_text("x", encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda *_args: "")
    moved = organize(
        tmp_path,
        DEFAULT_RULES,
        Console(force_terminal=False, quiet=True),
        interactive=True,
        older_than=None,
        newer_than=3600,
        quiet=True,
    )
    assert moved == 1
    assert (tmp_path / "Other" / "mystery.zzz").exists()


def test_destination_never_takes_another_sources_name(tmp_path: Path):
    # On a case-sensitive volume "documents/notes.txt" can be a source while
    # "Documents/notes.txt" is planned; the names would merge elsewhere, so
    # the planner treats every source name as taken.
    from file_organiser.organizer import _reserve_destination
    from file_organiser.safety import reservation_key

    planned = {reservation_key(tmp_path / "documents" / "notes.txt")}
    chosen = _reserve_destination(tmp_path / "Documents" / "notes.txt", planned, "rename")
    assert chosen == tmp_path / "Documents" / "notes (1).txt"
    assert _reserve_destination(tmp_path / "Documents" / "Notes.TXT", planned, "skip") is None
