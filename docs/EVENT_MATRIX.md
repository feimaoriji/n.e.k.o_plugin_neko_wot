# 播报事件矩阵（单一事实源）

> 本文件由 tools/gen_event_matrix.py 生成，别手改 AUTO 区块。（插件 v2.74 基线 · 生成于 2026-11-29 16:29）

> **数据源补充（0.2.0）**：you_assisted 的取数已改为 mod 侧**局内实时**协助读数
> （点亮/断带协助 + 眩晕协助，随战局增长），不再是战后结算；事件名、档位与闸门不变，
> 详见 [SPEECH_FEATURES.md](SPEECH_FEATURES.md) 的「协助」一节。
> you_fuze / you_shell_params / you_sight_ready / you_respawned 均在下表内。

<!-- AUTO:BEGIN 由 tools/gen_event_matrix.py 生成，勿手改 -->
## 总览

35 个事件：critical 5 / warning 23 / info 7。

## 三档分组表

### critical（5 个）

| 档位 | 事件 id | 档内值 | 通道 priority | 同类冷却 | 触发条件 | 闸门 | 特殊规则 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| critical | `you_died` | 50 | 90 | 0.0 | mod 事件 `you_died`：本车被击毁（**边沿**，重生模式一局可多次） | 同类冷却 `0.0`（不做时间防抖）；防复读靠 payload `deaths` 计数的**身份**去重；critical 直发不排队；死后静默窗内**不放行**（只有结算放行）；`SEEN_LOG_IDS` 逐条打日志 | GAP_BYPASS（无视 min_gap）、SEEN_LOG_IDS（逐条打 seen） |
| critical | `battle_end` | 20 | 90 | 10.0 | mod 事件 `battle_end`：结算（**事件只活一帧**） | 走 `GAP_BYPASS`（无视 `min_gap_s`）；`DEATH_QUIET_BYPASS`（死后静默窗里仍放行）；同类冷却 10 s；单独 coalesce key | GAP_BYPASS（无视 min_gap）、死后静默放行、SEEN_LOG_IDS（逐条打 seen） |
| critical | `on_fire` | 40 | 90 | 15.0 | mod 事件 `on_fire`：着火 | 同类冷却 15 s；全局间隔 `min_gap_s`（默认 2 s）正常参与 | — |
| critical | `hp_critical` | 33 | 90 | 10.0 | 派生：自身血量比跌破 `HP_CRITICAL = 0.25` | **每局一次额度**（`QUOTA_EVENT_IDS`，没说出口会 `_refund` 还回）；回到 `HP_REARM = 0.35` 以上才重新武装；同类冷却 10 s；`DEFERRABLE` 排队（时效 4 s，间隔大时放宽） | 派生层合成、DEFERRABLE（可排队）、每局一次额度 |
| critical | `you_killed` | 34 | 90 | 4.0 | mod 事件 `you_killed`：我击毁敌方（v2.68 提 critical） | 档内 `PRIORITY = 34`：**战果比血线（33）先出口**，低于 `on_fire`(40) / `you_died`(50)；同类冷却 4 s；`BURST_WINDOW_EXEMPT` **只免 30 s 滑动窗**，单局总量照旧计入；不改队列/`PENDING_MAX`/`TTL`/`LATEST_WINS` | DEFERRABLE（可排队） |

### warning（23 个）

| 档位 | 事件 id | 档内值 | 通道 priority | 同类冷却 | 触发条件 | 闸门 | 特殊规则 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| warning | `you_respawned` | 35 | 50 | 5.0 | mod 事件 `you_respawned`：重生回来 | 同类冷却 5 s | — |
| warning | `you_shot` | 26 | 50 | 20.0 | mod 事件 `you_shot` → **只进 burst 缓存**，同一 victim 静默满 `BURST_GAP_S = 1.0 s` 才由派生层出口（一梭一句）；v2.69 副武器（`gun != 0`）没有 `you_fired` 时降级成 `coax_rocket` 单句；v2.74 火炮弹道（`arc == true`）没有开火序列时降级成**单发档** | v2.73 起**同类冷却 20 s**（产品 2026-11-28 拍板：黑岩局 6 分 47 秒说了 21 段 → 降频、照旧出声；整类一档：击穿/未穿/连发都算同一类）+ **比例门槛** `total >= round(0.3 × alpha)`（`alpha` = `you_shot.payload.alpha`，None/缺失/0/非数值 → 跳过门槛；只拦 `total > 0` 的"打穿但太小"，未击穿走同一条冷却）；同帧撞 `you_killed` 时**直接丢**（击毁话术已含战果）；三层计数 发 / 中 / 穿；`no_fire_seq` 的处置：v2.74 起 `arc == true`（mod 给，**只认字面 `True`**；缺键 / `False` / 脏值 = false）→ **不再丢弃**，按单发命中渲染（合成 `fire_burst` + `fired=1` 走 `single` / `shot_blocked`，仍吃 20 s 冷却与比例门槛）；`arc != true` 的主炮 `gun == 0` 仍静默丢；豁免 7 事件一个字节不动（`YOU_SHOT_THROTTLE_EXEMPT`） | 派生层合成 |
| warning | `you_salvo` | 24 | 50 | 2.0 | 派生事件 `you_salvo`：**蓄力齐射**（mod v1.62 的 `you_fired.salvo=True`，客户端 `Vehicle.showShooting.currentGuns == -1`；真机 2026-11-21 22:20:16 训练房 703工程） | 同类冷却 2 s（= `min_gap_s`，两发齐射 1 s 内只念一条）；**队列空时可越过 `min_gap_s` 直接出口**（`gap bypass: you_salvo wait=…`）；出口时作废队列里没说的 `mode_switched` | 派生层合成、DEFERRABLE（可排队）、LATEST_WINS（只留最新） |
| warning | `enemy_killed` | 28 | 50 | 4.0 | 派生：`team.enemy_alive` 下降（含队友战果） | 同类冷却 4 s，**前线模式运行时覆盖成 25 s**；`team_events_enabled=false` 时整条挡掉，`=true` 时运行时强制降到 **info** 档；`DEFERRABLE` + `LATEST_WINS`（只留最新计数） | 派生层合成、DEFERRABLE（可排队）、LATEST_WINS（只留最新）、前线冷却 25.0 s |
| warning | `you_assisted` | 25 | 50 | 15.0 | mod 事件 `you_assisted`：协助 | 同类冷却 15 s；3 秒静默去台阶；`DEFERRABLE` + `LATEST_WINS`（只念最新那句"攒到多少"） | DEFERRABLE（可排队）、LATEST_WINS（只留最新） |
| warning | `you_fuze` | 25 | 50 | 15.0 | mod 事件 `you_fuze`：引信换弹（v2.70，payload `{kind, value}`；`kind` = `damage` / `pen` 两值，`value` 是写端原样整数、**不解释单位**） | 同类冷却 15 s（两种 `kind` **共用**，按事件 id 判）+ **每局 6 句封顶**（`FUZE_MAX_PER_BATTLE`；只在**说出口**时计数，到顶静默丢弃、整局只打一行 `fuze cap hit`）；表外 `kind` **不播不报错**（`unknown_kind(...)`）；⛔ 不进 `DEFERRABLE` / `LATEST_WINS`（不新增队列语义） | — |
| warning | `you_shell_params` | 15 | 50 | 15.0 | mod 事件 `you_shell_params`：校炮系统切换（v2.71，payload `{from, to}` 原样字符串；`to` = `straight_armor` / `angled_armor` / `screen` / `noscreen` 四值，`from` 只用于同态去重） | 同类冷却 15 s（四个 subtype **共用**，按事件 id 判）+ **每局 6 句封顶**（`SHELL_PARAMS_MAX_PER_BATTLE`；只在**说出口**时计数，到顶静默丢弃、整局只打一行 `shell_params cap hit`）；表外 `to`（含空串 / 大小写变体 / 带空格 / 数字 / 布尔 / 缺键）**不播不报错**（`unknown_subtype(...)`）；`from == to` 同样不播（`same_subtype`，且**不烧额度、不打封顶日志**）；⛔ 不进 `DEFERRABLE` / `LATEST_WINS`（不新增队列语义） | — |
| warning | `ally_killed` | 18 | 50 | 4.0 | 派生：`team.ally_alive` 下降：我方少人 | 同 `enemy_killed`（4 s / 前线 25 s、降 info、`DEFERRABLE` + `LATEST_WINS`） | 派生层合成、DEFERRABLE（可排队）、LATEST_WINS（只留最新）、前线冷却 25.0 s |
| warning | `you_damaged` | 10（默认） | 50 | 12.0 | mod 事件 `you_damaged`：掉血 | 同类冷却 12 s；`DEFERRABLE` + `LATEST_WINS`（只留最新血线 —— 报过期血线没意义）；C5 受击反应分档另算一层：面值掉血/最大血量 ≥25% 重话术、≥50% critical 档（quiet 档；full 档 15% / 35%），30 s 冷却（v2.65 起；之前 15 s）+ 每局 8 句，15 s 内 ≥3 次合并成一句 | DEFERRABLE（可排队）、LATEST_WINS（只留最新）、无档内位次（默认 10） |
| warning | `you_hit` | 13 | 50 | 8.0 | mod 事件 `you_hit`：受击方位 / 未击穿（`blocked`） | 同类冷却 8 s；同一炮通常同时来 `you_damaged`，**方向优先**；受击方向定标 `bearing + π`（残差 <1°） | — |
| warning | `suppressed` | 16 | 50 | 30.0 | 派生：6 s 窗内 ≥2 次受击 + 两个来弹方向夹角 > 60° + 窗内掉血 ≥10% | 同类冷却 30 s；**每局最多 3 次**（`SUPPRESS_MAX_PER_BATTLE`）；`DEFERRABLE`（文本不带数字，晚说仍成立） | 派生层合成、DEFERRABLE（可排队） |
| warning | `enemy_low` | 17 | 50 | 5.0 | 派生：战斗期 `enemy_alive ≤ 2`（收尾提醒） | **每局一次**（`_enemy_low_count < 1`）；同类冷却 5 s；**不排队**（不在 `DEFERRABLE` 里，下一帧自己补） | 派生层合成 |
| warning | `time_low` | 19 | 50 | 5.0 | 派生：战斗期 `arena.time_left ≤ TIME_LOW_S = 60 s` | **每局一次**（`_time_low_count < 1`）；`overtime is True` 一出现就**整局锁死**；同类冷却 5 s；不排队（不开口就下一帧自己补）；与 `countdown` **互斥**（两条供数链，不会重复念） | 派生层合成 |
| warning | `countdown` | 19 | 50 | 5.0 | 派生：战斗期 `arena.t_left` 落进 120 / 60 / 30 三档 | **每档一局一次 + 总上限 `COUNTDOWN_MAX_LINES = 3` 句**；`overtime` 锁死整局；换局/启动首帧只建基线；同类冷却 5 s；与 `time_low` 互斥；`countdown_enabled=false` 时两条一起闭嘴 | 派生层合成 |
| warning | `team_behind` | 17 | 50 | 5.0 | 派生：人数差 `enemy_alive - ally_alive` 分档 `mild`(1~2) / `big`(≥3) / `endgame`(我方 ≤2 且差 ≥3) | **每档一局一次**（最多 3 句），只在"档位继续变差"时开口；同类冷却 5 s（不做重复防抖） | 派生层合成 |
| warning | `reload_detail` | 11 | 50 | 0.0 | 派生：弹鼓 / 自动装填机细分（最后一发 · 鼓空了 · 换弹种 / 快装换弹种…，共八档，读 `me.gun` 只读字段） | 八档**共用一条 10 s 冷却**（不是按 id 各算，否则"最后一发"会吞掉紧跟的"鼓空了"）；tier 认不出来就不说；自身同类冷却 0.0 | 派生层合成 |
| warning | `mode_switched` | 15 | 50 | 20.0 | mod 事件 `mode_switched`：**玩家自己按的**机制切换（自动液压不发；v1.36 起按客户端声明的切换时长判，不写死 1.0 s） | 同类冷却 20 s。v2.68：`siege_kind` = `turbine` / `pillbox` / `siege`（缺失回退攻城）；`to_state`/`from_state` 决定方向（4=碉堡、0=收、其余=展开）；`shellCalibration` 只播状态陈述（⛔ 不倒计时/催打） | — |
| warning | `mech_boost` | 15 | 50 | 0.0 | mod 事件 `mech_boost`：助推开 / 关（payload `{mech, state, source, uses_left}`）。两支语义**完全不同**：`rocket` = BZ-75「神威勇武」**限次、不可关**（按一次扣 1、~11 s 自动结束）；`nitro_charge` = BZ-79**可充能（冷却）、可开关** | 同类冷却 `0.0`（不做时间防抖）—— 密度由 **1.5 s 抖动窗** + **同一局同样文本只说一次** + 全局 `min_gap_s` 管；v2.68 起**删掉 `same_state` 同向去重**（玩家每次按键都是独立意图，BZ-75 一局 6 次都要能说）；状态只在**说出口时**推进；表外车种整条静默（`reason=unknown_mech(...)`），`state` 非 `on`/`off` 静默（`bad_state`）；复用 `mech_switch_enabled` 开关（关 = `mech_switch_off`，⛔ 不新增配置键）；**不占**机制话术单局 6 句额度；`rocket.off` 只说「助推结束了。」——⛔ 一个"关/收"字都不许出现（这车关不掉） | — |
| warning | `mech_heat_overheated` | 12 | 50 | 0.0 | 派生：`me.heat.overheated` 由 falsy → truthy（**权威信号优先**）；`overheated` 缺键 / 脏值时才回退数值判据 `value >= 0.99 × max`（真机 2026-11-22 17:49 Ares 90 C：33→44→…→100 到顶触发） | **每局不限句数**（v2.67 取消 2 句额度，`_heat_a_count` 只作诊断）；与 C 档**共用** 10 s 间隔（`HEAT_LINE_GAP_S`，不足只算同一次 → `heat_gap(剩x.xs)`）；`DEFERRABLE` 正常排队（被顶掉按现有规则丢）；`me.heat` 缺键 / `max` 不是正数 → 整块静默；⛔ **不做 80%/90% 预警**（插件→TTS 链路实测约 15 秒，临界提示说出来时早过了） | 派生层合成、DEFERRABLE（可排队） |
| warning | `mech_heat_cooled` | 12 | 50 | 0.0 | 派生（v2.66）：当前不过热 + `value <= 1.0` + **本轮峰值 >= 50% × max**（`HEAT_COOLED_PEAK_RATIO`）—— ⛔ 不再要求先说过烫了（A 被 gap 压掉时 C 照说）；⛔ 峰值只到 20% 的小波动不报；被 10 秒间隔挡下时 pending 补说一次（`value` 升过 1.0 作废） | 同 A 档（每局不限句数 + 与 A 共用 10 s 间隔）；同一过热周期只判一次（判据成立即刻清零峰值，被间隔挡下留 pending 补说一次）；`DEFERRABLE` 正常排队；诊断 `heat trace:` 5 秒限流 | 派生层合成、DEFERRABLE（可排队） |
| warning | `module_damaged` | 10（默认） | 50 | 15.0 | mod 事件 `module_damaged`：部件被打坏（crits 位掩码解码） | 同类冷却 15 s | 无档内位次（默认 10） |
| warning | `crew_dead` | 10（默认） | 50 | 15.0 | mod 事件 `crew_dead`：车组减员 | 同类冷却 15 s | 无档内位次（默认 10） |
| warning | `ammo_low` | 10（默认） | 50 | 20.0 | mod 事件 `ammo_low`：弹药见底 | 同类冷却 20 s | 无档内位次（默认 10） |

### info（7 个）

| 档位 | 事件 id | 档内值 | 通道 priority | 同类冷却 | 触发条件 | 闸门 | 特殊规则 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| info | `reload_done` | 12 | 10 | 10.0 | 派生：装填比例回到 `RELOAD_READY = 0.99` 以上（边沿） | 同类冷却 10 s；最高频，info 垫底；受 `idle_fill_s` 空闲闸 | 派生层合成 |
| info | `fire_cleared` | 14 | 10 | 10.0 | 派生：火灭了 | 同类冷却 10 s；info 档被拦**直接丢**（不排队）；另受 `idle_fill_s = 10 s` 空闲闸（刚说过话就先不说，且队列必须为空） | 派生层合成 |
| info | `battle_start` | 10（默认） | 10 | 20.0 | mod 事件 `battle_start`：开场白 | 同类冷却 20 s；同帧有阵亡时让位给 critical；受 `idle_fill_s` | 无档内位次（默认 10） |
| info | `fire_out` | 10（默认） | 10 | 10.0 | mod 事件 `fire_out`：火全灭（与派生 `fire_cleared` 同一件事） | 同类冷却 10 s；受 `idle_fill_s` | 无档内位次（默认 10） |
| info | `team_numbers` | 9 | 10 | 15.0 | 派生：人数差 6 档报点（含波次降级） | 同类冷却 15 s（v2.46 起；之前是 0.0）；另有 3 s 防抖 + 关键翻转放行；受 `idle_fill_s`。⚠️ v2.64 起**优势↔劣势的跨档翻转豁免这 15 s**（每局 `TEAM_NUMBERS_FLIP_MAX_PER_BATTLE = 6` 次，只在说出口时扣、换局归零；额度用完退回被压，drop 原因 `numbers_flip_capped`）；同侧换档与 even/波次之间的变化仍被 15 s 压 | 派生层合成 |
| info | `idle_company` | 8 | 10 | 0.0 | 派生：二阶静默陪伴句（不依赖任何战况，只报"我在"；v2.68 台词 `{MASTER_NAME}，{LANLAN_NAME}在呢，慢慢来。`） | **每局一次**（`_deep_used` 锁）+ 需等满 `idle_deep_s` 才允许开口；无时间冷却；info 里永远最低（档内 8） | 派生层合成 |
| info | `you_sight_ready` | 9 | 10 | 5.0 | mod 事件 `you_sight_ready`：WZ-219「红外搜索与跟踪系统」（`sightPointer` / 机制键 `irst`）**进入可用态**（`state == 1`：`0→1` 部署完成 / `4→1` 冷却结束，写端已按边沿幂等，停在 1 态不重复发）；payload 为空 `{}`；⛔ **不发**开始扫描（3）/ 结束或冷却（4），也不播这两件事（TTS 约 15 s 延迟） | 同类冷却 **5 s**（按事件 id 判，只做防重投递/防抖动）+ **每局 6 句封顶**（`SIGHT_READY_MAX_PER_BATTLE`；只在**说出口**时计数，到顶静默丢弃、整局只打一行 `sight_ready cap hit`）；info 档：受 `idle_fill_s` 空闲闸，被拦**直接丢**（不排队）；⛔ 不进 `DEFERRABLE` / `LATEST_WINS`（不新增队列语义）；档内 9 —— 只比 `idle_company`(8) 高一位，⛔ 不压 `battle_start`（默认 10）/ `reload_done`(12) / 任何 warning / critical | — |

## 全局闸表

| 闸 | 口径 | 取值（代码） | 真相 |
| --- | --- | --- | --- |
| 单帧一句 | 一帧最多说一句，三档之间是「谁能抢到这一帧」 | 1 句 / 帧 | `_pick` / `observe` |
| 全局最小间隔 | `warning` / `info` / 队列补说都要过；`critical` 直发不看它 | `min_gap_s = 2.0`（可配） | `DEFAULTS` / `_gap_ready` |
| 排队 | 被间隔拦下时只收 `DEFERRABLE` 的 10 个 id | 上限 3 条 / 时效 4.0 s | `PENDING_MAX` / `PENDING_TTL_S` |
| 全局话术预算（C8） | 滑动窗内最多几句；`critical` 免窗闸、不免单局总量 | 30.0 s / 3 句 | `SPEECH_BURST_WINDOW_S` / `DEFAULTS['speech_burst_max']` |
| 空闲填空 | `info` 档要等上一句说出口这么久 | `idle_fill_s = 10.0` | `DEFAULTS` / `_idle_ready` |
| 死后静默 | 阵亡句说出口后，窗内只放行 `battle_end` | `death_quiet_s = 6.0` | `DEFAULTS` / `DEATH_QUIET_BYPASS` |
| 队伍事件开关 | 默认关；打开后运行时把这两个 id 降到 `info` | `team_events_enabled = false` | `DEFAULTS` / `_level_of` |
| 未登记 id | 老 mod 发来新 id 不抛异常 | `warning` / 档内 10 | `DEFAULT_LEVEL` / `DEFAULT_PRIORITY` |
<!-- AUTO:END -->

## `you_salvo`（齐射）四档 —— 人工补充（v2.57）

> 上面 AUTO 区块的「档位」列是**事件**的三档分级（critical / warning / info），不是话术档位。
> 本节的"四档"指 `you_salvo` **一个事件内的四句台词**，由 `_render_salvo` 按 payload 选档。
> 本节写在 AUTO 区块之外，生成器重新生成时原样保留（`tools/gen_event_matrix.py --check` 仍为 0）。

| 优先级 | 话术档位 | 判据（`_render_salvo`，计数经 `_as_count`） | 文案 |
| --- | --- | --- | --- |
| ① | —（沉默） | `hit` 取不到 / `hit < 0` | 不说（宁可沉默，不许把"不知道"念成"打空了"） |
| ② | `pen_partial` | `pen == 1` 且（`fired >= 2` **或** `hit >= 2`） | 齐射{fired}穿{pen}。 → **齐射2穿1。** |
| ③ | `pen` | 其余 `pen >= 1` | 齐射，打穿了。 |
| ④ | `hit` | `hit >= 1` 且零穿（`pen == 0` / 缺键） | 齐射，打中了。 |
| ⑤ | `miss` | 其余 | 齐射打空了。 |

沿革：v2.52 起 `you_salvo` 是**独立事件 id**，当时**两档**（命中 / 空放）；v2.57（产品 2026-11-22 拍板「打中没打穿和打穿本来就是两种情况」「再加一档：齐射只穿了一发时可以播『齐射2穿1』」）→ **四档**。

口径要点：

- `pen_partial` 是**唯一带数字**的一档（与整梭 "5穿3" 同一种数字风格）；交出去的 `fired` 取 `max(fired, 2)` —— 齐射就是两管，`fired` 漏报不许念成"1穿1"。
- ⛔ 判据用 `fired >= 2` **或** `hit >= 2`：蓄力型真机出现过 `fired=1 / hit=2`（2026-11-21 13:52:52 那条 `you_salvo`），光看 `fired` 会把"只穿一发"漏判成普通打穿。
- `pen` / `hit` / `miss` 三句一个字没动：≤14 字、零数字、过 `preach_is_forbidden`。
- 覆盖车型：蓄力型（mod v1.62，客户端 `Vehicle.showShooting.currentGuns == -1`）与模式切换型 twinGun（mod v1.64），两类车都在 mod 侧置 `you_fired.salvo = True`，插件端只看 `payload.salvo is True` ⇒ **共用这四档**。
