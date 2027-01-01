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


def test_temp_dir_goes_to_ytdlp_paths(tmp_path):
    from mixtape.config import Config
    from mixtape.worker import ytdlp_options

    cfg = Config.model_validate({"download": {"output_dir": str(tmp_path / "lib"), "temp_dir": str(tmp_path / "tmp")}})
    paths = ytdlp_options(cfg, {"canonical_url": "x", "playlist_name": "P"})["paths"]
    assert paths == {"home": str(tmp_path / "lib"), "temp": str(tmp_path / "tmp")}
    cfg.download.temp_dir = None
    assert "temp" not in ytdlp_options(cfg, {"canonical_url": "x"})["paths"]


def test_downloaded_files_single_set_and_archived():
    from mixtape.worker import downloaded_files

    single = {"requested_downloads": [{"filepath": "/m/A/mix.m4a"}]}
    assert downloaded_files(single) == ["/m/A/mix.m4a"]
    a_set = {"_type": "playlist", "entries": [single, {"requested_downloads": [{"filepath": "/m/A/two.m4a"}]}, None, {}]}
    assert downloaded_files(a_set) == ["/m/A/mix.m4a", "/m/A/two.m4a"]
    assert downloaded_files({"id": "x"}) == [] and downloaded_files(None) == []


def test_set_cover_image_is_not_written(tmp_path):
    from mixtape.config import Config
    from mixtape.worker import ytdlp_options

    opts = ytdlp_options(Config.model_validate({"download": {"output_dir": str(tmp_path)}}), {"canonical_url": "x"})
    assert opts["outtmpl"]["pl_thumbnail"] == "" and opts["writethumbnail"] is True
