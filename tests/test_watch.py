"""watch passes every option through, debounces on the trailing edge and
re-checks files it skipped while they were still being written. No sleeps."""
from __future__ import annotations

import os
import time
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest
from rich.console import Console

import file_organiser.watch as watch
from file_organiser.cli import main
from file_organiser.history import HISTORY_FILENAME
from file_organiser.organizer import OrganizeOutcome
from file_organiser.rules import DEFAULT_RULES
from file_organiser.watch import Debouncer, WatchOptions, poll_watch, run_once


def _console() -> Console:
    return Console(file=StringIO(), force_terminal=False, width=200)


class FakeTimer:
    """Stands in for threading.Timer; fires only when a test says so."""

    def __init__(self, delay: float, target: Callable[[], None]) -> None:
        self.delay = delay
        self.target = target
        self.started = False
        self.cancelled = False

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        assert self.started and not self.cancelled
        self.target()


class Timers:
    def __init__(self) -> None:
        self.made: List[FakeTimer] = []

    def __call__(self, delay: float, target: Callable[[], None]) -> FakeTimer:
        timer = FakeTimer(delay, target)
        self.made.append(timer)
        return timer

    def live(self) -> List[FakeTimer]:
        return [t for t in self.made if t.started and not t.cancelled and not getattr(t, "done", False)]

    def fire_next(self) -> FakeTimer:
        live = self.live()
        assert live, "no timer is waiting"
        timer = live[0]
        timer.done = True  # type: ignore[attr-defined]
        timer.target()
        return timer


def test_watch_symlink_flag_does_not_move_sources(tmp_path: Path):
    source = tmp_path / "notes.txt"
    source.write_text("keep me here", encoding="utf-8")

    outcome = run_once(tmp_path, WatchOptions(rules=DEFAULT_RULES, symlink=True, settle=0), _console())

    assert outcome.ok and outcome.completed == 1
    assert source.read_text(encoding="utf-8") == "keep me here"
    link = tmp_path / "Documents" / "notes.txt"
    assert link.is_symlink() and os.readlink(link) == str(source.resolve())


def test_watch_passes_every_scan_option(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    seen: Dict[str, Any] = {}

    def fake_watch_folder(folder, console, opts, **_kwargs):
        seen["opts"] = opts
        return 0

    monkeypatch.setattr(watch, "watch_folder", fake_watch_folder)
    report = tmp_path / "report.json"
    code = main(
        [
            "watch", str(tmp_path), "-r", "--max-depth", "3", "--min-size", "1K",
            "--exclude", "*.log", "--include", "*.pdf", "--mime", "--magic", "--smart",
            "--older-than", "1h", "--newer-than", "30d", "--symlink", "--by-date",
            "--date-source", "ctime", "--on-conflict", "skip", "--report", str(report),
            "--prune-empty", "--settle", "45s", "--include-projects", "--keep-structure",
            "--duplicates", "skip", "--max-files", "7", "--dry-run", "-q",
        ]
    )
    assert code == 0
    opts: WatchOptions = seen["opts"]

    captured: Dict[str, Any] = {}

    def fake_outcome(folder, rules, console, **kwargs):
        captured.update(kwargs)
        return OrganizeOutcome(ok=True)

    monkeypatch.setattr(watch, "organize_outcome", fake_outcome)
    run_once(tmp_path, opts, _console())

    assert captured == {
        "dry_run": True,
        "recursive": True,
        "copy": False,
        "symlink": True,
        "by_date": True,
        "date_source": "ctime",
        "min_size": 1024,
        "exclude": ["*.log"],
        "include": ["*.pdf"],
        "on_conflict": "skip",
        "report_path": report.resolve(),
        "use_mime": True,
        "use_magic": True,
        "use_smart": True,
        "max_depth": 3,
        "prune_empty": True,
        "quiet": True,
        "verbose": True,
        "force": False,
        "older_than": 3600.0,
        "newer_than": 30 * 86400.0,
        "settle": 45.0,
        "include_projects": True,
        "keep_structure": True,
        "duplicates": "skip",
        "max_files": 7,
    }
    # Without --settle, watch waits two minutes for files to finish writing.
    main(["watch", str(tmp_path), "-q"])
    assert seen["opts"].settle == 120.0


def test_debouncer_runs_after_quiet_period_and_reruns_for_late_events():
    timers = Timers()
    runs: List[int] = []
    holder: Dict[str, Debouncer] = {}

    def callback() -> None:
        runs.append(len(runs) + 1)
        if len(runs) == 1:
            # A file lands while the first run is still going.
            holder["d"].trigger()

    now = [100.0]
    debouncer = Debouncer(1.0, callback, timer_factory=timers, clock=lambda: now[0])
    holder["d"] = debouncer

    for step in range(3):
        now[0] += 0.2
        debouncer.trigger()
    # Each event restarted the quiet period; only the newest timer is live.
    assert len(timers.made) == 3
    assert [t.cancelled for t in timers.made] == [True, True, False]
    assert runs == [] and debouncer.last_event == pytest.approx(100.6)

    timers.fire_next()
    # The late event was not dropped: a trailing run is scheduled.
    assert runs == [1]
    assert len(timers.live()) == 1 and timers.live()[0].delay == 1.0
    timers.fire_next()
    assert runs == [1, 2]
    assert timers.live() == []


def test_settle_skipped_file_is_filed_on_recheck(tmp_path: Path):
    fresh = tmp_path / "download.pdf"
    fresh.write_bytes(b"%PDF just arrived")
    timers = Timers()
    opts = WatchOptions(rules=DEFAULT_RULES, settle=60)
    holder: Dict[str, Debouncer] = {}
    runner = watch._make_runner(tmp_path, opts, _console())
    debouncer = Debouncer(1.0, lambda: runner(holder["d"]), timer_factory=timers)
    holder["d"] = debouncer

    debouncer.trigger()
    timers.fire_next()
    assert fresh.exists()  # still settling
    recheck = timers.live()
    assert len(recheck) == 1 and 55 < recheck[0].delay <= 61

    # Time passes (simulated): the file is now older than the settle window.
    old = time.time() - 120
    os.utime(fresh, (old, old))
    timers.fire_next()  # the re-check triggers a normal debounced run
    timers.fire_next()
    assert not fresh.exists()
    assert (tmp_path / "Documents" / "download.pdf").exists()
    assert timers.live() == []


def test_poll_invalid_folder_exits_1(tmp_path: Path):
    missing = tmp_path / "gone"
    opts = WatchOptions(rules=DEFAULT_RULES)
    assert poll_watch(missing, opts, _console(), sleep=lambda _s: None, max_cycles=1) == 1
    assert watch.watch_folder(missing, _console(), opts, use_watchdog=False) == 1
    assert main(["watch", str(missing)]) == 1


def test_poll_revisits_settle_skipped_files_and_files_new_ones(tmp_path: Path):
    settling = tmp_path / "settling.pdf"
    settling.write_bytes(b"%PDF still writing")
    clock = [time.time()]
    cycle = [0]

    def fake_sleep(_seconds: float) -> None:
        cycle[0] += 1
        clock[0] += 100  # past the 60s settle window
        past = time.time() - 600
        if cycle[0] == 1:
            # Nothing new appears; the skipped file has finished writing.
            os.utime(settling, (past, past))
        if cycle[0] == 2:
            arrival = tmp_path / "new.pdf"
            arrival.write_bytes(b"%PDF")
            os.utime(arrival, (past, past))

    code = poll_watch(
        tmp_path,
        WatchOptions(rules=DEFAULT_RULES, settle=60, quiet=True),
        _console(),
        sleep=fake_sleep,
        clock=lambda: clock[0],
        max_cycles=2,
    )
    assert code == 0
    assert (tmp_path / "Documents" / "settling.pdf").exists()
    assert (tmp_path / "Documents" / "new.pdf").exists()


def test_watch_dry_run_moves_nothing(tmp_path: Path):
    source = tmp_path / "notes.txt"
    source.write_text("x", encoding="utf-8")
    console = _console()

    code = poll_watch(
        tmp_path,
        WatchOptions(rules=DEFAULT_RULES, symlink=True, dry_run=True, settle=0),
        console,
        sleep=lambda _s: None,
        max_cycles=2,
    )

    assert code == 0
    assert source.exists()
    assert not (tmp_path / "Documents").exists()
    assert not (tmp_path / HISTORY_FILENAME).exists()
    assert "would symlink notes.txt → Documents/notes.txt" in console.file.getvalue()  # type: ignore[attr-defined]


def test_watch_ctrl_c_exits_130(tmp_path: Path):
    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    opts = WatchOptions(rules=DEFAULT_RULES, quiet=True)
    assert poll_watch(tmp_path, opts, _console(), sleep=interrupt) == 130
