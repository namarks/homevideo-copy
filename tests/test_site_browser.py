"""The site in a real browser, on the made-up demo library.

Needs ffmpeg (the demo makes one tiny video with it) and node with Playwright
and its Chromium (CI's ``browser`` job installs them); without them the tests
are skipped, unless SITE_BROWSER_REQUIRED=1 says the browser test must run.
The steps are in tests/browser/smoke.js.
"""

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from homevideo.site import demo, icloud
from homevideo.site.server import SiteServer, make_handler

SMOKE = Path(__file__).parent / "browser" / "smoke.js"


def _playwright() -> str | None:
    """Why the browser test can't run here, or None when it can."""
    if not shutil.which("ffmpeg"):
        return "ffmpeg is not installed (the demo library needs it)"
    node = shutil.which("node")
    if not node:
        return "node is not installed"
    found = subprocess.run([node, "-e", "require('playwright')"], cwd=SMOKE.parent,
                           capture_output=True, text=True)
    return None if found.returncode == 0 else "node has no playwright package"


@needs_ffmpeg
def test_the_demo_library_builds_the_same_way(tmp_path):
    root = demo.build(tmp_path / "demo")
    app = demo.demo_app(root)
    assert len(app.library.scenes) == 42
    assert {u["username"] for u in app.store.users()} == {"ben", "walt", "guest"}
    assert demo.build(root) == root  # made once: a second call changes nothing
    with pytest.raises(demo.DemoError):  # and never on top of something else
        (tmp_path / "other").mkdir()
        (tmp_path / "other" / "notes.txt").write_text("mine")
        demo.build(tmp_path / "other")


class Meaning:
    """In place of a model (homevideo.site.meaning): it knows one thing."""

    def follow(self, texts, wait=False):
        pass

    def wake(self):
        pass

    def key(self, text):
        return text

    def near(self, phrase, least):
        return {demo.DONE[0]: 0.9} if "silly" in phrase else {}


class Looks:
    """In place of the program that knows what is in a photo: every one has a kite."""

    def __init__(self, photos):
        self.photos = photos

    def wake(self):
        pass

    def near(self, text):
        return [(i, 5.0) for i in sorted(self.photos.catalog())] if "kite" in text else []


def test_site_in_a_browser(tmp_path, monkeypatch):
    missing = _playwright()
    if missing:
        if os.environ.get("SITE_BROWSER_REQUIRED") == "1":
            pytest.fail(f"the browser test must run here, but {missing}")
        pytest.skip(missing)
    app = demo.demo_app(demo.build(tmp_path / "demo"))
    app.meaning = Meaning()
    app.looks = Looks(app.photos)
    # Someone signs in to iCloud there too, with a pretend Apple behind it.
    shutil.copy(Path(__file__).with_name("icloud_pretend_helper.py"), tmp_path / "helper.py")
    (tmp_path / "pretend.json").write_text('{"photos": [], "again": true}')
    monkeypatch.setattr(icloud, "HELPER", tmp_path / "helper.py")
    app.icloud = icloud.ICloud(tmp_path / "signins", Path(sys.executable), app.added, {"walt"})
    httpd = SiteServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        run = subprocess.run(
            ["node", str(SMOKE), f"http://127.0.0.1:{httpd.server_address[1]}", demo.PASSWORD],
            cwd=SMOKE.parent, capture_output=True, text=True, timeout=300)
    finally:
        httpd.shutdown()
    assert run.returncode == 0, run.stdout + run.stderr
