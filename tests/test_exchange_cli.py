"""Public commands for sealed ZIP deliveries and client responses."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from file_organiser.cli import main
from file_organiser.handoff_reviews import MAX_REVIEW_BYTES, REVIEW_FORMAT
from file_organiser.handoffs import HandoffService
from file_organiser.projects import ProjectStore


@pytest.fixture
def exchange(tmp_path, capsys):
    source = tmp_path / "source"
    (source / "masters").mkdir(parents=True)
    (source / "masters" / "print.jpg").write_bytes(b"image")
    (source / "credits.txt").write_bytes(b"credits")
    destination = tmp_path / "out"
    destination.mkdir()
    store = ProjectStore(tmp_path / "library")
    sender = HandoffService(store)
    project = store.register(source)["id"]
    scan = store.scan(project)["id"]
    plan = sender.prepare(
        project,
        scan,
        destination,
        ["masters/print.jpg", "credits.txt"],
        "Festival",
        layout="flat",
    )
    sender.run(plan["id"], plan["plan_digest"], approve=True)

    def invoke(*args, recipient=False, code=0, output=True):
        state = tmp_path / "new-state" if recipient else store.directory
        status = main(["project", "--data-dir", str(state), "handoff", *map(str, args)])
        result = capsys.readouterr()
        assert status == code, result
        if recipient:
            assert not state.exists()
        if output:
            return json.loads(result.out)
        assert "Unexpected error" not in result.out
        return result.out

    return invoke, plan, store


def test_verified_zip_roundtrip_without_recipient_database_or_extraction(
    exchange, tmp_path
):
    call, plan, _ = exchange
    key = plan["id"]
    call("zip", key, "--checksum", plan["plan_digest"], code=1, output=False)
    assert not list(Path(plan["destination"]).glob("*.zip"))
    args = ["zip", key, "--checksum", plan["checksum"]]
    result = call(*args)
    assert result["status"] == "complete" and not result["reused"]
    assert call(*args)["reused"]
    received = tmp_path / "received"
    received.mkdir()
    path = Path(result["path"]).rename(received / "unlabelled")
    verified = call("verify", path, "--checksum", plan["checksum"], recipient=True)
    assert verified["container"] == "zip" and verified["matched"] == 2
    assert (
        verified["archive_sha256"]
        == result["archive_sha256"]
        == hashlib.sha256(path.read_bytes()).hexdigest()
    )
    call(
        "verify",
        path,
        "--checksum",
        result["archive_sha256"],
        recipient=True,
        code=1,
        output=False,
    )
    with ZipFile(path, "a") as archive:
        archive.writestr(Path(plan["target"]).name + "/unexpected.txt", b"extra")
    attention = call(
        "verify", path, "--checksum", plan["checksum"], recipient=True, code=1
    )
    assert attention["status"] == "attention" and attention["extra"] == 1
    assert list(received.iterdir()) == [path]


def test_feedback_requires_exact_bytes_and_changes_use_latest_inventory(
    exchange, tmp_path
):
    call, plan, store = exchange
    key = plan["id"]
    file = tmp_path / "client reply.json"
    data = dict(
        format=REVIEW_FORMAT,
        token=plan["review_token"],
        checked=False,
        reviewer="Cam",
        message="Almost there",
        items=[dict(index=1, decision="changes", note="Warmer")],
    )
    raw = json.dumps(data).encode() + b"\n"
    file.write_bytes(raw)
    preview = call("feedback", file)
    digest = preview["id"]
    assert digest == hashlib.sha256(raw).hexdigest() and not preview["saved"]
    assert preview["run"] == key and preview["changes"] == 1 and preview["pending"] == 1
    call("feedback", file, "--run", "unrelated", "--save", digest, code=1, output=False)
    file.write_bytes(raw.rstrip())
    call("feedback", file, "--save", digest, code=1, output=False)
    assert call("responses", key) == []
    file.write_bytes(raw)
    saved = call("feedback", file, "--run", key, "--save", digest)
    assert saved["saved"]
    assert call("feedback", file, "--save", digest) == saved
    assert call("responses", key, "--review", digest) == saved
    summaries = call("responses", key)
    assert len(summaries) == 1 and summaries[0]["reviewer"] == "Cam"
    assert "items" not in summaries[0] and "message" not in summaries[0]
    assert "--review" in call("responses", key, "--changes", code=1, output=False)
    (Path(plan["source"]) / "masters" / "print.jpg").write_bytes(b"updated")
    latest = store.scan(plan["project"])
    choices = call("responses", key, "--review", digest, "--changes")
    assert choices["scan"] == latest["id"]
    assert [(r["path"], r["size"]) for r in choices["rows"]] == [
        ("masters/print.jpg", 7)
    ]
    assert len(call("list")) == 1


def test_feedback_rejects_oversize_unreadable_and_linked_inputs(exchange, tmp_path):
    call, plan, _ = exchange
    file = tmp_path / "feedback.json"
    for raw in (b"", b"}", b" " * (MAX_REVIEW_BYTES + 1)):
        file.write_bytes(raw)
        call("feedback", file, code=1, output=False)
    call("feedback", tmp_path, code=1, output=False)
    link = tmp_path / "shortcut.json"
    try:
        link.symlink_to(file)
    except OSError:
        return
    file.write_bytes(
        json.dumps(
            dict(
                format=REVIEW_FORMAT,
                token=plan["review_token"],
                reviewer="A",
                checked=False,
                items=[dict(index=0, decision="approved", note="")],
                message="",
            )
        ).encode()
    )
    assert not call("feedback", file)["saved"]
    call("feedback", link, code=1, output=False)


@pytest.mark.parametrize("args", [["zip", "id"], ["feedback"], ["responses"]])
def test_required_exchange_arguments(args):
    with pytest.raises(SystemExit) as error:
        main(["project", "handoff", *args])
    assert error.value.code == 2
