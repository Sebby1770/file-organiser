"""Independent receipt verification from exact bytes, without a project database."""

import hashlib
import json
import os
import unicodedata

import pytest

from file_organiser import handoff_check as verifier
from file_organiser.handoff_check import check_handoff

BLOCK = 8 * 1024 * 1024


def sha(data):
    return hashlib.sha256(data).hexdigest()


def record(path, content=b""):
    chunks = (
        [sha(content[i : i + BLOCK]) for i in range(0, len(content), BLOCK)]
        if len(content) > BLOCK
        else []
    )
    return dict(path=path, size=len(content), sha256=sha(content), chunks=chunks)


def make_package(folder, **payload):
    files = []
    for path, content in payload.items():
        dest = folder / "Files" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        files.append(record(unicodedata.normalize("NFC", path), content))
    receipt = b"\x00\xff<script>throw 1</script>"
    (folder / "Start here.html").write_bytes(receipt)
    return dict(
        format="file-organiser-handoff-v1",
        title="Stills",
        message="Hello\nWorld",
        sender="Ada",
        created="2026-02-03T14:15:16Z",
        chunk_bytes=BLOCK,
        files=files,
        receipt={"size": len(receipt), "sha256": sha(receipt)},
    )


def write(folder, data):
    raw = (
        data
        if isinstance(data, bytes)
        else json.dumps(data, ensure_ascii=False).encode() + b"\n"
    )
    (folder / "Delivery.json").write_bytes(raw)
    return sha(raw)


@pytest.mark.parametrize("use_fds", sorted({False, verifier._USE_FDS}))
def test_verify_raw_bytes_without_project_or_receipt_execution(
    tmp_path, monkeypatch, use_fds
):
    monkeypatch.setattr(verifier, "_USE_FDS", use_fds)
    data = make_package(
        tmp_path, **{"photos/Cafe\u0301.txt": b"Caf\xc3\xa9", "empty": b""}
    )
    checksum = write(tmp_path, data)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    progress = []
    assert check_handoff(
        tmp_path, " " + checksum.upper() + "\n", progress=progress.append
    ) == dict(
        kind="handoff-check",
        status="verified",
        checksum=checksum,
        title="Stills",
        files=2,
        bytes=5,
        matched=2,
        missing=0,
        changed=0,
        extra=0,
        issues=[],
        truncated=False,
    )
    assert progress == [1, 2]
    assert before == {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}


def test_count_differences_and_root_extras(tmp_path):
    checksum = write(tmp_path, make_package(tmp_path, a=b"a", b=b"b", c=b"c", d=b"d"))
    (tmp_path / "Files" / "a").write_bytes(b"A")
    (tmp_path / "Files" / "b").unlink()
    (tmp_path / "Files" / "c").write_bytes(b"cc")
    (tmp_path / "Files" / "unlisted").write_bytes(b"")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / ".hidden").write_bytes(b"")
    (tmp_path / "Start here.html").unlink()
    result = check_handoff(tmp_path, checksum)
    assert result["status"] == "attention"
    assert [result[k] for k in ("matched", "missing", "changed", "extra")] == [
        1,
        2,
        2,
        2,
    ]
    assert {i["path"]: i["state"] for i in result["issues"]} == {
        "Files/a": "changed",
        "Files/b": "missing",
        "Files/c": "changed",
        "Start here.html": "missing",
        "Files/unlisted": "extra",
        "other/.hidden": "extra",
    }


def test_checksum_verified_before_json_or_payload(tmp_path):
    checksum = write(tmp_path, b"{} malformed")
    for bad in (None, "", "0" * 63, "g" * 64):
        with pytest.raises(ValueError, match="64-character"):
            check_handoff(tmp_path, bad)
    with pytest.raises(ValueError, match="checksum mismatch"):
        check_handoff(tmp_path, "0" * 64)
    with pytest.raises(ValueError, match="Invalid"):
        check_handoff(tmp_path, checksum)


def test_exact_bytes_duplicate_keys_and_manifest_limit(tmp_path, monkeypatch):
    checksum = write(tmp_path, make_package(tmp_path, a=b"x"))
    raw = (tmp_path / "Delivery.json").read_bytes()
    write(tmp_path, raw + b" ")
    with pytest.raises(ValueError, match="checksum mismatch"):
        check_handoff(tmp_path, checksum)
    duplicate = write(tmp_path, b'{"title":"shadow",' + raw[1:])
    with pytest.raises(ValueError, match="Invalid"):
        check_handoff(tmp_path, duplicate)
    monkeypatch.setattr(verifier, "MAX_MANIFEST_BYTES", len(raw))
    with pytest.raises(ValueError, match="32 MiB"):
        check_handoff(tmp_path, duplicate)


@pytest.mark.parametrize(
    "bad",
    [
        {"title": " "},
        {"message": "\x1b"},
        {"created": "?"},
        {"chunk_bytes": -1},
        {"sender": 1},
        {"receipt": None},
        {"receipt": {"size": True, "sha256": sha(b"X")}},
        {"receipt": {"size": 1, "sha256": "xyz"}},
        {"receipt": {"size": 1, "sha256": sha(b"X"), "chunks": []}},
        {"files": []},
        {"files": [record("a")] * 5001},
        {"files": [dict(record("a"), size=True)]},
        {"files": [dict(record("a"), sha256="z" * 64)]},
        {"files": [dict(record("a"), chunks=[sha(b"")])]},
        {"files": [record("a"), record("a")]},
        {"files": [record("A"), record("a/b")]},
        {"files": [record("b/../x")]},
        {"files": [record("a\\b")]},
        {"files": [record("Aux.txt")]},
        {"files": [record("/path")]},
        {"files": [record("x/\u202ename")]},
    ],
)
def test_invalid_manifest_rejected_even_with_matching_checksum(tmp_path, bad):
    data = make_package(tmp_path, a=b"")
    data.update(bad)
    with pytest.raises(ValueError):
        check_handoff(tmp_path, write(tmp_path, data))


def test_large_payload_checks_both_chunk_and_full_digest(tmp_path):
    data = make_package(tmp_path, large=b"A" * BLOCK + b"Z")
    assert check_handoff(tmp_path, write(tmp_path, data))["status"] == "verified"
    row = data["files"][0]
    row["chunks"][1] = sha(b"X")
    assert (
        "block 2"
        in check_handoff(tmp_path, write(tmp_path, data))["issues"][0]["reason"]
    )
    row["chunks"][1] = sha(b"Z")
    row["sha256"] = sha(b"bad")
    assert check_handoff(tmp_path, write(tmp_path, data))["changed"] == 1


def test_extra_files_limit_and_cancellation(tmp_path):
    checksum = write(tmp_path, make_package(tmp_path, a=b"x"))
    for n in range(105):
        (tmp_path / str(n)).touch()
    result = check_handoff(tmp_path, checksum)
    assert (
        result["truncated"] and len(result["issues"]) == 100 and result["extra"] == 105
    )
    progress = []
    with pytest.raises(InterruptedError):
        check_handoff(
            tmp_path,
            checksum,
            cancelled=lambda: bool(progress),
            progress=progress.append,
        )


def test_reject_links_without_descending(tmp_path):
    folder = tmp_path / "handoff"
    checksum = write(folder, make_package(folder, **{"a": b"same", "sub/b": b"x"}))
    (folder / "Files" / "a").rename(tmp_path / "a")
    (folder / "Files" / "sub").rename(tmp_path / "sub")
    (tmp_path / "sub" / "outside").touch()
    try:
        (folder / "Files" / "a").symlink_to(tmp_path / "a")
        (folder / "Files" / "sub").symlink_to(
            tmp_path / "sub", target_is_directory=True
        )
        (tmp_path / "alias").symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks unavailable")
    result = check_handoff(folder, checksum)
    assert not result["matched"]
    assert {i["path"] for i in result["issues"]} == {
        "Files/a",
        "Files/sub",
        "Files/sub/b",
    }
    with pytest.raises(ValueError):
        check_handoff(tmp_path / "alias", checksum)
    (folder / "Delivery.json").rename(tmp_path / "manifest")
    (folder / "Delivery.json").symlink_to(tmp_path / "manifest")
    with pytest.raises(ValueError):
        check_handoff(folder, checksum)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires FIFO support")
def test_no_special_files(tmp_path):
    checksum = write(tmp_path, make_package(tmp_path, a=b""))
    (tmp_path / "Files" / "a").unlink()
    os.mkfifo(tmp_path / "Files" / "a")
    assert check_handoff(tmp_path, checksum)["changed"] == 1


@pytest.mark.skipif(
    os.name == "nt", reason="Windows may prevent renaming an open directory"
)
def test_directory_replaced_mid_verification(tmp_path):
    checksum = write(tmp_path, make_package(tmp_path, **{"sub/file": b"Original"}))
    folder = tmp_path / "Files" / "sub"

    def swap(_):
        folder.rename(tmp_path / "former")
        folder.mkdir()
        (folder / "file").write_bytes(b"Replacement")

    with pytest.raises(ValueError, match="folder changed"):
        check_handoff(tmp_path, checksum, progress=swap)


def test_discover_duplicate_normalized_paths(tmp_path):
    checksum = write(tmp_path, make_package(tmp_path, **{"Café": b"1"}))
    other = tmp_path / "Files" / "Cafe\u0301"
    if other.exists():
        pytest.skip("Filesystem normalizes names")
    other.write_bytes(b"1")
    result = check_handoff(tmp_path, checksum)
    assert result["status"] == "attention"
    assert result["matched"] == 0 and result["extra"] == result["changed"] == 1


def test_receipt_digest_required_even_when_payload_matches(tmp_path):
    data = make_package(tmp_path, a=b"original")
    checksum = write(tmp_path, data)
    receipt = tmp_path / "Start here.html"
    receipt.write_bytes(receipt.read_bytes().replace(b"throw 1", b"throw 2"))
    result = check_handoff(tmp_path, checksum)
    assert result["status"] == "attention"
    assert result["matched"] == 1 and result["changed"] == 1
    assert result["issues"][0]["path"] == "Start here.html"
    del data["receipt"]
    with pytest.raises(ValueError):
        check_handoff(tmp_path, write(tmp_path, data))


def test_distinguish_unexpected_empty_folders_and_missing_content(tmp_path):
    checksum = write(tmp_path, make_package(tmp_path, **{"sub/file": b"one"}))
    (tmp_path / "Files" / "sub" / "file").unlink()
    (tmp_path / "empty").mkdir()
    result = check_handoff(tmp_path, checksum)
    assert {issue["path"]: issue["state"] for issue in result["issues"]} == {
        "Files/sub/file": "missing",
        "empty": "extra",
    }
