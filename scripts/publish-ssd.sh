#!/usr/bin/env bash
# Copy launchers, README, source and the saved docker image onto the SSD (idempotent).
#   scripts/publish-ssd.sh [/media/oem/SSD]
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SSD="${1:-/media/oem/SSD}"
mkdir -p "$SSD/XandPedia/"{image,app,logs,data}
docker build -q -t xandpedia:latest -f "$REPO/docker/Dockerfile" "$REPO" >/dev/null
echo "saving image ..."
docker save xandpedia:latest -o "$SSD/XandPedia/image/xandpedia-image.tar.new"
mv -f "$SSD/XandPedia/image/xandpedia-image.tar.new" "$SSD/XandPedia/image/xandpedia-image.tar"
(cd "$SSD/XandPedia/image" && sha256sum xandpedia-image.tar > xandpedia-image.tar.sha256)
# source (the Docker build context): no venv, git or caches
rsync -rt --no-perms --delete --exclude .venv --exclude .git --exclude __pycache__ --exclude ssd-root --exclude data --exclude logs \
  "$REPO/" "$SSD/XandPedia/app/"
# root launchers; Windows scripts get CRLF line endings
for f in run-linux.sh stop-linux.sh update-linux.sh run-nodocker.sh docker-compose.yml; do cp "$REPO/ssd-root/$f" "$SSD/$f"; done
for f in run-windows.bat stop-windows.bat update-windows.bat run-windows.ps1; do sed 's/\r$//; s/$/\r/' "$REPO/ssd-root/$f" > "$SSD/$f"; done
cp "$REPO/README.md" "$SSD/README.md"
sync
echo "published to $SSD"
