# 贡献指南

## 两种 PR

| 类型 | 改什么 | 谁能合 |
|---|---|---|
| `chore(rules)` 规则变更 | 只动 `sites.json` / `books.json` | `no-content` 与 `test` 两个检查必过，再由维护者合入（当前无自动合并机器人） |
| 其他（脚本/CI/文档） | 其它文件 | 必须人工审 |

## 加一个书源

1. 找到书：搜索接口能返回书名+书籍页链接。
2. 字段照 `sites.json` 里 `bqginfo` 抄：`search`（可选）、`catalog`、`chapter`。
3. 体检必须过：

```bash
python3 novel_scraper.py doctor
python3 scripts/probe_sources.py --only <标识> --max-books 1 --json report.json
```

`score ≥ 85`（pass）才算可用；`60-84`（warn）可以合，但 PR 里要写清短板；`< 60` 不合。

## 常用选择器速查

| 目标 | 例子 |
|---|---|
| 目录链接 | `dl#newlist > dd > a`、`.book_list2 > ul > li > a` |
| 目录翻页 | `.pagination li.page-item.active + li > a` |
| 正文 | `#booktxt`、`article.font_max` |
| 章内分页 | `#linkNext` |
| 搜索条目 / 书名 | `div.book-coverlist` / `h4 a` |

浏览器「检查元素 → Copy selector」得到的串通常能直接填，但**必须**用 `scan`/`fetch --chapters 1` 复验，别只看代码。

## 提交规范

```
chore(rules): 加源 笔趣阁info (score=100)
chore(rules): 修源 零点小说 目录选择器失效
chore(rules): 停用 笔趣屋 (连续3次体检失败)
fix(scraper): 修正章内分页拼接
docs: ...
```

## 红线

- 不提交小说正文、缓存、体检报告。
- 不为过体检而调低 `books.json` 的 `expect_min`。
- 一个 PR 最多加 5 个源。
- 站点是聚合盗版站，仓库里只放**规则代码**，不存放内容。
