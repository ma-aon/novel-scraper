#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""书源体检：用固定书单，对每个站点跑「搜索 → 目录 → 首章」，打分并输出 JSON。

设计要点（给 AI 用，所以必须可复现、可比较、可机读）：
  · 书单是固定的（books.json），不用"随便找一本"，否则两次体检结果不可比
  · 每个站点只取"目录最全的那本书"，避免同人/续作干扰
  · 打分拆成可解释的四段：搜索 / 目录 / 正文 / 干净度
  · 输出纯 JSON，字段稳定；--write 才会回写 sites.json 的 verified 段

用法：
    python3 scripts/probe_sources.py                          # 全部可搜索站点，人读表格
    python3 scripts/probe_sources.py --json report.json       # 同上，另存 JSON
    python3 scripts/probe_sources.py --only bqginfo,d8zwcom   # 只查这几个
    python3 scripts/probe_sources.py --write                  # 把结果写回 sites.json
    python3 scripts/probe_sources.py --min-score 80           # 低于阈值时退出码 1（CI 用）

退出码：0 = 全部达到阈值；1 = 有站点不达标；2 = 参数/配置错误。
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import novel_scraper as ns  # noqa: E402

BOOKS_DEFAULT = ROOT / "books.json"
CONFIG_DEFAULT = ROOT / "sites.json"

# 打分权重，改这里就是改判据，prompt 里引用的数字必须与此一致
W_SEARCH, W_TOC, W_CONTENT, W_CLEAN = 20, 40, 25, 15
PASS, WARN = 85, 60
TITLE_MATCH = 0.9   # 同名书判据：低于这个相似度视为同人/续作，不算可用

# 只放"正文里几乎不会自然出现"的词；「天才」「本站」这类会误伤（斗破苍穹正文里全是"天才"）
AD_PROBE = ("本站", "请记住", "一秒记住", "无弹窗", "最新章节", "首发域名",
            "手打中", "笔趣阁", "www.", "http://", "https://", "广告")
PAGE_MARK_RE = re.compile(r"[（(]\s*第?\s*\d+\s*/\s*\d+\s*页?\s*[)）]")


PREFIX_RE = re.compile(r"^\s*[\[【(（][^\]】)）]{1,8}[\]】)）]")
SUFFIX_RE = re.compile(
    r"([\[【(（](?:完结|全本|连载|精校|校对|精排|txt|下载|无弹窗|合集|全集)[^\]】)）]*[\]】)）]"
    r"|最新章节|全文阅读|无弹窗|全集|完结)+$")


def norm(text: str) -> str:
    """书名归一化：剥掉站点的分类前缀（[玄幻]）、状态后缀（（完结））、书名号，只留字与数字。"""
    s = (text or "").strip()
    for _ in range(3):
        s = PREFIX_RE.sub("", s)
        s = SUFFIX_RE.sub("", s)
    return re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "", s).lower()


def title_ratio(query: str, title: str) -> float:
    """书名相似度：精确 1.0，包含按长度比折算，其余按编辑距离。"""
    q, t = norm(query), norm(title)
    if not q or not t:
        return 0.0
    if q == t:
        return 1.0
    # 包含关系按长度比例折算：多出来的字越多越可能是同人/续作，
    # 「斗破苍穹」vs「斗破苍穹之星辰天命」= 4/10 = 0.4，直接出局
    if q in t:
        return len(q) / len(t)
    if t in q:
        return len(t) / len(q)
    return difflib.SequenceMatcher(None, q, t).ratio()


def score_toc(count: int, expect: int) -> int:
    if not count:
        return 0
    if expect <= 0:
        return W_TOC // 2
    ratio = count / expect
    if ratio >= 0.95:
        return W_TOC
    if ratio >= 0.7:
        return int(W_TOC * 0.7)
    if ratio >= 0.3:
        return int(W_TOC * 0.4)
    return int(W_TOC * 0.2)


def score_content(chars: int) -> int:
    if chars >= 1200:
        return W_CONTENT
    if chars >= 800:
        return int(W_CONTENT * 0.8)
    if chars >= 500:
        return int(W_CONTENT * 0.6)
    if chars >= 200:
        return int(W_CONTENT * 0.3)
    return 0


def score_clean(ad_hits: int, page_marks: int) -> int:
    base = W_CLEAN if ad_hits == 0 else (W_CLEAN // 2 if ad_hits <= 2 else 0)
    return max(0, base - (5 if page_marks else 0))


def probe_one(ctx: "ns.Context", key: str, book: Dict[str, Any]) -> Dict[str, Any]:
    """单站单书：搜索 → 挑最全书页 → 目录 → 首章正文。"""
    t0 = time.time()
    out: Dict[str, Any] = {
        "key": key, "book": book.get("title", ""), "search_hits": 0,
        "book_url": "", "toc_count": 0, "toc_span": "-", "chapter_chars": 0,
        "ad_hits": 0, "page_marks": 0, "score": 0, "error": "",
    }
    try:
        hits = ns.site_search(ctx, key, book.get("title", ""))
        out["search_hits"] = len(hits)
        if not hits:
            out["error"] = "搜索无结果（接口改版或需 cookie）"
            return out
    except Exception as e:                                   # 网络/配置
        out["error"] = f"搜索失败：{type(e).__name__}: {str(e)[:60]}"
        return out

    # 先按书名筛「这本是不是原书」，再在合格者里挑目录最全的。
    # 只按章数挑会把同人续写选成原书（bqg.info 的斗破苍穹原书就排在搜索结果最后一个）。
    cands = []
    for hit in hits[:20]:
        ratio = title_ratio(book.get("title", ""), hit["title"])
        try:
            links = ns.collect_catalog_links(
                ctx, key, ns.catalog_url_from_book(ctx, key, hit["url"]))
            nums = sorted({n for n in (ns.chapter_number(t, ctx.chapter_words)
                                       for _, t, _ in links) if n is not None})
        except Exception:
            continue
        if nums:
            cands.append({"hit": hit, "ratio": ratio, "count": len(nums),
                          "span": f"{nums[0]}-{nums[-1]}", "links": links})
    if not cands:
        out["error"] = "目录规则未命中（link_css / link_re 需更新）"
        return out

    good = [c for c in cands if c["ratio"] >= TITLE_MATCH]
    pool = good or cands
    best = max(pool, key=lambda c: c["count"])
    out["title_match"] = bool(good)
    out["title_ratio"] = round(best["ratio"], 2)
    out.update(book_url=best["hit"]["url"], book_title=best["hit"]["title"],
               toc_count=best["count"], toc_span=best["span"])
    hit, count, span, links = best["hit"], best["count"], best["span"], best["links"]

    # 首章正文
    entry = ns.CatalogEntry(
        num=ns.chapter_number(links[0][1], ctx.chapter_words) or 1,
        title=links[0][1], url=ns.urljoin(hit["url"], links[0][0]), page_id="")
    try:
        chapter = ns.fetch_chapter(ctx, key, entry)
    except Exception as e:
        out["error"] = f"正文抓取失败：{type(e).__name__}: {str(e)[:60]}"
        return out
    if not chapter:
        out["error"] = "正文为空或过短（content_css 需更新）"
        return out

    text = chapter.text
    out["chapter_chars"] = len(ns.strip_ws(text))
    out["ad_hits"] = sum(text.count(k) for k in AD_PROBE)
    out["page_marks"] = len(PAGE_MARK_RE.findall(text))

    search_part = W_SEARCH if out.get("title_match") else W_SEARCH // 2
    out["score"] = (
        search_part + score_toc(count, int(book.get("expect_min") or 0))
        + score_content(out["chapter_chars"]) + score_clean(out["ad_hits"], out["page_marks"])
    )
    if not out.get("title_match"):
        # 站是活的，只是没有这本书（只有同人/续作）→ 最多 warn，不判死这个源
        out["score"] = min(out["score"], WARN - 1)
        out["error"] = out["error"] or (
            f"无同名书，最接近：{out.get('book_title', '')}"
            f"（相似度 {out.get('title_ratio')}）")
    out["elapsed"] = round(time.time() - t0, 1)
    return out


def verdict(score: int) -> str:
    return "pass" if score >= PASS else ("warn" if score >= WARN else "fail")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="书源体检：固定书单 → 搜索/目录/正文/干净度打分")
    ap.add_argument("--config", default=str(CONFIG_DEFAULT), help="站点配置")
    ap.add_argument("--books", default=str(BOOKS_DEFAULT), help="测试书单")
    ap.add_argument("--only", default="", help="只查这些站点（逗号分隔）")
    ap.add_argument("--max-books", type=int, default=1, help="每站最多试几本书（默认 1）")
    ap.add_argument("--timeout", type=float, default=12.0, help="单请求超时秒")
    ap.add_argument("--retries", type=int, default=1, help="失败重试次数")
    ap.add_argument("--min-score", type=int, default=0, help="低于此分则退出码 1（CI 用）")
    ap.add_argument("--json", default="", help="把报告写成 JSON 文件")
    ap.add_argument("--write", action="store_true", help="把分数回写 sites.json 的 verified 段")
    ap.add_argument("--quiet", action="store_true", help="只输出 JSON/汇总")
    args = ap.parse_args(argv)

    cfg_path, books_path = Path(args.config).expanduser(), Path(args.books).expanduser()
    if not cfg_path.exists() or not books_path.exists():
        print(f"缺少文件：{cfg_path} 或 {books_path}")
        return 2
    cfg = ns.load_config(cfg_path)
    cfg["_path"] = str(cfg_path)
    books = json.loads(books_path.read_text(encoding="utf-8"))
    books = books[: max(1, args.max_books)]

    log = ns.Logger(quiet=True, verbose=False)
    ctx = ns.Context(cfg, Path(tempfile.mkdtemp(prefix="probe-")), log,
                     timeout=args.timeout, retries=args.retries, workers=2)

    only = [x.strip() for x in args.only.split(",") if x.strip()]
    keys = only or [k for k in ctx.sites() if (ctx.site(k) or {}).get("search")]
    if not keys:
        print("没有可体检的站点（需要 search 段）")
        return 2

    rows: List[Dict[str, Any]] = []
    for key in keys:
        book = books[0]
        item = probe_one(ctx, key, book)
        item["verdict"] = verdict(item["score"])
        rows.append(item)
        if not args.quiet:
            flag = "同名" if item.get("title_match") else "近名"
            print(f"  {key:<14} {item['score']:>3} 分 {item['verdict']:<5} {flag} "
                  f"目录 {item['toc_count']:>4} 章  正文 {item['chapter_chars']:>5} 字  "
                  f"{item['error'] or '目录 ' + item['toc_span']}")

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "books": [b.get("title") for b in books],
        "thresholds": {"pass": PASS, "warn": WARN, "weights": {
            "search": W_SEARCH, "toc": W_TOC, "content": W_CONTENT, "clean": W_CLEAN}},
        "sites": rows,
    }

    if args.json:
        Path(args.json).expanduser().write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not args.quiet:
            print(f"\n报告：{args.json}")

    if args.write:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        for item in rows:
            site = raw.get("sites", {}).get(item["key"])
            if not site:
                continue
            prev = site.get("verified") or {}
            fails = 0 if item["verdict"] == "pass" else int(prev.get("fail_count", 0)) + 1
            site["verified"] = {
                "at": report["generated_at"], "score": item["score"],
                "verdict": item["verdict"], "book": item["book"],
                "toc_count": item["toc_count"], "fail_count": fails,
            }
            # 连续 3 次不达标自动停用，避免 run 时反复踩坑
            if fails >= 3 and site.get("enabled"):
                site["enabled"] = False
                site["note"] = (site.get("note") or "") + "［体检连续失败，已自动停用］"
        cfg_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not args.quiet:
            print(f"已回写 verified 段：{cfg_path}")

    summary = {}
    for item in rows:
        summary[item["verdict"]] = summary.get(item["verdict"], 0) + 1
    print(f"\n汇总：{summary}（阈值 pass≥{PASS} / warn≥{WARN}）")
    if args.min_score:
        bad = [r["key"] for r in rows if r["score"] < args.min_score]
        if bad:
            print(f"低于 {args.min_score} 分：{', '.join(bad)}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
