"""Private client feedback. Delivery tokens cannot authenticate reviewers."""

from __future__ import annotations

import hashlib
import json
import re

from .handoff_sources import repeat_choices
from .projects import now

MAX_REVIEW_BYTES = 1024 * 1024
REVIEW_FORMAT = "file-organiser-review-v1"
_HEX = re.compile("[0-9a-f]{64}")
_FIELDS = {"format", "token", "reviewer", "message", "checked", "items"}


def review_token(manifest):
    """Bind zero-based feedback positions to the ordered public inventory.

    The receipt itself embeds this value, so its own digest cannot be an input.
    """
    from .handoffs import FORMAT

    public = {
        field: manifest[field]
        for field in ("chunk_bytes", "title", "sender", "message", "created")
    }
    public["format"] = manifest.get("format", FORMAT)
    public["files"] = [
        {field: row[field] for field in ("path", "size", "sha256", "chunks")}
        for row in manifest["files"]
    ]
    canonical = json.dumps(
        public, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate feedback field.")
    return obj


def _index(value):
    # The only allowed JSON integer is a position in a list of up to 5,000 files.
    if len(value) > 4:
        raise ValueError("Invalid file position.")
    return int(value)


def _text(value, limit, multiline=True):
    from .handoffs import delivery_text

    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"Use at most {limit:,} characters for this feedback field.")
    # Check controls at the edges too, before trimming whitespace.
    text = value.replace("\r\n", "\n") if multiline else value
    if re.search(
        r"[\x00-\x1f\x7f-\x9f]", text.replace("\n", "") if multiline else text
    ):
        raise ValueError("Feedback contains unsupported control characters.")
    return delivery_text(text, limit, multiline)


def _parse(raw):
    from .handoffs import MAX_FILES

    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_REVIEW_BYTES:
        raise ValueError("Choose a feedback JSON file no larger than 1 MiB.")
    try:
        data = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique, parse_int=_index
        )
    except (ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid UTF-8 feedback JSON.") from exc
    if (
        not isinstance(data, dict)
        or data.keys() != _FIELDS
        or data["format"] != REVIEW_FORMAT
        or not isinstance(data["token"], str)
        or not _HEX.fullmatch(data["token"])
        or type(data["checked"]) is not bool
        or not isinstance(data["items"], list)
        or not 1 <= len(data["items"]) <= MAX_FILES
    ):
        raise ValueError("Invalid or unsupported feedback file.")
    data["reviewer"] = _text(data["reviewer"], 100, multiline=False)
    if not data["reviewer"]:
        raise ValueError("A reviewer name is required.")
    data["message"] = _text(data["message"], 2000)
    seen = set()
    for item in data["items"]:
        if (
            not isinstance(item, dict)
            or item.keys() != {"index", "decision", "note"}
            or type(item["index"]) is not int
            or item["index"] < 0
            or item["index"] in seen
            or item["decision"] not in ("approved", "changes")
        ):
            raise ValueError("Invalid or duplicate file decision.")
        seen.add(item["index"])
        item["note"] = _text(item["note"], 500)
    return data


def _match(store, key, token):
    from .handoffs import HandoffService

    if not isinstance(key, str):
        raise ValueError("Invalid handoff identifier.")
    matches = store.query(
        """SELECT id FROM handoffs WHERE review_token=? AND status='complete'
           AND (?='' OR id=?) LIMIT 2""",
        (token, key, key),
    )
    if not matches:
        raise ValueError("No matching completed handoff in this library.")
    if len(matches) > 1:
        raise ValueError("Multiple handoffs match. Choose a specific handoff.")
    # Verify the approved plan digest too. The indexed lookup is only a candidate.
    plan = HandoffService(store).detail(matches[0]["id"])
    if plan["status"] != "complete" or plan.get("review_token") != token:
        raise ValueError("The feedback does not match this completed handoff.")
    return plan


def _details(store, raw, key):
    data = _parse(raw)
    plan = _match(store, key, data["token"])
    items = sorted(data["items"], key=lambda item: item["index"])
    for item in items:
        if item["index"] >= plan["files"]:
            raise ValueError("Feedback refers to a file outside this handoff.")
        # Never take paths from a review file. Recover them only from the local plan.
        entry = plan["entries"][item["index"]]
        item.update(path=entry["path"], source=entry["source"])
    approved = sum(item["decision"] == "approved" for item in items)
    result = dict(
        kind="handoff-review",
        id=hashlib.sha256(raw).hexdigest(),
        run=plan["id"],
        title=plan["title"],
        files=plan["files"],
        reviewer=data["reviewer"],
        message=data["message"],
        checked=data["checked"],
        approved=approved,
        changes=len(items) - approved,
        pending=plan["files"] - len(items),
        items=items,
        saved=False,
    )
    return result, plan["plan_digest"], data["token"]


def _saved(db, result, raw):
    row = db.execute(
        "SELECT payload,created FROM handoff_reviews WHERE handoff=? AND id=?",
        (result["run"], result["id"]),
    ).fetchone()
    if row:
        if row["payload"] != raw:
            raise ValueError("Saved feedback integrity check failed.")
        result.update(saved=True, created=row["created"])
    return result


def preview_review(store, raw, key=""):
    """Parse and match a reply without retaining any feedback."""
    result, _, _ = _details(store, raw, key)
    with store.connect() as db:
        return _saved(db, result, raw)


def save_review(store, raw, expected_digest, key=""):
    """Import only the exact reviewed bytes, retaining the first import time."""
    result, plan_digest, token = _details(store, raw, key)
    if expected_digest != result["id"]:
        raise ValueError("Feedback changed. Preview it again before saving.")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            """SELECT 1 FROM handoffs WHERE id=? AND status='complete'
               AND review_token=? AND plan_digest=?""",
            (result["run"], token, plan_digest),
        ).fetchone():
            raise ValueError("The handoff changed. Preview the feedback again.")
        db.execute(
            """INSERT INTO handoff_reviews(handoff,id,created,reviewer,checked,approved,changes,pending,payload)
               VALUES(:run,:id,:created,:reviewer,:checked,:approved,:changes,:pending,:payload)
               ON CONFLICT(handoff,id) DO NOTHING""",
            {**result, "created": now(), "payload": raw},
        )
        return _saved(db, result, raw)


def reviews(store, key):
    """Show summaries only. Read full comments on explicit request."""
    if not isinstance(key, str) or not key:
        raise ValueError("Choose a handoff.")
    rows = store.query(
        """SELECT id,created,reviewer,checked,approved,changes,pending
           FROM handoff_reviews WHERE handoff=? ORDER BY created DESC,rowid DESC""",
        (key,),
    )
    return [{**row, "checked": bool(row["checked"])} for row in rows]


def review_detail(store, key, review_id):
    if (
        not isinstance(key, str)
        or not key
        or not isinstance(review_id, str)
        or not _HEX.fullmatch(review_id)
    ):
        raise ValueError("Choose a saved review.")
    rows = store.query(
        "SELECT payload,created FROM handoff_reviews WHERE handoff=? AND id=?",
        (key, review_id),
    )
    if not rows:
        raise ValueError("Review not found for this handoff.")
    row = rows[0]
    result, _, _ = _details(store, row["payload"], key)
    if result["id"] != review_id:
        raise ValueError("Saved feedback integrity check failed.")
    return {**result, "saved": True, "created": row["created"]}


def change_choices(store, key, review_id):
    """Intersect requested changes with the latest eligible selection and skips."""
    feedback = review_detail(store, key, review_id)
    requested = {
        item["source"] for item in feedback["items"] if item["decision"] == "changes"
    }
    selection = repeat_choices(store, key)
    for field in ("rows", "skipped"):
        selection[field] = [r for r in selection[field] if r["path"] in requested]
    return selection
