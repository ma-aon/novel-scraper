# CHANGELOG

格式参考 Keep a Changelog（简化版）；本仓库版本号只标到次版本。

## [Unreleased]

### Added
- pytest 测试骨架（122 个纯函数/CLI 用例，离线可跑）与 `requirements-dev.txt`
- 离线单测 CI：`.github/workflows/test.yml`（3.8 / 3.10 / 3.12 矩阵，不访问任何站点）
- `list` 输出「体检」列，读取 `sites.json` 的 `verified` 字段

### Fixed
- `doctor --net` 网络全不通时不再误报「可以干活」（改为 exit=1），并最多探 3 个候选站，任一可达即算通
- `doctor --net` 用错字段取站点地址：4 个手写站没有 `site` 字段，改为从目录/搜索/TXT 源里推导主机名
- `sanitize_filename` 规避 Windows 设备保留名（`CON`/`NUL.txt` → `CON_`/`NUL_.txt`）
- `_decode_body` 遇到损坏/截断的 gzip、deflate 数据改为原样返回，不再抛 `zlib.error`
- `search --probe` 末尾提示改成可直接粘贴的 `run` 命令（原来给的是只扫目录的 `scan`）

### Docs
- README 增「三步拿到一本书」「搜不到怎么办」，命令表补 `doctor`，书源改分档描述
- CONTRIBUTING 的合并规则与真实流程对齐（`no-content` + `test` 双检查，无自动合并机器人）
- `.rules/NOTICE` 补充上游来源与许可说明

## [2.1] - 2027-01-01

### Added
- CSS 选择器规则支持（`link_css` / `content_css` / `next_page_css`）
- `search` 命令与 `--probe`：按书名定位书籍页并挑最全书源
- `import_rules.py`：把 so-novel 规则转成本工具的站点配置
- 章内分页自动续抓（`#linkNext`）、目录分页、断点续跑缓存

## [2.0]

### Added
- 多站点合并、按优先级补缺、TXT 整本源（`packs`）
- `list` / `scan` / `compare` / `fetch` / `pack` / `merge` / `run` 子命令
