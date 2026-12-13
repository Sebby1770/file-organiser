"""Force real exits between filesystem operations and durable history writes."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

from file_organiser.history import HistoryManager
from file_organiser.recovery import recover, review, journal_path
from file_organiser.transaction import undo_latest


CRASH = """
import os,sys
from pathlib import Path
from file_organiser import transaction as tx
root=Path(sys.argv[1])
stage=sys.argv[2]
mode=sys.argv[3]
plan=tx.build_plan(root,[(root/'a.txt',root/'Documents'/'a.txt','Documents'),(root/'b.txt',root/'Documents'/'b.txt','Documents')],mode=mode,on_conflict='overwrite',content_hash=True)
original_move=tx.shutil.move
original_copy=tx._copy_exclusive
original_replace=os.replace
original_save=tx.HistoryManager.save
def replace(a,b,*args,**kwargs):
    original_replace(a,b,*args,**kwargs)
    if stage=='backup' and Path(a).name=='a.txt': os._exit(92)
def move(a,b):
    original_move(a,b)
    if stage=='file': os._exit(92)
def copy(a,b):
    original_copy(a,b)
    if stage=='file': os._exit(92)
def save(*args,**kwargs):
    if stage=='before_history': os._exit(92)
    original_save(*args,**kwargs)
    if stage=='after_history': os._exit(92)
tx.HistoryManager.save=save
tx.shutil.move=move
tx._copy_exclusive=copy
os.replace=replace
tx.execute_plan(plan,dry_run=False)
"""


def interrupted(root, stage="file", mode="move"):
    (root / "Documents").mkdir()
    (root / "Documents" / "a.txt").write_bytes(b"previous")
    (root / "a.txt").write_bytes(b"first")
    (root / "b.txt").write_bytes(b"second")
    process = subprocess.run(
        [sys.executable, "-c", CRASH, str(root), stage, mode],
        capture_output=True,
        timeout=25,
    )
    assert process.returncode == 92, process.stderr
    return review(root)


@pytest.mark.parametrize("stage", ["backup", "file", "before_history", "after_history"])
@pytest.mark.parametrize("mode", ["move", "copy"])
def test_recover_interrupted_batch(tmp_path, stage, mode):
    plan = interrupted(tmp_path, stage, mode)
    assert plan["committed"] == (stage == "after_history")
    with pytest.raises(ValueError, match="Review"):
        recover(tmp_path, "wrong")
    recover(tmp_path, plan["transaction_id"])
    assert review(tmp_path) is None
    if stage == "after_history":
        assert HistoryManager(tmp_path).peek()["id"] == plan["transaction_id"]
        assert undo_latest(tmp_path).ok
    else:
        assert not HistoryManager(tmp_path).peek()
    assert (tmp_path / "a.txt").read_bytes() == b"first"
    assert (tmp_path / "b.txt").read_bytes() == b"second"
    assert (tmp_path / "Documents" / "a.txt").read_bytes() == b"previous"
    assert not (tmp_path / "Documents" / "b.txt").exists()


def test_recovery_refuses_reoccupied_original_and_corrupt_intent(tmp_path):
    plan = interrupted(tmp_path)
    (tmp_path / "a.txt").write_bytes(b"new work")
    with pytest.raises(ValueError, match="occupied"):
        recover(tmp_path, plan["transaction_id"])
    assert (tmp_path / "a.txt").read_bytes() == b"new work"
    assert (tmp_path / "Documents" / "a.txt").read_bytes() == b"first"
    journal_path(tmp_path.resolve()).write_text('{"intent":{}}')
    with pytest.raises(ValueError, match="damaged"):
        review(tmp_path)
    assert (tmp_path / "a.txt").read_bytes() == b"new work"


@pytest.mark.parametrize("mode", ["move", "copy"])
@pytest.mark.parametrize("stage", ["before_pop", "after_pop"])
def test_interrupted_undo_disambiguates_history_commit(tmp_path, mode, stage):
    from file_organiser.transaction import build_plan, execute_plan

    source = tmp_path / "cut.mov"
    target = tmp_path / "Videos" / "cut.mov"
    source.write_bytes(b"edit")
    target.parent.mkdir()
    target.write_bytes(b"old")
    plan = build_plan(
        tmp_path,
        [(source, target, "Videos")],
        mode=mode,
        on_conflict="overwrite",
        content_hash=True,
    )
    assert execute_plan(plan, dry_run=False).ok
    script = """
import os,sys
from pathlib import Path
from file_organiser.history import HistoryManager
from file_organiser.transaction import undo_latest
original=HistoryManager.pop
def crash(*args,**kwargs):
    if sys.argv[2]=='after_pop':original(*args,**kwargs)
    os._exit(94)
HistoryManager.pop=crash
undo_latest(Path(sys.argv[1]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), stage],
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 94, result.stderr
    recovery = review(tmp_path)
    assert recovery["mode"] == "undo"
    assert recovery["committed"] == (stage == "after_pop")
    recover(tmp_path, recovery["transaction_id"])
    if stage == "before_pop":
        assert target.read_bytes() == b"edit"
        assert undo_latest(tmp_path).ok
    assert target.read_bytes() == b"old"
    assert source.read_bytes() == b"edit"
    assert not HistoryManager(tmp_path).peek()
