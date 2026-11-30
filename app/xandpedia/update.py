"""Download (resumable, sha1-verified) the latest complete Wikipedia dumps and rebuild the indexes.

    python -m xandpedia.update --data /data --langs en pt [--date 20261101] [--no-build] [--no-fts]
    python -m xandpedia.update --data /data --se [askubuntu superuser unix serverfault] [--se-item stackexchange_20260630]

Runs the same inside the container (the update-*.sh/.bat scripts do that) so it works on any OS.
"""
import argparse
import shutil
import hashlib
import json
import os
import re
import sys
import threading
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


# ----------------------------------------------------------------------- Stack Exchange (archive.org dumps)
def se_latest_item() -> str:
    """Newest archive.org item `stackexchange_YYYYMMDD` that carries the official data dump 7z files."""
    url = "https://archive.org/advancedsearch.php?q=identifier%3Astackexchange_2*&fl%5B%5D=identifier&rows=100&output=json"
    ids = [d["identifier"] for d in json.load(get(url))["response"]["docs"] if re.fullmatch(r"stackexchange_\d{8}", d["identifier"])]
    if not ids:
        raise SystemExit("no stackexchange_YYYYMMDD item found on archive.org")
    return sorted(ids)[-1]


def pdownload(url, dest, want_sha1, workers=8, blk=4 << 20):
    """Resumable download with several parallel ranged connections (archive.org is slow per connection), sha1-verified."""
    marker = dest + ".verified"
    if os.path.exists(marker) and os.path.exists(dest):
        print(f"  have {os.path.basename(dest)} (verified)", flush=True)
        return
    total = int(get(url, headers={"Range": "bytes=0-0"}).headers["Content-Range"].split("/")[1])
    state_p = dest + ".state"
    done = set(json.load(open(state_p))) if os.path.exists(state_p) and os.path.exists(dest) else set()
    if not os.path.exists(dest) or os.path.getsize(dest) != total:
        with open(dest, "wb") as f:
            f.truncate(total)
        done = set()
    nblk = (total + blk - 1) // blk
    todo = [i for i in range(nblk) if i not in done]
    lock, fd, t0, got = threading.Lock(), os.open(dest, os.O_RDWR), time.time(), [0]

    def save():
        json.dump(sorted(done), open(state_p + ".tmp", "w"))
        os.replace(state_p + ".tmp", state_p)

    def work():
        while True:
            with lock:
                if not todo:
                    return
                i = todo.pop(0)
            s, e = i * blk, min(total, (i + 1) * blk) - 1
            for attempt in range(40):
                try:
                    data = get(url, headers={"Range": f"bytes={s}-{e}"}).read()
                    if len(data) != e - s + 1:
                        raise IOError("short read")
                    os.pwrite(fd, data, s)
                    with lock:
                        done.add(i)
                        got[0] += len(data)
                        if len(done) % 10 == 0:
                            save()
                    break
                except Exception:
                    time.sleep(min(30, 2 + attempt))
            else:
                with lock:
                    todo.append(i)

    print(f"  downloading {os.path.basename(dest)} ({total/1e6:.0f} MB, {len(done)}/{nblk} blocks already there)", flush=True)
    ts = [threading.Thread(target=work, daemon=True) for _ in range(workers)]
    for t in ts:
        t.start()
    while any(t.is_alive() for t in ts):
        time.sleep(30)
        print(f"    {len(done)}/{nblk} blocks, {got[0]/max(1,time.time()-t0)/1e3:.0f} KB/s", flush=True)
    save()
    os.close(fd)
    if len(done) != nblk:
        raise SystemExit("download incomplete; run again to resume")
    print("  verifying sha1 ...", flush=True)
    got_sha = sha1_of(dest)
    if got_sha != want_sha1:
        os.remove(dest)
        os.remove(state_p)
        raise SystemExit(f"sha1 mismatch for {dest}; deleted, run again")
    open(marker, "w").write(got_sha)
    os.remove(state_p)
    print("  OK", flush=True)


def update_se(a):
    from . import sebuild

    sites = a.se or list(sebuild.SITES)
    item = a.se_item or se_latest_item()
    date = item.split("_")[1]
    print(f"[se] archive.org item {item} (dump {date})", flush=True)
    meta = json.load(get(f"https://archive.org/metadata/{item}"))
    files = {f["name"]: f for f in meta["files"]}
    dl = os.path.join(a.data, "se", ".dl")
    os.makedirs(dl, exist_ok=True)
    for site in sites:
        stem = sebuild.SITES[site][2]
        f = files.get(f"{item}/{stem}.7z") or files.get(f"{stem}.7z")
        if not f:
            print(f"[se:{site}] {stem}.7z not in {item}; skipped", flush=True)
            continue
        qa = os.path.join(a.data, "se", site, "qa.sqlite")
        if os.path.exists(qa) and not a.force:
            try:
                import sqlite3

                have = dict(sqlite3.connect(qa).execute("SELECT k, v FROM meta"))["dump_date"]
            except Exception:
                have = ""
            if have >= date:
                print(f"[se:{site}] already at {have}; skipped (use --force to rebuild)", flush=True)
                continue
        dest = os.path.join(dl, f"{stem}.7z")
        pdownload(f"https://archive.org/download/{item}/{f['name']}", dest, f["sha1"], a.connections)
        if a.no_build:
            continue
        sebuild.build(site, dest, a.data, date, a.tmp and os.path.join(a.tmp, "se") or os.path.join(a.data, "se", ".build"))
        if not a.keep_archive:
            for fn in (dest, dest + ".verified"):
                if os.path.exists(fn):
                    os.remove(fn)
            print(f"[se:{site}] removed the downloaded .7z (use --keep-archive to keep it)", flush=True)


HOWTO_URL = "https://huggingface.co/datasets/Lajvi/wikihowAll/resolve/main/wikihowAll.csv"


def update_howto(a):
    """The dataset is static (2018): rebuild howto.sqlite from the kept CSV, downloading it first if missing (or with --force)."""
    import hashlib

    from . import howtobuild

    d = os.path.join(a.data, "howto", "src")
    os.makedirs(d, exist_ok=True)
    csv_p = os.path.join(d, "wikihowAll.csv")
    if a.force or not os.path.exists(csv_p):
        print(f"[howto] downloading {HOWTO_URL}", flush=True)
        with get(HOWTO_URL) as r, open(csv_p + ".part", "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        os.replace(csv_p + ".part", csv_p)
    h = hashlib.sha256()
    with open(csv_p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    print(f"[howto] sha256 {h.hexdigest()}", flush=True)
    howtobuild.build(csv_p, a.data, a.tmp and os.path.join(a.tmp, "howto") or os.path.join(a.data, "howto", ".build"), HOWTO_URL, h.hexdigest())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--howto", action="store_true", help="rebuild the How-to store from the wikiHow dataset CSV (download if missing; --force re-downloads)")
    ap.add_argument("--data", required=True)
    ap.add_argument("--langs", nargs="*", default=None, help="Wikipedia languages (default en pt unless only --se is given)")
    ap.add_argument("--se", nargs="*", default=None, help="Stack Exchange sites (askubuntu superuser unix serverfault; none listed = all)")
    ap.add_argument("--se-item", default="", help="archive.org item, e.g. stackexchange_20260630 (default: newest)")
    ap.add_argument("--force", action="store_true", help="rebuild Q&A sites even if already at this dump date")
    ap.add_argument("--keep-archive", action="store_true", help="keep the downloaded Stack Exchange .7z files")
    ap.add_argument("--connections", type=int, default=8, help="parallel connections for Stack Exchange downloads")
    ap.add_argument("--date", default="", help="dump date YYYYMMDD (default: latest complete)")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--no-fts", action="store_true")
    ap.add_argument("--tmp", default=None, help="scratch dir for index builds (default: <data>/<lang>/.build)")
    ap.add_argument("--workers", type=int, default=0)
    a = ap.parse_args()
    if a.langs is None:
        a.langs = [] if (a.se is not None or a.howto) else ["en", "pt"]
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
    if a.se is not None:
        update_se(a)
    if a.howto:
        update_howto(a)
    print("update finished", flush=True)


if __name__ == "__main__":
    main()
