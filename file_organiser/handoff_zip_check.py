"""Verify a File Organiser delivery ZIP without extracting files.

Only the seekable, single-disk ZIP/ZIP64 profile produced by File Organiser
is accepted. Check both copies of each entry's metadata before trusting sizes.
The checksum supplied separately is always that of Delivery.json.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
import struct
from zipfile import ZIP_DEFLATED, ZIP_STORED
import zlib

from . import handoff_check
from .handoff_check import (
    _DIGEST,
    _MANIFEST,
    _MAX_ISSUES,
    _RECEIPT,
    _check_cancelled,
    _linked,
    _reader,
    _stamp,
    _validate,
)
from .handoffs import (
    CHUNK_BYTES,
    MAX_FILES,
    MAX_MANIFEST_BYTES,
    validate_path,
    validate_paths,
)

# The ZIP records below use little-endian fields from APPNOTE sections 4.3.7
# and 4.3.12–4.3.16. Read bounded metadata rather than loading an untrusted
# central directory into memory. Only ZIP64 size/offset extensions are needed.
_END = struct.Struct("<4s4H2IH")
_LOCATOR = struct.Struct("<4sIQI")
_END64 = struct.Struct("<4sQ2H2I4Q")
_CENTRAL = struct.Struct("<4s6H3I5H2I")
_LOCAL = struct.Struct("<4s5H3I2H")
_MAX_ENTRIES = MAX_FILES * 2 + 4
_MAX_DIRECTORY = 32 * 1024**2
_MAX_RECEIPT = 128 * 1024**2
_IO = 256 * 1024


def _require(ok, message="Invalid or unsupported delivery ZIP."):
    if not ok:
        raise ValueError(message)


def _read(reader, length):
    data = reader.read(length)
    _require(len(data) == length, "Incomplete delivery ZIP.")
    return data


def _directory(reader, size):
    """Validate directory bounds and reject comments, other disks and trailers."""
    end = size - _END.size
    _require(end >= _LOCATOR.size)
    reader.seek(end - _LOCATOR.size)
    locator = _LOCATOR.unpack(_read(reader, _LOCATOR.size))
    tag, disk, start_disk, count, total, length, offset, comment = _END.unpack(
        _read(reader, _END.size)
    )
    _require(
        tag == b"PK\x05\x06" and not (disk or start_disk or comment) and count == total
    )
    if locator[0] == b"PK\x06\x07":
        end -= _END64.size + _LOCATOR.size
        _require(end >= 0 and locator[1:] == (0, end, 1))
        reader.seek(end)
        tag, size64, _, _, disk, start_disk, n, all_n, length64, offset64 = (
            _END64.unpack(_read(reader, _END64.size))
        )
        _require(
            tag == b"PK\x06\x06"
            and size64 == 44
            and not (disk or start_disk)
            and n == all_n
        )
        _require(
            (count, length, offset)
            == (min(n, 65535), min(length64, 0xFFFFFFFF), min(offset64, 0xFFFFFFFF))
        )
        count, length, offset = n, length64, offset64
    _require(offset + length == end)
    _require(
        0 < count <= _MAX_ENTRIES and length <= _MAX_DIRECTORY,
        "Too many entries or too much ZIP metadata.",
    )
    return count, offset, end


def _sizes(extra, *fields):
    """Expand only required ZIP64 fields, in size, packed size, offset order."""
    n = fields.count(0xFFFFFFFF)
    if not n:
        _require(not extra, "Unsupported ZIP metadata.")
        return fields
    _require(
        len(extra) == 4 + 8 * n and extra[:4] == struct.pack("<HH", 1, 8 * n),
        "Invalid ZIP64 metadata.",
    )
    values = iter(struct.unpack_from("<" + "Q" * n, extra, 4))
    return tuple(next(values) if field == 0xFFFFFFFF else field for field in fields)


@dataclass
class _Entry:
    path: str
    size: int
    packed: int
    method: int
    crc: int
    offset: int
    directory: bool


def _entry(reader, cursor):
    fields = _CENTRAL.unpack(_read(reader, _CENTRAL.size))
    (
        tag,
        _,
        version,
        flags,
        method,
        time,
        date,
        crc,
        packed,
        size,
        n,
        extra,
        comment,
        disk,
        _,
        attrs,
        offset,
    ) = fields
    _require(
        method in (ZIP_STORED, ZIP_DEFLATED) and flags & ~0x800 == 0,
        "Only unencrypted, stored or deflated File Organiser ZIPs are supported.",
    )
    _require(tag == b"PK\x01\x02" and version <= 45 and not (comment or disk))
    name = _read(reader, n)
    zip64_offset = offset == 0xFFFFFFFF
    size, packed, offset = _sizes(_read(reader, extra), size, packed, offset)
    _require(
        offset == cursor,
        "ZIP entries overlap, are out of order or contain unlisted data.",
    )
    path = name.decode("utf-8" if flags & 0x800 else "ascii")
    directory = path.endswith("/")
    mode = stat.S_IFMT(attrs >> 16)
    _require(
        mode in (0, stat.S_IFDIR if directory else stat.S_IFREG)
        and not attrs & 0x400
        and not (attrs & 16 and not directory),
        "ZIP contains links or special files.",
    )
    if directory:
        _require(not (size or crc))
    if method == ZIP_DEFLATED:
        _require(
            size <= max(16 * 1024**2, packed * 200),
            "The ZIP expands too much. Request a stored File Organiser ZIP.",
        )
    _require(
        (packed == size if method == ZIP_STORED else 0 < packed <= size * 2 + 1024),
        "Invalid ZIP compression sizes.",
    )
    # Cross-check local names, compression, checksums and sizes. Reject alternate
    # names in extra fields and bytes outside the declared file records.
    resume = reader.tell()
    reader.seek(offset)
    local = _LOCAL.unpack(_read(reader, _LOCAL.size))
    # An offset-only ZIP64 extension is needed only in the directory.
    _require(local[1] == version or (zip64_offset and version == 45 and local[1] == 20))
    _require(
        local[0] == b"PK\x03\x04"
        and local[2:7] == (flags, method, time, date, crc)
        and local[9] == n
        and _read(reader, n) == name,
        "Conflicting ZIP entry headers.",
    )
    _require(
        _sizes(_read(reader, local[10]), local[8], local[7]) == (size, packed),
        "Conflicting ZIP entry sizes.",
    )
    start = reader.tell()
    reader.seek(resume)
    return _Entry(path, size, packed, method, crc, start, directory)


def _entries(reader, size, cancelled):
    count, offset, end = _directory(reader, size)
    reader.seek(offset)
    cursor = 0
    entries = []
    for _ in range(count):
        _check_cancelled(cancelled)
        item = _entry(reader, cursor)
        cursor = item.offset + item.packed
        _require(cursor <= offset and reader.tell() <= end)
        entries.append(item)
    _require(reader.tell() == end and cursor == offset)
    _validate_tree(entries)
    return entries


def _validate_tree(entries):
    """Resolve a single optional root and reject nonportable or ambiguous names."""
    manifests = [
        e.path
        for e in entries
        if e.path.count("/") == 1 and e.path.endswith("/" + _MANIFEST)
    ]
    # Files/Delivery.json can be a legitimate payload in a rootless archive.
    if any(e.path == _MANIFEST for e in entries):
        manifests = [_MANIFEST]
    _require(
        len(manifests) == 1, "Choose a ZIP containing one delivery with Delivery.json."
    )
    prefix = manifests[0][: -len(_MANIFEST)]
    if prefix:
        validate_path(prefix[:-1])
    names = set()
    for entry in entries:
        _require(
            entry.path.startswith(prefix), "The ZIP must contain one delivery folder."
        )
        entry.path = entry.path[len(prefix) :]
        _require(entry.path not in names, "Duplicate ZIP path.")
        names.add(entry.path)
    # Explicit non-empty directory entries must be exact prefixes. Leave all
    # other names, including empty directories, in the collision checks.
    ordered = sorted(names)
    payload, outside = [], []
    for entry in entries:
        name = entry.path
        if entry.directory:
            pos = bisect_left(ordered, name) + 1
            if not name or (pos < len(ordered) and ordered[pos].startswith(name)):
                continue
            name = name[:-1]
        if name.startswith("Files/"):
            payload.append(name[6:])
        elif entry.directory and name == "Files":
            continue
        else:
            outside.append(name)
    validate_paths(payload)
    validate_paths(["Files", *outside])


def _blocks(reader, length, cancelled, archive=None):
    while length:
        _check_cancelled(cancelled)
        block = _read(reader, min(_IO, length))
        if archive is not None:
            archive.update(block)
        yield block
        length -= len(block)


def _contents(reader, entry, cancelled, archive=None):
    """Bound inflater output even when the declared size is wrong."""
    inflater = zlib.decompressobj(-15) if entry.method == ZIP_DEFLATED else None
    remaining = entry.size
    crc = 0
    for block in _blocks(reader, entry.packed, cancelled, archive):
        while True:
            _check_cancelled(cancelled)
            if inflater:
                data = inflater.decompress(block, min(_IO, remaining + 1))
                _require(
                    not inflater.unused_data, "Trailing data in deflated ZIP entry."
                )
                block = inflater.unconsumed_tail
            else:
                data, block = block, b""
            remaining -= len(data)
            _require(remaining >= 0, "ZIP entry exceeds its declared size.")
            crc = zlib.crc32(data, crc)
            yield data
            # A full output buffer may leave pending bytes in zlib even when
            # all compressed input was consumed. Drain them with empty input.
            if not block and (not inflater or inflater.eof or len(data) < _IO):
                break
    _require(
        not remaining and (not inflater or inflater.eof) and crc == entry.crc,
        "Damaged ZIP entry. Request a fresh copy.",
    )


def _difference(reader, entry, row, cancelled, archive):
    """Read a payload once, checking the complete digest and optional 8 MiB digests."""
    whole = hashlib.sha256()
    chunks = row.get("chunks")
    chunk = hashlib.sha256()
    used = index = 0
    reason = ""
    for block in _contents(reader, entry, cancelled, archive):
        whole.update(block)
        while chunks and block and not reason:
            n = min(len(block), CHUNK_BYTES - used)
            chunk.update(block[:n])
            block = block[n:]
            used += n
            if used == CHUNK_BYTES or index * CHUNK_BYTES + used == entry.size:
                if chunk.hexdigest() != chunks[index]:
                    reason = f"Content differs in block {index + 1}."
                used = 0
                index += 1
                chunk = hashlib.sha256()
    return reason or ("" if whole.hexdigest() == row["sha256"] else "SHA-256 differs.")


def _inspect(reader, size, checksum, cancelled, progress):
    entries = _entries(reader, size, cancelled)
    manifest = next(e for e in entries if e.path == _MANIFEST)
    _require(manifest.size <= MAX_MANIFEST_BYTES, "Delivery.json exceeds 32 MiB.")
    reader.seek(manifest.offset)
    raw = b"".join(_contents(reader, manifest, cancelled))
    _require(
        hashlib.sha256(raw).hexdigest() == checksum,
        "Delivery.json checksum mismatch. Confirm the checksum with the sender.",
    )
    data = _validate(raw)
    _require(data["receipt"]["size"] <= _MAX_RECEIPT, "The ZIP receipt is too large.")
    expected = {"Files/" + r["path"]: r for r in data["files"]}
    result = dict(
        kind="handoff-check",
        container="zip",
        title=data["title"],
        checksum=checksum,
        files=len(expected),
        bytes=sum(r["size"] for r in expected.values()),
        archive_bytes=size,
        matched=0,
        missing=0,
        changed=0,
        extra=0,
        issues=[],
        truncated=False,
    )
    expected[_RECEIPT] = data["receipt"]

    def issue(path, state, reason):
        result[state] += 1
        if len(result["issues"]) < _MAX_ISSUES:
            result["issues"].append(dict(path=path, state=state, reason=reason))
        else:
            result["truncated"] = True

    # Hash the exact archive bytes in file order alongside the validated content.
    archive = hashlib.sha256()
    reader.seek(0)
    done = 0
    # Empty directories for missing payloads are implied by the manifest.
    ordered = sorted({e.path for e in entries} | set(expected))
    for entry in entries:
        _check_cancelled(cancelled)
        archive.update(_read(reader, entry.offset - reader.tell()))
        path = entry.path
        row = expected.pop(path, None)
        if entry.directory:
            # Explicit directory entries must decompress to exactly zero bytes.
            for _ in _contents(reader, entry, cancelled, archive):
                pass
            pos = bisect_left(ordered, path) + 1
            if path and (pos == len(ordered) or not ordered[pos].startswith(path)):
                issue(path, "extra", "Unlisted empty folder.")
        elif row is None or row["size"] != entry.size:
            # Never inflate extra files or files of an untrusted length.
            for _ in _blocks(reader, entry.packed, cancelled, archive):
                pass
            if row is not None:
                issue(path, "changed", "File size differs.")
            elif path != _MANIFEST:
                issue(path, "extra", "Not listed in Delivery.json.")
        else:
            reason = _difference(reader, entry, row, cancelled, archive)
            if reason:
                issue(path, "changed", reason)
            elif path != _RECEIPT:
                result["matched"] += 1
        if row is not None and path != _RECEIPT:
            done += 1
            progress(done)
    for path in sorted(expected):
        issue(path, "missing", "File not found.")
    for _ in _blocks(reader, size - reader.tell(), cancelled, archive):
        pass
    if done < result["files"]:
        progress(result["files"])
    _check_cancelled(cancelled)
    result.update(
        status="attention" if result["issues"] else "verified",
        archive_sha256=archive.hexdigest(),
    )
    return result


def check_zip(path, checksum, cancelled=lambda: False, progress=lambda count: None):
    """Check a ZIP in place against a trusted Delivery.json checksum."""
    if not isinstance(checksum, str) or not _DIGEST.fullmatch(checksum.strip().lower()):
        raise ValueError("Enter the 64-character SHA-256 checksum shared separately.")
    if not isinstance(path, (str, os.PathLike)) or not str(path).strip():
        raise ValueError("Choose a delivery ZIP.")
    _check_cancelled(cancelled)
    try:
        path = Path(path).expanduser()
        info = path.lstat()
        _require(
            not _linked(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
            "Choose a regular ZIP without links.",
        )
        parent, name = (
            (None, path) if handoff_check._USE_FDS else (path.parent, path.name)
        )
        with _reader(parent, name, info) as reader:
            opened = os.fstat(reader.fileno())
            result = _inspect(
                reader, info.st_size, checksum.strip().lower(), cancelled, progress
            )
            finished = os.fstat(reader.fileno())
            _require(
                _stamp(finished) == _stamp(opened) and finished.st_nlink == 1,
                "The ZIP changed during verification.",
            )
            return result
    except InterruptedError:
        raise
    except (
        OSError,
        UnicodeDecodeError,
        zlib.error,
        OverflowError,
        struct.error,
    ) as exc:
        raise ValueError("Choose a readable, unchanged File Organiser ZIP.") from exc
