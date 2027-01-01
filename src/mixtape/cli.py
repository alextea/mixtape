"""Command line: `mixtape server | worker | backfill | refresh | requeue | token`."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime

from .config import load_config
from .db import Database

log = logging.getLogger("mixtape")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mixtape", description=__doc__)
    parser.add_argument("-c", "--config", help="path to config.yaml (default: $MIXTAPE_CONFIG or ./config.yaml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("server", help="run the Slack listener and the web app")
    p.add_argument("--no-slack", action="store_true", help="web app only")

    p = sub.add_parser("worker", help="download queued mixes")
    p.add_argument("--once", action="store_true", help="exit when the queue is empty")

    p = sub.add_parser("backfill", help="import links from channel history")
    p.add_argument("--since", type=datetime.fromisoformat, help="only messages after this date (YYYY-MM-DD)")
    p.add_argument("--channel", action="append", help="channel ID (default: every configured channel)")
    p.add_argument("--react", action="store_true", help="also add the reaction emoji to old messages")

    p = sub.add_parser("refresh", help="fill in missing titles, lengths and artwork; resolve short links")
    p.add_argument("--all", action="store_true", help="re-check every item, not only incomplete ones")

    p = sub.add_parser("requeue", help="queue items for download (e.g. after enabling downloads)")
    p.add_argument("--failed-only", action="store_true")
    p.add_argument("--playlist", help="only this playlist slug (default: every playlist that downloads)")

    sub.add_parser("token", help="print a random token for MIXTAPE_WORKER_TOKEN / MIXTAPE_ACCESS_KEY")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for noisy in ("httpx", "slack_bolt", "slack_sdk"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.command == "token":
        from .web.app import generate_token

        print(generate_token())
        return 0

    cfg = load_config(args.config)

    if args.command == "worker":
        from .worker import run_worker

        run_worker(cfg, once=args.once)
        return 0

    db = Database(cfg.database)

    if args.command == "server":
        import uvicorn

        from .web.app import create_app

        if not cfg.playlists:
            log.warning("no playlists configured: nothing will be collected")
        if not args.no_slack:
            if cfg.slack.bot_token and cfg.slack.app_token:
                from .slack_listener import start_socket_mode

                start_socket_mode(cfg, db)
            else:
                log.warning("SLACK_BOT_TOKEN / SLACK_APP_TOKEN not set: running the web app only")
        uvicorn.run(create_app(cfg, db), host=cfg.web.host, port=int(cfg.web.port), log_level="warning")
        return 0

    if args.command == "backfill":
        from .slack_listener import backfill

        n = backfill(cfg, db, since=args.since, channels=args.channel, react=args.react)
        print(f"added {n} new item(s)")
        return 0

    if args.command == "refresh":
        from .refresh import refresh_items

        def progress(n: int, total: int) -> None:
            if n == 1 or n % 25 == 0 or n == total:
                log.info("refreshing %d/%d", n, total)

        stats = refresh_items(cfg, db, include_complete=args.all, progress=progress)
        print(
            f"checked {stats['checked']}, filled in {stats['updated']}, resolved {stats['resolved']} short link(s)"
            f" ({stats['merged']} merged into existing items), {stats['still_missing']} still without a title"
        )
        return 0

    if args.command == "requeue":
        statuses = ("failed",) if args.failed_only else ("none", "failed")
        slugs = cfg.download_playlists
        if args.playlist:
            if cfg.playlist(args.playlist) is None:
                print(f"no playlist called {args.playlist!r}", file=sys.stderr)
                return 1
            if args.playlist not in slugs:
                print(f"downloads are off for {args.playlist!r}: set download: true on it first", file=sys.stderr)
                return 1
            slugs = [args.playlist]
        if not slugs:
            print("no playlist has downloads switched on", file=sys.stderr)
            return 1
        n = db.requeue_downloads(statuses, slugs)
        print(f"queued {n} item(s) for download from {', '.join(slugs)}")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
