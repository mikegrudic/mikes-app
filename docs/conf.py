"""Sphinx configuration for Mike's App's documentation (MyST Markdown, the app's own look).

Build: pip install -r docs/requirements.txt, then sphinx-build -W docs docs/_build/html
"""

import os
import shutil
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
VENDOR = REPO / "src" / "mikes_app" / "static" / "vendor"  # the app's own copies, licences included

project = "Mike's App"
release = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]

extensions = ["myst_parser"]
myst_enable_extensions = ["dollarmath", "deflist"]
myst_heading_anchors = 3
exclude_patterns = ["_build", "_themes"]

html_theme = "win95"
html_theme_path = ["_themes"]
html_title = "Mike's App Help"
html_short_title = "Mike's App Help"
html_copy_source = False
html_show_sourcelink = False
html_baseurl = os.environ.get("READTHEDOCS_CANONICAL_URL", "")
# Math is typeset by the app's KaTeX (see _themes/win95/static/katex-render.js), not MathJax from a CDN.
mathjax_path = "katex-render.js"


def copy_vendor(app, exc):
    """98.css (with its pixel font) and KaTeX, from the app's vendor folder into the site's _static/vendor."""
    if exc is None and app.builder.format == "html":
        for name in ("98css", "katex"):
            shutil.copytree(VENDOR / name, Path(app.outdir) / "_static" / "vendor" / name, dirs_exist_ok=True)


def setup(app):
    app.connect("build-finished", copy_vendor)
