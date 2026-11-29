#!/usr/bin/env bash
# Resumable background job: keep indexing the finished part of the enwiki dump while it downloads, then do the
# final build (redirects, ranking, FTS) once the download is sha1-verified. Safe to re-run at any time.
#   nohup bash /media/oem/SSD/XandPedia/source/scripts/en-job.sh >> /media/oem/SSD/XandPedia/logs/en-job.log 2>&1 &
# Status:  tail /media/oem/SSD/XandPedia/logs/en-job.log     (and logs/download.log, logs/build-en.log)
set -u
SSD="${XP_SSD:-/media/oem/SSD/XandPedia}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${XP_PY:-python3}"   # build is stdlib-only
TMP="${XP_BUILD_TMP:-$SSD/build/en}"
WORKERS="${XP_WORKERS:-8}"
mkdir -p "$TMP"
log(){ echo "$(date -Is) $*"; }
verified(){ ls "$SSD"/data/en/enwiki-*-pages-articles-multistream.xml.bz2.verified >/dev/null 2>&1; }
# make sure the download job is alive (it resumes where it stopped)
if ! pgrep -f "[d]ownload.sh $SSD/data pt en" >/dev/null && ! verified; then
  log "download job not running: restarting it"
  nohup bash "$HERE/scripts/download.sh" "$SSD/data" pt en >> "$SSD/logs/download.log" 2>&1 &
fi
while true; do
  log "indexing available part (verified=$(verified && echo yes || echo no))"
  (cd "$HERE/app" && nice -n 10 "$PY" -m xandpedia.build --lang en --data "$SSD/data" --tmp "$TMP" --workers "$WORKERS") >> "$SSD/logs/build-en.log" 2>&1
  rc=$?
  if [ $rc -eq 0 ]; then log "ENGLISH INDEX COMPLETE: $(ls -la "$SSD"/data/en/*.sqlite | awk '{print $5, $9}' | tr '\n' ' ')"; break; fi
  if [ $rc -ne 3 ]; then log "build failed (rc=$rc); retrying in 10 min"; sleep 600; continue; fi
  log "partial; waiting for more download"; sleep 300
done
