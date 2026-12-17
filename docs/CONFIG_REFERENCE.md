# 配置与输出模式

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 配置

见 `config.example.toml` 的 `[neko_wot]` 段：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `dry_run` | `true` | 只打 `[dry-run]` 日志，不推送 |
| `state_path` | `""` | 空 = 走协议默认路径 |
| `auto_scan` | `true` | v2.80：找不到游戏时是否扫描**本地固定盘**的常见目录（只接受 `GetDriveTypeW == 3`，整段 0.8 秒预算、单目录最多 2000 项、结果缓存 5 分钟）。关掉 = 跳过扫描段和内置常见路径，只查配置 / 启动器 `preferences.xml` / 注册表；`probe()` 会返回 `scan_skipped=true` 并写 note。面板「配置 → mod 安装」有同名开关 |
| `mod_auto_check` | `true` | 阶段 2（0.1.1）：打开面板「mod 安装」页时是否**自动查一次最新版**（只查不装）。`true` = 读发布源的版本索引（GitHub 一步：`releases/latest/download/latest.json` 稳定别名，302 到资产；Gitee 两步：OpenAPI 取 `tag_name` → 该 tag 的 `latest.json`），每个响应 ≤256 KB、单次超时 30 秒，有新版就在卡片顶部显示「发现新版 vX」+「更新」按钮；**不下载发布包、不写游戏目录、不安装**。`false` = 一个请求都不发（手动点「检查更新」照常可用）。脏值回落 `true` |
| `mod_channel` | `auto` | 阶段 2：mod 发布源渠道。`auto` = 先 Gitee 再 GitHub（谁通就用谁，`latest.json` 的 `urls[]` 由发布者保证两份一致）；`gitee` / `github` = 只认那一个源（那个源挂了检查就失败）。非法值回落 `auto`（赌一个源比两个都试更容易"永远检查失败"） |
| `wot_game_dir` | `""` | **游戏根目录**（阶段 1 新增，面板「mod 安装」页的「填入游戏目录」写的就是它）。空 = 不指定，按「启动器配置 → 卸载信息 / 注册表 → 盘符剪枝扫描 → 常见路径」自动找（v2.80 起启动器 `preferences.xml` 是首选精确来源）；自动找不准时（移动硬盘 / 绿色版 / 国服与外服两个客户端）填 `D:\Games\World_of_Tanks` 这种绝对路径。**两种用途都从它出发**：① 只读体检（读 `version.xml`、数 `res_mods\<版本>\scripts\client\gui\mods` 里的文件）；② 阶段 2（0.1.1）起，一键安装 / 更新 / 卸载 mod 的**写入根** —— 只写/删 `res_mods\<版本>\scripts\client\gui\mods` 下那 9 个 mod 文件 + `LICENSE.txt` + `mod_manifest.json`（共 11 项），写前备份、失败回滚、不删目录，其余目录一个字节都不碰。它本身**不**触发联网（联网只发生在「检查更新」和确认后的「安装」两步，可用 `mod_auto_check` 关掉自动检查）；也不启动游戏。脏值（非字符串 / 空白）当空串处理，不会让插件起不来；**不在**面板可写白名单里（自由文本路径不适合滑块/开关那套 schema，走 `set_game_dir` 动作写）。面板保存这个值时会先校验目录像不像游戏根（有 `version.xml` 或 `res_mods`）：不像就**直接报错、不写配置**；配置文件里手填的坏值不会被拒收，但体检会明确标出「配置的游戏目录无效、已回退自动查找」 |
| `poll_interval_s` | `0.25` | tick（1s）内的采样间隔 |
| `stale_seconds` | `5.0` | `ts` 超过这个时间就当游戏没在跑 |
| `min_gap_s` | `2.0` | 两句播报之间的全局最小间隔（被拦下的句子进排队，最多 3 条、时效 4 秒） |
| `output_mode` | `verbatim` | 台词怎么送出去（v2.12 起三模式，见下面「输出模式」一节）：`verbatim` = `respond` 出声，靠 metadata 里的推荐句+24 字上限+复述契约让 LLM **只复述**；`bubble` = `blind` + `["chat"]` 只弹气泡、不发声（0 token，不建 callback／不起 turn／不碰 TTS）；`llm` = `respond` 交给宿主 LLM 自由发挥（v2.8 及以前的行为）。非法值回落 `verbatim` + 启动 WARNING |
| `interrupt_enabled` | `true` | 打断开关（v2.12，见 [`SPEECH_TUNING.md`](SPEECH_TUNING.md) 的「紧急度分级」）：`true` = `critical` 档无视 `min_gap_s` 直发（`priority=90`）；`false` = `critical` 降为 `priority=50` 并进延迟队列，不抢话 |
| `idle_fill_s` | `10.0` | 距上次说话多少秒之后才允许 `info` 档补一句（`0` = 不做这道闸，`info` 档随时可填空，只受 `min_gap_s` 与队列拦；上限 `300`，越界裁剪；写错回退 `10.0`） |
| `info_channel` | `voice` | `info` 档（机制回执／开场白）走哪条通道：`voice` = 出声（TTS）；`bubble` = 只弹气泡、0 token、不发声。脏值回落 `voice` |
| `team_events_enabled` | `false` | 队伍事件（队友击杀 `enemy_killed` / 队友阵亡 `ally_killed`）要不要出声（v1.30）：`false` = 一句都不说（击杀播报只聚焦你自己的战果）；`true` = 只按 `info` 档报一句，不抢 `warning`/`critical` 的位置。脏值回落 `false` |
| `debug_log` | `true` | **决策日志**（v2.15，见 [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) 的「决策日志」一节）：`true` = 仲裁器每帧的候选/选中/丢弃原因/说出口/队列动作都写进 `N.E.K.O_Plugin_neko_wot_*.log`；`false` = 一行都不打（只影响这些 INFO 行，不影响播报）。脏值回落 `true`（排障优先） |
| `history_enabled` | `true` | **本地战绩账本**（v2.18 / C2）：每局一行写到 `%LOCALAPPDATA%\WoT_Copilot\neko_battles.jsonl`（只在本机、绝不上传，保留最近 500 局）。`false` = **不写不读、一个字节都不落盘** —— 同时"历史均伤"那档复盘和连败/连胜关怀一并失效（它们的数据源就是账本） |
| `recap_enabled` | `true` | **结算复盘分档**（v2.18 / C1）：结算那句按战况换说法（赢得很猛 / 赢了但搭进去一条命 / 输得可惜 / 输得太快 / 结果没看清只报事实）。`false` = 回到 v2.17 那句默认结算文案（关掉就完全回到老样子） |
| `idle_deep_s` | `60.0` | **二阶静默**（v2.18 / C4）：战斗中距上次说话超过这么多秒、且这一局还没用过 → 说一句"我在呢"这类**不依赖任何战况**的陪伴，一局最多一次。`0` = 关（关掉就完全安静）；上限 `300`，越界裁剪；写错回退 `60.0` |
| `speech_budget_per_battle` | `40` | **单局话术总量**（v2.18 / C8）：一局最多说多少句，超了**直接丢弃**（不排队）。`0` = 不限；上限 `500`；写错回退 `40` |
| `speech_burst_max` | `3` | **滑动窗上限**（v2.18 / C8）：任意 30 秒内最多几句。三类例外：① `critical`（阵亡/结算/着火/残血）**免窗但计入单局总量**；② 单发 `you_shot`（`free=True`，v2.36）**完全不占池**（不查窗、不记总量）；③ 整梭结果（`exempt_window=True`，v2.36）**免窗但计入单局总量**。`1~20`，越界裁剪；写错回退 `3`（要"完全放开"请把 `speech_budget_per_battle` 设 `0`，而不是把这里改成 0） |
| `hit_reaction_enabled` | `true` | **受击反应分档**（v2.19 / C5）：按 `you_damaged.delta / me.max_health` 分档（`<25%` 保持现有血量句 / `≥25%` 重话术 / `≥50%` critical 档）。`false` = 不做任何升级（仍说 v2.18 的血量句）。`max_health` 缺失或为 `0` → C5 **闭嘴**（不按 0% 猜） |
| `hit_reaction_level` | `quiet` | **受击档位**（v2.19 / C5）：`quiet`（默认，按路线图口径）= `≥25%` 重档 / `≥50%` critical；`full` = 阈值下移到 `15%` / `35%`（更敏感）。两档密度上限相同（同类冷却 `30` 秒（v2.65 起；之前 15 秒）/ 单局 `8` 句 / 15 秒内 `≥3` 下合并成一句）。脏值回落 `quiet` |
| `team_behind_tiers_enabled` | `true` | **劣势/残局细分**（v2.19 / C6）：`team_behind` 按差值分 `mild`（1~2）/ `big`（`≥3`）/ `endgame`（我方 `≤2` 且对方多 `≥3`），**每档一局最多一次**；任一计数缺失 → 闭嘴。`false` = 回到 v2.18 单句 |
| `battle_start_persona_enabled` | `true` | **开场人格化**（v2.19 / C7）：有可信本机账本时把开场句换成"今天第 N 局 / 本车均伤 / 本车打过几局"，**一局仍然只有一句**；v2.61 起"今天第 N 局 + 这台车"再分 **头一回开**（`day_vehicle_first`）/ **第 K 次**（`day_vehicle`）两档，且**日界 = 本地 08:00**（头天傍晚到次日凌晨的连续会话算同一场，跨零点不切日；`DAY_ROLLOVER_HOUR = 8` 写死、不做旋钮）。账本缺失/损坏/为空/关掉账本 → 通用开场句（绝不猜数字）。`false` = 永远通用 |
| `battle_start_average_enabled` | `false` | **开场「均伤 / 本车局数」两档**（v2.75，默认**关**）：`false` = `battle_start` **只跳过** `vehicle_average`（"这台车均伤 N，今天第 K 局。"）与 `vehicle_battles`（"这台车 N 局，今天第 K 局。"）两档，直接落到 `day_vehicle_first` / `day_vehicle` / `day` / mech / `with_vehicle` / `default`；⛔ **"今天第 N 局"这条线一个字都不跟着哑**。为什么默认关（2026-11-29 真机账本 156 局）：`dmg` 长期是 `null`（11-22 之前 0/N，11-28 才 12/47、11-29 2/5），同车样本极少，且口径与营地不同（我们只算伤害，营地是标伤）—— 念出来是误导；`true` = 恢复 v2.19 原行为（同车样本 `≥3` 局才说）。脏值回落 `false` |
| `track_break_enabled` | `true` | **断带/断轮双层**（v2.20 / P3）：只认 `you_hit.crits_count == 1` 且 `crits_devices` 含 `track`/`wheel`；`critical`（受损）→"履带伤了/轮子伤了"，`destroyed`（打断）→"履带断了/轮子断了"；`blocked=true`、`crits_devices=[]`、gun/turret 等非行走机构一律不说；15 秒内最多 2 句。`false` = 回到普通受击方向句 |
| `mech_opening_enabled` | `true` | **机制开场自述**（v2.20 / P3；v2.21 扩到 25 类）：`me.mech` 命中 25 个固定 key 时把开场句换成机制自述（9 类通用 + 16 类 XI 专属）；**C7 人格化优先**（两者都可用只出 C7）；`[]`/表外 key → 通用开场句。`false` = 永远通用（C7 不受影响） |
| `mech_switch_enabled` | `true` | **机制切换分档**（v2.20 / P3）：按 `mode_switched.mech` 的 `twinGun`/`dualGun`/`siege`/`autocannon`/`rocket` 选切入/切回话术；`unknown`/缺键 → 回到"战斗模式开了/切回普通了"；20 秒冷却与"只报人工切换"闸门不动。`false` = 回到现状三句 |
| `hit_direction_enabled` | `true` | **受击方位**（v2.22 / M1）：按 `wrap_pi(yaw + π - hull_yaw)` 算**相对车体**的方位，默认只分前 / 侧 / 后三档（`正前方挨了一下。` / `侧面挨了一下。` / `后边挨了一下。`）。`false` = `you_hit` 永远只说"挨了一下"，一个方位词都不带。⚠️ `you_hit.hull_yaw` 或 `you_hit.yaw`（`yaw_deg` 兜底）缺一个 → **自动闭嘴**（不拿 0 / 上一帧顶替） |
| `hit_direction_lr_enabled` | `true` | **左右八格**（v2.22 / M1；v2.27 起默认开）：`true`（默认）= 右前 / 右边 / 右后 / 左前 / 左边 / 左后（沿用原八格词）；`false` = 回到只分前/侧/后三档，一个左右词都不说。`+90 = 右手边` 已于 2026-11-08 用客户端代码 + 真实样本单边标定（`rel_deg > 0` = 右，见 [`SPEECH_FEATURES.md`](SPEECH_FEATURES.md) 的「M1 左右符号标定」）。判定按 `\|rel_deg\|` 分段，±180 附近不看符号 |
| `countdown_enabled` | `true` | **倒计时总开关**（v2.23 / M3）：`true` = 两个时间源各按自己的档位说话 —— `arena.time_left` 在（常规 15 分钟局）沿用 v2.22 的 `time_low`（≤60 秒一局一次，**不新增 120/30 档**）；`time_left` 缺位（前线局那个键**整局都没有**）才用 mod v1.40 的推导值 `arena.t_left`，120 / 60 / 30 三档各一局一次、最多 3 句。`false` = **两个源都不说倒计时**（`time_low` 也一起闭嘴）。脏值回落 `true` |
| `m4_reload_detail` | `true` | **装填细分**（v2.25 / M4；v2.28 起七档 + 事实型话术）：只读 mod v1.49 的 `state.me.gun`（**自己车**的弹鼓/自动装填机状态），七个边沿各一句：鼓内只剩最后一发 / 弹鼓打空（自动装填机）/ 鼓补满 / 换弹种 / 补弹中又开炮（有补偿 / 这一发白装 / 读不到）。只有 `me.gun` 存在且（`autoreloader` 为 `true` 或 `clip_size >= 2`）才可能出声，普通单发车一声不出；单局最多 6 句、同一档位 10 秒内不重复（七档共用一张额度表）；死亡后静默。`false` = 整块不报（一个候选都不生成）。老版本 mod 没有 `me.gun` → 整块静默，只首次打一行 INFO。脏值回落 `true` |
| `speech_ttl_critical` | `14.0` | **每句时效**（v2.28，`metadata.expires_in_s`）：`critical` 档（阵亡/着火/残血）这句"还能成立多久"（秒）。宿主超时直接丢、**不念**。`<= 0` / NaN / Inf / 非数字 → 回落 `14.0`（0 在宿主那边等于"永不过期"，正是本版要修的毛病） |
| `speech_ttl_warning` | `8.0` | 同上，`warning` 档（战况/受击/机制）的时效；非法值回落 `8.0` |
| `speech_ttl_info` | `6.0` | 同上，`info` 档（装填完成/火灭/开场回执）的时效；非法值回落 `6.0` |
| `speech_ttl_battle_end` | `60.0` | 同上，但只给 `battle_end`（结算复盘是长句，TTS 要念很久，时效放宽到一分钟）；非法值回落 `60.0` |
| `speech_ttl_battle_start` | `20.0` | 同上，只给 `battle_start`（开场白）；非法值回落 `20.0` |
| `death_quiet_s` | `6.0` | **死后静默窗**（v2.28）：`you_died` 说出口之后这么多秒内，除 `battle_end` 外**不再提交任何一句**（候选直接丢，日志 `drop <id> reason=death_quiet(剩x.xs)`）。`0` = 关（回到 v2.27）；上限 `60`，越界裁剪；写错回退 `6.0` |
| `clip_burst_margin_s` | `0.6` | **整梭累计窗口收口余量**（v2.34 引入，v2.35 沿用）：全部非弹鼓车在窗口内先挂起 `you_shot`，窗口结束一次性出口、伤害求和。`deadline = 最后一发时刻 + 短装填 + 余量`，每来一发刷新。⚠️ **v2.38 起本键只决定 ≤1.0s 档**（连发/速射弹夹）的余量；更长的短装填按**分档表**（`fire_margin_for`，见 [`SPEECH_DAMAGE.md`](SPEECH_DAMAGE.md) 的「v2.38 余量分档」）。`0` = 不留余量；上限 `5`，越界裁剪；写错回退 `0.6` |
| `clip_burst_max_s` | `10.0` | **老 mod 累计窗口的总跨度软上限**（v2.34 的 3 秒硬上限在 v2.35 改成软上限）：`min(短装填 × (弹夹容量 − 1) × 1.2, 本值)` 从窗口起点算；超了就强制出口并开新窗口继续累计（后面的发不丢）。⚠️ **v2.44 起本键只决定老路径**（数据端没发 `you_fired` 时的 `ClipBurstWindow`）；现在的开火序列按本车算 `cap_eff`，见下面三个 `clip_cap_*`。`0` = 窗口在起点立即收口（等于关掉累计）；上限 `60`，越界裁剪；写错回退 `10.0` |
| `clip_cap_k` | `1.15` | **整梭窗口上限的松量系数**（v2.44）：开梭时 `cap_eff = min(clip_cap_hard, max(clip_cap_base, 短装填 × 弹夹容量 × clip_cap_k))`。LTC II（2.0s × 10 发）→ `23.0s`，装得下打满一梭的 ~18s（+ 相邻发 0.02~0.4s 抖动）。调小 = 更早切梭（反向对照用 `0.5` 可复现旧口径的 10s）；上限 `10`，越界裁剪；写错回退 `1.15` |
| `clip_cap_hard` | `30.0` | **整梭窗口上限的硬顶**（v2.44，秒）：谁都不许超过它（防长装填/弹鼓车把一梭闷太久）。`0` = 关掉累计（沿用 `clip_burst_max_s=0` 的语义）；上限 `120`，越界裁剪；写错回退 `30.0` |
| `clip_cap_base` | `10.0` | **整梭窗口上限的下限**（v2.44，秒）：谁都不许窄于它（= v2.43 之前的绝对软上限，慢车不倒退）。⛔ 车辆参数取不到（容量/短装填缺失或 `<= 0`）时也回落到本值 —— **绝不放宽**。上限 `120`，越界裁剪；写错回退 `10.0` |
| `assist_quiet_s` | `3.0` | **协助播报静默**（v2.34，实测初值）：任意一条协助说出口后这么多秒内不再说协助；**平铺一条阈值，不按车辆等级/伤害分档**（等级跨度太大，不能一概而论）。静默期内协助事件增加也不会重置伤害窗口的计时/deadline。`0` = 回落到原表 `15` 秒；上限 `60`，越界裁剪；写错回退 `3.0` |
| `shot_hit_in_report` | `true` | **整梭播报里要不要带「中」**（v2.37，用户："实战发现'中'太吵了可能还是 X 穿 X 这样最好"）。`true` = 三层口径（`五发四中一穿，620。`；v2.45 起「中」= 命中总数、含穿透）；`false` = 忽略"中"，退回「X发X穿」（`五发一穿，620。`），并留一行 `drop you_shot reason=hit_in_report_off`（只写日志、不播报）。⛔ 只影响"未穿 + 穿同时存在"那一档：`clip_hit_no_pen`（零穿）与空梭分级口径不动；写错回退 `true` |
| `replay_silent` | `true` | **回放（录像）期间完全静音**（v2.76，默认**开**）：`state.json` 顶层 `replay == true` 的帧**一个 cue 都不产生**（`battle_start` / `you_*` / `team_*` / `battle_end` 全部，含结算），也**不写战绩账本**（`neko_battles.jsonl` 不追加，避免回放污染「均伤」等统计）；去重 / 派生基线 / 换局等内部状态**照常推进**，每次进回放只打一行 `replay_silent: on (帧内 replay=True → 全程静音)`。`false` = 完全回到 v2.75 的行为（回放里的 `battle_end` 结果仍可播，其余照旧靠回放三键 null 挡）。脏值回落 `true`（读不懂时按"静音"那一侧） |

## mod 安装 / 卸载的失败安全（0.1.1）

- **写集白名单固定 11 项**：9 个 mod 文件 + `LICENSE.txt` + `mod_manifest.json`。发布包 manifest 里
  出现别的名字 → 整包拒绝（`unexpected_file`），一个文件都不写；卸载遇到越界名 → 跳过不删、
  名字进 `skipped` 与 `notes`。
- **本地 manifest 里只要有一个带路径的名字**（例如 `sub/evil.pyc`）→ `read_installed_manifest`
  整份解析失败（返回 `None`）→ 卸载**一个文件都不删**，只回一句"没找到可读的 mod_manifest.json"。
  这是刻意的 fail-safe：宁可让玩家手动清，也不拿一份看不懂的清单去删文件。

## 代码常量（**不是配置键**，只能改代码）

> 判定用的硬编码常量；`settings` 里没有对应开关，列在这里只为排障时能对上号。

| 常量 | 默认值 | 语义 | 边界 |
|---|---|---|---|
| `HEAT_COOLED_PEAK_RATIO` | `0.5` | v2.66：过热 C 档（「凉下来了」）的**唯一阀门** —— 本轮峰值占 `me.heat.max` 的比例 ≥ 50% 才值得说；⛔ 不做 A/C 配对、⛔ 20% 小波动不报 | (0,1] |
| `HEAT_PEAK_STEP` | `0.1` | v2.66：`heat trace:` 的峰值台阶（跨过 0.1/0.2/…/1.0 打一行） | (0,1] |
| `HEAT_TRACE_INTERVAL_S` | `5.0` | v2.66：`heat trace:` 限流行间隔（秒），纯日志、不影响判据 | >0 |
| `HEAT_COOLED_VALUE` | `1.0` | 过热 C 档的「回到零附近」阈值（`value <= 1.0`） | ≥0 |
| `HEAT_LINE_GAP_S` | `10.0` | 过热 A/C **共用**的间隔（秒）；v2.67 起是**唯一**密度闸 | ≥0 |
| `HEAT_DROP_LOG_INTERVAL_S` | `10.0` | v2.67：热管理 drop 日志限流（同一 reason 每 10 秒最多一行） | >0 |
| `BURST_WINDOW_EXEMPT` | `frozenset({"you_killed"})` | v2.68：只免 30 秒滑动窗、**不免单局总量**的事件 id；击杀句照样计入 `_speak_times` | 事件 id 集合 |

## 输出模式（`output_mode`，v2.9 起；v2.12 起三模式）

`output_mode` 只决定**一句已经审过的台词怎么送出去**，不影响"说什么"（选句仍在
`arbiter.py` + `data/phrases.json`）；三个取值背后是三条不同的宿主通路，
调查结论见 [`OUTPUT_CHANNEL.md`](OUTPUT_CHANNEL.md)：

| 取值 | `push_message` 参数 | 玩家看到／听到 | LLM 干的活 | token | 会不会被念 |
| --- | --- | --- | --- | --- | --- |
| `verbatim`（**默认**） | `ai_behavior="respond"` + `visibility=[]` + 复述契约 metadata | AI 的回复（就是那句台词被复述出来），屏幕 + 语音 | **只复述**：照 `plugin_recommended_reply` 说，≤ 24 字，不扩写 | 1 次生成 | **会**（`respond` 的输出进 TTS） |
| `bubble` | `ai_behavior="blind"` + `visibility=["chat"]` | 原文变成一条 `system` 气泡（带插件名） | 没有 LLM（parts 不进模型上下文） | **0**（不建 callback、不起 turn、不碰 TTS） | **不会** |
| `llm` | `ai_behavior="respond"` + `visibility=[]` | AI 自己的回复 | 自由发挥（v2.8 及以前的行为） | 1 次生成 | 会（模型输出走 TTS） |

- **verbatim 为什么要把 LLM 的活退化成"复述"**（v2.12 把 v2.9 的结论反过来了）：
  插件侧**没有**"直接朗读固定文本"的入口（`docs/OUTPUT_CHANNEL.md` 结论摘要 1/2：
  唯一能直说的 `direct_reply` 只有宿主 `agent_server` 能置，bridge 不转发），要出声
  就只能走 `respond`。于是"不被改写"不再靠绕过 LLM，而是靠 metadata 里那组约束：
  `plugin_recommended_reply`（台词原文本身）/ `max_reply_chars` = `reply_max_chars` = `24` /
  `reply_contract`（"照这句说，别扩写"）。**原文仍是唯一真相，LLM 只负责开口。**
- **`visibility` 的两种取值不混用**：`respond` 已经会让宿主把这句话说出来，再叠
  `["chat"]` 会把同一句再渲染成一条 `system` 气泡（听一遍、屏幕再看一遍多余的块）；
  `["chat"]` 只属于 `bubble` 那一支。
- **三模式共用的部分**：`priority`（`critical` / `warning` / `info` → `90` / `50` / `10`，
  唯一来源 `arbiter.LEVEL_PRIORITY`）和 `coalesce_key`（战况共用 `neko_wot:battle_event`；
  `GAP_BYPASS` 锚点 `you_died` / `battle_end` 各用 `neko_wot:battle_anchor:<event_id>`，
  v2.14 起 —— 宿主的"同 key 顶替"**不看 priority**，共用一把 key 时还没出口的阵亡
  会被后来的结算整条删掉）三模式都带 —— 少了它们，气泡和出声两条路就会各排各的队。
- **`info_channel = "bubble"`**：不看 `output_mode`，`info` 档那一句单独降成气泡
  （机制回执最容易被嫌吵）；`critical` / `warning` 不受影响。
- **为什么测试期默认 `verbatim`**：现在要验的是"台词表本身好不好"。走 `llm` 时台词
  先被 LLM 改写成别的说法，措辞/长度/禁用词的问题全被润色盖住，测不出结论；
  `verbatim` 下 metadata 里的推荐句就是 `data/phrases.json` 里的那一句，改一句就变一句，
  听到的若跟文件不一致，问题在通道层而不在台词表。
- **怎么切**：`[neko_wot]` 里写 `output_mode = "bubble"`（或 `"verbatim"` / `"llm"`），
  重启插件生效（这是启动期读的配置，不是热更新项）。大小写/首尾空白宽容；写错、留空、
  不是字符串**一律回落到 `verbatim`**，不会让插件起不来（`settings.py::_resolve_output_mode`），
  同时启动日志打一条 `WARNING`：把**原始值**和回落结果一起写出来（键整个缺失算"没配"，
  不告警 —— 否则默认配置每次启动都在喊）。
- **`dry_run` 优先**：`dry_run = true` 时三种模式都只打日志，什么都不推。
- **口径**：`verbatim` 是"原文**被复述出来**"，不是"插件把这段文本直接丢给 TTS" ——
  中间那一步是宿主 LLM，只是被契约约束着应该逐字。
- **实机验证待办**（静态读码能确定"`respond` 会进 TTS 队列"，不能确定念出来的是原句）：
  1. `verbatim` 下宿主复述的句子与 `data/phrases.json` 是否逐字一致、有没有超 24 字；
  2. `bubble` 的 `system` 气泡在**语音模式**下是否完全无声；
  3. 从 `push_message` 到出声的端到端延迟（战况类台词晚两秒就没意义了）；
  4. 连续多条推送时同一个 `coalesce_key` 是否真的顶掉了还没说出口的旧句。

  详见 `docs/OUTPUT_CHANNEL.md`「待实机验证清单」。确认之前**不要**在话术/文档里
  承诺"念出来的一定逐字不动"，也不要急着把线上默认从 `verbatim` 改成别的值。
