"""XandPedia web reader (FastAPI). Reads dumps + indexes from XP_DATA (mounted read-only)."""
import difflib
import html as H
import os
import re
import threading
import time
import urllib.parse
from collections import OrderedDict

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from .render import Renderer, plain
from .store import Wiki, norm_key
from . import qa as QA
from . import howto as HOWTO

DATA = os.environ.get("XP_DATA", "/data")
CACHE_MB = int(os.environ.get("XP_CACHE_MB", "128"))
CACHE_MAX_ENTRIES = int(os.environ.get("XP_CACHE_ENTRIES", "300"))
LANG_NAMES = {"en": ("English", "Wikipedia in English"), "pt": ("Português", "Wikipédia em português")}
UI = {
    "en": {"search": "Search XandPedia", "random": "Random article", "home": "Home", "about": "About", "contents": "Contents",
           "redirected": "Redirected from", "categories": "Categories", "other": "Read in", "results": "Search results for",
           "none": "No results.", "notfound": "No article with this title in the offline copy.", "go": "Search", "theme": "Theme",
           "source": "Source", "disambig": "This is a disambiguation page.", "noimg": "Images are not included in this offline copy.",
           "title_matches": "Title matches", "text_matches": "Text matches"},
    "pt": {"search": "Pesquisar na XandPedia", "random": "Artigo aleatório", "home": "Início", "about": "Sobre", "contents": "Conteúdo",
           "redirected": "Redirecionado de", "categories": "Categorias", "other": "Ler em", "results": "Resultados da pesquisa por",
           "none": "Nenhum resultado.", "notfound": "Nenhum artigo com este título na cópia offline.", "go": "Pesquisar", "theme": "Tema",
           "source": "Fonte", "disambig": "Esta é uma página de desambiguação.", "noimg": "As imagens não estão incluídas nesta cópia offline.",
           "title_matches": "Títulos", "text_matches": "Texto"},
}

app = FastAPI(title="XandPedia", docs_url=None, redoc_url=None, openapi_url=None)
STATIC = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.add_middleware(GZipMiddleware, minimum_size=700, compresslevel=5)


def _static_version():
    try:
        return str(int(max(os.path.getmtime(os.path.join(STATIC, f)) for f in os.listdir(STATIC))))
    except OSError:
        return "0"


STATIC_V = _static_version()


@app.middleware("http")
async def cache_headers(request: Request, call_next):
    resp = await call_next(request)
    p = request.url.path
    if p.startswith("/static/"):
        # url carries ?v=<mtime>, so the file can be cached hard; without it keep a short cache
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.query_params.get("v") else "public, max-age=3600"
    elif "cache-control" not in resp.headers and resp.status_code == 200 and resp.headers.get("content-type", "").startswith("text/html"):
        resp.headers["Cache-Control"] = "private, max-age=60"
    return resp

WIKIS: dict[str, Wiki] = {}


def load_wikis():
    WIKIS.clear()
    if not os.path.isdir(DATA):
        return
    for lang in sorted(os.listdir(DATA)):
        p = os.path.join(DATA, lang)
        if os.path.isdir(p) and re.fullmatch(r"[a-z]{2,3}", lang) and lang not in ("se", "howto"):  # data/se/ = Q&A sites, data/howto/ = How-to (not Wikipedia languages)
            try:
                w = Wiki(lang, DATA)
            except Exception as e:  # incomplete / unreadable language: skip, don't kill the server
                print(f"[xandpedia] skipping {lang}: {e}", flush=True)
                continue
            if w.available:
                WIKIS[lang] = w
    # sensible order: en first, pt second
    order = {"en": 0, "pt": 1}
    for k in sorted(WIKIS, key=lambda k: (order.get(k, 9), k)):
        WIKIS[k] = WIKIS.pop(k)


load_wikis()


# ---------------------------------------------------------------- rendered-page LRU cache
class LRU:
    def __init__(self, max_bytes, max_entries):
        self.d = OrderedDict()
        self.bytes = 0
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.lock = threading.Lock()

    def get(self, k):
        with self.lock:
            v = self.d.get(k)
            if v is not None:
                self.d.move_to_end(k)
            return v

    def put(self, k, v, size):
        with self.lock:
            if k in self.d:
                self.bytes -= self.d.pop(k)[1]
            self.d[k] = (v, size)
            self.bytes += size
            while self.d and (self.bytes > self.max_bytes or len(self.d) > self.max_entries):
                _, (_, s) = self.d.popitem(last=False)
                self.bytes -= s


CACHE = LRU(CACHE_MB * 1024 * 1024, CACHE_MAX_ENTRIES)


def fmt_date(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if re.fullmatch(r"\d{8}", d or "") else d or "?"


def wiki_or_404(lang):
    w = WIKIS.get(lang)
    if not w:
        raise HTTPException(404, f"Language '{lang}' is not installed")
    return w


def url_title(t):
    return urllib.parse.quote(t.replace(" ", "_"), safe="/()_,'!*:@$;=+~-.")


# ------------------------------------------------------------------------------ layout
def page(lang, title, body, q="", extra_head="", description="", qa=None, howto=False, kind="", section=None):
    """qa: None for Wikipedia pages, else "all" or a Q&A site key. kind: article/question/howto (enables bookmarks + recent list).
    section: override for the highlighted header section (home, about)."""
    u = UI.get(lang, UI["en"])
    sec = "howto" if howto else "qa" if qa else (section or "wiki")
    langs = "".join(
        f'<a class="lang{" cur" if k == lang and sec == "wiki" else ""}" href="/{k}/" title="{H.escape(LANG_NAMES.get(k, (k, k))[1])}" '
        f'aria-label="{H.escape(LANG_NAMES.get(k, (k, k))[1])}">{k.upper()}</a>' for k in WIKIS)

    def cur(x):
        return ' class="sec cur" aria-current="page"' if sec == x else ' class="sec"'
    rnd = "/howto/random" if sec == "howto" else "/qa/random" if sec == "qa" else f"/{lang}/random"
    d = WIKIS[lang].meta.get("dump_date", "") if lang in WIKIS else ""
    ph = "Search Wikipedia, Q&amp;A and How-to" if lang == "en" else u["search"]
    foot_name = 'How-to guides (wikiHow dataset, offline)' if howto else 'Stack Exchange Q&amp;A (offline)' if qa else H.escape(LANG_NAMES.get(lang, (lang, ''))[1])
    return f"""<!doctype html>
<html lang="{lang if not (qa or howto) else 'en'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{H.escape(title)} – XandPedia</title>
<meta name="description" content="{H.escape(description)}">
<script>try{{var s=localStorage,r=document.documentElement,t=s.getItem('xp-theme'),f=s.getItem('xp-fs'),w=s.getItem('xp-width');if(t)r.setAttribute('data-theme',t);if(f)r.style.setProperty('--fs',f);if(w)r.setAttribute('data-width',w)}}catch(e){{}}</script>
<link rel="stylesheet" href="/static/style.css?v={STATIC_V}">{extra_head}
</head><body data-lang="{'qa' if qa else 'howto' if howto else lang}" data-wlang="{lang}" data-section="{sec}" data-kind="{kind}">
<a class="skip" href="#main">Skip to content</a>
<header class="top"><div class="bar">
<a class="logo" href="/" aria-label="XandPedia home">X<span>andPedia</span></a>
<form class="sf" action="/search" method="get" role="search" autocomplete="off">
<input type="hidden" name="lang" value="{lang if lang in WIKIS else 'en'}">
<input id="q" name="q" type="search" value="{H.escape(q)}" placeholder="{ph}" aria-label="Search XandPedia" autocapitalize="off" spellcheck="false" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="sug">
<button type="submit" aria-label="{u['go']}">&#128269;</button><ul id="sug" role="listbox" aria-label="Suggestions" hidden></ul></form>
<div class="tools" role="group" aria-label="Reading options">
<button id="fsm" type="button" title="Smaller text" aria-label="Smaller text">A&minus;</button><button id="fsp" type="button" title="Larger text" aria-label="Larger text">A+</button>
<button id="wid" type="button" class="hide-s" title="Reading width" aria-label="Toggle reading width" aria-pressed="false">&harr;</button>
<button id="theme" type="button" title="{u['theme']}" aria-label="{u['theme']}">&#9680;</button></div>
</div>
<nav class="secnav" aria-label="Sections"><div class="bar2">
<span class="hgrp"><a{cur('wiki')} href="/{lang if lang in WIKIS else 'en'}/">Wikipedia</a>{langs}</span>
{'<a' + cur('qa') + ' href="/qa/" title="Stack Exchange Q&amp;A (offline)">Q&amp;A</a>' if QA.SITES else ""}
{'<a' + cur('howto') + ' href="/howto/" title="How-to guides (wikiHow dataset, offline)">How-to</a>' if HOWTO.STORE else ""}
<span class="sp"></span>
<a class="sec2" href="{rnd}" title="{u['random']}">&#127922; {u['random']}</a>
<a class="sec2{' cur' if sec == 'about' else ''}" href="/about">{u['about']}</a>
</div></nav></header>
<main id="main" tabindex="-1">{body}</main>
<footer class="foot">XandPedia · {foot_name} {('· dump ' + fmt_date(d)) if d and not qa and not howto else ''} ·
<a href="/about">{u['about']}</a> · {u['noimg']} ·
{'Text from wikiHow, <a href="https://creativecommons.org/licenses/by-nc-sa/3.0/" rel="noopener">CC BY-NC-SA 3.0</a>, personal use' if howto else 'Posts <a href="https://creativecommons.org/licenses/by-sa/4.0/" rel="noopener">CC BY-SA</a> (2.5/3.0/4.0)' if qa else 'Text <a href="https://creativecommons.org/licenses/by-sa/4.0/" rel="noopener">CC BY-SA 4.0</a>'}</footer>
<script src="/static/app.js?v={STATIC_V}" defer></script></body></html>"""


def render_article(lang: str, wiki: Wiki, hit):
    key = (lang, hit.id)
    cached = CACHE.get(key)
    if cached:
        return cached[0]
    loaded = wiki.load_wikitext(hit)
    if not loaded:
        raise HTTPException(500, "page not found in dump stream (index/dump mismatch?)")
    title, text, ts = loaded
    t0 = time.time()
    res = Renderer(lang, title).render(text, title)
    res.title, res.ts, res.ms = title, ts, int((time.time() - t0) * 1000)
    CACHE.put(key, res, len(res.html) * 2 + 2000)
    return res


def toc_html(res, u):
    items = [(l, i, t) for l, i, t in res.toc if l <= 4]
    if len(items) < 4:
        return ""
    out = [f'<li class="l{lvl}"><a href="#{H.escape(hid, quote=True)}">{H.escape(txt)}</a></li>' for lvl, hid, txt in items]
    return f'<nav class="toc" aria-label="{u["contents"]}"><details open><summary>{u["contents"]}</summary><ol>' + "".join(out) + "</ol></details></nav>"


def wiki_li(lang, r):
    return (f'<li{" class=exact" if r.get("exact") else ""}><a href="/{lang}/wiki/{url_title(r["title"])}">{H.escape(r["title"])}</a>'
            f'<p>{H.escape(r["snippet"])}</p></li>')


def did_you_mean(w: Wiki, text: str, n=8):
    """Closest titles for a missing page: shrink the typed title until a prefix matches, add full-text hits, rank by similarity."""
    key = re.sub(r"\s+", " ", text.replace("_", " ")).strip()
    if not key:
        return []
    cands = {}

    def add(t):
        if t and t not in cands:
            cands[t] = difflib.SequenceMatcher(None, key.casefold(), t.casefold()).ratio()

    # one-letter typos (missing, extra, swapped, wrong letter): exact lookups of every variant of the normalised title
    nk = norm_key(key)
    if 3 <= len(nk) <= 28:
        alpha = "abcdefghijklmnopqrstuvwxyz"
        vs = set()
        for i in range(len(nk) + 1):
            if i < len(nk):
                vs.add(nk[:i] + nk[i + 1:])
                if i + 1 < len(nk):
                    vs.add(nk[:i] + nk[i + 1] + nk[i] + nk[i + 2:])
                vs.update(nk[:i] + ch + nk[i + 1:] for ch in alpha)
            vs.update(nk[:i] + ch + nk[i:] for ch in alpha)
        vs.discard(nk)
        vs = list(vs)
        c = w._conn("index")
        for j in range(0, len(vs), 500):
            part = vs[j:j + 500]
            for t, tg, at in c.execute(
                    f"SELECT p.title, p.target, a.title FROM pages p LEFT JOIN pages a ON a.id=p.target WHERE p.key IN ({','.join('?' * len(part))})", part):
                add(at if tg is not None else t)
    for L in range(len(key), max(2, len(key) - 12), -1):
        for s_ in w.suggest(key[:L], 10):
            add(s_["to"] or s_["title"])
        if len(cands) >= 5:
            break
    try:
        for r in w.search(key, 8):
            add(r["title"])
    except Exception:
        pass
    ranked = sorted(cands.items(), key=lambda kv: -kv[1])
    return [t for t, sc in ranked[:n] if sc > 0.3]


# ------------------------------------------------------------------------------ routes
app.include_router(QA.router)
app.include_router(HOWTO.router)


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


@app.get("/", response_class=HTMLResponse)
def home():
    if not WIKIS:
        return HTMLResponse(_nodata(), 200)
    first = next(iter(WIKIS))
    wcards, wpicks = [], []
    for k, w in WIKIS.items():
        name, long = LANG_NAMES.get(k, (k, k))
        m = w.meta
        wcards.append(f'<a class="card" href="/{k}/"><b>{name}</b><span>{H.escape(long)}</span>'
                      f'<small>{int(m.get("articles", 0)):,} articles · dump {fmt_date(m.get("dump_date"))}</small></a>')
    for _ in range(4):
        h = WIKIS[first].random_hit()
        if h:
            wpicks.append(f'<li><a href="/{first}/wiki/{url_title(h.title)}">{H.escape(h.title)}</a></li>')

    def grp(title, href, cards, picks, more=""):
        return (f'<section class="grp"><h2><a href="{href}">{title}</a></h2><div class="cards">{cards}</div>'
                f'<ul class="picks" aria-label="Random picks">{picks}</ul>{more}</section>')
    groups = [grp("Wikipedia", f"/{first}/", "".join(wcards), "".join(wpicks))]
    if QA.SITES:
        qc = "".join(f'<a class="card" href="/qa/{k}/"><b>{H.escape(x.name)}</b><span>{H.escape(x.domain)}</span>'
                     f'<small>{x.nq:,} questions · {x.na:,} answers</small></a>' for k, x in QA.SITES.items())
        qp = "".join(f'<li><a href="/qa/{x.key}/q/{i}/{QA.slug(t)}">{H.escape(t)}</a> <small>{H.escape(x.name)}</small></li>' for x, i, t in QA.random_picks(4))
        groups.append(grp("Q&amp;A", "/qa/", qc, qp))
    if HOWTO.STORE:
        hc = (f'<a class="card" href="/howto/"><b>How-to guides</b><span>wikiHow dataset (2018)</span>'
              f'<small>{HOWTO.STORE.n:,} guides · {HOWTO.STORE.steps:,} steps</small></a>')
        hp = "".join(f'<li><a href="/howto/a/{i}/{HOWTO.slug(t)}">{H.escape(t)}</a></li>' for i, t, _n, _s in HOWTO.STORE.sample(4))
        groups.append(grp("How-to", "/howto/", hc, hp))
    body = (
        '<section class="hero"><h1>XandPedia</h1><p>Wikipedia, Q&amp;A and how-to guides, all offline.</p>'
        f'<form class="bigsearch" action="/search" method="get" role="search"><input type="hidden" name="lang" value="{first}">'
        '<input name="q" type="search" placeholder="Search everything…" aria-label="Search everything" autocomplete="off" data-home="1"></form>'
        '<p class="hint"><kbd>/</kbd> focuses search anywhere</p></section>'
        '<section id="mine" class="mine" hidden><div id="bm-box"></div><div id="rc-box"></div></section>'
        + "".join(groups)
    )
    return page(first, "Home", body, section="home")


def _nodata():
    return ("<!doctype html><meta charset=utf-8><title>XandPedia</title><body style='font:16px system-ui;max-width:40em;margin:3em auto'>"
            "<h1>XandPedia</h1><p>No wiki data found in the data folder (<code>" + H.escape(DATA) +
            "</code>). Expected <code>en/</code> and/or <code>pt/</code> with the dump, <code>index.sqlite</code> and <code>search.sqlite</code>. See README.md.</p>")


@app.get("/about", response_class=HTMLResponse)
def about():
    if not WIKIS:
        return HTMLResponse(_nodata())
    rows = []
    for k, w in WIKIS.items():
        m = w.meta
        name = LANG_NAMES.get(k, (k, k))[0]
        src = f"https://dumps.wikimedia.org/{k}wiki/{m.get('dump_date','')}/"
        sz = os.path.getsize(w.dump_path) / 1e9
        rows.append(
            f"<tr><td>{name} ({k})</td><td>{fmt_date(m.get('dump_date'))}</td><td>{int(m.get('articles',0)):,}</td>"
            f"<td>{int(m.get('redirects',0)):,}</td><td>{sz:.1f} GB</td><td><a href='{src}'>{k}wiki dump</a></td></tr>"
        )
    qa_about = ""
    if QA.SITES:
        qr = "".join(f"<tr><td><a href='/qa/{k}/'>{H.escape(x.name)}</a></td><td>{fmt_date(x.dump_date)}</td><td>{x.nq:,}</td><td>{x.na:,}</td>"
                     f"<td>{os.path.getsize(x.path)/1e9:.2f} GB</td><td><a href='https://{x.domain}/'>{x.domain}</a></td></tr>" for k, x in QA.SITES.items())
        qa_about = ("<h2>Q&amp;A (Stack Exchange)</h2><p>Questions and answers from the official Stack Exchange data dumps (from archive.org), "
                    "stored in one SQLite file per site with FTS5 search. Posts are licensed CC BY-SA (2.5, 3.0 or 4.0 depending on the date of each post); "
                    "every question page names the authors and links to the original. Closed or unanswered questions without votes, and negatively scored answers, are left out. "
                    "No Stack Overflow.</p><table class='wikitable'><tr><th>Site</th><th>Dump date</th><th>Questions</th><th>Answers</th><th>SQLite</th><th>Source</th></tr>"
                    + qr + "</table>")
    hw_about = ""
    if HOWTO.STORE:
        m = HOWTO.STORE.meta
        hw_about = ("<h2>How-to (wikiHow dataset)</h2><p>Step-by-step guides from the public <b>WikiHow research dataset</b> "
                    "(Koupaee &amp; Wang 2018, <a href='https://arxiv.org/abs/1810.09305'>WikiHow: A Large Scale Text Summarization Dataset</a>), file "
                    f"<code>wikihowAll.csv</code> (sha256 <code>{H.escape(m.get('csv_sha256','')[:16])}…</code>, mirrored on Hugging Face; wikihow.com itself was not crawled). "
                    f"{HOWTO.STORE.n:,} guides ({int(m.get('csv_rows',0)):,} dataset rows, one per method), {HOWTO.STORE.steps:,} steps, "
                    f"{os.path.getsize(HOWTO.STORE.path)/1e9:.2f} GB SQLite with FTS5 search. Content is from wikiHow, licensed "
                    f"{HOWTO.LICENSE}; kept here for personal, non-commercial use, with a link to the original on every page. "
                    "Limitations: a 2018 snapshot, text only (no images), no overviews or method names (methods are numbered), step text re-split from a flattened file "
                    f"(about {int(m.get('flat_methods',0)):,} methods could not be split reliably and show their details as one block).</p>")
    body = f"""<article class="prose"><h1>About XandPedia</h1>
<p>XandPedia is a fully offline reader for Wikipedia. It reads the official <code>pages-articles-multistream</code> dumps directly
(kept compressed), finds a page through a small SQLite title index, decompresses only that ~100-page block, and converts the wikitext
to HTML on the fly. No Kiwix, no ZIM files, no internet needed.</p>
<table class="wikitable"><tr><th>Wiki</th><th>Dump date</th><th>Articles</th><th>Redirects</th><th>Dump size</th><th>Source</th></tr>{''.join(rows)}</table>
{qa_about}{hw_about}<h2>License</h2><p>Article text comes from Wikipedia and is available under the
<a href="https://creativecommons.org/licenses/by-sa/4.0/">Creative Commons Attribution-ShareAlike 4.0</a> license (CC BY-SA 4.0).
Authors of each article are listed in its page history on the original site: every article page links to it. Text is shown as
rendered by this reader; formatting and some templates are simplified.</p>
<h2>Limitations</h2><ul><li><b>No images or media</b>: image/file links are shown as captions or omitted.</li>
<li>Only main-namespace articles are indexed (no Talk, User, Wikipedia:, Template: or Category pages).</li>
<li>Templates are rendered by a simplified engine: infoboxes become key/value tables, citations become footnotes, most other templates (navboxes, maintenance banners, sister-project boxes) are omitted. Lua-based content and complex parser functions are not evaluated.</li>
<li>Content is a snapshot: the dump date is shown above.</li></ul></article>"""
    return page(next(iter(WIKIS)), "About", body, section="about")


@app.get("/wiki/{title:path}")
def wiki_default(title: str):
    lang = "en" if "en" in WIKIS else next(iter(WIKIS))
    return RedirectResponse(f"/{lang}/wiki/{title}", 307)


@app.get("/api/suggest")
def api_suggest(lang: str, q: str):
    w = wiki_or_404(lang)
    return JSONResponse(w.suggest(q, 10), headers={"Cache-Control": "no-store"})


@app.get("/api/suggest-all")
def api_suggest_all(q: str, lang: str = ""):
    """Unified autocomplete: Wikipedia titles (selected language), then Q&A and How-to matches."""
    q = q.strip()
    lang = lang if lang in WIKIS else (next(iter(WIKIS)) if WIKIS else "")
    out = []
    if lang and q:
        for t in WIKIS[lang].suggest(q, 6):
            title = t["to"] or t["title"]
            out.append({"s": "wiki", "t": t["title"], "h": t["to"] or "", "u": f"/{lang}/wiki/{url_title(title)}"})
    if len(q) >= 3:
        qs = []
        for site in QA.SITES.values():
            try:
                for r in site.search(q, 1):
                    qs.append((r["score"], site, r))
            except Exception:
                pass
        for _sc, site, r in sorted(qs, key=lambda x: -x[0])[:3]:
            out.append({"s": "qa", "t": H.unescape(r["title"]), "h": site.name, "u": f"/qa/{site.key}/q/{r['id']}/{QA.slug(r['title'])}"})
        for r in HOWTO.howto_hits(q, 2):
            out.append({"s": "howto", "t": r["title"], "h": "", "u": f"/howto/a/{r['id']}/{HOWTO.slug(r['title'])}"})
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


def _summary_text(lead: str, n=300):
    lead = re.sub(r"\s+", " ", lead or "").strip()
    if len(lead) <= n:
        return lead
    cut = lead[:n]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > n * 0.6 else cut).rstrip(" ,;:") + "…"


@app.get("/{lang}/summary/{title:path}")
def summary(lang: str, title: str):
    """Small JSON for hover previews: resolved title + first ~300 characters of the lead."""
    w = wiki_or_404(lang)
    title = urllib.parse.unquote(title) if "%" in title else title
    r = w.lookup(title)
    if not r:
        return JSONResponse({"error": "not found"}, 404, headers={"Cache-Control": "public, max-age=3600"})
    hit = r[0]
    extract = w.snippet(hit.id)
    if not extract:  # no FTS database: fall back to the first paragraph of the rendered page
        res = render_article(lang, w, hit)
        m = re.search(r"<p>(.*?)</p>", re.sub(r'(?s)<table.*?</table>', "", res.html))
        extract = plain(m.group(1)) if m else ""
    return JSONResponse({"title": hit.title, "extract": _summary_text(extract), "url": f"/{lang}/wiki/{url_title(hit.title)}"},
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/search", response_class=HTMLResponse)
def search_all(q: str = "", lang: str = ""):
    """One results page for Wikipedia (chosen language), Q&A and How-to."""
    if not WIKIS:
        return HTMLResponse(_nodata())
    lang = lang if lang in WIKIS else next(iter(WIKIS))
    q = q.strip()
    if not q:
        return RedirectResponse("/", 302)
    w = WIKIS[lang]
    u = UI.get(lang, UI["en"])
    qq = urllib.parse.quote(q)
    blocks, pills = [], []
    wres = w.search(q, 8)
    if wres:
        blocks.append(('wiki', f'Wikipedia ({lang.upper()})', len(wres),
                       f'<ul class="results">{"".join(wiki_li(lang, r) for r in wres)}</ul>'
                       f'<p class="more"><a href="/{lang}/search?q={qq}&amp;list=1">All Wikipedia results →</a></p>'))
    qhits = QA.qa_hits(q, 2) if QA.SITES else []
    if qhits:
        blocks.append(('qa', 'Q&amp;A', len(qhits),
                       f'<ul class="results qres">{"".join(QA.result_li(site, r, True) for site, r in qhits)}</ul>'
                       f'<p class="more"><a href="/qa/search?q={qq}">All Q&amp;A results →</a></p>'))
    hhits = HOWTO.howto_hits(q, 6) if HOWTO.STORE else []
    if hhits:
        blocks.append(('howto', 'How-to', len(hhits),
                       f'<ul class="results qres howres">{"".join(HOWTO.result_li(r) for r in hhits)}</ul>'
                       f'<p class="more"><a href="/howto/search?q={qq}">All How-to results →</a></p>'))
    pills = "".join(f'<a class="pill" href="#r-{k}">{t} <b>{n}</b></a>' for k, t, n, _ in blocks)
    others = " · ".join(f'<a href="/search?q={qq}&amp;lang={k}">{LANG_NAMES.get(k, (k, k))[0]}</a>' for k in WIKIS if k != lang)
    if blocks:
        inner = "".join(f'<section class="rsec" id="r-{k}"><h2 class="sitehd">{t}</h2>{h}</section>' for k, t, _n, h in blocks)
    else:
        dym = did_you_mean(w, q, 6)
        li = "".join(f'<li><a href="/{lang}/wiki/{url_title(t)}">{H.escape(t)}</a></li>' for t in dym)
        inner = f'<p>{u["none"]}</p>' + (f'<p>Did you mean:</p><ul>{li}</ul>' if li else "")
    body = (f'<article class="prose usearch"><h1>Results for “{H.escape(q)}”</h1>'
            f'<div class="pills">{pills}</div>' + (f'<p class="alt">Wikipedia language: {others}</p>' if others else "") + inner + "</article>")
    return page(lang, q, body, q=q, section="search")


@app.get("/{lang}/", response_class=HTMLResponse)
def lang_home(lang: str):
    w = wiki_or_404(lang)
    u = UI.get(lang, UI["en"])
    m = w.meta
    feat = []
    for _ in range(6):
        h = w.random_hit()
        if h:
            feat.append(f'<li><a href="/{lang}/wiki/{url_title(h.title)}">{H.escape(h.title)}</a><span>{H.escape(w.snippet(h.id)[:140])}</span></li>')
    body = (
        f'<section class="hero"><h1>{H.escape(LANG_NAMES.get(lang,(lang,lang))[1])}</h1>'
        f'<p>{int(m.get("articles",0)):,} {"articles" if lang!="pt" else "artigos"} · dump {fmt_date(m.get("dump_date"))}</p>'
        f'<form class="bigsearch" action="/{lang}/search" method="get"><input name="q" type="search" placeholder="{u["search"]}…"></form>'
        f'<a class="btn" href="/{lang}/random">{u["random"]}</a></section>'
        f'<section class="prose"><ul class="feat">{"".join(feat)}</ul></section>'
    )
    return page(lang, u["home"], body)


@app.get("/{lang}/random")
def random_article(lang: str):
    w = wiki_or_404(lang)
    h = w.random_hit()
    if not h:
        raise HTTPException(404)
    return RedirectResponse(f"/{lang}/wiki/{url_title(h.title)}", 302, headers={"Cache-Control": "no-store"})


@app.get("/{lang}/search", response_class=HTMLResponse)
def search(lang: str, q: str = "", list_all: int = Query(0, alias="list")):
    w = wiki_or_404(lang)
    u = UI.get(lang, UI["en"])
    q = q.strip()
    if not q:
        return page(lang, u["search"], "<p></p>")
    res = w.lookup(q)
    if res and not list_all and res[0].title.casefold() == q.casefold().replace("_", " "):
        return RedirectResponse(f"/{lang}/wiki/{url_title(res[0].title)}", 302)
    results = w.search(q, 30)
    items = "".join(
        f'<li{" class=exact" if r["exact"] else ""}><a href="/{lang}/wiki/{url_title(r["title"])}">{H.escape(r["title"])}</a>'
        f'<p>{H.escape(r["snippet"])}</p></li>'
        for r in results
    )
    qa_box = ""
    if QA.SITES and lang == "en":
        hits = QA.qa_hits(q, 2)
        if hits:
            li = "".join(f'<li><a href="/qa/{x.key}/q/{r["id"]}/{QA.slug(r["title"])}">{H.escape(r["title"])}</a> <small>{H.escape(x.name)}</small></li>'
                         for x, r in hits)
            qa_box = (f'<aside class="qabox"><b>Also in Q&amp;A</b><ul>{li}</ul>'
                      f'<a href="/qa/search?q={urllib.parse.quote(q)}">All Q&amp;A results →</a></aside>')
    hw_box = HOWTO.box_html(q, HOWTO.howto_hits(q, 4), "qabox hwbox") if (HOWTO.STORE and lang == "en") else ""
    body = (f'<article class="prose"><h1>{u["results"]} “{H.escape(q)}”</h1><p class="alt"><a href="/search?q={urllib.parse.quote(q)}&amp;lang={lang}">Search everything</a></p>{qa_box}{hw_box}'
            + (f'<ul class="results">{items}</ul>' if items else f'<p>{u["none"]}</p>') + "</article>")
    return page(lang, f'{q}', body, q=q)


@app.get("/{lang}/wiki/{title:path}", response_class=HTMLResponse)
def article(lang: str, title: str, request: Request):
    w = wiki_or_404(lang)
    u = UI.get(lang, UI["en"])
    title = urllib.parse.unquote(title) if "%" in title else title
    r = w.lookup(title)
    if not r:
        shown = title.replace("_", " ")
        dym = did_you_mean(w, shown, 8)
        li = "".join(f'<li><a href="/{lang}/wiki/{url_title(t)}">{H.escape(t)}</a></li>' for t in dym)
        top = (f'<p class="dym">Did you mean <a href="/{lang}/wiki/{url_title(dym[0])}"><b>{H.escape(dym[0])}</b></a>?</p>' if dym else "")
        body = (f'<article class="prose"><h1>{H.escape(shown)}</h1><p>{u["notfound"]}</p>{top}'
                + (f'<h2 class="sitehd">Similar titles</h2><ul>{li}</ul>' if li else "")
                + f'<p><a href="/search?q={urllib.parse.quote(shown)}&amp;lang={lang}">Search everything for “{H.escape(shown)}”</a></p></article>')
        return HTMLResponse(page(lang, shown, body, q=shown), 404)
    hit, redirected_from, frag = r
    canonical = f"/{lang}/wiki/{url_title(hit.title)}"
    if request.url.path != canonical and urllib.parse.unquote(request.url.path) != urllib.parse.unquote(canonical):
        loc = canonical + (f"?from={urllib.parse.quote(redirected_from)}" if redirected_from else "")
        if frag:
            loc += "#" + urllib.parse.quote(frag.replace(" ", "_"))
        return RedirectResponse(loc, 302)
    res = render_article(lang, w, hit)
    rf = request.query_params.get("from")
    other = []
    for k, ow in WIKIS.items():
        if k == lang:
            continue
        o = ow.lookup(hit.title)
        href = f"/{k}/wiki/{url_title(o[0].title)}" if o else f"/{k}/search?q={urllib.parse.quote(hit.title)}"
        other.append(f'<a href="{href}">{LANG_NAMES.get(k,(k,k))[0]}{"" if o else " (search)"}</a>')
    d = w.meta.get("dump_date", "")
    orig = f"https://{lang}.wikipedia.org/wiki/{url_title(hit.title)}"
    hist = f"https://{lang}.wikipedia.org/w/index.php?title={url_title(hit.title)}&action=history"
    head = (
        f'<h1 class="title">{H.escape(res.title)}</h1>'
        + (f'<div class="sd">{H.escape(res.short_desc)}</div>' if res.short_desc else "")
        + (f'<div class="rf">{u["redirected"]} <a href="/{lang}/wiki/{url_title(rf)}?noredirect=1">{H.escape(rf)}</a></div>' if rf else "")
        + (f'<div class="rf">{u["other"]}: {" · ".join(other)}</div>' if other else "")
    )
    cats = ""
    if res.categories:
        cats = f'<div class="cats"><b>{u["categories"]}:</b> ' + " · ".join(H.escape(c) for c in res.categories[:30]) + "</div>"
    src = (f'<div class="src">{u["source"]}: <a href="{orig}" rel="noopener">{lang}.wikipedia.org</a> · '
           f'<a href="{hist}" rel="noopener">history / authors</a> · '
           f'revision {H.escape(res.ts[:10])} · dump {fmt_date(d)} · <a href="https://creativecommons.org/licenses/by-sa/4.0/" rel="noopener">CC BY-SA 4.0</a></div>')
    toc = toc_html(res, u)
    body = (f'<article class="article{" dab" if res.is_dab else ""}{" hastoc" if toc else ""}"><div class="ahead">{head}</div>{toc}'
            f'<div class="abody"><div class="content">{res.html}</div>{cats}{src}</div></article>')
    desc = res.short_desc or plain(res.html[:600])[:200]
    return page(lang, res.title, body, description=desc, kind="article")
