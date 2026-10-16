"""Write-ahead journal that makes an interrupted transaction recoverable.

Before ``execute_plan`` touches anything it writes a ``begin`` record listing
every planned operation to ``<root>/.file-organiser/journal/<id>.jsonl``.
Each folder is journalled before it is created, each overwrite backup before
it is made, each copy fallback before it starts, and each finished operation
after it completes. ``commit`` follows the history write, and then the
journal is removed.

If the process is killed or crashes part-way, the next ``apply`` or ``undo``
in that folder finds the journal and :func:`recover` turns it into an undo
history snapshot with ``status: "interrupted"``, built from what is actually
on disk. Records are flushed one by one and fsynced at the start, every
:data:`FSYNC_EVERY` records and at commit. That covers a process that stops
unexpectedly; it is not a promise of durability across power loss.

Journal files live inside the user's folder and are treated as untrusted:
every path goes through the same containment and symlink checks as a plan.
"""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import fsops
from .history import HistoryManager
from .safety import (
    SafetyError,
    ensure_no_symlink_components,
    is_within,
    resolved_root,
    validate_internal_path,
)
from .trash import TrashUnavailableError, trash_path

JOURNAL_SCHEMA = "file-organiser/journal"
JOURNAL_VERSION = 1
JOURNAL_DIRNAME = "journal"
FSYNC_EVERY = 64
INTERNAL_DIRNAME = ".file-organiser"
_ID = re.compile(r"^[0-9a-f]{32}$")
_MODES = {"move", "copy", "symlink"}
_CONFLICTS = {"rename", "skip", "overwrite"}


class JournalError(RuntimeError):
    """A journal exists but cannot be trusted. Nothing was changed."""

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(
            f"interrupted-transaction journal {path} is invalid ({reason}); "
            "nothing was changed. Move it aside or run `file-organiser doctor`."
        )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def journal_dir(root: Path) -> Path:
    return validate_internal_path(root, root / INTERNAL_DIRNAME / JOURNAL_DIRNAME)


def journal_path(root: Path, transaction_id: str) -> Path:
    if not _ID.match(transaction_id):
        raise SafetyError(f"invalid transaction id: {transaction_id!r}")
    return validate_internal_path(
        root, root / INTERNAL_DIRNAME / JOURNAL_DIRNAME / f"{transaction_id}.jsonl"
    )


def quarantine_dir(root: Path, transaction_id: str) -> Path:
    return validate_internal_path(
        root, root / INTERNAL_DIRNAME / "quarantine" / transaction_id
    )


class JournalWriter:
    """Append-only writer for one transaction's journal."""

    def __init__(self, root: Path, transaction_id: str) -> None:
        self.root = root
        self.transaction_id = transaction_id
        self.path = journal_path(root, transaction_id)
        self._handle: Any = None
        self._unsynced = 0

    def begin(
        self,
        *,
        plan_id: str,
        mode: str,
        on_conflict: str,
        origin: str,
        operations: List[Dict[str, Any]],
    ) -> None:
        directory = self.path.parent
        directory.mkdir(parents=True, exist_ok=True)
        validate_internal_path(self.root, directory)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.path, flags, 0o600)
        self._handle = os.fdopen(descriptor, "w", encoding="utf-8", newline="\n")
        self._write(
            {
                "type": "begin",
                "schema": JOURNAL_SCHEMA,
                "version": JOURNAL_VERSION,
                "kind": "apply",
                "transaction_id": self.transaction_id,
                "plan_id": plan_id,
                "mode": mode,
                "on_conflict": on_conflict,
                "origin": origin,
                "created_at": _utc_now(),
                "operations": operations,
            },
            sync=True,
        )
        fsops.fsync_dir(directory)

    def dir(self, index: int, rel_path: str) -> None:
        self._write({"type": "dir", "index": index, "path": rel_path})

    def backup(self, index: int) -> None:
        self._write({"type": "backup", "index": index}, sync=True)

    def copy(self, index: int) -> None:
        self._write({"type": "copy", "index": index}, sync=True)

    def done(self, index: int, result_state: Dict[str, Any]) -> None:
        self._write({"type": "done", "index": index, "result_state": result_state})

    def commit(self) -> None:
        self._write({"type": "commit"}, sync=True)
        self.discard()

    def discard(self) -> None:
        """Close and remove the journal (after commit or a clean rollback)."""
        self.close()
        try:
            os.unlink(self.path)  # our own journal file, never user data
        except FileNotFoundError:
            pass
        fsops.fsync_dir(self.path.parent)

    def close(self) -> None:
        if self._handle is not None:
            try:
                self._handle.flush()
                os.fsync(self._handle.fileno())
            except (OSError, ValueError):
                pass
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None

    def _write(self, record: Dict[str, Any], *, sync: bool = False) -> None:
        if self._handle is None:
            raise RuntimeError("journal is not open")
        self._handle.write(json.dumps(record, separators=(",", ":")) + "\n")
        self._handle.flush()
        self._unsynced += 1
        if sync or self._unsynced >= FSYNC_EVERY:
            os.fsync(self._handle.fileno())
            self._unsynced = 0


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def find_interrupted(root: Path) -> List[Path]:
    """Return journal files left by transactions that did not finish."""
    root = resolved_root(root)
    try:
        directory = journal_dir(root)
    except SafetyError as exc:
        raise JournalError(root / INTERNAL_DIRNAME / JOURNAL_DIRNAME, str(exc)) from exc
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        return []
    if not stat.S_ISDIR(info.st_mode):
        raise JournalError(directory, "the journal folder is not a folder")
    found = []
    for entry in os.scandir(directory):
        if not entry.name.endswith(".jsonl"):
            continue
        entry_info = entry.stat(follow_symlinks=False)
        if not stat.S_ISREG(entry_info.st_mode):
            raise JournalError(Path(entry.path), "not a regular file")
        found.append((entry_info.st_mtime_ns, entry.name, Path(entry.path)))
    return [path for _mtime, _name, path in sorted(found)]


def _int_index(record: Dict[str, Any], count: int, path: Path, line: int) -> int:
    index = record.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < count:
        raise JournalError(path, f"line {line} has an invalid operation index")
    return index


def read_journal(path: Path) -> Optional[Dict[str, Any]]:
    """Parse a journal. Returns None when its begin record never completed."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise JournalError(path, f"cannot read it: {exc}") from exc
    lines = raw.split(b"\n")
    torn_tail = not raw.endswith(b"\n")
    records: List[Dict[str, Any]] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line.decode("utf-8"))
        except ValueError as exc:
            if torn_tail and number == len(lines):
                break  # the process stopped mid-write; earlier records stand
            raise JournalError(path, f"line {number} is corrupt") from exc
        if not isinstance(record, dict):
            raise JournalError(path, f"line {number} is not an object")
        records.append(record)
    if not records:
        return None
    begin = records[0]
    if begin.get("type") != "begin":
        raise JournalError(path, "it does not start with a begin record")
    if begin.get("schema") != JOURNAL_SCHEMA or begin.get("version") != JOURNAL_VERSION:
        raise JournalError(path, "unsupported journal version")
    transaction_id = begin.get("transaction_id")
    if not isinstance(transaction_id, str) or not _ID.match(transaction_id):
        raise JournalError(path, "invalid transaction id")
    if path.stem != transaction_id:
        raise JournalError(path, "file name does not match its transaction id")
    if begin.get("mode") not in _MODES or begin.get("on_conflict") not in _CONFLICTS:
        raise JournalError(path, "unsupported mode or conflict policy")
    operations = begin.get("operations")
    if not isinstance(operations, list) or not all(
        isinstance(row, dict) for row in operations
    ):
        raise JournalError(path, "operations are not a list of objects")
    count = len(operations)
    dirs: Dict[int, List[str]] = {}
    backups: Set[int] = set()
    copies: Set[int] = set()
    done: Dict[int, Dict[str, Any]] = {}
    committed = False
    for number, record in enumerate(records[1:], 2):
        kind = record.get("type")
        if kind == "commit":
            committed = True
        elif kind == "dir":
            index = _int_index(record, count, path, number)
            rel = record.get("path")
            if fsops._safe_relative(rel) is None:
                raise JournalError(path, f"line {number} records an unsafe folder")
            dirs.setdefault(index, []).append(str(rel))
        elif kind == "backup":
            backups.add(_int_index(record, count, path, number))
        elif kind == "copy":
            copies.add(_int_index(record, count, path, number))
        elif kind == "done":
            index = _int_index(record, count, path, number)
            state = record.get("result_state")
            if not isinstance(state, dict):
                raise JournalError(path, f"line {number} has no result state")
            done[index] = state
        else:
            raise JournalError(path, f"line {number} has an unknown record type")
    return {
        "path": path,
        "begin": begin,
        "dirs": dirs,
        "backups": backups,
        "copies": copies,
        "done": done,
        "committed": committed,
    }


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


def _checked_path(root: Path, value: object, label: str, journal: Path) -> Path:
    from .transaction import PlanError, _plan_path

    try:
        candidate = Path(os.path.abspath(_plan_path(value, root, label)))
    except PlanError as exc:
        raise JournalError(journal, str(exc)) from exc
    if candidate == root or not is_within(candidate, root, resolve=False):
        raise JournalError(journal, f"{label} is outside the selected folder: {candidate}")
    try:
        ensure_no_symlink_components(root, candidate, include_leaf=False)
    except SafetyError as exc:
        raise JournalError(journal, str(exc)) from exc
    if not is_within(candidate.parent, root, resolve=True):
        raise JournalError(journal, f"{label} resolves outside the selected folder")
    return candidate


def _lexists(path: Path) -> bool:
    return os.path.lexists(path)


def _same_file(first: Path, second: Path) -> bool:
    try:
        a = os.lstat(first)
        b = os.lstat(second)
    except OSError:
        return False
    return stat.S_ISREG(a.st_mode) and os.path.samestat(a, b)


def _local_timestamp(value: object) -> str:
    try:
        moment = datetime.fromisoformat(str(value))
        if moment.tzinfo is not None:
            moment = moment.astimezone().replace(tzinfo=None)
        return moment.isoformat(timespec="seconds")
    except ValueError:
        return datetime.now().isoformat(timespec="seconds")


def _relative(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _build_snapshot(
    root: Path, parsed: Dict[str, Any], *, dry_run: bool
) -> Optional[Dict[str, Any]]:
    from .transaction import _state_matches, entry_state

    begin = parsed["begin"]
    journal: Path = parsed["path"]
    transaction_id = begin["transaction_id"]
    mode = begin["mode"]
    quarantine: Optional[Path]
    try:
        quarantine = quarantine_dir(root, transaction_id)
    except SafetyError as exc:
        raise JournalError(journal, str(exc)) from exc

    rows: List[Dict[str, Any]] = []
    for index, op in enumerate(begin["operations"]):
        source = _checked_path(root, op.get("source"), "source", journal)
        destination = _checked_path(root, op.get("destination"), "destination", journal)
        backup: Optional[Path] = None
        if op.get("backup"):
            try:
                backup = validate_internal_path(root, Path(str(op["backup"])))
            except SafetyError as exc:
                raise JournalError(journal, str(exc)) from exc
        source_state = op.get("source_state")
        if not isinstance(source_state, dict):
            raise JournalError(journal, f"operation {index} has no source fingerprint")
        destination_state = op.get("destination_state")
        rows.append(
            {
                "index": index,
                "source": source,
                "destination": destination,
                "category": str(op.get("category") or "Other"),
                "source_state": source_state,
                "destination_state": (
                    destination_state if isinstance(destination_state, dict) else None
                ),
                "backup": backup,
            }
        )

    notes: List[str] = []
    operations: List[Dict[str, Any]] = []
    held: List[Path] = []
    if not dry_run and _lexists(quarantine) and os.path.isdir(quarantine):
        held = [Path(entry.path) for entry in os.scandir(quarantine)]

    for row in rows:
        index = row["index"]
        source: Path = row["source"]
        destination: Path = row["destination"]
        backup = row["backup"]
        done = parsed["done"].get(index)
        copied = index in parsed["copies"]
        src_here = _lexists(source)
        dst_here = _lexists(destination)
        backup_here = backup is not None and _lexists(backup)
        state = "pending"
        result_state: Optional[Dict[str, Any]] = None
        rel = _relative(root, destination)

        if mode == "move":
            if src_here and dst_here and _same_file(source, destination):
                # Stopped between the hard link and taking the source name.
                if not dry_run:
                    fsops.drop_redundant_link(source, destination)
            elif not src_here and dst_here:
                state = "moved"
                # A done record is trusted only when the disk agrees with it.
                # Otherwise undo checks against the planned fingerprint and
                # reports a conflict if the file there is something else.
                if done is not None and _state_matches(destination, done):
                    result_state = done
                else:
                    result_state = dict(row["source_state"])
            elif src_here and dst_here and copied and done is None:
                # Our own partial copy of a file that never left its place.
                if not dry_run:
                    try:
                        trash_path(destination)
                        notes.append(f"{rel}: an unfinished copy was moved to the Trash")
                    except TrashUnavailableError:
                        notes.append(f"{rel}: an unfinished copy was left in place")
            elif not src_here and not dst_here:
                notes.append(f"{rel}: not found at its original or new path")
        elif mode == "copy":
            if dst_here and done is not None and _state_matches(destination, done):
                state, result_state = "moved", done
            elif dst_here and _state_matches(destination, row["source_state"]):
                state, result_state = "moved", dict(row["source_state"])
            elif dst_here and copied and done is None:
                if not dry_run:
                    try:
                        trash_path(destination)
                        notes.append(f"{rel}: an unfinished copy was moved to the Trash")
                    except TrashUnavailableError:
                        notes.append(f"{rel}: an unfinished copy was left in place")
        else:  # symlink
            try:
                is_link = destination.is_symlink() and os.readlink(destination) == str(source)
            except OSError:
                is_link = False
            if is_link:
                state = "moved"
                result_state = done or entry_state(destination)

        if state == "pending" and backup_here:
            # The overwritten file was set aside but nothing replaced it, or
            # something else now sits there; undo puts it back or says why not.
            state = "backup_only"
        recorded_backup = backup if (backup_here or index in parsed["backups"]) else None
        operations.append(
            {
                "source": str(source),
                "destination": str(destination),
                "category": row["category"],
                "source_state": row["source_state"],
                "result_state": result_state,
                "backup": str(recorded_backup) if recorded_backup is not None else None,
                "backup_state": row["destination_state"],
                "created_dirs": list(parsed["dirs"].get(index, [])),
                "state": state,
            }
        )

    if held:
        by_name = {row["source"].name: row for row in rows}
        for path in held:
            twin = next(
                (row for row in rows if _same_file(path, row["destination"])), None
            )
            if twin is not None:
                fsops.drop_redundant_link(twin["destination"], path)
                continue
            _prefix, _sep, original_name = path.name.partition("-")
            owner = by_name.get(original_name)
            if owner is not None and not _lexists(owner["source"]):
                if fsops.restore_name(path, owner["source"]):
                    notes.append(
                        f"{_relative(root, owner['source'])}: put back after an interrupted move"
                    )
                    continue
            notes.append(f"{_relative(root, path)}: kept in quarantine for review")
        fsops.remove_empty_internal_dirs(quarantine, root / INTERNAL_DIRNAME)

    changed = [row for row in operations if row["state"] in ("moved", "backup_only")]
    if not changed:
        if not dry_run:
            fsops.remove_recorded_dirs(
                root, [rel for row in operations for rel in row["created_dirs"]]
            )
        return None

    total_bytes = 0
    for row in changed:
        try:
            total_bytes += int(row["source_state"].get("size") or 0)
        except (TypeError, ValueError):
            pass
    return {
        "id": transaction_id,
        "timestamp": _local_timestamp(begin.get("created_at")),
        "mode": mode,
        "status": "interrupted",
        "moves": [
            [row["destination"], row["source"]]
            for row in operations
            if row["state"] == "moved"
        ],
        "operations": operations,
        "summary": {
            "plan_id": str(begin.get("plan_id") or ""),
            "count": len(changed),
            "planned": len(operations),
            "on_conflict": begin.get("on_conflict"),
            "origin": str(begin.get("origin") or "apply"),
            "total_bytes": total_bytes,
            "recovered_at": _utc_now(),
        },
        "notes": notes,
    }


def recover(
    root: Path,
    history: HistoryManager,
    *,
    dry_run: bool = False,
) -> Optional[Dict[str, Any]]:
    """Turn an unfinished journal into an ``interrupted`` history snapshot.

    Returns the recovered snapshot, or None when there was nothing to
    recover. A journal whose transaction is already in history committed
    before it stopped, so it is stale and is removed. With ``dry_run`` the
    snapshot is built in memory and nothing on disk changes. The caller must
    hold the folder lock unless ``dry_run`` is set.
    """
    root = resolved_root(root)
    recovered: Optional[Dict[str, Any]] = None
    for path in find_interrupted(root):
        parsed = read_journal(path)
        if parsed is None or parsed["committed"] or history.contains(
            parsed["begin"]["transaction_id"]
        ):
            if not dry_run:
                os.unlink(path)  # stale journal file owned by this tool
            continue
        snapshot = _build_snapshot(root, parsed, dry_run=dry_run)
        if not dry_run:
            if snapshot is not None:
                history.push(snapshot)
            os.unlink(path)
            fsops.fsync_dir(path.parent)
        if snapshot is not None:
            recovered = snapshot
    if not dry_run:
        try:
            fsops.remove_empty_internal_dirs(journal_dir(root), root / INTERNAL_DIRNAME)
        except SafetyError:
            pass
    return recovered
