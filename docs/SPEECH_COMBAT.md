# 播报能力：时间告急 / 倒计时 / 被夹击

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 时间告急提醒（`time_low`，v2.10 起只认 `arena.time_left`）

判据（`arbiter.py` 的 `_derive` ⑧）：`mode == "battle"` 且 `3 <= arena.period < 4` 且
**`arena.time_left`（显式剩余秒）≤ 60**，一局最多一次。数据源是 mod `v1.27` 起写进
`arena.time_left` 的**整数剩余秒**（协议 见设计文档），插件不做任何换算。

| 情形 | 行为 | 为什么 |
| --- | --- | --- |
| `arena.time_left` **键缺失** | **一句都不报** | 缺键 = "看不到计时"，**不是**剩余 0、更不是"时间到了"；写端读不到字段、或 `>3600` 的回绕脏帧被写端整帧丢弃时，那一帧就是这个形状 |
| `arena.overtime == true`（加时） | **不报**，并把本局的锁**合上** | 加时态 `time_left = 0` 是正常的，喊"时间告急"是错的；合锁是为了"归零 → 加时 → 又跌到 60"不重复 |
| 剩余时间**变长**（加时/换阶段/换模式） | 不重置任何状态 | 变长是合法现象（写端照常采纳），但说过就是说过了 —— 一局仍然只有 1 次 |
| 换局（`arena_id` 变化） | 锁与计数一起清零 | 新一局重新上膛 |
| `arena.time_probe`（写端探针） | **不读** | 探针只给排障看，判定不许依赖它 |
| 别名键 / `period` / `periodLength` / `phase` | **不认、不推** | 推算剩余时间要知道开局时刻（一局从加载就开表、BR 还会中途跳相位）→ 必然偏；算错的倒计时比没有更糟 |

⚠️ 这条提醒**只是文本内容**：它像所有话术一样，会不会真的被念出来取决于宿主通道与
`output_mode`（见 [`CONFIG_REFERENCE.md`](CONFIG_REFERENCE.md) 的「输出模式」一节与 `docs/OUTPUT_CHANNEL.md`）—— `verbatim` / `llm`
下由宿主出声（`verbatim` 只是复述），`bubble` 下只弹气泡不发声。它属 `warning` 档，
`info_channel` 管不到它。

## M3 前线 / 整局倒计时（v2.23，读 `arena.t_left` 推导值）

**缺口不是话术不好，是前线局一句话都没有**：`time_low` 只认 `arena.time_left`（mod v1.27
显式剩余秒），而**前线局那个键整局都不存在**（`DATA_PROTOCOL.md 见设计文档` 注 3：客户端只给
`periodEndTime` / `periodLength` 这类**绝对时间**，写端按红线不做减法反推）。mod **v1.40**
补了 `arena.t_left` / `t_src` / `t_period`（照客户端自己的口径
`max(0, periodEndTime - serverTime)` 每 tick 现算，**是推导值**），本版才开始消费。

### 时间源（三级，取到就停）

| 顺序 | 键 | 用它的条件 | 档位 |
| --- | --- | --- | --- |
| ① | `arena.time_left`（v1.27 显式剩余秒） | 非 bool 数字 | **v2.22 行为一字不差**：≤60 秒一局一句"时间不多了。"，不新增 120/30 档 |
| ② | `arena.t_left`（v1.40 推导值） | 三条**全满足**：`t_src == "server_clock"`、`t_left` 是非 bool 数字、`t_period == 本帧 arena.period` | 120 / 60 / 30 三档（下表），每档一局一次、最多 3 句 |
| ③ | 都没有 | —— | **闭嘴**（⛔ 绝不按 `period` / `periodLength` / `phase` 反推剩余秒） |

两条链共用 `time_low` 原有的相位闸：`mode == "battle"` 且 `3 <= arena.period < 4`（等待/准备/结算
阶段一个字都不说）。

### 四道读端闸（缺一条就不许用这个值）

1. `t_left` 是 `None` / 缺键 / 非数字 → 跳过（**不是 0**）；`t_src` 不是 `"server_clock"`
   （null / 空串 / 别的字符串）、`t_period` 不等于本帧 `arena.period`（= 上个阶段算的值，
   已作废）同样跳过；
2. `t_left == 0` → **一个字都不说**。⛔ **推导值绝不许判战斗结束**（结束只认 `battle_end`）；
3. 本局出现过一次 `overtime is True` → 之后由 `t_left` 驱动的倒计时**整局静音**
   （加时没有确定终点，报"还剩两分钟"就是假信息）。这把锁**独立于** `time_low` 的锁；
4. 换局（`arena_id` 变 / `_clear_derived`）→ 基线、三档额度、加时锁、句数全部清零。

### 三档（只在"进入新档且数值在往下走"时说一次）

| 当前 `t_left` | tier | 话术 |
| --- | --- | --- |
| `(60, 120]` 秒 | `countdown_2min` | 还有两分钟。 |
| `(30, 60]` 秒 | `countdown_1min` | 还有一分钟。 |
| `(0, 30]` 秒 | `countdown_30s` | 剩最后半分钟。 |

- 说出口的那句跟着**当前值所在档**走，不是"跨过哪条线"：两帧之间跨好几档（resync /
  换阶段 / 插件晚启动）时，130 → 25 说"剩最后半分钟"，不会拿"还有两分钟"去配 25 秒。
- `t_left` 回弹（协议允许加时/换阶段）→ **不开口**，已用掉的档位也不复活（额度不还）。
- 额度绑在**说出口**上：被别的句子顶掉的那一档，下一帧只要还在同一档里就能补说；
  一局总上限 3 句。换局首帧只建基线，不拿"接手的局面"当"刚发生的事"。

### 与 `time_low` 的关系 / 日志

- 两个源**互斥**：`time_left` 在就只走 `time_low`（不新增 120/30 档）；只有 `time_left` 缺
  才启用 `t_left` 的三档。两源同帧都缺 → 静音。
- `countdown_enabled = false` → **两个源都不说**（含 `time_low`）。
- `debug_log` 里能看出"这句是谁供的数"：`speak` / `drop` 行尾带 `src=time_left`（显式
  剩余秒）或 `src=t_left`（推导值），例如
  `speak countdown level=warning text="还有两分钟。" src=t_left`、
  `drop countdown reason=countdown_locked(overtime) src=t_left`。

⚠️ **本项还没有真局样本**：现有 `mod.log` 里 **0 条** `fl_clock`（前线倒计时是 mod v1.40
刚加的），本轮只对 **mock 帧 + 协议语义**负责 —— 实机标定要看 `fl_clock threshold` /
`fl_clock summary` 与 `state.json` 里 `t_left` 的真实取值，再决定要不要调阈值。
自检闸 a~i 见 `tests/test_companion_v223.py`。

## 被夹击判据（v2.24，方向源修复）

`suppressed`（"被盯上了"）的判据是：**6 秒窗内挨 ≥2 下 + 来弹方向分散（存在一对夹角 > 60°）**，
**再掉 ≥10% 血**。v2.23 及以前的实现有一处读端 BUG，两条叠在一起才成了"永远误报"：

- 方向取的是 `you_damaged.payload["hitDirYaw"]` —— 协议 见设计文档 的 `you_damaged` **没有这个键**
  （只有 `health / delta / ratio_after / hits / last_ts`）→ 恒为 `None`；
- 方向真正在 `you_hit` 上：`yaw`（**弧度**，世界系「攻击者 → 我」）/ `yaw_deg`（同一个量的度数版）。

于是 `_directions_spread()` 的样本恒为空 → 旧降级路径"没有方向数据 = 当作已分散"返回 `True`，
"被夹击"退化成"6 秒内挨 ≥2 下 + 掉 ≥10% 血"：**同一个人、同一个方向连打两炮也会念"被盯上了"**。

v2.24 起：

| 项 | 口径 |
| --- | --- |
| 方向源 | 只认 `you_hit`：`payload.yaw_deg`（数字）→ 否则 `degrees(payload.yaw)`（弧度）→ 否则 `None`（不猜）。⛔ `you_damaged` 的方向键**一个都不读** |
| 样本 | 一帧最多 1 条；样本由 `you_hit` 驱动（一次物理受击一条），同帧的 `you_damaged` 只算"同一次受击"、不额外记 |
| 参考系 | 判据用**世界系绝对方向差**（两个来弹方向的夹角），**不减** `hull_yaw` —— 车体朝向只属于 v2.22 的受击方位话术，两件事别混 |
| 降级 | 有效方向样本 **< 2** → **不报**（证据不足就不许说"被夹击"）；≥2 且存在一对夹角 > 60° 才报 |
| 密度 | 30 秒同类冷却 + 每局 ≤3 次（不变） |
| 日志 | `speak` / `drop` 的 `suppressed` 行尾带 `hits=n spread=yes\|no yaws=[...]`（1 位小数、最多 4 个；⛔ 不含攻击者 / 距离 / 角度话术） |

⚠️ **行为变化（有意）**："被夹击"从现在起**只在真有两侧来弹时才报** —— 比以前**会少报**。
宁可少报，也不许拿"没有方向数据"当成"方向分散"。零协议变更（只消费 v1.44 已有的
`you_hit.yaw` / `yaw_deg`），**不新增配置键**。自检闸 a~f 见 `tests/test_companion_v224.py`。
