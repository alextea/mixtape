# Mixtape

A self-hosted Slack bot that watches channels for DJ mix links (YouTube, SoundCloud, Mixcloud, hearthis.at, Bandcamp, NTS, Vimeo, or anything [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports) and collects them into playlists you can browse, play, search and subscribe to. An optional worker downloads each mix as a tagged audio file into your music library, for example a `Mixes` folder on a NAS.

It works with any Slack workspace and any channels. Everything is set in `config.yaml` and env vars.

```
 Slack channel ──(Socket Mode)──▶  mixtape server  ──▶  web page · RSS · M3U · JSON
                                   (VPS, SQLite)
                                        ▲  │ download queue (HTTPS, token)
                                        │  ▼
                                   mixtape worker  ──▶  /volume1/music/Mixes/*.m4a
                                   (NAS, yt-dlp)
```

## What it does

- **Collects links** from new messages, thread replies and edits in the configured channels, then reacts 🎧 so people know the link was picked up.
- **Dedupes.** A `youtu.be/…?si=…` link and a `youtube.com/watch?v=…` link are the same mix, and so are SoundCloud links with `?in=…`. When someone reposts a mix, it's recorded as "also shared by" on the existing item instead of a second copy.
- **Looks up metadata** (title, artist, length, artwork) through yt-dlp, falling back to oEmbed. `min_duration_minutes` can skip single tracks, and each playlist can set its own.
- **Streaming services.** Spotify, Apple Music, Tidal and Deezer links are collected too, with their own player and a "Listen elsewhere" link to [song.link](https://song.link), which lists the same track or album on the other services. They're never downloaded: the services are DRM-protected. Their players play 30-second previews unless you're signed in to that service.
- **Web page** for each playlist with in-page players, search, and filters by source and by who shared the mix.
- **RSS feed** (`/p/<slug>/feed.xml`) and **M3U** (`/p/<slug>.m3u`, which plays in VLC and mpv) for each playlist, plus a **JSON API** (`/api/...`).
- **Backfill.** `mixtape backfill` imports a channel's history.
- **Downloads (optional).** A worker claims queued mixes, saves them as tagged audio files with cover art, and reports back, so the page shows "✓ in library". A crashed worker's jobs are re-queued when their lease expires, and failures retry with backoff.

## Set up

### 1. Create the Slack app

1. Go to <https://api.slack.com/apps>, then **Create New App** → **From a manifest**, pick your workspace and paste [`slack-app-manifest.yaml`](slack-app-manifest.yaml).
2. **Basic Information** → **App-Level Tokens** → **Generate**, with the scope `connections:write`. This is your `SLACK_APP_TOKEN` (`xapp-…`).
3. **Install App** → install it to the workspace. If your workspace needs admin approval, request it here. The **Bot User OAuth Token** is your `SLACK_BOT_TOKEN` (`xoxb-…`).
4. Get each channel's ID: open the channel, click its name, and the ID (`C…`) is at the bottom.
   - The bot joins public channels by itself.
   - For a private channel, run `/invite @Mixtape` in it.

Socket Mode uses an outbound connection, so Slack needs no public URL.

### 2. Configure

```sh
cp config.example.yaml config.yaml   # set playlists → channels, web.base_url
cp .env.example .env                 # tokens and passwords
```

Generate tokens for `MIXTAPE_WORKER_TOKEN` and `MIXTAPE_ACCESS_KEY` with `mixtape token` (or `openssl rand -base64 32`).

The links come from a private group, so protect the web UI:
- `MIXTAPE_WEB_USERNAME`/`MIXTAPE_WEB_PASSWORD` turn on basic auth.
- `MIXTAPE_ACCESS_KEY` also lets in `?key=…` links.
- Feed links on the page carry the key, so you can paste them into a feed reader.

### 3. Run the server (VPS)

Point a DNS record at the VPS, set `MIXTAPE_DOMAIN` in `.env`, then:

```sh
docker compose -f deploy/docker-compose.server.yml --env-file .env up -d --build
docker compose -f deploy/docker-compose.server.yml exec mixtape mixtape backfill --since 2024-01-01   # optional
```

Caddy gets a TLS certificate automatically.

#### Or run the server on Railway

Railway builds the `Dockerfile` and provides HTTPS and a domain, so you don't need Caddy. [`railway.json`](railway.json) sets the health check and keeps the service to one replica. One copy only, because SQLite and the Slack connection can't be shared.

1. Create a project and service, then add a volume mounted at `/data` for the database:
   ```sh
   railway init --name mixtape
   railway add --service mixtape
   railway volume add --mount-path /data
   railway domain
   ```
2. Set `RAILWAY_RUN_UID=0` so the app can write to the volume. Railway mounts it as root, and the image runs as a normal user.
3. Set `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `MIXTAPE_ACCESS_KEY` and `MIXTAPE_WORKER_TOKEN` as variables. The port and the base URL for feed links come from Railway automatically.
4. Upload your config and deploy:
   ```sh
   scripts/push-railway-config.sh        # add --dry-run to preview
   railway up --service mixtape
   ```

Railway has no config file mount, so the server reads the whole config from the `MIXTAPE_CONFIG_YAML` variable. **After editing `config.yaml`, for example to add channels, run `scripts/push-railway-config.sh` again.** It checks the config is valid and leaves out the parts Railway provides itself (the token placeholders, database path, worker settings, and web host, port and URL). Railway then redeploys, and the bot joins any new public channels. To collect a new channel's older messages, backfill just that channel:

```sh
railway ssh --service mixtape -- mixtape backfill --since 2024-01-01 --channel C0123ABCD
```

### 4. Run the download worker (NAS), optional

1. Set `download.enabled: true` in the server's `config.yaml` and restart the server. From then on, new items are queued. To queue everything collected before that, run `mixtape requeue`.
   - A playlist's own `download` setting overrides the global one. `download: false` keeps a playlist out of downloads, for example links to releases for sale or live streams. `download: true` downloads just that playlist while `download.enabled` stays off.
   - The server only gives the worker mixes from playlists that download, and `requeue` skips the others. So switching a playlist off stops its downloads even if some were already queued.
2. On the NAS, copy the repo and a `.env` with these settings:
   - `MIXTAPE_SERVER_URL`
   - `MIXTAPE_WORKER_TOKEN`, the same value as on the server
   - `MIXTAPE_MIXES_DIR`, the host path of your Mixes share
   - `PUID`/`PGID`, the user that owns that share
3. Start it:

```sh
docker compose -f deploy/docker-compose.worker.yml --env-file .env up -d --build
```

Files are named `Artist - Title [id].m4a` and get cover art and chapters where the source has them. Each mix is tagged as its own album, so music libraries like Plex and Navidrome list an artist's mixes side by side:

| Tag | Value |
|---|---|
| album | the mix's title |
| artist, album artist | the site's artist credit, or the uploader if there isn't one |
| grouping | the playlist's name |
| genre | `DJ Mix` |
| comment | the source URL |

Downloads are set in `config.yaml` under `download`. To use a config file with the worker, mount it at `/config/config.yaml`.

- **Filenames:** `filename_template` is a [yt-dlp output template](https://github.com/yt-dlp/yt-dlp#output-template). Use `%(mix_artist)s` for the artist the file is tagged with, so names always match the tags. SoundCloud mixes are often uploaded by a club or radio account, so `%(uploader)s` can differ. `"%(mix_artist)s/%(title)s [%(id)s].%(ext)s"` gives a folder for each artist.
- **Temp folder:** set `temp_dir` to download and process mixes there and move only finished files into `output_dir`. That way music apps never see half-finished files, partial downloads or loose cover images. Use a local disk if `output_dir` is a network share.
- **Subfolders:** `output_dir` can contain `{playlist}`, for a folder for each playlist.
- **Album tag:** `album_tag: playlist` uses the playlist's name as the album instead.
- **Format:** `format` and `audio_codec` choose what's downloaded and what it's converted to (m4a by default).
- **Archive:** the worker records what it has downloaded in `archive_file`, so a mix is never downloaded twice. By default it's a hidden file in `output_dir`. Set it to a path outside your library if your music app shows hidden files.

The worker is meant to run at home. YouTube often blocks downloads from datacenter IPs ("Sign in to confirm you're not a bot"), and running on the NAS means nothing has to be synced. If YouTube blocks the worker anyway, export cookies from a logged-in browser to `cookies.txt` and set `download.cookies_file`. The worker only makes outbound requests to the server, so it needs no open ports on the NAS.

## Run without Docker

You need Python 3.11 or newer. For the download worker you also need [ffmpeg](https://ffmpeg.org/) on your `PATH` (`brew install ffmpeg` on macOS).

### 1. Set up a virtual environment (once)

A virtual environment keeps Mixtape's dependencies separate from the rest of your system. From the repo folder:

```sh
python3 -m venv .venv                  # creates the environment in ./.venv
.venv/bin/pip install -e '.[dev]'      # installs Mixtape and its dependencies into it
```

This also creates the `mixtape` command at `.venv/bin/mixtape`. There's no separate executable to build. Because the install is editable (`-e`), changes to the code take effect without reinstalling. After pulling changes that add dependencies, run the `pip install` line again.

### 2. Run commands

Activate the environment once per terminal session, then use `mixtape` directly:

```sh
source .venv/bin/activate              # your prompt now starts with (.venv)
mixtape --help
deactivate                             # when you're done
```

Or skip activating and call the command by its path: `.venv/bin/mixtape --help`.

| Command | What it does |
|---|---|
| `mixtape server` | Slack listener + web app on :8080 (`--no-slack` for the web app only) |
| `mixtape worker [--once]` | Download queued mixes |
| `mixtape backfill --since 2024-06-01 [--channel C0123] [--react]` | Import links from channel history |
| `mixtape refresh [--all]` | Fill in missing titles, lengths and artwork, and resolve share short links |
| `mixtape requeue [--failed-only] [--playlist mixes]` | Queue items for download |
| `mixtape token` | Print a random value for `MIXTAPE_WORKER_TOKEN` / `MIXTAPE_ACCESS_KEY` |
| `pytest` | Run the tests |

Commands read `./config.yaml` by default. Pass `-c path/to/config.yaml` to use another file.

### Commands against a deployed server

`backfill`, `refresh` and `requeue` change the database, so run them where the database lives, not on your laptop. Inside the Docker image `mixtape` is already on the path, with no venv:

```sh
# Docker Compose
docker compose -f deploy/docker-compose.server.yml exec mixtape mixtape refresh

# Railway: use `railway ssh`, which runs inside the container.
# (`railway run` runs on your machine and would use a local database.)
railway ssh --service mixtape -- mixtape refresh
```

## Notes

- yt-dlp has to keep up with site changes, so rebuild the images now and then (`--build`) to get the newest one.
- Bandcamp, NTS and other links without an embed player show as plain links. They still download.
- The same release shared from two streaming services (say, Spotify and Apple Music) shows as two items. Matching across services needs song.link's API, which now needs a key.
- Data is one SQLite file (`/data/mixtape.db` in the container). Back it up however you back up files.
