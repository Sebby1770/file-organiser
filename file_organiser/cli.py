"""Command-line interface for the file organiser."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from rich.table import Table

from . import __version__
from .bench import benchmark_folder
from .clean import DEFAULT_JUNK_PATTERNS, clean_folder
from .console_util import make_console
from .diff import diff_folders
from .duplicates import default_workers, find_and_report_duplicates
from .organizer import (
    OrganizeOutcome,
    build_preview_plan,
    find_files,
    history_entries,
    organize_outcome,
    preview,
    prune_empty_dirs,
    show_extensions,
    show_history,
    show_stats,
    show_tree,
    undo_outcome,
)
from .rename import rename_outcome
from .rules import (
    OTHER_CATEGORY,
    available_profiles,
    discover_config,
    init_config,
    load_rules,
)
from .scanner import parse_duration, parse_size
from .transaction import TransactionResult, write_plan


def _add_folder_arg(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "folder",
        type=Path,
        help="Path to the folder to operate on.",
    )


def _add_config_arg(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        help=(
            "Path to a custom JSON rules config file. "
            "If omitted, looks for ./.file-organiser.json then "
            "~/.config/file-organiser/rules.json."
        ),
    )
    sp.add_argument(
        "--profile",
        type=str,
        default=None,
        metavar="NAME",
        help=(
            "Named rules profile (built-ins: standard, downloads, minimal; "
            "or a profile from --config)."
        ),
    )


def _add_verbosity(sp: argparse.ArgumentParser) -> None:
    g = sp.add_mutually_exclusive_group()
    g.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Minimal output.",
    )
    g.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Verbose output (log each file).",
    )


def _add_scan_opts(sp: argparse.ArgumentParser) -> None:
    """Common scan/filter options for organize/preview/duplicates/watch/stats."""
    sp.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Process nested folders (skip existing category folders).",
    )
    sp.add_argument(
        "--max-depth",
        type=int,
        default=None,
        metavar="N",
        help="Limit recursive scan depth (0 = top level only).",
    )
    sp.add_argument(
        "--min-size",
        type=str,
        default=None,
        metavar="SIZE",
        help="Skip files smaller than SIZE (e.g. 1K, 10M, 1G).",
    )
    sp.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude files/dirs matching GLOB (repeatable).",
    )
    sp.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="Only process files matching GLOB (repeatable; inverse of --exclude).",
    )
    sp.add_argument(
        "--mime",
        action="store_true",
        help=(
            "When extension is unknown/missing, fall back to MIME type "
            "(mimetypes.guess_type) for categorization."
        ),
    )
    sp.add_argument(
        "--magic",
        action="store_true",
        help="When extension is unknown, sniff file headers (PNG, PDF, ZIP, …).",
    )
    sp.add_argument(
        "--smart",
        action="store_true",
        help="When extension is unknown, guess from names (Screenshot, IMG_, invoice).",
    )
    sp.add_argument(
        "--older-than",
        type=str,
        default=None,
        metavar="AGE",
        help="Only files older than AGE (e.g. 7d, 12h, 30m).",
    )
    sp.add_argument(
        "--newer-than",
        type=str,
        default=None,
        metavar="AGE",
        help="Only files newer than AGE (e.g. 24h).",
    )


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {value!r}")
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _add_plan_opts(sp: argparse.ArgumentParser, *, watch: bool = False) -> None:
    """Options that shape an organise plan (organize, preview, plan, watch)."""
    sp.add_argument(
        "--settle",
        type=str,
        default=None,
        metavar="AGE",
        help=(
            "Skip files changed within AGE; they may still be writing "
            f"(e.g. 30s, 2m; default {'2m' if watch else '0'})."
        ),
    )
    sp.add_argument(
        "--include-projects",
        action="store_true",
        help=(
            "With -r, also organise inside project folders (.git, pyproject.toml, "
            "package.json, ...). App bundles and libraries are never entered."
        ),
    )
    sp.add_argument(
        "--keep-structure",
        action="store_true",
        help=(
            "With -r, keep each file's subfolder path under its category "
            "(Category/<subfolder>/<name>)."
        ),
    )
    sp.add_argument(
        "--duplicates",
        choices=("keep", "skip"),
        default="keep",
        help=(
            "skip: leave files identical to another planned file or to one already "
            "in the destination where they are (default: keep). Never deletes."
        ),
    )
    sp.add_argument(
        "--max-files",
        type=_positive_int,
        default=None,
        metavar="N",
        help="Plan at most N files, in a fixed order; run again to continue.",
    )


def _add_json_result(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print one file-organiser/result JSON document on stdout and nothing else.",
    )


def _add_organize_opts(sp: argparse.ArgumentParser, *, watch: bool = False) -> None:
    _add_scan_opts(sp)
    _add_plan_opts(sp, watch=watch)
    sp.add_argument(
        "--copy",
        action="store_true",
        help="Copy files instead of moving them.",
    )
    sp.add_argument(
        "--symlink",
        action="store_true",
        help=(
            "Create symlinks in category folders instead of moving/copying "
            "(sources stay in place; symlinks are not followed when scanning)."
        ),
    )
    sp.add_argument(
        "--by-date",
        action="store_true",
        help="Nest under category/YYYY/MM using file modification time.",
    )
    sp.add_argument(
        "--date-source",
        choices=("mtime", "ctime"),
        default="mtime",
        help="Timestamp to use with --by-date (default: mtime).",
    )
    sp.add_argument(
        "--on-conflict",
        choices=("rename", "skip", "overwrite"),
        default="rename",
        help="When destination exists: rename (default), skip, or overwrite.",
    )
    sp.add_argument(
        "--report",
        type=Path,
        default=None,
        metavar="PATH",
        help="Write a JSON, CSV, or Markdown report of all moves to PATH.",
    )
    sp.add_argument(
        "--prune-empty",
        action="store_true",
        help=(
            "After a move, remove the source folders it emptied. Folders that "
            "were already empty, hidden folders and the root are left alone."
        ),
    )
    _add_verbosity(sp)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="file-organiser",
        description=(
            "Desktop app that scans a computer and tells you what to delete, "
            "what to review, and what to keep. Run with no arguments to open the app."
        ),
        epilog="Example: file-organiser    (opens the app — no command needed)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=False, metavar="COMMAND")

    # --- organize ---
    sp_organize = subparsers.add_parser(
        "organize",
        help="Sort files into category subfolders.",
        description=(
            "Move (or copy/symlink) files in the target folder into category "
            "subfolders (Images, Documents, …)."
        ),
    )
    _add_folder_arg(sp_organize)
    _add_config_arg(sp_organize)
    _add_organize_opts(sp_organize)
    organize_commit = sp_organize.add_mutually_exclusive_group()
    organize_commit.add_argument(
        "--apply",
        action="store_false",
        dest="dry_run",
        help="Commit the transaction (default is a validated dry-run).",
    )
    organize_commit.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="Validate and show the transaction without changing files (default).",
    )
    sp_organize.set_defaults(dry_run=True)
    sp_organize.add_argument(
        "--i-mean-it",
        action="store_true",
        help="Allow organizing $HOME or a drive root (refused by default).",
    )
    _add_json_result(sp_organize)
    sp_organize.add_argument(
        "--interactive",
        "-i",
        action="store_true",
        help=(
            "For each Other/unknown file, prompt for a category "
            "(default Other; type 'skip' to leave it)."
        ),
    )

    # --- preview ---
    sp_preview = subparsers.add_parser(
        "preview",
        help="Show how files would be categorized, without moving them.",
        description="Print a table of categories and the files that would go into each.",
    )
    _add_folder_arg(sp_preview)
    _add_config_arg(sp_preview)
    _add_scan_opts(sp_preview)
    _add_plan_opts(sp_preview)
    sp_preview.add_argument(
        "--by-date",
        action="store_true",
        help="Show date-nested destinations (category/YYYY/MM).",
    )
    sp_preview.add_argument(
        "--on-conflict",
        choices=("rename", "skip", "overwrite"),
        default="rename",
        help="Destination policy represented in JSON plans (default: rename).",
    )
    sp_preview.add_argument(
        "--date-source",
        choices=("mtime", "ctime"),
        default="mtime",
        help="Timestamp to use with --by-date (default: mtime).",
    )
    sp_preview.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print a machine-readable organize plan as JSON to stdout.",
    )
    _add_verbosity(sp_preview)

    # --- plan ---
    sp_plan = subparsers.add_parser(
        "plan",
        help="Create a fingerprinted JSON transaction plan.",
        description=(
            "Scan a folder and save a versioned, SHA-256 verified plan. "
            "Nothing is changed; inspect it, then run `file-organiser apply PLAN`."
        ),
    )
    _add_folder_arg(sp_plan)
    _add_config_arg(sp_plan)
    _add_scan_opts(sp_plan)
    _add_plan_opts(sp_plan)
    plan_mode = sp_plan.add_mutually_exclusive_group()
    plan_mode.add_argument("--copy", action="store_true", help="Plan copies instead of moves.")
    plan_mode.add_argument(
        "--symlink", action="store_true", help="Plan symlinks instead of moves."
    )
    sp_plan.add_argument(
        "--by-date",
        action="store_true",
        help="Nest destinations under category/YYYY/MM.",
    )
    sp_plan.add_argument(
        "--date-source",
        choices=("mtime", "ctime"),
        default="mtime",
        help="Timestamp to use with --by-date (default: mtime).",
    )
    sp_plan.add_argument(
        "--on-conflict",
        choices=("rename", "skip", "overwrite"),
        default="rename",
        help="Destination conflict policy captured by the plan.",
    )
    sp_plan.add_argument(
        "-o",
        "--output",
        type=Path,
        required=True,
        metavar="PATH",
        help="JSON file to create atomically.",
    )
    sp_plan.add_argument(
        "--fast-fingerprint",
        action="store_true",
        help="Use size+mtime instead of SHA-256 (faster, weaker drift detection).",
    )
    _add_verbosity(sp_plan)

    # --- find ---
    sp_find = subparsers.add_parser(
        "find",
        help="Find files by category, extension, or name pattern.",
        description=(
            "Search a folder and print matching paths with sizes. "
            "Filter with --category, --ext, and/or --name."
        ),
    )
    _add_folder_arg(sp_find)
    _add_config_arg(sp_find)
    _add_scan_opts(sp_find)
    sp_find.add_argument(
        "--category",
        type=str,
        default=None,
        metavar="NAME",
        help="Only files that categorize as NAME (e.g. Images).",
    )
    sp_find.add_argument(
        "--ext",
        type=str,
        default=None,
        metavar="EXT",
        help="Only files with this extension (e.g. .pdf or pdf).",
    )
    sp_find.add_argument(
        "--name",
        type=str,
        default=None,
        metavar="GLOB",
        help='Only files matching name glob (e.g. "*.invoice*").',
    )
    _add_verbosity(sp_find)

    # --- tree ---
    sp_tree = subparsers.add_parser(
        "tree",
        help="Show category folder tree with counts and sizes.",
        description=(
            "Display the current layout as a category tree "
            "(useful after organize, or to inspect an existing folder)."
        ),
    )
    _add_folder_arg(sp_tree)
    _add_config_arg(sp_tree)
    _add_scan_opts(sp_tree)
    sp_tree.set_defaults(recursive=True)
    sp_tree.add_argument(
        "--no-recursive",
        action="store_false",
        dest="recursive",
        help="Only scan the top level of the folder.",
    )
    _add_verbosity(sp_tree)

    # --- extensions ---
    sp_ext = subparsers.add_parser(
        "extensions",
        help="Inventory every extension with count and total size.",
        description=(
            "Scan a folder and print a table of each file extension with "
            "count and total bytes, sorted by size descending."
        ),
    )
    _add_folder_arg(sp_ext)
    sp_ext.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        default=True,
        help="Scan nested folders (default: on).",
    )
    sp_ext.add_argument(
        "--no-recursive",
        action="store_false",
        dest="recursive",
        help="Only scan the top level of the folder.",
    )
    sp_ext.add_argument(
        "--max-depth",
        type=int,
        default=None,
        metavar="N",
        help="Limit recursive scan depth (0 = top level only).",
    )
    sp_ext.add_argument(
        "--min-size",
        type=str,
        default=None,
        metavar="SIZE",
        help="Skip files smaller than SIZE (e.g. 1K, 10M, 1G).",
    )
    sp_ext.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude files/dirs matching GLOB (repeatable).",
    )
    sp_ext.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="Only process files matching GLOB (repeatable).",
    )
    _add_verbosity(sp_ext)

    # --- stats ---
    sp_stats = subparsers.add_parser(
        "stats",
        help="Show folder statistics by category and size.",
        description=(
            "Scan a folder and report total files, total size, breakdown by "
            "category, and the largest files."
        ),
    )
    _add_folder_arg(sp_stats)
    _add_config_arg(sp_stats)
    _add_scan_opts(sp_stats)
    sp_stats.add_argument(
        "--top",
        type=int,
        default=10,
        metavar="N",
        help="Show top N largest files (default: 10).",
    )
    sp_stats.set_defaults(recursive=True)
    sp_stats.add_argument(
        "--no-recursive",
        action="store_false",
        dest="recursive",
        help="Only scan the top level of the folder.",
    )
    _add_verbosity(sp_stats)

    # --- undo ---
    sp_undo = subparsers.add_parser(
        "undo",
        help="Revert the last organize operation in a folder.",
        description=(
            "Use the history stack to move files back (or remove copies/symlinks). "
            "Supports multiple levels; use --list to inspect the stack."
        ),
    )
    _add_folder_arg(sp_undo)
    sp_undo.add_argument(
        "--list",
        action="store_true",
        dest="list_history",
        help="List undo history snapshots without reverting.",
    )
    sp_undo.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the latest undo transaction without changing files.",
    )
    sp_undo.add_argument(
        "--i-mean-it",
        action="store_true",
        help="Allow undo at $HOME or a drive root (refused by default).",
    )
    _add_json_result(sp_undo)
    _add_verbosity(sp_undo)

    # --- history ---
    sp_history = subparsers.add_parser(
        "history",
        help="List the transactions undo can revert, newest first.",
        description=(
            "Show each recorded transaction (organize, apply, rename, recovered "
            "interrupted runs) with its origin, mode, size and status, and whether "
            "the latest one can be undone right now. Changes nothing."
        ),
    )
    _add_folder_arg(sp_history)
    sp_history.add_argument(
        "--limit",
        type=_positive_int,
        default=None,
        metavar="N",
        help="Show only the newest N transactions.",
    )
    _add_json_result(sp_history)

    # --- prune ---
    sp_prune = subparsers.add_parser(
        "prune",
        help="Remove empty directories under a folder.",
        description=(
            "Delete empty subdirectories only — never removes non-empty dirs "
            "or the root folder itself."
        ),
    )
    _add_folder_arg(sp_prune)
    sp_prune.add_argument(
        "--dry-run",
        action="store_true",
        help="Show empty dirs that would be removed without deleting them.",
    )
    _add_verbosity(sp_prune)

    # --- clean ---
    sp_clean = subparsers.add_parser(
        "clean",
        help="Safe junk cleanup (empty files, .DS_Store, Thumbs.db, …) to the Trash.",
        description=(
            "Move empty (0-byte) files and common junk names to the OS Trash. "
            "Always dry-run unless --apply. Never touches history/hash cache, "
            "marker files such as __init__.py or .gitkeep, or anything inside "
            "a project folder or app bundle."
        ),
    )
    _add_folder_arg(sp_clean)
    sp_clean.add_argument(
        "--apply",
        action="store_true",
        help="Move junk to the OS Trash (default is dry-run). Nothing is deleted permanently.",
    )
    sp_clean.add_argument(
        "--i-mean-it",
        action="store_true",
        help="Allow cleaning $HOME or a drive root (refused by default).",
    )
    sp_clean.add_argument(
        "--empty-files",
        action="store_true",
        default=True,
        help="Include 0-byte files (default: on).",
    )
    sp_clean.add_argument(
        "--no-empty-files",
        action="store_false",
        dest="empty_files",
        help="Leave empty files alone.",
    )
    sp_clean.add_argument(
        "--junk",
        action="append",
        default=None,
        metavar="GLOB",
        help=(
            "Junk name pattern to clean (repeatable). "
            f"Default: {', '.join(DEFAULT_JUNK_PATTERNS[:5])}, …"
        ),
    )
    sp_clean.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        default=True,
        help="Scan nested folders (default: on).",
    )
    sp_clean.add_argument(
        "--no-recursive",
        action="store_false",
        dest="recursive",
        help="Only scan the top level of the folder.",
    )
    sp_clean.add_argument(
        "--max-depth",
        type=int,
        default=None,
        metavar="N",
        help="Limit recursive scan depth (0 = top level only).",
    )
    sp_clean.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude files/dirs matching GLOB (repeatable).",
    )
    _add_verbosity(sp_clean)

    # --- rename ---
    sp_rename = subparsers.add_parser(
        "rename",
        help="Bulk rename files with a pattern or --slug.",
        description=(
            "Rename files using a template pattern (e.g. IMG_{n:04d}{ext}) "
            "or slugify names. Dry-run by default; --apply to execute. "
            "Recorded in history for undo."
        ),
    )
    _add_folder_arg(sp_rename)
    sp_rename.add_argument(
        "--pattern",
        type=str,
        default=None,
        metavar="TMPL",
        help='Rename template, e.g. "IMG_{n:04d}{ext}". Tokens: {n}, {n:04d}, {name}, {stem}, {ext}, {ext_no_dot}.',
    )
    sp_rename.add_argument(
        "--slug",
        action="store_true",
        help="Lowercase and replace spaces/special chars with '-'.",
    )
    sp_rename.add_argument(
        "--match",
        type=str,
        default=None,
        metavar="GLOB",
        help='Only rename files matching name glob (e.g. "*.jpg").',
    )
    sp_rename.add_argument(
        "--apply",
        action="store_true",
        help="Actually rename (default is dry-run).",
    )
    sp_rename.add_argument(
        "--dry-run",
        action="store_true",
        help="Show renames without applying (default behaviour).",
    )
    sp_rename.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Include nested folders.",
    )
    sp_rename.add_argument(
        "--max-depth",
        type=int,
        default=None,
        metavar="N",
        help="Limit recursive scan depth.",
    )
    sp_rename.add_argument(
        "--i-mean-it",
        action="store_true",
        help="Allow renaming in $HOME or a drive root (refused by default).",
    )
    _add_json_result(sp_rename)
    _add_verbosity(sp_rename)

    # --- diff ---
    sp_diff = subparsers.add_parser(
        "diff",
        help="Compare two folders (only-A, only-B, different hash, identical).",
        description=(
            "Compare two folders by relative path and content hash. "
            "Useful for backup verification."
        ),
    )
    sp_diff.add_argument(
        "folder_a",
        type=Path,
        help="First folder (A).",
    )
    sp_diff.add_argument(
        "folder_b",
        type=Path,
        help="Second folder (B).",
    )
    sp_diff.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        default=True,
        help="Scan nested folders (default: on).",
    )
    sp_diff.add_argument(
        "--no-recursive",
        action="store_false",
        dest="recursive",
        help="Only scan the top level of each folder.",
    )
    sp_diff.add_argument(
        "--max-depth",
        type=int,
        default=None,
        metavar="N",
        help="Limit recursive scan depth.",
    )
    sp_diff.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude files/dirs matching GLOB (repeatable).",
    )
    _add_verbosity(sp_diff)

    # --- init-config ---
    sp_init = subparsers.add_parser(
        "init-config",
        help="Write default rules.json config file.",
        description=(
            "Write default category rules to "
            "~/.config/file-organiser/rules.json (or ./.file-organiser.json with --local)."
        ),
    )
    sp_init.add_argument(
        "--local",
        action="store_true",
        help="Write ./.file-organiser.json in the current directory instead of XDG.",
    )
    sp_init.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing config file.",
    )

    # --- bench ---
    sp_bench = subparsers.add_parser(
        "bench",
        help="Benchmark scan + hash throughput for a folder.",
        description=(
            "Time a folder scan and SHA-256 hashing of the first N files; "
            "print throughput stats."
        ),
    )
    _add_folder_arg(sp_bench)
    sp_bench.add_argument(
        "--limit",
        type=int,
        default=100,
        metavar="N",
        help="Hash at most N files (default: 100).",
    )
    sp_bench.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        default=True,
        help="Scan nested folders (default: on).",
    )
    sp_bench.add_argument(
        "--no-recursive",
        action="store_false",
        dest="recursive",
        help="Only scan the top level of the folder.",
    )
    sp_bench.add_argument(
        "--max-depth",
        type=int,
        default=None,
        metavar="N",
        help="Limit recursive scan depth.",
    )
    sp_bench.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude files/dirs matching GLOB (repeatable).",
    )
    _add_verbosity(sp_bench)

    # --- duplicates ---
    sp_dup = subparsers.add_parser(
        "duplicates",
        help="Find duplicate files by content (SHA-256).",
        description=(
            "Scan for files with identical content and optionally move extras to "
            "the OS Trash. Uses an on-disk hash cache for faster re-runs. Always "
            "reports reclaimable space."
        ),
    )
    _add_folder_arg(sp_dup)
    sp_dup.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        default=True,
        help="Scan nested folders (default: on).",
    )
    sp_dup.add_argument(
        "--no-recursive",
        action="store_false",
        dest="recursive",
        help="Only scan the top level of the folder.",
    )
    sp_dup.add_argument(
        "--max-depth",
        type=int,
        default=None,
        metavar="N",
        help="Limit recursive scan depth (0 = top level only).",
    )
    sp_dup.add_argument(
        "--min-size",
        type=str,
        default=None,
        metavar="SIZE",
        help="Skip files smaller than SIZE (e.g. 1K, 10M, 1G).",
    )
    sp_dup.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude files/dirs matching GLOB (repeatable).",
    )
    sp_dup.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="Only process files matching GLOB (repeatable).",
    )
    sp_dup.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help=f"Parallel hash workers (default: min(8, cpu)={default_workers()}).",
    )
    sp_dup.add_argument(
        "--delete-dupes",
        action="store_true",
        help=(
            "Move duplicate files to the OS Trash, keeping one per group. "
            "If the Trash is unavailable nothing is deleted."
        ),
    )
    sp_dup.add_argument(
        "--trash",
        action="store_true",
        help="Kept for compatibility: Trash is always used.",
    )
    sp_dup.add_argument(
        "--no-cache",
        action="store_true",
        help="Do not read/write the .organizer_hash_cache.json hash cache.",
    )
    sp_dup.add_argument(
        "--keep",
        choices=("oldest", "newest", "largest"),
        default="oldest",
        help="Which file to keep when trashing dupes (default: oldest).",
    )
    sp_dup.add_argument(
        "--dry-run",
        action="store_true",
        help="With --delete-dupes, show what would be trashed without moving anything.",
    )
    _add_verbosity(sp_dup)

    # --- watch ---
    sp_watch = subparsers.add_parser(
        "watch",
        help="Watch a folder and auto-organize new files (requires watchdog).",
        description=(
            "Monitor a folder for new files and organize them automatically. "
            "Requires: pip install file-organiser[watch]"
        ),
    )
    _add_folder_arg(sp_watch)
    _add_config_arg(sp_watch)
    _add_organize_opts(sp_watch, watch=True)
    sp_watch.add_argument(
        "--dry-run",
        action="store_true",
        help="Print each burst's plan and move nothing.",
    )

    # --- categories ---
    sp_cat = subparsers.add_parser(
        "categories",
        help="List default (or custom) category rules.",
        description="Print the category → extension mapping that would be used.",
    )
    _add_config_arg(sp_cat)

    sp_profiles = subparsers.add_parser(
        "profiles",
        help="List built-in or configured organization profiles.",
        description="Show profile names accepted by --profile.",
    )
    sp_profiles.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        help="Optional profile-aware JSON config to inspect.",
    )

    # --- audit ---
    sp_audit = subparsers.add_parser(
        "audit",
        help="Score loose files, copy-like names, and overlapping rules.",
        description=(
            "Read a folder and report a clutter score. Lists files sitting in "
            "the folder root, names that look like copies, and extensions that "
            "belong to more than one category. Does not move or delete anything."
        ),
    )
    _add_folder_arg(sp_audit)
    _add_config_arg(sp_audit)
    sp_audit.add_argument(
        "--json",
        action="store_true",
        help="Print the audit as JSON.",
    )
    sp_audit.add_argument(
        "--preview",
        action="store_true",
        help="Include a dry-run tidy plan for loose files. Nothing is moved.",
    )
    sp_audit.add_argument(
        "--save",
        type=Path,
        default=None,
        metavar="PATH",
        help="Write the tidy preview as a SHA-256 verified transaction plan. Implies --preview. Does not apply it.",
    )
    sp_audit.add_argument(
        "--duplicates",
        choices=("keep", "skip"),
        default="keep",
        help="With --save, leave identical copies out of the plan (default: keep).",
    )
    sp_audit.add_argument(
        "--max-files",
        type=_positive_int,
        default=None,
        metavar="N",
        help="With --save, plan at most N moves; run again to continue.",
    )

    # --- doctor ---
    sp_doc = subparsers.add_parser(
        "doctor",
        help="Check a folder: permissions, rules, undo journal, empty files.",
    )
    _add_folder_arg(sp_doc)

    # --- apply ---
    sp_apply = subparsers.add_parser(
        "apply",
        help="Execute a saved preview JSON plan.",
        description="Read a plan from `preview --json` and move those files. Dry-run unless --apply.",
    )
    sp_apply.add_argument("plan", type=Path, help="Path to a preview JSON plan.")
    sp_apply.add_argument(
        "--apply",
        action="store_true",
        help="Actually move files (default is dry-run).",
    )
    sp_apply.add_argument(
        "--i-mean-it",
        action="store_true",
        help="Allow applying a plan rooted at $HOME or a drive root.",
    )
    sp_apply.add_argument(
        "--dry-run",
        action="store_true",
        help="Show moves without applying (default).",
    )
    _add_json_result(sp_apply)

    # --- web / studio ---
    sp_web = subparsers.add_parser(
        "web",
        help="Open the local studio site (same as the GitHub Pages demo).",
    )
    sp_web.add_argument("--host", default="127.0.0.1")
    sp_web.add_argument("--port", type=int, default=8765)
    sp_web.add_argument(
        "--folder",
        type=Path,
        default=None,
        help="Optional live folder for /api/preview.",
    )

    sp_app = subparsers.add_parser(
        "app",
        help="Open the desktop app (same as running with no command).",
        description=(
            "Launch File Organiser as a local app: scan this computer, then "
            "see what is safe to delete, what to review, and what to keep. "
            "Nothing leaves this machine."
        ),
    )
    sp_app.add_argument("folder", nargs="?", type=Path, default=None, help="Optional folder to scan first.")
    sp_app.add_argument("--host", default="127.0.0.1")
    sp_app.add_argument("--port", type=int, default=0, help="Port (0 = first free from 8765).")
    sp_app.add_argument("--no-browser", action="store_true")

    sp_advise = subparsers.add_parser(
        "advise",
        help="Scan a folder and say what to delete, review, or keep.",
    )
    _add_folder_arg(sp_advise)

    sp_map = subparsers.add_parser(
        "map",
        help="Print a text disk map (top folders by size).",
    )
    _add_folder_arg(sp_map)

    sp_why = subparsers.add_parser(
        "why",
        help="Explain how a single file would be categorized.",
    )
    sp_why.add_argument("path", type=Path, help="File to explain.")
    _add_config_arg(sp_why)
    sp_why.add_argument("--mime", action="store_true", default=True)
    sp_why.add_argument("--magic", action="store_true", default=True)
    sp_why.add_argument("--smart", action="store_true", default=True)

    return parser


def _resolve_min_size(value: Optional[str], console) -> int:
    if not value:
        return 0
    try:
        return parse_size(value)
    except ValueError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise SystemExit(2) from e


def _resolve_rules(config_arg: Optional[Path], profile: str | None = None) -> dict:
    """Load rules using explicit config or discovery."""
    path = discover_config(config_arg)
    return load_rules(path, profile=profile)


def _history_command(
    folder: Path,
    console,
    *,
    limit: Optional[int],
    json_mode: bool,
    command: str,
) -> int:
    """``history`` (and its alias ``undo --list``)."""
    from .history import HistoryError
    from .journal import JournalError
    from .safety import SafetyError

    if not folder.is_dir():
        message = f"'{folder}' is not a valid directory."
        console.print(f"[red]Error:[/red] {message}")
        if json_mode:
            _emit_json(result_document(command, ok=False, errors=[message], message=message))
        return 1
    if not json_mode:
        return 0 if show_history(folder, console, limit=limit) is not None else 1
    try:
        entries = history_entries(folder, limit=limit)
    except (HistoryError, JournalError, SafetyError) as exc:
        _emit_json(result_document(command, ok=False, errors=[str(exc)], message=str(exc)))
        return 1
    document = result_document(command, ok=True, dry_run=True, message="")
    document["transaction_id"] = entries[0]["id"] if entries else None
    document["transactions"] = entries
    _emit_json(document)
    return 0


def list_categories(
    console,
    config: Optional[Path] = None,
    profile: str | None = None,
) -> None:
    path = discover_config(config)
    rules = load_rules(path, profile=profile)
    selected = profile or "configured default" if path else profile or "standard"
    table = Table(
        title=f"File categories — {selected}", header_style="bold cyan"
    )
    table.add_column("Category", style="green")
    table.add_column("Extensions", style="white")
    for name in sorted(rules.keys()):
        exts = ", ".join(rules[name])
        table.add_row(name, exts)
    table.add_row(OTHER_CATEGORY, "[dim](anything unmatched)[/dim]")
    console.print(table)
    src = str(path) if path else "built-in defaults"
    console.print(f"[dim]{len(rules)} categories (+ {OTHER_CATEGORY}) — config: {src}[/dim]")


def list_profiles(console, config: Optional[Path] = None) -> None:
    path = discover_config(config)
    profiles = available_profiles(path)
    table = Table(title="Organization profiles", header_style="bold cyan")
    table.add_column("Name", style="green")
    table.add_column("Description", style="white")
    table.add_column("Source", style="dim")
    for profile in profiles:
        table.add_row(profile["name"], profile["description"], profile["source"])
    console.print(table)


RESULT_SCHEMA = "file-organiser/result"
RESULT_VERSION = 1
_JSON_COMMANDS = {"organize", "apply", "undo", "rename", "history"}


def result_document(
    command: str,
    *,
    ok: bool,
    dry_run: bool = False,
    folder: Optional[Path] = None,
    outcome: Optional["OrganizeOutcome"] = None,
    result: Optional["TransactionResult"] = None,
    mode: Optional[str] = None,
    errors: Optional[List[str]] = None,
    message: str = "",
) -> dict:
    """The one ``file-organiser/result`` document ``--json`` prints."""
    if outcome is not None and result is None:
        result = outcome.result
    skipped = []
    for path, reason in (outcome.skipped if outcome is not None else []):
        label = str(path)
        if folder is not None:
            try:
                label = path.relative_to(folder).as_posix()
            except ValueError:
                pass
        skipped.append({"path": label, "reason": reason})
    all_errors = list(errors or [])
    if result is not None:
        all_errors.extend(e for e in result.errors if e not in result.conflicts)
    if not ok and not all_errors:
        text = message or (outcome.message if outcome is not None else "")
        if text and not (result is not None and result.conflicts):
            all_errors.append(text)
    if mode is None:
        if outcome is not None:
            mode = outcome.mode
        elif result is not None:
            mode = result.mode
    planned = 0
    if result is not None:
        planned = result.planned
    elif outcome is not None:
        planned = len(outcome.rows)
    return {
        "schema": RESULT_SCHEMA,
        "version": RESULT_VERSION,
        "command": command,
        "ok": bool(ok),
        "dry_run": bool(dry_run),
        "transaction_id": (result.transaction_id or None) if result is not None else None,
        "mode": mode,
        "planned": planned,
        "completed": result.completed if result is not None else 0,
        "rolled_back": bool(result.rolled_back) if result is not None else False,
        "skipped": skipped,
        "skip_summary": dict(outcome.skip_summary) if outcome is not None else {},
        "truncated": dict(outcome.truncated) if outcome is not None and outcome.truncated else None,
        "conflicts": list(result.conflicts) if result is not None else [],
        "errors": all_errors,
        "message": message or (outcome.message if outcome is not None else ""),
    }


def _emit_json(document: dict) -> None:
    import json

    sys.stdout.write(json.dumps(document, indent=2) + "\n")
    sys.stdout.flush()


def main(argv: Optional[Sequence[str]] = None) -> int:
    console = make_console()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    json_mode = bool(getattr(args, "as_json", False)) and args.command in _JSON_COMMANDS
    if json_mode:
        # stdout carries exactly one JSON document; human output is muted.
        console = make_console(quiet=True)

    def json_failure(message: str) -> None:
        if json_mode:
            _emit_json(result_document(args.command, ok=False, errors=[message], message=message))

    try:
        if not args.command:
            from .launch import run_desktop

            return run_desktop()

        if args.command == "categories":
            cfg = args.config.expanduser().resolve() if args.config else None
            list_categories(console, cfg, profile=getattr(args, "profile", None))
            return 0

        if args.command == "profiles":
            cfg = args.config.expanduser().resolve() if args.config else None
            list_profiles(console, cfg)
            return 0

        if args.command == "web":
            from .web import serve

            folder = args.folder.expanduser().resolve() if args.folder else None
            serve(args.host, args.port, folder)
            return 0

        if args.command == "app":
            from .launch import run_desktop

            folder = args.folder.expanduser().resolve() if args.folder else None
            port = int(args.port or 0)
            if args.no_browser:
                from .app_server import serve_app

                serve_app(args.host, port or 8765, folder, open_browser=False)
                return 0
            return run_desktop(host=args.host, port=port, folder=folder)

        if args.command == "audit":
            import json

            from .audit import (
                audit_folder,
                format_audit,
                without_plan_file,
                write_tidy_plan,
            )

            folder = args.folder.expanduser().resolve()
            if not folder.is_dir():
                console.print(f"[red]Error:[/red] not a directory: {folder}")
                return 1
            rules = _resolve_rules(
                args.config.expanduser().resolve() if args.config else None,
                profile=getattr(args, "profile", None),
            )
            report = audit_folder(folder, rules, preview=bool(args.preview or args.save))
            tidy_info: dict = {}
            if args.save:
                from rich.markup import escape

                from .audit import tidy_preview
                from .safety import SafetyError
                from .transaction import PlanError

                saved = args.save.expanduser().resolve()
                if args.duplicates != "keep" or args.max_files is not None:
                    report["preview"] = tidy_preview(
                        folder,
                        rules,
                        duplicates=args.duplicates,
                        max_files=args.max_files,
                        info=tidy_info,
                    )
                # The report shows exactly the plan that was written, with
                # the same id and SHA-256 fingerprints as `plan` uses.
                report["preview"] = without_plan_file(report["preview"], saved)
                try:
                    report["plan"] = write_tidy_plan(
                        folder, rules, saved, report["preview"], info=tidy_info
                    )
                except (PlanError, SafetyError, OSError) as exc:
                    console.print(
                        f"[red]Error:[/red] could not save the tidy plan: {escape(str(exc))}"
                    )
                    return 1
                report.pop("plan_error", None)
                report["plan_file"] = str(saved)
            if args.json:
                sys.stdout.write(json.dumps(report, indent=2) + "\n")
            else:
                # Filenames are data, not Rich markup: "[draft] notes.txt"
                # must print as-is, and "[/x].txt" must not crash the report.
                console.print(format_audit(report), markup=False)
                truncated = tidy_info.get("truncated")
                if truncated:
                    console.print(
                        f"Planned {truncated['limit']} of {truncated['total']} files; "
                        "run again to continue.",
                        markup=False,
                    )
            return 0

        if args.command == "advise":
            from .advise import build_advice, format_advice
            from .disk import scan_usage

            folder = args.folder.expanduser().resolve()
            result, _maps = scan_usage(folder)
            advice = build_advice(result)
            console.print(format_advice(advice))
            return 0

        if args.command == "map":
            from .app_server import map_text

            console.print(map_text(args.folder.expanduser().resolve()))
            return 0

        if args.command == "apply":
            from .organizer import apply_saved_plan_result

            dry = not getattr(args, "apply", False)
            applied, apply_error = apply_saved_plan_result(
                args.plan.expanduser().resolve(),
                console,
                dry_run=dry,
                force=getattr(args, "i_mean_it", False),
            )
            # Zero operations is a valid, successful no-op plan. Unreadable,
            # unsafe, stale, or rolled-back plans exit 1.
            ok = applied is not None and applied.ok
            if json_mode:
                _emit_json(
                    result_document(
                        "apply",
                        ok=ok,
                        dry_run=dry,
                        result=applied,
                        errors=[apply_error] if apply_error else None,
                        message=apply_error,
                    )
                )
            return 0 if ok else 1

        if args.command == "doctor":
            from .doctor import doctor_folder

            return doctor_folder(args.folder.expanduser().resolve(), console)

        if args.command == "why":
            from .explain import explain_path

            info = explain_path(
                args.path.expanduser().resolve(),
                _resolve_rules(
                    args.config.expanduser().resolve() if args.config else None,
                    profile=getattr(args, "profile", None),
                ),
                use_mime=getattr(args, "mime", True),
                use_magic=getattr(args, "magic", True),
                use_smart=getattr(args, "smart", True),
            )
            for line in info["why"]:
                console.print(line)
            return 0

        if args.command == "init-config":
            try:
                path = init_config(local=args.local, force=args.force)
            except FileExistsError as e:
                console.print(f"[yellow]{e}[/yellow]")
                return 1
            console.print(f"[green]✓[/green] Wrote config to [cyan]{path}[/cyan]")
            console.print(
                "[dim]Edit the JSON to customize categories, then use "
                "`file-organiser organize …` (auto-discovered) or "
                "`--config PATH`. See README for the format.[/dim]"
            )
            return 0

        if args.command == "diff":
            folder_a = args.folder_a.expanduser().resolve()
            folder_b = args.folder_b.expanduser().resolve()
            quiet = getattr(args, "quiet", False)
            diff_folders(
                folder_a,
                folder_b,
                console,
                recursive=args.recursive,
                exclude=getattr(args, "exclude", None) or None,
                max_depth=getattr(args, "max_depth", None),
                quiet=quiet,
            )
            return 0

        folder: Path = args.folder.expanduser().resolve()
        quiet = getattr(args, "quiet", False)
        verbose = getattr(args, "verbose", False)

        if args.command == "history" or (
            args.command == "undo" and getattr(args, "list_history", False)
        ):
            return _history_command(
                folder,
                console,
                limit=getattr(args, "limit", None),
                json_mode=json_mode,
                command=args.command,
            )

        if args.command == "undo":
            undone = undo_outcome(
                folder,
                console,
                quiet=quiet,
                dry_run=getattr(args, "dry_run", False),
                force=getattr(args, "i_mean_it", False),
            )
            if json_mode:
                _emit_json(
                    result_document(
                        "undo",
                        ok=undone.ok,
                        dry_run=getattr(args, "dry_run", False),
                        folder=folder,
                        outcome=undone,
                    )
                )
            return 0 if undone.ok else 1

        if args.command == "prune":
            prune_empty_dirs(
                folder,
                console,
                dry_run=getattr(args, "dry_run", False),
                quiet=quiet,
            )
            return 0

        if args.command == "clean":
            clean_errors: List[str] = []
            clean_folder(
                folder,
                console,
                apply=getattr(args, "apply", False),
                empty_files=getattr(args, "empty_files", True),
                junk_patterns=getattr(args, "junk", None),
                recursive=getattr(args, "recursive", True),
                exclude=getattr(args, "exclude", None) or None,
                max_depth=getattr(args, "max_depth", None),
                quiet=quiet,
                force=getattr(args, "i_mean_it", False),
                errors_out=clean_errors,
            )
            return 1 if clean_errors else 0

        if args.command == "rename":
            renamed = rename_outcome(
                folder,
                console,
                pattern=getattr(args, "pattern", None),
                slug=getattr(args, "slug", False),
                match=getattr(args, "match", None),
                apply=getattr(args, "apply", False),
                recursive=getattr(args, "recursive", False),
                max_depth=getattr(args, "max_depth", None),
                quiet=quiet,
                force=getattr(args, "i_mean_it", False),
            )
            if json_mode:
                _emit_json(
                    result_document(
                        "rename",
                        ok=renamed.ok,
                        dry_run=not getattr(args, "apply", False),
                        folder=folder,
                        outcome=renamed,
                    )
                )
            return 0 if renamed.ok else 1

        if args.command == "bench":
            benchmark_folder(
                folder,
                console,
                limit=getattr(args, "limit", 100),
                recursive=getattr(args, "recursive", True),
                exclude=getattr(args, "exclude", None) or None,
                max_depth=getattr(args, "max_depth", None),
                quiet=quiet,
            )
            return 0

        if args.command == "duplicates":
            min_size = _resolve_min_size(getattr(args, "min_size", None), console)
            dup_errors: List[str] = []
            find_and_report_duplicates(
                folder,
                console,
                recursive=args.recursive,
                exclude=getattr(args, "exclude", None) or None,
                include=getattr(args, "include", None) or None,
                min_size=min_size,
                max_depth=getattr(args, "max_depth", None),
                workers=getattr(args, "workers", None),
                delete_dupes=args.delete_dupes,
                keep=args.keep,
                dry_run=args.dry_run,
                use_cache=not getattr(args, "no_cache", False),
                errors_out=dup_errors,
            )
            return 1 if dup_errors else 0

        if args.command == "extensions":
            min_size = _resolve_min_size(getattr(args, "min_size", None), console)
            show_extensions(
                folder,
                console,
                recursive=args.recursive,
                exclude=getattr(args, "exclude", None) or None,
                include=getattr(args, "include", None) or None,
                min_size=min_size,
                max_depth=getattr(args, "max_depth", None),
                quiet=quiet,
            )
            return 0

        # Rules needed for organize / preview / watch / stats / find / tree
        config_arg = (
            args.config.expanduser().resolve() if getattr(args, "config", None) else None
        )
        profile = getattr(args, "profile", None)
        rules = _resolve_rules(config_arg, profile=profile)
        min_size = _resolve_min_size(getattr(args, "min_size", None), console)
        older_than = None
        newer_than = None
        try:
            if getattr(args, "older_than", None):
                older_than = parse_duration(args.older_than)
            if getattr(args, "newer_than", None):
                newer_than = parse_duration(args.newer_than)
        except ValueError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            json_failure(str(exc))
            return 2
        exclude: List[str] = list(getattr(args, "exclude", None) or [])
        include: List[str] = list(getattr(args, "include", None) or [])
        use_mime = bool(getattr(args, "mime", False))
        use_magic = bool(getattr(args, "magic", False))
        use_smart = bool(getattr(args, "smart", False))
        max_depth = getattr(args, "max_depth", None)
        settle_default = 120.0 if args.command == "watch" else 0.0
        try:
            settle = (
                parse_duration(args.settle)
                if getattr(args, "settle", None)
                else settle_default
            )
        except ValueError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            json_failure(str(exc))
            return 2
        plan_options = dict(
            settle=settle,
            include_projects=bool(getattr(args, "include_projects", False)),
            keep_structure=bool(getattr(args, "keep_structure", False)),
            duplicates=getattr(args, "duplicates", "keep"),
            max_files=getattr(args, "max_files", None),
        )

        if args.command == "plan":
            output = args.output.expanduser().resolve()
            # Do not accidentally include an older plan file in a refreshed
            # plan when the output lives inside the selected folder.
            try:
                output.relative_to(folder)
            except ValueError:
                pass
            else:
                exclude.append(output.name)
            mode = "symlink" if args.symlink else ("copy" if args.copy else "move")
            plan = build_preview_plan(
                folder,
                rules,
                recursive=args.recursive,
                exclude=exclude or None,
                include=include or None,
                min_size=min_size,
                older_than=older_than,
                newer_than=newer_than,
                by_date=args.by_date,
                date_source=args.date_source,
                use_mime=use_mime,
                use_magic=use_magic,
                use_smart=use_smart,
                max_depth=max_depth,
                on_conflict=args.on_conflict,
                mode=mode,
                profile=profile,
                content_hash=not args.fast_fingerprint,
                **plan_options,
            )
            write_plan(output, plan)
            verification = plan.get("verification", "unknown")
            console.print(
                f"[green]✓[/green] Wrote [bold]{plan['count']}[/bold] operation(s), "
                f"[bold]{plan.get('total_bytes', 0):,}[/bold] bytes to [cyan]{output}[/cyan]"
            )
            console.print(
                f"[dim]Plan {str(plan['id'])[:8]} · {mode} · {verification}. "
                f"Validate with `file-organiser apply {output}`; commit with `--apply`.[/dim]"
            )
            skipped_total = sum(plan.get("skip_summary", {}).values())
            if skipped_total:
                console.print(
                    f"[dim]{skipped_total} file(s) or folder(s) left alone; "
                    "reasons are in the plan's skip_summary.[/dim]"
                )
            truncated = plan.get("truncated")
            if truncated:
                console.print(
                    f"[yellow]Planned {plan['count']} of {truncated['total']} files; "
                    "run again to continue.[/yellow]"
                )
            return 0

        if args.command == "stats":
            show_stats(
                folder,
                rules,
                console,
                recursive=args.recursive,
                exclude=exclude or None,
                include=include or None,
                min_size=min_size,
                use_mime=use_mime,
                max_depth=max_depth,
                top_n=getattr(args, "top", 10),
                quiet=quiet,
            )
            return 0

        if args.command == "find":
            find_files(
                folder,
                rules,
                console,
                category=getattr(args, "category", None),
                ext=getattr(args, "ext", None),
                name=getattr(args, "name", None),
                recursive=args.recursive,
                exclude=exclude or None,
                include=include or None,
                min_size=min_size,
                max_depth=max_depth,
                use_mime=use_mime,
                quiet=quiet,
            )
            return 0

        if args.command == "tree":
            show_tree(
                folder,
                rules,
                console,
                recursive=args.recursive,
                exclude=exclude or None,
                include=include or None,
                min_size=min_size,
                max_depth=max_depth,
                use_mime=use_mime,
                quiet=quiet,
            )
            return 0

        if args.command == "preview":
            preview(
                folder,
                rules,
                console,
                recursive=args.recursive,
                exclude=exclude or None,
                include=include or None,
                min_size=min_size,
                by_date=getattr(args, "by_date", False),
                date_source=getattr(args, "date_source", "mtime"),
                use_mime=use_mime,
                use_magic=use_magic,
                use_smart=use_smart,
                max_depth=max_depth,
                older_than=older_than,
                newer_than=newer_than,
                quiet=quiet,
                as_json=getattr(args, "as_json", False),
                on_conflict=getattr(args, "on_conflict", "rename"),
                profile=profile,
                **plan_options,
            )
            return 0

        if args.command == "organize":
            if json_mode and getattr(args, "interactive", False):
                message = "--json cannot be combined with --interactive"
                json_failure(message)
                return 2
            organized = organize_outcome(
                folder,
                rules,
                console,
                dry_run=args.dry_run,
                recursive=args.recursive,
                copy=args.copy,
                symlink=getattr(args, "symlink", False),
                by_date=args.by_date,
                date_source=args.date_source,
                min_size=min_size,
                exclude=exclude or None,
                include=include or None,
                on_conflict=args.on_conflict,
                report_path=args.report.expanduser().resolve() if args.report else None,
                use_mime=use_mime,
                use_magic=use_magic,
                use_smart=use_smart,
                max_depth=max_depth,
                prune_empty=getattr(args, "prune_empty", False),
                interactive=getattr(args, "interactive", False),
                quiet=quiet,
                verbose=verbose,
                force=getattr(args, "i_mean_it", False),
                older_than=older_than,
                newer_than=newer_than,
                **plan_options,
            )
            if json_mode:
                _emit_json(
                    result_document(
                        "organize",
                        ok=organized.ok,
                        dry_run=args.dry_run,
                        folder=folder,
                        outcome=organized,
                    )
                )
            return 0 if organized.ok else 1

        if args.command == "watch":
            from .watch import WatchOptions, watch_folder

            return watch_folder(
                folder,
                console,
                WatchOptions(
                    rules=rules,
                    recursive=args.recursive,
                    exclude=exclude,
                    include=include,
                    min_size=min_size,
                    use_mime=use_mime,
                    use_magic=use_magic,
                    use_smart=use_smart,
                    symlink=getattr(args, "symlink", False),
                    copy=args.copy,
                    by_date=args.by_date,
                    date_source=args.date_source,
                    max_depth=max_depth,
                    older_than=older_than,
                    newer_than=newer_than,
                    on_conflict=args.on_conflict,
                    report=args.report.expanduser().resolve() if args.report else None,
                    prune_empty=getattr(args, "prune_empty", False),
                    dry_run=getattr(args, "dry_run", False),
                    quiet=quiet,
                    verbose=verbose,
                    **plan_options,
                ),
            )

        parser.print_help()
        return 1

    except FileNotFoundError as e:
        console.print(f"[red]Error:[/red] {e}")
        json_failure(str(e))
        return 1
    except ValueError as e:
        console.print(f"[red]Config error:[/red] {e}")
        json_failure(str(e))
        return 1
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/yellow]")
        json_failure("interrupted")
        return 130
    except Exception as e:  # last-resort safety net
        console.print(f"[red]Unexpected error:[/red] {e}")
        json_failure(str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
