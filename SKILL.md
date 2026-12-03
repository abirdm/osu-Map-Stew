# osu! 煲图

osu! 煲图（白饭砖家的图煲）—— An osu!standard improvement playbook. Pull a player's data with the `osu_snapshot`, `osu_best`, `osu_recent`, `osu_user`, `osu_collections`, `osu_status`, `osu_configure`, `osu_plan`, `osu_replay`, and `osu_export` tools, then use this framework to diagnose weaknesses and prescribe training. Respond in the player's language with a warm coach tone.

## Data tools

- `osu_snapshot` is the fastest first call: profile stats (incl. **ii** improvement indicator), top-100 S/A counts + avg accuracy + top 10, recent pass/fail + avg accuracy.
- `osu_best` shows top plays with star rating, BPM, AR/CS/OD, mods, rank, accuracy.
- `osu_status` reports whether credentials are ready (never reveals the client secret), plus default userId/mode. Call it first when a tool errors about missing credentials.
- `osu_configure` saves `clientId` / `clientSecret` / `userId` / `mode` to the profile AND to `osu_api_config.json` in the plugin data directory (dataDir, default `~/.osu-map-stew`); the other tools then use them as defaults. Each data tool also accepts a per-call `userId` / `mode` override. A bundle re-install wipes the profile config but NOT the json, so credentials self-heal.
- `osu_collections` reads the player's osu!lazer collections. Omit `name` to list all with counts; pass `name` (e.g. `Jump`, `A to S to SS`, `复指练习`) to list that collection's maps **with searchable `bid`**, BPM, star rating and AR. Prefer recommending maps from these collections over generic picks.
- `osu_plan` generates a training-table candidate list from `osu_maps_joined.csv` + `osu_shape.csv` + `collections.txt` in the plugin data directory (dataDir, default `~/.osu-map-stew`): filter by BPM / star / AR / OD / length ranges / **shape (JUMP/STREAM/FLOW)**, optional collection, optional "exclude already-S'd maps", returns `BID | 图名 | ★ | BPM | AR | OD | 时长 | 收藏夹` plus `shape` / `stream_pct_60` / `jump_pct_200` (null when unknown). shape 过滤依赖 `osu_shape.csv`（由 `scripts/calc_shape.py` 预计算，放在 dataDir）；没有 shape 数据的 BID 在按 shape 筛时直接跳过，不猜。Use it to build a daily table without hand-sorting.
- `osu_replay` parses `.osr` replays into diagnostics (see below). Single `file` = per-play detail (aim/timing/deciles/**待回看点 review_points**/**提神点 hotspots**); `dir` (defaults to `replayDir`: Windows `%APPDATA%\osu\exports`, else `<dataDir>/replays`) = session trend table + aggregate, and **auto-appends** the session summary to `metrics_history.jsonl` in dataDir. Pass `history: true` to read the cross-session trend instead of analyzing. It is the numeric layer; visual review is the player's own job (**OPP live replay preview** is the player's preferred tool, 2026-12-03; lazer built-in replay / danser as fallback). Note it cannot localize individual n50s — only aggregate counts and worst-aim points — so per-object judgement review must come from the preview tool.
  **B6 新增参数（2026-12-01）**：`warmup: N`（integer）把按时间序前 N 把标 `warmup: true`、其余 false（缺时间戳的把手不参与计数、不带 warmup 键）；**不传 = plays 不带 warmup 键，不猜**。`record: false` 跳过 history 追加（供测试 / 重分析），默认 true。批量 plays 每把新增 `time_iso`（头时间戳 → 本地 ISO，秒精度）、`attempt`（同图第几把，1 起，**仅本批次内**；时间戳缺失给 null）、`len_sec`（回放最后一帧时刻）；aggregate 新增 session_start/end/span_min/wall_min、warmup_plays、maps_unique、max_attempt（见下方字段表）。
- `osu_export` 一键导出 osu!lazer 回放（`realm-scores.exe`（可选、需自备，不随包分发） `export <realm> <输出目录>`，搬运 realm 登记的 .osr blob）+ 可选批量分析（`analyze` 默认 true）。**需先退出 osu!**（游戏运行时 realm 被独占锁；工具会查进程，lazer=osu!.exe / stable=osu.exe 在跑就拒绝导出）。增量水位存插件数据目录（dataDir）的 `osu_export_state.json`（`last_export_date` = 上次导出时的 UTC 日期，failed>0 时不推进、留待下次重试复制失败件）：**导出用水位过滤，分析默认按今天本地日期过滤**（避免把昨天已分析过的再计一遍）；`since`（YYYY-MM-DD）显式覆盖：**导出 = ≥该日的范围**（exe 按 UTC 日期过滤），**分析 = 仅文件名含该 UTC 日期子串的当天把**（不是范围）；`full: true` 忽略水位全量扫（去重靠 exe：目标文件已存在就跳过）；`outDir` 覆盖输出目录；`record: false` 透传给分析、跳过 history 追加。分析失败不推翻导出结果（返回 `analysis_error`）。**失败局流程（2026-12-02 实测通过）**：打崩 → 失败画面点 **save score**（F 级本地成绩进 realm，无 pp；No Fail 无失败画面）→ 成绩右键 **Export**（或 F2，库大时多按几次）→ `.osr` 落在 exports 目录，`osu_replay(file=…)` 可直接分析（指标不依赖 pass/fail）；**中途直接退出未 save 的导不出**，只剩 `osu_recent` 的 `passed:false`（个数/acc，无逐帧回放）。
  **口径注意：导出文件名日期是 UTC**（lazer 头时间戳也是 UTC，2026-12-01 已用 API created_at 核对：文件名 10_15 == API 10:15:07Z）。按本地今天过滤会漏掉本地 00:00–07:59 的把（其文件名日期是昨天）——凌晨场要用显式 `since` 补查。

## Replay diagnostics (`osu_replay`)

What the numbers mean and how to read them:

- **aim** (median / **p90** / **max** error in px and mm, plus % of hit-circle radius): tells you whether the CURSOR reaches the object.
  **Read the tail, not the median.** A good median with a fat tail = "normal movement is accurate, sudden large displacements overshoot" — i.e. a **快甩过冲**, not a general accuracy problem.（原写作 snap；此处指 aim style 的快甩，**不是查挂口径的 snap = 瞬移/自瞄**，两者别混。）
  Calibration from 2026-11-29 (same map, 3 plays): median held 0.37–0.41mm while max fell 2.96 → 1.72 → 1.39mm. The median showed *nothing*; only p90/max tracked the improvement.
  Therefore: **do NOT conclude "aim is not the bottleneck" from a good median.** p90 ≈ 2× median and max ≈ 3.5–8× median means the tail is the signal.
  (Old guidance in this file said "median < 15% of radius = aim is not the bottleneck" — that was falsified by the data above. Replaced.)
  Batch mode now carries `aim_p90_mm` / `aim_max_mm` per play and `aim_p90_median_px` / `aim_max_px` in the aggregate.
  **平均向量（2026-12-01 新增）**：每个 play 加 `mean_dx_mm` / `mean_dy_mm`（击打点减物件中心，右 / 上为正），review_points 每点加 `aim_dx_mm` / `aim_dy_mm`。读法：**均值≈0 且 max 大 = 快甩**（偶发大误差）；**均值稳定偏向一边 = 范围 / area 偏**，不是快甩。不是方向偏差就留空，别让程序自动生成「挪 area」建议。精度只到回放帧（~59Hz），别读到 0.1mm 以下。
  **iso 口径（2026-12-01）**：batch 单把另有 `aim_isolated`（只取离上一物件 ≥300ms 的 aim），用于排除流/近距离修正对尾巴的稀释；看密集图时对比 `aim_isolated.p90_mm` 与 `aim.p90_mm`。
- **timing** (mean offset / SD / **孤立音 UR** on "isolated notes" = objects ≥300ms after the previous one): the ONLY trustworthy per-note timing measurement from a replay. 孤立音 UR < 160 is decent, < 120 is strong.
  **但先看「孤立音有几颗」+ 这张图的 BPM**（`60000/BPM`）：150 BPM 的 1/2=200ms（丢）、1/1=400ms（留）；200 BPM 的 1/1=300ms（卡门槛）、1/2=150ms（丢）；220 BPM 连 1/1 都丢。所以**高 BPM 跳图上，孤立音 UR 只读到空隙里的慢音**，UR<120 不能读成「这张跳的时机没问题」；密集段时机仍测不到。
- **mean offset 怎么读**（2026-11-30 初测 44 把 → **2026-12-02 复测 204 把**）：
  先算**总体**再谈 offset。204 把（11-25~12-01）的 `mean_offset_ms` 中位 **+0.40 ms**、均值 **+0.52 ms**、SD 4.50（旧 44 把：−0.70 / −0.08 / 4.84，同向结论）。总体接近 0 → **不许建议改 audio offset**（`AudioOffset = -7.0` 与任何偏差都无关）。
  **旧结论「同图重复逐把向负漂 1–2ms」已降级**（2026-12-02 复测）：
  - 旧口径（同一天内同图）n≥3 共 12 组、mean −0.97 ms/把（t p=0.011）看似显著，但 **9/12 组跨 ≥20min 休息**（最长 13.8h）→ 主要是「一天内越晚越偏早」的时间效应，不是连续重复的肌肉记忆；
  - **紧密重复口径（≤20min 会话）n=5 组、mean −0.22 ms/把（p=0.56）→ 未复现**；同图重复不比同会话的新图更陡（配对差均 ns）；
  - 旧证据表有错：7 行里 **4 行（Confession/ILY/HeartAttack/Cynthia）按 offset 降序排、不是时间序**，Cynthia 真实方向**相反**（−6.0→−3.4，+2.6）→「七图独立复现」不成立；Colorful 第 5 把还从 −6.6 回升到 −2.9。
  - 仍成立的部分：会话内**后段比前 2 把偏早 −1.6ms**（12/15 会话，sign p=0.035），但 UR 散布不涨、后段 acc 反降 0.63pp → 弱时间/疲劳效应，不成稳定规律。
  诊断含义：看到同图后几把偏早，只能说「可能疲劳/时间效应」，**不要说「背图预判」**（机制未验证：肌肉-心理-心率无法分离，缺心率数据）；仍**不要改 offset**。
- **deciles**: aim median per 10% segment — a rising curve in the 60–80% zone flags endurance collapse, not skill.
- **review_points (待回看点)**: the top-N worst-aim objects + the hardest `hotspots` windows, each with `t_ms` / `t_sec` / `aim_px` / `aim_mm` / `x` / `y` and an **empty `class` field**. The player watches these moments in lazer and fills `class` with one of `read` / `skill` / `focus` (see 三失误分类). The tool only LOCATES; it never auto-classifies. 每点还带 `keys`（判定时刻按键位，0=没按）与 `hit_err_ms`（仅孤立音、±110ms 内匹配到按键才给值，密集段为 null）；`class` 仍留空由玩家填。
- **hotspots (提神点)**: top-N hardest ~4s windows (`start_sec`, `notes`, `density/s`, `avg_jump_px`). These are where focus allocation should kick in.
- **combo 的正确读法**：replay 解析出来的 `combo` 是**这一把实际打到的最大连击**，不是地图的 max combo。实测 `5445060`（osu! API `max_combo = 531`）：miss=5 那把 combo 391、miss=1 那把 288、0 miss 的 FC 那把 531。
  因此：① 不许拿 combo 和物件数直接相减算「掉了多少连」，要比就跟 osu! API 的 `max_combo` 比。② osu! 里 **100 / 50 判定不断连**，只有 miss 断连；slider 尾部/tick 漏收会断连但**不计入头部的 miss 统计**。③ 所以「连击损失 > miss 数」是正常现象，**不能据此推断 slider 收得不干净，更不能从 combo 反推 miss 数**。

Hard rules (verified empirically, do not "improve" on them):

1. Replay frames are sampled at ~59 Hz → this measures frame-level cursor/timing, NOT the 1000Hz tablet layer. Never claim to measure tablet jitter from a replay.
2. **Never localize individual misses from the key bitmask.** Players hold keys through sliders/streams, so "no new key-down near this object" is NOT a miss. Miss count comes only from the score header. (Edge heuristic over-counts misses ~10×.)
3. A mean offset near 0 with a high UR means the problem is DISPERSION (consistency), not a global audio-offset error — do NOT tell the player to change audio offset.
4. Systematic early on fast maps + late on slow maps = the player reads visually (approach circles) instead of the rhythm. Fix is listening, not offset.
5. **Never conclude "aim 不准" from eyeballing a replay.** Aim/accuracy are the *symptom*, not the cause (see 归因框架). Classify a bad moment as read / skill / focus only after the player has reviewed it.

## metrics_history.jsonl（dataDir）字段口径

每次批量分析追加一行（**追加在 JS 侧**；直接 CLI 跑 `osu_replay.py` 不写 history）。`osu_replay`（批量）与 `osu_export`（analyze≠false 时）共用同一追加逻辑；`record: false` 跳过追加。

| 字段 | 含义 |
|---|---|
| date | 追加日本地日期（YYYY-MM-DD） |
| session_id | 's' + 毫秒时间戳 |
| plays / objects | 本批把数 / 物件总数 |
| miss_rate / n100_rate | miss / 100 率（%） |
| ur_median / aim_median_mm / aim_p90_mm / aim_max_mm | 各把 UR 中位 / aim 中位的中位 / p90 的中位 / max 的最大（mm） |
| mods_breakdown | mod 分布（NM / mods:<位掩码>） |
| review_classes | read/skill/focus 比例，人工回看后填（初始 null） |
| session_start / session_end | 本批最早 / 最晚一把的开始时间（本地 ISO，秒精度）；无有效时间戳则 null |
| session_span_min | 首把开始 → 末把开始（分钟，round 1） |
| session_wall_min | span + 末把 len_sec/60（分钟，round 1） |
| warmup_plays | `warmup` 传入的热身把数 N；不传为 null（不猜） |
| maps_unique | 本批不同谱面 md5 数 |
| max_attempt | 本批同图最大把数；无有效时间戳则 null |
| api_pass / api_fail | osu! API **最近 50 条窗口**里 created_at 本地日期 == date 的 pass / fail 数；API 失败 / 无凭据为 null（绝不让分析失败）。**不是全天计数**：当天超过 50 把时早段滑出窗口 |
| peripheral_version | 外设配置串（config peripheralVersion / json peripheral_version）；未配置为 null |

批量 plays 每把新增：`time_iso`（头时间戳 → 本地 ISO；lazer = .NET ticks 自 0001-01-01、stable = Windows ticks 自 1601-01-01，都是 UTC，按量级判别纪元）、`attempt`（同图第几把，1 起，**仅本批次内**，时间戳缺失给 null）、`len_sec`（回放最后一帧 t/1000）、`warmup`（仅传了 `warmup` 才带：按时间序前 N 把 true 其余 false）。
**文件名日期是 UTC**：导出文件名括号里的日期与 `time` 字段是 UTC（2026-12-01 用 API created_at 核对），`time_iso` 才是本地时区。`since` 按文件名子串过滤，与本地日期有 8 小时边界差（见 `osu_export` 口径注意）。

## 归因框架 (DigitalHypno: every deficit masquerades as aim/accuracy)

A missed note or a 100 can come from a dozen different causes: misread the pattern, tapping stamina drained the shared energy pool, aim stamina, finger spam, lost focus, tension. Concretely, three behavioral classes (no rewind needed):

| class | 含义 | 典型信号 | 处理 |
|---|---|---|---|
| `read` | 误读：pattern 没映对动作 | 学过一次下次明显变好 | 慢放那段，刻意打，加速 |
| `skill` | 执行：读得懂但做不出 | 反复练仍不稳 | 换更简单的图 |
| `focus` | 走神/环境/紧张 | 跨很多图「莫名其妙」漏 | 停，休息 |

Use `review_points` to locate candidate moments, let the player classify them in lazer, then compute the read/skill/focus ratio across sessions (stored as `review_classes` in history). Never guess the class from the numbers alone.

## Form 主轴 (手型 = 选图 + 诊断的唯一硬标准)

- Form 和疲劳**反比**：图越超出你，手型越崩；手型越崩，越在往错误动作里刻肌肉记忆。所以「只打能全程保住手型的图」是选图第一判据。
- 手型崩的信号 = 光标开始画弧 / 按早按晚 / 快甩丢位。这比「痛」出现得更早，是更早的撤出信号（但红线永远优先）。
- aim form 两种：`fast flicking`（快甩）（打完立刻全速甩向下一颗）vs `bell curve`（落点 = 点击那一瞬，无突然变速）。**NM 用 bell curve**（落点=拍点）；**HD 用提前落位**（见 HD 盲区）。
- aim 三规则（最小移动 / 减独立动作 / **aim 到拍点**）：osu! 里「完美瞄准」不是越快越好，而是**把 aim 对齐节奏**——光标到达圆心的一刻 = 拍点。「tap 合拍」人人懂，「aim 合拍」没有直接反馈但错了一样被罚。
- **手姿排查（候选，已降级）**：khz（KZ）在 Tonehh 频道 Part.4 的口述称「打图手向上翘 ≥75° 会让前臂绷紧」；是「握笔打滑」「前臂无支点」之外的第三个前臂紧张排查方向（拍 10 秒左手看角度，成本极低）。[外部材料，本机未验证；本轮也没找到 khz 原句] **反证**：1HP（2025-03）称八年 2000+ 例里真腕管 <1%，多数是肌腱——所以「翘腕」不等于「已经是腕管」，别写成「腕管快车道」。

## Skill framework (DigitalHypno's flowchart)

Three in-game behaviors: **tapping (点击)**, **cursor/aim (移动)**, **reading (读图)**.

Core skills and their relationships:

- **排列解读 (pattern reading)** — the most important skill: decomposing a pattern into smaller playable pieces. Aim is almost entirely dependent on reading; fix reading before blaming aim.
- **手指控制 (finger control)** — using EITHER finger to start/end any pattern; train at LOW BPM first, do not rush to high BPM.
- **游标控制 (cursor control)** — controlling and stabilizing the cursor; includes **precision** (hitting circle centers, key for small CS / HR). Aiming for the center of every note = biggest margin of error AND keeps the cursor's next movement starting from a logical origin (the last note's center) → consistency.
- **稳定度 (consistency)** = 排列解读 + 手指控制 + 游标控制 combined. "Cannot string 0-miss together" is a consistency gap, not an accuracy gap.
- **准确度 (accuracy)** = 节奏感 (rhythm) + 排列解读 + 手指控制. 准确度 UR（全曲口径，非孤立音）: <100 is decent on simple maps, <80 is strong.
- **耐力 (stamina)** — physical (tapping/movement) and mental (tension). Stream stamina is separate from burst speed.
- **速度 (speed)** — reading speed (AR), tapping speed, movement speed. The efficient tapping technique is **forearm rotation (前臂旋转扭矩)**: rotating the forearm to renew momentum, not two fingers muscling independently; refined to the point it's barely visible. (Injury note: this offloads the fingers onto bigger muscles — a GOOD direction for forearm/wrist injuries — but it is a FORM change, not a setting change; see peripheral freeze.)
- **控制紧张 (tension control)** — nervousness appears when focusing on RESULT not PROCESS. Fix: hide UI (`Shift+Tab`), lower expectations, or idke's method (immediately replay when nervous).
  **Pattern-turn tension (2026-12-03, 本机实测)**: on a 140 BPM stream, the n50 clusters sat on **direction reversals (转弯)** — cursor drifting +1.0~1.2 mm on the turn, player confirmed the cause was **muscle tension at the turn**, not misreading. Class = `skill`/tension. Handle as tension (relax grip + exhale before the turn, eyes one object ahead), NOT as an aim-accuracy fix. Also: looping the same chart's segment trains *position memory* and does not transfer — rotate different stream charts instead.
- **避免出梗 (avoid mindblock)** — mindblock happens when a player stops reading and relies on memory; keep reading every attempt. DigitalHypno 2021 视频里的做法：change skin / (drastic) flip monitor / 故意当第一遍来读（逼大脑重新读）。注：「换 mp3」「先打更难的再回来」**不在这条视频里**，是外扩说法，别写成他的原话。

## Diagnosis playbook (turn data into a verdict)

1. **Consistency (0-miss)**: if top-100 A count is much larger than S count AND the A average accuracy is high (96%+), the player is "one miss away from S" — the gap is closing out the FC, not raw accuracy. This is the #1 gap; fix with low-star S-farming (0-miss).
2. **miss 数 vs 准确率的优先级**：实例 `5445060` 一把 97.98% acc 但 5 miss；把 5 个 miss 换成 300 → 99.42%。→ **S 的唯一障碍是 miss 数量，不是准度。** 因此诊断时先看 miss 绝对值，再看 acc；99% acc 仍可能是 A。另注：本案 4 把同图 miss 5→2→1→0（97.98%→99.04%→99.71%→99.42%），S 出现在第 4 把。**同图重复会收敛，但那是肌肉记忆，不迁移到新图**（依据 Tonehh《移动 Aim 指南 Part.1》的 individual-note-reading vs muscle-memory 区分）。所以「刷 S 线」和「通用瞄准线」必须分开记录，不许用前者证明后者。**同一张图 × 不同歌（2026-12-02）**：DigitalHypno《Long Stream Practice Maps》每个 BPM 是**同一张图案配 3 首歌**（`3445460/61/62` 坐标 hash 相同；150/160 组同理）。同 chart 不同歌实测可差 **7pp**（140：92.56 vs 85.37 首打，重打 89.07）——所以同 BPM 的三首是**重复测量，不是三个难度**；判门用三首均值，不要用单首。
3. **Reading**: check the top-100 mod distribution. 95%+ NM with 0 HD / 0 HR means AR10+/HD/HR are untested, not necessarily weak.
4. **Finger control**: single-tap vs alternation, stream baseline BPM, over-streaming (spiking 160→200 means the real baseline is the AVERAGE, not the spike).
5. **Tension**: recent fails at or below the player's level, or choking when close to FC.
6. **Efficiency (improvement rate)**: `ii` = expected playtime for your pp ÷ actual playtime (`expected = −12 + 0.0781·pp + 6.01×10⁻⁶·pp²` hours, community-fitted —— 出处 ferryhmm/oii：1 万名玩家的 playtime–pp 趋势线，`ii = 期望小时 / 档案小时`). `ii > 1` = improving faster than your cohort; `< 1` = slower. Caveat: 「老号 / 纯农场被罚」是**读法**、不是这条拟合的声明（扩展自己也把「推到某 pp 要多久」标成噱头），所以当参考信号、不当判决。(`osu_snapshot` computes it.)

## Training methodology (the rules)

- **Session protocol (tonehh + zintel)** — replaces the old "每张 ≤3 把":
  - Warm up on one NM stability map, played FULLY, no retry, no score-watching.
  - **Finish-and-submit rule (the general one)**: every attempt is finished and submitted. Only a break in the opening seconds may be replayed (once). Nothing else — "this run looks bad", "no chance at S" — justifies quitting.
  - **500-combo variant (long maps only)**: the "already invested" mark is ~500 combo — on maps whose max combo is well above 500, once past it you must finish. **Short maps (max combo ≲500) have no such mark; the rule there is simply "finish and submit".** Never cite "this map can't reach 500 combo" as a reason to quit.
  - **Play through and submit** every attempt (unless the opening-seconds break): don't quit a map mid-run because "this run looks bad" — a dropped run is a lost benchmark.
  - **Beat your recent local, not your top local.** Compare the last local score's combo / acc / miss against today's run; the top score is a stale peak, the recent one reflects now. "打时不看，打完看 local 复盘."
  - Focus allocation: autopilot easy sections, explicitly re-focus just before the hotspots.
  - Squeeze good days, quit bad ones. Probe today's online skill before committing.
- `Shift+Tab` to hide UI (combo/acc/progress) during the run; focus on process, not result.
- 吊双化: alternate fingers even on low density to unload the main finger (fixes 单双's "main-finger overpressure" and arm-dominant drift).
- Streams: hold the player's real baseline (e.g. 150–160 BPM), never spike; "streaming starts at 170" is terminology, not a target for an injured player. **UR-driven calibration**: UR above target → lower BPM; if not straining by the END of the map → raise BPM (one step, still within the cap). 补充（khz / KZ）[外部材料，未在本机验证]：**170 是分界线**——低于 170 属「交替耐力/指法区」，170+ 才是真正的串 BPM；**180 BPM 的死亡串耐力足以支撑 240 BPM 的串** → 不要按「要打 190 就必须练 190」去推。
- S-farm: 4.5–4.9★ 0-miss S is the foundation ("低星图专精"); FC ≈ 120–160pp and rebuilds the S ratio.
- **S 冲刺选图门：OD ≤ 8.0（工作假设）。** 300 判定窗 = `80 − 6·OD` ms，**以拍点为中心、是 ± 半窗**（OD 8.5 → ±29 ms、OD 8.0 → ±32 ms、OD 7.5 → ±35 ms）。OD 8.0↔8.5 只差 3 ms、且只差在**早那一侧**，比「同图重复把你推早 2–6 ms」的漂移还小，也小于孤立音 UR 的散布——**3 ms 本身解释不了** `2584022`（OD 8.5，4 把最好 2 miss、n100 4–6%）对 Kira（OD 8.0，n100 0.9%）的差距。OD≤8.0 继续当**工作假设**，措辞别写成「窗口少 3 ms 所以打不出 S」。**选 S 图按 OD 筛，不只看星数。**
- **S 主练时长门：≤ 100s**（只约束 S 主练阶段；aim 控制 / 跳 / 串 / 收尾阶段不受此限）。
- **同一张图两把之间至少隔 2 分钟。** 不是心理建议：mean offset 每把会漂 1–2 ms，连着打是叠加。实测 `2584022` 三把间隔约 2 / 2 / 4 分钟（图本身 90 秒，等于打完立刻重开），offset 从 −1.2 掉到 −6.6 ms，第 4 把 miss 从 2 反弹到 5。
  **同一张图本轮最多 2 把**（2026-12-03 实测：140 跑道图第 2 把 n100 16.6% / n50 7 → 第 3 把 18.8% / 10，间隔 40 分钟仍回退 2.2pp）。第 3 把起练的是位置记忆 + 疲劳，不是技能；要更多量就换图。
- **BPM 门已放宽（2026-11-30 用户决定）：瞄准 / S 冲刺类不设 BPM 上限。** 依据：瞄准精度与 BPM 无关（`787430` 150 BPM miss 率 1.65% vs `5445060` 200 BPM 1.45%，aim p90 25.3 vs 24.9 px）。**串仍守 ≤170**；跳的高 BPM 影响未测。禁止再用「150 主力 / 160 边缘 / 永不 170」去否掉瞄准类候图。
- Red lines (injury): 刺痛 / 麻木 / 握拳乏力 / 按压剧痛 → STOP. Health always beats scores. (Wrist-strengthening is a POST-recovery item, not during injury.)

## HD 盲区 (Hidden 挖掉反馈窗口)

Hidden 下物件靠淡出实现：`Fade 1→0 from t − 0.6×preempt to t − 0.3×preempt`（stable 原样移植，见 osu#22543）。AR>5 时 `preempt = 1200 − 150×(AR−5)`（wiki）。

| AR | preempt | 开始淡 | 打进时全透明 | 全盲窗 |
|---|---|---|---|---|
| 9 | 600 ms | 提前 360 ms | 提前 180 ms | 180 ms |
| 10 | 450 ms | 提前 270 ms | 提前 135 ms | 135 ms |

比「180 ms 全盲」更要紧的两层（旧写法只写了全盲窗）：

1. **接近圈在 HD 下整段都不出现**，不是最后 180 ms 才没有：ETA（何时该点）从物件出现起就开环，全盲窗只是「连圈身位置也没了」。
2. **圈身不是瞬间消失**：AR9 打进前 360–180 ms 圈身在淡出，位置反馈已在变差。把「正在消失」算进去，AR9 = 360 ms——150 BPM 占一个间隔的 **90%**，200 BPM 超过一拍。

Lazer 另有「只藏接近圈、圈身不淡出」的腰档（分数不进排名，见 wiki `Hidden_(lazer)`）——NM 与 HD 之间的过渡，**不能当排名练习**。

NM aiming is closed-loop (the approach circle gives live position + ETA + landing check until the tap); HD aiming is open-loop ballistic. So:

- **NM 练，HD 验**：build aim motor programs in NM (feedback teaches), verify in HD. HD is a diagnostic, not an aim trainer. Never do an HD-only period to "train aim".
- HD pure-aim (big jumps) collapses first because jump flight needs the very feedback HD removes, and jump errors don't reset (compounding). Streams survive because each note needs ~1–2 px of correction.
- Levers for HD aim: **arrive-early → freeze → tap on rhythm** (not "end flight at t=0"); **raise AR** (AR9→AR10 shrinks blind 180→135 ms); pair **NM→HD on the same map**. Lower BPM helps for the same arithmetic.
- Blind budget: 全盲段 `180ms / (60000/BPM)`（150 BPM 45%、200 BPM 60%）；含淡出段 `360ms / (60000/BPM)`（150 BPM 90%、200 BPM 超一拍）。

## Peripheral-switch protocol (14-day freeze)

After a tablet/area/polling-rate change, muscle memory resets ~1–3 weeks. Rules:

1. Change ONLY the peripheral. No area tweaks, no sensitivity changes, no filters, no skin/cursor changes, **no tapping-technique (form) changes** — a form change is not a setting change.
2. Judge progress by "same map ×3 attempts acc spread shrinking", not pp/rank/S count.
3. Week 1: expect −1 to −2pp acc and a lower S rate — it is transplant cost, not regression.
4. OTD area `X/Y` are the area CENTER (for a 152×95mm CTL-472, center = 76 / 47.5), not the top-left corner.
5. Post-freeze review: re-calibrate area by "reach all 4 corners, enlarge until you can still reach every corner" (width ≥ ~45 mm); forearm-rotation may be trialled on No-Fail + low-BPM maps with immediate rollback on any symptom.

## 串/跳判别 (spacing shape: star+BPM 分不出来)

工具：`scripts/osu_map_shape.py`（解析 .osu 命中物件，输出间距分布 + 时长加权主 BPM domB；脚本随包分发，`--csv` 指向 dataDir 里的 `osu_maps_joined.csv`）。

- 判据（2026-11-30 实测阈值）：`%>200px ≥ 25` → 跳图（JUMP）；`%<60px ≥ 40` → 串图（STREAM）；两者都低 → flow/混合（FLOW）。
- **全表预计算**：`python scripts/calc_shape.py --csv <dataDir>/osu_maps_joined.csv --out <dataDir>/osu_shape.csv`（相对插件目录；断点续跑，`--limit` / `--sleep` 可控）生成 `osu_shape.csv`（列：`BID,stream_pct_60,jump_pct_150,jump_pct_200,med_px,domB,shape`），`osu_plan` 的 `shape` 过滤读它。**阈值沿用 `%>200px≥25→JUMP`、`%<60px≥40→STREAM`**；判 JUMP 后仍须核对 slider_control（滑条头会误判，见下方已知局限）。
- 间距锚点 = 相邻物件（圆或滑条头）的欧氏距离，512×384 坐标系。
- 已测样本：
  - `5009901` Sidetracked Day：46.7% <60px / 13.3% >150px / 中位 82px → 串。
  - `5445060` Kira Kira Cut：70.7% >150px / 37.1% >200px / 中位 180px → 判 JUMP。
  - `1385399` ILY：36.3% >150px / 14.8% >200px / 中位 135px → 判 FLOW。
- **为什么需要这个工具**：star rating 和 BPM 对「串 vs 跳」完全不敏感。`5009901`（4.62★/188BPM）与 `5445060`（4.68★/200BPM）星数 BPM 几乎相同，手感完全相反。`5009901` 曾被按 star+BPM 误判为瞄准图，实际是串图。
- **已知局限**：间距锚点包含滑条头，所以滑条主导的图会被误判成跳。实例：`2995328` 量出 36.2% >200px，但技能画像 `slider_control 0.407`——它其实是滑条控制图。→ 判为 JUMP 后还须核对 slider_control。

## 主 BPM（domB）口径 —— 筛图一律用 domB

- `osu_maps_joined.csv`（dataDir）的 `BPM` 列**已重建为时长加权主 BPM（domB）**（2026-12-01）；`BPM_first` 列才是第一个 timing point（遇前奏变速会错）。
- 曾错例（已修）：`1403163` / `1204485` / `1734548`（三张 Heikousen）`BPM_first`=148、`BPM`（domB）=191；`4640449` / `2167013` `BPM_first`=163、`BPM`=202。重建后 `osu_plan` 按 `BPM` 列筛即用 domB，正确。
- 正确口径 = **时长加权主 BPM（domB）**，即 CSV 的 `BPM` 列 / `scripts/osu_map_shape.py` 输出里的 `domB` 列。**筛图一律用 domB（= CSV `BPM` 列）。**

## Map recommendation logic

- Target the FC-stretch zone (0.2–0.3★ above the player's comfortable S range), not uncontrolled overreach.
- For S-farm, prefer maps with low stream% and low jump%; classify by parsing hit objects (stream = consecutive notes with small spacing + regular short intervals; jump = large spacing).
- For EZ / low-AR reading practice, prefer **dispersed patterns with spacing small enough to read**; avoid continuous-jump grind maps; never memorize the map (that trains recall, not reading). Chunk-read the whole arrangement, don't single-split.
- Exclude maps already in the player's top-100; recommend specific difficulties by beatmap ID (searchable in-game).

## Key principles ("多练" decomposed)

1. Consistent practice + proper rest (over-training → injury). Sleep is part of muscle-memory consolidation; a broken sleep schedule stalls improvement.
2. Play at your level + push the comfort zone slightly (not permanent overreach).
3. Specialize in ONE skill for weeks/months, then rotate.
4. Intrinsic motivation; measure progress in small wins (combo up, acc up, beating your recent local), not just pp/rank.
5. Genuinely enjoy the game; progress follows enjoyment, not the reverse. "play more" is good advice only when you have no bad habits AND you're playing maps you can hold form on; otherwise it engrains the habit.

## Output templates

When the user asks for a report or a training plan, generate a Word document in this structure (the public package does **not** ship the old example `.docx` files — they carried a real player's data):

- **skill checkup report**: data snapshot → per-skill scoring table → verdict (top weaknesses) → prescription → map lists.
- **daily training table**: iron rules → daily flow (stages + time) → map roster grouped by aim/jump/stream/综合 → rotation table.

Fill in the current player's own data (pulled from `osu_snapshot` / `osu_best` / `osu_plan`), not the old examples' numbers.
