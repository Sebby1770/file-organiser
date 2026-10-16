"""Bulk rename files with patterns or slugify."""
from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .safety import SafetyError, reservation_key, resolved_root
from .scanner import INTERNAL_FILENAMES, iter_files

if TYPE_CHECKING:  # pragma: no cover
    from .organizer import OrganizeOutcome

SKIP_CASE_ONLY = "case-only rename not supported on this volume"
SKIP_CASE_ONLY_RESERVED = "case-only rename not supported"

# Tokens in --pattern: {n}, {n:04d}, {name}, {stem}, {ext}, {ext_no_dot}
# Match longest keywords first (ext_no_dot before ext).
_TOKEN_RE = re.compile(
    r"\{(n(?::(\d+)d)?|name|stem|ext_no_dot|ext)\}"
)
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    """Lowercase and replace non-alphanumeric runs with ``-``; strip edges."""
    stem = Path(name).stem
    ext = Path(name).suffix
    slug = _SLUG_RE.sub("-", stem.lower()).strip("-")
    if not slug:
        slug = "file"
    return f"{slug}{ext.lower()}" if ext else slug


def apply_pattern(template: str, path: Path, index: int) -> str:
    """Render a rename pattern for *path* with 1-based *index*.

    Supported tokens:
      ``{n}`` / ``{n:04d}`` — sequence number
      ``{name}`` — full original filename
      ``{stem}`` — filename without extension
      ``{ext}`` — extension including dot (or empty)
      ``{ext_no_dot}`` — extension without leading dot
    """

    def repl(m: re.Match[str]) -> str:
        token = m.group(1)
        if token == "n" or token.startswith("n:"):
            width = m.group(2)
            if width:
                return f"{index:0{int(width)}d}"
            return str(index)
        if token == "name":
            return path.name
        if token == "stem":
            return path.stem
        if token == "ext_no_dot":
            return path.suffix[1:] if path.suffix.startswith(".") else path.suffix
        if token == "ext":
            return path.suffix
        return m.group(0)

    return _TOKEN_RE.sub(repl, template)


def plan_renames(
    folder: Path,
    *,
    pattern: Optional[str] = None,
    slug: bool = False,
    match: Optional[str] = None,
    recursive: bool = False,
    max_depth: int | None = None,
    skipped: Optional[List[Tuple[Path, str]]] = None,
) -> List[Tuple[Path, Path]]:
    """Plan (src, dest) rename pairs. Does not touch disk beyond scanning.

    Exactly one of *pattern* or *slug* should be set (caller validates).
    Names are reserved case- and Unicode-insensitively, like organise. A
    rename that only changes letter case is skipped (reason in *skipped*):
    the transaction engine cannot tell the two names apart.
    """
    files = iter_files(
        folder,
        recursive=recursive,
        exclude=None,
        include=[match] if match else None,
        min_size=0,
        category_names=None,
        skip_category_folders=False,
        max_depth=max_depth,
        skipped=skipped,
    )
    # Stable order by path
    files = sorted(files, key=lambda p: str(p).lower())

    if match:
        files = [p for p in files if fnmatch.fnmatch(p.name, match)]

    pairs: List[Tuple[Path, Path]] = []
    planned: Set[str] = set()
    existing: Dict[Path, Set[str]] = {}

    def taken(candidate: Path) -> bool:
        parent = candidate.parent
        if parent not in existing:
            try:
                existing[parent] = {reservation_key(entry) for entry in parent.iterdir()}
            except OSError:
                existing[parent] = set()
        key = reservation_key(candidate)
        return key in existing[parent] or key in planned or os.path.lexists(candidate)

    for i, src in enumerate(files, start=1):
        if src.name in INTERNAL_FILENAMES:
            continue
        if slug:
            new_name = slugify(src.name)
        else:
            assert pattern is not None
            new_name = apply_pattern(pattern, src, i)

        # Safety: no path separators in new name
        new_name = new_name.replace("/", "_").replace("\\", "_")
        if not new_name or new_name in (".", ".."):
            continue

        dest = src.parent / new_name
        if dest == src:
            continue
        if reservation_key(dest) == reservation_key(src):
            same = False
            try:
                same = os.path.samefile(src, dest)
            except OSError:
                same = False
            if skipped is not None:
                skipped.append((src, SKIP_CASE_ONLY if same else SKIP_CASE_ONLY_RESERVED))
            continue

        # Collision avoidance among planned + existing names
        if taken(dest):
            stem = Path(new_name).stem
            suffix = Path(new_name).suffix
            counter = 1
            while True:
                candidate = src.parent / f"{stem}_{counter}{suffix}"
                if not taken(candidate):
                    dest = candidate
                    break
                counter += 1

        planned.add(reservation_key(dest))
        pairs.append((src, dest))

    return pairs


def rename_outcome(
    folder: Path,
    console: Console,
    *,
    pattern: Optional[str] = None,
    slug: bool = False,
    match: Optional[str] = None,
    apply: bool = False,
    recursive: bool = False,
    max_depth: int | None = None,
    quiet: bool = False,
    force: bool = False,
) -> "OrganizeOutcome":
    """Bulk rename as one journalled transaction. Dry-run unless *apply*.

    Renames go through the same engine as organise: the folder lock,
    fingerprints, no-overwrite moves, rollback and the crash journal. The
    history entry has origin ``rename``, so ``undo`` reverses it.
    """
    from .organizer import OrganizeOutcome, summarize_skips
    from .transaction import PlanError, build_plan, execute_plan

    if not folder.exists() or not folder.is_dir():
        message = f"'{folder}' is not a valid directory."
        console.print(f"[red]Error:[/red] {escape(message)}")
        return OrganizeOutcome(ok=False, message=message, mode="rename")
    if not pattern and not slug:
        console.print("[red]Error:[/red] provide --pattern or --slug.")
        return OrganizeOutcome(ok=False, message="provide --pattern or --slug", mode="rename")
    if pattern and slug:
        console.print("[red]Error:[/red] use either --pattern or --slug, not both.")
        return OrganizeOutcome(
            ok=False, message="use either --pattern or --slug, not both", mode="rename"
        )

    skipped: List[Tuple[Path, str]] = []
    pairs = plan_renames(
        folder,
        pattern=pattern,
        slug=slug,
        match=match,
        recursive=recursive,
        max_depth=max_depth,
        skipped=skipped,
    )
    rows = [(src, dest, "Renamed") for src, dest in pairs]
    outcome = OrganizeOutcome(
        ok=False,
        skipped=skipped,
        skip_summary=summarize_skips(skipped),
        mode="rename",
        rows=rows,
    )
    if skipped and not quiet:
        for path, reason in skipped:
            console.print(f"  [dim]skipped[/dim] {escape(path.name)}: {escape(reason)}")

    if not pairs:
        console.print(f"[yellow]No files to rename in[/yellow] {escape(str(folder))}")
        outcome.ok = True
        outcome.message = "nothing to rename"
        return outcome

    table = Table(
        title=f"{'Rename (apply)' if apply else 'Rename (dry-run)'}: {escape(str(folder))}",
        header_style="bold cyan",
    )
    table.add_column("From", style="white")
    table.add_column("To", style="green")
    for src, dest in pairs:
        try:
            rel_src = str(src.relative_to(folder))
            rel_dest = str(dest.relative_to(folder))
        except ValueError:
            rel_src, rel_dest = str(src), str(dest)
        table.add_row(escape(rel_src), escape(rel_dest))
    if not quiet:
        console.print(table)

    try:
        root = resolved_root(folder)
        document = build_plan(root, rows, mode="move", content_hash=False)
    except (PlanError, SafetyError, OSError, ValueError) as exc:
        outcome.message = str(exc)
        console.print(f"[red]Rename refused:[/red] {escape(str(exc))}")
        return outcome

    result = execute_plan(document, dry_run=not apply, force=force, origin="rename")
    outcome.result = result
    outcome.ok = result.ok
    if not result.ok:
        outcome.message = result.errors[0] if result.errors else "rename refused"
        label = "Rename rolled back" if result.rolled_back else "Rename refused"
        console.print(f"[red]{label}:[/red]")
        for err in result.errors:
            console.print(f"  [red]•[/red] {escape(err)}")
        return outcome
    if not quiet:
        if apply:
            console.print(
                f"[green]✓[/green] Renamed {result.completed} file(s) "
                f"(transaction [dim]{result.transaction_id[:8]}[/dim]). "
                f"Run [bold]undo[/bold] to revert."
            )
        else:
            console.print(
                f"[yellow]Dry run:[/yellow] would rename {len(pairs)} file(s). "
                f"Re-run with [bold]--apply[/bold] to execute."
            )
    return outcome


def rename_files(
    folder: Path,
    console: Console,
    **options: object,
) -> int:
    """Bulk rename files. Dry-run by default; *apply* executes.

    Accepts the keyword options of :func:`rename_outcome`. Returns the
    number of renames planned (dry run) or performed.
    """
    outcome = rename_outcome(folder, console, **options)  # type: ignore[arg-type]
    if not outcome.ok:
        return 0
    if outcome.result is not None and outcome.result.dry_run:
        return len(outcome.rows)
    return outcome.completed
