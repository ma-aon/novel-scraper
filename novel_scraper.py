#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
novel_scraper.py —— 多站点小说抓取 / 合并工具（v2，配置外置）

设计要点
  1. 站点规则全部在 sites.json 里，脚本本身不含任何站点信息；
     换书、加站、改选择器都不用动代码。
  2. 输出位置每次由 -o/--out-dir 指定（默认当前目录），目录不存在会自动创建。
     所有产物（书籍文件、目录快照、断点缓存、清单）都只写在 -o 指定的目录下。
  3. 全流程可断点续跑：抓到的章节落盘为缓存，再跑只补缺失的章。

常用用法
  python novel_scraper.py list
  python novel_scraper.py scan bqquge
  python novel_scraper.py compare
  python novel_scraper.py fetch bqquge --chapters 1-20,731
  python novel_scraper.py pack
  python novel_scraper.py merge -o D:/小说/某本书
  python novel_scraper.py run   -o D:/小说/某本书 --formats txt,md
  python novel_scraper.py run   -o ./out --title "书名" --author "作者" --chapters 1-120

退出码：0 成功，1 抓取/配置错误，2 参数错误。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import quote_plus, urlencode, urljoin, urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = "sites.json"

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


# ══════════════════════════════════════════════════════════════════
# 一、基础工具：数字与章节号
# ══════════════════════════════════════════════════════════════════

_FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_CN_DIGITS = {
    "零": 0, "〇": 0, "○": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_CN_CLASS = "零〇○一二两三四五六七八九十百千万"
_DIGIT_CLASS = "0-9０-９"


def norm_digits(s: str) -> str:
    """全角数字 → 半角数字。"""
    return s.translate(_FW_DIGITS)


def cn2int(s: str) -> Optional[int]:
    """中文数字 → 整数。支持 十二 / 一百零八 / 一千二百三十四 / 一万零三。"""
    if not s:
        return None
    total = section = num = 0
    for ch in s:
        if ch in _CN_DIGITS:
            num = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if unit == 10000:
                total = (total + section + num) * unit
                section = num = 0
            else:
                section += (num or 1) * unit
                num = 0
        else:
            return None
    return total + section + num


def chapter_number(text: str, words: str = "章回") -> Optional[int]:
    """从标题里取章节号，阿拉伯数字与中文数字都认；取不到返回 None。"""
    if not text:
        return None
    rx = re.compile(rf"第\s*([{_DIGIT_CLASS}]+|[{_CN_CLASS}]+)\s*[{words}]")
    m = rx.search(text)
    if not m:
        return None
    token = norm_digits(m.group(1))
    if token.isdigit():
        return int(token)
    return cn2int(token)


@dataclass
class ChapterSpec:
    """--chapters 的解析结果：'all' / '1-20,731' / '100-' / '-50'。"""

    parts: List[Tuple[Optional[int], Optional[int]]] = field(default_factory=list)

    @classmethod
    def parse(cls, spec: str) -> "ChapterSpec":
        spec = (spec or "all").strip()
        if spec == "" or spec.lower() == "all":
            return cls([])
        parts: List[Tuple[Optional[int], Optional[int]]] = []
        for chunk in spec.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                if "-" in chunk:
                    lo_s, hi_s = chunk.split("-", 1)
                    lo = int(norm_digits(lo_s)) if lo_s.strip() else None
                    hi = int(norm_digits(hi_s)) if hi_s.strip() else None
                    if lo is not None and hi is not None and lo > hi:
                        lo, hi = hi, lo
                    parts.append((lo, hi))
                else:
                    n = int(norm_digits(chunk))
                    parts.append((n, n))
            except ValueError as e:
                raise ValueError(
                    f"章节范围写错了：{chunk!r}（应形如 all / 12 / 1-20 / 1-20,735 / 100- ）"
                ) from e
        if not parts:
            raise ValueError(f"章节范围无法解析：{spec!r}")
        return cls(parts)

    def active(self) -> bool:
        return bool(self.parts)

    def match(self, num: int) -> bool:
        if not self.parts:
            return True
        return any(
            (lo is None or num >= lo) and (hi is None or num <= hi)
            for lo, hi in self.parts
        )

    def label(self) -> str:
        if not self.parts:
            return "全部"
        return ",".join(
            f"{lo if lo is not None else ''}-{hi if hi is not None else ''}"
            if lo != hi else str(lo)
            for lo, hi in self.parts
        )


# ══════════════════════════════════════════════════════════════════
# 二、文本与排版工具
# ══════════════════════════════════════════════════════════════════

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"), None)


def strip_ws(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def display_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in (s or ""))


def pad(s: str, width: int) -> str:
    return s + " " * max(0, width - display_width(s))


def print_table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    all_rows = [list(map(str, header))] + [list(map(str, r)) for r in rows]
    widths = [
        max(display_width(r[i]) for r in all_rows) for i in range(len(header))
    ]
    line = lambda r: "  ".join(pad(str(r[i]), widths[i]) for i in range(len(header)))  # noqa: E731
    print(line(header))
    print("  ".join("-" * w for w in widths))
    for r in all_rows[1:]:
        print(line(r))


_ILLEGAL_FILENAME = re.compile(r'[\\/:*?"<>|\r\n\t]')

# Windows 设备保留名：即使带扩展名（NUL.txt）也不能当文件名
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL"}
_WIN_RESERVED |= {"COM%d" % i for i in range(1, 10)}
_WIN_RESERVED |= {"LPT%d" % i for i in range(1, 10)}


def sanitize_filename(name: str, fallback: str = "book") -> str:
    name = _ILLEGAL_FILENAME.sub("_", (name or "").strip())
    name = re.sub(r"\s+", " ", name).strip(" ._")
    name = name[:120] or fallback
    stem, dot, ext = name.partition(".")
    if stem.upper() in _WIN_RESERVED:
        name = stem + "_" + dot + ext
    return name


def html_to_text(raw: str) -> str:
    """HTML 片段 → 纯文本。"""
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", raw, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</(p|div|h[1-6]|li|tr)>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = unescape(s)
    return s


DEFAULT_DROP_LINES = [
    # 站点水印 / 引流
    r"请记住(本书|本站|我们|「).*",
    r".*(最新章节|最新网址|最新地址|备用网址|备用地址|永久网址|永久地址|发布页|收藏本站|加入书签|手机阅读|手机用户).*",
    r".*(一秒记住|天才一秒|一秒记住本站|章节错误|点此举报|求收藏|求推荐|求月票|求订阅).*",
    r".*(更新不易|记住更新地址|不迷路|必应搜索|百度搜索).*",
    r".*(更多精彩小说|请访问|请分享|免费阅读|无错章节|最新无错|完整章节).*",
    r".*(看书网|藏书多|小说网|速读谷|得奇|笔趣阁|催更).*",
    r".*(本章未完|本章完|全文完|未完待续).*",
    r"^本?[章节]{0,2}来源[于自].{0,12}$",
    # 纯域名 / 纯分隔线 / 页码
    r"^[a-zA-Z0-9\-]+(\.[a-zA-Z0-9\-]+)+(/\S*)?$",
    r"^.{0,3}www\..*$",
    r"^[\s\-—=＝*※#~·<>《》]{3,}$",
    r"^第?\s*页$",
]

# 域名特征（含全角点、混淆字符、各国后缀），用于识别「带网址的短行＝广告」
DOMAIN_RE = re.compile(
    r"(?:https?://|www[.．]|[a-z0-9?．\-]{2,}\s*[.．]\s*"
    r"(?:com|org|net|co|cc|cn|info|vip|la|xyz|top|me|tv|org\.cn)\b)",
    re.I,
)
# 判定前先去掉这些装饰字符，避免「w」w」w」.」d」e」q」x」s」.」o」r」g 之类绕过
_PROBE_STRIP = str.maketrans("", "", "「」『』“”\"'*·•．　 \t")

# 混淆域名兜底：形如 "????????????.??????"、"101???.???" 这类已被打码成问号的地址
LOOSE_DOMAIN_RE = re.compile(r"[\w?\-]{2,}\s*[.．]\s*[\w?\-]{2,}")
# 短行里出现这些词 + 疑似域名，基本可以断定是广告
AD_KEYWORDS = (
    "请记住", "记住", "域名", "网址", "网站", "本站", "小说站", "观看", "最快",
    "无错", "解书荒", "必应", "百度搜索", "章节更新", "最新地址", "本章节", "来源于",
)


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


# 「(第1/2页)」「(1/2)」这类分页标记：抓下来会粘在标题行上，先摘掉
PAGE_MARKER_RE = re.compile(
    r"[（(]\s*第?\s*\d+\s*/\s*\d+\s*页?\s*[)）]"
)
_TITLE_NOISE = re.compile(r"[\s.·:：,，.。!！?？、\-—_()（）\[\]【】\"'“”‘’~～]+")


def norm_title(text: str) -> str:
    """标题归一化：去掉空白、标点、分页标记，用于判断「这行是不是重复标题」。"""
    return _TITLE_NOISE.sub("", PAGE_MARKER_RE.sub("", text or ""))


class Cleaner:
    """按配置剔除广告行、噪声行，并归一化空白。

    判定一条广告行满足任一条件：
      1. 整行命中 drop_lines 里的任一正则；
      2. 行内出现域名特征，且整行长度不超过 max_ad_len（正文里不会正常出现网址，
         而广告行几乎都短，靠这两条兜住「混淆域名 + 引流话术」的各种变体）。
    """

    def __init__(self, patterns: Iterable[str], collapse_blank: int = 2,
                 max_ad_len: int = 200, short_ad_len: int = 80,
                 ad_keywords: Iterable[str] = AD_KEYWORDS,
                 drop_domain_lines: bool = True):
        self.rx = [re.compile(p) for p in patterns]
        self.collapse_blank = max(1, collapse_blank)
        self.max_ad_len = max(0, int(max_ad_len))
        self.short_ad_len = max(0, int(short_ad_len))
        self.ad_keywords = tuple(ad_keywords or ())
        self.drop_domain_lines = drop_domain_lines

    def is_ad(self, line: str) -> bool:
        if any(rx.fullmatch(line) for rx in self.rx):
            return True
        # 广告常把字母换成数学字母/带圈字母（𝔹 𝑸 𝐆.𝐈n f 𝐎），NFKC 归一后再判
        probe = unicodedata.normalize("NFKC", line).translate(_PROBE_STRIP)
        if any(rx.fullmatch(probe) for rx in self.rx):
            return True
        # 短、无中文、含点号的纯拉丁行：基本就是网址水印
        if len(probe) <= 40 and "." in probe and not _CJK_RE.search(probe) \
                and re.search(r"[A-Za-z]{1,}", probe) and not re.search(r"\d{4}", probe):
            return True
        if self.drop_domain_lines and len(line) <= self.max_ad_len:
            if DOMAIN_RE.search(probe):
                return True
        # 短行 + 广告词 + 疑似域名（含被混淆成问号的）→ 广告
        if len(line) <= self.short_ad_len and any(k in line for k in self.ad_keywords):
            if LOOSE_DOMAIN_RE.search(probe):
                return True
        return False

    def __call__(self, text: str, title: str = "") -> str:
        t = (text or "").translate(_ZERO_WIDTH)
        t = PAGE_MARKER_RE.sub("", t)
        t = t.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").replace("\u3000", " ")
        lines: List[str] = []
        for line in t.split("\n"):
            s = line.strip()
            if not s:
                lines.append("")
                continue
            if self.is_ad(s):
                continue
            lines.append(s)
        t = "\n".join(lines)
        # 去掉开头空行后再判断「正文首行是不是重复的标题」
        t = t.lstrip("\n")
        if title:
            head, _, rest = t.partition("\n")
            nh, nt = norm_title(head), norm_title(title)
            if nh and nt and (nh == nt or nh.startswith(nt) or nt.startswith(nh)):
                t = rest.lstrip("\n")
        t = re.sub(r"\n{2,}", "\n" * self.collapse_blank, t)
        t = re.sub(r"[ \t]+\n", "\n", t)
        return t.strip()


# ══════════════════════════════════════════════════════════════════
# 二之二、迷你 CSS 选择器（纯标准库，够抓取用）
# ══════════════════════════════════════════════════════════════════
# 支持：tag / * / #id / .class / [attr] / [attr=v] / [attr^=$=*==]
#       后代（空格）/ 子元素（>）/ 相邻兄弟（+）/ 逗号分组
#       :first-child / :last-child / :nth-child(n) / :nth-of-type(n)
#       :contains(text) / :not(简单选择器)

_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


class _Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: Dict[str, str], parent: Optional["_Node"] = None):
        self.tag = tag
        self.attrs = attrs
        self.children: List[Any] = []
        self.parent = parent


# HTML 现实里大量 li/dd/td/p 不闭合，按浏览器习惯自动收口
_AUTO_CLOSE: Dict[str, set] = {
    "dd": {"dd", "dt"}, "dt": {"dd", "dt"},
    "li": {"li"},
    "tr": {"tr", "td", "th"},
    "td": {"td", "th"}, "th": {"td", "th"},
    "thead": {"thead", "tbody", "tfoot", "tr", "td", "th"},
    "tbody": {"thead", "tbody", "tfoot", "tr", "td", "th"},
    "tfoot": {"thead", "tbody", "tfoot", "tr", "td", "th"},
    "p": {"p"},
    "option": {"option"},
    "h1": {"h1", "h2", "h3"}, "h2": {"h1", "h2", "h3"}, "h3": {"h1", "h2", "h3"},
}


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#document", {})
        self.stack: List[_Node] = [self.root]

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        closers = _AUTO_CLOSE.get(tag)
        if closers:
            while len(self.stack) > 1 and self.stack[-1].tag in closers:
                self.stack.pop()
        node = _Node(tag, {k.lower(): (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _Node(tag.lower(), {k.lower(): (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def parse_html(markup: str) -> _Node:
    builder = _TreeBuilder()
    try:
        builder.feed(markup or "")
        builder.close()
    except Exception:  # 脏 HTML 尽量容忍，能解析多少算多少
        pass
    return builder.root


def _iter_nodes(node: _Node):
    for child in node.children:
        if isinstance(child, _Node):
            yield child
            yield from _iter_nodes(child)


def _node_text(node: _Node) -> str:
    parts: List[str] = []
    for child in node.children:
        parts.append(child if isinstance(child, str) else _node_text(child))
    return "".join(parts)


def _serialize(node: Any) -> str:
    if isinstance(node, str):
        return node
    attrs = "".join(f' {k}="{v}"' for k, v in node.attrs.items())
    inner = "".join(_serialize(c) for c in node.children)
    if node.tag in _VOID_TAGS:
        return f"<{node.tag}{attrs}>"
    return f"<{node.tag}{attrs}>{inner}</{node.tag}>"


_COMPOUND_TOKEN = re.compile(
    r"#(?P<id>[\w\-]+)"
    r"|\.(?P<cls>[\w\-]+)"
    r"|\[\s*(?P<attr>[\w\-:]+)\s*"
    r"(?:(?P<op>[~^$*|]?=)\s*(?P<val>[^\]\"']*|\"[^\"]*\"|'[^']*'))?\s*\]"
    r"|:(?P<pseudo>[\w\-]+)(?:\((?P<arg>[^)]*)\))?"
)


def _parse_compound(token: str) -> Dict[str, Any]:
    m = re.match(r"^([a-zA-Z][\w\-]*|\*)", token)
    matched = m.group(1) if m else ""
    spec: Dict[str, Any] = {
        "tag": (matched or "*").lower(),
        "ids": [], "classes": [], "attrs": [], "pseudos": [],
    }
    for mm in _COMPOUND_TOKEN.finditer(token[len(matched):]):
        if mm.group("id"):
            spec["ids"].append(mm.group("id"))
        elif mm.group("cls"):
            spec["classes"].append(mm.group("cls"))
        elif mm.group("attr"):
            val = mm.group("val")
            if val and val[:1] in "\"'":
                val = val[1:-1]
            spec["attrs"].append((mm.group("attr").lower(), mm.group("op"), val))
        elif mm.group("pseudo"):
            arg = (mm.group("arg") or "").strip()
            if arg[:1] in "\"'":
                arg = arg[1:-1]
            spec["pseudos"].append((mm.group("pseudo").lower(), arg))
    return spec


def parse_selector(selector: str) -> List[List[Tuple[str, Dict[str, Any]]]]:
    """把选择器解析成若干组 [(组合符, 复合选择器)]，从前往后。"""
    groups: List[List[Tuple[str, Dict[str, Any]]]] = []
    for part in (selector or "").split(","):
        part = part.strip()
        if not part:
            continue
        steps: List[Tuple[str, Dict[str, Any]]] = []
        comb = " "
        for token in re.findall(r">|\+|[^\s>+]+", part):
            if token in (">", "+"):
                comb = token
                continue
            steps.append((comb, _parse_compound(token)))
            comb = " "
        if steps:
            groups.append(steps)
    return groups


def _siblings(node: _Node) -> List[_Node]:
    if node.parent is None:
        return [node]
    return [c for c in node.parent.children if isinstance(c, _Node)]


def _match_node(node: _Node, spec: Dict[str, Any]) -> bool:
    if spec["tag"] not in ("*", node.tag):
        return False
    for want in spec["ids"]:
        if node.attrs.get("id") != want:
            return False
    if spec["classes"]:
        classes = node.attrs.get("class", "").split()
        for want in spec["classes"]:
            if want not in classes:
                return False
    for key, op, val in spec["attrs"]:
        if key not in node.attrs:
            return False
        if op is None or val is None:
            continue
        actual = node.attrs.get(key, "")
        if op == "=" and actual != val:
            return False
        if op == "^=" and not actual.startswith(val):
            return False
        if op == "$=" and not actual.endswith(val):
            return False
        if op == "*=" and val not in actual:
            return False
        if op == "~=" and val not in actual.split():
            return False
    for name, arg in spec["pseudos"]:
        if name == "first-child":
            if _siblings(node)[0] is not node:
                return False
        elif name == "last-child":
            if _siblings(node)[-1] is not node:
                return False
        elif name in ("nth-child", "nth-of-type"):
            pool = _siblings(node) if name == "nth-child" else \
                [c for c in _siblings(node) if c.tag == node.tag]
            try:
                idx = int(arg)
            except ValueError:
                return False
            if not (1 <= idx <= len(pool) and pool[idx - 1] is node):
                return False
        elif name == "contains":
            if arg and arg not in _node_text(node):
                return False
        elif name == "not":
            for steps in parse_selector(arg):
                if len(steps) == 1 and _match_node(node, steps[0][1]):
                    return False
        else:
            return False  # 不认识的伪类：保守判为不匹配，避免抓错
    return True


def select_nodes(markup: str, selector: str) -> List[_Node]:
    groups = parse_selector(selector)
    if not groups:
        return []
    root = parse_html(markup)
    results: List[_Node] = []
    seen = set()
    for steps in groups:
        # 从右往左回溯验证：最右侧命中的那个节点才是结果，回溯只用于确认祖先链
        def walk(node: _Node, idx: int, target: _Node) -> None:
            if not _match_node(node, steps[idx][1]):
                return
            if idx == 0:
                if id(target) not in seen:
                    seen.add(id(target))
                    results.append(target)
                return
            comb = steps[idx][0]
            if comb == ">":
                if node.parent is not None:
                    walk(node.parent, idx - 1, target)
            elif comb == "+":
                pool = _siblings(node)
                pos = pool.index(node)
                if pos > 0:
                    walk(pool[pos - 1], idx - 1, target)
            else:
                parent = node.parent
                while parent is not None and parent.tag != "#document":
                    walk(parent, idx - 1, target)
                    parent = parent.parent
        for node in _iter_nodes(root):
            walk(node, len(steps) - 1, node)
    return results


def css_inner_html(markup: str, selector: str) -> Optional[str]:
    nodes = select_nodes(markup, selector)
    if not nodes:
        return None
    return "".join(_serialize(c) for c in nodes[0].children)


def css_all_inner_html(markup: str, selector: str) -> List[str]:
    return ["".join(_serialize(c) for c in n.children) for n in select_nodes(markup, selector)]


def css_text(markup: str, selector: str) -> str:
    nodes = select_nodes(markup, selector)
    return re.sub(r"\s+", " ", _node_text(nodes[0])).strip() if nodes else ""


def css_attr(markup: str, selector: str, attr: str = "href") -> str:
    nodes = select_nodes(markup, selector)
    return (nodes[0].attrs.get(attr, "") if nodes else "").strip()


def css_links(markup: str, selector: str) -> List[Tuple[str, str]]:
    """选中条目后，取条目内第一个 <a> 的 (href, 文本)。"""
    pairs: List[Tuple[str, str]] = []
    for node in select_nodes(markup, selector):
        anchor = node if node.tag == "a" else next(
            (x for x in _iter_nodes(node) if x.tag == "a"), None)
        if anchor is None:
            continue
        href = anchor.attrs.get("href", "").strip()
        if href:
            pairs.append((href, re.sub(r"\s+", " ", _node_text(anchor)).strip()))
    return pairs


# ══════════════════════════════════════════════════════════════════
# 三、配置
# ══════════════════════════════════════════════════════════════════

BASE_CONFIG: Dict[str, Any] = {
    "book": {"title": "", "author": ""},
    "output": {
        "formats": ["txt"],
        "encoding": "utf-8-sig",
        "txt_header": True,
        "author_in_filename": True,
    },
    "http": {
        "user_agent": DEFAULT_UA,
        "timeout": 20,
        "retries": 3,
        "backoff": 1.8,
        "delay": 0.4,
        "workers": 4,
    },
    "parse": {
        "min_chapter_chars": 200,
        "chapter_words": "章回",
        "encoding_fallbacks": ["utf-8", "gb18030", "big5"],
        "collapse_blank": 2,
    },
    "clean": {"drop_lines": DEFAULT_DROP_LINES},
    "sites": {},
}


def deep_merge(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        out = dict(base)
        for k, v in override.items():
            out[k] = deep_merge(base.get(k), v) if k in base else v
        return out
    return override if override is not None else base


class ConfigError(Exception):
    pass


def load_config(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"配置文件不存在：{path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"配置文件不是合法 JSON：{path}（{e}）") from e
    if not isinstance(raw, dict):
        raise ConfigError("配置文件顶层必须是对象")
    cfg = deep_merge(BASE_CONFIG, raw)
    if not cfg.get("sites"):
        raise ConfigError(f"配置里没有任何站点：{path}")
    return cfg


# ══════════════════════════════════════════════════════════════════
# 四、日志
# ══════════════════════════════════════════════════════════════════

class Logger:
    def __init__(self, quiet: bool = False, verbose: bool = False):
        self.quiet = quiet
        self.verbose = verbose
        self._lock = threading.Lock()

    def info(self, msg: str = "") -> None:
        if not self.quiet:
            with self._lock:
                print(msg, flush=True)

    def detail(self, msg: str) -> None:
        if self.verbose and not self.quiet:
            with self._lock:
                print(msg, flush=True)

    def warn(self, msg: str) -> None:
        with self._lock:
            print(f"[警告] {msg}", file=sys.stderr, flush=True)

    def progress(self, done: int, total: int, prefix: str = "") -> None:
        if self.quiet or total <= 0:
            return
        if total < 20:  # 小批量只报最终结果，避免刷屏
            if done != total:
                return
        else:
            step = max(1, total // 10)
            if done % step and done != total:
                return
        with self._lock:
            print(f"  {prefix}{done}/{total} ({done * 100 // total}%)", flush=True)


# ══════════════════════════════════════════════════════════════════
# 五、HTTP
# ══════════════════════════════════════════════════════════════════

class ScrapeError(Exception):
    pass


class RateLimiter:
    """全局限速：无论多少线程，相邻请求至少间隔 delay 秒。"""

    def __init__(self, delay: float):
        self.delay = max(0.0, float(delay or 0))
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        if self.delay <= 0:
            return
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + self.delay
            sleep = slot - now
        if sleep > 0:
            time.sleep(sleep)


class HttpClient:
    RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504,
                    520, 521, 522, 523, 524, 525, 526, 527}  # 后一排是 Cloudflare 系

    def __init__(self, cfg: Dict[str, Any], limiter: RateLimiter, log: Logger):
        self.timeout = float(cfg.get("timeout", 20))
        self.retries = int(cfg.get("retries", 3))
        self.backoff = float(cfg.get("backoff", 1.8))
        self.ua = cfg.get("user_agent") or DEFAULT_UA
        self.limiter = limiter
        self.log = log
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(CookieJar())
        )

    def get(
        self,
        url: str,
        site: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        referer: Optional[str] = None,
        retries: Optional[int] = None,
    ) -> bytes:
        return self.request(url, site=site, timeout=timeout, referer=referer, retries=retries)

    def request(
        self,
        url: str,
        method: str = "GET",
        form: Optional[Dict[str, str]] = None,
        cookies: Optional[str] = None,
        site: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        referer: Optional[str] = None,
        retries: Optional[int] = None,
    ) -> bytes:
        timeout = self.timeout if timeout is None else float(timeout)
        retries = self.retries if retries is None else int(retries)
        method = (method or "GET").upper()
        payload: Optional[bytes] = None
        if method == "POST":
            payload = urlencode(form or {}).encode("utf-8")
        headers = {
            "User-Agent": self.ua,
            "Accept": "text/html,application/xhtml+xml,text/plain,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Accept-Encoding": "gzip, deflate",
        }
        if referer:
            headers["Referer"] = referer
        elif site and site.get("referer"):
            headers["Referer"] = site["referer"]
        if site and isinstance(site.get("headers"), dict):
            headers.update(site["headers"])
        cookie = cookies or (site or {}).get("cookies") or ""
        if cookie:
            headers["Cookie"] = cookie
        if payload is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        last: Optional[Exception] = None
        for attempt in range(retries + 1):
            if attempt:
                pause = min(20.0, self.backoff ** attempt)
                self.log.detail(f"    重试 {attempt}/{retries}（{pause:.1f}s 后）：{url}")
                time.sleep(pause)
            self.limiter.wait()
            try:
                req = urllib.request.Request(url, data=payload, headers=headers, method=method)
                with self.opener.open(req, timeout=timeout) as resp:
                    body = resp.read()
                    enc = (resp.headers.get("Content-Encoding") or "").lower()
                return _decode_body(body, enc)
            except urllib.error.HTTPError as e:
                last = e
                try:
                    e.close()
                except Exception:
                    pass
                if e.code not in self.RETRY_STATUS:
                    raise ScrapeError(f"HTTP {e.code}：{url}") from e
                self.log.detail(f"    HTTP {e.code}，可重试：{url}")
            except ScrapeError:
                raise
            except Exception as e:  # 网络层：超时、连接重置、DNS 等
                last = e
                self.log.detail(f"    {type(e).__name__}: {e}（{url}）")
        raise ScrapeError(f"请求失败（重试 {retries} 次）：{url} —— {last}")


def _decode_body(body: bytes, encoding: str) -> bytes:
    """按 Content-Encoding 解压；数据损坏时原样返回，交由上层判空/报错。"""
    if not encoding:
        return body
    enc = encoding.lower()
    if "gzip" in enc:
        try:
            return gzip.decompress(body)
        except (OSError, EOFError, zlib.error):
            pass
        try:
            return zlib.decompress(body, zlib.MAX_WBITS | 16)
        except zlib.error:
            return body
    if "deflate" in enc:
        try:
            return zlib.decompress(body)
        except zlib.error:
            try:
                return zlib.decompress(body, -zlib.MAX_WBITS)
            except zlib.error:
                return body
    return body


def decode_text(
    data: bytes,
    fallbacks: Sequence[str] = ("utf-8", "gb18030", "big5"),
) -> str:
    """按 BOM / meta charset / 回退列表依次尝试解码。"""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    candidates: List[str] = []
    m = re.search(rb'charset\s*=\s*["\']?([\w\-]+)', data[:4096], re.I)
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    candidates.extend(fallbacks)
    tried = set()
    for enc in candidates:
        enc = (enc or "").lower().replace("gb2312", "gb18030").replace("gbk", "gb18030")
        if not enc or enc in tried:
            continue
        tried.add(enc)
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


# ══════════════════════════════════════════════════════════════════
# 六、运行上下文
# ══════════════════════════════════════════════════════════════════

@dataclass
class Chapter:
    num: int
    title: str
    text: str
    url: str = ""
    source: str = ""


@dataclass
class CatalogEntry:
    num: int
    title: str
    url: str
    page_id: str = ""


class Context:
    def __init__(self, cfg: Dict[str, Any], out_dir: Path, log: Logger,
                 workers: Optional[int] = None, delay: Optional[float] = None,
                 timeout: Optional[float] = None, retries: Optional[int] = None,
                 ua: Optional[str] = None):
        self.cfg = cfg
        self.out_dir = out_dir
        self.log = log
        http_cfg = dict(cfg.get("http") or {})
        if workers is not None:
            http_cfg["workers"] = workers
        if delay is not None:
            http_cfg["delay"] = delay
        if timeout is not None:
            http_cfg["timeout"] = timeout
        if retries is not None:
            http_cfg["retries"] = retries
        if ua:
            http_cfg["user_agent"] = ua
        self.http_cfg = http_cfg
        self.workers = max(1, int(http_cfg.get("workers", 4)))
        self.parse_cfg = cfg.get("parse") or {}
        self.min_chars = int(self.parse_cfg.get("min_chapter_chars", 200))
        self.chapter_words = self.parse_cfg.get("chapter_words") or "章回"
        self.fallbacks = tuple(self.parse_cfg.get("encoding_fallbacks") or ["utf-8", "gb18030"])
        self.http = HttpClient(http_cfg, RateLimiter(http_cfg.get("delay", 0.4)), log)

        drop = list((cfg.get("clean") or {}).get("drop_lines") or DEFAULT_DROP_LINES)
        clean_cfg = cfg.get("clean") or {}
        self.cleaner_default = Cleaner(
            drop,
            int(self.parse_cfg.get("collapse_blank", 2)),
            max_ad_len=int(clean_cfg.get("max_ad_len", 200)),
            short_ad_len=int(clean_cfg.get("short_ad_len", 80)),
            ad_keywords=clean_cfg.get("ad_keywords") or AD_KEYWORDS,
        )
        self._cleaners: Dict[str, Cleaner] = {}

        self.cache_dir = out_dir / "cache"
        self.catalog_dir = out_dir / "catalog"

    # ── 站点 ──────────────────────────────────────────────
    def sites(self) -> Dict[str, Dict[str, Any]]:
        return {k: v for k, v in (self.cfg.get("sites") or {}).items() if isinstance(v, dict)}

    def site(self, key: str) -> Dict[str, Any]:
        sites = self.sites()
        if key not in sites:
            raise ConfigError(f"配置里没有站点 {key!r}，可用：{', '.join(sites) or '（空）'}")
        return sites[key]

    def enabled_sites(self) -> List[str]:
        return [k for k, v in self.sites().items() if v.get("enabled", True)]

    def priority(self, key: str) -> int:
        return int(self.site(key).get("priority", 0) or 0)

    def site_name(self, key: str) -> str:
        return self.site(key).get("name") or key

    def cleaner(self, key: str) -> Cleaner:
        if key not in self._cleaners:
            extra = ((self.site(key).get("clean") or {}).get("drop_lines")) or []
            clean_cfg = self.cfg.get("clean") or {}
            base = list(clean_cfg.get("drop_lines") or [])
            self._cleaners[key] = Cleaner(
                base + list(extra),
                int(self.parse_cfg.get("collapse_blank", 2)),
                max_ad_len=int(clean_cfg.get("max_ad_len", 200)),
                short_ad_len=int(clean_cfg.get("short_ad_len", 80)),
                ad_keywords=clean_cfg.get("ad_keywords") or AD_KEYWORDS,
            )
        return self._cleaners[key]

    # ── 路径 ──────────────────────────────────────────────
    def _sub(self, sub: Path) -> Path:
        sub.mkdir(parents=True, exist_ok=True)
        return sub

    def cache_path(self, name: str) -> Path:
        return self._sub(self.cache_dir) / name

    def catalog_path(self, key: str) -> Path:
        return self._sub(self.catalog_dir) / f"{key}.catalog.json"

    def output_path(self, name: str) -> Path:
        return self._sub(self.out_dir) / name


# ══════════════════════════════════════════════════════════════════
# 七、章节缓存
# ══════════════════════════════════════════════════════════════════

def load_chapters(path: Path) -> Dict[int, Chapter]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    items = raw.get("chapters") if isinstance(raw, dict) else raw
    out: Dict[int, Chapter] = {}
    for item in items or []:
        try:
            ch = Chapter(
                num=int(item["num"]),
                title=str(item.get("title") or f"第{item['num']}章"),
                text=str(item.get("text") or ""),
                url=str(item.get("url") or ""),
                source=str(item.get("source") or ""),
            )
        except (KeyError, TypeError, ValueError):
            continue
        existing = out.get(ch.num)
        if existing is None or len(ch.text) > len(existing.text):
            out[ch.num] = ch
    return out


def save_chapters(path: Path, chapters: Dict[int, Chapter], site_key: str = "") -> None:
    payload = {
        "site": site_key,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(chapters),
        "chapters": [asdict(chapters[n]) for n in sorted(chapters)],
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


# ══════════════════════════════════════════════════════════════════
# 八、目录扫描
# ══════════════════════════════════════════════════════════════════

def _group(m: re.Match, key: str, index: int) -> str:
    gd = m.groupdict()
    if key in gd and gd[key]:
        return gd[key]
    if m.re.groups >= index:
        try:
            return m.group(index) or ""
        except IndexError:
            return ""
    return ""


def scan_catalog(ctx: Context, key: str) -> List[CatalogEntry]:
    site = ctx.site(key)
    cat = site.get("catalog") or {}
    mode = (cat.get("mode") or "links").lower()
    words = ctx.chapter_words

    if mode == "links":
        url = resolve_catalog_url(ctx, key)
        raw_links = collect_catalog_links(ctx, key, url)

        entries: List[CatalogEntry] = []
        seen: Dict[int, CatalogEntry] = {}
        for href, title, page_id in raw_links:
            href = (href or "").strip()
            if not href or href.startswith(("javascript:", "#", "mailto:")):
                continue
            title = (title or "").strip()
            num = chapter_number(title, words)
            if num is None:
                continue
            if num in seen:  # 同章重复链接：保留先出现的
                continue
            entry = CatalogEntry(
                num=num,
                title=title or f"第{num}章",
                url=urljoin(url, href),
                page_id=page_id,
            )
            seen[num] = entry
            entries.append(entry)
        entries.sort(key=lambda e: e.num)
        if not entries:
            raise ScrapeError(f"{key} 目录未解析到任何章节（选择器可能已失效）")
        return entries

    if mode == "enumerate":
        tmpl = cat.get("url")
        if not tmpl or "{id}" not in tmpl:
            raise ConfigError(f"站点 {key} 的 catalog.url 需包含 {{id}} 占位符")
        max_id = int(cat.get("max_id") or 0)
        if max_id <= 0:
            raise ConfigError(f"站点 {key} 的 catalog.max_id 未配置")
        title_re = cat.get("title_re") or r"<title>(.*?)</title>"
        trx = re.compile(title_re, re.S | re.I)

        def one(i: int) -> Optional[CatalogEntry]:
            page_url = tmpl.format(id=i)
            try:
                html = decode_text(ctx.http.get(page_url, site=site), ctx.fallbacks)
            except ScrapeError as e:
                ctx.log.detail(f"    id={i} 失败：{e}")
                return None
            m = trx.search(html)
            if not m:
                return None
            title = re.sub(r"\s*[-_|]\s*.*$", "", m.group(1).strip())
            num = chapter_number(title, words)
            if num is None:
                return None
            return CatalogEntry(num=num, title=title, url=page_url, page_id=str(i))

        found: Dict[int, CatalogEntry] = {}
        done = 0
        with ThreadPoolExecutor(max_workers=ctx.workers) as pool:
            futures = [pool.submit(one, i) for i in range(1, max_id + 1)]
            for fut in as_completed(futures):
                done += 1
                ctx.log.progress(done, len(futures), prefix=f"{key} 枚举 ")
                entry = fut.result()
                if entry and entry.num not in found:
                    found[entry.num] = entry
        entries = sorted(found.values(), key=lambda e: e.num)
        if not entries:
            raise ScrapeError(f"{key} 枚举 1..{max_id} 未得到任何章节")
        return entries

    raise ConfigError(f"站点 {key} 的 catalog.mode 只能是 links / enumerate，当前：{mode}")


def catalog_url_from_book(ctx: Context, key: str, book_url: str) -> str:
    """由书籍详情页地址推出目录页地址（站点配了 url_template 时）。"""
    cat = (ctx.site(key) or {}).get("catalog") or {}
    tmpl = (cat.get("url_template") or "").strip()
    if not tmpl:
        return book_url
    m = re.search(cat.get("book_url_re") or r"(\d+)", book_url)
    if not m:
        raise ConfigError(f"站点 {key} 无法从 {book_url} 解析书籍 ID，请检查 catalog.book_url_re")
    return tmpl.format(id=m.group(1) if m.groups() else book_url)


def collect_catalog_links(ctx: Context, key: str, url: str) -> List[Tuple[str, str, str]]:
    """按站点目录规则抓取（自动翻页）所有章节链接，返回 [(href, title, page_id)]。"""
    site = ctx.site(key) or {}
    cat = site.get("catalog") or {}
    link_css, link_re = cat.get("link_css"), cat.get("link_re")
    if not (link_css or link_re):
        raise ConfigError(f"站点 {key} 需要配置 catalog.link_css 或 catalog.link_re")
    next_css, next_re = cat.get("next_page_css"), cat.get("next_page_re")
    max_pages = max(1, int(cat.get("max_toc_pages") or 1))
    out: List[Tuple[str, str, str]] = []
    visited = set()
    cur = url
    for page in range(max_pages):
        if cur in visited:
            break
        visited.add(cur)
        if page:
            ctx.log.detail(f"    {key} 目录第 {page + 1} 页：{cur}")
        try:
            html = decode_text(ctx.http.get(cur, site=site, referer=url if page else None),
                               ctx.fallbacks)
        except ScrapeError as e:
            if out:
                ctx.log.warn(f"{key} 目录第 {page + 1} 页失败，已抓到 {len(out)} 条链接，"
                             f"目录可能不完整：{e}")
                break
            raise
        if link_css:
            for href, title in css_links(html, link_css):
                out.append((href, title, ""))
        else:
            for m in re.compile(link_re).finditer(html):
                out.append((_group(m, "url", 1), _group(m, "title", 3), _group(m, "id", 2)))
        if not (next_css or next_re):
            break
        if next_css:
            nxt = css_attr(html, next_css, "href")
        else:
            mm = re.search(next_re, html, re.S)
            nxt = mm.group(1).strip() if mm else ""
        if not nxt or nxt.startswith(("javascript:", "#")):
            break
        nxt = urljoin(cur, nxt)
        if urlparse(nxt).netloc != urlparse(cur).netloc:
            break
        cur = nxt
    return out


def resolve_catalog_url(ctx: Context, key: str) -> str:
    """确定目录页地址：优先 catalog.url；若配了 url_template，则用 --book-url 里的书号套模板。"""
    cat = (ctx.site(key) or {}).get("catalog") or {}
    if cat.get("from_book"):
        book_url = (ctx.site(key).get("book_url") or "").strip()
        if not book_url:
            raise ConfigError(f"站点 {key} 的目录就在书籍详情页上，请用 --book-url 指定")
        return book_url
    if (cat.get("url_template") or "").strip():
        book_url = (ctx.site(key).get("book_url") or "").strip()
        if not book_url:
            raise ConfigError(
                f"站点 {key} 的目录地址由书籍 ID 拼成，请用 --book-url 指定该书详情页"
            )
        return catalog_url_from_book(ctx, key, book_url)
    url = (cat.get("url") or "").strip()
    if not url:
        raise ConfigError(f"站点 {key} 的 catalog.url 未配置（或用 --book-url 配合 catalog.url_template）")
    return url


def catalog_stats(entries: Sequence[CatalogEntry]) -> Dict[str, Any]:
    nums = sorted(e.num for e in entries)
    if not nums:
        return {"count": 0, "min": None, "max": None, "missing": [], "dups": 0}
    present = set(nums)
    counter: Dict[int, int] = {}
    for n in nums:
        counter[n] = counter.get(n, 0) + 1
    return {
        "count": len(nums),
        "min": nums[0],
        "max": nums[-1],
        "missing": [n for n in range(nums[0], nums[-1] + 1) if n not in present],
        "dups": sum(1 for n, c in counter.items() if c > 1),
    }


def save_catalog(ctx: Context, key: str, entries: Sequence[CatalogEntry]) -> Path:
    path = ctx.catalog_path(key)
    payload = {
        "site": key,
        "name": ctx.site_name(key),
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(entries),
        "chapters": [asdict(e) for e in entries],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def load_catalog(ctx: Context, key: str) -> List[CatalogEntry]:
    path = ctx.catalog_path(key)
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    out: List[CatalogEntry] = []
    for item in raw.get("chapters") or []:
        try:
            out.append(CatalogEntry(
                num=int(item["num"]),
                title=str(item.get("title") or ""),
                url=str(item.get("url") or ""),
                page_id=str(item.get("page_id") or ""),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda e: e.num)
    return out


# ══════════════════════════════════════════════════════════════════
# 九、正文抓取（网页）
# ══════════════════════════════════════════════════════════════════

def extract_content(
    ctx: Context,
    key: str,
    html: str,
    title: str = "",
    min_override: Optional[int] = None,
) -> Optional[str]:
    site = ctx.site(key)
    chap = site.get("chapter") or {}
    content_css = chap.get("content_css")
    content_re = chap.get("content_re")
    if not content_css and not content_re:
        raise ConfigError(f"站点 {key} 需要配置 chapter.content_css 或 chapter.content_re")
    if content_css:
        raw = css_inner_html(html, content_css)
        if raw is None:
            return None
    else:
        m = re.search(content_re, html, re.S)
        if not m:
            return None
        raw = m.group(1)
    if chap.get("strip_title", True):
        raw = re.sub(r"<h1[^>]*>.*?</h1>", "", raw, flags=re.S | re.I)
    text = ctx.cleaner(key)(html_to_text(raw), title)
    need = int(min_override if min_override is not None
               else (chap.get("min_chars") or ctx.min_chars))
    if len(strip_ws(text)) < need:
        return None
    return text


def _same_chapter_page(current: str, nxt: str) -> bool:
    """判断 nxt 是否同一章的后续页（而不是下一章）。

    只有「同域名 + 路径以当前路径为前缀」才算，例如：
      第1页 /43/3841685  →  第2页 /43/3841685-2      ✅
      第1页 /392/5.html  →  第2页 /392/5_2.html      ✅
      下一章 /43/3841686                              ❌
    """
    a, b = urlparse(current), urlparse(nxt)
    if a.netloc != b.netloc:
        return False
    cur_path = a.path.rstrip("/")
    stem = cur_path.rsplit(".", 1)[0] if "." in cur_path.rsplit("/", 1)[-1] else cur_path
    nxt_path = b.path.rstrip("/")
    if nxt_path == cur_path:
        return False
    return nxt_path.startswith(cur_path) or nxt_path.startswith(stem)


def fetch_chapter(ctx: Context, key: str, entry: CatalogEntry) -> Optional[Chapter]:
    """抓一章正文；若站点把一章拆成多页，按 next_page_re 续抓并拼接。"""
    site = ctx.site(key)
    chap = site.get("chapter") or {}
    next_re = chap.get("next_page_re")
    next_css = chap.get("next_page_css")
    max_pages = max(1, int(chap.get("max_pages") or 1))

    url = entry.url
    parts: List[str] = []
    visited = set()
    for page in range(max_pages):
        if url in visited:
            break
        visited.add(url)
        try:
            html = decode_text(
                ctx.http.get(url, site=site, referer=entry.url), ctx.fallbacks
            )
        except ScrapeError as e:
            ctx.log.warn(f"{key} 第{entry.num}章（第{page + 1}页）：{e}")
            break
        # 第 1 页按正常门槛判定；后续页通常很短，只要求非空
        text = extract_content(
            ctx, key, html, entry.title,
            min_override=None if page == 0 else 1,
        )
        if text:
            parts.append(text)
            if page > 0:
                ctx.log.detail(f"    {key} 第{entry.num}章 续抓第{page + 1}页 +{len(strip_ws(text))}字")
        if not (next_re or next_css) or page + 1 >= max_pages:
            break
        if next_css:
            nxt_raw = css_attr(html, next_css, "href")
        else:
            m = re.search(next_re, html, re.S)
            nxt_raw = m.group(1).strip() if m else ""
        if not nxt_raw or nxt_raw.startswith(("javascript:", "#")):
            break
        nxt = urljoin(url, nxt_raw)
        if not _same_chapter_page(url, nxt):
            break
        url = nxt

    if not parts:
        ctx.log.detail(f"    {key} 第{entry.num}章 正文为空/过短，跳过")
        return None
    body = "\n".join(parts)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return Chapter(num=entry.num, title=entry.title, text=body, url=entry.url, source=key)


def fetch_site_chapters(
    ctx: Context,
    key: str,
    entries: Sequence[CatalogEntry],
    force: bool = False,
    cache_name: Optional[str] = None,
) -> Dict[int, Chapter]:
    """带断点缓存的批量抓取：只补缓存里没有或过短的章。"""
    cache_path = ctx.cache_path(cache_name or f"{key}.page.json")
    cache = {} if force else load_chapters(cache_path)
    todo = [
        e for e in entries
        if e.num not in cache or len(strip_ws(cache[e.num].text)) < ctx.min_chars
    ]
    if not todo:
        ctx.log.info(f"[{key}] 缓存已覆盖 {len(entries)} 章，无需抓取")
        return {e.num: cache[e.num] for e in entries if e.num in cache}

    ctx.log.info(f"[{key}] 待抓取 {len(todo)} 章（缓存已有 {len(entries) - len(todo)}）")
    got = 0
    done = 0
    with ThreadPoolExecutor(max_workers=ctx.workers) as pool:
        futures = {pool.submit(fetch_chapter, ctx, key, e): e for e in todo}
        for fut in as_completed(futures):
            done += 1
            ctx.log.progress(done, len(futures), prefix=f"{key} ")
            try:
                ch = fut.result()
            except Exception as e:  # 单个章节的意外错误不影响整体
                ctx.log.warn(f"{key} 第{futures[fut].num}章异常：{e}")
                continue
            if ch:
                cache[ch.num] = ch
                got += 1
            if done % 50 == 0:
                save_chapters(cache_path, cache, key)
    save_chapters(cache_path, cache, key)
    ctx.log.info(f"[{key}] 成功 {got}/{len(todo)}，缓存累计 {len(cache)} 章 → {cache_path}")
    return {e.num: cache[e.num] for e in entries if e.num in cache}


# ══════════════════════════════════════════════════════════════════
# 十、整本 TXT 兜底源
# ══════════════════════════════════════════════════════════════════

def split_pack_text(text: str, words: str = "章回") -> Dict[int, Tuple[str, str]]:
    """把整本 TXT 按行首「第x章」切分，返回 {章号: (标题, 正文)}。

    关键：锚定行首（(?m)^），避免正文里出现的「第3章」被误切。
    """
    pat = re.compile(
        rf"(?m)^[ \t\u3000]*(第\s*(?:[{_DIGIT_CLASS}]+|[{_CN_CLASS}]+)\s*[{words}][^\n]{{0,80}}?)[ \t\u3000]*$"
    )
    marks = [(m.start(), m.end(), m.group(1).strip()) for m in pat.finditer(text)]
    best: Dict[int, Tuple[str, str]] = {}
    for i, (_start, end, title) in enumerate(marks):
        num = chapter_number(title, words)
        if num is None:
            continue
        body_end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        body = text[end:body_end]
        cur = best.get(num)
        if cur is None or len(body) > len(cur[1]):
            best[num] = (title, body)
    return best


def fetch_pack(ctx: Context, key: str, force: bool = False) -> Dict[int, Chapter]:
    site = ctx.site(key)
    packs = site.get("packs") or []
    if not packs:
        return {}
    cache_path = ctx.cache_path(f"{key}.pack.json")
    cache = {} if force else load_chapters(cache_path)
    if cache and not force:
        ctx.log.info(f"[{key}] TXT 包已缓存 {len(cache)} 章，跳过下载")
        return cache

    chapters: Dict[int, Chapter] = {}
    for idx, spec in enumerate(packs, 1):
        tmpl = spec.get("url_template")
        if not tmpl:
            continue
        params = spec.get("params") or {}
        try:
            url = tmpl.format(**params)
        except KeyError as e:
            ctx.log.warn(f"{key} 第{idx}个 TXT 源缺少占位参数 {e}")
            continue
        ctx.log.info(f"[{key}] 下载 TXT 源 {idx}/{len(packs)}：{url}")
        try:
            body = ctx.http.get(url, site=site, timeout=spec.get("timeout") or 120)
        except ScrapeError as e:
            ctx.log.warn(f"{key} TXT 源下载失败：{e}")
            continue
        text = decode_text(body, ctx.fallbacks) if not spec.get("encoding") \
            else body.decode(spec["encoding"], "replace")
        pieces = split_pack_text(text, ctx.chapter_words)
        if not pieces:
            ctx.log.warn(f"{key} TXT 源未切出章节（可能不是 TXT 或格式已变）：{url}")
            continue
        for num, (title, body_text) in pieces.items():
            clean = ctx.cleaner(key)(body_text, title)
            if len(strip_ws(clean)) < ctx.min_chars:
                continue
            cur = chapters.get(num)
            if cur is None or len(clean) > len(cur.text):
                chapters[num] = Chapter(num=num, title=title, text=clean,
                                        url=url, source=f"{key}:txt")
        ctx.log.info(f"  累计切出 {len(chapters)} 章")

    if chapters:
        save_chapters(cache_path, chapters, key)
    return chapters


# ══════════════════════════════════════════════════════════════════
# 十一、合并
# ══════════════════════════════════════════════════════════════════

# 被打码/污染的标题特征：连续问号
_POLLUTED_TITLE = re.compile(r"\?{3,}")


def merge_sources(
    sources: Sequence[Tuple[str, int, Dict[int, Chapter]]],
    min_chars: int,
) -> Dict[int, Chapter]:
    """按优先级合并：高优先级一旦有合格正文即锁定，同优先级内取更长的。"""
    ordered = sorted(sources, key=lambda s: (-s[1], s[0]))
    merged: Dict[int, Chapter] = {}
    owner: Dict[int, int] = {}
    for name, prio, chapters in ordered:
        for num, ch in chapters.items():
            if len(strip_ws(ch.text)) < min_chars:
                continue
            cur = merged.get(num)
            if cur is None:
                merged[num] = replace(ch, source=name)
                owner[num] = prio
                continue
            # 正文：高优先级已锁定，仅同优先级内比长度
            if prio == owner[num] and len(ch.text) > len(cur.text):
                merged[num] = replace(ch, source=name)
            # 标题：若已选标题被打码（如「第534章 ????????之地」），用别的源的干净标题替换
            if _POLLUTED_TITLE.search(cur.title) and not _POLLUTED_TITLE.search(ch.title):
                merged[num] = replace(merged[num], title=ch.title)
    return merged


def coverage_gaps(
    ctx: Context,
    merged: Dict[int, Chapter],
    spec: Optional[ChapterSpec] = None,
) -> List[int]:
    """统计 1..最大章 之间缺失的章号；给了 spec 就只看 spec 覆盖到的范围。"""
    if not merged:
        return []
    top = max(merged)
    return [
        n for n in range(1, top + 1)
        if n not in merged and (spec is None or spec.match(n))
    ]


# ══════════════════════════════════════════════════════════════════
# 十二、输出
# ══════════════════════════════════════════════════════════════════

def write_txt(path: Path, book_title: str, author: str,
              chapters: Dict[int, Chapter], encoding: str, header: bool) -> Path:
    lines: List[str] = []
    if header:
        lines.append(book_title)
        if author:
            lines.append(f"作者：{author}")
        lines.append(f"共 {len(chapters)} 章")
        lines.append(f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
        lines.append("")
    for num in sorted(chapters):
        ch = chapters[num]
        lines.append(ch.title)
        lines.append("")
        lines.append(ch.text)
        lines.append("")
    path.write_text("\n".join(lines).rstrip() + "\n", encoding=encoding)
    return path


def write_md(path: Path, book_title: str, author: str,
             chapters: Dict[int, Chapter]) -> Path:
    out: List[str] = [f"# {book_title}", ""]
    if author:
        out.append(f"> 作者：{author}")
        out.append("")
    out.append(f"> 共 {len(chapters)} 章 ｜ 生成于 {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    out.append("")
    for num in sorted(chapters):
        ch = chapters[num]
        out.append(f"## {ch.title}")
        out.append("")
        for para in ch.text.split("\n"):
            out.append(para)
            out.append("")
    path.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    return path


def write_json(path: Path, book_title: str, author: str,
               chapters: Dict[int, Chapter]) -> Path:
    payload = {
        "title": book_title,
        "author": author,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(chapters),
        "chapters": [asdict(chapters[n]) for n in sorted(chapters)],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def write_manifest(ctx: Context, book_title: str, author: str,
                   chapters: Dict[int, Chapter],
                   sources: Sequence[Tuple[str, int, Dict[int, Chapter]]],
                   spec: Optional[ChapterSpec] = None) -> Path:
    per_source = {name: len(chs) for name, _p, chs in sources}
    used = {}
    for ch in chapters.values():
        used[ch.source] = used.get(ch.source, 0) + 1
    gaps = coverage_gaps(ctx, chapters, spec)
    payload = {
        "book": book_title,
        "author": author,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "out_dir": str(ctx.out_dir),
        "chapter_count": len(chapters),
        "range": [min(chapters), max(chapters)] if chapters else None,
        "missing": gaps,
        "missing_count": len(gaps),
        "source_totals": per_source,
        "source_used": used,
    }
    path = ctx.output_path("manifest.json")
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def emit_book(
    ctx: Context,
    chapters: Dict[int, Chapter],
    sources: Sequence[Tuple[str, int, Dict[int, Chapter]]],
    formats: Sequence[str],
    title: str,
    author: str,
    spec: Optional[ChapterSpec] = None,
) -> List[Path]:
    out_cfg = ctx.cfg.get("output") or {}
    encoding = out_cfg.get("encoding") or "utf-8-sig"
    header = bool(out_cfg.get("txt_header", True))
    if out_cfg.get("author_in_filename", True) and author:
        base = sanitize_filename(f"{title}（{author}）")
    else:
        base = sanitize_filename(title)

    written: List[Path] = []
    if not chapters:
        ctx.log.warn("没有可输出的章节，跳过写文件")
        return written
    for fmt in formats:
        fmt = fmt.lower().strip()
        if fmt == "txt":
            written.append(write_txt(ctx.output_path(f"{base}.txt"), title, author,
                                     chapters, encoding, header))
        elif fmt == "md":
            written.append(write_md(ctx.output_path(f"{base}.md"), title, author, chapters))
        elif fmt == "json":
            written.append(write_json(ctx.output_path(f"{base}.json"), title, author, chapters))
        else:
            ctx.log.warn(f"未知输出格式 {fmt!r}，已忽略（可选 txt/md/json）")
    written.append(write_manifest(ctx, title, author, chapters, sources, spec))
    return written


# ══════════════════════════════════════════════════════════════════
# 十三、命令实现
# ══════════════════════════════════════════════════════════════════

def _site_probe_url(site: Dict[str, Any]) -> str:
    """取站点根地址用于连通性探测：优先 site 字段，否则从目录/搜索/TXT 源里扒主机名。"""
    site = site or {}
    for key in ("site", "base", "home", "homepage"):
        val = site.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    cands: List[str] = []
    cat = site.get("catalog") or {}
    if isinstance(cat.get("url"), str):
        cands.append(cat["url"])
    sch = site.get("search")
    if isinstance(sch, dict) and isinstance(sch.get("url"), str):
        cands.append(sch["url"])
    for pk in site.get("packs") or []:
        if isinstance(pk, dict) and isinstance(pk.get("url_template"), str):
            cands.append(pk["url_template"])
    for raw in cands:
        m = re.match(r"(https?://[^/'\"\s]+)", raw.strip())
        if m:
            return m.group(1) + "/"
    return ""


def cmd_doctor(ctx: Context, net: bool = False) -> int:
    """自检：给接手的 AI / 人一个「现在能不能干活」的确定答案。"""
    ok = True
    print(f"Python        : {sys.version.split()[0]} "
          f"{'✓' if sys.version_info >= (3, 8) else '✗ 需要 3.8+'}")
    print(f"配置文件      : {ctx.cfg.get('_path')}")
    sites = ctx.sites()
    enabled = ctx.enabled_sites()
    searchable = [k for k, v in sites.items() if (v or {}).get("search")]
    print(f"站点          : {len(sites)} 个（启用 {len(enabled)}，可搜索 {len(searchable)}）")

    no_toc = []
    no_content = []
    for key, site in sites.items():
        cat = site.get("catalog") or {}
        if not any(cat.get(k) for k in ("link_css", "link_re", "from_book",
                                        "url_template", "url")):
            no_toc.append(key)
        chap = site.get("chapter") or {}
        if not any(chap.get(k) for k in ("content_css", "content_re")):
            no_content.append(key)
    if no_toc:
        ok = False
        print(f"目录规则缺失  : {', '.join(no_toc)}")
    if no_content:
        ok = False
        print(f"正文规则缺失  : {', '.join(no_content)}")

    try:
        probe = ctx.out_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        print(f"输出目录可写  : {ctx.out_dir} ✓")
    except OSError as e:
        ok = False
        print(f"输出目录不可写: {ctx.out_dir} ✗ {e}")

    if net:
        cand = [k for k in (enabled or searchable or list(sites))][:3]
        ok_any = False
        for key in cand:
            url = _site_probe_url(ctx.site(key))
            if not url:
                continue
            t0 = time.time()
            try:
                ctx.http.get(url, site=ctx.site(key))
                print(f"网络连通      : {key} ✓ {time.time() - t0:.1f}s")
                ok_any = True
                break
            except ScrapeError as e:
                print(f"网络连通      : {key} ✗ {e}")
        if not ok_any:
            ok = False
            print("网络连通      : 全部候选站不可达（检查网络/代理/站点是否改版）")
    print("结论          : " + ("可以干活" if ok else "有配置问题，先修上面标 ✗ 的项"))
    return 0 if ok else 1


def _verified_label(site: Dict[str, Any]) -> str:
    """sites[].verified 由体检脚本写入；没有就显示 -，避免表格忽宽忽窄。"""
    v = (site or {}).get("verified") or {}
    if not v:
        return "-"
    at = str(v.get("at") or "")[:10]
    return f"{v.get('score', '?')}/{v.get('verdict', '?')} {at}".strip()


def cmd_list(ctx: Context) -> int:
    rows = []
    for key, site in ctx.sites().items():
        cat = site.get("catalog") or {}
        packs = site.get("packs") or []
        rows.append([
            key,
            site.get("name") or "",
            cat.get("mode") or "-",
            str(site.get("priority", 0)),
            f"{len(packs)} 个" if packs else "-",
            "是" if site.get("search") else "-",
            "是" if site.get("enabled", True) else "否",
            _verified_label(site),
        ])
    print_table(["标识", "名称", "目录模式", "优先级", "TXT源", "可搜索", "启用", "体检"], rows)
    ctx.log.info(f"\n配置文件：{ctx.cfg.get('_path', '(内置)')}")
    ctx.log.info(f"输出目录：{ctx.out_dir}")
    return 0


def site_search(ctx: Context, key: str, keyword: str) -> List[Dict[str, str]]:
    """按书名在单个站点搜索，返回 [{title, url}]。站点需配 search 段。"""
    site = ctx.site(key) or {}
    sc = site.get("search") or {}
    if not sc.get("url"):
        return []
    url = str(sc["url"]).replace("{q}", quote_plus(keyword))
    form: Dict[str, str] = {}
    for k, v in (sc.get("form") or {}).items():
        form[str(k)] = str(v).replace("{q}", keyword)
    raw = ctx.http.request(
        url,
        method=sc.get("method", "GET"),
        form=form,
        cookies=sc.get("cookies"),
        site=site,
        referer=sc.get("referer"),
    )
    html = decode_text(raw, (sc["encoding"],) if sc.get("encoding") else ctx.fallbacks)

    hits: List[Dict[str, str]] = []
    if sc.get("result_css"):
        for chunk in css_all_inner_html(html, sc["result_css"]):
            pairs = css_links(chunk, sc.get("link_css") or "a")
            if not pairs:
                continue
            href, title = pairs[0]
            hit = {"title": title or href, "url": urljoin(url, href), "author": ""}
            if sc.get("author_css"):
                hit["author"] = css_text(chunk, sc["author_css"])
            hits.append(hit)
    elif sc.get("link_css"):
        for href, title in css_links(html, sc["link_css"]):
            hits.append({"title": title or href, "url": urljoin(url, href)})

    out, seen = [], set()
    for h in hits:
        if not h["url"] or h["url"] in seen:
            continue
        seen.add(h["url"])
        out.append(h)
    return out


def probe_book(ctx: Context, key: str, book_url: str) -> Dict[str, Any]:
    """打开书籍页（必要时再翻目录页），用该站目录规则数一下能看到多少章。"""
    nums: List[int] = []
    try:
        links = collect_catalog_links(ctx, key, catalog_url_from_book(ctx, key, book_url))
    except (ScrapeError, ConfigError) as e:
        return {"count": 0, "range": "-", "error": str(e)[:40]}
    for _, title, _ in links:
        num = chapter_number(title, ctx.chapter_words)
        if num is not None:
            nums.append(num)
    uniq = sorted(set(nums))
    if not uniq:
        return {"count": 0, "range": "-", "error": "目录规则未命中"}
    return {"count": len(uniq), "range": f"{uniq[0]}-{uniq[-1]}", "error": ""}


def cmd_search(
    ctx: Context,
    keyword: str,
    keys: Sequence[str],
    probe: bool = False,
    limit: int = 5,
) -> int:
    keys = list(keys) or [k for k in ctx.sites() if (ctx.site(k) or {}).get("search")]
    if not keys:
        ctx.log.warn("没有配置了 search 段的站点；先在 sites.json 里给站点加 search")
        return 1
    rows: List[List[str]] = []
    best: Optional[Dict[str, Any]] = None
    for key in keys:
        try:
            hits = site_search(ctx, key, keyword)
        except (ScrapeError, ConfigError) as e:
            rows.append([key, "搜索失败", "-", "-", "-", str(e)[:36]])
            continue
        if not hits:
            rows.append([key, "无结果", "-", "-", "-", "-"])
            continue
        for h in hits[:limit]:
            count, span, note = "-", "-", ""
            if probe:
                info = probe_book(ctx, key, h["url"])
                count = str(info["count"]) if info["count"] else "-"
                span = info["range"]
                note = info["error"]
                if info["count"] and (best is None or info["count"] > best["count"]):
                    best = {"key": key, "url": h["url"], "title": h["title"],
                            "count": info["count"], "range": info["range"]}
            rows.append([key, h["title"][:30], h.get("author", "") or "-",
                         count, span, h["url"] if not note else note])
    print_table(["站点", "书名", "作者", "章数", "范围", "链接/备注"], rows)
    if probe and best:
        ctx.log.info(
            f"\n最全书源：{best['key']}  章数 {best['count']}（{best['range']}）\n"
            f"  {best['url']}\n"
            f"直接抓这本（一条命令跑完抓取+补缺+合并）：\n"
            f"  python3 novel_scraper.py run {best['key']} --book-url {best['url']}"
        )
    return 0


def cmd_scan(ctx: Context, key: str) -> int:
    ctx.log.info(f"扫描 {ctx.site_name(key)} …")
    entries = scan_catalog(ctx, key)
    stats = catalog_stats(entries)
    path = save_catalog(ctx, key, entries)
    ctx.log.info(
        f"  章节 {stats['count']}  范围 {stats['min']}-{stats['max']}"
        f"  区间缺口 {len(stats['missing'])}  重复 {stats['dups']}"
    )
    if stats["missing"]:
        preview = stats["missing"][:20]
        ctx.log.info(f"  缺口预览：{preview}{' …' if len(stats['missing']) > 20 else ''}")
    ctx.log.info(f"  已保存目录：{path}")
    return 0


def cmd_compare(ctx: Context) -> int:
    ctx.log.info("=== 各站目录对比 ===")
    rows = []
    for key in ctx.enabled_sites():
        try:
            entries = scan_catalog(ctx, key)
        except (ScrapeError, ConfigError) as e:
            rows.append([key, ctx.site_name(key), "失败", "-", "-", str(e)[:32]])
            continue
        stats = catalog_stats(entries)
        save_catalog(ctx, key, entries)
        rows.append([
            key, ctx.site_name(key), str(stats["count"]),
            f"{stats['min']}-{stats['max']}", str(len(stats["missing"])),
            str(stats["dups"]),
        ])
    print_table(["标识", "名称", "章数", "范围", "缺口", "重复"], rows)
    ctx.log.info("目录快照已写入 catalog/")
    return 0


def cmd_fetch(ctx: Context, key: str, spec: ChapterSpec, force: bool) -> int:
    ctx.log.info(f"抓取 {ctx.site_name(key)} ｜ 范围 {spec.label()}")
    entries = load_catalog(ctx, key)
    if not entries:
        ctx.log.info("  本地无目录缓存，先扫描目录 …")
        entries = scan_catalog(ctx, key)
        save_catalog(ctx, key, entries)
    targets = [e for e in entries if spec.match(e.num)]
    if not targets:
        ctx.log.warn("目录里没有匹配该范围的章节")
        return 1
    got = fetch_site_chapters(ctx, key, targets, force=force)
    hit = sum(1 for e in targets if e.num in got)
    ctx.log.info(f"  结果：{hit}/{len(targets)} 章可用")
    return 0 if hit else 1


def cmd_pack(ctx: Context, keys: Sequence[str], force: bool) -> int:
    keys = list(keys) or [k for k in ctx.enabled_sites() if ctx.site(k).get("packs")]
    if not keys:
        ctx.log.warn("配置里没有任何站点带 packs 段")
        return 1
    for key in keys:
        if not ctx.site(key).get("packs"):
            ctx.log.warn(f"{key} 未配置 packs，跳过")
            continue
        chapters = fetch_pack(ctx, key, force=force)
        ctx.log.info(f"[{key}] TXT 源共 {len(chapters)} 章")
    return 0


def _collect_sources(
    ctx: Context,
    keys: Sequence[str],
    *,
    use_packs: bool,
    download_packs: bool,
) -> List[Tuple[str, int, Dict[int, Chapter]]]:
    sources: List[Tuple[str, int, Dict[int, Chapter]]] = []
    for key in keys:
        site = ctx.site(key)
        if use_packs and site.get("packs"):
            path = ctx.cache_path(f"{key}.pack.json")
            chapters = fetch_pack(ctx, key) if download_packs else load_chapters(path)
            if chapters:
                sources.append((f"{key}:txt", ctx.priority(key) + 5, chapters))
                ctx.log.info(f"[{key}:txt] {len(chapters)} 章")
        page_cache = load_chapters(ctx.cache_path(f"{key}.page.json"))
        if page_cache:
            sources.append((key, ctx.priority(key), page_cache))
            ctx.log.info(f"[{key}] {len(page_cache)} 章")
    return sources


def cmd_merge(
    ctx: Context,
    keys: Sequence[str],
    spec: ChapterSpec,
    *,
    use_packs: bool,
    force: bool,
    formats: Sequence[str],
    title: Optional[str],
    author: Optional[str],
) -> int:
    keys = list(keys) or ctx.enabled_sites()
    if (title is None or author is None) and len(keys) == 1 and ctx.site(keys[0]).get("book_url"):
        meta = book_meta(ctx, keys[0])
        if meta:
            ctx.log.detail(f"    书籍页元信息：{meta}")
            title = title or meta.get("title")
            author = author if author is not None else meta.get("author")
    book_title = title or (ctx.cfg.get("book") or {}).get("title") or "未命名"
    book_author = author if author is not None else (ctx.cfg.get("book") or {}).get("author") or ""
    ctx.log.info(f"=== 合并 {book_title} ===")
    # 已下载过的 TXT 源始终参与合并；只有显式 --packs 才联网重下
    sources = _collect_sources(ctx, keys, use_packs=True, download_packs=use_packs)
    if not sources:
        ctx.log.warn("没有任何可用数据源：先跑 fetch / pack，或加上 --packs 直接下整本 TXT")
        return 1

    merged = merge_sources(sources, ctx.min_chars)
    if spec.active():
        merged = {n: c for n, c in merged.items() if spec.match(n)}
    gaps = coverage_gaps(ctx, merged, spec)
    ctx.log.info(f"合并结果：{len(merged)} 章" +
                 (f"，范围 {min(merged)}-{max(merged)}" if merged else ""))
    if gaps:
        ctx.log.info(f"仍缺 {len(gaps)} 章：{gaps[:30]}{' …' if len(gaps) > 30 else ''}")

    written = emit_book(ctx, merged, sources, formats, book_title, book_author, spec)
    for p in written:
        ctx.log.info(f"  写出 {p}  ({p.stat().st_size:,} 字节)")
    return 0 if merged else 1


def book_meta(ctx: Context, key: str) -> Dict[str, str]:
    """从书籍详情页的 og:novel 元信息里取书名/作者（换书时避免沿用配置里的旧书名作者）。"""
    site = ctx.site(key) or {}
    url = (site.get("book_url") or "").strip()
    if not url:
        return {}
    try:
        html = decode_text(ctx.http.get(url, site=site), ctx.fallbacks)
    except ScrapeError:
        return {}
    out: Dict[str, str] = {}
    for prop, field in (("og:novel:book_name", "title"), ("og:novel:author", "author")):
        pat = re.escape(prop)
        m = re.search(r'<meta[^>]+(?:property|name)=["\']%s["\'][^>]*?content=["\']([^"\']+)' % pat, html, re.I)
        if not m:
            m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*?(?:property|name)=["\']%s["\']' % pat, html, re.I)
        if m:
            out[field] = unescape(m.group(1)).strip()
    if not out.get("title"):
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        if m:
            out["title"] = re.sub(r"\s*[-_|].*$", "", unescape(m.group(1)).strip())
    return out


def cmd_run(
    ctx: Context,
    keys: Sequence[str],
    spec: ChapterSpec,
    *,
    use_packs: bool,
    force: bool,
    formats: Sequence[str],
    title: Optional[str],
    author: Optional[str],
) -> int:
    # 显式点名的站点即使 enabled=false 也照抓（导入的书源就是靠 --book-url 临时启用的）
    keys = list(keys) or ctx.enabled_sites()
    if not keys:
        ctx.log.warn("没有启用的站点（可用 run <站点标识> --book-url <书籍页> 直接指定）")
        return 1
    if (title is None or author is None) and len(keys) == 1 and ctx.site(keys[0]).get("book_url"):
        meta = book_meta(ctx, keys[0])
        if meta:
            ctx.log.detail(f"    书籍页元信息：{meta}")
            title = title or meta.get("title")
            author = author if author is not None else meta.get("author")
    book_title = title or (ctx.cfg.get("book") or {}).get("title") or "未命名"
    book_author = author if author is not None else (ctx.cfg.get("book") or {}).get("author") or ""
    ctx.log.info(f"=== 抓取 {book_title} ｜ 站点 {', '.join(keys)} ｜ 输出 {ctx.out_dir} ===")

    sources: List[Tuple[str, int, Dict[int, Chapter]]] = []
    covered: set = set()

    # 步骤 1：整本 TXT 兜底源（成本最低，通常能覆盖绝大多数）
    if use_packs:
        for key in keys:
            if not ctx.site(key).get("packs"):
                continue
            chapters = fetch_pack(ctx, key, force=force)
            if not chapters:
                continue
            sources.append((f"{key}:txt", ctx.priority(key) + 5, chapters))
            covered |= {n for n, c in chapters.items() if len(strip_ws(c.text)) >= ctx.min_chars}
            ctx.log.info(f"[{key}:txt] {len(chapters)} 章，累计覆盖 {len(covered)}")

    # 步骤 2：目录（优先用缓存快照，避免重复扫描）
    catalogs: Dict[str, List[CatalogEntry]] = {}
    for key in keys:
        entries = [] if force else load_catalog(ctx, key)
        if not entries:
            try:
                entries = scan_catalog(ctx, key)
                save_catalog(ctx, key, entries)
            except (ScrapeError, ConfigError) as e:
                ctx.log.warn(f"{key} 目录扫描失败，跳过该站：{e}")
                continue
        catalogs[key] = entries
        stats = catalog_stats(entries)
        ctx.log.info(f"[{key}] 目录 {stats['count']} 章（{stats['min']}-{stats['max']}）")

    # 步骤 3：按优先级逐站补缺，补满即止
    for key in sorted(catalogs, key=lambda k: (-ctx.priority(k), k)):
        need = [e for e in catalogs[key] if e.num not in covered and spec.match(e.num)]
        if not need:
            ctx.log.info(f"[{key}] 目录章节已被上游覆盖，跳过")
            continue
        ctx.log.info(f"[{key}] 需补 {len(need)} 章")
        chapters = fetch_site_chapters(ctx, key, need, force=False)
        if chapters:
            sources.append((key, ctx.priority(key), chapters))
            covered |= {n for n, c in chapters.items() if len(strip_ws(c.text)) >= ctx.min_chars}

    if not sources:
        ctx.log.warn("没有抓到任何内容")
        return 1

    # 步骤 4：合并 + 输出
    merged = merge_sources(sources, ctx.min_chars)
    if spec.active():
        merged = {n: c for n, c in merged.items() if spec.match(n)}
    gaps = coverage_gaps(ctx, merged, spec)
    ctx.log.info(f"合并结果：{len(merged)} 章" +
                 (f"，范围 {min(merged)}-{max(merged)}" if merged else ""))
    if gaps:
        ctx.log.info(f"仍缺 {len(gaps)} 章：{gaps[:30]}{' …' if len(gaps) > 30 else ''}")

    written = emit_book(ctx, merged, sources, formats, book_title, book_author, spec)
    ctx.log.info("\n输出文件：")
    for p in written:
        ctx.log.info(f"  {p}  ({p.stat().st_size:,} 字节)")
    return 0 if merged else 1


# ══════════════════════════════════════════════════════════════════
# 十四、CLI
# ══════════════════════════════════════════════════════════════════

SUPPRESS = argparse.SUPPRESS


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    c = common.add_argument
    c("-o", "--out-dir", default=SUPPRESS, metavar="DIR",
      help="输出目录（本次指定；默认当前目录，不存在会创建）")
    c("-c", "--config", default=SUPPRESS, metavar="FILE",
      help=f"配置文件路径（默认脚本同目录的 {DEFAULT_CONFIG}）")
    c("-w", "--workers", type=int, default=SUPPRESS, metavar="N", help="并发线程数（默认取配置）")
    c("--delay", type=float, default=SUPPRESS, metavar="SEC", help="相邻请求最小间隔秒（默认取配置）")
    c("--timeout", type=float, default=SUPPRESS, metavar="SEC", help="单请求超时秒")
    c("--retries", type=int, default=SUPPRESS, metavar="N", help="失败重试次数")
    c("--ua", default=SUPPRESS, metavar="UA", help="覆盖 User-Agent")
    c("-q", "--quiet", action="store_true", default=SUPPRESS, help="只输出警告和错误")
    c("-v", "--verbose", action="store_true", default=SUPPRESS, help="输出调试细节")

    parser = argparse.ArgumentParser(
        prog="novel_scraper.py",
        description="多站点小说抓取 / 合并工具（站点规则见 sites.json）",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  novel_scraper.py list\n"
            "  novel_scraper.py compare\n"
            "  novel_scraper.py fetch bqquge --chapters 1-20,731\n"
            "  novel_scraper.py merge  -o D:/小说/某本书\n"
            "  novel_scraper.py run    -o D:/小说/某本书 --formats txt,md\n"
        ),
    )
    sub = parser.add_subparsers(dest="cmd", metavar="<命令>")

    sub.add_parser("list", parents=[common], help="列出配置中的站点").set_defaults(func="list")

    p = sub.add_parser("doctor", parents=[common], help="自检：Python/配置/规则完整度/写盘权限")
    p.add_argument("--net", action="store_true", help="顺带测一个站点的网络连通性")
    p.set_defaults(func="doctor")

    p = sub.add_parser("search", parents=[common], help="按书名在各站点搜索，定位可抓的书籍页")
    p.add_argument("keyword", help="书名或关键词")
    p.add_argument("--sites", default="", metavar="LIST", help="只搜这些站点（逗号分隔，默认所有配了 search 的）")
    p.add_argument("--probe", action="store_true", help="顺带打开书籍页统计目录章数，挑最全的源")
    p.add_argument("--limit", type=int, default=5, metavar="N", help="每站最多显示几条（默认 5）")
    p.set_defaults(func="search")

    p = sub.add_parser("scan", parents=[common], help="扫描单个站点目录")
    p.add_argument("site", help="站点标识（见 list）")
    p.add_argument("--book-url", default=None, metavar="URL",
                   help="该书在该站的详情页（站点用 url_template 拼目录时必须给）")
    p.set_defaults(func="scan")

    sub.add_parser("compare", parents=[common], help="扫描全部站点并对比").set_defaults(func="compare")

    p = sub.add_parser("fetch", parents=[common], help="抓取指定章节到缓存")
    p.add_argument("site", help="站点标识")
    p.add_argument("--book-url", default=None, metavar="URL", help="该书详情页（配合 catalog.url_template）")
    p.add_argument("--chapters", default="all", metavar="SPEC",
                   help="章节范围：all / 1-20 / 1-20,731 / 100- / -50")
    p.add_argument("--force", action="store_true", help="忽略已有缓存，全部重抓")
    p.set_defaults(func="fetch")

    p = sub.add_parser("pack", parents=[common], help="下载站点提供的整本 TXT 源")
    p.add_argument("sites", nargs="*", help="站点标识（省略=所有带 packs 的站点）")
    p.add_argument("--force", action="store_true", help="忽略缓存重新下载")
    p.set_defaults(func="pack")

    def add_book_args(p: argparse.ArgumentParser, with_packs: bool) -> None:
        p.add_argument("sites", nargs="*", help="参与合并的站点（省略=全部启用站点）")
        p.add_argument("--chapters", default="all", metavar="SPEC", help="只输出指定章节范围")
        p.add_argument("--formats", default=SUPPRESS, metavar="LIST",
                       help="输出格式，逗号分隔：txt,md,json（默认取配置）")
        p.add_argument("--title", default=None, help="书名（默认取配置 book.title）")
        p.add_argument("--author", default=None, help="作者（默认取配置 book.author）")
        p.add_argument("--force", action="store_true", help="忽略缓存，重新抓取")
        p.add_argument("--book-url", default=None, metavar="URL",
                       help="换书：该书详情页。单站点可直接给 URL，多站点用 site=URL,site2=URL2")
        if with_packs:
            p.add_argument("--packs", action="store_true",
                           help="联网下载整本 TXT 源（不指定则只用已有缓存）")

    p = sub.add_parser("merge", parents=[common], help="合并已有缓存并输出书籍文件")
    add_book_args(p, with_packs=True)
    p.set_defaults(func="merge")

    p = sub.add_parser("run", parents=[common], help="全流程：TXT 源 + 目录 + 补缺 + 合并输出")
    add_book_args(p, with_packs=False)
    p.add_argument("--no-packs", action="store_true", help="跳过整本 TXT 源，只走网页")
    p.set_defaults(func="run")

    return parser


def apply_book_url(ctx: Context, raw: Optional[str], keys: Sequence[str]) -> None:
    """把 --book-url 注入站点运行时配置；支持 URL 或 site=URL,site2=URL2。"""
    text = (raw or "").strip()
    if not text:
        return
    sites = ctx.cfg.setdefault("sites", {})
    multi = re.match(r"^[\w\-]+\s*=", text) is not None
    if multi:
        for part in text.split(","):
            part = part.strip()
            if not part:
                continue
            if "=" not in part:
                raise ConfigError("--book-url 多站点写法：site=URL,site2=URL2")
            key, url = part.split("=", 1)
            key = key.strip()
            if key not in sites:
                raise ConfigError(f"未知站点：{key}")
            sites[key]["book_url"] = url.strip()
        return
    if len(keys) != 1:
        raise ConfigError("只给 URL 时需同时指定单个站点；多站点请用 site=URL 形式")
    key = keys[0]
    if key not in sites:
        raise ConfigError(f"未知站点：{key}")
    sites[key]["book_url"] = text


def resolve_out_dir(raw: Optional[str]) -> Path:
    if raw:
        value = os.path.expandvars(os.path.expanduser(str(raw).strip()))
        return Path(value).expanduser().resolve()
    return Path.cwd().resolve()


def parse_formats(raw: Optional[str], cfg: Dict[str, Any]) -> List[str]:
    if raw:
        items = [x.strip() for x in raw.split(",") if x.strip()]
        return items or ["txt"]
    items = (cfg.get("output") or {}).get("formats") or ["txt"]
    return [str(x).lower() for x in items]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 2

    get = lambda name, default=None: getattr(args, name, default)  # noqa: E731

    config_path = Path(get("config") or (SCRIPT_DIR / DEFAULT_CONFIG)).expanduser().resolve()
    out_dir = resolve_out_dir(get("out_dir"))
    log = Logger(quiet=bool(get("quiet", False)), verbose=bool(get("verbose", False)))

    try:
        cfg = load_config(config_path)
    except ConfigError as e:
        log.warn(str(e))
        log.warn("可以从随附的 sites.json 复制一份再改；或用 -c 指定路径")
        return 1
    cfg["_path"] = str(config_path)

    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.warn(f"无法创建输出目录 {out_dir}：{e}")
        return 1

    ctx = Context(
        cfg, out_dir, log,
        workers=get("workers"), delay=get("delay"),
        timeout=get("timeout"), retries=get("retries"), ua=get("ua"),
    )

    func = args.func
    try:
        if func in ("scan", "fetch"):
            apply_book_url(ctx, get("book_url"), [args.site])
        elif func in ("merge", "run"):
            apply_book_url(ctx, get("book_url"), list(args.sites or []))
        if func == "search":
            keys = [x.strip() for x in (args.sites or "").split(",") if x.strip()]
            return cmd_search(ctx, args.keyword, keys, probe=bool(args.probe), limit=args.limit)
        if func == "doctor":
            return cmd_doctor(ctx, net=bool(get("net", False)))
        if func == "list":
            return cmd_list(ctx)
        if func == "scan":
            return cmd_scan(ctx, args.site)
        if func == "compare":
            return cmd_compare(ctx)
        if func == "fetch":
            try:
                spec = ChapterSpec.parse(args.chapters)
            except ValueError as e:
                log.warn(str(e))
                return 2
            return cmd_fetch(ctx, args.site, spec, args.force)
        if func == "pack":
            return cmd_pack(ctx, args.sites, args.force)
        if func == "merge":
            try:
                spec = ChapterSpec.parse(args.chapters)
            except ValueError as e:
                log.warn(str(e))
                return 2
            return cmd_merge(
                ctx, args.sites, spec,
                use_packs=bool(args.packs), force=args.force,
                formats=parse_formats(get("formats"), cfg),
                title=args.title, author=args.author,
            )
        if func == "run":
            try:
                spec = ChapterSpec.parse(args.chapters)
            except ValueError as e:
                log.warn(str(e))
                return 2
            return cmd_run(
                ctx, args.sites, spec,
                use_packs=not args.no_packs, force=args.force,
                formats=parse_formats(get("formats"), cfg),
                title=args.title, author=args.author,
            )
        parser.print_help()
        return 2
    except KeyboardInterrupt:
        log.warn("已中断（已抓取的章节已保存到缓存，重跑会续上）")
        return 130
    except (ScrapeError, ConfigError) as e:
        log.warn(str(e))
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:  # 管道给 head/less 时提前关闭
        sys.exit(0)
