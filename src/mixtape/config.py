"""Configuration: a YAML file, with secrets and deployment settings overridable by env vars."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from .links import DEFAULT_SOURCES


class Playlist(BaseModel):
    slug: str
    name: str
    description: str = ""
    channels: list[str] = Field(default_factory=list)  # Slack channel IDs, e.g. C0123ABCD
    # Download this playlist's mixes? Unset: follow download.enabled.
    download: bool | None = None
    # Skip links shorter than this. Unset: follow the top-level min_duration_minutes.
    min_duration_minutes: float | None = None

    @field_validator("slug")
    @classmethod
    def _slug_ok(cls, v: str) -> str:
        if not v or not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError("playlist slug may only contain letters, numbers, - and _")
        return v


class SlackConfig(BaseModel):
    bot_token: str | None = None  # xoxb-...
    app_token: str | None = None  # xapp-... (Socket Mode)
    react_emoji: str | None = "headphones"
    include_bot_messages: bool = False
    auto_join_public_channels: bool = True


class SourcesConfig(BaseModel):
    domains: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_SOURCES))
    any_ytdlp_supported: bool = False


class WebConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8080
    base_url: str = "http://localhost:8080"
    title: str = "Mixtape"
    # Optional protection. If username+password are set, pages need basic auth.
    # If access_key is set, ?key=<access_key> also grants access (handy for feed readers).
    username: str | None = None
    password: str | None = None
    access_key: str | None = None


class DownloadConfig(BaseModel):
    enabled: bool = False
    output_dir: str = "./downloads"  # may contain {playlist}
    format: str = "bestaudio[ext=m4a]/bestaudio/best"
    audio_codec: str = "m4a"  # m4a, mp3, opus, flac, or "best" to keep the original
    # %(mix_artist)s is the artist the file is tagged with: the site's artist, else the uploader.
    filename_template: str = "%(mix_artist)s - %(title)s [%(id)s].%(ext)s"
    # Download and process here, then move only the finished file into output_dir,
    # so half-finished files never appear in a music library. Unset: work in output_dir.
    temp_dir: str | None = None
    # Album tag: the mix's own title (each mix is its own album, grouped under its artist)
    # or the playlist's name (every mix in one album per artist).
    album_tag: Literal["title", "playlist"] = "title"
    cookies_file: str | None = None
    archive_file: str | None = None  # defaults to <output_dir>/.mixtape-archive.txt
    lease_minutes: int = 180
    max_attempts: int = 5


class WorkerConfig(BaseModel):
    server_url: str = "http://localhost:8080"
    token: str | None = None
    poll_seconds: int = 60
    worker_id: str = Field(default_factory=lambda: os.uname().nodename)


class Config(BaseModel):
    database: str = "./mixtape.db"
    min_duration_minutes: float = 0
    playlists: list[Playlist] = Field(default_factory=list)
    slack: SlackConfig = Field(default_factory=SlackConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    download: DownloadConfig = Field(default_factory=DownloadConfig)
    worker: WorkerConfig = Field(default_factory=WorkerConfig)

    def playlists_for_channel(self, channel_id: str) -> list[Playlist]:
        return [p for p in self.playlists if channel_id in p.channels]

    def playlist(self, slug: str) -> Playlist | None:
        return next((p for p in self.playlists if p.slug == slug), None)

    def downloads_enabled(self, slug: str) -> bool:
        playlist = self.playlist(slug)
        if playlist is None:
            return False
        return self.download.enabled if playlist.download is None else playlist.download

    def min_duration_for(self, slug: str) -> float:
        """Shortest link, in minutes, that a playlist accepts (0: any length)."""
        playlist = self.playlist(slug)
        if playlist is None or playlist.min_duration_minutes is None:
            return self.min_duration_minutes
        return playlist.min_duration_minutes

    @property
    def download_playlists(self) -> list[str]:
        """Slugs of the playlists whose mixes are downloaded."""
        return [p.slug for p in self.playlists if self.downloads_enabled(p.slug)]

    @property
    def watched_channels(self) -> set[str]:
        return {c for p in self.playlists for c in p.channels}


# env var -> (section, key). Section None means top level.
ENV_OVERRIDES: dict[str, tuple[str | None, str]] = {
    "MIXTAPE_DATABASE": (None, "database"),
    "SLACK_BOT_TOKEN": ("slack", "bot_token"),
    "SLACK_APP_TOKEN": ("slack", "app_token"),
    "MIXTAPE_BASE_URL": ("web", "base_url"),
    "MIXTAPE_PORT": ("web", "port"),
    "MIXTAPE_WEB_USERNAME": ("web", "username"),
    "MIXTAPE_WEB_PASSWORD": ("web", "password"),
    "MIXTAPE_ACCESS_KEY": ("web", "access_key"),
    "MIXTAPE_WORKER_TOKEN": ("worker", "token"),
    "MIXTAPE_SERVER_URL": ("worker", "server_url"),
    "MIXTAPE_OUTPUT_DIR": ("download", "output_dir"),
    "MIXTAPE_COOKIES_FILE": ("download", "cookies_file"),
    "MIXTAPE_DOWNLOAD_ENABLED": ("download", "enabled"),
}


def load_config(path: str | os.PathLike | None = None, env: dict[str, str] | None = None) -> Config:
    env = dict(os.environ) if env is None else env
    explicit = path is not None
    p = Path(path or env.get("MIXTAPE_CONFIG") or "config.yaml")
    data: dict[str, Any] = {}
    if env.get("MIXTAPE_CONFIG_YAML") and not explicit:
        # The whole config in one variable, for hosts without file mounts (Railway, Fly, ...).
        data = yaml.safe_load(env["MIXTAPE_CONFIG_YAML"]) or {}
    elif p.exists():
        data = yaml.safe_load(p.read_text()) or {}
    elif explicit:
        raise FileNotFoundError(f"config file not found: {p}")
    # Otherwise run on defaults + env vars (enough for a download worker).

    for var, (section, key) in ENV_OVERRIDES.items():
        if env.get(var):
            target = data if section is None else data.setdefault(section, {}) or {}
            if section is not None:
                data[section] = target
            target[key] = env[var]

    # Platform conventions, used only when nothing more specific is set.
    web = data.setdefault("web", {}) or {}
    data["web"] = web
    if env.get("PORT") and not env.get("MIXTAPE_PORT"):
        web["port"] = env["PORT"]
    if env.get("RAILWAY_PUBLIC_DOMAIN") and not env.get("MIXTAPE_BASE_URL") and "base_url" not in web:
        web["base_url"] = f"https://{env['RAILWAY_PUBLIC_DOMAIN']}"
    return Config.model_validate(data)
