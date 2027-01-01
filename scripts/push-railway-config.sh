#!/usr/bin/env bash
# Copy config.yaml into the Railway variable MIXTAPE_CONFIG_YAML, which the
# server reads instead of a file. Railway redeploys the service afterwards.
#
# The config is validated first, and parts Railway supplies itself or that
# belong elsewhere are left out: token placeholders (set tokens as their own
# variables), database (the image's /data volume), worker settings (they live
# on the NAS) and web host, port and base_url (Railway's PORT and domain).
#
# Usage: scripts/push-railway-config.sh [--dry-run] [--service NAME] [CONFIG]
#   --dry-run       show what would be uploaded, change nothing
#   --service NAME  Railway service (default: mixtape, or $RAILWAY_SERVICE)
#   CONFIG          config file (default: config.yaml)
set -euo pipefail

cd "$(dirname "$0")/.."

dry_run=false
service="${RAILWAY_SERVICE:-mixtape}"
config="config.yaml"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) dry_run=true ;;
    --service) service="$2"; shift ;;
    -h|--help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) config="$1" ;;
  esac
  shift
done

python=".venv/bin/python"
if [[ ! -x "$python" ]]; then
  echo "No virtual environment found. Set one up first (see README: Run without Docker)." >&2
  exit 1
fi
if ! $dry_run && ! command -v railway >/dev/null; then
  echo "The Railway CLI isn't installed: https://docs.railway.com/cli" >&2
  exit 1
fi

# Validate with Mixtape's own loader, then print the trimmed YAML on stdout
# and a summary on stderr.
trimmed=$("$python" - "$config" <<'PY'
import sys

import yaml

from mixtape.config import load_config

path = sys.argv[1]
try:
    cfg = load_config(path, env={})
except Exception as exc:
    sys.exit(f"{path} is not valid: {exc}")
if not cfg.playlists:
    sys.exit(f"{path} has no playlists: nothing would be collected")

data = yaml.safe_load(open(path)) or {}
data.pop("database", None)
data.pop("worker", None)
for key in ("bot_token", "app_token"):
    (data.get("slack") or {}).pop(key, None)
for key in ("base_url", "port", "host"):
    (data.get("web") or {}).pop(key, None)
print(yaml.safe_dump(data, sort_keys=False, allow_unicode=True).strip())

for p in cfg.playlists:
    print(f"  {p.name} ({p.slug}): {', '.join(p.channels) or 'no channels'}", file=sys.stderr)
PY
)

if $dry_run; then
  echo "Would set MIXTAPE_CONFIG_YAML on service '$service' to:" >&2
  echo "$trimmed"
  exit 0
fi

printf '%s\n' "$trimmed" | railway variables --service "$service" --set-from-stdin MIXTAPE_CONFIG_YAML
echo "Updated MIXTAPE_CONFIG_YAML on '$service'. Railway is redeploying it." >&2
echo "Check it reconnected: railway logs --service $service --deployment" >&2
