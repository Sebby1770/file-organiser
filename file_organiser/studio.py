"""Read-only, cross-project views over the local inventory and archive records."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import html
import json
from pathlib import Path
import re

from .projects import now

# An incomplete last scan or a project pointed at a different folder must not
# silently inherit an older scan's coverage. Archive history remains searchable.
_PROJECTS = """
SELECT p.id,p.label,p.root,s.id AS scan,s.created AS observed,s.status,
       d.location,d.root AS scanned_root,d.scope,d.groups_json,m.label AS milestone
FROM projects p LEFT JOIN scans s ON s.id=(
    SELECT id FROM scans WHERE project=p.id
    ORDER BY created DESC,rowid DESC LIMIT 1)
LEFT JOIN scan_details d ON d.scan=s.id
LEFT JOIN milestones m ON m.scan=s.id
ORDER BY p.label COLLATE NOCASE,p.id"""

_VERIFIED = """j.kind IN ('archive','imported','rebuild') AND j.approved IS NOT NULL
    AND j.status='verified' AND j.verified IS NOT NULL AND j.plan_digest IS NOT NULL
    AND o.state='verified'"""

# The selected filesystem or archive folder is omitted only in the model.
# Count differing checksums before applying that model to keep conflicts visible.
_MATCHES = """
WITH matches AS (
  SELECT f.path,f.size,MIN(o.digest) AS recorded,COUNT(o.job) AS copies,MIN(o.digest)<>MAX(o.digest) AS conflict,
         COUNT(DISTINCT CASE WHEN a.active THEN a.volume END) AS volumes,
         MAX(CASE WHEN a.active AND a.volume!=:source THEN 1 ELSE 0 END) AS off_source
  FROM files f LEFT JOIN operations o
    ON o.path=f.path AND o.state='verified' AND o.size=f.size AND o.fingerprint=f.fingerprint
       AND EXISTS(SELECT 1 FROM eligible WHERE id=o.job)
  LEFT JOIN eligible a ON a.id=o.job
  WHERE f.scan=:scan GROUP BY f.path
)
"""

_COVERAGE = (
    _MATCHES
    + """
SELECT CASE WHEN conflict THEN 'conflict' WHEN volumes=0 THEN 'missing'
            WHEN volumes=1 THEN 'one' ELSE 'several' END AS bucket,
       COUNT(*) AS files, SUM(size) AS bytes,
       SUM(CASE WHEN copies>0 AND volumes=0 AND NOT conflict THEN 1 ELSE 0 END) AS lost,
       SUM(CASE WHEN copies>0 AND volumes=0 AND NOT conflict THEN size ELSE 0 END) AS lost_bytes,
       SUM(CASE WHEN volumes>0 AND NOT conflict AND off_source=0 THEN 1 ELSE 0 END) AS local_only
FROM matches GROUP BY bucket
"""
)

_COUNTS = ("missing", "conflict", "one", "several")


def _identifier(label, value):
    return label + "-" + hashlib.sha256(str(value).encode()).hexdigest()[:16]


def _projects(db):
    rows = {}
    for record in db.execute(_PROJECTS):
        row = dict(record)
        if not row["scan"]:
            reason = "No scan"
        elif row["status"] != "complete" or not row["location"]:
            reason = "Incomplete scan"
        elif row["scope"]:
            reason = "Subfolder refresh"
        elif row["scanned_root"] != row["root"]:
            reason = "Folder changed"
        else:
            reason = ""
        row["reason"] = reason
        rows[row["id"]] = row
    return rows


def _empty():
    return {
        key: 0
        for key in (
            *_COUNTS,
            "bytes",
            "files",
            "lost",
            "lost_bytes",
            "local_only",
            "matched",
            "matched_bytes",
        )
    }


class Studio:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _portfolio(db, without, days):
        """Collect archive observations once per consistent SQLite snapshot."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        if not isinstance(without, str):
            raise ValueError("Choose one or more recorded locations.")
        omitted = set(without.split(",")) if without else set()
        projects = _projects(db)
        locations = {}
        archives = []
        due = 0
        for row in projects.values():
            row["issues"] = row["due"] = row["archives"] = 0
            row["providers"] = []
        jobs = db.execute("""SELECT j.id,j.project,j.status,j.verified,j.plan_digest,
                j.kind,j.source,j.location,j.destination,j.approved,j.created,
                COUNT(o.path) AS files,COALESCE(SUM(o.size),0) AS bytes
            FROM jobs j LEFT JOIN operations o ON o.job=j.id
            WHERE j.kind IN ('archive','imported','rebuild')
            GROUP BY j.id ORDER BY j.verified,j.id""")
        for job in jobs:
            project = projects.get(job["project"])
            if not project:
                continue
            if job["status"] in (
                "attention",
                "interrupted",
                "paused",
                "planning_failed",
            ):
                project["issues"] += 1
            if not job["approved"] or not job["plan_digest"] or not job["files"]:
                continue
            verified = job["status"] == "verified" and bool(job["verified"])
            # Only previously completed copies can be selected for a batch.
            if not verified:
                continue
            stamp = json.loads(job["location"])
            folder = job["destination"]
            loc = _identifier("folder", [folder, stamp["destination"]])
            volume = _identifier("volume", stamp["destination"][0])
            site = locations.setdefault(
                loc,
                {
                    "id": loc,
                    "folder": folder,
                    "volume": volume,
                    "archives": 0,
                    "bytes": 0,
                },
            )
            site["archives"] += 1
            site["bytes"] += job["bytes"]
            overdue = job["verified"] <= cutoff
            project["due"] += int(overdue)
            project["archives"] += 1
            due += int(overdue)
            archives.append(
                {
                    **{
                        key: job[key]
                        for key in (
                            "id",
                            "kind",
                            "project",
                            "verified",
                            "bytes",
                            "files",
                            "plan_digest",
                        )
                    },
                    "label": project["label"],
                    "folder": folder,
                    "location": loc,
                    "due": overdue,
                }
            )
            if (
                job["kind"] == "archive"
                and not project["reason"]
                and job["source"] == project["root"]
                and stamp.get("source") == json.loads(project["location"])
            ):
                project["providers"].append(
                    (
                        job["id"],
                        volume,
                        int(loc not in omitted and volume not in omitted),
                    )
                )
        if omitted.difference(locations, {s["volume"] for s in locations.values()}):
            raise ValueError("The simulated location changed. Refresh the studio.")
        db.execute(
            "CREATE TEMP TABLE eligible(id TEXT PRIMARY KEY,volume TEXT,active INTEGER)"
        )
        return projects, locations, archives, due

    @staticmethod
    def _prepare(db, project):
        db.execute("DELETE FROM eligible")
        db.executemany("INSERT INTO eligible VALUES (?,?,?)", project["providers"])
        return {
            "scan": project["scan"],
            "source": _identifier("volume", json.loads(project["location"])[0]),
            "project": project["id"],
        }

    def overview(self, without="", days=30):
        days = int(days)
        if not 1 <= days <= 3650:
            raise ValueError("Choose a verification interval of 1 to 3650 days.")
        with self.store.connect() as db:
            db.execute("BEGIN")
            projects, locations, archives, due = self._portfolio(db, without, days)
            totals = _empty()
            for project in projects.values():
                args = self._prepare(db, project) if not project["reason"] else None
                project.pop("providers")
                groups = project.pop("groups_json")
                project.pop("location")
                project.pop("scanned_root")
                project.update(_empty())
                if args is None:
                    continue
                for row in db.execute(_COVERAGE, args):
                    project[row["bucket"]] += row["files"]
                    for n in ("files", "bytes", "lost", "lost_bytes", "local_only"):
                        project[n] += row[n]
                    if row["bucket"] in ("one", "several"):
                        project["matched"] += row["files"]
                        project["matched_bytes"] += row["bytes"]
                expected = json.loads(groups)
                if any(
                    project[k] != sum(g[k] for g in expected)
                    for k in ("files", "bytes")
                ):
                    project.update(_empty())
                    project["reason"] = "Inconsistent inventory"
                    continue
                for key in totals:
                    totals[key] += project[key]
            return {
                "observed": now(),
                "without": without,
                "days": days,
                "projects": list(projects.values()),
                "locations": list(locations.values()),
                "archives": archives,
                "totals": {
                    **totals,
                    "projects": len(projects),
                    "unscanned": sum(bool(r["reason"]) for r in projects.values()),
                    "issues": sum(r["issues"] for r in projects.values()),
                    "archives": len(archives),
                    "due": due,
                },
            }

    def search(self, search="", project="", state="", offset=0, digest="", without=""):
        """One row per project and relative path, including removed versions."""
        # Only the loss filter applies the simulated outage. Archive history
        # always includes the real copies, so users can still retrieve a file.
        risk = {
            "lost": "copies>0 AND volumes=0 AND NOT conflict",
            "gaps": "volumes=0 OR conflict",
            "local": "volumes>0 AND off_source=0 AND NOT conflict",
            "conflict": "conflict",
        }
        if bool(without) != (state == "lost"):
            raise ValueError("Choose a simulated location with the lost file filter.")
        filters = {
            "": "1",
            "archived": "versions>0",
            "history": "versions>0 AND current_size IS NULL",
            "unarchived": "versions=0",
            "versions": "versions>1",
        }
        if state in risk:
            filters[state] = (
                "EXISTS(SELECT 1 FROM selected s WHERE s.project=paths.project AND s.path=paths.path)"
            )
        if state not in filters or (
            digest and not re.fullmatch("[a-f0-9]{64}", digest)
        ):
            raise ValueError("Invalid file search filter.")
        params = {
            "text": search.casefold(),
            "project": project,
            "offset": max(0, int(offset)),
            "digest": digest,
        }
        with self.store.connect() as db:
            db.execute("BEGIN")
            db.create_function("fold", 1, str.casefold, deterministic=True)
            if state in risk:
                projects, _, _, _ = self._portfolio(db, without, 30)
                db.execute(
                    "CREATE TEMP TABLE selected(project TEXT,path TEXT,PRIMARY KEY(project,path))"
                )
                for entry in projects.values():
                    if entry["reason"] or (project and entry["id"] != project):
                        continue
                    args = self._prepare(db, entry)
                    db.execute(
                        "INSERT INTO selected "
                        + _MATCHES
                        + " SELECT :project,path FROM matches WHERE "
                        + risk[state],
                        args,
                    )
            else:
                projects = _projects(db)
            if project and project not in projects:
                raise ValueError("Unknown project.")
            db.execute(
                "CREATE TEMP TABLE inventory(scan TEXT PRIMARY KEY,project TEXT)"
            )
            db.executemany(
                "INSERT INTO inventory VALUES(?,?)",
                ((r["scan"], r["id"]) for r in projects.values() if not r["reason"]),
            )
            # Include all versions of a matched path in the counts, even when
            # the search starts from an exact-content link.
            sql = f"""WITH hits AS (
                SELECT i.project,f.path,f.size AS current_size,NULL AS digest,NULL AS verified
                FROM inventory i JOIN files f ON f.scan=i.scan
                WHERE (:project='' OR i.project=:project) AND (:text='' OR instr(fold(f.path),:text)>0)
                UNION ALL
                SELECT j.project,o.path,NULL,o.digest,j.verified
                FROM jobs j JOIN operations o ON o.job=j.id WHERE {_VERIFIED}
                AND (:project='' OR j.project=:project) AND (:text='' OR instr(fold(o.path),:text)>0)
              ), paths AS (
                SELECT project,path,MAX(current_size) AS current_size,COUNT(DISTINCT digest) AS versions,
                  COUNT(digest) AS copies,MAX(verified) AS verified,MAX(digest=:digest) AS identical
                FROM hits GROUP BY project,path)
              SELECT * FROM paths WHERE {filters[state]} AND (:digest='' OR identical=1)"""
            page = [
                dict(r)
                for r in db.execute(
                    sql
                    + " ORDER BY path COLLATE NOCASE,path,project LIMIT 51 OFFSET :offset",
                    params,
                )
            ]
            for item in page:
                row = projects[item["project"]]
                item.update(label=row["label"], reason=row["reason"])
                item.pop("identical")
        return {"rows": page[:50], "offset": params["offset"], "more": len(page) > 50}

    def versions(self, project, path):
        record = self.store.project(project)
        if not path:
            raise ValueError("Choose a file path.")
        # Some system SQLite builds used with Python 3.9 lack JSON1.
        # Read the milestone reference from the stored policy in Python.
        with self.store.connect() as db:
            db.execute("BEGIN")
            labels = dict(
                db.execute(
                    "SELECT m.scan,m.label FROM milestones m JOIN scans s ON s.id=m.scan WHERE s.project=?",
                    (project,),
                )
            )
            rows = [
                dict(r)
                for r in db.execute(
                    f"""SELECT j.id,j.kind,j.verified,j.destination,j.created,
                      o.size,o.digest,j.policy
                    FROM jobs j JOIN operations o ON j.id=o.job
                    WHERE {_VERIFIED} AND j.project=? AND o.path=?
                    ORDER BY j.created DESC,j.rowid DESC""",
                    (project, path),
                )
            ]
        versions = {}
        for row in rows:
            row["milestone"] = labels.get(
                json.loads(row.pop("policy") or "{}").get("scan")
            )
            digest = row.pop("digest")
            group = versions.setdefault(
                digest, {"digest": digest, "size": row.pop("size"), "copies": []}
            )
            if row["kind"] != "imported":
                row["destination"] = str(
                    Path(row["destination"]) / ("FileOrganiser-" + row["id"])
                )
            group["copies"].append(row)
        return {
            "project": project,
            "label": record["label"],
            "path": path,
            "versions": list(versions.values()),
        }


def studio_report(view):
    """Printable aggregate handoff. Do not include names, paths or identifiers."""
    t = view["totals"]
    values = [
        ("Registered projects", t["projects"]),
        ("Projects outside this calculation", t["unscanned"]),
        ("Files in complete inventories", t["files"]),
        ("Bytes in complete inventories", t["bytes"]),
        ("Files on multiple recorded volumes", t["several"]),
        ("Files on one recorded volume", t["one"]),
        ("Files matched only on their original volume", t["local_only"]),
        ("Unmatched files", t["missing"]),
        ("Conflicting file records", t["conflict"]),
        ("Verified archive records", t["archives"]),
        (f"Checks at least {view['days']} days old", t["due"]),
        ("Jobs needing attention", t["issues"]),
    ]
    if view["without"]:
        values.extend(
            [
                ("Newly unmatched files", t["lost"]),
                ("Newly unmatched bytes", t["lost_bytes"]),
            ]
        )
    rows = "".join(
        f"<tr><th>{html.escape(key)}</th><td>{value:,}</td></tr>"
        for key, value in values
    )
    title = "Simulated storage loss" if view["without"] else "Studio archive coverage"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>body{{font:16px/1.5 system-ui;color:#203a30;max-width:760px;margin:4vh auto;padding:24px}}
header{{font-size:13px;color:#54665e}}h1{{font:normal 40px Georgia,serif}}h2{{padding:18px;background:#e5eedc;border-radius:12px;font-size:21px}}
table{{width:100%;border-collapse:collapse}}th,td{{padding:8px 0;border-bottom:1px solid #dae0d8}}
th{{font-weight:450;text-align:left}}td{{font-weight:bold;text-align:right}}footer{{margin-top:18px;font-size:13px}}</style></head>
<body><header>File Organiser / {html.escape(view["observed"])}</header><h1>{title}</h1>
<h2>{t["matched"]:,} of {t["files"]:,} files have matching archive records</h2><table>{rows}</table>
<footer>Uses saved file metadata and archive checks for each project's latest full scan. Projects with a newer incomplete scan, a subfolder refresh or a changed root are excluded. Counts can overlap across projects. Recorded filesystem IDs may change or share physical storage. This review did not read files or confirm drive availability.</footer></body></html>"""
