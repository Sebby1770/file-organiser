"""Run an isolated scan, archive, verify and restore through a packaged app."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile


def smoke_handoff(request, action):
    """Use the isolated sample library for both sender and recipient checks."""
    route = "/api/projects/handoffs?sample=1"
    library = json.loads(request(route))
    project = next(p for p in library["projects"] if p["label"] == "Atlantic light")
    inventory = json.loads(
        request(
            f"{route}&project={project['id']}&scan={project['scan']}&folder=Delivery"
        )
    )
    selected = [row["path"] for row in inventory["rows"] if not row["blocked"]]
    if selected != ["Delivery/Trailer.mov"] or library["history"]:
        raise RuntimeError("Unexpected sample handoff inventory")
    plan = action(
        action="handoff-plan",
        sample=True,
        project=project["id"],
        scan=project["scan"],
        paths=selected,
        title="Festival preview",
        layout="flat",
    )
    review = json.loads(request(route + "&id=" + plan["id"]))
    target = Path(review["target"])
    if target.exists() or review["files"] != 1 or "entries" in plan:
        raise RuntimeError(
            "Handoff plan was not private or wrote files before approval"
        )
    result = action(
        action="handoff-run",
        sample=True,
        run=plan["id"],
        approve=True,
        plan_digest=review["plan_digest"],
    )
    if (
        result["status"] != "complete"
        or (target / "Files" / "Trailer.mov").read_bytes() != b"second cut" * 65536
    ):
        raise RuntimeError("Sample handoff payload differs")
    receipt = (target / "Start here.html").read_bytes()
    manifest = (target / "Delivery.json").read_bytes()
    if (
        hashlib.sha256(manifest).hexdigest() != review["checksum"]
        or json.loads(manifest)["receipt"]
        != {"size": len(receipt), "sha256": hashlib.sha256(receipt).hexdigest()}
        or not all(
            text in receipt
            for text in (b"Festival preview", b"Trailer.mov", b"crypto.subtle.digest")
        )
        or any(
            text in receipt + manifest
            for text in (
                b"Atlantic light",
                b"Credits.txt",
                b"Delivery/Trailer.mov",
                project["id"].encode(),
                review["plan_digest"].encode(),
            )
        )
    ):
        raise RuntimeError(
            "Handoff receipt incomplete or contains private project information"
        )
    checked = action(action="handoff-check", sample=True, run=plan["id"])
    if (
        checked["status"] != "verified"
        or checked["matched"] != 1
        or json.loads(request(route))["history"][0]["status"] != "complete"
        or json.loads(request("/api/projects/handoffs"))["history"]
    ):
        raise RuntimeError("Sample handoff verification or isolation failed")
    export = action(
        action="handoff-zip", run=plan["id"], checksum=review["checksum"], sample=True
    )
    path = target.with_suffix(".zip")
    if (
        export["status"] != "complete"
        or Path(export["path"]) != path
        or export["archive_sha256"] != hashlib.sha256(path.read_bytes()).hexdigest()
    ):
        raise RuntimeError("Verified sample ZIP was not published as expected")
    with ZipFile(path) as archive:
        contents = {
            f"{target.name}/Delivery.json": manifest,
            f"{target.name}/Start here.html": receipt,
            f"{target.name}/Files/Trailer.mov": b"second cut" * 65536,
        }
        if sorted(archive.namelist()) != sorted(contents) or any(
            archive.read(name) != data for name, data in contents.items()
        ):
            raise RuntimeError("Sample ZIP contains unreviewed or changed files")
    checked_zip = action(
        action="handoff-check", run=plan["id"], sample=True, container="zip"
    )
    if (
        checked_zip["container"] != "zip"
        or checked_zip["status"] != "verified"
        or checked_zip["matched"] != 1
        or checked_zip["archive_sha256"] != export["archive_sha256"]
    ):
        raise RuntimeError("Independent ZIP check failed")

    reply = {
        "format": "file-organiser-review-v1",
        "token": review["review_token"],
        "reviewer": "Example",
        "message": "",
        "checked": True,
        "items": [{"index": 0, "decision": "changes", "note": "Shorter please"}],
    }
    payload = base64.b64encode(json.dumps(reply).encode("utf-8")).decode("ascii")
    preview = action(action="feedback-preview", sample=True, payload=payload)["review"]
    if preview["saved"] or preview["run"] != plan["id"] or preview["changes"] != 1:
        raise RuntimeError("Review preview saved or matched the wrong delivery")
    saved = action(
        action="feedback-save", sample=True, payload=payload, digest=preview["id"]
    )["review"]
    revised = json.loads(
        request(f"{route}&repeat={plan['id']}&response={preview['id']}")
    )
    if (
        not saved["saved"]
        or [row["path"] for row in revised["rows"]] != selected
        or json.loads(request("/api/projects/handoffs?inbox=1"))["responses"]
    ):
        raise RuntimeError("Sample feedback isolation or revision selection failed")


def smoke(binary, root):
    for folder in ("source", "archive", "restore"):
        (root / folder).mkdir()
    (root / "source" / "check.txt").write_bytes(b"fixture\n")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    headers = {"Content-Type": "application/json"}

    def request(url, body=None):
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            client.request(
                "GET" if body is None else "POST",
                url,
                None if body is None else json.dumps(body),
                headers,
            )
            response = client.getresponse()
            data = response.read()
            if response.status != 200:
                raise RuntimeError((url, response.status, data[:300]))
            return data
        finally:
            client.close()

    def action(**body):
        data = json.loads(request("/api/projects", body))
        if "task" not in data:
            return data
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            task = json.loads(request("/api/projects"))["task"]
            if task["status"] == "complete":
                return task["result"]
            if task["status"] == "error":
                raise RuntimeError(task["error"])
            time.sleep(0.1)
        raise RuntimeError("Operation timed out")

    env = {**os.environ, "FILE_ORGANISER_DATA_DIR": str(root / "state")}
    process = subprocess.Popen([str(binary), "--no-browser", str(port)], env=env)
    try:
        deadline = time.monotonic() + 45
        while True:
            try:
                page = request("/")
                break
            except OSError:
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        token = re.search(rb'name="file-organiser-session" content="([^"]+)"', page)
        if (
            not token
            or b"project-area" not in page
            or b"project-choice" not in request("/projects.js")
            or b"createRecoveryView" not in request("/recovery.js")
            or b"createPortableRecovery" not in request("/portable.js")
            or b".composition" not in request("/studio.css")
            or b"createStudioLibrary" not in request("/library.js")
            or b".lib-chart" not in request("/library.css")
            or b"createProtectionPlanner" not in request("/protection.js")
            or b".pr-forecast" not in request("/protection.css")
            or b"handoff-area" not in page
            or b"createHandoffWorkspace" not in request("/handoff.js")
            or not request("/handoff.css").strip()
        ):
            raise RuntimeError("Missing packaged assets")
        headers["X-File-Organiser-Token"] = token.group(1).decode("ascii")
        project = action(action="register", path=str(root / "source"), label="Smoke")[
            "project"
        ]
        scan = action(action="scan", project=project["id"])
        if scan["files"] != 1:
            raise RuntimeError("Unexpected inventory")
        (root / "source" / "second.txt").write_bytes(b"added")
        latest = action(action="scan", project=project["id"])
        comparison = json.loads(
            request(
                "/api/projects/changes?project="
                + project["id"]
                + "&since="
                + scan["id"]
            )
        )
        if comparison["total"] != 1 or comparison["rows"][0]["path"] != "second.txt":
            raise RuntimeError("Unexpected comparison")
        partial = action(
            action="plan",
            project=project["id"],
            destination=str(root / "archive"),
            since=scan["id"],
            scan=latest["id"],
        )
        if partial["files"] != 1 or partial["bytes"] != 5:
            raise RuntimeError("Unexpected changes-only plan")
        plan = action(
            action="plan", project=project["id"], destination=str(root / "archive")
        )
        action(
            action="run", job=plan["id"], approve=True, plan_digest=plan["plan_digest"]
        )
        verified = action(action="verify", job=plan["id"])
        if not verified["verified"] or b"check.txt" in request(
            "/api/projects/receipt?job=" + plan["id"]
        ):
            raise RuntimeError("Verification or receipt privacy check failed")
        restore = action(
            action="restore",
            job=plan["id"],
            destination=str(root / "restore"),
            all_files=True,
        )
        result = action(
            action="run",
            job=restore["id"],
            approve=True,
            plan_digest=restore["plan_digest"],
        )
        if (
            result["status"] != "verified"
            or (Path(result["target"]) / "check.txt").read_bytes() != b"fixture\n"
        ):
            raise RuntimeError("Restored bytes differ")
        (root / "source" / "third.txt").write_bytes(b"uncovered")
        delivery = action(action="scan", project=project["id"])
        inventory = {"project": project["id"], "scan": delivery["id"]}
        coverage = json.loads(
            request(
                "/api/projects/coverage?project="
                + project["id"]
                + "&scan="
                + delivery["id"]
            )
        )
        if coverage["counts"]["missing"] != 1:
            raise RuntimeError("Unexpected archive coverage")
        partial = action(
            action="fill-gaps", **inventory, destination=str(root / "archive")
        )
        if partial["files"] != 1:
            raise RuntimeError("Unexpected partial archive")
        action(
            action="run",
            job=partial["id"],
            approve=True,
            plan_digest=partial["plan_digest"],
        )
        offline = (root / "source").rename(root / "offline")
        rebuild = action(
            action="rebuild", **inventory, destination=str(root / "restore")
        )
        if set(json.loads(rebuild["policy"])["sources"]) != {plan["id"], partial["id"]}:
            raise RuntimeError("Unexpected rebuild sources")
        result = action(
            action="run",
            job=rebuild["id"],
            approve=True,
            plan_digest=rebuild["plan_digest"],
        )
        if (
            result["status"] != "verified"
            or result["files"] != 3
            or any(
                (Path(result["target"]) / path.name).read_bytes() != path.read_bytes()
                for path in offline.iterdir()
            )
        ):
            raise RuntimeError("Offline rebuild differs from the original")
        portable = root / "delivery.json"
        portable.write_bytes(
            request(
                "/api/projects/recovery-map?project="
                + project["id"]
                + "&scan="
                + delivery["id"]
            )
        )
        moved = (root / "archive").rename(root / "relocated")
        options = {"manifest": str(portable), "folders": [str(moved)]}
        preview = action(action="map-inspect", **options)
        if preview["matched"] != 3 or len(preview["archives"]) != 2:
            raise RuntimeError("Relocated archive coverage differs")
        options["checksum"] = preview["checksum"]
        checked = action(action="map-check", **options)
        if checked["report"]["recoverable"] != 3:
            raise RuntimeError("Portable check failed")
        ticket = json.loads(request("/api/projects"))["task"]["id"]
        receipt = request("/api/projects/recovery-report?task=" + ticket)
        if b"All files recoverable" not in receipt or b"check.txt" in receipt:
            raise RuntimeError("Missing or non-private report")
        portable_plan = action(
            action="map-plan", **options, destination=str(root / "restore")
        )
        if (
            portable_plan["project"] == project["id"]
            or Path(portable_plan["target"]).exists()
        ):
            raise RuntimeError("Portable plan was not isolated")
        copy = action(
            action="run",
            job=portable_plan["id"],
            approve=True,
            plan_digest=portable_plan["plan_digest"],
        )
        if copy["status"] != "verified" or any(
            (Path(copy["target"]) / file.name).read_bytes() != file.read_bytes()
            for file in offline.iterdir()
        ):
            raise RuntimeError("Portable recovery differs")
        if action(action="scan", project=copy["project"])["files"] != 3:
            raise RuntimeError("Recovered project includes internal files")
        studio = json.loads(request("/api/projects/studio"))
        if studio["totals"]["projects"] < 2:
            raise RuntimeError("Studio library missing projects")
        versions = json.loads(
            request(
                "/api/projects/versions?project=" + copy["project"] + "&path=check.txt"
            )
        )
        if (
            not versions["versions"]
            or not json.loads(request("/api/projects/catalog?search=check.txt"))["rows"]
        ):
            raise RuntimeError("Recovered file missing from Studio")
        batch = action(
            action="studio-check",
            targets=[{"job": copy["id"], "plan_digest": copy["plan_digest"]}],
        )
        if batch["status"] != "complete" or b"check.txt" in request(
            "/api/projects/studio-report"
        ):
            raise RuntimeError("Archive check or Studio report failed")
        action(action="studio-sample")
        sample = json.loads(request("/api/projects/studio?sample=1"))
        if (
            sample["totals"]["projects"] != 6
            or json.loads(request("/api/projects/studio"))["totals"] != studio["totals"]
        ):
            raise RuntimeError("Sample library isolation failed")
        preview = action(action="protection-preview", sample=True)
        selected = [p["id"] for p in preview["projects"] if p["files"]]
        plan = action(action="protection-plan", sample=True, projects=selected)
        if plan["files"] != 6 or any(
            Path(job["target"]).exists() for job in plan["jobs"]
        ):
            raise RuntimeError("Protection preview changed the destination")
        result = action(
            action="protection-run",
            sample=True,
            run=plan["id"],
            approve=True,
            plan_digest=plan["digest"],
        )
        if (
            result["status"] != "complete"
            or result["verified_files"] != 6
            or result["current"] != 27
            or result["before"] != 21
            or json.loads(request("/api/projects/studio"))["totals"] != studio["totals"]
        ):
            raise RuntimeError("Protection changes or isolation check failed")
        report = request("/api/projects/protection-report?sample=1&run=" + plan["id"])
        if b"Protection report" not in report or b"Letterpress" in report:
            raise RuntimeError("Protection report unavailable or not private")
        smoke_handoff(request, action)
        print(
            "Packaged scan, archive, verification, receipt, restore, offline rebuild, portable recovery, Studio, protection plans, client handoffs, verified ZIPs and feedback passed."
        )
    finally:
        if sys.platform == "win32":
            # PyInstaller one-file builds use a parent bootloader process.
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)], check=False
            )
        else:
            process.terminate()
        process.wait(timeout=15)


if __name__ == "__main__":
    dist = Path(__file__).resolve().parents[1] / "dist"
    name = {
        "darwin": "FileOrganiser.app/Contents/MacOS/FileOrganiser",
        "win32": "FileOrganiser.exe",
    }.get(sys.platform, "FileOrganiser/FileOrganiser")
    with tempfile.TemporaryDirectory(prefix="organiser-smoke-") as directory:
        smoke(dist / name, Path(directory))
