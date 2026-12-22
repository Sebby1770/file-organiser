"""Real scan, archive, offline and crash cases for the multi-project library."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from file_organiser.archives import ArchiveService
from file_organiser.checks import ArchiveChecks
from file_organiser.project_api import ProjectController
from file_organiser.project_cli import add_commands, run_command
from file_organiser.projects import ProjectStore
from file_organiser.studio import Studio, studio_report
from file_organiser.studio_sample import create_demo


@pytest.fixture
def demo(tmp_path):
    return create_demo(tmp_path / "Studio")


def targets(*jobs):
    return [{"job": j["id"], "plan_digest": j["plan_digest"]} for j in jobs]


def test_simulate_folder_and_volume_loss_without_live_storage(demo):
    store, first, _, key = demo
    studio = Studio(store)
    summary = studio.overview()
    t = summary["totals"]
    assert (t["projects"], t["unscanned"], t["files"], t["archives"]) == (6, 1, 27, 6)
    assert (t["one"], t["local_only"], t["several"], t["missing"]) == (21, 21, 0, 6)
    bay = next(s for s in summary["locations"] if s["folder"] == first["destination"])
    root = Path(first["destination"])
    root.rename(root.with_name("Disconnected"))
    folder = studio.overview(bay["id"])
    assert folder["totals"]["lost"] == 10
    lost = studio.search(state="lost", without=bay["id"])["rows"]
    assert len(lost) == 10
    assert all(r["current_size"] is not None and r["versions"] for r in lost)
    assert len(studio.search(state="lost", without=bay["id"], project=key)["rows"]) == 5
    assert not studio.search("Trailer", state="lost", without=bay["id"])["rows"]
    assert len(studio.search(state="local")["rows"]) == 21
    assert len(studio.search(state="gaps")["rows"]) == 6
    with pytest.raises(ValueError):
        studio.search(state="lost")
    assert next(p["lost"] for p in folder["projects"] if p["id"] == key) == 5
    all_lost = studio.overview(bay["volume"])["totals"]
    assert all_lost["lost"] == t["matched"] and all_lost["missing"] == t["files"]
    assert all_lost["lost_bytes"] == t["matched_bytes"]
    assert studio.overview()["totals"] == t
    report = studio_report(folder)
    assert "Newly unmatched files" in report
    for secret in (
        key,
        bay["id"],
        str(root),
        root.name,
        "Atlantic light",
        "Trailer.mov",
        "First cut",
    ):
        assert secret not in report
    for args in (("missing",), ("", 0), ("", 3651)):
        with pytest.raises(ValueError):
            studio.overview(*args)


def test_same_content_across_volumes_and_conflicting_metadata(demo):
    store, *_ = demo
    studio = Studio(store)
    forest = [
        j for j in studio.overview()["archives"] if j["label"] == "Forest field notes"
    ]
    # Model a separate filesystem in the saved observations.
    job = forest[0]["id"]
    stamp = json.loads(ArchiveService(store).job(job)["location"])
    stamp["destination"][0] += 1
    store.execute("UPDATE jobs SET location=? WHERE id=?", (json.dumps(stamp), job))
    view = studio.overview()
    assert view["totals"]["several"] == 6
    assert view["totals"]["local_only"] == 15
    other = next(j["location"] for j in view["archives"] if j["id"] == job)
    assert studio.overview(other)["totals"]["lost"] == 0
    store.execute(
        "UPDATE operations SET digest=? WHERE job=? AND path=?",
        ("0" * 64, job, "Credits.txt"),
    )
    assert [r["path"] for r in studio.search(state="conflict")["rows"]] == [
        "Credits.txt"
    ]
    assert len(studio.search(state="gaps")["rows"]) == 7
    for exclude in ("", other):
        t = studio.overview(exclude)["totals"]
        assert t["conflict"] == 1 and t["matched"] == 20


def test_stale_inventory_partial_scan_and_archive_history(demo):
    store, _, _, key = demo
    studio = Studio(store)
    root = Path(store.project(key)["root"])
    (root / "Reels/Swell.mov").write_bytes(b"revised")
    store.scan(key)
    assert studio.overview()["totals"]["matched"] == 20
    assert studio.search(state="gaps", project=key)["rows"][0]["versions"] == 1
    store.scan(key, subtree="Reels")
    view = studio.overview()
    p = next(p for p in view["projects"] if p["id"] == key)
    assert p["reason"] and p["files"] == 0 and view["totals"]["unscanned"] == 2
    assert (
        studio.search("Trailer", project=key, state="history")["rows"][0]["versions"]
        == 2
    )
    store.scan(key)
    store.execute(
        "UPDATE scans SET status='interrupted' WHERE id=?",
        (studio.overview()["projects"][0]["scan"],),
    )
    assert studio.overview()["projects"][0]["reason"] == "Incomplete scan"


def test_catalogue_versions_identical_content_and_one_file_retrieval(demo, tmp_path):
    store, first, latest, key = demo
    studio = Studio(store)
    path = "Delivery/Trailer.mov"
    assert [f["path"] for f in studio.search(state="history")["rows"]] == ["Poster.jpg"]
    assert len(studio.search(state="unarchived")["rows"]) == 6
    assert [f["path"] for f in studio.search("TRaiLER", state="versions")["rows"]] == [
        path
    ]
    copies = studio.search(digest=hashlib.sha256(b"Shared credit sheet").hexdigest())[
        "rows"
    ]
    assert len(copies) == 4 and sum(f["copies"] for f in copies) == 5
    versions = studio.versions(key, path)["versions"]
    newest, older = [v["copies"][0] for v in versions]
    assert newest["id"] == latest["id"] and older["id"] == first["id"]
    assert (
        older["milestone"] == "First cut" and newest["milestone"] == "Festival delivery"
    )
    dest = tmp_path / "retrieval"
    dest.mkdir()
    service = ArchiveService(store)
    plan = service.plan(key, dest, parent=older["id"], paths=[path])
    assert not Path(plan["target"]).exists()
    result = service.run(plan["id"], approve=True)
    assert result["status"] == "verified" and result["files"] == 1
    assert (Path(result["target"]) / path).read_bytes() == b"sample media - 1" * 4096
    assert (
        Path(store.project(key)["root"]) / path
    ).read_bytes() == b"second cut" * 65536
    assert len(studio.versions(key, path)["versions"][1]["copies"]) == 1


def test_search_literal_pagination_unicode_and_zero_byte_files(tmp_path):
    store = ProjectStore(tmp_path / "state")
    folder = tmp_path / "source"
    folder.mkdir()
    for i in range(55):
        (folder / f"Straße_{i:02}%.txt").touch()
    key = store.register(folder, "Search")["id"]
    store.scan(key)
    studio = Studio(store)
    page = studio.search("STRASSE_", key)
    assert page["more"] and len(page["rows"]) == 50
    last = studio.search("%", offset=50)
    assert len(last["rows"]) == 5 and not last["more"]
    assert len({r["path"] for r in page["rows"] + last["rows"]}) == 55
    assert (
        not studio.search("._%")["rows"] and not studio.search(state="history")["rows"]
    )
    for bad in (dict(state="bogus"), dict(project="missing"), dict(digest="bad")):
        with pytest.raises(ValueError):
            studio.search(**bad)


def test_checks_validate_every_target_and_reject_changed_plan(demo):
    store, first, latest, _ = demo
    checks = ArchiveChecks(store)
    for invalid in (
        [],
        [{}],
        targets(first, first),
        targets(first) + [{"job": latest["id"], "plan_digest": "old"}],
    ):
        with pytest.raises(ValueError):
            checks.create(invalid)
    assert checks.history() == []
    run = checks.create(targets(first, latest))
    store.execute("UPDATE jobs SET plan_digest='changed' WHERE id=?", (first["id"],))
    result = checks.run(run)
    assert result["status"] == "attention"
    assert "changed" in result["items"][0]["error"]
    assert result["items"][1]["status"] == "passed"


def test_offline_checks_resume_only_unfinished_archives(demo):
    store, first, latest, _ = demo
    checks = ArchiveChecks(store)
    run = checks.create(targets(first, latest))
    folder = Path(first["destination"])
    away = folder.rename(folder.with_name("Offline"))
    progress = []
    result = checks.run(run, progress=progress.append)
    offline, passed = result["items"]
    assert offline["status"] == "offline" and passed["status"] == "passed"
    assert progress[-1] == latest["files"]
    assert result["status"] == "attention"
    assert checks.service.job(first["id"])["verified"] == first["verified"]
    away.rename(folder)
    resumed = ArchiveChecks(ProjectStore(store.directory)).run(run)
    assert resumed["status"] == "complete" and resumed["items"][1] == passed
    assert checks.history()[0]["passed"] == 2
    assert checks.run(run) == resumed


@pytest.mark.parametrize("broken", ["Delivery/Trailer.mov", ".file-organiser-owner"])
def test_corruption_removes_claim_of_coverage(demo, broken):
    store, first, latest, key = demo
    checks = ArchiveChecks(store)
    run = checks.create(targets(first, latest))
    (Path(first["target"]) / broken).write_bytes(b"damaged")
    result = checks.run(run)
    assert [r["status"] for r in result["items"]] == ["failed", "passed"]
    assert checks.service.job(first["id"])["verified"] is None
    assert len(Studio(store).versions(key, "Delivery/Trailer.mov")["versions"]) == 1
    assert Studio(store).overview()["totals"]["issues"] == 1


def test_cancel_and_resume_batch_with_an_active_lock(demo):
    store, first, latest, _ = demo
    checks = ArchiveChecks(store)
    run = checks.create(targets(first, latest))
    progress = []
    with store.exclusive(checks=True):
        with pytest.raises(ValueError):
            checks.reconcile()
    result = checks.run(run, cancelled=lambda: bool(progress), progress=progress.append)
    assert progress == [1] and result["status"] == "paused"
    assert all(i["status"] == "pending" for i in result["items"])
    assert checks.run(run)["status"] == "complete"


def test_interrupted_process_is_recoverable_without_auto_running(demo, monkeypatch):
    store, first, _, _ = demo
    run = ArchiveChecks(store).create(targets(first))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os,sys; from file_organiser.projects import ProjectStore; "
            "from file_organiser.checks import ArchiveChecks; "
            "ArchiveChecks(ProjectStore(sys.argv[1])).run(sys.argv[2], progress=lambda n:os._exit(77))",
            str(store.directory),
            run,
        ],
        timeout=30,
    )
    assert result.returncode == 77
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(store.directory))
    controller = ProjectController()
    assert controller.checks.detail(run)["status"] == "paused"
    assert controller.archives.job(first["id"])["status"] == "interrupted"
    assert controller.checks.run(run)["status"] == "complete"


def test_demo_is_separate_from_empty_live_library(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_ORGANISER_DATA_DIR", str(tmp_path / "state"))
    controller = ProjectController()
    with pytest.raises(ValueError):
        controller.studio_view(True)
    controller.post({"action": "studio-sample"})
    studio = controller.studio_view(True)
    try:
        assert studio.overview()["totals"]["projects"] == 6
        controller.post({"action": "studio-sample"})
        assert controller.studio_view(True) is studio
        assert controller.studio.overview()["totals"]["projects"] == 0
        with pytest.raises(ValueError):
            controller.checks.create(targets(studio.overview()["archives"][0]))
    finally:
        controller._sample_folder.cleanup()


def test_cli_catalogue_reports_and_check_history(demo, capsys):
    store, first, _, key = demo
    parser = argparse.ArgumentParser()
    add_commands(parser.add_subparsers())

    def command(*args, code=0):
        argv = ["project", "--data-dir", str(store.directory), *args]
        assert run_command(parser.parse_args(argv)) == code
        out = capsys.readouterr().out
        return out if "--report" in args else json.loads(out)

    store.execute("UPDATE jobs SET verified='2000-01-01' WHERE id=?", (first["id"],))
    assert command("studio", "--days", "7")["totals"]["due"] == 1
    assert "Atlantic light" not in command("studio", "--report")
    assert command("catalog", "Trailer")["rows"][0]["versions"] == 2
    assert (
        command("versions", key, "Poster.jpg")["versions"][0]["copies"][0]["id"]
        == first["id"]
    )
    folder = Path(first["destination"])
    away = folder.rename(folder.with_name("Away"))
    run = command("check-archives", first["id"], code=1)["id"]
    assert command("check-runs")[0]["offline"] == 1
    away.rename(folder)
    assert command("resume-checks", run)["status"] == "complete"
    assert command("check-runs", run)["items"][0]["status"] == "passed"


def test_public_simulation_matches_real_archive_observations(demo):
    store, *_ = demo
    studio = Studio(store)
    view = studio.overview()
    preview = json.loads(
        (Path(__file__).resolve().parents[1] / "docs/studio.json").read_text(
            encoding="utf-8"
        )
    )
    assert {p["name"] for p in preview["projects"]} == {
        p["label"] for p in view["projects"]
    }
    paths = {
        (p["name"], name): copies
        for p in preview["projects"]
        for name, copies, _ in p["files"]
    }

    def observed(**options):
        return {
            (r["label"], Path(r["path"]).as_posix()): r["current_size"]
            for r in studio.search(**options)["rows"]
            if r["current_size"] is not None
        }

    current = observed()
    assert {
        (p["name"], name): size
        for p in preview["projects"]
        for name, _, size in p["files"]
    } == current
    assert paths.keys() == current.keys()
    assert {path for path, sites in paths.items() if not sites} == observed(
        state="gaps"
    ).keys()
    service = ArchiveService(store)
    for site in view["locations"]:
        index = preview["sites"].index(Path(site["folder"]).name)
        lost = observed(state="lost", without=site["id"])
        assert {
            path for path, sites in paths.items() if sites == [index]
        } == lost.keys()
        actual = set()
        for job in view["archives"]:
            if job["location"] != site["id"]:
                continue
            for item in service.operations(job["id"]):
                path = job["label"], Path(item["path"]).as_posix()
                if current.get(path) == item["size"]:
                    actual.add(path)
        assert {path for path, sites in paths.items() if index in sites} == actual
