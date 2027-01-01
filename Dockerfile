FROM denoland/deno:bin AS deno

FROM python:3.12-slim
# yt-dlp needs a JavaScript runtime to solve YouTube's challenges.
COPY --from=deno /deno /usr/local/bin/deno

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
# yt-dlp breaks whenever sites change: always take the newest at build time.
RUN pip install --no-cache-dir . \
 && pip install --no-cache-dir -U "yt-dlp[default,curl-cffi]"

ENV MIXTAPE_CONFIG=/config/config.yaml \
    MIXTAPE_DATABASE=/data/mixtape.db \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 1000 mixtape && mkdir -p /data /config && chown mixtape /data
USER mixtape

ENTRYPOINT ["mixtape"]
CMD ["server"]
