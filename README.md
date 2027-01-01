# novel_scraper.py 使用说明（v2.1）

多站点小说抓取 / 合并工具。**站点规则全在 `sites.json`，脚本零站点硬编码**；输出位置每次用 `-o` 指定。

v2.1 在 v2 之上加了三件事：**CSS 选择器**（直接吃 so-novel 那样的规则）、**按书名搜索**（`search`，自动挑最全的源）、**规则导入器**（`import_rules.py`）。

## 三步拿到一本书

只要 Python 3.8+，零第三方依赖（Windows 上把下面命令里的 `python3` 换成 `python`）。

```bash
git clone https://github.com/ma-aon/novel-scraper.git && cd novel-scraper

# 1) 搜：给书名，看哪些站在收录、各有多少章，末尾直接给出「最全书源」和下一步命令
python novel_scraper.py search "没钱修什么仙" --probe

# 2) 抓：把上一步给出的命令原样粘贴，一条命令跑完 抓取 → 补缺 → 合并
python novel_scraper.py run <站点标识> --book-url <书籍页地址> -o "D:/小说/书名"
```

产物在 `-o` 目录里：`书名（作者）.txt`（utf-8-sig，记事本/手机阅读器直接打开）；加 `--formats txt,md` 连 Markdown 一起出。中断按 Ctrl+C，重跑同一条命令会接着上次的缓存继续。

> `search` 不带 `--sites` 时会依次问 23 个站，死站要重试，全程可能几分钟；只想快就用 `--sites bqginfo,yeuduskcom,d8zwcom` 指名几个已验证能用的站。

## 搜不到这本书怎么办

1. **关键词瘦身**：去掉「？」「（完结）」「最新章节」这类尾巴，只留 2–6 字正文关键词，再搜一次。
2. **只看活着的站**：`python novel_scraper.py list` 的「启用」「可搜索」「体检」三列；也可以 `search "书名" --sites bqginfo,yeuduskcom` 指定站点。
3. **跳过搜索直接抓**：在浏览器里搜到该书在某个站点的书籍页，复制地址，直接 `run <站点标识> --book-url <地址>`——不需要 `search` 先成功。
4. **确认不是自己的问题**：`python novel_scraper.py doctor --net`（网络/站点是否还活着）；`doctor` 只读本地，不联网。
5. **换书源**：`list` 里没有合适的站，就按 `CONTRIBUTING.md` 加一个源，或等 `sync-rules` 每周从上游同步规则。

## 文件组成

| 文件 | 作用 |
|---|---|
| `novel_scraper.py` | 主脚本，纯标准库，无第三方依赖（Python 3.8+），2300 行左右 |
| `sites.json` | 站点配置：4 个手写站 + 23 个从 so-novel 导入的书源 |
| `import_rules.py` | 把 so-novel 规则（`bundle/rules/*.json`）转成本工具的站点配置 |
| `.rules/` | so-novel 规则原件（4 个 json，共 28 条书源），导入器的输入；规则来源与许可见 `.rules/NOTICE` |
| `README.md` | 本说明 |

## 两种用法

**A. 老书（已在 `sites.json` 里写死目录地址）**

```bash
python novel_scraper.py list
python novel_scraper.py run -o D:/小说/某本书 --formats txt,md
```

**B. 新书（只知道书名）**

```bash
# 1) 搜：在哪几个站收录了、各有多少章
python novel_scraper.py search "斗破苍穹" --probe

# 2) 抓：拿最全那本书页地址，一条命令跑完
python novel_scraper.py run yeuduskcom --book-url http://www.yeudusk.com/book/873290/ -o D:/小说/斗破苍穹
```

`--probe` 会顺手打开每本书的详情页数目录章数，末尾直接给出「最全书源」和下一步命令（书名、作者也会从书籍页 `og:novel:*` 自动取）。

## 命令参考

| 命令 | 说明 | 常用参数 |
|---|---|---|
| `list` | 列出站点、目录模式、优先级、TXT源、可搜索、是否启用、体检分数 | — |
| `doctor` | 自检：Python 版本、配置规则完整度、输出目录可写；`--net` 顺带测网络 | `--net` |
| `search <书名>` | 在各站搜索，定位书籍页 | `--probe`（数章数）、`--sites a,b`、`--limit N` |
| `scan <site>` | 只扫目录，输出章数/范围/缺口/重复 | `--book-url` |
| `compare` | 扫全部**启用**站点并列成表格 | — |
| `fetch <site>` | 抓指定章节到缓存 | `--chapters`、`--book-url`、`--force` |
| `pack [site...]` | 下载站点提供的整本 TXT 源 | `--force` |
| `merge [site...]` | 合并缓存 + 已下载的 TXT 源并输出 | `--packs`、`--formats`、`--title`、`--author` |
| `run [site...]` | 全流程：TXT 源 → 扫目录 → 按优先级补缺 → 合并输出 | `--no-packs`、`--chapters`、`--book-url`、`--formats` |

全局选项可放子命令前或后：

| 选项 | 说明 |
|---|---|
| `-o, --out-dir DIR` | 输出目录，默认当前目录（支持 `~`、多级自动创建） |
| `-c, --config FILE` | 配置文件，默认脚本同目录 `sites.json` |
| `-w, --workers N` | 并发线程数（默认 4） |
| `--delay SEC` | 相邻请求最小间隔（默认 0.4，全局限速） |
| `--timeout / --retries / --ua` | 超时、重试次数、UA 覆盖 |
| `-q / -v` | 静默 / 详细日志 |

`--chapters` 语法：`all`、`12`、`1-20`、`1-20,731`、`100-`（100 到末章）、`-50`（开头到 50）。

`--book-url` 两种写法：单站点直接给 URL；多站点用 `bqginfo=https://…,d8zwcom=https://…`。

## 书源清单（2027-01-01 实测）

27 个书源分档（2027-01-01 实测）：

- **可直接用**（`enabled:true`、配置齐全）：4 个 —— `deqixss` / `sudugu` / `bqquge` / `cuibook`
- **可搜索、目录规则待修或站点已失效**：19 个
- **不适用**（正文由 JS 渲染、需签名或本地演示站）：4 个
- 分数与最近验证时间见 `list` 的「体检」列（`scripts/probe_sources.py --write` 写入）

原来 4 个手写站（本书 831/831 那次用的）：得奇、速读谷、笔趣阁 `bqquge`、催更。**配置未改动**。

从 so-novel 导入的 23 个书源里，实测**搜索 + 目录 + 正文都能跑通**的有 4 个：

| 标识 | 站点 | 实测 | 特点 |
|---|---|---|---|
| `bqginfo` | 笔趣阁info | 《说好体验人生…》481/489，《凡人修仙传之鸿蒙道种》257 章 | 详情页即完整目录，章内带分页 `#linkNext`，需自动续抓 |
| `d8zwcom` | 第八中文网 | 《凡人修仙传仙界篇》1359/1394 章 | 目录分页（每页约 100 章），偶发 502/520，靠重试兜 |
| `yeuduskcom` | 阅读库 | 《斗破苍穹》1598/1623 章 | 目录一次给全，正文质量好 |
| `biquge365net` | 笔趣阁365 | 《斗破苍穹之炎帝飞升》989/1059 章 | 搜索 GET 参数简单 |

能搜到但目录规则还要修：`0xsnet`（列表选择器失配）、`fsshucom`（书号正则不匹配）、`ujxsworg`、`xbiqugeinfo`（目录页超时/失败）。搜索返回 0 条：`shuhaigenet`、`ibiqugunet`、`linovelibcom`（站内搜索页已改版）。直接 403/超时/需签名的：`xhytdcom`、`dongtanxscom`、`mcxsla`、`99wxinfo`、`xbiquwkcom`、`69shubacom`、`101kkscom`、`dxmwxorg`、`xtxxs9com`、`quanben5com`、`127001`（本地演示站）。

导入时**自动跳过 5 个**：顶点小说、96读书、笔趣阁52、少年小说网、笔趣阁中文网——它们的正文是 JS/`base64` 解密出来的，本脚本不跑 JS，抓不到。

> 导入的站点默认 `enabled:false`：它们都要先知道「这本书在该站的页面」，不适合无参批量 `run`。用的时候显式点名（`run bqginfo --book-url …`）即可，不需要改 `enabled`。想让某站进 `compare` 批量对比，再把它改成 `true`。

## 输出目录结构

```
<你指定的目录>/
├─ 书名（作者）.txt        # utf-8-sig，记事本/手机阅读器直接开
├─ 书名（作者）.md         # --formats md
├─ 书名（作者）.json       # --formats json
├─ manifest.json          # 章数、范围、缺章、各来源贡献
├─ catalog/<site>.catalog.json   # 目录快照（下次免重扫）
└─ cache/<site>.page.json        # 网页章节缓存（断点续跑）
   cache/<site>.pack.json        # 整本 TXT 解析缓存
```

中断（Ctrl+C）后重跑同一条命令即可续上，已抓的章节不重复请求。不同 `-o` 的缓存彼此独立。

## 配置字段

顶层：

| 字段 | 说明 |
|---|---|
| `book.title` / `book.author` | 默认书名作者，可被 `--title/--author` 覆盖；走 `--book-url` 时优先取书籍页元信息 |
| `output.formats` / `output.encoding` / `output.txt_header` / `output.author_in_filename` | 输出格式、编码（默认 `utf-8-sig`）、抬头、文件名 |
| `http.user_agent/timeout/retries/backoff/delay/workers` | 抓取参数 |
| `parse.min_chapter_chars` | 正文少于此字数视为失败 |
| `parse.chapter_words` | 章节标记字，默认 `章回` |
| `clean.drop_lines` | 广告行正则，**整行匹配**才删；站点下的同名配置是追加 |

站点（`sites.<标识>`）：

| 字段 | 说明 |
|---|---|
| `name / enabled / priority` | 显示名；是否参与批量 run/compare；合并优先级（越大越优先，TXT 源 +5） |
| `catalog.mode` | `links`（目录页有全部链接）/ `enumerate`（只露一部分，需枚举 id） |
| `catalog.url` | 写死的目录页地址 |
| `catalog.from_book` | `true`：目录就在书籍详情页上（配合 `--book-url`） |
| `catalog.url_template` + `book_url_re` | 由书籍页地址里的书号拼出目录页，如 `https://www.d8zw.com/{id}/index_1.html`、`(\\d+/\\d+)/` |
| `catalog.link_css` | **目录链接的 CSS 选择器**，如 `dl#newlist > dd > a` |
| `catalog.link_re` | 正则写法（与 `link_css` 二选一），命名组 `url`/`id`/`title` |
| `catalog.next_page_css` + `max_toc_pages` | 目录分页：下一页链接选择器与页数上限 |
| `chapter.content_css` | **正文容器 CSS 选择器**，如 `#booktxt`、`article.font_max` |
| `chapter.content_re` | 正则写法（第 1 组为正文 HTML） |
| `chapter.next_page_css` + `max_pages` | 章内分页：下一页链接选择器与页数上限 |
| `chapter.title_css` / `chapter.strip_title` / `chapter.min_chars` | 标题选择器、是否删正文里的 `<h1>`、按站最小字数 |
| `search.url`（含 `{q}`）/ `search.method` / `search.form` | 搜索接口；POST 用 `form` 传参 |
| `search.result_css` / `search.link_css` / `search.author_css` | 结果条目、条目内书名链接、作者选择器 |
| `search.cookies` / `search.encoding` | 需要 cookie 过 WAF 的站 |
| `packs[]` | 整本 TXT 源：`{url_template, params, encoding, timeout}` |
| `clean.drop_lines` | 该站额外的广告行正则 |

### CSS 选择器支持范围

`tag` / `*` / `#id` / `.class` / `[attr]` / `[attr=v]` / `[attr^=$=*==]`、后代（空格）、子元素（`>`）、相邻兄弟（`+`）、逗号分组、`:first-child` / `:last-child` / `:nth-child(n)` / `:nth-of-type(n)` / `:contains(文本)` / `:not(简单选择器)`。HTML 解析按浏览器习惯自动收口（`li/dd/td/p` 不闭合也认），脏页面能容忍。

**不支持**：`:has()`、`@js`/`@java` 变换、需要执行 JS 才能出内容的站（这类站点导入时会被标为「跳过」）。

## 导入 / 更新书源

```bash
python import_rules.py --download            # 先从 GitHub 拉最新的 so-novel 规则到 .rules/
python import_rules.py --dry-run             # 只看会导入什么，不写文件
python import_rules.py                       # 并入 sites.json（已存在的跳过）
python import_rules.py --only 笔趣阁info,第八中文网 --force
python import_rules.py --rules 某个规则.json --out 新sites.json
```

转换关系：`search.result→result_css`、`search.bookName→link_css`、`book.url→book_url_re`、`toc.item→link_css`、`toc.nextPage→next_page_css`、`chapter.content→content_css`、`chapter.nextPage→next_page_css`、`chapter.filterTxt→clean.drop_lines`（自动包成 `.*(?:…).*`，因为本工具是整行匹配）。

## 常见问题

- **`search` 全站 0 条**：站内搜索页改版，或需要 cookie/签名。改 `search.url`/`search.form`，或干脆跳过该站。
- **`目录规则未命中`**：`catalog.link_css` 失效。浏览器里对着目录链接「检查元素」抄一条选择器，改一行即可。
- **`目录地址由书籍 ID 拼成`**：该站配了 `url_template`，抓的时候要给 `--book-url`。
- **章数明显偏少**：目录分页没开。看目录页底部有没有页码，配 `catalog.next_page_css` + `max_toc_pages`。
- **章节偏短**：多半是章内分页，配 `chapter.next_page_css`（本工具会校验「下一页是不是同一章」再拼）。
- **大量 429 / 520 / 连接重置**：`--delay 1.5 --workers 2` 降速；52x 已按可重试处理，仍失败就换时段或换出口。
- **正文里混进域名水印**：把该行丢进 `clean.drop_lines`；脚本已内置「短、无中文、含点号的纯拉丁行判为水印」，也能兜住 `𝔹 𝑸 𝐆.𝐈n f 𝐎` 这类变形。

## 自检与测试

```bash
python novel_scraper.py doctor          # 只读本地：Python 版本、规则完整度、输出目录可写
python novel_scraper.py doctor --net    # 额外探最多 3 个候选站，全不通则 exit=1

pip install -r requirements-dev.txt     # 只在开发/改代码时需要
pytest                                  # 122 个用例，全程离线，不访问任何站点
```

CI（`.github/workflows/test.yml`）在 3.8 / 3.10 / 3.12 三个版本上跑同一套单测 + `doctor` + `list`，**不联网**；另有 `no-content` 闸门保证仓库里不混进正文。

## 合规提示

`sites.json` 里绝大多数是聚合盗版站，抓下来的正文都是有版权的作品。工具只做 HTTP 抓取与本地整理，请仅用于个人阅读，不要分发、上传或商用；站点随时可能改版或下线，规则需自行维护。
