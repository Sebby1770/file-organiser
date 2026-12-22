"""Reviewable multi-project archive plans built from Studio observations."""

from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
import shutil
import uuid

from .archives import ArchiveService
from .projects import fingerprint, identity, now
from .safety import is_within, resolved_root, validate_source_path
from .studio import Studio, _MATCHES, _identifier

GOALS = {
    "gaps": "Fill missing archive matches",
    "loss": "Survive a simulated outage",
    "separate": "Keep a match away from the source volume",
}

# Each query selects whole files from a single, consistent inventory. Never
# silently resolve contradictory content by choosing one of the checksums.
_RULES = {
    "gaps": "copies=0",
    "loss": "copies>0 AND volumes=0",
    "separate": "off_source=0",
}


def _digest(body):
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _budget(value):
    if value is not None and (type(value) is not int or not 0 <= value < 2**63):
        raise ValueError("Choose a non-negative byte limit.")
    return value


class Protection:
    def __init__(self, store):
        self.store = store
        self.service = ArchiveService(store)

    def reconcile(self):
        with self.store.exclusive(checks=True):
            self.store.execute(
                "UPDATE protection_plans SET status='paused',updated=? WHERE status='running'",
                (now(),),
            )

            # A crash between preparing jobs and publishing their batch must
            # never leave apparently actionable plans with no review screen.
            with self.store.connect() as db:
                for job in db.execute(
                    "SELECT id,policy FROM jobs WHERE status='planned' AND approved IS NULL"
                ):
                    key = json.loads(job["policy"] or "{}").get("protection")
                    if (
                        key
                        and not db.execute(
                            "SELECT 1 FROM protection_plans WHERE id=?", (key,)
                        ).fetchone()
                    ):
                        db.execute(
                            "UPDATE jobs SET status='planning_failed',error='Preparation interrupted. Start a new plan.' WHERE id=?",
                            (job["id"],),
                        )

    def _destination(self, path, excluded):
        if not str(path or "").strip():
            raise ValueError("Choose an existing destination folder.")
        destination = resolved_root(Path(path))
        for root in [
            self.store.directory,
            *(Path(p["root"]) for p in self.store.projects()),
        ]:
            if is_within(destination, root) or is_within(root, destination):
                raise ValueError(
                    "Choose a destination separate from every project and application data."
                )
        if any(
            (p / ".file-organiser-owner").exists()
            for p in (destination, *destination.parents)
        ):
            raise ValueError("Choose a folder outside existing archives.")
        stamp = identity(destination)
        volume = _identifier("volume", stamp[0])
        for location in excluded:
            if location.get("volume") == volume or (
                "folder" in location
                and is_within(destination, Path(location["folder"]))
            ):
                raise ValueError(
                    "This destination would also be lost. Choose another location."
                )
        return {
            "destination": str(destination),
            "identity": stamp,
            "volume": volume,
            "free": shutil.disk_usage(destination).free,
        }

    @staticmethod
    def _select(db, project, goal):
        args = Studio._prepare(db, project)
        return db.execute(
            _MATCHES
            + "SELECT path,size,recorded FROM matches WHERE NOT COALESCE(conflict,0) AND "
            + _RULES[goal]
            + " ORDER BY path",
            args,
        )

    def preview(self, goal="gaps", without="", destination=""):
        if (
            not isinstance(goal, str)
            or goal not in GOALS
            or not isinstance(without, str)
            or bool(without) != (goal == "loss")
        ):
            raise ValueError(
                "Choose one or more unavailable locations only for an outage plan."
            )
        with self.store.connect() as db:
            db.execute("BEGIN")
            projects, locations, _, _ = Studio._portfolio(db, without, 30)
            excluded = []
            for location in sorted(set(without.split(",")) - {""}):
                if location in locations:
                    excluded.append({"folder": locations[location]["folder"]})
                else:
                    excluded.append({"volume": location})
            target = self._destination(destination, excluded) if destination else None
            rows = []
            for project in projects.values():
                row = {k: project[k] for k in ("id", "label", "scan", "root", "reason")}
                row.update(files=0, bytes=0, conflicts=0, total=0, same_volume=False)
                if not row["reason"]:
                    args = Studio._prepare(db, project)
                    row["same_volume"] = bool(
                        target and args["source"] == target["volume"]
                    )
                    stats = db.execute(
                        _MATCHES
                        + ", scoped AS (SELECT *,NOT COALESCE(conflict,0) AND "
                        + _RULES[goal]
                        + " AS needed FROM matches) "
                        "SELECT COUNT(*) AS total, SUM(size) AS inventory_bytes,SUM(conflict) AS conflicts,"
                        "SUM(CASE WHEN volumes>0 AND NOT conflict THEN 1 ELSE 0 END) AS matched,"
                        "SUM(CASE WHEN off_source AND NOT conflict THEN 1 ELSE 0 END) AS separate,"
                        "SUM(needed) AS files,SUM(CASE WHEN needed THEN size ELSE 0 END) AS bytes FROM scoped",
                        args,
                    ).fetchone()
                    row["baseline"] = (
                        stats["separate" if goal == "separate" else "matched"] or 0
                    )
                    for k in ("files", "bytes", "total", "conflicts"):
                        row[k] = stats[k] or 0
                    groups = json.loads(project["groups_json"])
                    if row["total"] != sum(g["files"] for g in groups) or (
                        stats["inventory_bytes"] or 0
                    ) != sum(g["bytes"] for g in groups):
                        row["reason"] = "Inconsistent inventory"
                        row["baseline"] = row["total"] = 0
                    elif goal == "separate" and row["same_volume"] and row["files"]:
                        row["reason"] = "Choose a different volume"
                rows.append(row)
        return dict(
            goal=goal, without=without, excluded=excluded, target=target, projects=rows
        )

    @staticmethod
    def _inventory(rows):
        # Only compare the same set of eligible source scans. Project order
        # and label edits have no bearing on file coverage.
        return _digest(
            json.dumps(sorted((p["id"], p["scan"]) for p in rows if p["total"]))
        )

    def prepare(
        self,
        destination,
        goal="gaps",
        without="",
        projects=None,
        budget=None,
        cancelled=lambda: False,
        progress=lambda n: None,
    ):
        budget = _budget(budget)
        if projects is not None and (
            not isinstance(projects, list)
            or not projects
            or any(not isinstance(p, str) for p in projects)
            or len(set(projects)) != len(projects)
        ):
            raise ValueError("Select distinct projects.")
        with self.store.exclusive(checks=True):
            preview = self.preview(goal, without, destination)
            target = preview["target"]
            if not target:
                raise ValueError("Choose a destination folder.")
            selected = [
                p
                for p in preview["projects"]
                if p["files"]
                and not p["reason"]
                and (projects is None or p["id"] in projects)
            ]
            if not selected or (
                projects is not None and len(selected) != len(projects)
            ):
                raise ValueError(
                    "No eligible files in one or more projects. Refresh the scope and check the destination volume."
                )
            size = sum(p["bytes"] for p in selected)
            if size > target["free"] or (budget is not None and size > budget):
                raise ValueError("The selection exceeds the budget or available space.")
            key = uuid.uuid4().hex
            created = now()
            jobs = []
            completed = 0
            # A read transaction pins the exact set of affected files while
            # ArchiveService persists ordinary reviewable jobs through WAL.
            try:
                with self.store.connect() as db:
                    db.execute("BEGIN")
                    observed, _, _, _ = Studio._portfolio(db, without, 30)
                    for item in selected:
                        if cancelled():
                            raise InterruptedError("Preparation cancelled.")
                        project = observed.get(item["id"])
                        if (
                            not project
                            or project["reason"]
                            or project["scan"] != item["scan"]
                        ):
                            raise ValueError(
                                "The inventory changed. Review the scope again."
                            )
                        files = {
                            r["path"]: r["recorded"]
                            for r in self._select(db, project, goal)
                        }
                        if len(files) != item["files"]:
                            raise ValueError(
                                "Archive coverage changed. Review the scope again."
                            )
                        job = self.service.plan(
                            item["id"],
                            target["destination"],
                            expected_scan=item["scan"],
                            protection={"id": key, "goal": goal, "files": files},
                            cancelled=cancelled,
                            progress=lambda n: progress(completed + n),
                        )
                        jobs.append(
                            {
                                "id": job["id"],
                                "digest": job["plan_digest"],
                                "label": item["label"],
                            }
                        )
                        if (
                            job["bytes"] != item["bytes"]
                            or json.loads(job["location"])["destination"]
                            != target["identity"]
                        ):
                            raise ValueError(
                                "The selection or destination changed. Prepare a new plan."
                            )
                        completed += item["total"]
                body = json.dumps(
                    dict(
                        id=key,
                        created=created,
                        goal=goal,
                        without=without,
                        excluded=preview["excluded"],
                        target=target,
                        budget=budget,
                        inventory=self._inventory(preview["projects"]),
                        before=sum(p.get("baseline", 0) for p in preview["projects"]),
                        total=sum(p["total"] for p in preview["projects"]),
                        jobs=jobs,
                        bytes=size,
                        files=sum(p["files"] for p in selected),
                        conflicts=sum(p["conflicts"] for p in selected),
                        same_volume=any(p["same_volume"] for p in selected),
                    ),
                    sort_keys=True,
                )
                self.store.execute(
                    "INSERT INTO protection_plans(id,created,updated,digest,body,status) VALUES(?,?,?,?,?,'planned')",
                    (key, created, now(), _digest(body), body),
                )
            except BaseException:
                with self.store.connect() as db:
                    db.executemany(
                        "UPDATE jobs SET status='planning_failed',error='Batch preparation incomplete. Prepare a new plan.' WHERE id=? AND approved IS NULL",
                        ((job["id"],) for job in jobs),
                    )
                raise
        return self.detail(key)

    def history(self):
        entries = self.store.query(
            "SELECT id,created,updated,status,body FROM protection_plans ORDER BY updated DESC,rowid DESC LIMIT 30"
        )
        for entry in entries:
            plan = json.loads(entry.pop("body"))
            entry.update(
                goal=plan["goal"],
                files=plan["files"],
                bytes=plan["bytes"],
                projects=len(plan["jobs"]),
            )
        return entries

    def detail(self, key, *, assess=True):
        rows = self.store.query("SELECT * FROM protection_plans WHERE id=?", (key,))
        if not rows:
            raise ValueError("Protection plan not found.")
        stored = rows[0]
        raw = stored.pop("body")
        plan = json.loads(raw)
        if _digest(raw) != stored["digest"] or plan["id"] != key:
            raise ValueError("Protection plan integrity check failed.")
        verified = 0
        for item in plan["jobs"]:
            job = self.service.job(item["id"])
            policy = json.loads(job["policy"])
            if (
                job["kind"] != "archive"
                or policy.get("protection") != key
                or job["plan_digest"] != item["digest"]
                or job["destination"] != plan["target"]["destination"]
            ):
                raise ValueError("A linked archive plan changed. Review the project.")
            item.update(
                {
                    k: job[k]
                    for k in (
                        "project",
                        "source",
                        "target",
                        "files",
                        "bytes",
                        "status",
                        "completed",
                        "expires",
                        "error",
                        "verified",
                        "approved",
                    )
                }
            )
            if item["status"] == "verified" and item["verified"]:
                verified += item["files"]
        current = None
        if assess and "inventory" in plan:
            try:
                rows = self.preview(plan["goal"], plan["without"])["projects"]
            except ValueError:
                # The simulated location may no longer be registered.
                rows = []
            if self._inventory(rows) == plan["inventory"]:
                current = sum(p.get("baseline", 0) for p in rows)
        return {
            **plan,
            **stored,
            "current": current,
            "verified_files": verified,
            "kind": "protection",
        }

    def review(self, key, job, search="", offset=0, excluded=False):
        plan = self.detail(key, assess=False)
        if not any(j["id"] == job for j in plan["jobs"]):
            raise ValueError("Archive is outside this protection plan.")
        return self.service.review(job, search, offset, excluded)

    def _preflight(self, plan, cancelled):
        target = self._destination(plan["target"]["destination"], plan["excluded"])
        if target["identity"] != plan["target"]["identity"]:
            raise ValueError("Reconnect the original destination.")
        required = 0
        for item in plan["jobs"]:
            job = self.service.job(item["id"])
            if self.service.plan_digest(job["id"]) != item["digest"]:
                raise ValueError("An archive changed after review. Prepare a new plan.")
            if job["status"] == "verified" and job["verified"]:
                continue
            latest = self.store.latest_scan(job["project"])
            if (
                not latest
                or latest["status"] != "complete"
                or latest["id"] != json.loads(job["policy"])["scan"]
                or self.store.project(job["project"])["root"] != job["source"]
            ):
                raise ValueError("An inventory changed. Prepare a new plan.")
            if not job["approved"] and job["expires"] < now():
                raise ValueError("A plan expired. Prepare a fresh plan.")
            source = resolved_root(Path(job["source"]))
            if identity(source) != json.loads(job["location"])["source"]:
                raise ValueError("Reconnect the original project folder.")
            if not job["approved"] and (
                Path(job["target"]).exists() or Path(job["target"]).is_symlink()
            ):
                raise ValueError(
                    "A destination is already occupied. Prepare a fresh plan."
                )
            for row in self.service.operations(job["id"]):
                if cancelled():
                    raise InterruptedError("Protection paused.")
                if row["state"] == "verified":
                    continue
                path = validate_source_path(source, source / row["path"])
                if fingerprint(path) != json.loads(row["fingerprint"]):
                    raise ValueError(
                        "A source changed since review. Rescan before copying."
                    )
                required += row["size"]
        if required > target["free"]:
            raise ValueError("Insufficient space for the remaining files.")

    def run(
        self,
        key,
        digest,
        approve=False,
        cancelled=lambda: False,
        progress=lambda n: None,
    ):
        with self.store.exclusive(checks=True):
            plan = self.detail(key)
            if approve is not True or digest != plan["digest"]:
                raise ValueError("Approve the exact protection plan you reviewed.")
            if plan["status"] == "complete":
                return plan

            def status(value, error=""):
                self.store.execute(
                    "UPDATE protection_plans SET updated=?,status=?,error=? WHERE id=?",
                    (now(), value, error, key),
                )

            status("running")
            completed = 0

            def checkpoint(stage, path):
                nonlocal completed
                if stage == "verified":
                    completed += 1
                    progress(completed)

            try:
                self._preflight(plan, cancelled)
                for item in plan["jobs"]:
                    if item["status"] == "verified" and item["verified"]:
                        continue
                    if cancelled():
                        raise InterruptedError("Protection paused.")
                    self.service.run(
                        item["id"],
                        approve=True,
                        expected_digest=item["digest"],
                        protection_id=key,
                        cancelled=cancelled,
                        checkpoint=checkpoint,
                    )
            except BaseException as error:
                status(
                    "paused"
                    if isinstance(error, (InterruptedError, KeyboardInterrupt))
                    else "attention",
                    str(error),
                )
                if not isinstance(error, InterruptedError):
                    raise
            else:
                status("complete")
        return self.detail(key)


def protection_report(plan):
    """Aggregate only. User labels, path strings and digests stay in the local store."""
    values = [
        ("Goal", GOALS[plan["goal"]]),
        ("Batch status", plan["status"]),
        ("Selected projects", len(plan["jobs"])),
        ("Files in original full scans", plan["total"]),
        ("Matches for goal before planning", plan["before"]),
        ("Projected matches", plan["before"] + plan["files"]),
        (
            "Current matches for goal",
            plan["current"]
            if plan["current"] is not None
            else "Inventory or locations changed",
        ),
        ("Files selected", plan["files"]),
        ("Bytes selected", plan["bytes"]),
        ("Files in currently verified jobs", plan["verified_files"]),
        ("Conflicting paths left out of selected projects", plan["conflicts"]),
        ("Destination shares a source volume", "Yes" if plan["same_volume"] else "No"),
    ]
    rows = "".join(
        f"<tr><th>{name}</th><td>{html.escape(str(value))}</td></tr>"
        for name, value in values
    )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Studio protection report</title>
<style>body{{max-width:720px;margin:5vh auto;padding:20px;font:16px/1.55 system-ui;color:#193d30}}h1{{font:42px Georgia}}
table{{border-collapse:collapse;width:100%}}th,td{{border-bottom:1px solid #ddd;padding:12px;text-align:left}}td{{text-align:right}}</style>
<p>FILE ORGANISER / STUDIO</p><h1>Protection report</h1><p>Generated {html.escape(now())}</p><table>{rows}</table>
<p>Counts use saved verification results. This report did not recheck device availability or read archived files.
Filesystem IDs do not prove independent physical storage. Original files were retained.</p></html>"""
