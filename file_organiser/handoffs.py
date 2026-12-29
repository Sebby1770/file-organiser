"""Private, approved delivery plans and portable client packages."""

from __future__ import annotations

from bisect import bisect_left
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import unicodedata
import uuid

from .archives import digest_file, sync_directory
from .projects import fingerprint, identity, now
from .safety import (
    is_within,
    resolved_root,
    validate_category_name,
    validate_destination_path,
    validate_source_path,
)

CHUNK_BYTES = 8 * 1024 * 1024
MAX_FILES = 5000
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
FORMAT = "file-organiser-handoff-v1"
_BIDI = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _nfc(value):
    return unicodedata.normalize("NFC", value)


def _unsafe(text):
    return any(c in _BIDI or unicodedata.category(c) in ("Cc", "Cs") for c in text)


def validate_path(path):
    """Check a portable, already normalized file path below Files/."""
    if not isinstance(path, str) or _unsafe(path) or path != _nfc(path):
        raise ValueError("Use normalized file names without control characters.")
    parts = path.split("/")
    if len(parts) > 128:
        raise ValueError("Use at most 128 path components.")
    for part in parts:
        if not part or part.startswith(".") or part != part.strip():
            raise ValueError(
                "Hidden files, hidden folders and ambiguous paths cannot be delivered."
            )
        validate_category_name(part)
        device = part.partition(".")[0].rstrip().upper()
        if (
            len(part.encode()) > 255
            or device in {"CONIN$", "CONOUT$", "CLOCK$", "CON", "PRN", "NUL", "AUX"}
            or device.startswith(("COM", "LPT"))
            and device[3:] in "123456789¹²³"
            and len(device) == 4
        ):
            raise ValueError(f"Name is not portable: {part!r}")


def source_path_error(path):
    """Explain unavailable selections without opening the project."""
    try:
        validate_path(_nfc(path))
    except ValueError as exc:
        return str(exc)
    return ""


def delivery_path(path, category, layout="folders"):
    """Compute one safe output path, shared by the preview and planning."""
    if not isinstance(path, str) or layout not in ("folders", "grouped", "flat"):
        raise ValueError("Choose a file and a supported layout.")
    validate_path(_nfc(path))
    output = path if layout == "folders" else path.rsplit("/", 1)[-1]
    if layout == "grouped":
        output = validate_category_name(category) + "/" + output
    result = _nfc(output)
    validate_path(result)
    return result


def validate_paths(paths, *, source=False):
    """Reject collisions, including inconsistent case for parent directories."""
    seen = {}
    for path in paths:
        validate_path(_nfc(path) if source else path)
        parts = path.split("/")
        parent = 0
        for n, name in enumerate(parts, 1):
            is_file = n == len(parts)
            key = (parent, _nfc(_nfc(name).casefold()))
            if key in seen and (is_file or seen[key][:2] != (name, False)):
                raise ValueError(
                    f"Conflicting delivery paths at {name!r}. Choose another layout or selection."
                )
            parent = seen.setdefault(key, (name, is_file, len(seen) + 1))[2]


def delivery_text(value, limit, multiline=False):
    if not isinstance(value, str):
        raise ValueError("Delivery details must be text.")
    value = value.replace("\r\n", "\n").strip()
    if len(value) > limit or _unsafe(value.replace("\n", "") if multiline else value):
        raise ValueError(f"Use at most {limit:,} characters without invalid controls.")
    return value


def _json(value):
    return (
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        + "\n"
    )


def _pause(cancelled):
    if cancelled():
        raise InterruptedError("Handoff paused.")


def _stream(path, stamp, cancelled, writer=None):
    """Hash a stable file and optionally copy the same bytes to a staging file."""
    if fingerprint(path) != stamp:
        raise ValueError(f"Source changed since scanning. Rescan {path.name}.")
    digest = hashlib.sha256()
    chunks = []
    fd = os.open(
        path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    )
    with os.fdopen(fd, "rb") as reader:
        info = os.fstat(reader.fileno())
        if [info.st_dev, info.st_ino, info.st_size] != stamp[:3]:
            raise ValueError("File changed before reading.")
        while True:
            _pause(cancelled)
            block = reader.read(CHUNK_BYTES)
            if not block:
                break
            digest.update(block)
            if writer is not None:
                writer.write(block)
            elif stamp[2] > CHUNK_BYTES:
                chunks.append(hashlib.sha256(block).hexdigest())
    if fingerprint(path) != stamp:
        raise ValueError(f"Source changed while reading {path.name}.")
    return digest.hexdigest(), chunks


def _manifest(plan):
    # The client payload is an allowlist. Never serialize a private plan or
    # include original paths, storage identities or excluded project files.
    return dict(
        format=FORMAT,
        chunk_bytes=CHUNK_BYTES,
        **{k: plan[k] for k in ("title", "sender", "message", "created")},
        files=[
            {k: r[k] for k in ("path", "size", "sha256", "chunks")}
            for r in plan["entries"]
        ],
    )


def _documents(plan):
    from .handoff_receipt import receipt_html

    manifest = _manifest(plan)
    # The separately shared manifest checksum covers the receipt as well as payloads.
    # Keep that checksum out of the receipt to avoid a circular dependency.
    # Resume older approved plans with the exact version of the receipt they reviewed.
    receipt = receipt_html(manifest, feedback="review_token" in plan).encode()
    manifest["receipt"] = {
        "size": len(receipt),
        "sha256": hashlib.sha256(receipt).hexdigest(),
    }
    record = _json(manifest).encode()
    if len(record) > MAX_MANIFEST_BYTES:
        raise ValueError("Delivery.json would exceed 32 MiB. Split the delivery.")
    return {"Delivery.json": record, "Start here.html": receipt}


def _source(root, name):
    path = validate_source_path(root, root / name)
    original = root / name
    for component in (original, *original.parents):
        if component == root:
            break
        info = component.lstat()
        if getattr(info, "st_flags", 0) & getattr(stat, "UF_HIDDEN", 0) or (
            getattr(info, "st_file_attributes", 0)
            & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_REPARSE_POINT)
        ):
            raise ValueError("Hidden files and linked folders cannot be delivered.")
    return path


class HandoffService:
    def __init__(self, store):
        self.store = store

    def reconcile(self):
        with self.store.exclusive():
            self.store.execute(
                "UPDATE handoffs SET status='paused',error='Interrupted. Review and resume the delivery.' WHERE status='running'"
            )

    def _roots(self, project, scan, destination):
        if (
            not isinstance(destination, (str, os.PathLike))
            or not str(destination).strip()
        ):
            raise ValueError("Choose an existing destination folder.")
        dest = Path(destination).expanduser()
        if dest.is_symlink():
            raise ValueError("Choose a destination folder directly, without a symlink.")
        dest = resolved_root(dest)
        root = resolved_root(Path(self.store.project(project)["root"]))
        records = self.store.query(
            """SELECT s.id,s.status,d.scope,d.root,d.location
                FROM scans s LEFT JOIN scan_details d ON s.id=d.scan
                WHERE s.project=? ORDER BY s.created DESC,s.rowid DESC LIMIT 1""",
            (project,),
        )
        if (
            not records
            or records[0]["id"] != scan
            or records[0]["status"] != "complete"
            or records[0]["scope"]
            or records[0]["root"] != str(root)
            or json.loads(records[0]["location"]) != identity(root)
        ):
            raise ValueError("Run a fresh full scan and review the selected project.")
        for folder in [
            self.store.directory,
            *(Path(p["root"]) for p in self.store.projects()),
        ]:
            if is_within(dest, folder) or is_within(folder, dest):
                raise ValueError(
                    "Choose a destination separate from projects and application data."
                )
        for folder in (dest, *dest.parents):
            if (folder / ".file-organiser-owner").exists() or (
                folder / "Delivery.json"
            ).exists():
                raise ValueError(
                    "Choose a destination outside other deliveries and archives."
                )
        return root, dest

    def prepare(
        self,
        project,
        scan,
        destination,
        paths,
        title,
        sender="",
        message="",
        layout="folders",
        cancelled=lambda: False,
        progress=lambda n: None,
    ):
        title = delivery_text(title, 120)
        sender = delivery_text(sender, 120)
        message = delivery_text(message, 2000, True)
        if not title or layout not in ("folders", "grouped", "flat"):
            raise ValueError("Provide a delivery title and choose a layout.")
        if (
            not isinstance(paths, list)
            or not 1 <= len(paths) <= MAX_FILES
            or any(not isinstance(p, str) for p in paths)
            or len(set(paths)) != len(paths)
        ):
            raise ValueError("Choose 1 to 5,000 distinct project files.")
        with self.store.exclusive():
            root, dest = self._roots(project, scan, destination)
            key = uuid.uuid4().hex
            entries = []
            plan = dict(
                id=key,
                project=project,
                scan=scan,
                title=title,
                sender=sender,
                message=message,
                layout=layout,
                created=now(),
                expires=(datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
                source=str(root),
                destination=str(dest),
                dest_identity=identity(dest),
                entries=entries,
            )
            with self.store.connect() as db:
                for path in sorted(paths):
                    _pause(cancelled)
                    validate_path(_nfc(path))
                    row = db.execute(
                        "SELECT * FROM files WHERE scan=? AND path=?", (scan, path)
                    ).fetchone()
                    if row is None:
                        raise ValueError(
                            "A selected path is absent from the reviewed scan."
                        )
                    out = delivery_path(path, row["category"], layout)
                    entries.append(
                        dict(
                            source=path,
                            path=out,
                            size=row["size"],
                            stamp=json.loads(row["fingerprint"]),
                        )
                    )
            if layout == "folders":
                validate_paths(paths, source=True)
            else:
                validate_paths(r["path"] for r in entries)
            size = sum(r["size"] for r in entries)
            if size > shutil.disk_usage(dest).free:
                raise ValueError("Insufficient space for this delivery.")
            for i, row in enumerate(entries, 1):
                source = _source(root, row["source"])
                row["sha256"], row["chunks"] = _stream(source, row["stamp"], cancelled)
                progress(i)
            from .handoff_reviews import review_token

            plan["review_token"] = review_token(_manifest(plan))
            docs = _documents(plan)
            plan["documents"] = {
                name: hashlib.sha256(content).hexdigest()
                for name, content in docs.items()
            }
            _pause(cancelled)
            if size + sum(map(len, docs.values())) > shutil.disk_usage(dest).free:
                raise ValueError("Insufficient space for the delivery and receipt.")
            raw = _json(plan)
            self.store.execute(
                """INSERT INTO handoffs(id,project,created,title,files,bytes,plan,plan_digest,status,review_token)
                VALUES(?,?,?,?,?,?,?,?,'planned',?)""",
                (
                    key,
                    project,
                    plan["created"],
                    title,
                    len(entries),
                    size,
                    raw,
                    hashlib.sha256(raw.encode()).hexdigest(),
                    plan["review_token"],
                ),
            )
        return self.detail(key)

    def history(self, project=""):
        return self.store.query(
            """SELECT id,project,title,created,files,bytes,status,MIN(files,COALESCE(c.written,0)) AS completed
            FROM handoffs h LEFT JOIN handoff_checkpoints c ON c.handoff=h.id
            WHERE ?='' OR project=? ORDER BY created DESC,h.rowid DESC LIMIT 30""",
            (project, project),
        )

    def _load(self, key):
        rows = self.store.query(
            """SELECT h.id,h.project,h.created,h.title,h.files,h.bytes,h.plan,h.plan_digest,h.status,h.error,
                      c.owner,c.pending,COALESCE(c.written,0) AS written
               FROM handoffs h LEFT JOIN handoff_checkpoints c ON c.handoff=h.id
               WHERE h.id=?""",
            (key,),
        )
        if not rows:
            raise ValueError("Handoff not found.")
        db = rows[0]
        if hashlib.sha256(db["plan"].encode()).hexdigest() != db["plan_digest"]:
            raise ValueError("Handoff plan integrity check failed.")
        plan = json.loads(db["plan"])
        if (
            plan["id"] != key
            or len(plan["entries"]) != db["files"]
            or not 0 <= db["written"] <= db["files"] + 2
        ):
            raise ValueError("Handoff record changed. Prepare a new plan.")
        return db, plan

    def detail(self, key):
        db, plan = self._load(key)
        entries = [
            {k: r[k] for k in ("source", "path", "size", "sha256")}
            for r in plan["entries"]
        ]
        return {
            **{
                k: v
                for k, v in plan.items()
                if k not in ("dest_identity", "documents", "entries")
            },
            "kind": "handoff",
            "files": len(entries),
            "bytes": sum(e["size"] for e in entries),
            "entries": entries,
            "completed": min(len(entries), db["written"]),
            "target": str(Path(plan["destination"]) / ("Handoff-" + key)),
            "checksum": plan["documents"]["Delivery.json"],
            **{k: db[k] for k in ("status", "error", "plan_digest")},
        }

    def run(
        self,
        key,
        digest,
        approve=False,
        cancelled=lambda: False,
        progress=lambda n: None,
    ):
        with self.store.exclusive():
            db, plan = self._load(key)
            if approve is not True or digest != db["plan_digest"]:
                raise ValueError(
                    "Explicit approval of this exact handoff plan is required."
                )
            if now() >= plan["expires"]:
                raise ValueError("Handoff approval expired. Prepare a new delivery.")
            self.store.execute(
                "UPDATE handoffs SET status='running',error='' WHERE id=?", (key,)
            )
            try:
                # Reuse one connection for the small, mutable checkpoint. Commit
                # every step independently with synchronous=FULL, even on error.
                with self.store.connect() as checkpoint:
                    checkpoint.isolation_level = None
                    self._publish(db, plan, cancelled, progress, checkpoint)
            except BaseException as exc:
                status = (
                    "paused"
                    if isinstance(exc, (InterruptedError, KeyboardInterrupt))
                    else "attention"
                )
                self.store.execute(
                    "UPDATE handoffs SET status=?,error=? WHERE id=?",
                    (status, str(exc), key),
                )
                if not isinstance(exc, InterruptedError):
                    raise
            else:
                self.store.execute(
                    "UPDATE handoffs SET status='complete' WHERE id=?", (key,)
                )
        return self.detail(key)

    def _publish(self, db, plan, cancelled, progress, checkpoint):
        root, dest = self._roots(plan["project"], plan["scan"], plan["destination"])
        if (
            str(root) != plan["source"]
            or str(dest) != plan["destination"]
            or identity(dest) != plan["dest_identity"]
        ):
            raise ValueError(
                "Project or destination changed. Reconnect the reviewed location."
            )
        docs = _documents(plan)
        if {k: hashlib.sha256(v).hexdigest() for k, v in docs.items()} != plan[
            "documents"
        ]:
            raise ValueError("Receipt changed. Review a new delivery.")
        entries = plan["entries"]
        items = [("Files/" + e["path"], e["sha256"], e["size"]) for e in entries]
        items.extend(
            (name, plan["documents"][name], len(content))
            for name, content in docs.items()
        )
        key = plan["id"]
        target = dest / ("Handoff-" + key)
        stage = target / (".part-" + key)
        for entry in entries:
            _pause(cancelled)
            if fingerprint(_source(root, entry["source"])) != entry["stamp"]:
                raise ValueError("Source changed. Rescan before delivering.")
        if resolved_root(dest) != dest or identity(dest) != plan["dest_identity"]:
            raise ValueError("Destination changed before copying.")
        if db["owner"] is None:
            if sum(item[2] for item in items) > shutil.disk_usage(dest).free:
                raise ValueError("Insufficient space for the delivery and receipt.")
            target.mkdir(mode=0o700)
            sync_directory(dest)
            db["owner"] = _json(identity(target))
            checkpoint.execute(
                "INSERT INTO handoff_checkpoints(owner,handoff) VALUES(?,?)",
                (db["owner"], key),
            )
        _owned(target, plan, db)
        if db["pending"]:
            self._recover(db, plan, items, target, stage, checkpoint)
        _check_tree(target, items, db["written"], cancelled)
        if (
            sum(item[2] for item in items[db["written"] :])
            > shutil.disk_usage(dest).free
        ):
            raise ValueError("Insufficient space to resume this delivery.")
        for i in range(db["written"], len(items)):
            _pause(cancelled)
            _owned(target, plan, db)
            name, digest, _ = items[i]
            if i == len(items) - 1:
                # Verify all content before publishing the final client receipt.
                _check_tree(target, items, i, cancelled)
            final = validate_destination_path(
                target, target / name, allow_existing=False
            )
            final.parent.mkdir(parents=True, exist_ok=True)
            with stage.open("xb") as out:
                info = os.fstat(out.fileno())
                pending = [i, [info.st_dev, info.st_ino]]
                checkpoint.execute(
                    "UPDATE handoff_checkpoints SET pending=? WHERE handoff=?",
                    (_json(pending), key),
                )
                if i < len(entries):
                    entry = entries[i]
                    source = _source(root, entry["source"])
                    actual, _ = _stream(source, entry["stamp"], cancelled, out)
                    if actual != digest:
                        raise ValueError(
                            "Source content no longer matches the reviewed plan."
                        )
                else:
                    out.write(docs[name])
                out.flush()
                os.fsync(out.fileno())
            _owned(target, plan, db)
            if (
                identity(stage) != pending[1]
                or digest_file(validate_source_path(target, stage), cancelled) != digest
            ):
                raise ValueError(f"Copy failed verification: {name}")
            _pause(cancelled)
            _owned(target, plan, db)
            validate_destination_path(target, final, allow_existing=False)
            os.link(stage, final)
            sync_directory(final.parent)
            db["pending"] = _json(pending)
            self._recover(db, plan, items, target, stage, checkpoint, published=True)
            if i < len(entries):
                progress(i + 1)
        _owned(target, plan, db)
        _check_tree(target, items, len(items), lambda: False, verify=False)

    def _recover(self, db, plan, items, target, stage, checkpoint, published=False):
        """Resolve the crash window between exclusive link and SQLite commit."""
        _owned(target, plan, db)
        index, owner = json.loads(db["pending"])
        if index not in (db["written"], db["written"] - 1) or not 0 <= index < len(
            items
        ):
            raise ValueError("Invalid delivery checkpoint.")
        name = items[index][0]
        final = validate_destination_path(target, target / name)
        validate_destination_path(target, stage)
        if stage.exists() and identity(stage) != owner:
            raise ValueError("Staging file replaced. Refusing to remove it.")
        if final.exists():
            # Same inode as verified staging. Rehash every file on resume
            # and before the receipt, avoiding a third read of large videos.
            if identity(final) != owner:
                raise ValueError(f"Published copy failed verification: {name}")
            db["written"] = index + 1
            checkpoint.execute(
                "UPDATE handoff_checkpoints SET written=? WHERE handoff=?",
                (index + 1, plan["id"]),
            )
        elif published or db["written"] != index:
            raise ValueError("Missing published copy.")
        _owned(target, plan, db)
        if stage.exists():
            if identity(validate_source_path(target, stage)) != owner:
                raise ValueError("Staging file replaced.")
            stage.unlink()
            sync_directory(target)
        checkpoint.execute(
            "UPDATE handoff_checkpoints SET pending=NULL WHERE handoff=?", (plan["id"],)
        )


def _owned(target, plan, db):
    if (
        target.is_symlink()
        or resolved_root(target) != target
        or identity(target) != json.loads(db["owner"])
        or identity(target.parent) != plan["dest_identity"]
    ):
        raise ValueError("Handoff folder changed. Reconnect the original destination.")


def _check_tree(target, items, count, cancelled, verify=True):
    """Allow only expected files and their folders, including a pending parent."""
    paths = sorted(name for name, _, _ in items[: count + 1])
    expected = {name for name, _, _ in items[:count]}

    def inspect(folder):
        with os.scandir(folder) as children:
            for child in children:
                _pause(cancelled)
                name = _nfc(Path(child.path).relative_to(target).as_posix())
                if (
                    os.name == "nt"
                    and child.stat(follow_symlinks=False).st_file_attributes
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise ValueError(f"Unexpected link in delivery: {name}")
                if child.is_dir(follow_symlinks=False):
                    offset = bisect_left(paths, name + "/")
                    if (
                        offset < len(paths)
                        and paths[offset].startswith(name + "/")
                        and not child.is_symlink()
                    ):
                        inspect(child.path)
                        continue
                elif name in expected and child.is_file(follow_symlinks=False):
                    expected.remove(name)
                    continue
                raise ValueError(f"Unexpected file, folder or link in delivery: {name}")

    inspect(target)
    if expected:
        raise ValueError("Files are missing from the handoff folder.")
    if verify:
        for name, digest, _ in items[:count]:
            if (
                digest_file(validate_source_path(target, target / name), cancelled)
                != digest
            ):
                raise ValueError(f"Published copy failed verification: {name}")
