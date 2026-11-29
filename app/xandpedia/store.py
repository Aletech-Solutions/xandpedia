"""Random access to a Wikipedia multistream dump + SQLite indexes (read-only)."""
import bz2
import html
import os
import re
import sqlite3
import threading
from dataclasses import dataclass

PAGE_RE = re.compile(r"<page>(.*?)</page>", re.S)
ID_RE = re.compile(r"<id>(\d+)</id>")
TEXT_RE = re.compile(r"<text[^>]*>(.*?)</text>", re.S)
TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)
TS_RE = re.compile(r"<timestamp>(.*?)</timestamp>")


def norm_key(title: str) -> str:
    """Case-insensitive, underscore-insensitive lookup key (must match build.py)."""
    return re.sub(r"\s+", " ", title.replace("_", " ")).strip().casefold()


def read_stream(path: str, offset: int) -> str:
    """Decompress exactly one bz2 stream starting at byte `offset`."""
    dec = bz2.BZ2Decompressor()
    out = []
    with open(path, "rb") as f:
        f.seek(offset)
        while not dec.eof:
            chunk = f.read(65536)
            if not chunk:
                break
            out.append(dec.decompress(chunk))
    return b"".join(out).decode("utf-8", "replace")


def unescape_xml(s: str) -> str:
    if "&" not in s:
        return s
    return html.unescape(s)


def find_page(xml: str, page_id: int):
    """Return (title, wikitext, timestamp) for `page_id` inside a decompressed stream."""
    for m in PAGE_RE.finditer(xml):
        body = m.group(1)
        im = ID_RE.search(body)
        if im and int(im.group(1)) == page_id:
            t = TEXT_RE.search(body)
            title = TITLE_RE.search(body)
            ts = TS_RE.search(body)
            return (
                unescape_xml(title.group(1)) if title else "",
                unescape_xml(t.group(1)) if t else "",
                ts.group(1) if ts else "",
            )
    return None


@dataclass
class Hit:
    id: int
    title: str
    offset: int | None
    target: int | None  # page id of redirect target (None for articles)
    score: int = 0


class Wiki:
    """One language: dump file + title index (+ optional FTS database)."""

    def __init__(self, lang: str, data_dir: str):
        self.lang = lang
        d = os.path.join(data_dir, lang)
        self.dir = d
        self.dump_path = None
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if fn.endswith("-pages-articles-multistream.xml.bz2"):
                self.dump_path = os.path.join(d, fn)
        self.index_path = os.path.join(d, "index.sqlite")
        self.fts_path = os.path.join(d, "search.sqlite")
        self.available = bool(self.dump_path) and os.path.exists(self.index_path)
        self.meta = {}
        self._local = threading.local()
        if self.available:
            c = self._conn("index")
            self.meta = dict(c.execute("SELECT k, v FROM meta"))
            self.has_fts = os.path.exists(self.fts_path)
            self.max_id = int(self.meta.get("max_id", 0))

    def _conn(self, which: str) -> sqlite3.Connection:
        conns = getattr(self._local, "conns", None)
        if conns is None:
            conns = self._local.conns = {}
        c = conns.get(which)
        if c is None:
            path = self.index_path if which == "index" else self.fts_path
            c = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True, check_same_thread=False)
            c.execute("PRAGMA cache_size=-65536")
            c.execute("PRAGMA mmap_size=0")
            conns[which] = c
        return c

    # ------------------------------------------------------------------ lookup
    def lookup(self, title: str):
        """Resolve a title (case/underscore-insensitive). Returns (Hit, redirected_from_title|None, fragment|None) or None."""
        title = title.strip()
        frag = None
        if "#" in title:
            title, frag = title.split("#", 1)
        c = self._conn("index")
        key = norm_key(title)
        rows = c.execute(
            "SELECT id, title, off, target, score FROM pages WHERE key=? ORDER BY (title=?) DESC, (target IS NULL) DESC, score DESC LIMIT 5",
            (key, title.replace("_", " ")),
        ).fetchall()
        if not rows:
            return None
        h = Hit(*rows[0])
        redirected_from = None
        hops = 0
        while h.target is not None and hops < 5:
            redirected_from = redirected_from or h.title
            r = c.execute("SELECT id, title, off, target, score FROM pages WHERE id=?", (h.target,)).fetchone()
            if not r:
                return None
            h = Hit(*r)
            hops += 1
        if h.offset is None:
            return None
        return h, redirected_from, frag

    def load_wikitext(self, hit: Hit):
        xml = read_stream(self.dump_path, hit.offset)
        return find_page(xml, hit.id)

    def random_hit(self) -> Hit | None:
        import random

        c = self._conn("index")
        for _ in range(20):
            rid = random.randint(1, self.max_id)
            r = c.execute(
                "SELECT id, title, off, target, score FROM pages WHERE id>=? AND target IS NULL AND score>=? LIMIT 1",
                (rid, int(self.meta.get("random_min_score", 0))),
            ).fetchone()
            if r:
                return Hit(*r)
        return None

    # ------------------------------------------------------------ autocomplete
    def suggest(self, q: str, limit: int = 10):
        """Prefix autocomplete, ranked by article importance (size). Returns [(title, is_redirect_target_title)]."""
        key = norm_key(q)
        if not key:
            return []
        c = self._conn("index")
        if len(key) <= 3:
            rows = c.execute(
                "SELECT p.title, p.target, a.title FROM pfx x JOIN pages p ON p.id=x.id LEFT JOIN pages a ON a.id=p.target "
                "WHERE x.p=? ORDER BY x.rank LIMIT ?",
                (key, limit * 2),
            ).fetchall()
        else:
            hi = key[:-1] + chr(ord(key[-1]) + 1)
            rows = c.execute(
                "SELECT p.title, p.target, a.title FROM pages p LEFT JOIN pages a ON a.id=p.target "
                "WHERE p.key>=? AND p.key<? ORDER BY p.score DESC LIMIT ?",
                (key, hi, limit * 3),
            ).fetchall()
        out, seen = [], set()
        for title, target, ttitle in rows:
            shown = ttitle if target is not None else title
            if shown in seen:
                continue
            seen.add(shown)
            out.append({"title": title, "to": ttitle if target is not None else None})
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------------ search
    def search(self, q: str, limit: int = 30):
        """Title matches first, then full-text (title + lead) results. Returns list of dicts."""
        results, seen = [], set()
        hit = self.lookup(q)
        if hit:
            h = hit[0]
            seen.add(h.id)
            results.append({"title": h.title, "snippet": self.snippet(h.id), "exact": True})
        for s in self.suggest(q, 8):
            t = s["to"] or s["title"]
            h = self.lookup(t)
            if h and h[0].id not in seen:
                seen.add(h[0].id)
                results.append({"title": h[0].title, "snippet": self.snippet(h[0].id), "exact": False})
        if self.has_fts:
            toks = re.findall(r"\w+", q, re.U)
            if toks:
                match = " ".join(f'"{t}"' for t in toks)
                if len(toks[-1]) >= 3:
                    match = " ".join(f'"{t}"' for t in toks[:-1] + []) + (" " if len(toks) > 1 else "") + f'"{toks[-1]}"*'
                f = self._conn("fts")
                try:
                    rows = f.execute(
                        "SELECT rowid, title, lead, bm25(fts, 12.0, 1.0) AS r FROM fts WHERE fts MATCH ? ORDER BY r LIMIT 150",
                        (match,),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
                if rows:
                    ic = self._conn("index")
                    import math

                    scored = []
                    for rid, title, lead, r in rows:
                        sc = ic.execute("SELECT score FROM pages WHERE id=?", (rid,)).fetchone()
                        sc = sc[0] if sc else 0
                        # bm25 is negative (lower = better); add a mild importance prior
                        scored.append((r - 1.2 * math.log(sc + 10), rid, title, lead))
                    scored.sort()
                    for _, rid, title, lead in scored:
                        if rid in seen:
                            continue
                        seen.add(rid)
                        results.append({"title": title, "snippet": lead, "exact": False})
                        if len(results) >= limit:
                            break
        return results[:limit]

    def snippet(self, page_id: int) -> str:
        if not self.has_fts:
            return ""
        r = self._conn("fts").execute("SELECT lead FROM fts WHERE rowid=?", (page_id,)).fetchone()
        return r[0] if r else ""
