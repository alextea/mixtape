from mixtape.db import Share
from mixtape.ingest import Ingestor
from mixtape.metadata import parse_iso_duration, parse_page_metadata
from mixtape.refresh import refresh_items


def add(db, url, ts, meta=None, user="DJ A"):
    item, _, _ = db.add_item(
        playlist_slug="mixes", canonical_url=url, source="soundcloud",
        share=Share(user_id=user, user_name=user, channel_id="C1", message_ts=str(ts), posted_at=ts),
        metadata=meta,
    )
    return item


def test_refresh_fills_gaps_resolves_and_merges(cfg, db):
    full = "https://soundcloud.com/artist/mix"
    add(db, full, 200.0, {"title": "Mix", "duration": 3600, "thumbnail": "t"}, user="B")
    add(db, "https://on.soundcloud.com/Short", 100.0, user="A")  # earlier share of the same mix
    add(db, "https://soundcloud.com/artist/other", 300.0, {"title": "Other"})
    add(db, "https://soundcloud.com/artist/done", 400.0, {"title": "Done", "duration": 60, "thumbnail": "t"})

    calls = []

    def fetch(url, source):
        calls.append(url)
        return {"duration": 5400, "thumbnail": "img", "uploader": "Artist"}

    ing = Ingestor(cfg, db, None, fetch, link_resolver={"https://on.soundcloud.com/Short": full + "?si=x"}.get)
    stats = refresh_items(cfg, db, ingestor=ing)

    assert stats == {"checked": 2, "resolved": 1, "merged": 1, "updated": 1, "still_missing": 0}
    assert calls == ["https://soundcloud.com/artist/other"]  # complete items aren't re-fetched
    items = {i["canonical_url"]: i for i in db.list_items("mixes")}
    assert len(items) == 3
    merged = items[full]
    assert merged["posted_by_name"] == "A" and merged["posted_at"] == 100.0
    assert sorted(s["user_name"] for s in merged["shares"]) == ["A", "B"]
    other = items["https://soundcloud.com/artist/other"]
    assert other["duration"] == 5400 and other["title"] == "Other" and other["uploader"] == "Artist"


def test_parse_page_metadata_bandcamp_and_soundcloud():
    bandcamp = (
        '<meta property="og:title" content="Contours, by Abby Echiverri &amp; Clay Wilson">'
        '<meta property="og:site_name" content="Acid Camp">'
        '<meta property="og:image" content="https://f4.bcbits.com/img/a1_5.jpg">'
    )
    assert parse_page_metadata(bandcamp, "https://acidcamp.bandcamp.com/album/contours") == {
        "title": "Contours", "uploader": "Abby Echiverri & Clay Wilson",
        "thumbnail": "https://f4.bcbits.com/img/a1_5.jpg", "duration": None,
    }
    sc = (
        '<meta property="og:title" content="IT.podcast.s15e08">'
        '<meta property="og:site_name" content="SoundCloud">'
        '<meta itemprop="duration" content="PT05H44M54S" />'
    )
    meta = parse_page_metadata(sc, "https://soundcloud.com/a/b")
    assert meta["duration"] == 5 * 3600 + 44 * 60 + 54 and meta["uploader"] is None


def test_parse_iso_duration():
    assert parse_iso_duration("PT1H2M3S") == 3723
    assert parse_iso_duration("PT45M") == 2700
    assert parse_iso_duration("nonsense") is None and parse_iso_duration(None) is None


def test_title_from_url_fallback():
    from mixtape.feeds import item_title

    def t(url):
        return item_title({"canonical_url": url})

    assert t("https://pugilist.bandcamp.com/album/control") == "pugilist – Control"
    assert t("https://soundcloud.com/sonicsunset/chillits-submission-2026") == "sonicsunset – Chillits submission 2026"
    assert t("https://www.youtube.com/watch?v=AAlwTnwkbQQ") == "https://www.youtube.com/watch?v=AAlwTnwkbQQ"
    assert item_title({"canonical_url": "https://x.bandcamp.com/album/y", "title": "Real", "uploader": "Artist"}) == "Artist – Real"
