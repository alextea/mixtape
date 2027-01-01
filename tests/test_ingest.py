from mixtape.ingest import Ingestor


def fake_meta(durations=None):
    calls = []

    def fetch(url, source):
        calls.append(url)
        return {"title": f"Mix at {url}", "uploader": "Someone", "duration": (durations or {}).get(url, 3600)}

    fetch.calls = calls
    return fetch


def msg(ts, user, text, **extra):
    return {"type": "message", "channel": "C1", "ts": ts, "user": user, "text": text, **extra}


def test_new_link_is_added_and_reacted(cfg, db, slack):
    ing = Ingestor(cfg, db, slack, fake_meta())
    created = ing.handle_event(msg("1700000000.000100", "U1", "<https://youtu.be/abcdefghijk>"))
    assert len(created) == 1
    item = created[0]
    assert item["canonical_url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert item["source"] == "youtube"
    assert item["posted_by_name"] == "DJ U1"
    assert item["slack_permalink"].startswith("https://slack.example/C1/")
    assert item["download_status"] == "none"
    assert slack.reactions == [("C1", "1700000000.000100", "headphones")]


def test_repost_by_someone_else_adds_share_not_item(cfg, db, slack):
    meta = fake_meta()
    ing = Ingestor(cfg, db, slack, meta)
    ing.handle_event(msg("1700000000.000100", "U1", "<https://youtu.be/abcdefghijk>"))
    created = ing.handle_event(msg("1700000500.000100", "U2", "<https://www.youtube.com/watch?v=abcdefghijk&si=zz>"))
    assert created == []
    [item] = db.list_items("mixes")
    assert [s["user_name"] for s in item["shares"]] == ["DJ U1", "DJ U2"]
    assert len(meta.calls) == 1  # no second metadata lookup for a known item
    assert len(slack.reactions) == 2


def test_unfurl_edit_of_same_message_is_idempotent(cfg, db, slack):
    ing = Ingestor(cfg, db, slack, fake_meta())
    ing.handle_event(msg("1.1", "U1", "<https://soundcloud.com/a/b>"))
    edit = {
        "type": "message",
        "subtype": "message_changed",
        "channel": "C1",
        "message": {"ts": "1.1", "user": "U1", "text": "<https://soundcloud.com/a/b>",
                    "attachments": [{"original_url": "https://soundcloud.com/a/b?si=1"}]},
    }
    assert ing.handle_event(edit) == []
    [item] = db.list_items("mixes")
    assert len(item["shares"]) == 1


def test_edit_adding_a_new_link_is_picked_up(cfg, db, slack):
    ing = Ingestor(cfg, db, slack, fake_meta())
    ing.handle_event(msg("1.1", "U1", "tonight's one coming soon"))
    edit = {"subtype": "message_changed", "channel": "C1",
            "message": {"ts": "1.1", "user": "U1", "text": "here: <https://www.mixcloud.com/x/y/>"}}
    assert len(ing.handle_event(edit)) == 1


def test_ignores_unwatched_channels_non_mix_links_and_bots(cfg, db, slack):
    ing = Ingestor(cfg, db, slack, fake_meta())
    assert ing.handle_event({**msg("1.1", "U1", "<https://youtu.be/abcdefghijk>"), "channel": "C9"}) == []
    assert ing.handle_event(msg("1.2", "U1", "<https://example.com/article>")) == []
    assert ing.handle_event({**msg("1.3", None, "<https://youtu.be/abcdefghijk>"), "subtype": "bot_message", "bot_id": "B1"}) == []
    assert slack.reactions == []


def test_min_duration_skips_short_tracks(cfg, db, slack):
    cfg.min_duration_minutes = 20
    short = "https://soundcloud.com/a/track"
    ing = Ingestor(cfg, db, slack, fake_meta({short: 240}))
    assert ing.handle_event(msg("1.1", "U1", f"<{short}> and <https://soundcloud.com/a/mix>")) != []
    assert [i["canonical_url"] for i in db.list_items("mixes")] == ["https://soundcloud.com/a/mix"]


def test_short_link_resolved_to_canonical(cfg, db, slack):
    def fetch(url, source):
        return {"title": "X", "webpage_url": "https://soundcloud.com/artist/real-mix?si=1"}

    ing = Ingestor(cfg, db, slack, fetch, link_resolver=lambda url: None)
    [item] = ing.handle_event(msg("1.1", "U1", "<https://on.soundcloud.com/AbC>"))
    assert item["canonical_url"] == "https://soundcloud.com/artist/real-mix"


def test_download_enabled_queues_items(cfg, db, slack):
    cfg.download.enabled = True
    ing = Ingestor(cfg, db, slack, fake_meta())
    [item] = ing.handle_event(msg("1.1", "U1", "<https://youtu.be/abcdefghijk>"))
    assert item["download_status"] == "pending"


def test_backfill_of_earlier_post_becomes_first_share(cfg, db, slack):
    ing = Ingestor(cfg, db, slack, fake_meta())
    ing.handle_event(msg("2000.0", "U2", "<https://youtu.be/abcdefghijk>"))
    ing.handle_message("C1", msg("1000.0", "U1", "<https://youtu.be/abcdefghijk>"), react=False)
    [item] = db.list_items("mixes")
    assert item["posted_by_name"] == "DJ U1"
    assert item["posted_at"] == 1000.0


def test_profile_links_are_not_mixes(cfg, db, slack):
    ing = Ingestor(cfg, db, slack, fake_meta())
    assert ing.handle_event(msg("1.1", "U1", "follow <https://soundcloud.com/artist> and <https://www.mixcloud.com/NTSRadio/>")) == []


def test_short_link_resolved_by_redirect_dedupes_with_full_link(cfg, db, slack):
    redirects = {"https://on.soundcloud.com/AbC": "https://soundcloud.com/artist/real-mix?si=1&utm_source=clipboard"}
    meta = fake_meta()
    ing = Ingestor(cfg, db, slack, meta, link_resolver=redirects.get)
    ing.handle_event(msg("1.1", "U1", "<https://soundcloud.com/artist/real-mix>"))
    assert ing.handle_event(msg("1.2", "U2", "<https://on.soundcloud.com/AbC>")) == []
    [item] = db.list_items("mixes")
    assert item["canonical_url"] == "https://soundcloud.com/artist/real-mix"
    assert len(item["shares"]) == 2 and len(meta.calls) == 1


def test_minimum_length_can_differ_per_playlist(db, slack):
    from mixtape.config import Config

    cfg = Config.model_validate({
        "database": ":memory:",
        "min_duration_minutes": 20,
        "playlists": [{"slug": "mixes", "name": "Mixes", "channels": ["C1"]},
                      {"slug": "tracks", "name": "Tracks", "channels": ["C1"], "min_duration_minutes": 0}],
    })
    track = "https://soundcloud.com/a/track"
    Ingestor(cfg, db, slack, fake_meta({track: 320})).handle_event(msg("1.1", "U1", f"<{track}>"))
    assert db.list_items("mixes") == []  # the top-level 20 minutes applies
    assert [i["canonical_url"] for i in db.list_items("tracks")] == [track]
    assert cfg.min_duration_for("mixes") == 20 and cfg.min_duration_for("tracks") == 0
