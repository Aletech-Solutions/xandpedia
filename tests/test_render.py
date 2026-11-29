import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from xandpedia.render import Renderer


def r(text, lang="en"):
    return Renderer(lang).render(text, "T").html


def test_basic_inline():
    h = r("'''Bold''' and ''italic'' with [[Foo bar|a link]]s and [https://x.org site].")
    assert "<b>Bold</b>" in h and "<i>italic</i>" in h
    assert '<a href="/en/wiki/Foo_bar">a links</a>' in h and 'href="https://x.org"' in h


def test_no_junk_braces():
    h = r("Text {{unknown template|a=b}} more {{Navbox|x}} end{{DEFAULTSORT:Foo}}")
    assert "{{" not in h and "}}" not in h and "Text" in h and "end" in h


def test_infobox_and_refs():
    h = r("{{Infobox person|name=Ann|birth_date={{birth date|1900|1|2}}|image=x.jpg}}\nLead.<ref>{{cite web|title=T|url=http://e.org}}</ref>\n==Refs==\n{{reflist}}")
    assert 'class="infobox"' in h and "Birth date" in h and "x.jpg" not in h
    assert 'id="ref-r1"' in h and "<ol class=\"refs\">" in h and 'href="http://e.org"' in h


def test_lists_and_tables():
    h = r("* a\n** b\n* c\n\n{| class=wikitable\n|-\n! H1 !! H2\n|-\n| x || y\n|}")
    assert "<ul><li>a<ul><li>b</li></ul></li>" in h.replace("\n", "") or "<li>b" in h
    assert "<th>H1</th>" in h and "<td>y</td>" in h


def test_file_and_category_links():
    h = r("[[File:X.jpg|thumb|A caption]]\nText [[Category:Foo]] [[Help:Bar|help]].")
    assert "A caption" in h and "Category" not in h and "<a" not in h.split("Text")[1]
