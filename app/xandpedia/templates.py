"""Template handlers: render common templates sensibly, drop everything else (no leftover braces)."""
import html as _html
import math
import re
from datetime import date

MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"],
    "pt": ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
           "novembro", "dezembro"],
}

HANDLERS = {}


def handler(*names):
    def deco(fn):
        for n in names:
            HANDLERS[n] = fn
        return fn

    return deco


def canon(name: str) -> str:
    n = re.sub(r"\s+", " ", name.replace("_", " ")).strip().lower()
    if n.startswith(":"):
        n = n[1:].strip()
    for pre in ("template:", "predefinição:", "predefinicao:", "modelo:"):
        if n.startswith(pre):
            n = n[len(pre):].strip()
    return n


# ------------------------------------------------------------------ dispatcher
INFOBOX_PREFIX = ("infobox", "info/", "taxobox", "speciesbox", "automatic taxobox", "chembox", "drugbox", "geobox",
                  "starbox", "ficha ", "ficha/", "info ", "caixa de info", "biota infobox", "infoboxe")
DAB_NAMES = {"disambiguation", "disambig", "dab", "desambiguação", "desambig", "desambiguacao", "geodis", "hndis",
             "surname", "given name", "set index", "sia", "number disambiguation", "human name disambiguation",
             "school disambiguation", "roaddis", "nn", "disambig-cleanup"}


class Tpl:
    def __init__(self, name, params):
        self.name = name
        self.params = params


def _split_top(s, sep):
    """Split on `sep` at nesting depth 0 w.r.t. [[ ]] and {{ }}."""
    parts, cur, depth, i = [], [], 0, 0
    while i < len(s):
        two = s[i : i + 2]
        if two in ("[[", "{{"):
            depth += 1
            cur.append(two)
            i += 2
            continue
        if two in ("]]", "}}"):
            depth = max(0, depth - 1)
            cur.append(two)
            i += 2
            continue
        if s[i] == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(s[i])
        i += 1
    parts.append("".join(cur))
    return parts


def parse_template(inner: str) -> Tpl:
    parts = _split_top(inner, "|")
    params = []
    for p in parts[1:]:
        kv = _split_top(p, "=")
        if len(kv) > 1 and "\n" not in kv[0].strip() and "<" not in kv[0]:
            params.append((kv[0], "=".join(kv[1:])))
        else:
            params.append((None, p))
    return Tpl(parts[0], params)


def render_template(r, tpl) -> str:
    raw_name = tpl.name.strip()
    # parser functions / magic words: "#if:cond", "DEFAULTSORT:x", "lc:X"
    if raw_name.startswith("#") or ":" in raw_name.split("|")[0] and not raw_name.lower().startswith(("template:", ":")):
        return parser_function(r, tpl, raw_name)
    name = canon(raw_name)
    if not name:
        return ""
    h = HANDLERS.get(name)
    if h is not None:
        from .render import Args

        a = Args(r, tpl)
        a.name = name
        return h(r, a) or ""
    if name.startswith(INFOBOX_PREFIX):
        from .render import Args

        return infobox(r, name, Args(r, tpl))
    if name in DAB_NAMES:
        r.is_dab = True
        return ""
    if name.startswith(("cite ", "citar ", "citation", "citeweb", "cite-", "citar-", "ref ")):
        from .render import Args

        return cite(r, name, Args(r, tpl))
    if name.endswith(("-stub", " stub", "stub")) or name.startswith(("esboço", "esboco")):
        return ""
    if r.stats is not None:
        r.stats[name] = r.stats.get(name, 0) + 1
    if name.startswith(("lang-", "langx-", "lang ", "idioma-")) and tpl.params:
        from .render import Args

        a = Args(r, tpl)
        return f"''{a.p(1)}''" if a.p(1) else ""
    return ""


def parser_function(r, tpl, raw_name):
    from .render import Args

    head = raw_name
    low = head.lower()
    fn, _, first = head.partition(":")
    fn = fn.strip().lower()
    a = Args(r, tpl)
    if fn in ("defaultsort", "displaytitle", "defaultsortkey", "defaultcategorysort", "#invoke", "#property",
              "#statements", "#lst", "#lsth", "#section", "#babel", "#formatdate", "#language", "#time", "#timel",
              "#titleparts", "#coordinates", "#assessment", "#related", "#rel2abs", "#iferror", "#ifexist",
              "#special", "int", "gender", "plural", "grammar", "#dateformat", "#formatnum"):
        if fn == "#formatnum":
            return first.strip()
        if fn in ("#iferror",):
            return first.strip()
        return ""
    if fn == "#if":
        cond = first.strip()
        return a.p(1) if cond else a.p(2)
    if fn == "#ifeq":
        return a.p(2) if _num_or_str(first.strip()) == _num_or_str(a.p(1)) else a.p(3)
    if fn == "#ifexpr":
        return a.p(2)
    if fn == "#switch":
        val = first.strip()
        default = None
        fall = False
        for k, v in a.named.items():
            pass
        # positional "a|b|c" with = : mwparserfromhell exposes `key=value` params as named
        items = []
        for k, v in tpl.params:
            if k is not None:
                items.append((k.strip(), v.strip(), True))
            else:
                items.append((v.strip(), None, False))
        for i, (k, v, has) in enumerate(items):
            if has:
                if _num_or_str(k) == _num_or_str(val) or fall:
                    return v
                if k == "#default":
                    default = v
            else:
                if _num_or_str(k) == _num_or_str(val):
                    fall = True
                elif i == len(items) - 1:
                    default = k
        return default or ""
    if fn == "#expr":
        return _safe_expr(first)
    if fn == "#tag":
        return ""
    if fn == "lc":
        return first.lower()
    if fn == "uc":
        return first.upper()
    if fn == "ucfirst":
        return first[:1].upper() + first[1:]
    if fn == "lcfirst":
        return first[:1].lower() + first[1:]
    if fn in ("urlencode", "anchorencode", "localurl", "fullurl"):
        return first
    if fn == "padleft":
        return (a.p(2) or "0").ljust(1) and first.rjust(int(a.p(1) or 0), (a.p(2) or "0")[:1])
    return ""


def _num_or_str(s):
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return s.strip().lower()


def _safe_expr(e):
    e = e.strip()
    if re.fullmatch(r"[\d\s+\-*/().,]+", e):
        try:
            v = eval(e.replace(",", ""), {"__builtins__": {}}, {})
            return str(int(v)) if float(v).is_integer() else f"{v:.4g}"
        except Exception:
            return ""
    return ""


# ------------------------------------------------------------------ infobox
SKIP_KEY = re.compile(
    r"^(lang|image|imagem|img|caption|legenda|alt|map|mapa|flag|bandeira|coat|brasão|brasao|escudo|logo|signature|"
    r"assinatura|module|embed|child|bodystyle|titlestyle|headerstyle|labelstyle|datastyle|abovestyle|belowstyle|"
    r"width|size|upright|border|noicon|imagesize|image size|image_size|tamanho|footnotes|nome_imagem|imagem_legenda|"
    r"foto|photo|picture|map_|mapa_|locator|localização|dot|pushpin|relief|marker|icon|ícone|icone|sound|audio|"
    r"audio_|video|vídeo|seal|selo|hino|anthem_link|anthem)(\d*|[ _].*)$",
    re.I,
)
SKIP_KEY2 = re.compile(r".*(?:style|[ _]lang|[ _]size|[ _]width|[ _]alt|[ _]caption|[ _]legenda|upright|[ _]map|[ _]mapa|pushpin|[ _]flag|[ _]image|[ _]imagem|[ _]logo|[ _]sound|[ _]audio)$", re.I)
NAME_KEYS = ("name", "nome", "title", "nome completo", "nome oficial", "official name", "conventional long name",
             "common name", "native name", "nome_completo", "nome_oficial", "nome comum", "nome popular", "nome cientifico",
             "name", "título", "titulo")
NOISE_KEY = re.compile(r"^(?:symbol type|other symbol type|languages\d* type|.* ref|.* footnotes?|.* note|.* notes|.* year|.* source|.* link|.* url|.* date format|nrhp.*|.* caption)$|^.*(?:ethnic groups|religion|population|area|gdp|hdi)\s*(?:year|ref|source)$", re.I)
IMGVAL = re.compile(r"^[^\s\[\]|]+\.(?:jpe?g|png|svg|gif|webp|tiff?|ogg|oga|ogv|webm|mp3|wav|pdf)\s*$", re.I)


def infobox(r, name, a):
    from .render import slug  # noqa

    title = ""
    for k in NAME_KEYS:
        v = a.n(k)
        if v:
            title = v
            break
    if not title:
        title = r.title
    rows = []
    # paired rows: "leader title1"/"leader name1", "established event1"/"established date1"
    paired = set()
    for key, code in a.items():
        mm = re.fullmatch(r"(leader title|established event|sovereignty note|deputy title|footnote title)\s*(\d*)", key.strip())
        if mm:
            other = {"leader title": "leader name", "established event": "established date"}.get(mm.group(1))
            if other:
                lab, val = a._x(code), a.n(other + mm.group(2))
                paired.add(key.strip())
                paired.add(other + mm.group(2))
                if lab and val:
                    rows.append((lab, val))
    for key, code in a.items():
        k = key.strip()
        if k in paired:
            continue
        if not k or len(k) > 70 or SKIP_KEY.match(k) or SKIP_KEY2.match(k) or NOISE_KEY.match(k):
            continue
        if re.fullmatch(r"(label|data|rótulo|rotulo|dados|header|cabeçalho|cabecalho|rowclass|class)\s*\d*", k):
            continue
        if k.replace("_", " ") in NAME_KEYS:
            continue
        v = a._x(code)
        if not v or IMGVAL.match(v):
            continue
        if v.strip() in ("-", "—", "?", "unknown", "desconhecido"):
            continue
        rows.append((k, v))
    # label/data style infoboxes
    for k, code in a.items():
        mm = re.fullmatch(r"(?:label|rótulo|rotulo)\s*(\d+)", k)
        if mm:
            d = a.n(f"data{mm.group(1)}", f"dados{mm.group(1)}")
            if d:
                rows.append((a._x(code), d))
    for k, code in a.items():
        mm = re.fullmatch(r"(?:header|cabeçalho|cabecalho)\s*(\d+)", k)
        if mm and a._x(code):
            rows.append(("\x00H", a._x(code)))
    body = []
    for k, v in rows:
        vh = _fragment(r, v)
        if not vh:
            continue
        if k == "\x00H":
            body.append(f'<tr><th colspan="2" class="ibhead">{vh}</th></tr>')
            continue
        label = k.replace("_", " ").strip()
        label = label[:1].upper() + label[1:]
        if "<" in label or "[" in label:
            label = r.inline(label)
        else:
            label = _html.escape(label)
        body.append(f"<tr><th>{label}</th><td>{vh}</td></tr>")
    if not body:
        return ""
    cap = r.inline(title) if title else ""
    kind = re.sub(r"^(infobox|info/|ficha[ /]|taxobox)\s*", "", name).strip()
    kind = kind[:1].upper() + kind[1:]
    html_ = (
        f'<aside class="infobox"><div class="ibtitle">{cap}</div>'
        + (f'<div class="ibkind">{_html.escape(kind)}</div>' if kind and kind.lower() not in cap.lower() else "")
        + "<table>" + "".join(body) + "</table></aside>"
    )
    return "\n" + r.token(html_) + "\n"


def _fragment(r, v):
    """Wikitext value -> small html (lists allowed)."""
    v = v.strip()
    if not v:
        return ""
    if "\n" in v or v[:1] in "*#:;":
        h = r.blocks(v)
        if h.count("<p>") == 1 and h.startswith("<p>") and h.endswith("</p>"):
            h = h[3:-4]
        return h
    h = r.inline(v)
    h = re.sub(r"\(\s*(?:[;,]\s*)*\)", "", h).strip()
    return h


# ------------------------------------------------------------------ citations
AUTH_KEYS = ("author", "authors", "last", "autor", "sobrenome", "vauthors", "autores", "author1", "last1", "nome")


def cite(r, name, a):
    names = []
    # multiple authors
    for i in range(1, 6):
        suf = "" if i == 1 else str(i)
        last = a.n(f"last{i}", f"sobrenome{i}", f"author{i}", f"autor{i}", f"last{suf}" if i == 1 else "", "last" if i == 1 else "",
                   "author" if i == 1 else "", "autor" if i == 1 else "", "sobrenome" if i == 1 else "") if True else ""
        first = a.n(f"first{i}", f"nome{i}", "first" if i == 1 else "", "nome" if i == 1 else "") if last and not a.n(f"author{i}") else ""
        if last:
            names.append(f"{last}, {first}" if first else last)
        elif i > 1:
            break
    if not names:
        v = a.n("authors", "vauthors", "autores", "author", "autor", "agency", "editor")
        if v:
            names.append(v)
    title = a.n("title", "título", "titulo", "chapter", "capítulo", "contribution", "script-title")
    url = a.n("url", "chapter-url", "link", "endereço", "endereco")
    work = a.n("work", "journal", "newspaper", "magazine", "website", "periodical", "periódico", "periodico", "obra",
               "site", "revista", "jornal", "publicação", "publicacao", "encyclopedia", "enciclopédia")
    pub = a.n("publisher", "editora", "editor", "institution", "instituição", "publicado", "agency", "location")
    dt = a.n("date", "data", "year", "ano", "publication-date", "mes", "month")
    if a.n("year", "ano") and not a.n("date", "data"):
        dt = a.n("year", "ano")
    isbn = a.n("isbn")
    doi = a.n("doi")
    parts = []
    if names:
        parts.append(", ".join(names[:3]) + (" et al." if len(names) > 3 else ""))
    if title:
        t = title.replace("[", "(").replace("]", ")")
        if url and re.match(r"^(https?:)?//", url):
            parts.append(f'"[{url} {t}]"')
        else:
            parts.append(f'"{t}"')
    elif url:
        parts.append(f"[{url}]")
    if work:
        parts.append(f"''{work}''")
    if pub and pub != work:
        parts.append(pub)
    if dt:
        parts.append(dt)
    if isbn:
        parts.append(f"ISBN {isbn}")
    if doi:
        parts.append(f"doi:{doi}")
    if not parts:
        return ""
    s = ". ".join(p.rstrip(".") for p in parts) + "."
    return s


# ------------------------------------------------------------------ simple inline templates
def _txt(r, a, i=1):
    return a.p(i)


@handler("nowrap", "nobr", "nowrap begin", "small", "smaller", "nowraplinks", "no wrap", "notatypo", "tooltip-less",
         "linktext", "center", "centre", "resize", "plainlinks", "plain link", "bdi", "unicode", "angle bracket",
         "visible anchor", "vanchor", "anchor-text", "sic-text", "keep", "nobreak", "nbs")
def _pass1(r, a):
    return a.p(1)


@handler("small", "smaller", "smallcaps", "small caps", "sc", "sc2", "smalldiv", "fine print", "text-small")
def _small(r, a):
    return f"<small>{a.p(1)}</small>"


@handler("big", "larger", "large")
def _big(r, a):
    return f"<big>{a.p(1)}</big>"


@handler("sup", "superscript")
def _sup(r, a):
    return f"<sup>{a.p(1)}</sup>"


@handler("sub", "subscript")
def _sub(r, a):
    return f"<sub>{a.p(1)}</sub>"


@handler("em", "emphasize", "italic", "italics", "i", "italic title", "ital", "itálico", "italico")
def _em(r, a):
    return f"''{a.p(1)}''" if a.p(1) else ""


@handler("strong", "bold", "b", "negrito", "strongsmall")
def _bold(r, a):
    return f"'''{a.p(1)}'''" if a.p(1) else ""


@handler("color", "font color", "colour", "colorbox", "cor", "background color", "bgcolor", "highlight", "mark", "hl", "text color")
def _color(r, a):
    return a.p(2) or a.p(1)


@handler("abbr", "abbrev", "abbreviation", "tooltip", "hover", "dotted underline", "tip", "acronym", "initialism")
def _abbr(r, a):
    return a.p(1)


@handler("lang", "langx", "language", "lang-italic", "idioma", "native name", "lang-x")
def _lang(r, a):
    t = a.p(2)
    if a.has("italic") or True:
        return f"''{t}''" if t else ""


@handler("transl", "transliteration", "translit", "transliterated", "tlit", "romanized", "transliteração")
def _transl(r, a):
    return f"''{a.p(2) if len(a.pos) >= 2 else a.p(1)}''" if (a.p(2) or a.p(1)) else ""


@handler("nihongo", "nihongo2", "nihongo3", "korean", "hanyu", "zh", "ruby", "chinese", "han")
def _nihongo(r, a):
    parts = [a.p(i) for i in (1, 2, 3) if a.p(i)]
    if len(parts) <= 1:
        return "".join(parts)
    return parts[0] + " (" + ", ".join(parts[1:]) + ")"


@handler("ipa", "ipa-all", "ipa-en", "ipa-pt", "ipa-es", "ipa-fr", "ipa-de", "ipac-en", "ipa-it", "ipa link",
         "pronunciação", "pronuncia", "ipa-nl", "ipa-ru", "ipa-pl", "ipa-ar", "ipa-ja", "ipa-zh", "ipa-la", "ipa-ro", "ipa-sv", "ipa-tr")
def _ipa(r, a):
    return ""  # pronunciations rarely render usefully without fonts; omitted cleanly


@handler("pronunciation", "respell", "ipac-en", "audio", "listen", "play audio", "audio-nohelp", "ouvir", "áudio")
def _drop(r, a):
    return ""


@handler("nbsp", "nsp", "space", "spaces", "esp", "sp")
def _nbsp(r, a):
    return "&nbsp;"


@handler("snd", "spnd", "spaced ndash", "spaced en dash", "sndash", "spaced endash")
def _snd(r, a):
    return " – "


@handler("ndash", "endash", "en dash")
def _ndash(r, a):
    return "–"


@handler("mdash", "emdash", "em dash")
def _mdash(r, a):
    return "—"


@handler("!", "pipe", "bar", "vbar")
def _bar(r, a):
    return "\ue0f0"


@handler("!!")
def _bar2(r, a):
    return "\ue0f0\ue0f0"


@handler("=", "equals")
def _eq(r, a):
    return "="


@handler("(", "{{(")
def _lp(r, a):
    return "{"


@handler("br", "break", "newline", "pb", "linebreak", "clear", "clearleft", "clearright", "-", "nl")
def _br(r, a):
    return ""


@handler("·", "middot", "dot", "bull", "bullet", "•")
def _dot(r, a):
    return " · "


@handler("*", "plainlist/item")
def _star(r, a):
    return " • "


@handler("circa", "c.", "ca.", "circa2", "cca", "c")
def _circa(r, a):
    return "c. " + a.p(1)


@handler("frac", "sfrac", "fraction", "sfrac2")
def _frac(r, a):
    nums = a.all_pos()
    if len(nums) >= 3:
        return f"{nums[0]}<sup>{nums[1]}</sup>⁄<sub>{nums[2]}</sub>"
    if len(nums) == 2:
        return f"<sup>{nums[0]}</sup>⁄<sub>{nums[1]}</sub>"
    return f"½" if not nums else f"1⁄{nums[0]}"


@handler("ordinal", "ordn")
def _ordinal(r, a):
    return a.p(1)


@handler("val", "valor", "nts", "number", "formatnum")
def _val(r, a):
    v = a.p(1)
    u = a.n("u", "ul", "unit")
    e = a.n("e")
    s = v
    if e:
        s += f"×10<sup>{e}</sup>"
    if u:
        s += "&nbsp;" + u
    return s


@handler("math", "mvar", "var", "mathvar", "chem", "chem2", "ce", "overset", "nuclide", "isotope", "su", "tmath")
def _math(r, a):
    return f"''{a.p(1)}''" if a.p(1) else ""


@handler("rp", "r", "page needed", "pn", "p.", "pp.", "page", "pages")
def _rp(r, a):
    return ""


@handler("citation needed", "cn", "fact", "citation-needed", "cita", "carece de fontes", "carece-de-fontes",
         "carece de fontes2", "sem fontes", "fontes?", "citar", "who", "when", "clarify", "dubious", "vague", "by whom")
def _cn(r, a):
    return f'<sup class="cn">[{r.ui["citation needed"]}]</sup>'


@handler("sfn", "sfnp", "harvnb", "harvp", "harv", "harvtxt", "sfnm", "harvard citation", "harvcol", "harvcolnb", "sfnb")
def _sfn(r, a):
    pos = [x for x in a.all_pos() if x]
    p = a.n("p", "pp", "page", "pages")
    txt = " ".join(pos[:3]) if pos else ""
    if p:
        txt += f", p. {p}" if not re.search(r"[-–,]", p) else f", pp. {p}"
    return r.add_ref(txt + ".")


@handler("efn", "efn-ua", "efn-lr", "notefoot", "nota de rodapé", "refn")
def _efn(r, a):
    return r.add_ref(a.p(1), "lower-alpha", a.n("name"))


@handler("notelist", "notelist-ua", "notelist-lr", "efn-list", "lista de notas")
def _notelist(r, a):
    r.has_refs_marker.add("lower-alpha")
    return "\n<!--REFS:lower-alpha-->\n"


@handler("reflist", "references", "referências", "refs", "listaref", "lista de referências", "reflist-talk",
         "referencias", "listaref")
def _reflist(r, a):
    r.has_refs_marker.add("")
    return "\n<!--REFS:-->\n"


@handler("refbegin", "refend", "refbegin/", "div col", "div col end", "col-begin", "col-end", "col-break", "col-2",
         "col-3", "colbegin", "colend", "multicol", "multicol-break", "multicol-end", "columns-list", "cols",
         "clear", "-", "end", "start", "notelist-ua", "reflist-end", "bandeira-begin", "plainlist end")
def _noop(r, a):
    return ""


@handler("short description", "descrição curta", "shortdesc", "short desc", "descricao curta")
def _sd(r, a):
    d = a.p(1)
    if d and d.lower() != "none":
        r.short_desc = re.sub(r"<[^>]+>|\[\[|\]\]", "", d)
    return ""


@handler("main", "main article", "main2", "main3", "artigo principal", "main-article", "mainarticle", "principal")
def _main(r, a):
    links = [x for x in a.all_pos() if x]
    lbl = "Artigo principal" if r.lang == "pt" else ("Main article" if len(links) < 2 else "Main articles")
    lbl = lbl + ("s" if r.lang == "pt" and len(links) > 1 else "")
    return hat(r, f"{lbl}: " + ", ".join(f"[[{x}]]" for x in links)) if links else ""


@handler("see also", "ver também", "vejatambém", "ver tambem", "seealso", "see", "veja também", "ver")
def _seealso(r, a):
    links = [x for x in a.all_pos() if x]
    lbl = "Ver também" if r.lang == "pt" else "See also"
    return hat(r, f"{lbl}: " + ", ".join(f"[[{x}]]" for x in links)) if links else ""


@handler("further", "further information", "detalhes", "mais informações", "mais")
def _further(r, a):
    links = [x for x in a.all_pos() if x]
    lbl = "Mais informações" if r.lang == "pt" else "Further information"
    return hat(r, f"{lbl}: " + ", ".join(f"[[{x}]]" for x in links)) if links else ""


@handler("hatnote", "rellink", "notice", "nota", "hatnote-inline", "dablink", "otheruses-hatnote")
def _hatnote(r, a):
    return hat(r, a.p(1))


@handler("about", "otheruses", "other uses", "other uses2", "for", "for2", "redirect", "redirect2", "distinguish",
         "not to be confused with", "confused", "confundir", "outros usos", "desambiguação-nota", "redirect-distinguish",
         "other people", "other places", "about-distinguish", "for-multi", "this", "redirect-multi", "selfref",
         "distinguish2", "see also if exists")
def _about(r, a):
    pos = [x for x in a.all_pos() if x]
    if not pos:
        return ""
    return ""  # these are Wikipedia-internal navigation hints; omitted


def hat(r, wikitext):
    return "\n" + r.token(f'<div class="hatnote">{r.inline(wikitext)}</div>') + "\n"


@handler("quote", "quotation", "blockquote", "cquote", "citação", "citacao", "quote box", "bquote", "quote frame",
         "rquote", "centered pull quote", "citação2", "quotation2", "quote2")
def _quote(r, a):
    q = a.n("quote", "text", "1", "texto", "citação") or a.p(1)
    who = a.n("author", "sign", "2", "autor", "personality") or a.p(2)
    src = a.n("source", "title", "3", "fonte") or a.p(3)
    foot = " — ".join(x for x in (who, src) if x)
    h = f'<blockquote class="q">{r.inline(q)}' + (f'<footer>— {r.inline(foot)}</footer>' if foot else "") + "</blockquote>"
    return "\n" + r.token(h) + "\n"


@handler("plainlist", "unbulleted list", "ubl", "unbulleted", "bulleted list", "bul", "plain list", "ulist",
         "lista", "lista plana", "olist", "ordered list", "nowraplist", "bulleted", "ublist", "ulist2", "list",
         "unbulleted_list", "pagelist", "tlist", "indented plainlist", "plainlist/indented", "collapsible list", "flatlist", "hlist", "hlist-comma", "lista horizontal",
         "flat list", "hlist-nowrap", "hlist2", "csv", "comma separated entries", "listaflat")
def _list(r, a):
    raw = a.all_pos()
    if len(raw) == 1 and ("\n" in raw[0] or raw[0].lstrip().startswith("*")):
        items = [re.sub(r"^\*+\s*", "", l).strip() for l in re.split(r"\n|(?<=\S)\s*\n?\*", raw[0].lstrip("* \n")) if l.strip()]
    else:
        items = [x for x in raw if x]
    if not items:
        return ""
    horizontal = a.name in ("flatlist", "hlist", "hlist-comma", "lista horizontal", "flat list",
                            "hlist-nowrap", "hlist2", "csv", "comma separated entries", "listaflat")
    if horizontal or len(items) == 1:
        return ", ".join(items) if a.name != "hlist-nowrap" else " · ".join(items)
    return "\n" + "\n".join("* " + i for i in items) + "\n"


@handler("official website", "official", "website", "url", "site oficial", "oficial", "official site", "web", "site")
def _official(r, a):
    u = a.p(1)
    if not u:
        return ""
    label = a.p(2) or ("Site oficial" if r.lang == "pt" else "Official website")
    if not re.match(r"^(https?:)?//", u):
        u = "https://" + u
    return f"[{u} {label}]"


@handler("flag", "flagcountry", "flagu", "flagdeco", "flag2", "flagatlet", "flagathlete", "flaglist", "flagcountry2",
         "bandeira", "bandeira2", "bandeiras", "país", "country", "countryname", "flagg", "flaga", "flagdeco2",
         "flagmedalist", "fb", "fbu", "fb-rt", "fbw", "nat fs g player", "flagicon image", "noflag")
def _flag(r, a):
    return a.p(1)


@handler("flagicon", "flagicon2", "flagbig", "flagiocmedalist", "bandeira-ícone", "ícone da bandeira", "flag icon", "flagfm", "flagfmu")
def _flagicon(r, a):
    return ""


@handler("coord", "coords", "coordinate", "coor dms", "coor dm", "coor d", "coord dms", "coordenadas", "coor title dms",
         "location", "gps", "coord/display/inline,title", "coor", "coor title d", "coor at dm", "coor at dms")
def _coord(r, a):
    pos = [x for x in a.all_pos() if x]
    if any(p.startswith("display=") and "title" in p for p in pos) or "title" in a.n("display"):
        return ""  # shown in the page header on wikipedia.org; not useful inline
    nums = []
    dirs = []
    for x in pos:
        if re.fullmatch(r"[NSEWOL]", x):
            dirs.append(x)
        elif re.fullmatch(r"-?[\d.]+", x):
            nums.append(float(x))
        elif "=" in x or ":" in x:
            continue
    try:
        if len(dirs) >= 2:
            # d|m|s|N|d|m|s|E variants
            def val(vals):
                return sum(v / (60 ** i) for i, v in enumerate(vals))
            sp = len(nums) // 2
            la, lo = val(nums[:sp]), val(nums[sp:])
            return f"{la:.4f}°{dirs[0]}, {lo:.4f}°{dirs[1].replace('L','E').replace('O','W')}"
        if len(nums) >= 2:
            return f"{nums[0]:.4f}°, {nums[1]:.4f}°"
    except Exception:
        pass
    return ""


def _fmt_num(x):
    if abs(x) >= 100:
        return f"{round(x):,}"
    if abs(x) >= 10:
        return f"{x:.1f}".rstrip("0").rstrip(".")
    return f"{x:.2f}".rstrip("0").rstrip(".")


CONV = {
    "km": ("mi", 0.621371), "mi": ("km", 1.609344), "m": ("ft", 3.28084), "ft": ("m", 0.3048), "cm": ("in", 0.393701),
    "in": ("cm", 2.54), "kg": ("lb", 2.20462), "lb": ("kg", 0.453592), "km2": ("sqmi", 0.386102),
    "sqmi": ("km2", 2.58999), "mi2": ("km2", 2.58999), "ha": ("acre", 2.47105), "acre": ("ha", 0.404686),
    "km/h": ("mph", 0.621371), "mph": ("km/h", 1.609344), "m2": ("sqft", 10.7639), "sqft": ("m2", 0.092903),
    "mm": ("in", 0.0393701), "yd": ("m", 0.9144), "g": ("oz", 0.035274), "oz": ("g", 28.3495), "l": ("USgal", 0.264172),
    "t": ("LT", 0.984207), "kn": ("km/h", 1.852), "nmi": ("km", 1.852), "km²": ("sqmi", 0.386102), "m³": ("cuft", 35.3147),
}
UNIT_LABEL = {"sqmi": "sq mi", "km2": "km²", "m2": "m²", "sqft": "sq ft", "USgal": "US gal", "LT": "long tons",
              "cuft": "cu ft"}


@handler("convert", "cvt", "convert/dual", "converter", "converte", "conv", "cnv", "unit conversion")
def _convert(r, a):
    pos = [x for x in a.all_pos() if x]
    if not pos:
        return ""
    try:
        v = float(pos[0].replace(",", ""))
    except ValueError:
        return " ".join(pos[:4])
    rest = pos[1:]
    # range "10|to|20|km"
    if rest and rest[0] in ("to", "and", "-", "–", "por", "a", "e") and len(rest) >= 3:
        try:
            v2 = float(rest[1].replace(",", ""))
            unit = rest[2]
            sep = "–" if rest[0] in ("-", "–", "to", "a") else " " + rest[0] + " "
            return f"{_fmt_num(v)}{sep}{_fmt_num(v2)}&nbsp;{UNIT_LABEL.get(unit, unit)}"
        except ValueError:
            pass
    if not rest:
        return _fmt_num(v)
    unit = rest[0]
    to = rest[1] if len(rest) > 1 else ""
    base = f"{_fmt_num(v)}&nbsp;{UNIT_LABEL.get(unit, unit)}"
    if unit in ("C", "°C", "degC") and to in ("F", "°F", "", "degF"):
        return base.replace(unit, "°C") + f" ({_fmt_num(v*9/5+32)}&nbsp;°F)"
    if unit in ("F", "°F", "degF") and to in ("C", "°C", "", "degC"):
        return base.replace(unit, "°F") + f" ({_fmt_num((v-32)*5/9)}&nbsp;°C)"
    if unit in CONV:
        tu, f = CONV[unit]
        if to in ("", "abbr=on", "abbr", "sp=us", "round", "0", "1", "2", "sigfig=3") or to not in CONV and to not in (tu,):
            to = tu
        if to in CONV or to == tu:
            tu2, f2 = CONV[unit]
            if to != tu2 and to in CONV:  # asked for a different known unit; fall back to the default pair
                to = tu2
            return f"{base} ({_fmt_num(v*f2)}&nbsp;{UNIT_LABEL.get(to, to)})"
    return base


def _date_str(r, y, m, d, fmt="mdy"):
    try:
        y = int(y)
    except (ValueError, TypeError):
        return ""
    try:
        m = int(m)
        mn = MONTHS.get(r.lang, MONTHS["en"])[m - 1]
    except (ValueError, TypeError, IndexError):
        return str(y)
    try:
        d = int(d)
    except (ValueError, TypeError):
        return f"{mn} {y}" if r.lang == "en" else f"{mn} de {y}"
    if r.lang == "pt":
        return f"{d} de {mn} de {y}"
    return f"{d} {mn} {y}" if fmt == "dmy" else f"{mn} {d}, {y}"


def _age(y, m, d, y2=None, m2=None, d2=None):
    try:
        y, m, d = int(y), int(m or 1), int(d or 1)
        t = date.today() if y2 is None else date(int(y2), int(m2 or 1), int(d2 or 1))
        return t.year - y - ((t.month, t.day) < (m, d))
    except Exception:
        return None


@handler("birth date and age", "birth date and age2", "bda", "birth-date and age", "born", "birth based on age as of date")
def _bda(r, a):
    y, m, d = a.p(1), a.p(2), a.p(3)
    s = _date_str(r, y, m, d, "dmy" if a.has("df") and a.n("df") in ("y", "yes") else "mdy")
    age = _age(y, m, d)
    return f"{s} (age {age})" if s and age is not None else s


@handler("death date and age", "dda", "death-date and age")
def _dda(r, a):
    y, m, d = a.p(1), a.p(2), a.p(3)
    by, bm, bd = a.p(4), a.p(5), a.p(6)
    s = _date_str(r, y, m, d, "dmy" if a.n("df") in ("y", "yes") else "mdy")
    age = _age(by, bm, bd, y, m, d)
    return f"{s} (aged {age})" if s and age is not None else s


@handler("birth date", "death date", "start date", "end date", "start date and age", "bd", "dob", "start-date",
         "end-date", "release date", "film date", "birthdate", "deathdate", "start date and years ago", "date")
def _bdate(r, a):
    if not a.p(1).strip().isdigit():
        return a.p(1)
    return _date_str(r, a.p(1), a.p(2), a.p(3), "dmy" if a.n("df") in ("y", "yes") else "mdy")


@handler("dni", "dnibr", "dnia", "nascimento", "data de nascimento", "dni-idade", "dtn", "idade", "death date pt")
def _dni(r, a):
    d, m, y = a.p(1), a.p(2), a.p(3)
    s = _date_str(r, y, m, d)
    age = _age(y, m, d)
    return f"{s} ({age} anos)" if s and age is not None else s


@handler("dnibr2", "dtmorte", "data de morte", "dmorte", "morte", "dfa")
def _dmorte(r, a):
    return _date_str(r, a.p(3), a.p(2), a.p(1))


@handler("us$", "usd", "us dollar", "us$2", "currency", "aud", "cad", "gbp", "£", "eur", "€", "r$", "brl", "reais", "dollar")
def _usd(r, a):
    return "$" + a.p(1) if a.p(1) else ""


@handler("percentage", "percent", "pct", "percentual")
def _pct(r, a):
    return a.p(1) + "%"


@handler("lang-en", "lang-pt")
def _langx(r, a):
    return a.p(1)


@handler("disambiguation", "dab", "disambig", "desambiguação", "desambig", "hndis", "geodis", "surname", "given name")
def _dab(r, a):
    r.is_dab = True
    return ""


@handler("redirect category shell", "r from move", "r to section")
def _rcs(r, a):
    return ""


@handler("pagename", "pagenamee", "fullpagename", "basepagename", "subjectpagename", "title")
def _pagename(r, a):
    return r.title


@handler("currentyear", "current year")
def _cy(r, a):
    return str(date.today().year)


@handler("tl", "tlx", "t1", "tlp", "tag", "code", "codice", "kbd", "samp", "monospaced", "mono", "inline code")
def _code(r, a):
    return f"<code>{a.p(1)}</code>" if a.p(1) else ""


@handler("isbn", "issn", "doi", "pmid", "oclc", "arxiv", "bibcode", "jstor", "lccn", "pmc", "s2cid", "hdl")
def _ident(r, a):
    return a.p(1)


@handler("block indent", "blockindent", "indent", "in5", "inote", "bi", "quote indent")
def _indent(r, a):
    t = a.p(1) or a.n("text")
    return ":" + t if t and "\n" not in t else t


@handler("sort", "sortname-key", "sortkey")
def _sort(r, a):
    return a.p(2) or a.p(1)


@handler("nts", "hs", "ref label", "dts")
def _hs(r, a):
    return a.p(1) if a.name == "nts" else ""


@handler("interlanguage link", "ill", "ilh", "link-interwiki", "ligação interlíngue", "interlanguage link multi", "illm", "iw", "iw2")
def _ill(r, a):
    t = a.n("lt", "label") or a.p(1)
    return f"[[{a.p(1)}|{t}]]" if a.p(1) else t


@handler("sortname")
def _sortname(r, a):
    first, last = a.p(1), a.p(2)
    full = (first + " " + last).strip()
    return f"[[{a.p(3) or full}|{full}]]"


def _locale_num(r, s):
    try:
        v = float(s.replace(",", ""))
    except ValueError:
        return s
    txt = f"{v:,.0f}" if v == int(v) else f"{v:,}".rstrip("0")
    if r.lang == "pt":
        txt = txt.replace(",", "\x00").replace(".", ",").replace("\x00", ".")
    return txt


@handler("fmtn", "formatnum", "fnum", "fmt", "format num", "numformat", "fmtnum", "num", "numero", "número")
def _fmtn(r, a):
    n = _locale_num(r, a.p(1))
    unit = a.p(2)
    return f"{n}&nbsp;{unit}" if unit else n


@handler("séc", "sec", "século", "séc.", "século romano")
def _sec(r, a):
    return f"século {a.p(1)}" if r.lang == "pt" else f"{a.p(1)} century"


@handler("en", "es", "fr", "de", "it", "la", "ja", "ru", "zh", "ar", "el", "he", "ko", "nl", "pl", "sv", "tr", "uk",
         "pt", "grc", "lat", "ing", "esp", "fra", "ale", "ita", "heb", "hi", "fa", "pt-br", "eng")
def _langshort(r, a):
    return f"''{a.p(1)}''" if a.p(1) else ""


@handler("increase", "aumento", "subida")
def _inc(r, a):
    return "▲"


@handler("decrease", "diminuição", "descida", "baixa")
def _dec(r, a):
    return "▼"


@handler("steady", "estável", "igual")
def _steady(r, a):
    return "▬"


ROMAN = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"),
         (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]


@handler("romano", "roman", "roman numeral", "numeral romano", "rom")
def _roman(r, a):
    try:
        n = int(a.p(1))
    except ValueError:
        return a.p(1)
    out = ""
    for v, sym in ROMAN:
        while n >= v:
            out += sym
            n -= v
    return out


@handler("pequeno", "peq")
def _peq(r, a):
    return f"<small>{a.p(1)}</small>"


@handler("link", "link-en")
def _linkx(r, a):
    pos = a.all_pos()
    url = a.n("2") or (pos[1] if len(pos) > 1 else "")
    text = a.n("3") or (pos[2] if len(pos) > 2 else "")
    if re.match(r"^(https?:)?//", url):
        return f"[{url} {text or url}]"
    return text


@handler("ap", "ver artigo principal", "artigo principal2", "main-pt")
def _ap(r, a):
    links = [x for x in a.all_pos() if x]
    if not links:
        return ""
    return hat(r, ("Artigo principal: " if r.lang == "pt" else "Main article: ") + ", ".join(
        x if x.startswith("[[") else f"[[{x}]]" for x in links))


@handler("nwrap", "centro", "centralizar", "ilc", "td fmtn", "texto", "destaque")
def _pass(r, a):
    return a.p(1)


@handler("na", "n/a", "n.d.", "nd")
def _na(r, a):
    return "n/d" if r.lang == "pt" else "N/A"


@handler("as of", "asof")
def _asof(r, a):
    y, m = a.p(1), a.p(2)
    if a.has("lc") or a.n("lc"):
        pre = "as of"
    else:
        pre = "As of"
    if a.has("since"):
        pre = "Since" if not a.has("lc") else "since"
    mon = ""
    if m.isdigit() and 1 <= int(m) <= 12:
        mon = MONTHS["en"][int(m) - 1] + " "
    elif m and not m.startswith("df"):
        mon = m + " "
    return f"{pre} {mon}{y}".strip()


@handler("hms", "hmas", "hmcs", "hmnzs", "uss", "ss", "rms", "hmt", "hmhs", "mv", "sms", "ijn",
         "ship", "hmsub", "hnlms", "hdms", "rfa", "usns", "uscgc")
def _ship(r, a):
    if a.name == "ship":  # {{ship|HMS|Victory}}
        pre, nm = a.p(1), a.p(2)
        return f"{pre} ''{nm}''" if nm else pre
    nm = a.p(1)
    return f"{a.name.upper()} ''{nm}''" if nm else ""


@handler("yes", "yes2", "ya", "tick", "check mark")
def _yes(r, a):
    return a.p(1) or "Yes"


@handler("no", "no2", "nay", "cross")
def _no(r, a):
    return a.p(1) or "No"


@handler("won", "win")
def _won(r, a):
    return a.p(1) or "Won"


@handler("nom", "nominated")
def _nom(r, a):
    return a.p(1) or "Nominated"


@handler("nobold", "nowrap2", "nosplit", "nowraplinks2", "keepwithnext")
def _nobold(r, a):
    return a.p(1)


@handler("in lang", "in language", "inlang", "en idioma")
def _inlang(r, a):
    return f"(in {a.p(1)})" if a.p(1) else ""


@handler("'", "apos", "pre")
def _apos(r, a):
    return "'"


@handler("marriage", "married", "casamento", "m.")
def _marriage(r, a):
    who, start, end = a.p(1), a.p(2), a.p(3)
    s = f"{who} " if who else ""
    s += f"(m. {start}" + (f"–{end}" if end else "") + ")" if start else ""
    return s.strip()


@handler("london gazette", "edinburgh gazette", "belfast gazette")
def _gazette(r, a):
    t = a.n("issue", "title") or ""
    return f"''{a.name.title()}'' issue {t}".strip() + "."


@handler("bibleverse", "bible verse", "bibleref2", "bibleref", "versículo")
def _bible(r, a):
    return " ".join(x for x in (a.p(1), a.p(2)) if x)


@handler("sclass", "sclass-", "sclass2")
def _sclass(r, a):
    return f"{a.p(1)}-class" if a.p(1) else ""


@handler("nts", "dts2")
def _nts2(r, a):
    return a.p(1)
