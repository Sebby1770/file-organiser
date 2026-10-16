"""Watch a folder and organise new files once they have settled.

Native events come from the optional ``watchdog`` dependency; without it the
folder is polled. Either way every organise option the command accepts is
passed through to :func:`organizer.organize_outcome`, a burst of events runs
one organise after the folder has been quiet for ``debounce`` seconds, and a
file skipped because it was still being written is looked at again once its
settle time is up.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from rich.console import Console
from rich.markup import escape

from .organizer import OrganizeOutcome, organize_outcome
from .rules import load_rules
from .scanner import SETTLE_PREFIX, iter_files

DEFAULT_SETTLE = 120.0


def _watchdog_available() -> bool:
    try:
        import watchdog  # noqa: F401
        return True
    except ImportError:
        return False


@dataclass
class WatchOptions:
    """Everything ``watch`` passes to each organise run."""

    rules: Optional[Dict[str, List[str]]] = None
    config: Optional[Path] = None
    recursive: bool = False
    exclude: Sequence[str] = field(default_factory=list)
    include: Sequence[str] = field(default_factory=list)
    min_size: int = 0
    use_mime: bool = False
    use_magic: bool = False
    use_smart: bool = False
    symlink: bool = False
    copy: bool = False
    by_date: bool = False
    date_source: str = "mtime"
    max_depth: Optional[int] = None
    older_than: Optional[float] = None
    newer_than: Optional[float] = None
    settle: float = DEFAULT_SETTLE
    include_projects: bool = False
    keep_structure: bool = False
    duplicates: str = "keep"
    max_files: Optional[int] = None
    on_conflict: str = "rename"
    report: Optional[Path] = None
    prune_empty: bool = False
    dry_run: bool = False
    force: bool = False
    quiet: bool = False
    verbose: bool = False
    debounce: float = 1.0

    def resolved_rules(self) -> Dict[str, List[str]]:
        if self.rules is None:
            self.rules = load_rules(self.config)
        return self.rules


def run_once(folder: Path, opts: WatchOptions, console: Console) -> OrganizeOutcome:
    """One organise pass with every watch option applied."""
    return organize_outcome(
        folder,
        opts.resolved_rules(),
        console,
        dry_run=opts.dry_run,
        recursive=opts.recursive,
        copy=opts.copy,
        symlink=opts.symlink,
        by_date=opts.by_date,
        date_source=opts.date_source,  # type: ignore[arg-type]
        min_size=opts.min_size,
        exclude=list(opts.exclude or []),
        include=list(opts.include or []),
        on_conflict=opts.on_conflict,  # type: ignore[arg-type]
        report_path=opts.report,
        use_mime=opts.use_mime,
        use_magic=opts.use_magic,
        use_smart=opts.use_smart,
        max_depth=opts.max_depth,
        prune_empty=opts.prune_empty,
        quiet=opts.quiet,
        # A dry run lists every planned action for each burst.
        verbose=opts.verbose or opts.dry_run,
        force=opts.force,
        older_than=opts.older_than,
        newer_than=opts.newer_than,
        settle=opts.settle,
        include_projects=opts.include_projects,
        keep_structure=opts.keep_structure,
        duplicates=opts.duplicates,  # type: ignore[arg-type]
        max_files=opts.max_files,
    )


def settle_wait(outcome: OrganizeOutcome, settle: float, *, now: Optional[float] = None) -> Optional[float]:
    """Seconds until the first settle-skipped file may be ready, or None."""
    if settle <= 0:
        return None
    now = time.time() if now is None else now
    waits: List[float] = []
    for path, reason in outcome.skipped:
        if not reason.startswith(SETTLE_PREFIX):
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        waits.append(max(0.0, mtime + settle - now))
    if not waits:
        return None
    # A little slack so the file is clearly past its settle time.
    return min(waits) + 0.5


class Debouncer:
    """Trailing-edge debounce: run *callback* once events stop for *delay*.

    Every :meth:`trigger` restarts the quiet-period timer. Events that arrive
    while the callback is running cause one more run afterwards, so a file
    that lands mid-run is never dropped. ``timer_factory`` and ``clock`` are
    injectable so tests can drive it without sleeping.
    """

    def __init__(
        self,
        delay: float,
        callback: Callable[[], Any],
        *,
        timer_factory: Callable[..., Any] = threading.Timer,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.delay = delay
        self.callback = callback
        self._timer_factory = timer_factory
        self._clock = clock
        self._lock = threading.Lock()
        self._timer: Any = None
        self._recheck: Any = None
        self._running = False
        self._dirty = False
        self._active: Optional[threading.Thread] = None
        self.last_event: Optional[float] = None
        self.runs = 0

    def _start(self, delay: float, target: Callable[[], None]) -> Any:
        timer = self._timer_factory(delay, target)
        try:
            timer.daemon = True
        except AttributeError:
            pass
        timer.start()
        return timer

    def trigger(self) -> None:
        """Record an event and (re)start the quiet-period timer."""
        with self._lock:
            self.last_event = self._clock()
            if self._running:
                self._dirty = True
                return
            if self._timer is not None:
                self._timer.cancel()
            self._timer = self._start(self.delay, self._fire)

    def recheck_in(self, seconds: float) -> None:
        """Run again after *seconds* even if no event arrives."""
        with self._lock:
            if self._recheck is not None:
                self._recheck.cancel()
            self._recheck = self._start(max(0.0, seconds), self._recheck_fire)

    def _recheck_fire(self) -> None:
        with self._lock:
            self._recheck = None
        self.trigger()

    def _fire(self) -> None:
        with self._lock:
            self._timer = None
            if self._running:
                self._dirty = True
                return
            self._running = True
            self._active = threading.current_thread()
        try:
            self.runs += 1
            self.callback()
        finally:
            with self._lock:
                self._running = False
                self._active = None
                rerun = self._dirty
                self._dirty = False
        if rerun:
            self.trigger()

    def cancel(self) -> None:
        with self._lock:
            for timer in (self._timer, self._recheck):
                if timer is not None:
                    timer.cancel()
            self._timer = None
            self._recheck = None

    def join(self, timeout: float = 30.0) -> None:
        """Wait for a run in progress, so Ctrl-C never cuts a transaction short."""
        with self._lock:
            active = self._active
        if active is not None and active is not threading.current_thread():
            active.join(timeout)


def _ignored_event(folder: Path, raw: Any) -> bool:
    """Events for hidden or internal paths (lock, journal, history) are noise."""
    try:
        path = Path(raw if isinstance(raw, str) else raw.decode())
        rel = path.relative_to(folder)
    except (ValueError, AttributeError, UnicodeDecodeError):
        return True
    return any(part.startswith(".") for part in rel.parts)


def _make_runner(folder: Path, opts: WatchOptions, console: Console) -> Callable[[Debouncer], None]:
    def run(debouncer: Debouncer) -> None:
        try:
            if not opts.quiet:
                tag = " (dry run)" if opts.dry_run else ""
                console.print(f"[dim]Change detected — organizing{tag}...[/dim]")
            outcome = run_once(folder, opts, console)
        except Exception as exc:  # noqa: BLE001 - keep watching after one bad run
            console.print(f"[red]Watch organize error:[/red] {escape(str(exc))}")
            return
        wait = settle_wait(outcome, opts.settle)
        if wait is not None:
            debouncer.recheck_in(wait)

    return run


def watch_folder(
    folder: Path,
    console: Console,
    opts: Optional[WatchOptions] = None,
    *,
    use_watchdog: Optional[bool] = None,
    interval: float = 2.0,
    **legacy: Any,
) -> int:
    """Watch *folder* and organise new files after they settle.

    Uses ``watchdog`` when installed (``pip install file-organiser[watch]``)
    and polls every *interval* seconds otherwise. Returns the process exit
    code: 0 normal, 1 invalid folder, 130 interrupted.
    """
    if opts is None:
        opts = WatchOptions(**legacy)
    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]Error:[/red] '{escape(str(folder))}' is not a valid directory.")
        return 1
    opts.resolved_rules()
    if use_watchdog is None:
        use_watchdog = _watchdog_available()
    if not use_watchdog:
        console.print(
            f"[yellow]watchdog not installed — polling every {interval:.0f}s.[/yellow] "
            "[dim]pip install file-organiser\\[watch] for native events.[/dim]"
        )
        return poll_watch(folder, opts, console, interval=interval)

    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    holder: Dict[str, Debouncer] = {}
    runner = _make_runner(folder, opts, console)
    debouncer = Debouncer(opts.debounce, lambda: runner(holder["d"]))
    holder["d"] = debouncer

    class OrganizeHandler(FileSystemEventHandler):
        def _event(self, event: Any, path: Any) -> None:
            if event.is_directory or _ignored_event(folder, path):
                return
            debouncer.trigger()

        def on_created(self, event):  # type: ignore[no-untyped-def]
            self._event(event, event.src_path)

        def on_modified(self, event):  # type: ignore[no-untyped-def]
            self._event(event, event.src_path)

        def on_moved(self, event):  # type: ignore[no-untyped-def]
            self._event(event, event.dest_path)

    observer = Observer()
    observer.schedule(OrganizeHandler(), str(folder), recursive=opts.recursive)
    observer.start()
    if not opts.quiet:
        console.print(
            f"[green]Watching[/green] [cyan]{escape(str(folder))}[/cyan] "
            f"(recursive={opts.recursive}, settle={opts.settle:.0f}s"
            f"{', dry run' if opts.dry_run else ''}). Press Ctrl+C to stop."
        )
    # Files already waiting are organised once at start.
    debouncer.trigger()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopping watch...[/yellow]")
        return 130
    finally:
        debouncer.cancel()
        debouncer.join()
        observer.stop()
        observer.join(timeout=5)


def _scan(folder: Path, opts: WatchOptions) -> Set[Path]:
    return set(
        iter_files(
            folder,
            recursive=opts.recursive,
            exclude=list(opts.exclude or []),
            include=list(opts.include or []),
            min_size=opts.min_size,
            max_depth=opts.max_depth,
            include_projects=opts.include_projects,
            category_names=set(opts.resolved_rules()) | {"Other"},
        )
    )


def poll_watch(
    folder: Path,
    opts: WatchOptions,
    console: Console,
    *,
    interval: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    max_cycles: Optional[int] = None,
) -> int:
    """Poll *folder*; organise when new files appear or settled files are ready.

    ``sleep``, ``clock`` and ``max_cycles`` exist so tests run without real
    waiting. Returns 1 for an invalid folder and 130 on Ctrl-C.
    """
    if not folder.exists() or not folder.is_dir():
        console.print(f"[red]Error:[/red] '{escape(str(folder))}' is not a valid directory.")
        return 1
    if not opts.quiet:
        console.print(
            f"[green]Polling[/green] [cyan]{escape(str(folder))}[/cyan] every "
            f"{interval:.0f}s. Ctrl+C to stop."
        )
    ready_at: Optional[float] = None

    def organise() -> None:
        nonlocal ready_at
        if not opts.quiet:
            console.print("[dim]New files — organizing...[/dim]")
        try:
            outcome = run_once(folder, opts, console)
        except Exception as exc:  # noqa: BLE001 - keep watching after one bad run
            console.print(f"[red]Watch organize error:[/red] {escape(str(exc))}")
            ready_at = None
            return
        wait = settle_wait(outcome, opts.settle, now=clock())
        ready_at = None if wait is None else clock() + wait

    try:
        # Files already waiting are organised once at start.
        organise()
        seen = _scan(folder, opts) if folder.is_dir() else set()
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            cycles += 1
            sleep(interval)
            if not folder.is_dir():
                console.print(f"[red]Error:[/red] '{escape(str(folder))}' is no longer a directory.")
                return 1
            current = _scan(folder, opts)
            due = ready_at is not None and clock() >= ready_at
            if (current - seen) or due:
                organise()
                current = _scan(folder, opts)
            seen = current
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopping watch...[/yellow]")
        return 130
    return 0
