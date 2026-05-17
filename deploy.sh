#!/bin/bash
# ── Daily Logbook — deploy script ─────────────────────────────────────────────
# Usage:
#   ./deploy.sh            — restart containers (no rebuild)
#   ./deploy.sh --rebuild  — rebuild image then restart
#   ./deploy.sh --logs     — tail logs after deploy
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

REBUILD=false
LOGS=false
for arg in "$@"; do
  case $arg in
    --rebuild) REBUILD=true ;;
    --logs)    LOGS=true ;;
  esac
done

echo "🗓️  Daily Logbook — Deploy  $(date '+%Y-%m-%d %H:%M:%S')"

# Ensure data directories exist
mkdir -p data/fotos data/backups
touch data/summary.html   # nginx needs the file to exist on first boot

if $REBUILD; then
  echo "🏗️  Rebuilding image..."
  docker compose build --no-cache logbook-backend
fi

echo "♻️  Restarting containers..."
docker compose down --remove-orphans
docker compose up -d

echo ""
echo "✅ Running containers:"
docker compose ps

echo ""
echo "🔗 Summary URL: $(grep WEBSERVER_URL backend/.env | cut -d= -f2)"

if $LOGS; then
  echo ""
  echo "📋 Logs (Ctrl+C to exit):"
  docker compose logs -f
fi
