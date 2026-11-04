#!/bin/bash
set -e

mkdir -p /data/.nanobot/workspace
mkdir -p /data/.nanobot/workspace/cron
mkdir -p /data/.nanobot/sessions

# Seed the agent workspace with the Jasmine CS profile on first boot.
# Existing files are never overwritten, so edits made in the admin panel or the
# nanobot WebUI always win over the shipped defaults.
if [ "${SEED_WORKSPACE:-true}" = "true" ] && [ -d /app/seed/workspace ]; then
  shopt -s globstar nullglob
  for src in /app/seed/workspace/**/*; do
    [ -f "$src" ] || continue
    rel="${src#/app/seed/workspace/}"
    target="/data/.nanobot/workspace/$rel"
    if [ ! -e "$target" ]; then
      mkdir -p "$(dirname "$target")"
      cp "$src" "$target"
      echo "Seeded $target"
    fi
  done
fi

chmod +x /data/.nanobot/workspace/tools/erp.py 2>/dev/null || true

exec python /app/server.py
