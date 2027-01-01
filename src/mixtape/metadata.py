"""Look up a mix's title, uploader, duration and artwork without downloading it.

Sources, in order, each only filling what the previous ones left empty:
yt-dlp (best: has duration), the site's oEmbed endpoint, then the page's own
OpenGraph / schema.org tags (works for Bandcamp, NTS, and rate-limited SoundCloud).
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .links import STREAMING_SOURCES, streaming_kind

log = logging.getLogger(__name__)

YTDLP_TIMEOUT = 45  # seconds; some extractors can page for a long time
MIN_INTERVAL_PER_HOST = 1.5  # seconds between lookups to one site, so backfills don't get rate-limited
FIELDS = ("title", "uploader", "duration", "thumbnail")
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
SHORT_LINK_HOSTS = {
    "on.soundcloud.com",
    "spotify.link", "spoti.fi",
    "link.deezer.com", "deezer.page.link", "dzr.page.link",
    "tidal.link",
}

OEMBED_ENDPOINTS = {
    "youtube": "https://www.youtube.com/oembed?format=json&url={url}",
    "soundcloud": "https://soundcloud.com/oembed?format=json&url={url}",
    "mixcloud": "https://app.mixcloud.com/oembed/?format=json&url={url}",
    "vimeo": "https://vimeo.com/api/oembed.json?url={url}",
    "spotify": "https://open.spotify.com/oembed?url={url}",
}


class _YtdlpLogger:
    """Route yt-dlp's own messages into logging instead of stderr (we log one summary line ourselves)."""

    def debug(self, msg: str) -> None:
        log.debug(msg)

    info = warning = error = debug


# -- throttling ------------------------------------------------------------

_throttle_lock = threading.Lock()
_last_call: dict[str, float] = {}


def _throttle(url: str) -> None:
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    with _throttle_lock:
        now = time.monotonic()
        wait = _last_call.get(host, 0) + MIN_INTERVAL_PER_HOST - now
        _last_call[host] = now + max(wait, 0)
    if wait > 0:
        time.sleep(wait)


# -- public ----------------------------------------------------------------


def is_short_link(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in SHORT_LINK_HOSTS


def resolve_short_link(url: str) -> str | None:
    """Follow a share short link (on.soundcloud.com/...) to the real page with one plain request."""
    if not is_short_link(url):
        return None
    current = url
    # Follow redirects only while they stay on short-link hosts (Deezer chains two), so the
    # real page itself is never fetched here.
    for _ in range(4):
        try:
            resp = httpx.get(current, follow_redirects=False, timeout=10, headers={"User-Agent": BROWSER_UA})
        except httpx.HTTPError as exc:
            log.info("could not resolve %s: %s", url, exc)
            return None
        location = resp.headers.get("location")
        if not (resp.is_redirect and location):
            return None
        current = str(httpx.URL(current).join(location))
        if not is_short_link(current):
            return None if "links-404" in current else current  # Deezer's "link not found" page
    return None


def _streaming_metadata(url: str, source: str) -> dict[str, Any]:
    """Streaming services are DRM-protected, so yt-dlp can't read them: use their public lookups."""
    meta = _from_deezer_api(url) if source == "deezer" else {}
    if _missing(meta, ("title", "uploader", "thumbnail")):
        meta = _merge(meta, _from_oembed(url, source))  # Spotify: the cleanest title
    if _missing(meta, FIELDS):
        meta = _merge(meta, _from_page(url, PREVIEW_UA))
    if not meta.get("title"):
        log.info("no metadata found for %s", url)
    return meta


def fetch_metadata(url: str, source: str, cookies_file: str | None = None) -> dict[str, Any]:
    """Return a dict with any of: title, uploader, duration, thumbnail, webpage_url. Never raises."""
    _throttle(url)
    if source in STREAMING_SOURCES:
        return _streaming_metadata(url, source)
    # A daemon thread, so a lookup that never returns can't block shutdown.
    result: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
    threading.Thread(target=lambda: result.put(_from_ytdlp(url, cookies_file)), daemon=True).start()
    try:
        meta = result.get(timeout=YTDLP_TIMEOUT)
    except queue.Empty:
        log.info("yt-dlp metadata timed out for %s", url)
        meta = {}

    if _missing(meta, ("title", "uploader", "thumbnail")):
        meta = _merge(meta, _from_oembed(url, source))
    if _missing(meta, FIELDS):
        meta = _merge(meta, _from_page(meta.get("webpage_url") or url))
    if not meta.get("title"):
        log.info("no metadata found for %s", url)
    return meta


def _missing(meta: dict[str, Any], fields: tuple[str, ...]) -> bool:
    return any(not meta.get(f) for f in fields)


def _merge(primary: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    return {**{k: v for k, v in extra.items() if v}, **{k: v for k, v in primary.items() if v}}


# -- sources ---------------------------------------------------------------


def _from_ytdlp(url: str, cookies_file: str | None) -> dict[str, Any]:
    try:
        import yt_dlp
    except ImportError:  # pragma: no cover
        return {}
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": "in_playlist",
        "socket_timeout": 20,
        "logger": _YtdlpLogger(),
    }
    if cookies_file:
        opts["cookiefile"] = cookies_file
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            # process=False: take what the extractor reports without walking playlist entries
            # (a profile link can list thousands of uploads) or resolving formats.
            info = ydl.extract_info(url, download=False, process=False)
            if info and info.get("_type") in ("url", "url_transparent") and info.get("url"):
                info = {**info, **(ydl.extract_info(info["url"], download=False, process=False) or {})}
    except Exception as exc:
        reason = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        log.info("yt-dlp couldn't read %s (%s); trying fallbacks", url, reason.removeprefix("ERROR: "))
        return {}
    if not info:
        return {}
    thumb = info.get("thumbnail")
    if not thumb and info.get("thumbnails"):
        thumb = info["thumbnails"][-1].get("url")
    duration = info.get("duration")
    return {
        "title": info.get("title"),
        "uploader": info.get("uploader") or info.get("channel") or info.get("artist"),
        "duration": int(duration) if duration else None,
        "thumbnail": thumb,
        "webpage_url": info.get("webpage_url"),
    }


def _from_oembed(url: str, source: str) -> dict[str, Any]:
    endpoint = OEMBED_ENDPOINTS.get(source)
    if not endpoint:
        return {}
    try:
        resp = httpx.get(endpoint.format(url=quote(url, safe="")), timeout=10, follow_redirects=True)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        log.debug("oEmbed failed for %s: %s", url, exc)
        return {}
    return {
        "title": data.get("title"),
        "uploader": data.get("author_name"),
        "thumbnail": data.get("thumbnail_url"),
        "duration": data.get("duration"),
    }


class _MetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "meta":
            return
        a = {k: v for k, v in attrs if v is not None}
        key = a.get("property") or a.get("name") or a.get("itemprop")
        if key and "content" in a:
            self.tags.setdefault(key.lower(), a["content"])


ISO_DURATION_RE = re.compile(r"^P(?:T)?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:\.\d+)?S)?$", re.I)


def parse_iso_duration(value: str | None) -> int | None:
    m = ISO_DURATION_RE.match((value or "").strip())
    if not m or not any(m.groups()):
        return None
    h, mi, s = (int(g) if g else 0 for g in m.groups())
    return h * 3600 + mi * 60 + s


def parse_page_metadata(html: str, url: str) -> dict[str, Any]:
    parser = _MetaParser()
    try:
        parser.feed(html[:500_000])
    except Exception:  # malformed HTML: use whatever was parsed
        pass
    t = {k: " ".join(v.split()) for k, v in parser.tags.items()}  # also turns non-breaking spaces into spaces
    host = (urlsplit(url).hostname or "").lower()
    streaming = _streaming_page_metadata(t, host, url)
    if streaming is not None:
        return streaming
    title = t.get("og:title") or t.get("twitter:title")
    uploader = t.get("twitter:audio:artist_name") or t.get("music:musician")
    if host.endswith("bandcamp.com"):
        if title and ", by " in title:
            title, _, uploader = title.rpartition(", by ")  # "Album, by Artist"
        uploader = uploader or t.get("og:site_name")  # the artist's or label's page name
    duration = parse_iso_duration(t.get("duration")) or parse_iso_duration(t.get("music:duration"))
    if duration is None and (t.get("music:duration") or "").isdigit():
        duration = int(t["music:duration"])
    return {
        "title": title,
        "uploader": uploader,
        "thumbnail": t.get("og:image") or t.get("twitter:image"),
        "duration": duration,
    }


def _streaming_page_metadata(t: dict[str, str], host: str, url: str) -> dict[str, Any] | None:
    """Title and artist from a streaming service's page tags, each of which words them differently."""
    title, uploader, duration = t.get("og:title"), None, None
    if host == "open.spotify.com":
        # og:description "Daft Punk · Discovery · Song · 2001"; album og:title "Listen to X - Album by Y | Spotify"
        uploader = t.get("music:musician_description") or (t.get("og:description") or "").split(" · ")[0] or None
        m = re.match(r"^Listen to (.+) - (?:Album|Single|EP|Playlist|Compilation) by (.+?) \| Spotify$", title or "")
        if m:
            title, uploader = m.group(1), uploader or m.group(2)
        if (t.get("music:duration") or "").isdigit():
            duration = int(t["music:duration"])
    elif host.endswith("music.apple.com"):
        m = re.match(r"^(.+) by (.+) on Apple Music$", title or "")  # "Discovery by Daft Punk on Apple Music"
        if m:
            title, uploader = m.group(1), m.group(2)
        elif title:
            title = re.sub(r" (?:on|-) Apple Music$", "", title)
        if "/song/" in url:  # an album page lists every track's duration; only a song's is its own
            duration = parse_iso_duration(t.get("music:song:duration"))
    elif host.endswith("tidal.com"):
        if title and title.startswith("Not Found"):
            return {}
        if title and " - " in title and "/playlist/" not in url and "/mix/" not in url:
            uploader, _, title = title.partition(" - ")  # "Daft Punk - Discovery"
    elif host.endswith("deezer.com"):
        title = re.sub(r"\s*[-|]\s*(?:Deezer|Listen on Deezer).*$", "", title or "") or None
    else:
        return None
    return {"title": title, "uploader": uploader, "thumbnail": t.get("og:image"), "duration": duration}


def _from_deezer_api(url: str) -> dict[str, Any]:
    """Deezer's public API (no key): exact title, artist, length and cover."""
    kind = streaming_kind(url)
    if not kind:
        return {}
    try:
        resp = httpx.get(f"https://api.deezer.com/{kind[0]}/{kind[1]}", timeout=10)
        data = resp.json()
    except Exception as exc:
        log.debug("Deezer API failed for %s: %s", url, exc)
        return {}
    if not isinstance(data, dict) or "error" in data:
        return {}
    person = data.get("artist") or data.get("creator") or data.get("podcast") or {}
    return {
        "title": data.get("title"),
        "uploader": person.get("name") or person.get("title"),
        "duration": data.get("duration") or None,
        "thumbnail": data.get("cover_xl") or data.get("picture_xl") or data.get("cover_big"),
    }


# Streaming services put artist and length in their pages only for link-preview tools, not browsers.
PREVIEW_UA = "Mixtape/1.0 (link preview)"


def _from_page(url: str, user_agent: str = BROWSER_UA) -> dict[str, Any]:
    _throttle(url)
    try:
        resp = httpx.get(url, timeout=15, follow_redirects=True, headers={"User-Agent": user_agent})
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        log.debug("page metadata failed for %s: %s", url, exc)
        return {}
    return parse_page_metadata(resp.text, str(resp.url))
