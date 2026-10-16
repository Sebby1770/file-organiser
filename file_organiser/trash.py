"""The one place File Organiser removes user files: the operating-system Trash.

Every deletion in the CLI and the desktop app goes through :func:`trash_path`.
It never falls back to ``unlink``. If the Trash is missing or refuses the item,
:class:`TrashUnavailableError` is raised and the file stays where it was, so a
recoverable action can never turn into a permanent one.
"""

from __future__ import annotations

import os


class TrashUnavailableError(OSError):
    """Raised when an item could not be moved to the Trash. Nothing was deleted."""


def trash_available() -> bool:
    """Return whether the send2trash backend can be imported."""
    try:
        import send2trash  # noqa: F401
    except ImportError:
        return False
    return True


def trash_path(path: str | os.PathLike[str]) -> str:
    """Move *path* to the OS Trash and return ``"trashed"``.

    Raises :class:`TrashUnavailableError` when the Trash backend is missing or
    the platform refuses the move. This function never deletes anything itself.
    """
    try:
        from send2trash import send2trash
    except ImportError as exc:
        raise TrashUnavailableError("Trash is unavailable; nothing was deleted") from exc
    try:
        send2trash(os.fspath(path))
    except Exception as exc:  # send2trash raises platform-specific types
        raise TrashUnavailableError(
            "Could not move this item to Trash; nothing was deleted"
        ) from exc
    return "trashed"
