"""Portable, private file inventories. All filesystem locations come from the user."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import unicodedata
import uuid

from .archives import ArchiveService, digest_file
from .coverage import Coverage
from .projects import fingerprint, identity, now
from .safety import is_within, resolved_root, validate_source_path

SCHEMA = "file-organiser.recovery-map.v1"
MAX_BYTES = 128 * 1024 * 1024
MAX_FILES = 500_000
MAX_ARCHIVES = 2048
IDENTIFIER = re.compile(r"[a-f0-9]{32}")
SHA256 = re.compile(r"[a-f0-9]{64}")
DEVICE = re.compile(
    r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])", re.IGNORECASE
)


def _encode(data):
    return json.dumps(data, separators=(",", ":"), sort_keys=True).encode("ascii")


def _checksum(data):
    return hashlib.sha256(_encode(data)).hexdigest()


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field in recovery map.")
        result[key] = value
    return result


def _validate(data):
    if (
        set(data) != {"schema", "scan", "observed", "files"}
        or data["schema"] != SCHEMA
        or not IDENTIFIER.fullmatch(data["scan"])
        or not isinstance(data["files"], list)
        or not 1 <= len(data["files"]) <= MAX_FILES
    ):
        raise ValueError("Invalid recovery map or unsupported inventory size.")
    if not datetime.fromisoformat(data["observed"]).tzinfo:
        raise ValueError("Missing time zone in recovery map.")
    paths, folders, owners = set(), set(), set()
    size = 0
    for row in data["files"]:
        if (
            not isinstance(row, dict)
            or set(row) != {"path", "size", "digest", "archives"}
            or type(row["size"]) is not int
            or not 0 <= row["size"] < 2**63
            or not SHA256.fullmatch(row["digest"])
        ):
            raise ValueError("Invalid recovery map file record.")
        ids = row["archives"]
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= MAX_ARCHIVES
            or not all(IDENTIFIER.fullmatch(key) for key in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("Invalid recovery map archive identifiers.")
        owners.update(ids)
        size += row["size"]
        if len(owners) > MAX_ARCHIVES or size >= 2**63:
            raise ValueError("Recovery map exceeds the supported limits.")
        name = row["path"]
        if not isinstance(name, str) or len(name) > 4096 or len(name.split("/")) > 128:
            raise ValueError("Invalid recovery map path length.")
        name.encode("utf-8")
        parts = name.split("/")
        # Reject aliases across platforms, including NTFS streams, device names,
        # file/directory collisions and archive-internal paths.
        if (
            any(c in name for c in ("\\", ":", "<", ">", '"', "|", "?", "*"))
            or any(ord(c) < 32 for c in name)
            or any(
                not part
                or part.endswith((".", " "))
                or DEVICE.fullmatch(part.split(".", 1)[0].rstrip())
                for part in parts
            )
            or parts[0].casefold()
            in (".file-organiser-owner", ".file-organiser-staging")
        ):
            raise ValueError("Unsafe or non-portable recovery map path.")
        key = unicodedata.normalize("NFC", name).casefold()
        if key in paths or key in folders:
            raise ValueError("Duplicate or conflicting recovery map paths.")
        paths.add(key)
        parent = key
        while "/" in parent:
            parent = parent.rsplit("/", 1)[0]
            if parent in paths:
                raise ValueError("Conflicting file and folder in recovery map.")
            if parent in folders:
                break
            folders.add(parent)
    return sorted(owners)


def export_map(store, project, scan):
    """Return a checked inventory with no absolute paths or local job metadata."""
    with store.exclusive():
        coverage = Coverage(store, project, scan)
        if not 1 <= coverage.files <= MAX_FILES:
            raise ValueError("Choose a full scan with 1 to 500,000 files.")
        service = ArchiveService(store)
        rows, checked = [], set()
        for item in coverage.entries():
            if item["state"] in ("missing", "conflict"):
                raise ValueError(
                    "Resolve missing or conflicting copies before exporting a recovery map."
                )
            ids = sorted(item["sources"].split(","))
            for key in ids:
                if key not in checked:
                    if service.plan_digest(key) != coverage.sources[key]["plan_digest"]:
                        raise ValueError(
                            "Archive plan integrity check failed. Verify the archive."
                        )
                    checked.add(key)
            rows.append(
                {
                    "path": item["path"],
                    "size": item["size"],
                    "digest": item["digest"],
                    "archives": ids,
                }
            )
        if (
            len(rows) != coverage.files
            or sum(row["size"] for row in rows) != coverage.size
        ):
            raise ValueError("Inventory totals differ from the recorded scan.")
        data = {
            "schema": SCHEMA,
            "scan": scan,
            "observed": coverage.scan["created"],
            "files": rows,
        }
        _validate(data)
        data["checksum"] = _checksum(data)
        payload = _encode(data)
        if len(payload) > MAX_BYTES:
            raise ValueError("Recovery map exceeds 128 MiB.")
        return payload


def _read_map(filename, expected):
    path = Path(filename).expanduser()
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("Choose a private recovery map up to 128 MiB.")
    with path.open("rb") as src:
        raw = src.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Recovery map exceeds 128 MiB.")
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
        checksum = data.pop("checksum")
        if not SHA256.fullmatch(checksum) or _checksum(data) != checksum:
            raise ValueError("Recovery map checksum failed. Obtain the original map.")
        if expected is not None and checksum != expected:
            raise ValueError("Recovery map changed. Inspect it again.")
        owners = _validate(data)
    except (
        TypeError,
        AttributeError,
        KeyError,
        RecursionError,
        UnicodeError,
        json.JSONDecodeError,
    ) as error:
        raise ValueError("Malformed recovery map.") from error
    return data, checksum, owners


def _locate(folders, owners):
    """Probe only selected folders and exact, expected child names."""
    if not isinstance(folders, (list, tuple)) or len(folders) > 64:
        raise ValueError("Choose up to 64 archive locations.")
    found = {}
    for folder in folders:
        if not isinstance(folder, (str, Path)) or not str(folder).strip():
            raise ValueError("Choose a valid archive location.")
        base = resolved_root(Path(folder))
        for root in [base] + [base / ("FileOrganiser-" + key) for key in owners]:
            if root.is_symlink() or not root.is_dir() or root.resolve() != root:
                continue
            try:
                marker = validate_source_path(root, root / ".file-organiser-owner")
                if marker.stat().st_size != 32:
                    continue
                key = marker.read_text(encoding="ascii")
            except (OSError, ValueError):
                continue
            if key not in owners or (
                root != base and root.name != "FileOrganiser-" + key
            ):
                continue
            if key in found and found[key]["root"] != str(root):
                raise ValueError("Two folders claim the same archive. Select one copy.")
            found[key] = {"root": str(root), "identity": identity(root)}
    return found


def _suggest(archives, groups):
    """Remove a redundant archive only when every file still has a valid source.

    Each distinct set of providers is represented once. Drop the least useful
    archives first. This produces an irreducible set, not a global optimum.
    """
    needed = {key: [] for key in archives}
    for group in groups:
        for key in group:
            needed[key].append(group)
    remaining = {group: len(group) for group in groups}
    selected = set(archives)
    for key in sorted(
        archives, key=lambda k: (archives[k]["passed"], -archives[k]["failed"], k)
    ):
        if all(remaining[group] > 1 for group in needed[key]):
            selected.remove(key)
            for group in needed[key]:
                remaining[group] -= 1
    return sorted(selected)


class RecoveryMap:
    """One selected map and a user-selected set of read-only archive roots."""

    def __init__(self, filename, folders=(), expected=None, omit=()):
        self.data, self.checksum, owners = _read_map(filename, expected)
        self.found = _locate(folders, owners)
        if not isinstance(omit, (list, tuple)) or any(
            key not in owners for key in omit
        ):
            raise ValueError("Unknown archive selection.")
        self.selected = {
            key: provider for key, provider in self.found.items() if key not in omit
        }
        self.owners = owners

    def inspect(self):
        archives = {
            key: {
                "id": key,
                "root": self.found.get(key, {}).get("root"),
                "selected": key in self.selected,
                "files": 0,
                "bytes": 0,
                "unique": 0,
            }
            for key in self.owners
        }
        matched = redundant = size = available = 0
        missing = []
        for row in self.data["files"]:
            size += row["size"]
            for key in row["archives"]:
                archives[key]["files"] += 1
                archives[key]["bytes"] += row["size"]
            ids = [key for key in row["archives"] if key in self.selected]
            if ids:
                matched += 1
                available += row["size"]
                if len(ids) == 1:
                    archives[ids[0]]["unique"] += 1
                else:
                    redundant += 1
            elif len(missing) < 12:
                missing.append(row["path"])
        return {
            "checksum": self.checksum,
            "observed": self.data["observed"],
            "files": len(self.data["files"]),
            "bytes": size,
            "matched": matched,
            "matched_bytes": available,
            "redundant": redundant,
            "archives": list(archives.values()),
            "missing_sample": missing,
        }

    def _check_roots(self, keys):
        for key in keys:
            ArchiveService.map_source(key, self.selected[key])

    def _read(self, row, key, cancelled):
        _, root, _ = ArchiveService.map_source(key, self.selected[key])
        path = validate_source_path(root, root / row["path"])
        before = fingerprint(path)
        if (
            before[2] != row["size"]
            or digest_file(path, cancelled) != row["digest"]
            or fingerprint(path) != before
        ):
            raise ValueError("File changed or contents differ.")
        return before

    def _verify(self, cancelled, progress, *, all_copies):
        if not self.selected:
            raise ValueError("Connect and select a matching archive first.")
        self._check_roots(self.selected)
        for index, row in enumerate(self.data["files"], 1):
            if cancelled():
                raise InterruptedError("Recovery check cancelled.")
            valid = {}
            failures = []
            for key in row["archives"]:
                if key not in self.selected:
                    continue
                try:
                    valid[key] = self._read(row, key, cancelled)
                    if not all_copies:
                        break
                except InterruptedError:
                    raise
                except (ValueError, OSError):
                    failures.append(key)
            if index == 1 or index % 100 == 0:
                progress(index)
            yield row, valid, failures
        self._check_roots(self.selected)

    def check(self, cancelled=lambda: False, progress=lambda n: None):
        """Read every connected candidate, including redundant copies. No database writes."""
        recovered = redundant = bad = size = checked = 0
        issues = []
        groups = set()
        per_archive = {key: {"passed": 0, "failed": 0} for key in self.selected}
        for row, valid, failures in self._verify(cancelled, progress, all_copies=True):
            checked += len(valid) + len(failures)
            bad += len(failures)
            for key in valid:
                per_archive[key]["passed"] += 1
            for key in failures:
                per_archive[key]["failed"] += 1
            if valid:
                groups.add(tuple(valid))
                recovered += 1
                size += row["size"]
                redundant += int(len(valid) > 1)
            if (failures or not valid) and len(issues) < 20:
                issues.append(
                    {
                        "path": row["path"],
                        "failed": failures,
                        "recoverable": bool(valid),
                    }
                )
        report = {
            "schema": "file-organiser.recovery-check.v1",
            "checked_at": now(),
            "files": len(self.data["files"]),
            "recoverable": recovered,
            "recoverable_bytes": size,
            "redundant": redundant,
            "checked_copies": checked,
            "failed_copies": bad,
            "archives_checked": len(self.selected),
            "method": "SHA-256 of selected archive copies",
        }
        return {
            "kind": "map-check",
            "checksum": self.checksum,
            "report": report,
            "archives": per_archive,
            "suggested": _suggest(per_archive, groups),
            "issues": issues,
        }

    def plan(
        self,
        store,
        destination,
        *,
        allow_partial=False,
        cancelled=lambda: False,
        progress=lambda n: None,
    ):
        if not str(destination).strip():
            raise ValueError("Choose a separate destination folder.")
        destination = resolved_root(Path(destination))
        if (
            is_within(destination, store.directory)
            or is_within(store.directory, destination)
            or any(
                is_within(destination, Path(src["root"])) for src in self.found.values()
            )
        ):
            raise ValueError(
                "Choose a separate destination outside archives and application data."
            )
        with store.exclusive():
            location = identity(destination)
            operations, exclusions, providers = [], [], {}
            count_failed = 0
            job_id = uuid.uuid4().hex
            for row, valid, failures in self._verify(
                cancelled, progress, all_copies=False
            ):
                count_failed += len(failures)
                if not valid:
                    if allow_partial is not True:
                        raise ValueError(
                            "Full recovery blocked. Check all copies or explicitly choose partial recovery."
                        )
                    exclusions.append(
                        (
                            job_id,
                            row["path"],
                            "Failed verification"
                            if failures
                            else "No selected archive",
                        )
                    )
                    continue
                key, stat = next(iter(valid.items()))
                source = providers.setdefault(
                    key, {**self.selected[key], "files": 0, "bytes": 0}
                )
                source["files"] += 1
                source["bytes"] += row["size"]
                stamp = json.dumps({"archive": key, "stat": stat}, sort_keys=True)
                operations.append(
                    (job_id, row["path"], row["size"], stamp, row["digest"])
                )
            if not operations:
                raise ValueError(
                    "No files could be verified. Check the selected archives."
                )
            if identity(destination) != location or shutil.disk_usage(
                destination
            ).free < sum(r[2] for r in operations):
                raise ValueError(
                    "The destination changed or does not have enough free space."
                )
            policy = {
                "version": 1,
                "scan": self.data["scan"],
                "observed": self.data["observed"],
                "map_digest": self.checksum,
                "sources": providers,
                "excluded_files": len(exclusions),
                "failed_copies": count_failed,
                "partial_recovery": bool(exclusions),
            }
            # Make an independent project for the future target. Never adopt a
            # project ID, local path, job state or approval from the map.
            project = uuid.uuid4().hex
            target = destination / ("FileOrganiser-" + job_id)
            created = now()
            with store.connect() as db:
                db.execute(
                    "INSERT INTO projects(id,label,root,created) VALUES (?,?,?,?)",
                    (
                        project,
                        "Recovered milestone · " + self.data["scan"][:8],
                        str(target),
                        created,
                    ),
                )
                db.execute(
                    """INSERT INTO jobs(id,project,kind,source,destination,location,created,status)
                        VALUES(?,?,'rebuild','Portable recovery map',?,?,?,'planning')""",
                    (
                        job_id,
                        project,
                        str(destination),
                        json.dumps({"destination": location}),
                        created,
                    ),
                )
                db.executemany(
                    "INSERT INTO operations(job,path,size,fingerprint,digest) VALUES (?,?,?,?,?)",
                    operations,
                )
                db.executemany(
                    "INSERT INTO exclusions(job,path,reason) VALUES (?,?,?)", exclusions
                )
            service = ArchiveService(store)
            try:
                service.finish_plan(job_id, destination, policy)
            except BaseException as error:
                store.execute(
                    "UPDATE jobs SET status='planning_failed',error=? WHERE id=?",
                    (str(error), job_id),
                )
                raise
            return service.job(job_id)


def check_report(report):
    """A printable, offline handoff containing aggregate observations only."""
    import html

    count = report["files"]
    checked = report["recoverable"]
    failed = report["failed_copies"]
    missing = count - checked
    percentage = checked * 100 // count
    if missing:
        outcome = "Incomplete coverage"
        advice = "Connect missing archives or locate a replacement copy. Review exclusions before considering a partial recovery."
    elif failed:
        outcome = "All files recoverable with exceptions"
        advice = "At least one copy failed. Keep the working archives and replace damaged copies before retiring another drive."
    else:
        outcome = "All files recoverable"
        advice = "Keep the private map and the archives separately. Repeat the check after moving or changing a copy."
    stamp = html.escape(
        datetime.fromisoformat(report["checked_at"]).strftime("%d %b %Y at %H:%M UTC")
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Recovery check · File Organiser</title>
<style>
*{{box-sizing:border-box}}body{{font:16px/1.5 system-ui;color:#22362b;background:#f4f5ed;margin:0}}
main{{max-width:850px;margin:5vh auto;padding:clamp(20px,5vw,52px);background:#fffef9;border:1px solid #d5dccf;border-radius:18px}}
header,footer,.stats{{display:flex;flex-wrap:wrap;justify-content:space-between;gap:14px}}
header,footer{{font-size:14px;color:#53665c}}h1{{font:normal clamp(34px,6vw,50px)/1.1 Georgia,serif;letter-spacing:-.04em;margin:36px 0 18px}}
section{{background:#193f32;color:#fffef9;border-radius:14px;padding:24px;margin:20px 0}}
section b{{display:block;font:normal 56px/1.2 Georgia,serif;color:#c2e69d}}
.stats div{{flex:1 1 120px}}.stats b{{display:block;font-size:26px}}.stats{{margin:26px 0;line-height:1.4}}
footer{{border-top:1px solid #c7d1c4;padding-top:18px;margin-top:28px}}h2{{font-size:18px;margin:24px 0 0}}
p{{margin:6px 0}}@media print{{body,main{{background:white;margin:0;border:none}}section{{border:1px solid #ccc}}section,section b{{color:#193f32}}}}
</style></head><body><main>
<header><strong>File Organiser / Recovery check</strong><time>{stamp}</time></header>
<h1>{outcome}</h1>
<section><b>{percentage}%</b>{checked:,} of {count:,} files had at least one verified copy · {report["recoverable_bytes"]:,} bytes</section>
<div class="stats"><div><b>{missing:,}</b>Unavailable files</div><div><b>{report["redundant"]:,}</b>Files with multiple valid copies</div>
<div><b>{report["checked_copies"]:,}</b>Copies checked</div><div><b>{failed:,}</b>Failed copies</div></div>
<h2>Next action</h2><p>{advice}</p>
<footer>File Organiser compared selected copies in {report["archives_checked"]:,} archives with the SHA-256 checksums in a private recovery map. This observation covers regular file contents at the time shown. Archives may share a drive. A recovery check does not perform a restore.</footer>
</main></body></html>"""
