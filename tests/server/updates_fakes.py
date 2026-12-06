"""Stand-ins for what Help > About talks to: a dist-info folder as an installer leaves it, GitHub's compare API
on a local port, and a uv program. Shared by the server, restart and browser tests."""

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OLD = "1111111" + "a" * 33
NEW = "2222222" + "b" * 33


def dist_info(base: Path, kind: str = "uv_tool", commit: str | None = OLD, source: str | None = None) -> Path:
    """A mikes-app dist-info folder in a fake environment under ``base``: ``uv_tool`` (uv's receipt at the top),
    ``pip_git`` (installed from git without uv), ``editable`` (``source``: a checkout) or ``plain`` (a wheel)."""
    site = base / "lib" / "python3.13" / "site-packages"
    d = site / "mikes_app-0.1.0.dist-info"
    d.mkdir(parents=True)
    (d / "METADATA").write_text("Metadata-Version: 2.1\nName: mikes-app\nVersion: 0.1.0\n")
    if kind == "uv_tool":
        (base / "uv-receipt.toml").write_text('[tool]\nrequirements = [{ name = "mikes-app" }]\n')
    if kind in ("uv_tool", "pip_git"):
        set_commit(d, commit)
    elif kind == "editable":
        (d / "direct_url.json").write_text(json.dumps({"url": Path(source).as_uri(), "dir_info": {"editable": True}}))
    return d


def set_commit(d: Path, commit: str) -> None:
    url = "https://github.com/mikegrudic/mikes-app"
    (d / "direct_url.json").write_text(json.dumps({"url": url, "vcs_info": {"vcs": "git", "commit_id": commit}}))


def gh_commit(sha: str, subject: str, date: str) -> dict:
    return {"sha": sha, "commit": {"message": f"{subject}\n\nbody", "committer": {"date": date}}}


def comparison(base: str, n: int) -> dict:
    """GitHub's compare answer for main ``n`` commits ahead of ``base``; commits oldest first, as GitHub lists them."""
    commits = [
        gh_commit(f"{k:07d}" + "c" * 33, f"Change {k}", f"2026-12-{k % 28 + 1:02d}T12:00:00Z") for k in range(1, n + 1)
    ]
    return {
        "status": "ahead" if n else "identical",
        "ahead_by": n,
        "behind_by": 0,
        "total_commits": n,
        "base_commit": gh_commit(base, "Installed", "2026-11-30T09:00:00Z"),
        "commits": commits,
    }


class FakeGitHub:
    """Answers ``GET /repos/o/r/compare/<base>...main`` with ``self.answer``: (status, headers, body). Notes each
    request's path and headers in ``self.requests``."""

    def __init__(self):
        self.answer = (200, {}, comparison(OLD, 0))
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.requests.append({"path": self.path, "headers": dict(self.headers)})
                status, headers, body = fake.answer
                data = json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Type": "application/json", **headers}.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/repos/mikegrudic/mikes-app"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def fake_uv(path: Path, dist: Path, commit: str = NEW, code: int = 0) -> Path:
    """A uv stand-in: notes its arguments in ``<path>.args``, prints a few lines, and on success moves the fake
    install in ``dist`` to ``commit``; otherwise exits with ``code``."""
    path.write_text(f"""#!{sys.executable}
import json, sys
from pathlib import Path
Path({str(path) + ".args"!r}).write_text(json.dumps(sys.argv[1:]))
print("Updating https://github.com/mikegrudic/mikes-app (main)", flush=True)
if {code}:
    print("error: Failed to fetch: network unreachable", file=sys.stderr, flush=True)
    sys.exit({code})
d = Path({str(dist)!r})
info = json.loads((d / "direct_url.json").read_text())
info["vcs_info"]["commit_id"] = {commit!r}
(d / "direct_url.json").write_text(json.dumps(info))
print("Updated mikes-app v0.1.0 -> v0.1.0", flush=True)
""")
    path.chmod(0o755)
    return path


def git_repo(path: Path) -> str:
    """A git repository with one commit on main; returns the commit."""
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_AUTHOR_DATE": "2026-11-30T09:00:00+00:00",
           "GIT_COMMITTER_DATE": "2026-11-30T09:00:00+00:00", "HOME": str(path.parent)}  # fmt: skip

    def git(*args):
        return subprocess.run(["git", *args], cwd=path, env=env, check=True, capture_output=True, text=True).stdout

    path.mkdir(parents=True)
    git("init", "-q", "-b", "main")
    (path / "README").write_text("x\n")
    git("add", "README")
    git("commit", "-q", "-m", "first")
    return git("rev-parse", "HEAD").strip()


def stop_restarted(log: Path, timeout: float = 15.0) -> None:
    """Stop the server a restart started, which is no child of the test: the helper writes its process id to the
    restart log as it becomes the server. Waits for that line while the log exists."""
    deadline = time.monotonic() + timeout
    while log.exists():
        if m := re.search(r"restarting as process (\d+): ", log.read_text()):
            try:
                os.kill(int(m.group(1)), signal.SIGTERM)
            except ProcessLookupError:
                pass
            return
        if time.monotonic() > deadline:
            return
        time.sleep(0.1)
