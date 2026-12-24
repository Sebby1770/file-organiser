"""Persisted archive plans, independently verified copies, and guarded recovery.

Sources are retained. Each job owns a new destination directory. Publication
uses an exclusive hard link so existing files are never replaced.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import shutil
import uuid
import fnmatch
import getpass
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

from .coverage import Coverage
from .projects import ProjectStore, fingerprint, identity, now
from .safety import (
    is_within,
    resolved_root,
    validate_source_path,
    validate_destination_path,
)

BLOCK = 1024 * 1024


def sync_directory(path):
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def digest_file(path, cancelled=lambda: False):
    before = fingerprint(path)
    digest = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        # Compare handle identity and length. Windows path and handle APIs
        # can report different timestamp precision. Full path fingerprints
        # are still checked before and after reading.
        if [info.st_dev, info.st_ino, info.st_size] != before[:3]:
            raise ValueError("File identity changed before reading.")
        while True:
            if cancelled():
                raise InterruptedError("Operation paused.")
            chunk = handle.read(BLOCK)
            if not chunk:
                break
            digest.update(chunk)
    if fingerprint(path) != before:
        raise ValueError(f"File changed while reading: {path.name}")
    return digest.hexdigest()


class ArchiveUnavailable(ValueError):
    """A queued verification could not open its recorded archive."""


class ArchiveService:
    def __init__(self, store=None):
        self.store = store or ProjectStore()

    def job(self, job_id):
        rows = self.store.query("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not rows:
            raise ValueError("Archive job not found.")
        result = rows[0]
        result.update(
            self.store.query(
                "SELECT COUNT(*) AS files, COALESCE(SUM(size),0) AS bytes, COALESCE(SUM(state='verified'),0) AS completed FROM operations WHERE job=?",
                (job_id,),
            )[0]
        )
        result["target"] = (
            result["destination"]
            if result["kind"] == "imported"
            else str(Path(result["destination"]) / ("FileOrganiser-" + job_id))
        )
        return result

    def jobs(self, project_id):
        return [
            self.job(row["id"])
            for row in self.store.query(
                "SELECT id FROM jobs WHERE project=? ORDER BY created DESC",
                (project_id,),
            )
        ]

    def operations(self, job_id):
        # Release the read transaction between pages so WAL checkpoints can run.
        last = ""
        while True:
            rows = self.store.query(
                "SELECT * FROM operations WHERE job=? AND path>? ORDER BY path LIMIT 256",
                (job_id, last),
            )
            if not rows:
                return
            yield from rows
            last = rows[-1]["path"]

    def review(self, job_id, search="", offset=0, excluded=False):
        job = self.job(job_id)
        table, fields = (
            ("exclusions", "path,reason")
            if excluded
            else ("operations", "path,size,state")
        )
        if not excluded and job["kind"] == "rebuild":
            fields += ",fingerprint"
        condition = " WHERE job=? AND instr(lower(path),lower(?))>0"
        total = self.store.query(
            "SELECT COUNT(*) AS n FROM " + table + condition, (job_id, search)
        )[0]["n"]
        rows = self.store.query(
            "SELECT "
            + fields
            + " FROM "
            + table
            + condition
            + " ORDER BY path LIMIT 100 OFFSET ?",
            (job_id, search, max(0, offset)),
        )
        if not excluded and job["kind"] == "rebuild":
            for row in rows:
                row["archive"] = json.loads(row.pop("fingerprint"))["archive"]
        return {"rows": rows, "total": total}

    def plan(
        self,
        project_id,
        destination,
        categories=None,
        parent=None,
        cancelled=lambda: False,
        exclude=None,
        paths=None,
        progress=lambda count: None,
        since=None,
        expected_scan=None,
        gaps_only=False,
        *,
        protection=None,
    ):
        if protection is not None and (
            not expected_scan
            or parent
            or since
            or paths is not None
            or gaps_only
            or categories is not None
            or exclude
            or not protection["files"]
        ):
            raise ValueError("Protection plans require a selected scope and full scan.")
        if gaps_only and (
            not expected_scan
            or parent
            or since
            or paths
            or categories is not None
            or exclude
        ):
            raise ValueError(
                "Filling gaps requires the latest full scan without other filters."
            )
        if since is not None and (parent or not isinstance(since, str) or not since):
            raise ValueError("Choose an earlier full scan for a changes-only archive.")
        project = self.store.project(project_id)
        if not str(destination).strip():
            raise ValueError("Choose a destination folder.")
        destination = resolved_root(Path(destination))
        previous = None
        if parent:
            previous = self.job(parent)
            if previous["project"] != project_id or not previous["verified"]:
                raise ValueError(
                    "Verify an archive for this project before preparing a restore."
                )
            source = self._location(previous)
        else:
            source = resolved_root(Path(project["root"]))
        if is_within(destination, source) or is_within(source, destination):
            raise ValueError(
                "Source and destination locations must be separate folders."
            )
        if is_within(self.store.directory, destination) or is_within(
            destination, self.store.directory
        ):
            raise ValueError("Choose a destination outside application data.")
        if categories is not None and (
            not isinstance(categories, list)
            or any(not isinstance(value, str) for value in categories)
        ):
            raise ValueError("File types must be a list of category names.")
        if exclude is not None and (
            not isinstance(exclude, list)
            or len(exclude) > 100
            or any(not isinstance(value, str) or len(value) > 300 for value in exclude)
        ):
            raise ValueError(
                "Use up to 100 relative-path exclusion patterns, each at most 300 characters."
            )
        if paths is not None and (
            not parent
            or not isinstance(paths, list)
            or not paths
            or any(not isinstance(value, str) for value in paths)
        ):
            raise ValueError(
                "Selective restore requires a nonempty list of manifest paths."
            )
        policy = {
            "version": 1,
            "categories": sorted(set(categories)) if categories is not None else None,
            "exclude": sorted(set(exclude or [])),
            "paths": sorted(set(paths)) if paths is not None else None,
            "matching": "Case-sensitive glob on the complete relative path; exclusions win.",
            "excluded_files": 0,
        }
        with self.store.exclusive():
            scan = self.store.latest_scan(project_id)
            if not parent and (not scan or scan["status"] != "complete"):
                raise ValueError(
                    "Complete a scan with full coverage before preparing an archive."
                )
            if parent:
                previous = self.job(parent)
                if not previous["verified"] or previous[
                    "plan_digest"
                ] != self.plan_digest(parent):
                    raise ValueError(
                        "Verify the original archive before preparing a restore."
                    )
            else:
                info = self.store.scan_summary(scan["id"])
                details = self.store.query(
                    "SELECT * FROM scan_details WHERE scan=?", (scan["id"],)
                )
                if (
                    info["scope"]
                    or not details
                    or details[0]["root"] != str(source)
                    or json.loads(details[0]["location"]) != identity(source)
                ):
                    raise ValueError(
                        "Run a fresh full scan of this location before archiving."
                    )
                if expected_scan is not None and expected_scan != scan["id"]:
                    raise ValueError(
                        "The inventory changed. Review the latest scan first."
                    )
                policy["scan"] = scan["id"]
                if protection is not None:
                    policy["protection"] = protection["id"]
                    policy["goal"] = protection["goal"]
                if gaps_only:
                    policy["gaps_only"] = True
                if since:
                    pair = self.store.comparison_pair(project_id, since, scan["id"])
                    if not pair or not self.store.full_pair(*pair):
                        raise ValueError(
                            "Choose two complete full scans of the same location."
                        )
                    policy["since"] = since
            selected_paths = set(paths) if paths else None
            job_id = uuid.uuid4().hex
            self.store.execute(
                "INSERT INTO jobs(id,project,kind,source,destination,location,created,status,parent) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    job_id,
                    project_id,
                    "restore" if parent else "archive",
                    str(source),
                    str(destination),
                    json.dumps(
                        {
                            "source": identity(source),
                            "destination": identity(destination),
                        }
                    ),
                    now(),
                    "planning",
                    parent,
                ),
            )
            try:
                if parent:
                    rows = self.operations(parent)
                elif gaps_only:
                    rows = Coverage(self.store, project_id, scan["id"]).entries()
                else:
                    rows = self._scan_files(scan["id"], since)
                batch, skipped = [], []

                def flush():
                    with self.store.connect() as db:
                        db.executemany(
                            "INSERT INTO operations(job,path,size,fingerprint,digest) VALUES (?,?,?,?,?)",
                            batch,
                        )
                        db.executemany("INSERT INTO exclusions VALUES (?,?,?)", skipped)
                    batch.clear()
                    skipped.clear()

                for index, row in enumerate(rows, 1):
                    if index == 1 or index % 100 == 0:
                        progress(index)
                    if len(batch) + len(skipped) >= 256:
                        flush()
                    if cancelled():
                        raise InterruptedError("Plan cancelled.")
                    reason = ""
                    if (
                        protection is not None
                        and row["path"] not in protection["files"]
                    ):
                        reason = "Outside the selected protection goal"
                    if gaps_only:
                        if row["state"] == "conflict":
                            raise ValueError(
                                "Conflicting archive checksums. Review the copies first."
                            )
                        if row["copies"]:
                            reason = "Matching archive already recorded"
                    if since and row["unchanged"]:
                        reason = "Same metadata as baseline scan"
                    if (
                        categories is not None
                        and not parent
                        and row["category"] not in categories
                    ):
                        reason = "Outside selected file types"
                    if selected_paths is not None and row["path"] not in selected_paths:
                        reason = "Not selected for restore"
                    for pattern in policy["exclude"]:
                        if fnmatch.fnmatchcase(row["path"], pattern):
                            reason = "Excluded by " + pattern
                            break
                    if reason:
                        policy["excluded_files"] += 1
                        skipped.append((job_id, row["path"], reason))
                        continue
                    if unicodedata.normalize(
                        "NFC", Path(row["path"]).parts[0]
                    ).casefold() in (
                        ".file-organiser-owner",
                        ".file-organiser-staging",
                    ):
                        raise ValueError(
                            "Project contains a reserved archive metadata name."
                        )
                    path = validate_source_path(source, source / row["path"])
                    before = fingerprint(path)
                    if not parent and before != json.loads(row["fingerprint"]):
                        raise ValueError(
                            "Project changed since scanning. Rescan before planning."
                        )
                    digest = digest_file(path, cancelled)
                    if before != fingerprint(path):
                        raise ValueError("File changed while preparing the plan.")
                    if protection is not None:
                        expected = protection["files"][row["path"]]
                        if expected is not None and digest != expected:
                            raise ValueError(
                                "Source differs from the recorded archive. Rescan and review before copying."
                            )
                    if parent and digest != row["digest"]:
                        raise ValueError(
                            "Archive content has changed. Verify it before restoring."
                        )
                    batch.append(
                        (job_id, row["path"], before[2], json.dumps(before), digest)
                    )
                flush()
                job = self.job(job_id)
                if not job["files"]:
                    raise ValueError("The selected scope contains no regular files.")
                if protection is not None and job["files"] != len(protection["files"]):
                    raise ValueError(
                        "The protection scope changed. Prepare a fresh plan."
                    )
                if paths is not None and job["files"] != len(set(paths)):
                    raise ValueError(
                        "Some selected restore paths were excluded or are absent from the manifest."
                    )
                self.finish_plan(job_id, destination, policy)
            except BaseException as error:
                self.store.execute(
                    "UPDATE jobs SET status='planning_failed',error=? WHERE id=?",
                    (str(error), job_id),
                )
                raise
        return self.job(job_id)

    def finish_plan(self, job_id, destination, policy):
        job = self.job(job_id)
        policy["available_bytes"] = shutil.disk_usage(destination).free
        if policy["available_bytes"] < job["bytes"]:
            raise ValueError("The destination does not have enough free space.")
        expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        self.store.execute(
            "UPDATE jobs SET policy=?,expires=? WHERE id=?",
            (json.dumps(policy, sort_keys=True), expires, job_id),
        )
        self.store.execute(
            "UPDATE jobs SET status='planned',plan_digest=? WHERE id=?",
            (self.plan_digest(job_id), job_id),
        )
        self.store.event(
            job_id,
            "planned",
            "SHA-256 fingerprints prepared. Source data retained.",
        )

    def plan_digest(self, job_id):
        """Bind approval to scope and policy; this is an integrity check, not a signature."""
        job = self.job(job_id)
        with self.store.connect() as db:
            exclusions = db.execute(
                "SELECT path,reason FROM exclusions WHERE job=? ORDER BY path",
                (job_id,),
            )
            return self._digest(job, self.operations(job_id), exclusions)

    @staticmethod
    def _digest(job, operations, exclusions):
        digest = hashlib.sha256()
        fields = (
            "id",
            "project",
            "kind",
            "source",
            "destination",
            "location",
            "created",
            "parent",
            "policy",
            "expires",
        )
        digest.update(
            json.dumps({key: job[key] for key in fields}, sort_keys=True).encode()
        )
        for row in operations:
            digest.update(
                json.dumps(
                    {
                        key: row[key]
                        for key in ("path", "size", "fingerprint", "digest")
                    },
                    sort_keys=True,
                ).encode()
            )
        for row in exclusions:
            digest.update(json.dumps(dict(row), sort_keys=True).encode())
        return digest.hexdigest()

    def import_archive(
        self,
        manifest,
        folder,
        label="",
        cancelled=lambda: False,
        progress=lambda count: None,
    ):
        """Rebuild local evidence using a user-chosen root and fresh reads only."""
        if not str(manifest).strip() or not str(folder).strip():
            raise ValueError("Choose both a private manifest and an archive folder.")
        root = resolved_root(Path(folder))
        path = Path(manifest).expanduser()
        if not path.is_file() or path.stat().st_size > 128 * 1024 * 1024:
            raise ValueError("Choose a private manifest of at most 128 MiB.")
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            job, rows, skipped = data["job"], data["files"], data["exclusions"]
            if (
                data["schema"] != "file-organiser.archive-manifest.v1"
                or not isinstance(rows, list)
                or not rows
                or not isinstance(skipped, list)
                or job["files"] != len(rows)
                or job["plan_digest"] != self._digest(job, rows, skipped)
            ):
                raise ValueError("Manifest contents do not match the recorded plan.")
            original_policy = json.loads(job["policy"])
            if not isinstance(original_policy, dict):
                raise ValueError("Invalid archive policy.")
            owner = (
                job["id"]
                if job["kind"] != "imported"
                else json.loads(job["location"])["owner"]
            )
            if not re.fullmatch("[0-9a-f]{32}", owner):
                raise ValueError("Invalid archive identifier.")
            names = set()
            for row in rows + skipped:
                name = row["path"]
                if (
                    not isinstance(name, str)
                    or not name
                    or name in names
                    or "\x00" in name
                    or "\\" in name
                    or PureWindowsPath(name).drive
                    or Path(name).is_absolute()
                    or any(part in ("", ".", "..") for part in name.split("/"))
                    or name.split("/")[0].casefold()
                    in (".file-organiser-owner", ".file-organiser-staging")
                ):
                    raise ValueError("Invalid or duplicate manifest path.")
                names.add(name)
            for row in rows:
                if (
                    not re.fullmatch("[a-f0-9]{64}", row["digest"])
                    or type(row["size"]) is not int
                    or not 0 <= row["size"] < 2**63
                ):
                    raise ValueError("Invalid manifest file record.")
            for row in skipped:
                if not isinstance(row["reason"], str):
                    raise ValueError("Invalid manifest exclusion.")
        except (KeyError, TypeError, AttributeError, RecursionError) as error:
            raise ValueError("Malformed private archive manifest.") from error
        marker = validate_source_path(root, root / ".file-organiser-owner")
        if marker.stat().st_size != 32 or marker.read_text(encoding="ascii") != owner:
            raise ValueError("This archive folder does not match the manifest.")
        with self.store.exclusive():
            location = identity(root)
            job_id = uuid.uuid4().hex
            # The input never supplies a writable location, source, approval,
            # verification time or new job ID. Re-read the archive in full.
            for index, row in enumerate(rows, 1):
                if cancelled():
                    raise InterruptedError("Import cancelled.")
                file = validate_source_path(root, root / row["path"])
                stat = fingerprint(file)
                if (
                    stat[2] != row["size"]
                    or digest_file(file, cancelled) != row["digest"]
                ):
                    raise ValueError("Archive verification failed for " + row["path"])
                row["fingerprint"] = json.dumps(stat)
                if index == 1 or index % 100 == 0:
                    progress(index)
            if identity(root) != location:
                raise ValueError("Archive changed during verification.")
            project = self.store.register(root, label or "Recovered archive")
            stamp = now()
            record = {
                "id": job_id,
                "project": project["id"],
                "kind": "imported",
                "source": str(root),
                "destination": str(root),
                "created": stamp,
                "parent": None,
                "expires": None,
                "location": json.dumps({"destination": location, "owner": owner}),
                "policy": json.dumps(
                    {
                        "version": 1,
                        "excluded_files": len(skipped),
                        "imported_plan": job["plan_digest"],
                        "partial_recovery": bool(
                            original_policy.get("partial_recovery")
                        ),
                        "gaps_only": bool(original_policy.get("gaps_only")),
                        "targeted": bool(
                            original_policy.get("protection")
                            or original_policy.get("targeted")
                        ),
                        "changes_only": bool(
                            original_policy.get("since")
                            or original_policy.get("changes_only")
                        ),
                    }
                ),
            }
            rows.sort(key=lambda row: row["path"])
            skipped.sort(key=lambda row: row["path"])
            plan_digest = self._digest(record, rows, skipped)
            with self.store.connect() as db:
                db.execute(
                    """INSERT INTO jobs(id,project,kind,source,destination,location,created,status,approved,verified,policy,plan_digest)
                        VALUES (:id,:project,:kind,:source,:destination,:location,:created,'verified',:created,:created,:policy,:plan_digest)""",
                    {**record, "plan_digest": plan_digest},
                )
                db.executemany(
                    "INSERT INTO operations VALUES (?,?,?,?,?,'verified')",
                    (
                        (
                            job_id,
                            row["path"],
                            row["size"],
                            row["fingerprint"],
                            row["digest"],
                        )
                        for row in rows
                    ),
                )
                db.executemany(
                    "INSERT INTO exclusions VALUES (?,?,?)",
                    ((job_id, row["path"], row["reason"]) for row in skipped),
                )
                db.execute(
                    "INSERT INTO events(job,created,action,detail) VALUES (?,?,?,?)",
                    (
                        job_id,
                        stamp,
                        "imported",
                        "Fresh destination SHA-256 verification",
                    ),
                )
        return self.job(job_id)

    def _scan_files(self, scan_id, since=None):
        sql = "SELECT * FROM files WHERE scan=? ORDER BY path"
        args = (scan_id,)
        if since:
            sql = """SELECT a.*, a.fingerprint=b.fingerprint AS unchanged
                FROM files a LEFT JOIN files b ON b.scan=? AND a.path=b.path
                WHERE a.scan=? ORDER BY a.path"""
            args = (since, scan_id)
        with self.store.connect() as db:
            for row in db.execute(sql, args):
                yield dict(row)

    @staticmethod
    def _location(job, create=False):
        destination = resolved_root(Path(job["destination"]))
        if identity(destination) != json.loads(job["location"])["destination"]:
            raise ValueError(
                "Destination identity changed. Reconnect the original location."
            )
        imported = job["kind"] == "imported"
        target = (
            destination if imported else destination / ("FileOrganiser-" + job["id"])
        )
        if target.is_symlink():
            raise ValueError("Archive directory became a symlink.")
        if create:
            target.mkdir(mode=0o700, exist_ok=True)
        if not target.is_dir():
            raise ValueError("Archive location is unavailable.")
        marker = target / ".file-organiser-owner"
        if marker.is_symlink():
            raise ValueError("Archive ownership marker became a symlink.")
        if not marker.exists() and create:
            if any(target.iterdir()):
                raise ValueError("Archive directory contains unrecognized data.")
            with marker.open("x", encoding="utf-8") as handle:
                handle.write(job["id"])
                handle.flush()
                os.fsync(handle.fileno())
            sync_directory(target)
            sync_directory(destination)
        owner = json.loads(job["location"])["owner"] if imported else job["id"]
        if (
            not marker.is_file()
            or marker.stat().st_size != 32
            or marker.read_text(encoding="utf-8") != owner
        ):
            raise ValueError("Archive ownership marker does not match.")
        return target

    def _state(self, job_id, path, state):
        self.store.execute(
            "UPDATE operations SET state=? WHERE job=? AND path=?",
            (state, job_id, path),
        )

    @staticmethod
    def map_source(key, provider):
        """Recheck a locally bound folder without trusting any path from a map."""
        archive = {
            "kind": "imported",
            "destination": provider["root"],
            "location": json.dumps({"owner": key, "destination": provider["identity"]}),
        }
        root = ArchiveService._location(archive)
        if str(root) != provider["root"]:
            raise ValueError("The selected archive location changed.")
        return archive, root, provider["identity"]

    def _rebuild_sources(self, job):
        sources = {}
        policy = json.loads(job["policy"])
        for key, provider in policy["sources"].items():
            if policy.get("map_digest"):
                sources[key] = self.map_source(key, provider)
                continue
            archive = self.job(key)
            if (
                archive["project"] != job["project"]
                or archive["kind"] != "archive"
                or not archive["verified"]
                or archive["status"] != "verified"
                or archive["plan_digest"] != provider["plan"]
                or self.plan_digest(key) != provider["plan"]
            ):
                raise ValueError(
                    "A selected archive changed or failed verification. Prepare a new rebuild."
                )
            root = self._location(archive)
            if str(root) != provider["root"] or identity(root) != provider["identity"]:
                raise ValueError(
                    "A source archive moved. Reconnect it or prepare a new rebuild."
                )
            sources[key] = (archive, root, provider["identity"])
        if not sources:
            raise ValueError("A rebuild needs a verified archive.")
        return sources

    def run(
        self,
        job_id,
        approve=False,
        cancelled=lambda: False,
        checkpoint=lambda stage, path: None,
        expected_digest=None,
        *,
        protection_id=None,
    ):
        with self.store.exclusive():
            job = self.job(job_id)
            if job["kind"] == "imported":
                raise ValueError(
                    "Imported archives are read-only. Prepare a restore instead."
                )
            if job["status"] in ("planning", "planning_failed"):
                raise ValueError("This plan is incomplete. Prepare a new plan.")
            if not job["plan_digest"] or job["plan_digest"] != self.plan_digest(job_id):
                raise ValueError("Plan integrity check failed. Prepare a new plan.")
            if json.loads(job["policy"] or "{}").get("protection") != protection_id:
                raise ValueError(
                    "Review and approve this batch in Studio protection plans."
                )
            if expected_digest is not None and expected_digest != job["plan_digest"]:
                raise ValueError(
                    "The reviewed plan differs from this job. Review it again."
                )
            if not job["approved"]:
                if job["expires"] < now():
                    raise ValueError("This plan expired. Prepare a fresh plan.")
                if not approve:
                    raise ValueError(
                        "Review this plan and explicitly approve it before copying."
                    )
                policy = json.loads(job["policy"])
                if job["kind"] == "archive" and (
                    self.store.latest_scan(job["project"])["id"] != policy.get("scan")
                    or self.store.project(job["project"])["root"] != job["source"]
                ):
                    raise ValueError("The project was updated. Prepare a new plan.")
                with self.store.connect() as db:
                    db.execute("UPDATE jobs SET approved=? WHERE id=?", (now(), job_id))
                    db.execute(
                        "INSERT INTO events(job,created,action,detail) VALUES (?,?,?,?)",
                        (
                            job_id,
                            now(),
                            "approved",
                            "Local account " + getpass.getuser(),
                        ),
                    )
            self.store.execute(
                "UPDATE jobs SET status='running',error='',verified=NULL WHERE id=?",
                (job_id,),
            )
            try:
                if job["kind"] == "rebuild":
                    sources = self._rebuild_sources(job)
                else:
                    source = resolved_root(Path(job["source"]))
                    if identity(source) != json.loads(job["location"])["source"]:
                        raise ValueError("Source location identity changed.")
                target = self._location(job, create=True)
                staging = target / ".file-organiser-staging"
                if staging.is_symlink():
                    raise ValueError("Staging directory became a symlink.")
                staging.mkdir(mode=0o700, exist_ok=True)
                # Test exclusive publication support before copying user data.
                probe = staging / ("probe-" + uuid.uuid4().hex)
                linked = probe.with_suffix(".link")
                try:
                    probe.touch(exist_ok=False)
                    os.link(probe, linked)
                finally:
                    probe.unlink(missing_ok=True)
                    linked.unlink(missing_ok=True)
                for row in self.operations(job_id):
                    if cancelled():
                        raise InterruptedError("Operation paused.")
                    if self._location(job) != target:
                        raise ValueError("Archive location changed.")
                    if job["kind"] == "rebuild":
                        stamp = json.loads(row["fingerprint"])
                        archive, source, expected = sources[stamp["archive"]]
                        if (
                            self._location(archive) != source
                            or identity(source) != expected
                        ):
                            raise ValueError(
                                "A source archive changed during the rebuild."
                            )
                        row["fingerprint"] = json.dumps(stamp["stat"])
                    self._copy(job, row, source, target, staging, cancelled, checkpoint)
                self._location(job)
                self.store.execute(
                    "UPDATE jobs SET status='verified',verified=?,error='' WHERE id=?",
                    (now(), job_id),
                )
                self.store.event(
                    job_id,
                    "verified",
                    "Every included file independently read and SHA-256 checked.",
                )
            except BaseException as error:
                state = (
                    "paused"
                    if isinstance(error, (InterruptedError, KeyboardInterrupt))
                    else "attention"
                )
                self.store.execute(
                    "UPDATE jobs SET status=?,error=?,verified=NULL WHERE id=?",
                    (state, str(error), job_id),
                )
                self.store.event(job_id, state, str(error))
                raise
        return self.job(job_id)

    def _copy(self, job, row, source, target, staging, cancelled, checkpoint):
        job_id = job["id"]
        final = validate_destination_path(
            target, target / row["path"], allow_existing=True
        )
        part = validate_destination_path(
            target,
            staging / (hashlib.sha256(row["path"].encode()).hexdigest() + ".part"),
            allow_existing=True,
        )
        if final.exists():
            if row["state"] not in ("publishing", "verified", "mismatch"):
                raise ValueError(f"Unexpected destination file: {row['path']}")
            if digest_file(final, cancelled) != row["digest"]:
                self._state(job_id, row["path"], "mismatch")
                raise ValueError(f"Destination verification failed: {row['path']}")
            self._state(job_id, row["path"], "verified")
            if part.exists() and os.path.samefile(part, final):
                part.unlink()
                sync_directory(staging)
            return
        origin = validate_source_path(source, source / row["path"])
        if fingerprint(origin) != json.loads(row["fingerprint"]):
            raise ValueError(f"Source changed since approval: {row['path']}")
        final.parent.mkdir(parents=True, exist_ok=True)
        validate_destination_path(target, final)
        if part.exists():
            if row["state"] not in ("copying", "publishing"):
                raise ValueError("Unexpected staging file. Review the destination.")
            part.unlink()
        self._state(job_id, row["path"], "copying")
        checkpoint("copying", row["path"])
        digest = hashlib.sha256()
        descriptor = os.open(origin, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as reader, part.open("xb") as writer:
            info = os.fstat(reader.fileno())
            if [info.st_dev, info.st_ino, info.st_size] != json.loads(
                row["fingerprint"]
            )[:3]:
                raise ValueError("Source identity changed before copying.")
            while True:
                if cancelled():
                    raise InterruptedError("Operation paused.")
                chunk = reader.read(BLOCK)
                if not chunk:
                    break
                writer.write(chunk)
                digest.update(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        if digest.hexdigest() != row["digest"] or fingerprint(origin) != json.loads(
            row["fingerprint"]
        ):
            raise ValueError(f"Source changed during copy: {row['path']}")
        if digest_file(part, cancelled) != row["digest"]:
            raise ValueError(f"Staged file verification failed: {row['path']}")
        self._state(job_id, row["path"], "publishing")
        checkpoint("publishing", row["path"])
        validate_destination_path(target, final)
        os.link(part, final)
        sync_directory(final.parent)
        checkpoint("published", row["path"])
        part.unlink()
        sync_directory(staging)
        validate_source_path(target, final)
        if digest_file(final, cancelled) != row["digest"]:
            self._state(job_id, row["path"], "mismatch")
            raise ValueError(f"Published file verification failed: {row['path']}")
        self._state(job_id, row["path"], "verified")
        checkpoint("verified", row["path"])

    def verify(
        self, job_id, cancelled=lambda: False, *, expected_plan=None, progress=None
    ):
        with self.store.exclusive():
            job = self.job(job_id)
            if expected_plan is not None:
                if expected_plan != job["plan_digest"]:
                    raise ValueError("Archive plan changed since the check was queued.")
            if not job["approved"]:
                raise ValueError("This archive has not been copied.")
            if job["plan_digest"] != self.plan_digest(job_id):
                self.store.execute(
                    "UPDATE jobs SET status='attention',verified=NULL,error='Plan integrity check failed.' WHERE id=?",
                    (job_id,),
                )
                raise ValueError("Plan integrity check failed.")
            # Keep the previous observation if the destination is disconnected.
            # An unexpected folder identity or invalid marker still fails verification.
            if expected_plan is not None:
                try:
                    Path(job["destination"]).lstat()
                except FileNotFoundError as exc:
                    raise ArchiveUnavailable(
                        "Destination offline. Reconnect it and retry."
                    ) from exc
            self.store.execute(
                "UPDATE jobs SET status='verifying',verified=NULL,error='' WHERE id=?",
                (job_id,),
            )
            failures = []
            try:
                target = self._location(job)
                for index, row in enumerate(self.operations(job_id), 1):
                    if cancelled():
                        raise InterruptedError("Verification paused.")
                    try:
                        path = validate_source_path(target, target / row["path"])
                        if digest_file(path, cancelled) != row["digest"]:
                            raise ValueError("SHA-256 mismatch")
                        self._state(job_id, row["path"], "verified")
                    except (ValueError, OSError) as error:
                        if isinstance(error, InterruptedError):
                            raise
                        self._state(job_id, row["path"], "mismatch")
                        failures.append(row["path"])
                    if progress and (
                        index == 1 or index % 100 == 0 or index == job["files"]
                    ):
                        progress(index)
                if failures:
                    raise ValueError(
                        f"{len(failures)} files failed verification. First failure: {failures[0]}"
                    )
                self.store.execute(
                    "UPDATE jobs SET status='verified',verified=? WHERE id=?",
                    (now(), job_id),
                )
                self.store.event(
                    job_id, "verified", "Fresh destination SHA-256 verification"
                )
            except BaseException as error:
                state = (
                    "paused"
                    if isinstance(error, (InterruptedError, KeyboardInterrupt))
                    else "attention"
                )
                self.store.execute(
                    "UPDATE jobs SET status=?,error=? WHERE id=?",
                    (state, str(error), job_id),
                )
                self.store.event(job_id, "verification failed", str(error))
                raise
        return self.job(job_id)

    def manifest(self, job_id):
        job = self.job(job_id)
        return {
            "schema": "file-organiser.archive-manifest.v1",
            "job": job,
            "files": list(self.operations(job_id)),
            "exclusions": self.store.query(
                "SELECT path,reason FROM exclusions WHERE job=? ORDER BY path",
                (job_id,),
            ),
            "events": self.store.query(
                "SELECT created,action,detail FROM events WHERE job=? ORDER BY seq",
                (job_id,),
            ),
            "privacy": "Private manifest includes file paths. Verification describes a recorded observation.",
        }

    def report_fields(self, job_id, include_label=True):
        job = self.job(job_id)
        project = self.store.project(job["project"])
        complete = (
            job["status"] == "verified"
            and job["completed"] == job["files"]
            and job["verified"]
        )
        if complete and self.plan_digest(job_id) != job["plan_digest"]:
            raise ValueError(
                "Inconsistent manifest. Verify the archive before exporting."
            )
        restore = self.store.query(
            """SELECT verified,completed FROM (
            SELECT j.verified AS verified,COUNT(*) AS completed FROM jobs j JOIN operations o ON j.id=o.job
            WHERE j.parent=? AND j.status='verified' AND j.verified IS NOT NULL
            GROUP BY j.id ORDER BY j.verified DESC LIMIT 1)""",
            (job_id,),
        )
        values = [
            ("Operation", job["kind"]),
            ("Status", job["status"]),
            ("Files with recorded checks", f"{job['completed']} of {job['files']}"),
            ("Bytes included", job["bytes"]),
            ("Verified at", job["verified"] if complete else "Verification incomplete"),
            ("Method", "Independent SHA-256 destination reads"),
            ("Excluded files", json.loads(job["policy"]).get("excluded_files", 0)),
            ("Plan fingerprint", job["plan_digest"] or "Incomplete"),
            ("Job ID", job_id),
        ]
        policy = json.loads(job["policy"])
        if policy.get("map_digest"):
            values.extend(
                [
                    ("Source", "Private recovery map"),
                    ("Failed copies encountered", policy.get("failed_copies", 0)),
                ]
            )
        if policy.get("partial_recovery"):
            values.append(
                (
                    "Scope",
                    "Partial recovery. Only the verified subset of the milestone is included.",
                )
            )
        elif job["kind"] == "rebuild":
            values.extend(
                [
                    ("Scope", "All recorded regular files in the selected scan"),
                    ("Inventory observed", policy.get("observed", "Unavailable")),
                    ("Source archives", len(policy.get("sources", {}))),
                    (
                        "Archives skipped during planning",
                        len(policy.get("skipped", [])),
                    ),
                ]
            )
        elif policy.get("protection") or policy.get("targeted"):
            values.append(
                (
                    "Scope",
                    "Targeted protection selection. Other project files may be excluded.",
                )
            )
        elif policy.get("gaps_only"):
            values.append(
                ("Scope", "Previously uncovered files only. This is a partial archive.")
            )
        elif policy.get("since") or policy.get("changes_only"):
            values.append(
                (
                    "Scope",
                    "Added or metadata-changed files only. This is a partial archive.",
                )
            )
        if include_label:
            values.insert(0, ("Project", project["label"]))
        if job["parent"]:
            values.append(("Source job", job["parent"]))
        if restore:
            values.append(
                (
                    "Latest verified restore",
                    f"{restore[0]['completed']} of {job['files']} files at {restore[0]['verified']}",
                )
            )
        return values

    def receipt(self, job_id, include_label=True):
        values = self.report_fields(job_id, include_label)
        rows = "".join(
            f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>"
            for k, v in values
        )
        return (
            '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>Project archive verification</title><style>body{max-width:760px;margin:40px auto;padding:20px;font:16px/1.6 system-ui;color:#25382c}h1{font:normal clamp(32px,5vw,50px)/1.1 Georgia,serif}header{color:#355a41;letter-spacing:.12em;font-size:13px;font-weight:bold;border-top:5px solid;padding-top:18px}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:12px;border-bottom:1px solid #d6dbce}th{width:34%}td{overflow-wrap:anywhere}p{color:#465449;font-size:14px}@media(max-width:540px){th,td{display:block;width:auto;padding:5px}th{border:0}}</style>"
            "<header>FILE ORGANISER / HANDOFF</header><h1>Project archive verification</h1><table>"
            + rows
            + "</table><p>Results describe the included files at the recorded time. Files changed later require verification again. Logical file sizes are reported. This copy workflow preserves file contents; timestamps, permissions, ACLs and extended attributes are outside its verification scope.</p></html>"
        )
