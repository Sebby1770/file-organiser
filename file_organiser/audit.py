"""Read-only clutter audit: loose files, copy-like names, and rule clashes.

Nothing is moved or deleted. The score is a deterministic reading of the
names in one folder, not a judgement that a file is safe to remove.
"""

from __future__ import annotations

import os
import re
import shlex
import time
from pathlib import Path
from typing import Any

from .disk import CACHE_DIR_NAMES, SKIP_DIR_NAMES
from .rules import OTHER_CATEGORY, category_for_extension
from .scanner import INTERNAL_FILENAMES, format_size

MAX_FILES = 20000
MAX_LISTED = 40
STALE_LOOSE_DAYS = 180

_TRAILING_MARKER = re.compile(
    r"[\s._-]*(copy|final|draft)(?:[\s._-]*\d+)?$",
    re.IGNORECASE,
)
_TRAILING_NUMBER = re.compile(r"\s*\(\d+\)$")
_TRAILING_COPY_PAREN = re.compile(r"\s*\(copy\)$", re.IGNORECASE)
_SPACE_RUN = re.compile(r"[\s._-]+")


def normalize_stem(filename: str) -> str:
    """Collapse 'Report (1)', 'Report copy', and 'Report final' to one stem."""
    stem = Path(filename).stem.lower()
    previous = None
    while stem and stem != previous:
        previous = stem
        stem = _TRAILING_NUMBER.sub("", stem)
        stem = _TRAILING_COPY_PAREN.sub("", stem)
        stem = _TRAILING_MARKER.sub("", stem)
        stem = stem.strip(" ._-")
    stem = _SPACE_RUN.sub(" ", stem).strip()
    return stem or Path(filename).stem.lower()


def extension_conflicts(rules: dict[str, list[str]]) -> list[dict[str, Any]]:
    """Extensions claimed by more than one category, in first-seen order."""
    owners: dict[str, list[str]] = {}
    for category, extensions in rules.items():
        for raw in extensions:
            ext = str(raw).lower().strip()
            if not ext:
                continue
            if not ext.startswith("."):
                ext = f".{ext}"
            bucket = owners.setdefault(ext, [])
            if category not in bucket:
                bucket.append(category)
    return [
        {"extension": ext, "categories": categories}
        for ext, categories in owners.items()
        if len(categories) > 1
    ]


def name_twins(records: list[dict[str, Any]], *, limit: int = MAX_LISTED) -> list[dict[str, Any]]:
    """Group files that share a normalised stem and the same suffix."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    order: list[tuple[str, str]] = []
    for record in records:
        key = (normalize_stem(record["name"]), record["suffix"])
        if not key[0]:
            continue
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(record)
    twins: list[dict[str, Any]] = []
    for key in order:
        members = groups[key]
        if len(members) < 2:
            continue
        twins.append(
            {
                "stem": key[0],
                "suffix": key[1],
                "count": len(members),
                "files": [
                    {"name": item["name"], "path": item["path"], "rel": item["rel"]}
                    for item in members[:8]
                ],
            }
        )
        if len(twins) >= limit:
            break
    return twins


def clutter_score(
    *,
    files: int,
    loose_count: int,
    twin_groups: int,
    other_count: int,
    empty_count: int,
    stale_loose: int = 0,
) -> int:
    """0 is messy, 100 is tidy. An empty folder scores 100."""
    if files <= 0:
        return 100
    loose_penalty = min(40, loose_count * 4)
    twin_penalty = min(30, twin_groups * 6)
    other_penalty = min(20, round((other_count / files) * 20))
    empty_penalty = min(10, empty_count)
    stale_penalty = min(10, stale_loose * 2)
    score = 100 - loose_penalty - twin_penalty - other_penalty - empty_penalty - stale_penalty
    return max(0, min(100, score))


def grade_for(score: int) -> str:
    if score >= 80:
        return "Tidy"
    if score >= 50:
        return "Mixed"
    return "Cluttered"


def tidy_preview(
    folder: Path,
    rules: dict[str, list[str]],
    *,
    duplicates: str = "keep",
    max_files: int | None = None,
    info: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Dry-run moves for loose files that already match a category.

    Only the folder root is considered. Nothing is created or moved.
    ``Other`` stays where it is. In-progress downloads and File Organiser
    plan files are never listed. ``duplicates="skip"`` leaves identical
    copies in place and ``max_files`` keeps the first N moves; *info*, when
    given, receives ``skip_summary`` and (if cut short) ``truncated``.
    """
    from .organizer import plan_moves_detailed

    root = folder.expanduser().resolve()
    plan = plan_moves_detailed(
        root, rules, max_depth=0, on_conflict="rename", duplicates=duplicates  # type: ignore[arg-type]
    )
    moves: list[dict[str, Any]] = []
    for src, dest, _category in plan.rows:
        try:
            if src.parent.resolve() != root:
                continue
            rel = dest.relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        category = rel.split("/", 1)[0]
        if category == OTHER_CATEGORY:
            continue
        moves.append(
            {
                "name": src.name,
                "src": str(src),
                "dest": str(dest),
                "rel_dest": rel,
                "category": category,
            }
        )
    if info is not None:
        info["skip_summary"] = plan.skip_summary
    if max_files is not None and len(moves) > max_files:
        if info is not None:
            info["truncated"] = {"limit": int(max_files), "total": len(moves)}
        moves = moves[: max(0, int(max_files))]
    return moves


def tidy_plan(
    folder: Path,
    rules: dict[str, list[str]],
    moves: list[dict[str, Any]] | None = None,
    *,
    content_hash: bool = False,
) -> dict[str, Any]:
    """Build a transaction plan for a tidy preview. Does not move files.

    ``content_hash`` records SHA-256 fingerprints. The in-report plan skips
    it to stay quick; a plan that is saved and applied later should not.
    """
    from .transaction import build_plan

    root = folder.expanduser().resolve()
    chosen = tidy_preview(root, rules) if moves is None else moves
    rows = [(Path(item["src"]), Path(item["dest"]), item["category"]) for item in chosen]
    return build_plan(
        root,
        rows,
        mode="move",
        on_conflict="rename",
        profile="tidy",
        content_hash=content_hash,
    )


def without_plan_file(moves: list[dict[str, Any]], path: Path) -> list[dict[str, Any]]:
    """Leave a saved plan file out of its own tidy moves.

    Saving over an older plan in the folder root would otherwise list that
    file as a source and then rewrite it, so the new plan is stale at once.
    """
    target = path.expanduser().resolve()
    return [item for item in moves if not _same_file(Path(item["src"]), target)]


def write_tidy_plan(
    folder: Path,
    rules: dict[str, list[str]],
    path: Path,
    moves: list[dict[str, Any]] | None = None,
    *,
    content_hash: bool = True,
    duplicates: str = "keep",
    max_files: int | None = None,
    info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write :func:`tidy_plan` atomically. The folder is left unchanged.

    Saved plans use SHA-256 fingerprints by default, like ``file-organiser plan``.
    *info* (from :func:`tidy_preview`) adds ``skip_summary`` / ``truncated``.
    """
    from .transaction import PlanError, write_plan

    target = path.expanduser().resolve()
    info = {} if info is None else info
    if moves is None:
        chosen = tidy_preview(
            folder, rules, duplicates=duplicates, max_files=max_files, info=info
        )
    else:
        chosen = moves
    plan = tidy_plan(
        folder, rules, without_plan_file(chosen, target), content_hash=content_hash
    )
    if "skip_summary" in info:
        plan["skip_summary"] = dict(info["skip_summary"])
    if info.get("truncated"):
        plan["truncated"] = dict(info["truncated"])
    if any(Path(row["destination"]) == target for row in plan["files"]):
        raise PlanError(f"the plan file would take the place of a planned move: {target}")
    write_plan(target, plan)
    return plan


def audit_folder(
    folder: Path,
    rules: dict[str, list[str]] | None = None,
    *,
    max_files: int = MAX_FILES,
    preview: bool = False,
) -> dict[str, Any]:
    """Walk ``folder`` without following links and summarise clutter."""
    root = folder.expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"not a directory: {root}")
    rules = rules or {}
    records: list[dict[str, Any]] = []
    truncated = False
    now = time.time()
    stale_after = STALE_LOOSE_DAYS * 86400

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        kept: list[str] = []
        for name in sorted(dirnames):
            if name.startswith(".") or name in CACHE_DIR_NAMES or name in SKIP_DIR_NAMES:
                continue
            child = current / name
            if child.is_symlink():
                continue
            kept.append(name)
        dirnames[:] = kept
        if len(records) >= max_files:
            truncated = True
            dirnames[:] = []
            break
        for name in sorted(filenames):
            if len(records) >= max_files:
                truncated = True
                break
            if name.startswith(".") or name in INTERNAL_FILENAMES:
                continue
            path = current / name
            if path.is_symlink():
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            records.append(
                {
                    "name": name,
                    "path": str(path),
                    "rel": path.relative_to(root).as_posix(),
                    "size": int(stat.st_size),
                    "suffix": suffix,
                    "loose": path.parent == root,
                    "category": category_for_extension(suffix, rules),
                    "mtime": float(stat.st_mtime),
                }
            )
        if truncated:
            dirnames[:] = []

    loose = [item for item in records if item["loose"]]
    twins = name_twins(records)
    conflicts = extension_conflicts(rules)
    other_count = sum(1 for item in records if item["category"] == OTHER_CATEGORY)
    empty_count = sum(1 for item in records if item["size"] == 0)
    stale_loose = sum(
        1 for item in loose if now - item["mtime"] >= stale_after
    )
    score = clutter_score(
        files=len(records),
        loose_count=len(loose),
        twin_groups=len(twins),
        other_count=other_count,
        empty_count=empty_count,
        stale_loose=stale_loose,
    )
    movable = [item for item in loose if item["category"] != OTHER_CATEGORY]
    loose_bytes = sum(item["size"] for item in loose)
    loose_categories: dict[str, dict[str, int]] = {}
    for item in loose:
        bucket = loose_categories.setdefault(item["category"], {"count": 0, "bytes": 0})
        bucket["count"] += 1
        bucket["bytes"] += item["size"]
    loose_category_rows = [
        {
            "category": category,
            "count": info["count"],
            "bytes": info["bytes"],
            "label": format_size(info["bytes"]),
        }
        for category, info in sorted(
            loose_categories.items(), key=lambda pair: (-pair[1]["bytes"], pair[0])
        )
    ]
    report = {
        "ok": True,
        "root": str(root),
        "files": len(records),
        "truncated": truncated,
        "score": score,
        "grade": grade_for(score),
        "loose_count": len(loose),
        "loose_bytes": loose_bytes,
        "loose_bytes_label": format_size(loose_bytes),
        "loose_categories": loose_category_rows,
        "movable_count": len(movable),
        "other_count": other_count,
        "empty_count": empty_count,
        "stale_loose": stale_loose,
        "loose": [_public_file(item) for item in loose[:MAX_LISTED]],
        "movable": [_public_file(item) for item in movable[:MAX_LISTED]],
        "twins": twins,
        "conflicts": conflicts,
    }
    moves = tidy_preview(root, rules) if preview else []
    report["preview"] = moves
    report["plan"] = None
    if preview:
        from .safety import SafetyError
        from .transaction import PlanError

        try:
            report["plan"] = tidy_plan(root, rules, moves)
        except (PlanError, SafetyError, OSError) as exc:
            # A loose file changed between the preview and the plan. The
            # preview still stands; the next audit builds the plan again.
            report["plan_error"] = str(exc)
    report["headline"] = _headline(report)
    return report


def format_audit(report: dict[str, Any]) -> str:
    """Plain-text rendering of :func:`audit_folder`."""
    cap = " (first files only)" if report.get("truncated") else ""
    lines = [
        f"Clutter score: {report['score']}/100 ({report['grade']})",
        report["headline"],
        f"Files seen: {report['files']}{cap}",
        f"Loose in this folder: {report['loose_count']} ({report.get('loose_bytes_label', '0B')})",
        f"Loose files with a category: {report['movable_count']}",
        f"Name-twin groups: {len(report['twins'])}",
        f"Rule conflicts: {len(report['conflicts'])}",
        f"Loose files older than {STALE_LOOSE_DAYS} days: {report.get('stale_loose', 0)}",
    ]
    if report["loose"]:
        lines.append("Loose files:")
        lines.extend(f"  {item['rel']} -> {item['category']}" for item in report["loose"][:12])
    if report["twins"]:
        lines.append("Copy-like names:")
        for group in report["twins"][:8]:
            names = ", ".join(item["rel"] for item in group["files"])
            lines.append(f"  {group['count']}x {group['stem']}{group['suffix']}: {names}")
    if report["conflicts"]:
        lines.append("Extensions in more than one category:")
        for clash in report["conflicts"]:
            lines.append(f"  {clash['extension']} -> {', '.join(clash['categories'])}")
    if report.get("preview"):
        lines.append("Tidy preview (not applied):")
        lines.extend(f"  {item['name']} -> {item['rel_dest']}" for item in report["preview"][:12])
    plan = report.get("plan")
    if plan:
        verification = plan.get("verification", "unknown")
        lines.append(f"Tidy plan rows: {plan.get('count', 0)} ({verification})")
    if report.get("plan_error"):
        lines.append(f"Tidy plan not built: {report['plan_error']}")
    if report.get("plan_file"):
        saved = shlex.quote(report["plan_file"])
        lines.append(f"Saved tidy plan: {report['plan_file']}")
        lines.append(f"Check it with `file-organiser apply {saved}`; add --apply to move the files.")
    lines.append("This audit does not delete or move anything.")
    return "\n".join(lines)


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return left == right


def _public_file(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": item["name"],
        "path": item["path"],
        "rel": item["rel"],
        "size": item["size"],
        "category": item["category"],
    }


def _headline(report: dict[str, Any]) -> str:
    if report["files"] == 0:
        return "No files to tidy in this folder."
    loose = report["loose_count"]
    twins = len(report["twins"])
    loose_text = (
        f"{loose} loose file{'' if loose == 1 else 's'} in the folder root"
        if loose
        else "no loose files in the folder root"
    )
    twin_text = (
        f"{twins} copy-name group{'' if twins == 1 else 's'}"
        if twins
        else "no copy-name groups"
    )
    text = f"Clutter score {report['score']}/100. Found {loose_text} and {twin_text}."
    clashes = len(report["conflicts"])
    if clashes:
        text += f" Rules overlap on {clashes} extension{'' if clashes == 1 else 's'}."
    if report.get("stale_loose"):
        text += f" {report['stale_loose']} loose file(s) are older than {STALE_LOOSE_DAYS} days."
    if report["truncated"]:
        text += " The score uses the first files only."
    return text
