"""Client replies are untrusted data. Only local approved plans can supply paths."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from file_organiser.handoff_reviews import (
    MAX_REVIEW_BYTES,
    REVIEW_FORMAT,
    change_choices,
    preview_review,
    review_detail,
    review_token,
    reviews,
    save_review,
)
from file_organiser.handoffs import HandoffService
from file_organiser.projects import ProjectStore


def encode(data):
    return json.dumps(data, ensure_ascii=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def decision(index, state="changes", note=""):
    return dict(index=index, decision=state, note=note)


def reply(token="a" * 64, **fields):
    base = dict(
        format=REVIEW_FORMAT,
        reviewer="Zoë",
        token=token,
        checked=True,
        message="Thanks!\r\nOne more pass.",
        items=[decision(1, "approved"), decision(0, note="Add the year.")],
    )
    return encode({**base, **fields})


@pytest.fixture
def delivered(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "out"
    destination.mkdir()
    paths = ["Exports/cover.jpg", "Film/cut.mov", "private/invoice.pdf", "poster.pdf"]
    for name in paths:
        path = source / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(name.encode())
    store = ProjectStore(tmp_path / "library")
    sender = HandoffService(store)
    project = store.register(source)["id"]
    scan = store.scan(project)["id"]
    plan = sender.prepare(
        project, scan, destination, paths, "Śródmieście", layout="flat"
    )
    return store, sender.run(plan["id"], plan["plan_digest"], approve=True)


def test_token_binds_exact_inventory_and_public_fields_only(delivered):
    _, plan = delivered
    root = Path(plan["target"])
    manifest = json.loads((root / "Delivery.json").read_bytes())
    token = review_token(manifest)
    assert token == plan["review_token"]
    assert token in (root / "Start here.html").read_text(encoding="utf-8")
    del manifest["receipt"]
    canonical = json.dumps(
        manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    assert digest(canonical.encode()) == token
    manifest["source"] = "/private"
    manifest["files"][0]["source"] = "confidential"
    assert review_token(manifest) == token
    assert review_token({**manifest, "files": manifest["files"][::-1]}) != token
    for name in ("format", "title", "sender", "message", "created", "chunk_bytes"):
        assert review_token({**manifest, name: "changed"}) != token
    manifest["files"][0]["chunks"].append("b" * 64)
    assert review_token(manifest) != token


def test_preview_then_save_offline_reopen_and_repeat(delivered, tmp_path):
    store, plan = delivered
    Path(plan["source"]).rename(tmp_path / "offline")
    Path(plan["target"]).rename(tmp_path / "sent")
    key = plan["id"]
    raw = reply(plan["review_token"])
    preview = preview_review(store, raw)
    assert preview == {
        "kind": "handoff-review",
        "id": digest(raw),
        "run": key,
        "title": "Śródmieście",
        "files": 4,
        "reviewer": "Zoë",
        "checked": True,
        "message": "Thanks!\nOne more pass.",
        "approved": 1,
        "changes": 1,
        "pending": 2,
        "saved": False,
        "items": [
            dict(
                decision(0, note="Add the year."),
                path="cover.jpg",
                source="Exports/cover.jpg",
            ),
            dict(decision(1, "approved"), path="cut.mov", source="Film/cut.mov"),
        ],
    }
    assert reviews(store, key) == []
    with pytest.raises(ValueError, match="Preview"):
        save_review(store, raw + b" ", preview["id"], key)
    assert reviews(store, key) == []
    saved = save_review(store, raw, preview["id"], key)
    assert saved == {**preview, "saved": True, "created": saved["created"]}
    reopened = ProjectStore(store.directory)
    assert review_detail(reopened, key, saved["id"]) == saved
    assert save_review(reopened, raw, preview["id"]) == saved
    assert preview_review(reopened, raw, key) == saved
    second = reply(plan["review_token"], reviewer="Alex", checked=False)
    saved2 = save_review(store, second, digest(second))
    history = reviews(reopened, key)
    assert [r["id"] for r in history] == [saved2["id"], saved["id"]]
    assert history[0]["checked"] is False
    assert set(history[0]) == {
        "id",
        "created",
        "reviewer",
        "checked",
        "approved",
        "changes",
        "pending",
    }
    assert b"Exports/" not in raw


def test_revision_uses_latest_decided_paths_and_preserves_warnings(delivered):
    store, plan = delivered
    key = plan["id"]
    root = Path(plan["source"])
    (root / "Exports/cover.jpg").write_bytes(b"updated")
    (root / "cover.jpg").write_bytes(b"wrong")
    (root / "poster.pdf").unlink()
    scan = store.scan(plan["project"])["id"]
    raw = reply(plan["review_token"], items=[decision(0), decision(2), decision(3)])
    saved = save_review(store, raw, digest(raw), key)
    result = change_choices(store, key, saved["id"])
    assert result["scan"] == scan
    assert [(r["path"], r["size"]) for r in result["rows"]] == [
        ("Exports/cover.jpg", 7)
    ]
    assert {r["path"] for r in result["skipped"]} == {
        "private/invoice.pdf",
        "poster.pdf",
    }
    no_changes = reply(plan["review_token"], items=[decision(0, "approved")])
    approved = save_review(store, no_changes, digest(no_changes))
    empty = change_choices(store, key, approved["id"])
    assert not empty["rows"] and not empty["skipped"]
    assert len(HandoffService(store).history()) == 1


def test_match_only_completed_exact_handoff_and_enforce_local_bounds(
    delivered, tmp_path
):
    store, plan = delivered
    key = plan["id"]
    raw = reply(plan["review_token"])
    wrong = ProjectStore(tmp_path / "empty")
    next_plan = HandoffService(store).prepare(
        plan["project"], plan["scan"], plan["destination"], ["Film/cut.mov"], "Next"
    )
    with pytest.raises(ValueError, match="completed"):
        preview_review(wrong, raw)
    with pytest.raises(ValueError, match="completed"):
        preview_review(store, reply(next_plan["review_token"]), next_plan["id"])
    with pytest.raises(ValueError, match="outside"):
        preview_review(store, reply(plan["review_token"], items=[decision(4)]))
    with pytest.raises(ValueError, match="completed"):
        save_review(store, raw, digest(raw), next_plan["id"])
    saved = save_review(store, raw, digest(raw), key)
    with pytest.raises(ValueError, match="not found"):
        review_detail(store, next_plan["id"], saved["id"])
    with pytest.raises(ValueError):
        change_choices(store, key, "0" * 64)
    # A corrupt lookup record can't redirect a valid reply to an unrelated plan.
    store.execute("UPDATE handoffs SET review_token=? WHERE id=?", ("b" * 64, key))
    with pytest.raises(ValueError, match="does not match"):
        preview_review(store, reply("b" * 64))


def test_concurrent_import_retains_first_record_and_detects_tampering(delivered):
    store, plan = delivered
    raw = reply(plan["review_token"])
    key = plan["id"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(
            pool.map(lambda _: save_review(store, raw, digest(raw)), range(3))
        )
    assert all(r == results[0] for r in results)
    assert len(reviews(store, key)) == 1
    store.execute("UPDATE handoff_reviews SET payload=?", (raw + b" ",))
    with pytest.raises(ValueError, match="integrity"):
        review_detail(store, key, digest(raw))
    with pytest.raises(ValueError, match="integrity"):
        save_review(store, raw, digest(raw))


def test_feedback_size_is_exact_and_in_bytes(delivered):
    store, plan = delivered
    original = reply(plan["review_token"])
    raw = original.ljust(MAX_REVIEW_BYTES, b" ")
    assert preview_review(store, raw)["id"] == digest(raw)
    with pytest.raises(ValueError, match="1 MiB"):
        preview_review(store, raw + b" ")


@pytest.mark.parametrize(
    "invalid",
    [
        b"",
        b"\xff",
        b"[]",
        b"{}",
        b"[" * 3000 + b"]" * 3000,
        reply()[:-1] + b',"items":[]}',
        reply().replace(b'"index": 0', b'"index": 1, "index": 0'),
        reply().replace(b'"index": 0', b'"index": NaN'),
        reply().replace(b'"index": 0', b'"index": ' + b"9" * 10000),
        reply().replace(b"Add the year.", b"\\ud800"),
        reply(path="leak"),
        reply(checked=1),
        reply(token="a" * 63),
        reply(token="B" * 64),
        reply(reviewer=" \n"),
        reply(reviewer="a" * 101),
        reply(reviewer="Bad\nname"),
        reply(message="a" * 2001),
        reply(message="unsafe\u202e"),
        reply(items=[]),
        reply(items=[decision(0), decision(0)]),
        reply(items=[decision(-1)]),
        reply(items=[decision(True)]),
        reply(items=[decision(1.0)]),
        reply(items=[decision(0, "pending")]),
        reply(items=[decision(0, note="a" * 501)]),
        reply(items=[decision(0, note="bad\x01")]),
        reply(items=[dict(decision(0), source="../one")]),
        reply(items=[{"index": 0, "decision": "approved"}]),
        reply(items=[decision(i) for i in range(5001)]),
    ],
    ids=lambda value: f"json-{digest(value)[:7]}",
)
def test_invalid_feedback_rejected_before_lookup(invalid):
    with pytest.raises(ValueError):
        preview_review(None, invalid)


def test_upgrade_keeps_pre_review_handoffs_without_fabricating_tokens(tmp_path):
    with sqlite3.connect(tmp_path / "projects.sqlite3") as db:
        db.executescript("""
            CREATE TABLE handoffs(id TEXT PRIMARY KEY, project TEXT, created TEXT, status TEXT);
            INSERT INTO handoffs VALUES('old','example','2026-01-01','complete');
        """)
    for _ in range(2):
        store = ProjectStore(tmp_path)
        assert store.query("SELECT id,review_token FROM handoffs") == [
            {"id": "old", "review_token": ""}
        ]
        assert reviews(store, "old") == []


def test_identical_public_manifests_require_explicit_matching_handoff(
    delivered, monkeypatch
):
    from file_organiser import handoffs

    store, original = delivered
    sender = HandoffService(store)
    monkeypatch.setattr(handoffs, "now", lambda: original["created"])
    duplicate = sender.prepare(
        original["project"],
        original["scan"],
        original["destination"],
        [row["source"] for row in original["entries"]],
        original["title"],
        layout=original["layout"],
    )
    sender.run(duplicate["id"], duplicate["plan_digest"], approve=True)
    assert original["review_token"] == duplicate["review_token"]
    raw = reply(original["review_token"])
    with pytest.raises(ValueError, match="Multiple"):
        preview_review(store, raw)
    saved = save_review(store, raw, digest(raw), duplicate["id"])
    assert saved["run"] == duplicate["id"]
    assert not reviews(store, original["id"])
