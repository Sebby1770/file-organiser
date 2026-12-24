"""Exercise the sender and stateless recipient through the public CLI."""

import json
from pathlib import Path

import pytest

from file_organiser.cli import main


@pytest.fixture
def command(tmp_path, capsys):
    source = tmp_path / "project"
    (source / "final").mkdir(parents=True)
    (source / "final" / "release notes.txt").write_text("read me", encoding="utf-8")
    (source / "final" / "cover.jpg").write_bytes(b"art")
    (source / "draft.txt").write_bytes(b"draft")
    destination = tmp_path / "client"
    destination.mkdir()

    def call(*args, recipient=False, status=0):
        state = tmp_path / ("recipient" if recipient else "sender")
        code = main(["project", "--data-dir", str(state), *map(str, args)])
        out = capsys.readouterr()
        assert code == status, out
        if recipient:
            assert not state.exists()
        return out.out

    project = json.loads(call("add", source))["id"]
    call("scan", project)

    def handoff(*args, **kwargs):
        return json.loads(call("handoff", *args, **kwargs))

    summary = handoff("projects")
    assert summary[0]["id"] == project and not summary[0]["reason"]
    return handoff, call, project, summary[0]["scan"], destination


def test_publish_and_verify_with_separate_recipient(command):
    handoff, call, project, scan, target = command
    files = handoff("files", project, scan, "--folder", "final")
    assert files["total"] == 2
    category = files["rows"][0]["category"]
    assert (
        handoff("files", project, scan, "--search", "COVER", "--category", category)[
            "total"
        ]
        == 1
    )
    assert len(handoff("files", project, scan, "--offset", 2)["rows"]) == 1
    plan = handoff(
        "plan",
        project,
        scan,
        target,
        "--title",
        "Finals",
        "--sender",
        "Ada",
        "--message",
        "For your review",
        "--layout",
        "flat",
        "--file",
        "final/cover.jpg",
        "--file",
        "final/release notes.txt",
    )
    assert plan["files"] == 2
    assert handoff("list", "--project", project)[0]["id"] == plan["id"]
    assert handoff("list", "--project", "other") == []
    review = handoff("review", plan["id"])
    assert review["sender"] == "Ada" and review["message"] == "For your review"
    assert [row["path"] for row in review["entries"]] == [
        "cover.jpg",
        "release notes.txt",
    ]
    call(
        "handoff", "run", plan["id"], "--approve", "--plan-digest", "invalid", status=1
    )
    assert not any(target.iterdir())
    delivery = handoff(
        "run", plan["id"], "--approve", "--plan-digest", review["plan_digest"]
    )
    assert delivery["status"] == "complete"
    verify = ["verify", delivery["target"], "--checksum", review["checksum"]]
    assert handoff(*verify, recipient=True)["status"] == "verified"
    (Path(delivery["target"]) / "Files" / "cover.jpg").write_bytes(b"bad")
    result = handoff(*verify, recipient=True, status=1)
    assert result["status"] == "attention" and result["changed"] == 1
    call(
        "handoff",
        "verify",
        delivery["target"],
        "--checksum",
        "0" * 64,
        recipient=True,
        status=1,
    )


def test_utf8_list_preserves_exact_paths_and_rejects_stale_selection(command, tmp_path):
    handoff, call, project, scan, target = command
    selected = tmp_path / "selection.txt"
    selected.write_bytes(
        b"\xef\xbb\xbffinal/release notes.txt\r\n\r\nfinal/cover.jpg\n"
    )
    args = [
        "plan",
        project,
        scan,
        target,
        "--title",
        "Selected",
        "--files-from",
        selected,
    ]
    plan = handoff(*args)
    assert [r["path"] for r in plan["entries"]] == [
        "final/cover.jpg",
        "final/release notes.txt",
    ]
    for content in (
        b"",
        b"../draft.txt",
        b"draft.txt\ndraft.txt",
        b" draft.txt",
        b"\xff",
    ):
        selected.write_bytes(content)
        call("handoff", *args, status=1)
    call("scan", project)
    call("handoff", "files", project, scan, status=1)
    assert len(handoff("list")) == 1
    assert not any(target.iterdir())


@pytest.mark.parametrize(
    "args",
    [
        ["plan", "project", "scan", "dest", "--title", "Title"],
        [
            "plan",
            "project",
            "scan",
            "dest",
            "--title",
            "Title",
            "--file",
            "a",
            "--files-from",
            "names.txt",
        ],
        ["run", "id", "--plan-digest", "abc"],
        ["run", "id", "--approve"],
        ["verify", "folder"],
    ],
)
def test_required_inputs(args):
    with pytest.raises(SystemExit) as error:
        main(["project", "handoff", *args])
    assert error.value.code == 2
