"""Spotify, Apple Music, Tidal and Deezer links: collected and playable, never downloaded."""
import pytest
from fastapi.testclient import TestClient

from mixtape.config import Config
from mixtape.db import Share
from mixtape.ingest import Ingestor
from mixtape.links import detect_source, is_single_item, normalize_url, streaming_kind
from mixtape.metadata import parse_page_metadata
from mixtape.web.app import create_app, embed_url, listen_elsewhere_url

from test_ingest import fake_meta, msg


@pytest.mark.parametrize("raw, canonical", [
    ("https://open.spotify.com/intl-de/track/0DiWol3AO6WpXZgp0goxAV?si=abc", "https://open.spotify.com/track/0DiWol3AO6WpXZgp0goxAV"),
    ("https://open.spotify.com/album/2noRn2Aes5aoNVsU6iWThc?si=x&nd=1", "https://open.spotify.com/album/2noRn2Aes5aoNVsU6iWThc"),
    ("https://music.apple.com/gb/album/discovery/697194953", "https://music.apple.com/album/697194953"),
    ("https://music.apple.com/us/album/discovery/697194953?uo=4", "https://music.apple.com/album/697194953"),
    ("https://music.apple.com/gb/album/one-more-time/697194953?i=697195462", "https://music.apple.com/song/697195462"),
    ("https://tidal.com/album/discovery/1550545", "https://tidal.com/browse/album/1550545"),
    ("https://listen.tidal.com/track/1550547/u", "https://tidal.com/browse/track/1550547"),
    ("https://tidal.com/browse/playlist/abd35446-6a67-4f2b-9f92-0636742c63cb", "https://tidal.com/browse/playlist/abd35446-6a67-4f2b-9f92-0636742c63cb"),
    ("https://www.deezer.com/en/track/3135556", "https://www.deezer.com/track/3135556"),
])
def test_streaming_links_are_cleaned_so_duplicates_match(raw, canonical):
    assert normalize_url(raw) == canonical
    assert is_single_item(canonical, detect_source(canonical))


@pytest.mark.parametrize("url", [
    "https://open.spotify.com/artist/4tZwfgrHOc3mvqYlEYSvVi",
    "https://music.apple.com/gb/artist/daft-punk/5468295",
    "https://tidal.com/artist/8847",
    "https://www.deezer.com/artist/27",
])
def test_artist_pages_are_not_items(url):
    canonical = normalize_url(url)
    assert not is_single_item(canonical, detect_source(canonical))


@pytest.mark.parametrize("url, html, expected", [
    ("https://open.spotify.com/track/x",
     '<meta property="og:title" content="One More Time"/><meta property="og:description" content="Daft Punk · Discovery · Song · 2001"/>'
     '<meta name="music:duration" content="320"/>', ("One More Time", "Daft Punk", 320)),
    ("https://open.spotify.com/album/x",
     '<meta property="og:title" content="Listen to Discovery - Album by Daft Punk | Spotify"/>', ("Discovery", "Daft Punk", None)),
    ("https://music.apple.com/us/song/one-more-time/1",
     '<meta property="og:title" content="One More Time by Daft Punk on Apple\u00a0Music"><meta property="music:song:duration" content="PT5M20S">',
     ("One More Time", "Daft Punk", 320)),
    ("https://music.apple.com/us/album/discovery/1",  # an album page lists its tracks' lengths: not the album's
     '<meta property="og:title" content="Discovery by Daft Punk on Apple Music"><meta property="music:song:duration" content="PT5M20S">',
     ("Discovery", "Daft Punk", None)),
    ("https://tidal.com/browse/album/1",
     '<meta property="og:title" content="Daft Punk - Discovery"><meta property="music:musician" content="https://tidal.com/artist/8847">',
     ("Discovery", "Daft Punk", None)),
])
def test_streaming_page_tags(url, html, expected):
    meta = parse_page_metadata(html, url)
    assert (meta["title"], meta["uploader"], meta["duration"]) == expected


def test_tidal_not_found_page_gives_nothing():
    assert parse_page_metadata('<meta property="og:title" content="Not Found - TIDAL">', "https://tidal.com/browse/track/1") == {}


def test_players_and_listen_elsewhere():
    def item(url):
        return {"canonical_url": url, "source": detect_source(url)}

    assert embed_url(item("https://open.spotify.com/album/abc")) == "https://open.spotify.com/embed/album/abc"
    assert embed_url(item("https://music.apple.com/song/697195462")) == "https://embed.music.apple.com/song/697195462"
    assert embed_url(item("https://tidal.com/browse/track/1550547")) == "https://embed.tidal.com/tracks/1550547"
    assert embed_url(item("https://www.deezer.com/track/3135556")) == "https://widget.deezer.com/widget/auto/track/3135556"
    spotify = item("https://open.spotify.com/track/abc")
    assert listen_elsewhere_url(spotify) == "https://song.link/https://open.spotify.com/track/abc"
    assert listen_elsewhere_url(item("https://soundcloud.com/a/b")) is None
    assert streaming_kind("https://tidal.com/browse/album/1550545") == ("album", "1550545")


def download_cfg(**playlist_extra):
    return Config.model_validate({
        "database": ":memory:",
        "min_duration_minutes": 20,
        "download": {"enabled": True},
        "playlists": [{"slug": "mixes", "name": "Mixes", "channels": ["C1"]},
                      {"slug": "tracks", "name": "Tracks", "channels": ["C1"], **playlist_extra}],
    })


def test_streaming_links_are_never_queued_for_download(db, slack):
    cfg = download_cfg(min_duration_minutes=0)
    ing = Ingestor(cfg, db, slack, fake_meta())
    ing.handle_event(msg("1.1", "U1", "<https://open.spotify.com/album/abc> <https://soundcloud.com/a/b>"))
    status = {i["source"]: i["download_status"] for i in db.list_items("mixes")}
    assert status == {"spotify": "none", "soundcloud": "pending"}
    db.complete_download(db.claim_download("w", 60)["id"], success=True, file_path="/m/x.m4a")
    assert db.requeue_downloads(("none", "done")) == 1  # only the SoundCloud one
    assert db.claim_download("w", 60)["source"] == "soundcloud"


def test_playlist_page_shows_streaming_player_and_label(db):
    cfg = download_cfg()
    db.add_item(playlist_slug="tracks", canonical_url="https://music.apple.com/album/697194953", source="apple_music",
                share=Share(channel_id="C1", message_ts="1.1", user_id="U1", user_name="A", posted_at=1.0, permalink=None),
                metadata={"title": "Discovery", "uploader": "Daft Punk"}, queue_download=False)
    page = TestClient(create_app(cfg, db)).get("/p/tracks").text
    assert "embed.music.apple.com/album/697194953" in page
    assert 'data-height="450"' in page
    assert "Apple Music" in page and "song.link/https://music.apple.com/album/697194953" in page


def test_short_links_are_followed_through_redirect_chains(monkeypatch):
    import httpx
    from mixtape import metadata

    hops = {"https://link.deezer.com/s/abc": "https://deezer.page.link/xyz",
            "https://deezer.page.link/xyz": "https://www.deezer.com/track/3135556?utm=1",
            "https://link.deezer.com/s/gone": "https://www.deezer.com/deezer-links-404"}

    def fake_get(url, **kwargs):
        request = httpx.Request("GET", url)
        return httpx.Response(302, headers={"location": hops[url]}, request=request) if url in hops else httpx.Response(200, request=request)

    monkeypatch.setattr(metadata.httpx, "get", fake_get)
    assert metadata.resolve_short_link("https://link.deezer.com/s/abc") == "https://www.deezer.com/track/3135556?utm=1"
    assert metadata.resolve_short_link("https://link.deezer.com/s/gone") is None
