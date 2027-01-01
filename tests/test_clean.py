# -*- coding: utf-8 -*-
"""清洗规则、配置合并、编码/压缩解码。全部离线。"""
import gzip
import zlib

import pytest

import novel_scraper as ns


@pytest.mark.parametrize("line", [
    "请记住本站域名",
    "最新网址www.x.com",
    "www.abc.com",
    "(本章完)",
    "-----",
    "𝔹 𝑸 𝐆.𝐢n f 𝐎",
    "amoxs.com",
    "https://x.com/a",
])
def test_cleaner_flags_ad_lines(line):
    assert ns.Cleaner(ns.DEFAULT_DROP_LINES).is_ad(line) is True


@pytest.mark.parametrize("line", [
    "张羽说：这一章到此为止。",
    "第12章 面试",
    "他说完就走了",
])
def test_cleaner_keeps_story_lines(line):
    assert ns.Cleaner(ns.DEFAULT_DROP_LINES).is_ad(line) is False


def test_cleaner_drops_repeated_title():
    c = ns.Cleaner(ns.DEFAULT_DROP_LINES)
    text = "第1章 面试\n正文第一行\n正文第二行"
    assert c(text, "第1章 面试") == "正文第一行\n正文第二行"


def test_cleaner_collapses_blank_lines():
    c = ns.Cleaner(ns.DEFAULT_DROP_LINES)
    assert c("甲\n\n\n\n乙") == "甲\n\n乙"


def test_cleaner_normalizes_wide_spaces():
    c = ns.Cleaner(ns.DEFAULT_DROP_LINES)
    assert c("甲\u3000乙\n\u00a0丙") == "甲 乙\n丙"


def test_deep_merge_overrides_dict_fields():
    merged = ns.deep_merge({"a": {"x": 1, "y": 2}, "b": 1}, {"a": {"y": 9}, "b": None})
    assert merged == {"a": {"x": 1, "y": 9}, "b": 1}


def test_deep_merge_replaces_lists():
    """deep_merge 对列表是覆盖；站点 drop_lines 的「追加」由 Context.cleaner 负责。"""
    assert ns.deep_merge({"d": ["A", "B"]}, {"d": ["C"]}) == {"d": ["C"]}


def test_context_cleaner_appends_site_patterns(tmp_path):
    cfg = {
        "clean": {"drop_lines": ["基础广告行"]},
        "sites": {"s": {"name": "S", "priority": 1, "clean": {"drop_lines": ["站点广告行"]}}},
    }
    ctx = ns.Context(cfg, tmp_path, ns.Logger(quiet=True))
    cleaner = ctx.cleaner("s")
    assert cleaner.is_ad("基础广告行") is True
    assert cleaner.is_ad("站点广告行") is True
    assert cleaner.is_ad("正常正文") is False


@pytest.mark.parametrize("data,expected", [
    ("中文".encode("utf-8"), "中文"),
    ("中文".encode("gb18030"), "中文"),
    (b"\xef\xbb\xbf" + "中文".encode("utf-8"), "中文"),
])
def test_decode_text_handles_common_encodings(data, expected):
    assert ns.decode_text(data) == expected


def test_decode_text_honors_meta_charset():
    data = b'<meta charset="gb18030">' + "中文".encode("gb18030")
    assert "中文" in ns.decode_text(data)


def test_decode_text_never_raises_on_garbage():
    assert isinstance(ns.decode_text(b"\xff\xfe\xff\xfe", ("gb18030",)), str)


def _deflate(data: bytes, wbits: int) -> bytes:
    obj = zlib.compressobj(9, zlib.DEFLATED, wbits)
    return obj.compress(data) + obj.flush()


@pytest.mark.parametrize("encoding,payload", [
    ("gzip", gzip.compress(b"hi")),
    ("gzip", _deflate(b"hi", 31)),
    ("deflate", _deflate(b"hi", 15)),
    ("deflate", _deflate(b"hi", -15)),
])
def test_decode_body_unpacks_supported_encodings(encoding, payload):
    assert ns._decode_body(payload, encoding) == b"hi"


def test_decode_body_passes_through_without_encoding():
    assert ns._decode_body(b"hi", "") == b"hi"


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "br"])
def test_decode_body_falls_back_on_corrupt_payload(encoding):
    """声明了压缩但数据坏了：不炸，原样返回，由上层按空内容处理。"""
    assert ns._decode_body(b"not gzip", encoding) == b"not gzip"


def test_decode_body_handles_truncated_gzip():
    broken = gzip.compress(b"hello world" * 20)[:20]
    assert ns._decode_body(broken, "gzip") == broken
