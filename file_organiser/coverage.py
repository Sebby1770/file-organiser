"""Recorded coverage of one complete inventory by local archive jobs.

This module reads only the local database. A match is a candidate for recovery,
never evidence that a drive is online or the archived bytes remain intact.
"""

from __future__ import annotations

from contextlib import contextmanager
import json


# Restrict the outer side to the selected inventory. A removed path can never
# reappear merely because an older archive still contains a copy of it.
# EXISTS lets SQLite find verified operations by path, then check eligibility.
# An IN list can trigger a lookup for every (file, archive) combination.
_FILES = """
    SELECT f.path, f.size, f.category, f.fingerprint,
           COUNT(o.job) AS copies, MIN(o.digest) AS digest,
           GROUP_CONCAT(o.job) AS sources,
           CASE WHEN COUNT(o.job)=0 THEN 'missing'
                WHEN MIN(o.digest)<>MAX(o.digest) THEN 'conflict'
                WHEN COUNT(o.job)=1 THEN 'single' ELSE 'multiple' END AS state
    FROM files f LEFT JOIN operations o
      ON EXISTS (SELECT 1 FROM eligible WHERE id=o.job)
     AND o.path=f.path AND o.fingerprint=f.fingerprint
     AND o.size=f.size AND o.state='verified'
    WHERE f.scan=:scan
    GROUP BY f.path
"""
_MATCHES = "WITH matches AS (" + _FILES + ") "
_STATES = ("missing", "conflict", "single", "multiple")


class Coverage:
    def __init__(self, store, project, scan):
        self.store = store
        if not scan:
            raise ValueError("Choose a complete scan for recovery.")
        rows = store.query(
            """SELECT d.*, s.project, s.created, m.label
            FROM scan_details d JOIN scans s ON s.id=d.scan
            LEFT JOIN milestones m ON m.scan=s.id
            WHERE s.project=? AND d.scan=? AND s.status='complete' AND d.scope=''""",
            (project, scan),
        )
        if not rows:
            raise ValueError("Recovery requires a full, complete scan of this project.")
        self.scan = rows[0]
        groups = json.loads(self.scan["groups_json"])
        self.files = sum(g["files"] for g in groups)
        self.size = sum(g["bytes"] for g in groups)
        location = json.loads(self.scan["location"])
        self.sources = {}
        for row in store.query(
            """SELECT id, location, verified, plan_digest, destination
            FROM jobs WHERE project=? AND kind='archive' AND source=?
            AND status='verified' AND approved IS NOT NULL AND verified IS NOT NULL
            AND plan_digest IS NOT NULL ORDER BY verified DESC, id DESC""",
            (project, self.scan["root"]),
        ):
            if json.loads(row["location"]).get("source") == location:
                self.sources[row["id"]] = row

    @contextmanager
    def _connection(self):
        with self.store.connect() as db:
            db.execute("CREATE TEMP TABLE eligible(id TEXT PRIMARY KEY)")
            db.executemany(
                "INSERT INTO eligible VALUES (?)", ((key,) for key in self.sources)
            )
            yield db

    def entries(self):
        """Stream one file and its matching source IDs at a time."""
        with self._connection() as db:
            for row in db.execute(_FILES + " ORDER BY f.path", self.scan):
                yield dict(row)

    def review(self, search="", state="", offset=0):
        if state and state not in _STATES:
            raise ValueError("Unknown recovery filter.")
        params = dict(self.scan, search=search, state=state, offset=max(0, int(offset)))
        match = "(:state='' OR state=:state) AND instr(lower(path),lower(:search))>0"
        counts = {key: 0 for key in _STATES}
        sizes = counts.copy()
        total = 0
        with self._connection() as db:
            for row in db.execute(
                _MATCHES
                + "SELECT state, COUNT(*) AS n, SUM(size) AS bytes, SUM("
                + match
                + ") AS filtered FROM matches GROUP BY state",
                params,
            ):
                counts[row["state"]] = row["n"]
                sizes[row["state"]] = row["bytes"]
                total += row["filtered"]
            if sum(counts.values()) != self.files or sum(sizes.values()) != self.size:
                raise ValueError(
                    "Inventory totals differ from the recorded scan. Review local history."
                )
            rows = []
            if total > params["offset"]:
                rows = [
                    dict(r)
                    for r in db.execute(
                        _MATCHES
                        + "SELECT path,size,state,copies,sources FROM matches WHERE "
                        + match
                        + " ORDER BY path LIMIT 100 OFFSET :offset",
                        params,
                    )
                ]
        for row in rows:
            row["sources"] = sorted(row["sources"].split(",")) if row["sources"] else []
        return {
            "scan": self.scan["scan"],
            "files": self.files,
            "bytes": self.size,
            "counts": counts,
            "sizes": sizes,
            "rows": rows,
            "total": total,
            "recorded_complete": bool(
                self.files and not counts["missing"] and not counts["conflict"]
            ),
            "basis": "Recorded path and metadata matches only. Preparing a rebuild checks the actual archived files.",
        }
