"""Compare a received package to a separately supplied Delivery.json checksum.

A match covers the listed files and the exact bytes of Start here.html.
This check never interprets HTML and cannot establish who sent the package.
"""

from __future__ import annotations

from bisect import bisect_left
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

from .handoffs import (
    CHUNK_BYTES,
    FORMAT,
    MAX_FILES,
    MAX_MANIFEST_BYTES,
    delivery_text,
    validate_paths,
)

_DIGEST = re.compile(r"[0-9a-f]{64}")
_MANIFEST = "Delivery.json"
_RECEIPT = "Start here.html"
_MAX_ISSUES = 100
_FIELDS = {
    "format",
    "chunk_bytes",
    "title",
    "sender",
    "message",
    "created",
    "files",
    "receipt",
}
_USE_FDS = os.open in os.supports_dir_fd and os.scandir in os.supports_fd


def _unique(pairs):
    record = dict(pairs)
    if len(pairs) != len(record):
        raise ValueError("Duplicate field in Delivery.json.")
    return record


def _validate(raw):
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if (
            not isinstance(data, dict)
            or data.keys() != _FIELDS
            or data["format"] != FORMAT
            or type(data["chunk_bytes"]) is not int
            or data["chunk_bytes"] != CHUNK_BYTES
            or not data["title"]
            or not isinstance(data["files"], list)
            or not 1 <= len(data["files"]) <= MAX_FILES
        ):
            raise ValueError
        created = data["created"]
        if not isinstance(created, str):
            raise ValueError
        if created.endswith("Z"):  # Python 3.9 and 3.10 require an explicit offset
            created = created[:-1] + "+00:00"
        if datetime.fromisoformat(created).tzinfo is None:
            raise ValueError
        for key, limit in (("title", 120), ("sender", 120), ("message", 2000)):
            if delivery_text(data[key], limit, key == "message") != data[key]:
                raise ValueError
        receipt = data["receipt"]
        if (
            not isinstance(receipt, dict)
            or receipt.keys() != {"size", "sha256"}
            or type(receipt["size"]) is not int
            or not 0 < receipt["size"] < 2**63
            or not _DIGEST.fullmatch(receipt["sha256"])
        ):
            raise ValueError
        for row in data["files"]:
            if not isinstance(row, dict) or row.keys() != {
                "path",
                "size",
                "sha256",
                "chunks",
            }:
                raise ValueError
            size, chunks = row["size"], row["chunks"]
            if (
                type(size) is not int
                or size < 0
                or not _DIGEST.fullmatch(row["sha256"])
                or not isinstance(chunks, list)
                or len(chunks)
                != ((size - 1) // CHUNK_BYTES + 1 if size > CHUNK_BYTES else 0)
                or not all(_DIGEST.fullmatch(digest) for digest in chunks)
            ):
                raise ValueError
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid or unsupported Delivery.json.") from exc
    validate_paths(row["path"] for row in data["files"])
    return data


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


@contextmanager
def _directory(path, parent=None):
    """Pin each directory on POSIX. Windows uses checked paths without junctions."""
    if not _USE_FDS and parent is not None:
        path, parent = parent / path, None
    before = os.lstat(path, dir_fd=parent)
    if _linked(before) or not stat.S_ISDIR(before.st_mode):
        raise OSError("Choose a folder without links.")
    if _USE_FDS:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            yield fd
        finally:
            os.close(fd)
    else:
        yield path
    if _stamp(os.lstat(path, dir_fd=parent)) != _stamp(before):
        raise ValueError(
            "A folder changed during verification. Check the handoff again."
        )


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _reader(parent, name, before):
    if _linked(before) or not stat.S_ISREG(before.st_mode):
        raise OSError("Expected an ordinary file.")
    path, fd = (name, parent) if _USE_FDS else (parent / name, None)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    with os.fdopen(os.open(path, flags, dir_fd=fd), "rb") as reader:
        opened = os.fstat(reader.fileno())
        if _stamp(opened)[:3] != _stamp(before)[:3] or not stat.S_ISREG(opened.st_mode):
            raise OSError("File replaced before reading.")
        yield reader
    if _stamp(os.lstat(path, dir_fd=fd)) != _stamp(before):
        raise OSError("File changed during verification.")


def _check_cancelled(cancelled):
    if cancelled():
        raise InterruptedError("Handoff check cancelled.")


def _difference(parent, name, info, row, cancelled):
    if _linked(info) or not stat.S_ISREG(info.st_mode):
        return "Expected a readable regular file without links."
    if info.st_size != row["size"]:
        return "File size differs."
    digest = hashlib.sha256()
    chunks = row.get("chunks")  # The receipt has only a full-file digest.
    with _reader(parent, name, info) as reader:
        for index in range((row["size"] + CHUNK_BYTES - 1) // CHUNK_BYTES):
            _check_cancelled(cancelled)
            block = reader.read(CHUNK_BYTES)
            if chunks and hashlib.sha256(block).hexdigest() != chunks[index]:
                return f"Content differs in block {index + 1}."
            digest.update(block)
    return "" if digest.hexdigest() == row["sha256"] else "SHA-256 differs."


def _walk(parent, expected, ordered, cancelled, prefix=""):
    """Open only names found locally, never a path taken from the manifest."""
    empty = True
    with os.scandir(parent) as entries:
        for entry in entries:
            empty = False
            _check_cancelled(cancelled)
            path = prefix + unicodedata.normalize("NFC", entry.name)
            if path == _MANIFEST:
                continue
            try:
                # Windows DirEntry.stat does not always expose a file identity.
                info = (
                    entry.stat(follow_symlinks=False)
                    if _USE_FDS
                    else Path(entry.path).lstat()
                )
                if not _linked(info) and stat.S_ISDIR(info.st_mode):
                    if path.count("/") >= 128:
                        yield path, "Unexpected folder beyond the delivery depth limit."
                        continue
                    with _directory(entry.name, parent) as child:
                        yield from _walk(
                            child, expected, ordered, cancelled, path + "/"
                        )
                    if path not in expected:
                        continue
                if path not in expected:
                    yield path, "Not listed in Delivery.json."
                else:
                    reason = _difference(
                        parent, entry.name, info, expected[path], cancelled
                    )
                    yield path, reason
            except InterruptedError:
                raise
            except OSError:
                yield (
                    path,
                    "Could not read safely or the file changed during verification.",
                )

    # A missing file can leave an expected parent empty. Report only unrelated
    # empty folders, counting nonempty additions by their contents above.
    if empty and prefix and prefix[:-1] not in expected:
        index = bisect_left(ordered, prefix)
        if index == len(ordered) or not ordered[index].startswith(prefix):
            yield prefix[:-1], "Unlisted empty folder."


def _inspect(root, data, checksum, cancelled, progress):
    expected = {"Files/" + r["path"]: r for r in data["files"]}
    result = dict(
        kind="handoff-check",
        title=data["title"],
        checksum=checksum,
        files=len(expected),
        bytes=sum(r["size"] for r in expected.values()),
        matched=0,
        missing=0,
        changed=0,
        extra=0,
        issues=[],
        truncated=False,
    )
    expected[_RECEIPT] = data["receipt"]
    seen = set()
    matched = set()

    def issue(path, state, reason):
        result[state] += 1
        if len(result["issues"]) < _MAX_ISSUES:
            result["issues"].append(
                dict(
                    path=path.encode(errors="replace").decode(),
                    state=state,
                    reason=reason,
                )
            )
        else:
            result["truncated"] = True

    for path, reason in _walk(root, expected, sorted(expected), cancelled):
        if path not in expected:
            issue(path, "extra", reason)
        elif path in seen:
            issue(path, "extra", "Duplicate path.")
            if path in matched:
                matched.remove(path)
                issue(path, "changed", "Multiple names normalize to this path.")
        else:
            seen.add(path)
            if reason:
                issue(path, "changed", reason)
            else:
                matched.add(path)
            if path != _RECEIPT:
                progress(len(seen) - (_RECEIPT in seen))

    for path in sorted(expected.keys() - seen):
        issue(path, "missing", "File not found.")
    _check_cancelled(cancelled)
    if len(seen - {_RECEIPT}) < result["files"]:
        progress(result["files"])
    result["matched"] = len(matched - {_RECEIPT})
    result["status"] = "attention" if result["issues"] else "verified"
    return result


def check_handoff(folder, checksum, cancelled=lambda: False, progress=lambda n: None):
    """Validate the exact manifest bytes before looking at any listed payload."""
    if not isinstance(checksum, str) or not _DIGEST.fullmatch(checksum.strip().lower()):
        raise ValueError("Enter the 64-character SHA-256 checksum shared separately.")
    if not str(folder or "").strip():
        raise ValueError("Choose the received handoff folder.")
    checksum = checksum.strip().lower()
    _check_cancelled(cancelled)
    try:
        with _directory(Path(folder).expanduser()) as root:
            info = (
                os.lstat(_MANIFEST, dir_fd=root)
                if _USE_FDS
                else (root / _MANIFEST).lstat()
            )
            if info.st_size > MAX_MANIFEST_BYTES:
                raise ValueError("Delivery.json exceeds 32 MiB.")
            with _reader(root, _MANIFEST, info) as reader:
                raw = reader.read(MAX_MANIFEST_BYTES + 1)
                if (
                    len(raw) != info.st_size
                    or hashlib.sha256(raw).hexdigest() != checksum
                ):
                    raise ValueError(
                        "Delivery.json checksum mismatch. Confirm the checksum with the sender."
                    )
                return _inspect(root, _validate(raw), checksum, cancelled, progress)
    except InterruptedError:
        raise
    except OSError as exc:
        raise ValueError(
            "Choose a readable handoff folder containing Delivery.json without links."
        ) from exc
