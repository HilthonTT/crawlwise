"""HTML parsing: lxml wrapper, adaptive selectors, Markdown and structured data."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from otakrawl.parsing import AdaptiveStore, Selector, parse_html, structured_data, to_markdown
from otakrawl.parsing.selector import flush_dirty_stores, similarity


@pytest.mark.parametrize(
    "doc",
    ["<!-- only a comment -->", "", "   ", "<?xml version='1.0' encoding='utf-8'?><html><p>x</p></html>"],
)
def test_parse_html_accepts_odd_documents(doc: str) -> None:
    parse_html(doc)


def test_css_and_xpath() -> None:
    sel = Selector('<ul><li class="t">Frieren</li><li class="t">Dungeon Meshi</li></ul>')
    assert sel.css("li.t").getall() == ["Frieren", "Dungeon Meshi"]
    assert sel.xpath("//li[2]").get() == "Dungeon Meshi"


def test_json_ld_with_type_parameters_and_raw_newline() -> None:
    data = structured_data(
        '<script type="application/ld+json; charset=utf-8">{"@type": "TVSeries", "name": "A\nB"}</script>'
    )
    assert data["json_ld"] == [{"@type": "TVSeries", "name": "A\nB"}]


def test_markdown_drops_empty_emphasis() -> None:
    md = to_markdown('<p>Rated <i class="fa fa-star"></i> 5 <b> </b><b>bold</b> <code></code></p>')
    assert "**bold**" in md
    assert "**" not in md.replace("**bold**", "") and "``" not in md


def test_markdown_escapes_pipes_in_tables() -> None:
    md = to_markdown("<table><tr><th>a</th><th>b</th></tr><tr><td>x | y</td><td>z</td></tr></table>")
    assert "x \\| y" in md


def test_markdown_links_are_absolute() -> None:
    md = to_markdown('<main><p><a href="/anime/1">Frieren</a></p></main>', "https://site.example/list")
    assert "(https://site.example/anime/1)" in md


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Path]:
    Selector.store = AdaptiveStore(tmp_path / "store.json")
    yield tmp_path / "store.json"
    Selector.store = None


def test_auto_save_next_to_a_comment(store: Path) -> None:
    page = '<div><!-- note --><span class="price">5</span><p>x</p></div>'
    assert Selector(page, url="https://shop.example").css(".price", auto_save=True).get() == "5"
    saved = json.loads(store.read_text("utf-8"))
    assert saved["shop.example"][".price"]["siblings"] == ["span", "p"]


def test_adaptive_selector_survives_a_rename(store: Path) -> None:
    before = '<div class="card"><h2 class="title">Frieren</h2><span class="score">9.3</span></div>'
    Selector(before, url="https://site.example").css(".score", auto_save=True)
    after = '<div class="card"><h2 class="title">Frieren</h2><span class="rating-v2">9.3</span></div>'
    assert Selector(after, url="https://site.example").css(".score", adaptive=True).get() == "9.3"


def test_store_that_is_not_an_object_loads_empty(tmp_path: Path) -> None:
    (tmp_path / "bad.json").write_text("[1, 2]", "utf-8")
    assert AdaptiveStore(tmp_path / "bad.json").data == {}


def test_store_defers_writes_inside_an_event_loop(tmp_path: Path) -> None:
    path = tmp_path / "store.json"
    store = AdaptiveStore(path)

    async def crawl() -> bool:
        Selector('<p class="a">x</p>', url="https://s.example", store=store).css(".a", auto_save=True)
        written_during = path.exists()
        await flush_dirty_stores()
        return written_during

    assert asyncio.run(crawl()) is False
    assert ".a" in json.loads(path.read_text("utf-8"))["s.example"]


def test_child_selectors_share_their_store(tmp_path: Path) -> None:
    store = AdaptiveStore(tmp_path / "own.json")
    root = Selector('<div><p class="a">x</p></div>', url="https://s.example", store=store)
    root.css("div")[0].css(".a", auto_save=True)
    assert store.load("s.example", ".a") is not None
    assert Selector.store is None  # the process-wide store was never touched


def test_pruned_adaptive_search_finds_the_brute_force_best(store: Path) -> None:
    cards = "".join(
        f'<div class="card c{i}"><h2>Title {i}</h2><span class="meta">{i * 7} eps</span></div>'
        for i in range(60)
    )
    Selector(f"<main>{cards}</main>", url="https://s.example").css(".c42 .meta", auto_save=True)
    renamed = cards.replace('class="meta"', 'class="info-v2"')
    sel = Selector(f"<main>{renamed}</main>", url="https://s.example")
    found = sel.css(".c42 .meta", adaptive=True)

    fp = Selector.store.load("s.example", ".c42 .meta") if Selector.store else None
    assert fp is not None
    brute = max(sel.root.iter(), key=lambda e: similarity(fp, e))
    assert found.get() == "294 eps" == " ".join(brute.text_content().split())


def test_markdown_renders_lists_tables_and_inline_markup() -> None:
    html = """<body><article>
      <h2>Season <em>2</em></h2>
      <p>Read <a href="/a">this</a>, <a href="javascript:void(0)">not this</a>
         and <strong>bold</strong>, <b></b><i class="fa-x"></i><code>x = 1</code>.<br>Next line</p>
      <ol start="3"><li>three<ul><li>nested</li></ul></li><li>four</li></ol>
      <table><tr><th>Title</th><th>Score</th></tr><tr><td>A | B</td></tr></table>
      <blockquote>Quoted
      text</blockquote>
      <pre>  keep
    indent</pre>
      <img src="/cover.jpg" alt="Cover"><img src="data:image/png;base64,AAAA" alt="inline">
    </article></body>"""
    md = to_markdown(html, base_url="https://site.example/post/")
    assert "## Season *2*" in md
    assert "[this](https://site.example/a)" in md and "not this" in md and "javascript" not in md
    assert "**bold**" in md and "****" not in md and "`x = 1`" in md
    assert "3. three\n  - nested\n4. four" in md
    assert "| Title | Score |\n| --- | --- |\n| A \\| B |  |" in md
    assert "> Quoted\n> text" in md
    assert "```\n  keep\n    indent\n```" in md
    assert "![Cover](https://site.example/cover.jpg)" in md and "inline" in md and "base64" not in md


def test_markdown_drops_boilerplate_only_when_asked() -> None:
    html = """<body><header>Site</header><div class="cookie-banner">Accept</div>
      <p>Story</p><aside>Links</aside><footer>(c)</footer><script>x()</script><!-- note --></body>"""
    main = to_markdown(html)
    assert "Story" in main and not any(w in main for w in ("Site", "Accept", "Links", "(c)", "x()"))
    whole = to_markdown(html, only_main=False)
    assert all(w in whole for w in ("Site", "Accept", "Links", "(c)")) and "x()" not in whole


# --- <base href> ----------------------------------------------------------------------------

_BASED = """<html><head><base href="/docs/v2/"></head>
<body><main><p><a href="intro">Intro</a> <a href="/top">Top</a>
<img src="logo.png" alt="logo"></p></main></body></html>"""


def test_links_resolve_against_base_href() -> None:
    sel = Selector(_BASED, url="https://site.example/page")
    assert sel.base_url == "https://site.example/docs/v2/"
    assert sel.links() == ["https://site.example/docs/v2/intro", "https://site.example/top"]
    # A nested selector still sees the document's <base>.
    assert sel.css("main")[0].links()[0] == "https://site.example/docs/v2/intro"


def test_markdown_resolves_against_base_href() -> None:
    md = to_markdown(_BASED, base_url="https://site.example/page")
    assert "[Intro](https://site.example/docs/v2/intro)" in md
    assert "(https://site.example/docs/v2/logo.png)" in md


@pytest.mark.parametrize(
    "head", ["", '<base target="_blank">', '<base href="javascript:alert(1)">', '<base href="  ">']
)
def test_without_a_usable_base_links_resolve_against_the_page(head: str) -> None:
    html = f"<html><head>{head}</head><body><a href='intro'>x</a></body></html>"
    assert Selector(html, url="https://site.example/a/page").links() == ["https://site.example/a/intro"]


def test_response_follow_uses_base_href_for_html_only() -> None:
    from otakrawl.core import Request, Response

    def response(body: str, ctype: str) -> Response:
        url = "https://site.example/a/page"
        return Response(url, 200, {"Content-Type": ctype}, body.encode(), Request(url))

    html = response(_BASED, "text/html")
    assert html.follow("intro").url == "https://site.example/docs/v2/intro"
    assert html.follow("https://other.example/x").url == "https://other.example/x"
    api = response('{"next": "intro"}', "application/json")
    assert api.follow("intro").url == "https://site.example/a/intro"


# --- malformed links ------------------------------------------------------------------------

_BAD = "http://[oops/"  # urljoin / urlsplit raise ValueError("Invalid IPv6 URL")


def test_links_skip_a_malformed_href() -> None:
    html = f'<a href="{_BAD}">bad</a><a href="/ok">ok</a>'
    assert Selector(html, url="https://site.example/").links() == ["https://site.example/ok"]


def test_markdown_renders_a_malformed_link_as_plain_text() -> None:
    html = f'<main><p><a href="{_BAD}">bad</a> <img src="{_BAD}" alt="pic"> <a href="/ok">ok</a></p></main>'
    md = to_markdown(html, "https://site.example/")
    assert "bad pic [ok](https://site.example/ok)" in md and "oops" not in md


def test_a_malformed_base_href_is_ignored() -> None:
    html = f"<html><head><base href='{_BAD}'></head><body><a href='intro'>x</a></body></html>"
    sel = Selector(html, url="https://site.example/a/page")
    assert sel.links() == ["https://site.example/a/intro"]
    assert "(https://site.example/a/intro)" in to_markdown(html, "https://site.example/a/page")


# --- adaptive store writes ------------------------------------------------------------------


def test_store_serializes_on_the_loop_while_saves_continue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker thread only writes text: it never reads the dict the loop is changing."""
    path = tmp_path / "store.json"
    store = AdaptiveStore(path)
    dumped_in: list[threading.Thread] = []
    real_dumps = json.dumps

    def spy(*args: object, **kwargs: object) -> str:
        dumped_in.append(threading.current_thread())
        return real_dumps(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(json, "dumps", spy)

    async def crawl() -> None:
        async def engine(n: int) -> None:  # several engines sharing the store, as lookup() runs them
            for i in range(20):
                store.save(f"s{n}.example", f".a{i}", {"tag": "p", "n": i})
                await store.aflush()

        await asyncio.gather(*(engine(n) for n in range(4)))
        await flush_dirty_stores()

    asyncio.run(crawl())
    assert dumped_in and all(t is threading.main_thread() for t in dumped_in)
    saved = json.loads(path.read_text("utf-8"))
    assert all(len(saved[f"s{n}.example"]) == 20 for n in range(4))
    assert list(tmp_path.iterdir()) == [path]  # no temp files left behind


def test_an_older_snapshot_never_replaces_a_newer_one(tmp_path: Path) -> None:
    store = AdaptiveStore(tmp_path / "store.json")
    store._write(2, '{"new": {}}')
    store._write(1, '{"old": {}}')  # a slower writer finishing last
    assert json.loads((tmp_path / "store.json").read_text("utf-8")) == {"new": {}}
