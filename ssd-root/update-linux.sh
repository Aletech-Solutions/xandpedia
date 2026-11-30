#!/usr/bin/env bash
# Download the latest Wikipedia dumps (resumable, sha1-verified) and rebuild the indexes, all inside the container.
# Usage: ./update-linux.sh [en] [pt] [--date YYYYMMDD] [--no-fts]      (default: en pt + all Q&A sites, latest dumps)
#        ./update-linux.sh se [askubuntu superuser unix serverfault]   (only the Stack Exchange Q&A sites)
#        ./update-linux.sh howto               (rebuild the How-to store from the kept wikiHow dataset CSV)
# Needs internet + free space on the drive (~2x the dump size during a rebuild is NOT needed: dumps stay compressed).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
docker image inspect xandpedia:latest >/dev/null 2>&1 || docker load -i "$HERE/XandPedia/image/xandpedia-image.tar"
docker rm -f xandpedia >/dev/null 2>&1 || true
ARGS=("$@"); [ ${#ARGS[@]} -gt 0 ] || ARGS=(--langs en pt --se)
case "${ARGS[0]}" in --*) ;; howto) ARGS=(--howto "${ARGS[@]:1}");; se) ARGS=(--se "${ARGS[@]:1}");; *) ARGS=(--langs "${ARGS[@]}");; esac
# the index scratch dir lives on the drive; override with XP_TMP (a folder on the host, e.g. a fast internal disk)
TMPMOUNT=(); TMPARG=()
if [ -n "${XP_TMP:-}" ]; then mkdir -p "$XP_TMP"; TMPMOUNT=(-v "$XP_TMP:/scratch"); TMPARG=(--tmp /scratch); fi
docker run --rm -it -v "$HERE/XandPedia/data:/data" "${TMPMOUNT[@]}" xandpedia:latest \
  python -m xandpedia.update --data /data "${TMPARG[@]}" "${ARGS[@]}"
