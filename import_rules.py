#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 so-novel 书源规则（bundle/rules/*.json）转换成 novel_scraper.py 的 sites.json。

so-novel 规则字段与本脚本字段的对应关系：

    so-novel                          →  本脚本
    ---------------------------------------------------------------
    name / url                        →  sites.<key>.name
    search.url（含 %s）               →  catalog 之外的 search.url（%s→{q}）
    search.result                     →  search.result_css
    search.bookName                   →  search.link_css（@js 变换丢弃）
    book.url（正则，抓书号）          →  catalog.book_url_re
    toc.url（含 %s）                  →  catalog.url_template（%s→{id}）
    toc.item                          →  catalog.link_css
    toc.nextPage                      →  catalog.next_page_css
    无 toc.url                        →  catalog.from_book = true（详情页即目录）
    chapter.content                   →  chapter.content_css
    chapter.nextPage                  →  chapter.next_page_css
    chapter.filterTxt                 →  clean.drop_lines（包成 .*(?:X).*）

用法：
    python3 import_rules.py                          # 读 .rules/，并入 sites.json
    python3 import_rules.py --rules DIR_OR_URL       # 指定规则目录或单个 json 链接
    python3 import_rules.py --download               # 先从 GitHub 拉一份规则到 .rules/
    python3 import_rules.py --only 笔趣阁info,第八中文网
    python3 import_rules.py --force                  # 覆盖已存在的同名站点
    python3 import_rules.py --dry-run                # 只看结果，不写文件
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
RULES_DIR = SCRIPT_DIR / ".rules"
CONFIG_PATH = SCRIPT_DIR / "sites.json"

RAW_BASE = "https://raw.githubusercontent.com/freeok/so-novel/main/bundle/rules/"
RULE_FILES = ["main.json", "rate-limit.json", "proxy-required.json", "cloudflare.json"]
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"


# ────────────────────────────── 工具 ──────────────────────────────
def site_key(url: str) -> str:
    """https://www.bqg.info/ → bqginfo"""
    host = (urlparse(url).netloc or url).split(":")[0].lower()
    host = host[4:] if host.startswith("www.") else host
    key = re.sub(r"[^a-z0-9]+", "", host)
    return key or "site"


def strip_transform(selector: str) -> Tuple[str, bool]:
    """去掉 so-novel 的 @js:/@java: 变换，返回 (纯 CSS, 是否丢弃了变换)。"""
    if not selector:
        return "", False
    hit = "@js:" in selector or "@java:" in selector
    base = re.split(r"@(?:js|java):", selector)[0].strip()
    return base, hit


def parse_data(data: str) -> Dict[str, str]:
    """'{searchkey: %s, searchtype: all}' → {'searchkey': '{q}', 'searchtype': 'all'}"""
    form: Dict[str, str] = {}
    for name, value in re.findall(r"([\w\-]+)\s*:\s*([^,}]+)", data or ""):
        value = value.strip().strip("'\"")
        form[name] = "{q}" if value == "%s" else value
    return form


def filter_to_drop_lines(txt: str) -> List[str]:
    """filterTxt 是「正文里任意位置命中」的正则，本脚本的 drop_lines 是 fullmatch，故包一层。"""
    if not txt:
        return []
    parts = [p.strip() for p in (txt or "").split("|") if p.strip()]
    if not parts:
        return []
    return [f".*(?:{'|'.join(parts)}).*"]


# ────────────────────────────── 转换 ──────────────────────────────
def convert(site: Dict[str, Any]) -> Tuple[str, Dict[str, Any], List[str]]:
    """把一条 so-novel 规则转成本脚本的站点配置。返回 (key, cfg, 提示列表)。"""
    notes: List[str] = []
    url = (site.get("url") or "").strip()
    key = site_key(url)
    cfg: Dict[str, Any] = {
        "name": site.get("name") or key,
        # 这类站点要先 search 定位书籍页（或 --book-url），不适合无参批量 run，故默认不启用
        "enabled": False,
        "priority": 40,
        "site": url,
        "hint": "先用 search 定位书籍页，或 scan/fetch 时加 --book-url",
    }
    comment = (site.get("comment") or "").strip()
    if comment:
        cfg["note"] = comment[:160]

    if site.get("needProxy"):
        notes.append("规则标注需要代理/海外 IP，国内直连可能失败")
    if site.get("ignoreSsl"):
        notes.append("规则要求忽略证书错误，本脚本不做证书降级")

    # ── search ──
    se = site.get("search") or {}
    if se.get("url"):
        link_css, dropped = strip_transform(se.get("bookName") or "")
        if dropped:
            notes.append("搜索书名选择器含 @js 变换，已丢弃变换只留 CSS（书名可能带前缀）")
        search: Dict[str, Any] = {
            "url": se["url"].replace("%s", "{q}"),
            "method": (se.get("method") or "GET").upper(),
            "link_css": link_css or "a",
        }
        if se.get("result"):
            search["result_css"] = se["result"]
        if se.get("data"):
            search["form"] = parse_data(se["data"])
        if se.get("author"):
            search["author_css"] = strip_transform(se["author"])[0]
        if se.get("encoding"):
            search["encoding"] = se["encoding"]
        cfg["search"] = search
    else:
        notes.append("无搜索规则，只能靠 --book-url 指定书籍页")

    # ── book url 正则 ──
    book_block = site.get("book") or {}
    book_re = (book_block.get("url") or "").strip()
    if book_re:
        cfg["book_url_re"] = book_re

    # ── toc → catalog ──
    toc = site.get("toc") or {}
    item_css, dropped = strip_transform(toc.get("item") or "")
    if dropped:
        notes.append("目录条目选择器含脚本变换，已丢弃")
    catalog: Dict[str, Any] = {"mode": "links"}
    if toc.get("url"):
        catalog["url_template"] = toc["url"].replace("%s", "{id}")
        catalog["book_url_re"] = book_re or r"(\d+)"
    else:
        catalog["from_book"] = True
    catalog["link_css"] = item_css
    if toc.get("nextPage"):
        catalog["next_page_css"] = toc["nextPage"]
        catalog["check"] = "目录带翻页，已开启自动翻页（上限 40 页）"
        catalog["max_toc_pages"] = 40
    cfg["catalog"] = catalog

    # ── chapter ──
    ch = site.get("chapter") or {}
    chapter: Dict[str, Any] = {}
    content_css, dropped = strip_transform(ch.get("content") or "")
    if not content_css:
        notes.append("没有正文选择器，无法抓正文")
    elif dropped:
        notes.append("正文含 @js/@java 解密变换，本脚本无法还原，该站跳过")
        chapter = {}
    else:
        chapter["content_css"] = content_css
        if ch.get("nextPage"):
            chapter["next_page_css"] = ch["nextPage"]
            chapter["max_pages"] = 12
        if ch.get("title"):
            chapter["title_css"] = strip_transform(ch["title"])[0]
    if chapter:
        cfg["chapter"] = chapter
    else:
        cfg["_unsupported"] = "正文规则不可用"

    drop = filter_to_drop_lines(ch.get("filterTxt") or "")
    if drop:
        cfg["clean"] = {"drop_lines": drop}

    if site.get("language"):
        cfg["language"] = site["language"]
    crawl = site.get("crawl") or {}
    if crawl.get("concurrency") or crawl.get("minInterval"):
        cfg["_crawl_hint"] = (
            f"建议并发 {crawl.get('concurrency') or '-'}，"
            f"间隔 {crawl.get('minInterval') or '-'}~{crawl.get('maxInterval') or '-'}ms"
        )
    return key, cfg, notes


# ────────────────────────────── 读写 ──────────────────────────────
def load_rules(path: Path) -> List[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        print(f"  ✗ {path.name} 解析失败：{e}")
        return []
    if isinstance(data, dict):
        data = data.get("rules") or data.get("data") or [data]
    return [x for x in data if isinstance(x, dict)]


def download_rules(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name in RULE_FILES:
        dest = target / name
        req = urllib.request.Request(
            RAW_BASE + name, headers={"User-Agent": DEFAULT_UA, "Accept": "*/*"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                dest.write_bytes(resp.read())
            print(f"  ↓ {name}  {dest.stat().st_size} 字节")
        except Exception as e:
            print(f"  ✗ {name} 下载失败：{e}")


def collect_rule_files(raw: Optional[str]) -> List[Path]:
    if not raw:
        return sorted(RULES_DIR.glob("*.json"))
    target = Path(raw).expanduser()
    if target.is_dir():
        return sorted(target.glob("*.json"))
    if target.is_file():
        return [target]
    return []


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="把 so-novel 书源规则转成 novel_scraper.py 的 sites.json")
    ap.add_argument("--rules", default=None, metavar="PATH", help="规则目录或单个 json（默认 .rules/）")
    ap.add_argument("--out", default=None, metavar="FILE", help="输出配置（默认脚本同目录 sites.json）")
    ap.add_argument("--download", action="store_true", help="先从 GitHub 下载规则到 .rules/")
    ap.add_argument("--only", default="", metavar="LIST", help="只导入这些站点名（逗号分隔，模糊匹配）")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的同名站点")
    ap.add_argument("--dry-run", action="store_true", help="只打印结果，不写文件")
    args = ap.parse_args(argv)

    if args.download:
        print("下载 so-novel 规则 …")
        download_rules(RULES_DIR)

    files = collect_rule_files(args.rules)
    if not files:
        print(f"没有找到规则文件（{RULES_DIR}/*.json）；先加 --download，或用 --rules 指定路径")
        return 1

    only = [x.strip() for x in args.only.split(",") if x.strip()]
    out_path = Path(args.out).expanduser().resolve() if args.out else CONFIG_PATH
    config: Dict[str, Any] = {}
    if out_path.exists():
        try:
            config = json.loads(out_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            print(f"配置文件解析失败：{e}")
            return 1
    sites = config.setdefault("sites", {})

    total = added = updated = skipped = unsupported = 0
    rows: List[List[str]] = []
    for path in files:
        rules = load_rules(path)
        for rule in rules:
            total += 1
            name = rule.get("name") or "?"
            if only and not any(o in name for o in only):
                skipped += 1
                continue
            key, cfg, notes = convert(rule)
            bad = cfg.pop("_unsupported", "")
            hint = cfg.pop("_crawl_hint", "")
            if bad or not cfg.get("chapter") or not cfg.get("catalog", {}).get("link_css"):
                unsupported += 1
                rows.append([name, key, "跳过", bad or "目录/正文规则不完整", ""])
                continue
            if key in sites and not args.force:
                skipped += 1
                rows.append([name, key, "已存在", "用 --force 覆盖", ""])
                continue
            status = "更新" if key in sites else "新增"
            sites[key] = cfg
            if status == "更新":
                updated += 1
            else:
                added += 1
            reason = "；".join(notes) if notes else ""
            rows.append([name, key, status, reason[:46], hint])

    width = max((len(str(c)) for r in rows for c in r), default=8)
    print(f"\n规则来源：{', '.join(f.name for f in files)}")
    print(f"合计 {total} 条：新增 {added}，更新 {updated}，已存在/过滤 {skipped}，不可用 {unsupported}\n")
    head = ["站点", "标识", "结果", "说明", "抓取建议"]
    print("  ".join(h.ljust(width) for h in head))
    print("-" * (width * 4 + 20))
    for r in rows:
        print("  ".join(str(c).ljust(width) for c in r))

    if args.dry_run:
        print("\n--dry-run：未写入文件")
        return 0
    out_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n已写入 {out_path}（sites 共 {len(sites)} 条）")
    print("下一步：python3 novel_scraper.py search 书名 --probe")
    return 0


if __name__ == "__main__":
    sys.exit(main())
