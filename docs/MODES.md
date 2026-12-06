# 对局阶段 / 模式（MODES）—— 唯一权威页

> 本页只回答一件事：**这一帧处在什么阶段、这局是什么模式、哪些字段能信、插件该不该开口。**
> 与 `docs/MAINLINE.md`、mod 仓 `docs/DATA_PROTOCOL.md` 冲突时，**以代码为准**；
> 本轮发现的冲突逐条列在文末。
>
> 适用基线：mod **v1.53**（`you_shot`）+ 插件 **v2.33**（工作区，未提交）；
> `arena.period` 语义按 **mod v1.52（2026-11-08）** 的实测订正。

---

## ⚠️ 历史错位警告（2026-11-08 v1.52 订正，必读）

`arena.period` 的真实语义是：

| `period` | 含义 |
|---|---|
| **1** | **加载** |
| **2** | **准备** |
| **3** | **战斗** |
| **4** | **结算** |

一句话：**`1 = 加载 / 2 = 准备 / 3 = 战斗 / 4 = 结算`**。

历史文档（旧协议、旧 README、旧注释）写成 **“0 = 等待 / 1 = 准备 / 2 = 战斗 / 3 = 结算”**，
**整体错位一位**。这条错同时污染了两端：写端按错表给 `t_left`、读端按错表判“战斗期”，
结果**准备阶段被当成战斗**（2026-11-08 22:25:06 在准备期误报「剩最后半分钟。」），
而真实战斗期（`period = 3`）整条倒计时链反而哑掉（`t_left` = 119.82 / 59.82 / 29.76 三档一句都没说）。

**读端判据一律用 `3 <= period < 4`**。代码里就是：

```text
ARENA_PERIOD_BATTLE_MIN <= period < ARENA_PERIOD_SETTLE
```

- ⛔ 不要再写 `period == 2` 判战斗；
- ⛔ 不要用 `period` 判“这局结束”（结束只认 `battle_end` / 离开 arena / 回车库）；
- ⛔ 不要用 `period` / `periodLength` / `phase` 反推剩余秒。

> 三条一句话（另外两个踩过的坑）：
> - `periodLength` = **该阶段总长**（加载 60 / 准备 30 / 战斗 720~960 / 结算 60），**不是剩余时间**；`t_left` 才是剩余。
> - `arena.periodLength` **不在 `state.json` 里**：它只是写端的战斗期闸门，读端看不到，也不许拿它反推秒数（`periodEndTime` 同理，都是写端内部字段）。
> - 前线加时 `720 → 960` 时 `periodEndTime` 变大 → 写端 resync，`t_left` **短暂为 `null`** 后恢复；这是协议行为，不是故障。

---

## 0. 目录（每节读者能回答什么）

| 节 | 读者能回答什么 |
|---|---|
| [1. 一张表：阶段](#1-一张表阶段) | `period=1/2/3/4` 时客户端在干什么、玩家看到什么、插件该不该说话、哪些字段此时有效 |
| [2. 时间源三级](#2-时间源三级) | 剩余秒从哪来、先信哪一级、每级的闸门和常量名、为什么 `periodLength` 不能当剩余 |
| [3. 模式表](#3-模式表) | 真实存在哪些对局模式 / 载具机制、判据字段、独有事件、已知坑；哪些是传言、代码里根本没有 |
| [4. `mode_kind` 判定链](#4-mode_kind-判定链) | 写端真实判定顺序与优先级、三条链为什么不能混用、“同 id 换车”要重建哪些账本 |
| [5. 各模式 × 事件生效矩阵](#5-各模式--事件生效矩阵) | 某事件在标准 / 波次 / 前线 / 回放里会不会出现，哪些格子是“未观测” |
| [6. 回放模式](#6-回放模式) | 回放里哪些字段缺失、`replay=True/null` 怎么处理、回放暂停为什么采集停 |
| [7. 已知坑清单](#7-已知坑清单) | 每个坑的现象 → 根因 → 现在闸在哪、用什么常量兜住 |
| [8. 锚点自检清单](#锚点自检清单) | 本页引用的符号核过多少个、用什么命令复核 |
| [9. 与代码冲突的点](#与代码冲突的点) | 哪些文档还写着旧口径、以哪段代码为准 |

---

## 1. 一张表：阶段

> 判据的**唯一口径**：`period` 是相位号；`periodLength` 是该相位总长（写端内部用，**不进 `state.json`**）；
> `t_left` 是该相位剩余（写端推导值，**只在战斗段供给**）；`time_left` 是客户端显式剩余秒（**可能有、可能整局没有**）。
> `battle_start` 在 **arena 出现**时发（通常落在 `period=1` 或 `2`；重连 / 插件晚加载时也可能直接是 `3`），不保证在 `period=3`；
> `battle_end` 在**离开 arena / 回车库**时发，不保证与 `period=4` 同一帧。

| `period` | 客户端在干什么 | 玩家看到什么 | 插件该不该说话 | 此时有效 / 无效字段 |
|---|---|---|---|---|
| **1 加载** | 建战场、加载车辆与地形；`periodLength ≈ 60` | 加载画面、地图名、提示；还没进战斗 | **只允许 `battle_start`**（若 arena 已出现；info 档，一局一次）。⛔ 倒计时、血量、战况、人数差一律不说 | `arena.period=1`；`t_left/t_src=null`（`t_period` 照填）；`time_left` 可能缺；`me` 可能 `null`；`team` 可能 `null`；`events` 可能已有 `battle_start` |
| **2 准备** | 开局倒计时；`periodLength ≈ 30` | “战斗即将开始”的 30 秒倒计时 | **只允许 `battle_start` 补发**（重连 / 慢加载）。⛔ 倒计时链（`_is_battle_period` 挡掉）；人数差首帧只建基线、不评价 | `arena.period=2`；`t_left/t_src=null`；`time_left` 可能缺；`me/team` 可能已可读；`mode_kind` 可能还是 `unknown` |
| **3 战斗** | 正式战斗；standard `periodLength=900`；frontline 720 起、加时 960 | 战斗 HUD、倒计时、战况 | **正常说话**：事件链 + 派生链都开；倒计时只在这一期（`time_low` 或 `countdown`，两者互斥） | `arena.period=3`；`time_left` 可能有（standard）；`overtime` 随 `time_left`；`t_left/t_src/t_period` 在非回放且战斗段有值；`me/team/result/events` 正常 |
| **4 结算** | 结算屏；`periodLength ≈ 60` | 战果面板、收益 | **只允许 `battle_end` / 复盘**（critical 档）。⛔ 任何时间句（`ARENA_PERIOD_SETTLE` 显式排除）；⛔ 车辆状态类事件（此时写端通常已不在战斗采集路径，死亡 / 观战另有闸；读端别把结算屏当战况） | `arena.period=4`；`t_left/t_src=null`（`periodLength=60 < 120`）；`time_left` 可能仍有值但**不许拿来喊倒计时**；`result` / `statistics` 可能可读 |

**读这张表的三个纪律**

1. **阶段闸只做在时间链和部分派生链上**：`time_low` / `countdown` 有 `_is_battle_period`，其他事件靠写端的相位 / 死亡 / 观战三道闸。不要因为“这是加载期”就假设所有事件都不存在——`battle_start` 恰恰可能在这时来。
2. **`me` 可能是 `null`**：加载期读不到自己车是正常的；插件对 `null` 的默认动作是**闭嘴**，不是拿 0 顶。
3. **`period` 缺失 ≠ `period=0`**：`_is_battle_period(None)` 返回 `False`；缺键时不许猜战斗期。

---

## 2. 时间源三级

### 2.1 先分清两条顺序

- **供数链路**（数据从哪长出来）：`BigWorld.serverTime` + `arena.periodEndTime` → 写端算 `t_left` → 读端；另一条是客户端显式 `arena.time_left`。
- **读端取用顺序**（代码里的 if/else）：**`arena.time_left` 优先 → 缺位才用 `arena.t_left` → 都没有就闭嘴**。
  两条数字链**互斥**，同帧不会同时用；`time_left` 在就只走 `time_low`，`t_left` 一帧都不看。

```text
if arena.time_left is a number:        # ① 显式剩余秒
    time_low（≤60 秒，一局一次）
elif arena.t_left is valid:            # ② 写端从 serverTime 推导的剩余
    countdown（120/60/30 三档，每档一局一次，最多 3 句）
else:                                  # ③
    silence
```

### 2.2 三级 + 闸门

| 级 | 来源 / 落到哪个字段 | 写端闸门（常量） | 读端闸门（常量 / 函数） | 读端拿到后怎么用 |
|---|---|---|---|---|
| **① 服务器时钟推导** | `BigWorld.serverTime` + `arena.periodEndTime` → `arena.t_left` / `t_src` / `t_period` | `FL_CLOCK_MIN_PERIOD_SEC`（**120**，只有战斗段 `periodLength>=120` 才供给）；`FL_CLOCK_RESYNC_JUMP`（**3.0s**，与线性外推差超过就本帧 null）；`FL_CLOCK_THRESHOLDS`（`[300,120,60,30,10]`，只写日志）；`replay is True` → 三键 null；`period` / `periodEndTime` 缺失或 0 → null；首帧 null、连续 2 帧一致才可信；负数钳 0；同一 `(period, periodEndTime)` 单调不增 | `_arena_t_left`；`ARENA_T_SRC_KEY` 必须等于 `ARENA_T_SRC_SERVER_CLOCK`（`"server_clock"`）；`ARENA_T_PERIOD_KEY` 必须等于本帧 `arena.period`；`t_left` 必须是非 bool 数字；`_is_battle_period`（`ARENA_PERIOD_BATTLE_MIN`=3、`ARENA_PERIOD_SETTLE`=4）；`_countdown_locked`（本局见过 `overtime`）；`COUNTDOWN_TIERS` / `COUNTDOWN_MAX_LINES`（3） | 只在 `t_left` **变小**时进档；`t_left == 0` **一个字都不说**（推导值不许判结束）；回弹不开口、额度不复活；每档一局一次 |
| **② 显式剩余秒** | 客户端 `arena.time_left`（写端白名单 `ARENA_TIME_LEFT_NAMES`）+ `arena.overtime` | `TIME_LEFT_MAX_S`（**3600**，超过整帧丢弃）；原始值 `<0` → `time_left=0` + `overtime=true`；相对上一帧变大照常采纳；换局清基线 | `ARENA_TIME_LEFT_KEY`（`"time_left"`）；`ARENA_OVERTIME_KEY`（`"overtime"`）；`TIME_LOW_S`（**60.0**）；`_time_low_locked`（一局一次） | `mode == "battle"` 且 `_is_battle_period` 且 `time_left <= 60` → `time_low` 一局一次；`overtime is True` 那帧不报并合锁 |
| **③ 闭嘴** | 没有可用字段 | —— | `observe` 对非 `OK` 帧直接返回 `None`；`_arena_time_left` / `_arena_t_left` 返回 `None` 时调用方必须闭嘴 | 不输出“我读不到”“时间到了”之类；缺键 ≠ 0 ≠ 结束 |

### 2.3 `t_left` 的四道读端闸（`_countdown_step`）

缺一条就不许用这个值：

1. `t_left` 是 `None` / 缺键 / 非 bool 数字 → 跳过（**不是 0**）；`t_src != "server_clock"`、`t_period != 本帧 period` 同样作废（后者说明这是上个阶段算的值）。
2. `t_left == 0` → **一个字都不说**。⛔ 推导值绝不许判战斗结束；结束只认 `battle_end` / 离开 arena。
3. 本局出现过一次 `overtime is True` → 之后由 `t_left` 驱动的倒计时**整局静音**（`_countdown_locked`；换局才解）。加时没有确定终点，“还剩两分钟”是假信息。
4. 换局（`arena_id` 变 / `_clear_derived`）→ 基线、档位额度、加时锁、句数全部清零；换局首帧只建基线、不出声。

### 2.4 加时：`720 → 960` 的 null 帧

- 写端看到 `periodEndTime` 变大 → 走 resync 分支，本帧 `t_left=null`，并清掉基线；下一帧重建基线仍为 null；再下一帧才恢复给值（4Hz 下最多约 0.25~0.5 秒）。
- **读端不要把这当成“时间到了”或“数据坏了”**：`_countdown_step` 对 `None` 直接 `return`，且**不更新基线**——所以 resync 前后仍能比较“是不是在往下走”。
- 协议侧只承诺“短暂 null 后恢复”，不承诺恰好一帧；读端按“null 帧跳过、恢复后重新比”处理即可。

---

## 3. 模式表

> ⛔ **只写代码与协议里真实出现的值。** 下面的 `mode_kind` 只有四个字符串；`siege` 是**载具机制**，不是对局模式；`assault` / `黑塔` 在两端代码与协议里**没有实现**（见 3.3）。

### 3.1 对局模式（`state.mode_kind`，只有四个值）

| 名称 | 判据（写端，按优先级） | 读端能信什么 | 该模式独有事件 | 已知坑 |
|---|---|---|---|---|
| **标准 `standard`** | `enemy_total` **连续 `MODE_KIND_CONFIRM_SAMPLES`（3）次采样稳定且不增长** → `standard`；窗口内一律 `unknown` | 敌方计数可信（`enemy_total_known=true` 时 `enemy_alive`/`enemy_total` 是整数） | 没有“独有”事件；所有通用事件都可能出现 | ① 开局 `enemy_alive=0` 是“还没进 AoI”，不是“对面全灭”（`enemy_low` 需要 `enemy_total > 0`）；② 窗口内说“人数看不到”也不行（那时是 `unknown`）；③ 编制从 5 涨到 30 只让窗口重算，**不判 wave** |
| **波次 `wave`** | **编制不变**（`enemy_total` 与上次相同）而 `enemy_alive` **回升**；且 `ally_total < MODE_KIND_FRONTLINE_MIN_TOTAL`（25）、本局尚未判 `frontline`。**立刻判、不等窗口、不可逆** | 敌方计数**不可信**：`enemy_alive`/`enemy_total` 显式 `null`、`enemy_total_known=false`；人数差只说“我方 N 人” | `you_respawned` **可能**出现（巴比伦这类重生局有记录；BR 两死两活见 `DATA_MAP.md`）——但“wave 专属”未单独采样，标 **未观测** | ① 前线 30v30 的存活回升是**复活**，不是补兵；wave 判据只在小编制成立；② 一旦 `wave` **不回到 `standard`**；③ 编制变大不是补兵，只重算窗口 |
| **前线 `frontline`** | 两条任一条：**a. 本局 `respawns >= 1` → 立刻**（最强、不可逆）；**b.** `ally_total >= 25` **连续 3 次稳定** → 前线。优先级 `wave > frontline > standard` | 敌方计数**不可信**（显式 `null`）；`team_numbers` **整条静音**（`_numbers_snapshot` 白名单故意不含 `frontline`）；`team_behind` 静音 | `you_respawned`（每次复活一条，`deaths` / `lives`）；`battle_end.respawns > 0`；加时 `periodLength 720→960`；机制车上的 `mode_switched` | ① 前线局 `arena.time_left` **可能整局没有**（客户端只给 `periodEndTime` / `periodLength`），倒计时只能走 `t_left`；② **复活会换车**：`vehicle_entity_id` 可能不变、车名变，**不是新局**；③ 队伍事件冷却 25 秒、`team_behind` 整局不说；④ `battle_end` 时 `mode_kind` 要取“已判定值”（`_mode_kind_settled`），不能按当前 mode 重新过滤；⑤ 判据 a 的“复活证据”有已知误报路径：进场加载慢、连续 2 tick 拿不到车时写端可能多报一次 `you_respawned`（`RISK_REVIEW.md` D4，宁可多报不漏报）——读端不要拿单条 `you_respawned` 反推模式 |
| **未知 `unknown`** | 判不出来：缺 `team`、`enemy_total` 读不到/≤0、窗口未满、或老 mod 没有 `mode_kind`（缺失 ≠ `unknown`） | 敌方计数不可信；人数差只能说我方（`unknown` 档） | 没有 | ① ⛔ 绝不用“猜一个 `standard`”兜底；② **缺键**（老 mod）与 `unknown` 不是一回事：缺键时连“人数看不到”都不许断言（`_numbers_snapshot` 返回 `None`）；③ `unknown` 下 `idle_company` 不说（要求 `mode_kind in ("standard","wave","frontline")`） |

### 3.2 载具机制（不是 `mode_kind`；同一局可以同时是 `standard` + 攻城车）

| 名称 | 判据字段 | 该机制独有事件 | 已知坑 |
|---|---|---|---|
| **攻城 / 液压 `siege`** | `me.siege.state`（`SIEGE_STATE_NORMAL` 0 / `ENTERING` 1 / `ACTIVE` 2 / `LEAVING` 3）、`me.siege.capable`、`me.siege.switch_left`；`mode_switched.mech == "siege"` | `mode_switched`（**只报人工切换**） | ① 自动液压（<0.3s）写端已过滤；② 死后状态归零曾误报“切回普通了”（见 见设计文档 第 3 条）；③ `switch_left` 只信客户端回调 `updateSiegeStateStatus` 第三个参数，`getSiegeSwitchTimeLeft()` 恒 0.0；④ **不要把它当对局模式**：`mode_kind` 仍是 standard/frontline/… |
| **双管 `twinGun` / `dualGun`** | `me.dual_shot`（可选键）、`descr.type.tags`、`mode_switched.mech` | `mode_switched`（六值之一） | ① 协议没有 `canMakeDualShot` 的可靠读法，⛔ 话术不许说“齐射”；② `twin_gun` 静态 key 在 `me.mech` 里只用于开场；③ `mode_switched` 的 `mech` 是客户端声明，不按车名猜 |
| **机关炮 `autocannon`** | `descr.type.tags` 含 `autocannon`；`mode_switched.mech == "autocannon"` | `mode_switched` | 与普通车共用 `mode_switched` 冷却；不是所有机关炮车都会切模式 |
| **火箭 `rocket`** | tags 含 rocket 或机制组件 `rocketAcceleration`；`mode_switched.mech == "rocket"` | `mode_switched` | 同上；组件读不到就 `unknown`，不许猜 |
| **其他 25 类开场 key** | `me.mech`（静态 list，来自 mod `vehicles_mech.json` 的 `classes`） | 只在 `battle_start` 开场一句（`MECH_OPENING_TIERS` / `MECH_OPENING_ORDER`） | `me.mech` 是**静态标签**、不是当前状态；表外 key（`fuze_setter` 等）一个字都不说；查不到文件 → `[]` + WARN |

### 3.3 传言 / 未实现（⛔ 不许按传言补）

| 名称 | 代码与协议里的实际情况 | 结论 |
|---|---|---|
| **突击 / 防御姿态 `assault_stance`** | 只出现在 `docs/MODE_KIND_PLAN.md` 的**提案**与 `MAINLINE.md` 的旧表里；`mode_kind` 四值没有它，`mode_switched.mech` 六值没有它，`me.mech` 没有这个 key，mod 侧 `vehicles_mech.json` 也没有 | **未实现**。若要支持，先补协议 + 写端判定 + 回归，⛔ 不许读端自造 |
| **黑塔** | 在插件、mod、协议、`vehicles_mech.json` 里 **0 次出现** | **未观测 / 不存在于当前代码与协议**。⛔ 不许写判据、不许补话术 |
| **`arena.type_id` / `arena.bonus_type`** | `state.arena.type_id` / `state.arena.bonus_type` 真实存在（写端读 `arena.arenaTypeID` / `arena.bonusType` 原样写入），但协议明说“**不保证有语义**”，代码也没有任何“值 → 模式名”的映射表 | **只能当证词，不许当判据**。⛔ 不许凭数字猜“这是攻城/突击/黑塔” |
| **`siege` 当对局模式** | `siege` 是载具机制（`me.siege` / `mode_switched.mech`），不是 `state.mode_kind` 的取值 | 命名空间不同，**不能混用** |

---

## 4. `mode_kind` 判定链

> **先纠正一个常见误解**：代码里**不存在**一条把“车体机制 / 前线 wave / siegeState”混在一起的“总判定链”。
> 真实存在的是**三条互相独立的链**，各自回答不同问题；混着读是历史误解的根源。

### 4.1 三条链的分工

| 链 | 回答什么问题 | 入口 / 字段 | 取值 |
|---|---|---|---|
| **A. 对局模式** | 这局的敌人能不能数？ | `state.mode_kind`（顶层） | `standard` / `wave` / `frontline` / `unknown` |
| **B. 切换机制** | 这次 `mode_switched` 是哪类机制？ | `mode_switched.mech` | `twinGun` / `dualGun` / `siege` / `autocannon` / `rocket` / `unknown` |
| **C. 静态机制标签** | 这台车开局该说哪句机制开场？ | `me.mech`（list） | 25 个 key（`MECH_OPENING_ORDER`）；表外静默 |

`me.siege.state`（0/1/2/3）属于 B/C 的输入，**不属于 A**；`siegeState` 永远不该拿去改 `mode_kind`。

把常被混用的三个词放回代码：**`siegeState`** → `me.siege` / `_vehicle_mode_kind`；**车体机制** → `me.mech` / `mode_switched.mech`；**前线/波次** → `state.mode_kind`。它们不在同一条 `if/else` 里，也没有一个“总 mode_kind”字段。

### 4.2 A 链：`state.mode_kind` 的真实判定顺序

入口：`_collect_battle` → `_reset_mode_kind_for_arena`（换局清零）→ `_note_vehicle_identity`（可能重建跟车缓存）→ `_collect_team` → `_note_team_for_mode_kind(team)`。

1. **不在局内**（`mode` 不是 `battle` / `dead` / `battle_end`）→ `unknown`。
2. `team` 为空，或 `enemy_total` 缺失 / ≤0：
   - `standard` 窗口归零；
   - 仍尝试 `_note_frontline_total(team)`（30v30 判据只依赖 `ally_total`，敌人数没抓到也能记账）；
   - 返回（本帧不判 `standard`）。
3. **`wave` 优先**：`prev.enemy_alive` 存在、`enemy_total` 与上次相同、`enemy_alive` 回升；且 `ally_total < MODE_KIND_FRONTLINE_MIN_TOTAL`（25）、本局尚未判 `frontline` → **立刻 `wave`**，返回。
4. **`frontline`（b）**：`ally_total >= 25` 连续 `MODE_KIND_CONFIRM_SAMPLES`（3）次稳定 → `frontline`（不覆盖 `wave`）。
5. **`standard`**：`enemy_total` 连续 3 次稳定且不增长，且当前还没有结论 → `standard`。
6. 其余 → `unknown`（不猜）。

另有一条**独立入口**：`_note_frontline_respawn` —— 本局 `respawns >= 1` 时立刻 `frontline`；若已判 `wave` 则不覆盖（补兵证据优先）。

**优先级**：`wave` > `frontline` > `standard`；`frontline` 可以把已判的 `standard` 升级掉，反过来不行；`wave` 一旦成立不再降级。

**settled 口径**：`battle_end` 那一帧 `mode` 可能已经是 `garage`，所以战果里的 `mode_kind` 用 `_mode_kind_settled()`（只看本局已判定值），不能再用 `_mode_kind()` 按当前 mode 过滤。

### 4.3 B 链：`mode_switched.mech` 的真实判定顺序

入口：`_vehicle_mode_kind`（写端唯一判定，按“最具体 → 最泛”）：

1. `siegeModeParams.device == "gun"` 且 tags 含 `twinGun` → `twinGun`（最具体）。
2. tags 含 `twinGun` → `twinGun`。
3. tags 含 `dualgun` → `dualGun`。
4. `hasSiegeMode is True`（或客户端没给时 tags 含 `siegeMode`）→ `siege`。
5. tags 含 `autocannon` → `autocannon`。
6. tags 含 rocket 或机制组件含 `rocketAcceleration` → `rocket`。
7. 其余 → `unknown`。

⛔ 绝不靠切换时长 / 档位序列猜，⛔ 绝不按车名写 `if`。

### 4.4 C 链：`me.mech` 静态标签

- 来源：mod `data/vehicles_mech.json` 的 `classes`（只读、字段级 XML 证据）；查不到 / 文件坏 → `[]` + 一行 WARN。
- 读端只做“key → 开场句”的查表：`MECH_OPENING_ORDER` 决定多机制车先说哪个（XI 专属排最前），每车仍只出一句；单局上限 `MECH_MAX_LINES_PER_BATTLE`（6）。
- **不是当前状态**：`me.mech` 是“这台车有什么机制”，不是“现在开没开”；当前状态看 `me.siege` / `me.dual_shot` / `mode_switched`。

### 4.5 “同 id 换车”要重建哪些账本

**写端（mod）**：身份 = `(vehicle_entity_id, label)`，`label = vehicle_user_string || vehicle`。

- `vid` 变 → 换车；
- `vid` 不变、但两帧 `label` 都非空且不同 → **同 id 换车**（前线实测：复活换车时 `vehicle_entity_id` 不变、车名变）；
- 任一 `label` 为空（加载闪烁）→ **不判换车**，也不重建。

一旦判换车，`_reset_vehicle_bound_state()` 清掉所有“跟着车走”的缓存：

| 缓存 | 为什么必须重建 |
|---|---|
| `_watch_list` / `_watch_prev` / `_watch_ts` / `_watch_lines` / `_watch_build_note` / `_watch_empty_logged` / `_watch_build_vid` | 装填监视器的 getter 是**绑定旧车对象**的闭包；不重建会把旧车读数当新车 |
| `_siege_status` / `_siege_raw_sig` / `_siege_switch_ts` / `_siege_switch_from` | siege 回调状态 / 切换计时属于旧车 |
| `_mech_probed` | 机制探针要按新车重打 |
| `_hit_last_key` / `_hit_last_ts` | 受击 250ms 去重键跨车没有意义 |

**读端（插件）**：**没有**“换车”事件，也不按车名判新局；换局只认 `arena_id` 变 / `battle_start` / `battle_end`。因此读端要自己重建的账本只有：

| 账本 | 现在的行为 | 风险 / 备注 |
|---|---|---|
| `me.gun` 装填基线（`_reload_prev_clip_now` / `_reload_prev_clip_size` / `_reload_prev_shell` / `_reload_prev_reloading`） | 只在 `clip_size` 变化时重建基线（`size_changed`）；换局全清 | **同尺寸换车**（同 id、同弹夹容量）没有独立重建信号 → 可能产生一个假边沿；**未观测**，先记为已知风险 |
| `mode_switched` 话术 | 只消费写端事件；写端换车已重建 siege 状态 | 写端不补发“换车”事件，读端不应期待第二条开场 |
| `mech` 开场额度（`_mech_lines_used`） | 一局只出一次（`battle_start` 时） | 换车**不会**重放开场；这是有意的一局一句 |
| `you_shot` burst 缓存 | 阵亡 / 非战斗帧全部丢弃；换局清空 | 换车若不伴随死亡，缓存不按车清；按 `victim_id` 合并，暂无“跨车合并”证据，标 **未观测** |
| `suppressed` 受击样本 | 只按时间窗滚，不绑定车 | 换车后旧样本仍在 6 秒窗里；影响极小，标 **未观测** |

---

## 5. 各模式 × 事件生效矩阵

> 图例：`✓` = 代码路径成立且已有真局/回放证据；`?` = 代码允许但**未观测**；`—` = 结构上不会发生 / 被显式闸掉；`⛔` = 协议明确禁止。
> “回放”列只回答“这个事件在回放里会不会出现”，不回答“回放结果可不可信”（后者见 见设计文档）。
> `mode_kind` 的 `unknown` 列只影响人数/次数类断言；普通车辆事件与 `standard` 同路径。

### 5.1 mod 事件

| 事件 | 标准 | 波次 | 前线 | 未知 | 回放 | 备注 |
|---|---|---|---|---|---|---|
| `battle_start` | ✓ | ✓ | ✓ | ✓ | ✓ | arena 出现即发；通常 `period=1/2`，重连/晚加载可能直接是 `3` |
| `battle_end` | ✓ | ✓ | ✓ | ✓ | ✓ | 离开 arena 时发；回放里 `result` 常空 |
| `you_killed` | ✓ | ✓ | ✓ | ✓ | ✓ | 判据是 `_battle_open` + `mode ∈ (battle, dead)`，**不看 `period`** |
| `you_died` | ✓ | ✓ | ✓ | ✓ | ✓ | 每次阵亡一条（重生模式可多条） |
| `you_respawned` | — | ? | ✓ | ? | ? | 标准局结构性不可能；波次/BR 有历史记录但未按 `mode_kind` 采样 |
| `you_damaged` | ✓ | ✓ | ✓ | ✓ | ✓ | 1.0s 内连续掉血写端合并 |
| `you_hit` | ✓ | ✓ | ✓ | ✓ | ✓ | 回放里三路挂钩可用；`damage` 是面值不是掉血 |
| `you_shot` | ? | ? | ? | ? | ⛔ | v1.53 新事件，**还没有真局样本**；回放 / attacker 判不出 / `dmg<=0` 不发 |
| `module_damaged` | ✓ | ✓ | ✓ | ✓ | ? | 死亡期 / 观战期被写端闸掉 |
| `crew_dead` | ✓ | ✓ | ✓ | ✓ | ? | 同上 |
| `on_fire` | ✓ | ✓ | ✓ | ✓ | ? | 同上 |
| `fire_out` | ✓ | ✓ | ✓ | ✓ | ? | 同上 |
| `ammo_low` | ✓ | ✓ | ✓ | ✓ | ? | 阈值读端判 |
| `you_assisted` | ✓ | ✓ | ✓ | ✓ | ? | 只读我方；来源缺失时整条不发 |
| `mode_switched` | ✓* | ✓* | ✓* | ✓* | ✓* | **只在机制车**（twin/dual/siege/autocannon/rocket）；只报人工切换 |

`✓*`：机制车专属；格内 `✓` 只表示“该模式里这辆车若存在，事件路径通”，**不是**“该组合已实测”。

> `you_respawned` 在标准列的 `—` 指“没有**真**复活”；写端有已知的进场慢空窗误报（连续 2 tick 拿不到车，`RISK_REVIEW.md` D4）——读端不要拿单条 `you_respawned` 反推模式。

### 5.2 派生事件（插件自己合成，不是 mod 事件）

| 事件 | 标准 | 波次 | 前线 | 未知 | 回放 | 备注 |
|---|---|---|---|---|---|---|
| `reload_done` | ✓ | ✓ | ✓ | ✓ | ✓ | 只看 `me.reload_ratio`，与模式无关 |
| `hp_critical` | ✓ | ✓ | ✓ | ✓ | ✓ | 每局一次额度 |
| `suppressed` | ✓ | ✓ | ✓ | ✓ | ? | 6 秒窗 + 方向分散 + 掉 10% 血；证据不足不报 |
| `enemy_killed` / `ally_killed` | ✓ | ✓ | ✓ | ✓ | ? | 前线冷却 25 秒；标准 4 秒 |
| `team_numbers` | ✓ | ✓（只我方） | — | ✓（只我方） | ? | `frontline` 被白名单排除，整条静音 |
| `team_behind` | ✓ | —（敌数 null） | —（显式静音） | ✓ | ? | 前线 30v30 的“人少”不等于落后 |
| `enemy_low` | ✓ | — | — | — | ? | 需要 `enemy_total > 0` + `enemy_alive` 整数 |
| `time_low` | ✓ | ? | — | ? | ? | 只认 `arena.time_left`；前线整局可能没有 |
| `countdown` | —（`time_left` 在） | ? | ? | ? | ⛔ | 只读 `t_left`；代码主用前线，但**真局样本为 0**（`mod.log` 0 条 `fl_clock`）；回放三键 null |
| `reload_detail` | ✓ | ✓ | ✓ | ✓ | ✓ | 只读 `me.gun`；换车只按 `clip_size` 重建 |
| `idle_company` | ✓ | ✓ | ✓ | — | ? | 要求 `mode_kind in ("standard","wave","frontline")` |
| `you_shot`（派生） | ? | ? | ? | ? | ⛔ | 一梭子一句；原始 mod `you_shot` 只进 burst 缓存；真局未采样 |

**“独有事件”一句话**：真正带模式独占性的只有 `you_respawned`（仅“有复活”的局；已实测前线，波次/BR 未按 `mode_kind` 采样）和加时相关的 `t_left` 行为；`mode_switched` 不是模式专属，是**机制车专属**；`countdown` 代码上主要服务前线（standard 有 `time_left` 时走 `time_low`，不走它），但**还没有真局样本**。

---

## 6. 回放模式

### 6.1 字段语义

| 字段 | 值 | 读端义务 |
|---|---|---|
| `state.replay` | `true` / `false` / **`null`** | `null` **不等于** `false`：客户端没这个开关时，回放和真局无法区分；⛔ 不许把 `null` 当“真局” |
| `arena.t_left` / `t_src` / `t_period` | 回放里三键**显式 `null`**（键仍在） | 读端拿不到就不说倒计时；不要判“时间到了” |
| `battle_end.result` | 回放里**常常为空**（无结算回调）→ `unknown` | 只报事实（伤害/击杀/存活），⛔ 不猜输赢 |
| `xp` / `assist`（`result` 里） | 回放里没有 | 读不到就闭嘴，不拿别的字段顶 |
| `vehicleAmmoList` / `vehicleGunReloadTime` / `vehicleClipReloadTime` | 2.4.1.1 回放的 avatar/vehicle 上**不存在**（v1.47 实证） | `me.gun` 主源改 `AmmoController`（`clip_now` / `next_eta` / `clip_eta`）；控制器也读不到 → 全 null → 静音 |
| `you_shot` | 回放**不发**（v1.53 协议） | 读端不要期待回放里有伤害播报 |

### 6.2 读端到底怎么处理 `replay=True`

- **`state_reader.Frame` 不携带 `replay` 字段，插件没有任何 `if replay:` 分支。** 读端把回放和真局当同一种数据流处理，安全性来自：
  1. 写端把不可信字段**显式置 null**（`t_left` 三键）；
  2. 读端对所有缺失/`null` 字段的默认动作是**闭嘴**；
  3. `battle_end.result=unknown` 时只报事实。
- **⛔ 不要**因为 `replay=true` 就“随便说”（它仍然是同一套话术和闸门）；也**不要**因为 `replay=null` 就断言“这是真局”。
- 回放形状的测试用例按“数据形状”构造，不按 flag 构造：
  - `test_companion_v223.py::test_f_replay_frame_with_null_t_left_is_silence`
  - `test_companion_v223.py::test_f_replay_shape_is_the_documented_null_triplet`
  - `test_companion_v233_you_shot.py::test_replay_shaped_frames_say_nothing`
  - `test_companion_v225.py::test_replay_of_own_car_uses_the_same_logic`

### 6.3 回放暂停为什么“采集停”

- mod 的采集挂在 `BigWorld.callback` 的 tick 上；回放暂停 / 拖时间轴时，主循环与回放时钟不推进，**没有新事实可采**。即使 tick 还在跑，写端也有“`me` 签名没变且 5 秒内没写过 → 不重复写”的去重闸，所以 `state.json` 的 `ts` 可能停在原地。
- 插件 `read_state_file` 用 `stale_seconds`（默认 **5.0**）判陈旧：`ts < now - stale_seconds` → `STATUS_STALE`；`arbiter.observe` 对非 `OK` 帧直接返回 `None`，**一句都不说**。
- 恢复播放后 `seq` / `ts` 继续前进，插件自然恢复；不需要“重连”逻辑。若数据端重启导致 `seq` 回退，`_restarted` 会静默 prime（把这一帧事件全标已见、不说话），避免重播历史。
- **这不是故障**：暂停期间没有新事实，闭嘴是正确行为；⛔ 不要输出“我读不到数据”。

---

## 7. 已知坑清单

> 每条都按“**现象 → 根因 → 现在的闸**”写；闸名就是代码里的常量/函数，⛔ 不写行号。

### 7.1 `period` 错一位（最贵的一次）

- **现象**：2026-11-08 22:25:06 准备阶段误报「剩最后半分钟。」；真实战斗期 `t_left` = 119.82 / 59.82 / 29.76 三档一句都没说。
- **根因**：旧文档把相位写成 `0=等待 / 1=准备 / 2=战斗 / 3=结算`，整体错位一位；写端按错表给 `t_left`，读端旧常量 `ARENA_PERIOD_BATTLE = 2` 按错表判“战斗期”。两端各自单测全绿，因为 mock 也是按错表构造的。
- **现在的闸**：
  - 读端 `ARENA_PERIOD_BATTLE_MIN = 3` / `ARENA_PERIOD_SETTLE = 4`，`_is_battle_period` 用 `3 <= period < 4`；
  - 写端 `FL_CLOCK_MIN_PERIOD_SEC = 120`（只有战斗段才给 `t_left`）；
  - 回归：`tests/test_companion_v223.py` 的相位闸 / `test_preparation_period_is_total_silence` / `test_settlement_period_is_total_silence`；v2.32 的 `period 2 -> 3` 修正。
- **⛔ 别再写**：`period == 2`、`period >= 3` 判结束、`0/1/2/3` 那张旧表。

### 7.2 加载期 `t_left=60` 被当整局剩余

- **现象**：加载期 `periodLength=60`、`periodEndTime` 有值 → `t_left≈60`；如果直接拿来播“还剩一分钟”，开局就说了假话（准备期同理是 30 秒）。
- **根因**：`t_left` 原本在每个相位都供给，读端只按 `period` 判战斗期，没看“这个相位的总长够不够长”。
- **现在的闸**：
  - 写端 `FL_CLOCK_MIN_PERIOD_SEC = 120`：加载 60 / 准备 30 / 结算 60 一律 `t_left=null`（`t_period` 照填）；
  - 读端 `_is_battle_period` + `_countdown_step` 的 `t_left <= 0` 静音；
  - `time_low` 仍只认 `arena.time_left`，不拿 `t_left` 顶。
- **⛔ 别再做**：用 `periodLength` 减已用时间、用 `period` 反推剩余。

### 7.3 死后 siege 状态重置 → 误报“切换”

- **现象**：`you_died` 之后 5 秒又发 `mode_switched {switch_s: 5.0, prev: 2, activated: false, state: 0}`，读端对着已阵亡玩家念「切回普通了。」。
- **根因**：死亡后车辆状态归零，`siegeState` 从“切换中”被结算成一次“切出”；旧判据只有下限 `spent/declared >= 0.8` 判人工，`5.0/2.0 = 2.5` 照样过。
- **现在的闸**：
  - 写端死亡态闸 `DEAD_ALLOWED_EVENTS`（只放行 `you_died` / `you_respawned` / `you_killed` / `battle_start` / `battle_end` + 队伍级），在 `_notify` 唯一出口挡；
  - `SIEGE_DECLARED_MAX_RATIO = 1.6`：`spent/declared > 1.6` → `stale`，不发事件；
  - `SIEGE_FALLBACK_MAX_SECONDS = 4.0`：读不到 declared 时用绝对秒数兜底；
  - `SIEGE_SWITCH_STALE_SECONDS = 15.0`：切换挂太久直接判 stale；
  - 读端 `death_quiet_s`（v2.28，默认 6 秒）再加一层“死后静默窗”。
- **⛔ 别再做**：只留 `>= 0.8` 下限、不设上限。

### 7.4 回放主循环暂停 → 采集停 / 看起来“插件死了”

- **现象**：暂停回放后插件不再说话；恢复后可能延迟一拍才恢复；日志里 `state.json` 的 `ts` 停在暂停时刻。
- **根因**：mod 的 tick 挂在 `BigWorld.callback` 上，回放暂停时没有新事实；写端还有“签名没变 5 秒内不重复写”的去重闸，`ts` 可能停在原地（tick 停或不停，读端看到的都是“采集停”）。插件按 `ts` 判陈旧，5 秒后整帧标记 `stale`。
- **现在的闸**：
  - `state_reader.STATUS_STALE` + `stale_seconds`（默认 5.0）；
  - `arbiter.observe` 对 `frame.status != STATUS_OK` 直接 `return None`；
  - `_restarted` 对 `seq` 回退做静默 prime（数据端重启不重播历史）；
  - 恢复后按新 `seq` / `ts` 自然续上，不需要“重连”状态机。
- **⛔ 别再做**：对 `stale` 帧补说“我读不到数据”、拿最后一帧状态硬播。

### 7.5 附：`you_killed` 拿 `period` 当闸（同一次错位的余波）

- **现象**：旧版写端要求 `period < 3` 才发 `you_killed`；实机 standard 局内 `period` 恒为 3 → **整局击杀被吞**。
- **根因**：又拿 `period` 当“战斗是否结束”的判据；而 `period` 是相位号，不是结束标志。
- **现在的闸**：写端 v1.42 起只看状态量 `_battle_open`（`battle_start` 已发 / `battle_end` 未发）且 `mode ∈ (battle, dead)`；`battle_end` 之后补出来的 `frags` 一律不发。
- **⛔ 别再写**：`period < 3` / `period >= 3` 判击杀或结束。

---

## 锚点自检清单

**核过 83 个锚点，全部命中（83/83，0 missing）**。锚点只写符号名 / 常量名 / 字段名，不写行号。

复核命令（在 `plugin/plugins/neko_wot` 目录下跑；mod 仓路径按本机实际改）：

```powershell
$anchors = @(
  'ARENA_PERIOD_BATTLE_MIN','ARENA_PERIOD_SETTLE','_is_battle_period',
  'FL_CLOCK_MIN_PERIOD_SEC','FL_CLOCK_RESYNC_JUMP','FL_CLOCK_THRESHOLDS',
  'BigWorld.serverTime','periodEndTime','periodLength','t_left','t_src','t_period',
  'ARENA_T_LEFT_KEY','ARENA_T_SRC_KEY','ARENA_T_PERIOD_KEY','ARENA_T_SRC_SERVER_CLOCK',
  'ARENA_TIME_LEFT_KEY','ARENA_OVERTIME_KEY','ARENA_TIME_LEFT_NAMES','TIME_LEFT_MAX_S',
  'TIME_LOW_S','_time_low_locked','COUNTDOWN_TIERS','COUNTDOWN_MAX_LINES',
  '_countdown_locked','COUNTDOWN_EVENT_ID','_arena_t_left','_arena_time_left','_arena_overtime',
  'mode_kind','MODE_KIND_STANDARD','MODE_KIND_WAVE','MODE_KIND_FRONTLINE','MODE_KIND_UNKNOWN',
  'MODE_KIND_CONFIRM_SAMPLES','MODE_KIND_FRONTLINE_MIN_TOTAL','_note_team_for_mode_kind',
  '_note_frontline_total','_note_frontline_respawn','_mode_kind_settled','_is_frontline',
  '_numbers_snapshot','FRONTLINE_TEAM_COOLDOWN_S','me.siege','siegeState',
  'SIEGE_STATE_NORMAL','SIEGE_STATE_ENTERING','SIEGE_STATE_ACTIVE','SIEGE_STATE_LEAVING',
  'SIEGE_MANUAL_MIN_SECONDS','SIEGE_DECLARED_MAX_RATIO','SIEGE_FALLBACK_MAX_SECONDS',
  'SIEGE_SWITCH_STALE_SECONDS','_vehicle_mode_kind','MECH_OPENING_TIERS','MECH_OPENING_ORDER',
  'MECH_MAX_LINES_PER_BATTLE','me.dual_shot','me.hull_yaw','_note_vehicle_identity',
  '_reset_vehicle_bound_state','_watch_build_vid','_hit_last_key','vehicle_entity_id',
  'clip_size','_reload_prev_clip_size','size_changed','replay','STATUS_STALE','stale_seconds',
  '_poll_once','battle_end.result','vehicleAmmoList','AmmoController','clip_eta',
  'DEAD_ALLOWED_EVENTS','SPECTATE_ALLOWED_EVENTS','you_respawned','you_shot','BURST_GAP_S',
  'death_quiet_s','_restarted','_clear_derived'
)
$files = @(
  'arbiter.py','state_reader.py','settings.py','__init__.py','phrases.py',
  '<本机路径>\wot-copilot-data-mod\src\wot_copilot_collector.py',
  '<本机路径>\wot-copilot-data-mod\docs\DATA_PROTOCOL.md'
)
$miss = @()
foreach ($a in $anchors) {
  if (-not (Select-String -Path $files -SimpleMatch -Pattern $a -Quiet)) { $miss += $a }
}
"anchors=$($anchors.Count) missing=$($miss.Count)"
$miss
```

> 复核结果以本机 2026-11-09 工作区为准；若之后重命名了常量，以代码为准并同步本页与上面的清单。

---

## 与代码冲突的点

> 口径：**代码 > 本页 > 其他文档**。下面按“文档还写着什么 → 代码实际是什么”列；本轮已顺手修正本页与 `MAINLINE.md` / `COMPANION_ROADMAP.md` 的部分旧文案。

1. **`README.md` §「时间告急提醒」与 §「M3 前线 / 整局倒计时」**：原写“`mode == "battle"` 且 `arena.period == 2`”。代码 `_is_battle_period` 用 `ARENA_PERIOD_BATTLE_MIN <= period < ARENA_PERIOD_SETTLE`（3~4）。**代码为准**；**2026-11-09 已修**：README 两处（`time_low` 判据行、两链共用的相位闸行）都改成 `3 <= arena.period < 4`。
2. **`CHANGELOG_DETAIL.md` 版本记录**：表里直接跳到 v2.33，缺 **v2.30 / v2.31 / v2.32** 三行（也仍缺 v2.14~v2.18）。不是行为冲突，是台账缺口；`MAINLINE.md` 主线 C 仍挂着。（这张表拆分前在 `README.md`。）
3. **`MAINLINE.md` 见设计文档 旧 bullet**：“`you_killed` … `period >= 3` 时一条都不许发（结算期闸）”。按订正语义 `period=3` 是**战斗**，这句话会把整局击杀全吞掉；代码 v1.42 起已改成 `_battle_open` + `mode ∈ (battle, dead)`。本轮已改写该 bullet 并指向本页。
4. **`DATA_PROTOCOL.md` 见设计文档 事件表 `you_killed` 行**：仍写“且 `period < 3`（战斗期；结算期才冒出来的增量不播报）”。同文件的 v1.42 变更记录已说“去掉 period 判据”，代码也确实去掉了。**代码为准**；事件表这一行是旧文。
5. **`DATA_PROTOCOL.md` 见设计文档**：保留“`3` 才是结束”的 v1.2 旧结论与“BR/活动模式局内就会跳 3”的旧论证。订正后 `3 = 战斗`，这段的**结论**（⛔ 不许用 `period` 推 `battle_end`）仍成立，但**论据**已过期；读的时候别把“3=结束”再抄走。
6. **`state_reader.py` 的 `Frame` 注释**：写“`arena.period == 2` 才算‘战斗阶段’”。这是代码注释，不是行为；真正的闸在 `arbiter._is_battle_period`。本轮不动代码，仅记录。
7. **`docs/COMPANION_ROADMAP.md` 见设计文档 M3 行**：写“🟡 v1.40 在做”；实际 v2.23 已实现（仍缺真局采样）。本轮已刷新状态标记。
8. **`docs/MAINLINE.md` 见设计文档 / 表头**：还停在“插件 v2.16 / v2.18”，与工作区 v2.32/v2.33 不符。本轮已刷新。
9. **`README.md` v2.33 行 vs 工作区**：README 已写 v2.33，但 `git log` 里没有 v2.33 提交（`git status` 显示 `arbiter.py` / `phrases.py` / `data/phrases.json` / 测试等均未提交）。文档跑在代码前面；**以工作区代码为准，提交状态见 `git status`**。

---

*本页只写“阶段/模式/字段/闸门”；具体话术与密度在同目录 `SPEECH_TUNING.md` / `SPEECH_FEATURES.md` / `SPEECH_COMBAT.md` / `SPEECH_RELOAD.md` / `SPEECH_DAMAGE.md`（拆分前集中在 `README.md`）与 `COMPANION_ROADMAP.md`，协议字段定义在 mod 仓 `docs/DATA_PROTOCOL.md`。*
