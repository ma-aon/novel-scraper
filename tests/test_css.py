# -*- coding: utf-8 -*-
"""HTML 解析与迷你 CSS 选择器：全部离线，用自造 HTML。"""
import pytest

import novel_scraper as ns

HTML = """<html><body>
<div id="main"><ul class="list">
 <li><a href="/b/1.html" class="t">一</a></li>
 <li><a href="/b/2.html" class="t">二</a></li>
 <li><a href="3.html" data-id="x">三</a></li>
</ul></div>
<dl id="newlist"><dd><a href="/n/1.html">n1</a></dd><dd><a href="/n/2.html">n2</a></dd></dl>
<p class="para">甲</p><p class="para">乙</p><p>丙</p>
<article class="font_max"><h1 class="readTitle">T</h1><div id="booktxt">正文</div></article>
</body></html>"""


@pytest.mark.parametrize("selector,expected", [
    ("#main", 1),
    (".list", 1),
    ("a", 5),
    ("ul a", 3),
    ("ul > li", 3),
    ("li + li", 2),
    ("a.t", 2),
    ("[data-id]", 1),
    ("[href^=/b]", 2),
    ("[href*=b/]", 2),
    ("dd > a", 2),
    ("p, div#main", 4),
])
def test_select_nodes_basic_selectors(selector, expected):
    assert len(ns.select_nodes(HTML, selector)) == expected


@pytest.mark.parametrize("selector,expected", [
    ("li:first-child", 1),
    ("li:last-child", 1),
    ("li:nth-child(2)", 1),
    ("a:contains(二)", 1),
    ("li:not(.t)", 3),
])
def test_select_nodes_pseudo_classes(selector, expected):
    assert len(ns.select_nodes(HTML, selector)) == expected


def test_css_text_returns_inner_text():
    assert ns.css_text(HTML, "p.para") == "甲"


def test_css_attr_reads_attribute():
    assert ns.css_attr(HTML, "a", "href") == "/b/1.html"


def test_css_links_keeps_relative_urls():
    assert ns.css_links(HTML, "dd > a") == [("/n/1.html", "n1"), ("/n/2.html", "n2")]


def test_css_inner_html_and_all():
    assert ns.css_inner_html(HTML, "#booktxt") == "正文"
    assert ns.css_all_inner_html(HTML, "p.para") == ["甲", "乙"]


@pytest.mark.parametrize("markup,selector", [
    ("<ul><li>a<li>b</ul>", "li"),
    ("<dl><dd>c<dd>d</dl>", "dd"),
    ("<p>e<p>f", "p"),
])
def test_parse_html_closes_unclosed_tags(markup, selector):
    assert len(ns.select_nodes(markup, selector)) == 2


def test_html_to_text_converts_breaks():
    assert ns.html_to_text("a<br>b") == "a\nb"


def test_html_to_text_converts_paragraphs():
    assert ns.html_to_text("<p>x</p><p>y</p>") == "x\ny\n"


def test_html_to_text_unescapes_nbsp():
    """html_to_text 只做 unescape（留下 U+00A0），转空格由 Cleaner 负责。"""
    assert ns.html_to_text("a&nbsp;b") == "a\xa0b"


def test_html_to_text_drops_script_and_style():
    assert ns.html_to_text("x<script>var a=1;</script>y<style>.a{}</style>z") == "xyz"


def test_fixture_toc_nested_links(fixture_html):
    markup = fixture_html("toc_nested.html")
    assert ns.css_links(markup, "dl#newlist > dd > a") == [
        ("/book/1/1.html", "第一章 测试用假文本"),
        ("/book/1/2.html", "第二章 测试用假文本"),
        ("/book/1/3.html", "第三章 测试用假文本"),
    ]


def test_fixture_content_ads_container(fixture_html):
    markup = fixture_html("content_ads.html")
    text = ns.css_text(markup, "#booktxt")
    assert "测试用的假正文第一段" in text
    assert "请记住本站域名" in text


def test_fixture_chapter_paged_next_link(fixture_html):
    markup = fixture_html("chapter_paged.html")
    assert ns.css_attr(markup, "#linkNext", "href") == "2_2.html"
