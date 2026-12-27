"""Deploy helpers: a config file for ``serve``, which commit is running, and page
files the browser can keep for good because the page names them by version."""

import json
import shutil
import os
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from test_site import _client, lib  # noqa: F401  (fixture)

from homevideo.site import server as site_server
from homevideo.site.__main__ import ConfigError, config_args, main, with_config
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store
from homevideo.site.web import files as site_files, routes as site_routes
from homevideo.site.version import code_commit, static_version

SHA = "0123456789abcdef0123456789abcdef01234567"
REPO = Path(__file__).parent.parent


def test_config_file_stands_for_the_command_line(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = tmp_path / "site.json"
    cfg.write_text(json.dumps({
        "out_root": "~/out", "db": "~/family-site/site.db", "port": 8790,
        "photos_root": ["/a", "/b"], "secure-cookies": True, "public_url": None,
        "exclude-tape": "#1", "aliases": False}))
    assert config_args(cfg) == [
        f"{tmp_path}/out", "--db", f"{tmp_path}/family-site/site.db", "--port", "8790",
        "--photos-root", "/a", "--photos-root", "/b", "--secure-cookies",
        "--exclude-tape", "#1"]
    # Words on the command line come after the file's, so they win.
    words = with_config(["serve", "--config", str(cfg), "--port", "9000"])
    assert words[0] == "serve" and words[-2:] == ["--port", "9000"]
    assert words.index("8790") < words.index("9000")
    # A folder named on the command line replaces the file's.
    words = with_config(["serve", "/other", f"--config={cfg}"])
    assert words[1:3] == ["--db", f"{tmp_path}/family-site/site.db"] and "/other" in words
    assert f"{tmp_path}/out" not in words
    # (Switches take no value, so the word after one is the folder.)
    words = with_config(["serve", "--family-backed-up", "/other", f"--config={cfg}"])
    assert f"{tmp_path}/out" not in words
    # Other commands, and serve without a config, are left alone.
    assert with_config(["users", "--db", "x"]) == ["users", "--db", "x"]
    assert with_config(["serve", "out", "--db", "x"]) == ["serve", "out", "--db", "x"]


def test_a_bad_config_file_is_an_error_not_a_crash(tmp_path, capsys):
    bad = tmp_path / "site.json"
    bad.write_text("[1, 2]")
    with pytest.raises(ConfigError):
        config_args(bad)
    bad.write_text(json.dumps({"db": {"nested": 1}}))
    with pytest.raises(ConfigError):
        config_args(bad)
    assert main(["serve", "--config", str(tmp_path / "missing.json")]) == 2
    assert "can't read the config file" in capsys.readouterr().err


def test_commit_is_read_from_a_checkout_or_a_worktree(tmp_path):
    # A plain checkout on a branch whose ref is a file.
    plain = tmp_path / "plain"
    (plain / ".git" / "refs" / "heads").mkdir(parents=True)
    (plain / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (plain / ".git" / "refs" / "heads" / "main").write_text(SHA + "\n")
    (plain / "src" / "pkg").mkdir(parents=True)
    assert code_commit(plain / "src" / "pkg") == SHA
    # The ref only in packed-refs.
    (plain / ".git" / "refs" / "heads" / "main").unlink()
    (plain / ".git" / "packed-refs").write_text(f"# pack-refs\n{SHA} refs/heads/main\n")
    assert code_commit(plain) == SHA
    # A worktree, detached (how the site is deployed): ".git" is a file.
    main_git = tmp_path / "main" / ".git"
    (main_git / "worktrees" / "site").mkdir(parents=True)
    (main_git / "worktrees" / "site" / "HEAD").write_text(SHA[::-1] + "\n")
    (main_git / "worktrees" / "site" / "commondir").write_text("../..\n")
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {main_git / 'worktrees' / 'site'}\n")
    assert code_commit(tree) == SHA[::-1]
    # A worktree on a branch finds the branch in the main checkout.
    (main_git / "refs" / "heads").mkdir(parents=True)
    (main_git / "refs" / "heads" / "topic").write_text(SHA + "\n")
    (main_git / "worktrees" / "site" / "HEAD").write_text("ref: refs/heads/topic\n")
    assert code_commit(tree) == SHA
    # Not a checkout at all.
    assert code_commit(tmp_path / "nowhere") is None


def test_commit_matches_git_in_this_checkout():
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True)
    if git.returncode:
        pytest.skip("not a git checkout")
    assert code_commit() == git.stdout.strip()


@pytest.fixture
def site(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(lib, store)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_page_names_its_files_by_version_and_they_are_kept(site, tmp_path, monkeypatch):
    call = _client()
    version = static_version(site_server.STATIC)
    status, headers, page = call(site + "/")
    assert status == 200 and headers["Cache-Control"] == "no-cache"
    page = page.decode()
    assert f'src="/static/v/{version}/main.js"' in page and f'/static/app.css?v={version}"' in page
    assert f'<meta name="site-version" content="{version}">' in page
    assert "__SITE_VERSION__" not in page
    # Named by the current version: the browser may keep it for good.
    status, headers, _ = call(f"{site}/static/app.css?v={version}")
    assert status == 200 and "immutable" in headers["Cache-Control"]
    # No version, or an old page's: answered with today's file, never kept.
    assert call(site + "/static/app.css")[1]["Cache-Control"] == "no-cache"
    assert call(site + "/static/app.css?v=0000000000")[1]["Cache-Control"] == "no-cache"
    # The scripts load each other by relative address, so their version is in the
    # path: every one of them is kept for good, and served as a script.
    for name in ("main.js", "core.js", "search.js"):
        status, headers, body = call(f"{site}/static/v/{version}/{name}")
        assert status == 200 and "immutable" in headers["Cache-Control"]
        assert headers["Content-Type"] == "text/javascript; charset=utf-8"
        assert body == (site_server.STATIC / "js" / name).read_bytes()
    status, headers, body = call(f"{site}/static/v/0000000000/main.js")
    assert status == 200 and headers["Cache-Control"] == "no-cache"
    # Only the scripts are there: nothing else in the folder, nothing outside it.
    for name in ("package.json", "nothing.js", "..%2Fapp.css", "%2e%2e/index.html"):
        assert call(f"{site}/static/v/{version}/{name}")[0] in (401, 404)
    assert call(f"{site}/static/js/main.js")[0] in (401, 404)
    # The version follows the files.
    copy = tmp_path / "static"
    copy.mkdir()
    shutil.copytree(site_server.STATIC, copy, dirs_exist_ok=True)
    for part in (site_files, site_routes):  # the handler's parts that read the folder
        monkeypatch.setattr(part, "STATIC", copy)
    assert static_version(copy) == version
    (copy / "app.css").write_text((copy / "app.css").read_text() + "\n/* changed */\n")
    assert static_version(copy) != version
    assert json.loads(call(site + "/api/version")[2])["static"] == static_version(copy)
    # Any one of the scripts counts, and so does a new one.
    before = static_version(copy)
    (copy / "js" / "home.js").write_text((copy / "js" / "home.js").read_text() + "\n// changed\n")
    assert static_version(copy) != before
    before = static_version(copy)
    (copy / "js" / "new.js").write_text("export const x = 1;\n")
    assert static_version(copy) != before
    # The page itself counts: a change to index.html alone must reach open tabs too.
    css_only = static_version(copy)
    (copy / "index.html").write_text((copy / "index.html").read_text() + "\n<!-- changed -->\n")
    assert static_version(copy) != css_only
    assert f'content="{static_version(copy)}"' in call(site + "/")[2].decode()


def test_version_needs_no_login_and_says_what_is_running(site):
    call = _client()
    status, _, body = call(site + "/api/version")
    assert status == 200
    info = json.loads(body)
    assert set(info) == {"running", "checkout", "static", "started"}
    assert info["running"] == site_server.RUNNING_COMMIT and info["started"] > 0
    assert call(site + "/api/library")[0] == 401  # everything else still does


def test_deploy_script_moves_page_changes_and_holds_server_changes(tmp_path):
    """The script against a throwaway repository: page-only commits are checked
    out, a commit touching Python is held until --restart."""
    def git(*words, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", *words], cwd=cwd, check=True,
                       capture_output=True)
    origin = tmp_path / "origin"
    static = origin / "src" / "homevideo" / "site" / "static"
    static.mkdir(parents=True)
    (static / "app.css").write_text("1\n")
    (origin / "src" / "homevideo" / "site" / "server.py").write_text("1\n")
    git("init", "-q", "-b", "main", cwd=origin)
    git("add", "-A", cwd=origin)
    git("commit", "-qm", "one", cwd=origin)
    tree = tmp_path / "site"
    git("clone", "-q", str(origin), str(tree), cwd=tmp_path)
    git("checkout", "-q", "--detach", cwd=tree)
    script = REPO / "scripts" / "deploy-site.sh"
    env = {**os.environ, "HOME": str(tmp_path), "SITE_WORKTREE": str(tree)}
    head = lambda: subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree, capture_output=True,
                                  text=True).stdout.strip()
    first = head()
    run = lambda *a: subprocess.run(["bash", str(script), *a], env=env, capture_output=True, text=True)

    assert "nothing to do" in run().stdout
    (static / "app.css").write_text("2\n")
    git("commit", "-qam", "page", cwd=origin)
    dry = run("--dry-run")
    assert dry.returncode == 0 and "page files changed: 1   server files changed: 0" in dry.stdout
    assert head() == first
    done = run()
    assert done.returncode == 0 and "no restart" in done.stdout and head() != first
    assert f"git checkout --detach {first[:7]}" in done.stdout  # how to go back
    second = head()
    (origin / "src" / "homevideo" / "site" / "server.py").write_text("2\n")
    git("commit", "-qam", "server", cwd=origin)
    held = run()
    assert held.returncode == 3 and "needs a restart" in held.stdout and head() == second
    # Local changes in the checkout are never overwritten.
    (tree / "src" / "homevideo" / "site" / "server.py").write_text("mine\n")
    dirty = run()
    assert dirty.returncode == 1 and "local changes" in dirty.stderr and head() == second


def test_deploy_script_moves_past_a_long_list_of_commits(tmp_path):
    """The first 40 are listed, and the rest doesn't end the script before it checks them out."""
    def git(*words, cwd, **more):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *words], cwd=cwd, check=True,
                              capture_output=True, text=True, **more).stdout.strip()
    origin, tree = tmp_path / "origin", tmp_path / "site"
    origin.mkdir()
    git("init", "-q", "-b", "main", cwd=origin)
    git("commit", "-q", "--allow-empty", "-m", "one", cwd=origin)
    git("clone", "-q", str(origin), str(tree), cwd=tmp_path)
    git("checkout", "-q", "--detach", cwd=tree)
    page = "src/homevideo/site/static/app.css"
    git("fast-import", "--quiet", cwd=origin, input="".join(
        f"commit refs/heads/main\ncommitter t <t@example.invalid> {n} +0000\ndata <<END\n{n} {'long ' * 40}\nEND\n"
        + ("from refs/heads/main^0\n" if n == 1 else "") + f"M 100644 inline {page}\ndata <<END\n{n}\nEND\n"
        for n in range(1, 1501)))
    env = {**os.environ, "HOME": str(tmp_path), "SITE_WORKTREE": str(tree), "SITE_URL": "http://127.0.0.1:9"}
    done = subprocess.run(["bash", str(REPO / "scripts" / "deploy-site.sh")], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert git("rev-parse", "HEAD", cwd=tree) == git("rev-parse", "main", cwd=origin)
    assert "1500 commits" in done.stdout and sum("long long" in x for x in done.stdout.splitlines()) == 40


def test_deploy_script_notices_a_restart_that_is_still_owed(tmp_path):
    """An earlier run moved the checkout and never restarted: the site still runs
    the code from before. Running the script again must not call that done."""
    from http.server import BaseHTTPRequestHandler

    def git(*words, cwd):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *words], cwd=cwd, check=True,
                              capture_output=True, text=True).stdout.strip()
    origin = tmp_path / "origin"
    code = origin / "src" / "homevideo" / "site"
    (code / "static").mkdir(parents=True)
    (code / "static" / "app.css").write_text("1\n")
    (code / "server.py").write_text("1\n")
    git("init", "-q", "-b", "main", cwd=origin)
    git("add", "-A", cwd=origin)
    git("commit", "-qm", "one", cwd=origin)
    tree = tmp_path / "site"
    git("clone", "-q", str(origin), str(tree), cwd=tmp_path)
    git("checkout", "-q", "--detach", cwd=tree)
    first = git("rev-parse", "HEAD", cwd=tree)
    (code / "server.py").write_text("2\n")
    git("commit", "-qam", "server", cwd=origin)
    second = git("rev-parse", "HEAD", cwd=origin)

    # A stand-in for the site: it says which commit it "runs" (a file), and a
    # stand-in launchctl "restarts" it onto whatever the checkout is on.
    running = tmp_path / "running"
    running.write_text(first)

    class Version(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"running": running.read_text().strip(), "static": "x"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Version)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    tools = tmp_path / "bin"
    tools.mkdir()
    calls = tmp_path / "launchctl.calls"
    (tools / "launchctl").write_text(
        f'#!/bin/bash\necho "$@" >> "{calls}"\ngit -C "{tree}" rev-parse HEAD > "{running}"\n')
    (tools / "launchctl").chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "SITE_WORKTREE": str(tree),
           "SITE_URL": f"http://127.0.0.1:{httpd.server_address[1]}",
           "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
    script = REPO / "scripts" / "deploy-site.sh"
    run = lambda *a, **more: subprocess.run(["bash", str(script), *a], env={**env, **more},  # noqa: E731
                                            capture_output=True, text=True)
    head = lambda: git("rev-parse", "HEAD", cwd=tree)  # noqa: E731
    try:
        # With --restart but no label, nothing moves: no checkout without its restart.
        blind = run("--restart")
        assert blind.returncode != 0 and "SITE_LABEL" in blind.stderr and head() == first
        # The state an interrupted deploy leaves: checkout on the new commit, site on the old.
        git("checkout", "-q", "--detach", second, cwd=tree)
        owed = run()
        assert owed.returncode == 3 and "restart is still owed" in owed.stdout, owed.stdout + owed.stderr
        assert "nothing to do" not in owed.stdout and not calls.exists()
        assert run("--dry-run").returncode == 3
        done = run("--restart", SITE_LABEL="com.example.site")
        assert done.returncode == 0 and "restarted; the site is running" in done.stdout, done.stdout + done.stderr
        assert calls.read_text().split() == ["kickstart", "-k", f"gui/{os.getuid()}/com.example.site"]
        assert f"git checkout --detach {first[:7]}" in done.stdout  # back to what it ran
        # Now it really is done.
        again = run("--restart", SITE_LABEL="com.example.site")
        assert again.returncode == 0 and "nothing to do" in again.stdout
        assert len(calls.read_text().splitlines()) == 1
    finally:
        httpd.shutdown()



def test_deploy_script_auto_waits_for_checks_and_goes_back_on_failure(tmp_path):
    """--auto, as a timer runs it: quiet with nothing to do, waits for the commit's
    checks (and a running job), never deploys failed checks, and when the restarted
    site does not come up on the new commit goes back and skips that commit."""
    from http.server import BaseHTTPRequestHandler

    def git(*words, cwd):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *words], cwd=cwd, check=True,
                              capture_output=True, text=True).stdout.strip()
    origin = tmp_path / "origin"
    code = origin / "src" / "homevideo" / "site"
    (code / "static").mkdir(parents=True)
    (code / "static" / "app.css").write_text("1\n")
    (code / "server.py").write_text("1\n")
    git("init", "-q", "-b", "main", cwd=origin)
    git("add", "-A", cwd=origin)
    git("commit", "-qm", "one", cwd=origin)
    tree = tmp_path / "site"
    git("clone", "-q", str(origin), str(tree), cwd=tmp_path)
    git("checkout", "-q", "--detach", cwd=tree)
    first = git("rev-parse", "HEAD", cwd=tree)

    running = tmp_path / "running"
    running.write_text(first)

    class Version(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"running": running.read_text().strip(), "static": "x"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Version)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    tools = tmp_path / "bin"
    tools.mkdir()
    # launchctl "restarts" the site onto the checkout, unless the checkout is the
    # commit named in ./broken (a server that fails to start: launchctl fails too).
    broken = tmp_path / "broken"
    (tools / "launchctl").write_text(
        f'#!/bin/bash\nnow=$(git -C "{tree}" rev-parse HEAD)\n'
        f'if [ "$now" = "$(cat "{broken}" 2>/dev/null)" ]; then echo none > "{running}"; exit 1; '
        f'else echo "$now" > "{running}"; fi\n')
    # gh: signed in; the checks it reports are in ./checks.
    checks = tmp_path / "checks"
    (tools / "gh").write_text(
        f'#!/bin/bash\n[ "$1" = auth ] && exit 0\ncat "{checks}"\n')
    for tool in ("launchctl", "gh"):
        (tools / tool).chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "SITE_WORKTREE": str(tree),
           "SITE_URL": f"http://127.0.0.1:{httpd.server_address[1]}", "SITE_LABEL": "com.example.site",
           "SITE_STATE": str(tmp_path / "state"), "SITE_WAIT": "4",
           "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
    script = REPO / "scripts" / "deploy-site.sh"
    run = lambda: subprocess.run(["bash", str(script), "--auto"], env=env,  # noqa: E731
                                 capture_output=True, text=True)
    head = lambda: git("rev-parse", "HEAD", cwd=tree)  # noqa: E731
    try:
        quiet = run()
        assert quiet.returncode == 0 and quiet.stdout == "" and quiet.stderr == ""
        # A server change, its checks still running: nothing moves, nothing said.
        (code / "server.py").write_text("2\n")
        git("commit", "-qam", "server", cwd=origin)
        second = git("rev-parse", "HEAD", cwd=origin)
        checks.write_text("completed success pytest\nin_progress null browser\n")
        assert run().stdout == "" and head() == first
        # Checks passed, but a pipeline job runs from this checkout: it waits.
        checks.write_text("completed success pytest\ncompleted success browser\n")
        for words, more in ((["-m", "homevideo.faces", "scan"], {}),
                            (["/venv/bin/homevideo", "faces", "add-photos"], {}),
                            (["-m", "homevideo.describe", "pictures", "-w", "ask"], {}),
                            (["-m", "homevideo.importer", "soundtracks", "run"], {}),
                            (["/srv/jobs/sync-edits.sh"], {"SITE_BUSY": "/jobs/[a-z-]+\\.sh"})):
            job = subprocess.Popen(["bash", "-c", "sleep 30; true", "job", *words])
            env.update(more)
            try:
                busy = run()
                assert "a job is running" in busy.stdout and head() == first, (words, busy.stdout)
            finally:
                job.kill()
                job.wait()
                env.pop("SITE_BUSY", None)
        # Then: checked out, restarted, running. (Light versions being made don't hold it,
        # nor do questions about the videos' pictures: both take hours. The importer always runs.)
        jobs = [subprocess.Popen(["bash", "-c", "sleep 30; true", "job", "-m", *words])
                for words in (["homevideo.site", "make-streams"], ["homevideo.describe", "ask", "-w", "work"],
                              ["homevideo.importer", "run", "--config", "site.json"])]
        try:
            done = run()
        finally:
            for job in jobs:
                job.kill()
                job.wait()
        assert done.returncode == 0 and "deploying" in done.stdout, done.stdout + done.stderr
        assert head() == second and running.read_text().strip() == second
        assert run().stdout == ""  # (nothing more to do)
        # Failed checks: never deployed, and not asked about again.
        (code / "server.py").write_text("3\n")
        git("commit", "-qam", "bad", cwd=origin)
        checks.write_text("completed success pytest\ncompleted failure browser\n")
        red = run()
        assert "did not pass" in red.stdout and "failure browser" in red.stdout and head() == second
        assert run().stdout == ""
        # A newer commit whose server doesn't come up: back to what ran before, skipped.
        (code / "server.py").write_text("4\n")
        git("commit", "-qam", "won't start", cwd=origin)
        fourth = git("rev-parse", "HEAD", cwd=origin)
        broken.write_text(fourth)
        checks.write_text("completed success pytest\ncompleted success browser\n")
        fell = run()
        assert fell.returncode == 1 and "went back" in fell.stderr, fell.stdout + fell.stderr
        assert head() == second and running.read_text().strip() == second
        assert run().returncode == 0 and head() == second  # (skipped from now on)
        # A newer commit is tried as usual; checks can be turned off.
        (code / "server.py").write_text("5\n")
        git("commit", "-qam", "fixed", cwd=origin)
        checks.write_text("")
        assert run().stdout == "" and head() == second  # (no checks yet: wait)
        env["SITE_CHECKS"] = "off"
        assert run().returncode == 0 and head() == git("rev-parse", "HEAD", cwd=origin)
        # A restart still owed (an earlier run moved the checkout and stopped) goes
        # through the same gates: failed checks are not restarted onto.
        ran = running.read_text().strip()
        (code / "server.py").write_text("6\n")
        git("commit", "-qam", "owed", cwd=origin)
        git("fetch", "-q", cwd=tree)
        git("checkout", "-q", "--detach", "origin/main", cwd=tree)
        env["SITE_CHECKS"] = "gh"
        checks.write_text("completed failure pytest\n")
        owed = run()
        assert "did not pass" in owed.stdout and running.read_text().strip() == ran, owed.stdout
    finally:
        httpd.shutdown()
