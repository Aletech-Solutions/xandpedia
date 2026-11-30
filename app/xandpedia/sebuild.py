"""Build the Stack Exchange Q&A store for one site from an official data dump (<site>.7z).

    python -m xandpedia.sebuild --site askubuntu --archive askubuntu.com.7z --data /data --date 20260630 [--tmp DIR]

Streams Users.xml and Posts.xml out of the .7z through a pipe (no extraction to disk), parses them with iterparse,
and writes <data>/se/<site>/qa.sqlite:

  q(id, title, tags, score, accepted, answers, views, created, owner, closed, body zlib-BLOB)
  a(id, qid, score, created, owner, body zlib-BLOB)
  fts  FTS5 (contentless) over title + tags + question text + best answer text, rowid = question id
  meta(k, v)

Kept: every question that has at least one (non-negative or accepted) answer, plus open unanswered questions with
score > 0. Dropped: unanswered questions that are closed or have score <= 0, and answers with a negative score
(unless accepted). Bodies stay HTML as in the dump; the reader sanitizes them when it renders a page.
"""
import argparse
import html
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import zlib
import xml.etree.ElementTree as ET

SITES = {
    # key: (display name, domain, archive file stem in the dump, one-line description)
    "askubuntu": ("Ask Ubuntu", "askubuntu.com", "askubuntu.com", "Ubuntu and Linux desktop questions"),
    "superuser": ("Super User", "superuser.com", "superuser.com", "Windows, Linux desktop and general computer enthusiast Q&A"),
    "unix": ("Unix & Linux", "unix.stackexchange.com", "unix.stackexchange.com", "Unix and Linux shell, administration and internals"),
    "serverfault": ("Server Fault", "serverfault.com", "serverfault.com", "Windows Server and Linux sysadmin Q&A"),
}
ARCHIVE_URL = "https://archive.org/download/stackexchange_{date}/stackexchange_{date}/{stem}.7z"

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
JUNK_RE = re.compile(r"(?is)<(script|style)\b.*?</\1>")
BLOCK_RE = re.compile(r"(?i)</?(?:p|br|li|ul|ol|pre|div|h[1-6]|tr|td|th|table|blockquote|hr)\b[^>]*>")


def seven_zip() -> list[str]:
    for exe in ("7z", "7za", "7zz", "7zr"):
        if shutil.which(exe):
            return [exe]
    raise SystemExit("7z not found (install p7zip-full, or use the XandPedia container which ships it)")


def open_member(archive: str, member: str):
    p = subprocess.Popen(seven_zip() + ["e", "-so", "-bd", archive, member], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1 << 20)
    return p


def iter_rows(archive: str, member: str):
    p = open_member(archive, member)
    ctx = ET.iterparse(p.stdout, events=("start", "end"))
    root = None
    n = 0
    for ev, el in ctx:
        if ev == "start":
            if root is None:
                root = el
            continue
        if el.tag == "row":
            yield el.attrib
            n += 1
            el.clear()
            if n % 20000 == 0:
                root.clear()
    p.stdout.close()
    if p.wait() != 0:
        raise SystemExit(f"7z failed reading {member} from {archive}")


def parse_tags(s: str) -> str:
    if not s:
        return ""
    if s.startswith("|"):
        return " ".join(t for t in s.split("|") if t)
    return " ".join(re.findall(r"<([^>]+)>", s))


def plain(body: str, limit: int) -> str:
    t = BLOCK_RE.sub(" ", JUNK_RE.sub(" ", body))
    return WS_RE.sub(" ", html.unescape(TAG_RE.sub("", t))).strip()[:limit]


def build(site: str, archive: str, data: str, date: str, tmp: str):
    name, domain, _, _ = SITES[site]
    outdir = os.path.join(data, "se", site)
    os.makedirs(outdir, exist_ok=True)
    os.makedirs(tmp, exist_ok=True)
    work = os.path.join(tmp, f"{site}.work.sqlite")
    for ext in ("", "-journal", "-wal", "-shm"):
        if os.path.exists(work + ext):
            os.remove(work + ext)
    t0 = time.time()
    log = lambda *a: print(f"[{site}] {time.time()-t0:6.0f}s", *a, flush=True)

    log("reading users ...")
    users = {}
    for r in iter_rows(archive, "Users.xml"):
        users[r["Id"]] = r.get("DisplayName", "")
    log(f"{len(users):,} users")

    db = sqlite3.connect(work)
    db.executescript("""
        PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-200000;
        CREATE TABLE q(id INTEGER PRIMARY KEY, title TEXT, tags TEXT, score INT, accepted INT, answers INT, views INT,
                       created TEXT, owner TEXT, closed INT, body BLOB);
        CREATE TABLE a(id INTEGER PRIMARY KEY, qid INT, score INT, created TEXT, owner TEXT, body BLOB);
    """)
    qb, ab = [], []
    nq = na = 0

    def flush():
        nonlocal qb, ab
        db.executemany("INSERT OR REPLACE INTO q VALUES (?,?,?,?,?,?,?,?,?,?,?)", qb)
        db.executemany("INSERT OR REPLACE INTO a VALUES (?,?,?,?,?,?)", ab)
        qb, ab = [], []

    for r in iter_rows(archive, "Posts.xml"):
        t = r.get("PostTypeId")
        owner = r.get("OwnerDisplayName") or users.get(r.get("OwnerUserId", ""), "") or "community user"
        body = zlib.compress((r.get("Body") or "").encode("utf-8"), 6)
        if t == "1":
            qb.append((int(r["Id"]), r.get("Title", ""), parse_tags(r.get("Tags", "")), int(r.get("Score", 0)),
                       int(r["AcceptedAnswerId"]) if r.get("AcceptedAnswerId") else None, int(r.get("AnswerCount", 0)),
                       int(r.get("ViewCount", 0)), r.get("CreationDate", "")[:10], owner, 1 if r.get("ClosedDate") else 0, body))
            nq += 1
        elif t == "2":
            ab.append((int(r["Id"]), int(r["ParentId"]), int(r.get("Score", 0)), r.get("CreationDate", "")[:10], owner, body))
            na += 1
        if len(qb) + len(ab) >= 20000:
            flush()
            if (nq + na) % 400000 < 20000:
                log(f"{nq:,} questions, {na:,} answers")
    flush()
    del users
    log(f"parsed {nq:,} questions, {na:,} answers; filtering")

    db.executescript("""
        CREATE INDEX a_q ON a(qid);
        DELETE FROM a WHERE score < 0 AND id NOT IN (SELECT accepted FROM q WHERE accepted IS NOT NULL);
        DELETE FROM a WHERE qid NOT IN (SELECT id FROM q);
        UPDATE q SET answers = (SELECT COUNT(*) FROM a WHERE a.qid = q.id);
        DELETE FROM q WHERE answers = 0 AND (closed = 1 OR score <= 0);
        UPDATE q SET accepted = NULL WHERE accepted NOT IN (SELECT id FROM a);
        DELETE FROM a WHERE qid NOT IN (SELECT id FROM q);
    """)
    db.commit()
    kq = db.execute("SELECT COUNT(*) FROM q").fetchone()[0]
    ka = db.execute("SELECT COUNT(*) FROM a").fetchone()[0]
    log(f"kept {kq:,} questions, {ka:,} answers; building full-text index")

    db.execute("CREATE VIRTUAL TABLE fts USING fts5(title, tags, body, content='', tokenize='porter unicode61 remove_diacritics 2')")
    best = {}
    for qid, body in db.execute("SELECT a.qid, a.body FROM a JOIN q ON q.id=a.qid "
                                "ORDER BY (a.id = q.accepted) ASC, a.score ASC"):  # last one wins = accepted / top score
        best[qid] = body
    batch = []
    n = 0
    for qid, title, tags, body in db.execute("SELECT id, title, tags, body FROM q").fetchall() if False else db.execute("SELECT id, title, tags, body FROM q"):
        text = plain(zlib.decompress(body).decode("utf-8", "replace"), 4000)
        ans = best.get(qid)
        if ans:
            text += " " + plain(zlib.decompress(ans).decode("utf-8", "replace"), 2000)
        batch.append((qid, title, tags.replace("-", " "), text))
        n += 1
        if len(batch) >= 5000:
            db.executemany("INSERT INTO fts(rowid, title, tags, body) VALUES (?,?,?,?)", batch)
            batch = []
            if n % 100000 == 0:
                log(f"indexed {n:,}")
    db.executemany("INSERT INTO fts(rowid, title, tags, body) VALUES (?,?,?,?)", batch)
    del best
    db.execute("INSERT INTO fts(fts, rank) VALUES('optimize', 0)") if False else None
    meta = {
        "site": site, "name": name, "domain": domain, "dump_date": date, "questions": kq, "answers": ka,
        "parsed_questions": nq, "parsed_answers": na,
        "source": ARCHIVE_URL.format(date=date, stem=SITES[site][2]),
        "built": time.strftime("%Y-%m-%d"),
    }
    db.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
    db.executemany("INSERT INTO meta VALUES (?,?)", [(k, str(v)) for k, v in meta.items()])
    db.execute("CREATE INDEX q_score ON q(score)")
    db.commit()
    log("vacuum into final file ...")
    final = os.path.join(outdir, "qa.sqlite")
    tmpfinal = final + ".new"
    if os.path.exists(tmpfinal):
        os.remove(tmpfinal)
    db.execute(f"VACUUM INTO '{tmpfinal}'")
    db.close()
    os.replace(tmpfinal, final)
    for ext in ("", "-journal"):
        if os.path.exists(work + ext):
            os.remove(work + ext)
    log(f"done: {final} ({os.path.getsize(final)/1e6:.0f} MB)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True, choices=sorted(SITES))
    ap.add_argument("--archive", required=True, help="path of the <site>.7z dump")
    ap.add_argument("--data", required=True)
    ap.add_argument("--date", required=True, help="dump date YYYYMMDD (for display)")
    ap.add_argument("--tmp", default=None, help="scratch dir (default: <data>/se/.build)")
    a = ap.parse_args()
    build(a.site, a.archive, a.data, a.date, a.tmp or os.path.join(a.data, "se", ".build"))


if __name__ == "__main__":
    main()
