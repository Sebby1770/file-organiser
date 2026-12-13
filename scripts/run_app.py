"""PyInstaller / double-click entry. Opens the desktop app with no arguments."""

from __future__ import annotations

import sys

from file_organiser.launch import run_desktop

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--no-browser":
        from file_organiser.app_server import serve_app

        serve_app(port=int(sys.argv[2]), open_browser=False)
        sys.exit(0)
    sys.exit(run_desktop())
