"""Project commands use the same persistent services as the desktop workspace."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from .projects import ProjectStore
from .archives import ArchiveService
from .checks import ArchiveChecks
from .studio import Studio, studio_report
from .protection import GOALS, Protection, protection_report
from . import handoff_check
from .handoff_reviews import (
    MAX_REVIEW_BYTES,
    change_choices,
    preview_review,
    review_detail,
    reviews,
    save_review,
)
from .handoff_zip import export_zip
from .handoff_zip_check import check_zip
from .handoff_sources import choices, handoff_projects
from .handoffs import HandoffService, MAX_FILES, MAX_MANIFEST_BYTES
from .coverage import Coverage
from .rebuild import plan_rebuild
from .recovery_map import RecoveryMap, export_map


def _handoff_commands(commands):
    group = commands.add_parser(
        "handoff", help="Deliver files, verify a package and review client feedback."
    )
    actions = group.add_subparsers(dest="handoff_command", required=True)
    actions.add_parser("projects", help="List project IDs and current scan IDs.")
    files = actions.add_parser(
        "files", help="Browse a full scan for exact paths to deliver."
    )
    files.add_argument("project")
    files.add_argument("scan")
    files.add_argument("--search", default="", help="Match part of a project path.")
    files.add_argument("--category", default="")
    files.add_argument(
        "--folder", default="", help="Top-level folder or . for root files."
    )
    files.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Skip this many results. Pages contain up to 50.",
    )
    history = actions.add_parser("list", help="Show recent handoff plans.")
    history.add_argument(
        "--project", default="", help="Limit results to this project ID."
    )
    plan = actions.add_parser(
        "plan", help="Hash selected files and preview delivery without copying."
    )
    plan.add_argument("project")
    plan.add_argument("scan")
    plan.add_argument("destination", type=Path)
    selected = plan.add_mutually_exclusive_group(required=True)
    selected.add_argument(
        "--file",
        action="append",
        help="Exact project-relative path. Repeat to add files.",
    )
    selected.add_argument(
        "--files-from",
        type=Path,
        help="UTF-8 list of exact project-relative paths, one per line.",
    )
    plan.add_argument("--title", required=True)
    plan.add_argument("--sender", default="")
    plan.add_argument("--message", default="")
    plan.add_argument(
        "--layout",
        choices=("folders", "grouped", "flat"),
        default="folders",
        help="Keep folders (default), group by category, or flatten.",
    )
    review = actions.add_parser(
        "review", help="Inspect the selected paths, target and approval digest."
    )
    review.add_argument("id")
    run = actions.add_parser("run", help="Approve or resume the reviewed delivery.")
    run.add_argument("id")
    run.add_argument("--approve", action="store_true", required=True)
    run.add_argument(
        "--plan-digest", required=True, help="Exact plan_digest from review."
    )
    export = actions.add_parser(
        "zip", help="Create or recheck a verified ZIP next to a completed handoff."
    )
    export.add_argument("id", help="Completed handoff ID.")
    export.add_argument(
        "--checksum",
        required=True,
        help="Delivery.json SHA-256 from the handoff review.",
    )
    verify = actions.add_parser(
        "verify", help="Check a folder or ZIP in place without a project database."
    )
    verify.add_argument(
        "path",
        type=Path,
        help="Delivery folder or File Organiser ZIP. No files are extracted.",
    )
    verify.add_argument(
        "--checksum",
        required=True,
        help="SHA-256 of Delivery.json shared separately by the sender.",
    )
    feedback = actions.add_parser(
        "feedback", help="Preview client feedback, then save the exact reviewed JSON."
    )
    feedback.add_argument(
        "file", type=Path, help="Review JSON returned by the client, up to 1 MiB."
    )
    feedback.add_argument(
        "--run", default="", metavar="ID", help="Only match this completed handoff."
    )
    feedback.add_argument(
        "--save",
        metavar="DIGEST",
        help="Save using the exact id from feedback preview.",
    )
    responses = actions.add_parser(
        "responses", help="List saved responses or inspect one review for a handoff."
    )
    responses.add_argument("id", help="Completed handoff ID.")
    responses.add_argument(
        "--review", metavar="DIGEST", help="Show private details for this response id."
    )
    responses.add_argument(
        "--changes",
        action="store_true",
        help="With --review, list requested changes from the latest full scan, including skipped files.",
    )


def _read_feedback(path):
    path = path.expanduser()
    info = path.lstat()
    if not 0 < info.st_size <= MAX_REVIEW_BYTES:
        raise ValueError("Choose a feedback JSON file up to 1 MiB.")
    parent, name = (None, path) if handoff_check._USE_FDS else (path.parent, path.name)
    with handoff_check._reader(parent, name, info) as reader:
        raw = reader.read(MAX_REVIEW_BYTES + 1)
    if len(raw) != info.st_size:
        raise ValueError("Feedback changed while reading. Choose the file again.")
    return raw


def _selected_paths(path):
    path = path.expanduser()
    if not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError("Provide a readable UTF-8 file list up to 32 MiB.")
    paths = []
    with path.open(encoding="utf-8-sig") as lines:
        for line in lines:
            name = line.removesuffix("\n")
            if name:
                if len(paths) >= MAX_FILES:
                    raise ValueError("Choose at most 5,000 files.")
                paths.append(name)
    return paths


def _handoff(store, args):
    action = args.handoff_command
    if action == "projects":
        return handoff_projects(store)
    if action == "files":
        return choices(
            store,
            args.project,
            args.scan,
            args.search,
            args.category,
            args.folder,
            args.offset,
        )
    if action == "zip":
        return export_zip(store, args.id, args.checksum)
    if action == "feedback":
        raw = _read_feedback(args.file)
        if args.save is not None:
            return save_review(store, raw, args.save, args.run)
        return preview_review(store, raw, args.run)
    if action == "responses":
        if args.changes and args.review is None:
            raise ValueError("Choose a response with --review before using --changes.")
        if args.review is None:
            return reviews(store, args.id)
        if args.changes:
            return change_choices(store, args.id, args.review)
        return review_detail(store, args.id, args.review)
    service = HandoffService(store)
    if action == "list":
        return service.history(args.project)
    if action == "plan":
        paths = args.file if args.file is not None else _selected_paths(args.files_from)
        return service.prepare(
            args.project,
            args.scan,
            args.destination,
            paths,
            args.title,
            args.sender,
            args.message,
            args.layout,
        )
    if action == "review":
        return service.detail(args.id)
    return service.run(args.id, args.plan_digest, args.approve)


def add_commands(parser):
    group = parser.add_parser(
        "project", help="Persistent projects, verified archives, and restores."
    )
    group.add_argument(
        "--data-dir", type=Path, help="Local application database directory."
    )
    commands = group.add_subparsers(dest="project_command", required=True)
    register = commands.add_parser(
        "add", help="Register a folder as a persistent project."
    )
    register.add_argument("folder", type=Path)
    register.add_argument("--label", default="")
    commands.add_parser("list")
    _handoff_commands(commands)
    protect = commands.add_parser(
        "protect", help="Plan and verify targeted archives across projects."
    )
    protection = protect.add_subparsers(dest="protection_command", required=True)
    protection.add_parser("list", help="Show recent protection plans.")
    for name in ("preview", "plan"):
        subcommand = protection.add_parser(
            name,
            help="Estimate from records."
            if name == "preview"
            else "Prepare a reviewable plan without copying.",
        )
        subcommand.add_argument(
            "destination", type=Path, nargs="?" if name == "preview" else None
        )
        subcommand.add_argument("--goal", choices=GOALS, default="gaps")
        subcommand.add_argument(
            "--without",
            default="",
            help="Comma-separated folder or volume IDs for --goal loss.",
        )
        if name == "plan":
            selection = subcommand.add_mutually_exclusive_group(required=True)
            selection.add_argument(
                "--project",
                action="append",
                help="Select a project ID. Repeat for more.",
            )
            selection.add_argument(
                "--all", action="store_true", help="Include every eligible project."
            )
            subcommand.add_argument("--budget", type=int, help="Maximum bytes to copy.")
    inspect = protection.add_parser(
        "review", help="Inspect jobs, selected paths or a private summary."
    )
    inspect.add_argument("id")
    inspect.add_argument("--job")
    inspect.add_argument("--excluded", action="store_true")
    inspect.add_argument("--offset", type=int, default=0)
    inspect.add_argument("--search", default="")
    inspect.add_argument("--report", action="store_true")
    execute = protection.add_parser("run", help="Approve or resume the reviewed plan.")
    execute.add_argument("id")
    execute.add_argument("--plan-digest", required=True)
    execute.add_argument("--approve", action="store_true", required=True)
    studio = commands.add_parser(
        "studio", help="Review all project inventories and model a storage loss."
    )
    studio.add_argument(
        "--days",
        type=int,
        default=30,
        help="Age at which an archive check becomes due.",
    )
    studio.add_argument(
        "--without",
        default="",
        help="Comma-separated folder or volume IDs from the studio summary.",
    )
    studio.add_argument(
        "--report", action="store_true", help="Print an aggregate HTML report."
    )
    catalog = commands.add_parser(
        "catalog",
        help="Search inventories and verified archive history across projects.",
    )
    catalog.add_argument("search", nargs="?", default="")
    catalog.add_argument("--project", default="")
    catalog.add_argument(
        "--state",
        choices=[
            "archived",
            "history",
            "versions",
            "unarchived",
            "lost",
            "gaps",
            "local",
            "conflict",
        ],
        default="",
    )
    catalog.add_argument(
        "--without",
        default="",
        help="Simulate a folder or volume loss with --state lost.",
    )
    catalog.add_argument("--digest", default="")
    catalog.add_argument("--offset", type=int, default=0)
    versions = commands.add_parser(
        "versions", help="Show archived file versions and locations."
    )
    versions.add_argument("id")
    versions.add_argument("path")
    batch = commands.add_parser(
        "check-archives", help="Recheck the contents of selected verified archives."
    )
    batch.add_argument("jobs", nargs="+")
    history = commands.add_parser(
        "check-runs", help="List recent verification runs or show a run's results."
    )
    history.add_argument("run", nargs="?")
    resume = commands.add_parser(
        "resume-checks", help="Resume or retry the unfinished archives in a batch."
    )
    resume.add_argument("run")
    write = commands.add_parser(
        "map-export",
        help="Save a private, portable recovery map without overwriting a file.",
    )
    write.add_argument("id")
    write.add_argument("scan")
    write.add_argument("output", type=Path)
    for name, desc in [
        ("map-inspect", "Preview coverage from archive ownership markers."),
        ("map-check", "Read every selected copy and check its SHA-256."),
        ("map-plan", "Prepare a recovery, including on a fresh installation."),
    ]:
        cmd = commands.add_parser(name, help=desc)
        cmd.add_argument("map", type=Path)
        cmd.add_argument(
            "--folder",
            action="append",
            type=Path,
            default=[],
            help="Archive or parent folder. Repeat to add drives.",
        )
        cmd.add_argument(
            "--omit",
            action="append",
            default=[],
            help="Ignore an archive ID. Repeat to simulate multiple losses.",
        )
        cmd.add_argument(
            "--checksum", help="Require this previously reviewed map checksum."
        )
        if name == "map-plan":
            cmd.add_argument("destination", type=Path)
            cmd.add_argument(
                "--allow-partial",
                action="store_true",
                help="Explicitly allow a partial plan with documented exclusions.",
            )
        if name == "map-check":
            cmd.add_argument(
                "--redact",
                action="store_true",
                help="Print only aggregate counts, time and method.",
            )
    recover = commands.add_parser(
        "import-archive", help="Verify and reopen an archive using a private manifest."
    )
    recover.add_argument("manifest", type=Path)
    recover.add_argument("folder", type=Path)
    recover.add_argument("--label", default="")
    for name in ("scan", "changes", "jobs", "timeline", "snapshot"):
        item = commands.add_parser(name)
        item.add_argument("id")
        if name == "changes":
            item.add_argument(
                "--since", help="Earlier scan ID (defaults to the previous scan)."
            )
            item.add_argument(
                "--until", help="Later scan ID (defaults to the latest scan)."
            )
            item.add_argument(
                "--kind", choices=["added", "changed", "removed"], default=""
            )
            item.add_argument("--search", default="")
            item.add_argument("--offset", type=int, default=0)
        if name == "scan":
            item.add_argument(
                "--subtree",
                help="Refresh only a relative subfolder. Full traversal is required before archiving.",
            )
    coverage = commands.add_parser(
        "coverage", help="Inspect recorded archive coverage of a full scan."
    )
    coverage.add_argument("id")
    coverage.add_argument("scan")
    coverage.add_argument(
        "--state", choices=["missing", "conflict", "single", "multiple"], default=""
    )
    coverage.add_argument("--search", default="")
    coverage.add_argument("--offset", type=int, default=0)
    for name, help_text in [
        (
            "rebuild-plan",
            "Check matching archives and prepare a full milestone rebuild.",
        ),
        (
            "fill-gaps",
            "Plan a partial copy of files with no recorded match in the latest scan.",
        ),
    ]:
        item = commands.add_parser(name, help=help_text)
        item.add_argument("id")
        item.add_argument("scan")
        item.add_argument("destination", type=Path)
    edit = commands.add_parser("edit")
    edit.add_argument("id")
    edit.add_argument("--label", required=True)
    edit.add_argument("--folder", type=Path)
    review = commands.add_parser("review")
    review.add_argument("job")
    review.add_argument("--search", default="")
    review.add_argument("--offset", type=int, default=0)
    review.add_argument("--excluded", action="store_true")
    search = commands.add_parser("files")
    search.add_argument("id")
    search.add_argument("--search", default="")
    search.add_argument("--offset", type=int, default=0)
    plan = commands.add_parser(
        "plan", help="Hash and preview a copy plan. Sources are retained."
    )
    plan.add_argument("id")
    plan.add_argument(
        "--since",
        help="Copy only added and metadata-changed files since this full scan ID.",
    )
    plan.add_argument("destination", type=Path)
    plan.add_argument("--category", action="append", dest="categories")
    plan.add_argument(
        "--exclude",
        action="append",
        help="Case-sensitive glob matching a relative path. Repeatable.",
    )
    restore = commands.add_parser(
        "restore-plan", help="Prepare a restore from a verified archive job."
    )
    restore.add_argument("job")
    restore.add_argument("destination", type=Path)
    restore.add_argument(
        "--path",
        action="append",
        dest="paths",
        help="Restore only this exact manifest path. Repeatable.",
    )
    run = commands.add_parser("run", help="Apply or resume a reviewed archive plan.")
    run.add_argument("job")
    run.add_argument(
        "--approve",
        action="store_true",
        help="Approve first execution of this exact persisted plan.",
    )
    run.add_argument(
        "--plan-digest", help="Require the SHA-256 plan fingerprint seen during review."
    )
    for name in ("verify", "status", "manifest", "receipt"):
        item = commands.add_parser(name)
        item.add_argument("job")


def run_command(args):
    command = args.project_command
    if command == "handoff" and args.handoff_command == "verify":
        path = args.path.expanduser()
        check = (
            check_zip
            if stat.S_ISREG(path.lstat().st_mode)
            else handoff_check.check_handoff
        )
        result = check(path, args.checksum)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["status"] == "verified" else 1

    store = ProjectStore(args.data_dir)
    archive = ArchiveService(store)
    if command == "add":
        result = store.register(args.folder, args.label)
    elif command == "import-archive":
        result = archive.import_archive(args.manifest, args.folder, args.label)
    elif command == "list":
        result = store.projects()
    elif command == "scan":
        result = store.scan(args.id, subtree=args.subtree)
    elif command == "edit":
        result = store.update_project(args.id, args.label, args.folder)
    elif command == "timeline":
        result = store.timeline(args.id)
    elif command == "snapshot":
        result = store.storage_snapshot(args.id)
    elif command == "review":
        result = archive.review(args.job, args.search, args.offset, args.excluded)
    elif command == "files":
        result = store.files(args.id, args.search, args.offset)
    elif command == "changes":
        result = store.changes(
            args.id,
            args.since,
            args.until,
            args.search,
            "metadata changed" if args.kind == "changed" else args.kind,
            args.offset,
        )
    elif command == "jobs":
        result = archive.jobs(args.id)
    elif command == "plan":
        result = archive.plan(
            args.id,
            args.destination,
            args.categories,
            exclude=args.exclude,
            since=args.since,
        )
    elif command == "handoff":
        result = _handoff(store, args)
    elif command == "protect":
        planner = Protection(store)
        action = args.protection_command
        if action == "list":
            result = planner.history()
        elif action == "preview":
            result = planner.preview(args.goal, args.without, args.destination)
        elif action == "plan":
            result = planner.prepare(
                args.destination, args.goal, args.without, args.project, args.budget
            )
        elif action == "review":
            if args.report:
                print(protection_report(planner.detail(args.id)))
                return 0
            result = (
                planner.review(
                    args.id, args.job, args.search, args.offset, args.excluded
                )
                if args.job
                else planner.detail(args.id)
            )
        else:
            result = planner.run(args.id, args.plan_digest, args.approve)
    elif command == "studio":
        result = Studio(store).overview(args.without, args.days)
        if args.report:
            print(studio_report(result))
            return 0
    elif command == "catalog":
        result = Studio(store).search(
            args.search,
            args.project,
            args.state,
            args.offset,
            args.digest,
            args.without,
        )
    elif command == "versions":
        result = Studio(store).versions(args.id, args.path)
    elif command == "check-runs":
        checks = ArchiveChecks(store)
        result = checks.detail(args.run) if args.run else checks.history()
    elif command == "check-archives":
        checks = ArchiveChecks(store)
        targets = [
            {"job": key, "plan_digest": archive.job(key)["plan_digest"]}
            for key in args.jobs
        ]
        result = checks.run(checks.create(targets))
    elif command == "resume-checks":
        result = ArchiveChecks(store).run(args.run)
    elif command == "map-export":
        payload = export_map(store, args.id, args.scan)
        with args.output.open("xb") as output:
            output.write(payload)
        result = {"checksum": json.loads(payload)["checksum"], "path": str(args.output)}
    elif command in ("map-inspect", "map-check", "map-plan"):
        recovery = RecoveryMap(args.map, args.folder, args.checksum, args.omit)
        if command == "map-inspect":
            result = recovery.inspect()
        elif command == "map-check":
            result = recovery.check()
            if args.redact:
                result = result["report"]
        else:
            result = recovery.plan(
                store, args.destination, allow_partial=args.allow_partial
            )
    elif command == "coverage":
        result = Coverage(store, args.id, args.scan).review(
            args.search, args.state, args.offset
        )
    elif command == "rebuild-plan":
        result = plan_rebuild(store, args.id, args.scan, args.destination)
    elif command == "fill-gaps":
        result = archive.plan(
            args.id, args.destination, expected_scan=args.scan, gaps_only=True
        )
    elif command == "restore-plan":
        original = archive.job(args.job)
        result = archive.plan(
            original["project"], args.destination, parent=args.job, paths=args.paths
        )
    elif command == "run":
        result = archive.run(
            args.job, approve=args.approve, expected_digest=args.plan_digest
        )
    elif command == "verify":
        result = archive.verify(args.job)
    elif command == "status":
        result = archive.job(args.job)
    elif command == "manifest":
        result = archive.manifest(args.job)
    else:
        print(archive.receipt(args.job))
        return 0
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if (
        command in ("check-archives", "resume-checks")
        or (command == "protect" and args.protection_command == "run")
        or (command == "handoff" and args.handoff_command in ("run", "zip"))
    ) and result["status"] != "complete":
        return 1
    return 0
