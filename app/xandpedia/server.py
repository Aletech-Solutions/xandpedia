"""XandPedia web reader (FastAPI). Reads dumps + indexes from XP_DATA (mounted read-only)."""
import html as H
import os
import re
import threading
import time
import urllib.parse
from collections import OrderedDict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .render import Renderer, plain
from .store import Wiki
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
def page(lang, title, body, q="", extra_head="", description="", qa=None, howto=False):
    """qa: None for Wikipedia pages, else "all" or a Q&A site key (changes the search box target and highlights Q&A)."""
    u = UI.get(lang, UI["en"])
    action = "/howto/search" if howto else "/qa/search" if qa == "all" else f"/qa/{qa}/search" if qa else f"/{lang}/search"
    placeholder = "Search how-to guides" if howto else "Search Q&amp;A" if qa == "all" else f"Search {H.escape(QA.SITES[qa].name)}" if qa in QA.SITES else u["search"]
    qalink = (f'<a class="lang qa{" cur" if qa and not howto else ""}" href="/qa/" title="Stack Exchange Q&amp;A (offline)">Q&amp;A</a>' if QA.SITES else "")
    hwlink = (f'<a class="lang qa{" cur" if howto else ""}" href="/howto/" title="How-to guides (wikiHow dataset, offline)">How-to</a>' if HOWTO.STORE else "")
    langs = "".join(
        f'<a class="lang{" cur" if k == lang and not qa and not howto else ""}" href="/{k}/" title="{H.escape(LANG_NAMES.get(k, (k, k))[1])}">{k.upper()}</a>'
        for k in WIKIS
    )
    d = WIKIS[lang].meta.get("dump_date", "") if lang in WIKIS else ""
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{H.escape(title)} – XandPedia</title>
<meta name="description" content="{H.escape(description)}">
<script>try{{var t=localStorage.getItem('xp-theme');if(t)document.documentElement.setAttribute('data-theme',t)}}catch(e){{}}</script>
<link rel="stylesheet" href="/static/style.css">{extra_head}
</head><body data-lang="{'qa' if qa or howto else lang}">
<header class="top"><div class="bar">
<a class="logo" href="/{lang}/">X<span>andPedia</span></a>
<form class="sf" action="{action}" method="get" role="search" autocomplete="off">
<input id="q" name="q" type="search" value="{H.escape(q)}" placeholder="{placeholder}" aria-label="{placeholder}" autocapitalize="off" spellcheck="false">
<button type="submit" aria-label="{u['go']}">&#128269;</button><ul id="sug" hidden></ul></form>
<nav class="nav"><span class="langs">{langs}{qalink}{hwlink}</span>
<a href="/{lang}/random" title="{u['random']}">&#127922;<span class="hide-s"> {u['random']}</span></a>
<button id="theme" type="button" title="{u['theme']}" aria-label="{u['theme']}">&#9680;</button></nav>
</div></header>
<main>{body}</main>
<footer class="foot">XandPedia · {'How-to guides (wikiHow dataset, offline)' if howto else 'Stack Exchange Q&amp;A (offline)' if qa else H.escape(LANG_NAMES.get(lang, (lang, ''))[1])} {('· dump ' + fmt_date(d)) if d and not qa and not howto else ''} ·
<a href="/about">{u['about']}</a> · {u['noimg']} ·
{'Text from wikiHow, <a href="https://creativecommons.org/licenses/by-nc-sa/3.0/" rel="noopener">CC BY-NC-SA 3.0</a>, personal use' if howto else 'Posts <a href="https://creativecommons.org/licenses/by-sa/4.0/" rel="noopener">CC BY-SA</a> (2.5/3.0/4.0)' if qa else 'Text <a href="https://creativecommons.org/licenses/by-sa/4.0/" rel="noopener">CC BY-SA 4.0</a>'}</footer>
<script src="/static/app.js"></script></body></html>"""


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
    out, stack = [], []
    for lvl, hid, txt in items:
        while stack and stack[-1] >= lvl:
            stack.pop()
            out.append("</ol></li>" if False else "")
        out.append(f'<li class="l{lvl}"><a href="#{H.escape(hid, quote=True)}">{H.escape(txt)}</a></li>')
        stack.append(lvl)
    return f'<details class="toc"><summary>{u["contents"]}</summary><ol>' + "".join(out) + "</ol></details>"


# ------------------------------------------------------------------------------ routes
app.include_router(QA.router)
app.include_router(HOWTO.router)


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


@app.get("/", response_class=HTMLResponse)
def home():
    if not WIKIS:
        return HTMLResponse(page("en", "No data", "<h1>XandPedia</h1><p>No wiki data found in the mounted data folder. "
                                 "See the README to download the dumps and build the indexes.</p>") if False else _nodata(), 200)
    cards = []
    for k, w in WIKIS.items():
        name, long = LANG_NAMES.get(k, (k, k))
        m = w.meta
        cards.append(
            f'<a class="card" href="/{k}/"><b>{name}</b><span>{H.escape(long)}</span>'
            f'<small>{int(m.get("articles", 0)):,} articles · dump {fmt_date(m.get("dump_date"))}</small></a>'
        )
    first = next(iter(WIKIS))
    body = (
        '<section class="hero"><h1>XandPedia</h1><p>Wikipedia, offline.</p>'
        f'<form class="bigsearch" action="/{first}/search" method="get"><input name="q" type="search" placeholder="Search…" autofocus></form>'
        f'<div class="cards">{"".join(cards)}</div>'
        + ('<h2 class="qh">Q&amp;A</h2><div class="cards">' + "".join(
            f'<a class="card" href="/qa/{k}/"><b>{H.escape(x.name)}</b><span>{H.escape(x.domain)}</span>'
            f'<small>{x.nq:,} questions · dump {fmt_date(x.dump_date)}</small></a>' for k, x in QA.SITES.items()) + '</div>' if QA.SITES else "")
        + (('<h2 class="qh">How-to</h2><div class="cards"><a class="card" href="/howto/"><b>How-to guides</b><span>wikiHow dataset (2018)</span>'
            f'<small>{HOWTO.STORE.n:,} guides · {HOWTO.STORE.steps:,} steps</small></a></div>') if HOWTO.STORE else "")
        + '</section>'
    )
    return page(first, "Home", body)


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
    return page(next(iter(WIKIS)), "About", body)


@app.get("/wiki/{title:path}")
def wiki_default(title: str):
    lang = "en" if "en" in WIKIS else next(iter(WIKIS))
    return RedirectResponse(f"/{lang}/wiki/{title}", 307)


@app.get("/api/suggest")
def api_suggest(lang: str, q: str):
    w = wiki_or_404(lang)
    return JSONResponse(w.suggest(q, 10), headers={"Cache-Control": "no-store"})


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
        f'<form class="bigsearch" action="/{lang}/search" method="get"><input name="q" type="search" placeholder="{u["search"]}…" autofocus></form>'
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
def search(lang: str, q: str = "", go: int = 0):
    w = wiki_or_404(lang)
    u = UI.get(lang, UI["en"])
    q = q.strip()
    if not q:
        return page(lang, u["search"], "<p></p>")
    res = w.lookup(q)
    if res and (go or True) and res[0].title.casefold() == q.casefold().replace("_", " "):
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
    body = (f'<article class="prose"><h1>{u["results"]} “{H.escape(q)}”</h1>{qa_box}{hw_box}'
            + (f'<ul class="results">{items}</ul>' if items else f'<p>{u["none"]}</p>') + "</article>")
    return page(lang, f'{q}', body, q=q)


@app.get("/{lang}/wiki/{title:path}", response_class=HTMLResponse)
def article(lang: str, title: str, request: Request):
    w = wiki_or_404(lang)
    u = UI.get(lang, UI["en"])
    title = urllib.parse.unquote(title) if "%" in title else title
    r = w.lookup(title)
    if not r:
        sugg = w.search(title.replace("_", " "), 8)
        li = "".join(f'<li><a href="/{lang}/wiki/{url_title(s["title"])}">{H.escape(s["title"])}</a></li>' for s in sugg)
        body = (f'<article class="prose"><h1>{H.escape(title.replace("_"," "))}</h1><p>{u["notfound"]}</p>'
                + (f"<ul>{li}</ul>" if li else "") + "</article>")
        return HTMLResponse(page(lang, title, body, q=title.replace("_", " ")), 404)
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
    body = f'<article class="article{" dab" if res.is_dab else ""}">{head}{toc_html(res, u)}<div class="content">{res.html}</div>{cats}{src}</article>'
    desc = res.short_desc or plain(res.html[:600])[:200]
    return page(lang, res.title, body, description=desc)
