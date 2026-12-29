"""Desktop app: local HTTP UI over the disk map, plus organize / trash / reveal."""

from __future__ import annotations

import json
import ipaddress
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import __version__
from .advise import build_advice, is_protected, is_safe_delete
from .audit import audit_folder
from .disk import ScanCancelled, candidate_roots, prune_tree, scan_usage, text_map
from .duplicate_review import DuplicateReview
from .explain import explain_path
from .history import HistoryManager
from .organizer import build_preview_plan
from .rules import available_profiles, load_rules
from .scanner import format_size
from .safety import dangerous_target
from .transaction import TransactionResult, execute_plan, undo_latest

STATIC = Path(__file__).resolve().parent / "static"


class AppState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.root: Path | None = None
        self.result: dict[str, Any] | None = None
        self.status = "idle"
        self.visited = 0
        self.bytes = 0
        self.error = ""
        self.rules = load_rules(None)
        self.cancel = False
        self.maps = None
        self.advice: dict[str, Any] | None = None
        self.duplicate_review = DuplicateReview()
        # Organise previews never round-trip back from browser input. The exact
        # fingerprinted plan is retained in server memory and consumed once by
        # an apply request carrying its opaque id.
        self.organize_plan: dict[str, Any] | None = None
        self.organize_busy = False
        self.mutation_lock = threading.Lock()
        self.scan_generation = 0
        # Every app launch gets a fresh bearer token. It is injected into the
        # local UI and required for every mutating request, which prevents a
        # random website from driving this localhost service through CSRF.
        self.session_token = secrets.token_urlsafe(32)

    def allowed(self, path: Path) -> bool:
        if self.root is None:
            return False
        try:
            path.resolve().relative_to(self.root.resolve())
            return True
        except (ValueError, OSError):
            return path.resolve() == self.root.resolve()


STATE = AppState()


def _transaction_payload(result: TransactionResult) -> dict[str, Any]:
    """Return the stable, path-free transaction result exposed to the UI."""
    payload: dict[str, Any] = {
        "ok": result.ok,
        "transaction_id": result.transaction_id,
        "mode": result.mode,
        "planned": result.planned,
        "completed": result.completed,
        "dry_run": result.dry_run,
        "rolled_back": result.rolled_back,
        "errors": list(result.errors),
    }
    if result.errors:
        payload["error"] = result.errors[0]
    return payload


def _trash(path: Path) -> str:
    """Move *path* to the OS Trash, failing closed if that is unavailable.

    The desktop UI promises a recoverable Trash action. Falling back to
    ``unlink`` would turn a recoverable action into permanent deletion, so this
    helper deliberately never performs a direct delete.
    """
    try:
        from send2trash import send2trash
    except ImportError as exc:
        raise OSError("Trash is unavailable; nothing was deleted") from exc
    try:
        send2trash(str(path))
    except Exception as exc:  # send2trash uses platform-specific exception types
        raise OSError("Could not move this item to Trash; nothing was deleted") from exc
    return "trashed"


def _loopback_host(host: str) -> bool:
    """Return whether *host* is explicitly local-only."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _origin_allowed(origin: str | None, host_header: str) -> bool:
    """Accept no-Origin native requests or this server's exact HTTP origin."""
    return _host_header_loopback(host_header) and (not origin or origin == f"http://{host_header}")


def _host_header_loopback(host_header: str) -> bool:
    """Reject DNS-rebinding Host values even when they resolve to loopback."""
    if not host_header or "@" in host_header:
        return False
    try:
        parsed = urlparse(f"//{host_header}")
        hostname = parsed.hostname or ""
        # Accessing .port validates malformed or out-of-range ports.
        _ = parsed.port
    except ValueError:
        return False
    return _loopback_host(hostname)


def _safe_desktop_delete(path: Path, advice: dict[str, Any] | None) -> tuple[bool, str]:
    """Central deletion policy shared by every desktop-app delete route."""
    try:
        if path != path.resolve(strict=True):
            return False, "item path changed since scan"
    except (OSError, RuntimeError):
        return False, "item is missing or cannot be resolved"
    if is_protected(path) or dangerous_target(path):
        return False, "protected items are locked"
    if not advice:
        return False, "complete a scan first"
    safe, reason = is_safe_delete(path, advice)
    if not safe:
        return False, reason or "only items in Delete can be trashed here"
    return True, "advised delete"


def _pick_folder(*, file=False) -> str | None:
    """Native path dialog. Returns a path or None if cancelled."""
    try:
        if sys.platform == "darwin":
            out = subprocess.check_output(
                ["osascript", "-e", "POSIX path of (choose file)" if file else "POSIX path of (choose folder)"],
                stderr=subprocess.DEVNULL,
            )
            return out.decode().strip()
        if sys.platform.startswith("win"):
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Add-Type -AssemblyName System.Windows.Forms; $f = New-Object System.Windows.Forms.OpenFileDialog; if ($f.ShowDialog() -eq 'OK') { $f.FileName }"
                    if file else "Add-Type -AssemblyName System.Windows.Forms; $f = New-Object System.Windows.Forms.FolderBrowserDialog; if ($f.ShowDialog() -eq 'OK') { $f.SelectedPath }",
                ]
            )
            text = out.decode().strip()
            return text or None
        out = subprocess.check_output(["zenity", "--file-selection"] + ([] if file else ["--directory"]), stderr=subprocess.DEVNULL)
        return out.decode().strip()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            chosen = filedialog.askopenfilename() if file else filedialog.askdirectory()
            root.destroy()
            return chosen or None
        except Exception:
            return None


def _reveal(path: Path) -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    elif sys.platform.startswith("win"):
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent if path.is_file() else path)])


def serve_app(host: str = "127.0.0.1", port: int = 8765, folder: Path | None = None, open_browser: bool = True) -> None:
    if not _loopback_host(host):
        raise ValueError("the desktop app may only bind to a loopback address")
    with STATE.lock:
        if folder:
            STATE.root = folder.expanduser().resolve()
        STATE.session_token = secrets.token_urlsafe(32)
        STATE.duplicate_review = DuplicateReview()
        STATE.organize_plan = None
        STATE.organize_busy = False

    from .coverage import Coverage
    from .studio import studio_report
    from .protection import Protection, protection_report
    from .checks import ArchiveChecks
    from .recovery_map import export_map
    from .project_api import ProjectController
    projects = ProjectController()

    class Handler(BaseHTTPRequestHandler):
        server_version = f"FileOrganiserApp/{__version__}"

        def log_message(self, fmt: str, *args: object) -> None:
            if sys.stderr is not None:
                # Never log query strings, which can contain private search terms.
                method = getattr(self, "command", None) or "request"
                path = getattr(self, "path", "").partition("?")[0]
                sys.stderr.write(f"[app] {method} {path}\n")

        def _request_authorized(self) -> bool:
            supplied = self.headers.get("X-File-Organiser-Token", "")
            if not supplied or not secrets.compare_digest(supplied, STATE.session_token):
                return False
            # Native helpers and automated tests do not always send Origin;
            # possession of the unguessable session token is still required.
            return _origin_allowed(self.headers.get("Origin"), self.headers.get("Host", ""))

        def _valid_host(self) -> bool:
            return _host_header_loopback(self.headers.get("Host", ""))

        def do_OPTIONS(self) -> None:  # noqa: N802
            # No cross-origin API is exposed by this local desktop service.
            if not self._valid_host():
                self._json({"ok": False, "error": "invalid local host"}, 421)
                return
            self._json({"ok": False, "error": "cross-origin requests are not allowed"}, 403)

        def do_GET(self) -> None:  # noqa: N802
            if not self._valid_host():
                self._json({"ok": False, "error": "invalid local host"}, 421)
                return
            parsed = urlparse(self.path)
            path = parsed.path
            qs = {k: v[0] if v else "" for k, v in parse_qs(parsed.query).items()}
            if path.startswith("/api/projects"):
                if not self._request_authorized():
                    self._json({"ok": False, "error": "invalid local app session"}, 403)
                    return
                try:
                    if path in ("/api/projects/studio","/api/projects/studio-report","/api/projects/catalog","/api/projects/versions","/api/projects/checks"):
                        studio = projects.studio_view(qs.get("sample")=="1")
                    if path in ("/api/projects/studio","/api/projects/studio-report"):
                        view = studio.overview(qs.get("without",""),qs.get("days",30))
                        if path.endswith("-report"):
                            self._download(studio_report(view).encode(), "text/html; charset=utf-8", "studio-report.html")
                        else:
                            self._json({"ok": True,**view})
                    elif path == "/api/projects/handoffs":
                        self._json({"ok":True,**projects.handoff_data(qs)})
                    elif path == "/api/projects/catalog":
                        matches = studio.search(qs.get("search",""),qs.get("project",""),
                                qs.get("state",""),qs.get("offset",0),qs.get("digest",""),qs.get("without",""))
                        self._json({"ok":True,**matches})
                    elif path == "/api/projects/versions":
                        self._json({"ok":True,**studio.versions(qs.get("project"),qs.get("path"))})
                    elif path in ("/api/projects/protection", "/api/projects/protection-report"):
                        planner = Protection(projects.studio_view(qs.get("sample") == "1").store)
                        key = qs.get("run")
                        if path.endswith("-report"):
                            report = protection_report(planner.detail(key))
                            self._download(report.encode(), "text/html; charset=utf-8", "protection-report.html")
                        elif qs.get("job"):
                            result = planner.review(key, qs["job"], qs.get("search", ""),
                                                    int(qs.get("offset", 0)), qs.get("excluded") == "1")
                            self._json({"ok": True, **result})
                        elif key:
                            self._json({"ok":True, **planner.detail(key)})
                        else:
                            self._json({"ok":True, "plans":planner.history()})
                    elif path == "/api/projects/checks":
                        checks = ArchiveChecks(studio.store)
                        if qs.get("run"):
                            self._json({"ok":True,**checks.detail(qs.get("run"))})
                        else:
                            self._json({"ok":True,"runs":checks.history()})
                    elif path == "/api/projects/receipt":
                        self._download(projects.archives.receipt(qs.get("job", ""),qs.get("label")=="1").encode(), "text/html; charset=utf-8", "archive-verification.html")
                    elif path == "/api/projects/report-preview":
                        fields = projects.archives.report_fields(qs.get("job",""),qs.get("label")=="1")
                        self._json({"ok":True,"fields":fields})
                    elif path == "/api/projects/manifest":
                        self._download(json.dumps(projects.archives.manifest(qs.get("job", "")),indent=2).encode(), "application/json", "private-archive-manifest.json")
                    elif path == "/api/projects/snapshot":
                        self._download(json.dumps(projects.store.storage_snapshot(qs.get("project", ""),qs.get("scan")),indent=2).encode(), "application/json", "storage-snapshot.json")
                    elif path == "/api/projects/recovery-report":
                        self._download(projects.recovery_report(qs.get("task")).encode(), "text/html; charset=utf-8", "recovery-check.html")
                    elif path == "/api/projects/recovery-map":
                        payload = export_map(projects.store, qs.get("project"), qs.get("scan"))
                        self._download(payload, "application/json", "private-recovery-map.json")
                    elif path == "/api/projects/coverage":
                        report = Coverage(projects.store, qs.get("project"), qs.get("scan")).review(
                            qs.get("search",""), qs.get("state",""), int(qs.get("offset","0"))
                        )
                        self._json({"ok": True, **report})
                    elif path == "/api/projects/changes":
                        changes = projects.store.changes(
                            qs.get("project", ""), qs.get("since"), qs.get("until"),
                            qs.get("search", ""), qs.get("kind", ""), int(qs.get("offset", "0")),
                        )
                        self._json({"ok": True, **changes})
                    elif path == "/api/projects/job-files":
                        job_id = qs.get("job", "")
                        offset = max(0,int(qs.get("offset", "0")))
                        self._json({"ok":True, **projects.archives.review(job_id,qs.get("search",""),offset,qs.get("excluded")=="1")})
                    elif path == "/api/projects":
                        self._json({"ok": True, **projects.get(qs)})
                    else:
                        self._json({"ok": False, "error": "unknown project route"}, 404)
                except (OSError, ValueError, TypeError) as error:
                    self._json({"ok": False, "error": str(error)}, 400)
                return
            if path == "/api/health":
                home = str(Path.home())
                self._json(
                    {
                        "ok": True,
                        "version": __version__,
                        "name": "File Organiser",
                        "product": True,
                        "advise": True,
                        "home": home,
                    }
                )
                return
            if path == "/api/roots":
                self._json({"ok": True, "roots": candidate_roots()})
                return
            if path == "/api/profiles":
                self._json({"ok": True, "profiles": available_profiles()})
                return
            if path == "/api/status":
                with STATE.lock:
                    self._json(
                        {
                            "ok": True,
                            "status": STATE.status,
                            "visited": STATE.visited,
                            "bytes": STATE.bytes,
                            "label": format_size(STATE.bytes),
                            "root": str(STATE.root) if STATE.root else None,
                            "error": STATE.error,
                            "organize_busy": STATE.organize_busy,
                        }
                    )
                return
            if path == "/api/scan":
                with STATE.lock:
                    self._json(
                        {
                            "ok": True,
                            "result": STATE.result,
                            "status": STATE.status,
                            "error": STATE.error,
                            "advice": STATE.advice,
                        }
                    )
                return
            if path == "/api/why":
                target = Path(qs.get("path") or "").expanduser()
                try:
                    target = target.resolve()
                except OSError as exc:
                    self._json({"ok": False, "error": str(exc)})
                    return
                if not STATE.allowed(target) or not target.exists():
                    self._json({"error": "missing path"}, 400)
                    return
                self._json({"ok": True, "why": explain_path(target, STATE.rules)})
                return
            if path == "/api/advise":
                with STATE.lock:
                    if STATE.advice is None and STATE.result:
                        STATE.advice = build_advice(STATE.result)
                    self._json({"ok": True, "advice": STATE.advice, "status": STATE.status})
                return
            if path == "/api/organize/status":
                if not self._request_authorized():
                    self._json({"ok": False, "error": "invalid local app session"}, 403)
                    return
                self._json(self._organize_status())
                return
            if path == "/api/report":
                if not self._request_authorized():
                    self._json({"ok": False, "error": "invalid local app session"}, 403)
                    return
                with STATE.lock:
                    result = STATE.result
                    advice = STATE.advice
                if not result or not advice:
                    self._json({"ok": False, "error": "scan a folder first"})
                    return
                from .scan_report import build_scan_report, report_csv, report_json, storage_snapshot

                report_format = qs.get("format", "json").lower()
                if report_format == "snapshot":
                    self._download(report_json(storage_snapshot(result)), "application/json; charset=utf-8", "storage-snapshot.json")
                    return
                payload = build_scan_report(result, advice)
                if report_format == "csv":
                    self._download(report_csv(payload), "text/csv; charset=utf-8", "file-organiser-scan.csv")
                elif report_format == "json":
                    self._download(report_json(payload), "application/json; charset=utf-8", "file-organiser-scan.json")
                else:
                    self._json({"ok": False, "error": "format must be json, csv or snapshot"})
                return
            self._static(path)

        def do_POST(self) -> None:  # noqa: N802
            if not self._valid_host():
                self._json({"ok": False, "error": "invalid local host"}, 421)
                return
            if not self._request_authorized():
                self._json({"ok": False, "error": "invalid local app session"}, 403)
                return
            parsed = urlparse(self.path)
            if self.headers.get_content_type() != "application/json":
                self._json({"ok": False, "error": "Content-Type must be application/json"}, 415)
                return
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                self._json({"ok": False, "error": "invalid Content-Length"}, 400)
                return
            if length < 0 or length > 2_000_000:
                self._json({"ok": False, "error": "request body too large"}, 413)
                return
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._json({"error": "invalid json"}, 400)
                return
            if not isinstance(body, dict):
                self._json({"ok": False, "error": "JSON body must be an object"}, 400)
                return
            route = parsed.path
            if route == "/api/projects":
                try:
                    if body.get("action") == "handoff-reveal":
                        key = body.get("run")
                        if not isinstance(key,str) or not key:
                            raise ValueError("Choose a completed delivery.")
                        plan = projects.handoff_data({"id":key, "sample":"1" if body.get("sample") is True else "0"})
                        target = Path(plan["target"])
                        archive = body.get("container") == "zip"
                        if archive:
                            target = target.with_suffix(".zip")
                        if (plan["status"] != "complete" or target.resolve() != target or
                                not (target.is_file() if archive else target.is_dir())):
                            raise ValueError("The completed delivery is unavailable.")
                        _reveal(target)
                        self._json({"ok":True})
                    else:
                        self._json({"ok": True, **projects.post(body)})
                except (OSError, ValueError, TypeError) as error:
                    self._json({"ok": False, "error": str(error)}, 400)
                return
            exclusive_routes = {
                "/api/scan",
                "/api/trash",
                "/api/organize",
                "/api/organize/plan",
                "/api/organize/apply",
                "/api/organize/recover",
                "/api/organize/undo",
                "/api/dupes",
                "/api/dupes/purge",
                "/api/advise/purge",
                "/api/audit",
            }
            if route in exclusive_routes:
                if not STATE.mutation_lock.acquire(blocking=False):
                    self._json(
                        {
                            "ok": False,
                            "error": "another filesystem operation is running",
                        },
                        409,
                    )
                    return
                try:
                    self._dispatch_exclusive(route, body)
                finally:
                    STATE.mutation_lock.release()
                return
            self._dispatch_post(route, body)

        def _dispatch_exclusive(
            self,
            route: str,
            body: dict[str, Any],
        ) -> None:
            with STATE.lock:
                scan_status = STATE.status
            if scan_status in {"cancelled", "error"} and route != "/api/scan":
                self._json({"ok": False, "error": "complete a new scan first"}, 409)
                return
            if scan_status == "running" and route != "/api/scan":
                self._json(
                    {"ok": False, "error": "wait for the scan to finish"},
                    409,
                )
                return
            if route == "/api/scan":
                self._json(self._start_scan(body))
                return
            if route == "/api/trash":
                self._json(self._do_trash(body))
                return
            if route in {"/api/organize", "/api/organize/plan"}:
                if route == "/api/organize" and body.get("apply"):
                    self._json(
                        {
                            "ok": False,
                            "error": "apply requires the reviewed plan id",
                        }
                    )
                    return
                self._json(self._do_organize(body, action="plan"))
                return
            if route == "/api/organize/apply":
                self._json(self._do_organize(body, action="apply"))
                return
            if route == "/api/organize/recover":
                from .recovery import recover
                with STATE.lock:
                    root = STATE.root
                if not root or scan_status != "done":
                    self._json({"ok": False, "error": "Scan the interrupted folder first."})
                    return
                try:
                    recovered = recover(root, body.get("transaction_id"))
                    with STATE.lock:
                        STATE.organize_plan = None
                    self._json({"ok": True, "recovered": recovered})
                except (ValueError, OSError, RuntimeError) as error:
                    self._json({"ok": False, "error": str(error)})
                return
            if route == "/api/organize/undo":
                self._json(self._undo_organize(body))
                return
            if route == "/api/dupes":
                self._json(self._do_dupes(body))
                return
            if route == "/api/dupes/purge":
                self._json(self._purge_dupes(body))
                return
            if route == "/api/advise/purge":
                self._json(self._purge_advice(body))
                return
            if route == "/api/audit":
                self._json(_audit_body(body))
                return
            self._json({"error": "not found"}, 404)

        def _dispatch_post(self, route: str, body: dict[str, Any]) -> None:
            if route == "/api/reveal":
                target = Path(str(body.get("path") or "")).expanduser()
                try:
                    target = target.resolve()
                except OSError as exc:
                    self._json({"ok": False, "error": str(exc)})
                    return
                if not STATE.allowed(target) or not target.exists():
                    self._json({"error": "missing path"}, 400)
                    return
                _reveal(target)
                self._json({"ok": True})
                return
            if route == "/api/zoom":
                self._json(self._zoom(body))
                return
            if route == "/api/pick":
                chosen = _pick_folder(file=True) if body.get("file") is True else _pick_folder()
                if not chosen:
                    self._json({"ok": False, "error": "cancelled"})
                    return
                self._json({"ok": True, "path": chosen})
                return
            if route == "/api/cancel":
                with STATE.lock:
                    STATE.cancel = STATE.status == "running"
                self._json({"ok": True})
                return
            if route == "/api/advise":
                with STATE.lock:
                    if not STATE.result:
                        self._json({"ok": False, "error": "scan a folder first"})
                        return
                    STATE.advice = build_advice(STATE.result)
                    self._json({"ok": True, "advice": STATE.advice})
                return
            self._json({"error": "not found"}, 404)

        def _start_scan(self, body: dict[str, Any]) -> dict[str, Any]:
            raw = str(body.get("path") or "").strip()
            if not raw:
                return {"ok": False, "error": "path required"}
            folder = Path(raw).expanduser()
            try:
                folder = folder.resolve()
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
            if not folder.is_dir():
                return {"ok": False, "error": "not a directory"}
            with STATE.lock:
                if STATE.status == "running":
                    return {"ok": False, "error": "scan already running"}
                if STATE.organize_busy:
                    return {
                        "ok": False,
                        "error": "wait for the organise transaction to finish",
                    }
                STATE.status = "running"
                STATE.root = folder
                STATE.result = None
                STATE.error = ""
                STATE.visited = 0
                STATE.bytes = 0
                STATE.cancel = False
                STATE.maps = None
                STATE.advice = None
                STATE.duplicate_review = DuplicateReview()
                STATE.organize_plan = None
                STATE.scan_generation += 1

            def job() -> None:
                try:
                    def prog(n: int, b: int) -> None:
                        with STATE.lock:
                            STATE.visited = n
                            STATE.bytes = b

                    result, maps = scan_usage(
                        folder,
                        rules=STATE.rules,
                        progress=prog,
                        cancel=lambda: STATE.cancel,
                    )
                    advice = build_advice(result)
                    with STATE.lock:
                        if STATE.cancel:
                            raise ScanCancelled("Scan stopped")
                        STATE.result = result
                        STATE.maps = maps
                        STATE.advice = advice
                        STATE.status = "done"
                        STATE.visited = result["visited"]
                        STATE.bytes = result["size"]
                except ScanCancelled:
                    with STATE.lock:
                        STATE.status = "cancelled"
                except Exception as exc:  # noqa: BLE001
                    with STATE.lock:
                        STATE.status = "error"
                        STATE.error = str(exc)

            threading.Thread(target=job, daemon=True).start()
            return {"ok": True, "status": "running", "root": str(folder)}

        def _do_trash(self, body: dict[str, Any]) -> dict[str, Any]:
            target = Path(str(body.get("path") or "")).expanduser()
            safe, reason = _safe_desktop_delete(target, STATE.advice)
            if not safe:
                return {"ok": False, "error": reason}
            if not STATE.allowed(target):
                return {"ok": False, "error": "path is outside the scanned folder"}
            try:
                action = _trash(target)
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "action": action, "path": str(target)}

        def _do_organize(
            self,
            body: dict[str, Any],
            *,
            action: str,
        ) -> dict[str, Any]:
            if action == "apply":
                requested_id = str(body.get("plan_id") or "").strip()
                if not requested_id:
                    return {
                        "ok": False,
                        "error": "preview an organise plan before applying it",
                    }
                with STATE.lock:
                    if STATE.organize_busy:
                        return {
                            "ok": False,
                            "error": "another organise transaction is running",
                        }
                    plan = STATE.organize_plan
                    if not plan:
                        return {
                            "ok": False,
                            "error": "organise preview expired; create a new plan",
                        }
                    if requested_id != str(plan.get("id") or ""):
                        return {
                            "ok": False,
                            "error": "organise plan changed; review the current plan",
                        }
                    # A preview is single-use even when apply fails. A stale or
                    # partially invalid plan should always be reviewed afresh.
                    STATE.organize_plan = None
                    STATE.organize_busy = True
                try:
                    result = execute_plan(plan, dry_run=False, force=False)
                finally:
                    with STATE.lock:
                        STATE.organize_busy = False
                return _transaction_payload(result)

            folder = Path(str(body.get("path") or (STATE.root or ""))).expanduser()
            if not folder.is_dir():
                return {"ok": False, "error": "not a directory"}
            try:
                folder = folder.resolve()
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
            if not STATE.allowed(folder):
                return {"ok": False, "error": "scan this folder first"}
            danger = dangerous_target(folder)
            if danger:
                return {"ok": False, "error": danger}
            profile = str(body.get("profile") or "standard").strip()
            try:
                rules = load_rules(None, profile=profile)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            with STATE.lock:
                if STATE.status == "running":
                    return {"ok": False, "error": "wait for the scan to finish"}
                if STATE.organize_busy:
                    return {
                        "ok": False,
                        "error": "another organise transaction is running",
                    }
                generation = STATE.scan_generation
                expected_root = STATE.root
            try:
                plan = build_preview_plan(
                    folder,
                    rules,
                    recursive=bool(body.get("recursive", False)),
                    use_magic=bool(body.get("magic", True)),
                    use_smart=bool(body.get("smart", True)),
                    profile=profile,
                    # Desktop apply is deliberately the strongest mode. A
                    # plan is reviewed once, then every byte is verified again
                    # before the server commits that exact plan.
                    content_hash=True,
                )
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            with STATE.lock:
                if (
                    STATE.scan_generation != generation
                    or STATE.root != expected_root
                    or STATE.status == "running"
                ):
                    return {
                        "ok": False,
                        "error": "the scanned folder changed; create the plan again",
                    }
                STATE.organize_plan = plan
            return {"ok": True, "plan": plan}

        def _organize_status(self) -> dict[str, Any]:
            with STATE.lock:
                root = STATE.root
                plan = STATE.organize_plan
                busy = STATE.organize_busy
                pending = None
                if plan:
                    pending = {
                        "plan_id": str(plan.get("id") or ""),
                        "count": int(plan.get("count") or 0),
                        "total_bytes": int(plan.get("total_bytes") or 0),
                        "profile": str(plan.get("profile") or "standard"),
                        "verification": str(plan.get("verification") or ""),
                    }
            if root is None:
                return {
                    "ok": True,
                    "busy": busy,
                    "pending": pending,
                    "undo": None,
                }
            if busy:
                return {"ok": True, "busy": True, "pending": pending, "undo": None}
            from .recovery import review
            try:
                recovery = review(root)
            except (OSError, ValueError) as error:
                return {"ok": False, "error": str(error)}
            if recovery:
                return {"ok": True, "recovery": recovery, "undo": None}
            snapshot = HistoryManager(root).peek()
            if not snapshot:
                return {
                    "ok": True,
                    "busy": False,
                    "pending": pending,
                    "undo": None,
                }
            transaction_id = str(snapshot.get("id") or "legacy")
            checked = undo_latest(
                root,
                dry_run=True,
                force=False,
                expected_id=transaction_id,
            )
            summary = snapshot.get("summary")
            count = len(snapshot.get("moves", []))
            if isinstance(summary, dict):
                count = int(summary.get("count") or count)
            return {
                "ok": True,
                "busy": False,
                "pending": pending,
                "undo": {
                    "transaction_id": transaction_id,
                    "timestamp": str(snapshot.get("timestamp") or ""),
                    "mode": str(snapshot.get("mode") or "move"),
                    "count": count,
                    "ready": checked.ok,
                    "error": checked.errors[0] if checked.errors else "",
                },
            }

        def _undo_organize(self, body: dict[str, Any]) -> dict[str, Any]:
            requested_id = str(body.get("transaction_id") or "").strip()
            if not requested_id:
                return {
                    "ok": False,
                    "error": "review the latest transaction before undoing it",
                }
            with STATE.lock:
                root = STATE.root
                if STATE.organize_busy:
                    return {
                        "ok": False,
                        "error": "another organise transaction is running",
                    }
                STATE.organize_busy = True
            if root is None:
                with STATE.lock:
                    STATE.organize_busy = False
                return {"ok": False, "error": "scan a folder first"}
            try:
                result = undo_latest(
                    root,
                    dry_run=False,
                    force=False,
                    expected_id=requested_id,
                )
            finally:
                with STATE.lock:
                    STATE.organize_busy = False
            if result.ok:
                with STATE.lock:
                    STATE.organize_plan = None
            return _transaction_payload(result)

        def _zoom(self, body: dict[str, Any]) -> dict[str, Any]:
            target = Path(str(body.get("path") or "")).expanduser()
            with STATE.lock:
                maps = STATE.maps
            if not maps or target not in maps.dir_size or not STATE.allowed(target) or not target.is_dir():
                return {"ok": False, "error": "scan this folder first"}
            tree = prune_tree(target, maps.dir_size, maps.dir_files, depth=0, rules=STATE.rules)
            tree["label"] = format_size(int(tree.get("size") or 0))
            return {"ok": True, "tree": tree}

        def _purge_advice(self, body: dict[str, Any]) -> dict[str, Any]:
            paths = [Path(str(p)) for p in (body.get("paths") or [])]
            if not paths:
                return {"ok": False, "error": "nothing selected"}
            done = []
            skipped = []
            with STATE.lock:
                advice = STATE.advice
            for raw in paths:
                target = raw.expanduser()
                ok, why = _safe_desktop_delete(target, advice)
                if not ok:
                    skipped.append({"path": str(target), "error": why})
                    continue
                if not STATE.allowed(target):
                    skipped.append({"path": str(target), "error": "outside the scanned folder"})
                    continue
                try:
                    done.append({"path": str(target), "action": _trash(target)})
                except OSError as exc:
                    skipped.append({"path": str(target), "error": str(exc)})
            return {"ok": True, "n": len(done), "files": done, "skipped": skipped}

        def _purge_dupes(self, body: dict[str, Any]) -> dict[str, Any]:
            return STATE.duplicate_review.purge(body, self._duplicate_policy, _trash)

        def _duplicate_policy(self, path: Path) -> tuple[bool, str]:
            if not STATE.allowed(path):
                return False, "Outside the scanned folder."
            return _safe_desktop_delete(path, STATE.advice)

        def _do_dupes(self, body: dict[str, Any]) -> dict[str, Any]:
            if STATE.status != "done" or not STATE.root:
                return {"ok": False, "error": "Complete a folder scan first."}
            try:
                folder = Path(str(body.get("path") or STATE.root)).expanduser().resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                return {"ok": False, "error": str(exc)}
            if not folder.is_dir() or not STATE.allowed(folder):
                return {"ok": False, "error": "Choose a folder inside the completed scan."}
            minimum = body.get("min_size", 256_000)
            if type(minimum) is not int or not 1 <= minimum <= 10 * 1024**3:
                return {"ok": False, "error": "Minimum size must be 1 byte to 10 GiB."}
            return STATE.duplicate_review.search(folder, minimum, self._duplicate_policy)

        def _static(self, url_path: str) -> None:
            rel = "index.html" if url_path in {"", "/"} else url_path.lstrip("/")
            if rel.endswith("/"):
                rel += "index.html"
            target = (STATIC / rel).resolve()
            try:
                target.relative_to(STATIC.resolve())
            except ValueError:
                self._bytes(b"forbidden", "text/plain", 403)
                return
            if not target.is_file():
                self._bytes(b"not found", "text/plain", 404)
                return
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            data = target.read_bytes()
            if target.name == "index.html":
                data = data.replace(b"__FILE_ORGANISER_TOKEN__", STATE.session_token.encode("ascii"))
            self._bytes(data, ctype)

        def _json(self, payload: Any, status: int = 200) -> None:
            if status == 200 and isinstance(payload, dict) and payload.get("ok") is False:
                status = 400
            body = json.dumps(payload, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            if content_type.startswith("text/html"):
                self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _download(self, data: bytes, content_type: str, filename: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class DesktopServer(ThreadingHTTPServer):
        # A fresh browser window requests scripts and API data concurrently.
        request_queue_size = 32

        def server_bind(self):
            # Loopback has already been validated. Avoid reverse DNS between
            # binding the socket and listening on machines without DNS.
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    httpd = DesktopServer((host, port), Handler)
    url = f"http://{host}:{httpd.server_port}"
    print(f"File Organiser {__version__}  {url}")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    httpd.serve_forever()


def launch(host: str = "127.0.0.1", port: int = 8765, folder: Path | None = None) -> None:
    serve_app(host, port, folder, open_browser=True)


def _audit_body(body: dict[str, Any]) -> dict[str, Any]:
    """Read-only clutter audit of the folder already scanned in this session."""
    raw = str(body.get("path") or "").strip()
    if not raw:
        return {"ok": False, "error": "path required"}
    folder = Path(raw).expanduser()
    try:
        folder = folder.resolve()
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    if not folder.is_dir():
        return {"ok": False, "error": "not a directory"}
    with STATE.lock:
        root = STATE.root
        busy = STATE.organize_busy
    if root is None:
        return {"ok": False, "error": "scan a folder first"}
    if busy:
        return {"ok": False, "error": "wait for the organise transaction to finish"}
    try:
        folder.relative_to(root)
    except ValueError:
        return {"ok": False, "error": "folder is outside the scanned root"}
    report = audit_folder(folder, load_rules(None), preview=bool(body.get("preview")))
    return {"ok": True, "audit": report}


def map_text(folder: Path) -> str:
    result, _maps = scan_usage(folder)
    return text_map(result)
