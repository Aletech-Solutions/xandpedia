#!/usr/bin/env bash
# XandPedia launcher for Linux/macOS. Run from anywhere: it uses its own location (the SSD).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="$HERE/XandPedia/data"
TAR="$HERE/XandPedia/image/xandpedia-image.tar"
NAME=xandpedia
PORT="${XP_PORT:-8080}"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. Install Docker Engine (https://docs.docker.com/engine/install/) and run this again."; exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Cannot talk to the Docker daemon. Start it (sudo systemctl start docker) and make sure your user may use it"
  echo "(sudo usermod -aG docker \$USER, then log out/in) - or run this script with sudo."; exit 1
fi
[ -d "$DATA" ] || { echo "Data folder not found: $DATA"; exit 1; }

if ! docker image inspect xandpedia:latest >/dev/null 2>&1; then
  echo "Loading the XandPedia image from the SSD (one time, offline) ..."
  docker load -i "$TAR"
fi

port_free() { ! (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
docker rm -f "$NAME" >/dev/null 2>&1 || true
p=$PORT
until port_free "$p"; do p=$((p+1)); [ "$p" -lt $((PORT+50)) ] || { echo "No free port near $PORT"; exit 1; }; done

docker run -d --name "$NAME" -p "$p:8080" -v "$DATA:/data:ro" --restart no xandpedia:latest >/dev/null
echo -n "Starting"
for _ in $(seq 1 60); do
  if curl -fs "http://localhost:$p/healthz" >/dev/null 2>&1 || python3 -c "import urllib.request;urllib.request.urlopen('http://localhost:$p/healthz',timeout=1)" >/dev/null 2>&1; then break; fi
  echo -n "."; sleep 1
done
echo
echo "XandPedia is running:  http://localhost:$p"
echo "Stop it with:          $HERE/stop-linux.sh   (or: docker rm -f $NAME)"
command -v xdg-open >/dev/null 2>&1 && xdg-open "http://localhost:$p" >/dev/null 2>&1 || true
