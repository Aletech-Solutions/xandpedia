"""Wikitext -> clean HTML (own template expander + block/inline renderer)."""
import html as _html
import re
import urllib.parse
from datetime import date

from . import templates as T

TOKEN_RE = re.compile("(\\d+)")
PRIVATE_RE = re.compile("[-]")
FILE_NS = {"file", "image", "ficheiro", "imagem", "arquivo", "media", "mídia"}
CAT_NS = {"category", "categoria"}
OTHER_NS = {
    "wikipedia", "wikipédia", "wp", "help", "ajuda", "template", "predefinição", "predefinicao", "portal", "talk",
    "discussão", "discussao", "user", "usuário", "usuario", "utilizador", "special", "especial", "draft", "project",
    "projeto", "mos", "commons", "wikt", "wiktionary", "wikcionário", "s", "wikisource", "d", "wikidata", "q", "w",
    "wikinews", "n", "b", "wikibooks", "wikiquote", "v", "voy", "mediawiki", "module", "módulo", "topic", "tópico",
    "wikiversity", "species", "meta", "m", "mw", "wmf", "foundation", "image talk", "user talk", "wikipedia talk",
    "gadget", "timedtext", "wikinotícias", "wikilivros", "wikiversidade", "wikiquote", "wikispecies", "commons talk",
}
LANGCODES = set(
    "aa ab af ak als am an ar arz as ast av ay az ba bar bat-smg be be-tarask bg bh bi bm bn bo bpy br bs bug bxr ca "
    "cbk-zam cdo ce ceb ch chr chy ckb co cr crh cs csb cu cv cy da de diq dsb dv dz ee el eml en eo es et eu ext fa "
    "ff fi fiu-vro fj fo fr frp frr fur fy ga gag gan gd gl glk gn gom got gu gv ha hak haw he hi hif hr hsb ht hu hy "
    "ia id ie ig ik ilo io is it iu ja jam jbo jv ka kaa kab kbd kg ki kk kl km kn ko koi krc ks ksh ku kv kw ky la "
    "lad lb lbe lez lg li lij lmo ln lo lt ltg lv map-bms mdf mg mhr mi min mk ml mn mo mr mrj ms mt mwl my myv mzn na "
    "nah nap nds nds-nl ne new nl nn no nov nrm nso nv ny oc om or os pa pag pam pap pcd pdc pfl pi pih pl pms pnb pnt "
    "ps pt qu rm rmy rn ro roa-rup roa-tara ru rue rw sa sah sc scn sco sd se sg sh si simple sk sl sm sn so sq sr srn "
    "ss st stq su sv sw szl ta te tet tg th ti tk tl tn to tpi tr ts tt tum tw ty udm ug uk ur uz ve vec vep vi vls vo "
    "wa war wo wuu xal xh xmf yi yo za zea zh zh-classical zh-min-nan zh-yue zu".split()
)
OPTION_RE = re.compile(
    r"^(thumb|thumbnail|frame|framed|frameless|border|right|left|center|centre|none|baseline|sub|super|top|text-top|"
    r"middle|bottom|text-bottom|upright(=.*)?|\d*x?\d+px|alt=.*|link=.*|page=.*|class=.*|lang=.*|langtag=.*|"
    r"miniaturadaimagem|miniatura|esquerda|direita|centro|sem|[0-9.]+x?[0-9.]*px)$",
    re.I,
)
ALLOWED_TAGS = {
    "b", "i", "em", "strong", "sup", "sub", "small", "big", "s", "u", "del", "ins", "code", "tt", "span", "abbr",
    "cite", "center", "div", "blockquote", "var", "kbd", "samp", "q", "strike", "font", "p", "ul", "ol", "li", "dl",
    "dt", "dd", "br", "wbr", "mark", "bdi", "bdo", "dfn", "time", "data", "ruby", "rt", "rp", "h2", "h3", "h4",
}
VOID_TAGS = {"br", "wbr", "hr"}
MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"],
    "pt": ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
           "novembro", "dezembro"],
}
UI = {
    "en": {"contents": "Contents", "notes": "Notes", "refs": "References", "categories": "Categories",
           "citation needed": "citation needed"},
    "pt": {"contents": "Conteúdo", "notes": "Notas", "refs": "Referências", "categories": "Categorias",
           "citation needed": "carece de fontes"},
}
HEADING_RE = re.compile(r"^(={1,6})\s*(.*?)\s*\1\s*$")
BLOCK_TOKEN_RE = re.compile("^(\\d+)$")


def slug(text: str) -> str:
    return re.sub(r"\s+", "_", text.strip())


def plain(html_s: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", html_s)).strip()


class Result:
    def __init__(self):
        self.html = ""
        self.toc = []
        self.short_desc = ""
        self.categories = []
        self.is_dab = False


class Args:
    """Template parameters with lazy expansion."""

    name = ""

    def __init__(self, r, tpl):
        self.r = r
        self.pos = []
        self.named = {}
        for key, val in tpl.params:
            if key is not None:
                self.named[key.strip().lower().replace("_", " ")] = val
            else:
                self.pos.append(val)

    def _x(self, raw):
        return self.r.expand_templates(raw).strip()

    def p(self, i, default=""):
        """Positional parameter i (1-based)."""
        if 1 <= i <= len(self.pos):
            return self._x(self.pos[i - 1])
        v = self.named.get(str(i))
        return self._x(v) if v is not None else default

    def n(self, *names, default=""):
        for name in names:
            if not name:
                continue
            v = self.named.get(name.replace("_", " "))
            if v is not None:
                s = self._x(v)
                if s:
                    return s
        return default

    def has(self, *names):
        return any(n.replace("_", " ") in self.named for n in names)

    def all_pos(self):
        return [self._x(v) for v in self.pos]

    def items(self):
        return list(self.named.items())


class Renderer:
    def __init__(self, lang: str, wiki_title: str = ""):
        self.lang = lang
        self.title = wiki_title
        self.ui = UI.get(lang, UI["en"])
        self.reset()

    def reset(self):
        self.tokens = []
        self.refs = {}  # group -> list of html
        self.named_refs = {}  # (group, name) -> index
        self.headings = []
        self.heading_ids = {}
        self.short_desc = ""
        self.categories = []
        self.is_dab = False
        self.has_refs_marker = set()
        self.has_toc_marker = False
        self.depth = 0
        self.stats = getattr(self, 'stats', None)

    # ------------------------------------------------------------------ tokens
    def token(self, html_s: str) -> str:
        self.tokens.append(html_s)
        return f"{len(self.tokens)-1}"

    def resolve_tokens(self, s: str) -> str:
        for _ in range(3):
            if "" not in s:
                break
            s = TOKEN_RE.sub(lambda m: self.tokens[int(m.group(1))], s)
        return s

    # --------------------------------------------------------------- top level
    def render(self, wikitext: str, title: str = "") -> Result:
        self.reset()
        self.title = title or self.title
        text = PRIVATE_RE.sub("", wikitext)
        res = Result()
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
        text = re.sub(r"__[A-Z_]{4,}__", "", text)
        for magic in ("__NOTOC__", "__TOC__", "__FORCETOC__", "__NOEDITSECTION__", "__NOINDEX__", "__INDEX__"):
            text = text.replace(magic, "")
        expanded = self.expand(text).replace("\ue0f0", "|")
        body = self.blocks(expanded)
        body = self.finish_refs(body)
        body = self.resolve_tokens(body)
        res.html = body
        res.toc = self.headings
        res.short_desc = self.short_desc
        res.categories = self.categories
        res.is_dab = self.is_dab
        return res

    # -------------------------------------------------------------- expansion
    NOWIKI_RE = re.compile(r"<nowiki\s*/>|<nowiki\s*>(.*?)</nowiki\s*>", re.S | re.I)
    MATH_RE = re.compile(r"<(math|chem|ce)\b[^>]*>(.*?)</\1\s*>", re.S | re.I)
    PRE_RE = re.compile(r"<(pre|syntaxhighlight|source)\b[^>]*>(.*?)</\1\s*>", re.S | re.I)
    POEM_RE = re.compile(r"<poem\b[^>]*>(.*?)</poem\s*>", re.S | re.I)
    DROP_RE = re.compile(
        r"<(gallery|imagemap|timeline|templatestyles|graph|mapframe|maplink|score|hiero|indicator|inputbox|"
        r"categorytree|charinsert|dynamicpagelist|templatedata|includeonly|section)\b[^>]*?(?:/>|>.*?</\1\s*>)", re.S | re.I)
    REFS_RE = re.compile(r"<references\b([^>]*?)/?>(?:\s*</references\s*>)?", re.I)
    REF_RE = re.compile(r"<ref\b([^>]*?)/>|<ref\b([^>]*)>(.*?)</ref\s*>", re.S | re.I)
    ATTR_RE = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'>/]+))")
    ARG_RE = re.compile(r"\{\{\{[^{}]*\}\}\}")
    TPL_RE = re.compile(r"\{\{(?:[^{}]|\{(?!\{)|\}(?!\}))*\}\}")

    def expand(self, text: str) -> str:
        """Tags first (nowiki/math/pre/refs...), then templates innermost-first."""
        if not text:
            return ""
        if "<" in text:
            text = self.NOWIKI_RE.sub(lambda m: self.token(_html.escape(m.group(1) or "")), text)
            text = self.MATH_RE.sub(lambda m: self.token(f'<span class="math">{_html.escape(m.group(2).strip())}</span>'), text)
            text = self.PRE_RE.sub(lambda m: "\n" + self.token(f"<pre>{_html.escape(m.group(2).strip(chr(10)))}</pre>") + "\n", text)
            text = self.POEM_RE.sub(self._poem, text)
            text = self.DROP_RE.sub("", text)
            text = re.sub(r"</?(?:noinclude|onlyinclude)\s*/?>", "", text, flags=re.I)
            text = self.REFS_RE.sub(self._refs_marker, text)
            text = self.REF_RE.sub(self._ref, text)
        return self.expand_templates(text)

    def _poem(self, m):
        lines = [self.inline(l) for l in self.expand_templates(m.group(1)).strip("\n").split("\n")]
        return "\n" + self.token('<div class="poem">' + "<br>".join(lines) + "</div>") + "\n"

    def _attrs(self, s):
        return {m.group(1).lower(): (m.group(2) or m.group(3) or m.group(4) or "") for m in self.ATTR_RE.finditer(s or "")}

    def _refs_marker(self, m):
        grp = self._attrs(m.group(1)).get("group", "")
        self.has_refs_marker.add(grp)
        return f"\n<!--REFS:{grp}-->\n"

    def _ref(self, m):
        if m.group(1) is not None:
            attrs, content = self._attrs(m.group(1)), ""
        else:
            attrs, content = self._attrs(m.group(2)), self.expand(m.group(3))
        name, group = attrs.get("name", ""), attrs.get("group", "")
        if not content.strip() and not name:
            return ""
        return self.add_ref(content, group, name)

    def expand_templates(self, text: str) -> str:
        if "{{" not in text:
            return text
        text = self.ARG_RE.sub(lambda m: (m.group(0)[3:-3].split("|", 1)[1] if "|" in m.group(0) else ""), text)
        for _ in range(12):
            new = self.TPL_RE.sub(self._tpl, text)
            if new == text:
                break
            text = new
            if "{{" not in text:
                break
        return text

    def _tpl(self, m):
        try:
            return T.render_template(self, T.parse_template(m.group(0)[2:-2]))
        except Exception:
            return ""

    expand_code = expand_templates

    # --------------------------------------------------------------- footnotes
    def add_ref(self, content_wikitext: str, group: str = "", name: str = "") -> str:
        lst = self.refs.setdefault(group, [])
        key = (group, name)
        if name and key in self.named_refs:
            idx = self.named_refs[key]
            if content_wikitext.strip() and not lst[idx][1]:
                lst[idx][1] = content_wikitext.strip()
        else:
            idx = len(lst)
            lst.append([f"{(group or 'r')}{idx+1}", content_wikitext.strip()])
            if name:
                self.named_refs[key] = idx
        return self.token(f"\ue0f1{group}\x1f{idx}\ue0f2")

    @staticmethod
    def ref_label_for(group, n):
        """n is 0-based display position within the group."""
        if not group:
            return str(n + 1)
        if group in ("lower-alpha", "note", "nota", "notas", "a"):
            s = ""
            while True:
                s = chr(97 + n % 26) + s
                n = n // 26 - 1
                if n < 0:
                    break
            return s
        return f"{group} {n+1}"

    REFMARK_RE = re.compile("\ue0f1([^\x1f\ue0f2]*)\x1f(\\d+)\ue0f2")

    def _refs_text(self, m, depth=0):
        try:
            t = self.resolve_tokens(self.refs[m.group(1)][int(m.group(2))][1])
        except (KeyError, IndexError):
            return ""
        return self.REFMARK_RE.sub((lambda mm: self._refs_text(mm, depth + 1)) if depth < 3 else "", t)

    def finish_refs(self, body: str) -> str:
        order = {}  # group -> list of idx in display order
        uses = {}

        def mark(m):
            g, idx = m.group(1), int(m.group(2))
            seq = order.setdefault(g, [])
            if idx not in seq:
                seq.append(idx)
            n = seq.index(idx)
            u = uses[(g, idx)] = uses.get((g, idx), 0) + 1
            rid = self.refs[g][idx][0]
            back = f"ref-{rid}" if u == 1 else f"ref-{rid}-{u}"
            return f'<sup class="ref" id="{back}"><a href="#cite-{rid}">[{self.ref_label_for(g, n)}]</a></sup>'

        body = self.REFMARK_RE.sub(mark, body)
        used_groups = set()

        def build(group):
            seq = order.get(group, [])
            if not seq:
                return ""
            used_groups.add(group)
            lis = []
            for idx in seq:
                rid, content = self.refs[group][idx]
                content = self.REFMARK_RE.sub(lambda m: self._refs_text(m), self.resolve_tokens(content))
                lis.append(f'<li id="cite-{rid}"><a class="back" href="#ref-{rid}">^</a> {self.inline(self.expand_templates(content))}</li>')
            style = ' style="list-style-type: lower-alpha"' if group in ("lower-alpha", "note", "nota", "notas") else ""
            return f'<ol class="refs{" notes" if group else ""}"{style}>' + "".join(lis) + "</ol>"

        body = re.sub(r"<!--REFS:([^>]*?)-->", lambda m: build(m.group(1)), body)
        extra = []
        for g in sorted(order, key=lambda g: (g != "", g)):
            if g in used_groups:
                continue
            head = self.ui["refs"] if g == "" else self.ui["notes"]
            extra.append(f'<h2 id="{slug(head)}_auto{len(extra)}">{head}</h2>' + build(g))
        if extra:
            body += "\n" + "\n".join(extra)
        return body

    # ------------------------------------------------------------------ blocks
    def blocks(self, text: str) -> str:
        lines = text.split("\n")
        out = []
        para = []
        i = 0
        n = len(lines)
        list_cur = ""
        list_stack = []

        def flush_para():
            if para:
                joined = "\n".join(para).strip()
                para.clear()
                if joined:
                    out.append(self.paragraph(joined))

        def close_lists():
            nonlocal list_cur
            while list_stack:
                kind, item = list_stack.pop()
                out.append(f"</{item}></{kind}>")
            list_cur = ""

        def list_line(prefix, content):
            nonlocal list_cur
            fam = lambda c: "d" if c in ";:" else c
            common = 0
            while common < min(len(list_cur), len(prefix)) and fam(list_cur[common]) == fam(prefix[common]):
                common += 1
            while len(list_stack) > common:
                kind, item = list_stack.pop()
                out.append(f"</{item}></{kind}>")
            list_cur = list_cur[:common]
            ltag = {"*": "ul", "#": "ol", ";": "dl", ":": "dl"}
            itag = {"*": "li", "#": "li", ";": "dt", ":": "dd"}
            if len(prefix) == common and common > 0:
                kind, item = list_stack[-1]
                out.append(f"</{item}>")
                ni = itag[prefix[-1]]
                out.append(f"<{ni}>")
                list_stack[-1] = (kind, ni)
                list_cur = prefix
            else:
                for c in prefix[common:]:
                    out.append(f"<{ltag[c]}><{itag[c]}>")
                    list_stack.append((ltag[c], itag[c]))
                    list_cur += c
            if prefix[-1] == ";":
                term, rest = self.split_def(content)
                out.append(self.inline(term))
                if rest is not None:
                    out.append("</dt><dd>" + self.inline(rest))
                    list_stack[-1] = ("dl", "dd")
            else:
                out.append(self.inline(content))

        while i < n:
            line = lines[i]
            s = line.strip()
            if not s:
                flush_para()
                close_lists()
                i += 1
                continue
            if s in ("|}", "|-", "|+") or re.fullmatch(r"\|-+\s*", s):
                i += 1  # stray table markup outside any table
                continue
            m = BLOCK_TOKEN_RE.match(s)
            if m:
                flush_para()
                close_lists()
                out.append(self.tokens[int(m.group(1))])
                i += 1
                continue
            if s.startswith("<!--REFS:") and s.endswith("-->"):
                flush_para()
                close_lists()
                out.append(s)
                i += 1
                continue
            if s.startswith("{|") or re.match(r"^:+\s*\{\|", s):
                s = s.lstrip(":").lstrip()
                lines[i] = s
                flush_para()
                close_lists()
                depth = 0
                j = i
                while j < n:
                    t = lines[j].strip()
                    if t.startswith("{|"):
                        depth += 1
                    if t.startswith("|}"):
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                out.append(self.table(lines[i : j + 1]))
                i = j + 1
                continue
            hm = HEADING_RE.match(s)
            if hm and len(s) > 2 * len(hm.group(1)):
                flush_para()
                close_lists()
                lvl = min(len(hm.group(1)), 6)
                htxt = hm.group(2)
                out.append(self.heading(lvl, htxt))
                i += 1
                continue
            if re.match(r"^-{4,}\s*$", s):
                flush_para()
                close_lists()
                out.append("<hr>")
                i += 1
                continue
            lm = re.match(r"^([*#:;]+)\s*(.*)$", line)
            if lm and line[0] in "*#:;":
                flush_para()
                list_line(lm.group(1), lm.group(2))
                i += 1
                continue
            if list_stack:
                close_lists()
            # file link on its own line -> caption block (join continuation lines of a broken multi-line link)
            if s.startswith("[[") and re.match(r"^\[\[\s*(?:%s)\s*:" % "|".join(FILE_NS), s, re.I):
                k = 0
                while self.find_link_end(s, 0) is None and k < 80 and i + 1 < n:
                    i += 1
                    k += 1
                    s += " " + lines[i].strip()
            if s.startswith("[[") and self._is_file_link(s):
                flush_para()
                cap = self.file_caption(s)
                if cap:
                    out.append(f'<figure class="noimg"><figcaption>{cap}</figcaption></figure>')
                i += 1
                continue
            para.append(s)
            i += 1
        flush_para()
        close_lists()
        return "\n".join(out)

    @staticmethod
    def split_colon(content):
        return content.split(":", 1)

    @staticmethod
    def split_def(content):
        depth = 0
        for k, ch in enumerate(content):
            if content[k : k + 2] == "[[":
                depth += 1
            elif content[k : k + 2] == "]]":
                depth -= 1
            elif ch == ":" and depth <= 0:
                return content[:k], content[k + 1 :]
        return content, None

    def paragraph(self, s: str) -> str:
        h = self.inline(s)
        h = re.sub(r"\(\s*(?:[;,]\s*)*\)", "", h)
        h = re.sub(r"\(\s*[;,]\s*", "(", h)
        h = re.sub(r" +([,;])", r"\1", h)
        if not plain(re.sub(r"<(?!/?(?:a)\b)[^>]*>", "", h)) and "<a" not in h and "<sup" not in h:
            return ""
        return f"<p>{h}</p>"

    def heading(self, level: int, text: str) -> str:
        h = self.REFMARK_RE.sub("", self.inline(text))
        label = plain(h)
        if not label:
            return ""
        base = slug(label)
        k = self.heading_ids.get(base, 0)
        self.heading_ids[base] = k + 1
        hid = base if k == 0 else f"{base}_{k+1}"
        lvl = max(level, 2)
        self.headings.append((lvl, hid, label))
        return f'<h{lvl} id="{_html.escape(hid, quote=True)}">{h}</h{lvl}>'

    # ------------------------------------------------------------------ tables
    def table(self, lines) -> str:
        attrs = lines[0].strip()[2:]
        rows = []  # list of list of (tag, attrs, raw)
        caption = ""
        cur_row = None
        cell = None  # [tag, attrs, [lines]]
        depth = 0

        def end_cell():
            nonlocal cell
            if cell is not None:
                if cur_row is None:
                    rows.append([])
                rows[-1].append(cell)
                cell = None

        def new_row():
            nonlocal cur_row
            end_cell()
            rows.append([])
            cur_row = True

        def split_cells(rest, tag):
            parts = re.split(r"\|\||!!" if tag == "th" else r"\|\|", rest) if True else [rest]
            return parts

        def start_cells(rest, tag):
            nonlocal cell, cur_row
            end_cell()
            if cur_row is None:
                rows.append([])
                cur_row = True
            for part in split_cells(rest, tag):
                a, content = self.split_attr(part)
                cell = [tag, a, [content]]
                end_cell()
            # last cell stays open to accept continuation lines
            if rows and rows[-1]:
                cell = rows[-1].pop()

        body = lines[1:-1] if lines[-1].strip().startswith("|}") else lines[1:]
        i = 0
        while i < len(body):
            raw = body[i]
            s = raw.strip()
            if depth > 0:
                if s.startswith("{|"):
                    depth += 1
                elif s.startswith("|}"):
                    depth -= 1
                if cell is not None:
                    cell[2].append(raw)
                i += 1
                continue
            if s.startswith("{|"):
                depth = 1
                if cell is not None:
                    cell[2].append(raw)
                i += 1
                continue
            if s.startswith("|+"):
                end_cell()
                caption = s[2:]
                if "|" in caption and not caption.lstrip().startswith("[["):
                    caption = self.split_attr(caption)[1]
            elif s.startswith("|-"):
                new_row()
            elif s.startswith("!") :
                start_cells(s[1:], "th")
            elif s.startswith("|"):
                start_cells(s[1:], "td")
            else:
                if cell is not None:
                    cell[2].append(raw)
            i += 1
        end_cell()
        out = ['<div class="tablewrap"><table class="wikitable">']
        if caption.strip():
            out.append(f"<caption>{self.inline(caption.strip())}</caption>")
        for r in rows:
            if not r:
                continue
            out.append("<tr>")
            for tag, a, clines in r:
                content = "\n".join(clines).strip()
                inner = self.cell_html(content)
                span = ""
                for k in ("colspan", "rowspan"):
                    mm = re.search(k + r'\s*=\s*"?(\d+)', a, re.I)
                    if mm and int(mm.group(1)) > 1:
                        span += f' {k}="{min(int(mm.group(1)), 50)}"'
                out.append(f"<{tag}{span}>{inner}</{tag}>")
            out.append("</tr>")
        out.append("</table></div>")
        return "".join(out)

    ATTR_ONLY = re.compile(r'^\s*(?:[\w-]+\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s"\'|]+)\s*)+$')

    def split_attr(self, part):
        if "|" in part:
            head, tail = part.split("|", 1)
            if "[[" not in head and "{{" not in head and self.ATTR_ONLY.match(head):
                return head, tail.strip()
        return "", part.strip()

    def cell_html(self, content):
        if not content:
            return ""
        h = self.blocks(content)
        if h.count("<p>") == 1 and h.startswith("<p>") and h.endswith("</p>"):
            h = h[3:-4]
        return h

    # ------------------------------------------------------------------ inline
    def _is_file_link(self, s):
        m = re.match(r"^\[\[\s*([^:\]|]+)\s*:", s)
        if not (m and m.group(1).strip().lower() in FILE_NS):
            return False
        end = self.find_link_end(s, 0)
        return end == len(s) or (end is not None and not s[end:].strip())

    def file_caption(self, s):
        inner = s[2 : self.find_link_end(s, 0) - 2]
        return self.file_caption_from_inner(inner)

    def file_caption_from_inner(self, inner):
        inner = re.sub(r"\s*\n[*#]+\s*", "; ", inner)
        parts = self.split_pipes(inner)[1:]
        opts_thumb = any(p.strip().lower() in ("thumb", "thumbnail", "frame", "framed", "miniaturadaimagem", "miniatura") or p.strip().lower().startswith("thumb=") for p in parts)
        caps = [p for p in parts if not OPTION_RE.match(p.strip())]
        if not caps:
            return ""
        cap = caps[-1].strip()
        return self.inline(cap) if cap else ""

    @staticmethod
    def find_link_end(s, start):
        """Index just after the `]]` matching the `[[` at `start`, or None."""
        depth = 0
        i = start
        n = len(s)
        while i < n - 1:
            two = s[i : i + 2]
            if two == "[[":
                depth += 1
                i += 2
            elif two == "]]":
                depth -= 1
                i += 2
                if depth == 0:
                    return i
            else:
                i += 1
        return None

    @staticmethod
    def split_pipes(inner):
        parts, depth, cur = [], 0, []
        i = 0
        while i < len(inner):
            two = inner[i : i + 2]
            if two == "[[" or two == "{{":
                depth += 1
                cur.append(two)
                i += 2
                continue
            if two == "]]" or two == "}}":
                depth -= 1
                cur.append(two)
                i += 2
                continue
            if inner[i] == "|" and depth == 0:
                parts.append("".join(cur))
                cur = []
            else:
                cur.append(inner[i])
            i += 1
        parts.append("".join(cur))
        return parts

    def href(self, title: str) -> str:
        return f"/{self.lang}/wiki/" + urllib.parse.quote(title.replace(" ", "_"), safe="/()_,'!*:@$;=+~-.")

    def link_html(self, inner: str, trail: str):
        parts = self.split_pipes(inner)
        target = parts[0].strip()
        label = parts[1] if len(parts) > 1 else None
        if label is not None and len(parts) > 2:
            label = "|".join(parts[1:])
        lead_colon = target.startswith(":")
        target = target.lstrip(":").strip()
        if not target:
            return ""
        prefix = ""
        rest = target
        if ":" in target:
            prefix, rest = target.split(":", 1)
            pl = prefix.strip().lower()
            if pl in FILE_NS and not lead_colon:
                cap = self.file_caption_from_inner(inner.lstrip(":"))
                parts_l = [p.strip().lower() for p in parts[1:]]
                if cap and any(p in ("thumb", "thumbnail", "frame", "framed", "miniaturadaimagem", "miniatura") for p in parts_l):
                    return f'<span class="figcap">{cap}</span>'
                return ""
            if pl in CAT_NS:
                if not lead_colon:
                    self.categories.append(rest.strip())
                    return ""
                return _html.escape(label if label is not None else target)
            if (pl in LANGCODES and not lead_colon) and len(pl) <= 12 and pl != "simple":
                return ""
            if pl in OTHER_NS or pl in LANGCODES:
                txt = label if label is not None else (rest if pl not in ("wp", "mos") else target)
                return self.inline(txt) + trail
        frag = ""
        if "#" in target:
            target, frag = target.split("#", 1)
            target = target.strip()
        if label is None:
            shown = (target or "") if not frag else (target + "#" + frag if target else frag)
            label = shown if target else frag
            if not target:
                label = frag
        elif label.strip() == "":
            # pipe trick
            lab = re.sub(r"^[^:]*:", "", target)
            lab = re.sub(r"\s*\(.*?\)$", "", lab)
            lab = lab.split(",")[0]
            label = lab
        label = label + trail
        text_html = self.inline(label)
        if not target:
            href = "#" + urllib.parse.quote(slug(frag.replace("_", " ")), safe="_-.~:()")
            return f'<a href="{href}">{text_html}</a>'
        href = self.href(target)
        if frag:
            href += "#" + urllib.parse.quote(slug(frag.replace("_", " ")), safe="_-.~:()")
        return f'<a href="{_html.escape(href, quote=True)}">{text_html}</a>'

    TRAIL_RE = re.compile(r"[a-zà-ÿ]+")

    def inline(self, s: str) -> str:
        if not s:
            return ""
        s = s.replace("\ue0f0", "|")
        put = self.token

        # 1. wiki links
        out = []
        i = 0
        n = len(s)
        while i < n:
            j = s.find("[[", i)
            if j < 0:
                out.append(s[i:])
                break
            out.append(s[i:j])
            end = self.find_link_end(s, j)
            if end is None:
                out.append("[[")
                i = j + 2
                continue
            inner = s[j + 2 : end - 2]
            trail = ""
            mt = self.TRAIL_RE.match(s, end)
            if mt:
                trail = mt.group(0)
                end = mt.end()
            if "\n" in inner and not inner.lstrip().lower().startswith(tuple(FILE_NS)):
                inner = inner.replace("\n", " ")
            out.append(put(self.link_html(inner, trail)))
            i = end
        s = "".join(out)
        # 2. external links  [url text]  and bare urls
        def ext(m):
            url = m.group(1)
            label = m.group(2).strip() if m.group(2) else ""
            if url.startswith("//"):
                url = "https:" + url
            if not re.match(r"^(https?|ftp|mailto|news|irc|ircs|gopher|tel|geo):", url, re.I):
                return m.group(0)
            lab = self.inline(label) if label else _html.escape(url)
            return put(f'<a class="ext" href="{_html.escape(url, quote=True)}" rel="noopener nofollow">{lab}</a>')

        s = re.sub(r"\[((?:https?:|ftp:|mailto:|news:|irc:|ircs:|gopher:|tel:|geo:)?//?[^\s\]\[<>\"]+|(?:mailto|tel|geo):[^\s\]]+)(?:[ \t]+([^\]\n]*))?\]", ext, s)

        def bare(m):
            url = m.group(0)
            trail = ""
            while url and url[-1] in ".,;:!?)'\"":
                if url[-1] == ")" and "(" in url:
                    break
                trail = url[-1] + trail
                url = url[:-1]
            return put(f'<a class="ext" href="{_html.escape(url, quote=True)}" rel="noopener nofollow">{_html.escape(url)}</a>') + trail

        s = re.sub(r"(?<![\w\"=>/])(?:https?|ftp)://[^\s<>\[\]|\"{}-]+", bare, s)
        # 3. html tags (whitelist, balanced)
        stack = []

        def tag(m):
            closing, name, rest = m.group(1) == "/", m.group(2).lower(), m.group(3)
            if name not in ALLOWED_TAGS:
                return ""
            if name in VOID_TAGS or rest.rstrip().endswith("/"):
                return put(f"<{name}>") if name in VOID_TAGS else ""
            if not closing:
                stack.append(name)
                return put(f"<{name}>")
            if name in stack:
                res = []
                while stack:
                    t = stack.pop()
                    res.append(f"</{t}>")
                    if t == name:
                        break
                return put("".join(res))
            return ""

        s = re.sub(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b([^<>]*)>", tag, s)
        # 4. escape
        s = s.replace("&", "&amp;")
        s = re.sub(r"&amp;(#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);", r"&\1;", s)
        s = s.replace("<", "&lt;").replace(">", "&gt;")
        # 5. bold / italic per line
        s = "\n".join(self.quotes(l) for l in s.split("\n"))
        s += "".join(f"</{t}>" for t in reversed(stack))
        return self.resolve_tokens(s)

    @staticmethod
    def quotes(line: str) -> str:
        if "''" not in line:
            return line
        parts = re.split(r"('{2,})", line)
        out = []
        ital = bold = False
        for p in parts:
            if not p or p[0] != "'" or len(p) < 2:
                out.append(p)
                continue
            n = len(p)
            if n == 4:
                out.append("'")
                n = 3
            elif n > 5:
                out.append("'" * (n - 5))
                n = 5
            if n == 2:
                out.append("</i>" if ital else "<i>")
                ital = not ital
            elif n == 3:
                out.append("</b>" if bold else "<b>")
                bold = not bold
            elif n == 5:
                if ital and bold:
                    out.append("</b></i>")
                    ital = bold = False
                elif ital:
                    out.append("</i><b>")
                    ital = False
                    bold = True
                elif bold:
                    out.append("</b><i>")
                    bold = False
                    ital = True
                else:
                    out.append("<i><b>")
                    ital = bold = True
        if bold:
            out.append("</b>")
        if ital:
            out.append("</i>")
        return "".join(out)
