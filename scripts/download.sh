#!/usr/bin/env bash
# Resumable, checksum-verified download of Wikipedia dumps. Usage: download.sh DATA_DIR [pt] [en]
# Re-run any time: finished+verified files are skipped, partial ones resume (wget -c).
set -u
DATA="${1:?data dir}"; shift
LANGS="${*:-pt en}"
DATE="${DUMP_DATE:-20261101}"
BASE=https://dumps.wikimedia.org
log(){ echo "$(date -Is) $*"; }
for L in $LANGS; do
  W="${L}wiki"; D="$DATA/$L"; mkdir -p "$D"
  SUMS="$D/$W-$DATE-sha1sums.txt"
  until [ -s "$SUMS" ] || wget -q -O "$SUMS.tmp" "$BASE/$W/$DATE/$W-$DATE-sha1sums.txt" && mv -f "$SUMS.tmp" "$SUMS" 2>/dev/null || [ -s "$SUMS" ]; do sleep 30; done
  for F in "$W-$DATE-pages-articles-multistream-index.txt.bz2" "$W-$DATE-pages-articles-multistream.xml.bz2"; do
    want=$(grep " $F\$" "$SUMS" | cut -d' ' -f1)
    [ -n "$want" ] || { log "no checksum for $F"; continue; }
    if [ -f "$D/$F.verified" ]; then log "skip $F (verified)"; continue; fi
    tries=0
    while :; do
      log "download $F"
      wget -c -q --show-progress --progress=dot:giga --tries=1 --read-timeout=60 -O "$D/$F" "$BASE/$W/$DATE/$F" 2>&1 | tail -n 2
      log "verify $F"
      got=$(sha1sum "$D/$F" | cut -d' ' -f1)
      if [ "$got" = "$want" ]; then echo "$got" > "$D/$F.verified"; log "OK $F"; break; fi
      tries=$((tries+1)); log "sha1 mismatch/incomplete ($got vs $want), try $tries"
      # if file is larger than expected-complete, restart; otherwise just resume
      remote=$(curl -sI "$BASE/$W/$DATE/$F" | tr -d '\r' | awk 'tolower($1)=="content-length:"{print $2}')
      have=$(stat -c %s "$D/$F")
      if [ -n "$remote" ] && [ "$have" -ge "$remote" ]; then rm -f "$D/$F"; fi
      sleep 20
    done
  done
done
log "ALL DOWNLOADS VERIFIED"
