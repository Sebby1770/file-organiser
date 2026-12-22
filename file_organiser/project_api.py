"""Authenticated local project endpoints and cancellable background work."""

from __future__ import annotations

import threading
import uuid
from .projects import ProjectStore
from .rebuild import plan_rebuild
from .recovery_map import RecoveryMap, check_report
from .archives import ArchiveService
from .checks import ArchiveChecks
from .protection import Protection
from .studio import Studio


class ProjectController:
    def __init__(self):
        self.store = ProjectStore()
        self.archives = ArchiveService(self.store)
        self.studio = Studio(self.store)
        self.sample = None
        self.sample_lock = threading.Lock()
        self.checks = ArchiveChecks(self.store)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.task = {"status": "idle"}
        try:
            self.checks.reconcile()
            Protection(self.store).reconcile()
            with self.store.exclusive():
                self.store.execute(
                    "UPDATE scans SET status='interrupted' WHERE status='running'"
                )
                self.store.execute(
                    "UPDATE jobs SET status='planning_failed',error='Planning interrupted; prepare a new plan.' WHERE status='planning'"
                )
                self.store.execute(
                    "UPDATE jobs SET status='interrupted',verified=NULL,error='Operation interrupted; review and resume.' WHERE status IN ('running','verifying')"
                )
        except ValueError:
            pass  # Another desktop/CLI process owns the operation lock.

    def progress(self, count):
        with self.lock:
            self.task["observed"] = count

    def start(self, action):
        with self.lock:
            if self.task["status"] == "running":
                raise ValueError("Wait for the current project operation or pause it.")
            task_id = uuid.uuid4().hex
            self.stop.clear()
            self.task = {"id": task_id, "status": "running"}

        def worker():
            try:
                result = action()
                outcome = {"id": task_id, "status": "complete", "result": result}
            except Exception as error:
                outcome = {"id": task_id, "status": "error", "error": str(error)}
            with self.lock:
                self.task = outcome

        threading.Thread(target=worker, daemon=True).start()
        return {"task": self.task.copy()}

    def get(self, query):
        project_id = query.get("project")
        with self.lock:
            task = self.task.copy()
        result = {"projects": self.store.projects(), "task": task}
        if project_id:
            result["project"] = self.store.project(project_id)
            result["inventory"] = self.store.files(
                project_id, query.get("search", ""), int(query.get("offset", "0"))
            )
            scan = result["inventory"]["scan"]
            result["changes"] = self.store.changes(
                project_id, until=scan["id"] if scan else None
            )
            result["jobs"] = self.archives.jobs(project_id)
            result["timeline"] = self.store.timeline(project_id)
            result["activity"] = self.store.query(
                """SELECT e.created,e.action,e.detail,j.kind,e.job
                FROM events e JOIN jobs j ON j.id=e.job WHERE j.project=? ORDER BY e.seq DESC LIMIT 100""",
                (project_id,),
            )
        return result

    def studio_view(self, sample):
        if not sample:
            return self.studio
        if not self.sample:
            raise ValueError("Open the sample studio first.")
        return self.sample

    def create_sample(self):
        from pathlib import Path
        import tempfile
        from .studio_sample import create_demo

        with self.sample_lock:
            if not self.sample:
                self._sample_folder = tempfile.TemporaryDirectory(
                    prefix="organiser-studio-"
                )
                store, *_ = create_demo(
                    Path(self._sample_folder.name) / "Sample library"
                )
                self._sample_target = store.directory.parent / "Protection vault"
                self._sample_target.mkdir()
                self.sample = Studio(store)
        return {"sample": True}

    def recovery_report(self, ticket):
        with self.lock:
            if (
                self.task.get("id") != ticket
                or self.task.get("status") != "complete"
                or self.task["result"].get("kind") != "map-check"
            ):
                raise ValueError("Run a fresh recovery check to export the report.")
            return check_report(self.task["result"]["report"])

    def post(self, body):
        for key in (
            "action",
            "project",
            "job",
            "path",
            "label",
            "destination",
            "plan_digest",
            "subtree",
            "scan",
            "since",
            "note",
            "manifest",
            "checksum",
            "run",
            "goal",
            "without",
        ):
            if key in body and not isinstance(body[key], str):
                raise ValueError(f"{key} must be text.")
        action = body.get("action")
        project_id = body.get("project")
        job_id = body.get("job")
        if action == "studio-sample":
            return self.create_sample()
        if action in ("protection-preview", "protection-plan", "protection-run"):
            sample = body.get("sample", False)
            if type(sample) is not bool:
                raise ValueError("Choose a library.")
            protection = Protection(self.studio_view(sample).store)
            destination = body.get("destination", "")
            if sample:
                if destination or self._sample_target.resolve() != self._sample_target:
                    raise ValueError("Sample plans use only the temporary vault.")
                destination = str(self._sample_target)
            goal, without = body.get("goal", "gaps"), body.get("without", "")
            if action == "protection-preview":
                return protection.preview(goal, without, destination)
            if action == "protection-plan":
                if not isinstance(body.get("projects"), list):
                    raise ValueError("Select projects to prepare.")
                return self.start(
                    lambda: protection.prepare(
                        destination,
                        goal,
                        without,
                        body["projects"],
                        body.get("budget"),
                        self.stop.is_set,
                        self.progress,
                    )
                )
            return self.start(
                lambda: protection.run(
                    body.get("run"),
                    body.get("plan_digest"),
                    body.get("approve"),
                    self.stop.is_set,
                    self.progress,
                )
            )
        if action in ("studio-check", "studio-resume"):
            checks = ArchiveChecks(self.studio_view(body.get("sample") is True).store)

            def work():
                run = (
                    checks.create(body.get("targets"))
                    if action == "studio-check"
                    else body.get("run")
                )
                result = checks.run(run, self.stop.is_set, self.progress)
                result["sample"] = body.get("sample") is True
                result.pop("items")
                return result

            return self.start(work)
        if action in ("map-inspect", "map-check", "map-plan"):
            if action != "map-inspect" and not body.get("checksum"):
                raise ValueError("Inspect the recovery map before continuing.")

            def read_map():
                return RecoveryMap(
                    body.get("manifest", ""),
                    body.get("folders", []),
                    body.get("checksum"),
                    body.get("omit", []),
                )

            if action == "map-inspect":
                return read_map().inspect()
            if action == "map-check":
                return self.start(
                    lambda: read_map().check(self.stop.is_set, self.progress)
                )
            return self.start(
                lambda: read_map().plan(
                    self.store,
                    body.get("destination", ""),
                    allow_partial=body.get("allow_partial") is True,
                    cancelled=self.stop.is_set,
                    progress=self.progress,
                )
            )
        if action == "import":
            return self.start(
                lambda: self.archives.import_archive(
                    body.get("manifest", ""),
                    body.get("path", ""),
                    body.get("label", ""),
                    self.stop.is_set,
                    self.progress,
                )
            )
        if action == "register":
            return {
                "project": self.store.register(
                    body.get("path", ""), body.get("label", "")
                )
            }
        if action == "edit":
            return {
                "project": self.store.update_project(
                    project_id, body.get("label", ""), body.get("path")
                ),
                "message": "Project updated. Scan again after changing locations.",
            }
        if action == "milestone":
            self.store.milestone(
                project_id,
                body.get("scan"),
                body.get("label", ""),
                body.get("note", ""),
            )
            return {"message": "Milestone saved locally."}
        if action == "pause":
            self.stop.set()
            return {
                "message": "Pause requested. The current file operation will stop at a checkpoint."
            }
        if action == "scan":
            return self.start(
                lambda: self.store.scan(
                    project_id,
                    self.stop.is_set,
                    subtree=body.get("subtree"),
                    progress=self.progress,
                )
            )
        if action == "rebuild":
            return self.start(
                lambda: plan_rebuild(
                    self.store,
                    project_id,
                    body.get("scan"),
                    body.get("destination", ""),
                    self.stop.is_set,
                    self.progress,
                )
            )
        if action == "fill-gaps":
            return self.start(
                lambda: self.archives.plan(
                    project_id,
                    body.get("destination", ""),
                    gaps_only=True,
                    expected_scan=body.get("scan"),
                    cancelled=self.stop.is_set,
                    progress=self.progress,
                )
            )
        if action == "plan":
            return self.start(
                lambda: self.archives.plan(
                    project_id,
                    body.get("destination", ""),
                    body.get("categories"),
                    cancelled=self.stop.is_set,
                    exclude=body.get("exclude"),
                    since=body.get("since"),
                    expected_scan=body.get("scan"),
                    progress=self.progress,
                )
            )
        if action == "restore":
            if body.get("all_files") is True:
                if "paths" in body:
                    raise ValueError(
                        "Choose selected files or the full archive, not both."
                    )
            elif not isinstance(body.get("paths"), list) or not body["paths"]:
                raise ValueError("Select files or explicitly choose the full archive.")
            job = self.archives.job(job_id)
            return self.start(
                lambda: self.archives.plan(
                    job["project"],
                    body.get("destination", ""),
                    parent=job_id,
                    cancelled=self.stop.is_set,
                    paths=body.get("paths"),
                    progress=self.progress,
                )
            )
        if action == "run":
            if not body.get("plan_digest"):
                raise ValueError("Review the plan fingerprint before copying.")
            return self.start(
                lambda: self.archives.run(
                    job_id,
                    approve=body.get("approve") is True,
                    cancelled=self.stop.is_set,
                    expected_digest=body.get("plan_digest"),
                )
            )
        if action == "verify":
            return self.start(lambda: self.archives.verify(job_id, self.stop.is_set))
        raise ValueError("Unknown project action.")
