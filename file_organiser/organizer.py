"""Core logic for scanning, organizing, previewing, undoing, stats, and prune."""
from __future__ import annotations

import json
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple

from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.tree import Tree as RichTree

from .history import HISTORY_FILENAME, HistoryError, HistoryManager
from .journal import JournalError
from .report import write_report
from .rules import category_for_path
from .safety import (
    SafetyError,
    dangerous_target,
    is_within,
    numbered_candidates,
    reservation_key,
    resolved_root,
    validate_category_name,
    validate_destination_path,
)
from .scanner import format_size, iter_files, matches_include, planning_key, scan_folder
from .transaction import (
    PlanError,
    TransactionResult,
    build_plan,
    execute_plan,
    latest_snapshot,
    read_plan,
    snapshot_tracks_dirs,
    undo_latest,
)

ConflictStrategy = Literal["rename", "skip", "overwrite"]
DateSource = Literal["mtime", "ctime"]
DuplicatePolicy = Literal["keep", "skip"]

def unique_destination(dest: Path) -> Path:
    """If dest already exists, append ' (1)', ' (2)', ... until unique.

    A name that already ends in ' (n)' continues from n + 1.
    """
    if not dest.exists():
        return dest
    for candidate in numbered_candidates(dest):
        if not candidate.exists():
            return candidate
    raise AssertionError("unreachable")  # pragma: no cover


def _within(root: Path, folder: Path, path: Path) -> Path:
    """*path* (found under *folder*) re-expressed below the resolved *root*."""
    try:
        return root / path.relative_to(folder)
    except ValueError:
        return path


def _reserve_destination(
    dest: Path,
    planned: set,
    on_conflict: str,
) -> Optional[Path]:
    """Pick the destination for one planned move, or None to skip it.

    *planned* holds :func:`reservation_key` values, so two names that a
    case-insensitive or normalising volume would merge never both appear.
    """
    taken = dest.exists() or reservation_key(dest) in planned
    if taken:
        if on_conflict == "skip":
            return None
        if on_conflict == "overwrite" and reservation_key(dest) not in planned:
            # Allow overwrite of an existing file; still avoid a double plan.
            planned.add(reservation_key(dest))
            return dest
        for candidate in numbered_candidates(dest):
            if not candidate.exists() and reservation_key(candidate) not in planned:
                dest = candidate
                break
    planned.add(reservation_key(dest))
    return dest


# Public alias used by tests / external callers
_unique_destination = unique_destination


def resolve_destination(
    dest: Path,
    on_conflict: ConflictStrategy = "rename",
) -> Optional[Path]:
    """Resolve dest according to conflict strategy.

    Returns None if the file should be skipped.
    """
    if not dest.exists():
        return dest
    if on_conflict == "skip":
        return None
    if on_conflict == "overwrite":
        return dest
    return unique_destination(dest)


def target_directory(
    folder: Path,
    category: str,
    src: Path,
    *,
    by_date: bool = False,
    date_source: DateSource = "mtime",
) -> Path:
    """Compute the destination directory for a file."""
    base = folder / validate_category_name(category)
    if not by_date:
        return base
    try:
        st = src.stat()
        ts = st.st_ctime if date_source == "ctime" else st.st_mtime
    except OSError:
        ts = datetime.now().timestamp()
    dt = datetime.fromtimestamp(ts)
    return base / f"{dt.year:04d}" / f"{dt.month:02d}"


SKIP_EXISTS = "destination exists"
SKIP_UNSAFE = "unsafe destination"
SKIP_DUPLICATE = "duplicate (left in place)"


def skip_key(reason: str) -> str:
    """The summary bucket for a skip reason ('duplicate of x' -> one bucket)."""
    return SKIP_DUPLICATE if reason.startswith("duplicate of ") else reason


def summarize_skips(skipped: Sequence[Tuple[Path, str]]) -> Dict[str, int]:
    """``{reason: count}``, most common first."""
    counts: Dict[str, int] = {}
    for _path, reason in skipped:
        key = skip_key(reason)
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _rel(folder: Path, path: Path) -> str:
    try:
        return path.relative_to(folder).as_posix()
    except ValueError:
        return path.as_posix()


@dataclass
class MovePlan:
    """Planned organise rows plus everything that was left alone, and why."""

    rows: List[Tuple[Path, Path, str]] = field(default_factory=list)
    # Human-readable skip lines (kept for the plan's ``skipped`` list).
    skips: List[str] = field(default_factory=list)
    # (path, reason) for every file or folder left where it is.
    skipped: List[Tuple[Path, str]] = field(default_factory=list)
    # {"limit": N, "total": M} when --max-files cut the plan short.
    truncated: Optional[Dict[str, int]] = None
    # Set when the folder itself cannot be organised.
    error: str = ""

    @property
    def pairs(self) -> List[Tuple[Path, Path]]:
        return [(src, dest) for src, dest, _category in self.rows]

    @property
    def skip_summary(self) -> Dict[str, int]:
        return summarize_skips(self.skipped)

    def skip(self, folder: Path, path: Path, reason: str, line: str = "") -> None:
        self.skipped.append((path, reason))
        self.skips.append(line or f"{reason}: {_rel(folder, path)}")


def _destination_dir(
    root: Path,
    folder: Path,
    category: str,
    src: Path,
    *,
    by_date: bool,
    date_source: DateSource,
    keep_structure: bool,
) -> Path:
    base = target_directory(root, category, src, by_date=by_date, date_source=date_source)
    if keep_structure:
        try:
            parents = src.relative_to(folder).parent.parts
        except ValueError:
            parents = ()
        for part in parents:
            if validate_category_name(part) != part:
                raise SafetyError(f"unsafe folder name: {part!r}")
            base = base / part
    return base


def _skip_duplicates(
    root: Path,
    folder: Path,
    candidates: List[Tuple[Path, Path, str]],
    plan: MovePlan,
) -> List[Tuple[Path, Path, str]]:
    """Leave identical copies where they are. Never deletes anything.

    Only files that share a size with another planned source, or with a file
    already in their destination folder, are hashed. The first copy in plan
    order is kept; later ones are skipped as ``duplicate of <rel>``.
    """
    from .duplicates import HashCache, file_sha256

    # Read an existing cache if there is one; planning never writes it.
    cache = HashCache(root)
    digests: Dict[Path, Optional[str]] = {}

    def digest(path: Path) -> Optional[str]:
        if path not in digests:
            value = cache.get(path)
            if value is None:
                try:
                    value = file_sha256(path)
                except OSError:
                    value = None
                else:
                    cache.put(path, value)
            digests[path] = value
        return digests[path]

    def size_of(path: Path) -> int:
        try:
            info = path.lstat()
        except OSError:
            return -1
        return int(info.st_size) if stat.S_ISREG(info.st_mode) else -1

    sizes = {src: size_of(src) for src, _dest, _cat in candidates}
    planned_sizes: Dict[int, int] = defaultdict(int)
    for size in sizes.values():
        planned_sizes[size] += 1

    existing: Dict[Path, Dict[int, List[Path]]] = {}

    def existing_at(directory: Path) -> Dict[int, List[Path]]:
        if directory not in existing:
            found: Dict[int, List[Path]] = defaultdict(list)
            try:
                entries = sorted(directory.iterdir())
            except OSError:
                entries = []
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                size = size_of(entry)
                if size > 0:
                    found[size].append(entry)
            existing[directory] = found
        return existing[directory]

    kept: List[Tuple[Path, Path, str]] = []
    first_copy: Dict[Tuple[int, str], Path] = {}
    for src, dest, category in candidates:
        size = sizes[src]
        # Empty files are never "copies" of each other.
        if size <= 0:
            kept.append((src, dest, category))
            continue
        twin: Optional[Path] = None
        for other in existing_at(dest.parent).get(size, []):
            if digest(other) is not None and digest(other) == digest(src):
                twin = other
                break
        if twin is None and planned_sizes[size] > 1:
            value = digest(src)
            if value is not None:
                twin = first_copy.get((size, value))
                if twin is None:
                    first_copy[(size, value)] = src
        if twin is None:
            kept.append((src, dest, category))
            continue
        try:
            label = twin.relative_to(root).as_posix()
        except ValueError:
            label = _rel(folder, twin)
        plan.skip(folder, src, f"duplicate of {label}")
    return kept


def _plan_assignments(
    folder: Path,
    root: Path,
    assignments: Sequence[Tuple[Path, str]],
    planned: set,
    plan: MovePlan,
    *,
    by_date: bool,
    date_source: DateSource,
    on_conflict: ConflictStrategy,
    keep_structure: bool,
    duplicates: DuplicatePolicy,
    max_files: Optional[int],
) -> MovePlan:
    candidates: List[Tuple[Path, Path, str]] = []
    for src, category in assignments:
        try:
            dest_dir = _destination_dir(
                root,
                folder,
                category,
                src,
                by_date=by_date,
                date_source=date_source,
                keep_structure=keep_structure,
            )
            dest = validate_destination_path(
                root, dest_dir / src.name, allow_existing=True
            )
        except SafetyError as exc:
            plan.skip(
                folder, src, SKIP_UNSAFE, f"unsafe destination for {src.name}: {exc}"
            )
            continue
        # Avoid same-path no-ops
        try:
            if src.resolve() == dest.resolve():
                continue
        except OSError:
            pass
        candidates.append((src, dest, category))

    if duplicates == "skip":
        candidates = _skip_duplicates(root, folder, candidates, plan)
    if max_files is not None and len(candidates) > max_files:
        plan.truncated = {"limit": int(max_files), "total": len(candidates)}
        candidates = candidates[: max(0, int(max_files))]

    for src, dest, category in candidates:
        chosen = _reserve_destination(dest, planned, on_conflict)
        if chosen is None:
            plan.skip(folder, src, SKIP_EXISTS, f"skip (exists): {src.name}")
            continue
        plan.rows.append((src, chosen, category))
    return plan


def plan_moves_detailed(
    folder: Path,
    rules: Dict[str, List[str]],
    *,
    recursive: bool = False,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    older_than: float | None = None,
    newer_than: float | None = None,
    by_date: bool = False,
    date_source: DateSource = "mtime",
    on_conflict: ConflictStrategy = "rename",
    use_mime: bool = False,
    use_magic: bool = False,
    use_smart: bool = False,
    max_depth: int | None = None,
    settle: float = 0,
    include_projects: bool = False,
    keep_structure: bool = False,
    duplicates: DuplicatePolicy = "keep",
    max_files: Optional[int] = None,
    assign: Optional[
        Callable[[List[Tuple[Path, str]]], List[Tuple[Path, str]]]
    ] = None,
) -> MovePlan:
    """Plan organise rows and record every skip with its reason.

    Rows come out in the scanner's deterministic order. ``keep_structure``
    only applies to a recursive scan. ``assign`` may rewrite the
    ``(source, category)`` list before destinations are chosen (used by
    ``--interactive``).
    """
    plan = MovePlan()
    if max_files is not None and int(max_files) < 1:
        plan.error = "--max-files must be at least 1"
        plan.skips.append(plan.error)
        return plan
    try:
        root = resolved_root(folder)
    except SafetyError as exc:
        plan.error = str(exc)
        plan.skips.append(plan.error)
        return plan
    scan_skips: List[Tuple[Path, str]] = []
    grouped = scan_folder(
        folder,
        rules,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        older_than=older_than,
        newer_than=newer_than,
        use_mime=use_mime,
        use_magic=use_magic,
        use_smart=use_smart,
        max_depth=max_depth,
        settle=settle,
        include_projects=include_projects,
        skipped=scan_skips,
    )
    for path, reason in scan_skips:
        plan.skip(folder, path, reason)
    assignments = [(src, category) for category, files in grouped.items() for src in files]
    assignments.sort(key=lambda item: planning_key(item[0], folder))
    # Reservation keys of destinations planned in this run. Sources are
    # reserved too: no move may land on another file's current name.
    planned: set = {reservation_key(_within(root, folder, src)) for src, _ in assignments}
    if assign is not None:
        assignments = assign(assignments)
    return _plan_assignments(
        folder,
        root,
        assignments,
        planned,
        plan,
        by_date=by_date,
        date_source=date_source,
        on_conflict=on_conflict,
        keep_structure=keep_structure and recursive,
        duplicates=duplicates,
        max_files=max_files,
    )


def plan_moves(
    folder: Path,
    rules: Dict[str, List[str]],
    *,
    recursive: bool = False,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    older_than: float | None = None,
    newer_than: float | None = None,
    by_date: bool = False,
    date_source: DateSource = "mtime",
    on_conflict: ConflictStrategy = "rename",
    use_mime: bool = False,
    use_magic: bool = False,
    use_smart: bool = False,
    max_depth: int | None = None,
    settle: float = 0,
    include_projects: bool = False,
    keep_structure: bool = False,
    duplicates: DuplicatePolicy = "keep",
    max_files: Optional[int] = None,
) -> Tuple[List[Tuple[Path, Path]], List[str]]:
    """Plan (src, dest) pairs without performing I/O beyond scanning/stat.

    Returns (pairs, skip_messages). :func:`plan_moves_detailed` also gives
    the reason for each skip and whether ``max_files`` truncated the plan.
    """
    plan = plan_moves_detailed(
        folder,
        rules,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        older_than=older_than,
        newer_than=newer_than,
        by_date=by_date,
        date_source=date_source,
        on_conflict=on_conflict,
        use_mime=use_mime,
        use_magic=use_magic,
        use_smart=use_smart,
        max_depth=max_depth,
        settle=settle,
        include_projects=include_projects,
        keep_structure=keep_structure,
        duplicates=duplicates,
        max_files=max_files,
    )
    return plan.pairs, plan.skips


def plan_document(
    folder: Path,
    plan: MovePlan,
    *,
    mode: str = "move",
    on_conflict: ConflictStrategy = "rename",
    profile: str | None = None,
    content_hash: bool = False,
) -> Dict[str, Any]:
    """A transaction plan for *plan*'s rows, with ``skip_summary`` attached."""
    document = build_plan(
        folder,
        plan.rows,
        mode=mode,
        on_conflict=on_conflict,
        skipped=plan.skips,
        profile=profile,
        content_hash=content_hash,
    )
    document["skip_summary"] = plan.skip_summary
    if plan.truncated:
        document["truncated"] = dict(plan.truncated)
    return document


def build_preview_plan(
    folder: Path,
    rules: Dict[str, List[str]],
    *,
    recursive: bool = False,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    older_than: float | None = None,
    newer_than: float | None = None,
    by_date: bool = False,
    date_source: DateSource = "mtime",
    use_mime: bool = False,
    use_magic: bool = False,
    use_smart: bool = False,
    max_depth: int | None = None,
    on_conflict: ConflictStrategy = "rename",
    mode: str = "move",
    profile: str | None = None,
    content_hash: bool = False,
    settle: float = 0,
    include_projects: bool = False,
    keep_structure: bool = False,
    duplicates: DuplicatePolicy = "keep",
    max_files: Optional[int] = None,
) -> Dict[str, Any]:
    """Build a versioned, fingerprinted, machine-readable organize plan.

    The plan carries ``skip_summary`` (``{reason: count}``) and, when
    ``max_files`` cut it short, ``truncated`` (``{limit, total}``).
    """
    plan = plan_moves_detailed(
        folder,
        rules,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        older_than=older_than,
        newer_than=newer_than,
        by_date=by_date,
        date_source=date_source,
        on_conflict=on_conflict,
        use_mime=use_mime,
        use_magic=use_magic,
        use_smart=use_smart,
        max_depth=max_depth,
        settle=settle,
        include_projects=include_projects,
        keep_structure=keep_structure,
        duplicates=duplicates,
        max_files=max_files,
    )
    if plan.error:
        raise PlanError(plan.error)
    return plan_document(
        folder,
        plan,
        mode=mode,
        on_conflict=on_conflict,
        profile=profile,
        content_hash=content_hash,
    )


def print_skipped(
    console: Console,
    plan: MovePlan,
    *,
    title: str = "Skipped",
) -> None:
    """Print a reason / count / examples table for everything left alone."""
    if not plan.skipped:
        return
    examples: Dict[str, List[str]] = defaultdict(list)
    for path, reason in plan.skipped:
        examples[skip_key(reason)].append(path.name)
    table = Table(title=title, header_style="bold cyan")
    table.add_column("Reason", style="yellow")
    table.add_column("Count", justify="right", style="magenta")
    table.add_column("Examples", style="white")
    for reason, count in plan.skip_summary.items():
        names = examples[reason]
        shown = ", ".join(names[:3])
        if len(names) > 3:
            shown += f", ... (+{len(names) - 3} more)"
        table.add_row(escape(reason), str(count), escape(shown))
    console.print(table)


def print_truncated(console: Console, plan: MovePlan) -> None:
    if plan.truncated:
        console.print(
            f"[yellow]Planned {len(plan.rows)} of {plan.truncated['total']} files; "
            "run again to continue.[/yellow]"
        )


def preview(
    folder: Path,
    rules: Dict[str, List[str]],
    console: Console,
    *,
    recursive: bool = False,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    by_date: bool = False,
    date_source: DateSource = "mtime",
    use_mime: bool = False,
    use_magic: bool = False,
    use_smart: bool = False,
    max_depth: int | None = None,
    older_than: float | None = None,
    newer_than: float | None = None,
    quiet: bool = False,
    as_json: bool = False,
    on_conflict: ConflictStrategy = "rename",
    profile: str | None = None,
    content_hash: bool | None = None,
    settle: float = 0,
    include_projects: bool = False,
    keep_structure: bool = False,
    duplicates: DuplicatePolicy = "keep",
    max_files: Optional[int] = None,
) -> bool:
    """Show what would be organized, without moving anything.

    When *as_json* is True, print a machine-readable plan to stdout.
    Returns False when the folder cannot be previewed.
    """
    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]Error:[/red] '{escape(str(folder))}' is not a valid directory.")
        return False

    options: Dict[str, Any] = dict(
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        by_date=by_date,
        date_source=date_source,
        use_mime=use_mime,
        use_magic=use_magic,
        use_smart=use_smart,
        max_depth=max_depth,
        older_than=older_than,
        newer_than=newer_than,
        on_conflict=on_conflict,
        settle=settle,
        include_projects=include_projects,
        keep_structure=keep_structure,
        duplicates=duplicates,
        max_files=max_files,
    )
    if keep_structure and not recursive and not as_json:
        console.print(_KEEP_STRUCTURE_NOTE)
    if as_json:
        try:
            plan_json = build_preview_plan(
                folder,
                rules,
                profile=profile,
                # A JSON plan is potentially long-lived, so strong verification is
                # the safe default. In-memory/table previews stay metadata-only.
                content_hash=as_json if content_hash is None else content_hash,
                **options,
            )
        except (PlanError, SafetyError, OSError) as exc:
            print(json.dumps({"error": str(exc)}, indent=2))
            return False
        # Print raw JSON to stdout (no rich styling) for machine consumers
        print(json.dumps(plan_json, indent=2))
        return True

    plan = plan_moves_detailed(folder, rules, **options)
    if plan.error:
        console.print(f"[red]Error:[/red] {escape(plan.error)}")
        return False
    grouped: Dict[str, List[Tuple[Path, Path]]] = defaultdict(list)
    for src, dest, category in plan.rows:
        grouped[category].append((src, dest))
    if not grouped:
        console.print(f"[yellow]No files to organize in[/yellow] {escape(str(folder))}")
        print_skipped(console, plan)
        return True

    table = Table(title=f"Preview: {escape(str(folder))}", header_style="bold cyan")
    table.add_column("Category", style="green")
    table.add_column("Count", justify="right", style="magenta")
    table.add_column("Example files", style="white")

    root = resolved_root(folder)
    total = 0
    for category in sorted(grouped.keys()):
        rows = grouped[category]
        total += len(rows)
        examples = ", ".join(src.name for src, _dest in rows[:3])
        if len(rows) > 3:
            examples += f", ... (+{len(rows) - 3} more)"
        label = category
        if by_date or keep_structure:
            try:
                label = rows[0][1].parent.relative_to(root).as_posix()
            except ValueError:
                label = category
        table.add_row(escape(label), str(len(rows)), escape(examples))

    console.print(table)
    print_skipped(console, plan)
    print_truncated(console, plan)
    if not quiet:
        console.print(
            f"[bold]Total:[/bold] {total} file(s) across {len(grouped)} categor(ies)"
        )
    return True


def show_stats(
    folder: Path,
    rules: Dict[str, List[str]],
    console: Console,
    *,
    recursive: bool = True,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    use_mime: bool = False,
    max_depth: int | None = None,
    top_n: int = 10,
    quiet: bool = False,
) -> None:
    """Scan folder and print totals, category breakdown, and largest files."""
    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]Error:[/red] '{folder}' is not a valid directory.")
        return

    # Stats includes files already in category folders
    category_names = set(rules.keys()) | {"Other"}
    files = iter_files(
        folder,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        category_names=category_names,
        skip_category_folders=False,
        guards=False,
        max_depth=max_depth,
    )

    if not files:
        console.print(f"[yellow]No files found in[/yellow] {folder}")
        return

    # Category + size
    by_cat_count: Dict[str, int] = {}
    by_cat_bytes: Dict[str, int] = {}
    sizes: List[Tuple[Path, int]] = []
    total_bytes = 0

    for path in files:
        try:
            size = path.stat().st_size
        except OSError:
            continue
        cat = category_for_path(path, rules, use_mime=use_mime)
        by_cat_count[cat] = by_cat_count.get(cat, 0) + 1
        by_cat_bytes[cat] = by_cat_bytes.get(cat, 0) + size
        sizes.append((path, size))
        total_bytes += size

    total_files = sum(by_cat_count.values())

    console.print(f"[bold]Stats for[/bold] [cyan]{folder}[/cyan]")
    console.print(
        f"  Files: [bold]{total_files}[/bold]  "
        f"Size: [bold]{format_size(total_bytes)}[/bold] ({total_bytes:,} bytes)"
    )

    table = Table(title="By category", header_style="bold cyan")
    table.add_column("Category", style="green")
    table.add_column("Count", justify="right", style="magenta")
    table.add_column("Size", justify="right", style="white")
    table.add_column("Bytes", justify="right", style="dim")

    for cat in sorted(by_cat_count.keys(), key=lambda c: (-by_cat_bytes.get(c, 0), c)):
        table.add_row(
            cat,
            str(by_cat_count[cat]),
            format_size(by_cat_bytes[cat]),
            f"{by_cat_bytes[cat]:,}",
        )
    console.print(table)

    sizes.sort(key=lambda x: x[1], reverse=True)
    top = sizes[: max(1, top_n)]
    large = Table(title=f"Largest files (top {len(top)})", header_style="bold cyan")
    large.add_column("#", justify="right", style="dim")
    large.add_column("Size", justify="right", style="magenta")
    large.add_column("Path", style="white")
    for i, (p, sz) in enumerate(top, 1):
        try:
            rel = str(p.relative_to(folder))
        except ValueError:
            rel = str(p)
        large.add_row(str(i), format_size(sz), rel)
    console.print(large)


def prune_empty_dirs(
    folder: Path,
    console: Console | None = None,
    *,
    dry_run: bool = False,
    quiet: bool = False,
) -> int:
    """Remove empty directories under *folder* (never the root itself).

    Never deletes non-empty directories. Returns the number of dirs removed
    (or that would be removed in dry-run).
    """
    if not folder.exists() or not folder.is_dir():
        if console and not quiet:
            console.print(f"[red]Error:[/red] '{folder}' is not a valid directory.")
        return 0

    removed = 0
    # Multiple passes: removing a leaf may empty its parent
    while True:
        dirs = sorted(
            [
                p
                for p in folder.rglob("*")
                if p.is_dir() and not p.is_symlink()
            ],
            key=lambda p: len(p.parts),
            reverse=True,
        )
        pass_removed = 0
        for d in dirs:
            if d == folder:
                continue
            # Skip hidden dirs (and anything under them already pruned by walk)
            if any(part.startswith(".") for part in d.relative_to(folder).parts):
                continue
            try:
                # Empty if no entries (or only empty after previous removals)
                entries = list(d.iterdir())
            except OSError:
                continue
            if entries:
                continue
            try:
                if dry_run:
                    if console and not quiet:
                        console.print(f"  [dim]would remove empty[/dim] {d}")
                else:
                    d.rmdir()
                    if console and not quiet:
                        console.print(f"  [dim]removed empty[/dim] {d}")
                removed += 1
                pass_removed += 1
            except OSError:
                pass
        if dry_run or pass_removed == 0:
            break

    if console and not quiet:
        if dry_run:
            console.print(
                f"[yellow]Dry run:[/yellow] would remove {removed} empty director(ies)."
            )
        else:
            console.print(
                f"[green]✓[/green] Removed {removed} empty director(ies)."
            )
    return removed


def _prompt_category(
    path: Path,
    categories: Sequence[str],
    default: str = "Other",
) -> Optional[str]:
    """Prompt the user for a category. Returns None to skip the file."""
    cats = list(categories)
    if default not in cats:
        cats = list(cats) + [default]
    listing = ", ".join(cats)
    while True:
        try:
            raw = input(
                f"  {path.name} → category [{default}] "
                f"(or 'skip' / one of: {listing}): "
            ).strip()
        except EOFError:
            return default
        if not raw:
            return default
        if raw.lower() in ("skip", "s", "-"):
            return None
        # Case-insensitive match against known categories
        for c in cats:
            if c.lower() == raw.lower():
                return c
        # Allow free-form category names
        return raw


def _interactive_assign(
    console: Console,
    rules: Dict[str, List[str]],
) -> Callable[[List[Tuple[Path, str]]], List[Tuple[Path, str]]]:
    """An ``assign`` hook that asks for a category for each Other file."""
    from .rules import OTHER_CATEGORY

    category_choices = sorted(rules.keys())
    if OTHER_CATEGORY not in category_choices:
        category_choices.append(OTHER_CATEGORY)

    def assign(assignments: List[Tuple[Path, str]]) -> List[Tuple[Path, str]]:
        others = [src for src, category in assignments if category == OTHER_CATEGORY]
        if others:
            console.print(
                f"[cyan]Interactive:[/cyan] {len(others)} file(s) in "
                f"{OTHER_CATEGORY} — pick a category or skip "
                f"(default: {OTHER_CATEGORY})"
            )
        chosen: List[Tuple[Path, str]] = []
        for src, category in assignments:
            if category != OTHER_CATEGORY:
                chosen.append((src, category))
                continue
            picked = _prompt_category(src, category_choices, default=OTHER_CATEGORY)
            if picked is None:
                console.print(f"  [dim]skipped[/dim] {escape(src.name)}")
                continue
            chosen.append((src, picked))
        return chosen

    return assign


def plan_moves_interactive(
    folder: Path,
    rules: Dict[str, List[str]],
    console: Console,
    *,
    recursive: bool = False,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    by_date: bool = False,
    date_source: DateSource = "mtime",
    on_conflict: ConflictStrategy = "rename",
    use_mime: bool = False,
    use_magic: bool = False,
    use_smart: bool = False,
    max_depth: int | None = None,
    older_than: float | None = None,
    newer_than: float | None = None,
    settle: float = 0,
    include_projects: bool = False,
    keep_structure: bool = False,
    duplicates: DuplicatePolicy = "keep",
    max_files: Optional[int] = None,
) -> Tuple[List[Tuple[Path, Path]], List[str]]:
    """Like plan_moves, but prompt for category on Other/unknown files."""
    plan = plan_moves_detailed(
        folder,
        rules,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        by_date=by_date,
        date_source=date_source,
        on_conflict=on_conflict,
        use_mime=use_mime,
        use_magic=use_magic,
        use_smart=use_smart,
        max_depth=max_depth,
        older_than=older_than,
        newer_than=newer_than,
        settle=settle,
        include_projects=include_projects,
        keep_structure=keep_structure,
        duplicates=duplicates,
        max_files=max_files,
        assign=_interactive_assign(console, rules),
    )
    return plan.pairs, plan.skips


_KEEP_STRUCTURE_NOTE = (
    "[yellow]Note:[/yellow] --keep-structure only applies with --recursive; "
    "it has no effect here."
)


@dataclass
class OrganizeOutcome:
    """What an organise (or undo / rename) run did, for the CLI and watch."""

    ok: bool
    result: Optional[TransactionResult] = None
    skipped: List[Tuple[Path, str]] = field(default_factory=list)
    skip_summary: Dict[str, int] = field(default_factory=dict)
    truncated: Optional[Dict[str, int]] = None
    message: str = ""
    mode: str = "move"
    rows: List[Tuple[Path, Path, str]] = field(default_factory=list)

    @property
    def completed(self) -> int:
        return self.result.completed if self.result is not None else 0


def prune_emptied_dirs(
    root: Path,
    sources: Sequence[Path],
    console: Console | None = None,
    *,
    quiet: bool = False,
) -> int:
    """Remove source folders that this transaction left empty.

    Walks up from each moved source's folder toward *root*, deepest first.
    *root* itself, hidden folders and anything that still has entries are
    left alone, so a folder that was already empty before the run (and so
    held no source) is never touched.
    """
    candidates: set = set()
    for source in sources:
        parent = source.parent
        while parent != root and is_within(parent, root, resolve=False):
            candidates.add(parent)
            parent = parent.parent
    removed = 0
    for directory in sorted(candidates, key=lambda p: (len(p.parts), str(p)), reverse=True):
        try:
            rel = directory.relative_to(root)
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        if directory.is_symlink() or not directory.is_dir():
            continue
        try:
            if any(directory.iterdir()):
                continue
            directory.rmdir()
        except OSError:
            continue
        removed += 1
        if console and not quiet:
            console.print(f"  [dim]removed empty[/dim] {escape(rel.as_posix())}")
    if console and not quiet and removed:
        console.print(f"[green]✓[/green] Removed {removed} emptied folder(s).")
    return removed


def organize_outcome(
    folder: Path,
    rules: Dict[str, List[str]],
    console: Console,
    *,
    dry_run: bool = False,
    recursive: bool = False,
    copy: bool = False,
    symlink: bool = False,
    by_date: bool = False,
    date_source: DateSource = "mtime",
    min_size: int = 0,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    on_conflict: ConflictStrategy = "rename",
    report_path: Optional[Path] = None,
    use_mime: bool = False,
    use_magic: bool = False,
    use_smart: bool = False,
    max_depth: int | None = None,
    prune_empty: bool = False,
    interactive: bool = False,
    quiet: bool = False,
    verbose: bool = False,
    force: bool = False,
    older_than: float | None = None,
    newer_than: float | None = None,
    settle: float = 0,
    include_projects: bool = False,
    keep_structure: bool = False,
    duplicates: DuplicatePolicy = "keep",
    max_files: Optional[int] = None,
) -> OrganizeOutcome:
    """Plan and run one organise transaction and report what happened.

    *symlink* creates a symlink at the destination pointing at the source
    (sources stay in place). Preferred over copy when both are set.
    When *interactive* is True, prompt for a category for each Other file.
    """
    mode = "symlink" if symlink else ("copy" if copy else "move")
    if not folder.exists() or not folder.is_dir():
        message = f"'{folder}' is not a valid directory."
        console.print(f"[red]Error:[/red] {escape(message)}")
        return OrganizeOutcome(ok=False, message=message, mode=mode)
    danger = dangerous_target(folder)
    if danger and not force:
        message = f"{danger}; pass --i-mean-it to continue"
        console.print(f"[red]Refused:[/red] {escape(message)}")
        return OrganizeOutcome(ok=False, message=message, mode=mode)

    if symlink and copy and verbose:
        console.print("[yellow]Both --symlink and --copy set; using symlink.[/yellow]")
    if keep_structure and not recursive:
        console.print(_KEEP_STRUCTURE_NOTE)

    plan = plan_moves_detailed(
        folder,
        rules,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        older_than=older_than,
        newer_than=newer_than,
        by_date=by_date,
        date_source=date_source,
        on_conflict=on_conflict,
        use_mime=use_mime,
        use_magic=use_magic,
        use_smart=use_smart,
        max_depth=max_depth,
        settle=settle,
        include_projects=include_projects,
        keep_structure=keep_structure,
        duplicates=duplicates,
        max_files=max_files,
        assign=_interactive_assign(console, rules) if interactive else None,
    )
    outcome = OrganizeOutcome(
        ok=False,
        skipped=list(plan.skipped),
        skip_summary=plan.skip_summary,
        truncated=plan.truncated,
        mode=mode,
        rows=list(plan.rows),
    )
    if plan.error:
        outcome.message = plan.error
        console.print(f"[red]Error:[/red] {escape(plan.error)}")
        return outcome
    if not quiet:
        print_skipped(console, plan)
        if verbose:
            for line in plan.skips:
                console.print(f"  [dim]skipped[/dim] {escape(line)}")
        print_truncated(console, plan)
    if not plan.rows:
        outcome.ok = True
        outcome.message = "nothing to organize"
        if not quiet:
            console.print(f"[yellow]Nothing to organize in[/yellow] {escape(str(folder))}")
        return outcome

    try:
        root = resolved_root(folder)
        document = plan_document(root, plan, mode=mode, on_conflict=on_conflict)
    except (PlanError, SafetyError, OSError, ValueError) as exc:
        outcome.message = str(exc)
        console.print(f"[red]Safety check failed:[/red] {escape(str(exc))}")
        return outcome

    total = len(plan.rows)
    mode_tag = "[yellow](dry-run)[/yellow] " if dry_run else ""
    if not quiet:
        console.print(
            f"{mode_tag}Organizing [bold]{total}[/bold] file(s) in "
            f"[cyan]{escape(str(folder))}[/cyan] ([dim]{mode}[/dim])"
        )
    if verbose:
        action = "would " + mode if dry_run else mode
        for src, dest, _category in plan.rows:
            try:
                shown = dest.relative_to(root).as_posix()
            except ValueError:
                shown = str(dest)
            console.print(f"  [dim]{action}[/dim] {escape(src.name)} → {escape(shown)}")

    result = execute_plan(document, dry_run=dry_run, force=force, origin="organize")
    outcome.result = result
    outcome.ok = result.ok
    success = result.completed
    if result.ok and not dry_run and not quiet:
        console.print(
            f"[green]✓[/green] Organized {success} file(s) "
            f"(transaction [dim]{result.transaction_id[:8]}[/dim]). "
            f"Run [bold]undo[/bold] to revert."
        )
    elif result.ok and dry_run and not quiet:
        console.print(
            "[yellow]Dry run complete.[/yellow] "
            "All paths and fingerprints validated; no files were modified."
        )

    # Only the folders this move emptied; never copy/symlink or a dry run.
    if prune_empty and result.ok and not dry_run and mode == "move" and success:
        prune_emptied_dirs(
            root,
            [Path(row["source"]) for row in document["files"]],
            console,
            quiet=quiet,
        )

    if report_path is not None:
        report_moves = [(dest, src) for src, dest in plan.pairs] if result.ok else []
        write_report(
            report_path,
            report_moves,
            mode=mode,
            dry_run=dry_run,
            transaction_id=result.transaction_id or None,
            errors=result.errors,
        )
        if not quiet:
            console.print(f"[blue]Report written to[/blue] {escape(str(report_path))}")

    if result.errors:
        outcome.message = result.errors[0]
        if not quiet:
            label = "Transaction rolled back" if result.rolled_back else "Safety check failed"
            console.print(f"[red]{label} ({len(result.errors)} issue(s)):[/red]")
            for err in result.errors:
                console.print(f"  [red]•[/red] {escape(err)}")
    return outcome


def organize(
    folder: Path,
    rules: Dict[str, List[str]],
    console: Console,
    **options: Any,
) -> int:
    """Transactionally move, copy, or symlink files into category folders.

    Accepts the keyword options of :func:`organize_outcome`. Returns the
    number of files successfully processed (or validated, on a dry run).
    """
    return organize_outcome(folder, rules, console, **options).completed


def history_entries(folder: Path, *, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Undo history newest first, including an interrupted run not yet recovered.

    The newest entry carries ``undo``: ``"undo ready"`` or its first
    conflict, worked out by a dry-run undo that writes nothing. Raises
    HistoryError / JournalError / SafetyError when either cannot be read.
    """
    from . import journal
    from .history import summarize_snapshot

    root = resolved_root(folder)
    history = HistoryManager(root)
    entries = history.list_snapshots()
    pending = journal.recover(root, history, dry_run=True)
    if pending and not any(entry["id"] == pending.get("id") for entry in entries):
        entries.insert(0, summarize_snapshot(pending, 0))
        for index, entry in enumerate(entries):
            entry["index"] = index
    if entries:
        check = undo_latest(root, dry_run=True, force=True)
        if check.ok:
            entries[0]["undo"] = "undo ready"
        else:
            first = (check.conflicts or check.errors or ["undo not possible"])[0]
            entries[0]["undo"] = first
    if limit is not None:
        entries = entries[: max(0, limit)]
    return entries


def show_history(
    folder: Path,
    console: Console,
    *,
    limit: Optional[int] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Print the transaction history table. Returns None when unreadable."""
    try:
        entries = history_entries(folder, limit=limit)
    except (HistoryError, JournalError, SafetyError) as exc:
        console.print(f"[red]Error:[/red] {escape(str(exc))}")
        return None
    if not entries:
        console.print(f"[yellow]No undo history found in[/yellow] {escape(str(folder))}")
        return entries
    table = Table(title=f"Undo history: {escape(str(folder))}", header_style="bold cyan")
    table.add_column("Id", style="dim")
    table.add_column("When", style="white")
    table.add_column("Origin", style="cyan")
    table.add_column("Mode", style="magenta")
    table.add_column("Files", justify="right", style="green")
    table.add_column("Size", justify="right")
    table.add_column("Status", style="yellow")
    for entry in entries:
        status = entry["status"]
        table.add_row(
            escape(entry["id"][:8]),
            escape(str(entry["timestamp"]).replace("T", " ")),
            escape(entry["origin"]),
            escape(entry["mode"]),
            str(entry["count"]),
            format_size(entry["bytes"]),
            escape(status),
        )
    console.print(table)
    latest = entries[0]
    if "undo" in latest:
        style = "green" if latest["undo"] == "undo ready" else "red"
        console.print(
            f"Latest [bold]{escape(latest['id'][:8])}[/bold]: "
            f"[{style}]{escape(latest['undo'])}[/{style}]"
        )
    console.print(
        f"[dim]{len(entries)} transaction(s), newest first. "
        "Run [bold]undo[/bold] to revert the most recent.[/dim]"
    )
    return entries


def undo_outcome(
    folder: Path,
    console: Console,
    *,
    quiet: bool = False,
    dry_run: bool = False,
    force: bool = False,
) -> OrganizeOutcome:
    """Transactionally revert the most recent transaction and report it.

    For copy/symlink mode, removes the copies/links (does not delete originals).
    For move/rename mode, moves files back to original locations. No history
    is a successful no-op.
    """
    if not folder.exists() or not folder.is_dir():
        message = f"'{folder}' is not a valid directory."
        console.print(f"[red]Error:[/red] {escape(message)}")
        return OrganizeOutcome(ok=False, message=message, mode="undo")

    try:
        snapshot = latest_snapshot(folder)
    except (HistoryError, JournalError, SafetyError) as exc:
        console.print(f"[red]Undo refused:[/red] {escape(str(exc))}")
        return OrganizeOutcome(ok=False, message=str(exc), mode="undo")
    if not snapshot:
        console.print(f"[yellow]No undo history found in[/yellow] {escape(str(folder))}")
        return OrganizeOutcome(ok=True, message="no undo history found", mode="undo")

    mode = snapshot.get("mode", "move")
    count = len(snapshot.get("moves", []))
    if not quiet:
        if snapshot.get("status") == "interrupted":
            console.print(
                f"[yellow]Transaction {str(snapshot.get('id'))[:8]} was interrupted;"
                f"[/yellow] {count} file(s) had moved before it stopped."
            )
        console.print(
            f"Reverting [bold]{count}[/bold] file(s) in [cyan]{escape(str(folder))}[/cyan] "
            f"([dim]{mode}[/dim])"
        )
    result = undo_latest(folder, dry_run=dry_run, force=force)
    outcome = OrganizeOutcome(ok=result.ok, result=result, mode=str(mode))
    restored = result.completed

    remaining: List[Dict[str, Any]] = []
    try:
        remaining = HistoryManager(folder).load_stack()
    except HistoryError:
        pass
    if not quiet and result.ok:
        action = "Would remove" if dry_run and mode in ("copy", "symlink") else (
            "Would restore" if dry_run else (
                "Removed" if mode in ("copy", "symlink") else "Restored"
            )
        )
        extra = (
            f" ({len(remaining)} snapshot(s) remaining)"
            if remaining and not dry_run
            else ""
        )
        already = (
            f" {result.skipped} needed nothing (already back or never moved)."
            if result.skipped
            else ""
        )
        console.print(f"[green]✓[/green] {action} {restored} file(s).{extra}{already}")
        if mode in ("move", "copy", "symlink") and not snapshot_tracks_dirs(snapshot):
            console.print(
                "[dim]Category folders from an older version were left in place; "
                f"run `file-organiser prune {escape(str(folder))} --dry-run` to review them.[/dim]"
            )
    if result.conflicts:
        outcome.message = f"{len(result.conflicts)} conflict(s); nothing was changed"
        if not quiet:
            console.print(f"[red]Undo refused: {outcome.message}.[/red]")
            for conflict in result.conflicts:
                console.print(f"  [red]•[/red] {escape(conflict)}")
    elif result.errors:
        outcome.message = result.errors[0]
        if not quiet:
            label = "Undo rolled back" if result.rolled_back else "Undo refused"
            console.print(f"[red]{label} ({len(result.errors)} error(s)):[/red]")
            for err in result.errors:
                console.print(f"  [red]•[/red] {escape(err)}")
    return outcome


def undo(
    folder: Path,
    console: Console,
    *,
    quiet: bool = False,
    list_only: bool = False,
    dry_run: bool = False,
    force: bool = False,
) -> int:
    """Transactionally revert the most recent organize operation.

    With *list_only*, prints the history (like ``history``) and returns 0.
    Otherwise returns the number of rows restored or already back, or 0.
    """
    if list_only:
        if not folder.exists() or not folder.is_dir():
            console.print(f"[red]Error:[/red] '{escape(str(folder))}' is not a valid directory.")
            return 0
        show_history(folder, console)
        return 0
    outcome = undo_outcome(folder, console, quiet=quiet, dry_run=dry_run, force=force)
    if not outcome.ok or outcome.result is None:
        return 0
    return outcome.result.completed + outcome.result.skipped


def find_files(
    folder: Path,
    rules: Dict[str, List[str]],
    console: Console,
    *,
    category: Optional[str] = None,
    ext: Optional[str] = None,
    name: Optional[str] = None,
    recursive: bool = False,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    max_depth: int | None = None,
    use_mime: bool = False,
    quiet: bool = False,
) -> int:
    """Find files matching category / extension / name filters.

    Returns the number of matches.
    """
    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]Error:[/red] '{folder}' is not a valid directory.")
        return 0

    category_names = set(rules.keys()) | {"Other"}
    files = iter_files(
        folder,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        category_names=category_names,
        skip_category_folders=False,
        guards=False,
        max_depth=max_depth,
    )

    # Normalize extension filter
    ext_norm: Optional[str] = None
    if ext:
        ext_norm = ext if ext.startswith(".") else f".{ext}"
        ext_norm = ext_norm.lower()

    name_patterns = [name] if name else []

    matches: List[Tuple[Path, str, int]] = []
    for path in files:
        cat = category_for_path(path, rules, use_mime=use_mime)
        if category and cat.lower() != category.lower():
            continue
        if ext_norm and path.suffix.lower() != ext_norm:
            continue
        if name_patterns and not matches_include(path, folder, name_patterns):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        matches.append((path, cat, size))

    if not matches:
        console.print(f"[yellow]No matching files in[/yellow] {folder}")
        return 0

    table = Table(title=f"Find: {folder}", header_style="bold cyan")
    table.add_column("Path", style="white")
    table.add_column("Category", style="green")
    table.add_column("Size", justify="right", style="magenta")
    table.add_column("Bytes", justify="right", style="dim")

    total_bytes = 0
    for path, cat, size in sorted(matches, key=lambda x: str(x[0])):
        total_bytes += size
        try:
            rel = str(path.relative_to(folder))
        except ValueError:
            rel = str(path)
        table.add_row(rel, cat, format_size(size), f"{size:,}")

    console.print(table)
    if not quiet:
        console.print(
            f"[bold]{len(matches)}[/bold] file(s), "
            f"[bold]{format_size(total_bytes)}[/bold] total"
        )
    return len(matches)


def show_tree(
    folder: Path,
    rules: Dict[str, List[str]],
    console: Console,
    *,
    recursive: bool = True,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    max_depth: int | None = None,
    use_mime: bool = False,
    quiet: bool = False,
) -> None:
    """Show a category-folder tree of the current layout with counts and sizes."""
    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]Error:[/red] '{folder}' is not a valid directory.")
        return

    category_names = set(rules.keys()) | {"Other"}
    files = iter_files(
        folder,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        category_names=category_names,
        skip_category_folders=False,
        guards=False,
        max_depth=max_depth,
    )

    # Group by category; also note loose (root-level) files
    by_cat: Dict[str, List[Tuple[Path, int]]] = defaultdict(list)
    total_bytes = 0
    for path in files:
        try:
            size = path.stat().st_size
        except OSError:
            continue
        cat = category_for_path(path, rules, use_mime=use_mime)
        by_cat[cat].append((path, size))
        total_bytes += size

    tree = RichTree(
        f"[bold cyan]{folder.name}[/bold cyan] "
        f"[dim]({sum(len(v) for v in by_cat.values())} files, "
        f"{format_size(total_bytes)})[/dim]"
    )

    if not by_cat:
        tree.add("[dim](empty)[/dim]")
        console.print(tree)
        return

    for cat in sorted(by_cat.keys()):
        items = by_cat[cat]
        cat_bytes = sum(s for _, s in items)
        label = (
            f"[green]{cat}/[/green] "
            f"[magenta]{len(items)}[/magenta] "
            f"[dim]{format_size(cat_bytes)}[/dim]"
        )
        node = tree.add(label)

        # Show date subdirs if present under category folder
        subdirs: Dict[str, List[Tuple[Path, int]]] = defaultdict(list)
        direct: List[Tuple[Path, int]] = []
        for path, size in items:
            try:
                rel = path.relative_to(folder)
            except ValueError:
                node.add(f"[dim]{path.name}[/dim] {format_size(size)}")
                continue
            if len(rel.parts) >= 3 and rel.parts[0] == cat:
                # Category/YYYY/MM/... or Category/sub/...
                sub = "/".join(rel.parts[1:-1])
                if sub:
                    subdirs[sub].append((path, size))
                else:
                    direct.append((path, size))
            elif len(rel.parts) == 2 and rel.parts[0] == cat:
                direct.append((path, size))
            else:
                # Loose file not under category dir
                node.add(f"[dim]{rel.as_posix()}[/dim] {format_size(size)}")

        for sub in sorted(subdirs.keys()):
            sub_items = subdirs[sub]
            sub_bytes = sum(s for _, s in sub_items)
            node.add(
                f"[cyan]{sub}/[/cyan] "
                f"[magenta]{len(sub_items)}[/magenta] "
                f"[dim]{format_size(sub_bytes)}[/dim]"
            )

        # Compact sample names for files directly under the category
        if direct and not subdirs:
            samples = ", ".join(p.name for p, _ in direct[:5])
            if len(direct) > 5:
                samples += f", … (+{len(direct) - 5})"
            if samples:
                node.add(f"[dim]{samples}[/dim]")

    console.print(tree)
    if not quiet:
        console.print(
            f"[bold]{sum(len(v) for v in by_cat.values())}[/bold] file(s) in "
            f"[bold]{len(by_cat)}[/bold] categor(ies), "
            f"[bold]{format_size(total_bytes)}[/bold]"
        )


def show_extensions(
    folder: Path,
    console: Console,
    *,
    recursive: bool = True,
    exclude: Sequence[str] | None = None,
    include: Sequence[str] | None = None,
    min_size: int = 0,
    max_depth: int | None = None,
    quiet: bool = False,
) -> int:
    """Table of every extension with count and total bytes, sorted by size.

    Returns the number of distinct extensions found.
    """
    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]Error:[/red] '{folder}' is not a valid directory.")
        return 0

    files = iter_files(
        folder,
        recursive=recursive,
        exclude=exclude,
        include=include,
        min_size=min_size,
        category_names=None,
        skip_category_folders=False,
        guards=False,
        max_depth=max_depth,
    )

    by_ext_count: Dict[str, int] = defaultdict(int)
    by_ext_bytes: Dict[str, int] = defaultdict(int)
    total_bytes = 0
    total_files = 0

    for path in files:
        try:
            size = path.stat().st_size
        except OSError:
            continue
        ext = path.suffix.lower() or "(none)"
        by_ext_count[ext] += 1
        by_ext_bytes[ext] += size
        total_bytes += size
        total_files += 1

    if not by_ext_count:
        console.print(f"[yellow]No files found in[/yellow] {folder}")
        return 0

    table = Table(title=f"Extensions: {folder}", header_style="bold cyan")
    table.add_column("Extension", style="green")
    table.add_column("Count", justify="right", style="magenta")
    table.add_column("Size", justify="right", style="white")
    table.add_column("Bytes", justify="right", style="dim")

    for ext in sorted(by_ext_count.keys(), key=lambda e: (-by_ext_bytes[e], e)):
        table.add_row(
            ext,
            str(by_ext_count[ext]),
            format_size(by_ext_bytes[ext]),
            f"{by_ext_bytes[ext]:,}",
        )

    console.print(table)
    if not quiet:
        console.print(
            f"[bold]{total_files}[/bold] file(s), "
            f"[bold]{len(by_ext_count)}[/bold] extension(s), "
            f"[bold]{format_size(total_bytes)}[/bold]"
        )
    return len(by_ext_count)


def apply_saved_plan_result(
    plan_path: Path,
    console: Console,
    *,
    dry_run: bool = True,
    force: bool = False,
) -> Tuple[Optional[TransactionResult], str]:
    """Validate and execute a saved plan as one journalled transaction.

    Returns ``(result, "")``, or ``(None, reason)`` when the plan cannot be read.
    """
    try:
        data = read_plan(plan_path)
    except PlanError as exc:
        console.print(f"[red]Cannot read plan:[/red] {escape(str(exc))}")
        return None, str(exc)
    result = execute_plan(data, dry_run=dry_run, force=force, origin="apply")
    if result.ok:
        verb = "validated" if dry_run else "applied"
        suffix = " — no files changed" if dry_run else f" — transaction {result.transaction_id[:8]}"
        console.print(f"[green]✓[/green] [bold]{verb} {result.completed}[/bold] file(s){suffix}")
    else:
        label = "Plan rolled back" if result.rolled_back else "Plan refused"
        console.print(f"[red]{label}:[/red]")
        for error in result.errors:
            console.print(f"  [red]•[/red] {escape(error)}")
    return result, ""


def apply_saved_plan(
    plan_path: Path,
    console: Console,
    *,
    dry_run: bool = True,
    force: bool = False,
) -> int:
    """Validate and execute a saved organize plan as one journalled transaction.

    Returns the completed count, or -1 for an unreadable, unsafe, stale or
    rolled-back plan.
    """
    result, _error = apply_saved_plan_result(plan_path, console, dry_run=dry_run, force=force)
    if result is None or not result.ok:
        return -1
    return result.completed
