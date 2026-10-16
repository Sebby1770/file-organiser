"""Versioned plans and crash-safe filesystem transactions.

All organizer mutations flow through this module. A plan records source and
destination fingerprints; apply validates the complete batch before touching
anything, validates again while holding a per-folder OS lock, journals every
step before it happens (see :mod:`file_organiser.journal`), and moves files
without ever replacing an existing destination (see
:mod:`file_organiser.fsops`). An in-process failure rolls the batch back. A
killed or crashed run is recovered from its journal by the next apply or undo
in that folder and can then be undone. Undo lists every conflict up front,
resumes after an interruption, and removes only the folders a transaction
created. Overwritten destinations are retained in a private backup area until
the transaction is undone or ages out of the history stack, and then go to
the OS Trash.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import fsops
from .history import HistoryError, HistoryManager
from .safety import (
    SafetyError,
    dangerous_target,
    ensure_no_symlink_components,
    is_within,
    reservation_key,
    resolved_root,
    validate_category_name,
    validate_destination_path,
    validate_internal_path,
    validate_source_path,
)

try:  # POSIX advisory locks
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]
try:  # Windows byte-range locks
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

PLAN_SCHEMA = "file-organiser/plan"
PLAN_VERSION = 2
INTERNAL_DIRNAME = ".file-organiser"
LOCK_FILENAME = ".file-organiser.lock"
VALID_MODES = {"move", "copy", "symlink"}
VALID_CONFLICTS = {"rename", "skip", "overwrite"}


class PlanError(ValueError):
    """Raised when a plan is invalid, unsafe, or stale."""


class FolderBusyError(RuntimeError):
    """Raised when another mutation owns the folder lock."""


@dataclass
class PreparedOperation:
    source: Path
    destination: Path
    category: str
    source_state: Dict[str, Any]
    destination_state: Optional[Dict[str, Any]]


@dataclass
class PreparedPlan:
    root: Path
    mode: str
    on_conflict: str
    plan_id: str
    operations: List[PreparedOperation]
    legacy: bool = False


@dataclass
class TransactionResult:
    transaction_id: str
    mode: str
    planned: int
    completed: int = 0
    dry_run: bool = False
    rolled_back: bool = False
    errors: List[str] = field(default_factory=list)
    # Every undo conflict, as "<relative path>: <reason>".
    conflicts: List[str] = field(default_factory=list)
    # Undo rows that needed no action (already back, or never moved).
    skipped: int = 0
    # Id of an interrupted transaction recovered from its journal.
    recovered: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors and not self.rolled_back


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def file_state(path: Path, *, content_hash: bool = False) -> Dict[str, Any]:
    """Return a stable-enough precondition for a regular file."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise PlanError(f"not a regular file: {path}")
    state: Dict[str, Any] = {
        "kind": "file",
        "size": int(info.st_size),
        "mtime_ns": int(info.st_mtime_ns),
    }
    if content_hash:
        state["sha256"] = _sha256(path)
    return state


def entry_state(path: Path, *, content_hash: bool = False) -> Dict[str, Any]:
    """Fingerprint a regular file or symlink without following the symlink."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        return {"kind": "symlink", "target": os.readlink(path)}
    return file_state(path, content_hash=content_hash)


def _state_matches(path: Path, expected: Optional[Dict[str, Any]]) -> bool:
    if expected is None:
        return not path.exists() and not path.is_symlink()
    try:
        actual = entry_state(path, content_hash="sha256" in expected)
    except OSError:
        return False
    for key in ("kind", "size", "mtime_ns", "sha256", "target"):
        if key in expected and actual.get(key) != expected.get(key):
            return False
    return True


def build_plan(
    folder: Path,
    rows: Sequence[Tuple[Path, Path, str]],
    *,
    mode: str = "move",
    on_conflict: str = "rename",
    skipped: Sequence[str] | None = None,
    profile: str | None = None,
    content_hash: bool = False,
) -> Dict[str, Any]:
    """Build a versioned, revalidatable plan from source/destination rows."""
    root = resolved_root(folder)
    if mode not in VALID_MODES:
        raise PlanError(f"unsupported plan mode: {mode}")
    if on_conflict not in VALID_CONFLICTS:
        raise PlanError(f"unsupported conflict policy: {on_conflict}")

    files: List[Dict[str, Any]] = []
    seen_sources: set[Path] = set()
    source_keys: set[str] = set()
    seen_destinations: set[str] = set()
    by_category: Dict[str, int] = {}
    total_bytes = 0
    for source, destination, raw_category in rows:
        category = validate_category_name(raw_category)
        source_safe = validate_source_path(root, source)
        destination_safe = validate_destination_path(
            root, destination, allow_existing=True
        )
        if source_safe == destination_safe:
            raise PlanError(f"source and destination are identical: {source_safe}")
        if source_safe in seen_sources:
            raise PlanError(f"source appears more than once: {source_safe}")
        # Case- and Unicode-insensitive volumes would merge these names.
        destination_key = reservation_key(destination_safe)
        if destination_key in seen_destinations:
            raise PlanError(f"destination appears more than once: {destination_safe}")
        seen_sources.add(source_safe)
        source_keys.add(reservation_key(source_safe))
        seen_destinations.add(destination_key)

        source_fingerprint = file_state(source_safe, content_hash=content_hash)
        destination_fingerprint: Optional[Dict[str, Any]] = None
        if destination_safe.exists() or destination_safe.is_symlink():
            if on_conflict != "overwrite":
                raise PlanError(
                    f"destination unexpectedly exists for {on_conflict}: "
                    f"{destination_safe}"
                )
            destination_fingerprint = entry_state(
                destination_safe, content_hash=content_hash
            )
        total_bytes += int(source_fingerprint["size"])
        by_category[category] = by_category.get(category, 0) + 1
        files.append(
            {
                "source": str(source_safe),
                "destination": str(destination_safe),
                "category": category,
                "source_state": source_fingerprint,
                "destination_state": destination_fingerprint,
            }
        )

    overlap = source_keys & seen_destinations
    if overlap:
        raise PlanError(
            "a path cannot be both a source and destination in one plan: "
            f"{sorted(overlap)[0]}"
        )

    plan_id = uuid.uuid4().hex
    payload: Dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "version": PLAN_VERSION,
        "id": plan_id,
        "created_at": _utc_now(),
        "root": str(root),
        # Retained for callers of the original preview JSON API.
        "folder": str(root),
        "mode": mode,
        "on_conflict": on_conflict,
        "verification": "sha256" if content_hash else "size+mtime_ns",
        "count": len(files),
        "total_bytes": total_bytes,
        "by_category": by_category,
        "skipped": list(skipped or []),
        "files": files,
    }
    if profile:
        payload["profile"] = profile
    return payload


def write_plan(path: Path, plan: Dict[str, Any]) -> None:
    """Atomically write a JSON plan."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(plan, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            Path(temp_name).unlink()
        except OSError:
            pass
        raise


def read_plan(path: Path) -> Dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PlanError(f"cannot read plan {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise PlanError("plan must be a JSON object")
    return raw


def _plan_path(value: object, root: Path, label: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise PlanError(f"plan row has no {label}")
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate


def prepare_plan(data: Dict[str, Any]) -> PreparedPlan:
    """Validate plan schema, containment, fingerprints, and batch invariants."""
    schema = data.get("schema")
    legacy = schema is None
    if not legacy and schema != PLAN_SCHEMA:
        raise PlanError(f"unsupported plan schema: {schema!r}")
    version = int(data.get("version", 1 if legacy else 0))
    if not legacy and version != PLAN_VERSION:
        raise PlanError(
            f"unsupported plan version {version}; expected {PLAN_VERSION}"
        )
    raw_root = data.get("root", data.get("folder"))
    if not isinstance(raw_root, str) or not raw_root.strip():
        raise PlanError("plan has no selected root")
    try:
        root = resolved_root(Path(raw_root))
    except SafetyError as exc:
        raise PlanError(str(exc)) from exc

    mode = str(data.get("mode", "move"))
    on_conflict = str(data.get("on_conflict", "rename"))
    if mode not in VALID_MODES:
        raise PlanError(f"unsupported plan mode: {mode}")
    if on_conflict not in VALID_CONFLICTS:
        raise PlanError(f"unsupported conflict policy: {on_conflict}")
    raw_files = data.get("files")
    if not isinstance(raw_files, list):
        raise PlanError("plan 'files' must be a list")
    if data.get("count") is not None and int(data["count"]) != len(raw_files):
        raise PlanError("plan count does not match its file rows")

    operations: List[PreparedOperation] = []
    seen_sources: set[Path] = set()
    source_keys: set[str] = set()
    seen_destinations: set[str] = set()
    for index, row in enumerate(raw_files, 1):
        if not isinstance(row, dict):
            raise PlanError(f"plan row {index} must be an object")
        try:
            category = validate_category_name(row.get("category", "Other"))
            source = validate_source_path(
                root, _plan_path(row.get("source"), root, "source")
            )
            destination = validate_destination_path(
                root,
                _plan_path(row.get("destination"), root, "destination"),
                allow_existing=True,
            )
        except SafetyError as exc:
            raise PlanError(f"unsafe plan row {index}: {exc}") from exc
        if source == destination:
            raise PlanError(f"plan row {index} has the same source and destination")
        if source in seen_sources:
            raise PlanError(f"duplicate source in plan: {source}")
        destination_key = reservation_key(destination)
        if destination_key in seen_destinations:
            raise PlanError(f"duplicate destination in plan: {destination}")
        seen_sources.add(source)
        source_keys.add(reservation_key(source))
        seen_destinations.add(destination_key)

        expected_source = row.get("source_state")
        if not legacy and not isinstance(expected_source, dict):
            raise PlanError(f"plan row {index} has no source fingerprint")
        if isinstance(expected_source, dict):
            if not _state_matches(source, expected_source):
                raise PlanError(f"source changed since plan was created: {source}")
            source_state = dict(expected_source)
        else:
            # Legacy v4 preview plans remain usable, but are immediately
            # fingerprinted and still receive every containment check.
            source_state = file_state(source)

        if not legacy and "destination_state" not in row:
            raise PlanError(f"plan row {index} has no destination precondition")
        expected_destination = row.get("destination_state")
        if expected_destination is not None and not isinstance(
            expected_destination, dict
        ):
            raise PlanError(f"invalid destination fingerprint in row {index}")
        # Legacy preview destinations were always expected to be unused.
        if not _state_matches(destination, expected_destination):
            raise PlanError(
                f"destination changed since plan was created: {destination}"
            )
        if expected_destination is not None and on_conflict != "overwrite":
            raise PlanError(
                "an existing destination requires on_conflict='overwrite': "
                f"{destination}"
            )
        operations.append(
            PreparedOperation(
                source=source,
                destination=destination,
                category=category,
                source_state=source_state,
                destination_state=(
                    dict(expected_destination)
                    if isinstance(expected_destination, dict)
                    else None
                ),
            )
        )

    overlap = source_keys & seen_destinations
    if overlap:
        raise PlanError(
            "plan chains are not allowed; a source is also a destination: "
            f"{sorted(overlap)[0]}"
        )
    return PreparedPlan(
        root=root,
        mode=mode,
        on_conflict=on_conflict,
        plan_id=str(data.get("id") or "legacy"),
        operations=operations,
        legacy=legacy,
    )


# ---------------------------------------------------------------------------
# Folder lock
# ---------------------------------------------------------------------------

# Windows byte-range locks are mandatory, so lock a byte far past the
# diagnostics text; other processes can still read who holds the lock.
_WINDOWS_LOCK_OFFSET = 1 << 20


def _try_os_lock(descriptor: int) -> bool:
    if fcntl is not None:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return False
            raise
        return True
    if msvcrt is not None:  # pragma: no cover - Windows
        os.lseek(descriptor, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    raise OSError(errno.ENOTSUP, "no advisory file lock is available")


def _os_unlock(descriptor: int) -> None:
    try:
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        elif msvcrt is not None:  # pragma: no cover - Windows
            os.lseek(descriptor, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


class FolderLock:
    """Per-folder mutation lock held with an OS advisory lock.

    The lock lives as long as the process holds the open file, so a killed or
    crashed holder releases it immediately: a lock file nobody holds is free.
    The pid/created_at JSON inside is diagnostics only.
    """

    def __init__(self, root: Path) -> None:
        self.root = resolved_root(root)
        self.path = self.root / LOCK_FILENAME
        self._descriptor: Optional[int] = None

    def _open(self) -> int:
        try:
            if stat.S_ISLNK(os.lstat(self.path).st_mode):
                raise SafetyError(f"refusing a symlinked lock file: {self.path}")
        except FileNotFoundError:
            pass
        flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_BINARY", 0)
        )
        try:
            return os.open(self.path, flags, 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise SafetyError(f"refusing a symlinked lock file: {self.path}") from exc
            raise

    def _is_current(self, descriptor: int) -> bool:
        """True when the locked file is still the one at the lock path."""
        try:
            return os.path.samestat(os.fstat(descriptor), os.lstat(self.path))
        except OSError:
            return False

    def __enter__(self) -> "FolderLock":
        for _attempt in range(2):
            descriptor = self._open()
            try:
                if not _try_os_lock(descriptor):
                    raise FolderBusyError(
                        f"another file-organiser transaction is active in {self.root}"
                    )
                if self._is_current(descriptor):
                    self._descriptor = descriptor
                    self._write_diagnostics(descriptor)
                    return self
                # The holder we waited on removed or replaced the file while
                # releasing it. Lock the file that is there now instead.
                _os_unlock(descriptor)
            except BaseException:
                if self._descriptor != descriptor:
                    os.close(descriptor)
                raise
            os.close(descriptor)
        raise FolderBusyError(f"cannot acquire transaction lock in {self.root}")

    def _write_diagnostics(self, descriptor: int) -> None:
        payload = json.dumps({"pid": os.getpid(), "created_at": time.time()})
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.ftruncate(descriptor, 0)
            os.write(descriptor, payload.encode("utf-8"))
        except OSError:
            pass  # diagnostics only; the OS lock is what excludes others

    def __exit__(self, *_args: object) -> None:
        descriptor = self._descriptor
        if descriptor is None:
            return
        self._descriptor = None
        if os.name != "nt":
            # Unlink before unlocking: a waiter that already opened this file
            # sees that the path no longer names it and retries.
            if self._is_current(descriptor):
                try:
                    os.unlink(self.path)
                except OSError:
                    pass
            _os_unlock(descriptor)
            os.close(descriptor)
            return
        _os_unlock(descriptor)  # pragma: no cover - Windows
        os.close(descriptor)
        try:
            os.unlink(self.path)
        except OSError:
            pass  # another process has it open; it is free once unlocked


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------


def _internal_root(root: Path) -> Path:
    return root / INTERNAL_DIRNAME


def _tidy_internal(root: Path, *paths: Optional[Path]) -> None:
    """Remove empty private folders left by a transaction (never user dirs)."""
    for path in paths:
        if path is not None:
            fsops.remove_empty_internal_dirs(path, root)


def _rollback_apply(
    mode: str,
    runtime: List[Dict[str, Any]],
    root: Path,
    created_dirs: Sequence[str] = (),
    quarantine: Optional[Path] = None,
) -> List[str]:
    errors: List[str] = []
    holding = quarantine or (_internal_root(root) / "quarantine" / "rollback")
    for item in reversed(runtime):
        source: Path = item["source"]
        destination: Path = item["destination"]
        backup: Optional[Path] = item.get("backup")
        try:
            if item.get("applied"):
                if mode == "move":
                    if os.path.lexists(destination) and not os.path.lexists(source):
                        source.parent.mkdir(parents=True, exist_ok=True)
                        fsops.move_no_overwrite(
                            destination, source, quarantine_dir=holding
                        )
                elif os.path.lexists(destination):
                    os.unlink(destination)  # the copy or link this run created
            if backup is not None and os.path.lexists(backup):
                fsops.move_no_overwrite(backup, destination, quarantine_dir=holding)
        except OSError as exc:
            errors.append(f"rollback failed for {destination}: {exc}")
    fsops.remove_recorded_dirs(root, created_dirs)
    return errors


def _recovered_message(root: Path, snapshot: Dict[str, Any], *, pending: bool = False) -> str:
    moved = len(snapshot.get("moves") or [])
    short = str(snapshot.get("id") or "")[:8]
    lead = "Interrupted transaction" if pending else "Recovered interrupted transaction"
    return (
        f"{lead} {short}: {moved} file(s) had moved. Review it with "
        f"`file-organiser history {root}` or undo it, then run this again."
    )


def _pending_review(root: Path) -> Optional[str]:
    """Why an apply would refuse right now, without changing anything."""
    from . import journal

    history = HistoryManager(root)
    try:
        history.check_readable()
        snapshot = journal.recover(root, history, dry_run=True)
    except (HistoryError, journal.JournalError) as exc:
        return str(exc)
    if snapshot:
        return _recovered_message(root, snapshot, pending=True)
    return None


def execute_plan(
    data: Dict[str, Any],
    *,
    dry_run: bool = True,
    force: bool = False,
    origin: str = "apply",
) -> TransactionResult:
    """Validate and execute a plan, journalled so it is recoverable."""
    from . import journal

    try:
        prepared = prepare_plan(data)
    except (PlanError, SafetyError, OSError, ValueError) as exc:
        return TransactionResult(
            transaction_id="",
            mode=str(data.get("mode", "move")),
            planned=len(data.get("files", [])) if isinstance(data.get("files"), list) else 0,
            dry_run=dry_run,
            errors=[str(exc)],
        )
    danger = dangerous_target(prepared.root)
    if danger and not force:
        return TransactionResult(
            transaction_id="",
            mode=prepared.mode,
            planned=len(prepared.operations),
            dry_run=dry_run,
            errors=[f"{danger}; pass the explicit override to continue"],
        )
    if dry_run:
        refusal = _pending_review(prepared.root)
        return TransactionResult(
            transaction_id=prepared.plan_id,
            mode=prepared.mode,
            planned=len(prepared.operations),
            completed=0 if refusal else len(prepared.operations),
            dry_run=True,
            errors=[refusal] if refusal else [],
        )
    if not prepared.operations:
        # A valid empty plan is a successful no-op. Do not create an undo
        # snapshot that could never restore anything.
        return TransactionResult(
            transaction_id=prepared.plan_id,
            mode=prepared.mode,
            planned=0,
            completed=0,
            dry_run=False,
        )

    transaction_id = uuid.uuid4().hex
    result = TransactionResult(
        transaction_id=transaction_id,
        mode=prepared.mode,
        planned=len(prepared.operations),
    )
    root = prepared.root
    try:
        backup_dir = validate_internal_path(
            root, _internal_root(root) / "backups" / transaction_id
        )
        quarantine = journal.quarantine_dir(root, transaction_id)
    except SafetyError as exc:
        result.errors.append(str(exc))
        return result
    runtime: List[Dict[str, Any]] = []
    created_dirs: List[str] = []
    writer: Optional[Any] = None
    try:
        with FolderLock(root):
            history = HistoryManager(root)
            history.check_readable()
            recovered = journal.recover(root, history)
            if recovered:
                # Something already changed in this folder without a record.
                # Make it reviewable and change nothing else.
                result.recovered = str(recovered.get("id") or "")
                result.errors.append(_recovered_message(root, recovered))
                return result
            # Close the scan/apply race as far as practical: validate every
            # fingerprint and symlink component again while holding the lock.
            prepared = prepare_plan(data)
            backups = {
                index: backup_dir / f"{index:06d}-{operation.destination.name}"
                for index, operation in enumerate(prepared.operations)
                if operation.destination_state is not None
            }
            writer = journal.JournalWriter(root, transaction_id)
            writer.begin(
                plan_id=prepared.plan_id,
                mode=prepared.mode,
                on_conflict=prepared.on_conflict,
                origin=origin,
                operations=[
                    {
                        "index": index,
                        "source": str(operation.source),
                        "destination": str(operation.destination),
                        "category": operation.category,
                        "source_state": operation.source_state,
                        "destination_state": operation.destination_state,
                        "backup": str(backups[index]) if index in backups else None,
                    }
                    for index, operation in enumerate(prepared.operations)
                ],
            )
            history_operations: List[Dict[str, Any]] = []
            total_bytes = 0
            for index, operation in enumerate(prepared.operations):
                # Revalidate immediately before each mutation too. This catches
                # external path swaps that occur after the locked preflight.
                source = validate_source_path(root, operation.source)
                destination = validate_destination_path(
                    root, operation.destination, allow_existing=True
                )
                if not _state_matches(source, operation.source_state):
                    raise PlanError(f"source changed during apply: {source}")
                if not _state_matches(destination, operation.destination_state):
                    raise PlanError(f"destination changed during apply: {destination}")

                op_dirs = fsops.make_dirs_recorded(
                    root,
                    destination.parent,
                    before_create=lambda rel, i=index: writer.dir(i, rel),
                    created=created_dirs,
                )
                validate_destination_path(root, destination, allow_existing=True)
                item: Dict[str, Any] = {
                    "source": source,
                    "destination": destination,
                    "applied": False,
                }
                runtime.append(item)

                backup: Optional[Path] = None
                if operation.destination_state is not None:
                    if prepared.on_conflict != "overwrite":
                        raise PlanError(f"refusing to overwrite {destination}")
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    backup = validate_internal_path(root, backups[index])
                    if os.path.lexists(backup):
                        raise PlanError(f"transaction backup already exists: {backup}")
                    writer.backup(index)
                    os.replace(destination, backup)
                    item["backup"] = backup

                if prepared.mode == "move":
                    fsops.move_no_overwrite(
                        source,
                        destination,
                        quarantine_dir=quarantine,
                        expected_state=operation.source_state,
                        before_copy=lambda i=index: writer.copy(i),
                    )
                elif prepared.mode == "copy":
                    writer.copy(index)
                    fsops.copy_exclusive(source, destination)
                else:
                    os.symlink(str(source), str(destination))
                item["applied"] = True
                # Keep content-level verification through undo when the plan
                # paid the cost of hashing its sources. This prevents a
                # same-size/same-mtime replacement from being mistaken for
                # the file produced by this transaction.
                resulting_state = entry_state(
                    destination,
                    content_hash="sha256" in operation.source_state,
                )
                writer.done(index, resulting_state)
                total_bytes += int(operation.source_state.get("size") or 0)
                history_operations.append(
                    {
                        "source": str(source),
                        "destination": str(destination),
                        "category": operation.category,
                        "source_state": operation.source_state,
                        "result_state": resulting_state,
                        "backup": str(backup) if backup is not None else None,
                        "backup_state": operation.destination_state,
                        "created_dirs": op_dirs,
                    }
                )
                result.completed += 1

            moves = [
                (Path(row["destination"]), Path(row["source"]))
                for row in history_operations
            ]
            history.save(
                moves,
                # A rename is a move within one folder; undo treats both alike,
                # and the history keeps showing it as a rename.
                mode="rename" if origin == "rename" and prepared.mode == "move" else prepared.mode,
                transaction_id=transaction_id,
                operations=history_operations,
                summary={
                    "plan_id": prepared.plan_id,
                    "count": result.completed,
                    "on_conflict": prepared.on_conflict,
                    "origin": origin,
                    "total_bytes": total_bytes,
                },
                status="applied",
            )
            writer.commit()
            writer = None
            _tidy_internal(root, backup_dir, quarantine)
    except BaseException as exc:
        rollback_errors = _rollback_apply(
            prepared.mode, runtime, root, created_dirs, quarantine
        )
        result.errors.append(str(exc))
        result.errors.extend(rollback_errors)
        result.rolled_back = bool(runtime)
        result.completed = 0
        if writer is not None:
            if rollback_errors:
                # Keep the journal: the next run recovers what is left into
                # an undoable history entry.
                writer.close()
            else:
                writer.discard()
        _tidy_internal(root, backup_dir, quarantine)
        try:
            _tidy_internal(root, journal.journal_dir(root))
        except SafetyError:
            pass
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
    else:
        try:
            _tidy_internal(root, journal.journal_dir(root))
        except SafetyError:
            pass
    return result


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------


def _history_rows(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    operations = snapshot.get("operations")
    if isinstance(operations, list):
        return [dict(row) for row in operations if isinstance(row, dict)]
    rows: List[Dict[str, Any]] = []
    for move in snapshot.get("moves", []):
        if isinstance(move, (list, tuple)) and len(move) == 2:
            rows.append(
                {
                    "destination": str(move[0]),
                    "source": str(move[1]),
                    "result_state": None,
                    "backup": None,
                }
            )
    return rows


def snapshot_tracks_dirs(snapshot: Dict[str, Any]) -> bool:
    """True when every row records the folders its transaction created (5.0+)."""
    operations = snapshot.get("operations")
    return isinstance(operations, list) and all(
        isinstance(row, dict) and "created_dirs" in row for row in operations
    )


UNDO_ACTIONS = (
    "restore",
    "already_restored",
    "restore_backup",
    "remove_copy",
    "already_removed",
    "never_moved",
)
_UNDO_SKIPS = {"already_restored", "already_removed", "never_moved"}


@dataclass
class UndoRow:
    action: str
    current: Path
    original: Path
    result_state: Optional[Dict[str, Any]] = None
    backup: Optional[Path] = None
    backup_state: Optional[Dict[str, Any]] = None
    # The organized name is a second hard link to the restored original.
    drop_link: bool = False


@dataclass
class UndoPlan:
    rows: List[UndoRow]
    conflicts: List[str]
    created_dirs: List[str] = field(default_factory=list)

    @property
    def to_change(self) -> int:
        return sum(
            1
            for row in self.rows
            if row.action not in _UNDO_SKIPS or (row.backup is not None and os.path.lexists(row.backup))
        )

    @property
    def skipped(self) -> int:
        return sum(
            1
            for row in self.rows
            if row.action in _UNDO_SKIPS and not (row.backup is not None and os.path.lexists(row.backup))
        )


def _label(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _same_inode(first: Path, second: Path) -> bool:
    try:
        a = os.lstat(first)
        b = os.lstat(second)
    except OSError:
        return False
    return stat.S_ISREG(a.st_mode) and os.path.samestat(a, b)


def _is_regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def plan_undo(root: Path, snapshot: Dict[str, Any]) -> UndoPlan:
    """Work out how to reverse *snapshot* and collect every conflict.

    Each row is classified from what is on disk now, so an undo that was
    interrupted part-way can simply run again: rows already put back are
    recognised instead of being reported as conflicts.
    """
    root = resolved_root(root)
    mode = str(snapshot.get("mode", "move"))
    conflicts: List[str] = []
    rows: List[UndoRow] = []
    created: List[str] = []
    if mode not in VALID_MODES | {"rename"}:
        return UndoPlan([], [f"{mode}: unsupported history mode"])
    raw_rows = _history_rows(snapshot)
    if not raw_rows:
        return UndoPlan([], ["history snapshot has no operations"])
    seen_current: set[str] = set()
    seen_original: set[str] = set()
    for row in raw_rows:
        dirs = row.get("created_dirs")
        if isinstance(dirs, list):
            created.extend(str(item) for item in dirs if isinstance(item, str))
        try:
            current = Path(os.path.abspath(_plan_path(row.get("destination"), root, "destination")))
            original = Path(os.path.abspath(_plan_path(row.get("source"), root, "source")))
        except PlanError as exc:
            conflicts.append(f"history row: {exc}")
            continue
        label = _label(root, current)
        problem = None
        for path, kind in ((current, "organized"), (original, "original")):
            if path == root or not is_within(path, root, resolve=False):
                problem = f"{_label(root, path)}: {kind} path is outside the selected folder"
                break
            try:
                ensure_no_symlink_components(root, path, include_leaf=False)
            except SafetyError as exc:
                problem = f"{_label(root, path)}: {exc}"
                break
        backup: Optional[Path] = None
        if problem is None and row.get("backup"):
            try:
                backup = validate_internal_path(root, Path(str(row["backup"])))
            except SafetyError as exc:
                problem = f"{label}: {exc}"
        if problem is not None:
            conflicts.append(problem)
            continue
        current_key, original_key = reservation_key(current), reservation_key(original)
        if current_key in seen_current or original_key in seen_original:
            conflicts.append(f"{label}: appears more than once in the history")
            continue
        seen_current.add(current_key)
        seen_original.add(original_key)

        state = str(row.get("state") or "moved")
        result_state = row.get("result_state") if isinstance(row.get("result_state"), dict) else None
        backup_state = row.get("backup_state") if isinstance(row.get("backup_state"), dict) else None
        cur_here = os.path.lexists(current)
        orig_here = os.path.lexists(original)
        backup_here = backup is not None and os.path.lexists(backup)

        def entry(action: str, **extra: Any) -> UndoRow:
            fields: Dict[str, Any] = {
                "action": action,
                "current": current,
                "original": original,
                "result_state": result_state,
                "backup": backup,
                "backup_state": backup_state,
            }
            fields.update(extra)
            return UndoRow(**fields)

        if state == "pending":
            rows.append(entry("never_moved", backup=None))
            continue

        if backup_here:
            if backup is not None and backup.is_symlink():
                conflicts.append(f"{label}: overwrite backup is unsafe")
                continue
            if backup_state is not None and not _state_matches(backup, backup_state):
                conflicts.append(f"{label}: overwrite backup changed")
                continue

        if state == "backup_only":
            if not backup_here:
                if cur_here and backup_state is not None and _state_matches(current, backup_state):
                    rows.append(entry("already_restored", backup=None))
                else:
                    conflicts.append(f"{label}: overwrite backup is missing")
                continue
            if cur_here:
                conflicts.append(
                    f"{label}: path is occupied, so the overwritten file cannot go back"
                )
                continue
            rows.append(entry("restore_backup"))
            continue

        # A row whose backup is gone but whose old file is back in place and
        # whose original is restored was finished by an interrupted undo.
        if (
            backup is not None
            and not backup_here
            and backup_state is not None
            and cur_here
            and _state_matches(current, backup_state)
        ):
            if mode in {"move", "rename"} and orig_here and (
                result_state is None or _state_matches(original, result_state)
            ):
                rows.append(entry("already_restored", backup=None))
                continue
            if mode in {"copy", "symlink"}:
                rows.append(entry("already_removed", backup=None))
                continue

        if mode in {"move", "rename"}:
            if cur_here and orig_here and _same_inode(current, original):
                rows.append(entry("already_restored", drop_link=True))
            elif cur_here:
                if not _is_regular(current):
                    conflicts.append(f"{label}: is no longer a regular file")
                elif result_state is not None and not _state_matches(current, result_state):
                    conflicts.append(f"{label}: organized file changed since apply")
                elif orig_here:
                    conflicts.append(
                        f"{_label(root, original)}: original path is occupied"
                    )
                elif backup is not None and not backup_here:
                    conflicts.append(f"{label}: overwrite backup is missing")
                else:
                    rows.append(entry("restore"))
            elif orig_here and (result_state is None or _state_matches(original, result_state)):
                rows.append(entry("already_restored"))
            elif orig_here:
                conflicts.append(
                    f"{_label(root, original)}: organized file is missing and the "
                    "original path holds a different file"
                )
            else:
                conflicts.append(f"{label}: organized file is missing")
            continue

        # copy / symlink: the original never moved; remove what apply made.
        if not cur_here:
            rows.append(entry("already_removed"))
            continue
        if mode == "symlink":
            try:
                target_ok = current.is_symlink() and (
                    result_state is None
                    or os.readlink(current) == result_state.get("target")
                )
            except OSError:
                target_ok = False
            if not target_ok:
                conflicts.append(f"{label}: organized symlink changed or is missing")
                continue
        else:
            if not _is_regular(current):
                conflicts.append(f"{label}: is no longer a regular file")
                continue
            if result_state is not None and not _state_matches(current, result_state):
                conflicts.append(f"{label}: organized file changed since apply")
                continue
            if not _is_regular(original):
                conflicts.append(
                    f"{_label(root, original)}: original is missing, so the copy "
                    "is the only one left"
                )
                continue
        rows.append(entry("remove_copy"))
    return UndoPlan(rows, conflicts, created)


def _rollback_undo(runtime: List[Dict[str, Any]], quarantine: Path) -> List[str]:
    errors: List[str] = []
    for item in reversed(runtime):
        current: Path = item["current"]
        original: Path = item["original"]
        backup: Optional[Path] = item.get("backup")
        staged: Optional[Path] = item.get("staged")
        try:
            if item.get("backup_restored"):
                if backup is None:
                    raise OSError("undo rollback lost its backup path")
                backup.parent.mkdir(parents=True, exist_ok=True)
                fsops.move_no_overwrite(current, backup, quarantine_dir=quarantine)
            if item.get("restored"):
                fsops.move_no_overwrite(original, current, quarantine_dir=quarantine)
            elif staged is not None and os.path.lexists(staged):
                if os.path.lexists(current):
                    raise FileExistsError(errno.EEXIST, "path is occupied", str(current))
                os.rename(staged, current)
        except OSError as exc:
            errors.append(f"undo rollback failed for {current}: {exc}")
    return errors


def latest_snapshot(folder: Path) -> Optional[Dict[str, Any]]:
    """The snapshot undo would act on next, including an unrecovered journal.

    Read-only: an interrupted journal is recovered in memory only. Raises
    HistoryError or JournalError when either cannot be read.
    """
    from . import journal

    root = resolved_root(folder)
    history = HistoryManager(root)
    history.check_readable()
    recovered = journal.recover(root, history, dry_run=True)
    return recovered or history.peek()


def undo_latest(
    folder: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    expected_id: str | None = None,
) -> TransactionResult:
    """Undo the latest history snapshot, listing every conflict first.

    ``expected_id`` binds an interactive confirmation to the exact history
    entry the user reviewed. It closes the gap where another process could add
    a newer transaction between displaying Undo and handling the click.
    An interrupted transaction is recovered from its journal first (in memory
    only on ``dry_run``), so it can be undone like any other.
    """
    from . import journal

    try:
        root = resolved_root(folder)
    except SafetyError as exc:
        return TransactionResult("", "undo", 0, dry_run=dry_run, errors=[str(exc)])
    history = HistoryManager(root)
    try:
        history.check_readable()
    except HistoryError as exc:
        return TransactionResult("", "undo", 0, dry_run=dry_run, errors=[str(exc)])
    danger = dangerous_target(root)
    if danger and not force:
        return TransactionResult(
            "",
            "undo",
            0,
            dry_run=dry_run,
            errors=[f"{danger}; pass the explicit override to continue"],
        )

    def refused(snapshot: Optional[Dict[str, Any]], message: str, recovered: str = "") -> TransactionResult:
        return TransactionResult(
            str((snapshot or {}).get("id") or ""),
            str((snapshot or {}).get("mode") or "undo"),
            len(_history_rows(snapshot)) if snapshot else 0,
            dry_run=dry_run,
            errors=[message],
            recovered=recovered,
        )

    if dry_run:
        try:
            recovered = journal.recover(root, history, dry_run=True)
            snapshot = recovered or history.peek()
        except (HistoryError, journal.JournalError) as exc:
            return refused(None, str(exc))
        recovered_id = str(recovered.get("id") or "") if recovered else ""
        if not snapshot:
            return refused(None, "no undo history found")
        transaction_id = str(snapshot.get("id") or "legacy")
        if expected_id is not None and expected_id != transaction_id:
            return refused(
                snapshot, "undo history changed; review the latest transaction again", recovered_id
            )
        plan = plan_undo(root, snapshot)
        return TransactionResult(
            transaction_id,
            str(snapshot.get("mode", "move")),
            len(plan.rows) + len(plan.conflicts),
            completed=0 if plan.conflicts else plan.to_change,
            dry_run=True,
            errors=list(plan.conflicts),
            conflicts=list(plan.conflicts),
            skipped=plan.skipped,
            recovered=recovered_id,
        )

    result = TransactionResult("", "undo", 0)
    runtime: List[Dict[str, Any]] = []
    quarantine: Optional[Path] = None
    undo_dir: Optional[Path] = None
    snapshot: Optional[Dict[str, Any]] = None
    try:
        with FolderLock(root):
            recovered = journal.recover(root, history)
            if recovered:
                result.recovered = str(recovered.get("id") or "")
            snapshot = history.peek()
            if not snapshot:
                result.errors.append("no undo history found")
                return result
            transaction_id = str(snapshot.get("id") or "legacy")
            mode = str(snapshot.get("mode", "move"))
            result.transaction_id = transaction_id
            result.mode = mode
            if expected_id is not None and expected_id != transaction_id:
                result.planned = len(_history_rows(snapshot))
                result.errors.append(
                    "undo history changed; review the latest transaction again"
                )
                return result
            plan = plan_undo(root, snapshot)
            result.planned = len(plan.rows) + len(plan.conflicts)
            if plan.conflicts:
                result.conflicts = list(plan.conflicts)
                result.errors = list(plan.conflicts)
                return result
            folder_id = transaction_id if journal._ID.match(transaction_id) else uuid.uuid4().hex
            quarantine = journal.quarantine_dir(root, folder_id)
            undo_dir = validate_internal_path(root, _internal_root(root) / "undo" / folder_id)
            for index, row in enumerate(plan.rows):
                item: Dict[str, Any] = {
                    "current": row.current,
                    "original": row.original,
                    "backup": row.backup,
                    "restored": False,
                    "backup_restored": False,
                }
                runtime.append(item)
                changed = False
                if row.action == "restore":
                    row.original.parent.mkdir(parents=True, exist_ok=True)
                    validate_destination_path(root, row.original, allow_existing=False)
                    fsops.move_no_overwrite(
                        row.current,
                        row.original,
                        quarantine_dir=quarantine,
                        expected_state=row.result_state,
                    )
                    item["restored"] = True
                    changed = True
                elif row.action == "already_restored" and row.drop_link:
                    fsops.drop_redundant_link(row.original, row.current)
                elif row.action == "remove_copy":
                    undo_dir.mkdir(parents=True, exist_ok=True)
                    staged = validate_internal_path(
                        root, undo_dir / f"{index:06d}-{uuid.uuid4().hex[:8]}"
                    )
                    os.rename(row.current, staged)
                    item["staged"] = staged
                    changed = True
                if (
                    row.action != "never_moved"
                    and row.backup is not None
                    and os.path.lexists(row.backup)
                ):
                    validate_destination_path(root, row.current, allow_existing=False)
                    fsops.move_no_overwrite(
                        row.backup,
                        row.current,
                        quarantine_dir=quarantine,
                        expected_state=row.backup_state,
                    )
                    item["backup_restored"] = True
                    changed = True
                if changed:
                    result.completed += 1
                else:
                    result.skipped += 1

            # Staged copies and links were made by apply and their originals
            # are still in place, so removing them loses nothing.
            for item in runtime:
                staged = item.get("staged")
                if staged is not None and os.path.lexists(staged):
                    os.unlink(staged)
            fsops.remove_recorded_dirs(root, plan.created_dirs)
            history.pop(expected_id=snapshot.get("id"))
            history.discard_backups(snapshot)
            _tidy_internal(
                root,
                undo_dir,
                quarantine,
                _internal_root(root) / "backups" / folder_id,
                journal.journal_dir(root),
            )
    except BaseException as exc:
        result.errors.append(str(exc))
        result.errors.extend(_rollback_undo(runtime, quarantine or (_internal_root(root) / "quarantine" / "undo")))
        result.rolled_back = bool(runtime)
        result.completed = 0
        result.skipped = 0
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
    return result
