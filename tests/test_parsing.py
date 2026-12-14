"""HTML parsing: lxml wrapper, adaptive selectors, Markdown and structured data."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from otakrawl.parsing import AdaptiveStore, Selector, parse_html, structured_data, to_markdown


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
