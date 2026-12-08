"""What is installed, and what GitHub has since: the About dialog's version, update check and update.

The environment can point each outside party elsewhere (tests do): ``MIKES_APP_DIST_INFO`` (the dist-info folder to
describe instead of the installed one), ``MIKES_APP_UPDATES_URL`` (the repository's GitHub API address),
``MIKES_APP_UPDATES_GIT`` (the repository for ``git ls-remote``) and ``MIKES_APP_UV`` (the uv program).
"""

import json
import os
import shutil
import subprocess
import time
from importlib import invalidate_caches, metadata
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, url2pathname, urlopen

REPO_API = "https://api.github.com/repos/mikegrudic/mikes-app"
REPO_GIT = "https://github.com/mikegrudic/mikes-app"
BRANCH = "main"
TIMEOUT_S = 10
MAX_LISTED = 20

UV_TOOL, EDITABLE, OTHER = "uv_tool", "editable", "other"


class CheckFailed(Exception):
    """Neither GitHub's API nor git could say where main is."""


def _distribution():
    if p := os.environ.get("MIKES_APP_DIST_INFO"):
        return metadata.PathDistribution(Path(p))
    invalidate_caches()  # an update may have replaced the dist-info since the last look
    return metadata.distribution("mikes-app")


def _git_head(checkout: Path) -> tuple[str | None, str | None]:
    """A checkout's HEAD commit and its date, or Nones."""
    try:
        out = subprocess.run(["git", "-C", str(checkout), "log", "-1", "--format=%H%n%cI"], check=False, capture_output=True,
                             text=True, timeout=5, stdin=subprocess.DEVNULL)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None, None
    lines = out.stdout.split()
    return (lines[0], lines[1]) if out.returncode == 0 and len(lines) == 2 else (None, None)


def install_info(dist=None) -> dict:
    """How this copy of the app is installed: ``version``, ``kind`` (``uv_tool``: ``uv tool install`` from git or
    elsewhere; ``editable``: a development checkout; ``other``), ``commit`` and its ``date`` where known, and
    ``source``, the address or folder it came from."""
    try:
        dist = dist or _distribution()
    except metadata.PackageNotFoundError:  # a source tree that was never installed
        return {"version": None, "kind": OTHER, "commit": None, "date": None, "source": None}
    try:
        direct = json.loads(dist.read_text("direct_url.json") or "null")
    except ValueError:
        direct = None
    direct = direct if isinstance(direct, dict) else {}
    info = {"version": dist.version, "kind": OTHER, "commit": None, "date": None, "source": direct.get("url")}
    if (direct.get("dir_info") or {}).get("editable") and str(direct.get("url", "")).startswith("file:"):
        checkout = Path(url2pathname(urlparse(direct["url"]).path))
        info.update(kind=EDITABLE, source=str(checkout))
        info["commit"], info["date"] = _git_head(checkout)
        return info
    vcs = direct.get("vcs_info") or {}
    if vcs.get("vcs") == "git" and isinstance(vcs.get("commit_id"), str):
        info["commit"] = vcs["commit_id"]
    # a uv tool's environment has uv's receipt at its top: <env>/lib/pythonX.Y/site-packages, or <env>/Lib/...
    site = Path(dist.locate_file(""))
    if any((p / "uv-receipt.toml").is_file() for p in [site, *site.parents][:4]):
        info["kind"] = UV_TOOL
    return info


# Where uv's installer, Homebrew (Apple silicon, Intel) and cargo put uv. An app started from the Dock or Spotlight
# gets a PATH with none of these.
UV_PLACES = ("~/.local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv", "~/.cargo/bin/uv")


def find_uv() -> str | None:
    """The uv program: ``MIKES_APP_UV``, else on PATH, else the first of UV_PLACES that is there."""
    if p := os.environ.get("MIKES_APP_UV"):
        return p
    if p := shutil.which("uv"):
        return p
    return next((str(q) for q in (Path(s).expanduser() for s in UV_PLACES) if os.access(q, os.X_OK)), None)


# ---- the check -----------------------------------------------------------------------------------------------


def _user_agent(version: str) -> str:
    return f"mikes-app/{version} (update check)"


def _compare(commit: str, version: str) -> dict:
    """GitHub's comparison of ``commit`` with main. Raises HTTPError, URLError, OSError or ValueError."""
    from mikes_app.server.routes_geocode import ssl_context

    base = os.environ.get("MIKES_APP_UPDATES_URL", REPO_API).rstrip("/")
    url = f"{base}/compare/{quote(commit)}...{BRANCH}"
    req = Request(url, headers={"User-Agent": _user_agent(version), "Accept": "application/vnd.github+json"})
    ctx = ssl_context() if url.startswith("https:") else None
    with urlopen(req, timeout=TIMEOUT_S, context=ctx) as r:
        data = json.load(r)
    if not isinstance(data, dict) or not isinstance(data.get("commits"), list):
        raise ValueError("GitHub's answer was not a comparison")
    return data


def _api_problem(e: Exception, commit: str) -> str:
    if isinstance(e, HTTPError):
        if e.code in (403, 429) and e.headers.get("X-RateLimit-Remaining") == "0":
            reset = e.headers.get("X-RateLimit-Reset", "")
            until = f" until {time.strftime('%H:%M', time.localtime(int(reset)))}" if reset.isdigit() else ""
            return f"GitHub's limit on requests from this address is used up{until}"
        if e.code == 404:
            return f"GitHub does not know commit {commit[:7]}"
        return f"GitHub answered HTTP {e.code}"
    if isinstance(e, URLError):
        return f"GitHub could not be reached ({e.reason})"
    return f"GitHub's answer could not be read ({e})"


def _ls_remote() -> str:
    """main's commit, from git. Raises CheckFailed."""
    url = os.environ.get("MIKES_APP_UPDATES_GIT", REPO_GIT)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # fail rather than ask for a password
    try:
        out = subprocess.run(["git", "ls-remote", url, f"refs/heads/{BRANCH}"], check=False, capture_output=True,
                             text=True, timeout=TIMEOUT_S + 5, env=env, stdin=subprocess.DEVNULL)  # fmt: skip
    except FileNotFoundError:
        raise CheckFailed("git is not installed") from None
    except (OSError, subprocess.SubprocessError) as e:
        raise CheckFailed(f"git ls-remote failed ({e})") from None
    words = out.stdout.split()
    if out.returncode != 0 or not words:
        why = (out.stderr.strip().splitlines() or [f"exit code {out.returncode}"])[-1]
        raise CheckFailed(f"git ls-remote failed ({why})")
    return words[0]


def _commit_out(c: dict) -> dict:
    info = c.get("commit") or {}
    when = (info.get("committer") or info.get("author") or {}).get("date")
    return {"sha": c.get("sha"), "subject": (info.get("message") or "").split("\n", 1)[0], "date": when}


def check(commit: str, version: str) -> dict:
    """What main has that ``commit`` lacks: ``behind_by`` and up to MAX_LISTED ``commits``, newest first. When
    GitHub's API fails, git gives main's ``head`` alone, with the API's problem in ``note``. Raises CheckFailed."""
    try:
        data = _compare(commit, version)
    except (OSError, ValueError) as e:  # HTTPError and URLError are OSErrors
        problem = _api_problem(e, commit)
        try:
            head = _ls_remote()
        except CheckFailed as g:
            raise CheckFailed(f"{problem}; {g}") from None
        return {"head": head, "up_to_date": head == commit, "behind_by": None, "commits": [], "date": None,
                "note": f"{problem}, so the list of changes is missing."}  # fmt: skip
    commits = [_commit_out(c) for c in data["commits"] if isinstance(c, dict)]
    behind = int(data.get("ahead_by") or 0)  # main is ahead of the installed commit by this many
    base = _commit_out(data.get("base_commit") or {})
    return {"head": commits[-1]["sha"] if commits else commit, "up_to_date": behind == 0, "behind_by": behind,
            "commits": commits[::-1][:MAX_LISTED], "date": base["date"], "note": None}  # fmt: skip
