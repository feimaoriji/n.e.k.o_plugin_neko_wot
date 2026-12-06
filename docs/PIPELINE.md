# PIPELINE —— 从 mod 写盘到玩家耳朵的五层数据流

> **读这篇能回答什么**
>
> 1. 一条播报从"游戏里发生"到"玩家听到"，中间经过哪五层？每层的输入/输出/失败长什么样？
> 2. `Frame` 的 `status` 那七个值各是什么判据？哪些状态会让插件**一句话都不说**？
> 3. `_derive` 里到底有哪几个 detector？各自消费哪个协议字段、产出哪个事件 id / tier？
> 4. `announce_queue` 是什么（本仓其实叫什么）？合并/丢弃/优先级/上限/interrupt 各是什么语义？
> 5. 1Hz 的 tick 里干了什么？为什么回调里不能阻塞？
> 6. `verbatim` / `bubble` / `llm` 三种输出各走哪个 SDK 接口？各自的风险是什么？
> 7. 「弹鼓空了。」这句话，从 `me.gun` 到 TTS，每一步是哪个函数？
>
> **本文的锚点约定**：⛔ 不写行号。定位一律用「符号名」或「字符串字面量」，能 git grep -n 一击命中；
> 动态日志只写到字面量前缀。本文描述**当前工作区代码**（含 v2.35 整梭累计 + `you_shot`），
> 不是 README 的版本叙事。
>
> ⚠️ 术语先说清：**本仓没有叫 `announce_queue` 的模块/类**。你说的这一层 =
> `Arbiter` 内部的 `_queue`（类型是 `deque[tuple[str, str, float]]`）+
> `_enqueue` / `_queued_ready` / `_take` / `_purge_expired` / `_discard` / `_clear_queue`，
> 外层再叠一道**宿主**的 `coalesce_key` 顶替。测试文件名是 `tests/test_announce_queue.py`，
> 但它测的是 `_queue`（见 见设计文档）。

## 目录

- 1. 五层数据流
- 2. Frame 状态机
- 3. detectors 清单
- 4. announce_queue（= `_queue` + 宿主 coalesce）
- 5. 节拍：1Hz tick、事件驱动与轮询的边界
- 6. 三种 output_mode
- 7. 一次真实播报的旅程：「弹鼓空了。」
- 锚点自检清单

---

## 1. 五层数据流

```
 ┌─────────────┐   ┌──────────────────────┐   ┌──────────────────┐   ┌────────────────┐   ┌──────────────┐
 │ L0 mod 写盘 │──►│ L1 read_state_file   │──►│ L2 detectors     │──►│ L3 arbiter     │──►│ L5 SDK 输出  │
 │ (py2.7 4Hz) │   │ → Frame              │   │ _derive 14 个    │   │ observe/_pick  │   │ push_message │
 └─────────────┘   └──────────────────────┘   └──────────────────┘   └───────┬────────┘   └──────────────┘
                            ▲                                               │
                            │                                     ┌─────────▼──────────┐
                            └──────── 下一次 tick ────────────────│ L4 announce_queue  │
                                                                  │ = _queue           │
                                                                  └────────────────────┘
```

### L0 —— mod 写盘（写端，不在本仓）

| 项 | 内容 |
|---|---|
| 输入 | 游戏客户端里**公开可读**的数据（自己车状态、队伍计数、已发生事件、结算面板） |
| 输出 | `%LOCALAPPDATA%\WoT_Copilot\state.json`（覆盖写；协议 `schema` / `seq` / `ts` …），排障另写 `mod.log` |
| 谁定义 | 协议文档（mod 仓 `docs/DATA_PROTOCOL.md`），**读端不定义协议、只消费** |
| 失败模式 | ① 写到一半被读到 → L1 判 `malformed_truncated`；② mod 没起/挂了 → `missing` 或 `stale`；③ `schema` 比读端旧 → `unsupported_schema`；④ 字段缺失/类型脏 → 各 detector 自己的"读不到就不猜" |
| 读端锚点 | `default_state_path`、`SCHEMA_VERSION`、`STATUS_OK` 等七个常量 |

> ⚠️ 写端是 4Hz（250ms 一帧）覆盖写，`events` 是**滑动窗口**（不是增量）。这两条是 L1/L3
> 一切"去重 / 重复投递 / 重启判定"设计的根因，别当成实现细节。

### L1 —— `state_reader.read_state_file(path, …)` → `Frame`

| 项 | 内容 |
|---|---|
| 输入 | `path`、`stale_seconds`、`prev_seq`、`now` |
| 输出 | `Frame`（`status` + 解析后的字段；`status != ok` 时其它字段只用于排障） |
| 硬规矩 | **任何异常都变成 `Frame`，不许往外抛**（`read_state_file` docstring 就是这句） |
| 失败模式 | 见 见设计文档 的七状态表；全部**不抛异常** |
| 锚点 | `read_state_file`、`Frame`、`_looks_truncated`、`resolve_state_path` |

### L2 —— detectors（`Arbiter._derive`）→ 合成事件

| 项 | 内容 |
|---|---|
| 输入 | `frame.me` / `frame.team` / `frame.arena` / `frame.mode` / `frame.mode_kind` + 上一帧基线（`_prev_health` 这类基线字段） |
| 输出 | `list[dict]` 合成事件：`seq`（自增）、`id`、`ts`、`payload`、`derived`（恒 True） |
| 硬规矩 | **只读 frame，绝不改 frame/events**；字段缺失/`None`/类型不对 → **该 detector 本帧不出声**（绝不拿 0 顶） |
| 失败模式 | 静默（没有候选）；`reload_detail` 例外，有 `reload trace:` 诊断 |
| 锚点 | `_derive`、`_emit`、`_derived_seq`、`_derived_seen`、`DERIVED_EVENT_IDS` |

### L3 —— arbiter（`observe` → 字符串或 `None`）

| 项 | 内容 |
|---|---|
| 输入 | `all_fresh`（mod 事件 + 合成事件）+ `frame` + `now` |
| 输出 | 一句话（或 `None`），以及只读快照 `last_cue`（`Cue(event_id, level, text, priority)`） |
| 硬规矩 | **一帧最多一条**；所有出口都走 `_announce`（直发 / 插队 / 队列补说） |
| 失败模式 | 各种 `drop` + `reason=`（完整清单见 `ARCH_ARBITER.md` 见设计文档） |
| 锚点 | `observe`、`_pick`、`_announce`、`last_cue`、`Cue` |

### L4 —— announce_queue（= `_queue` + 宿主 coalesce）

| 项 | 内容 |
|---|---|
| 输入 | 被 `min_gap_s` 或"队列非空"拦下、且 id ∈ `DEFERRABLE`（或被 `force=True` 强塞）的句子 |
| 输出 | 下一帧/下一 tick 按 `(档位数值, 档内 PRIORITY)` 补说；或过期/被覆盖 |
| 失败模式 | `queue_full`（超 3 条）、`expire`（过 4 秒）、`discard %s reason=latest_wins`、`clear_queue …` |
| 锚点 | `_enqueue`、`_queued_ready`、`_take`、`_purge_expired`、`_discard`、`_clear_queue`、`PENDING_MAX`、`PENDING_TTL_S` |

### L5 —— SDK 输出（`__init__.py`）

| 项 | 内容 |
|---|---|
| 输入 | `text` + `level` + `event_id`（后者从 `arbiter.last_cue` 抄） |
| 输出 | `push_message` 带上 `visibility` / `ai_behavior` / `parts` / `PUSH_SOURCE` / `priority` / `coalesce_key` / `metadata` |
| 失败模式 | `dry_run=True` → 只打 `[dry-run] 本应说出：%s`；宿主拒收 → `push_message rejected: %s`；宿主 coalesce → 新句顶掉还没出口的旧句；`expires_in_s` 过期 → 宿主不念 |
| 锚点 | `_speak`、`_push_voice`、`_push_bubble`、`_build_metadata`、`_log_push_result`、`PUSH_SOURCE` |

---

## 2. Frame 状态机

七个 `status` 常量，**字面量不是直觉里的 `truncated` / `invalid`**（这是排障时最容易看错的一处）：

| 常量名 | 字面量 | 判据（`read_state_file` 里的分支） | 上层怎么用 | 玩家听到什么 |
|---|---|---|---|---|
| `STATUS_OK` | `"ok"` | 解析成功，且 `seq` 与 `prev_seq` 不同，且 `ts` 不旧于 `stale_seconds` | 正常进 arbiter；首帧走 `prime` | 正常播报 |
| `STATUS_MISSING` | `"missing"` | `FileNotFoundError`，或 `OSError`（权限/被占用，`detail` 写 `unreadable: …`） | `observe` 直接 `return None` | **没有声音**（且无日志） |
| `STATUS_TRUNCATED` | `"malformed_truncated"` | 空文件（`empty file`）；UTF-8 解码崩在**末尾 4 字节内**；`json.JSONDecodeError` 且 `_looks_truncated` 为真（`Unterminated string` 或"没以 `}` 收尾且错误在末尾 2 字符内"） | 同上 | 没有声音（写端下一帧就好了） |
| `STATUS_INVALID` | `"malformed_invalid"` | UTF-8 崩在中间；JSON 坏但不是截断；顶层不是 dict；`seq`/`ts` 缺失或不是数字 | 同上 | 没有声音（真坏，但读端也不告警） |
| `STATUS_UNSUPPORTED_SCHEMA` | `"unsupported_schema"` | `schema` 不是 int，或 `schema < SCHEMA_VERSION` | 同上 | 没有声音（老 mod 的数据不认） |
| `STATUS_DUPLICATE` | `"duplicate"` | `prev_seq is not None and seq == prev_seq`（"这一帧没更新"） | 同上 | 没有声音（数据没动） |
| `STATUS_STALE` | `"stale"` | 由 `stale_seconds` 判旧（`moment` = 传入的 `now` 或 `time.time()`） | 同上 | 没有声音（游戏没在跑/mod 挂了） |

四条使用规则：

1. **只有 `ok` 会进 `prime`**：`_poll_once` 里 `if frame.status == STATUS_OK and frame.seq is not None:`
   才更新 `_prev_seq` 与做首帧基线。非 ok 帧连 `_prev_seq` 都不动。
2. **非 ok 帧在仲裁层完全静默**：`observe` 第一行 `frame.status != STATUS_OK` → `return None`，
   **没有日志**。所以"插件一句话都不说、日志也一行没有"时，第一件事是确认 state 文件本身。
3. **`duplicate` 是"正常但没新内容"**，不是错误：4Hz 写盘、1Hz tick，同 `seq` 被读到很正常。
4. **`schema` 更新方向**：只有 `schema < SCHEMA_VERSION` 拒绝；`schema > SCHEMA_VERSION` 照常解析
   并把 `schema_warning` 置 True（向前兼容）。

---

## 3. detectors 清单

`DERIVED_EVENT_IDS` 一共 **14** 个 id，全部由 `_derive`（或它调用的 `_reload_detail_step` /
`_countdown_step` / `_flush_shot_bursts`）从**状态字段**推导，**不参与** `event.seq` 去重。

| # | detector（函数 / 内联段） | 消费什么 | 产出（event_id + tier） | 默认开关 / 条件 | 边沿判据 |
|---|---|---|---|---|---|
| 1 | `_derive` ① | `me.reload_ratio` | `reload_done` / `default` | `_own_state_gate`（battle + alive） | `prev` < `RELOAD_READY`(0.99) ≤ `cur` |
| 2 | `_reload_detail_step` | `me.gun`（`clip_now` / `clip_size` / `shell_type` / `reloading` / `clip_eta` / `drum` / `boost_ready`） | `reload_detail` + `last_round` / `drum_empty` / `drum_full` / `shell_swap`（`interrupt_*` 三档当前不生成） | `m4_reload_detail` + `state.drum` + `_own_state_gate` | 计数/弹种边沿；`drum_empty` 是**状态锁存** |
| 3 | `_derive` ② | `me.health_ratio`、`me.alive` | `hp_critical` / `default` | 恒开；每局一次额度 | 跌破 `HP_CRITICAL`(0.25) 且 `_hp_armed`；回 `HP_REARM`(0.35) 才重新上膛 |
| 4 | `_derive` ③ | `team.enemy_alive` | `enemy_killed` / `one` / `many`（payload `n` / `left`） | `team_events_enabled`（默认关 → **连候选都不合成**） | `enemy_alive` 下降 |
| 5 | `_derive` ④ | `team.ally_alive`、`me.alive` | `ally_killed` / `one` / `many` | 同上；`alive is True`（自己死那帧交给 `you_died`） | `ally_alive` 下降 |
| 6 | `_derive` ⑤ | `me.fires` | `fire_cleared` / `default` | `battle` | `prev` ≥ 1 且 `cur` 为 0 |
| 7 | `_derive` ⑥ | `_hit_samples`（`you_hit` 驱动）+ `me.health_ratio` | `suppressed` / `default` | 每局 ≤ `SUPPRESS_MAX_PER_BATTLE`(3) | 6 秒窗内 ≥2 条**有效方向** + 方向夹角 >60° + 掉血 ≥10% |
| 8 | `_derive` ⑦ | `team.enemy_alive`、`team.enemy_total` | `enemy_low` / `default` | 每局 1 次（`_enemy_low_count < 1`） | `enemy_alive` 不大于 `ENEMY_LOW_AT`(2) 且 `enemy_total > 0` 且 `alive is True` |
| 9 | `_derive` ⑧-a | `arena.time_left`、`arena.period`、`arena.overtime` | `time_low` / `default` | `countdown_enabled` + 战斗期 | `remaining` 不大于 `TIME_LOW_S`(60)，每局 1 次 + `_time_low_locked` |
| 10 | `_countdown_step` | `arena.t_left` / `t_src` / `t_period` | `countdown` + `countdown_2min` / `countdown_1min` / `countdown_30s` | `countdown_enabled`；`time_left` 缺位时才走 | `t_left` 下降且进了新档；每档一次、总 3 句 |
| 11 | `_derive` ⑨ | `team.ally_alive` / `enemy_alive` | `team_behind` + （分档模式）`mild` / `big` / `endgame` | 标准局；`team_behind_tiers_enabled` 决定走哪支 | 差值 ≤ `TEAM_BEHIND_AT`(-3)；单句模式 2 次/分档模式 3 次 |
| 12 | `_derive` ⑩ | `frame.mode_kind` + `team` | `team_numbers` + 7 个 tier | `battle`；`mode_kind` 只认 `standard`/`wave`/`unknown` | 档位变化 + `_numbers_should_speak` 的 3 秒防抖/关键翻转放行 |
| 13 | `_derive` ⑪（第一个） | 距 `_last_spoken_at` + `mode_kind` | `idle_company` / `default` | `idle_deep_s > 0`（默认 60）+ 本局已说过话 | 空闲 ≥ `idle_deep_s`；一局一次（`_deep_used`） |
| 14 | `_flush_shot_bursts`（v2.35 先经 `ClipBurstWindow`；v2.36 起 `_flush_fire_bursts` 优先） | `_shot_bursts` / `_shot_done` / `_clip_window`（来自 mod 的 `you_shot`）；v2.36：`_fire_seq` / `_fire_done`（来自 `you_fired`） | `you_shot` / `single` / `burst`；v2.36 另有 `clip_pen` / `clip_hit_pen` / `clip_hit_no_pen` / `clip_empty_1|2`（v2.45：`hit` = 命中总数含穿透，`穿 ⊆ 中 ⊆ 发`；违反 → `bad_count_invariant`） | `_own_state_gate`；v2.35 非弹鼓车才累计，drum/参数缺失逐发；v2.36 见过 `you_fired` 就整条走开火序列（**含弹鼓车**，双性格由开火间隔分） | v2.33：同一 victim 静默满 `BURST_GAP_S`(1.0)；v2.35：窗口 deadline + 总跨度软上限，同窗口同 victim 合并；v2.36：`deadline = min(首发+短装填×(容量−1)+0.6, 上一发+max(短装填+0.6, 1.0×aim+0.6), 首发+cap_eff)`（v2.38 余量分档 / v2.42 瞄准项 + 物理闸 / v2.44 上限按本车算，见 `SPEECH_DAMAGE.md`） |

**mod 直发事件**（不是 detector，走 `_consume`）：`battle_start`、`you_killed`、`you_died`、
`you_respawned`、`on_fire`、`fire_out`、`you_damaged`、`you_hit`、`you_assisted`、`module_damaged`、
`crew_dead`、`ammo_low`、`mode_switched`、`battle_end` —— 正好是 `TYPE_COOLDOWN_S` 那 14 个键。
（`you_shot` 特殊：mod 也发同名事件，但它**只进 burst 缓存**，出口永远是合成的那条。）

三条容易踩的语义：

1. **边沿 ≠ 每帧**：4Hz 连读到同一个不动的帧，detector 只在该跨阈值的那一帧出声。
2. **首帧只建基线**：换局/启动后第一帧，`_prev_health` 这类基线字段是 `None` → 不产候选（否则会"一口气干掉 12 个"）。
3. **合成事件不进 `_max_event_seq`**：它们的 `seq` 是 `_derived_seq` 自增，只当渲染种子；
   否则一条合成 seq 就能把"数据端重启"判成永真。

---

## 4. announce_queue（= `_queue` + 宿主 coalesce）

### 4.1 数据结构与四个操作

```python
# 真实注解（arbiter.py）：元素是 (event_id, text, expires_at)
self._queue: deque[tuple[str, str, float]] = deque()
```

| 操作 | 函数 | 干什么 |
|---|---|---|
| 入队 | `_enqueue(event_id, text, now, *, force=False)` | 非 `DEFERRABLE` 且 `force=False` → 直接 `return`（不排队）；`LATEST_WINS` 先 `_discard` 旧的；append；超 `_pending_max` 从**最旧**开始丢（`queue_full`） |
| 挑一条 | `_queued_ready(now)` | 过滤掉 `_type_ready` 假的；按档位数值 + 档内 `PRIORITY` 的元组取最大；同分取最早 |
| 说出来 | `_take(index, now)` | 从队列 `del` 掉，交给 `_announce`（记账、预算、`last_cue` 全在那边） |
| 清 | `_purge_expired` / `_discard` / `_clear_queue` | 过期 / 同类只留最新 / 整队清空（换局、重启、prime、gap_bypass） |

### 4.2 合并（哪些同类会合并）

| 机制 | 集合 | 语义 |
|---|---|---|
| 同类只留最新 | `LATEST_WINS = {you_damaged, you_assisted, enemy_killed, ally_killed}` | 排队的旧值一过期就是错的（血线/战况计数只有最新有意义）。触发点有两处：`_enqueue` 入队前 `_discard`，以及 `observe` 里对**本帧 fresh** 的 `LATEST_WINS.intersection(fresh_ids)` |
| 同帧同档 | `_pick` 的 `best[level]` | 每档只留 `PRIORITY` 最高的一条，输的记 `same_tier_lost_to_`，**不进队列** |
| burst 合并 | `_absorb_shots` + `_flush_shot_bursts` | 同一 victim 的连续 `you_shot` 合成一条 `{n, total}`；**不是队列**，但同样属于"合并"语义 |
| 一梭累计（v2.35） | `ClipBurstWindow` + `_flush_shot_bursts` | 全部非弹鼓车：窗口内按 victim 分组，窗口结束一次性转成 `{n, total}` + `clip_burst/burst/burst_focus`；不同 victim 不合并 |

### 4.3 丢弃

| 方式 | 触发 | 日志 | 会不会还额度 |
|---|---|---|---|
| 过期 | `expires_at` 已到 | `expire %s` | 会（`_refund`） |
| 队列满 | 长度超过 `_pending_max` | `queue_full` | 会 |
| 同类覆盖 | 新的 `LATEST_WINS` 到来 | `discard %s reason=latest_wins` | 会 |
| 整队清 | `gap_bypass` / `arena_reset` / `restart` / `prime` | `clear_queue n=… reason=…` | 会 |
| 根本不让进 | id 不在 `DEFERRABLE` | 调用方已打的 `gap(…)` / `queue_not_empty(…)`（**无** ` -> enqueued`） | — |

`_refund` 只对 `QUOTA_EVENT_IDS`（当前只有 `hp_critical`）生效：没说出来 → `_hp_armed = True`，
下一轮还能再触发。这是"额度绑在说出口、不绑在检测到"的实现。

### 4.4 优先级

队列补说的排序键是**元组**（先档位数值、再 `PRIORITY`），不是单个数字：

- 先比档（90 / 50 / 10）—— 队列里同时躺着 critical 和 warning 时，先补说急的那档；
- 同档再比 `PRIORITY`；
- 再同分取**最早**入队的（`rank > best_rank` 才替换，所以并列时先出现的那条留在 `best_index`）。

### 4.5 上限

| 项 | 常量 / 参数 | 默认 | 备注 |
|---|---|---|---|
| 长度 | `PENDING_MAX` / `_pending_max` | 3 | `max(1, int(pending_max))`；超出从最旧丢 |
| 单条时效 | `PENDING_TTL_S` / `pending_ttl_s` | `max(4.0, min_gap_s + 2.0)` | 构造参数 `pending_ttl_s` 不传 时才用这个公式；显式传值会被 `max(0.0, float(...))` |
| 一梭累计跨度（v2.35 老路径） | `clip_burst_max_s` / `CLIP_BURST_MAX_S` | `10.0` | 总跨度软上限 = `min(短装填 × (容量−1) × 1.2, 本值)`；超了强制出口并开新窗口。v2.44 起只作用于老 mod 的 `ClipBurstWindow` |
| 本梭窗口上限（v2.44） | `clip_cap_k` / `clip_cap_hard` / `clip_cap_base` | `1.15` / `30.0` / `10.0` | `FireSequence` 开梭时算 `cap_eff = min(hard, max(base, 短装填 × 容量 × k))`（`config_speech.clip_cap_eff`）；车辆参数缺失 → `base`，不放宽 |

### 4.6 "说了但被打断"（interrupt）的语义

这个词在本仓要拆成**三个不同的层**，混在一起就会得出错误结论：

| 层 | 机制 | 代码 | 真实效果 |
|---|---|---|---|
| 仲裁层（抢这一帧） | critical 档 + `interrupt_enabled=True` | `observe` 的 critical 分支直接 `_announce`，不看 `_gap_ready` | "阵亡/结算/着火/血线"可以无视 `min_gap_s` 当场说；**不解除同类冷却** |
| 仲裁层（关掉打断） | `interrupt_enabled` 为 False | `_enqueue(..., force=True)` + `interrupt_off` | 连 critical 也排队；通道层 `priority` 由 `_resolve_priority` 从 90 降到 50 |
| 队列层（叙事翻篇） | `GAP_BYPASS = {battle_end, you_died}` | `_clear_queue(reason="gap_bypass")` | critical 直发时**只有这两个 id** 会砸掉已排队的句子（额度还回）；别的 critical 只插队，不清队 |
| 队列层（二次过滤） | `_queued_ready` 里的 `_type_ready` | — | 排队期间同类冷却可能已生效 → 这条被跳过，先补说别的 |
| 宿主层（顶替） | `coalesce_key` | `BATTLE_EVENT_COALESCE_KEY` / `ANCHOR_COALESCE_PREFIX` | 宿主的 `submit` 用**同 key 新句顶掉还没出口的旧句**，**不看 priority**；所以 `you_died` / `battle_end` 各用一把专属 key |
| 宿主层（过期） | `metadata.expires_in_s` | `speech_ttl_for` | 宿主 `_drop_stale` 到点不念（"过时的播报不如不播"） |

⛔ **本插件没有"打断正在朗读的那一句"的 API**。metadata 的 `interrupt_pending` 是**兼容位**，
`_build_metadata` 的注释明写"宿主当前**没有**消费点"；真正生效的只有 `priority`（排序）
+ `coalesce_key`（顶替）+ `expires_in_s`（过期）。详见 `docs/OUTPUT_CHANNEL.md`。

### 4.7 行为清单：`tests/test_announce_queue.py` 的五个用例

用例名就是需求，一条条读：

| 用例 | 钉住的行为 |
|---|---|
| `test_three_in_one_second_speaks_one_and_queues_two` | 同一秒来三条：只说第一条，另外两条**进队列**（`_queue` 里是 `you_assisted` / `you_damaged` 两条），且 条数不超过 `PENDING_MAX` |
| `test_queued_line_is_spoken_when_the_gap_opens` | 间隔一到就先补说排队那句（**哪怕这一帧没有任何新事件**）；说完队列清空 |
| `test_stale_queued_line_is_dropped` | 过了时效（默认 4 秒）还没机会 → 扔掉，队列清空 |
| `test_you_died_cuts_in_and_the_next_line_still_waits` | `you_died` 在间隔期内**插队**说出来；插队那一刻**重新计时**，后面那句照样得等满 `min_gap_s`，且它还在队列里 |
| `test_hp_critical_dropped_from_queue_keeps_its_once_per_battle_quota` | 排队里被过期扔掉的 `hp_critical` **不算说过** → `_hp_armed` 还回 `True`，血还在红线上就能重新触发（`interrupt_enabled` 为 False 时它才走队列） |

> 这五条覆盖的是 v2.4 定的规矩：任意 `min_gap_s` 内最多一条；被拦下的不丢（进有界队列）；
> 过时效才扔；锚点插队也计时；每局一次的额度没说出来就不算用掉。
> ⚠️ 用例的 docstring 里还写着"默认 4 秒时效"—— 那是 `min_gap_s=2.0` 时的特例，
> 公式是 `max(4.0, min_gap_s + 2.0)`。

---

## 5. 节拍：1Hz tick、事件驱动与轮询的边界

### 5.1 1Hz tick 里干了什么

```python
@timer_interval(id="wot_poll", seconds=1, auto_start=True)
async def wot_poll(self, **_):
    ...
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TICK_SECONDS          # TICK_SECONDS = 1.0
    reads = 0
    while True:
        self._poll_once(settings, arbiter, time.time())
        reads += 1
        remaining = deadline - loop.time()
        if remaining <= 0.0:
            break
        await asyncio.sleep(min(settings.poll_interval_s, remaining))
    return Ok({"status": "ok", "reads": reads})
```

- **SDK 的定时器最小 1 秒**（`@timer_interval` 只收 int 秒），所以 4Hz 采样只能塞进 tick 内部。
- 关键注释：装饰器里的 id 必须是**字面量** `"wot_poll"` —— CLI 校验器只认字符串常量节点，
  传 `POLL_TIMER_ID` 会报 `must declare a non-empty id`（`POLL_TIMER_ID` 常量因此只作文档用）。
- `wot_poll` 返回 `Ok({"status": "ok", "reads": reads})`，`reads` 就是这次 tick 采了几次。

`_poll_once(settings, arbiter, now)`（**同步函数**，内部没有 `await`）按顺序做四件事：

1. `PHRASE_BOOK.reload_if_changed()` —— 每帧 stat 一次 `phrases.json`（`(mtime_ns, size)` 变了才重读），
   所以"改话术文件 → 下一帧生效"，不用重启。
2. `frame = read_state_file(resolve_state_path(settings.state_path), stale_seconds=…, prev_seq=self._prev_seq, now=now)`。
3. 首帧（`not self._primed`）→ `arbiter.prime(frame)` + 一行 INFO `neko_wot 首帧对齐基线：`（后面跟 seq / arena / 条数），然后 `return None`；
   否则 `self._prev_seq = frame.seq`。
4. `text = arbiter.observe(frame, now)`；有文本 → `_speak(settings, text, level=cue.level, event_id=cue.event_id)`。

### 5.2 事件驱动与轮询的边界

| 环节 | 类型 | 说明 |
|---|---|---|
| mod → state.json | **轮询**（读文件） | 没有推送/回调；写端 4Hz 覆盖写，读端 1Hz tick 内多次采样 |
| state.json → Frame | 轮询 | 每次 `_poll_once` 一次 `read_state_file` |
| Frame → 候选 | 轮询（边沿） | `_derive` 每帧比较基线，跨阈值才产一条 |
| 候选 → 说出口 | 轮询（`observe` 最后决定） | 没有"事件触发立即说"的路径 —— 连 critical 也是**在这一帧的 `observe` 里**决定 |
| 说出口 → 宿主 | **单向调用** | `push_message(...)` 是普通函数调用，返回值只代表"本地收下了"（`submitted`） |
| 宿主 → 插件 | **不存在** | 插件不接收宿主的回调/事件；`@timer_interval` 与 `@lifecycle` 是唯一的入口 |

所以"事件驱动"在本仓只到"detector 的边沿"这一层；**整条链的驱动源只有一个 1 秒定时器**。

### 5.3 为什么不能阻塞

1. **`wot_poll` 是 `async def`，跑在事件循环里。** 回调里任何同步阻塞（`time.sleep`、同步 HTTP、
   同步大文件 IO、`while` 忙等）都会卡住整个 loop —— 同一进程里的其它插件、消息处理、其它定时器
   全部停摆。这就是代码里唯一等待用的是 `await asyncio.sleep(...)` 的原因。
2. **tick 有 1 秒预算。** 阻塞会让 `remaining` 直接变负 → `reads` 掉到 1，进而漏掉写端 4Hz 的
   事件窗口（`events` 是 16 条滑动窗口，但每 250ms 重发一遍；采样太稀就会漏"只活一帧"的事件）。
3. **`arbiter` 必须是纯函数，时间只能注入。** 模块 docstring：**"不做 IO、不取时钟"**；
   v2.33 的注释也写 **"⛔ 不睡眠"**。这样它才能在用例里用任意 `now` 铺时间线
   （`test_announce_queue.py` 就是用 0.0 / 1.2 / 2.0 / 4.5 这些时刻驱动的）。
4. **时钟注入是测试纪律，不是风格偏好。** 仓库 `tests/clock_guard.py` 会在
   `pytest_runtest_call` 里检查"有没有把 stdlib 的 `time` / `monotonic` / `perf_counter` / `sleep` 换掉"，
   换了就直接 fail —— 所以代码里取时刻的地方必须少而显式（本插件只有
   `_poll_once` 的 `time.time()` 与 `state_reader` 的默认 `moment`）。
   ⚠️ 注意：`observe(frame, now)` 的 `now` 在生产里传的是 **`time.time()`（墙钟）**，不是单调时钟 ——
   `arbiter.py` 里 v2.33 注释写的"（单调）时刻"与实现不符，而 `arbiter` 也不检查单调性
   （墙钟被 NTP 往回拨时，`_gap_ready` / 冷却窗口会一起被影响）。

---

## 6. 三种 output_mode

`output_mode` 决定"这句审过的台词怎么送出去"。三个值：`verbatim`（默认）/ `bubble` / `llm`；
另有 `info_channel` 作为**叠加规则**。

| `output_mode` | 走哪个函数 | SDK 参数（`push_message`） | 出声 | token | 逐字靠什么 |
|---|---|---|---|---|---|
| `verbatim`（默认） | `_push_voice(recommend=True)` | `visibility=[]`、`ai_behavior="respond"`、`metadata` 带复述契约 | **会**（走 LLM → TTS） | 1 次生成 | 软约束：`plugin_recommended_reply` + `max_reply_chars` + `reply_contract` |
| `bubble` | `_push_bubble(...)` | `visibility=["chat"]`、`ai_behavior="blind"` | **不会** | **0**（不建 callback、不起 turn） | 硬保证：LLM 根本见不到这句话 |
| `llm` | `_push_voice(recommend=False)` | 同 `verbatim`，但**不带**复述契约 | **会** | 1 次生成 | 不保证（语义就是自由发挥） |

叠加规则（`_speak` 里的判定顺序，顺序有意义）：

```
if settings.dry_run:                      → 只打 [dry-run] 本应说出：%s，return
cue_level = _cue_level(level)             → 未登记/None → DEFAULT_LEVEL(warning)
priority  = _resolve_priority(settings, cue_level)
coalesce_key = coalesce_key_for(event_id)
if cue_level == info and info_channel == "bubble":  → _push_bubble（压过 output_mode）
if output_mode == "bubble":                          → _push_bubble
否则 → _push_voice(recommend=(output_mode == "verbatim"))
```

**各自的风险**（这是"事实型话术必须 verbatim"的根据）：

- `verbatim`：**不保证逐字**。`_push_voice` 走的是 `ai_behavior="respond"` —— 宿主把它当一次完整
  LLM turn，靠 metadata 里的契约把模型的工作退化成"复述"。`docs/OUTPUT_CHANNEL.md` 把它列为
  **实机待验**项。⚠️ 一旦模型改写，"弹鼓空了"可能变成"你的弹鼓已经打空了哦"，事实没变但长度/口吻会漂。
- `bubble`：**一定不出声**。`blind` 会被 bridge 映射成 `delivery_mode=silent`，宿主还有一道
  `ai_behavior=="blind"` 硬闸。适合"看着就行"的机制回执；如果玩家靠听，它等于没播。
- `llm`：**必然可能被改写**。它连契约都不带，语义就是"让模型自己说"。所以凡是要报**数字/状态**
  的句子（装填、倒计时、伤害、结算、人数）都**不应该**跑在 `llm` 下 —— 这不是代码拦截，是产品口径。
- `info_channel="bubble"`：只降 `info` 档（机制回执最容易被嫌吵），`critical`/`warning` 照旧出声；
  它**压过** `output_mode`（判在 `output_mode` 之前）。

`metadata` 的键（三模式共用 `_build_metadata`，`recommend` 决定带不带契约块）：

| 键 | 出现于 | 作用 |
|---|---|---|
| `plugin` | 全模式 | 恒 `"neko_wot"`（`PUSH_SOURCE`），供宿主/日志归因 |
| `event_id` | 全模式 | 逐句真值；拿不到 `last_cue` 时是**空串** |
| `level` | 全模式 | `critical` / `warning` / `info` |
| `priority` | 全模式 | `LEVEL_PRIORITY` 里该档的数 = 90/50/10；`interrupt_enabled` 为 false 时 critical 降 50 |
| `coalesce_key` | 全模式 | 战况统一 `neko_wot:battle_event`；`GAP_BYPASS` 锚点各用 `neko_wot:battle_anchor` + `:` + event_id |
| `replace_pending` | 全模式 | 恒 `True`（显式声明"同 key 顶替"） |
| `interrupt_pending` | 全模式 | `critical` 且 `interrupt_enabled` 时为 `True`；**宿主无消费点**，兼容位 |
| `expires_in_s` | 全模式 | `speech_ttl_for` 算出的秒数（critical 14 / warning 8 / info 6 / battle_end 60 / battle_start 20） |
| `plugin_recommended_reply` | 仅 `recommend` | 台词原文 |
| `max_reply_chars` / `reply_max_chars` | 仅 `recommend` | 同一个数 `REPLY_MAX_CHARS = 24` |
| `reply_contract` / `battle_reply_contract` / `live_reply_contract` | 仅 `recommend` | 同一份 `REPLY_CONTRACT`（"照这句说，别扩写…"） |

---

## 7. 一次真实播报的旅程：「弹鼓空了。」

场景：自动装填机（`me.gun` 的 `autoreloader` 为 true）的鼓刚被打空，写端这一帧给了
`clip_now` 0、`reloading` true、`mode` "battle"、`me` 的 `alive` true。

| # | 层 | 发生了什么 | 函数 / 锚点 |
|---|---|---|---|
| 1 | L0 | mod 把 `me.gun` 里 `autoreloader` true、`clip_now` 0、`clip_size` 3、`reloading` true，覆盖写进 `state.json` | （写端，不在本仓） |
| 2 | L5→L1 | tick 内某次采样读到这一帧；`seq` 是新的、`ts` 不旧 → `status="ok"` | `wot_poll` → `_poll_once` → `read_state_file` |
| 3 | L1 | 组装 `Frame(status="ok", mode="battle", me={...}, …)`；`me.gun` 原样保留（`_as_dict`） | `Frame` |
| 4 | L3 | `observe(frame, now)`：状态 ok → 不早退；`arena_id` 没变 → 不 `_reset` | `observe` |
| 5 | L3 | `_consume`：没有新事件 → `fresh` 为空（`you_shot` 也没有） | `_consume` |
| 6 | L3 | `_absorb_shots([])` / `_absorb_hits([])` → 空转 | `_absorb_shots` / `_absorb_hits` |
| 7 | L2 | `_derive`：`frame.mode == "battle"` → True；进入 `_reload_detail_step` | `_derive` → `_reload_detail_step` |
| 8 | L2 | `m4_reload_detail=True`；`gun_state_from(me["gun"])` → `GunState(autoreloader=True, clip_now=0, clip_size=3, reloading=True, …)` | `gun_state_from` / `GunState` |
| 9 | L2 | 基线推进（每帧都推，含死亡帧）→ `prev_now` 是上一帧的 `1`、`prev_size` 是 3、`prev_reloading` 为 True | `_reload_prev_clip_now` 等 |
| 10 | L2 | 闸门：`_own_state_gate(battle=True, alive=True)` 过；`clip_now` / `clip_size` / `prev_now` / `prev_size` 都非 None；值域合法；`prev_size` 与 `clip_size` 相等；`state.drum` 真 | `_own_state_gate` / `GunState` 的 `drum` |
| 11 | L2 | `clip_now >= clip_size` 不成立（这一鼓还没补满）→ **不放开锁存**（v2.63：只在补满时放开）；`tier` 判定：`autoreloader and clip_now == 0 and reloading and not self._reload_empty_latched` → `drum_empty`，并合上 `_reload_empty_latched`；锁存已合上 → 静默 + 一行 `reload trace: reason=drum_empty_not_refilled(clip=0/3)` | `_reload_empty_latched` |
| 12 | L2 | 密度闸：`_reload_detail_block_reason("drum_empty", now)` → 上次说出口在 10 秒外（或从没说过）→ `None`（放行） | `_reload_detail_block_reason` |
| 13 | L2 | `_reload_diag = (0, 3, next_round_eta, "clip_eta")`；`_emit(out, "reload_detail", frame, {"tier": "drum_empty"})` | `_emit` |
| 14 | L3 | `_note_history`：这一帧不是 `battle_start`/`battle_end` → 不碰盘 | `_note_history` |
| 15 | L3 | 安静帧早退不成立（`all_fresh` 有 `reload_detail`）；`arbiter: fresh=%s derived=%s` 打出 `fresh` 空、`derived` 含 `reload_detail` | `_brief_ids` |
| 16 | L3 | `_pick`：不是队伍事件、不是 `team_behind`、不是受击事件；`_type_ready("reload_detail")` → 冷却 `0.0` 恒真；`_render` 取到 tier → `PhraseBook` 的 `text("reload_detail", "drum_empty")` → **"弹鼓空了。"**；过 `preach_is_forbidden`（无 ENEMY 词）；`PRIORITY=11` → `best` 的 warning 槽 | `_pick` → `_render` → `_say` → `PhraseBook` 的 `text` |
| 17 | L3 | 预算摘档：`_budget_allows("warning", now)`（单局 40 / 30 秒 3 句，`critical` 才免窗闸）→ 过 | `_budget_allows` |
| 18 | L3 | `arbiter: pick critical=%s warning=%s info=%s` 打出 warning=reload_detail | — |
| 19 | L3 | critical 无 → warning 分支：`_gap_ready(now)` 与 `not self._queue` 都真 → 直发 | `_gap_ready` |
| 20 | L3 | `_announce`：死后静默窗不成立（`_death_quiet_until is None`）→ 预算二次检查过 → `_commit` 记账（`_last_spoken_at`、`_last_type_at` 的 `reload_detail` 项、`_said_counts`、`_reload_last_at`、`_reload_last_tier` 记成 `drum_empty`、`_reload_lines_used += 1`）→ `_budget_record` | `_announce` → `_commit` → `_budget_record` |
| 21 | L3 | 打一行 `speak`（`_reload_suffix` 会拼出 `clip=` / `eta=` / `src=` 后缀）；写 `last_cue = Cue(...)`（event_id / level / text / priority=50） | `_log` / `_src_suffix` / `_reload_suffix` / `Cue` |
| 22 | L3→L5 | `observe` 返回 `"弹鼓空了。"`；`_poll_once` 从 `arbiter.last_cue` 抄 `level` / `event_id` 调 `_speak` | `_poll_once` |
| 23 | L5 | `dry_run=True` → 打 `[dry-run] 本应说出：` 并**结束**（仲裁层的记账已经发生） | `_speak` |
| 24 | L5 | `dry_run=False` → `priority` = `LEVEL_PRIORITY` 的 warning 档 = 50；`coalesce_key` 用 `BATTLE_EVENT_COALESCE_KEY`（不是锚点专属 key）；`info_channel` 不影响 warning；`output_mode` 决定走 `_push_voice` 还是 `_push_bubble` | `_resolve_priority` / `coalesce_key_for` |
| 25 | L5 | `verbatim`：`_push_voice(recommend=True)` → `metadata` 的 `expires_in_s` = `speech_ttl_warning` = 8.0 + 复述契约块 | `_push_voice` → `_build_metadata` → `speech_ttl_for` |
| 26 | L5 | `push_message` 带上 `visibility=[]`、`ai_behavior="respond"`、`parts`、`PUSH_SOURCE`、`priority` = 50、`coalesce_key`、`metadata` | `push_message` |
| 27 | L5 | 宿主拒收（`result.get("submitted") is False`）→ 打 `push_message rejected: %s`；否则静默 | `_log_push_result` |
| 28 | 宿主 | bridge 把它变成一次 proactive turn → LLM 复述 → TTS 出声；`expires_in_s` 内没轮到 → 宿主过期丢弃（不念） | （宿主侧，见 `docs/OUTPUT_CHANNEL.md`） |

**如果它没说出口，断点会停在哪**（同一场景的对账表）：

| 现象 | 断点 | 下一步查 |
|---|---|---|
| 完全没有 `reload trace` / `speak` / `drop` | 第 2~3 步（帧不是 ok，或 `me.gun` 整个不在） | state 文件本身；`gun_absent` |
| `state_gate` | 第 10 步 | `battle` / `me.alive` |
| `field_none`（`missing=` 点名哪个字段） | 第 10 步 | 写端字段 |
| `not_drum` | 第 10 步 | `autoreloader` / `clip_size`（普通单发车本来就不报） |
| `reload_detail_cooldown(` | 第 12 步 | 10 秒共用冷却 + rank 是否够插队 |
| `no_text` | 第 16 步 | `data/phrases.json` 里 `reload_detail` 的 `drum_empty` 档是否被删空 |
| `level_lost_to_` / `same_tier_lost_to_` | 第 16~18 步 | 同帧有更高档/更高位次的候选（一帧只出一条） |
| `gap(` / `queue_not_empty(` | 第 19 步 | 上一句太近 / 队列还有话（`reload_detail` **不在** `DEFERRABLE` → 这一帧就是丢了） |
| `speech_burst(` | 第 17 步 | 30 秒窗满（critical 才免） |
| `speak` 行里出现 `reload_detail`、但玩家没听到 | 第 23~28 步 | `dry_run` / 宿主 `submitted` 为 False / `expires_in_s` 过期 / `output_mode="bubble"` |

---

## 锚点自检清单

- 本文所有反引号锚点都核实过存在（方法同 `ARCH_ARBITER.md` 同名一节：抽 token → 去重 →
  在源码/测试/配置里做子串匹配，`docs/` 不参与匹配以免自证）。
- 用过的命令（在 `plugin/plugins/neko_wot` 下执行）：

```bash
git grep -n -F -- "<锚点>" -- arbiter.py settings.py __init__.py phrases.py state_reader.py history.py
git grep -n -- "<锚点>"          # 不关心文件时
```

**核对结果（本文 474 个去重 token，0 个未命中）**：

| 类别 | 数量 | 判定方式 |
|---|---|---|
| 整串命中 | **428** | token 原样出现在源码/测试/配置里（如 `_queued_ready`、`STATUS_TRUNCATED`、`BATTLE_EVENT_COALESCE_KEY`） |
| 文件路径 | **12** | Test-Path 存在（含 `tests/test_announce_queue.py`、`data/phrases.json`） |
| 调用签名 | **29** | `(` 前的部分在源码里（`_enqueue(` / `_poll_once(` / `push_message(` …），括号内是示意实参 |
| 赋值/常量示意 | **2** | `X =` 前缀在源码里 |
| 日志/格式示意 | **2** | `…` 前的前缀在源码里 |
| 明示非符号术语 | **1** | `announce_queue`：见设计文档 开头已写明本仓没有这个符号，只作外部叫法引用 |

git grep 抽样复核（与 `ARCH_ARBITER.md` 同一批 18 个代表锚点，18/18 命中、0 未命中）。

> 与其它文档的差异（README 的"单局 6 句"、config.example.toml 的 verbatim 描述等）
> 不写进本文，逐条列在交付说明里；本文只以**代码**为准。
