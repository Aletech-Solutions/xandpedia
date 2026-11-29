#!/usr/bin/env bash
# Optional fallback without Docker: needs python3 (3.10+) and `pip install fastapi uvicorn` (online once, or a local wheelhouse).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${XP_PORT:-8080}"
VENV="${XP_VENV:-$HOME/.cache/xandpedia-venv}"
if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -r "$HERE/XandPedia/app/requirements.txt"
fi
echo "XandPedia: http://localhost:$PORT   (Ctrl+C to stop)"
cd "$HERE/XandPedia/app/app" && XP_DATA="$HERE/XandPedia/data" exec "$VENV/bin/python" -m uvicorn xandpedia.server:app --host 127.0.0.1 --port "$PORT" --no-access-log
