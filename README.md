# osu! Map Stew（osu! 煲图）

一个 **DSH 插件 + skill**：把 [osu!api v2](https://osu.ppy.sh/docs/) 封装成 10 个面向模型的 `osu_*` 工具，让 Agent 能直接读玩家数据、按数字开训练表、拆回放，并配合 `SKILL.md` 里的教练手册做诊断。

## 工具

| 工具 | 用途 |
|---|---|
| `osu_user` | 玩家档案：pp、acc、排名、游玩次数/时长、总击打数、成绩等级分布。 |
| `osu_best` | 最佳成绩（含谱面星数、BPM、AR/CS/OD、mods、rank、acc）。 |
| `osu_recent` | 最近成绩，可含失败局。 |
| `osu_snapshot` | 一键体检：档案（含 ii 指标）+ top100 S/A 摘要 + 最近 pass/fail 摘要。 |
| `osu_configure` | 保存 `clientId` / `clientSecret` / `userId` / `mode`。 |
| `osu_status` | 检查凭据是否就绪（不泄露 secret）及默认 userId/mode。 |
| `osu_collections` | 读 osu!lazer 收藏夹，输出可复制的 `bid`、BPM、星数、AR。 |
| `osu_plan` | 按 BPM / 星数 / AR / OD / 时长 / shape / 收藏夹筛训练表候选。 |
| `osu_replay` | 解析 `.osr` 回放：aim / timing / UR / review_points / hotspots / 跨会话 history。 |
| `osu_export` | 从 osu!lazer `client.realm` 导出回放并可选批量分析（需自备 `realm-scores.exe`）。 |

## 安装

**方式一：npm 包（推荐，1.1.0 起可用）**

在 DSH 插件管理器里按包名 `osu-map-stew` 安装即可（入口名称随 DSH 版本可能不同，以你当前版本为准）。包的依赖只有 `@deepseek-ai/schemastery`，公开 registry 可直接拉取。

**方式二：本地目录**

从 GitHub clone 本仓库，在插件管理器里选择本地目录安装/链接；也可以下载仓库 zip 解压后选目录。

运行环境：插件本体跑在 DSH 自带的 Node 上（包声明 `engines.node >= 18`）；只有 `scripts/` 下的回放分析/工作台脚本需要你自己装 Python 3（PNG 快照额外需要 Pillow）。

```powershell
git clone https://github.com/abirdm/osu-Map-Stew.git
```

## 首次配置

1. 到 <https://osu.ppy.sh/home/account/edit#oauth> 新建一个 OAuth 应用（Application → New OAuth Application），scope 选 `public`，记下 **Client ID** 和 **Client Secret**。
2. 在任意会话里让 Agent 调用 `osu_configure`，传入 `clientId`、`clientSecret`，建议同时传 `userId`（你的 osu! 用户 id）和 `mode`（默认 `osu`）。
3. 用 `osu_status` 确认 `ready: true`。之后每个数据工具也可按次覆盖 `userId` / `mode`。

> **凭据安全**：`osu_configure` 会把凭据明文写入 **插件数据目录（dataDir）下的 `osu_api_config.json`**（同时也会保存到当前 profile 配置里，同样明文）。不要提交到 git、不要截图外传、不要贴进聊天记录；本仓库的 `.gitignore` 已排除该文件。怀疑泄露就去 osu! 账号页重置 secret。

## 数据目录（dataDir）

所有插件状态文件都放在 `dataDir`，默认 `~/.osu-map-stew`（Windows 即用户主目录下的 `.osu-map-stew`），可在插件配置里改 `dataDir`，或用环境变量 `OSU_STEW_DATA_DIR` 覆盖。插件不会往自身安装目录写文件（例外：`osu_configure` 会同时更新 profile 配置）；`osu_export` 的导出产物写到 `exportDir` / `outDir`（默认 `%APPDATA%\osu\exports`）。

| 文件 | 用途 | 是否必需 |
|---|---|---|
| `osu_api_config.json` | OAuth 凭据与默认 userId/mode（`osu_configure` 自动写）。 | 用 `osu_configure` 时自动生成 |
| `osu_maps_joined.csv` | 本地谱面索引，`osu_plan` 必需；`osu_collections <name>` 用它补 bid。 | `osu_plan` / `osu_collections(name)` 必需 |
| `osu_shape.csv` | 串/跳形态预计算表；按 shape 筛选时必需，缺省时 `shape` 列返回 `null`。 | 按 shape 筛选时必需 |
| `bid_override.csv` | 可选 BID 回退表（`name,beatmap_id`）；缺失时静默跳过。 | 可选 |
| `collections.txt` | osu!lazer 收藏夹导出文本（`=== 收藏夹: 名字 ===` 分节）。 | `osu_collections` 必需；`osu_plan` 缺省按空收藏处理 |
| `metrics_history.jsonl` | 批量回放分析的会话摘要，自动追加。 | 自动生成；缺失按空历史 |
| `osu_export_state.json` | `osu_export` 的增量水位，自动维护。 | 自动生成 |
| `maps/` | 回放分析时下载的 `.osu` 缓存，自动创建。 | 自动生成 |
| `.tmp/` | `osu_export` 子进程临时目录，自动创建。 | 自动生成 |

`osu_maps_joined.csv` 至少需要这些列：`BID, Artist, Title, Version, BPM, Stars, AR, OD, LengthSec, Status`（`BPM` 用时长加权主 BPM，`Status` 只保留 ranked/approved/loved）。`osu_shape.csv` 的列是 `BID,stream_pct_60,jump_pct_150,jump_pct_200,med_px,domB,shape`。

回放目录 `replayDir` 默认：Windows 为 `%APPDATA%\osu\exports`，其他平台为 `<dataDir>/replays`。也可用 `osu_replay` 的 `file` / `dir` 参数显式指定。

## 可选本地管线

这些功能需要你自己准备本地数据/工具，**包内不附带个人数据**。

### `osu_plan`：需要两张 CSV

`osu_maps_joined.csv` 需要你从自己的谱面库/API 生成（一行一个难度，列见上表），仓库不提供生成器。`osu_shape.csv` 可以用包里的脚本预计算（需要 Python 3 和网络，按 BID 下载 `.osu` 并缓存，支持断点续跑）：

```bash
python scripts/calc_shape.py --csv "<dataDir>/osu_maps_joined.csv" --out "<dataDir>/osu_shape.csv"
```

`.osu` 原文缓存落在 `<dataDir>/maps/`（脚本与插件共用同一个 dataDir；可用 `OSU_STEW_DATA_DIR` 覆盖，脚本也兼容把 `osu_api_config.json` / `osu_maps_joined.csv` 放在脚本祖先目录的旧布局）。

### `osu_replay`：需要 Python 3 和 `.osr`

分析走本机 Python 3（配置项 `pythonPath`；默认依次探测 `OSU_STEW_PYTHON`、DSH 内置 Python、`python3`/`python`）。把 `.osr` 放进 `replayDir`，或给 `osu_replay` 传 `file` / `dir`。批量分析会把摘要追加进 `dataDir/metrics_history.jsonl`。

### `osu_export`：需要自备 `realm-scores.exe`

从 osu!lazer 的 `client.realm` 导出回放需要一个独立的 realm 导出程序 `realm-scores.exe`，它**不随本包分发**，请自行编译或获取，然后：
- 用配置项 `realmScoresExe`（或环境变量 `OSU_STEW_REALM_EXE`）指向它，缺省找 `<dataDir>/realm-scores.exe`；
- 用 `realmPath` 指定 `client.realm`（默认 `%APPDATA%\osu\client.realm`）；
- 用 `exportDir` / `outDir` 指定导出目录（默认 `%APPDATA%\osu\exports`）。

导出前必须先退出 osu!（游戏运行时 realm 被独占锁）。该工具会检查 `osu!.exe` / `osu.exe` 进程，目前主要面向 Windows。

## 回放工作台（replay studio）

包内附带三个独立 Python 小工具（纯标准库 + 可选 Pillow），把整场 `.osr` 回放打包成**一个自包含的 HTML**，用来逐颗回看：

```bash
# 整场 → 单个 HTML（精确输入时间、逐帧步进、侧栏换把、最差 aim 点一键跳、逐物件判定条）
python scripts/replay_studio.py --dir "<导出目录>" [--since 2026-12-03] [--out studio.html]

# 起本地服务 + 浏览器（会先构建，再在 127.0.0.1 的可用端口打开）
python scripts/serve_studio.py [2026-12-03] [--songs "<Songs 目录>"]

# 单把回放 → HTML / PNG 快照（PNG 需要 Pillow）
python scripts/replay_view.py "<x.osr>" --at 30 --png 30 --pngout shot.png
```

- Windows 可直接双击 `scripts\studio.cmd`（自动找 Python：`%OSU_STEW_PYTHON%` → `py -3` → `python`）。
- 数据位置与插件一致：`--data-dir` > `OSU_STEW_DATA_DIR` > `~/.osu-map-stew`；`osu_api_config.json` 用来按需下载缺失的 `.osu`，缓存落在 `<dataDir>/maps/`，studio 自己的索引/产物在 `<dataDir>/studio/`。
- 歌声音频：`--songs`（可多次）> `OSU_STEW_SONGS`（`;` 分隔）> `osu_api_config.json` 里的 `songs_dir` > 常见安装位置。找不到就跳过音频，不影响回放本身。
- 音效（**可选，不随包分发**）：把你自己 osu! 皮肤里的 `key.ogg` / `note-*.ogg` 放到 `assets/sfx/`（或 `--sfxdir` 指向别处）即可，缺省时静默跳过。
- 生成的 HTML **不含凭据、不含本机绝对路径**。
- 局限同 `osu_replay`：帧级（约 59Hz）光标/时机，不定位单个 n50 之外的东西。

## 限制与免责

- 只读 osu! 公开 API（scope `public`），受 osu! 的 rate limit 约束；token 在进程内缓存。
- 回放帧率约 59Hz，只测帧级光标/时机，不测 1000Hz 数位板层；**不做逐物件 miss 定位**，miss 数只来自成绩头。
- 本项目与 osu! / ppy 官方无关，不是官方产品。
- `SKILL.md` 里的教练建议是训练参考，不构成医疗建议；出现刺痛、麻木、握拳乏力、按压剧痛等神经症状请立即停止并就医。
