"""UI/endpoint tests. Pure-function tests always run; endpoint tests need the real data folder (XP_DATA, default /data) and are skipped without it."""
import os
import sys
import warnings

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
warnings.filterwarnings("ignore")
from xandpedia import howto  # noqa: E402


# ------------------------------------------------------------------ run-together sentences
@pytest.mark.parametrize("src,out", [
    ("Keep to the left.Avoid the curb.", "Keep to the left. Avoid the curb."),
    ("Mix well.Then bake. Done.Ok", "Mix well. Then bake. Done.Ok"),  # 'Done' is capitalised: untouched
    ("Use e.g.Avoid it", "Use e.g.Avoid it"),
    ("the U.S.Army", "the U.S.Army"),
    ("open notes.Txt first", "open notes.Txt first"),
    ("see www.Example.com", "see www.Example.com"),
    ("visit http://a.com/x.Foo now", "visit http://a.com/x.Foo now"),
    ("a/b.Foo and c-d.Bar", "a/b.Foo and c-d.Bar"),
])
def test_fix_runon(src, out):
    assert howto.fix_runon(src) == out


def test_blocks_applies_fix():
    assert "left. Avoid" in howto.blocks("Stay on the left.Avoid the curb.")


# ------------------------------------------------------------------ endpoints
DATA = os.environ.get("XP_DATA", "/data")
needs_data = pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "en")), reason="no XandPedia data folder")


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    from xandpedia.server import app
    return TestClient(app)


@needs_data
def test_existing_routes(client):
    for u in ["/", "/about", "/en/", "/healthz", "/en/search?q=dog&list=1", "/qa/", "/howto/", "/howto/search?q=dog", "/qa/search?q=ubuntu"]:
        assert client.get(u, follow_redirects=False).status_code == 200, u
    assert client.get("/en/random", follow_redirects=False).status_code == 302
    assert client.get("/howto/random", follow_redirects=False).status_code == 302
    assert client.get("/qa/random", follow_redirects=False).status_code == 302


@needs_data
def test_summary_endpoint(client):
    r = client.get("/en/summary/Dog")
    assert r.status_code == 200
    d = r.json()
    assert d["title"] == "Dog" and 40 < len(d["extract"]) <= 305 and d["url"] == "/en/wiki/Dog"
    assert "max-age" in r.headers["cache-control"]
    assert client.get("/en/summary/Zzzqqxnotapage").status_code == 404
    assert client.get("/xx/summary/Dog").status_code == 404


@needs_data
def test_unified_search_page(client):
    r = client.get("/search?q=linux+kernel&lang=en")
    assert r.status_code == 200
    assert 'id="r-wiki"' in r.text and 'id="r-qa"' in r.text and 'id="r-howto"' in r.text
    assert client.get("/search", follow_redirects=False).status_code == 302
    assert "Did you mean" in client.get("/search?q=zzzqqxx").text or "No results" in client.get("/search?q=zzzqqxx").text


@needs_data
def test_suggest_all(client):
    d = client.get("/api/suggest-all?q=ubuntu&lang=en").json()
    secs = {x["s"] for x in d}
    assert "qa" in secs and "howto" in secs and all("u" in x and "t" in x for x in d)
    assert client.get("/api/suggest?lang=en&q=dog").status_code == 200  # old endpoint still there


@needs_data
def test_did_you_mean_on_missing_article(client):
    r = client.get("/en/wiki/Pytagorean_theorem")
    assert r.status_code == 404
    assert 'class="dym"' in r.text and "Pythagorean theorem" in r.text


@needs_data
def test_page_chrome(client):
    t = client.get("/en/wiki/Dog").text
    assert 'class="skip"' in t and 'id="main"' in t and 'aria-current="page"' in t and 'data-kind="article"' in t
    assert 'class="toc"' in t and 'id="fsp"' in t
    assert 'data-kind="howto"' in client.get("/howto/a/121360/how-to-upgrade-ubuntu").text
    assert 'data-checklist="1"' in client.get("/howto/a/121360/how-to-upgrade-ubuntu").text


@needs_data
def test_static_cache_and_gzip(client):
    r = client.get("/static/style.css?v=1")
    assert "immutable" in r.headers["cache-control"]
    r = client.get("/en/wiki/Dog", headers={"accept-encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"


@needs_data
def test_howto_single_word_ranking():
    s = howto.STORE
    top = [r["title"] for r in s.search("dog", 10)]
    assert "How to Dog Sit" not in top[:3] and "How to Train a Dog" in top
    assert any(t.startswith("How to Make") and "Bread" in t for t in [r["title"] for r in s.search("bread", 5)])
