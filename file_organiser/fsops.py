"""Filesystem primitives for transactions: no-overwrite moves and recorded dirs.

``move_no_overwrite`` never replaces an existing destination, even one that
appears after the plan was validated. It tries, in order:

1. an atomic no-replace rename (``renamex_np(RENAME_EXCL)`` on macOS,
   ``renameat2(RENAME_NOREPLACE)`` on Linux, ``os.rename`` on Windows, which
   never replaces);
2. a hard link to the destination, then a rename of the source into the
   transaction's private quarantine folder, and only once both names are
   proven to be the same file is the quarantined name removed;
3. an exclusive (``O_EXCL``) copy that is fsynced and verified against the
   plan's fingerprint before the source is removed.

``FileExistsError`` always propagates. Directory helpers record exactly which
folders a transaction created so undo and rollback remove only those.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import shutil
import stat
import sys
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Dict, Iterable, List, Optional

from .safety import SafetyError, ensure_no_symlink_components, is_within

RENAME_EXCL = 0x4  # macOS <stdio.h>
RENAME_NOREPLACE = 1  # Linux <linux/fs.h>
AT_FDCWD = -100

_CHUNK = 1024 * 1024


def _errnos(*names: str) -> frozenset:
    return frozenset(
        value
        for value in (getattr(errno, name, None) for name in names)
        if value is not None
    )


# A no-replace rename that the filesystem cannot do falls through to the
# hard-link strategy. EXDEV (a mount point inside the root) is included so
# the verified copy can still move the file.
RENAME_FALLBACK_ERRNOS = _errnos("EINVAL", "ENOSYS", "ENOTSUP", "EOPNOTSUPP", "EXDEV")
LINK_FALLBACK_ERRNOS = _errnos("EPERM", "ENOTSUP", "EOPNOTSUPP", "EMLINK", "ENOSYS", "EXDEV")
# ERROR_INVALID_FUNCTION, ERROR_NOT_SAME_DEVICE, ERROR_NOT_SUPPORTED
LINK_FALLBACK_WINERRORS = frozenset({1, 17, 50})

ExpectedState = Optional[Dict[str, Any]]
Callback = Optional[Callable[[], None]]


class MoveRaceError(OSError):
    """The source was replaced while it was being moved. Nothing was lost."""


class _Unsupported(Exception):
    """Internal: this strategy cannot run here; try the next one."""


# ---------------------------------------------------------------------------
# Atomic no-replace rename
# ---------------------------------------------------------------------------

_MISSING = object()
_noreplace_cache: Any = _MISSING


def _noreplace_function() -> Optional[Callable[[bytes, bytes], int]]:
    global _noreplace_cache
    if _noreplace_cache is not _MISSING:
        return _noreplace_cache
    function: Optional[Callable[[bytes, bytes], int]] = None
    if os.name != "nt":
        try:
            libc = ctypes.CDLL(None, use_errno=True)
        except OSError:
            libc = None
        if libc is not None and sys.platform == "darwin":
            native = getattr(libc, "renamex_np", None)
            if native is not None:
                native.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
                native.restype = ctypes.c_int

                def function(src: bytes, dst: bytes, _n: Any = native) -> int:
                    return int(_n(src, dst, RENAME_EXCL))

        elif libc is not None:
            native = getattr(libc, "renameat2", None)
            if native is not None:
                native.argtypes = [
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_uint,
                ]
                native.restype = ctypes.c_int

                def function(src: bytes, dst: bytes, _n: Any = native) -> int:
                    return int(_n(AT_FDCWD, src, AT_FDCWD, dst, RENAME_NOREPLACE))

    _noreplace_cache = function
    return function


def noreplace_rename_available() -> bool:
    """Return whether this platform offers an atomic no-replace rename."""
    return os.name == "nt" or _noreplace_function() is not None


def _rename_exclusive(src: Path, dst: Path) -> None:
    """Rename atomically without replacing; raise _Unsupported if impossible."""
    if os.name == "nt":
        try:
            os.rename(src, dst)  # never replaces on Windows
        except FileExistsError:
            raise
        except OSError as exc:
            if exc.errno in RENAME_FALLBACK_ERRNOS:
                raise _Unsupported(str(exc)) from exc
            raise
        return
    function = _noreplace_function()
    if function is None:
        raise _Unsupported("no atomic no-replace rename on this platform")
    if function(os.fsencode(src), os.fsencode(dst)) != 0:
        code = ctypes.get_errno()
        if code in RENAME_FALLBACK_ERRNOS:
            raise _Unsupported(os.strerror(code))
        raise OSError(code, os.strerror(code), os.fspath(src), None, os.fspath(dst))


def _strategy_rename(
    src: Path, dst: Path, quarantine_dir: Path, expected: ExpectedState, before_copy: Callback
) -> None:
    _rename_exclusive(src, dst)


# ---------------------------------------------------------------------------
# Hard link plus quarantine
# ---------------------------------------------------------------------------


def _link_unsupported(exc: OSError) -> bool:
    if isinstance(exc, FileExistsError):
        return False
    if getattr(exc, "winerror", None) in LINK_FALLBACK_WINERRORS:
        return True
    return exc.errno in LINK_FALLBACK_ERRNOS


def _hardlink(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst, follow_symlinks=False)
    except NotImplementedError:
        os.link(src, dst)


def drop_redundant_link(keep: Path, extra: Path) -> bool:
    """Remove *extra* only while it is another name for the same file as *keep*.

    The data stays reachable through *keep*, so this never loses content.
    """
    try:
        keep_info = os.lstat(keep)
        extra_info = os.lstat(extra)
    except OSError:
        return False
    if not (stat.S_ISREG(keep_info.st_mode) and stat.S_ISREG(extra_info.st_mode)):
        return False
    if not os.path.samestat(keep_info, extra_info):
        return False
    try:
        os.unlink(extra)
    except OSError:
        return False
    return True


def _hold_name(src: Path) -> str:
    # Keep the original name visible for recovery, within NAME_MAX.
    name = src.name
    if len(name.encode("utf-8", "surrogateescape")) > 180:
        name = name[:60]
    return f"{uuid.uuid4().hex[:12]}-{name}"


def restore_name(held: Path, target: Path) -> bool:
    """Move a quarantined file back to *target* without replacing anything."""
    try:
        _rename_exclusive(held, target)
        return True
    except FileExistsError:
        return False
    except _Unsupported:
        pass
    except OSError:
        return False
    try:
        _hardlink(held, target)
    except OSError:
        return False
    drop_redundant_link(target, held)
    return True


def _strategy_link(
    src: Path, dst: Path, quarantine_dir: Path, expected: ExpectedState, before_copy: Callback
) -> None:
    try:
        _hardlink(src, dst)
    except OSError as exc:
        if _link_unsupported(exc):
            raise _Unsupported(str(exc)) from exc
        raise
    # dst is now a second name for the source. Take the source name away into
    # the private quarantine folder, then prove both names are one file.
    try:
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        held = quarantine_dir / _hold_name(src)
        os.rename(src, held)
    except OSError as exc:
        drop_redundant_link(src, dst)
        if exc.errno in LINK_FALLBACK_ERRNOS:
            raise _Unsupported(str(exc)) from exc
        raise
    if os.path.samestat(os.lstat(held), os.lstat(dst)):
        os.unlink(held)  # dst still holds the data
        return
    # Someone replaced the source between the link and the rename. dst holds
    # the file that was planned; put the newcomer back where it was.
    if restore_name(held, src):
        where = f"it was left at {src}"
    else:
        where = f"it is kept at {held}"
    raise MoveRaceError(
        f"{src} was replaced while it was being moved; the planned file is at "
        f"{dst} and the new file was not moved ({where})",
    )


# ---------------------------------------------------------------------------
# Verified exclusive copy
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def copy_exclusive(source: Path, destination: Path) -> str:
    """Copy into a newly created destination, fsync it, and return its SHA-256.

    ``O_EXCL`` guarantees an existing destination is never overwritten.
    On failure the partial copy, which this call created, is removed.
    """
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    descriptor = os.open(destination, flags, stat.S_IMODE(os.stat(source).st_mode))
    digest = hashlib.sha256()
    try:
        with open(source, "rb") as src, os.fdopen(descriptor, "wb") as dst:
            descriptor = -1
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        shutil.copystat(source, destination, follow_symlinks=False)
    except BaseException:
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            os.unlink(destination)
        except OSError:
            pass
        raise
    return digest.hexdigest()


def _same_version(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        os.path.samestat(before, after)
        and before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
    )


def _matches_expected(info: os.stat_result, expected: ExpectedState) -> bool:
    if not expected:
        return True
    if "size" in expected and int(expected["size"]) != info.st_size:
        return False
    if "mtime_ns" in expected and int(expected["mtime_ns"]) != info.st_mtime_ns:
        return False
    return True


def _strategy_copy(
    src: Path, dst: Path, quarantine_dir: Path, expected: ExpectedState, before_copy: Callback
) -> None:
    before = os.lstat(src)
    if not stat.S_ISREG(before.st_mode):
        raise OSError(errno.EINVAL, f"only regular files can be copied safely: {src}")
    if before_copy is not None:
        before_copy()
    digest = copy_exclusive(src, dst)
    try:
        copied = os.lstat(dst)
        if copied.st_size != before.st_size:
            raise OSError(errno.EIO, f"copy of {src} has the wrong size")
        expected_hash = (expected or {}).get("sha256")
        if expected_hash and digest != expected_hash:
            raise MoveRaceError(f"{src} changed while it was being copied")
        if _sha256(dst) != digest:
            raise OSError(errno.EIO, f"copy of {src} failed verification")
        after = os.lstat(src)
        if not _same_version(before, after) or not _matches_expected(after, expected):
            raise MoveRaceError(f"{src} changed while it was being copied")
    except BaseException:
        try:
            os.unlink(dst)  # our own verified-failed copy; src is untouched
        except OSError:
            pass
        raise
    os.unlink(src)


Strategy = Callable[[Path, Path, Path, ExpectedState, Callback], None]

# Tests replace this tuple to force one strategy.
_STRATEGIES: tuple = (_strategy_rename, _strategy_link, _strategy_copy)
STRATEGY_NAMES = {
    "rename-noreplace": _strategy_rename,
    "link-quarantine": _strategy_link,
    "verified-copy": _strategy_copy,
}


def move_no_overwrite(
    src: Path,
    dst: Path,
    *,
    quarantine_dir: Path,
    expected_state: ExpectedState = None,
    before_copy: Callback = None,
) -> None:
    """Move one regular file to *dst*, never replacing an existing entry.

    *quarantine_dir* must be a private, validated folder on the same volume as
    the root (``.file-organiser/quarantine/<transaction id>``). *before_copy*
    runs right before a copy fallback starts so callers can journal it.
    """
    src = Path(src)
    dst = Path(dst)
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, "destination already exists", os.fspath(dst))
    last: Optional[BaseException] = None
    for strategy in _STRATEGIES:
        try:
            strategy(src, dst, Path(quarantine_dir), expected_state, before_copy)
            return
        except _Unsupported as exc:
            last = exc
            continue
    raise OSError(
        errno.ENOTSUP, f"no safe move strategy works for {src} ({last})"
    )


# ---------------------------------------------------------------------------
# Recorded directories
# ---------------------------------------------------------------------------


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def make_dirs_recorded(
    root: Path,
    directory: Path,
    *,
    before_create: Optional[Callable[[str], None]] = None,
    created: Optional[List[str]] = None,
) -> List[str]:
    """Create missing folders top-down and return the ones this call made.

    Paths are relative POSIX strings. *before_create* runs before each
    ``mkdir`` (the journal writes its record there), and *created* receives
    each new folder as soon as it exists, so a failure part-way through can
    still be rolled back. A folder someone else creates at the same moment is
    not recorded as ours.
    """
    root_abs = _absolute(root)
    target = _absolute(directory)
    try:
        relative = target.relative_to(root_abs)
    except ValueError as exc:
        raise SafetyError(f"folder is outside selected folder: {directory}") from exc
    made: List[str] = []
    current = root_abs
    for part in relative.parts:
        current = current / part
        rel = current.relative_to(root_abs).as_posix()
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            if before_create is not None:
                before_create(rel)
            try:
                os.mkdir(current)
            except FileExistsError:
                info = os.lstat(current)
            else:
                made.append(rel)
                if created is not None:
                    created.append(rel)
                ensure_no_symlink_components(root_abs, current, include_leaf=True)
                continue
        if stat.S_ISLNK(info.st_mode):
            raise SafetyError(f"symlink path component is not allowed: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, "not a folder", os.fspath(current))
        ensure_no_symlink_components(root_abs, current, include_leaf=True)
    return made


def _safe_relative(value: object) -> Optional[PurePosixPath]:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        return None
    posix = PurePosixPath(value)
    if posix.is_absolute() or PureWindowsPath(value).drive:
        return None
    if any(part in ("", ".", "..") for part in posix.parts) or not posix.parts:
        return None
    return posix


def remove_recorded_dirs(root: Path, rel_dirs: Iterable[object]) -> List[str]:
    """Remove recorded folders that are still empty, deepest first.

    Only real directories inside *root* are touched, and only with ``rmdir``,
    so a folder that now holds anything (or was swapped for a symlink) stays.
    Entries come from user-editable history, so each one is checked again.
    """
    root_abs = _absolute(root)
    unique = {}
    for value in rel_dirs:
        rel = _safe_relative(value)
        if rel is not None:
            unique[rel.as_posix()] = rel
    removed: List[str] = []
    for key in sorted(unique, key=lambda item: (len(unique[item].parts), item), reverse=True):
        path = root_abs.joinpath(*unique[key].parts)
        if not is_within(path, root_abs, resolve=False):
            continue
        try:
            ensure_no_symlink_components(root_abs, path, include_leaf=True)
            info = os.lstat(path)
        except (SafetyError, OSError):
            continue
        if not stat.S_ISDIR(info.st_mode):
            continue
        try:
            os.rmdir(path)
        except OSError:
            # ENOTEMPTY/EEXIST: the folder holds something now, so it stays.
            # ENOENT: already gone. Anything else: leave it rather than fail
            # an undo whose files are already back.
            continue
        removed.append(key)
    return removed


def remove_empty_internal_dirs(path: Path, stop: Path) -> None:
    """rmdir *path* and its parents up to (not including) *stop* while empty."""
    current = _absolute(path)
    stop_abs = _absolute(stop)
    while current != stop_abs and is_within(current, stop_abs, resolve=False):
        try:
            os.rmdir(current)
        except FileNotFoundError:
            pass  # never created; its parent may still be empty
        except OSError:
            break
        current = current.parent


def fsync_dir(path: Path) -> None:
    """Flush a directory entry to disk where the OS supports it (not Windows)."""
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)
