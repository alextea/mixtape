"""Fill in metadata gaps on existing items (e.g. after a rate-limited backfill)."""

from __future__ import annotations

import logging
from typing import Any, Callable

from .config import Config
from .db import Database
from .ingest import Ingestor

log = logging.getLogger(__name__)


def refresh_items(
    cfg: Config,
    db: Database,
    *,
    include_complete: bool = False,
    ingestor: Ingestor | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    ingestor = ingestor or Ingestor(cfg, db, client=None)
    items = db.items_needing_refresh(include_complete)
    stats = {"checked": len(items), "resolved": 0, "merged": 0, "updated": 0, "still_missing": 0}
    for n, item in enumerate(items, 1):
        if progress:
            progress(n, len(items))
        item_id = item["id"]
        url = item["canonical_url"]

        canonical = ingestor.canonicalize(url) or url
        if canonical != url:
            new_id = db.set_canonical_url(item_id, canonical)
            stats["resolved"] += 1
            if new_id != item_id:
                stats["merged"] += 1
                item_id = new_id
            url = canonical

        current = db.get_item(item_id) or item
        if not include_complete and all(current.get(f) for f in ("title", "duration", "thumbnail")):
            continue
        meta: dict[str, Any] = ingestor.fetch_metadata(url, current["source"]) or {}
        if any(meta.get(f) and not current.get(f) for f in ("title", "uploader", "duration", "thumbnail")):
            db.update_metadata(item_id, meta)
            stats["updated"] += 1
        after = db.get_item(item_id) or current
        if not after.get("title"):
            stats["still_missing"] += 1
            log.info("still no title for %s", url)
    return stats
