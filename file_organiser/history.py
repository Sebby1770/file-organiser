"""Tracks file moves so they can be undone later.

Supports a multi-level undo stack (last N snapshots). Older single-dict
history files are loaded as a one-element stack for backward compatibility.

The history fails closed: a file that exists but cannot be read, or has the
wrong shape, raises :class:`HistoryError` instead of being treated as empty,
and it is never overwritten. Overwrite backups that age out of the stack go
to the OS Trash; if the Trash refuses them, the snapshot is kept.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .trash import TrashUnavailableError, trash_path

HISTORY_FILENAME = ".organizer_history.json"
MAX_HISTORY_STACK = 10

# A move record is (current_path, original_path) for undo restoration.
MoveRecord = Tuple[Path, Path]

_SNAPSHOT_KEYS = ("id", "operations", "summary", "status", "origin", "notes")


class HistoryError(RuntimeError):
    """The undo history exists but cannot be read safely. Nothing was changed."""

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(
            f"undo history at {path} is unreadable; nothing was changed. "
            "Move it aside or run `file-organiser doctor`."
        )


class _ShapeError(ValueError):
    pass


def _snapshot_from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a snapshot dict to the standard shape."""
    moves = data.get("moves", [])
    if not isinstance(moves, list):
        raise _ShapeError("a snapshot's moves are not a list")
    if "operations" in data and not isinstance(data["operations"], list):
        raise _ShapeError("a snapshot's operations are not a list")
    snapshot = {
        "timestamp": data.get("timestamp") or datetime.now().isoformat(timespec="seconds"),
        "mode": data.get("mode", "move"),
        "moves": moves,
    }
    # Version 3 snapshots carry enough detail to verify and fully reverse an
    # overwrite. Preserve these optional fields while loading v1/v2 history.
    for key in _SNAPSHOT_KEYS:
        if key in data:
            snapshot[key] = data[key]
    return snapshot


def _snapshots(items: List[Any]) -> List[Dict[str, Any]]:
    if not all(isinstance(item, dict) for item in items):
        raise _ShapeError("a snapshot is not an object")
    return [_snapshot_from_dict(item) for item in items]


def _parse_stack(raw: Any) -> List[Dict[str, Any]]:
    """Parse history file content into a list of snapshots (oldest → newest).

    Accepts:
      - New format: ``{"version": 3, "stack": [snapshot, ...]}``
      - Legacy list: ``[snapshot, ...]``
      - Legacy single snapshot: ``{"timestamp": ..., "mode": ..., "moves": [...]}``

    Anything else raises ``_ShapeError``.
    """
    if raw is None:
        return []
    if isinstance(raw, list):
        return _snapshots(raw)
    if not isinstance(raw, dict):
        raise _ShapeError("the history is not a JSON object or list")
    # New stack format
    if "stack" in raw:
        if not isinstance(raw["stack"], list):
            raise _ShapeError("the history stack is not a list")
        return _snapshots(raw["stack"])
    # Legacy single snapshot (has moves key, no stack)
    if "moves" in raw:
        return [_snapshot_from_dict(raw)]
    raise _ShapeError("the history has no stack")


class HistoryManager:
    """Stores a stack of organize operations per target folder.

    The history is written as a JSON file inside the organized folder so
    each folder keeps its own undo record. Up to ``MAX_HISTORY_STACK``
    snapshots are retained (most recent last).
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.history_path = folder / HISTORY_FILENAME

    def _read_raw(self) -> Any:
        if not os.path.lexists(self.history_path):
            return None
        try:
            with self.history_path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except (ValueError, OSError) as exc:  # JSONDecodeError, UnicodeError
            raise HistoryError(self.history_path, str(exc)) from exc

    def _write_stack(self, stack: List[Dict[str, Any]]) -> None:
        """Atomically write the stack, sending aged-out backups to the Trash.

        A snapshot whose backups the Trash refuses is kept, so the stack can
        hold more than ``MAX_HISTORY_STACK`` entries rather than lose a file.
        """
        trimmed = stack
        if len(stack) > MAX_HISTORY_STACK:
            kept = [
                snapshot
                for snapshot in stack[:-MAX_HISTORY_STACK]
                if not self._trash_snapshot_backups(snapshot)
            ]
            trimmed = kept + stack[-MAX_HISTORY_STACK:]
        payload = {
            "version": 3,
            "stack": trimmed,
        }
        self.folder.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".organizer-history-",
            suffix=".tmp",
            dir=str(self.folder),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_name, self.history_path)
        except BaseException:
            try:
                Path(temp_name).unlink()
            except OSError:
                pass
            raise

    def load_stack(self) -> List[Dict[str, Any]]:
        """Return all snapshots oldest → newest (dicts with timestamp/mode/moves).

        Raises :class:`HistoryError` when the file exists but is unreadable.
        """
        raw = self._read_raw()
        try:
            return _parse_stack(raw)
        except _ShapeError as exc:
            raise HistoryError(self.history_path, str(exc)) from exc

    def check_readable(self) -> None:
        """Raise :class:`HistoryError` unless the history is absent or valid."""
        self.load_stack()

    def contains(self, transaction_id: str) -> bool:
        return any(
            str(snapshot.get("id") or "") == transaction_id
            for snapshot in self.load_stack()
        )

    def push(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        """Push a complete snapshot dict (used by journal recovery)."""
        stack = self.load_stack()
        stack.append(dict(snapshot))
        self._write_stack(stack)
        return snapshot

    def save(
        self,
        moves: List[MoveRecord],
        *,
        mode: str = "move",
        transaction_id: str | None = None,
        operations: List[Dict[str, Any]] | None = None,
        summary: Dict[str, Any] | None = None,
        status: str = "applied",
    ) -> Dict[str, Any]:
        """Push a new snapshot onto the history stack.

        ``operations`` is optional for compatibility. Transactional callers
        use it to store fingerprints and backups for conflict-safe undo.
        """
        snapshot: Dict[str, Any] = {
            "id": transaction_id or uuid.uuid4().hex,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "mode": mode,
            "status": status,
            "moves": [[str(current), str(original)] for current, original in moves],
        }
        if operations is not None:
            snapshot["operations"] = operations
        if summary is not None:
            snapshot["summary"] = summary
        return self.push(snapshot)

    def load(self) -> List[MoveRecord]:
        """Return moves from the most recent snapshot, or an empty list."""
        stack = self.load_stack()
        if not stack:
            return []
        data = stack[-1]
        return [(Path(src), Path(dst)) for src, dst in data.get("moves", [])]

    def load_mode(self) -> str:
        """Return the mode of the most recent snapshot. Defaults to move."""
        stack = self.load_stack()
        if not stack:
            return "move"
        return stack[-1].get("mode", "move")

    def peek(self) -> Optional[Dict[str, Any]]:
        """Return the most recent snapshot dict, or None."""
        stack = self.load_stack()
        return stack[-1] if stack else None

    def pop(self, *, expected_id: str | None = None) -> Optional[Dict[str, Any]]:
        """Remove and return the most recent snapshot; rewrite the file.

        If the stack becomes empty, the history file is deleted.
        """
        stack = self.load_stack()
        if not stack:
            return None
        if expected_id is not None and stack[-1].get("id") != expected_id:
            raise RuntimeError("undo history changed while the operation was running")
        snapshot = stack.pop()
        if stack:
            self._write_stack(stack)
        else:
            self.clear()
        return snapshot

    def list_snapshots(self) -> List[Dict[str, Any]]:
        """Return stack summaries for display (newest first)."""
        stack = self.load_stack()
        result: List[Dict[str, Any]] = []
        for i, snap in enumerate(reversed(stack)):
            summary = snap.get("summary") if isinstance(snap.get("summary"), dict) else {}
            mode = str(snap.get("mode", "move"))
            try:
                count = int(summary.get("count", len(snap.get("moves", []))))
                size = int(summary.get("total_bytes") or 0)
            except (TypeError, ValueError):
                count, size = len(snap.get("moves", [])), 0
            result.append(
                {
                    "index": i,  # 0 = most recent
                    "id": str(snap.get("id") or "legacy"),
                    "timestamp": snap.get("timestamp", "?"),
                    "mode": mode,
                    "count": count,
                    "status": str(snap.get("status") or "applied"),
                    "origin": str(
                        snap.get("origin")
                        or summary.get("origin")
                        or ("rename" if mode == "rename" else "apply")
                    ),
                    "bytes": size,
                }
            )
        return result

    def clear(self) -> None:
        """Remove the history file if it exists."""
        if self.history_path.exists():
            try:
                self.history_path.unlink()
            except OSError:
                pass

    def _trash_snapshot_backups(self, snapshot: Dict[str, Any]) -> bool:
        """Send a snapshot's overwrite backups to the Trash.

        Returns False when the Trash refused any backup; that backup is left
        exactly where it is. History is user-editable JSON, so a path is used
        only when it lies below this folder's private backup directory and is
        not a symlink; other entries are ignored, never deleted.
        """
        try:
            root = self.folder.resolve(strict=True)
        except OSError:
            return False
        backup_root = root / ".file-organiser" / "backups"
        complete = True
        for operation in snapshot.get("operations") or []:
            if not isinstance(operation, dict) or not operation.get("backup"):
                continue
            candidate = Path(str(operation["backup"]))
            try:
                candidate.parent.resolve(strict=False).relative_to(backup_root)
            except (OSError, RuntimeError, ValueError):
                continue
            if not os.path.lexists(candidate) or candidate.is_symlink():
                continue
            try:
                trash_path(candidate)
            except TrashUnavailableError:
                complete = False
                continue
            parent = candidate.parent
            while parent != backup_root and parent != root:
                try:
                    parent.rmdir()  # empty private backup folders only
                except OSError:
                    break
                parent = parent.parent
        return complete

    def discard_backups(self, snapshot: Dict[str, Any]) -> bool:
        """Send any leftover backups of an undone snapshot to the Trash."""
        return self._trash_snapshot_backups(snapshot)
