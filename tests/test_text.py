# -*- coding: utf-8 -*-
"""纯文本工具：数字转换、章节号、文件名、显示宽度、章节范围解析。"""
import pytest

import novel_scraper as ns


@pytest.mark.parametrize("text,expected", [
    ("一", 1),
    ("十", 10),
    ("十二", 12),
    ("二十三", 23),
    ("一百零五", 105),
    ("一千二百", 1200),
    ("两百", 200),
    ("两千", 2000),
])
def test_cn2int_known_values(text, expected):
    assert ns.cn2int(text) == expected


@pytest.mark.parametrize("text", ["abc", ""])
def test_cn2int_non_numeric_returns_none(text):
    assert ns.cn2int(text) is None


@pytest.mark.parametrize("text,expected", [
    ("第12章", 12),
    ("第 12 章", 12),
    ("第0012章 x", 12),
    ("第十二回", 12),
])
def test_chapter_number_extracts_arabic_and_chinese(text, expected):
    assert ns.chapter_number(text) == expected


@pytest.mark.parametrize("text", ["楔子", "序章", "番外", "12"])
def test_chapter_number_ignores_non_chapter_titles(text):
    assert ns.chapter_number(text) is None


def test_norm_digits_converts_fullwidth():
    assert ns.norm_digits("１２３") == "123"
    assert ns.norm_digits("12") == "12"


@pytest.mark.parametrize("text,expected", [
    (" a　b  c ", "abc"),
    ("x", "x"),
])
def test_strip_ws_removes_all_whitespace(text, expected):
    assert ns.strip_ws(text) == expected


@pytest.mark.parametrize("text,width", [
    ("中文ab", 6),
    ("中文", 4),
    ("ab", 2),
])
def test_display_width_counts_cjk_as_two(text, width):
    assert ns.display_width(text) == width


def test_pad_pads_to_display_width():
    padded = ns.pad("中", 4)
    assert padded == "中  "
    assert ns.display_width(padded) == 4


@pytest.mark.parametrize("raw,expected", [
    ('a/b:c*d?e"f<g>h|i', "a_b_c_d_e_f_g_h_i"),
    ("  .x.  ", "x"),
    ("", "book"),
])
def test_sanitize_filename_replaces_illegal_chars(raw, expected):
    assert ns.sanitize_filename(raw) == expected


def test_sanitize_filename_truncates_long_name():
    assert len(ns.sanitize_filename("A" * 200)) == 120


def test_sanitize_filename_keeps_normal_book_name():
    """中文书名、全角标点都是合法文件名，不该被改动。"""
    assert ns.sanitize_filename("没钱修什么仙？") == "没钱修什么仙？"


@pytest.mark.parametrize("raw", ["CON", "PRN", "AUX", "NUL", "com1", "LPT9", "con"])
def test_sanitize_filename_guards_windows_reserved_names(raw):
    assert ns.sanitize_filename(raw) != raw


@pytest.mark.parametrize("raw,expected", [("NUL.txt", "NUL_.txt"), ("con.md", "con_.md")])
def test_sanitize_filename_guards_reserved_name_with_extension(raw, expected):
    assert ns.sanitize_filename(raw) == expected


@pytest.mark.parametrize("spec,parts", [
    ("all", []),
    ("12", [(12, 12)]),
    ("1-20", [(1, 20)]),
    ("1-20,731", [(1, 20), (731, 731)]),
    ("100-", [(100, None)]),
    ("-50", [(None, 50)]),
    ("20-1", [(1, 20)]),
])
def test_chapter_spec_parse(spec, parts):
    assert ns.ChapterSpec.parse(spec).parts == parts


@pytest.mark.parametrize("spec", ["abc"])
def test_chapter_spec_parse_rejects_garbage(spec):
    with pytest.raises(ValueError):
        ns.ChapterSpec.parse(spec)


def test_chapter_spec_match_boundaries():
    spec = ns.ChapterSpec.parse("1-20,731")
    assert [spec.match(n) for n in (1, 20, 21, 731)] == [True, True, False, True]


def test_chapter_spec_match_open_ended():
    spec = ns.ChapterSpec.parse("100-")
    assert [spec.match(n) for n in (99, 100, 99999)] == [False, True, True]


def test_chapter_spec_active_only_when_limited():
    assert ns.ChapterSpec.parse("all").active() is False
    assert ns.ChapterSpec.parse("12").active() is True
