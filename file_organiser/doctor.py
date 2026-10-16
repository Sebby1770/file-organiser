"""Folder health check: config, history, journal, lock, permissions, files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Tuple

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .history import HISTORY_FILENAME, HistoryError, HistoryManager
from .journal import JournalError, find_interrupted, recover
from .rules import discover_config, load_rules
from .scanner import iter_files
from .transaction import LOCK_FILENAME, FolderBusyError, FolderLock


def os_writable(folder: Path) -> bool:
    probe = folder / ".file-organiser-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def doctor_folder(folder: Path, console: Console) -> int:
    """Print a desk-style diagnostic. Returns 0 if the folder looks usable."""
    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]not a directory:[/red] {folder}")
        return 1

    table = Table(title=f"doctor · {folder}", header_style="bold cyan")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Detail")

    writable = os_writable(folder)
    table.add_row("writable", "ok" if writable else "fail", "can create files" if writable else "permission denied")

    cfg = discover_config()
    rules = load_rules(cfg)
    table.add_row("rules", "ok", f"{len(rules)} categories · {cfg or 'built-in'}")

    healthy = writable
    history_ok, history_detail = _history_row(folder)
    table.add_row("history", "ok" if history_ok else "fail", history_detail)
    healthy = healthy and history_ok

    journal_status, journal_detail = _journal_row(folder, history_ok)
    table.add_row("journal", journal_status, journal_detail)
    healthy = healthy and journal_status == "ok"

    lock_status, lock_detail = _lock_row(folder)
    table.add_row("lock", lock_status, lock_detail)

    files = list(iter_files(folder, recursive=True, skip_category_folders=False, guards=False))
    empty = 0
    for path in files:
        try:
            if path.is_file() and path.stat().st_size == 0:
                empty += 1
        except OSError:
            continue
    table.add_row("files", "ok", f"{len(files)} scanned, {empty} empty")

    console.print(table)
    return 0 if healthy else 1


def _history_row(folder: Path) -> Tuple[bool, str]:
    hist = folder / HISTORY_FILENAME
    try:
        snaps = HistoryManager(folder).list_snapshots()
    except HistoryError as exc:
        return False, escape(
            f"{hist.name} is unreadable ({exc.reason}). Undo and organise refuse "
            f"until it is fixed: move it aside, e.g. rename it to {hist.name}.broken, "
            "and the next run starts a fresh history."
        )
    if not snaps:
        return True, "no undo history yet"
    interrupted = sum(1 for snap in snaps if snap["status"] == "interrupted")
    detail = f"{len(snaps)} snapshot(s) · {hist.name}"
    if interrupted:
        detail += f" · {interrupted} recovered from an interruption"
    return True, escape(detail)


def _journal_row(folder: Path, history_ok: bool) -> Tuple[str, str]:
    try:
        pending = find_interrupted(folder)
    except JournalError as exc:
        return "fail", escape(str(exc))
    if not pending:
        return "ok", "no interrupted transaction"
    if not history_ok:
        return "fail", escape(
            f"{len(pending)} interrupted transaction journal(s); fix the history first"
        )
    try:
        snapshot = recover(folder, HistoryManager(folder), dry_run=True)
    except (JournalError, HistoryError) as exc:
        return "fail", escape(str(exc))
    if snapshot is None:
        return "ok", "a leftover journal with nothing to recover; the next run removes it"
    moved = len(snapshot.get("moves") or [])
    return "fail", escape(
        f"interrupted transaction {str(snapshot.get('id'))[:8]}: {moved} file(s) had "
        f"moved. Review with `file-organiser undo {folder} --dry-run`, put them back "
        f"with `file-organiser undo {folder}`; the next apply also records it in history."
    )


def _lock_row(folder: Path) -> Tuple[str, str]:
    lock_path = folder / LOCK_FILENAME
    try:
        with FolderLock(folder):
            pass
    except FolderBusyError:
        holder = ""
        try:
            pid = json.loads(lock_path.read_text(encoding="utf-8")).get("pid")
            holder = f" (pid {int(pid)})"
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return "busy", f"held by a running file-organiser process{holder}"
    except (OSError, ValueError) as exc:
        return "fail", escape(f"cannot check the lock: {exc}")
    return "ok", "free"
