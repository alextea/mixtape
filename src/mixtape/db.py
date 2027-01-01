"""SQLite storage for playlist items, who shared them, and the download queue."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

from .links import STREAMING_SOURCES

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id              INTEGER PRIMARY KEY,
    playlist_slug   TEXT NOT NULL,
    canonical_url   TEXT NOT NULL,
    source          TEXT NOT NULL,
    title           TEXT,
    uploader        TEXT,
    duration        INTEGER,
    thumbnail       TEXT,
    posted_by       TEXT,
    posted_by_name  TEXT,
    posted_at       REAL NOT NULL,
    channel_id      TEXT,
    message_ts      TEXT,
    slack_permalink TEXT,
    download_status TEXT NOT NULL DEFAULT 'none',
    attempts        INTEGER NOT NULL DEFAULT 0,
    lease_expires   REAL,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    claimed_by      TEXT,
    file_path       TEXT,
    error           TEXT,
    created_at      REAL NOT NULL,
    UNIQUE (playlist_slug, canonical_url)
);
CREATE INDEX IF NOT EXISTS items_playlist_posted ON items (playlist_slug, posted_at DESC);
CREATE INDEX IF NOT EXISTS items_download ON items (download_status, next_attempt_at);

CREATE TABLE IF NOT EXISTS shares (
    id          INTEGER PRIMARY KEY,
    item_id     INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    user_id     TEXT,
    user_name   TEXT,
    channel_id  TEXT NOT NULL,
    message_ts  TEXT NOT NULL,
    posted_at   REAL NOT NULL,
    permalink   TEXT,
    UNIQUE (item_id, channel_id, message_ts)
);
CREATE INDEX IF NOT EXISTS shares_item ON shares (item_id);
"""

DOWNLOAD_STATUSES = ("none", "pending", "claimed", "done", "failed")


@dataclass
class Share:
    user_id: str | None
    user_name: str | None
    channel_id: str
    message_ts: str
    posted_at: float
    permalink: str | None = None


class Database:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def _tx(self) -> "_Tx":
        return _Tx(self)

    # -- reads -------------------------------------------------------------

    def find_item(self, playlist_slug: str, canonical_url: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM items WHERE playlist_slug = ? AND canonical_url = ?",
                (playlist_slug, canonical_url),
            ).fetchone()
        return dict(row) if row else None

    def get_item(self, item_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None

    def list_items(
        self,
        playlist_slug: str,
        *,
        source: str | None = None,
        poster: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM items WHERE playlist_slug = ?"
        args: list[Any] = [playlist_slug]
        if source:
            sql += " AND source = ?"
            args.append(source)
        if poster:
            sql += " AND id IN (SELECT item_id FROM shares WHERE user_name = ? OR user_id = ?)"
            args += [poster, poster]
        if query:
            sql += " AND (title LIKE ? OR uploader LIKE ? OR canonical_url LIKE ?)"
            like = f"%{query}%"
            args += [like, like, like]
        sql += " ORDER BY posted_at DESC, id DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._lock:
            rows = [dict(r) for r in self._conn.execute(sql, args)]
            for row in rows:
                row["shares"] = [
                    dict(s)
                    for s in self._conn.execute(
                        "SELECT * FROM shares WHERE item_id = ? ORDER BY posted_at", (row["id"],)
                    )
                ]
        return rows

    def playlist_stats(self, playlist_slug: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS count, MAX(posted_at) AS latest, "
                "SUM(download_status = 'done') AS downloaded FROM items WHERE playlist_slug = ?",
                (playlist_slug,),
            ).fetchone()
            sources = [
                r[0]
                for r in self._conn.execute(
                    "SELECT source FROM items WHERE playlist_slug = ? GROUP BY source ORDER BY COUNT(*) DESC",
                    (playlist_slug,),
                )
            ]
            posters = [
                r[0]
                for r in self._conn.execute(
                    "SELECT s.user_name FROM shares s JOIN items i ON i.id = s.item_id "
                    "WHERE i.playlist_slug = ? AND s.user_name IS NOT NULL "
                    "GROUP BY s.user_name ORDER BY COUNT(*) DESC",
                    (playlist_slug,),
                )
            ]
        return {
            "count": row["count"] or 0,
            "latest": row["latest"],
            "downloaded": row["downloaded"] or 0,
            "sources": sources,
            "posters": posters,
        }

    # -- writes ------------------------------------------------------------

    def add_item(
        self,
        *,
        playlist_slug: str,
        canonical_url: str,
        source: str,
        share: Share,
        metadata: dict[str, Any] | None = None,
        queue_download: bool = False,
    ) -> tuple[dict[str, Any], bool, bool]:
        """Insert an item (or find the existing one) and record the share.

        Returns (item, item_created, share_created).
        """
        metadata = metadata or {}
        now = time.time()
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO items (playlist_slug, canonical_url, source, title, uploader, duration,"
                " thumbnail, posted_by, posted_by_name, posted_at, channel_id, message_ts, slack_permalink,"
                " download_status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    playlist_slug,
                    canonical_url,
                    source,
                    metadata.get("title"),
                    metadata.get("uploader"),
                    metadata.get("duration"),
                    metadata.get("thumbnail"),
                    share.user_id,
                    share.user_name,
                    share.posted_at,
                    share.channel_id,
                    share.message_ts,
                    share.permalink,
                    "pending" if queue_download else "none",
                    now,
                ),
            )
            created = cur.rowcount == 1
            item = dict(
                c.execute(
                    "SELECT * FROM items WHERE playlist_slug = ? AND canonical_url = ?",
                    (playlist_slug, canonical_url),
                ).fetchone()
            )
            cur = c.execute(
                "INSERT OR IGNORE INTO shares (item_id, user_id, user_name, channel_id, message_ts, posted_at, permalink)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    item["id"],
                    share.user_id,
                    share.user_name,
                    share.channel_id,
                    share.message_ts,
                    share.posted_at,
                    share.permalink,
                ),
            )
            share_created = cur.rowcount == 1
            # A backfill can find an earlier post than the one we first saw: keep the earliest as "first shared".
            if not created and share.posted_at < item["posted_at"]:
                c.execute(
                    "UPDATE items SET posted_at = ?, posted_by = ?, posted_by_name = ?, channel_id = ?,"
                    " message_ts = ?, slack_permalink = ? WHERE id = ?",
                    (
                        share.posted_at,
                        share.user_id,
                        share.user_name,
                        share.channel_id,
                        share.message_ts,
                        share.permalink,
                        item["id"],
                    ),
                )
                item = dict(c.execute("SELECT * FROM items WHERE id = ?", (item["id"],)).fetchone())
        return item, created, share_created

    def update_metadata(self, item_id: int, metadata: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE items SET title = COALESCE(?, title), uploader = COALESCE(?, uploader),"
                " duration = COALESCE(?, duration), thumbnail = COALESCE(?, thumbnail) WHERE id = ?",
                (
                    metadata.get("title"),
                    metadata.get("uploader"),
                    metadata.get("duration"),
                    metadata.get("thumbnail"),
                    item_id,
                ),
            )

    def items_needing_refresh(self, include_complete: bool = False) -> list[dict[str, Any]]:
        """Items missing a title, length or artwork, or still keyed by a share short link."""
        sql = "SELECT * FROM items"
        if not include_complete:
            sql += (
                " WHERE title IS NULL OR duration IS NULL OR thumbnail IS NULL"
                " OR canonical_url LIKE 'https://on.soundcloud.com/%'"
            )
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql + " ORDER BY posted_at")]

    def set_canonical_url(self, item_id: int, new_url: str) -> int:
        """Re-key an item. If the playlist already has an item at new_url, merge into it
        (shares move over, the earliest share stays "first shared") and return its id."""
        with self._tx() as c:
            item = c.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if item is None or item["canonical_url"] == new_url:
                return item_id
            other = c.execute(
                "SELECT * FROM items WHERE playlist_slug = ? AND canonical_url = ?",
                (item["playlist_slug"], new_url),
            ).fetchone()
            if other is None:
                c.execute("UPDATE items SET canonical_url = ? WHERE id = ?", (new_url, item_id))
                return item_id
            c.execute(
                "INSERT OR IGNORE INTO shares (item_id, user_id, user_name, channel_id, message_ts, posted_at, permalink)"
                " SELECT ?, user_id, user_name, channel_id, message_ts, posted_at, permalink FROM shares WHERE item_id = ?",
                (other["id"], item_id),
            )
            if item["posted_at"] < other["posted_at"]:
                c.execute(
                    "UPDATE items SET posted_at = ?, posted_by = ?, posted_by_name = ?, channel_id = ?,"
                    " message_ts = ?, slack_permalink = ? WHERE id = ?",
                    (item["posted_at"], item["posted_by"], item["posted_by_name"], item["channel_id"],
                     item["message_ts"], item["slack_permalink"], other["id"]),
                )
            c.execute("DELETE FROM items WHERE id = ?", (item_id,))
            return other["id"]

    def requeue_downloads(
        self, statuses: tuple[str, ...] = ("none", "failed"), playlist_slugs: list[str] | None = None
    ) -> int:
        placeholders = ",".join("?" for _ in statuses)
        sql = (
            f"UPDATE items SET download_status = 'pending', attempts = 0, next_attempt_at = 0, error = NULL"
            f" WHERE download_status IN ({placeholders})"
            f" AND source NOT IN ({','.join('?' for _ in STREAMING_SOURCES)})"
        )
        args: list[Any] = list(statuses) + sorted(STREAMING_SOURCES)
        if playlist_slugs is not None:
            if not playlist_slugs:
                return 0
            sql += f" AND playlist_slug IN ({','.join('?' for _ in playlist_slugs)})"
            args += playlist_slugs
        with self._lock:
            return self._conn.execute(sql, args).rowcount

    # -- download queue ----------------------------------------------------

    def claim_download(
        self,
        worker_id: str,
        lease_seconds: float,
        now: float | None = None,
        playlist_slugs: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Lease the oldest download that is pending, or whose previous lease has expired.

        playlist_slugs limits claims to those playlists (None: any playlist), so items queued
        before a playlist's downloads were switched off are left alone.
        """
        now = time.time() if now is None else now
        if playlist_slugs is not None and not playlist_slugs:
            return None
        sql = (
            "SELECT id FROM items WHERE"
            " ((download_status = 'pending' AND next_attempt_at <= ?)"
            " OR (download_status = 'claimed' AND lease_expires < ?))"
        )
        args: list[Any] = [now, now]
        if playlist_slugs is not None:
            sql += f" AND playlist_slug IN ({','.join('?' for _ in playlist_slugs)})"
            args += playlist_slugs
        with self._tx() as c:
            row = c.execute(sql + " ORDER BY posted_at ASC, id ASC LIMIT 1", args).fetchone()
            if not row:
                return None
            c.execute(
                "UPDATE items SET download_status = 'claimed', lease_expires = ?, claimed_by = ?,"
                " attempts = attempts + 1 WHERE id = ?",
                (now + lease_seconds, worker_id, row["id"]),
            )
            return dict(c.execute("SELECT * FROM items WHERE id = ?", (row["id"],)).fetchone())

    def complete_download(
        self,
        item_id: int,
        *,
        success: bool,
        file_path: str | None = None,
        error: str | None = None,
        max_attempts: int = 5,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        now = time.time() if now is None else now
        with self._tx() as c:
            row = c.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                return None
            if success:
                c.execute(
                    "UPDATE items SET download_status = 'done', file_path = COALESCE(?, file_path), error = NULL,"
                    " lease_expires = NULL WHERE id = ?",
                    (file_path, item_id),
                )
            elif row["attempts"] >= max_attempts:
                c.execute(
                    "UPDATE items SET download_status = 'failed', error = ?, lease_expires = NULL WHERE id = ?",
                    (error, item_id),
                )
            else:
                backoff = min(60 * 2 ** row["attempts"], 24 * 3600)
                c.execute(
                    "UPDATE items SET download_status = 'pending', error = ?, lease_expires = NULL,"
                    " next_attempt_at = ? WHERE id = ?",
                    (error, now + backoff, item_id),
                )
            return dict(c.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone())


class _Tx:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self) -> sqlite3.Connection:
        self.db._lock.acquire()
        self.db._conn.execute("BEGIN IMMEDIATE")
        return self.db._conn

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.db._conn.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.db._lock.release()

