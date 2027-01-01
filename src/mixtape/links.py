"""Finding, normalising and classifying links in Slack messages."""

from __future__ import annotations

import html
import re
from functools import lru_cache
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Slack wraps links as <https://example.com|label> or <https://example.com>.
SLACK_LINK_RE = re.compile(r"<(https?://[^|>\s]+)(?:\|[^>]*)?>")
# Bare URLs, for text that did not come through Slack's formatter (e.g. tests, imports).
BARE_URL_RE = re.compile(r"(?<![<|])\bhttps?://[^\s<>|]+")

TRACKING_PARAMS = {"si", "fbclid", "gclid", "igshid", "ref", "ref_src", "feature", "pp"}

# Default domain -> source name. A domain matches itself and any subdomain.
DEFAULT_SOURCES: dict[str, str] = {
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "soundcloud.com": "soundcloud",
    "mixcloud.com": "mixcloud",
    "hearthis.at": "hearthis",
    "bandcamp.com": "bandcamp",
    "nts.live": "nts",
    "vimeo.com": "vimeo",
}


def extract_urls(message: dict[str, Any]) -> list[str]:
    """Return every http(s) URL in a Slack message payload, in order, without duplicates."""
    found: list[str] = []

    text = message.get("text") or ""
    found += SLACK_LINK_RE.findall(text)
    found += BARE_URL_RE.findall(SLACK_LINK_RE.sub(" ", text))

    for block in message.get("blocks") or []:
        found += _urls_in_rich_text(block)

    for att in message.get("attachments") or []:
        for key in ("original_url", "from_url", "title_link"):
            if att.get(key):
                found.append(att[key])

    seen: set[str] = set()
    out: list[str] = []
    for url in found:
        url = html.unescape(url).strip().rstrip(".,);!?'\"")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _urls_in_rich_text(node: Any) -> Iterable[str]:
    if isinstance(node, dict):
        if node.get("type") == "link" and node.get("url"):
            yield node["url"]
        for child in node.get("elements") or []:
            yield from _urls_in_rich_text(child)
    elif isinstance(node, list):
        for child in node:
            yield from _urls_in_rich_text(child)


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _clean_query(query: str, keep: set[str] | None = None) -> str:
    pairs = parse_qsl(query, keep_blank_values=False)
    if keep is not None:
        pairs = [(k, v) for k, v in pairs if k in keep]
    else:
        pairs = [(k, v) for k, v in pairs if k not in TRACKING_PARAMS and not k.startswith("utm_")]
    return urlencode(pairs)


def normalize_url(url: str) -> str | None:
    """Canonicalise a URL so the same mix shared different ways dedupes to one item.

    Returns None for strings that are not http(s) URLs.
    """
    try:
        parts = urlsplit(html.unescape(url.strip()))
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None

    host = parts.hostname.lower()
    path = parts.path or "/"

    # --- YouTube ---------------------------------------------------------
    if _host_matches(host, "youtu.be"):
        video_id = path.strip("/").split("/")[0]
        if video_id:
            return f"https://www.youtube.com/watch?v={video_id}"
    if _host_matches(host, "youtube.com") or host == "youtube-nocookie.com" or host.endswith(".youtube-nocookie.com"):
        m = re.match(r"^/(?:live|shorts|embed|v)/([\w-]{6,})", path)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}"
        if path == "/watch":
            query = dict(parse_qsl(parts.query))
            if query.get("v"):
                return f"https://www.youtube.com/watch?v={query['v']}"
        if path == "/playlist":
            query = _clean_query(parts.query, keep={"list"})
            return f"https://www.youtube.com/playlist?{query}" if query else None
        return urlunsplit(("https", "www.youtube.com", path.rstrip("/") or "/", "", ""))

    # --- SoundCloud ------------------------------------------------------
    if _host_matches(host, "soundcloud.com"):
        if host == "on.soundcloud.com":  # short link: keep as-is, metadata resolves it
            return urlunsplit(("https", host, path.rstrip("/"), "", ""))
        if host in ("m.soundcloud.com", "www.soundcloud.com"):
            host = "soundcloud.com"
        # ?in=playlist, ?si=..., utm_* are all context, never identity.
        return urlunsplit(("https", host, path.rstrip("/").lower(), "", ""))

    # --- Mixcloud --------------------------------------------------------
    if _host_matches(host, "mixcloud.com"):
        if host in ("m.mixcloud.com", "mixcloud.com"):
            host = "www.mixcloud.com"
        path = path.rstrip("/") + "/"
        return urlunsplit(("https", host, path, "", ""))

    # --- Everything else -------------------------------------------------
    if host.startswith("m.") and host.count(".") >= 2:
        host = host[2:]
    path = path if path == "/" else path.rstrip("/")
    return urlunsplit(("https", host, path, _clean_query(parts.query), ""))


def detect_source(
    url: str,
    sources: dict[str, str] | None = None,
    any_ytdlp_supported: bool = False,
) -> str | None:
    """Return a short source name ("youtube", "soundcloud", ...) or None if the URL isn't a mix link."""
    host = (urlsplit(url).hostname or "").lower()
    for domain, name in (sources if sources is not None else DEFAULT_SOURCES).items():
        if _host_matches(host, domain.lower()):
            return name
    if any_ytdlp_supported:
        return _ytdlp_extractor_for(url)
    return None


@lru_cache(maxsize=4096)
def _ytdlp_extractor_for(url: str) -> str | None:
    from yt_dlp.extractor import gen_extractor_classes

    for ie in gen_extractor_classes():
        key = ie.ie_key()
        if key == "Generic":
            continue
        try:
            if ie.suitable(url) and ie.working():
                return key.lower()
        except Exception:  # pragma: no cover - defensive against odd extractors
            continue
    return None


# Second path segments that are listing pages, not a single upload.
SOUNDCLOUD_NON_ITEM = {"tracks", "albums", "sets", "reposts", "likes", "followers", "following",
                       "comments", "popular-tracks", "spotlight", "stations"}
MIXCLOUD_NON_ITEM = {"uploads", "favorites", "listens", "playlists", "stream", "followers", "following",
                     "reposts", "shows", "stats"}
SOUNDCLOUD_RESERVED = {"discover", "stream", "you", "search", "upload", "charts", "pages", "terms-of-use", "feed"}
MIXCLOUD_RESERVED = {"discover", "live", "select", "upload", "search", "categories", "dashboard", "settings"}


def is_single_item(url: str, source: str) -> bool:
    """False for canonical URLs of known sites that point at a profile, search or listing
    page rather than one mix, so a shared artist profile doesn't become a playlist item."""
    parts = urlsplit(url)
    segments = [s for s in parts.path.split("/") if s]
    if source == "youtube":
        return parts.path in ("/watch", "/playlist")
    if source == "soundcloud":
        if parts.hostname == "on.soundcloud.com":
            return bool(segments)
        if len(segments) < 2 or segments[0] in SOUNDCLOUD_RESERVED:
            return False
        if segments[1] == "sets":
            return len(segments) >= 3  # /user/sets/<playlist>
        return segments[1] not in SOUNDCLOUD_NON_ITEM
    if source == "mixcloud":
        return len(segments) >= 2 and segments[0] not in MIXCLOUD_RESERVED and segments[1] not in MIXCLOUD_NON_ITEM
    if source == "bandcamp":
        return len(segments) >= 2 and segments[0] in ("track", "album")
    if source in ("hearthis", "vimeo"):
        return bool(segments)
    return True


def youtube_id(url: str) -> str | None:
    m = re.search(r"[?&]v=([\w-]+)", url)
    return m.group(1) if m else None
