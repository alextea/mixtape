"""Download worker: claims queued mixes from the server and saves them as tagged audio files.

Run it wherever the files should end up (e.g. on the NAS). It only makes outbound HTTP
requests to the server, so it needs no open ports.
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from .config import Config

log = logging.getLogger(__name__)


def _safe_dir_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "playlist"


def ytdlp_options(cfg: Config, item: dict[str, Any]) -> dict[str, Any]:
    d = cfg.download
    playlist_dir = _safe_dir_name(item.get("playlist_name") or item.get("playlist_slug") or "")
    output_dir = Path(d.output_dir.replace("{playlist}", playlist_dir)).expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)
    archive = Path(d.archive_file).expanduser() if d.archive_file else Path(d.output_dir.replace("{playlist}", "")).expanduser() / ".mixtape-archive.txt"
    archive.parent.mkdir(parents=True, exist_ok=True)

    paths = {"home": str(output_dir)}
    if d.temp_dir:
        temp_dir = Path(d.temp_dir).expanduser()
        temp_dir.mkdir(parents=True, exist_ok=True)
        paths["temp"] = str(temp_dir)

    postprocessors: list[dict[str, Any]] = [
        {"key": "FFmpegExtractAudio", "preferredcodec": d.audio_codec, "preferredquality": "0"},
        {"key": "FFmpegMetadata", "add_metadata": True, "add_chapters": True},
    ]
    if d.audio_codec in ("m4a", "mp3", "opus", "flac", "best"):
        postprocessors.append({"key": "EmbedThumbnail"})

    opts: dict[str, Any] = {
        "format": d.format,
        # An empty template stops yt-dlp writing a set's own cover image into the library.
        "outtmpl": {"default": d.filename_template, "pl_thumbnail": ""},
        "paths": paths,
        "download_archive": str(archive),
        "noplaylist": True,
        "writethumbnail": True,
        "windowsfilenames": True,  # safe on SMB shares
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 5,
        "fragment_retries": 10,
        "postprocessors": postprocessors,
    }
    if d.cookies_file:
        opts["cookiefile"] = str(Path(d.cookies_file).expanduser())
    return opts


def download(cfg: Config, item: dict[str, Any]) -> list[str]:
    """Download one item. Returns the final paths of the files written: one for a single mix,
    one per track for a set or album, none if everything was already in the archive."""
    import yt_dlp

    with yt_dlp.YoutubeDL(ytdlp_options(cfg, item)) as ydl:
        ydl.add_post_processor(_tagger(item, cfg.download.album_tag), when="pre_process")
        info = ydl.extract_info(item["canonical_url"], download=True)
    return downloaded_files(info)


def downloaded_files(info: dict[str, Any] | None) -> list[str]:
    """Final file paths from a yt-dlp result, including each entry of a playlist (a set or album)."""
    if not info:
        return []
    if info.get("_type") == "playlist":
        return [path for entry in info.get("entries") or [] for path in downloaded_files(entry)]
    paths = [d["filepath"] for d in info.get("requested_downloads") or [] if d.get("filepath")]
    return paths[-1:] or ([info["filepath"]] if info.get("filepath") else [])


def mix_tags(info: dict[str, Any], item: dict[str, Any], album_tag: str = "title") -> dict[str, str]:
    """Tags for a downloaded mix, as yt-dlp meta_* fields (FFmpegMetadata writes them to the file).

    By default each mix is its own album, named after the mix and credited to its artist, so
    music libraries (Plex, Navidrome) list one artist's mixes together without lumping them
    into one album. The playlist name goes in the grouping tag so it isn't lost.
    """
    artist = mix_artist(info, item)
    title = info.get("title") or item.get("title")
    playlist = item.get("playlist_name") or item.get("playlist_slug") or "Mixes"
    tags = {
        "meta_album": (title if album_tag == "title" else playlist) or playlist,
        "meta_grouping": playlist,
        "meta_genre": "DJ Mix",
        "meta_comment": item["canonical_url"],
    }
    if artist:
        tags["meta_artist"] = artist
        tags["meta_album_artist"] = artist
    return tags


def mix_artist(info: dict[str, Any], item: dict[str, Any]) -> str | None:
    """The mix's artist: the site's own artist credit, else the account that uploaded it.

    Used for both the artist tags and %(mix_artist)s in filename templates, so a file's folder
    always matches its tags (SoundCloud mixes are often uploaded by a club or radio account).
    """
    artists = info.get("artists")
    if isinstance(artists, list) and artists:
        joined = ", ".join(str(a) for a in artists if a)
        if joined:
            return joined
    return info.get("artist") or info.get("uploader") or info.get("channel") or item.get("uploader")


def _tagger(item: dict[str, Any], album_tag: str):
    """A yt-dlp pre-process hook that adds mix_tags() to the info dict before download."""
    from yt_dlp.postprocessor import PostProcessor

    class MixTagger(PostProcessor):
        def run(self, info):
            info.update(mix_tags(info, item, album_tag))
            # Runs before the filename is worked out, so templates can use %(mix_artist)s.
            info["mix_artist"] = mix_artist(info, item) or "Unknown Artist"
            return [], info

    return MixTagger()


class WorkerClient:
    def __init__(self, cfg: Config):
        if not cfg.worker.token:
            raise ValueError("MIXTAPE_WORKER_TOKEN is not set")
        self.cfg = cfg
        self.http = httpx.Client(
            base_url=cfg.worker.server_url.rstrip("/"),
            headers={"Authorization": f"Bearer {cfg.worker.token}"},
            timeout=30,
        )

    def claim(self) -> dict[str, Any] | None:
        resp = self.http.post("/api/worker/claim", json={"worker_id": self.cfg.worker.worker_id})
        if resp.status_code == 204:
            return None
        resp.raise_for_status()
        return resp.json()

    def report(self, item_id: int, *, success: bool, file_path: str | None = None, error: str | None = None) -> None:
        resp = self.http.post(
            f"/api/worker/items/{item_id}/result",
            json={"success": success, "file_path": file_path, "error": error},
        )
        resp.raise_for_status()


def run_worker(cfg: Config, once: bool = False) -> None:
    client = WorkerClient(cfg)
    log.info("worker %s polling %s; saving to %s", cfg.worker.worker_id, cfg.worker.server_url, cfg.download.output_dir)
    while True:
        try:
            item = client.claim()
        except httpx.HTTPError as exc:
            log.warning("could not reach server: %s", exc)
            item = None
            if once:
                raise
        if item is None:
            if once:
                return
            time.sleep(cfg.worker.poll_seconds)
            continue

        label = item.get("title") or item["canonical_url"]
        log.info("downloading %s", label)
        try:
            paths = download(cfg, item)
        except Exception as exc:
            message = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            log.warning("failed %s: %s", label, message)
            _report(client, item["id"], success=False, error=message[:1000])
        else:
            if not paths:
                log.info("nothing new to save for %s: already downloaded", label)
            elif len(paths) == 1:
                log.info("saved %s", paths[0])
            else:
                log.info("saved %d files from %s, in %s", len(paths), label, os.path.dirname(paths[0]))
            # For a set, record its folder: that's where all of its files are.
            reported = paths[0] if len(paths) == 1 else (os.path.dirname(paths[0]) if paths else None)
            _report(client, item["id"], success=True, file_path=reported)


def _report(client: WorkerClient, item_id: int, **kwargs: Any) -> None:
    # If the server is briefly unreachable the lease simply expires and the job is retried.
    for attempt in range(5):
        try:
            client.report(item_id, **kwargs)
            return
        except httpx.HTTPError as exc:
            log.warning("could not report result (attempt %d): %s", attempt + 1, exc)
            time.sleep(2 ** attempt)
