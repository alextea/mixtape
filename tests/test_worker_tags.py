from mixtape.worker import mix_tags

ITEM = {"canonical_url": "https://soundcloud.com/dj/mix", "playlist_name": "Sharing Is Caring", "title": "Fallback"}


def test_album_is_the_mix_title_by_default():
    tags = mix_tags({"title": "Live at Rumors", "uploader": "DJ Harvey"}, ITEM)
    assert tags == {
        "meta_album": "Live at Rumors",
        "meta_album_artist": "DJ Harvey",
        "meta_artist": "DJ Harvey",
        "meta_grouping": "Sharing Is Caring",
        "meta_genre": "DJ Mix",
        "meta_comment": "https://soundcloud.com/dj/mix",
    }


def test_album_can_be_the_playlist_name():
    assert mix_tags({"title": "Live at Rumors"}, ITEM, "playlist")["meta_album"] == "Sharing Is Caring"


def test_falls_back_to_server_metadata():
    tags = mix_tags({}, {**ITEM, "uploader": "From Server"})
    assert tags["meta_album"] == "Fallback" and tags["meta_album_artist"] == "From Server"


def test_mix_artist_prefers_site_artist_over_uploader():
    from mixtape.worker import mix_artist

    info = {"artists": ["Intergalactic Gary"], "artist": "Intergalactic Gary", "uploader": "Disco Církev"}
    assert mix_artist(info, ITEM) == "Intergalactic Gary"
    assert mix_artist({"artists": ["A", "B"]}, ITEM) == "A, B"
    assert mix_artist({"uploader": "Club"}, ITEM) == "Club"
    assert mix_tags(info, ITEM)["meta_album_artist"] == "Intergalactic Gary"
