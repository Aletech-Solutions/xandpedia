"""Build the SQLite title index + FTS5 search db from a Wikipedia multistream dump.

Streaming design: the *-multistream-index.txt.bz2 file is read line by line (never loaded) to get the
list of stream offsets; worker processes then decompress one ~100-page stream at a time, so peak RAM is
a few hundred MB regardless of dump size. Resumable (progress is committed with the data).

    python -m xandpedia.build --lang pt --data /data [--workers 8] [--tmp /tmp/xp] [--no-fts]
"""
import argparse
import bz2
import html
import multiprocessing as mp
import os
import re
import shutil
import sqlite3
import sys
import threading
import time

from .store import norm_key

PAGE_RE = re.compile(r"<page>(.*?)</page>", re.S)
NS_RE = re.compile(r"<ns>(-?\d+)</ns>")
ID_RE = re.compile(r"<id>(\d+)</id>")
TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)
REDIR_RE = re.compile(r'<redirect title="([^"]*)"')
TEXT_RE = re.compile(r"<text[^>]*>(.*?)</text>", re.S)

CHUNK_STREAMS = 40


# ----------------------------------------------------------------------------- lead extraction
_C = re.compile(r"<!--.*?-->", re.S)
_REF = re.compile(r"<ref\b[^>/]*/>|<ref\b[^>]*>.*?</ref>", re.S | re.I)
_TAGBLK = re.compile(r"<(gallery|math|timeline|imagemap|score|syntaxhighlight|pre|noinclude|includeonly)\b.*?</\1>", re.S | re.I)
_TPL = re.compile(r"\{\{[^{}]*\}\}")
_TABLE = re.compile(r"\{\|.*?\n\|\}", re.S)
_FILELINK = re.compile(
    r"\[\[\s*(?:file|image|ficheiro|imagem|arquivo|category|categoria|media)\s*:[^\[\]]*\]\]", re.I
)
_LINK = re.compile(r"\[\[(?:[^\[\]|]*\|)?([^\[\]]*)\]\]")
_EXT = re.compile(r"\[(?:https?:)?//[^\s\]]+\s*([^\]]*)\]")
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_WS = re.compile(r"\s+")


def lead_text(text: str, maxlen: int = 300) -> str:
    t = text[:30000]
    t = _C.sub("", t)
    t = _REF.sub("", t)
    t = _TAGBLK.sub("", t)
    for _ in range(10):
        n = _TPL.sub("", t)
        if n == t:
            break
        t = n
    t = _TABLE.sub("", t)
    for _ in range(4):
        t = _FILELINK.sub("", t)
        n = _LINK.sub(r"\1", t)
        if n == t:
            break
        t = n
    t = _EXT.sub(r"\1", t)
    for line in t.split("\n"):
        s = line.strip()
        if len(s) < 40 or s[0] in "*#:;=|!{}<[ " or s.startswith(("__", "{|")):
            continue
        s = s.replace("'''", "").replace("''", "")
        s = _TAG.sub("", s)
        s = html.unescape(s)
        s = _WS.sub(" ", s).strip()
        s = re.sub(r"\(\s*(?:[;,]\s*)*\)", "", s)
        s = re.sub(r"\(\s*[;,]\s*", "(", s)
        s = _WS.sub(" ", s).replace(" ,", ",").strip()
        if len(s) < 30:
            continue
        if len(s) > maxlen:
            s = s[:maxlen].rsplit(" ", 1)[0] + "…"
        return s
    return ""


# ----------------------------------------------------------------------------- workers
def process_chunk(args):
    """Decompress a list of (start, end) stream ranges; return page rows."""
    cid, dump_path, ranges, want_lead = args
    rows = []
    with open(dump_path, "rb") as f:
        for start, end in ranges:
            f.seek(start)
            raw = f.read(end - start) if end else f.read()
            try:
                dec = bz2.BZ2Decompressor()
                xml = dec.decompress(raw).decode("utf-8", "replace")
            except Exception as e:  # truncated tail of a partial download, etc.
                sys.stderr.write(f"stream@{start} failed: {e}\n")
                continue
            for m in PAGE_RE.finditer(xml):
                body = m.group(1)
                ns = NS_RE.search(body)
                if not ns or ns.group(1) != "0":
                    continue
                pid = int(ID_RE.search(body).group(1))
                title = html.unescape(TITLE_RE.search(body).group(1))
                rd = REDIR_RE.search(body)
                tm = TEXT_RE.search(body)
                text = tm.group(1) if tm else ""
                if rd:
                    rt = html.unescape(rd.group(1)).split("#", 1)[0]
                    rows.append((pid, title, None, norm_key(rt) if rt else None, 0, ""))
                else:
                    lead = ""
                    if want_lead:
                        try:
                            lead = lead_text(html.unescape(text[:60000]))
                        except Exception:
                            lead = ""
                    rows.append((pid, title, start, None, len(text), lead))
    return cid, rows


# ----------------------------------------------------------------------------- driver
def read_offsets(index_path: str):
    """Distinct stream offsets from the multistream index (streamed)."""
    offs, last, n = [], -1, 0
    with bz2.open(index_path, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            o = line.split(":", 1)[0]
            if not o.isdigit():
                continue
            o = int(o)
            n += 1
            if o != last:
                offs.append(o)
                last = o
    return offs, n


def find_files(ddir):
    dump = idx = None
    for fn in sorted(os.listdir(ddir)):
        if fn.endswith("-pages-articles-multistream.xml.bz2"):
            dump = os.path.join(ddir, fn)
        elif fn.endswith("-pages-articles-multistream-index.txt.bz2"):
            idx = os.path.join(ddir, fn)
    return dump, idx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", required=True)
    ap.add_argument("--data", required=True, help="data root containing <lang>/ with the dump files")
    ap.add_argument("--tmp", default=None, help="scratch dir for the build (default: <data>/<lang>/.build)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--no-fts", action="store_true")
    ap.add_argument("--limit-streams", type=int, default=0, help="debug: only first N streams")
    a = ap.parse_args()

    ddir = os.path.join(a.data, a.lang)
    dump, idx = find_files(ddir)
    if not dump or not idx:
        sys.exit(f"missing dump/index in {ddir}")
    tmp = a.tmp or os.path.join(ddir, ".build")
    os.makedirs(tmp, exist_ok=True)
    dbp, ftsp = os.path.join(tmp, "index.sqlite"), os.path.join(tmp, "search.sqlite")
    dump_date = re.search(r"-(\d{8})-", os.path.basename(dump)).group(1)
    dump_size = os.path.getsize(dump)
    t0 = time.time()

    print(f"[{a.lang}] reading offsets from {os.path.basename(idx)}", flush=True)
    offs, nlines = read_offsets(idx)
    verified = os.path.exists(dump + ".verified")
    # stream i spans [offs[i], offs[i+1]); the last stream ends at EOF, which is only known once the download is complete
    ends = offs[1:] + [dump_size if verified else None]
    ranges = list(zip(offs, ends))
    if a.limit_streams:
        ranges = ranges[: a.limit_streams]
        if ranges[-1][1] is None:
            ranges[-1] = (ranges[-1][0], dump_size)
    print(f"[{a.lang}] {nlines:,} index lines, {len(ranges):,} streams ({time.time()-t0:.0f}s)"
          + ("" if verified or a.limit_streams else "  [dump still downloading: processing the complete part only]"), flush=True)
    chunks = [ranges[i : i + CHUNK_STREAMS] for i in range(0, len(ranges), CHUNK_STREAMS)]
    # a chunk can be processed only if the dump file already contains its last stream completely
    avail = [i for i, c in enumerate(chunks) if c[-1][1] is not None and c[-1][1] <= dump_size]

    db = sqlite3.connect(dbp)
    db.executescript(
        """PRAGMA journal_mode=WAL; PRAGMA synchronous=OFF;
        CREATE TABLE IF NOT EXISTS raw(id INTEGER PRIMARY KEY, title TEXT, off INTEGER, rkey TEXT, score INTEGER);
        CREATE TABLE IF NOT EXISTS progress(cid INTEGER PRIMARY KEY);"""
    )
    fdb = None
    if not a.no_fts:
        fdb = sqlite3.connect(ftsp)
        fdb.executescript(
            """PRAGMA journal_mode=WAL; PRAGMA synchronous=OFF;
            CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, lead, tokenize='unicode61 remove_diacritics 2');"""
        )
    done = {r[0] for r in db.execute("SELECT cid FROM progress")}
    todo = [i for i in avail if i not in done]
    print(f"[{a.lang}] {len(chunks)} chunks ({len(avail)} available), {len(done)} already done, {len(todo)} to do", flush=True)

    sem = threading.BoundedSemaphore(a.workers * 3)
    results = []
    cv = threading.Condition()

    def cb(res):
        with cv:
            results.append(res)
            cv.notify()

    def eb(e):
        sys.stderr.write(f"worker error: {e!r}\n")
        with cv:
            results.append(None)
            cv.notify()

    pool = mp.get_context("fork").Pool(a.workers, maxtasksperchild=200)
    submitted = 0
    inflight = 0
    processed = 0
    npages = 0
    tick = time.time()

    def submit_next():
        nonlocal submitted, inflight
        if submitted < len(todo):
            cid = todo[submitted]
            submitted += 1
            inflight += 1
            pool.apply_async(process_chunk, ((cid, dump, chunks[cid], fdb is not None),), callback=cb, error_callback=eb)

    for _ in range(a.workers * 3):
        submit_next()
    while inflight:
        with cv:
            while not results:
                cv.wait()
            res = results.pop(0)
        inflight -= 1
        submit_next()
        if res is None:
            continue
        cid, rows = res
        db.executemany(
            "INSERT OR REPLACE INTO raw VALUES (?,?,?,?,?)", [(r[0], r[1], r[2], r[3], r[4]) for r in rows]
        )
        if fdb is not None:
            fr = [(r[0], r[1], r[5]) for r in rows if r[3] is None and r[2] is not None]
            fdb.executemany("DELETE FROM fts WHERE rowid=?", [(x[0],) for x in fr])
            fdb.executemany("INSERT INTO fts(rowid, title, lead) VALUES (?,?,?)", fr)
            fdb.commit()
        db.execute("INSERT OR REPLACE INTO progress VALUES (?)", (cid,))
        db.commit()
        processed += 1
        npages += len(rows)
        if time.time() - tick > 20:
            tick = time.time()
            pct = 100 * (len(done) + processed) / len(chunks)
            print(f"[{a.lang}] {pct:5.1f}%  {npages:,} rows this run  {time.time()-t0:.0f}s", flush=True)
    pool.close()
    pool.join()
    ndone = db.execute("SELECT count(*) FROM progress").fetchone()[0]
    if ndone < len(chunks):
        if len(avail) < len(chunks):
            print(f"[{a.lang}] PARTIAL: {ndone}/{len(chunks)} chunks processed; rerun when the download has finished", flush=True)
            sys.exit(3)
        sys.exit("some chunks failed; rerun to resume")

    print(f"[{a.lang}] pass done, finalizing indexes", flush=True)
    finalize(db, tmp, dump_date, a.lang, nlines)
    if fdb is not None:
        print(f"[{a.lang}] optimizing FTS", flush=True)
        fdb.execute("INSERT INTO fts(fts) VALUES('optimize')")
        fdb.commit()
        fdb.execute("PRAGMA journal_mode=DELETE")
        fdb.close()
    db.close()
    # publish: move finished files next to the dump
    for name in ("index.sqlite", "search.sqlite"):
        src = os.path.join(tmp, name)
        if os.path.exists(src) and (name == "index.sqlite" or fdb is not None):
            for ext in ("-wal", "-shm"):
                if os.path.exists(src + ext):
                    os.remove(src + ext)
            dst = os.path.join(ddir, name)
            if os.path.abspath(src) != os.path.abspath(dst):
                shutil.copyfile(src, dst + ".new")
                os.replace(dst + ".new", dst)
    print(f"[{a.lang}] DONE in {time.time()-t0:.0f}s", flush=True)


def finalize(db, tmp, dump_date, lang, nlines):
    t = time.time()
    def step(msg):
        nonlocal t
        print(f"   {msg} ({time.time()-t:.0f}s)", flush=True)
        t = time.time()

    db.execute("DROP TABLE IF EXISTS pages")
    db.execute("CREATE TABLE pages AS SELECT id, title, lower(title) AS key, off, NULL AS target, score, rkey FROM raw")
    # SQLite lower() is ASCII-only: recompute casefold keys in Python for exact parity with the reader
    db.create_function("nk", 1, norm_key, deterministic=True)
    db.execute("UPDATE pages SET key = nk(title)")
    db.commit()
    step("pages table")
    db.execute("CREATE INDEX idx_key ON pages(key)")
    db.commit()
    step("key index")
    # resolve redirects: pick the non-redirect page with the target key
    db.execute(
        "UPDATE pages SET target = (SELECT q.id FROM pages q WHERE q.key = pages.rkey ORDER BY (q.rkey IS NULL) DESC LIMIT 1) "
        "WHERE rkey IS NOT NULL"
    )
    db.execute("DELETE FROM pages WHERE rkey IS NOT NULL AND (target IS NULL OR target=id)")
    db.commit()
    step("redirects resolved")
    db.execute("CREATE INDEX idx_id ON pages(id)")
    db.commit()
    step("id index")
    # redirects inherit (half of) the score of their target so they rank sensibly in autocomplete
    db.execute(
        "UPDATE pages SET score = COALESCE((SELECT a.score FROM pages a WHERE a.id=pages.target),0)/2 WHERE rkey IS NOT NULL"
    )
    db.commit()
    step("redirect scores")
    # list/index pages are huge but rarely what you want first in autocomplete
    db.execute(
        "UPDATE pages SET score = score/6 WHERE rkey IS NULL AND (title LIKE 'Lista de %' OR title LIKE 'Listas de %' "
        "OR title LIKE 'List of %' OR title LIKE 'Lists of %' OR title LIKE 'Anexo:%' OR title LIKE 'Outline of %' OR title LIKE 'Index of %')"
    )
    db.commit()
    step("list-page demotion")
    # autocomplete rank: article size, but short titles beat long ones ("Brazil" before "Brazil at the 2016 Olympics")
    db.execute("ALTER TABLE pages ADD COLUMN rk INTEGER")
    db.execute("UPDATE pages SET rk = score*1000/(length(key)+3)")
    db.commit()
    step("rank column")
    db.execute("DROP TABLE IF EXISTS pfx")
    db.execute("CREATE TABLE pfx(p TEXT, id INTEGER, rank INTEGER)")
    for n in (1, 2, 3):
        db.execute(
            f"INSERT INTO pfx SELECT p, id, rn FROM (SELECT substr(key,1,{n}) AS p, id, "
            f"row_number() OVER (PARTITION BY substr(key,1,{n}) ORDER BY rk DESC) AS rn FROM pages WHERE length(key)>={n}) WHERE rn<=12"
        )
    db.execute("CREATE INDEX idx_pfx ON pfx(p, rank)")
    db.commit()
    step("prefix table")
    n_art = db.execute("SELECT count(*) FROM pages WHERE rkey IS NULL").fetchone()[0]
    n_red = db.execute("SELECT count(*) FROM pages WHERE rkey IS NOT NULL").fetchone()[0]
    maxid = db.execute("SELECT max(id) FROM pages").fetchone()[0]
    scores = [r[0] for r in db.execute("SELECT score FROM pages WHERE rkey IS NULL ORDER BY score LIMIT 1 OFFSET ?", (int(n_art * 0.4),))]
    # final slim table without the build-only column
    db.execute("DROP TABLE IF EXISTS pages2")
    db.execute("CREATE TABLE pages2(id INTEGER PRIMARY KEY, title TEXT, key TEXT, off INTEGER, target INTEGER, score INTEGER, rk INTEGER)")
    db.execute("INSERT INTO pages2 SELECT id, title, key, off, target, score, rk FROM pages ORDER BY id")
    db.execute("DROP TABLE pages")
    db.execute("DROP TABLE raw")
    db.execute("ALTER TABLE pages2 RENAME TO pages")
    db.execute("CREATE INDEX idx_key2 ON pages(key)")
    db.execute("CREATE INDEX idx_art ON pages(id) WHERE target IS NULL")
    db.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
    meta = {
        "lang": lang, "dump_date": dump_date, "articles": n_art, "redirects": n_red,
        "max_id": maxid, "random_min_score": scores[0] if scores else 0,
        "built_at": time.strftime("%Y-%m-%d"), "index_lines": nlines,
    }
    db.executemany("INSERT INTO meta VALUES (?,?)", [(k, str(v)) for k, v in meta.items()])
    db.commit()
    step("slim table + meta")
    db.execute("DROP INDEX IF EXISTS idx_key")
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("VACUUM")
    step("vacuum")


if __name__ == "__main__":
    main()
