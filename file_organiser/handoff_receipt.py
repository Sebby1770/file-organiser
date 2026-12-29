"""Render the portable, offline entry point for a delivery."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
from html import escape
import json
from pathlib import Path


def _asset(extension, feedback):
    assets = Path(__file__).with_name("static")
    content = (assets / f"handoff-receipt.{extension}").read_text(encoding="utf-8")
    if feedback:
        content += "\n" + (assets / f"handoff-feedback.{extension}").read_text(
            encoding="utf-8"
        )
    digest = base64.b64encode(hashlib.sha256(content.encode("utf-8")).digest()).decode()
    return content, f"'sha256-{digest}'"


def _size(size):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if size < 1024 or unit == "PiB":
            return f"{size:,} B" if unit == "B" else f"{size:,.1f} {unit}"
        size /= 1024


def receipt_html(manifest: dict, *, demo: bool = False, feedback: bool = True) -> str:
    """Embed only the client-facing paths and digests. No source metadata."""
    css, style_hash = _asset("css", feedback)
    script, script_hash = _asset("js", feedback)
    extra = ""
    interactive = ""
    if feedback:
        from .handoff_reviews import review_token

        extra = " blob:; media-src blob:"
        token = review_token(manifest)
        interactive = f'<section id="feedback" data-token="{token}" aria-label="Review files" hidden></section>\n  '

    files = [
        {key: row[key] for key in ("path", "size", "sha256", "chunks")}
        for row in manifest["files"]
    ]
    # HTML parsers recognize script end tags even in inert JSON blocks.
    data = json.dumps(
        {"files": files, "chunk_bytes": manifest["chunk_bytes"]},
        ensure_ascii=True,
        separators=(",", ":"),
    ).replace("<", r"\u003c")
    title = escape(manifest["title"])
    sender = escape(manifest.get("sender") or "")
    message = escape(manifest.get("message") or "")
    created = datetime.fromisoformat(manifest["created"].replace("Z", "+00:00"))
    if created.tzinfo:
        created = created.astimezone(timezone.utc)
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[created.month - 1]
    stamp = f"{created.day:02d} {month} {created.year:04d}" + (
        created.strftime(" · %H:%M UTC") if created.tzinfo else ""
    )
    size = _size(sum(row["size"] for row in files))
    count = f"{len(files):,} file" + ("" if len(files) == 1 else "s")
    # Only the published website offers a download. Real packages contain no external links.
    download = (
        '<p class="demo-links"><a href="./File-Organiser-Press-Kit.zip" download>Download press kit · ZIP</a>'
        '<a href="./press-kit.sha256">Manifest checksum</a></p>'
        if demo
        else ""
    )
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; connect-src 'none'; img-src data:{extra}; script-src {script_hash}; style-src {style_hash}">
<meta name="referrer" content="no-referrer">
<meta name="robots" content="noindex">
<meta name="description" content="Review files in this delivery and check the received folder against the included SHA-256 checksums on your device.">
<link rel="icon" href="data:,">
<title>{title} · Delivery receipt</title>
<style>{css}</style>
</head><body>
<header><div class="wrap bar">
  <div class="brand"><i aria-hidden="true"></i>File Organiser</div>
  <div class="actions"><span class="private">Offline receipt</span>
    <button class="quiet" id="print" type="button" hidden>Print receipt</button>
  </div>
</div></header>
<main class="wrap">
  <section class="intro" aria-label="Delivery">
    <div class="letter">
      <p class="eyebrow">File delivery</p>
      <h1><bdi>{title}</bdi></h1>
      <div class="metadata">
        {f"<strong>From <bdi>{sender}</bdi></strong>" if sender else ""}
        <span>{stamp}</span>
      </div>
      {f'<p class="message" dir="auto">{message}</p>' if message else ""}
      {download}
    </div>
    <aside id="check" aria-labelledby="status">
      <p class="eyebrow">Local file check</p>
      <h2 id="status" role="status">Check your delivery</h2>
      <p id="hint">Choose the <strong>Files</strong> folder beside this receipt. Your browser checks the contents on this device.</p>
      <noscript>Enable JavaScript to inspect paths and check files, or open Delivery.json to see the expected checksums.</noscript>
      <progress id="progress" aria-label="File check progress" hidden></progress>
      <div class="actions">
        <input id="folder" type="file" aria-label="Select Files folder" webkitdirectory multiple hidden>
        <button id="choose" type="button" hidden>Choose Files folder</button>
        <button id="cancel" type="button" hidden>Cancel check</button>
        <button id="save" type="button" hidden>Save summary</button>
        <button id="clear" type="button" hidden>Clear results</button>
      </div>
      <small id="save-note" hidden>Summary includes totals and check time only.</small>
    </aside>
  </section>
  {interactive}<section class="inventory" aria-labelledby="list-title">
    <div class="bar">
      <h2 id="list-title">{count} <span>· {size}</span></h2>
      <div class="filters" hidden>
        <input id="search" type="search" aria-label="Search files" placeholder="Search files">
        <select id="filter" aria-label="Filter by check result">
          <option value="">All files</option><option value="issues">Needs attention</option>
          <option value="matched">Matched</option><option value="missing">Missing</option>
          <option value="changed">Changed</option><option value="extra">Extra</option>
          <option value="unreadable">Unreadable</option>
        </select>
      </div>
    </div>
    <p class="instructions">Expand a file to inspect its expected size and SHA-256 checksum.</p>
    <div id="rows"></div>
    <div class="bar pager" hidden>
      <button id="prev" class="quiet" type="button">Previous</button>
      <span id="range" role="status"></span>
      <button id="next" class="quiet" type="button">Next</button>
    </div>
  </section>
  <footer>
    <p class="eyebrow">Checking a received package</p>
    <p>Checks compare files visible to the browser with this receipt. Larger files are checked in 8 MiB blocks.
    A match cannot authenticate a sender. To check the receipt itself and all delivered files, use File Organiser with
    the SHA-256 checksum of Delivery.json from a separate trusted channel.</p>
  </footer>
</main>
<script type="application/json" id="expected">{data}</script>
<script>{script}</script>
</body></html>
"""
