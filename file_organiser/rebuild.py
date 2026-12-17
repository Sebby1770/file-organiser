"""Prepare an exact milestone from complementary, separately verified archives."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from .archives import ArchiveService, digest_file
from .coverage import Coverage
from .projects import fingerprint, identity, now
from .safety import is_within, resolved_root, validate_source_path


class Unavailable(ValueError):
    """An entire provider must be excluded from this proposal."""

    def __init__(self, archive, error):
        self.archive = archive
        super().__init__(str(error))


def _read_copy(service, job, root, row, cancelled):
    try:
        path = validate_source_path(root, root / row["path"])
        before = fingerprint(path)
        if before[2] != row["size"] or digest_file(path, cancelled) != row["digest"]:
            raise ValueError("Size or SHA-256 mismatch.")
        if fingerprint(path) != before:
            raise ValueError("File changed while preparing the rebuild.")
        return before
    except InterruptedError:
        raise
    except (OSError, ValueError) as problem:
        # Check ownership again. A disconnected drive is not a failed file.
        service._location(job)
        error = f"Rebuild could not verify {row['path']}: {problem}"
        # Do not leave this copy available for later automatic selection.
        with service.store.connect() as db:
            db.execute(
                "UPDATE jobs SET status='attention',verified=NULL,error=? WHERE id=?",
                (error, job["id"]),
            )
            db.execute(
                "UPDATE operations SET state='mismatch' WHERE job=? AND path=?",
                (job["id"], row["path"]),
            )
        service.store.event(job["id"], "verification failed", error)
        raise ValueError(error) from problem


def _assemble(service, coverage, job_id, unavailable, cancelled, progress):
    # A failed drive can invalidate paths chosen earlier. Start over with it
    # excluded so no approved plan can reference even one of its files.
    locations = {}
    providers = {}
    rank = {key: i for i, key in enumerate(coverage.sources)}
    batch = []
    count = size = 0

    def flush():
        with service.store.connect() as db:
            db.executemany(
                "INSERT INTO operations(job,path,size,fingerprint,digest) VALUES (?,?,?,?,?)",
                batch,
            )
        batch.clear()

    for row in coverage.entries():
        if cancelled():
            raise InterruptedError("Rebuild planning cancelled.")
        if row["state"] == "conflict":
            raise ValueError(
                "Conflicting archive checksums for "
                + row["path"]
                + ". Review the copies first."
            )
        if not row["sources"]:
            raise ValueError(
                "No recorded archive copy for "
                + row["path"]
                + ". Review coverage first."
            )
        choices = set(row["sources"].split(",")) - unavailable
        if not choices:
            raise ValueError(
                "No readable matching archive for "
                + row["path"]
                + ". Reconnect or recheck the source archives."
            )
        key = min(choices, key=rank.get)
        try:
            if key not in locations:
                job = service.job(key)
                if not job["verified"] or job["plan_digest"] != service.plan_digest(
                    key
                ):
                    raise ValueError(
                        "The source archive plan failed its integrity check."
                    )
                root = service._location(job)
                locations[key] = (job, root)
                providers[key] = {
                    "plan": job["plan_digest"],
                    "root": str(root),
                    "identity": identity(root),
                    "files": 0,
                    "bytes": 0,
                }
            job, root = locations[key]
            before = _read_copy(service, job, root, row, cancelled)
        except InterruptedError:
            raise
        except (OSError, ValueError) as error:
            raise Unavailable(key, error) from error
        providers[key]["files"] += 1
        providers[key]["bytes"] += row["size"]
        count += 1
        size += row["size"]
        if count == 1 or count % 100 == 0:
            progress(count)
        # The ordinary plan digest covers the provider ID and physical source
        # fingerprint alongside the relative path, size and SHA-256.
        stamp = json.dumps({"archive": key, "stat": before}, sort_keys=True)
        batch.append((job_id, row["path"], row["size"], stamp, row["digest"]))
        if len(batch) >= 256:
            flush()
    if count != coverage.files or size != coverage.size or not count:
        raise ValueError("The recorded inventory is empty or inconsistent.")
    flush()
    return providers


def plan_rebuild(
    store, project, scan, destination, cancelled=lambda: False, progress=lambda n: None
):
    if not str(destination).strip():
        raise ValueError("Choose a separate folder for the rebuilt project.")
    destination = resolved_root(Path(destination))
    with store.exclusive():
        coverage = Coverage(store, project, scan)
        if not coverage.files:
            raise ValueError("The selected scan has no files to rebuild.")
        roots = [
            store.directory,
            Path(store.project(project)["root"]),
            Path(coverage.scan["root"]),
        ]
        if any(
            is_within(destination, root) or is_within(root, destination)
            for root in roots
        ):
            raise ValueError(
                "Choose a separate location outside project and application folders."
            )
        # A sibling of an archive is fine. Never put the rebuild inside a copy.
        for key, row in coverage.sources.items():
            if is_within(
                destination, Path(row["destination"]) / ("FileOrganiser-" + key)
            ):
                raise ValueError("Choose a destination outside the source archives.")
        service = ArchiveService(store)
        job_id = uuid.uuid4().hex
        store.execute(
            """INSERT INTO jobs(id,project,kind,source,destination,location,created,status)
               VALUES(?,?,'rebuild','Verified archives',?,?,?,'planning')""",
            (
                job_id,
                project,
                str(destination),
                json.dumps({"destination": identity(destination)}),
                now(),
            ),
        )
        try:
            skipped = set()
            while True:
                try:
                    providers = _assemble(
                        service, coverage, job_id, skipped, cancelled, progress
                    )
                    break
                except Unavailable as error:
                    skipped.add(error.archive)
                    store.event(
                        job_id, "source skipped", error.archive + " · " + str(error)
                    )
                    store.execute("DELETE FROM operations WHERE job=?", (job_id,))
            policy = {
                "version": 1,
                "scan": scan,
                "observed": coverage.scan["created"],
                "sources": providers,
                "skipped": sorted(skipped),
                "excluded_files": 0,
            }
            service.finish_plan(job_id, destination, policy)
        except BaseException as error:
            store.execute(
                "UPDATE jobs SET status='planning_failed',error=? WHERE id=?",
                (str(error), job_id),
            )
            raise
        return service.job(job_id)
