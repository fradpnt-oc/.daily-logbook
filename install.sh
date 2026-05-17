#!/bin/bash
# ── Daily Logbook — Install script ────────────────────────────────────────────
# Run once after downloading logbook-deploy.zip:
#   bash ~/Downloads/install.sh
#
# What it does:
#   1. Unpacks logbook-deploy.zip → ~/.daily-logbook
#   2. Deletes the zip from ~/Downloads
#   3. Makes deploy.sh executable
#   4. Prints next steps

set -euo pipefail

DOWNLOAD_DIR="$HOME/Downloads"
INSTALL_DIR="$HOME/.daily-logbook"
ZIP="$DOWNLOAD_DIR/logbook-deploy.zip"

echo "📦 Daily Logbook — Install"
echo "   From : $ZIP"
echo "   To   : $INSTALL_DIR"
echo ""

if [[ ! -f "$ZIP" ]]; then
  echo "❌ $ZIP not found. Please download it first."
  exit 1
fi

# Create or update install dir
mkdir -p "$INSTALL_DIR"

# Unzip — strip the top-level 'logbook/' folder so files land directly in INSTALL_DIR
unzip -q -o "$ZIP" -d /tmp/logbook-unpack
rsync -a /tmp/logbook-unpack/logbook/ "$INSTALL_DIR/"
rm -rf /tmp/logbook-unpack

# Ensure data subdirs exist
mkdir -p "$INSTALL_DIR/data/fotos" "$INSTALL_DIR/data/backups"

# Make scripts executable
chmod +x "$INSTALL_DIR/deploy.sh"

# Clean up Downloads
rm -f "$ZIP"
echo "🗑️  Removed $ZIP"

echo ""
echo "✅ Installed to $INSTALL_DIR"
echo ""
echo "Next steps:"
echo "  cd $INSTALL_DIR"
echo "  ./deploy.sh --rebuild"
echo ""
echo "Summary will be available at:"
grep WEBSERVER_URL "$INSTALL_DIR/backend/.env" | cut -d= -f2
