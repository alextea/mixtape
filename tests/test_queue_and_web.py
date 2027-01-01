import feedparser
from fastapi.testclient import TestClient

from mixtape.db import Share
from mixtape.web.app import create_app


def add(db, url, ts, queue=True, playlist="mixes", user="DJ A"):
    item, _, _ = db.add_item(
        playlist_slug=playlist,
        canonical_url=url,
        source="youtube" if "youtube" in url else "soundcloud",
        share=Share(user_id="U1", user_name=user, channel_id="C1", message_ts=str(ts), posted_at=ts),
        metadata={"title": f"Mix {ts}", "uploader": "Artist", "duration": 3725, "thumbnail": "https://img/x.jpg"},
        queue_download=queue,
    )
    return item


# -- download queue ---------------------------------------------------------


def test_claim_oldest_first_and_only_once(db):
    add(db, "https://soundcloud.com/a/new", 200.0)
    old = add(db, "https://soundcloud.com/a/old", 100.0)
    add(db, "https://soundcloud.com/a/none", 50.0, queue=False)
    first = db.claim_download("w1", 600, now=1000)
    assert first["id"] == old["id"]
    second = db.claim_download("w2", 600, now=1000)
    assert second["id"] != old["id"]
    assert db.claim_download("w3", 600, now=1000) is None


def test_expired_lease_is_requeued(db):
    item = add(db, "https://soundcloud.com/a/b", 100.0)
    assert db.claim_download("w1", 600, now=1000)["id"] == item["id"]
    assert db.claim_download("w2", 600, now=1500) is None  # lease still valid
    again = db.claim_download("w2", 600, now=1601)
    assert again["id"] == item["id"] and again["claimed_by"] == "w2" and again["attempts"] == 2


def test_failure_backs_off_then_gives_up(db):
    item = add(db, "https://soundcloud.com/a/b", 100.0)
    db.claim_download("w", 600, now=1000)
    after = db.complete_download(item["id"], success=False, error="boom", max_attempts=2, now=1000)
    assert after["download_status"] == "pending" and after["next_attempt_at"] == 1000 + 120
    assert db.claim_download("w", 600, now=1100) is None  # backing off
    db.claim_download("w", 600, now=1121)
    after = db.complete_download(item["id"], success=False, error="boom", max_attempts=2, now=1121)
    assert after["download_status"] == "failed" and after["error"] == "boom"
    assert db.requeue_downloads(("failed",)) == 1


def test_success_marks_done(db):
    item = add(db, "https://soundcloud.com/a/b", 100.0)
    db.claim_download("w", 600)
    done = db.complete_download(item["id"], success=True, file_path="/mixes/a.m4a")
    assert done["download_status"] == "done" and done["file_path"] == "/mixes/a.m4a"


# -- web ----------------------------------------------------------------------


def test_worker_api_requires_token_and_round_trips(cfg, db):
    cfg.download.enabled = True
    item = add(db, "https://soundcloud.com/a/b", 100.0)
    client = TestClient(create_app(cfg, db))
    assert client.post("/api/worker/claim", json={}).status_code == 401
    auth = {"Authorization": "Bearer secret-token"}
    resp = client.post("/api/worker/claim", json={"worker_id": "nas"}, headers=auth)
    assert resp.status_code == 200 and resp.json()["id"] == item["id"]
    assert resp.json()["playlist_name"] == "Mixes"
    assert client.post("/api/worker/claim", json={}, headers=auth).status_code == 204
    r = client.post(f"/api/worker/items/{item['id']}/result", json={"success": True, "file_path": "/m/x.m4a"}, headers=auth)
    assert r.json()["download_status"] == "done"
    page = client.get("/p/mixes").text
    assert "in library" in page


def test_pages_feed_and_m3u(cfg, db):
    add(db, "https://www.youtube.com/watch?v=abcdefghijk", 1_700_000_000.0)
    add(db, "https://soundcloud.com/a/b", 1_700_000_100.0, user="DJ <B>")
    client = TestClient(create_app(cfg, db))

    index = client.get("/")
    assert index.status_code == 200 and "2 mixes" in index.text

    page = client.get("/p/mixes")
    assert page.status_code == 200
    assert "youtube-nocookie.com/embed/abcdefghijk" in page.text
    assert "w.soundcloud.com/player" in page.text
    assert "DJ &lt;B&gt;" in page.text  # escaped
    assert "1:02:05" in page.text

    filtered = client.get("/p/mixes?source=soundcloud").text
    assert "abcdefghijk" not in filtered

    feed = client.get("/p/mixes/feed.xml")
    assert feed.headers["content-type"].startswith("application/rss+xml")
    parsed = feedparser.parse(feed.content)
    assert not parsed.bozo, parsed.bozo_exception
    assert len(parsed.entries) == 2
    assert parsed.entries[0].link == "https://soundcloud.com/a/b"
    assert parsed.entries[0].title == "Artist – Mix 1700000100.0"

    m3u = client.get("/p/mixes.m3u").text
    assert m3u.startswith("#EXTM3U\n#EXTINF:3725,") and "https://soundcloud.com/a/b" in m3u

    assert client.get("/p/nope").status_code == 404
    assert client.get("/api/p/mixes/items").json()[0]["shares"][0]["user_name"] == "DJ <B>"


def test_auth(cfg, db):
    cfg.web.username, cfg.web.password, cfg.web.access_key = "u", "p", "k3y"
    client = TestClient(create_app(cfg, db))
    assert client.get("/p/mixes").status_code == 401
    assert client.get("/p/mixes", auth=("u", "wrong")).status_code == 401
    assert client.get("/p/mixes", auth=("u", "p")).status_code == 200
    resp = client.get("/p/mixes/feed.xml?key=k3y")
    assert resp.status_code == 200 and b"feed.xml?key=k3y" in resp.content
    assert client.get("/healthz").status_code == 200


def test_already_archived_keeps_file_path(db):
    item = add(db, "https://soundcloud.com/a/b", 100.0)
    db.claim_download("w", 600)
    db.complete_download(item["id"], success=True, file_path="/mixes/a.m4a")
    db.requeue_downloads(("done",))
    db.claim_download("w", 600)
    assert db.complete_download(item["id"], success=True, file_path=None)["file_path"] == "/mixes/a.m4a"
