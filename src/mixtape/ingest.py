"""Turn Slack messages into playlist items. Shared by the live listener and the backfill command."""

from __future__ import annotations

import logging
from typing import Any, Callable, Protocol

from .config import Config
from .db import Database, Share
from .links import STREAMING_SOURCES, detect_source, extract_urls, is_single_item, normalize_url
from .metadata import fetch_metadata, resolve_short_link

log = logging.getLogger(__name__)


class SlackClient(Protocol):  # the subset of slack_sdk.WebClient we use
    def users_info(self, *, user: str) -> Any: ...
    def chat_getPermalink(self, *, channel: str, message_ts: str) -> Any: ...
    def reactions_add(self, *, channel: str, timestamp: str, name: str) -> Any: ...


MetadataFetcher = Callable[[str, str], dict[str, Any]]
LinkResolver = Callable[[str], "str | None"]


class Ingestor:
    def __init__(
        self,
        cfg: Config,
        db: Database,
        client: SlackClient | None,
        metadata_fetcher: MetadataFetcher | None = None,
        link_resolver: LinkResolver | None = None,
    ):
        self.cfg = cfg
        self.db = db
        self.client = client
        self.fetch_metadata = metadata_fetcher or (
            lambda url, source: fetch_metadata(url, source, cfg.download.cookies_file)
        )
        self.resolve_link = link_resolver or resolve_short_link
        self._user_names: dict[str, str | None] = {}
        self._meta_cache: dict[str, dict[str, Any]] = {}

    def handle_event(self, event: dict[str, Any], react: bool = True) -> list[dict[str, Any]]:
        """Handle a Slack `message` event. Returns the items that were newly created."""
        subtype = event.get("subtype")
        channel = event.get("channel")
        message = event
        if subtype == "message_changed":
            message = event.get("message") or {}
        elif subtype in ("message_deleted", "channel_join", "channel_leave", "channel_topic", "channel_purpose"):
            return []
        elif subtype == "bot_message" and not self.cfg.slack.include_bot_messages:
            return []
        if not channel:
            return []
        return self.handle_message(channel, message, react=react)

    def handle_message(self, channel_id: str, message: dict[str, Any], react: bool = True) -> list[dict[str, Any]]:
        playlists = self.cfg.playlists_for_channel(channel_id)
        if not playlists:
            return []
        if message.get("bot_id") and not self.cfg.slack.include_bot_messages:
            return []
        ts = message.get("ts")
        if not ts:
            return []

        candidates: list[tuple[str, str, str]] = []  # (raw url, canonical, source)
        for raw in extract_urls(message):
            canonical = self.canonicalize(raw)
            if not canonical:
                continue
            source = detect_source(canonical, self.cfg.sources.domains, self.cfg.sources.any_ytdlp_supported)
            if source and is_single_item(canonical, source):
                candidates.append((raw, canonical, source))
        if not candidates:
            return []

        user_id = message.get("user")
        share = Share(
            user_id=user_id,
            user_name=self._user_name(user_id) if user_id else message.get("username"),
            channel_id=channel_id,
            message_ts=ts,
            posted_at=float(ts),
            permalink=self._permalink(channel_id, ts),
        )

        created: list[dict[str, Any]] = []
        touched = False
        seen_canonicals: set[str] = set()
        for _raw, canonical, source in candidates:
            if canonical in seen_canonicals:
                continue
            targets = list(playlists)
            meta: dict[str, Any] | None = None
            if any(self.db.find_item(p.slug, canonical) is None for p in playlists):
                meta = self._metadata(canonical, source)
                # yt-dlp may resolve short links (on.soundcloud.com, etc.) to the real page.
                resolved = normalize_url(meta["webpage_url"]) if meta.get("webpage_url") else None
                if resolved and resolved != canonical:
                    canonical = resolved
                    if canonical in seen_canonicals:
                        continue
                # Still record the share where the item already exists; add it anywhere new only if long enough.
                targets = [
                    p for p in playlists
                    if self._long_enough(meta, p.slug) or self.db.find_item(p.slug, canonical) is not None
                ]
                for p in [p for p in playlists if p not in targets]:
                    log.info("skipping %s for %s: shorter than min_duration_minutes", canonical, p.slug)
            seen_canonicals.add(canonical)
            for playlist in targets:
                item, item_created, share_created = self.db.add_item(
                    playlist_slug=playlist.slug,
                    canonical_url=canonical,
                    source=source,
                    share=share,
                    metadata=meta,
                    # Streaming services are DRM-protected: listed and playable, never downloaded.
                    queue_download=self.cfg.downloads_enabled(playlist.slug) and source not in STREAMING_SOURCES,
                )
                touched = touched or item_created or share_created
                if item_created:
                    log.info("added to %s: %s (%s)", playlist.slug, item.get("title") or canonical, source)
                    created.append(item)

        if touched and react:
            self._react(channel_id, ts)
        return created

    def canonicalize(self, raw: str) -> str | None:
        """normalize_url, first following share short links so they dedupe against full links."""
        canonical = normalize_url(raw)
        if canonical:
            try:
                resolved = self.resolve_link(canonical)
            except Exception:
                log.debug("short link resolution failed for %s", canonical, exc_info=True)
                resolved = None
            if resolved:
                canonical = normalize_url(resolved) or canonical
        return canonical

    # -- helpers ----------------------------------------------------------

    def _long_enough(self, meta: dict[str, Any], slug: str) -> bool:
        minimum = self.cfg.min_duration_for(slug)
        duration = meta.get("duration")
        return not minimum or duration is None or duration >= minimum * 60

    def _metadata(self, url: str, source: str) -> dict[str, Any]:
        if url not in self._meta_cache:
            try:
                self._meta_cache[url] = self.fetch_metadata(url, source) or {}
            except Exception:
                log.exception("metadata lookup failed for %s", url)
                self._meta_cache[url] = {}
        return self._meta_cache[url]

    def _user_name(self, user_id: str) -> str | None:
        if user_id not in self._user_names:
            name = None
            if self.client is not None:
                try:
                    user = self.client.users_info(user=user_id)["user"]
                    profile = user.get("profile") or {}
                    name = profile.get("display_name") or profile.get("real_name") or user.get("name")
                except Exception as exc:
                    log.warning("users.info failed for %s: %s", user_id, exc)
            self._user_names[user_id] = name
        return self._user_names[user_id]

    def _permalink(self, channel_id: str, ts: str) -> str | None:
        if self.client is None:
            return None
        try:
            return self.client.chat_getPermalink(channel=channel_id, message_ts=ts)["permalink"]
        except Exception as exc:
            log.debug("chat.getPermalink failed: %s", exc)
            return None

    def _react(self, channel_id: str, ts: str) -> None:
        emoji = self.cfg.slack.react_emoji
        if not emoji or self.client is None:
            return
        try:
            self.client.reactions_add(channel=channel_id, timestamp=ts, name=emoji.strip(":"))
        except Exception as exc:
            if "already_reacted" not in str(exc):
                log.warning("could not add reaction: %s", exc)
