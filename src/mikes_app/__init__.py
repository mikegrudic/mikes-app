import os
import sys

# A PYTHONPATH that names another Python's site-packages (some shell setups export one) puts that Python's compiled
# packages ahead of this environment's own, and numpy then fails to import. In a virtual environment, such as the one
# `uv tool install` makes, drop those entries; this runs before the app or a job worker imports anything heavy.
if sys.prefix != sys.base_prefix and os.environ.get("PYTHONPATH"):
    _foreign = {
        os.path.abspath(p)
        for p in os.environ["PYTHONPATH"].split(os.pathsep)
        if os.path.basename(os.path.normpath(p)) in ("site-packages", "dist-packages")
    }
    sys.path[:] = [p for p in sys.path if os.path.abspath(p) not in _foreign]
