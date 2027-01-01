"""RSS 2.0 and M3U output for a playlist."""

from __future__ import annotations

import re
from email.utils import formatdate
from urllib.parse import unquote, urlsplit
from typing import Any
from xml.etree import ElementTree as ET

from .config import Playlist

MEDIA_NS = "http://search.yahoo.com/mrss/"
ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ATOM_NS = "http://www.w3.org/2005/Atom"
ET.register_namespace("media", MEDIA_NS)
ET.register_namespace("itunes", ITUNES_NS)
ET.register_namespace("atom", ATOM_NS)


def format_duration(seconds: int | None) -> str:
    if not seconds:
        return ""
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def title_from_url(url: str) -> tuple[str, str | None]:
    """A readable stand-in when a site won't give us metadata:
    pugilist.bandcamp.com/album/control -> ("Control", "pugilist")."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    segments = [unquote(s) for s in parts.path.split("/") if s]
    uploader = None
    if host.endswith(".bandcamp.com"):
        uploader = host.removesuffix(".bandcamp.com")
    elif segments and host in ("soundcloud.com", "mixcloud.com"):
        uploader = segments[0]
    slug = segments[-1] if segments else ""
    if not slug or slug == "watch" or len(segments) < 2 and uploader is None:
        return url, None
    words = re.sub(r"[-_]+", " ", slug).strip()
    return (words[:1].upper() + words[1:]) if words else url, uploader


def item_title(item: dict[str, Any]) -> str:
    title = item.get("title")
    uploader = item.get("uploader")
    if not title:
        title, guessed = title_from_url(item["canonical_url"])
        uploader = uploader or guessed
    if uploader and uploader.lower() not in title.lower():
        return f"{uploader} – {title}"
    return title


def build_rss(playlist: Playlist, items: list[dict[str, Any]], *, page_url: str, feed_url: str, site_title: str) -> bytes:
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = f"{playlist.name} · {site_title}"
    ET.SubElement(channel, "link").text = page_url
    ET.SubElement(channel, "description").text = playlist.description or f"Mixes shared in {playlist.name}"
    ET.SubElement(channel, f"{{{ATOM_NS}}}link", {"href": feed_url, "rel": "self", "type": "application/rss+xml"})
    if items:
        ET.SubElement(channel, "lastBuildDate").text = formatdate(max(i["posted_at"] for i in items), usegmt=True)

    for item in items:
        entry = ET.SubElement(channel, "item")
        ET.SubElement(entry, "title").text = item_title(item)
        ET.SubElement(entry, "link").text = item["canonical_url"]
        ET.SubElement(entry, "guid", {"isPermaLink": "true"}).text = item["canonical_url"]
        ET.SubElement(entry, "pubDate").text = formatdate(item["posted_at"], usegmt=True)
        ET.SubElement(entry, "category").text = item["source"]

        lines = []
        sharers = [s["user_name"] for s in item.get("shares") or [] if s.get("user_name")]
        if sharers:
            lines.append("Shared by " + ", ".join(dict.fromkeys(sharers)))
        if item.get("duration"):
            lines.append("Length " + format_duration(item["duration"]))
        if item.get("slack_permalink"):
            lines.append(f'<a href="{item["slack_permalink"]}">View in Slack</a>')
        ET.SubElement(entry, "description").text = "<br>".join(lines)

        if item.get("thumbnail"):
            ET.SubElement(entry, f"{{{MEDIA_NS}}}thumbnail", {"url": item["thumbnail"]})
            ET.SubElement(entry, f"{{{ITUNES_NS}}}image", {"href": item["thumbnail"]})
        if item.get("duration"):
            ET.SubElement(entry, f"{{{ITUNES_NS}}}duration").text = str(int(item["duration"]))

    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def build_m3u(items: list[dict[str, Any]]) -> str:
    lines = ["#EXTM3U"]
    for item in items:
        title = item_title(item).replace("\n", " ").replace(",", " ")
        lines.append(f"#EXTINF:{int(item.get('duration') or -1)},{title}")
        lines.append(item["canonical_url"])
    return "\n".join(lines) + "\n"
