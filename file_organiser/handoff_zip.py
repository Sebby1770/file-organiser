"""Export a completed, still-owned delivery without reopening its source project."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import uuid
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from .archives import sync_directory
from .handoff_check import _USE_FDS, _directory, _linked, _reader, _stamp
from .handoff_zip_check import check_zip
from .handoffs import CHUNK_BYTES, HandoffService, _check_tree, _owned
from .safety import validate_destination_path


def _cancel(cancelled):
    if cancelled():
        raise InterruptedError("ZIP export cancelled.")


def _regular(path):
    info = path.lstat()
    if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("ZIP export requires ordinary files without links.")
    return info


def _snapshot(root, items, cancelled):
    """Check the entire tree, including empty folders and any substituted parents."""
    _check_tree(root, items, len(items), cancelled, verify=False)
    stamps = {}
    for name, _, size in items:
        _cancel(cancelled)
        path = root / name
        folder = path.parent
        while folder not in stamps:
            info = folder.lstat()
            if _linked(info) or not stat.S_ISDIR(info.st_mode):
                raise ValueError("A handoff folder was replaced.")
            stamps[folder] = _stamp(info)
            if folder == root:
                break
            folder = folder.parent
        info = _regular(path)
        if size is not None and info.st_size != size:
            raise ValueError(f"Size changed in the completed handoff: {name}")
        stamps[path] = _stamp(info)
    return stamps


def _info(name, size):
    # No filesystem times, local permissions, comments, or platform-specific metadata.
    info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    info.compress_type = ZIP_STORED
    info.file_size = size
    return info


def _transfer(root, items, stamps, output, cancelled, progress):
    """Hash the exact allowlisted files while streaming to the optional ZIP writer."""
    with _directory(root) as base:
        for count, (name, digest, _) in enumerate(items, 1):
            _cancel(cancelled)
            path = root / name
            info = _regular(path)
            if _stamp(info) != stamps[path]:
                raise ValueError("A handoff file changed before it could be read.")
            with ExitStack() as stack:
                parent = base
                for part in name.split("/")[:-1]:
                    parent = stack.enter_context(_directory(part, parent))
                source = stack.enter_context(_reader(parent, path.name, info))
                if output is not None:
                    member = _info(root.name + "/" + name, info.st_size)
                    out = stack.enter_context(output.open(member, "w"))
                sha = hashlib.sha256()
                remaining = info.st_size
                while remaining:
                    _cancel(cancelled)
                    block = source.read(min(remaining, CHUNK_BYTES))
                    if not block:
                        raise ValueError(f"Unexpected end of handoff file: {name}")
                    remaining -= len(block)
                    sha.update(block)
                    if output is not None:
                        out.write(block)
                if sha.hexdigest() != digest:
                    raise ValueError(f"File changed in the completed handoff: {name}")
            if name.startswith("Files/"):
                progress(count)


@contextmanager
def _output_directory(destination, expected):
    """Pin the destination where available. Check ownership before any write."""
    parent = None
    if _USE_FDS:
        parent = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(parent) if parent is not None else destination.lstat()
        if _linked(info) or [info.st_dev, info.st_ino] != expected:
            raise ValueError("The output folder changed before ZIP export.")
        yield parent
    finally:
        if parent is not None:
            os.close(parent)


def _identity(info):
    # Device and file IDs can exceed SQLite's signed integer range.
    return f"{info.st_dev}:{info.st_ino}:{getattr(info, 'st_birthtime', '')}"


def _forget(store, key, stage):
    store.execute(
        "DELETE FROM handoff_zip_checkpoints WHERE handoff=? AND stage=?",
        (key, stage),
    )


def _recover(store, db, plan, root, final, cancelled):
    """Resolve an interrupted export without ever unlinking the published ZIP."""
    rows = store.query(
        "SELECT * FROM handoff_zip_checkpoints WHERE handoff=?", (db["id"],)
    )
    if not rows:
        return
    row = rows[0]
    if (
        row["plan_digest"] != db["plan_digest"]
        or row["owner"] != db["owner"]
        or row["destination"] != str(final.parent)
        or not re.fullmatch(r"\.handoff-[a-f0-9]{32}\.part", row["stage"])
    ):
        raise ValueError(
            "ZIP checkpoint does not match the delivery. Prepare a new package."
        )
    stage = final.parent / row["stage"]
    conflict = f"Interrupted ZIP changed. Keep the files and move {stage.name} out of the folder before retrying."
    with _output_directory(final.parent, plan["dest_identity"]) as parent:
        src = stage.name if parent is not None else stage
        dst = final.name if parent is not None else final
        try:
            info = os.lstat(src, dir_fd=parent)
        except FileNotFoundError:
            # The previous process unlinked the staging name before clearing SQLite.
            _forget(store, db["id"], stage.name)
            return
        if (
            _linked(info)
            or not stat.S_ISREG(info.st_mode)
            or _identity(info) != row["identity"]
        ):
            raise ValueError(conflict)
        try:
            published = os.lstat(dst, dir_fd=parent)
        except FileNotFoundError:
            published = None
        if published is not None and (
            _linked(published)
            or not os.path.samestat(info, published)
            or not row["digest"]
        ):
            raise ValueError(conflict)
        if info.st_nlink != (2 if published is not None else 1):
            raise ValueError(conflict)
        # A kill between link and unlink leaves exactly two names for one
        # verified file. Check its bytes before reducing the link count.
        base = parent if parent is not None else final.parent
        with _reader(base, stage.name, info) as source:
            if row["digest"]:
                sha = hashlib.sha256()
                while True:
                    _cancel(cancelled)
                    block = source.read(CHUNK_BYTES)
                    if not block:
                        break
                    sha.update(block)
                if sha.hexdigest() != row["digest"]:
                    raise ValueError(conflict)
            else:
                # Inodes can be recycled. For an unfinished write also require
                # this handoff's exact first member in the local ZIP header.
                name = (root.name + "/Files/" + plan["entries"][0]["path"]).encode()
                header = source.read(30)
                if (
                    len(header) != 30
                    or not header.startswith(b"PK\x03\x04")
                    or int.from_bytes(header[26:28], "little") != len(name)
                    or source.read(len(name)) != name
                ):
                    raise ValueError(conflict)
        _cancel(cancelled)
        _owned(root, plan, db)
        current = os.lstat(src, dir_fd=parent)
        if (
            current.st_nlink != info.st_nlink
            or _stamp(current) != _stamp(info)
            or _linked(current)
            or (
                published is not None
                and not os.path.samestat(current, os.lstat(dst, dir_fd=parent))
            )
        ):
            raise ValueError(conflict)
        os.unlink(src, dir_fd=parent)
        sync_directory(final.parent)
        _forget(store, db["id"], stage.name)


@contextmanager
def _staging(store, db, destination, expected):
    """Record staging ownership before copying, then unlink only our own inode."""
    stage = destination / (".handoff-" + uuid.uuid4().hex + ".part")
    with _output_directory(destination, expected) as parent:
        path = stage.name if parent is not None else stage
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600, dir_fd=parent)
        owner = os.fstat(fd)
        try:
            with os.fdopen(fd, "wb") as stream:
                initial = os.lstat(path, dir_fd=parent)
                if not os.path.samestat(owner, initial) or initial.st_nlink != 1:
                    raise ValueError("The new ZIP staging file was replaced.")
                store.execute(
                    """INSERT INTO handoff_zip_checkpoints
                    (handoff,plan_digest,destination,owner,stage,identity)
                    VALUES(?,?,?,?,?,?)""",
                    (
                        db["id"],
                        db["plan_digest"],
                        str(destination),
                        db["owner"],
                        stage.name,
                        _identity(initial),
                    ),
                )
                yield stage, stream, parent, owner
        finally:
            try:
                current = os.lstat(path, dir_fd=parent)
            except FileNotFoundError:
                pass
            else:
                if os.path.samestat(owner, current) and not _linked(current):
                    os.unlink(path, dir_fd=parent)
                    sync_directory(destination)
                    _forget(store, db["id"], stage.name)


def _check_existing(path, original, root, items):
    """Accept only the sender's portable layout, never a repack with other names."""
    with ExitStack() as stack:
        directory = stack.enter_context(_directory(path.parent))
        source = stack.enter_context(_reader(directory, path.name, original))
        entries = stack.enter_context(ZipFile(source)).infolist()
        if len(entries) == len(items):
            for entry, (name, _, _) in zip(entries, items):
                expected = _info(root.name + "/" + name, entry.file_size)
                if any(
                    getattr(entry, key) != getattr(expected, key)
                    for key in (
                        "filename",
                        "date_time",
                        "create_system",
                        "external_attr",
                        "compress_type",
                    )
                ):
                    break
            else:
                return
    raise ValueError("A different ZIP already exists. Move it before exporting.")


def export_zip(
    store, key, checksum, *, cancelled=lambda: False, progress=lambda count: None
):
    """Create a verified sibling ZIP, or recheck the previously exported copy."""

    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("Choose a completed handoff.")
    with store.exclusive():
        _cancel(cancelled)
        db, plan = HandoffService(store)._load(key)
        if (
            db["status"] != "complete"
            or not db["owner"]
            or db["pending"]
            or db["written"] != db["files"] + 2
        ):
            raise ValueError("Finish copying and verifying the handoff first.")
        if checksum != plan["documents"]["Delivery.json"]:
            raise ValueError("Confirm the reviewed handoff checksum before exporting.")
        destination = Path(plan["destination"])
        root = destination / ("Handoff-" + key)
        items = [
            ("Files/" + row["path"], row["sha256"], row["size"])
            for row in plan["entries"]
        ]
        items.extend(
            (name, plan["documents"][name], None)
            for name in ("Delivery.json", "Start here.html")
        )
        try:
            _owned(root, plan, db)
            final = validate_destination_path(destination, root.with_suffix(".zip"))
            _recover(store, db, plan, root, final, cancelled)
            stamps = _snapshot(root, items, cancelled)
            reused = final.exists()
            if reused:
                original = _regular(final)
            else:
                # ZIP_STORED adds two names per member plus headers and ZIP64 fields.
                required = 128 + sum(
                    stamps[root / name][2]
                    + 160
                    + 2 * len((root.name + "/" + name).encode())
                    for name, _, _ in items
                )
                if shutil.disk_usage(destination).free < required:
                    raise ValueError(
                        "Insufficient space beside this handoff for a ZIP."
                    )
            stage = (
                nullcontext()
                if reused
                else _staging(store, db, destination, plan["dest_identity"])
            )
            with stage as pending:
                if reused:
                    path = final
                    _transfer(root, items, stamps, None, cancelled, progress)
                else:
                    path, stream, directory, original = pending
                    with ZipFile(stream, "w", allowZip64=True) as archive:
                        _transfer(root, items, stamps, archive, cancelled, progress)
                    stream.flush()
                    os.fsync(stream.fileno())
                    # Keep the inode pinned on POSIX until publication. On
                    # Windows a writer handle can block the exclusive link.
                    if os.name == "nt":
                        stream.close()
                _cancel(cancelled)
                _owned(root, plan, db)
                staged = _regular(path)
                if not os.path.samestat(staged, original):
                    raise ValueError("The ZIP file was replaced during export.")
                report = check_zip(path, checksum, cancelled=cancelled)
                if report["status"] != "verified":
                    raise ValueError(
                        "ZIP contents differ from the handoff. No file was replaced."
                    )
                _cancel(cancelled)
                _owned(root, plan, db)
                if reused:
                    _check_existing(path, staged, root, items)
                if stamps != _snapshot(root, items, cancelled):
                    raise ValueError(
                        "The handoff changed while the ZIP was being verified."
                    )
                if not reused:
                    with store.connect() as conn:
                        result = conn.execute(
                            """UPDATE handoff_zip_checkpoints SET digest=?
                            WHERE handoff=? AND stage=? AND identity=?""",
                            (
                                report["archive_sha256"],
                                key,
                                path.name,
                                _identity(staged),
                            ),
                        )
                        if result.rowcount != 1:
                            raise ValueError(
                                "The ZIP checkpoint changed. Retry the export."
                            )
                _cancel(cancelled)
                _owned(root, plan, db)
                if report["archive_bytes"] != staged.st_size or _stamp(
                    _regular(path)
                ) != _stamp(staged):
                    raise ValueError("ZIP file changed during verification.")
                if not reused:
                    # Exclusive link publishes all verified bytes at once, never replacing a file.
                    if directory is not None:
                        os.link(
                            path.name,
                            final.name,
                            src_dir_fd=directory,
                            dst_dir_fd=directory,
                            follow_symlinks=False,
                        )
                    else:
                        os.link(path, final)
            if not os.path.samestat(_regular(final), original):
                raise ValueError("The ZIP file changed after verification.")
        except InterruptedError:
            raise
        except FileExistsError as exc:
            raise ValueError(
                "A ZIP already exists at the destination. No file was replaced."
            ) from exc
        except (BadZipFile, OSError) as exc:
            raise ValueError(f"Could not safely export this ZIP: {exc}") from exc
        return {
            "kind": "handoff-zip",
            "status": "complete",
            "id": key,
            "title": plan["title"],
            "path": str(final),
            "files": len(plan["entries"]),
            "bytes": sum(e["size"] for e in plan["entries"]),
            "checksum": checksum,
            "archive_sha256": report["archive_sha256"],
            "archive_bytes": report["archive_bytes"],
            "reused": reused,
        }
