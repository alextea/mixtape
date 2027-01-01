import pytest

from mixtape.links import detect_source, extract_urls, normalize_url


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("https://youtu.be/dQw4w9WgXcQ?si=abc123", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=120s&list=PL1&si=x", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        ("https://music.youtube.com/watch?v=dQw4w9WgXcQ&feature=share", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        ("https://www.youtube.com/live/AbCdEf12345?feature=shared", "https://www.youtube.com/watch?v=AbCdEf12345"),
        ("https://youtube.com/shorts/AbCdEf12345", "https://www.youtube.com/watch?v=AbCdEf12345"),
        ("https://www.youtube.com/playlist?list=PLxyz&si=q", "https://www.youtube.com/playlist?list=PLxyz"),
        ("https://soundcloud.com/artist/some-mix?in=someone/sets/faves&si=abc&utm_source=clipboard", "https://soundcloud.com/artist/some-mix"),
        ("https://m.soundcloud.com/artist/some-mix/", "https://soundcloud.com/artist/some-mix"),
        ("https://on.soundcloud.com/AbC123", "https://on.soundcloud.com/AbC123"),
        ("https://www.mixcloud.com/NTSRadio/some-show-1st-january-2027", "https://www.mixcloud.com/NTSRadio/some-show-1st-january-2027/"),
        ("https://m.mixcloud.com/NTSRadio/some-show/?utm_source=x", "https://www.mixcloud.com/NTSRadio/some-show/"),
        ("https://hearthis.at/dj/mix/?utm_medium=share&x=1", "https://hearthis.at/dj/mix?x=1"),
        ("https://www.nts.live/shows/foo/episodes/bar?fbclid=1", "https://www.nts.live/shows/foo/episodes/bar"),
        ("http://VIMEO.com/123456", "https://vimeo.com/123456"),
        ("https://www.youtube.com/watch?v=abc&amp;t=1", "https://www.youtube.com/watch?v=abc"),
        ("mailto:someone@example.com", None),
        ("not a url", None),
    ],
)
def test_normalize_url(raw, expected):
    assert normalize_url(raw) == expected


def test_same_mix_shared_different_ways_dedupes():
    variants = [
        "https://youtu.be/dQw4w9WgXcQ",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&si=xyz",
        "https://youtube.com/watch?feature=share&v=dQw4w9WgXcQ",
        "https://www.youtube.com/live/dQw4w9WgXcQ",
    ]
    assert len({normalize_url(v) for v in variants}) == 1


def test_extract_from_slack_markup_blocks_and_attachments():
    message = {
        "text": "check this <https://youtu.be/abc123XYZ_-|youtu.be/abc123XYZ_-> and <https://soundcloud.com/a/b> !",
        "blocks": [
            {
                "type": "rich_text",
                "elements": [
                    {
                        "type": "rich_text_section",
                        "elements": [
                            {"type": "text", "text": "check this "},
                            {"type": "link", "url": "https://youtu.be/abc123XYZ_-"},
                            {"type": "link", "url": "https://www.mixcloud.com/x/y/"},
                        ],
                    }
                ],
            }
        ],
        "attachments": [{"original_url": "https://soundcloud.com/a/b", "from_url": "https://hearthis.at/c/d/"}],
    }
    assert extract_urls(message) == [
        "https://youtu.be/abc123XYZ_-",
        "https://soundcloud.com/a/b",
        "https://www.mixcloud.com/x/y/",
        "https://hearthis.at/c/d/",
    ]


def test_extract_bare_urls_and_trailing_punctuation():
    assert extract_urls({"text": "new one: https://soundcloud.com/a/b."}) == ["https://soundcloud.com/a/b"]


def test_detect_source():
    assert detect_source("https://www.youtube.com/watch?v=x") == "youtube"
    assert detect_source("https://artist.bandcamp.com/album/x") == "bandcamp"
    assert detect_source("https://notyoutube.com/x") is None
    assert detect_source("https://example.com/article") is None
    assert detect_source("https://example.com/x", {"example.com": "ex"}) == "ex"


@pytest.mark.parametrize(
    "url, source, expected",
    [
        ("https://www.youtube.com/watch?v=abc", "youtube", True),
        ("https://www.youtube.com/playlist?list=PL1", "youtube", True),
        ("https://www.youtube.com/@somechannel", "youtube", False),
        ("https://soundcloud.com/artist/a-mix", "soundcloud", True),
        ("https://soundcloud.com/artist/sets/summer", "soundcloud", True),
        ("https://soundcloud.com/artist", "soundcloud", False),
        ("https://soundcloud.com/artist/tracks", "soundcloud", False),
        ("https://soundcloud.com/discover/sets/x", "soundcloud", False),
        ("https://www.mixcloud.com/NTSRadio/floating-points/", "mixcloud", True),
        ("https://www.mixcloud.com/NTSRadio/", "mixcloud", False),
        ("https://www.mixcloud.com/NTSRadio/uploads/", "mixcloud", False),
        ("https://artist.bandcamp.com/album/x", "bandcamp", True),
        ("https://artist.bandcamp.com", "bandcamp", False),
        ("https://www.nts.live/shows/x/episodes/y", "nts", True),
    ],
)
def test_is_single_item(url, source, expected):
    from mixtape.links import is_single_item

    assert is_single_item(url, source) is expected
