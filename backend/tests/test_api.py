"""API and job-queue behaviour, with NASA and the renderer faked out."""

import time
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from epic_earth.api import create_app
from epic_earth.config import Settings
from epic_earth.renderer import NotEnoughImages, RenderOutput

DAY = date(2024, 6, 1)
SPARSE_DAY = date(2024, 6, 2)


class FakeClient:
    def available_dates(self):
        return [SPARSE_DAY, DAY]


def fake_render(day, client, settings, workdir, progress):
    if day == SPARSE_DAY:
        raise NotEnoughImages("only 1 photo")
    progress("rendering", 0.5)
    paths = []
    for name in ("full.mp4", "web.mp4", "preview.gif"):
        p = Path(workdir) / name
        p.write_bytes(b"x" * 10)
        paths.append(p)
    t = datetime(2024, 6, 1, 0, 41, tzinfo=timezone.utc)
    return RenderOutput(*paths, image_count=22, first_image_at=t, last_image_at=t)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    settings = Settings()
    settings.public_base_url = "http://api.test"
    app = create_app(settings, client=FakeClient(), worker_render_fn=fake_render)
    with TestClient(app) as c:
        yield c


def wait_for(c, day, statuses=("done", "failed"), timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = c.get(f"/api/days/{day}").json()
        if body["status"] in statuses:
            return body
        time.sleep(0.05)
    raise AssertionError(f"timed out; last status {body['status']}")


def test_dates(client):
    body = client.get("/api/dates").json()
    assert body["latest"] == "2024-06-02" and body["earliest"] == "2024-06-01"


def test_unknown_date_is_404(client):
    assert client.get("/api/days/2010-01-01").status_code == 404
    assert client.post("/api/days/2010-01-01/render").status_code == 404


def test_bad_date_is_422(client):
    assert client.get("/api/days/not-a-date").status_code == 422


def test_render_then_cached(client):
    assert client.get(f"/api/days/{DAY}").json()["status"] == "not_started"
    first = client.post(f"/api/days/{DAY}/render").json()
    assert first["status"] in ("queued", "downloading", "rendering", "done")
    body = wait_for(client, DAY)
    assert body["status"] == "done" and body["image_count"] == 22
    assert body["web_video"]["url"].startswith("http://api.test/media/")
    assert body["gif"]["url"].endswith(f"epic-earth-{DAY}.gif")
    # The file is served.
    path = body["video"]["url"].removeprefix("http://api.test")
    assert client.get(path).content == b"x" * 10
    # Asking again does not re-render.
    again = client.post(f"/api/days/{DAY}/render").json()
    assert again["status"] == "done"


def test_day_without_enough_photos_fails_cleanly(client):
    client.post(f"/api/days/{SPARSE_DAY}/render")
    body = wait_for(client, SPARSE_DAY)
    assert body["status"] == "failed" and "only 1 photo" in body["error"]


def test_stale_jobs_are_requeued(tmp_path):
    from datetime import timedelta
    from epic_earth import db

    d = db.Database(f"sqlite:///{tmp_path / 'q.db'}")
    row, _ = d.enqueue(DAY, "k")
    claimed = d.claim_next()
    assert claimed.id == row.id and claimed.status == db.DOWNLOADING
    assert d.claim_next() is None  # nothing else queued
    assert d.requeue_stale() == 0  # still fresh
    assert d.requeue_stale(older_than=timedelta(seconds=-1)) == 1
    assert d.get(DAY, "k").status == db.QUEUED


def test_nasa_relay_only_passes_allowed_paths(tmp_path, monkeypatch):
    import httpx

    seen = []

    def nasa(request):
        seen.append(request.url.path)
        return httpx.Response(200, content=b"\xff\xd8jpeg", headers={"content-type": "image/jpeg"})

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = create_app(Settings(), client=FakeClient(), worker_render_fn=fake_render,
                     relay_transport=httpx.MockTransport(nasa))
    with TestClient(app) as c:
        ok = c.get("/nasa/archive/natural/2024/06/01/jpg/epic_1b_20240601004554.jpg")
        assert ok.status_code == 200 and ok.content == b"\xff\xd8jpeg"
        assert ok.headers["content-type"] == "image/jpeg"
        assert "max-age=31536000" in ok.headers["cache-control"]
        assert c.get("/nasa/api/natural/date/2024-06-01").status_code == 200
        for bad in ("/nasa/api/enhanced/all", "/nasa/archive/natural/2024/06/01/jpg/../../x",
                    "/nasa/about", "/nasa/archive/natural/2024/06/01/jpg/evil.jpg"):
            assert c.get(bad).status_code == 404, bad
    assert seen == ["/archive/natural/2024/06/01/jpg/epic_1b_20240601004554.jpg",
                    "/api/natural/date/2024-06-01"]
