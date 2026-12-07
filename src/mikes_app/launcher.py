"""A macOS application bundle that opens the window, so the app starts from Spotlight, Launchpad or the Dock.

The bundle holds only a shell script, an icon and Info.plist. The script runs this installation's Python, so an
upgrade in place needs no new bundle. The window keeps that Python's bundle identifier, and with it the web-view
store that holds the page's preferences (see desktop.STORE_ID).
"""

import platform
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from mikes_app.desktop import ICON, TITLE

BUNDLE_ID = "io.github.mikegrudic.mikes-app.launcher"
EXECUTABLE = "mikes-app"
LOG = "~/Library/Logs/mikes-app.log"


def bundle_path(dest: Path | None = None) -> Path:
    return Path(dest or Path.home() / "Applications") / f"{TITLE}.app"


def script(args: list[str], python: str | None = None, machine: str | None = None) -> str:
    """The bundle's executable. A script in a bundle with no native code may start under Rosetta on Apple silicon,
    where an arm64 install cannot load numpy, so it names the architecture."""
    python = python or sys.executable
    machine = machine or platform.machine()
    cmd = shlex.join(["/usr/bin/arch", f"-{machine}", python, "-m", "mikes_app.cli", *args])
    return f'#!/bin/sh\n# Opens Mike\'s App in its window; output goes to {LOG}\nexec {cmd} >"$HOME/{LOG[2:]}" 2>&1\n'


def info_plist(machine: str | None = None) -> dict:
    return {
        "CFBundleName": TITLE,
        "CFBundleDisplayName": TITLE,
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": EXECUTABLE,
        "CFBundleIconFile": "icon",
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": "1",
        "NSHighResolutionCapable": True,
        "LSArchitecturePriority": [machine or platform.machine()],
    }


def make_icns(png: Path, out: Path) -> None:
    """``out`` from a square PNG, with macOS's own sips and iconutil."""
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "icon.iconset"
        iconset.mkdir()
        for s in (16, 32, 128, 256, 512):
            for scale, suffix in ((1, ""), (2, "@2x")):
                px = s * scale
                name = iconset / f"icon_{s}x{s}{suffix}.png"
                subprocess.run(["sips", "-z", str(px), str(px), str(png), "--out", str(name)],
                               check=True, capture_output=True)  # fmt: skip
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True, capture_output=True)


def install(args: list[str] = (), dest: Path | None = None) -> Path:
    """Write the bundle (replacing an earlier one) and return its path. ``args`` go to ``mikes-app``."""
    if sys.platform != "darwin":
        raise SystemExit("install-launcher is for macOS only")
    app = bundle_path(dest)
    tmp = app.with_name(app.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "Contents" / "MacOS").mkdir(parents=True)
    (tmp / "Contents" / "Resources").mkdir()
    exe = tmp / "Contents" / "MacOS" / EXECUTABLE
    exe.write_text(script(list(args)))
    exe.chmod(0o755)
    (tmp / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info_plist()))
    make_icns(ICON, tmp / "Contents" / "Resources" / "icon.icns")
    shutil.rmtree(app, ignore_errors=True)
    tmp.rename(app)
    subprocess.run(["mdimport", str(app)], check=False, capture_output=True)  # list it in Spotlight now
    return app
