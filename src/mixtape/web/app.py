"""Web UI, feeds, JSON API, and the download-worker API."""

from __future__ import annotations

import base64
import hmac
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from ..config import Config, Playlist
from ..db import Database
from ..feeds import build_m3u, build_rss, format_duration, item_title
from ..links import STREAMING_SOURCES, streaming_kind, youtube_id

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
PAGE_SIZE = 50


def embed_url(item: dict[str, Any]) -> str | None:
    url = item["canonical_url"]
    source = item["source"]
    if source == "youtube":
        vid = youtube_id(url)
        return f"https://www.youtube-nocookie.com/embed/{vid}?autoplay=1" if vid else None
    if source == "soundcloud":
        return f"https://w.soundcloud.com/player/?url={quote(url, safe='')}&auto_play=true&visual=false"
    if source == "mixcloud":
        path = urlsplit(url).path
        return f"https://www.mixcloud.com/widget/iframe/?hide_cover=1&light=1&autoplay=1&feed={quote(path, safe='')}"
    if source == "vimeo":
        vid = urlsplit(url).path.strip("/").split("/")[-1]
        return f"https://player.vimeo.com/video/{vid}?autoplay=1" if vid.isdigit() else None
    kind = streaming_kind(url) if source in STREAMING_SOURCES else None
    if kind:
        what, item_id = kind
        if source == "spotify":
            return f"https://open.spotify.com/embed/{what}/{item_id}"
        if source == "apple_music":
            return f"https://embed.music.apple.com/{what}/{item_id}"
        if source == "tidal":
            return f"https://embed.tidal.com/{what}s/{item_id}"
        if source == "deezer":
            return f"https://widget.deezer.com/widget/auto/{what}/{item_id}"
    return None


# Player heights in pixels; None means a 16:9 video.
SINGLE_HEIGHTS = {"soundcloud": 166, "mixcloud": 120, "spotify": 152, "apple_music": 175, "tidal": 120, "deezer": 150}
LIST_HEIGHTS = {"spotify": 352, "apple_music": 450, "tidal": 300, "deezer": 300}  # albums and playlists


def embed_height(item: dict[str, Any]) -> int | None:
    source = item["source"]
    kind = streaming_kind(item["canonical_url"]) if source in STREAMING_SOURCES else None
    if kind and kind[0] in ("album", "playlist", "mix", "show"):
        return LIST_HEIGHTS.get(source)
    return SINGLE_HEIGHTS.get(source)


def listen_elsewhere_url(item: dict[str, Any]) -> str | None:
    """song.link's page for a streaming link: the same track or album on every other service."""
    return f"https://song.link/{item['canonical_url']}" if item["source"] in STREAMING_SOURCES else None


SOURCE_LABELS = {"apple_music": "Apple Music", "youtube": "YouTube", "soundcloud": "SoundCloud", "nts": "NTS",
                 "hearthis": "hearthis.at"}


def source_label(source: str) -> str:
    return SOURCE_LABELS.get(source) or source.replace("_", " ").title()


def _ts(value: float | None) -> str:
    if not value:
        return ""
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%d %b %Y")


TEMPLATES.env.filters["duration"] = format_duration
TEMPLATES.env.filters["date"] = _ts
TEMPLATES.env.globals["item_title"] = item_title
TEMPLATES.env.globals["embed_url"] = embed_url
TEMPLATES.env.globals["embed_height"] = embed_height
TEMPLATES.env.globals["listen_elsewhere_url"] = listen_elsewhere_url
TEMPLATES.env.filters["source_label"] = source_label


class ClaimRequest(BaseModel):
    worker_id: str = "worker"


class ResultRequest(BaseModel):
    success: bool
    file_path: str | None = None
    error: str | None = None


def create_app(cfg: Config, db: Database) -> FastAPI:
    app = FastAPI(title=cfg.web.title, docs_url=None, redoc_url=None)
    web = cfg.web
    auth_enabled = bool(web.username and web.password) or bool(web.access_key)

    def viewer(request: Request) -> None:
        if not auth_enabled:
            return
        key = request.query_params.get("key") or request.cookies.get("mixtape_key")
        if web.access_key and key and hmac.compare_digest(key, web.access_key):
            return
        header = request.headers.get("authorization", "")
        if web.username and web.password and header.lower().startswith("basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
            except Exception:
                user = pw = ""
            if hmac.compare_digest(user, web.username) and hmac.compare_digest(pw, web.password):
                return
        headers = {"WWW-Authenticate": 'Basic realm="mixtape"'} if web.username else None
        raise HTTPException(401, "Unauthorized", headers=headers)

    def worker_auth(request: Request) -> None:
        token = cfg.worker.token
        header = request.headers.get("authorization", "")
        if not token or not hmac.compare_digest(header, f"Bearer {token}"):
            raise HTTPException(401, "Invalid worker token")

    def get_playlist(slug: str) -> Playlist:
        playlist = cfg.playlist(slug)
        if not playlist:
            raise HTTPException(404, "No such playlist")
        return playlist

    def key_suffix(request: Request) -> str:
        """Carry ?key= into generated feed links so feed readers can use them."""
        key = request.query_params.get("key") or request.cookies.get("mixtape_key")
        return f"?{urlencode({'key': key})}" if key and web.access_key else ""

    def remember_key(request: Request, response: Response) -> None:
        key = request.query_params.get("key")
        if key and web.access_key and hmac.compare_digest(key, web.access_key):
            response.set_cookie("mixtape_key", key, httponly=True, samesite="lax", max_age=365 * 86400)

    # -- pages -----------------------------------------------------------

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(viewer)])
    def index(request: Request) -> Response:
        playlists = [{"playlist": p, "stats": db.playlist_stats(p.slug)} for p in cfg.playlists]
        resp = TEMPLATES.TemplateResponse(
            request, "index.html", {"title": web.title, "playlists": playlists, "key": key_suffix(request)}
        )
        remember_key(request, resp)
        return resp

    # Registered before /p/{slug}, which would otherwise swallow "<slug>.m3u".
    @app.get("/p/{slug}.m3u", dependencies=[Depends(viewer)])
    def playlist_m3u(slug: str) -> Response:
        get_playlist(slug)
        items = db.list_items(slug, limit=100_000)
        return PlainTextResponse(
            build_m3u(items),
            media_type="audio/x-mpegurl",
            headers={"Content-Disposition": f'attachment; filename="{slug}.m3u"'},
        )

    @app.get("/p/{slug}", response_class=HTMLResponse, dependencies=[Depends(viewer)])
    def playlist_page(
        request: Request,
        slug: str,
        source: str | None = None,
        poster: str | None = None,
        q: str | None = None,
        page: int = 1,
    ) -> Response:
        playlist = get_playlist(slug)
        page = max(page, 1)
        items = db.list_items(
            slug, source=source, poster=poster, query=q, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE
        )
        has_next = len(items) > PAGE_SIZE
        filters = {k: v for k, v in {"source": source, "poster": poster, "q": q}.items() if v}
        resp = TEMPLATES.TemplateResponse(
            request,
            "playlist.html",
            {
                "title": web.title,
                "playlist": playlist,
                "items": items[:PAGE_SIZE],
                "stats": db.playlist_stats(slug),
                "filters": filters,
                "page": page,
                "has_next": has_next,
                # qs(page=2) keeps the current filters; qs(source=None) drops one.
                "qs": lambda **kw: "?" + urlencode({k: v for k, v in {**filters, **kw}.items() if v}),
                "key": key_suffix(request),
            },
        )
        remember_key(request, resp)
        return resp

    @app.get("/p/{slug}/feed.xml", dependencies=[Depends(viewer)])
    def playlist_feed(request: Request, slug: str) -> Response:
        playlist = get_playlist(slug)
        items = db.list_items(slug, limit=100)
        base = web.base_url.rstrip("/")
        body = build_rss(
            playlist,
            items,
            page_url=f"{base}/p/{slug}",
            feed_url=f"{base}/p/{slug}/feed.xml{key_suffix(request)}",
            site_title=web.title,
        )
        return Response(body, media_type="application/rss+xml; charset=utf-8")

    # -- JSON API --------------------------------------------------------

    @app.get("/api/playlists", dependencies=[Depends(viewer)])
    def api_playlists() -> list[dict[str, Any]]:
        return [{**p.model_dump(exclude={"channels"}), **db.playlist_stats(p.slug)} for p in cfg.playlists]

    @app.get("/api/p/{slug}/items", dependencies=[Depends(viewer)])
    def api_items(
        slug: str, source: str | None = None, poster: str | None = None, q: str | None = None,
        limit: int = 100, offset: int = 0,
    ) -> list[dict[str, Any]]:
        get_playlist(slug)
        return db.list_items(slug, source=source, poster=poster, query=q, limit=min(limit, 1000), offset=offset)

    # -- worker API ------------------------------------------------------

    @app.post("/api/worker/claim", dependencies=[Depends(worker_auth)])
    def worker_claim(body: ClaimRequest) -> Response:
        item = db.claim_download(body.worker_id, cfg.download.lease_minutes * 60, playlist_slugs=cfg.download_playlists)
        if not item:
            return Response(status_code=204)
        playlist = cfg.playlist(item["playlist_slug"])
        item["playlist_name"] = playlist.name if playlist else item["playlist_slug"]
        return JSONResponse(item)

    @app.post("/api/worker/items/{item_id}/result", dependencies=[Depends(worker_auth)])
    def worker_result(item_id: int, body: ResultRequest) -> dict[str, Any]:
        item = db.complete_download(
            item_id,
            success=body.success,
            file_path=body.file_path,
            error=body.error,
            max_attempts=cfg.download.max_attempts,
        )
        if not item:
            raise HTTPException(404, "No such item")
        return {"id": item_id, "download_status": item["download_status"]}

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


def generate_token() -> str:
    return secrets.token_urlsafe(32)
