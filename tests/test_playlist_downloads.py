"""Per-playlist download settings: which items are queued, claimed and requeued."""

import pytest

from mixtape.cli import main
from mixtape.config import Config
from mixtape.db import Database, Share
from mixtape.ingest import Ingestor


def make_cfg(enabled, overrides, db_path=":memory:"):
    return Config.model_validate({
        "database": db_path,
        "download": {"enabled": enabled},
        "playlists": [
            {"slug": slug, "name": slug, "channels": [f"C{i}"], **({"download": d} if d is not None else {})}
            for i, (slug, d) in enumerate(overrides.items())
        ],
    })


@pytest.mark.parametrize(
    "enabled, overrides, expected",
    [
        (False, {"a": None, "b": None}, []),
        (True, {"a": None, "b": None}, ["a", "b"]),
        (True, {"a": None, "b": False}, ["a"]),
        (False, {"a": True, "b": None}, ["a"]),
    ],
)
def test_download_playlists(enabled, overrides, expected):
    cfg = make_cfg(enabled, overrides)
    assert cfg.download_playlists == expected
    assert cfg.downloads_enabled("missing") is False


def test_ingest_queues_only_playlists_that_download():
    cfg = make_cfg(True, {"mixes": None, "releases": False})
    db = Database(":memory:")
    ing = Ingestor(cfg, db, None, lambda url, source: {"title": "T"})
    for channel in ("C0", "C1"):
        ing.handle_message(channel, {"ts": "1.1", "user": "U", "text": "<https://youtu.be/abcdefghijk>"})
    assert db.list_items("mixes")[0]["download_status"] == "pending"
    assert db.list_items("releases")[0]["download_status"] == "none"


def add(db, slug, url, queued=True):
    db.add_item(playlist_slug=slug, canonical_url=url, source="soundcloud", queue_download=queued,
                share=Share(user_id="U", user_name="U", channel_id="C", message_ts="1", posted_at=1.0))


def test_claim_skips_playlists_switched_off_after_queueing():
    db = Database(":memory:")
    add(db, "releases", "https://soundcloud.com/a/queued-before")
    add(db, "mixes", "https://soundcloud.com/a/mix")
    claimed = db.claim_download("w", 600, playlist_slugs=["mixes"])
    assert claimed["playlist_slug"] == "mixes"
    assert db.claim_download("w", 600, playlist_slugs=["mixes"]) is None
    assert db.claim_download("w", 600, playlist_slugs=[]) is None


def test_worker_api_respects_playlist_setting(tmp_path):
    from fastapi.testclient import TestClient

    from mixtape.web.app import create_app

    cfg = make_cfg(True, {"mixes": False})
    cfg.worker.token = "t"
    db = Database(":memory:")
    add(db, "mixes", "https://soundcloud.com/a/mix")
    client = TestClient(create_app(cfg, db))
    assert client.post("/api/worker/claim", json={}, headers={"Authorization": "Bearer t"}).status_code == 204


def test_requeue_cli_only_touches_playlists_that_download(tmp_path, capsys):
    db_path = str(tmp_path / "m.db")
    config = tmp_path / "config.yaml"
    config.write_text(
        f"database: {db_path}\ndownload: {{enabled: true}}\nplaylists:\n"
        "  - {slug: mixes, name: Mixes, channels: [C0]}\n"
        "  - {slug: releases, name: Releases, channels: [C1], download: false}\n"
    )
    db = Database(db_path)
    add(db, "mixes", "https://soundcloud.com/a/mix", queued=False)
    add(db, "releases", "https://soundcloud.com/a/release", queued=False)
    db.close()

    assert main(["-c", str(config), "requeue"]) == 0
    assert "queued 1 item(s) for download from mixes" in capsys.readouterr().out
    assert main(["-c", str(config), "requeue", "--playlist", "releases"]) == 1
    assert "downloads are off for 'releases'" in capsys.readouterr().err

    db = Database(db_path)
    assert db.list_items("mixes")[0]["download_status"] == "pending"
    assert db.list_items("releases")[0]["download_status"] == "none"
