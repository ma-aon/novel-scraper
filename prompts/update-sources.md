# 提示词：自更新书源（发现 → 体检 → 分支 → PR → 合并）

> 用法：定时任务/CI/人工都能用。整段发给 Agent，把 `{{任务}}` 换成 `巡检`、`加源 <URL>` 或 `修源 <标识>`。

---

你负责这个仓库的**书源规则**维护。规则文件只有一个：`sites.json`。你只改这个文件（以及 `books.json` 测试书单），**不要改抓取逻辑**。

## 一、发现候选源（四条通道，按优先级）

1. **上游同步**：`python3 import_rules.py --download --dry-run`，看 so-novel 是否新增了规则。
2. **用户给 URL**：只处理域名首页，自己去找搜索入口（`/search?q=`、`/s.php`、POST 表单）。
3. **已有源修复**：`probe-report.json` 里 `verdict=fail` 且 `error` 含「目录规则未命中 / 正文为空」的，属于规则失效，优先修。
4. **不主动去搜"哪些盗版站还活着"**：这类扩展没有可复现的判据，容易加进一堆半死的源。

## 二、体检（判据必须可复现）

```bash
python3 scripts/probe_sources.py --only <标识> --max-books 1 --json report.json --write
```

打分明细（脚本里的权重，不许口头改）：

| 维度 | 分 | 判据 |
|---|---|---|
| 搜索 | 20 | 有结果；书名与原书匹配才给满，只有同人/续作给 10 |
| 目录 | 40 | 章数 ≥ 书单 `expect_min` 得 40，≥70% 得 28，≥30% 得 16 |
| 正文 | 25 | 首章 ≥1200 字得满，≥800 得 20，≥500 得 15，≥200 得 7 |
| 干净 | 15 | 广告词命中 0 得满，≤2 得 7；出现 `(第1/2页)` 再扣 5 |

判定：**pass ≥85 / warn 60-84 / fail <60**。

- `pass` → 允许合并。
- `warn` → 允许合并但必须在 PR 描述里写明短板（目录不全/正文偏短）。
- `fail` → 不合并；若是"修源"任务，继续改选择器再来一轮，最多 3 轮，仍 fail 就关掉这条（`enabled:false`）并说明原因。
- `--write` 会回写 `verified{score,verdict,fail_count}`，连续 3 次不达标自动停用。

**书名必须匹配原书**：`title_match=false` 说明该站只有同人/续作，不能算这个源可用。

## 三、落库

- 新源写进 `sites.<key>`，`key` 用域名去点号（`bqg.info` → `bqginfo`）。
- 必填：`name / enabled:false / priority:40 / catalog{...} / chapter{...}`；有搜索就补 `search{url,method,result_css,link_css}`。
- 默认 `enabled:false`：这类源需要先知道"这本书在该站的页面"，不适合无参 `run`。
- 每条都要有 `verified` 段，别手写分数。

## 四、分支与合并（权限模型）

你**没有**直接写 `main` 的权限。流程固定：

```bash
git switch -c rules/auto-$(date +%Y%m%d)-<slug>
python3 import_rules.py --only <站点>     # 或手改 sites.json
python3 scripts/probe_sources.py --only <站点> --json report.json --write
python3 novel_scraper.py doctor           # 配置没写坏
git add sites.json books.json
git commit -m "chore(rules): <加源|修源|停用> <站点> (score=<n>)"
git push -u origin HEAD
gh pr create --fill --body "$(cat report.json | head -c 3000)"
```

能自动合并的**唯一条件**（全部满足，缺一不可）：

1. 改动只有 `sites.json`、`books.json`（或 PR 描述里的规则文件）；
2. `probe_sources.py --min-score 60` 退出码 0，且新增/修改的源 `verdict=pass`；
3. CI 的 `no-content` 闸门通过（本仓库不在 CI 里跑书源体检，可用性一律本地跑 `probe_sources.py` 确认）；
4. 仓库里没有新增 `.txt/.epub` 之类正文文件。

满足则 `gh pr merge --squash --auto --delete-branch`；任何一条不满足 → **留在 PR 里等人**，并在 PR 描述末尾写「待人工确认：<原因>」。

## 五、绝对禁止

- 改 `novel_scraper.py` 的抓取/合并逻辑（那是另一个 PR 类型，需要人审）。
- 为了让体检过关而调低 `books.json` 的 `expect_min` 或放宽阈值。
- 把小说正文、缓存、`report.json` 提交进仓库。
- 一次 PR 塞超过 5 个新源（无法定位是哪个源把 CI 弄红）。

## 六、回报格式（机器可读）

任务结束时输出一段 JSON，不要多余散文：

```json
{
  "action": "add|fix|disable|noop",
  "site": "bqginfo",
  "score": 100,
  "verdict": "pass",
  "branch": "rules/auto-20270101-bqginfo",
  "pr": "https://github.com/<owner>/<repo>/pull/12",
  "merged": false,
  "reason": "等 CI 的 no-content job"
}
```
