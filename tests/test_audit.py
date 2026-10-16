"""Clutter audit: scores, copy-like names, rule clashes, and the CLI."""
from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from http.client import HTTPConnection
from pathlib import Path

import file_organiser.app_server as app_server
from file_organiser.app_server import serve_app
from file_organiser.audit import (
    audit_folder,
    clutter_score,
    extension_conflicts,
    format_audit,
    normalize_stem,
    tidy_preview,
    write_tidy_plan,
)
from file_organiser.cli import main
from file_organiser.rules import DEFAULT_RULES
from file_organiser.transaction import prepare_plan, read_plan


def test_normalize_stem_collapses_copy_markers():
    assert normalize_stem("Report.pdf") == "report"
    assert normalize_stem("Report (1).pdf") == "report"
    assert normalize_stem("Report copy.pdf") == "report"
    assert normalize_stem("Report_final.pdf") == "report"
    assert normalize_stem("Report (copy).pdf") == "report"
    assert normalize_stem("copy of report.pdf") == "copy of report"


def test_extension_conflicts_follow_first_seen_categories():
    clashes = extension_conflicts(
        {"Docs": [".pdf", "txt"], "Papers": [".PDF"], "Notes": [".txt"]}
    )
    assert clashes == [
        {"extension": ".pdf", "categories": ["Docs", "Papers"]},
        {"extension": ".txt", "categories": ["Docs", "Notes"]},
    ]
    assert extension_conflicts(DEFAULT_RULES) == []


def test_audit_folder_scores_loose_copies_without_following_links(tmp_path: Path):
    (tmp_path / "Report.pdf").write_text("a", encoding="utf-8")
    (tmp_path / "Report (1).pdf").write_text("b", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("c", encoding="utf-8")
    nested = tmp_path / "keep"
    nested.mkdir()
    (nested / "photo.png").write_bytes(b"png")
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "secret.txt").write_text("nope", encoding="utf-8")
    link = tmp_path / "linked"
    link.symlink_to(outside, target_is_directory=True)

    report = audit_folder(
        tmp_path,
        {"Documents": [".pdf", ".txt"], "Images": [".png"]},
    )
    names = {item["rel"] for item in report["loose"]}
    assert names == {"Report.pdf", "Report (1).pdf", "notes.txt", "empty.txt"}
    assert report["movable_count"] == 4
    assert report["twins"][0]["count"] == 2
    assert report["twins"][0]["stem"] == "report"
    assert "secret.txt" not in json.dumps(report)
    assert report["score"] == clutter_score(
        files=report["files"],
        loose_count=4,
        twin_groups=1,
        other_count=0,
        empty_count=1,
    )
    assert "does not delete" in format_audit(report)
    text = format_audit(report)
    assert "Report.pdf" in text
    assert "secret.txt" not in text


def test_audit_cli_json(tmp_path: Path, capsys):
    (tmp_path / "solo.md").write_text("hello", encoding="utf-8")
    assert main(["audit", str(tmp_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["files"] == 1
    assert payload["loose_count"] == 1
    assert payload["grade"] in {"Tidy", "Mixed", "Cluttered"}


def test_audit_cli_missing_folder(tmp_path: Path):
    missing = tmp_path / "nope"
    assert main(["audit", str(missing)]) == 1


def test_tidy_preview_lists_root_files_without_moving(tmp_path: Path):
    (tmp_path / "notes.txt").write_text("a", encoding="utf-8")
    nested = tmp_path / "keep"
    nested.mkdir()
    (nested / "photo.png").write_bytes(b"x")
    (tmp_path / "mystery.bin").write_bytes(b"z")
    rules = {"Documents": [".txt"], "Images": [".png"]}
    moves = tidy_preview(tmp_path, rules)
    assert [item["rel_dest"] for item in moves] == ["Documents/notes.txt"]
    assert (tmp_path / "notes.txt").is_file()
    assert not (tmp_path / "Documents").exists()
    report = audit_folder(tmp_path, rules, preview=True)
    assert report["preview"] == moves
    plain = audit_folder(tmp_path, rules)
    assert plain["preview"] == []


def test_saved_tidy_plan_round_trips_without_moving(tmp_path: Path):
    from file_organiser.transaction import prepare_plan, read_plan

    (tmp_path / "notes.txt").write_text("a", encoding="utf-8")
    rules = {"Documents": [".txt"]}
    destination = tmp_path / "tidy-plan.json"
    plan = write_tidy_plan(tmp_path, rules, destination)
    loaded = read_plan(destination)
    prepared = prepare_plan(loaded)
    assert plan["schema"] == "file-organiser/plan"
    assert plan["profile"] == "tidy"
    assert prepared.operations[0].category == "Documents"
    assert (tmp_path / "notes.txt").is_file()
    assert not (tmp_path / "Documents").exists()
    assert main(["audit", str(tmp_path), "--save", str(tmp_path / "again.json")]) == 0
    assert (tmp_path / "again.json").is_file()
    assert (tmp_path / "notes.txt").is_file()


def _tidy_box(tmp_path: Path) -> tuple[Path, Path]:
    box = tmp_path / "box"
    box.mkdir()
    (box / "notes.txt").write_text("notes", encoding="utf-8")
    (box / "photo.png").write_bytes(b"png")
    (box / "mystery.bin").write_bytes(b"z")
    config = tmp_path / "rules.json"
    config.write_text(
        json.dumps({"Documents": [".txt"], "Images": [".png"], "Data": [".json"]}),
        encoding="utf-8",
    )
    return box, config


def test_saved_tidy_plan_is_sha256_verified(tmp_path: Path):
    box, _config = _tidy_box(tmp_path)
    plan = write_tidy_plan(box, {"Documents": [".txt"]}, tmp_path / "plan.json")
    assert plan["verification"] == "sha256"
    assert all("sha256" in row["source_state"] for row in plan["files"])
    quick = audit_folder(box, {"Documents": [".txt"]}, preview=True)["plan"]
    assert quick["verification"] == "size+mtime_ns"


def test_audit_save_inside_folder_applies_and_undoes(tmp_path: Path, capsys):
    box, config = _tidy_box(tmp_path)
    saved = box / "tidy-plan.json"
    args = ["audit", str(box), "--config", str(config), "--save", str(saved), "--json"]
    assert main(args) == 0
    capsys.readouterr()
    # Saving again over the plan in the folder root must not list that file
    # as one of its own moves; otherwise rewriting it makes the plan stale.
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    on_disk = read_plan(saved)
    assert report["plan"]["id"] == on_disk["id"]
    assert report["plan_file"] == str(saved.resolve())
    assert sorted(Path(row["source"]).name for row in on_disk["files"]) == [
        "notes.txt",
        "photo.png",
    ]
    assert "tidy-plan.json" not in {item["name"] for item in report["preview"]}
    prepare_plan(on_disk)
    assert sorted(path.name for path in box.iterdir()) == [
        "mystery.bin",
        "notes.txt",
        "photo.png",
        "tidy-plan.json",
    ]

    assert main(["apply", str(saved)]) == 0
    assert (box / "notes.txt").is_file()
    assert main(["apply", str(saved), "--apply"]) == 0
    assert (box / "Documents" / "notes.txt").read_text(encoding="utf-8") == "notes"
    assert (box / "Images" / "photo.png").read_bytes() == b"png"
    assert (box / "mystery.bin").is_file()
    assert (box / "tidy-plan.json").is_file()

    assert main(["undo", str(box)]) == 0
    assert (box / "notes.txt").read_text(encoding="utf-8") == "notes"
    assert (box / "photo.png").read_bytes() == b"png"
    assert not (box / "Documents").exists()
    assert not (box / "Images").exists()


def test_audit_save_refuses_a_plan_path_that_is_a_planned_destination(tmp_path: Path):
    box, config = _tidy_box(tmp_path)
    (box / "old-plan.json").write_text("{}", encoding="utf-8")
    clash = box / "Data" / "old-plan.json"
    args = ["audit", str(box), "--config", str(config), "--save", str(clash)]
    assert main(args) == 1
    assert not clash.exists()
    assert not (box / "Data").exists()


def test_audit_save_reports_write_errors(tmp_path: Path, capsys):
    box, config = _tidy_box(tmp_path)
    blocked = tmp_path / "already-a-folder"
    blocked.mkdir()
    assert main(["audit", str(box), "--config", str(config), "--save", str(blocked)]) == 1
    assert "could not save the tidy plan" in capsys.readouterr().out
    assert blocked.is_dir()
    assert sorted(path.name for path in box.iterdir()) == [
        "mystery.bin",
        "notes.txt",
        "photo.png",
    ]


def test_audit_text_saves_and_prints_bracketed_names(tmp_path: Path, capsys):
    box, config = _tidy_box(tmp_path)
    (box / "[draft] notes.txt").write_text("d", encoding="utf-8")
    (box / "[red]alert.txt").write_text("o", encoding="utf-8")
    # "[" + "x] plan.json" puts a stray closing tag "[/x]" in the saved path.
    saved = tmp_path / "[" / "x] plan.json"
    assert main(["audit", str(box), "--config", str(config), "--save", str(saved)]) == 0
    out = capsys.readouterr().out
    assert "[draft] notes.txt" in out
    assert "[red]alert.txt" in out
    assert "[/x] plan.json" in out
    assert "(sha256)" in out
    assert "file-organiser apply" in out
    assert saved.is_file()


def test_audit_keeps_preview_when_the_plan_cannot_be_built(tmp_path: Path, monkeypatch):
    import file_organiser.transaction as transaction

    (tmp_path / "notes.txt").write_text("a", encoding="utf-8")

    def vanished(*_args, **_kwargs):
        raise transaction.PlanError("source changed while planning")

    monkeypatch.setattr(transaction, "build_plan", vanished)
    report = audit_folder(tmp_path, {"Documents": [".txt"]}, preview=True)
    assert [item["rel_dest"] for item in report["preview"]] == ["Documents/notes.txt"]
    assert report["plan"] is None
    assert "source changed" in report["plan_error"]
    assert "Tidy plan not built" in format_audit(report)


def test_stale_loose_files_lower_the_score(tmp_path: Path):
    old = tmp_path / "old.txt"
    old.write_text("a", encoding="utf-8")
    old_time = time.time() - (200 * 86400)
    os.utime(old, (old_time, old_time))
    report = audit_folder(tmp_path, {"Documents": [".txt"]})
    assert report["stale_loose"] == 1
    fresh = clutter_score(
        files=1,
        loose_count=1,
        twin_groups=0,
        other_count=0,
        empty_count=0,
        stale_loose=0,
    )
    assert report["score"] == fresh - 2


def test_loose_bytes_are_grouped_by_category(tmp_path: Path):
    (tmp_path / "notes.txt").write_text("abcd", encoding="utf-8")
    (tmp_path / "other.bin").write_bytes(b"xy")
    report = audit_folder(tmp_path, {"Documents": [".txt"]})
    assert report["loose_bytes"] == 6
    assert report["loose_bytes_label"] == "6B"
    assert report["loose_categories"][0] == {
        "category": "Documents",
        "count": 1,
        "bytes": 4,
        "label": "4B",
    }
    assert "6B" in format_audit(report)


def test_empty_folder_is_tidy(tmp_path: Path):
    report = audit_folder(tmp_path, {})
    assert report["score"] == 100
    assert report["grade"] == "Tidy"
    assert report["files"] == 0


def test_desktop_audit_route_is_read_only(tmp_path: Path):
    (tmp_path / "Report.pdf").write_text("a", encoding="utf-8")
    (tmp_path / "Report (1).pdf").write_text("b", encoding="utf-8")
    outside = tmp_path.parent / f"outside-{tmp_path.name}"
    outside.mkdir()
    (outside / "other.txt").write_text("no", encoding="utf-8")

    with app_server.STATE.lock:
        app_server.STATE.status = "idle"
        app_server.STATE.organize_busy = False

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    threading.Thread(
        target=serve_app,
        kwargs={
            "host": "127.0.0.1",
            "port": port,
            "folder": tmp_path,
            "open_browser": False,
        },
        daemon=True,
    ).start()

    def request(method: str, path: str, token: str = "", payload: dict | None = None):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        headers = {"Host": f"127.0.0.1:{port}"}
        body = None
        if token:
            headers["X-File-Organiser-Token"] = token
            headers["Origin"] = f"http://127.0.0.1:{port}"
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload)
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        status = response.status
        connection.close()
        return status, data

    deadline = time.monotonic() + 3
    page = b""
    while True:
        try:
            status, page = request("GET", "/")
            if status == 200 and b"tab-clutter" in page:
                break
        except OSError:
            pass
        if time.monotonic() >= deadline:
            raise AssertionError("desktop app did not serve the clutter tab")
        time.sleep(0.02)

    token = re.search(rb'name="file-organiser-session" content="([^"]+)"', page)
    assert token
    session = token.group(1).decode("ascii")
    before = sorted(path.name for path in tmp_path.iterdir())

    status, raw = request(
        "POST",
        "/api/audit",
        session,
        {"path": str(tmp_path), "preview": True},
    )
    assert status == 200
    payload = json.loads(raw)
    assert payload["ok"] is True
    assert payload["audit"]["twins"][0]["count"] == 2
    assert payload["audit"]["preview"]
    assert payload["audit"]["plan"]["schema"] == "file-organiser/plan"
    assert payload["audit"]["plan"]["count"] == len(payload["audit"]["preview"])
    assert all(item["rel_dest"].startswith("Documents/") for item in payload["audit"]["preview"])
    assert sorted(path.name for path in tmp_path.iterdir()) == before

    # The download is built on request, SHA-256 verified, and never applied.
    status, raw = request("POST", "/api/audit/plan", session, {"path": str(tmp_path)})
    assert status == 200
    planned = json.loads(raw)
    assert planned["ok"] is True
    assert planned["plan"]["profile"] == "tidy"
    assert planned["plan"]["verification"] == "sha256"
    assert planned["plan"]["count"] == len(payload["audit"]["preview"])
    prepare_plan(planned["plan"])
    assert sorted(path.name for path in tmp_path.iterdir()) == before

    status, raw = request("POST", "/api/audit/plan", "", {"path": str(tmp_path)})
    assert status == 403
    status, raw = request("POST", "/api/audit/plan", session, {"path": str(outside)})
    assert status == 400
    assert "outside" in json.loads(raw)["error"]

    status, raw = request(
        "POST",
        "/api/audit",
        session,
        {"path": str(outside)},
    )
    assert status == 400
    denied = json.loads(raw)
    assert denied["ok"] is False
    assert "outside" in denied["error"]
    for child in outside.iterdir():
        child.unlink()
    outside.rmdir()


def test_audit_save_honours_duplicates_and_max_files(tmp_path: Path, capsys):
    box, config = _tidy_box(tmp_path)
    (box / "notes copy.txt").write_text("notes", encoding="utf-8")
    (box / "zeta.txt").write_text("zeta", encoding="utf-8")
    # A tidy plan saved elsewhere and then downloaded into this folder.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.txt").write_text("a", encoding="utf-8")
    write_tidy_plan(elsewhere, {"Documents": [".txt"]}, box / "downloaded-plan.json")

    saved = tmp_path / "plan.json"
    args = ["audit", str(box), "--config", str(config), "--save", str(saved)]
    assert main(args + ["--duplicates", "skip", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    sources = sorted(Path(row["source"]).name for row in read_plan(saved)["files"])
    # "notes copy.txt" sorts first and is kept; "notes.txt" is its copy.
    assert sources == ["notes copy.txt", "photo.png", "zeta.txt"]
    assert report["plan"]["skip_summary"]["duplicate (left in place)"] == 1
    assert report["plan"]["skip_summary"]["File Organiser plan"] == 1

    assert main(args + ["--max-files", "2"]) == 0
    assert "Planned 2 of 4 files; run again to continue." in capsys.readouterr().out
    on_disk = read_plan(saved)
    assert on_disk["count"] == 2 and on_disk["truncated"] == {"limit": 2, "total": 4}
    prepare_plan(on_disk)
