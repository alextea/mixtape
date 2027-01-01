"""Slack side: a Socket Mode listener for live messages, and a history backfill."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk import WebClient

from .config import Config
from .db import Database
from .ingest import Ingestor

log = logging.getLogger(__name__)


def build_app(cfg: Config, db: Database, *, verify_token: bool = True, ingestor: Ingestor | None = None) -> tuple[App, Ingestor]:
    if not cfg.slack.bot_token:
        raise ValueError("SLACK_BOT_TOKEN is not set")
    app = App(token=cfg.slack.bot_token, token_verification_enabled=verify_token)
    ingestor = ingestor or Ingestor(cfg, db, app.client)
    # Metadata lookups can take a few seconds; keep them off Bolt's event threads.
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ingest")
    watched = cfg.watched_channels

    @app.event("message")
    def on_message(event: dict[str, Any]) -> None:
        if event.get("channel") not in watched:
            return

        def work() -> None:
            try:
                ingestor.handle_event(event)
            except Exception:
                log.exception("failed to handle message %s", event.get("ts"))

        pool.submit(work)

    return app, ingestor


def join_channels(cfg: Config, client: WebClient) -> None:
    """Join the configured public channels so the bot receives their messages."""
    for channel in sorted(cfg.watched_channels):
        try:
            client.conversations_join(channel=channel)
            log.info("joined channel %s", channel)
        except Exception as exc:
            # Private channels can't be joined this way: someone has to /invite the bot.
            log.warning("could not join %s (invite the bot with /invite if it's private): %s", channel, exc)


def start_socket_mode(cfg: Config, db: Database) -> SocketModeHandler:
    if not cfg.slack.app_token:
        raise ValueError("SLACK_APP_TOKEN is not set (needed for Socket Mode)")
    app, _ = build_app(cfg, db)
    if cfg.slack.auto_join_public_channels:
        join_channels(cfg, app.client)
    handler = SocketModeHandler(app, cfg.slack.app_token)
    handler.connect()  # non-blocking: runs in background threads
    log.info("connected to Slack (Socket Mode), watching %d channel(s)", len(cfg.watched_channels))
    return handler


def backfill(
    cfg: Config,
    db: Database,
    *,
    since: datetime | None = None,
    channels: list[str] | None = None,
    react: bool = False,
    client: WebClient | None = None,
) -> int:
    """Import links from channel history (and thread replies). Returns the number of new items."""
    client = client or WebClient(token=cfg.slack.bot_token)
    ingestor = Ingestor(cfg, db, client)
    oldest = str(since.replace(tzinfo=since.tzinfo or timezone.utc).timestamp()) if since else "0"
    total = 0
    for channel in channels or sorted(cfg.watched_channels):
        log.info("backfilling %s since %s", channel, since.date() if since else "the beginning")
        cursor = None
        while True:
            resp = client.conversations_history(channel=channel, oldest=oldest, limit=200, cursor=cursor)
            for message in resp.get("messages", []):
                total += len(ingestor.handle_message(channel, message, react=react))
                if message.get("reply_count"):
                    total += _backfill_thread(client, ingestor, channel, message["ts"], react)
            cursor = (resp.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
    return total


def _backfill_thread(client: WebClient, ingestor: Ingestor, channel: str, thread_ts: str, react: bool) -> int:
    total = 0
    cursor = None
    while True:
        resp = client.conversations_replies(channel=channel, ts=thread_ts, limit=200, cursor=cursor)
        for message in resp.get("messages", []):
            if message.get("ts") == thread_ts:
                continue  # the parent, already handled
            total += len(ingestor.handle_message(channel, message, react=react))
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return total
