"""Explicit, durable batches of archive checks. A batch never starts on launch."""

from __future__ import annotations

import uuid

from .archives import ArchiveService, ArchiveUnavailable
from .projects import now


class ArchiveChecks:
    def __init__(self, store):
        self.store = store
        self.service = ArchiveService(store)

    def reconcile(self):
        # A crashed process releases both OS locks. A second desktop must
        # never mark another process's live run as interrupted.
        with self.store.exclusive(checks=True):
            with self.store.connect() as db:
                db.execute(
                    "UPDATE check_items SET status='pending' WHERE status='checking'"
                )
                db.execute(
                    "UPDATE check_runs SET status='paused',updated=? WHERE status='running'",
                    (now(),),
                )

    def history(self):
        return self.store.query("""SELECT r.*,COUNT(*) AS archives,SUM(i.files) AS files,SUM(i.bytes) AS bytes,
                SUM(i.status='passed') AS passed, SUM(i.status='failed') AS failed,
                SUM(i.status='offline') AS offline
                FROM check_runs r JOIN check_items i ON i.run=r.id
                GROUP BY r.id ORDER BY r.updated DESC,r.rowid DESC LIMIT 25""")

    def detail(self, run):
        rows = self.store.query("SELECT * FROM check_runs WHERE id=?", (run,))
        if not rows:
            raise ValueError("Check run not found.")
        items = self.store.query(
            """SELECT i.position,i.job,i.status,i.error,i.files,i.bytes,i.checked,
                    j.project,p.label,j.destination FROM check_items i
                    LEFT JOIN jobs j ON i.job=j.id LEFT JOIN projects p ON j.project=p.id
                    WHERE i.run=? ORDER BY i.position""",
            (run,),
        )
        return {**rows[0], "kind": "archive-checks", "items": items}

    def create(self, targets):
        if not isinstance(targets, list) or not 1 <= len(targets) <= 1000:
            raise ValueError("Select between 1 and 1,000 archives.")
        seen = set()
        run = uuid.uuid4().hex
        created = now()
        with self.store.connect() as db:
            db.execute(
                "INSERT INTO check_runs VALUES(?,?,?,'ready')", (run, created, created)
            )
            for i, target in enumerate(targets):
                if not isinstance(target, dict) or not isinstance(
                    target.get("job"), str
                ):
                    raise ValueError("Invalid check selection.")
                key = target["job"]
                if key in seen:
                    raise ValueError("An archive is listed twice.")
                seen.add(key)
                row = db.execute(
                    """SELECT j.plan_digest, COUNT(*) AS files, SUM(o.size) AS bytes
                        FROM jobs j JOIN operations o ON j.id=o.job
                        WHERE j.id=? AND j.status='verified' AND j.verified IS NOT NULL AND j.approved IS NOT NULL
                            AND j.kind IN ('archive','rebuild','imported')
                        GROUP BY j.id""",
                    (key,),
                ).fetchone()
                if (
                    not row
                    or not row["plan_digest"]
                    or row["plan_digest"] != target.get("plan_digest")
                ):
                    raise ValueError(
                        "Archive selection changed. Refresh and review the list again."
                    )
                db.execute(
                    "INSERT INTO check_items(run,position,job,digest,status,files,bytes) VALUES(?,?,?,?,'pending',?,?)",
                    (run, i, key, row["plan_digest"], row["files"], row["bytes"]),
                )
        return run

    def run(self, run, cancelled=lambda: False, progress=lambda n: None):
        with self.store.exclusive(checks=True):
            batch = self.detail(run)
            if batch["status"] == "complete":
                return batch
            self.store.execute(
                "UPDATE check_runs SET status='running',updated=? WHERE id=?",
                (now(), run),
            )
            completed = 0

            def report(index):
                nonlocal examined
                examined = index
                progress(completed + examined)

            try:
                items = self.store.query(
                    "SELECT * FROM check_items WHERE run=? ORDER BY position", (run,)
                )
                for row in items:
                    if row["status"] == "passed":
                        continue
                    if cancelled():
                        raise InterruptedError
                    self.store.execute(
                        "UPDATE check_items SET status='checking',error='',checked=NULL WHERE run=? AND position=?",
                        (run, row["position"]),
                    )
                    status, error, examined = "passed", "", 0
                    try:
                        self.service.verify(
                            row["job"],
                            cancelled,
                            expected_plan=row["digest"],
                            progress=report,
                        )
                    except InterruptedError:
                        raise
                    except ArchiveUnavailable as exc:
                        status, error = "offline", str(exc)
                    except (OSError, ValueError) as exc:
                        status, error = "failed", str(exc)
                    self.store.execute(
                        "UPDATE check_items SET status=?,error=?,checked=? WHERE run=? AND position=?",
                        (status, error, now(), run, row["position"]),
                    )
                    completed += examined
                outstanding = self.store.query(
                    "SELECT 1 FROM check_items WHERE run=? AND status!='passed' LIMIT 1",
                    (run,),
                )
                outcome = "attention" if outstanding else "complete"
            except BaseException as exc:
                with self.store.connect() as db:
                    db.execute(
                        "UPDATE check_items SET status='pending' WHERE run=? AND status='checking'",
                        (run,),
                    )
                    db.execute(
                        "UPDATE check_runs SET status='paused',updated=? WHERE id=?",
                        (now(), run),
                    )
                if not isinstance(exc, InterruptedError):
                    raise
            else:
                self.store.execute(
                    "UPDATE check_runs SET status=?,updated=? WHERE id=?",
                    (outcome, now(), run),
                )
            return self.detail(run)
