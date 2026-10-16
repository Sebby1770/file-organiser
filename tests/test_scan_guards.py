"""Organising leaves partial downloads, bundles, projects and plan files alone."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import List

from file_organiser.audit import tidy_preview
from file_organiser.organizer import build_preview_plan, plan_moves_detailed
from file_organiser.rules import DEFAULT_RULES
from file_organiser.scanner import (
    SKIP_IN_PROGRESS,
    SKIP_PACKAGE,
    SKIP_PLAN_FILE,
    SKIP_PROJECT,
    iter_files,
)
from file_organiser.transaction import write_plan


def _planned_names(folder: Path, **options) -> List[str]:
    plan = plan_moves_detailed(folder, DEFAULT_RULES, **options)
    return sorted(src.relative_to(folder).as_posix() for src, _dest, _cat in plan.rows)


def test_partial_downloads_and_placeholders_are_skipped(tmp_path: Path):
    for name in (
        "movie.mp4.crdownload",
        "song.mp3.part",
        "big.iso.partial",
        "setup.dmg.opdownload",
        "torrent.mkv.!ut",
        "file.zip.aria2",
        "scratch.tmp",
        "~$report.docx",
    ):
        (tmp_path / name).write_bytes(b"partial")
    # A browser's zero-byte placeholder next to the partial download.
    (tmp_path / "report.pdf").write_bytes(b"")
    (tmp_path / "report.pdf.crdownload").write_bytes(b"data")
    (tmp_path / "ready.pdf").write_bytes(b"%PDF")
    # An empty file with no partial sibling is an ordinary file.
    (tmp_path / "empty.txt").write_bytes(b"")
    # Safari keeps unfinished downloads in a "<name>.download" folder.
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "clip.mov.download").mkdir()
    (tmp_path / "inbox" / "clip.mov.download" / "clip.mov").write_bytes(b"mov")

    plan = plan_moves_detailed(tmp_path, DEFAULT_RULES, recursive=True)

    planned = sorted(src.name for src, _dest, _cat in plan.rows)
    assert planned == ["empty.txt", "ready.pdf"]
    reasons = {path.name: reason for path, reason in plan.skipped}
    assert reasons["report.pdf"] == SKIP_IN_PROGRESS
    assert reasons["~$report.docx"] == SKIP_IN_PROGRESS
    assert reasons["clip.mov.download"] == SKIP_IN_PROGRESS
    assert plan.skip_summary[SKIP_IN_PROGRESS] == 11


def test_settle_skips_recent_files(tmp_path: Path):
    old = tmp_path / "old.pdf"
    fresh = tmp_path / "fresh.pdf"
    old.write_bytes(b"%PDF old")
    fresh.write_bytes(b"%PDF new")
    an_hour_ago = time.time() - 3600
    os.utime(old, (an_hour_ago, an_hour_ago))

    plan = plan_moves_detailed(tmp_path, DEFAULT_RULES, settle=120)

    assert [src.name for src, _dest, _cat in plan.rows] == ["old.pdf"]
    assert plan.skipped == [(fresh, "changed in the last 2m; may still be writing")]
    # Without --settle both are planned.
    assert _planned_names(tmp_path) == ["fresh.pdf", "old.pdf"]


def _bundles_and_project(root: Path) -> None:
    (root / "Tool.app" / "Contents").mkdir(parents=True)
    (root / "Tool.app" / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")
    (root / "Lib.photoslibrary" / "originals").mkdir(parents=True)
    (root / "Lib.photoslibrary" / "originals" / "p.jpg").write_bytes(b"\xff\xd8")
    (root / "proj" / ".git").mkdir(parents=True)
    (root / "proj" / "src").mkdir()
    (root / "proj" / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (root / "proj" / "README.pdf").write_bytes(b"%PDF")
    (root / "loose").mkdir()
    (root / "loose" / "scan.pdf").write_bytes(b"%PDF")


def test_bundles_libraries_and_projects_are_not_entered(tmp_path: Path):
    _bundles_and_project(tmp_path)

    plan = plan_moves_detailed(tmp_path, DEFAULT_RULES, recursive=True)

    assert [src.relative_to(tmp_path).as_posix() for src, _d, _c in plan.rows] == [
        "loose/scan.pdf"
    ]
    reasons = {path.name: reason for path, reason in plan.skipped}
    assert reasons == {
        "Tool.app": SKIP_PACKAGE,
        "Lib.photoslibrary": SKIP_PACKAGE,
        "proj": SKIP_PROJECT,
    }


def test_include_projects_enters_projects_but_never_bundles(tmp_path: Path):
    _bundles_and_project(tmp_path)
    # A bundle inside a project stays whole too.
    (tmp_path / "proj" / "Helper.app" / "Contents").mkdir(parents=True)
    (tmp_path / "proj" / "Helper.app" / "Contents" / "notes.txt").write_text("x", encoding="utf-8")

    planned = _planned_names(tmp_path, recursive=True, include_projects=True)

    assert planned == ["loose/scan.pdf", "proj/README.pdf", "proj/src/main.py"]
    assert not any(".app/" in name or ".photoslibrary/" in name for name in planned)


def test_plan_files_are_never_planned(tmp_path: Path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / "invoice.pdf").write_bytes(b"%PDF")
    (downloads / "data.json").write_text('{"schema": "something-else"}', encoding="utf-8")
    # A tidy plan saved from another folder and then downloaded here.
    other = tmp_path / "other"
    other.mkdir()
    (other / "photo.png").write_bytes(b"\x89PNG")
    write_plan(downloads / "tidy-plan.json", build_preview_plan(other, DEFAULT_RULES))
    # Compact JSON is recognised as well.
    (downloads / "compact.json").write_text(
        '{"schema":"file-organiser/plan","version":2}', encoding="utf-8"
    )

    plan = plan_moves_detailed(downloads, DEFAULT_RULES)
    planned = sorted(src.name for src, _dest, _cat in plan.rows)

    assert planned == ["data.json", "invoice.pdf"]
    assert {path.name for path, reason in plan.skipped if reason == SKIP_PLAN_FILE} == {
        "compact.json",
        "tidy-plan.json",
    }
    # Codex's leftover: the audit tidy preview no longer lists it as a move.
    assert "tidy-plan.json" not in {item["name"] for item in tidy_preview(downloads, DEFAULT_RULES)}


def test_skip_summary_counts_reasons(tmp_path: Path):
    _bundles_and_project(tmp_path)
    (tmp_path / "a.part").write_bytes(b"x")
    (tmp_path / "b.crdownload").write_bytes(b"x")

    plan = build_preview_plan(tmp_path, DEFAULT_RULES, recursive=True)

    assert plan["skip_summary"] == {
        SKIP_IN_PROGRESS: 2,
        SKIP_PACKAGE: 2,
        SKIP_PROJECT: 1,
    }
    # The string list stays for older readers of the plan.
    assert any(line.endswith("proj") for line in plan["skipped"])
    assert "truncated" not in plan


def test_other_commands_still_see_bundle_contents(tmp_path: Path):
    _bundles_and_project(tmp_path)
    everything = iter_files(tmp_path, recursive=True, guards=False)
    assert tmp_path / "Tool.app" / "Contents" / "Info.plist" in everything
