"""Independent ZIP receipt checks with hand-built deliveries and the public sample."""

import hashlib
import json
import os
from pathlib import Path
import stat
import zipfile

import pytest

from file_organiser import handoff_check
from file_organiser import handoff_zip_check as check
from file_organiser.handoff_zip_check import check_zip
from file_organiser.handoffs import CHUNK_BYTES, FORMAT


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def package(**files):
    receipt = b"<script>throw 1</script>"
    manifest = dict(
        format=FORMAT,
        title="Final edit",
        sender="Ada",
        message="Review and return",
        created="2026-06-05T11:15:30Z",
        chunk_bytes=CHUNK_BYTES,
        files=[
            dict(
                path=path,
                size=len(content),
                sha256=sha(content),
                chunks=(
                    [
                        sha(content[n : n + CHUNK_BYTES])
                        for n in range(0, len(content), CHUNK_BYTES)
                    ]
                    if len(content) > CHUNK_BYTES
                    else []
                ),
            )
            for path, content in files.items()
        ],
        receipt=dict(size=len(receipt), sha256=sha(receipt)),
    )
    return {
        **{"Files/" + path: content for path, content in files.items()},
        "Start here.html": receipt,
        "Delivery.json": json.dumps(manifest).encode() + b"\n",
    }


def write(path, entries, prefix="", method=zipfile.ZIP_STORED):
    with zipfile.ZipFile(path, "w", compression=method) as output:
        for name, content in entries.items():
            output.writestr(prefix + name if isinstance(name, str) else name, content)
    return sha(entries["Delivery.json"])


def test_public_sample_and_archive_checksum():
    docs = Path(__file__).resolve().parents[1] / "docs"
    path = docs / "File-Organiser-Press-Kit.zip"
    checksum = (docs / "press-kit.sha256").read_text().strip()
    result = check_zip(path, checksum)
    assert result["matched"] == 3 and result["status"] == "verified"
    assert result["archive_sha256"] == sha(path.read_bytes())
    with pytest.raises(ValueError, match="checksum mismatch"):
        check_zip(path, result["archive_sha256"])


@pytest.mark.parametrize("use_fds", sorted({False, handoff_check._USE_FDS}))
@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("root", ["", "Handoff-123/"])
def test_exact_manifest_bytes_no_extraction(
    tmp_path, monkeypatch, use_fds, method, root
):
    monkeypatch.setattr(handoff_check, "_USE_FDS", use_fds)
    path = tmp_path / "transfer.zip"
    entries = package(
        **{"Film/Café.mov": b"content", "blank": b"", "Delivery.json": b"allowed"}
    )
    checksum = write(path, entries, root, method)
    stamp = path.stat().st_mtime_ns
    progress = []
    result = check_zip(path, " " + checksum.upper() + "\n", progress=progress.append)
    assert result == dict(
        kind="handoff-check",
        container="zip",
        title="Final edit",
        checksum=checksum,
        files=3,
        matched=3,
        bytes=14,
        archive_bytes=path.stat().st_size,
        archive_sha256=sha(path.read_bytes()),
        missing=0,
        changed=0,
        extra=0,
        issues=[],
        truncated=False,
        status="verified",
    )
    assert progress == [1, 2, 3] and list(tmp_path.iterdir()) == [path]
    assert path.stat().st_mtime_ns == stamp


def test_count_payload_and_receipt_differences(tmp_path):
    path = tmp_path / "delivery.zip"
    entries = package(a=b"x", b=b"b", c=b"", d=b"exact")
    entries["Files/a"] = b"X"
    entries["Files/b"] = b"too long"
    entries["Files/e"] = b"new"
    entries["Files/"] = b""
    entries[""] = b""
    entries["unlisted/"] = b""
    entries["Start here.html"] = entries["Start here.html"].replace(b"1", b"2")
    del entries["Files/c"]
    result = check_zip(path, write(path, entries, "Preview/"))
    assert result["status"] == "attention" and result["matched"] == 1
    assert (result["changed"], result["missing"], result["extra"]) == (3, 1, 2)
    assert {e["path"]: e["state"] for e in result["issues"]} == {
        "Files/a": "changed",
        "Files/b": "changed",
        "Files/c": "missing",
        "Files/e": "extra",
        "Start here.html": "changed",
        "unlisted/": "extra",
    }
    assert result["archive_sha256"] == sha(path.read_bytes())


def test_large_content_chunk_hashes_zip64_and_deflate(tmp_path, monkeypatch):
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 2048)
    path = tmp_path / "delivery.zip"
    entries = package(large=b"a" * CHUNK_BYTES + b"x", small=b"Y")

    def run():
        return check_zip(path, write(path, entries, method=zipfile.ZIP_DEFLATED))

    assert run()["matched"] == 2
    original = json.loads(entries["Delivery.json"])
    original["files"][0]["chunks"][1] = sha(b"b")
    entries["Delivery.json"] = json.dumps(original).encode()
    assert "block 2" in run()["issues"][0]["reason"]
    original["files"][0]["chunks"][1] = sha(b"x")
    original["files"][0]["sha256"] = sha(b"different")
    entries["Delivery.json"] = json.dumps(original).encode()
    assert run()["issues"][0]["reason"] == "SHA-256 differs."


def test_limit_issue_rows_and_cancel_after_last_file(tmp_path):
    entries = package(a=b"one")
    path = tmp_path / "delivery.zip"
    entries.update({f"new-{i}": b"x" for i in range(120)})
    checksum = write(path, entries)
    result = check_zip(path, checksum)
    assert (
        result["truncated"] and len(result["issues"]) == 100 and result["extra"] == 120
    )
    progress = []
    with pytest.raises(InterruptedError):
        check_zip(
            path, checksum, cancelled=lambda: bool(progress), progress=progress.append
        )
    with pytest.raises(InterruptedError):
        check_zip(path, checksum, cancelled=lambda: True)


def test_manifest_must_be_trusted_before_reading_payloads(tmp_path, monkeypatch):
    path = tmp_path / "delivery.zip"
    entries = package(a=b"one")
    checksum = write(path, entries)
    for value in ["", None, "f" * 63, "g" * 64]:
        with pytest.raises(ValueError, match="64-character"):
            check_zip(path, value)
    monkeypatch.setattr(
        check, "_difference", lambda *args: pytest.fail("Untrusted payload was read")
    )
    entries["Delivery.json"] += b" "
    write(path, entries)
    with pytest.raises(ValueError, match="checksum mismatch"):
        check_zip(path, checksum)
    entries["Delivery.json"] = b'{"title":"duplicate",' + entries["Delivery.json"][1:]
    with pytest.raises(ValueError, match="Duplicate|Invalid"):
        check_zip(path, write(path, entries))


@pytest.mark.parametrize(
    "name",
    [
        "Files/../escape",
        "Files/aux.txt",
        "Files/./a",
        "Files/.secret",
        "Files/a/second",
        "Files/A",
        "Files/sub\\name",
        "Files/x:y",
        "Files//x",
        "/tmp/extra",
        "files/x",
        "Files",
        "Files/\u202ehidden",
        "Files/Cafe\u0301",
        "Start HERE.HTML",
        "Files/a/",
    ],
)
def test_reject_nonportable_and_aliased_paths(tmp_path, name):
    entries = package(a=b"one")
    # Avoid ZipInfo rewriting backslashes to forward slashes on Windows.
    entries[name.replace("\\", "^")] = b""
    path = tmp_path / "received.zip"
    checksum = write(path, entries)
    if "\\" in name:
        path.write_bytes(path.read_bytes().replace(b"sub^name", b"sub\\name"))
    with pytest.raises(ValueError):
        check_zip(path, checksum)


@pytest.mark.parametrize("mode", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFDIR])
def test_special_entries_are_blocked(tmp_path, mode):
    entries = package(a=b"one")
    extra = zipfile.ZipInfo("unexpected")
    extra.create_system = 3
    extra.external_attr = (mode | 0o755) << 16
    entries[extra] = b"elsewhere"
    path = tmp_path / "delivery.zip"
    with pytest.raises(ValueError, match="links or special"):
        check_zip(path, write(path, entries))


def test_archive_links_and_missing_paths_rejected(tmp_path):
    path = tmp_path / "delivery.zip"
    checksum = write(path, package(a=b"one"))
    with pytest.raises(ValueError):
        check_zip(tmp_path, checksum)
    with pytest.raises(ValueError):
        check_zip(tmp_path / "absent.zip", checksum)
    os.link(path, tmp_path / "hardlink")
    with pytest.raises(ValueError, match="without links"):
        check_zip(path, checksum)
    (tmp_path / "hardlink").unlink()
    try:
        (tmp_path / "linked").symlink_to(path)
    except OSError:
        pytest.skip("No symlink support")
    with pytest.raises(ValueError, match="without links"):
        check_zip(tmp_path / "linked", checksum)


@pytest.mark.skipif(os.name == "nt", reason="Windows can prevent renaming open files.")
def test_reject_replacement_mid_check(tmp_path):
    path = tmp_path / "delivery.zip"
    checksum = write(path, package(a=b"one"))

    def swap(_):
        path.rename(tmp_path / "old")
        path.write_bytes((tmp_path / "old").read_bytes())

    with pytest.raises(ValueError):
        check_zip(path, checksum, progress=swap)


def test_duplicate_and_multiple_roots(tmp_path):
    path = tmp_path / "test.zip"
    checksum = write(path, package(a=b"one"), "Single/")
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("second/extra", b"")
    with pytest.raises(ValueError, match="one delivery"):
        check_zip(path, checksum)
    checksum = write(path, package(a=b"one"))
    with zipfile.ZipFile(path, "a") as archive, pytest.warns(UserWarning):
        archive.writestr("Files/a", b"one")
    with pytest.raises(ValueError, match="Duplicate"):
        check_zip(path, checksum)


def test_malformed_archives_and_contradictory_headers(tmp_path):
    path = tmp_path / "received.zip"
    checksum = write(path, package(a=b"payload"))
    zip_bytes = path.read_bytes()
    for bad in (
        b"",
        b"not a zip",
        zip_bytes[:-4],
        zip_bytes + b"junk",
        b"extra" + zip_bytes,
        zip_bytes.replace(b"Files/a", b"Files/b", 1),
        zip_bytes.replace(b"payload", b"corrupt", 1),
        zip_bytes[:6] + b"\x01\x00" + zip_bytes[8:],
    ):
        path.write_bytes(bad)
        with pytest.raises(ValueError):
            check_zip(path, checksum)


def test_unsupported_zip_variants_and_limits(tmp_path, monkeypatch):
    path = tmp_path / "received.zip"
    entries = package(a=b"payload")
    checksum = write(path, entries)
    with zipfile.ZipFile(path, "a") as archive:
        archive.comment = b"private"
    with pytest.raises(ValueError):
        check_zip(path, checksum)
    with pytest.raises(ValueError, match="unencrypted"):
        check_zip(path, write(path, entries, method=zipfile.ZIP_BZIP2))
    checksum = write(path, entries)
    for field in (
        "_MAX_ENTRIES",
        "_MAX_DIRECTORY",
        "MAX_MANIFEST_BYTES",
        "_MAX_RECEIPT",
    ):
        with monkeypatch.context() as local:
            local.setattr(check, field, 1)
            with pytest.raises(ValueError):
                check_zip(path, checksum)


def test_deflate_output_limit(tmp_path):
    path = tmp_path / "received.zip"
    entries = package(a=b"a" * (16 * 1024**2 + 1))
    with pytest.raises(ValueError, match="expands"):
        check_zip(path, write(path, entries, method=zipfile.ZIP_DEFLATED))


def test_deflated_explicit_directories_do_not_count_as_extra_files(tmp_path):
    path = tmp_path / "delivery.zip"
    entries = package(**{"Project/report": b"gone"})
    del entries["Files/Project/report"]
    entries.update({"": b"", "Files/": b"", "Files/Project/": b""})
    code = write(path, entries, "Handoff/", zipfile.ZIP_DEFLATED)
    result = check_zip(path, code)
    assert result["missing"] == 1 and result["extra"] == 0
    assert result["issues"][0]["path"] == "Files/Project/report"


def test_compressed_and_stored_reads_are_bounded(tmp_path, monkeypatch):
    path = tmp_path / "delivery.zip"
    entries = package(**{"Media/clip": os.urandom(3 * check._IO + 1024)})
    sizes = []
    original = check._read

    def read(reader, n):
        sizes.append(n)
        return original(reader, n)

    monkeypatch.setattr(check, "_read", read)
    for method in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
        checksum = write(path, entries, method=method)
        assert check_zip(path, checksum)["matched"] == 1
    assert max(sizes) <= check._IO and sizes.count(check._IO) >= 6
