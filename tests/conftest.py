"""Test-wide safety net: nothing a test does may reach the real OS Trash."""
from __future__ import annotations

import os
import sys
import types
from pathlib import Path
from typing import List

import pytest


class FakeTrash:
    """Stands in for send2trash: moves items into a per-test folder."""

    def __init__(self, bin_dir: Path) -> None:
        self.bin = bin_dir
        self.calls: List[str] = []
        self.fail = False

    def send2trash(self, path: str) -> None:
        self.calls.append(os.fspath(path))
        if self.fail:
            raise OSError("simulated Trash failure")
        os.rename(path, self.bin / f"{len(self.calls):04d}-{Path(path).name}")


@pytest.fixture(autouse=True)
def fake_trash(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> FakeTrash:
    trash = FakeTrash(tmp_path_factory.mktemp("trash"))
    monkeypatch.setitem(
        sys.modules, "send2trash", types.SimpleNamespace(send2trash=trash.send2trash)
    )
    return trash
