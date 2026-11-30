"""Stack Exchange Q&A reader: /qa/ routes (read-only, backed by <data>/se/<site>/qa.sqlite built by sebuild.py)."""
import html as H
import math
import os
import random
import re
import sqlite3
import threading
import urllib.parse
import zlib
from html.parser import HTMLParser

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

DATA = os.environ.get("XP_DATA", "/data")
SE_DIR = os.path.join(DATA, "se")
SITE_ORDER = ["askubuntu", "superuser", "unix", "serverfault"]
router = APIRouter()


# ----------------------------------------------------------------------------------------------- store
class Site:
    def __init__(self, key: str):
        self.key = key
        self.path = os.path.join(SE_DIR, key, "qa.sqlite")
        self._local = threading.local()
        self.meta = dict(self.conn().execute("SELECT k, v FROM meta"))
        self.name = self.meta.get("name", key)
        self.domain = self.meta.get("domain", "")
        self.dump_date = self.meta.get("dump_date", "")
        self.nq = int(self.meta.get("questions", 0))
        self.na = int(self.meta.get("answers", 0))
        r = self.conn().execute("SELECT MIN(id), MAX(id) FROM q").fetchone()
        self.min_id, self.max_id = r

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(f"file:{self.path}?mode=ro&immutable=1", uri=True, check_same_thread=False)
            c.execute("PRAGMA cache_size=-32768")
            c.execute("PRAGMA mmap_size=0")
            self._local.c = c
        return c

    def question(self, qid: int):
        return self.conn().execute(
            "SELECT id, title, tags, score, accepted, answers, views, created, owner, closed, body FROM q WHERE id=?", (qid,)).fetchone()

    def answers(self, qid: int):
        return self.conn().execute(
            "SELECT a.id, a.score, a.created, a.owner, a.body, (a.id = q.accepted) AS acc FROM a JOIN q ON q.id=a.qid "
            "WHERE a.qid=? ORDER BY acc DESC, a.score DESC, a.id", (qid,)).fetchall()

    def answer_qid(self, aid: int):
        r = self.conn().execute("SELECT qid FROM a WHERE id=?", (aid,)).fetchone()
        return r[0] if r else None

    def random_id(self):
        c = self.conn()
        for _ in range(30):
            r = c.execute("SELECT id FROM q WHERE id>=? LIMIT 1", (random.randint(self.min_id, self.max_id),)).fetchone()
            if r:
                return r[0]

    def popular(self, n=20):
        return self.conn().execute("SELECT id, title, score, answers, tags FROM q ORDER BY score DESC LIMIT ?", (n,)).fetchall()

    def snippet(self, body_blob, n=230):
        t = plain_text(zlib.decompress(body_blob).decode("utf-8", "replace"))
        return t[: n - 1] + "…" if len(t) > n else t

    def search(self, q: str, limit=20, offset=0, tag=None):
        """Returns list of dicts (id, title, tags, score, answers, snippet) best first."""
        toks = re.findall(r"\w+", q, re.U)
        if tag is None and not toks:
            return []
        c = self.conn()
        col = ""
        ids = []
        if tag is not None:
            phrase = '"' + tag.replace("-", " ").replace('"', "") + '"'
            m = f"tags : {phrase}"
            try:
                rows = c.execute("SELECT rowid FROM fts WHERE fts MATCH ? LIMIT 6000", (m,)).fetchall()
            except sqlite3.OperationalError:
                rows = []
            cand = [r[0] for r in rows]
            if not cand:
                return []
            marks = ",".join("?" * len(cand))
            rs = c.execute(f"SELECT id FROM q WHERE id IN ({marks}) ORDER BY score DESC LIMIT ? OFFSET ?", (*cand, limit, offset)).fetchall()
            ids = [(r[0], 0.0) for r in rs]
        else:
            ids = self._fts(toks, 150)
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        info = {r[0]: r for r in c.execute(
            f"SELECT id, title, tags, score, answers, body, accepted, views FROM q WHERE id IN ({marks})", [i for i, _ in ids])}
        scored = []
        for i, r in ids:
            row = info.get(i)
            if not row:
                continue
            prior = 1.5 * math.log(1 + max(row[3], 0)) + 0.6 * math.log(1 + row[4]) + (0.8 if row[6] else 0)
            scored.append((r - prior, row))
        if tag is None:
            scored.sort(key=lambda x: x[0])
            scored = scored[offset: offset + limit]
        return [{"id": row[0], "title": row[1], "tags": row[2], "score": row[3], "answers": row[4], "accepted": bool(row[6]),
                 "snippet": self.snippet(row[5])} for _, row in scored]

    def _fts(self, toks, limit):
        c = self.conn()
        toks = toks[:12]

        def q_and():
            parts = [f'"{t}"' for t in toks]
            if len(toks[-1]) >= 3:
                parts[-1] = f'"{toks[-1]}"*'
            return " AND ".join(parts)

        def run(m):
            try:
                return c.execute("SELECT rowid, bm25(fts, 10.0, 4.0, 1.0) r FROM fts WHERE fts MATCH ? ORDER BY r LIMIT ?", (m, limit)).fetchall()
            except sqlite3.OperationalError:
                return []

        rows = run(q_and())
        if len(rows) < 8 and len(toks) > 1:
            # relaxed: OR over the rarer terms (very common words would force a scan of most of the corpus)
            ranked = sorted(toks, key=lambda t: self.df(t))
            use = [t for t in ranked if self.df(t) < max(5, self.nq * 0.25)] or ranked[:2]
            seen = {i for i, _ in rows}
            for i, r in run(" OR ".join(f'"{t}"' for t in use[:6])):
                if i not in seen:
                    rows.append((i, r + 4.0))  # strict (all-terms) matches stay ahead
        return rows

    _df_cache: dict = {}

    def df(self, tok: str) -> int:
        k = (self.key, tok.lower())
        v = Site._df_cache.get(k)
        if v is None:
            try:
                v = self.conn().execute("SELECT COUNT(*) FROM (SELECT rowid FROM fts WHERE fts MATCH ? LIMIT 200000)", (f'"{tok}"',)).fetchone()[0]
            except sqlite3.OperationalError:
                v = 0
            Site._df_cache[k] = v
        return v


SITES: dict[str, Site] = {}


def load_sites():
    SITES.clear()
    if not os.path.isdir(SE_DIR):
        return
    keys = [k for k in os.listdir(SE_DIR) if os.path.exists(os.path.join(SE_DIR, k, "qa.sqlite"))]
    for k in sorted(keys, key=lambda k: (SITE_ORDER.index(k) if k in SITE_ORDER else 99, k)):
        try:
            SITES[k] = Site(k)
        except Exception as e:  # unreadable/incomplete site: skip
            print(f"[xandpedia] skipping Q&A site {k}: {e}", flush=True)


load_sites()

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
JUNK_RE = re.compile(r"(?is)<(script|style)\b.*?</\1>")
BLOCK_RE = re.compile(r"(?i)</?(?:p|br|li|ul|ol|pre|div|h[1-6]|tr|td|th|table|blockquote|hr)\b[^>]*>")


def plain_text(html_body: str) -> str:
    t = BLOCK_RE.sub(" ", JUNK_RE.sub(" ", html_body))
    return WS_RE.sub(" ", H.unescape(TAG_RE.sub("", t))).strip()


# ------------------------------------------------------------------------------------------- sanitizer
ALLOWED = {"p", "br", "hr", "pre", "code", "a", "ul", "ol", "li", "strong", "b", "em", "i", "u", "s", "strike", "del", "ins",
           "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tfoot", "tr", "th", "td", "sup", "sub",
           "kbd", "dl", "dt", "dd", "small", "details", "summary"}
VOID = {"br", "hr"}
DROP_CONTENT = {"script", "style", "iframe", "object", "embed", "noscript", "template", "svg", "math", "video", "audio", "form"}


class Sanitizer(HTMLParser):
    def __init__(self, site: Site):
        super().__init__(convert_charrefs=True)
        self.site = site
        self.out = []
        self.stack = []
        self.skip = 0
        self.in_a = False
        self.img_close = []

    # link rewriting ------------------------------------------------------------------------------
    def href(self, h: str):
        h = (h or "").strip()
        if not h:
            return None, False
        if h.startswith("#"):
            return h, False
        if re.match(r"(?i)^(javascript|data|vbscript):", h):
            return None, False
        d = re.escape(self.site.domain)
        k = self.site.key
        m = re.match(rf"(?i)^(?:https?:)?//(?:www\.)?{d}(/.*)?$", h)
        path = m.group(1) or "/" if m else (h if h.startswith("/") and not h.startswith("//") else None)
        if path is not None:
            m = re.match(r"^/(?:questions|q)/(\d+)(?:/[^/?#]*)?(?:/(\d+))?(?:[?#](.*))?$", path)
            if m:
                frag = ""
                if m.group(2):
                    frag = "#a" + m.group(2)
                elif m.group(3) and m.group(3).isdigit():
                    frag = "#a" + m.group(3)
                return f"/qa/{k}/q/{m.group(1)}{frag}", False
            m = re.match(r"^/a/(\d+)(?:/\d+)?(?:[?#].*)?$", path)
            if m:
                return f"/qa/{k}/a/{m.group(1)}", False
            m = re.match(r"^/questions/tagged/([^/?#]+)", path)
            if m:
                return f"/qa/{k}/tag/{m.group(1)}", False
            return f"https://{self.site.domain}{path}", True
        if re.match(r"(?i)^(https?:|mailto:|ftp:)", h):
            return h, True
        if h.startswith("//"):
            return "https:" + h, True
        return None, False

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if tag in DROP_CONTENT:
                self.skip += 1
            return
        if tag in DROP_CONTENT:
            self.skip = 1
            return
        a = dict(attrs)
        if tag == "img":
            alt = (a.get("alt") or a.get("title") or "").strip()
            src, _ = self.href(a.get("src"))
            label = f"[image: {alt}]" if alt and not alt.lower().startswith("enter image description") else "[image]"
            if src and src.startswith("http"):
                self.out.append(f'<a class="imglink" href="{H.escape(src, True)}" rel="noopener nofollow" title="remote image (not loaded offline)">{H.escape(label)}</a>')
            else:
                self.out.append(f'<span class="imglink">{H.escape(label)}</span>')
            return
        if tag not in ALLOWED:
            return
        if tag == "a":
            href, ext = self.href(a.get("href"))
            if self.in_a:
                return
            if not href:
                self.stack.append("a#span")
                self.out.append("<span>")
                self.in_a = True
                return
            cls = ' class="ext" rel="noopener nofollow"' if ext else ""
            self.out.append(f'<a href="{H.escape(href, True)}"{cls}>')
            self.stack.append("a")
            self.in_a = True
            return
        if tag in VOID:
            self.out.append(f"<{tag}>")
            return
        if tag == "table":
            self.out.append('<div class="tw">')
        self.out.append(f"<{tag}>")
        self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and tag != "img" and tag in ALLOWED:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip:
            if tag in DROP_CONTENT:
                self.skip -= 1
            return
        if tag == "a":
            key = "a#span" if "a#span" in self.stack and (not self.stack or self.stack[-1] == "a#span") else "a"
            if key not in self.stack:
                return
            self._close(key)
            self.in_a = False
            return
        if tag in VOID or tag not in ALLOWED or tag not in self.stack:
            return
        self._close(tag)

    def _close(self, tag):
        while self.stack:
            t = self.stack.pop()
            if t == "a#span":
                self.out.append("</span>")
                self.in_a = False
            else:
                self.out.append(f"</{t}>")
                if t == "a":
                    self.in_a = False
                if t == "table":
                    self.out.append("</div>")
            if t == tag:
                break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(H.escape(data, quote=False))

    def result(self):
        while self.stack:
            self._close(self.stack[-1])
        return "".join(self.out)


def clean(body_blob, site: Site) -> str:
    s = Sanitizer(site)
    s.feed(zlib.decompress(body_blob).decode("utf-8", "replace"))
    s.close()
    return s.result()


# -------------------------------------------------------------------------------------------- helpers
def slug(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:80]


def licence(date: str):
    if date < "2011-04-08":
        return "2.5"
    if date < "2018-05-02":
        return "3.0"
    return "4.0"


def lic_link(date):
    v = licence(date)
    return f'<a href="https://creativecommons.org/licenses/by-sa/{v}/" rel="noopener">CC BY-SA {v}</a>'


def fmt_date(d):
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if re.fullmatch(r"\d{8}", d or "") else d or "?"


def site_or_404(key: str) -> Site:
    s = SITES.get(key)
    if not s:
        raise HTTPException(404, f"Q&A site '{key}' is not installed")
    return s


def qpage(title, body, site=None, q="", description="", kind=""):
    from .server import page
    return page("en", title, body, q=q, description=description, qa=site or "all", kind=kind)


def result_li(site: Site, r, show_site=False):
    tags = " ".join(f'<a class="tag" href="/qa/{site.key}/tag/{H.escape(t, True)}">{H.escape(t)}</a>' for t in r["tags"].split()[:6])
    badge = f'<span class="sc{" ok" if r["accepted"] else ""}" title="score / answers">{r["score"]}</span>'
    return (f'<li>{badge}<div><a href="/qa/{site.key}/q/{r["id"]}/{slug(r["title"])}">{H.unescape(H.escape(r["title"]))}</a>'
            + (f' <small class="site">{H.escape(site.name)}</small>' if show_site else "")
            + f'<p>{H.escape(r["snippet"])}</p><div class="tags">{tags} <small>{r["answers"]} answer{"s" if r["answers"] != 1 else ""}</small></div></div></li>')


def random_picks(n=4):
    """n random (site, id, title) across sites, for the home page."""
    out = []
    if not SITES:
        return out
    sites = list(SITES.values())
    for k in range(n):
        s = sites[k % len(sites)]
        i = s.random_id()
        r = s.conn().execute("SELECT title FROM q WHERE id=?", (i,)).fetchone() if i else None
        if r:
            out.append((s, i, r[0]))
    return out


def qa_hits(q: str, per_site=3):
    """Top few matches across all sites (for the 'Also in Q&A' box on the Wikipedia results page)."""
    out = []
    for s in SITES.values():
        try:
            for r in s.search(q, per_site):
                out.append((s, r))
        except Exception:
            pass
    return out


# ----------------------------------------------------------------------------------------------- routes
@router.get("/qa", include_in_schema=False)
def qa_noslash():
    return RedirectResponse("/qa/", 307)


@router.get("/qa/", response_class=HTMLResponse)
def qa_home():
    if not SITES:
        return HTMLResponse(qpage("Q&A", "<article class='prose'><h1>Q&amp;A</h1><p>No Stack Exchange data installed yet. "
                                  "See the README (<code>update-linux.sh se</code>).</p></article>"), 200)
    cards = "".join(
        f'<a class="card" href="/qa/{k}/"><b>{H.escape(s.name)}</b><span>{H.escape(s.domain)}</span>'
        f'<small>{s.nq:,} questions · {s.na:,} answers · dump {fmt_date(s.dump_date)}</small></a>' for k, s in SITES.items())
    body = ('<section class="hero"><h1>Q&amp;A</h1><p>Stack Exchange, offline: Ubuntu, Windows, Linux and sysadmin questions with their answers.</p>'
            '<form class="bigsearch" action="/qa/search" method="get"><input name="q" type="search" placeholder="Search all Q&amp;A sites…"></form>'
            f'<div class="cards">{cards}</div></section>')
    return qpage("Q&A", body)


@router.get("/qa/search", response_class=HTMLResponse)
def qa_search_all(q: str = ""):
    q = q.strip()
    if not q:
        return RedirectResponse("/qa/", 302)
    blocks = []
    per = []
    for s in SITES.values():
        rs = s.search(q, 8)
        if rs:
            per.append((s, rs))
    for s, rs in per:
        blocks.append(f'<h2 class="sitehd"><a href="/qa/{s.key}/search?q={urllib.parse.quote(q)}">{H.escape(s.name)}</a></h2>'
                      f'<ul class="results qres">{"".join(result_li(s, r) for r in rs)}</ul>'
                      f'<p class="more"><a href="/qa/{s.key}/search?q={urllib.parse.quote(q)}">More from {H.escape(s.name)} →</a></p>')
    from .howto import box_html, howto_hits
    body = (f'<article class="prose"><h1>Q&amp;A results for “{H.escape(q)}”</h1>' + box_html(q, howto_hits(q, 4), "qabox hwbox") + ("".join(blocks) or "<p>No results.</p>") + "</article>")
    return qpage(q, body, q=q)


@router.get("/qa/random")
def qa_random():
    s = random.choice(list(SITES.values())) if SITES else None
    if not s:
        raise HTTPException(404)
    return RedirectResponse(f"/qa/{s.key}/q/{s.random_id()}", 302, headers={"Cache-Control": "no-store"})


@router.get("/qa/{site}/", response_class=HTMLResponse)
def site_home(site: str):
    s = site_or_404(site)
    items = "".join(f'<li><a href="/qa/{site}/q/{i}/{slug(t)}">{H.escape(t)}</a><span>{sc} votes · {n} answers · {H.escape(" ".join(tg.split()[:4]))}</span></li>'
                    for i, t, sc, n, tg in s.popular(15))
    body = (f'<section class="hero"><h1>{H.escape(s.name)}</h1><p>{s.nq:,} questions · {s.na:,} answers · dump {fmt_date(s.dump_date)}</p>'
            f'<form class="bigsearch" action="/qa/{site}/search" method="get"><input name="q" type="search" placeholder="Search {H.escape(s.name)}…"></form>'
            f'<a class="btn" href="/qa/{site}/random">Random question</a></section>'
            f'<section class="prose"><h2>Top questions</h2><ul class="feat">{items}</ul></section>')
    return qpage(s.name, body, site=site)


@router.get("/qa/{site}/random")
def site_random(site: str):
    s = site_or_404(site)
    i = s.random_id()
    return RedirectResponse(f"/qa/{site}/q/{i}", 302, headers={"Cache-Control": "no-store"})


@router.get("/qa/{site}/search", response_class=HTMLResponse)
def site_search(site: str, q: str = "", page: int = 1):
    s = site_or_404(site)
    q = q.strip()
    if not q:
        return RedirectResponse(f"/qa/{site}/", 302)
    page = max(1, page)
    rs = s.search(q, 20, (page - 1) * 20)
    nxt = (f'<p class="more"><a href="/qa/{site}/search?q={urllib.parse.quote(q)}&page={page+1}">Next →</a></p>'
           if len(rs) == 20 else "")
    body = (f'<article class="prose"><h1>{H.escape(s.name)}: “{H.escape(q)}”</h1>'
            f'<p class="alt"><a href="/qa/search?q={urllib.parse.quote(q)}">Search all Q&amp;A sites</a> · <a href="/search?q={urllib.parse.quote(q)}">Search everything</a></p>'
            + (f'<ul class="results qres">{"".join(result_li(s, r) for r in rs)}</ul>{nxt}' if rs else "<p>No results.</p>") + "</article>")
    return qpage(q, body, site=site, q=q)


@router.get("/qa/{site}/tag/{tag}", response_class=HTMLResponse)
def site_tag(site: str, tag: str, page: int = 1):
    s = site_or_404(site)
    tag = urllib.parse.unquote(tag)
    page = max(1, page)
    rs = s.search("", 20, (page - 1) * 20, tag=tag)
    nxt = f'<p class="more"><a href="/qa/{site}/tag/{urllib.parse.quote(tag)}?page={page+1}">Next →</a></p>' if len(rs) == 20 else ""
    body = (f'<article class="prose"><h1>{H.escape(s.name)} · tag <span class="tag">{H.escape(tag)}</span></h1>'
            + (f'<ul class="results qres">{"".join(result_li(s, r) for r in rs)}</ul>{nxt}' if rs else "<p>No questions with this tag in the offline copy.</p>")
            + "</article>")
    return qpage(f"[{tag}]", body, site=site)


@router.get("/qa/{site}/a/{aid}")
def answer_redirect(site: str, aid: int):
    s = site_or_404(site)
    qid = s.answer_qid(aid)
    if qid is None:
        return notfound(s, aid, f"https://{s.domain}/a/{aid}")
    return RedirectResponse(f"/qa/{site}/q/{qid}#a{aid}", 302)


def notfound(s: Site, qid, orig):
    body = (f'<article class="prose"><h1>Not in the offline copy</h1><p>This {H.escape(s.name)} post (#{qid}) is not in the offline copy '
            f'(unanswered or closed questions with no votes are left out, and the dump is a snapshot).</p>'
            f'<p><a href="/qa/{s.key}/">Browse {H.escape(s.name)}</a> or search above.</p>'
            f'<p>Original: <a href="{H.escape(orig, True)}" rel="noopener">{H.escape(orig)}</a> (needs internet).</p></article>')
    return HTMLResponse(qpage("Not found", body, site=s.key), 404)


@router.get("/qa/{site}/q/{qid}", response_class=HTMLResponse)
@router.get("/qa/{site}/q/{qid}/{sl}", response_class=HTMLResponse)
def question_page(site: str, qid: int, sl: str = ""):
    s = site_or_404(site)
    r = s.question(qid)
    if not r:
        return notfound(s, qid, f"https://{s.domain}/q/{qid}")
    _, title, tags, score, accepted, nans, views, created, owner, closed, body = r
    want = slug(title)
    if sl != want:
        return RedirectResponse(f"/qa/{site}/q/{qid}/{want}", 301)
    tag_html = " ".join(f'<a class="tag" href="/qa/{site}/tag/{H.escape(t, True)}">{H.escape(t)}</a>' for t in tags.split())
    parts = [
        f'<article class="qa"><h1 class="title">{H.escape(title)}</h1>',
        f'<div class="qmeta">Asked {H.escape(created)} · viewed {views:,} times · {H.escape(s.name)}'
        + (' · <span class="closed">closed on the original site</span>' if closed else "") + "</div>",
        f'<div class="post q"><div class="vote"><b>{score}</b><small>votes</small></div><div class="pb"><div class="content">{clean(body, s)}</div>'
        f'<div class="tags">{tag_html}</div><div class="by">asked {H.escape(created)} by {H.escape(owner)} · {lic_link(created)}</div></div></div>',
    ]
    ans = s.answers(qid)
    parts.append(f'<h2 class="ah">{len(ans)} Answer{"s" if len(ans) != 1 else ""}</h2>' if ans else '<h2 class="ah">No answers</h2>')
    for aid, asc, adate, aowner, abody, acc in ans:
        parts.append(
            f'<div class="post a{" acc" if acc else ""}" id="a{aid}"><div class="vote"><b>{asc}</b><small>votes</small>'
            + ('<span class="tick" title="Accepted answer">&#10003;</span>' if acc else "")
            + f'</div><div class="pb">' + ('<div class="accb">&#10003; Accepted answer</div>' if acc else "")
            + f'<div class="content">{clean(abody, s)}</div>'
              f'<div class="by">answered {H.escape(adate)} by {H.escape(aowner)} · {lic_link(adate)} · <a href="#a{aid}">link</a></div></div></div>')
    orig = f"https://{s.domain}/q/{qid}"
    parts.append(
        f'<div class="src">Source: <a href="{orig}" rel="noopener">{s.domain}/q/{qid}</a> (authors and history there) · '
        f'data dump {fmt_date(s.dump_date)} · content from Stack Exchange, licensed CC BY-SA (2.5, 3.0 or 4.0 depending on when each post was written, '
        f'see the link on each post) · <a href="https://stackoverflow.com/legal/terms-of-service/public-network#licensing" rel="noopener">attribution terms</a> · '
        f'no images are included offline.</div></article>')
    plain = plain_text(zlib.decompress(body).decode("utf-8", "replace"))[:200]
    return qpage(title, "".join(parts), site=site, description=plain, kind="question")
