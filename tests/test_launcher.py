"""The macOS launcher bundle: its script runs this Python on its own architecture, and the bundle is complete."""

import os
import plistlib
import subprocess
import sys

import pytest

from mikes_app import cli, launcher


def test_script_runs_this_python_natively_with_the_options_given():
    s = launcher.script(["--data", "/a b/data"], python="/x/bin/python", machine="arm64")
    assert s.startswith("#!/bin/sh\n")
    assert "exec /usr/bin/arch -arm64 /x/bin/python -m mikes_app.cli --data '/a b/data' " in s
    assert s.rstrip().endswith('>"$HOME/Library/Logs/mikes-app.log" 2>&1')


def test_script_is_valid_shell():
    s = launcher.script(["--data", "it's here"], python="/x/bin/python", machine="arm64")
    subprocess.run(["/bin/sh", "-n"], input=s, text=True, check=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_install_writes_a_complete_bundle_and_replaces_an_old_one(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher.subprocess, "run", _no_mdimport(launcher.subprocess.run))
    app = launcher.install(["--port", "9000"], dest=tmp_path)
    assert app == tmp_path / "Mike's App.app"
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == launcher.EXECUTABLE and info["CFBundleName"] == "Mike's App"
    exe = app / "Contents" / "MacOS" / launcher.EXECUTABLE
    assert os.access(exe, os.X_OK) and sys.executable in exe.read_text() and "--port 9000" in exe.read_text()
    assert (app / "Contents" / "Resources" / "icon.icns").read_bytes()[:4] == b"icns"

    (app / "Contents" / "stale").write_text("")
    launcher.install([], dest=tmp_path)
    assert not (app / "Contents" / "stale").exists()
    assert "--port" not in exe.read_text()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Mike's App.app"]


def test_cli_passes_on_only_the_options_given(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(launcher, "install", lambda args: seen.append(args) or tmp_path)
    cli.main(["install-launcher"])
    cli.main(["install-launcher", "--data", "/d", "--port", "9000"])
    assert seen == [[], ["--port", "9000", "--data", "/d"]]


def _no_mdimport(run):
    return lambda cmd, *a, **k: None if cmd[0] == "mdimport" else run(cmd, *a, **k)
