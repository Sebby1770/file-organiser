"""Durable intent and explicit, conflict-aware recovery for organise batches.

The private journal is separate from the folder's portable undo history.
Recovery never trusts paths outside the selected root or replaces an entry.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

from .projects import data_directory, identity
from .safety import (
    dangerous_target,
    ensure_no_symlink_components,
    resolved_root,
    validate_internal_path,
    validate_destination_path,
)
from .history import HistoryManager
from .transaction import (
    FolderLock,
    PlanError,
    _state_matches,
    entry_state,
    read_plan,
    write_plan,
)


def journal_path(root):
    key = hashlib.sha256(os.fsencode(root)).hexdigest()
    return data_directory() / "pending" / (key + ".json")


def require_clear(root):
    if journal_path(root).exists():
        raise PlanError(
            "An interrupted transaction needs review. Open Organise or run file-organiser recover for this folder."
        )


def begin(prepared, transaction_id):
    root = prepared.root
    require_clear(root)
    path = journal_path(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    rows = []
    for op in prepared.operations:
        rows.append(
            {
                "source": str(op.source.relative_to(root)),
                "destination": str(op.destination.relative_to(root)),
                "source_state": op.source_state,
                "source_id": identity(op.source),
                "prior_state": op.destination_state,
                "prior_id": identity(op.destination)
                if op.destination_state is not None
                else None,
            }
        )
    payload = {
        "version": 1,
        "id": transaction_id,
        "mode": prepared.mode,
        "location": identity(root),
        "root": str(root),
        "rows": rows,
    }
    write_plan(path, {"intent": payload, "digest": _digest(payload)})
    return path


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def begin_undo(root, prepared, mode, undo_dir, history):
    """Record the pre-undo layout so an interruption can be reversed."""
    require_clear(root)
    path = journal_path(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    rows = []
    for index, item in enumerate(prepared):
        current = item["current"]
        target = (
            item["original"]
            if mode in ("move", "rename")
            else undo_dir / f"{index:06d}-{current.name}"
        )
        backup = item["backup"]
        rows.append(
            {
                "source": str(current.relative_to(root)),
                "destination": str(target.relative_to(root)),
                "source_state": entry_state(current, content_hash=True),
                "backup": str(backup.relative_to(root)) if backup else None,
                "backup_state": entry_state(backup, content_hash=True)
                if backup
                else None,
            }
        )
    payload = {
        "version": 1,
        "id": undo_dir.name,
        "mode": "undo",
        "location": identity(root),
        "root": str(root),
        "rows": rows,
        "before": _digest(history),
        "after": _digest(history[:-1]),
    }
    write_plan(path, {"intent": payload, "digest": _digest(payload)})
    return path


def _undo_actions(root, intent):
    for row in reversed(intent["rows"]):
        link = row["source_state"]["kind"] == "symlink"
        current = _entry(root, row["source"], link=link)
        target = _entry(root, row["destination"], link=link)
        moved = target.exists() or target.is_symlink()
        if moved and not _state_matches(target, row["source_state"]):
            raise PlanError(f"Interrupted undo destination changed: {target}")
        if not moved and not _state_matches(current, row["source_state"]):
            raise PlanError(f"Interrupted undo source changed: {current}")
        if row["backup"]:
            backup = validate_internal_path(root, _entry(root, row["backup"]))
            if not backup.exists():
                if not moved or not _state_matches(current, row["backup_state"]):
                    raise PlanError(f"Cannot reconcile overwrite backup: {current}")
                yield current, backup
            elif not _state_matches(backup, row["backup_state"]):
                raise PlanError(f"Overwrite backup changed: {backup}")
            elif moved and (current.exists() or current.is_symlink()):
                raise PlanError(f"Occupied undo path: {current}")
        elif moved and (current.exists() or current.is_symlink()):
            raise PlanError(f"Occupied undo path: {current}")
        if moved:
            yield target, current


def _read(root):
    path = journal_path(root)
    if not path.exists():
        return None
    record = read_plan(path)
    intent = record.get("intent")
    if (
        not isinstance(intent, dict)
        or record.get("digest") != _digest(intent)
        or intent.get("version") != 1
    ):
        raise PlanError(
            "Recovery journal is damaged. Keep all copies and inspect the folder manually."
        )
    if intent.get("root") != str(root) or intent.get("location") != identity(root):
        raise PlanError("Reconnect the original folder before recovery.")
    if intent.get("mode") not in ("move", "copy", "symlink", "undo") or not isinstance(
        intent.get("rows"), list
    ):
        raise PlanError("Invalid recovery journal.")
    if uuid.UUID(hex=intent["id"]).hex != intent["id"]:
        raise PlanError("Invalid recovery transaction ID.")
    return intent


def _entry(root, name, link=False):
    rel = Path(name)
    if not rel.parts or rel.is_absolute() or ".." in rel.parts:
        raise PlanError("Invalid recovery path.")
    path = root / rel
    if link and path.is_symlink():
        ensure_no_symlink_components(root, path, include_leaf=False)
        return path
    return validate_destination_path(root, path)


def _actions(root, intent):
    mode = intent["mode"]
    transaction_id = intent["id"]
    for index, row in reversed(list(enumerate(intent["rows"]))):
        original = _entry(root, row["source"])
        current = _entry(root, row["destination"], link=mode == "symlink")
        backup = validate_internal_path(
            root,
            root
            / ".file-organiser"
            / "backups"
            / transaction_id
            / f"{index:06d}-{current.name}",
        )
        prior = row["prior_state"]
        source_ok = (
            _state_matches(original, row["source_state"])
            and identity(original) == row["source_id"]
        )
        if prior is not None and not backup.exists():
            if (
                not source_ok
                or not _state_matches(current, prior)
                or identity(current) != row["prior_id"]
            ):
                raise PlanError(f"Cannot reconcile the original destination: {current}")
            continue
        if backup.exists() and (
            prior is None
            or not _state_matches(backup, prior)
            or identity(backup) != row["prior_id"]
        ):
            raise PlanError(f"Unexpected or changed backup: {backup}")
        if mode == "move" and not source_ok:
            if (
                original.exists()
                or not _state_matches(current, row["source_state"])
                or identity(current) != row["source_id"]
            ):
                raise PlanError(
                    f"Review the changed or occupied original path: {original}"
                )
            yield current, original
        elif not source_ok:
            raise PlanError(f"Source changed since interruption: {original}")
        elif current.exists() or current.is_symlink():
            if mode == "move":
                raise PlanError(
                    f"Both paths exist. Inspect them before recovery: {current}"
                )
            if mode == "symlink":
                if not current.is_symlink() or os.readlink(current) != str(original):
                    raise PlanError(f"Unexpected link: {current}")
            elif not _state_matches(current, row["source_state"]):
                raise PlanError(
                    f"Review this partial or changed copy before recovery: {current}"
                )
            # Retain the interrupted copy instead of deleting it.
            saved = validate_internal_path(
                root,
                root / ".file-organiser" / "recovered" / transaction_id / str(index),
            )
            if saved.exists() or saved.is_symlink():
                raise PlanError(f"Recovery path already occupied: {saved}")
            yield current, saved
        if prior is not None:
            yield backup, current


def review(folder):
    root = resolved_root(folder)
    intent = _read(root)
    if intent is None:
        return None
    history = HistoryManager(root).load_stack()
    if intent["mode"] == "undo":
        if _digest(history) not in (intent["before"], intent["after"]):
            raise PlanError(
                "The undo history changed. Inspect this transaction manually."
            )
        committed = _digest(history) == intent["after"]
        actions = [] if committed else list(_undo_actions(root, intent))
    else:
        committed = any(entry.get("id") == intent["id"] for entry in history)
        actions = [] if committed else list(_actions(root, intent))
    return {
        "transaction_id": intent["id"],
        "committed": committed,
        "mode": intent["mode"],
        "actions": [{"from": str(a), "to": str(b)} for a, b in actions],
    }


def recover(folder, expected_id):
    root = resolved_root(folder)
    if dangerous_target(root):
        raise PlanError("Recovery requires a specific working folder.")
    with FolderLock(root):
        plan = review(root)
        if not plan or not expected_id or expected_id != plan["transaction_id"]:
            raise PlanError("Review the pending recovery for this folder first.")
        for row in plan["actions"]:
            src, dst = Path(row["from"]), Path(row["to"])
            ensure_no_symlink_components(root, src, include_leaf=False)
            validate_destination_path(root, dst, allow_existing=False)
            dst.parent.mkdir(parents=True, exist_ok=True)
            validate_destination_path(root, dst, allow_existing=False)
            if src.is_symlink():
                os.symlink(os.readlink(src), dst)
            else:
                os.link(src, dst)
            src.unlink()
        journal_path(root).unlink()
        return plan
