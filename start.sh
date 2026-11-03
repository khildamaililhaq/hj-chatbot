#!/bin/bash
set -e

mkdir -p /data/.nanobot/workspace
mkdir -p /data/.nanobot/workspace/cron
mkdir -p /data/.nanobot/sessions

exec python /app/server.py
