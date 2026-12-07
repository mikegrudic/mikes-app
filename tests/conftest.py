"""Every test but the network ones gets a map cache of its own: none reads or writes vertmaxxer's real cache, and
the app's Overpass requests go to a port that refuses them at once."""

import sys

import pytest

REFUSED = "http://127.0.0.1:9/api/interpreter"  # the discard port: nothing listens there


@pytest.fixture(autouse=True)
def private_map_cache(request, tmp_path_factory, monkeypatch):
    if request.node.get_closest_marker("network"):
        return None
    d = tmp_path_factory.mktemp("vertmaxxer-cache")
    monkeypatch.setenv("VERTMAXXER_CACHE", str(d))
    monkeypatch.setenv("MIKES_APP_OVERPASS", REFUSED)
    core = sys.modules.get("vertmaxxer.core")
    if core is not None:
        monkeypatch.setattr(core, "CACHE_DIR", d)
    return d
