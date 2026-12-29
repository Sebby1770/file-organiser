"""The generated receipt is an offline document, not a template for trusted HTML."""

import base64
from hashlib import sha256
from html.parser import HTMLParser
import json
import re

from file_organiser.handoff_receipt import receipt_html


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def manifest():
    return {
        "title": 'Coast </title><img src="https://invalid.example/">',
        "sender": "<iframe>Studio</iframe>",
        "message": "Two lines\n</script><script>alert(1)</script> & photos",
        "created": "2026-03-20T18:30:03+02:00",
        "chunk_bytes": 8 * 1024**2,
        "project": "/private/Source Project",
        "files": [
            {
                "path": "X</script><script>alert(2)</script>.jpg",
                "source": "/private/original.jpg",
                "size": 0,
                "sha256": sha256(b"").hexdigest(),
                "chunks": [],
            }
        ],
    }


def test_receipt_escapes_metadata_and_only_embeds_public_file_fields():
    data = manifest()
    page = receipt_html(data)
    parser = Tags()
    parser.feed(page)
    tags = [tag for tag, _ in parser.tags]
    assert tags.count("script") == 2 and tags.count("h1") == 1
    assert "img" not in tags and "iframe" not in tags
    assert "/private" not in page
    assert "16:30 UTC" in page and "Download press kit" not in page
    embedded = json.loads(
        re.search(
            r'<script type="application/json" id="expected">(.*?)</script>', page
        )[1]
    )
    assert embedded["files"][0]["path"] == data["files"][0]["path"]
    assert not any(
        "src" in attrs or any(name.startswith("on") for name in attrs)
        for _, attrs in parser.tags
    )


def test_receipt_embeds_hash_pinned_assets_and_no_external_resources():
    data = manifest()
    data["sender"] = data["message"] = ""
    page = receipt_html(data)
    assert "default-src 'none'" in page and "connect-src 'none'" in page
    assert "'unsafe-inline'" not in page and "'unsafe-eval'" not in page
    for tag in ("style", "script"):
        source = re.search(f"<{tag}>(.*?)</{tag}>", page, re.S)[1]
        digest = base64.b64encode(sha256(source.encode()).digest()).decode()
        assert f"{tag}-src 'sha256-{digest}'" in page
    assert "webkitdirectory" in page and 'name="robots" content="noindex"' in page
    assert page == receipt_html(data)
    assert "Download press kit" in receipt_html(data, demo=True)


def test_pending_plans_keep_their_original_receipt_bytes():
    # Snapshot from the last release of the read-only renderer.
    legacy = receipt_html(manifest(), feedback=False)
    assert sha256(legacy.encode()).hexdigest() == (
        "15c7ed29e722d344044958864faef76befba6c87c7f71a359c8bcc087bf27050"
    )
    assert "data-token=" not in legacy
    page = receipt_html(manifest())
    assert re.search(r'<section id="feedback" data-token="[0-9a-f]{64}"', page)
    assert "media-src blob:" in page and "connect-src 'none'" in page
