# 弹夹爆发播报 —— 设计台账（拍板留档）

> 建立 2026-11-09 23:40 ｜ 维护：开发 ｜ 状态：**设计已定稿；插件侧 v2.36 已实现，mod v1.54 待开工**
> 为什么有这个文件：这条线是多次对话里一点点磨出来的（上下文压缩会丢细节），
> **凡是要动手改代码，先读本文件 见设计文档 的拍板表**，别凭记忆重推。
> 插件侧落点见 见设计文档（符号名，⛔ 不写行号）。

---

## 0. 一句话

一次弹夹爆发 = **一次开火序列**（不是一串命中），播报用「发 / 中 / 穿」三层数字，
一梭一句；打完一梭的静默期也正是陪他说话的位置。

---

## 1. 问题是怎么暴露的（2026-11-09 实机，三局）

现有实现（插件 v2.33~v2.35）用 mod 的 `you_shot` 事件做爆发骨架，而这个事件挂在
`arena.onVehicleHit` 上 —— **打穿才有**。所以：

| 现象 | 实测证据（`mod.log` / 插件日志） |
|---|---|
| 打飞、跳弹在数据里完全不存在 | `you_shot` 只在 `onVehicleHit` 里发（v1.53 注释写明 `src: onVehicleHit`） |
| `shots=N` 其实是"中了几发" | 23:32:33 `shots=2 … 连中 2 发，打了 461` |
| 一梭里空一发就被劈成两条 | T57：23:30:59 `打了 399` / 23:31:02 `打了 438`（相隔 3s，同一台车） |
| 单发各自结账 | LTC II 整局 `shots=1 span=0.00s reason=deadline` 连出 5 次 |
| 价值最高的整梭被预算饿死 | 23:23:07 `shots=4 span=6.35s` 被 `speech_burst(n=3/3,窗30s)` 丢弃 |

**真凶结论（用户 2026-11-09 亲口指出）**：
> 实战中大多数一次爆发都会有没打中或者打穿的情况，但那也是一次爆发。我们按伤害窗口来计算爆发可能是错的。

结论：**骨架必须换成"开火事实"**。

---

## 2. 拍板表（逐条，勿再重推）

| # | 拍板内容 | 结论 | 来源 |
|---|---|---|---|
| P1 | 累计窗口会不会变成"累计播报"？ | 不设 T_MAX；一梭一句。理由：本车最大连续输出 = `短装填 ×(容量−1)`，拆成 2~3 次反而不自然。长窗口期间**其他待仲裁事件照常播报**（pending 不进仲裁队列） | 2026-11-09 seq 57929 |
| P2 | 窗口公式 | `deadline = min(首发 + 短装填×(容量−1) + 余量, 上一发 + 短装填 + 余量)`。⚠️ **v2.42 扩展**：idle 那一项改成 `上一发 + max(短装填 + 余量, 1.0×aim + 0.6)`（瞄准与短装填**取 max、不相加**），并叠上两道物理闸（打空 1.0s 宽限 / 没补完不收口，见 见设计文档） | seq 57930 / 57937 / 2026-11-15 拍板 |
| P3 | 余量 | **0.6s**，且必须**含玩家瞄准期**（短装填后常有一小段瞄准再开火）。后续用大量弹夹车实战数据再调。**v2.38 修正：按短装填分档**（0.6 只对 ≤1.0s 的连发弹夹成立，见 见设计文档） | seq 57937 |
| P4 | 短装填要不要实测校准 | **不要**。乘员/配件只影响长装填；按客户端白板值建静态表。天梯模式（最多缩短 50%）留开关，现在不实现 | seq 57929 |
| P5 | 装填边界提前出口 | `clip 由 >0 → 0` 且出现 `clip_eta` / `drum_empty` / `drum_full` → **立刻结梭，不等窗口** | seq 57929 |
| P6 | 队列架构 | **三层**：L0 事件确认层（只累计）→ L1 **唯一**仲裁队列（只收已确认结束的事件）→ L2 预算 + TTS 串行出口。优先级：受击/死亡 > 单发炮实时 > 弹夹整梭 > 协助 | seq 57929/57930 |
| P7 | 协助 | **3.0s 静默**为一轮，静默期内每次台阶增长**重置计时并累加**；**去掉台阶阈值**（1~11 级生命值跨度太大，不能一概而论） | seq 57938 |
| P8 | 弹鼓车（autoreload） | 走**自己的逐发时间表**（rising/falling，没有固定短装填），**爆发自动合成** | seq 57938/57939 |
| P9 | 分组键 | 一梭按**开火序列**分组，派生 `burst`（本梭发数）/ `burst_focus`（同目标连续发数） | seq 57939 |
| P10 | v2.35 A 档（已上机） | 非弹鼓车全部走整梭累计，`clip_max = 10.0s` 软上限 | seq 57988~57991 |
| P11 | 话术口径 | 用社区说法：**「四穿三」「五发五中三穿」**（发数 / 中数 / 穿数）。⚠️ **v2.45：「中」= 命中总数（含穿透）**，三层是包含关系 `穿 ⊆ 中 ⊆ 发`（用户 2026-11-15 21:3x：「计数口径必须改」；此前 `hit` 只算未穿，才会说出「五发二中三穿」）。⚠️ v2.37：三层里的**「中」受配置键 `shot_hit_in_report` 控制**（默认 `true`）；实战嫌"中"吵就设 `false`，退回两层的「X发X穿」（5 发 1 穿 →「五发一穿」），只在日志留 `hit_in_report_off`。全中零穿 / 空梭分级不受影响 | 2026-11-09 23:36 / 2026-11-10 v2.37 / 2026-11-15 v2.45 |
| P12 | 空梭 | **要播，而且要调侃**（情感陪伴 > 数据播报），但分级见 见设计文档 | 2026-11-09 23:36 |
| P13 | 弹鼓车的两种性格 | **弹鼓车 = 「弹夹爆发 + 持续输出」两种性格并存**：弹夹爆发的整梭播报**不能丢**，持续输出期仍逐发实时 | 2026-11-09 23:40 |
| P15 | 击杀能不能被 `speech_burst` 窗吞？ | **不能**：`you_killed` 提 critical（档内 34）+ `BURST_WINDOW_EXEMPT`。**只免 30 秒滑动窗，单局总量照旧计入**（`_speak_times` 照记），队列语义 / `PENDING_MAX` / `TTL` / `LATEST_WINS` 一个字节不动 | 2026-11-22 真局两次 `drop you_killed reason=speech_burst` |
| P16 | 点射/爆发族（`<burst>`，`burst_count > 1`）整梭按什么收口？ | **只认 `clip == 0` 或 `span > cap`**，不许按短装填 deadline 收口（MBT-B 两次扳机隔 4~7s，deadline 4.4s 把它劈成两句）；普通弹夹车的 deadline 保持原样 | 2026-11-23 00:16 MBT-B 实测 |
| P17 | 「全在跳」什么时候能用？ | **仅 `pen == 0`**；`pen >= 1` 用中性数字句（「四发三中一穿，463。」），⛔ 有穿透说"全跳"是说反话 | 2026-11-23 00:16 MBT-B 实测 |

---

## 3. 数据模型：发 ⊇ 中 ⊇ 穿（v2.45 口径定案）

```
发 (fired)  ← arena.onVehicleShot → mod v1.54 的 you_fired（每开一发一条，与中没中无关）
中 (hit)    = 命中未穿（you_shot dmg == 0）+ 穿透（you_shot dmg > 0）
              → 打中几发：命中就算，**打穿的也算中**
穿 (pen)    ← you_shot dmg > 0；命中的里面打穿几发
```

**层层包含（硬不变量）**：`0 <= pen <= hit <= fired`（穿 ⊆ 中 ⊆ 发）；
"未穿" = `hit − pen`（**派生值**），"打飞" = `fired − hit`。
播报出口前校验一次，不成立就**不播**，只留
`drop you_shot reason=bad_count_invariant(fired=… hit=… pen=… total=…)`。

**为什么改（2026-11-15 21:3x，用户：「计数口径必须改」）**：v2.44 及以前 `hit` 记的是
"命中但**未穿**"，三个数被当成**并列**（`hit + pen <= fired`）。LTC II 2026-11-15
21:08:02 那梭（fired=5 / 2 发命中未穿 / 3 发穿透 / 653 伤害）于是被说成
「五发二中三穿」—— "中"比"穿"还少，自相矛盾。现在 `hit` = 命中总数（含穿透）→
「**五发五中三穿，653。**」。⛔ **话术模板一个字都没改**，改的只是填进去的数。

- **发**：`arena.onVehicleShot` 参数实测 `args=(15106334,)`，自己开火时 `mine=1`。
  mod v1.54 把它落成正式事件 `you_fired`。
- **穿**：`you_shot`（v1.53），一发动事件，带 `dmg > 0`。
- **中**：v2.45 起 = 未穿（`dmg == 0`，v1.55 起写端照发）+ 穿透；两路都进同一个时间窗。
  跳弹到底响哪个回调（`onVehicleHit` 带 0 伤害 / `showDamageFromShot` / 其它）仍是 见设计文档
  的遗留取证项 —— 它只影响"未穿"这一层的**来源**，不影响口径本身。

**归属规则**：每一发占据时间窗 `[本发, 下一发)`，落在里面的命中事件记到这一发头上。
这样"中"和"穿"天然对齐到同一发，不用猜。

---

## 4. 架构（三层，沿用 v2.34 定稿）

```
L0 事件确认层（不进仲裁队列，只累计）
     ├ you_fired 序列（弹夹车 / 弹鼓车爆发段）→ 开火窗
     ├ 命中归属（按 见设计文档 时间窗）
     ├ 协助（3.0s 静默为一轮，静默内累加并重置计时）
     └ 其它事件：不经过此层，直接入队
L1 唯一仲裁队列（只收「已确认结束」的事件）
     受击/死亡 > 单发炮实时 > 弹夹整梭 > 协助
L2 预算 + TTS 串行出口
     伤害/协助各自额度，不吃单发炮的额度（详见 见设计文档 预算）
```

---

## 5. 弹鼓车：两种性格并存（P13，重点）

弹鼓车（`me.gun.drum` / autoreload）不是"纯持续输出车"，它有**两段人格**：

| 阶段 | 判据（现成字段） | 播报形态 |
|---|---|---|
| **弹夹爆发段** | 弹鼓里连续出弹（`drum.shape` rising/falling 的连发窗口内） | **整梭一句**：`四穿三，1230。`（和弹夹车同一套骨架，只是窗口用本车逐发表算） |
| **持续输出段** | 逐发装填、鼓未空、间隔超出一个鼓内间隔 | **逐发实时**：`打了 420。` |

- 两段的切换**由开火间隔自己决定**，不需要额外状态机：间隔 ≤ 本车鼓内间隔 + 余量（v2.38 起按短装填分档，见 见设计文档）→ 仍在爆发段；超出 → 爆发段结束、出口，下一发开新段。
- ⛔ 绝不因为"是弹鼓车"就整体退回逐发实时 —— 那样会**丢掉弹夹爆发的整梭播报**（这正是 P13 要防的）。
- 逐发表来源：`data/drum_intra.json`（离线从客户端 XML 生成，238 门弹夹 + 54 门连发 + 36 台弹鼓），运行时按车 tag + `clip_size` 匹配。

---

## 6. 话术模板

**基础形（弹夹爆发的整梭）**

| 情形 | 话术 |
|---|---|
| 全穿 | `四穿四，1680。` / `这梭干净，四发全穿。` |
| 部分 | `五发四中一穿，620。` / `四发三穿，1234。`（「中」= 命中总数，含穿透） |
| 全中没穿 | `三发三中零穿，全跳开了……` |
| 全飞 | `四发全飞，这梭子白打了。` |
| 单发命中未穿（v2.40） | `没打穿他。`（`you_shot.shot_blocked`；⛔ 不借受击侧 `blocked_plain`「没打穿你。」） |
| **低效·跳弹多（v2.55）** | `五发四中一穿，320，全在跳。`（`clip_low_pen`：命中不少、穿得极少） |
| **低效·打飞多（v2.55）** | `五发才中一，750，这梭散了。`（`clip_low_hit`：开得不少、中得极少） |
| **机关炮整梭全跳（v2.55）** | `一梭全跳了。`（`auto_all_ricochet`；`pens == 0` 且 `hits >= 3` 且 `fired >= 10`） |

**低效整梭档（v2.55，用户 2026-11-22 01:5x：「总伤特别低或者击穿率很低的应该单独开一档话术」）** ——
判据是**纯整数、无浮点**，只用插件手里真有的量（`fired` / `hit` / `pen`；没有口径和单发伤害，
所以只能拿"穿/发"这个无口径代理量去判"本来该有的伤害没打出来"）：

| 信号 | 判据 | 含义 |
|---|---|---|
| 击穿率低 | `hits >= 3 且 pens*3 <= hits` | 命中不少，穿得极少（≤1/3） |
| 兑现率低 | `fired >= 3 且 pens*4 <= fired` | 开得不少，打穿总数极少（≤1/4） |

任一成立即进档；命中算多（`hits*2 >= fired`）→ `clip_low_pen`，否则 → `clip_low_hit`。
⛔ 排在 `pens <= 0`（全跳 / 空梭分级）**之后**：那两句已经说"全跳开了""这梭子白打了"，不许再叠；
⛔ `shot_hit_in_report=false` 时整条退回旧话术（这两句模板里有 `{hit}`，与"隐藏中数"冲突）。
每局上限（P12 精神）：两档共用 **5** 次（`CLIP_LOW_EFF_MAX_PER_BATTLE`；2026-11-22 用户按 LTC II 实测从 3 放宽到 5）、机关炮全跳 **2** 次
（`AUTO_ALL_RICOCHET_MAX_PER_BATTLE`），**只在真说出口时扣**；用完后静默留
`drop you_shot reason=clip_low_eff_capped` / `auto_all_ricochet_capped`。
机关炮 `pens >= 1` 维持 `clip_auto_total`（不做低穿细分）；`fired < 10` 算点射，走原规则。

**单发命中未穿的口径（v2.40，用户 2026-11-14 拍板）** —— 这一档只有**我方**语义：
"我开炮打上去了、但没穿"（`you_shot` 的 `dmg == 0`，v1.55 起写端照发）。所以它必须是
**我方键** `you_shot.shot_blocked`「**没打穿他。**」；受击侧「**没打穿你。**」留在
`you_hit.blocked_plain`，两句话分属两个事件组、代码里互不借用（主语一串，就会被听成
"我们没打穿"）。v2.36 的旧档名 `single_hit`「打上去没穿。」已退役、测试锁死不回流。

**「中」可关（v2.37，配置键 `shot_hit_in_report`）** —— 用户 2026-11-10：
"如果后面实战发现'中'太吵了可能还是 X 穿 X 这样最好"。所以三层里的"中"不是硬编码口径：

| `shot_hit_in_report` | "中 + 穿同时存在"那一档 | 日志 |
|---|---|---|
| `true`（默认） | `五发四中一穿，620。`（`clip_hit_pen`，「中」= 命中总数含穿透） | — |
| `false` | `五发一穿，620。`（`clip_pen_missed`：发数 / 穿数两层） | `drop you_shot reason=hit_in_report_off` |

⛔ 只影响这一档：**全中零穿**（`clip_hit_no_pen`，`三发三中零穿，全跳开了……`）与
**空梭分级**（`clip_empty_1/2`）的口径一个字不动 —— 那两句没有"穿"可报，藏掉"中"会变成假话。
写错（非 bool）回落默认 `true`，不抛异常。

**空梭分级（P12）** —— 关键不是语气，是**对象**和**频率**：

1. **怪梭子，不怪他**：说"这梭子白打了""这梭喂空气了"，不说"你打空了"。
2. **分级**：一局第一次空梭 → 调侃一句；连续第二次空梭 → 换陪伴（`别急，下一梭还在`）；第三次之后 **闭嘴**。
3. **时机**：空梭后他多半正卡长装填（20~40s 无枪可打），这是天然的陪伴位 —— 所以空梭句本身是有价值的，不是噪音。

---

## 7. 参数表（当前生效值）

| 参数 | 值 | 说明 |
|---|---|---|
| `clip_margin` | **按短装填分档**（见下表） | 窗口余量（含瞄准期），P3。⚠️ **`0.6` 只对 ≤1.0s 的连发弹夹成立**（v2.38 起分档） |
| `cap_eff`（v2.44） | 按本车算：`min(clip_cap_hard, max(clip_cap_base, 短装填 × 容量 × clip_cap_k))` = 默认 `min(30, max(10, short × cap × 1.15))` | 整梭窗口上限，P10（**v2.44 起不再固定 10.0s**）。LTC II（2.0s / 10 发）→ **23.0s**；参数缺失 → **10.0s**（绝不放宽）。⛔ 只改上限：`empty` / 闸 B / `CLIP_AIM_K` / 余量分档一个字节不动 |
| `clip_burst_max_s`（v2.34 老键） | 10.0s | **只剩老路径**：`ClipBurstWindow`（没发 `you_fired` 的 mod）的绝对软上限。开火序列不再读它 |
| `aim_time` | 每车静态值（`data/vehicle_clip_params.json` 的 `aim_time_s`） | v2.42：客户端 `<aimingTime>`（完全缩圈时间），按"被选中 `<clip>` 的同一个炮"配对取；**与短装填取 max，不相加** |
| `CLIP_AIM_K` | 1.0 | v2.42 拍板：`max(short + 余量, K×aim + 抖动余量)`；205 台影响面：放宽 56 台、中位 +1.20s、最大 +1.98s（Blesk 0.62→2.60s），短装填 >2s 一台不动。**v2.43（2026-11-15）改为 1.0**：用户实测常缩完圈才开火；T50 窗口 `max(3.0, 2.7)=3.0` 不变，Vz.64/Blesk 变 3.10 |
| `CLIP_AIM_JITTER_S` | 0.6 | v2.42：帧/事件抖动余量（= `clip_burst_margin_s`） |
| `EMPTY_GRACE_S` | 1.0s | v2.42 闸 A：打空后给晚到命中的宽限（`clip_now == 0` 时收口钉在 `empty_seen + 1.0`）；首次打空即全落账 → 立刻收口 |
| `CLIP_PENDING_EPS_S` | 0.05s | v2.42 闸 B：**非自动装填机**的 `clip_eta` 大于它才算"没补完"，此时不许收口（仍受本梭上限 `cap_eff` 硬顶）；auto-loader 补弹途中仍能开火，不走这道闸 |
| `assist_quiet` | 3.0s | 协助一轮的静默窗口，P7 |
| `speech budget` | 40 句/局、3 句/30s | 现行全局闸；弹夹整梭应享有高于单发的预算优先权（BUG2 待修） |
| `burst_gap` | 1.0s | 逐发合并（单发炮 / 弹鼓持续段） |
| 短装填 | 静态表白板值 | P4，不做实测校准 |

**v2.42 窗口（每次开火重算）**：`deadline = min(first_bound, idle_bound, started_at + cap_eff)`，
其中 `first_bound` 仍是 P2 原式，`idle_bound = last_fired_at + max(short + 余量,
CLIP_AIM_K × aim + CLIP_AIM_JITTER_S)`。⛔ **不许写成 `short + K×aim`**（瞄准耗时与短装填
并行，相加是重复计算）。`aim` 读不到 → 这一项整个不参与，逐字节退回 v2.38。
两道物理闸与 `1.0s` 命中宽限见 `SPEECH_DAMAGE.md`「v2.42」小节与 `ARCH_ARBITER.md`。

**v2.54 闸 C（弹夹还在掉 → 不许收口）**：`FireSequence.clip_drop_at` = **最近一次"真的掉弹"**
（`note_clip` 的记账分支里写，换弹种退弹 / 建参照值 / 脏值都不算）。在闸 A（`clip_now == 0`）
之后、与闸 B **取大**：:

    hold = clip_drop_at + max(short + 余量, CLIP_DROP_HOLD_S = 1.8)
    hold = min(hold, started_at + cap_s)          # 硬顶仍是本梭上限，绝不越过
    effective = max(effective, hold)              # 只抬不压，绝不缩短任何既有 deadline

依据（2026-11-22 01:32 真机 Vz.71 T 机关炮，弹夹 64）：静态表 `short=0.05`（理论整梭 3.75s）比
真机节奏（~0.1s/发、实际 6.4s）快 → 时间先到、弹夹还在掉，于是一梭被劈成
`fired=16 total=220` + `fired=38 total=458` 两句（实际 678 伤，mod 侧 22 穿 / 678 伤完全对得上）。
闸 A 只看 `clip_now == 0`、闸 B 只看 `clip_eta`（机关炮常为 None/0），都覆盖不了"还在持续下降"。
`CLIP_DROP_HOLD_S = 1.8` 的取法：插件 `wot_poll` 每 **1s** 采样一次弹夹 → 1.0 采样间隔 + 0.6 余量 + 抖动。
⚠️ 它**只**用于"弹夹还在掉时不许收口"，不参与发数/命中归属/话术任何其它口径；上限仍是 `cap_s`。

**v2.69 点射/爆发族（`<burst>`，`burst_count > 1`）的收口**：只认 `clip == 0` 或
`span > cap`（`started_at + cap_s`），**不许**按短装填 deadline 提前收口。依据：2026-11-23
00:16 MBT-B 同一个 6 发弹夹分 3 次扳机（间隔 4~7s），deadline ≈ 3.5 + 0.9 = 4.4s 把整梭
劈成 `fired=2` + `fired=4` 两句；`burst > 1` 时这个 deadline 不再参与。⛔ 普通弹夹车
（`burst_count == 1`）的 deadline 收口**逐字节保持原样**（E1 扩面待拍板）。

**v2.44 本梭上限（开梭即定）** —— `cap_eff = min(clip_cap_hard, max(clip_cap_base,
短装填 × 容量 × clip_cap_k))`，默认 `1.15 / 30.0 / 10.0`（`arbiter.config_speech.clip_cap_eff`，
纯函数；`FireSequence.cap_s` 开梭时记住，之后每发沿用）。动机：2026-11-15 21:06 LTC II（10 发 / 2.0s，打满 ~18s）被绝对 10s 上限劈成 `fired=5 soft_cap` + `fired=5 empty`。
⛔ 车辆参数缺失 → 回落 `clip_cap_base`（10.0），**绝不放宽**；⛔ `empty` / 闸 B / 瞄准项 /
余量分档一律不动；老 mod 的 `ClipBurstWindow` 仍用 `clip_burst_max_s = 10.0`。

**余量分档（v2.38，定稿 ⛔ 不许改数）** —— 代码唯一来源 `arbiter.config_speech.fire_margin_for`
（纯函数，由 `arbiter/__init__.py` 导出；`FireSequence._recompute_deadline` 每次重算都走它）：

| 短装填 `short_reload_s` | 余量 | 生效 idle = short + 余量 | 举例 |
|---|---|---|---|
| ≤ 1.0s | **0.6**（现状不变） | ≤ 1.6s | 连发/速射弹夹 0.1~0.6s（PzII、Ares、Blesk…） |
| (1.0, 1.5] | **1.5** | 2.5 ~ 3.0s | T50/51（1.5 → 3.0） |
| (1.5, 2.0] | **1.3** | 2.8 ~ 3.3s | TVP T50/TVP 46（1.796 → 3.1）、T57/58、LTC II（2.0 → 3.3）、Vz.55 CN |
| (2.0, 3.0] | **1.1** | 3.1 ~ 4.1s | AMX 50B（2.5 → 3.6）、Bat 25t（2.727 → 3.8）、Vz.55 |
| (3.0, 5.0] | **0.9** | 3.9 ~ 5.9s | 犀牛类弹鼓（4.0 → 4.9） |
| > 5.0s | **0.8** | — | 155 炮（8.0/10.0）已被 `clip_max=10s` 兜住 |

- 档位边界是**闭区间上界**（1.0 / 1.5 / 2.0 / 3.0 / 5.0 归上一档）。
- **参数缺失**（表里没这台车 → 兜底 1.0s）→ 仍按 **0.6**，不放宽（v2.37 行为不变）。
- **弹鼓车**（`drum=true`）走同一条 `FireSequence`，同样受益。
- 配置键 `clip_burst_margin_s`（`clip_margin`）**语义不变**：它仍是 **≤1.0s 档**的余量；
  更长的短装填一律用上表的定稿值，配置改不动它们。
- ⚠️ **分档只作用于 `FireSequence`**：`ClipBurstWindow`（老 mod 没有 `you_fired` 时的
  回退路径）仍固定用 `clip_burst_margin_s`（默认 **0.6**），**属已知且有意的差异** ——
  2026-11-10 用户拍板维持 0.6；它几乎不触发，单独分档只会多造一套余量口径。要改先问用户。
- 为什么改（2026-11-10 T50/51 实测）：0.6s 只比"写端 4Hz + 读端 0.25s"的检测抖动
  （~0.5s）大一点点，对 1.5s 短装填等于没给瞄准留余量；玩家瞄一下再打第 4 发
  （间隔 2.2~3.0s 很常见）→ 一梭被劈成 3+1（一局 4 个弹夹劈了 3 个：21:06:22 /
  21:07:15 / 21:08:44），21:08:44 的后段还被 1.0s 出口 gap 闸丢掉、数字漏念。

---

## 8. 待办（v1.54 / v2.36）

**mod v1.54**
- [ ] 新增 `you_fired` 事件：`{"fire_idx": int, "gun": int}`，每发一条，观战/回放/死亡不发（走 `_notify` 闸门白名单外）
- [ ] 跳弹探针：我开火后未出伤的那几发，记录命中回调名 + 参数形状（每局 ≤ 20 行）
- [ ] `verify.py` 加断言；协议文档 `DATA_PROTOCOL.md` 补 `you_fired`

**插件 v2.36**
- [x] 爆发骨架切到 `you_fired`（不再用 `you_shot` 当骨架）→ `_absorb_fired` / `FireSequence`
- [x] 窗口按 P2 公式（`min(首发 + 短装填×(容量−1) + 余量, 上一发 + 短装填 + 余量, 首发 + clip_max)`），
      修掉 `span=0.00s` 立即结梭 → `FireSequence._recompute_deadline`（容量 1 的软上限塌 0 也一并修掉）
- [ ] 「首两发定表、之后自适应」的**实测校准**：按 P4 **明确不做**（短装填只取静态表白板值），留作将来
- [x] 三层计数（发/中/穿）+ 话术模板→ `_render_fire_burst` + `phrases.json` 六个新档
- [x] 弹鼓车双性格→ 开火序列对弹鼓车同样建，整梭 / 逐发由开火间隔自己分
- [x] 空梭分级话术+ 长装填期出口 → `_empty_clip_count` + `EMPTY_CLIP_TIERS`
- [x] 预算修正：单发 you_shot 不够 2 发不占池子；整梭优先 → `_is_free_budget_event` / `exempt_window`
- [x] 装填明细降噪：弹夹车不再反复说「装满了」（每梭打完必然满），只留「最后一发」
      → `_reload_detail_step` 的 `clip_full_muted`（鼓车照旧）

---

## 9. 已知未定项

1. **"中"的取证**：跳弹回调还没数据，需要一次"故意打硬车正面"的样本。
2. **命中归属窗口**的边界：炮弹飞行时间（0.3~1s）会不会让命中落到"下一发"的窗口里 → 取证后定偏移。
3. **天梯模式**短装填缩短 50%：开关预留，未实现。

---

## 10. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-11-09 23:40 | 建文件：沉淀 P1~P13 拍板表、发/中/穿 数据模型、弹鼓车双性格、话术模板、v1.54/v2.36 待办 |
| 2026-11-10 00:00 | 插件侧 v2.36 落地（见设计文档 七项全勾）：骨架换 `you_fired`（老 mod 自动退回 v2.35）、窗口按 P2 公式、三层计数 + 六个新话术档、弹鼓双性格、空梭三级、预算两处修正、装填降噪。验收 **1096 passed / 1 skipped** + ruff `All checks passed`（exit 0）。mod v1.54 仍未开工，`you_fired` 没来之前插件照 v2.35 跑。 |
| 2026-11-10 22:30 | 插件侧 v2.37：① 受击未击穿话术主语定稿 —— 把"你"当宾语（`you_hit.blocked`「弹开了，没打穿你。」/ `blocked_plain`「没打穿你。」；旧句「打过来没打穿。」「打过来被弹开了。」「这发没打穿。」全部退役、测试锁死不回流）；② 新增配置键 `shot_hit_in_report`（默认 `true`）：关掉 = 忽略"中"、整梭退回「X穿X」+ 一行 `hit_in_report_off` 日志（P11 补充见 见设计文档）。全中零穿 / 空梭分级口径不动。 |
| 2026-11-10 22:45 | 插件侧 **v2.38：开火序列「余量分档」** —— `deadline = 上一发 + 短装填 + 余量` 里的余量不再全体 0.6s，改按短装填分档（≤1.0→0.6 / (1.0,1.5]→1.5 / (1.5,2.0]→1.3 / (2.0,3.0]→1.1 / (3.0,5.0]→0.9 / >5.0→0.8，见 见设计文档）。纯函数 `fire_margin_for(short_reload_s)`（`arbiter/config_speech.py`，`arbiter.__all__` 导出）；`clip_burst_margin_s` 键与语义不动（只作用于 ≤1.0s 档）；`clip_max=10s` 软上限、三层计数、空梭分级、`you_fired` 缺参降级全部不动。`fire seq start` 行尾补 `margin= / short=`。新增 `tests/test_companion_v238_fire_margin.py`（16 例）。验收 **1119 passed / 1 skipped** + ruff exit 0。 |
| 2026-11-14 18:40 | 插件侧 **v2.40：单发「命中未穿」拆独立键 `shot_blocked`** —— `you_shot` 组新增 `shot_blocked = ["没打穿他。"]`，`_render_fire_burst` 的单发未穿路径改取它；v2.36 的 `single_hit`「打上去没穿。」退役（测试锁死不回流）。受击侧 `you_hit.blocked_plain`「没打穿你。」**一个字没动**，两键分属两个事件组、代码里互不借用（`tests/test_companion_v240_blocked_plain.py` 用记录型 `PhraseBook` 证明取的是哪条键）。`phrase_matrix` 增一格 `you_shot|blocked_single`，黄金快照 97 → 98 格（预期变更）。零协议变更、零配置键。验收 **1133 passed / 1 skipped** + ruff exit 0 + `snapshot_phrases --check` 0。 |
| 2026-11-15 21:2x | 插件侧 **v2.44：整梭窗口上限「按弹夹容量放宽」**（只改窗口上限）—— `cap_eff = min(30, max(10, 短装填 × 容量 × 1.15))` 每次开梭按本车算（LTC II → 23.0s）；新配置键 `clip_cap_k=1.15` / `clip_cap_hard=30.0` / `clip_cap_base=10.0`；参数缺失回落 10.0（绝不放宽）；`FireSequence.cap_s` 开梭即定；`clip_burst_max_s=10.0` 只剩老 `ClipBurstWindow` 路径。⛔ `empty` / 闸 B「短装填没补完不收口」/ `CLIP_AIM_K` / 余量分档一律不动。背景：2026-11-15 21:06 LTC II 满弹夹被绝对 10s 劈成两梭（`fired=5 soft_cap` + `fired=5 empty`）。新增 `tests/test_companion_v244_clip_cap.py`（9 例）；v236 "10 秒软上限"用例按新口径改写。验收 **1170 passed / 1 skipped** + ruff exit 0 + `gen_event_matrix --check` 0。 |
| 2026-11-15 18:2x | 插件侧 **v2.42：整梭窗口加「瞄准时间」+ 两道物理闸**（见设计文档 拍板）—— ① 参数表每车多 `aim_time_s`（客户端 `<aimingTime>`，按"被选中 `<clip>` 的同一个炮"配对；205/205 覆盖，26 台与朴素取法不同）；② `idle_bound = last + max(short + 余量, 1.0×aim + 0.6)`（v2.43 起 K=1.0）（**max，不相加**；aim 缺失逐字节退回 v2.38）；③ 闸 A 打空 → 钉在 `empty_seen + 1.0s`（首次打空即全落账则立刻收口 `empty_all_accounted`）；④ 闸 B 没补完 → `pending_until` 只增不减、`clip_eta` 归零后再等 margin（`clip_pending`），仍受 `clip_max=10s` 硬顶；⑤ `fire seq close` 补 `clip= eta= aim=`。新增 `tests/test_companion_v242_aim_window.py`（11 例）。验收 **1148 passed / 1 skipped** + ruff exit 0。 |
| 2026-11-15 21:3x | 插件侧 **v2.45：整梭汇总的「中」改成命中总数（含穿透）** —— 口径定案 `穿 ⊆ 中 ⊆ 发`（`0 <= pen <= hit <= fired`），"未穿"= `hit − pen`（派生），"打飞"= `fired − hit`；payload 的 `hit` 改为 `hits + pens`，`_render_fire_burst` 的判据改用派生 `hit_no_pen`、播报填总数，**模板一个字没改**；新增出口前硬不变量 `_count_invariant_violation`（违反 → 不播 + `drop you_shot reason=bad_count_invariant(fired/hit/pen/total)`）。背景：LTC II 2026-11-15 21:08:02（fired=5 / 2 未穿 / 3 穿 / 653）旧口径说成「五发二中三穿」。⛔ 单发未穿静默、`shot_blocked`、空梭分级、burst 合并、受击视角、弹鼓逐发表全不动；事件协议零变更。新增 `tests/test_companion_v245_hit_includes_pen.py`（7 例）；v236/v237/v238/v243 的期望文本与 `hit=` 日志按新口径更新。验收 **1178 passed / 1 skipped** + ruff exit 0 + `gen_event_matrix --check` 0。 |
| 2026-11-23 00:1x | 插件侧 **v2.69**：① `burst_count > 1` 的整梭只认 `clip==0` / `span>cap`，不按 deadline 收口（P16）；② 「全在跳」仅 `pen==0`（P17）；③ 副武器 `you_shot` 降级单句；④ `own_state_gate` 同 tick 死亡豁免。新增 11 例。 |
| 2026-11-22 21:0x | **P14：不做「还剩几秒能打 / 倒计时」这类会过期的播报**（与早前「80% 预警」同一条理由）。用户原话："等 tts 说出来早就过去十五秒了" —— 说话链路端到端延迟约 15 秒量级，任何"还剩 N 秒"的话到了耳朵里已经是错信息。**口径**：过热/冷却/装填这类播报一律只允许**状态陈述**（已经发生的事实，晚说也不假），不许写截止指令或倒计时；`test_the_two_lines_are_state_statements_not_deadline_orders` 是这条的守卫用例。**成因已由用户结案（勿再复验）**：延迟来自 **TTS 本体慢**（2026-11-22 前已实测过）；**队列积压不是原因** —— N.E.K.O 源码本身就对队列里过期的播报做丢弃。所以「调小 `speech_burst_max` / `interrupt_mode=all` 能让话更快到耳朵」这个假设**不成立**，不要再往这个方向优化；话术能做的只有**尽量短**。**推论（同一条理由的反面）**：任何"为了不误报而多等 N 秒再确认"的护栏（如"连续 3 秒认凉"）都是在 15 秒延迟上再叠加，**一律不做**；误报风险靠日志和真局密度观察解决，不靠给播报加延迟。 |

---

## 11. 插件侧落点（v2.36，符号名）

> ⛔ 不写行号（会漂）。全部是 `git grep -n` 能一击命中的符号 / 字面量。

| 拍板 | 落点（`arbiter.py` 为主） |
|---|---|
| P9 分组键 | `FireSequence`（一梭 = 一串 `you_fired`）；`_absorb_fired` / `_note_fired` |
| P2/P3 窗口 | `FireSequence._recompute_deadline`（v2.38 起余量走 `config_speech.fire_margin_for(short_reload_s)`；v2.42 起 idle 项取 `max(short+余量, 1.0×aim+0.6)`；v2.44 起上限走 `config_speech.clip_cap_eff`，落在 `FireSequence.cap_s`）；两道物理闸在 `Arbiter._fire_sequence_deadline`，收口在 `_maybe_close_fire_sequence` |
| P10 软上限 | 同上第三项 `started_at + clip_burst_max_s`；日志 `fire seq close … reason=soft_cap` |
| 见设计文档 归属 | `FireSequence.attribute`（`FIRE_FLIGHT_OFFSET_S`，TODO 取证） |
| 见设计文档 三层 | `_absorb_shot_results`（`dmg>0` 穿 / `dmg==0` 中，`_you_shot_result_fields`） |
| 见设计文档 话术 | `_render_fire_burst`；`phrases.json` 的 `you_shot.clip_pen` / `clip_hit_pen` / `clip_hit_no_pen` / `clip_empty_1` / `clip_empty_2` / `shot_blocked`（v2.40 起；旧名 `single_hit`） |
| P12 空梭 | `_empty_clip_count` + `EMPTY_CLIP_TIERS` |
| P13 弹鼓 | 弹鼓车同样走 `FireSequence`（`_clip_ctx["drum"]` 只进日志/判据，不再决定"退回逐发"）；孤发收口后就是 `single` |
| 预算 | `_is_free_budget_event`（单发免费）/ `_budget_allows(exempt_window=…)` / `_budget_record(free=…)` / `_enqueue(exempt_window=…)` |
| 兼容闸 | `_fire_seen`（唯一开关）、`_switch_to_fire_engine`、`_flush_shot_bursts` 的早退 |
| 装填降噪 | `_reload_detail_step` 里的 `clip_full_muted` |
| 旧 bug | `ClipBurstWindow.soft_cap_s` 下限取 `margin_s`（容量 1 不再同帧结梭） |

用例：`tests/test_companion_v236_fire_sequence.py`。
