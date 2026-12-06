# 播报能力：造成伤害（you_shot）

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 我造成的伤害（`you_shot`，v2.33；v2.35 整梭累计；v2.36 起骨架换成 `you_fired`）

数据源是 mod **v1.53** 的 `you_shot` 事件（写端**每发一条、不合并**）：

```json
{"victim_id": 1234, "dmg": 368, "gun": 1, "src": "onVehicleHit"}
```

`dmg` 是**这一发**造成的伤害（客户端 `onVehicleHit` arg1，实测 368 / 143）。观战 / 回放 /
死亡期写端不发货。

### 读端义务（⛔ 不猜、不拿别的字段顶）

| 形状 | 行为 |
| --- | --- |
| `victim_id` 缺失 / `null` / 不是整数 | **丢弃**（`drop you_shot reason=bad_payload(victim_id/dmg)`） |
| `dmg` 缺失 / `0` / 负数 / bool / 字符串 | **丢弃**（同上；报"打了 0"没有意义） |

### burst 合并（一梭子一句）

| 项 | 口径 |
| --- | --- |
| 合并窗口 | `BURST_GAP_S = 1.0` 秒。弹夹 / 连发炮相邻两发的间隔实测 **0.3~0.6 秒**，所以"静默满 1.0 秒"= 这一梭打完；窗口只合并、**不限流**（每一梭都有且只有一句） |
| 分梭键 | `victim_id`：同一台的连续命中并成一梭；**不同台各自独立缓存，互不吞并** |
| 出口时机 | 静默满 `BURST_GAP_S` 的那一帧；**一帧最多出一条**（同帧两条会被同档仲裁顶掉一条，剩下的下一帧接着说） |
| 时间源 | 只用 `observe(frame, now)` 传进来的（单调）时刻 —— 不取墙钟、不睡眠、不在事件回调里阻塞 |
| 实时、不累计 | 不做里程碑、不做"累计到 N 千"；被 `min_gap` 挡住时**直接丢、不排队**（排到几秒后的伤害就是过时信息）。v2.33~v2.72 期间 `you_shot` **不吃任何时间冷却**；**v2.73 起同类 20 秒 + 比例门槛**（见下面「v2.73 降频」） |

### v2.35 整梭累计（全部非弹鼓车；10s 软上限）

数据源是客户端 `资源包` 的 `gun.clip.count` / `gun.clip.rate`（短装填 = `60 / rate`），
由 `tools/gen_vehicle_clip_params.py` 生成 `data/vehicle_clip_params.json`（**绝不手抄**）：

| 车辆类型 | 走向 |
| --- | --- |
| **全部非弹鼓车**（含 <1s 连发炮和 >=1s 弹夹炮） | **整梭累计**：窗口内 `you_shot` 先挂起，窗口结束一次性出口、伤害求和；同目标合并，不同目标各一条 |
| **弹鼓 / 自动装填** | 仍走它自己的逐发实时 + `BURST_GAP_S=1.0` 合并，不累计 |
| 车辆参数缺失 / 表里没有 | 按 1.0s 默认值走逐发实时，日志**一行 WARN**（同车只一次），绝不抛异常 |

窗口规则（三个值都是**实测初值，后续要用大量弹夹车实战数据校准**）：

- `deadline = 最后一发时刻 + 短装填 + clip_burst_margin_s`（默认 0.6；**v2.38 起按短装填分档**，
  见下面「v2.38 余量分档」），**每来一发刷新**；
  停手超过 deadline 就收口出口（这就是“瞄一下 / 换目标”的自然边界）；
- 窗口总跨度**软上限** = `min(短装填 × (弹夹容量 − 1) × 1.2, clip_burst_max_s)`（默认 10.0s）；
  超了就强制出口并开新窗口继续累计，同一梭后面的发不会丢；
- **长窗口不再挡其它事件**：`enemy_low` / warning / critical 等照常立即从唯一仲裁队列
  出口，只有“造成伤害”这一组被延后到窗口收口；
- 窗口结束的攒射走既有 `_queue` / 优先级 / 冷却 / 丢弃原因码，不另造旁路队列；
  被拦时也 `force=True` 进队列（一梭的最终结果不能丢）；
- payload 在 `{n, total}` 之外带 `clip_burst` / `burst` / `burst_focus` / `victims` /
  `span_s`，日志尾巴 `… burst=1 focus=1 victims=1 span=8.00s`。
- 协助播报：静默 `assist_quiet_s`（默认 **3.0s**）平铺控制，**取消 delta 分档**
  （“这一波帮得狠”前缀不再出现）；静默期内协助事件增加不会重置伤害窗口的 deadline。
- `clip_params.SHORT_RELOAD_SPLIT_S` 仅保留历史口径，**不再决定是否累计**。

### v2.36 开火序列（`you_fired`）：发 / 中 / 穿 三层

骨架从「命中结果」换成「开火事实」（`docs/BURST_SPEECH.md` 见设计文档~见设计文档）：

```json
{"fire_idx": 12, "gun": 1}
```

- 一梭 = 一串 `you_fired`（每开一发一条，**与中没中无关**）；`you_shot` 退化成
  **三层计数里的两层**：`dmg > 0` = 穿、`dmg == 0` = 命中未穿（v2.45 起「中」= 未穿 + 穿，
  见下面「v2.45 计数口径」）。
- 窗口：`deadline = min(首发 + 短装填 × (容量 − 1) + clip_margin,
  上一发 + max(短装填 + clip_margin, 1.0 × aim_time + 0.6), 首发 + cap_eff)`
  （`clip_margin` **v2.38 起按短装填分档**、`aim` 项 **v2.42 起**、`cap_eff` **v2.44 起按本车算**
  —— 之前是固定 `clip_max = 10.0`；见下面「v2.38 余量分档」「v2.42 瞄准时间 + 两道物理闸」
  与「v2.44 整梭窗口上限」）；⛔ 不再出现"单发立即结梭"（容量 1 的软上限不再塌成 0）。
- 命中归属：落进 `[本发, 下一发)` 的命中记到那一发头上（飞行时间偏移暂借
  `FIRE_FLIGHT_OFFSET_S`，取证后定值）。
- 弹鼓车双性格（P13）：爆发段（鼓内连发）整梭一句；持续段（逐发装填）逐发实时。
- 空梭分级（P12）：一局第 1 次调侃、第 2 次换陪伴、第 3 次起闭嘴（`_empty_clip_count`）。
- 预算：单发 `you_shot` **不占池子**；整梭免 30 秒窗闸（`exempt_window`），
  排队时标记跟着条目走。
- 兼容：没有合法 `you_fired`（老 mod / 字段脏）→ 整条链退回 v2.35，绝不抛异常。
- 装填降噪：弹夹车不再反复说「装满了」（`clip_full_muted`），鼓车照旧。

### v2.38 余量分档（开火序列的收口余量）

`deadline = 上一发 + 短装填 + 余量` 里的**余量**不再全体 `0.6s`，改按短装填分档
（唯一来源 `arbiter.config_speech.fire_margin_for`，纯函数、由 `arbiter.__all__` 导出；
`FireSequence._recompute_deadline` 每次重算都走它）。动机是 2026-11-10 T50/51 实测：
`0.6s` 只比"写端 4Hz + 读端 `poll_interval_s=0.25`"的检测抖动（~0.5s）大一点点，
对 1.5s 短装填等于**没给瞄准留余量** —— 玩家瞄一下再打第 4 发（间隔 2.2~3.0s 很常见）
就把一梭劈成 3+1（一局 4 个弹夹劈了 3 个；后段还被 1.0s 出口 gap 闸丢掉、数字漏念）。

| 短装填 `short_reload_s` | 余量 | 生效 idle = short + 余量 | 举例 |
| --- | --- | --- | --- |
| ≤ 1.0s | **0.6**（现状不变） | ≤ 1.6s | 连发/速射弹夹 0.1~0.6s（PzII、Ares、Blesk…） |
| (1.0, 1.5] | **1.5** | 2.5 ~ 3.0s | T50/51（1.5 → 3.0） |
| (1.5, 2.0] | **1.3** | 2.8 ~ 3.3s | TVP T50（1.796 → 3.1）、T57/58、LTC II（2.0 → 3.3）、Vz.55 CN |
| (2.0, 3.0] | **1.1** | 3.1 ~ 4.1s | AMX 50B（2.5 → 3.6）、Bat 25t（2.727 → 3.8）、Vz.55 |
| (3.0, 5.0] | **0.9** | 3.9 ~ 5.9s | 犀牛类弹鼓（4.0 → 4.9） |
| > 5.0s | **0.8** | — | 155 炮（8.0/10.0）已被 `clip_max=10s` 兜住 |

- 档位边界是**闭区间上界**（1.0 / 1.5 / 2.0 / 3.0 / 5.0 归上一档）；脏值（缺参 / 字符串 /
  NaN）一律走 ≤1.0s 档（0.6）—— 降级时**不放宽**。
- **参数缺失**（表里没这台车 → 兜底 1.0s）→ 仍 0.6，行为与 v2.37 完全一致（回归锚点）。
- 弹鼓车（`drum=true`）走同一条 `FireSequence`，同样受益。
- 配置键 `clip_burst_margin_s` **语义不变**：它只决定 ≤1.0s 档；更长档位一律用上表定稿值。
- `clip_max = 10s` 软上限、三层计数（发/中/穿）、空梭 P12 分级、`you_fired` 缺参降级
  —— **全部不动**。
- 日志可观测：`fire seq start … deadline=… margin=1.50s short=1.50s`（尾部补两字段，
  前面的字段顺序没动）。
- 自检闸：`tests/test_companion_v238_fire_margin.py`（六档逐值 / T50 正例 1.5·1.5·2.6 一梭 4 发 /
  反向对照第 4 发晚 4.0s 切两梭 / 缺参仍 0.6 / 配置键只动 ≤1.0s 档 / 日志字段）。

### v2.42 瞄准时间（**max，不相加**）+ 两道物理闸

**瞄准时间**：`data/vehicle_clip_params.json` 的每台车多一个 `aim_time_s`（客户端
`<aimingTime>`，**完全缩圈时间**，静态白板值；由 `gen_vehicle_clip_params.py` 按
"被选中 `<clip>` 的**同一个炮**"配对取出 —— 双管/多炮车不会串到另一门炮）。窗口的 idle
边界改成：

```
idle_bound = last_fired_at + max(short + margin_tier,   CLIP_AIM_K × aim_time + CLIP_AIM_JITTER_S)
```

- **取 max，⛔ 不是相加**：玩家实际瞄准耗时 = 上一发开火完 → 下一发开火的间隔，与短装填
  **并行**；`short + K×aim` 是把同一段时间算两遍（2026-11-15 用户明确否掉）。
- `CLIP_AIM_K = 1.0`（v2.43 / 2026-11-15 起：用户实测常缩完圈才开火，故取 1.0）、`CLIP_AIM_JITTER_S = CLIP_BURST_MARGIN_S = 0.6`（帧/事件抖动余量）。
- 影响面（205 台 join 实算）：放宽 **56** 台 / 不变 **149**；放宽中位 **+1.20s**、最大
  **+1.98s**（Blesk 0.62→2.60s）；短装填 >2s 的 100 台**一台不动**（只碰速射炮）。
- `aim_time_s` 读不到（老表 / 未覆盖新车）→ 这一项整个不参与，**逐字节退回 v2.38**。
- 数据表：205 台**全部**带上 `aim_time_s`（`git diff` 只多这一列 + `generated` 日期；
  短装填/容量/drum 一个都没变）。其中 **26 台**的 aim 与"tree 里第一个 aimingTime"的
  朴素取法不同（多炮/副炮车，例如 `germany:G187_Taschenratte` 的副炮 clip → 取副炮的 1.9）。

**两道物理闸**（同一帧读 `me.gun` 的只读字段；读不到就退回纯时间判据 = v2.41）：

| 闸 | 判据 | 行为 |
| --- | --- | --- |
| **A 打空** | `clip_now == 0` 且本梭 ≥1 发 | 收口钉在 `empty_seen + EMPTY_GRACE_S(1.0s)`：命中比开火晚到（飞行 ~0.6s），立刻关窗口会让后到的 `you_shot` 走 `drop reason=no_fire_seq`、整梭最后几发的伤害丢掉。**例外**：首次看到打空那一刻 `pen + hit >= fired`（全落账）→ 立刻收口 `reason=empty_all_accounted` |
| **B 没补完** | **非自动装填机**、`clip_now > 0` 且 `clip_eta > CLIP_PENDING_EPS_S(0.05)` | `pending_until = max(pending_until, min(now + clip_eta + margin, 首发 + cap_eff))` —— 子弹没进膛就不许收口；`pending_until` 只增不减，所以 `clip_eta` 归零后**再等 margin** 才收（`reason=clip_pending`）。⛔ 本梭上限 `cap_eff`（v2.44 起按本车算）仍是硬顶。auto-loader（`autoreloader=True`）补弹途中仍能开火，见设计文档 明确它**不走这道闸** |

- 收口日志同一行补 `clip= eta= aim=`（每梭一条，绝不每帧刷）：
  `fire seq close … reason=clip_pending clip=1 eta=0.00 aim=?`。
- 自检闸：`tests/test_companion_v242_aim_window.py`（Blesk 8 发含 0.9s 瞄准停顿只一句 /
  反向无 aim 劈两梭 / 全落账立刻收 / 打空 3-of-4 等 1.0s 宽限且第 4 发仍计入 /
  `clip_eta` 未归零不收口 / aim=None 逐字节回归 / `clip_now=None` 纯时间 / 软上限优先 /
  参数表三种形状 + 真实表 205 台全覆盖）。

### v2.44 整梭窗口上限「按弹夹容量放宽」（只改上限，其余判据不动）

**实机证据**（2026-11-15 21:06~21:08，LTC II = `usa:A175_LTC_II`，弹夹 10 发 / 短装填 2.0s）：

```
fire seq close vehicle=usa:A175_LTC_II … fired=5 reason=soft_cap span=9.09s   ← 第一梭
fire seq close vehicle=usa:A175_LTC_II … fired=5 reason=empty               ← 第二梭
```

根因：`clip_burst_max_s`（`clip_max`）是**绝对秒数**（10.0），与车无关；LTC II 打满 10 发要
~18s。**满弹夹被打成两句。**

**新口径** —— 每次**开梭**时按本车算这一梭的上限（`arbiter.config_speech.clip_cap_eff`，
纯函数、由 `arbiter.__all__` 导出；`Arbiter._start_fire_sequence` 调用、`FireSequence.cap_s` 记住）：

```
cap_eff = min(clip_cap_hard, max(clip_cap_base, 短装填 × 弹夹容量 × clip_cap_k))
```

| 键 | 默认 | LTC II |
| --- | --- | --- |
| `clip_cap_k` | `1.15` | 2.0 × 10 × 1.15 = **23.0s**（≥ 打满的 18s 跨度 + 抖动） |
| `clip_cap_hard` | `30.0` | 谁都不许超过（`16 发 × 2.0s` 算出来 36.8 → 仍按 30.0 收） |
| `clip_cap_base` | `10.0` | 谁都不许窄于（= v2.43 的绝对软上限，慢车不倒退） |

- **车辆参数取不到**（`capacity` / `short_reload` 缺失、脏值、`<= 0`）→ `cap_eff = 10.0`，
  ⛔ **绝不放宽**（降级方向永远是"少并一梭"）。
- **开梭即定**：`FireSequence.cap_s` 在 `__init__` 里记住，之后每来一发都沿用同一个值，
  一梭中途绝不按发重算（打一半改上限比切两梭更难解释）。
- ⛔ **以下一个字节都不动**：`empty`（打空立刻收口，含 1.0s 命中宽限）、闸 B「短装填没补完
  不收口」、`CLIP_AIM_K = 1.0` 的瞄准加成、`clip_burst_margin_s = 0.6` 与 v2.38 余量分档。
- **老路径不跟着放宽**：`clip_burst_max_s = 10.0` 仍是 `ClipBurstWindow`（老 mod / 没发
  `you_fired`）的绝对上限 —— 两个键各管一条路径，避免"一处放宽、一处不放宽"变成两个真相。
- 日志可观测：`fire seq start … short=2.00s cap=23.00s`、`fire seq close … span=18.00s
  cap=23.00s reason=empty`（`cap=` 现在打的是**这一梭**的上限，不再是全局键值）。
- 自检闸：`tests/test_companion_v244_clip_cap.py`（LTC II 满弹夹一句 / 反向 `k=0.5` 切两句 /
  4 发 × 2.5s 仍一句 / 停 3s 仍分两句 / 缺参数回落 10.0 / HARD 30s 仍是硬顶 / 三个配置键接线 /
  老键不再管开火序列）；v236 的"10 秒软上限"用例按新口径改写（LONG 车 → `cap=30.00s`）。

### v2.45 计数口径：整梭的「中」= 命中总数（含穿透）

**拍板**（用户 2026-11-15 21:3x：「计数口径必须改」）::

    发（fired） ⊇ 中（hit） ⊇ 穿（pen）        # 0 <= pen <= hit <= fired
    「中」= 打中几发 —— 命中就算，**打穿的也算中**
    「穿」= 命中的里面打穿几发
    「未穿」= hit − pen（派生值）    「打飞」= fired − hit

**实机证据**（LTC II 2026-11-15 21:08:02：fired=5 / 2 发命中未穿 / 3 发穿透 / 653 伤害）：

| 口径 | 说出来 |
| --- | --- |
| v2.44 及以前（`hit` 只算未穿，三个数被当成并列） | `五发二中三穿，653。` ← **自相矛盾**（中 < 穿） |
| v2.45 起（`hit` = 命中总数） | **`五发五中三穿，653。`** |

- **只改数，不改字**：`phrases.json` / `phrases.py` 的模板**一个字都没动**
  （`{fired}发{hit}中{pen}穿`），改的只是 `{hit}` 填进去的值 = `hits(未穿) + pens(穿透)`。
- **判据用派生值**：`_render_fire_burst` 里凡"原本要未穿数"的条件一律用 `hit − pen`，
  于是全穿（`clip_pen` 冻结文本）、有发没中（`clip_pen_missed`）、零穿（`clip_hit_no_pen`）、
  空梭分级、`shot_hit_in_report=false` 的「X发X穿」全部**语义等价**（数值该变的只有"中"）。
- **硬不变量闸**：出口前校验 `0 <= pen <= hit <= fired`（`_count_invariant_violation`）；
  不成立 → **不播**，只留
  `drop you_shot reason=bad_count_invariant(fired=… hit=… pen=… total=…)`（带四个原始数）。
- **内部判据一律不动**：`FireSequence.hits` 仍是"命中未穿"、`pens` 仍是穿透；闸 A 打空的
  `hits + pens >= fired`、逐发归属、`single_hit_no_pen` / `single_miss` 静默、打尸体闸
  （mod 侧 `dead_victim`）、受击视角话术、弹鼓车逐发表全部原样。
- 日志口径同步：`speak you_shot … hit=5 pen=3` 与 `fire seq close … hit=5 pen=3` 的 `hit=`
  都是**命中总数**（与播报一致）；"未穿"的数只留在内部计数器 `_fire_seq.hits`。
- 自检闸：`tests/test_companion_v245_hit_includes_pen.py`（21:08:02 真值 / 零穿档不变 /
  不变式闸 `pen > hit`、`pen > fired`、`hit > fired` / `shot_hit_in_report=false` 与单发静默 /
  LTC II 两梭逐字回放 / 全穿与"有发没中"等价性）。

### v2.73 降频：同类冷却 20 秒 + 比例门槛（用户 2026-11-28 拍板）

**现场**：黑岩局 **6 分 47 秒说了 21 段**（`you_shot` 每梭一句）→ 太密。
**定调**：**降频，照旧出声**（⛔ 不改走气泡通道、⛔ 不做"累计播报"）。两道闸互不替代：

| 闸 | 口径 | 落点 |
| --- | --- | --- |
| **同类冷却 20 秒** | `DERIVED_COOLDOWN_S["you_shot"] = 20.0`。**整类一档**：击穿 / 未击穿 / 连发都算同一类（按事件 id 判）。20 秒内的第二梭**直接丢、不排队**，日志 `drop you_shot reason=type_cooldown(剩…s)` | `arbiter/config_speech.py` |
| **比例门槛** | 整梭伤害和 `total >= round(0.3 × alpha)` 才播；`alpha` 由 mod 在 `you_shot.payload.alpha` 给出，`None` / 缺失 / `0` / 非数值 → **跳过门槛**。只拦 `total > 0` 的"打穿但太小"，日志 `drop you_shot reason=alpha_ratio(0.3*550=165)` | `arbiter/__init__.py` 的 `_you_shot_alpha_reason`，**唯一调用点**在 `_pick`（渲染/裁决之前） |

- `alpha` 是"这一发/这一梭的基准伤害"：**动态伤害车、自行火炮、查不到表的车由 mod 给 `None`**
  ——"不知道基准"不等于"伤害太小"，⛔ 不拿默认值顶替（`_you_shot_alpha` 只认正有限数字，
  bool / 字符串 / NaN / Inf / 0 / 负数一律当 `None`）。
- **只拦打穿但伤害太小**：`total == 0`（未击穿 / 全跳 / 打飞）**不吃**比例门槛 —— 按任务书
  §规则 3 并入同一条 20 秒冷却、照旧出声（「没打穿他。」）。
- 判定与日志**同一个数**：`0.3 × alpha` 四舍五入到 int 只算一次（`_alpha_ratio_threshold`），
  不会出现"日志写 50、判定按 49 比"。
- **豁免（不受本单任何限制）**：`you_killed` / `you_died` / `hp_critical` / `battle_end` /
  `you_fuze` / `you_shell_params` / `you_sight_ready`（`YOU_SHOT_THROTTLE_EXEMPT` 是这份
  清单的自证常量；代码路径上它们本来就不经过 `you_shot` 的两道闸）。其余事件一个字节不动。
- 自检闸：`tests/test_companion_v273_you_shot_throttle.py`（**9 例**：20 秒冷却与"过了能再说" /
  `dmg=2 alpha=550` 挡 / `dmg=200` 过 + 边界 165·164 / alpha 七种脏值跳过门槛但冷却仍生效 /
  未穿与击穿双向共用冷却 + 未穿不吃门槛 / 7 个豁免事件在冷却中照常出声 /
  alpha 从原始事件带进派生 payload / 老 mod 累计窗口同样受管 / 表常量纯函数逐值）。

### v2.74 火炮命中兜底：`arc == true` 时 `no_fire_seq` 回落单发（任务书 J-插件）

**现场**：真机 T92 HMC（2026-11-28 17:15–17:22）—— 火炮**弹道飞行时间远超射击序列窗口**
（short 2.5 s / cap 10 s），命中回来时序列已经关了 → `drop you_shot reason=no_fire_seq` ×7，
**整局命中一句都没播**。**定调（用户拍板）**：只对火炮放开，弹夹车零影响。

| 规则 | 口径 | 落点 |
| --- | --- | --- |
| `arc` 字段 | `you_shot.payload.arc`（bool，mod 给）；**只认字面 `True`**，`False` / **缺键** / `1` / `"true"` 等脏值一律 `false` | `arbiter/shot.py::_you_shot_arc` |
| `arc == true` + 无 fire seq | `no_fire_seq` **不再丢弃** → 合成单发形状（`fire_burst=True` / `fired=1` / `hit=1` / `pen=1|0` / `total`）**沿用既有单发档**：打穿 `single`「打了 N。」；未穿 `shot_blocked`「没打穿他。」 | `arbiter/shot.py::_absorb_shot_results`（`_fire_seq is None` 分支，**先于** `gun != 0` 的 `coax_rocket` 判定） |
| `arc == false` / 缺键 | **行为一个字节都不变**：主炮 `gun == 0` 仍 `drop you_shot reason=no_fire_seq`；副炮 `gun != 0` 仍走 `coax_rocket` 单句 | 同上，原分支一行未改 |
| 密度 | 仍受既有 **同类 20 秒冷却** 与 **比例门槛**（`alpha` 给了才判）约束；一炮多目标溅射的多条 `you_shot` 靠 20 秒冷却合并，不连珠炮 | `DERIVED_COOLDOWN_S["you_shot"]` / `_you_shot_alpha_reason` |

- 单发形状是**照抄** `_flush_fire_bursts` 的单发出口（`fired == 1`）—— 渲染层、话术表、
  `data/phrases.json` 一个字节没改（⛔ 不新造模板、不新造事件 id、不加新 tier）。
- `arc == true` 命中**不带** `clip_capacity`（火炮不是弹夹车）→ 未穿照播；也不带 `salvo` /
  `autocannon`，不进「整梭」免窗名单（单发本来就是免费句）。
- 诊断：合成出口前留一行 `arc hit victim=N dmg=M`；被冷却/门槛挡下时仍是既有
  `drop you_shot reason=type_cooldown(剩…s)` / `alpha_ratio(…)`。
- 自检闸：`tests/test_companion_v274_arc_no_fire_seq.py`（**9 例**：arc=true 播单发 /
  arc=false 仍丢 / 弹夹车两发合并不变 / 20 秒内第二发被挡 + 过了能再说 / arc 缺键当 false /
  比例门槛照旧 / 同帧溅射只一句 / `_you_shot_arc` 只认字面 True / 未穿回落「没打穿他。」）。

### 话术（`you_shot` 两档）

| 档位 | 条件 | 话术 |
| --- | --- | --- |
| `single` | 一梭只有一发 | `打了 {dmg}。` |
| `burst` | 一梭 ≥2 发（v2.35 及以前） | `连中 {n} 发，打了 {total}。` |
| `clip_pen` | v2.36 开火序列：**穿 > 0 且未穿 == 0**（`hit == pen`） | 全穿（`pen == fired`）走冻结文本 `{fired}穿{pen}，{total}。`（`二穿二，592。` / `三穿三，963。`）；`pen < fired`（有发没中）走 `clip_pen_missed` = `{fired}发{pen}穿，{total}。`（`四发三穿，1230。`） |
| `clip_hit_pen` | v2.36：**未穿 > 0 且穿 > 0**（v2.45 判据用 `hit − pen`） | `{fired}发{hit}中{pen}穿，{total}。`（`五发四中一穿，620。`；`{hit}` = 命中总数，**含穿透**） |
| `clip_hit_no_pen` | v2.36：**未穿 > 0、穿 == 0** | `{fired}发{hit}中零穿，全跳开了……`（`五发五中零穿`；v2.43 起发/中两层不混） |
| `clip_empty_1` / `clip_empty_2` | v2.36：**空梭**（一局第 1 / 第 2 次） | `{fired}发全飞，这梭子白打了。` / `{fired}发又飞了，别急，下一梭还在。`（第 3 次起不说） |
| `shot_blocked` | v2.40：单发**命中未穿**（我方开火，`dmg == 0`） | `没打穿他。`（v2.43 起单发命中未穿**不播**、只留 `drop you_shot reason=single_hit_no_pen`；单发打飞同理 `reason=single_miss`；v2.36 旧档名 `single_hit` 已退役） |

`{fired}` / `{hit}` / `{pen}` 是**中文念法**（"四 / 三 / 一"），`{total}` 是伤害和。

**v2.40 主语拆键**：我方开炮未穿 = `you_shot.shot_blocked`「**没打穿他。**」；受击侧
（敌方打我未穿）= `you_hit.blocked_plain`「**没打穿你。**」—— 两句话分属两个事件组，
⛔ 代码里永远不互相借用（`tests/test_companion_v240_blocked_plain.py` 用记录型
`PhraseBook` 证明走的是哪条键）。

零多余数字（只有伤害 / 发数）、不带敌方名字 / 血量 / 弹种、不给建议；ENEMY / JARGON
两组禁词一个都没有。

### 优先级与静音闸

- 档内位次：`you_killed`(**30**) > `you_shot`(**26**) > `reload_detail`(**11**) ——
  用户 2026-11-08 23:40 拍板的"比装填播报高、比击毁播报低"。
- 与 `you_killed` **同 tick**：击毁先播，伤害那句**丢弃**（击毁话术已含战果，不补一句）。
- 与 `reload_detail` 同帧：伤害先出，装填那一档让位（下一轮边沿照说）。
- 静音闸照抄既有规矩：`_own_state_gate`（`mode == "battle"` + `me.alive is True`）不成立
  → 攒好的梭**丢掉**（`drop you_shot reason=own_state_gate`）；换局 / prime 一律清空缓存；
  回放期写端不发货，读端自然一句都没有。
- 日志尾巴：`speak you_shot level=warning text="连中 3 发，打了 654。" victim=201 shots=3 total=654`。

自检闸 a~j 见 `tests/test_companion_v233_you_shot.py`。
