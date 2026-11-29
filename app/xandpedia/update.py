"""Download (resumable, sha1-verified) the latest complete Wikipedia dumps and rebuild the indexes.

    python -m xandpedia.update --data /data --langs en pt [--date 20261101] [--no-build] [--no-fts]

Runs the same inside the container (the update-*.sh/.bat scripts do that) so it works on any OS.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.request

BASE = "https://dumps.wikimedia.org"


def get(url, **kw):
    req = urllib.request.Request(url, headers={"User-Agent": "XandPedia-updater/1.0 (offline reader; local use)", **kw.pop("headers", {})})
    return urllib.request.urlopen(req, timeout=60)


def latest_complete(wiki: str) -> str:
    html = get(f"{BASE}/{wiki}/").read().decode()
    for d in sorted(set(re.findall(r'href="(\d{8})/"', html)), reverse=True):
        try:
            st = json.load(get(f"{BASE}/{wiki}/{d}/dumpstatus.json"))["jobs"]["articlesmultistreamdump"]["status"]
        except Exception:
            continue
        if st == "done":
            return d
    raise SystemExit(f"no complete dump found for {wiki}")


def sha1_of(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, dest, want_sha1):
    marker = dest + ".verified"
    if os.path.exists(marker) and os.path.exists(dest):
        print(f"  have {os.path.basename(dest)} (verified)", flush=True)
        return
    while True:
        have = os.path.getsize(dest) if os.path.exists(dest) else 0
        try:
            total = int(get(url, headers={"Range": "bytes=0-0"}).headers.get("Content-Range", "/0").split("/")[1])
        except Exception:
            total = 0
        if total and have > total:
            os.remove(dest)
            have = 0
        if not total or have < total:
            print(f"  downloading {os.path.basename(dest)} from byte {have:,}" + (f" of {total:,}" if total else ""), flush=True)
            try:
                with get(url, headers={"Range": f"bytes={have}-"} if have else {}) as r, open(dest, "ab" if have else "wb") as f:
                    last = time.time()
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        if time.time() - last > 30:
                            last = time.time()
                            print(f"    {f.tell():,} bytes", flush=True)
            except Exception as e:
                print(f"  interrupted ({e}); retrying in 20 s", flush=True)
                time.sleep(20)
                continue
        print("  verifying sha1 ...", flush=True)
        got = sha1_of(dest)
        if got == want_sha1:
            open(marker, "w").write(got)
            print("  OK", flush=True)
            return
        print(f"  sha1 mismatch ({got} != {want_sha1}); resuming/retrying", flush=True)
        if total and os.path.getsize(dest) >= total:
            os.remove(dest)
        time.sleep(10)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--langs", nargs="+", default=["en", "pt"])
    ap.add_argument("--date", default="", help="dump date YYYYMMDD (default: latest complete)")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--no-fts", action="store_true")
    ap.add_argument("--tmp", default=None, help="scratch dir for index builds (default: <data>/<lang>/.build)")
    ap.add_argument("--workers", type=int, default=0)
    a = ap.parse_args()
    for lang in a.langs:
        wiki = f"{lang}wiki"
        date = a.date or latest_complete(wiki)
        print(f"[{lang}] dump {date}", flush=True)
        d = os.path.join(a.data, lang)
        os.makedirs(d, exist_ok=True)
        sums = get(f"{BASE}/{wiki}/{date}/{wiki}-{date}-sha1sums.txt").read().decode()
        for suffix in ("pages-articles-multistream-index.txt.bz2", "pages-articles-multistream.xml.bz2"):
            fn = f"{wiki}-{date}-{suffix}"
            want = re.search(r"^(\w{40})\s+" + re.escape(fn) + "$", sums, re.M).group(1)
            download(f"{BASE}/{wiki}/{date}/{fn}", os.path.join(d, fn), want)
        # remove older dump files of this language
        for fn in os.listdir(d):
            if re.match(rf"{wiki}-\d{{8}}-pages-articles", fn) and f"-{date}-" not in fn:
                print(f"  removing old {fn}", flush=True)
                os.remove(os.path.join(d, fn))
        if not a.no_build:
            from . import build

            argv = ["build", "--lang", lang, "--data", a.data]
            if a.tmp:
                argv += ["--tmp", os.path.join(a.tmp, lang)]
            if a.no_fts:
                argv.append("--no-fts")
            if a.workers:
                argv += ["--workers", str(a.workers)]
            sys.argv = argv
            build.main()
    print("update finished", flush=True)


if __name__ == "__main__":
    main()
