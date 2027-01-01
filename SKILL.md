---
name: novel-scraper
description: 多站点中文小说抓取与合并。当用户要「下载/抓取/导出某本小说」「把几个书源合成一本」「看看哪些书源还有效」「新增或修复书源规则」时使用。纯标准库 Python（≥3.8），零第三方依赖，全部规则在 sites.json。
version: 2.1.0
license: MIT
runtime: python>=3.8
entrypoint: python3 novel_scraper.py
---

# novel-scraper

## 何时用我

用：抓一本指定的小说、把多站内容合成一本、检查/新增/修复书源规则、批量导出 TXT/MD。
不用：找书评/推荐、正版购买、需要登录或付费的内容、需要执行 JS 才能渲染的站点（本工具不跑 JS）。

## 30 秒决策树

```
1. python3 novel_scraper.py doctor            # 先自检，✗ 就先修，别急着抓
2. 用户给了书名、没给链接？
     python3 novel_scraper.py search "书名" --probe
     → 读最后一段「最全书源」拿到 站点标识 + 书籍页 URL
3. 抓：
     python3 novel_scraper.py run <站点> --book-url <书籍页> -o <用户指定目录>
4. 报告：章数、范围、缺章、各源贡献（manifest.json），不要只说"已完成"
```

老书（`sites.json` 里已写死目录地址的 4 个站）：直接 `run -o <目录>`，不用 `--book-url`。

## 命令与契约

| 命令 | 何时用 | 关键参数 |
|---|---|---|
| `doctor [--net]` | 每次接手先跑 | `--net` 附带连通性测试 |
| `list` | 看有哪些站、能否搜索、是否启用 | — |
| `search <书名>` | 只知书名，要定位书籍页 | `--probe` `--sites a,b` `--limit N` |
| `scan <站点>` | 只验目录，不抓正文 | `--book-url` |
| `compare` | 多站目录横比 | 仅对 `enabled:true` 的站 |
| `fetch <站点>` | 补指定章节 | `--chapters` `--force` `--book-url` |
| `pack [站点…]` | 下整本 TXT 源（最快路径） | `--force` |
| `merge [站点…]` | 用已有缓存出书 | `--packs` `--formats` |
| `run [站点…]` | 全流程 | `--book-url` `--chapters` `--formats` `--no-packs` |

公共选项：`-o 输出目录`（必给，模型不要默认写当前目录）、`-c 配置`、`-w 并发`、`--delay 限速`、`--timeout`、`--retries`、`--ua`、`-q`、`-v`。
`--chapters`：`all` / `12` / `1-20` / `1-20,731` / `100-` / `-50`。
`--book-url`：单站直接给 URL；多站写 `bqginfo=https://…,d8zwcom=https://…`。

## 输出契约

```
<out>/
├─ 书名（作者）.txt / .md / .json
├─ manifest.json   # chapter_count, range, missing[], source_totals, source_used
├─ catalog/<站点>.catalog.json
└─ cache/<站点>.page.json|pack.json
```

向用户汇报时必须读 `manifest.json`，给出：章数、章号范围、缺章清单、各来源贡献。**不要虚报完整度。**

## 退出码 → 该做什么

| 码 | 含义 | 处置 |
|---|---|---|
| 0 | 成功 | 读 manifest 汇报 |
| 1 | 抓取/配置错误 | 看 stderr 首行：规则失效→改规则；网络→降速重试或换源 |
| 2 | 参数错误 | 修命令，不要重试 |
| 130 | Ctrl+C | 已抓内容在 cache，重跑同命令即续 |

## 硬约束

1. **只写 `-o` 指定的目录**，不要在仓库里落成书、缓存、报告。
2. **默认并发 ≤4、`--delay` ≥0.4**；被 429/52x 打回来就降速，不要靠加并发硬顶。
3. **不猜站点结构**：规则失效就去看真实 HTML，改 `sites.json` 一行，再 `scan` 复验。
4. **不虚构**：抓不到就说抓不到，缺哪章就报哪章。
5. 内容仅供个人阅读，不要协助分发、上传或商用。

## 自更新书源

见 `prompts/update-sources.md`（含评分阈值、分支与合并流程）。体检脚本：`python3 scripts/probe_sources.py --write --json report.json`。
