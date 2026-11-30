"""How-to reader: /howto/ routes (read-only, backed by <data>/howto/howto.sqlite built by howtobuild.py).

Content: the WikiHow research dataset (Koupaee & Wang 2018), text of wikiHow articles, CC BY-NC-SA 3.0, personal use."""
import html as H
import json
import os
import random
import re
import sqlite3
import threading
import urllib.parse
import zlib

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

DATA = os.environ.get("XP_DATA", "/data")
PATH = os.path.join(DATA, "howto", "howto.sqlite")
router = APIRouter()
LICENSE = '<a href="https://creativecommons.org/licenses/by-nc-sa/3.0/" rel="noopener">CC BY-NC-SA 3.0</a>'
STOP = {"how", "to", "a", "an", "the", "do", "does", "i", "my", "your", "you", "of", "on", "in", "for", "and", "or", "can", "with", "is", "it"}
TOPICS = ["cooking", "baking bread", "health", "computer", "phone", "pets", "dog training", "car repair", "gardening", "money", "relationships",
          "travel", "crafts", "fitness", "home repair", "cleaning", "hair", "sewing", "bike", "writing"]


class Store:
    def __init__(self):
        self.path = PATH
        self._local = threading.local()
        self.meta = dict(self.conn().execute("SELECT k, v FROM meta"))
        self.n = int(self.meta.get("articles", 0))
        self.steps = int(self.meta.get("steps", 0))
        self.min_id, self.max_id = self.conn().execute("SELECT MIN(id), MAX(id) FROM art").fetchone()

    def conn(self):
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(f"file:{self.path}?mode=ro&immutable=1", uri=True, check_same_thread=False)
            c.execute("PRAGMA cache_size=-32768")
            c.execute("PRAGMA mmap_size=0")
            self._local.c = c
        return c

    def get(self, aid):
        return self.conn().execute("SELECT id, title, nsec, nsteps, flat, data FROM art WHERE id=?", (aid,)).fetchone()

    def random_id(self):
        c = self.conn()
        for _ in range(30):
            r = c.execute("SELECT id FROM art WHERE id>=? LIMIT 1", (random.randint(self.min_id, self.max_id),)).fetchone()
            if r:
                return r[0]

    def sample(self, n):
        out = []
        for _ in range(n):
            i = self.random_id()
            r = self.conn().execute("SELECT id, title, nsec, nsteps FROM art WHERE id=?", (i,)).fetchone()
            if r:
                out.append(r)
        return out

    _df: dict = {}

    def df(self, tok):
        v = Store._df.get(tok)
        if v is None:
            try:
                v = self.conn().execute("SELECT COUNT(*) FROM (SELECT rowid FROM fts WHERE fts MATCH ? LIMIT 200000)", (f'"{tok}"',)).fetchone()[0]
            except sqlite3.OperationalError:
                v = 0
            Store._df[tok] = v
        return v

    def _fts(self, toks, limit):
        c = self.conn()

        def run(m):
            try:
                return c.execute("SELECT rowid, bm25(fts, 10.0, 3.0, 1.0) r FROM fts WHERE fts MATCH ? ORDER BY r LIMIT ?", (m, limit)).fetchall()
            except sqlite3.OperationalError:
                return []

        parts = [f'"{t}"' for t in toks]
        if len(toks[-1]) >= 3:
            parts[-1] = f'"{toks[-1]}"*'
        rows = run(" AND ".join(parts))
        if len(rows) < 8 and len(toks) > 1:
            ranked = sorted(toks, key=self.df)
            use = [t for t in ranked if self.df(t) < max(5, self.n * 0.25)] or ranked[:2]
            seen = {i for i, _ in rows}
            for i, r in run(" OR ".join(f'"{t}"' for t in use[:6])):
                if i not in seen:
                    rows.append((i, r + 4.0))
        return rows

    def search(self, q, limit=20, offset=0):
        toks = [t.lower() for t in re.findall(r"\w+", q, re.U)]
        core = list(dict.fromkeys(t for t in toks if t not in STOP)) or list(dict.fromkeys(toks))
        if not core:
            return []
        c = self.conn()
        if len(core) == 1 and len(core[0]) >= 3:
            ranked = self._single_word(core[0])
            if ranked:
                return self._fetch(ranked[offset: offset + limit])
        rows = self._fts(core[:12], 150)
        try:  # candidates whose *title* has all the words (a bm25 top-150 over the whole text can miss the obvious guide)
            tq = "title : (" + " AND ".join(f'"{t}"' for t in core[:12]) + ")"
            seen = {i for i, _ in rows}
            rows += [(i, r) for i, r in c.execute("SELECT rowid, bm25(fts, 10.0, 3.0, 1.0) FROM fts WHERE fts MATCH ? ORDER BY 2 LIMIT 3000", (tq,)) if i not in seen]
        except sqlite3.OperationalError:
            pass
        if not rows:
            return []
        marks = ",".join("?" * len(rows))
        titles = dict(c.execute(f"SELECT id, title FROM art WHERE id IN ({marks})", [i for i, _ in rows]))
        qs = {stem(t) for t in core}
        scored = []
        for i, r in rows:
            allw = re.findall(r"\w+", titles.get(i, "").lower(), re.U)
            ts = [stem(t) for t in allw if t not in STOP]
            frac = len(qs & set(ts)) / len(qs)
            bonus = 8 * frac + (6 if frac == 1 else 0) + (8 if set(ts) == qs else 0) - 0.4 * len(allw)
            scored.append((0.4 * r - bonus, i))
        scored.sort()
        return self._fetch([i for _, i in scored[offset: offset + limit]])

    def _fetch(self, ids):
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        info = {r[0]: r for r in self.conn().execute(f"SELECT id, title, nsec, nsteps, data FROM art WHERE id IN ({marks})", ids)}
        out = []
        for i in ids:
            r = info.get(i)
            if r:
                out.append({"id": r[0], "title": r[1], "nsec": r[2], "nsteps": r[3], "snippet": snippet(r[4])})
        return out

    _single: dict = {}

    def _single_word(self, w):
        """Ranking for one-word queries: among guides whose title has the word, prefer titles built from words that
        commonly appear next to it (How to Train a Dog, How to Care for a Dog) over odd one-offs (How to Dog Sit,
        How to Cook Lemongrass Dog), and richer guides over tiny ones. Cached per word."""
        hit = Store._single.get(w)
        if hit is not None:
            return hit
        c = self.conn()
        try:
            ids = [r[0] for r in c.execute("SELECT rowid FROM fts WHERE fts MATCH ? LIMIT 4000", (f'title : "{w}"*',))]
        except sqlite3.OperationalError:
            ids = []
        if not ids:
            Store._single[w] = []
            return []
        marks = ",".join("?" * len(ids))
        rows = c.execute(f"SELECT id, title, nsteps FROM art WHERE id IN ({marks})", ids).fetchall()
        sw = stem(w)
        words = {}
        cooc = {}
        for i, t, n in rows:
            ws = [stem(x) for x in re.findall(r"\w+", t.lower(), re.U) if x not in STOP]
            others = [x for x in ws if x != sw]
            words[i] = (ws, others)
            for x in set(others):
                cooc[x] = cooc.get(x, 0) + 1
        import math
        scored = []
        for i, t, n in rows:
            ws, others = words[i]
            if sw not in ws:
                continue
            common = sum(math.log1p(cooc[x]) for x in others) / len(others) if others else 0.0
            scored.append((-(common + 0.6 * math.log1p(n) - 0.45 * abs(len(others) - 2)), i))
        scored.sort()
        out = [i for _, i in scored[:600]]
        if len(Store._single) > 500:
            Store._single.clear()
        Store._single[w] = out
        return out


def stem(t):
    return re.sub(r"(?:ing|ed|es|s)$", "", t) if len(t) > 4 else t


def snippet(blob, n=220):
    d = json.loads(zlib.decompress(blob).decode("utf-8"))
    heads = [s[0] for sec in d["sec"][:1] for s in sec["steps"][:4] if s[0]]
    t = " · ".join(heads)
    return t[: n - 1] + "…" if len(t) > n else t


STORE = None


def load():
    global STORE
    STORE = None
    if os.path.exists(PATH):
        try:
            STORE = Store()
        except Exception as e:
            print(f"[xandpedia] skipping How-to: {e}", flush=True)


load()


def slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:80]


def wikihow_url(title):
    t = re.sub(r"^How to ", "", title)
    t = re.sub(r"[^\w\- ]", "", t, flags=re.U).strip().replace(" ", "-")
    return "https://www.wikihow.com/" + urllib.parse.quote(t)


def hpage(title, body, q="", description="", kind=""):
    from .server import page
    return page("en", title, body, q=q, description=description, howto=True, kind=kind)


def result_li(r):
    n = f'{r["nsec"]} methods · ' if r["nsec"] > 1 else ""
    return (f'<li><div><a href="/howto/a/{r["id"]}/{slug(r["title"])}">{H.escape(r["title"])}</a>'
            f'<p>{H.escape(fix_runon(r["snippet"]))}</p><div class="tags"><small>{n}{r["nsteps"]} steps</small></div></div></li>')


def howto_hits(q, n=4):
    if not STORE:
        return []
    try:
        return STORE.search(q, n)
    except Exception:
        return []


def box_html(q, hits, cls="qabox"):
    if not hits:
        return ""
    li = "".join(f'<li><a href="/howto/a/{r["id"]}/{slug(r["title"])}">{H.escape(r["title"])}</a></li>' for r in hits)
    return (f'<aside class="{cls}"><b>Also in How-to</b><ul>{li}</ul>'
            f'<a href="/howto/search?q={urllib.parse.quote(q)}">All How-to results →</a></aside>')


_RUNON = re.compile(r"(?<![\w./@:#~%=-])([a-z]{2,})\.([A-Z][a-z]+)")
_NOSPLIT = {"www", "com", "org", "net", "edu", "gov", "etc", "vs", "inc", "ltd", "jr", "sr", "dr", "mr", "mrs", "ms", "st", "no", "co",
            "js", "py", "html", "htm", "php", "txt", "doc", "pdf", "exe", "app", "io", "tv", "fm", "us", "uk", "ca", "au", "de"}


def fix_runon(text):
    """The dataset lost the space after some sentence ends ("left.Avoid"). Insert it back for lowercase-word + "." + Capitalized-word only;
    leaves "e.g.", "U.S.", file names ("notes.Txt"), domains ("www.Example") and anything with a path/URL character before it alone."""
    if "." not in text or "://" in text:
        return text

    def sub(m):
        w, nxt = m.group(1), m.group(2)
        if w in _NOSPLIT or nxt.lower() in _NOSPLIT:
            return m.group(0)
        return f"{w}. {nxt}"
    return _RUNON.sub(sub, text)


def blocks(text):
    """plain step text -> html paragraphs; a block of several lines becomes a bullet list"""
    out = []
    text = fix_runon(text)
    for b in re.split(r"\n\s*\n", text.strip()):
        lines = [l.strip() for l in b.split("\n") if l.strip()]
        if not lines:
            continue
        if len(lines) == 1:
            out.append(f"<p>{H.escape(lines[0])}</p>")
        else:
            out.append("<ul>" + "".join(f"<li>{H.escape(l)}</li>" for l in lines) + "</ul>")
    return "".join(out)


def need():
    if not STORE:
        raise HTTPException(404, "How-to data is not installed")
    return STORE


@router.get("/howto", include_in_schema=False)
def howto_noslash():
    return RedirectResponse("/howto/", 307)


@router.get("/howto/", response_class=HTMLResponse)
def howto_home():
    if not STORE:
        return HTMLResponse(hpage("How-to", "<article class='prose'><h1>How-to</h1><p>No How-to data installed "
                                  "(<code>XandPedia/data/howto/howto.sqlite</code>). See the README.</p></article>"), 200)
    s = STORE
    feat = "".join(f'<li><a href="/howto/a/{i}/{slug(t)}">{H.escape(t)}</a><span>{ns} steps</span></li>' for i, t, nsec, ns in s.sample(8))
    topics = " ".join(f'<a class="tag" href="/howto/search?q={urllib.parse.quote(t)}">{H.escape(t)}</a>' for t in TOPICS)
    body = (f'<section class="hero"><h1>How-to</h1><p>{s.n:,} step-by-step guides · {s.steps:,} steps · from the wikiHow dataset (2018 snapshot)</p>'
            '<form class="bigsearch" action="/howto/search" method="get"><input name="q" type="search" placeholder="Search how-to guides…"></form>'
            '<a class="btn" href="/howto/random">Random guide</a></section>'
            f'<section class="prose"><h2>Browse by topic</h2><div class="tags">{topics}</div>'
            f'<h2>A few guides</h2><ul class="feat">{feat}</ul></section>')
    return hpage("How-to", body)


@router.get("/howto/random")
def howto_random():
    i = need().random_id()
    return RedirectResponse(f"/howto/a/{i}", 302, headers={"Cache-Control": "no-store"})


@router.get("/howto/search", response_class=HTMLResponse)
def howto_search(q: str = "", page: int = 1):
    s = need()
    q = q.strip()
    if not q:
        return RedirectResponse("/howto/", 302)
    page = max(1, page)
    rs = s.search(q, 20, (page - 1) * 20)
    nxt = f'<p class="more"><a href="/howto/search?q={urllib.parse.quote(q)}&page={page+1}">Next →</a></p>' if len(rs) == 20 else ""
    body = (f'<article class="prose"><h1>How-to: “{H.escape(q)}”</h1>'
            f'<p class="alt"><a href="/qa/search?q={urllib.parse.quote(q)}">Search Q&amp;A</a> · <a href="/en/search?q={urllib.parse.quote(q)}">Search Wikipedia</a></p>'
            + (f'<ul class="results qres howres">{"".join(result_li(r) for r in rs)}</ul>{nxt}' if rs else "<p>No results.</p>") + "</article>")
    return hpage(q, body, q=q)


@router.get("/howto/a/{aid}", response_class=HTMLResponse)
@router.get("/howto/a/{aid}/{sl}", response_class=HTMLResponse)
def howto_article(aid: int, sl: str = ""):
    s = need()
    r = s.get(aid)
    if not r:
        return HTMLResponse(hpage("Not found", "<article class='prose'><h1>Not in the offline copy</h1><p>No how-to guide with this id.</p>"
                                  "<p><a href='/howto/'>Browse how-to guides</a> or use the search box above.</p></article>"), 404)
    _, title, nsec, nsteps, flat, blob = r
    want = slug(title)
    if sl != want:
        return RedirectResponse(f"/howto/a/{aid}/{want}", 301)
    d = json.loads(zlib.decompress(blob).decode("utf-8"))
    parts = [f'<article class="howto" data-checklist="1"><h1 class="title">{H.escape(title)}</h1>',
             f'<div class="qmeta">{nsec} method{"s" if nsec != 1 else ""} · {nsteps} steps · wikiHow</div>']
    for sec in d["sec"]:
        if sec["label"]:
            parts.append(f'<h2 class="meth">{H.escape(sec["label"])}</h2>')
        items = []
        for h, t in sec["steps"]:
            items.append(f'<li>{"<b class=sh>" + H.escape(fix_runon(h)) + "</b>" if h else ""}<div class="content">{blocks(t) if t else ""}</div></li>')
        parts.append(f'<ol class="steps">{"".join(items)}</ol>')
        if sec.get("extra"):
            parts.append('<div class="flatnote">In the source dataset the details of this method are not separated per step:</div>'
                         f'<div class="content flatx">{blocks(sec["extra"])}</div>')
    parts.append(
        f'<div class="src">Source: <a href="{H.escape(wikihow_url(title), True)}" rel="noopener">wikiHow</a> (link derived from the title, the dataset has no URLs; '
        f'authors and history are listed there) · text from the WikiHow research dataset (Koupaee &amp; Wang 2018, '
        f'<a href="https://arxiv.org/abs/1810.09305" rel="noopener">arXiv:1810.09305</a>), 2018 snapshot · licensed {LICENSE}, '
        f'personal non-commercial use · no images offline.</div></article>')
    first = next((x[0] for sec in d["sec"] for x in sec["steps"] if x[0]), "")
    return hpage(title, "".join(parts), description=fix_runon(first)[:200], kind="howto")
