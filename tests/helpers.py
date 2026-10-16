"""Shared helpers for tests that need a second Python process."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Sequence

REPO = Path(__file__).resolve().parents[1]


def python_env() -> dict:
    """Environment that imports this checkout's file_organiser first."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(REPO), env.get("PYTHONPATH", "")) if part
    )
    return env


def run_python(code: str, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    """Run *code* in a fresh interpreter and return the finished process."""
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code), *args],
        cwd=str(REPO),
        env=python_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def spawn_python(code: str, *args: str) -> subprocess.Popen:
    """Start *code* in a fresh interpreter with pipes for stdin and stdout."""
    return subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(code), *args],
        cwd=str(REPO),
        env=python_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


HOLD_LOCK = """
import sys
from pathlib import Path
from file_organiser.transaction import FolderLock

with FolderLock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.read()
"""


def holder_args(folder: Path) -> Sequence[str]:
    return (str(folder),)
