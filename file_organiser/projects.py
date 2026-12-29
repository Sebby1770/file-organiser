"""Local project inventory and durable records shared by desktop and CLI."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from functools import lru_cache
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .rules import DEFAULT_RULES, category_for_path
from .safety import (
    resolved_root,
    validate_source_path,
    ensure_no_symlink_components,
    is_within,
)
from .scan_report import storage_snapshot


# A missing side is NULL, distinct from a zero-length file. Keep the path
# predicate literal so %, _ and user-supplied text are not wildcard patterns.
_CHANGES = """
WITH differences AS (
    SELECT a.path, CASE WHEN b.path IS NULL THEN 'added' ELSE 'metadata changed' END AS change,
           b.size AS before_size, a.size AS after_size
    FROM files a LEFT JOIN files b ON b.scan=:before AND b.path=a.path
    WHERE a.scan=:after AND (b.path IS NULL OR a.fingerprint!=b.fingerprint)
      AND (:search='' OR instr(lower(a.path),lower(:search))>0)
    UNION ALL
    SELECT b.path,'removed',b.size,NULL FROM files b
    WHERE b.scan=:before AND NOT EXISTS (
        SELECT 1 FROM files a WHERE a.scan=:after AND a.path=b.path
    ) AND (:search='' OR instr(lower(b.path),lower(:search))>0)
)
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def fingerprint(path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def data_directory():
    override = os.environ.get("FILE_ORGANISER_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "FileOrganiser"
    return Path.home() / ".local" / "share" / "file-organiser"


class ProjectStore:
    def __init__(self, directory=None):
        self.directory = Path(directory or data_directory()).resolve()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = self.directory / "projects.sqlite3"
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 3:
                raise ValueError(
                    "This project database needs a newer File Organiser version."
                )
            db.executescript("""
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, label TEXT NOT NULL, root TEXT UNIQUE NOT NULL,
                    created TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS scans (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, created TEXT NOT NULL,
                    status TEXT NOT NULL, errors TEXT NOT NULL DEFAULT '[]');
                CREATE TABLE IF NOT EXISTS files (
                    scan TEXT NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL,
                    fingerprint TEXT NOT NULL, category TEXT NOT NULL,
                    PRIMARY KEY (scan,path));
                CREATE INDEX IF NOT EXISTS scans_project ON scans(project,created);
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, kind TEXT NOT NULL,
                    source TEXT NOT NULL, destination TEXT NOT NULL, location TEXT NOT NULL,
                    created TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                    verified TEXT, approved TEXT, parent TEXT);
                CREATE TABLE IF NOT EXISTS operations (
                    job TEXT NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL,
                    fingerprint TEXT NOT NULL, digest TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(job,path));
                CREATE INDEX IF NOT EXISTS verified_operations_by_path
                    ON operations(path) WHERE state='verified';
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, job TEXT NOT NULL,
                    created TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_job ON events(job,seq);
                CREATE INDEX IF NOT EXISTS jobs_project ON jobs(project,created);
                CREATE TABLE IF NOT EXISTS exclusions (
                    job TEXT NOT NULL, path TEXT NOT NULL, reason TEXT NOT NULL,
                    PRIMARY KEY(job,path));
                CREATE TABLE IF NOT EXISTS handoffs (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, created TEXT NOT NULL,
                    title TEXT NOT NULL, files INTEGER NOT NULL, bytes INTEGER NOT NULL,
                    plan TEXT NOT NULL, plan_digest TEXT NOT NULL, status TEXT NOT NULL,
                    review_token TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS handoff_reviews (
                    handoff TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,
                    reviewer TEXT NOT NULL, checked INTEGER NOT NULL,
                    approved INTEGER NOT NULL, changes INTEGER NOT NULL, pending INTEGER NOT NULL,
                    payload BLOB NOT NULL, PRIMARY KEY (handoff,id));
                CREATE INDEX IF NOT EXISTS handoff_reviews_created
                    ON handoff_reviews(handoff,created);
                CREATE TABLE IF NOT EXISTS handoff_checkpoints (
                    handoff TEXT PRIMARY KEY, owner TEXT NOT NULL,
                    pending TEXT, written INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS handoff_zip_checkpoints (
                    handoff TEXT PRIMARY KEY, plan_digest TEXT NOT NULL, destination TEXT NOT NULL,
                    owner TEXT NOT NULL, stage TEXT NOT NULL, identity TEXT NOT NULL, digest TEXT);
                CREATE INDEX IF NOT EXISTS handoffs_project ON handoffs(project,created);
                CREATE TABLE IF NOT EXISTS protection_plans (
                    id TEXT PRIMARY KEY, created TEXT NOT NULL, updated TEXT NOT NULL,
                    digest TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS check_runs (
                    id TEXT PRIMARY KEY, created TEXT NOT NULL, updated TEXT NOT NULL,
                    status TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS check_items (
                    run TEXT NOT NULL, position INTEGER NOT NULL, job TEXT NOT NULL,
                    digest TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                    files INTEGER NOT NULL, bytes INTEGER NOT NULL, checked TEXT,
                    PRIMARY KEY(run,position), UNIQUE(run,job));
                CREATE TABLE IF NOT EXISTS milestones (
                    scan TEXT PRIMARY KEY, label TEXT NOT NULL, note TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS scan_details (
                    scan TEXT PRIMARY KEY, root TEXT NOT NULL, location TEXT NOT NULL,
                    scope TEXT NOT NULL, groups_json TEXT NOT NULL);
            """)
            if not any(
                r["name"] == "review_token"
                for r in db.execute("PRAGMA table_info(handoffs)")
            ):
                db.execute(
                    "ALTER TABLE handoffs ADD COLUMN review_token TEXT NOT NULL DEFAULT ''"
                )
            db.execute(
                "CREATE INDEX IF NOT EXISTS handoffs_review_token ON handoffs(review_token)"
            )
            # Preserve existing copy checkpoints from the single-table preview.
            if any(
                r["name"] == "written"
                for r in db.execute("PRAGMA table_info(handoffs)")
            ):
                db.execute("""INSERT OR IGNORE INTO handoff_checkpoints(handoff,owner,pending,written)
                              SELECT id,owner,pending,written FROM handoffs WHERE owner IS NOT NULL""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
            for name, declaration in [
                ("policy", "TEXT NOT NULL DEFAULT '{}'"),
                ("plan_digest", "TEXT"),
                ("expires", "TEXT"),
            ]:
                if name not in columns:
                    db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {declaration}")
            db.execute("PRAGMA user_version=3")
        if os.name != "nt":
            self.database.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def exclusive(self, *, checks=False):
        """An OS-held lock releases automatically after process termination."""
        lock = "archive-checks.lock" if checks else "operations.lock"
        with (self.directory / lock).open("a+b") as handle:
            if os.name == "nt":
                import msvcrt

                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise ValueError("Another project operation is running.") from exc
            else:
                import fcntl

                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise ValueError("Another project operation is running.") from exc
            try:
                yield
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def query(self, sql, params=()):
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, params)]

    def execute(self, sql, params=()):
        with self.connect() as db:
            db.execute(sql, params)

    def project(self, project_id):
        rows = self.query("SELECT * FROM projects WHERE id=?", (project_id,))
        if not rows:
            raise ValueError("Project not found.")
        return rows[0]

    def register(self, root, label=""):
        if not str(root).strip():
            raise ValueError("Choose a project folder.")
        root = resolved_root(Path(root))
        if (
            root == self.directory
            or root in self.directory.parents
            or self.directory in root.parents
        ):
            raise ValueError("Choose a project outside the application data directory.")
        label = str(label).strip() or root.name
        if len(label) > 120:
            raise ValueError("Use a project label of at most 120 characters.")
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM projects WHERE root=?", (str(root),)
            ).fetchone()
            if row:
                return dict(row)
            project_id = uuid.uuid4().hex
            db.execute(
                "INSERT INTO projects VALUES (?,?,?,?)",
                (project_id, label, str(root), now()),
            )
        return self.project(project_id)

    def projects(self):
        return self.query("SELECT * FROM projects ORDER BY created DESC")

    def update_project(self, project_id, label, root=None):
        current = self.project(project_id)
        label = label.strip()
        if not label or len(label) > 120:
            raise ValueError("Use a project name between 1 and 120 characters.")
        folder = resolved_root(Path(root)) if root else Path(current["root"])
        if is_within(folder, self.directory) or is_within(self.directory, folder):
            raise ValueError("Choose a project outside application data.")
        with self.exclusive():
            try:
                self.execute(
                    "UPDATE projects SET label=?,root=? WHERE id=?",
                    (label, str(folder), project_id),
                )
            except sqlite3.IntegrityError as error:
                raise ValueError("This folder is already registered.") from error
        return self.project(project_id)

    def milestone(self, project_id, scan_id, label, note):
        if len(label) > 120 or len(note) > 2000:
            raise ValueError(
                "Use up to 120 characters for a milestone and 2000 for its notes."
            )
        if not self.query(
            "SELECT id FROM scans WHERE id=? AND project=? AND status IN ('complete','partial')",
            (scan_id, project_id),
        ):
            raise ValueError("Choose a completed project scan.")
        self.execute(
            "INSERT OR REPLACE INTO milestones VALUES (?,?,?)",
            (scan_id, label.strip(), note.strip()),
        )

    def timeline(self, project_id):
        return self.query(
            """SELECT s.id,s.created,s.status,m.label,m.note,d.scope,d.root,d.location
            FROM scans s LEFT JOIN milestones m ON m.scan=s.id
            LEFT JOIN scan_details d ON d.scan=s.id WHERE s.project=?
            AND (m.label!='' OR s.id IN (
                SELECT id FROM scans WHERE project=? ORDER BY created DESC,rowid DESC LIMIT 100
            ) OR s.id IN (
                SELECT id FROM scans WHERE project=? AND status IN ('complete','partial')
                ORDER BY created DESC,rowid DESC LIMIT 2
            ))
            ORDER BY s.created DESC,s.rowid DESC""",
            (project_id, project_id, project_id),
        )

    def latest_scan(self, project_id):
        rows = self.query(
            "SELECT * FROM scans WHERE project=? AND status IN ('complete','partial') ORDER BY created DESC,rowid DESC LIMIT 1",
            (project_id,),
        )
        return rows[0] if rows else None

    def scan(
        self,
        project_id,
        cancelled=lambda: False,
        subtree=None,
        progress=lambda count: None,
    ):
        with self.exclusive():
            root = resolved_root(Path(self.project(project_id)["root"]))
            location = identity(root)
            # Only a completed recovery registered at its exact target owns a
            # marker here. User-created files with this name must remain visible.
            owner = root.name.removeprefix("FileOrganiser-")
            owned = root.name.startswith("FileOrganiser-") and self.query(
                """SELECT id FROM jobs WHERE id=? AND project=? AND destination=?
                   AND kind='rebuild' AND status='verified' AND verified IS NOT NULL""",
                (owner, project_id, str(root.parent)),
            )
            start = root
            scope = ""
            if subtree:
                relative = Path(subtree)
                if (
                    relative.is_absolute()
                    or ".." in relative.parts
                    or not relative.parts
                ):
                    raise ValueError("Choose a relative project subfolder.")
                start = root / relative
                ensure_no_symlink_components(root, start, include_leaf=True)
                if not start.is_dir() or not is_within(start, root):
                    raise ValueError("Choose an existing project subfolder.")
                scope = relative.as_posix()
                previous = self.latest_scan(project_id)
                details = (
                    self.query(
                        "SELECT * FROM scan_details WHERE scan=?", (previous["id"],)
                    )
                    if previous
                    else []
                )
                if (
                    not details
                    or json.loads(details[0]["location"]) != location
                    or previous["status"] != "complete"
                ):
                    raise ValueError(
                        "Run a complete scan before refreshing a subfolder."
                    )
            scan_id = uuid.uuid4().hex
            self.execute(
                "INSERT INTO scans(id,project,created,status) VALUES (?,?,?,?)",
                (scan_id, project_id, now(), "running"),
            )
            errors = []
            count = 0
            batch = []
            indexed = 0

            def record_error(error):
                nonlocal count
                count += 1
                if len(errors) < 100:
                    errors.append(str(error))

            try:
                if scope:
                    prefix = scope + "/"
                    self.execute(
                        """INSERT INTO files SELECT ?,path,size,fingerprint,category FROM files
                        WHERE scan=? AND path!=? AND substr(path,1,?)!=?""",
                        (scan_id, previous["id"], scope, len(prefix), prefix),
                    )
                for directory, dirs, names in os.walk(
                    start, followlinks=False, onerror=record_error
                ):
                    if cancelled():
                        raise InterruptedError("Scan cancelled.")
                    parent = Path(directory)
                    for name in list(dirs):
                        path = parent / name
                        if (
                            path.is_symlink()
                            or getattr(path, "is_junction", lambda: False)()
                        ):
                            record_error(
                                ValueError(
                                    f"Symlink directory excluded: {path.relative_to(root)}"
                                )
                            )
                            dirs.remove(name)
                    for name in names:
                        if cancelled():
                            raise InterruptedError("Scan cancelled.")
                        path = parent / name
                        try:
                            validate_source_path(root, path)
                            observed = fingerprint(path)
                            if (
                                owned
                                and parent == root
                                and name == ".file-organiser-owner"
                                and observed[2] == 32
                                and path.read_bytes() == owner.encode("ascii")
                            ):
                                continue
                            indexed += 1
                            if indexed == 1 or indexed % 100 == 0:
                                progress(indexed)
                            batch.append(
                                (
                                    scan_id,
                                    path.relative_to(root).as_posix(),
                                    observed[2],
                                    json.dumps(observed),
                                    category_for_path(path, DEFAULT_RULES),
                                )
                            )
                        except (OSError, ValueError) as exc:
                            record_error(exc)
                        if len(batch) >= 500:
                            with self.connect() as db:
                                db.executemany(
                                    "INSERT INTO files VALUES (?,?,?,?,?)", batch
                                )
                            batch.clear()
                with self.connect() as db:
                    db.executemany("INSERT INTO files VALUES (?,?,?,?,?)", batch)
                    if identity(root) != location:
                        raise ValueError("Project location changed during scan.")
                    groups = [
                        dict(row)
                        for row in db.execute(
                            "SELECT category AS type,COUNT(*) AS files,SUM(size) AS bytes FROM files WHERE scan=? GROUP BY category ORDER BY category",
                            (scan_id,),
                        )
                    ]
                    db.execute(
                        "INSERT INTO scan_details VALUES (?,?,?,?,?)",
                        (
                            scan_id,
                            str(root),
                            json.dumps(location),
                            scope,
                            json.dumps(groups),
                        ),
                    )
                    db.execute(
                        "UPDATE scans SET status=?,errors=? WHERE id=?",
                        (
                            "partial" if count else "complete",
                            json.dumps({"count": count, "messages": errors}),
                            scan_id,
                        ),
                    )
            except BaseException:
                self.execute(
                    "UPDATE scans SET status='interrupted' WHERE id=?", (scan_id,)
                )
                raise
        return self.scan_summary(scan_id)

    def scan_summary(self, scan_id):
        rows = self.query("SELECT * FROM scans WHERE id=?", (scan_id,))
        if not rows:
            raise ValueError("Scan not found.")
        result = rows[0]
        result["coverage"] = json.loads(result.pop("errors"))
        details = self.query("SELECT * FROM scan_details WHERE scan=?", (scan_id,))
        result["scope"] = details[0]["scope"] if details else ""
        result["groups"] = (
            json.loads(details[0]["groups_json"])
            if details
            else self.query(
                "SELECT category AS type,COUNT(*) AS files,SUM(size) AS bytes FROM files WHERE scan=? GROUP BY category ORDER BY category",
                (scan_id,),
            )
        )
        result["files"] = sum(row["files"] for row in result["groups"])
        result["bytes"] = sum(row["bytes"] for row in result["groups"])
        return result

    def files(self, project_id, search="", offset=0):
        scan = self.latest_scan(project_id)
        if not scan:
            return {"rows": [], "total": 0, "scan": None}
        offset = max(0, int(offset))
        pattern = (
            "%"
            + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            + "%"
        )
        params = (scan["id"], pattern)
        condition = "scan=? AND path LIKE ? ESCAPE '\\'"
        summary = self.scan_summary(scan["id"])
        # The composite (scan,path) index can count and locate the first hit
        # without loading metadata. Avoid a second full pass for rare terms.
        total, first = summary["files"], ""
        if search:
            bounds = self.query(
                "SELECT COUNT(*) AS n,MIN(path) AS first FROM files WHERE " + condition,
                params,
            )[0]
            total, first = bounds["n"], bounds["first"]
        rows = []
        if offset < total:
            rows = self.query(
                "SELECT path,size,category FROM files WHERE "
                + condition
                + " AND path>=? ORDER BY path LIMIT ? OFFSET ?",
                (*params, first, min(100, total - offset), offset),
            )
        return {"rows": rows, "total": total, "scan": summary}

    def comparison_pair(self, project_id, since=None, until=None):
        """Resolve two finished observations in the same project, oldest first."""

        def observation(scan_id, before=None):
            condition, params = "", [project_id]
            if scan_id is not None:
                condition = " AND s.id=?"
                params.append(scan_id)
            elif before:
                condition = " AND (s.created,s.rowid)<(?,?)"
                params.extend((before["created"], before["seq"]))
            rows = self.query(
                """SELECT s.id,s.rowid AS seq,s.created,s.status,d.scope,d.root,d.location
                FROM scans s LEFT JOIN scan_details d ON d.scan=s.id
                WHERE s.project=? AND s.status IN ('complete','partial')"""
                + condition
                + " ORDER BY s.created DESC,s.rowid DESC LIMIT 1",
                params,
            )
            if scan_id is not None and not rows:
                raise ValueError("Choose a completed scan of this project.")
            return rows[0] if rows else None

        end = observation(until)
        start = observation(since, end) if end or since is not None else None
        if not start or not end:
            return None
        if (start["created"], start["seq"]) >= (end["created"], end["seq"]):
            raise ValueError("Choose a baseline earlier than the comparison scan.")
        return start, end

    @staticmethod
    def full_pair(start, end):
        return bool(
            start["location"]
            and start["location"] == end["location"]
            and start["root"] == end["root"]
            and all(s["status"] == "complete" and not s["scope"] for s in (start, end))
        )

    def changes(self, project_id, since=None, until=None, search="", kind="", offset=0):
        if kind not in ("", "added", "removed", "metadata changed"):
            raise ValueError("Choose added, removed or metadata changed.")
        offset = max(0, int(offset))
        pair = self.comparison_pair(project_id, since, until)
        if not pair:
            return {
                "rows": [],
                "more": False,
                "total": 0,
                "counts": {},
                "message": "Complete two scans to compare observations.",
            }
        start, end = pair
        before, after = start["id"], end["id"]
        counts, net, copy_bytes = self._change_totals(before, after, search)
        total = counts[kind] if kind else sum(counts.values())
        rows = []
        if offset < total:
            rows = [
                row.copy()
                for row in self._change_page(before, after, search, kind, offset)
            ]
        full = self.full_pair(start, end)
        return {
            "rows": rows,
            "total": total,
            "counts": counts.copy(),
            "since": before,
            "until": after,
            "full_pair": full,
            "net_bytes": net,
            "copy_bytes": copy_bytes,
            "more": offset + len(rows) < total,
            "message": (
                "Compared file metadata. Matching metadata does not prove equal content."
                if full
                else "Partial coverage, a subfolder refresh or a different location can make changes appear incomplete. Missing paths may still exist."
            ),
        }

    @lru_cache(maxsize=16)
    def _change_page(self, before, after, search, kind, offset):
        return self.query(
            _CHANGES
            + """SELECT * FROM differences
                WHERE (:kind='' OR change=:kind)
                ORDER BY path LIMIT 100 OFFSET :offset""",
            dict(before=before, after=after, search=search, kind=kind, offset=offset),
        )

    @lru_cache(maxsize=32)
    def _change_totals(self, before, after, search):
        # Both generations are immutable. Keep the totals, never the file list.
        rows = self.query(
            _CHANGES
            + """SELECT change,COUNT(*) AS n,
                SUM(COALESCE(after_size,0)) AS included,
                SUM(COALESCE(after_size,0)-COALESCE(before_size,0)) AS delta
                FROM differences GROUP BY change""",
            dict(before=before, after=after, search=search),
        )
        counts = {"added": 0, "metadata changed": 0, "removed": 0}
        counts.update((r["change"], r["n"]) for r in rows)
        return counts, sum(r["delta"] for r in rows), sum(r["included"] for r in rows)

    def event(self, job_id, action, detail=""):
        self.execute(
            "INSERT INTO events(job,created,action,detail) VALUES (?,?,?,?)",
            (job_id, now(), action, detail),
        )

    def storage_snapshot(self, project_id, scan_id=None):
        scan = self.latest_scan(project_id)
        if not scan:
            raise ValueError("Scan the project first.")
        summary = self.scan_summary(scan_id or scan["id"])
        if (
            summary["project"] != project_id
            or summary["status"] not in ("complete", "partial")
            or summary["scope"]
        ):
            raise ValueError("Choose a full traversal for this snapshot.")
        return storage_snapshot(
            {
                "captured_at": summary["created"],
                "errors": summary["coverage"]["count"],
                "categories": [
                    {
                        "category": row["type"],
                        "size": row["bytes"],
                        "files": row["files"],
                    }
                    for row in summary["groups"]
                ],
            }
        )
