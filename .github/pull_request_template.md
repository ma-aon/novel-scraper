## 改了什么

- [ ] 加源 / 修源 / 停用（圈一个），站点：`<标识>`

## 体检（必须贴实测数字，不许写"应该没问题"）

```
python3 scripts/probe_sources.py --only <标识> --max-books 1
→ score=<n> verdict=<pass|warn|fail> 目录 <n> 章 正文 <n> 字
```

- [ ] `title_match=true`（确认抓的是原书，不是同人/续作）
- [ ] `python3 novel_scraper.py doctor` 通过
- [ ] 只改了规则文件（`sites.json` / `books.json`），没动抓取逻辑
- [ ] 没有把正文/缓存/报告提交进来

## 备注

短板、不稳定现象、来源（上游规则 / 用户提供 / 自己修）
