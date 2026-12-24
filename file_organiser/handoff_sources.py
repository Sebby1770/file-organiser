"""Browse saved inventories without reading source content or selecting by default."""

from __future__ import annotations

import re

from .studio import _projects

# These are prompts to review, not content inspection or a privacy guarantee.
_PERSONAL = re.compile(
    r"(?:^|[\W_])(private|confidential|internal|invoice[s]?|payroll|billing|"
    r"passwords?|tokens?|secrets?|credentials?|contract[s]?|tax|bank|id_rsa)(?:[\W_]|$)"
    r"|\.(pem|pfx|key|kdbx|env|p12|sqlite3?|db)$",
    re.I,
)
_WORKING = re.compile(
    r"(?:^|[\W_])(drafts?|work[ -]?in[ -]?progress|wip|cache[s]?|backups?|"
    r"autosave[s]?|scratch|temporary|proxies|proxy)(?:[\W_]|$)|\.(bak|tmp|part|crdownload)$",
    re.I,
)
_ACTIVE = re.compile(
    r"\.(exe|app|msi|bat|cmd|ps1|sh|js|html?|svg|vbs|lnk|desktop|dmg|pkg|docm|xlsm|scr|url)$",
    re.I,
)


def review_reason(path):
    if _PERSONAL.search(path):
        return "May contain private information"
    if _WORKING.search(path):
        return "May be a working file"
    if _ACTIVE.search(path):
        return "May run code when opened"
    return ""


def handoff_projects(store):
    with store.connect() as db:
        rows = _projects(db).values()
        return [
            {name: row[name] for name in ("id", "label", "scan", "observed", "reason")}
            for row in rows
        ]


def _choice(record):
    from .handoffs import source_path_error

    path = record["path"]
    return {
        **dict(record),
        "warning": review_reason(path),
        "blocked": source_path_error(path),
    }


def repeat_choices(store, key):
    """Match only prior source paths, with today's inventory and review rules."""
    from .handoffs import HandoffService

    previous = HandoffService(store).detail(key)
    if previous["status"] != "complete":
        raise ValueError("Choose a completed handoff to repeat.")
    project = previous["project"]
    with store.connect() as db:
        db.execute("BEGIN")
        current = _projects(db).get(project)
        if not current or current["reason"]:
            raise ValueError("Run a full scan before repeating this handoff.")
        # A project can be pointed at a new folder or replaced at the same path.
        # Never treat matching file names there as this client's prior selection.
        if not db.execute(
            """SELECT 1 FROM handoffs h JOIN scans s ON s.project=h.project
                JOIN scan_details d ON d.scan=s.id
                WHERE h.id=? AND h.status='complete' AND h.plan_digest=?
                AND h.project=? AND s.id=? AND d.root=? AND d.location=?""",
            (
                key,
                previous["plan_digest"],
                project,
                previous["scan"],
                current["root"],
                current["location"],
            ),
        ).fetchone():
            raise ValueError(
                "The original project folder changed. Make a new selection."
            )
        scan = current["scan"]
        rows, skipped = [], []
        for entry in previous["entries"]:
            path = entry["source"]
            record = db.execute(
                "SELECT path,category,size FROM files WHERE scan=? AND path=?",
                (scan, path),
            ).fetchone()
            if record is None:
                skipped.append(
                    {"path": path, "reason": "Missing or moved since delivery"}
                )
                continue
            row = _choice(record)
            reason = row["blocked"] or row["warning"]
            if reason:
                skipped.append({"path": path, "reason": reason})
            else:
                rows.append(row)
        return {"project": project, "scan": scan, "rows": rows, "skipped": skipped}


def choices(
    store, project, scan, search="", category="", folder="", offset=0, bulk=False
):
    """Return a bounded page or all selectable matches for explicit selection."""
    with store.connect() as db:
        db.execute("BEGIN")
        current = _projects(db).get(project)
        if not current or current["reason"] or not scan or current["scan"] != scan:
            raise ValueError(
                "The project inventory changed or is incomplete. Refresh and choose a full scan."
            )
        db.create_function("fold", 1, str.casefold, deterministic=True)
        params = {
            "scan": scan,
            "search": search.casefold(),
            "category": category,
            "folder": folder,
        }
        where = """ FROM files WHERE scan=:scan
            AND (:category='' OR category=:category)
            AND (:search='' OR instr(fold(path),:search)>0)
            AND (:folder='' OR (CASE WHEN instr(path,'/')=0 THEN '.' ELSE substr(path,1,instr(path,'/')-1) END)=:folder)"""
        total = db.execute("SELECT count(*)" + where, params).fetchone()[0]
        if bulk and total > 5000:
            raise ValueError(
                "Narrow the search to at most 5,000 files or select individual paths."
            )
        offset = 0 if bulk else max(0, int(offset))
        rows = []
        for record in db.execute(
            "SELECT path,category,size"
            + where
            + " ORDER BY path LIMIT :size OFFSET :offset",
            {**params, "size": 5000 if bulk else 50, "offset": offset},
        ):
            row = _choice(record)
            if bulk and (row["blocked"] or row["warning"]):
                continue
            rows.append(row)
        response = {"rows": rows, "total": total, "offset": offset, "scan": scan}
        if not bulk and not search and not folder and not category and not offset:
            response["categories"] = [
                dict(r)
                for r in db.execute(
                    "SELECT category AS name,COUNT(*) AS files FROM files WHERE scan=? GROUP BY category ORDER BY category",
                    (scan,),
                )
            ]
            response["folders"] = [
                dict(r)
                for r in db.execute(
                    """SELECT CASE WHEN instr(path,'/')=0 THEN '.' ELSE substr(path,1,instr(path,'/')-1) END AS name,
                   COUNT(*) AS files FROM files WHERE scan=? GROUP BY name ORDER BY files DESC,name LIMIT 100""",
                    (scan,),
                )
            ]
        return response
