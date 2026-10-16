"""Exit codes and the single-document --json result contract."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from file_organiser import fsops
from file_organiser.cli import main
from file_organiser.organizer import build_preview_plan
from file_organiser.rules import DEFAULT_RULES
from file_organiser.transaction import write_plan

RESULT_KEYS = {
    "schema", "version", "command", "ok", "dry_run", "transaction_id", "mode",
    "planned", "completed", "rolled_back", "skipped", "skip_summary", "truncated",
    "conflicts", "errors",
}


def _json(capsys: pytest.CaptureFixture, argv: list) -> tuple:
    capsys.readouterr()
    code = main(argv)
    out = capsys.readouterr().out
    document = json.loads(out)  # exactly one document, nothing else
    assert RESULT_KEYS <= set(document)
    assert document["schema"] == "file-organiser/result" and document["version"] == 1
    return code, document


def test_organize_missing_folder_exits_1(tmp_path: Path, capsys):
    missing = tmp_path / "nope"
    assert main(["organize", str(missing)]) == 1
    assert main(["organize", str(missing), "--apply"]) == 1
    code, document = _json(capsys, ["organize", str(missing), "--json"])
    assert code == 1 and document["ok"] is False and document["errors"]
    # Nothing to do is a success.
    assert main(["organize", str(tmp_path), "--apply", "-q"]) == 0


def test_organize_apply_after_rollback_exits_1(tmp_path: Path, monkeypatch, capsys):
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    real_move = fsops.move_no_overwrite
    calls = []

    def fail_second(source, destination, **kwargs):
        calls.append(source)
        if len(calls) == 2:
            raise OSError("simulated disk failure")
        return real_move(source, destination, **kwargs)

    monkeypatch.setattr(fsops, "move_no_overwrite", fail_second)
    code, document = _json(capsys, ["organize", str(tmp_path), "--apply", "--json"])

    assert code == 1
    assert document["ok"] is False and document["rolled_back"] is True
    assert document["completed"] == 0 and document["planned"] == 2
    assert any("simulated disk failure" in e for e in document["errors"])
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()


def test_undo_with_conflicts_exits_1_and_lists_all(tmp_path: Path, capsys):
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    assert main(["organize", str(tmp_path), "--apply", "-q"]) == 0
    # Something new now sits at both original paths.
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text("new", encoding="utf-8")

    capsys.readouterr()
    assert main(["undo", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "2 conflict(s)" in out and "a.txt" in out and "b.txt" in out

    code, document = _json(capsys, ["undo", str(tmp_path), "--json"])
    assert code == 1 and document["ok"] is False
    assert len(document["conflicts"]) == 2
    assert (tmp_path / "Documents" / "a.txt").exists()
    # No history at all is "nothing to do".
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["undo", str(empty), "-q"]) == 0


def test_json_result_is_single_document(tmp_path: Path, capsys):
    box = tmp_path / "box"
    box.mkdir()
    (box / "photo.png").write_bytes(b"\x89PNG")
    (box / "Tool.app").mkdir()
    (box / "half.pdf.part").write_bytes(b"x")

    code, document = _json(capsys, ["organize", str(box), "--json", "-r"])
    assert code == 0 and document["command"] == "organize" and document["dry_run"] is True
    assert document["planned"] == 1 and document["mode"] == "move"
    assert document["skip_summary"] == {
        "in-progress download": 1,
        "kept together: app bundle or library": 1,
    }
    assert {"path": "half.pdf.part", "reason": "in-progress download"} in document["skipped"]

    plan_path = tmp_path / "plan.json"
    write_plan(plan_path, build_preview_plan(box, DEFAULT_RULES))
    code, document = _json(capsys, ["apply", str(plan_path), "--apply", "--json"])
    assert code == 0 and document["command"] == "apply" and document["completed"] == 1
    applied_id = document["transaction_id"]

    code, document = _json(capsys, ["history", str(box), "--json"])
    assert code == 0 and document["transactions"][0]["id"] == applied_id
    assert document["transactions"][0]["origin"] == "apply"

    code, document = _json(capsys, ["undo", str(box), "--json"])
    assert code == 0 and document["ok"] is True and document["completed"] == 1

    (box / "Big Name.txt").write_text("x", encoding="utf-8")
    code, document = _json(capsys, ["rename", str(box), "--slug", "--json"])
    assert code == 0 and document["dry_run"] is True and document["planned"] == 1
    code, document = _json(capsys, ["rename", str(box), "--slug", "--apply", "--json"])
    assert code == 0 and document["completed"] == 1 and document["mode"] == "rename"

    # Bad input still yields exactly one document.
    code, document = _json(capsys, ["organize", str(box), "--json", "--settle", "soon"])
    assert code == 2 and document["ok"] is False


def test_history_lists_transactions_newest_first(tmp_path: Path, capsys):
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    assert main(["organize", str(tmp_path), "--apply", "-q"]) == 0
    (tmp_path / "b.png").write_bytes(b"\x89PNG")
    assert main(["organize", str(tmp_path), "--apply", "-q"]) == 0

    code, document = _json(capsys, ["history", str(tmp_path), "--json"])
    rows = document["transactions"]
    assert code == 0 and len(rows) == 2
    assert [row["count"] for row in rows] == [1, 1]
    assert rows[0]["origin"] == "organize" and rows[0]["status"] == "applied"
    assert rows[0]["undo"] == "undo ready" and "undo" not in rows[1]
    from file_organiser.history import HistoryManager

    stack = HistoryManager(tmp_path).load_stack()
    assert [row["id"] for row in rows] == [stack[1]["id"], stack[0]["id"]]

    code, document = _json(capsys, ["history", str(tmp_path), "--json", "--limit", "1"])
    assert len(document["transactions"]) == 1

    capsys.readouterr()
    assert main(["history", str(tmp_path)]) == 0
    table = capsys.readouterr().out
    assert rows[0]["id"][:8] in table and "undo ready" in table
    # undo --list is an alias.
    assert main(["undo", str(tmp_path), "--list"]) == 0
    assert rows[1]["id"][:8] in capsys.readouterr().out

    assert main(["history", str(tmp_path / "missing")]) == 1
