"""Build the How-to store from the WikiHow research dataset (Koupaee & Wang 2018), file wikihowAll.csv.

    python -m xandpedia.howtobuild --csv wikihowAll.csv --data /data [--tmp DIR] [--source URL] [--sha256 HEX]

Writes <data>/howto/howto.sqlite:
  art(id, title, nsec, nsteps, flat, data zlib-JSON)   data = {"sec": [{"label": str|"", "steps": [[headline, text], ...]}]}
  fts  FTS5 (contentless): title, steps (step headlines), body (step text, first 6000 chars); rowid = art id
  meta(k, v)

About wikihowAll.csv: one row per *method* of an article: `headline` = the bold step lines joined by ",\\n", `text` = the step
paragraphs joined by ",", `title` = article title + the method number (digits glued on; title digits are recovered when the
rows of one article are numbered 1..k). Method names ("Method 1: ..."), overviews, images and URLs are not in this file.
Step text is re-split on the "," joiners with a few boundary heuristics and is only trusted when the number of pieces equals
the number of headlines; other methods are flagged `flat` and shown as a headline list followed by the unsplit text.
"""
import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import time
import zlib
from collections import defaultdict

TIERS = [
    re.compile(r'(?<=[\n;,]),|(?<=[.!?"”’)\]*]),(?=\s)'),
    re.compile(r'(?<=[\n;,]),|(?<=[.!?"”’)\]*]),(?=\s[A-Z0-9"“‘\'(])'),
    re.compile(r'(?<=[\n;,]),'),
    re.compile(r'(?<=[.!?"”’)\]*;\n]),\s'),
    re.compile(r'(?<=[^\s,]),\s(?=[A-Z0-9"“‘\'(])'),
]
CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f�​﻿]")
MOJI = re.compile(r"(?:â€|Ã[\x80-\xbf©¨¡³º§]|Â[\xa0-\xbf])")


def fix(s: str) -> str:
    if MOJI.search(s):
        try:
            s = s.encode("cp1252", "strict").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    s = CTRL.sub("", s).replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return s


def tidy_text(s: str) -> str:
    s = fix(s).strip().strip(";").strip()
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def tidy_head(s: str) -> str:
    s = fix(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.rstrip(",").strip()


def split_steps(heads, text):
    n = len(heads)
    for B in TIERS:
        p = B.split(text)
        if len(p) == n:
            return p
    return None


def assign_titles(rows):
    """rows: [(idx, stem, digits)] in file order -> {idx: (title, method or 0)}"""
    by = defaultdict(list)
    for idx, stem, d in rows:
        by[stem].append((idx, d))
    out = {}
    for stem, lst in by.items():
        used = set()
        opens = []  # [P, nextk, [idx...]]
        for pos, (idx, d) in enumerate(lst):
            if idx in used:
                continue
            hit = next((o for o in opens if d == o[0] + str(o[1])), None)
            if hit:
                out[idx] = (stem + hit[0], hit[1])
                hit[1] += 1
                used.add(idx)
                continue
            if d == "":
                out[idx] = (stem, 0)
            elif d.endswith("1"):
                P = d[:-1]
                nxt = next((j for j, e in lst[pos + 1:] if e == P + "2" and j not in used), None)
                if nxt is not None:
                    out[idx] = (stem + P, 1)
                    opens.append([P, 2])
                else:
                    out[idx] = (stem + d, 0)
            else:
                out[idx] = (stem + d, 0)
            used.add(idx)
    return out


def build(csv_path, data, tmp, source="", sha256=""):
    csv.field_size_limit(1 << 30)
    t0 = time.time()
    log = lambda *a: print(f"[howto] {time.time()-t0:5.0f}s", *a, flush=True)
    outdir = os.path.join(data, "howto")
    os.makedirs(outdir, exist_ok=True)
    os.makedirs(tmp, exist_ok=True)
    stats = defaultdict(int)

    log("pass 1: titles")
    rows = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        r = csv.reader(f)
        next(r)
        for idx, row in enumerate(r):
            stats["rows"] += 1
            if len(row) != 3:
                continue
            t = fix(row[1]).strip()
            m = re.match(r"(.*?)(\d*)$", t, re.S)
            rows.append((idx, m.group(1), m.group(2)))
    amap = assign_titles(rows)
    del rows
    log(f"{len(amap):,} usable-shape rows")

    work = os.path.join(tmp, "howto.work.sqlite")
    for e in ("", "-journal"):
        if os.path.exists(work + e):
            os.remove(work + e)
    db = sqlite3.connect(work)
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-200000;"
                     "CREATE TABLE sec(title TEXT, k INT, flat INT, data TEXT);")
    log("pass 2: rows")
    batch = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        r = csv.reader(f)
        next(r)
        for idx, row in enumerate(r):
            if len(row) != 3:
                stats["drop_malformed"] += 1
                continue
            title, k = amap[idx]
            title = re.sub(r"\s+", " ", title).strip()
            heads = [tidy_head(h) for h in row[0].strip("\n").split(",\n")]
            text = row[2]
            parts = split_steps(heads, text)
            flat = 0
            if parts is None:
                flat = 1
                steps = [[h, ""] for h in heads]
                steps = [s for s in steps if s[0]]
                extra = tidy_text(text)
            else:
                steps = [[h, tidy_text(p)] for h, p in zip(heads, parts)]
                steps = [s for s in steps if s[0] or s[1]]
                extra = ""
            if not title or not steps or sum(len(a) + len(b) for a, b in steps) + len(extra) < 25:
                stats["drop_empty"] += 1
                continue
            batch.append((title, k, flat, json.dumps({"steps": steps, "extra": extra}, ensure_ascii=False)))
            stats["flat_methods" if flat else "split_methods"] += 1
            if len(batch) >= 5000:
                db.executemany("INSERT INTO sec VALUES (?,?,?,?)", batch)
                batch = []
    db.executemany("INSERT INTO sec VALUES (?,?,?,?)", batch)
    db.commit()
    log(f"kept {stats['split_methods']+stats['flat_methods']:,} methods; assembling articles")

    db.execute("CREATE INDEX sec_t ON sec(title, k)")
    db.execute("CREATE TABLE art(id INTEGER PRIMARY KEY, title TEXT, nsec INT, nsteps INT, flat INT, data BLOB)")
    db.execute("CREATE VIRTUAL TABLE fts USING fts5(title, steps, body, content='', tokenize='porter unicode61 remove_diacritics 2')")
    cur = db.execute("SELECT title, k, flat, data FROM sec ORDER BY title, k")
    cur_title, secs, aid = None, [], 0
    abatch, fbatch = [], []

    def emit():
        nonlocal aid, secs
        if not secs:
            return
        aid += 1
        multi = len(secs) > 1
        sec = []
        heads, body = [], []
        flat = 0
        ns = 0
        for i, (k, fl, d) in enumerate(secs, 1):
            d = json.loads(d)
            ns += len(d["steps"])
            flat |= fl
            sec.append({"label": f"Method {i}" if multi else "", "steps": d["steps"], "extra": d["extra"], "flat": fl})
            heads += [s[0] for s in d["steps"]]
            body += [s[1] for s in d["steps"] if s[1]] + ([d["extra"]] if d["extra"] else [])
        blob = zlib.compress(json.dumps({"sec": sec}, ensure_ascii=False).encode("utf-8"), 6)
        abatch.append((aid, cur_title, len(sec), ns, flat, blob))
        fbatch.append((aid, cur_title, " ".join(heads), " ".join(body)[:6000]))
        stats["articles"] += 1
        stats["steps"] += ns
        secs = []

    for title, k, fl, d in cur:
        if title != cur_title:
            emit()
            cur_title = title
        secs.append((k, fl, d))
        if len(abatch) >= 3000:
            db.executemany("INSERT INTO art VALUES (?,?,?,?,?,?)", abatch)
            db.executemany("INSERT INTO fts(rowid,title,steps,body) VALUES (?,?,?,?)", fbatch)
            abatch, fbatch = [], []
            if aid % 30000 < 3000:
                log(f"{aid:,} articles")
    emit()
    db.executemany("INSERT INTO art VALUES (?,?,?,?,?,?)", abatch)
    db.executemany("INSERT INTO fts(rowid,title,steps,body) VALUES (?,?,?,?)", fbatch)
    db.execute("DROP TABLE sec")
    meta = {"name": "wikiHow", "source": source, "csv_sha256": sha256, "dataset": "WikiHow (Koupaee & Wang 2018), wikihowAll.csv",
            "csv_rows": stats["rows"], "articles": stats["articles"], "steps": stats["steps"], "dropped_rows": stats["drop_empty"] + stats["drop_malformed"],
            "flat_methods": stats["flat_methods"], "built": time.strftime("%Y-%m-%d"), "snapshot": "2018 (dataset publication; wikiHow text as of then)"}
    db.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
    db.executemany("INSERT INTO meta VALUES (?,?)", [(k, str(v)) for k, v in meta.items()])
    db.commit()
    log("vacuum into final ...")
    final = os.path.join(outdir, "howto.sqlite")
    nf = final + ".new"
    if os.path.exists(nf):
        os.remove(nf)
    db.execute(f"VACUUM INTO '{nf}'")
    db.close()
    os.replace(nf, final)
    for e in ("", "-journal"):
        if os.path.exists(work + e):
            os.remove(work + e)
    log(f"done: {final} ({os.path.getsize(final)/1e6:.0f} MB); {dict(stats)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--tmp", default=None)
    ap.add_argument("--source", default="")
    ap.add_argument("--sha256", default="")
    a = ap.parse_args()
    build(a.csv, a.data, a.tmp or os.path.join(a.data, "howto", ".build"), a.source, a.sha256)


if __name__ == "__main__":
    main()
