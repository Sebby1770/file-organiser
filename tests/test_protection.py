"""Protection plans use real archive operations, including all interruption tests."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from file_organiser.project_api import ProjectController
from file_organiser.project_cli import add_commands, run_command
from file_organiser.projects import ProjectStore
from file_organiser.protection import Protection, protection_report
from file_organiser.studio import Studio
from file_organiser.studio_sample import create_demo


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "Sample"
    store, *_ = create_demo(root)
    return Protection(store), Studio(store), root / "Retrieval"


def copy(planner, plan, **options):
    return planner.run(plan["id"], plan["digest"], True, **options)


def archive_names(studio):
    return {Path(s["folder"]).name: s["id"] for s in studio.overview()["locations"]}


def snapshot(folder):
    return {
        p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*")
        if p.is_file()
    }


def test_plan_only_missing_files_review_approve_verify_and_reopen(library):
    planner, studio, target = library
    originals = target.parent / "Projects"
    before = snapshot(originals)
    estimate = planner.preview(destination=target)
    assert sum(p["files"] for p in estimate["projects"]) == 6
    assert sum(p.get("baseline", 0) for p in estimate["projects"]) == 21
    plan = planner.prepare(target)
    assert (plan["status"], plan["files"], plan["verified_files"]) == ("planned", 6, 0)
    assert plan["same_volume"]
    ceramics, annual = plan["jobs"]
    assert ceramics["files"] == 1 and annual["files"] == 5
    assert (
        planner.review(plan["id"], ceramics["id"])["rows"][0]["path"]
        == "Cache/Thumbnails.tmp"
    )
    assert planner.review(plan["id"], ceramics["id"], excluded=True)["total"] == 5
    assert not any(target.iterdir())
    for approval, digest in (
        (False, plan["digest"]),
        (True, "stale"),
        ("true", plan["digest"]),
    ):
        with pytest.raises(ValueError):
            planner.run(plan["id"], digest, approval)
    with pytest.raises(ValueError):
        planner.service.run(annual["id"], approve=True)
    with pytest.raises(ValueError):
        planner.review(plan["id"], studio.overview()["archives"][0]["id"])
    assert not any(target.iterdir())
    result = copy(planner, plan)
    assert result["status"] == "complete" and result["verified_files"] == 6
    assert (result["before"], result["current"], result["total"]) == (21, 27, 27)
    assert studio.overview()["totals"]["matched"] == 27
    assert not studio.search(state="gaps")["rows"]
    assert snapshot(originals) == before
    for job in result["jobs"]:
        fields = dict(planner.service.report_fields(job["id"]))
        assert fields["Scope"].startswith("Targeted protection selection")
        for op in planner.service.operations(job["id"]):
            assert (Path(job["target"]) / op["path"]).read_bytes() == (
                Path(job["source"]) / op["path"]
            ).read_bytes()
    reopened = Protection(ProjectStore(planner.store.directory))
    assert reopened.history()[0]["status"] == "complete"
    assert copy(reopened, plan) == result
    report = protection_report(result)
    assert "currently verified jobs" in report
    for private in (
        str(target),
        plan["id"],
        plan["digest"],
        "Letterpress",
        "Cache/",
        ceramics["id"],
    ):
        assert private not in report


def test_joint_outage_and_separate_volume_rules(library):
    planner, studio, target = library
    sites = archive_names(studio)
    outage = sites["Edit suite"] + "," + sites["Field kit"]
    assert studio.overview(outage)["totals"]["lost"] == 11
    assert len(studio.search(state="lost", without=outage)["rows"]) == 11
    assert studio.overview(sites["Edit suite"])["totals"]["lost"] == 0
    assert sum(p["files"] for p in planner.preview("separate")["projects"]) == 27
    with pytest.raises(ValueError):
        planner.prepare(target, "separate")
    with pytest.raises(ValueError):
        planner.prepare(target, "loss", studio.overview()["locations"][0]["volume"])
    with pytest.raises(ValueError):
        planner.prepare(target.parent / "Field kit", "loss", outage)
    assert not any(target.iterdir())
    plan = planner.prepare(target, "loss", outage)
    assert plan["files"] == 11
    copy(planner, plan)
    result = planner.detail(plan["id"])
    assert (result["before"], result["current"]) == (10, 21)
    assert studio.overview(outage)["totals"]["lost"] == 0
    assert studio.overview()["totals"]["missing"] == 6
    planner.store.scan(plan["jobs"][0]["project"])
    assert planner.detail(plan["id"])["current"] is None


def test_budget_only_clip_by_explicit_project_and_no_self_archiving(library):
    planner, studio, target = library
    project = next(p for p in planner.preview()["projects"] if p["files"] == 1)
    for size in (-1, False, 1.5, project["bytes"] - 1):
        with pytest.raises(ValueError):
            planner.prepare(target, budget=size)
    for selection in ([], ["missing"], [project["id"]] * 2, "bad"):
        with pytest.raises(ValueError):
            planner.prepare(target, projects=selection)
    for location in (
        target.parent / "Projects" / "Atlantic light",
        target.parent,
        planner.store.directory,
        Path(
            studio.versions(
                studio.search("Trailer")["rows"][0]["project"], "Delivery/Trailer.mov"
            )["versions"][0]["copies"][0]["destination"]
        ),
    ):
        with pytest.raises(ValueError):
            planner.prepare(location)
    assert planner.history() == []
    plan = planner.prepare(target, projects=[project["id"]], budget=project["bytes"])
    assert plan["files"] == 1
    assert copy(planner, plan)["verified_files"] == 1
    assert studio.overview()["totals"]["matched"] == 22


@pytest.mark.parametrize(
    "change", ["inventory", "source", "destination", "occupied", "operation", "plan"]
)
def test_reject_stale_plan_before_writing_even_the_first_archive(library, change):
    planner, _, target = library
    plan = planner.prepare(target)
    last = plan["jobs"][-1]
    store = planner.store
    if change == "inventory":
        store.scan(last["project"])
    elif change == "source":
        (Path(last["source"]) / "Invoice.pdf").write_bytes(b"revised")
    elif change == "destination":
        target.rename(target.with_name("Disconnected"))
        target.mkdir()
    elif change == "occupied":
        Path(last["target"]).mkdir()
    elif change == "operation":
        store.execute("UPDATE operations SET size=size+1 WHERE job=?", (last["id"],))
    else:
        store.execute(
            "UPDATE protection_plans SET body=body||' ' WHERE id=?", (plan["id"],)
        )
    with pytest.raises(ValueError):
        copy(planner, plan)
    assert not Path(plan["jobs"][0]["target"]).exists()
    assert not any(p.is_file() for p in target.rglob("*"))


def test_pause_and_resume_after_first_project(library):
    planner, _, target = library
    plan = planner.prepare(target)
    progress = []
    paused = copy(
        planner, plan, cancelled=lambda: bool(progress), progress=progress.append
    )
    assert paused["status"] == "paused" and paused["verified_files"] == 1
    assert not Path(paused["jobs"][1]["target"]).exists()
    resumed = copy(planner, plan)
    assert resumed["jobs"][0]["verified"] == paused["jobs"][0]["verified"]
    assert resumed["verified_files"] == 6


def test_abrupt_exit_keeps_partial_copy_resumable_without_auto_start(
    library, monkeypatch
):
    planner, _, target = library
    plan = planner.prepare(target)
    code = """import os,sys
from file_organiser.protection import Protection
from file_organiser.projects import ProjectStore
Protection(ProjectStore(sys.argv[1])).run(sys.argv[2],sys.argv[3],True,progress=lambda n:os._exit(73) if n==2 else None)
"""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(planner.store.directory),
            plan["id"],
            plan["digest"],
        ],
        timeout=60,
    )
    assert result.returncode == 73
    assert planner.detail(plan["id"])["status"] == "running"
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(planner.store.directory))
    reopened = Protection(ProjectController().store)
    assert reopened.detail(plan["id"])["status"] == "paused"
    assert copy(reopened, plan)["verified_files"] == 6


def test_block_conflicting_or_wrong_source_and_changed_capacity(library, monkeypatch):
    planner, studio, target = library
    sites = archive_names(studio)
    forest = next(
        j for j in studio.overview()["archives"] if j["label"] == "Forest field notes"
    )
    planner.store.execute(
        "UPDATE operations SET digest=? WHERE job=? AND path=?",
        ("0" * 64, forest["id"], "Session.wav"),
    )
    preview = planner.preview("loss", sites["Edit suite"] + "," + sites["Field kit"])
    assert sum(r["conflicts"] for r in preview["projects"]) == 1
    assert sum(r["files"] for r in preview["projects"]) == 10
    trailer = studio.search("Trailer")["rows"][0]
    job = studio.versions(trailer["project"], trailer["path"])["versions"][0]["copies"][
        0
    ]["id"]
    planner.store.execute("UPDATE operations SET digest=? WHERE job=?", ("f" * 64, job))
    with pytest.raises(ValueError, match="differs"):
        planner.prepare(target, "loss", sites["Field kit"])
    assert not any(target.iterdir())
    plan = planner.prepare(target)
    from types import SimpleNamespace

    monkeypatch.setattr(
        "file_organiser.protection.shutil.disk_usage", lambda p: SimpleNamespace(free=0)
    )
    with pytest.raises(ValueError, match="space"):
        copy(planner, plan)
    assert not any(target.iterdir())


def test_cli_scope_manifest_and_report(library, capsys):
    planner, studio, target = library
    parser = argparse.ArgumentParser()
    add_commands(parser.add_subparsers())

    def call(*args):
        command = [
            "project",
            "--data-dir",
            str(planner.store.directory),
            "protect",
            *args,
        ]
        assert run_command(parser.parse_args(command)) == 0
        out = capsys.readouterr().out
        return out if "--report" in args else json.loads(out)

    assert len(call("preview")["projects"]) == 6
    plan = call("plan", str(target), "--all")
    assert call("list")[0]["id"] == plan["id"]
    assert call("review", plan["id"], "--job", plan["jobs"][0]["id"])["total"] == 1
    assert (
        call("run", plan["id"], "--plan-digest", plan["digest"], "--approve")["status"]
        == "complete"
    )
    assert plan["digest"] not in call("review", plan["id"], "--report")
    assert studio.overview()["totals"]["matched"] == 27


def test_goal_on_another_volume_and_empty_files(tmp_path, monkeypatch):
    """Use different recorded volume IDs while retaining real file I/O."""
    from file_organiser.projects import identity

    store = ProjectStore(tmp_path / "state")
    folder = tmp_path / "Working"
    folder.mkdir()
    (folder / "Notes.txt").write_bytes(b"")
    key = store.register(folder, "Zero bytes")["id"]
    store.scan(key)
    target = tmp_path / "External"
    target.mkdir()
    target = target.resolve()

    def device(path):
        device, inode = identity(path)
        return [device + int(Path(path) == target), inode]

    monkeypatch.setattr("file_organiser.protection.identity", device)
    monkeypatch.setattr("file_organiser.archives.identity", device)
    planner = Protection(store)
    scope = planner.prepare(target, "separate", budget=0)
    assert not scope["same_volume"] and scope["files"] == 1 and not scope["bytes"]
    result = copy(planner, scope)
    assert result["before"] == 0 and result["current"] == 1
    assert (Path(result["jobs"][0]["target"]) / "Notes.txt").read_bytes() == b""
    assert not planner.preview("separate")["projects"][0]["files"]


def test_sample_rejects_external_destinations_and_unauthorized_selection(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(tmp_path / "state"))
    controller = ProjectController()
    controller.post({"action": "studio-sample"})
    try:
        for overrides in (
            {"destination": str(tmp_path)},
            {"sample": "true"},
            {"projects": None},
        ):
            with pytest.raises(ValueError):
                controller.post(
                    {"action": "protection-plan", "sample": True, **overrides}
                )
        assert controller.store.projects() == []
        assert not any(controller._sample_target.iterdir())
    finally:
        controller._sample_folder.cleanup()


def test_orphaned_unapproved_jobs_are_retired_on_restart(library):
    planner, _, target = library
    plan = planner.prepare(target)
    with planner.store.exclusive(checks=True):
        with pytest.raises(ValueError):
            planner.reconcile()
    planner.store.execute("DELETE FROM protection_plans WHERE id=?", (plan["id"],))
    planner.reconcile()
    assert all(
        planner.service.job(j["id"])["status"] == "planning_failed"
        for j in plan["jobs"]
    )
    assert not any(target.iterdir())
