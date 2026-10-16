"""Safe junk cleanup: empty files and common junk names, sent to the Trash.

Nothing here deletes a file. ``--apply`` moves each item to the OS Trash and
fails closed: if the Trash refuses an item it stays where it is and the
command reports it. Files that projects and tools rely on even when empty
(``__init__.py``, ``.gitkeep``, ``*.lock`` and so on) are never junk, and
nothing inside a project folder or an app bundle/library is touched.
"""
from __future__ import annotations

import fnmatch
import os
import stat
from pathlib import Path
from typing import List, Optional, Sequence, Set, Tuple

from rich.console import Console
from rich.table import Table

from .history import HISTORY_FILENAME
from .safety import (
    SafetyError,
    dangerous_target,
    ensure_no_symlink_components,
    is_package_dir,
    is_project_root,
)
from .scanner import HASH_CACHE_FILENAME, INTERNAL_FILENAMES, format_size, iter_files
from .trash import TrashUnavailableError, trash_available, trash_path

# Default junk filename patterns (name-only globs)
DEFAULT_JUNK_PATTERNS: List[str] = [
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
    "*~",
    "*.tmp",
    "*.temp",
    "ehthumbs.db",
    "Desktop.ini",
]

# Files that mean something even when empty. They are never junk.
KEEP_NAMES = frozenset(
    {
        "__init__.py",
        "py.typed",
        ".gitkeep",
        ".keep",
        ".nojekyll",
        ".gitignore",
        ".npmignore",
        ".localized",
        "Icon\r",
        "LOCK",
        ".file-organiser.lock",
    }
)
KEEP_PATTERNS = ("*.lock",)

# (path, reason, size, mtime_ns) as seen by the scan
_Entry = Tuple[Path, str, int, int]


def is_protected_path(path: Path) -> bool:
    """Return True if *path* must never be cleaned (history, markers, ...)."""
    name = path.name
    if name in INTERNAL_FILENAMES:
        return True
    if name in (HISTORY_FILENAME, HASH_CACHE_FILENAME):
        return True
    if name in KEEP_NAMES:
        return True
    return any(fnmatch.fnmatch(name, pattern) for pattern in KEEP_PATTERNS)


def is_kept_together(path: Path) -> bool:
    """True for a project folder or app bundle/library that clean leaves alone."""
    return is_package_dir(path) or is_project_root(path)


def matches_junk_name(name: str, patterns: Sequence[str]) -> bool:
    """True if *name* matches any junk glob pattern (case-sensitive for exact, fnmatch)."""
    for pattern in patterns:
        if fnmatch.fnmatch(name, pattern):
            return True
        # Case-insensitive for well-known Windows/macOS junk
        if fnmatch.fnmatch(name.lower(), pattern.lower()):
            return True
    return False


def _classify(path: Path, size: int, patterns: Sequence[str], empty_files: bool) -> Optional[str]:
    if is_protected_path(path):
        return None
    if empty_files and size == 0:
        return "empty (0 bytes)"
    if matches_junk_name(path.name, patterns):
        return f"junk name ({path.name})"
    return None


def _scan_junk(
    folder: Path,
    *,
    recursive: bool,
    empty_files: bool,
    patterns: Sequence[str],
    exclude: Sequence[str] | None,
    max_depth: int | None,
) -> List[_Entry]:
    results: List[_Entry] = []
    seen: Set[Path] = set()
    if is_kept_together(folder):
        return results

    def consider(path: Path) -> None:
        try:
            info = path.lstat()
        except OSError:
            return
        if not stat.S_ISREG(info.st_mode):
            return
        reason = _classify(path, int(info.st_size), patterns, empty_files)
        if reason is None:
            return
        if exclude:
            from .scanner import matches_exclude

            if matches_exclude(path, folder, exclude):
                return
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in seen:
            return
        seen.add(resolved)
        results.append((path, reason, int(info.st_size), int(info.st_mtime_ns)))

    if not recursive or (max_depth is not None and max_depth <= 0):
        try:
            entries = list(folder.iterdir())
        except OSError:
            return []
        for entry in entries:
            consider(entry)
        return results

    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        current = Path(dirpath)
        try:
            dir_depth = len(current.relative_to(folder).parts)
        except ValueError:
            dir_depth = 0

        keep_dirs: List[str] = []
        for d in dirnames:
            child = current / d
            if child.is_symlink():
                continue
            # Skip hidden dirs except we still want .DS_Store *files*, not walk into .git etc.
            if d.startswith(".") and d not in (".", ".."):
                continue
            if max_depth is not None and (dir_depth + 1) > max_depth:
                continue
            # Projects, app bundles and libraries are kept whole.
            if is_kept_together(child):
                continue
            keep_dirs.append(d)
        dirnames[:] = keep_dirs

        for name in filenames:
            consider(current / name)

    return results


def find_junk(
    folder: Path,
    *,
    recursive: bool = True,
    empty_files: bool = True,
    junk_patterns: Sequence[str] | None = None,
    exclude: Sequence[str] | None = None,
    max_depth: int | None = None,
) -> List[Tuple[Path, str, int]]:
    """Find junk candidates under *folder*.

    Returns list of ``(path, reason, size_bytes)``. Never includes history,
    the hash cache, keep markers such as ``__init__.py`` or ``.gitkeep``, or
    anything inside a project folder or app bundle/library. Hidden files are
    only considered when they match a junk pattern (e.g. ``.DS_Store``).
    """
    patterns = list(junk_patterns if junk_patterns is not None else DEFAULT_JUNK_PATTERNS)
    return [
        (path, reason, size)
        for path, reason, size, _mtime in _scan_junk(
            folder,
            recursive=recursive,
            empty_files=empty_files,
            patterns=patterns,
            exclude=exclude,
            max_depth=max_depth,
        )
    ]


def _recheck(
    folder: Path,
    entry: _Entry,
    patterns: Sequence[str],
    empty_files: bool,
) -> Optional[str]:
    """Return why *entry* must not be trashed now, or None if it still is junk."""
    path, _reason, size, mtime_ns = entry
    try:
        ensure_no_symlink_components(folder, path, include_leaf=True)
        info = path.lstat()
    except FileNotFoundError:
        return "already gone"
    except (SafetyError, OSError) as exc:
        return str(exc)
    if not stat.S_ISREG(info.st_mode):
        return "is no longer a regular file"
    if int(info.st_size) != size or int(info.st_mtime_ns) != mtime_ns:
        return "changed since the scan"
    if _classify(path, size, patterns, empty_files) is None:
        return "no longer looks like junk"
    return None


def clean_folder(
    folder: Path,
    console: Console,
    *,
    apply: bool = False,
    empty_files: bool = True,
    junk_patterns: Sequence[str] | None = None,
    recursive: bool = True,
    exclude: Sequence[str] | None = None,
    max_depth: int | None = None,
    quiet: bool = False,
    force: bool = False,
    errors_out: Optional[List[str]] = None,
) -> int:
    """Scan for junk and optionally move it to the Trash. Dry-run unless *apply*.

    Returns the number of files that would be / were moved to the Trash.
    Problems (a refused folder, a Trash failure) are printed and, when
    *errors_out* is given, appended to it so callers can exit non-zero.
    """
    errors: List[str] = []

    def finish(count: int) -> int:
        if errors_out is not None:
            errors_out.extend(errors)
        return count

    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]Error:[/red] '{folder}' is not a valid directory.")
        errors.append(f"not a valid directory: {folder}")
        return finish(0)
    danger = dangerous_target(folder, action="clean")
    if danger and not force:
        console.print(f"[red]Error:[/red] {danger}; pass --i-mean-it to continue.")
        errors.append(danger)
        return finish(0)

    patterns = list(junk_patterns if junk_patterns is not None else DEFAULT_JUNK_PATTERNS)
    candidates = _scan_junk(
        folder,
        recursive=recursive,
        empty_files=empty_files,
        patterns=patterns,
        exclude=exclude,
        max_depth=max_depth,
    )

    if not candidates:
        if is_kept_together(folder):
            console.print(
                "[green]No junk files found.[/green] This is a project folder or "
                "an app bundle/library, so clean leaves everything in it alone."
            )
        else:
            console.print("[green]No junk files found.[/green]")
        return finish(0)

    table = Table(
        title=f"{'Clean (apply)' if apply else 'Clean (dry-run)'}: {folder}",
        header_style="bold cyan",
    )
    table.add_column("Path", style="white")
    table.add_column("Reason", style="yellow")
    table.add_column("Size", justify="right", style="magenta")

    total_bytes = 0
    for path, reason, size, _mtime in sorted(candidates, key=lambda x: str(x[0])):
        total_bytes += size
        try:
            rel = str(path.relative_to(folder))
        except ValueError:
            rel = str(path)
        table.add_row(rel, reason, format_size(size))

    console.print(table)

    if not apply:
        if not quiet:
            console.print(
                f"[yellow]Dry run:[/yellow] would move {len(candidates)} file(s) "
                f"({format_size(total_bytes)}) to the Trash. "
                "Re-run with [bold]--apply[/bold] to do it."
            )
        return finish(len(candidates))

    if not trash_available():
        message = "Trash is unavailable; nothing was deleted"
        console.print(f"[red]Error:[/red] {message}.")
        errors.append(message)
        return finish(0)

    trashed = 0
    trashed_bytes = 0
    skipped: List[str] = []
    for entry in sorted(candidates, key=lambda x: str(x[0])):
        path, _reason, size, _mtime = entry
        try:
            rel = str(path.relative_to(folder))
        except ValueError:
            rel = str(path)
        problem = _recheck(folder, entry, patterns, empty_files)
        if problem is not None:
            skipped.append(f"{rel}: {problem}")
            continue
        try:
            trash_path(path)
        except TrashUnavailableError as exc:
            errors.append(f"{rel}: {exc}")
            continue
        trashed += 1
        trashed_bytes += size

    if not quiet:
        console.print(
            f"[green]✓[/green] Moved {trashed} junk file(s) "
            f"({format_size(trashed_bytes)}) to the Trash."
        )
        for note in skipped:
            console.print(f"  [yellow]skipped[/yellow] {note}")
    if errors and not quiet:
        console.print(
            f"[red]{len(errors)} file(s) could not be moved to the Trash "
            "and were left in place:[/red]"
        )
        for err in errors:
            console.print(f"  [red]•[/red] {err}")

    return finish(trashed)
