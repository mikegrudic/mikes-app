"""HTTP API on a temporary data root: meta, profiles, id validation, jobs, errors, static."""

import time

import pytest
from fastapi.testclient import TestClient

from mikes_app.server.app import create_app
from mikes_app.store.fs import InvalidId, check_id, check_name, new_id
from mikes_app.store.profiles import create_profile


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    create_profile(tmp_path, "Robin", pid="robin", units="metric")
    with TestClient(create_app(tmp_path)) as c:
        yield c
        for pid in ("me", "robin"):
            for job in c.get(f"/api/p/{pid}/jobs?active=1").json()["jobs"]:
                c.post(f"/api/p/{pid}/jobs/{job['id']}/kill")


def wait_job(client, pid, jid, statuses, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/p/{pid}/jobs/{jid}").json()
        if job["status"] in statuses:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {jid} never reached {statuses}")


def test_meta_and_profiles(client, tmp_path):
    meta = client.get("/api/meta").json()
    assert meta["version"] == "0.1.0" and meta["local_mode"] is True
    assert meta["profiles"] == [
        {"id": "robin", "name": "Robin", "units": "metric"},
        {"id": "me", "name": "Me", "units": "imperial"},
    ]
    p = client.post("/api/profiles", json={"name": "Casey K."}).json()
    assert p == {"id": "casey-k", "name": "Casey K.", "units": "imperial"}
    assert client.post("/api/profiles", json={"name": "Casey K."}).json()["id"] == "casey-k-2"
    assert client.post("/api/profiles", json={"name": "  "}).status_code == 400

    assert client.patch("/api/p/casey-k", json={"units": "metric"}).json()["units"] == "metric"
    assert client.patch("/api/p/casey-k", json={"name": "Mike V"}).json() == {
        "id": "casey-k",
        "name": "Mike V",
        "units": "metric",
    }
    r = client.patch("/api/p/casey-k", json={"units": "furlongs"})
    assert r.status_code == 422 and "units" in r.json()["error"]
    assert client.patch("/api/p/nobody", json={"name": "x"}).status_code == 404
    on_disk = (tmp_path / "profiles/casey-k/profile.json").read_text()
    assert '"Mike V"' in on_disk and '"created"' in on_disk


BAD_IDS = ["..", ".", "../etc", "a/b", "a\\b", "", "-x", "Me", "a b", "a.b", "x" * 65, "a\x00b", "/abs"]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_check_id_rejects(bad):
    with pytest.raises(InvalidId):
        check_id(bad)


@pytest.mark.parametrize("bad", ["..", "../x", "a/b", "", ".hidden", "a..b", "x" * 65])
def test_check_name_rejects(bad):
    with pytest.raises(InvalidId):
        check_name(bad)


def test_ids_sort_in_creation_order():
    ids = [new_id() for _ in range(1000)]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    for i in ids[:3]:
        check_id(i)


@pytest.mark.parametrize(
    "path",
    [
        "/api/p/%2e%2e/routes",
        "/api/p/..%2f..%2fetc/routes",
        "/api/p/Me/routes",
        "/api/p/me/routes/%2e%2e",
        "/api/p/me/routes/%2e%2e/gpx",
        "/api/p/me/jobs/%2e%2e",
        "/api/p/me/jobs/..%2f..%2fprofile.json/result",
        "/api/p/me/jobs/a.b/events",
    ],
)
def test_traversal_rejected_over_http(client, path):
    r = client.get(path)
    assert r.status_code in (400, 404)
    assert "error" in r.json()


def test_job_lifecycle_over_http(client):
    r = client.post("/api/p/me/jobs", json={"kind": "fake", "params": {"steps": 4, "interval": 0.05}})
    assert r.status_code == 202
    job = r.json()
    assert set(job) == {"id", "kind", "status", "created", "started", "finished", "error", "n_events", "progress"}
    jid = job["id"]
    assert job["kind"] == "fake" and job["status"] in ("queued", "running")
    assert client.get(f"/api/p/me/jobs/{jid}/result").status_code in (200, 404)

    job = wait_job(client, "me", jid, {"done"})
    assert job["n_events"] == 4 and job["progress"]["fraction"] == 1.0
    ev = client.get(f"/api/p/me/jobs/{jid}/events?after=2").json()
    assert [e["i"] for e in ev["events"]] == [2, 3] and ev["next"] == 4 and ev["status"] == "done"
    assert client.get(f"/api/p/me/jobs/{jid}/events?after=4").json()["events"] == []
    assert client.get(f"/api/p/me/jobs/{jid}/events?after=-1").status_code == 422
    assert client.get(f"/api/p/me/jobs/{jid}/result").json() == {"steps_done": 4}
    assert [j["id"] for j in client.get("/api/p/me/jobs").json()["jobs"]] == [jid]
    assert client.get("/api/p/me/jobs?active=1").json()["jobs"] == []


def test_job_stop_kill_and_failure_over_http(client):
    jid = client.post("/api/p/me/jobs", json={"kind": "fake", "params": {"steps": 500, "interval": 0.05}}).json()["id"]
    queued = client.post("/api/p/me/jobs", json={"kind": "fake", "params": {"steps": 1}}).json()["id"]
    assert client.get(f"/api/p/me/jobs/{queued}").json()["status"] == "queued"
    assert [j["id"] for j in client.get("/api/p/me/jobs?active=1").json()["jobs"]] == [queued, jid]
    assert client.get(f"/api/p/me/jobs/{queued}/result").json() == {"error": f"job {queued!r} has no result"}

    while client.get(f"/api/p/me/jobs/{jid}").json()["n_events"] < 2:
        time.sleep(0.05)
    assert client.post(f"/api/p/me/jobs/{jid}/stop").json()["status"] == "running"
    wait_job(client, "me", jid, {"stopped"})
    assert client.get(f"/api/p/me/jobs/{jid}/result").json()["steps_done"] >= 2
    wait_job(client, "me", queued, {"done"})

    jid = client.post("/api/p/me/jobs", json={"kind": "fake", "params": {"steps": 500, "interval": 0.05}}).json()["id"]
    wait_job(client, "me", jid, {"running"})
    assert client.post(f"/api/p/me/jobs/{jid}/kill").json()["status"] == "killed"

    jid = client.post("/api/p/me/jobs", json={"kind": "fake", "params": {"fail_at": 0}}).json()["id"]
    job = wait_job(client, "me", jid, {"failed"})
    assert job["error"] == "RuntimeError: fake failure at step 0"

    r = client.post("/api/p/me/jobs", json={"kind": "nope"})
    assert r.status_code == 400 and r.json() == {"error": "unknown job kind 'nope'"}


def test_job_invisible_from_other_profile(client):
    jid = client.post("/api/p/me/jobs", json={"kind": "fake", "params": {"steps": 1}}).json()["id"]
    assert client.get(f"/api/p/robin/jobs/{jid}").status_code == 404
    assert client.get(f"/api/p/robin/jobs/{jid}/events").status_code == 404
    assert client.post(f"/api/p/robin/jobs/{jid}/kill").status_code == 404
    assert client.get("/api/p/robin/jobs").json() == {"jobs": []}
    wait_job(client, "me", jid, {"done"})


def test_uniform_errors(client):
    assert client.get("/api/nothing").json() == {"error": "Not Found"}
    r = client.post("/api/profiles", json={})
    assert r.status_code == 422 and r.json()["error"].startswith("body.name")
    assert client.get("/api/p/nobody/jobs").json() == {"error": "no profile 'nobody'"}


def test_page_and_every_file_it_links_are_served(client):
    import re

    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    links = [u for u in re.findall(r'(?:href|src)="([^"]+)"', r.text) if not u.startswith(("data:", "http", "#"))]
    assert links
    for url in links:
        assert client.get("/" + url.lstrip("/")).status_code == 200, url
    # Module workers are refused unless served as JavaScript.
    assert "javascript" in client.get("/vendor/maplibre-gl/maplibre-gl.mjs").headers["content-type"]
    assert client.get("/does-not-exist.js").status_code == 404
