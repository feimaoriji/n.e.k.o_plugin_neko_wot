# ARCH_ARBITER —— 一帧从进入 arbiter 到说出一句话

> **读这篇能回答什么**
>
> 1. 一帧数据进来，`arbiter.py` 到底按什么顺序做判定？哪一步能拦下这句话？
> 2. 同帧好几件事挤在一起，为什么是 A 说了、B 没说？档位和 `PRIORITY` 各管什么？
> 3. 为什么"这句明明该说"却没说？日志里 `drop` 行里的 `reason=` 到底什么意思？
> 4. `min_gap_s` / 3 句 / 30 秒 / 各档冷却 / 单局上限，现在还剩哪几道？各叫什么？
> 5. 关掉某个配置键，会让哪一步失效？
> 6. 拿到一行 `debug_log`，怎么一步步反推到"为什么被丢"？
>
> **本文的锚点约定**：⛔ 不写行号（会漂）。所有定位一律用「符号名」或「字符串字面量」，
> 都能在 git grep -n 里一击命中；动态日志格式只写到**字面量前缀**（例如 `type_cooldown(`）。
> 本文描述的是**当前工作区代码**（`arbiter` 这一版，含 v2.35 整梭累计 + `you_shot`），
> 不是 README 里按版本记的功能清单。
>
> **物理布局（S1 / 2026-11-10 起）**：`arbiter.py` 已拆成 `arbiter/` 包 ——
> `arbiter/__init__.py` 是**状态机本体**（`Arbiter` + `observe` / `_pick` / `_commit` /
> `_announce` / `_consume` / `_derive`、弹夹 shot/clip、装填 reload），
> `arbiter/config_speech.py` / `config_mech.py` / `config_arena.py` 是**纯数据常量层**，
> `arbiter/hitdir.py` 是受击方向纯函数族，`arbiter/render/{values,lines}.py` 是渲染纯函数族，
> `arbiter/_values.py` 是取值卫生。本文提到的符号按名字定位，不受文件位置影响。
>
> ⛔ 本文只写代码里查得到的行为。凡代码里没有的（例如"观战标志位"），
> 一律写「**没有这道闸**」并说明它靠什么间接生效，或标 ⚠️ 未确认 + 怎么确认。

## 目录

- 1. 一页总图：一帧的九道门
- 2. 决策顺序（按代码真实顺序）
- 3. 档位与优先级
- 4. 预算与冷却
- 5. 静音闸矩阵
- 6. 丢弃原因码全表 ★
- 7. 配置键 → 行为映射
- 8. 排障配方
- 锚点自检清单

---

## 1. 一页总图：一帧的九道门

`arbiter` 是**纯函数式**的：模块 docstring 明写「不做 IO、不取时钟、不替换 `{MASTER_NAME}`」，
唯一例外是决策日志（`_log` → 注入的 `logger`）。一帧只有一条出口（`_announce`），
所以下图是**串行**的 —— 没有"说完一句再补一句"。

```
                    ┌──────────────────────────────────────────────┐
 frame (Frame) ───► │ ⓪ status != ok ?            → return None     │  静默（无日志）
                    │ ⓪' _restarted(events) ?     → silent_prime    │  reason=seq_regress
                    └───────────────────┬──────────────────────────┘
                                        ▼
                    ┌──────────────────────────────────────────────┐
                    │ ① 换局？arena != _arena → _reset              │  clear_queue(reason=arena_reset)
                    │ ② _consume(events)   去重 / dup / 数击杀      │  drop … reason=seen(seq=N)
                    │ ③ _absorb_shots      收 you_shot 进 burst     │  drop you_shot reason=bad_payload(…)
                    │ ④ _absorb_hits       采受击样本（方向/血量）  │  （无丢弃，只记样本）
                    │ ⑤ _derive            14 个 detector → 派生    │  见 见设计文档 的 trace / quota 行
                    │ ⑥ _note_history      只在 start/end 两帧碰盘  │  （失败只 WARN）
                    │ ⑦ 无候选且队列空 → return None（安静帧）      │  一行都不打
                    └───────────────────┬──────────────────────────┘
                                        ▼
                    ┌──────────────────────────────────────────────┐
                    │ ⑧ _pick：每档留 PRIORITY 最高的一条           │  team_events_off /
                    │    （内部 10 道过滤，见 见设计文档）                 │  type_cooldown / no_text /
                    │                                               │  forbidden_text / …
                    └───────────────────┬──────────────────────────┘
                                        ▼
                    ┌──────────────────────────────────────────────┐
                    │ ⑨ 预算摘档（speech_budget / speech_burst）    │  drop … reason=speech_budget(…)
                    │    → 再按档位排出一帧的 winner                │  drop … reason=level_lost_to_<档>
                    └───────────────────┬──────────────────────────┘
                                        ▼
          ┌─────────────────────────────┼──────────────────────────────┐
          ▼                             ▼                              ▼
  critical 有？                   warning 有？                    info 有？（elif！）
  interrupt 开 → 直接说            gap 过 且 队列空 → 直接说         idle 过 且 gap 过 且 队列空 → 说
  interrupt 关 → 排队(force)      否则 → 排队(DEFERRABLE 才进)    否则 → 直接丢（不排队）
          │                             │                              │
          └─────────────────────────────┴──────────────┬───────────────┘
                                                       ▼
                                    ┌──────────────────────────────────┐
                                    │ ⑩ 队列补说 _queued_ready → _take  │  按 (档位数值, 档内 PRIORITY) 挑
                                    └──────────────────┬───────────────┘
                                                       ▼
                    ┌──────────────────────────────────────────────────┐
                    │ ⑪ _announce（唯一出口）                          │
                    │    death_quiet → budget → _commit → speak 日志    │
                    │    → last_cue                                     │
                    └──────────────────────────────────────────────────┘
```

**每一步的拦截条件**（一句话版）：

| 步 | 拦截条件 | 被拦后 |
|---|---|---|
| ⓪ | `frame is None` 或 `frame.status != STATUS_OK` | 直接 `return None`，**不打任何日志** |
| ⓪' | 本帧最大 `event.seq` 比见过的最大值**小** = 数据端重启 | `silent_prime reason=seq_regress`，全标记已见 |
| ① | `arena_id` 变了 | 清队列（`arena_reset`）、清派生基线、清冷却；**不清** `_seen` |
| ② | `seq` 已在 `_seen`；或 `you_hit` 的 `dup` 为 1；或 id 不是非空字符串 | 静默跳过（只有锚点 `you_died`/`battle_end` 会打 `seen`） |
| ③ | `you_shot` 的 `victim_id` 不是 int / `dmg` 不是正整数 | 打 `bad_payload(victim_id/dmg)`，这一发不进 burst |
| ③' | v2.36：本局见过 `you_fired` 时，`you_shot` 只做计数（`dmg==0` 记"中"），不再开窗口 | —（没有候选） |
| ⑤ | 各 detector 的边沿没成立 / 字段缺失 / 开关关 / 不在战斗 | 本帧不产候选（多数**无日志**，`reload_detail` 另有 trace） |
| ⑦ | `not all_fresh and not self._queue` | `return None`，**一行都不打**（省日志的关键） |
| ⑧ | 8 道过滤任意一条 | 每道都有自己的 `reason` |
| ⑨ | 单局总量用完 / 30 秒窗满 | `speech_budget(…)` / `speech_burst(…)`；低档再记 `level_lost_to_` |
| ⑩ | 队列空 / `_gap_ready` 假 / 候选的同类冷却未过 | 本帧不说，等下一帧 |
| ⑪ | 死后静默窗内（`battle_end` 除外）/ 预算二次检查 | `death_quiet(剩x.xs)` / `speech_budget(…)` |

---

## 2. 决策顺序（按代码真实顺序）

### 2.1 `observe(frame, now)` 的十二步

顺序就是从 `observe` 第一行往下读的顺序，**不是**按"事件类型"分组。

1. **帧状态闸**：`if frame is None or frame.status != STATUS_OK:` → 直接 `return None`。
   非 ok 帧（`missing` / `malformed_truncated` / `malformed_invalid` /
   `unsupported_schema` / `duplicate` / `stale`）在仲裁层**完全静默**，连一行日志都没有。
2. **刷新局模式**：`self._mode_kind = frame.mode_kind` —— 只为 `_effective_cooldown`
   在 `_pick` / 队列补说两处按前线模式放宽队伍冷却（那两处拿不到 frame）。
3. **数据端重启兜底**：`_restarted(frame.events)` 为真 → `_log("silent_prime reason=seq_regress n=%d")`
   → `_restart_quietly(...)` → `return None`。这一帧的事件是"重启前就发生的"，说了等于复述历史。
4. **换局**：`arena = frame.arena_id or ""`；`arena != self._arena` → `_reset(arena)`
   （清同类冷却时刻、`_last_spoken_at`、击杀数、队列（`arena_reset`）、`_last_damage_text`、
   全部派生基线；**故意不清 `_seen`**，理由见 `_reset` docstring）。
5. **收事件**：`fresh = self._consume(frame.events)` —— 按 `event.seq` 去重（`_seen`，上限 `MAX_SEEN`），
   跳过非字符串 id，跳过 `_is_duplicate_hit`（`you_hit` 的 `dup` 为 1），顺带数 `you_killed` 的 `_kills`。
6. **收伤害**：`fresh = self._absorb_shots(fresh, now)` —— 把 `you_shot` 从候选里**摘掉**，
   按 `victim_id` 进 burst 缓存（`BURST_GAP_S` 静默判一梭打完）。原始 `{victim_id, dmg}` **永不直接渲染**。
7. **采受击样本**：`self._absorb_hits(fresh, now)` —— 一帧最多记一条样本（`you_hit` 驱动），
   给 `suppressed` 和被夹击判据用；必须在 `_derive` 之前，因为要用"这一下之前"的 `_prev_health`。
8. **派生**：`derived = self._derive(frame, now)` —— 14 个 detector，见 `PIPELINE.md` 见设计文档。
9. **战绩账本**：`self._note_history(all_fresh, frame, now)` —— 只在 `battle_start` / `battle_end`
   两帧读盘/写盘（`_history_read` / `_append_history`），失败只 WARN，不影响播报。
10. **安静帧早退**：`if not all_fresh and not self._queue:` → `return None`。
    ⚠️ 这一条在 `_derive` **之后**，所以 `_derive` 内部的日志（`reload trace:`、
    `countdown_locked(…)`、`quota_used`、`drum_full_not_topped_up(…)`）在安静帧**照打** ——
    "安静帧一个字都不打"只对第 11 步之后的 `arbiter:` / `drop` / `speak` 行成立。
11. **选人**：`picks = self._pick(all_fresh, frame, now)` → 见 见设计文档；随后按档做预算摘档
    （`_budget_allows`），再排 winner（`next(level for level in LEVELS if level in picks)`）。
12. **出口分支**（顺序即优先级）：
    - `critical` 有 → `interrupt_enabled` 假：`_log_drop(event_id, "interrupt_off", tail=" -> enqueued")`
      + `_enqueue(..., force=True)` + `return None`；开：`event_id in GAP_BYPASS` 时先
      `_clear_queue(reason="gap_bypass")`，然后 `return self._announce(...)`（**无视 `min_gap_s`**，
      但**不解除同类冷却**）。
    - 否则 `warning` 有 → `if self._gap_ready(now) and not self._queue:` 直发；
      否则打 `_block_reason(now)`（`gap(…)` 或 `queue_not_empty(n=…)`），
      只有 `DEFERRABLE` 的 id 会真的进队列（`_enqueue` 内部自己也再过滤一次）。
    - 否则 **`elif`** `info` 有 → `_idle_ready(now)` 与 `_gap_ready(now)` 都真、`_queue` 为空 才直发；
      否则打 `_info_block_reason(now)` 并**直接丢**（info 永不排队）。
      ⚠️ 因为是 `elif`：同帧只要有 warning 候选（哪怕它被 gap 拦下），info **这一帧连候选都不算**。
    - 最后：`if self._queue and self._gap_ready(now):` → `_queued_ready(now)` 挑一条 → `_take(index, now)`。
      队列补说**不检查** `_idle_ready`（info 从不进队列），排序键是
      `(LEVEL_PRIORITY[level], PRIORITY.get(event_id, DEFAULT_PRIORITY))`。

### 2.2 `_pick(...)` 内部的十道过滤（顺序不能换）

对 `all_fresh` 里的每个事件，逐条过：

| # | 判定 | 命中/不命中 | 日志 |
|---|---|---|---|
| 1 | `event_id in TEAM_EVENT_IDS and not self.team_events_enabled` | 命中 → 跳过 | `team_events_off` |
| 2 | `event_id == "team_behind" and _is_frontline(frame.mode_kind)` | 命中 → 跳过 | `frontline_team_behind` |
| 3 | `event_id == "you_hit" and self.track_break_enabled` → `_track_tier_for(...)` | 算出断带档 → **跳过第 4、5 道**（断带句不吃 C5 闸、也不吃 `you_hit` 的同类冷却） | — |
| 4 | `hit_reaction_enabled and event_id in HIT_REACTION_EVENT_IDS and track_tier is None` → `_hit_reaction_block_reason(now)` | 非 None → 跳过 | `hit_merged(…)` / `hit_reaction_cap(…)` / `hit_reaction_cooldown(…)` |
| 5 | `not self._type_ready(event_id, now)` | 冷却未过 → 跳过 | `type_cooldown(剩x.xs)` |
| 6 | `text = self._render(event, frame)` 为 `None` | 渲染不出来 → 跳过 | `no_text` |
| 7 | `preach_is_forbidden(text)` | 命中 ENEMY 组 → 跳过 | `forbidden_text` |
| 8 | `event_id == "you_died"` 的身份闸（payload `deaths`） | 与上次同一个 `deaths` → 跳过 | `death_already_spoken(deaths=N)` |
| 9 | `event_id == "you_damaged" and text == self._last_damage_text` | 同句复读 → 跳过 | `repeated_text` |
| 10 | 同档竞争：`rank > current[0]` 才替换 | 输的一方 → 跳过 | `same_tier_lost_to_` |

> 第 6 道 `_render` 会顺手写 `_rendered_tier[event_id]`（记住"这句属于哪个 tier"），
> `_commit` 靠它在**说出口**时记额度/推进状态；被丢弃的候选会 `_rendered_tier.pop(...)`，
> 免得下一句读到上一句的 tier。

### 2.3 `_announce(...)` 的三道（唯一出口）

直发、插队、队列补说**三条路都走这里**（`_take` 也调它），所以它是记账的唯一落点：

1. **死后静默窗**：`quiet = self._death_quiet_reason(now)`；非 None 且
   `event_id not in DEATH_QUIET_BYPASS`（= 只有 `battle_end` 放行）→ `_log_drop(event_id, quiet)` + `return None`。
2. **预算二次检查**：`_budget_allows(level, now)` 假 → `_budget_dropped += 1` + `_log_drop` + `return None`。
   （第一次检查在 见设计文档 第 11 步；`_enqueue` 故意**不**做第三次，见它的 docstring。）
3. **记账 + 出口**：`_commit(event_id, now, text)` → `_budget_record(now)` →
   `_log('speak %s level=%s text="%s"…')` → 更新 `last_cue`（`Cue(event_id, level, text, LEVEL_PRIORITY[level])`）
   → 返回 `text`。

### 2.4 `_commit(...)` 记了什么（"说出来"才记账）

顺序：`_last_spoken_at`、`_last_type_at[event_id]`、`you_died` 开静默窗、`_said_counts`、
`idle_company` 的 `_deep_used`、`you_damaged` 的 `_last_damage_text`、取走 `_rendered_tier`，
然后按 tier/event_id 分派：

| 分支 | 记账 |
|---|---|
| `you_hit` + tier 属 `TRACK_BREAK_TIER_SET` | `_track_line_times.append(now)`，**不占** C5 的 8 句额度 |
| 否则 `hit_reaction_enabled and event_id in HIT_REACTION_EVENT_IDS` | `_hit_lines_used += 1`、`_last_hit_line_at = now`、`tier == "swarm"` 时 `_hit_merged_at = now` |
| `tier == "mech"` | `_mech_lines_used += 1` |
| `you_hit` + tier 以 `HIT_DIRECTION_TIER_PREFIX` 开头 | 推进 `_last_hit_dir_band` / `_last_hit_dir_at`（同档 8 秒只说一次） |
| `enemy_low` | `_enemy_low_count += 1` |
| `time_low` | `_time_low_count += 1`、`_time_low_locked = True` |
| `countdown` | `_countdown_count += 1`、tier ∈ `COUNTDOWN_TIER_SET` 时 `_countdown_tiers_used.add(tier)` |
| `team_behind` | `_behind_count += 1`、`_behind_active = True`、tier 属 `TEAM_BEHIND_TIERS` 时记 `_behind_tiers_used` |
| `reload_detail` | `_reload_lines_used += 1`（**只统计**）、`_reload_last_at = now`、`_reload_last_tier = tier` |

---

## 3. 档位与优先级

### 3.1 三层，各有唯一真相

```
EVENT_LEVELS[event_id]  →  critical / warning / info      ← 跨档的硬边界
        │
        ├─ LEVEL_PRIORITY[level] → 90 / 50 / 10           ← 通道层 push_message(priority=…)
        │
        └─ PRIORITY[event_id]    → 档内谁先念             ← 作用域**只有同档**
```

- 跨档：高档永远压低档，**与 `PRIORITY` 数字大小无关** —— `you_died`(50) 与 `you_damaged`
  （没有 `PRIORITY` 条目，取 `DEFAULT_PRIORITY`(10)）不在同一档，两个数字不可比。
- 未登记的 id → `DEFAULT_LEVEL`（= `warning`），`_level_of` 不抛异常。
- 队伍事件在**运行时**被 `_level_of` 强降 `info`（静态表里它们仍是 `warning`）。

### 3.2 `EVENT_LEVELS` 概览（28 个 id：critical 4 / warning 18 / info 6）

> **播报事件档位/闸门全表见 [`docs/EVENT_MATRIX.md`](EVENT_MATRIX.md)（由 `tools/gen_event_matrix.py` 生成，勿手抄）。**
> 这里不再抄第二份；下面只列「默认是否播」不是“是”的例外，以及几条仲裁侧备注。

「默认是否播」= 默认配置下、事件到达/条件成立时**会不会成为候选**（不含 `min_gap_s`、
同类冷却这类时序闸；也不含"这一帧被更高档压掉"）。其余 16 个（critical 4 / warning 9 /
info 3）默认就是“是”，不在此表重复。数量由 `tests/test_event_levels.py` 的
`test_tiers_partition_the_table_without_leftovers` 锁死。

| event_id | 档位 | 默认是否播 | 仲裁侧备注 |
|---|---|---|---|
| `you_shot` | warning | 条件 | 需 mod 发 `you_shot`；burst 合并后一句；`_own_state_gate` 不成立则整梭丢 |
| `enemy_killed` | warning | **否** | `team_events_enabled=False`；打开后运行时降 `info` |
| `ally_killed` | warning | **否** | 同 `enemy_killed` |
| `suppressed` | warning | 条件 | 6 秒窗内 ≥2 条**有效方向**样本 + 掉血 ≥10% + 每局 ≤3 |
| `enemy_low` | warning | 条件 | 需 `enemy_total > 0`（v2.6 修"开局空枪"）；每局 1 次 |
| `time_low` | warning | 条件 | 只认 `arena.time_left`；战斗期；每局 1 次 + `_time_low_locked` |
| `countdown` | warning | 条件 | 只认 `arena.t_left`（三级取源）；120/60/30 三档各一次，总 3 句 |
| `team_behind` | warning | 条件 | 标准局；每局 2 次（分档模式 3 次）；前线整条不发 |
| `reload_detail` | warning | 条件 | 需 `me.gun` + 弹鼓车；八档里三档 `interrupt_*` 默认**不生成** |
| `reload_done` | info | 条件 | 需 `reload_ratio` 由 <0.99 跨到 ≥0.99 + `_own_state_gate` |
| `team_numbers` | info | 条件 | 需 `ally_alive`；`mode_kind` 只认 `standard`/`wave`/`unknown` |
| `idle_company` | info | 条件 | `idle_deep_s > 0`（默认 60）+ 战斗 + 本局已说过话 + 一局一次 |

### 3.3 `PRIORITY` 全表（22 个 id 有位次，6 个没有）

数值越大越优先，**只在同档内比较**。

| PRIORITY | event_id |
|---|---|
| 50 | `you_died` |
| 40 | `on_fire` |
| 35 | `you_respawned` |
| 33 | `hp_critical` |
| 30 | `you_killed` |
| 28 | `enemy_killed` |
| 26 | `you_shot` |
| 25 | `you_assisted` |
| 20 | `battle_end` |
| 19 | `time_low`、`countdown` |
| 18 | `ally_killed` |
| 17 | `enemy_low`、`team_behind` |
| 16 | `suppressed` |
| 15 | `mode_switched` |
| 14 | `fire_cleared` |
| 13 | `you_hit` |
| 12 | `reload_done` |
| 11 | `reload_detail` |
| 9 | `team_numbers` |
| 8 | `idle_company` |

**没有档内位次的 6 个**（取 `DEFAULT_PRIORITY = 10`）：
`you_damaged`、`battle_start`、`module_damaged`、`crew_dead`、`ammo_low`、`fire_out`。
`test_every_priority_id_has_a_level` 只要求"在 `PRIORITY` 里出现的 id 必须有档位"，
反方向不要求（`battle_start` 有档位但没有位次）。

### 3.4 v2.30 起的优先级插队：装填八档共用一条冷却

`reload_detail` 是**一个事件 id + 八个 tier**（v2.50 起；v2.28~v2.49 是七个）。八档**共用**一条
`RELOAD_DETAIL_TIER_COOLDOWN_S = 10.0` 冷却，冷却内只有 rank 更高的档能插队。
真实常量名与数值（`RELOAD_DETAIL_TIER_RANK`，数字越大越"新发生/越该马上说"）：

| rank | tier 常量 | 值 | 含义 | 默认是否可能生成 |
|---|---|---|---|---|
| 7 | `RELOAD_DETAIL_TIER_SWAP` | `"shell_swap"` | 换弹种（且 `reloading`），**慢装** | 是 |
| 7 | `RELOAD_DETAIL_TIER_SWAP_QUICK` | `"shell_swap_quick"` | 同一条边沿，但 `me.gun.quick_shell_swap is True`（爆发装填 / 直觉**快装**） | 是（老 mod 缺字段 → 退回慢装档） |
| 6 | `RELOAD_DETAIL_TIER_EMPTY` | `"drum_empty"` | 弹鼓打空（只给自动装填机，状态锁存；v2.63 起**一鼓一次**——锁存只在鼓补满时放开） | 是 |
| 5 | `RELOAD_DETAIL_TIER_INTERRUPT_REVERT` | `"interrupt_revert"` | 补弹中又开炮，`drum_revert == 1.0` | **否**（总闸 False） |
| 4 | `RELOAD_DETAIL_TIER_INTERRUPT_BOOST` | `"interrupt_boost"` | 补弹中又开炮，有补偿 | **否**（总闸 False） |
| 3 | `RELOAD_DETAIL_TIER_LAST` | `"last_round"` | 鼓里只剩 1 发 | 是 |
| 2 | `RELOAD_DETAIL_TIER_INTERRUPT_UNKNOWN` | `"interrupt_unknown"` | 补弹中又开炮，两轴都读不到 | **否**（总闸 False） |
| 1 | `RELOAD_DETAIL_TIER_FULL` | `"drum_full"` | 鼓补满（且 `clip_eta` 已收干净） | 是 |

插队规则在 `_reload_detail_block_reason(tier, now)`：

- `_reload_last_at is None` 或已满 10 秒 → **放行**；
- 仍在冷却内，且 `RELOAD_DETAIL_TIER_RANK` 里这一档的 rank 大于 `last_tier` 的 rank → **放行**；
- 否则 → 拦，reason = `reload_detail_cooldown(剩x.xs, last=<tier>)`（未知 tier 的 rank 按 0，冷却内一律拦）。

记账只认"真说出口"：`_reload_last_at` / `_reload_last_tier` 在 `_commit` 里写，
被别的句子顶掉不刷新（下一轮同样的边沿还能说）。**v2.30 起单局句数上限已取消**：
`RELOAD_DETAIL_MAX_LINES = 6` 只剩历史口径，`_reload_lines_used` **不参与任何拦截**。

`interrupt_*` 三档的总闸是**代码常量、不是配置键**：
`RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED = False`（注释：装填中断三档实战是噪音，暂时默认关闭，
翻回 `True` 即恢复）。所以**当前版本这三个 tier 一个候选都不会生成**。

### 3.5 v2.33 新增的伤害档插在哪

`you_shot` **不是** `reload_detail` 的 tier，而是一个独立事件 id（既是 mod 原始事件，
也是派生层合成条目的 id）。它插在：

- **档位**：`EVENT_LEVELS` 里登记为 `LEVEL_WARNING`（同 `you_killed`）；
- **档内位次**：`"you_shot": 26` —— 低于 `you_killed`(30)、
  高于 `reload_detail`(11)、`reload_done`(12)、`you_hit`(13)。这正是"比装填高、比击毁低"；
- **冷却**：v2.33~v2.72 是 `DERIVED_COOLDOWN_S["you_shot"] = 0.0`（不吃时间冷却，密度控制只有 burst 合并）；
  **v2.73 起改成 20.0**（用户 2026-11-28 拍板：黑岩局 6 分 47 秒说了 21 段 → 降频、照旧出声；
  整类一档，击穿/未穿/连发都算同一类），另加**比例门槛** `total >= round(0.3 × alpha)`；
- **排队**：不在 `DEFERRABLE`，也不在 `LATEST_WINS` → 被 `gap(…)` / `type_cooldown(…)` / `alpha_ratio(…)`
  拦下时**直接丢**（不排队）。

同帧碰撞后果（`_pick` 的"同档只留一条"）：

| 同帧对手 | 谁赢 | 输的那句 |
|---|---|---|
| `you_killed`(30) | `you_killed` | `same_tier_lost_to_` + `you_killed`（不排队，丢弃） |
| `reload_detail`(11) | `you_shot` | `same_tier_lost_to_` + `you_shot`（不排队，丢弃） |

`tests/test_companion_v233_you_shot.py` 的 `test_you_killed_from_the_same_tick_discards_the_damage_line`
与 `test_damage_outranks_reload_detail_in_the_same_frame` 把这两条钉死。

### 3.6 v2.35 整梭累计：全部非弹鼓车 + 软上限

`you_shot` 的密度控制在 v2.35 按**车种**分成两条路（参数表在
`data/vehicle_clip_params.json`，读端 `clip_params.py`）：

| 条件 | 走向 |
|---|---|
| 非弹鼓车（含 <1s 连发炮和 >=1s 弹夹炮） | `ClipBurstWindow` 整梭累计：窗口内按 `victim_id` 分组，窗口结束一次性转成待出口 burst |
| 弹鼓 / 自动装填 / 参数缺失 | 完全维持 v2.33 的 `BURST_GAP_S` 逐发实时 |

窗口 `deadline = 最后一发 + 短装填 + 余量`，每来一发刷新（v2.35 的 `ClipBurstWindow` 仍用 `clip_burst_margin_s`；v2.36 的 `FireSequence` 自 v2.38 起按短装填分档，见 `config_speech.fire_margin_for`）；
总跨度软上限 = `min(短装填 × (容量 − 1) × 1.2, clip_burst_max_s)`（默认 10.0s），
超了就强制出口并开新窗口继续累计。`SHORT_RELOAD_SPLIT_S` 只保留历史口径，
**不再决定是否累计**。

**v2.44：`FireSequence` 的上限按本车算**（`_start_fire_sequence` 调
`config_speech.clip_cap_eff`，`FireSequence.cap_s` 开梭即定）：

```
cap_eff = min(clip_cap_hard, max(clip_cap_base, 短装填 × 弹夹容量 × clip_cap_k))   # 1.15 / 30.0 / 10.0
```

* LTC II（2.0s / 10 发）→ `23.0s`（2026-11-15 21:06 实机：满弹夹被绝对 10s 劈成
  `fired=5 soft_cap` + `fired=5 empty`）；
* 车辆参数取不到 → `10.0`（**绝不放宽**）；`FireSequence.cap_s` 之后每发沿用同一个值；
* ⛔ 只改上限：`empty` / 闸 B / `CLIP_AIM_K` / 余量分档一个字节不动；
* ⛔ `ClipBurstWindow`（老 mod 路径）仍用绝对 `clip_burst_max_s = 10.0`；
  `_close_fire_sequence` / `fire seq start` 日志的 `cap=` 打的是**这一梭**的上限。

**v2.42：`FireSequence` 的窗口还叠了「瞄准时间」与两道物理闸**（`_fire_sequence_deadline`）：

* idle 边界 = `last_fired_at + max(短装填 + 分档余量, CLIP_AIM_K(1.0，v2.43 起) × aim_time + CLIP_AIM_JITTER_S(0.6))`
  —— **取 max，⛔ 不是相加**（瞄准耗时与短装填并行）；`aim_time_s` 读不到时这一项不参与，
  逐字节退回 v2.38；
* 闸 A 打空（`clip_now == 0`）→ 钉在 `empty_seen + EMPTY_GRACE_S(1.0s)`（给晚到的命中留余；
  首次打空那一帧 `pen + hit >= fired` 则立刻收口 `empty_all_accounted`）；
* 闸 B 没补完（**非自动装填机**、`clip_now > 0` 且 `clip_eta > CLIP_PENDING_EPS_S`）→
  `pending_until = max(pending_until, min(now + clip_eta + margin, 首发 + cap_eff))`
  （只增不减，`clip_eta` 归零后还要等 margin 才收；⛔ 本梭上限 `cap_eff` 仍是硬顶）。auto-loader
  补弹途中仍能开火，见设计文档 明确不走这道闸；
* 读不到 `me.gun` / `clip_now` → 两道闸都不触发 = v2.41 行为；收口日志补 `clip= eta= aim=`。

> 数据表 `data/vehicle_clip_params.json` 自 v2.42 起每台车带 `aim_time_s`（客户端
> `<aimingTime>`，按"被选中 `<clip>` 的同一个炮"配对；205/205 覆盖）。

> ⛔ `ClipBurstWindow`（老 mod 回退路径）**故意**保持固定 `clip_burst_margin_s`，不接
> `fire_margin_for` 分档；2026-11-10 用户拍板维持 0.6，属已知且有意的差异，详见
> `BURST_SPEECH.md 见设计文档`。v2.44 的上限同理：它仍用绝对 `clip_burst_max_s = 10.0`，
> 不跟着按容量放宽 —— 一处放宽、一处不放宽看着别扭，但"老路径口径维持原样"是同一条拍板。

窗口内的 `you_shot` **不产候选**；但 v2.35 **不再给其它事件加窗口闸**：
`enemy_low` / warning / critical 照常走既有 `_pick` / `_queue` / `_announce`，
只有“造成伤害”这一组被延后到窗口收口。窗口结束的 burst 被拦时用
`force=True` 进队列，不另造旁路队列。

窗口 burst 的 payload 在 `{n, total}` 之外带 `clip_burst` / `burst` /
`burst_focus` / `victims` / `span_s`；`_pick` 用 `_pick_clip_burst` 记住"这一帧
选中的 warning 是不是窗口攒射"，供被拦时 force 入队。

### 3.7 v2.36 开火序列：`you_fired` 成了骨架

> 口径以 `BURST_SPEECH.md` 的拍板表为准；本节只写**这一版的代码怎么分流**。

`you_shot` 不再是爆发骨架 —— 它只在 `onVehicleHit` 里发（打穿才有），拿它当骨架
等于"打飞/跳弹在数据里不存在"。v2.36 起：

| 条件 | 走向 |
|---|---|
| 本局见过**合法** `you_fired`（`_fire_seen` 翻真） | `FireSequence` 开火序列：一梭 = 一串 `you_fired`；`you_shot` 只做**计数**（`dmg>0` 穿 / `dmg==0` 命中未穿，见 `_absorb_shot_results`）。出口是一条带 `fire_burst` 的派生 `you_shot`，由 `_render_fire_burst` 选「四穿三 / 五发四中一穿 / 五发五中零穿 / 四发全飞」。**v2.45：汇总的「中」= 命中总数（含穿透）**（`hit = 未穿 + 穿`，`穿 ⊆ 中 ⊆ 发`；违反不变量 → `bad_count_invariant` 不播） |
| 没有合法 `you_fired`（老 mod / 字段脏 / 换局后没再发） | **完全维持 见设计文档**：`ClipBurstWindow` + `BURST_GAP_S` 逐发合并，一个字节都不动 |

三条容易踩的：

1. **`_fire_seen` 是唯一开关**，换局/prime 在 `_clear_derived` 里清掉 —— 新一局要能
   干净地退回 v2.35，而不是带着"上局见过"的旗子去吞命中。
2. 开关翻真的那一刻（`_switch_to_fire_engine`）会把 v2.35 攒了一半的梭**清掉**
   （`drop you_shot reason=engine_switch`）：同一梭马上被 `you_fired` 重新数一遍。
3. **预算**：单发 `you_shot` 走 `free=True`（不占总量、不进窗、不吃窗闸）；
   整梭走 `exempt_window=True`（**只免 30 秒窗闸**，单局总量照旧），队列条目
   （`_queue` 的第 4 项）会把这个标记一起带走。

---

## 4. 预算与冷却

### 4.1 全局最小间隔 `min_gap_s`

| 项 | 真实名字 | 默认 | 说明 |
|---|---|---|---|
| 构造参数 | `Arbiter(min_gap_s=…)` | `2.0` | `max(0.0, float(...))`，负数归零 |
| 配置键 | `min_gap_s`（`DEFAULTS`） | `2.0` | 边界 `MIN_GAP_BOUNDS = (0.0, 300.0)` |
| 判定 | `_gap_ready(now)` | — | `_last_spoken_at is None` → 恒真；否则看距 `_last_spoken_at` 是否已满 `min_gap_s` |
| 剩余秒（只给日志） | `_gap_wait(now)` | — | `gap(剩x.xs)` 里的 x |

**谁能绕过它**：只有 critical 档 + `interrupt_enabled=True`（`observe` 的 critical 分支直接
`_announce`，不看 `_gap_ready`）。绕过也**不解除同类冷却**（`on_fire` 15 秒照旧）。
⚠️ `GAP_BYPASS` 现在**不再**是"绕开间隔"的白名单（那事已交给 critical 档），它只剩两个作用：
① critical 直发时只有这两个 id 会 `_clear_queue(reason="gap_bypass")`；② 它们是"只活一帧、
绝不丢"的锚点，关掉打断时也照样 `_enqueue(force=True)`。

### 4.2 同类冷却（三张表 + 一处运行时改写）

- `TYPE_COOLDOWN_S`：14 个 **mod 真发**的 id。
  `battle_start` 20 / `you_killed` 4 / `you_died` **0** / `you_respawned` 5 / `on_fire` 15 /
  `fire_out` 10 / `you_damaged` 12 / `you_assisted` 15 / `you_hit` 8 / `mode_switched` 20 /
  `module_damaged` 15 / `crew_dead` 15 / `ammo_low` 20 / `battle_end` 10。
- `DERIVED_COOLDOWN_S`：14 个**派生** id。
  `reload_done` 10 / `hp_critical` 10 / `enemy_killed` 4 / `ally_killed` 4 / `fire_cleared` 10 /
  `suppressed` 30 / `enemy_low` 5 / `time_low` 5 / `team_behind` 5 / `countdown` 5 /
  `team_numbers` **0** / `idle_company` **0** / `reload_detail` **0** / `you_shot` **20**（v2.73 降频）。
- 两张表**不重叠**，35 个 id 全部登记；`DEFAULT_COOLDOWN_S = 10.0` 只兜**未登记**的 id。
- 构造时合并：`base_cooldown` 先拷 `TYPE_COOLDOWN_S`，再用 `setdefault` 补 `DERIVED_COOLDOWN_S`
  （所以注入 `type_cooldown_s=` 可以覆盖前者，但补不上后者里已有的键）。
- `0.0` 的语义是"不做时间防抖"（`_type_ready` 恒真），只给"身份唯一、绝不许丢"或
  "另有防抖"的 id 用：`you_died`（身份闸 `deaths`）、`team_numbers`（`_numbers_should_speak`）、
  `idle_company`（`_deep_used` 锁）、`reload_detail`（八档共用冷却）—— `you_shot` v2.73 起是
  **20 秒**，不再属于这一类（它另有一道比例门槛，见 见设计文档）。
- 运行时改写只有一处：`_effective_cooldown` —— 前线模式（`_is_frontline(self._mode_kind)`）下
  `TEAM_EVENT_IDS` 放宽到 `FRONTLINE_TEAM_COOLDOWN_S = 25.0`；其它模式/老 mod 一律走原表。

### 4.3 全局话术预算 `speech_burst`（3 句 / 30 秒）

| 项 | 真实名字 | 值 |
|---|---|---|
| 滑动窗长度（arbiter 侧） | `SPEECH_BURST_WINDOW_S` | `30.0` |
| 滑动窗长度（配置层同名常量） | `settings.SPEECH_BURST_WINDOW_S` | `30.0` |
| 窗口内上限（配置键） | `speech_burst_max` / `DEFAULT_SPEECH_BURST_MAX` | `3`（边界 `SPEECH_BURST_BOUNDS = (1, 20)`） |
| 单局总量（配置键） | `speech_budget_per_battle` / `DEFAULT_SPEECH_BUDGET_PER_BATTLE` | `40`（`0` = 不限） |
| 判定 | `_budget_allows(level, now)` | 先查总量，再查窗 |
| 记账 | `_budget_record(now)` | 只在 `_announce` 里调用 |

**窗口算法**（`_burst_used` + `_budget_record`，实现在 `deque[float]` `_speak_times` 上）：

```
说出口那一刻：_speak_times.append(now)
              while _speak_times 且 _speak_times[0] <= now - 30:  popleft()
判窗内几句：  count = sum(1 for moment in _speak_times if moment > now - 30)
放行条件：    speech_burst_max <= 0（关） 或 level == LEVEL_CRITICAL 或 count < speech_burst_max
```

三个容易读错的点：

1. **critical 不受窗闸限**，但**照样计入**单局总量（`_budget_allows` 先查总量，不看 level）。
2. **总量对 critical 也生效**（`speech_budget_per_battle` 用完，连阵亡也不说）。
3. 窗是**滚动**的：只存最近说出口的时刻，不进窗的不占位。

⚠️ 窗口常量有**两份同值定义**（`arbiter.py` 里的 `SPEECH_BURST_WINDOW_S` 与
`settings.py` 里的同一个常量）。`__init__.py` 启动日志用的是 settings 那份，
`_budget_reason` 的 `窗` 那一段用的是 arbiter 那份 —— 只改一处不会报错，但日志会和实际行为对不上。

### 4.4 v2.30 之后还剩哪些"上限"

装填细分那条**单局句数上限已取消**（`RELOAD_DETAIL_MAX_LINES` 只剩历史口径，
`_reload_lines_used` 只统计）。现在真正还在拦人的上限如下 —— 每一条都绑在"**说出口**"上
（被顶掉/过期的下一轮还能再试）：

| 上限 | 常量 | 值 | 在哪判 |
|---|---|---|---|
| 单局总句数 | `speech_budget_per_battle` | 40（0=不限） | `_budget_allows` |
| 30 秒窗 | `speech_burst_max` | 3（critical 免） | `_budget_allows` / `_burst_used` |
| 倒计时 | `COUNTDOWN_MAX_LINES` | 3（= `len(COUNTDOWN_TIERS)`） | `_countdown_step` |
| 倒计时（每档） | `_countdown_tiers_used` | 每 tier 一次 | `_countdown_step` |
| 被夹击 | `SUPPRESS_MAX_PER_BATTLE` | 3 | `_derive` ⑥ |
| 落后提醒（单句模式） | `TEAM_BEHIND_MAX_PER_BATTLE` | 2 | `_derive` ⑨ |
| 落后提醒（分档模式） | `TEAM_BEHIND_TIER_MAX_PER_BATTLE` | 3（每档一次） | `_derive` ⑨ |
| 收尾提醒 | `_enemy_low_count < 1` | 1 | `_derive` ⑦ |
| 时间告急 | `_time_low_count < 1` + `_time_low_locked` | 1 | `_derive` ⑧ |
| 血线告急 | `QUOTA_EVENT_IDS` + `_hp_armed` | 1（没说出来 `_refund`） | `_derive` ② / `_pick` |
| 受击话术（C5） | `HIT_REACTION_MAX_PER_BATTLE` | 8 | `_hit_reaction_block_reason` |
| 机制话术（开场+切换） | `MECH_MAX_LINES_PER_BATTLE` | 6 | `_render` / `_render_mode_switched` |
| 断带话术 | `TRACK_BREAK_MAX_PER_WINDOW` / `TRACK_BREAK_WINDOW_S` | 2 句 / 15 秒 | `_track_tier_for` |
| 二阶静默 | `_deep_used` | 1 | `_derive` ⑪ |
| 连败/连胜关怀 | `_care_used` + `STREAK_COOLDOWN_S` | 每局 1 次 + 同类 30 分钟 | `_streak_care` |
| 装填细分 | **无单局上限**（v2.30 取消） | — | 只有八档共用 10 秒冷却 |

### 4.5 队列的两道上限（详见 `PIPELINE.md` 见设计文档）

| 项 | 名字 | 值 |
|---|---|---|
| 队列长度 | `PENDING_MAX` / `_pending_max` | 3（超出从**最旧**开始丢，`queue_full`） |
| 单条时效 | `PENDING_TTL_S` / `pending_ttl_s` | `max(4.0, min_gap_s + 2.0)`；默认 2.0+2.0=4.0 |

---

## 5. 静音闸矩阵

每一行都是**代码里真的一道**（或明确写"没有这道闸"）。「白名单事件」= 这道闸**不拦**的东西。

| # | 闸 | 函数 / 常量 | 拦什么 | 不拦什么（白名单事件） |
|---|---|---|---|---|
| 1 | 帧状态闸 | `observe` 首行 `frame.status != STATUS_OK` | 全部（六种非 ok 状态） | 无。⚠️ 连日志都没有 |
| 2 | 数据端重启 | `_restarted` → `_restart_quietly` | 这一帧全部 + 清 `_seen` | 下一帧的新事件（`seq` 从新起点重新登记） |
| 3 | 换局 | `_reset(arena)` | 队列、同类冷却时刻、`_last_spoken_at`、`_kills`、派生基线 | `_seen`（**故意不清**）、`_streak_last_at`（跨局有效）、`last_cue`（描述最近一句） |
| 4 | 换局/启动首帧只建基线 | `_prev_reload` / `_prev_health` / `_prev_fires` / `_prev_enemy_alive` / `_prev_ally_alive` 为 `None`；`_behind_active is None`；`_numbers_tier is None`；`_countdown_prev is None`；`_reload_prev_clip_now` 等为 `None` | 全部**派生** detector 的第一个边沿 | mod 事件（走 `_consume`，不受基线影响） |
| 5 | 已阵亡 / 非战斗 | `_own_state_gate(battle, alive)` | `reload_done`、`reload_detail`、`you_shot` 的 burst 出口 | 事件型（`you_died` / `battle_end` / `on_fire`…）、`you_damaged`（`_render` 只在 health≤0 时返回 None） |
| 6 | 死后静默窗 | `_death_quiet_reason` + `DEATH_QUIET_BYPASS` | `_announce` 里的**一切** | 只有 `battle_end` |
| 7 | 观战 | **没有专门标志/闸** | 靠自己车状态类：`me` 在观战里是"被观察的车" → `_own_state_gate` 决定说不说 | 队伍事件（开关打开时）、结算。⚠️ 真的静音靠**写端不发货**（`you_hit` / `you_shot` 等），读端不认任何观战标志（源码里没有这个键） |
| 8 | 回放 | **没有专门标志/闸** | `arena.t_left` 链：`t_src != "server_clock"` → `_arena_t_left` 返回 `None` → `countdown` 静默 | 事件型、`arena.time_left`（回放里若写端仍给数，`time_low` 照旧）。测试口径见 `tests/test_companion_v223.py` 的 `test_f_replay_frame_with_null_t_left_is_silence` |
| 9 | 车库 / 结算 | `_derive` 的局部量 `battle = frame.mode == "battle"` | 全部派生 detector（`reload_done` / `fire_cleared` / `enemy_low` / `team_behind` / `team_numbers` / `idle_company` / `you_shot` …） | `battle_start` / `battle_end`（事件型，不靠 `battle`） |
| 10 | 队伍事件开关 | `_derive` ③④ 的 `self.team_events_enabled`；`_pick` 的 `TEAM_EVENT_IDS` 第二道锁 | `enemy_killed` / `ally_killed`（开关关时**连候选都不合成**） | 打开后按 `info` 说（`_level_of` 运行时降档） |
| 11 | 前线模式 | `_is_frontline` / `_numbers_snapshot` 白名单 / `FRONTLINE_TEAM_COOLDOWN_S` | `team_behind`（`frontline_team_behind`）、`team_numbers`（`mode_kind` 不在 `standard`/`wave`/`unknown` → `None`）、队伍冷却放宽到 25 秒 | 其它战况、结算 |
| 12 | 数据 stale | `read_state_file` 由 `stale_seconds` 判旧 → `STATUS_STALE` | 同 #1 | 无（`stale_seconds` 默认 5.0，边界 `STALE_BOUNDS`） |
| 13 | truncated / invalid / unsupported_schema / duplicate | `read_state_file` → 对应的状态常量 | 同 #1 | 无 |
| 14 | `dry_run` | `_speak` 的 `if settings.dry_run:` | 只拦"真的推出去" | 仲裁全都照跑：冷却、额度、`last_cue`、`debug_log` 都推进（`[dry-run] 本应说出：%s`） |
| 15 | 话术表缺这一档 | `PhraseBook` 的 `text` 返回 `None` → `_render` 返回 `None` | 这一句 | 其它档位/其它事件（逐档回退内置默认） |
| 16 | 老 mod 没有 `me.gun` | `gun_state_from` 返回 `None` | `reload_detail` 整块 | 其它一切；只首次打一行 INFO，另加限流 trace `gun_absent` |
| 17 | `m4_reload_detail=False` | `_reload_detail_step` 第一道 | `reload_detail` 整块（**连候选都不生成**） | 其它一切；trace 写 `m4_off` |
| 18 | `countdown_enabled=False` | `_derive` ⑧ 的两个 `if self.countdown_enabled` | `time_low` **和** `countdown` 两个源 | 其它一切 |
| 19 | `idle_fill_s` | `_idle_ready(now)` | `info` 档（不排队，直接丢） | `critical` / `warning` |
| 20 | 话术预算 | `_budget_allows` | 全部（critical 只免"窗"，不免"总量"） | 无 |

---

## 6. 丢弃原因码全表 ★

原则：**reason 只许写真实闸门名**（`_log_drop` docstring）。下面按"日志里长什么样"分四张表：
A 会打 `drop <id> reason=…` 的、B 队列生命周期、C `reload trace`、D **静默丢弃（没有日志）**。
漏掉 D 是排障时最常见的误判来源 —— 所以 D 也逐条列出。

### 6.1 表 A：`drop <id> reason=…`（29 个 reason 家族）

行格式是 `drop %s reason=%s%s%s%s%s`（后面四个 `%s` 是 `src=` / `suppressed` 判据 /
`reload_detail` 判据 / ` -> enqueued` 尾巴）。

| 字面量（源里长这样） | 触发条件 | 属于哪道闸 | 玩家视角 |
|---|---|---|---|
| `team_events_off` | 事件 id ∈ `TEAM_EVENT_IDS` 且 `team_events_enabled=False` | `_pick` 第 1 道（`_derive` 那边是第 1 道） | 队友击杀/阵亡一律不报（默认） |
| `frontline_team_behind` | `mode_kind == "frontline"` 且 id 是 `team_behind` | `_pick` 第 2 道 | 前线局不报"我们落后了" |
| `hit_merged(` | 15 秒内刚合并过一句（`_hit_merged_at`） | `_hit_reaction_block_reason` | 连续挨打只合并一句，不逐发喊 |
| `hit_reaction_cap(` | `_hit_lines_used >= HIT_REACTION_MAX_PER_BATTLE`(8) | 同上 | 受击话术单局 8 句用完 |
| `hit_reaction_cooldown(` | 距上次受击话术 < `HIT_REACTION_COOLDOWN_S`(30s，v2.65 起；之前 15s) | 同上 | 受击话术防抖 |
| `type_cooldown(` | `_type_ready` 假（同类冷却未过） | `_type_ready` / `_cooldown_left` | 同类事件太密，被时间闸压住 |
| `no_text` | `_render` 返回 `None` | `_pick` 第 6 道 | 渲染不出来（缺数字/表里没这档/血已归零）→ 宁可不说 |
| `forbidden_text` | `preach_is_forbidden(text)` 真 | `_pick` 第 7 道（合规硬闸） | 触发 ENEMY 禁词 —— 正常不该出现，出现=话术被改坏 |
| `death_already_spoken(deaths=` | `you_died` 的 `deaths` 与 `_last_death_count` 相同 | `_pick` 第 8 道（身份闸） | 同一次阵亡重复投递，只说一遍 |
| `repeated_text` | `you_damaged` 文本与 `_last_damage_text` 相同 | `_pick` 第 9 道 | 取整后同句复读（"一千八百"连念） |
| `same_tier_lost_to_` | 同档内另一条 `PRIORITY` 更高 | `_pick` 第 10 道 | 同帧更该说的那句顶掉它 |
| `level_lost_to_` | 本帧有更高档的 winner | `observe`（排 winner 之后） | 一帧只说一条，低档让位 |
| `interrupt_off` | critical 且 `interrupt_enabled=False` | `observe` critical 分支 | 关掉打断 → 连阵亡也排队（行尾带 ` -> enqueued`） |
| `gap(` | 距上句 < `min_gap_s` | `_gap_ready` / `_gap_wait` | 太密，等（能排队的会进队列） |
| `queue_not_empty(` | 队列里还有话 | `observe` warning 分支 | 先补说旧的，这句被拦 |
| `idle_fill(` | info 档距上句 < `idle_fill_s` | `_idle_ready` | 不够空闲 → info 直接丢（不排队） |
| `queue_full` | 入队后长度 > `_pending_max` | `_enqueue` | 队列 3 条上限，最旧那条被挤掉 |
| `speech_budget(` | 单局总量用完 | `_budget_allows` / `_budget_reason` | 一局 40 句额度用完 |
| `speech_burst(` | 30 秒窗内已 3 句（critical 免） | `_budget_allows` / `_budget_reason` | 太话痨，被窗闸压住 |
| `death_quiet(` | `you_died` 说出口后 `death_quiet_s` 秒内 | `_death_quiet_reason` | 死后 6 秒内不出声（只有结算例外） |
| `quota_used` | `hp_critical` 再次跌破，但 `_hp_armed` 已是 False | `_derive` ② | "血不多了"一局只一次 |
| `t_left_zero` | `t_left <= 0.0` | `_countdown_step` | 推导值到点 → 不判结束、不说话 |
| `countdown_locked(` | 本局见过 `overtime` 为真（`_arena_overtime` 只认 `is True`） | `_countdown_step` | 加时后整局不报倒计时 |
| `countdown_quota_used` | `_countdown_count >= COUNTDOWN_MAX_LINES`(3) | `_countdown_step` | 倒计时三档都用完 |
| `drum_full_not_topped_up(` | 计数到满但 `clip_eta` 还没收干净 | `_reload_detail_step` | 不报"装满了"（还没真装完） |
| `reload_detail_cooldown(` | 八档共用 10 秒冷却且 rank 不够高 | `_reload_detail_block_reason` | 装填播报太密，低 rank 档被压 |
| `bad_payload(` | `you_shot` 的 `victim_id` 不是 int 或 `dmg` 不是正整数 | `_absorb_shots` | 脏数据不播（不猜、不拿别的字段顶） |
| `own_state_gate` | `you_shot` 攒好的梭在非战斗/死亡期 | `_flush_shot_bursts`（`_log("drop %s reason=own_state_gate n=%d")`） | 死亡/非战斗期的伤害句整梭丢掉 |
| `seen(` | 同一 `event.seq` 已登记（**只对 `SEEN_LOG_IDS` = `you_died`/`battle_end` 打**） | `_consume`（`_log("drop %s reason=seen(seq=%s)")`） | 滑动窗口重放 → 不重复说 |

` -> enqueued` 尾巴的语义：**真的进了 `_queue`**。只有 `interrupt_off` 与
`DEFERRABLE` 里的 id 会带；非 DEFERRABLE 的 warning（例如 `module_damaged`）被 gap 拦下时
行尾**没有**这个尾巴 —— 看日志时别把"drop + gap"当成"排队了"。

### 6.2 表 B：队列生命周期（不是"丢候选"，是"丢已经排队的"）

| 日志行 | 触发条件 | 谁打的 | 玩家视角 |
|---|---|---|---|
| `enqueue %s ttl=%.1f len=%d` | 成功入队 | `_enqueue` | 这句被推迟，不是丢了 |
| `expire %s` | `item[2] <= now`（过了 `pending_ttl_s`） | `_purge_expired` | 排太久，过期作废（旧消息没价值） |
| `discard %s reason=latest_wins` | 同 id 已有排队句，新的要来 | `_discard`（`_enqueue` 与 `observe` 都调） | 只留最新一条（血线/战况计数类） |
| `clear_queue n=… reason=gap_bypass` | critical 直发且 id ∈ `GAP_BYPASS` | `_clear_queue` | 生死/结算翻篇，排队的作废（额度还回） |
| `clear_queue n=… reason=arena_reset` | `arena_id` 变了 | `_clear_queue`（`_reset`） | 换局，上一局的排队作废 |
| `clear_queue n=… reason=restart` | 数据端重启 | `_clear_queue`（`_restart_quietly`） | 同上 |
| `clear_queue n=… reason=prime` | 启动第一帧 | `_clear_queue`（`prime`） | 启动基线，一句不说 |
| `silent_prime reason=seq_regress n=…` | `_restarted` 为真 | `observe` | 数据端重启后的第一帧整体静音 |

### 6.3 表 C：`reload trace: reason=…`（**不是丢句**，是"这一帧没生成候选"）

`_reload_detail_step` 的每个静默 `return` 都挂一行 `reload trace:`，由 `_reload_trace` /
`_reload_trace_change` 打，**两条限噪规则**：同一 reason 5 秒内最多一行
（`RELOAD_TRACE_INTERVAL_S`）；稳态原因（签名不变的）一局只打一行。

| reason | 触发条件 | 附带字段 |
|---|---|---|
| `m4_off` | `m4_reload_detail=False` | `prev=` `cur=` |
| `gun_absent` | `me.gun` 不是 dict（老 mod / 该车读不到） | `auto=None`（外加 `battle=` / `alive=` 两个字段） |
| `state_gate` | `_own_state_gate(battle, alive)` 假（车库/死亡） | `battle=` `alive=` |
| `field_none` | `clip_now` / `clip_size` / `prev_now` / `prev_size` 任一为 `None` | `missing=`（点名哪个字段） |
| `out_of_range` | `clip_size < 1` 或 `clip_now`/`prev_now` 越界 | `prev=` `cur=` |
| `size_changed` | `prev_size != clip_size`（换车/换炮） | `prev=` `cur=` |
| `not_drum` | `state.drum` 假（普通单发车） | `auto=` `cur=` |
| `edge_candidate` | "上一帧在装 + 鼓没满 + 这一帧少一发"成立 | `tier=`（选中档或 `None`）`block=`（密度闸返回或 `None`） |

`block=` 非空时通常会**紧跟**一行 `drop reload_detail`，reason 就是同一个 block 文本；
`tier=None` + `block=None` 表示"边沿成立但没有任何档位认领"（判据没命中）。

### 6.4 表 D：静默丢弃（**没有日志**）—— 排障时最容易误判的一类

| 静默位置 | 丢什么 | 为什么没日志 | 怎么看出来 |
|---|---|---|---|
| `_consume` 首个 `continue` | `id` 不是非空字符串的事件 | 脏帧不值得每帧一行 | 整帧没有 `arbiter: fresh=` 里的那个 id |
| `_is_duplicate_hit` | `you_hit` 的 `dup` 为 1 的重复投递 | 协议要求直接丢，静默是设计 | `fresh` 里少了那条 `you_hit` |
| `_consume` 非锚点 `seen` 跳过 | 非 `SEEN_LOG_IDS` 的重复 `seq` | 防刷屏（滑动窗口每 250ms 重发一遍） | `fresh` 列表比盘上 `events` 短 |
| `_countdown_step` 的 5 个 `return` | `t_left is None` / 首帧（`previous is None`）/ 没往下走 / `band is None`（>120s）/ 该档已用 | 只在"进新档"或"用满"时打一行 | 没有 `speak countdown` 也没有 `drop` 行 |
| `_emit` 的 `_derived_seen` 去重 | 同一 `frame.seq` 重复调用产生的同一条派生 | 重复帧兜底 | `derived=` 列表里只出现一次 |
| `_enqueue` 对非 `DEFERRABLE` 的 id 直接 `return` | 没进队列这件事本身 | 调用方**已经**先打过 `gap(…)` / `queue_not_empty(…)` 那行了 | 那行**没有** ` -> enqueued` 尾巴 |
| `_absorb_shots` 同 victim 连续命中 | 单发被合并成一梭 | 合并就是设计 | 只有一条 `speak you_shot`，`shots=n` 说明合了几发 |
| `_flush_shot_bursts` 一帧只放一条 | 同帧第二梭 | 下一帧接着说，不是丢 | `speak you_shot` 的行数 < 梭数 |
| `_append_history` 的 `_history_written_key` 去重 | 同一局的第二行账 | 一局绝不允许写两行 | `history append` 只出现一次 |
| `_derive` 各 detector 边沿未成立 | 本帧没有候选 | 4Hz 里绝大多数帧都这样，"安静帧一个字都不打" | `derived=%s`（打出来是空列表） |

**对账办法**（确认"漏了一个"）：

```bash
git grep -n "_log_drop" -- arbiter.py     # 25 处调用点
git grep -n "reason=" -- arbiter.py       # 所有 reason 字面量
git grep -n "reload trace" -- arbiter.py  # 表 C 的 8 个 reason
```

命中的 25 处 `_log_drop` 调用 + 2 处 `_log("drop …")` 就是表 A 的全部来源；最后一条命令覆盖表 C。

---

## 7. 配置键 → 行为映射

`settings.DEFAULTS` 共 **37 个键**（`output_mode_invalid` 是派生标志，不是键）。
每个键只影响下表这一处；"关掉"= 设 `false` / `0` / 空串（按该键的类型）。

| # | 键 | 默认 | 影响哪一步 | 关掉会发生什么 |
|---|---|---|---|---|
| 1 | `dry_run` | `True` | `_speak` 第一行 | 关掉才真的 `push_message`；开着只打 `[dry-run] 本应说出：%s` |
| 2 | `state_path` | `""` | `resolve_state_path` | 空 = `%LOCALAPPDATA%\WoT_Copilot\state.json` |
| 3 | `poll_interval_s` | `0.25` | `wot_poll` 的 tick 内采样间隔 | 越大越容易漏事件（写端 events 是滑动窗口） |
| 4 | `stale_seconds` | `5.0` | `read_state_file` 的 `STATUS_STALE` 判据 | 调大 = 容忍更旧的数据；不会让插件说话变多 |
| 5 | `min_gap_s` | `2.0` | `_gap_ready`（warning/info 两条路 + 队列补说） | `0` = 不限间隔（critical 本来就不看它） |
| 6 | `output_mode` | `"verbatim"` | `_speak` 的通道选择 | 见 `PIPELINE.md` 见设计文档；不是布尔，只能改值 |
| 7 | `interrupt_enabled` | `True` | `observe` critical 分支 + `_resolve_priority` + metadata 的 `interrupt_pending` | `false` = critical 进队列、priority 降到 50 |
| 8 | `idle_fill_s` | `10.0` | `_idle_ready`（只管 info） | `0` = info 随时可补（仍过 `_gap_ready` 与队列） |
| 9 | `info_channel` | `"voice"` | `_speak` 的 info 降气泡 | 改成 `"bubble"` = info 档只弹气泡不出声 |
| 10 | `team_events_enabled` | `False` | `_derive` ③④ + `_pick` + `_level_of` | 默认 `false` 就是"队友击杀/阵亡不报"；`true` 才按 info 说 |
| 11 | `debug_log` | `True` | `_log`（所有 INFO 行） | `false` = `drop`/`speak`/`arbiter:`/`reload trace` 全部消失 |
| 12 | `history_enabled` | `True` | `startup` 里是否构造 `History` | `false` = 不读不写账本；C7 的"本车均伤/局数"档与 C3 关怀一并失效 |
| 13 | `recap_enabled` | `True` | `_render_result` 的 C1 复盘分段 | `false` = 回到默认结算文案（不追加 `recap_win_carry` 这类分段句） |
| 14 | `idle_deep_s` | `60.0` | `_derive` ⑪（`idle_company`） | `0` = 关；`>0` 时一局最多一次 |
| 15 | `speech_budget_per_battle` | `40` | `_budget_allows` 总量 | `0` = 不限（含 critical） |
| 16 | `speech_burst_max` | `3` | `_budget_allows` 窗闸 | 边界 `SPEECH_BURST_BOUNDS`，**不能设 0**（要放开请把 #15 设 0） |
| 17 | `hit_reaction_enabled` | `True` | `_pick` 第 4 道 + `_render` 的 `you_damaged`/`you_hit` 分档 + `_commit` | `false` = 回到纯血量播报（无 heavy/critical/swarm/blocked_plain） |
| 18 | `hit_reaction_level` | `"quiet"` | `_hit_reaction_tier` 的阈值 | 只认 `quiet`/`full`；写错回落 `quiet` |
| 19 | `team_behind_tiers_enabled` | `True` | `_derive` ⑨ 的分支 | `false` = 单句模式（每局 ≤2 次） |
| 20 | `battle_start_persona_enabled` | `True` | `_render` 的 `battle_start` + `_battle_start_context` | `false` = 永远用通用开场句 |
| 21 | `track_break_enabled` | `True` | `_track_tier_for` 第一道 + `_pick` 第 3 道 | `false` = 不报断带/断轮（退回普通受击句） |
| 22 | `mech_opening_enabled` | `True` | `_render` 的 `battle_start` 机制自述 | `false` = 通用开场句（C7 不受影响） |
| 23 | `mech_switch_enabled` | `True` | `_render_mode_switched` | `false` = 回到"战斗模式开了/切回普通了"三句 |
| 24 | `hit_direction_enabled` | `True` | `_hit_direction_band_for` | `false` = 永远只说 `no_yaw`（"挨了一下"） |
| 25 | `hit_direction_lr_enabled` | `True` | `_hit_direction_band` 的三档/八格 | `false` = 只分前/侧/后，一个左右词都不说 |
| 26 | `countdown_enabled` | `True` | `_derive` ⑧ 的总闸 | `false` = `time_low` **和** `countdown` 都不说 |
| 27 | `m4_reload_detail` | `True` | `_reload_detail_step` 第一道 | `false` = 整块不生成候选（trace 写 `m4_off`） |
| 28 | `speech_ttl_critical` | `14.0` | `speech_ttl_for` → `metadata.expires_in_s` | 只影响宿主"过期不念"，不影响说/不说 |
| 29 | `speech_ttl_warning` | `8.0` | 同上 | 同上 |
| 30 | `speech_ttl_info` | `6.0` | 同上 | 同上 |
| 31 | `speech_ttl_battle_end` | `60.0` | 同上（按 `event_id` 特判） | 同上 |
| 32 | `speech_ttl_battle_start` | `20.0` | 同上（按 `event_id` 特判） | 同上 |
| 33 | `death_quiet_s` | `6.0` | `_commit` 开窗 + `_announce` 拦 | `0` = 关（回到 v2.27 行为）；边界 `(0.0, 60.0)` |
| 34 | `clip_burst_margin_s` | `0.6` | `ClipBurstWindow` 的 `+余量`；v2.38 起 `FireSequence` **只把本值用于 ≤1.0s 档**，更长的短装填走 `config_speech.fire_margin_for` 分档表 | `0` = 不留余量；边界 `(0.0, 5.0)` |
| 35 | `clip_burst_max_s` | `10.0` | **老 mod 路径** `ClipBurstWindow` 的总跨度软上限（v2.44 起开火序列改读 `clip_cap_*`） | `0` = 窗口起点立即收口（等于关累计）；边界 `(0.0, 60.0)` |
| 36 | `assist_quiet_s` | `3.0` | `_effective_cooldown` 对 `you_assisted` 的平铺静默 | `0` = 回落到原表 15 秒；边界 `(0.0, 60.0)` |
| 37 | `shot_hit_in_report` | `true` | `_render_fire_burst` 的"未穿 + 穿同时存在"那一档：`true` = `clip_hit_pen`（「五发四中一穿」；v2.45 起「中」含穿透）；`false` = 忽略"中"、退回 `clip_pen_missed`（「五发一穿」）+ 一行 `hit_in_report_off` 日志 | `false` = 整梭只看发/穿两层；⛔ `clip_hit_no_pen`（零穿）与空梭分级不受影响；写错回落 `true` |
| 38 | `clip_cap_k` | `1.15` | v2.44：`Arbiter._clip_cap_eff` → `config_speech.clip_cap_eff` 的松量系数（开梭时算本梭上限 `min(hard, max(base, short × capacity × k))`） | `0` = 一律用 `base`；边界 `(0.0, 10.0)` |
| 39 | `clip_cap_hard` | `30.0` | v2.44：本梭上限的硬顶（秒） | `0` = 等于关掉累计；边界 `(0.0, 120.0)` |
| 40 | `clip_cap_base` | `10.0` | v2.44：本梭上限的下限（秒）；车辆参数缺失时也回落到它（绝不放宽） | 边界 `(0.0, 120.0)` |

**看着像配置、其实不是配置键的**（改它们要改代码）：

| 名字 | 位置 | 作用 |
|---|---|---|
| `RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED` | `arbiter.py` 常量 | `interrupt_*` 三档的总闸，**当前 `False`** |
| `RELOAD_DETAIL_MAX_LINES` | `arbiter.py` 常量 | v2.30 起**只剩历史口径**，不参与拦截 |
| `SPEECH_BURST_WINDOW_S` | `arbiter.py` 与 `settings.py` 各一份 | 30 秒窗；两处同值，改一处会漂 |
| `MECH_MAX_LINES_PER_BATTLE` | `arbiter.py` 常量 | 机制话术单局 6 句 |
| `HIT_REACTION_MAX_PER_BATTLE` | `arbiter.py` 常量 | 受击话术单局 8 句 |

---

## 8. 排障配方

### 8.1 五步反推法（拿到一行日志之后）

1. **先确认这一帧有没有候选**：找 `arbiter: fresh=[…] derived=[…]`。
   - 完全没有这行 → 要么安静帧（#10 早退），要么 `debug_log` 为 false，要么帧不是 `ok`（#1 静默）。
2. **看 `arbiter: pick critical=… warning=… info=…`**：这一帧每档选中了谁（`None` = 没候选）。
3. **看 `drop` 行**：reason 直接告诉你是哪道闸（查 见设计文档 表 A）。
   - 行尾有 ` -> enqueued` → 它进了队列，问题变成"队列里那句为什么没出口"（查 `expire` / `discard` / `clear_queue`）。
   - 没有 ` -> enqueued` 且 id 不在 `DEFERRABLE` → 它就是**丢了**，不会再有第二次。
4. **看 `speak` 行**：真说出口的那句（带 `level` 和原文）。没有 `speak` 却有 `pick` →
   说明卡在 见设计文档（静默窗/预算）或出口分支（gap/队列）。
5. **还是没有** → 查 见设计文档 的静默表：`dup`、非锚点 `seen`、`_enqueue` 的非 DEFERRABLE 过滤、
   detector 边沿没成立。这些**本来就不会留日志**。

### 8.2 三个真实例子

**例 A：`you_assisted` 排上队了，但玩家没听到**

```
arbiter: fresh=[you_assisted] derived=[]
arbiter: pick critical=None warning=you_assisted info=None
drop you_assisted reason=gap(剩0.8s) -> enqueued
enqueue you_assisted ttl=4.0 len=1
（4 秒内没有 speak you_assisted，反而出现：）
expire you_assisted
```

反推：`gap(剩0.8s)` → `min_gap_s=2.0` 没到，但 `you_assisted` 在 `DEFERRABLE` 里，所以进了队列
（`enqueue %s ttl=%.1f len=%d`）。之后 4 秒内它一直没拿到出口（间隔没开或队列被别的话占着），
`_purge_expired` 按 `item[2] <= now` 扔掉 → `expire`。
玩家视角：这句"协助伤害攒到三百四十了"永远没响，因为**排队时效（4 秒）比出口机会短**。
验证：`_type_ready` 对 `you_assisted` 是 15 秒；如果队列里还有别的 id，`_queued_ready`
会先挑档位/位次更高的那条。
（`tests/test_arbiter_logging.py` 的 `test_reason_gap_shows_remaining_and_marks_enqueued` 与
`test_queue_actions_are_logged` 用的就是这两行。）

**例 B：新事件被"旧话"顶掉（日志里写着 `queue_not_empty`）**

```
arbiter: pick critical=None warning=crew_dead info=None
drop crew_dead reason=queue_not_empty(n=1)
speak you_assisted level=warning text="协助伤害攒到四百了。"
```

反推：`warning` 分支的条件是 `_gap_ready(now) and not self._queue`。此刻间隔**已经**到了，
但队列里还有 1 条 → `queue_not_empty(n=1)`；`crew_dead` 不在 `DEFERRABLE`，所以**没有**
` -> enqueued`，它是真的丢了。这一帧最后走的是 见设计文档 第 12 步的"队列补说"，把旧的
`you_assisted` 说出来了。
玩家视角：听到的是上一句攒到多少，新发生的"车组阵亡"被吞掉。
（`tests/test_arbiter_logging.py` 的 `test_reason_queue_not_empty` 断言 `n=1`。）

**例 C：`reload_detail` 有边沿、却一句都没说**

```
reload trace: reason=edge_candidate prev=(2,3,True) cur=(1,3,True) tier=last_round block=None
drop reload_detail reason=reload_detail_cooldown(剩7.2s, last=shell_swap)
```

反推：`edge_candidate` 说明那条窄边沿成立（上一帧在装、鼓没满、这一帧少一发），
`last_round` 说明 `_reload_detail_tier_for` 选中了 `last_round`（rank 3）；
`block=` 非空的那一行给出密度闸的真实原因：八档共用 10 秒冷却还没过，而
`last_round` 的 rank 是 3、`shell_swap` 是 7 → 不许插队，剩 7.2 秒是冷却余量。
玩家视角：刚报过"换弹种，重新装。"，7 秒内不报"最后一发。"（低 rank 档让位）。
如果换成 `block=` 为空、`tier=None`，那说明边沿成立但**没有档位认领**（判据没命中），
要回去看 `prev=` / `cur=` 的计数是不是"少一发"那种形状。

### 8.3 三个常见误判

1. **"安静帧一个字都不打" ≠ 所有日志都不打。** `reload trace:` / `countdown_locked(…)` /
   `quota_used` / `drum_full_not_topped_up(…)` 都在 `_derive` 里、**早于**安静帧早退，
   所以安静帧也可能有这几行。
2. **`dry_run` 开着时 `speak` 行照样有。** 仲裁层不知道 `dry_run`；它只看 `_speak` 那一步，
   所以"日志说说了、玩家没听到"是正常的 —— 找 `[dry-run] 本应说出：` 那一行。
3. **`type_cooldown(` 不代表这句话被时间闸判死。** 对 `DEFERRABLE` 的 id，
   冷却不过就直接丢；对 `GAP_BYPASS` 的锚点，critical 直发路径**不查** `_gap_ready`，
   但它们仍然查 `_type_ready`（`on_fire` 的 15 秒冷却会真的拦下第二次着火）。

---

## 锚点自检清单

- 本文所有反引号锚点都核实过存在。做法：先把本文的全部行内代码 token 抽出来（去重），
  对每个 token 依次比对**工作区全部源码/测试/配置**（含未跟踪文件，`docs/` 与 `.venv`
  除外，避免"文档引自己"的自证），再做一次 git grep 抽样复核。
- 用过的命令（在 `plugin/plugins/neko_wot` 下执行）：

```bash
# 1) 符号名 / 字符串字面量：固定串匹配，一击命中
git grep -n -F -- "<锚点>" -- arbiter.py settings.py __init__.py phrases.py state_reader.py history.py

# 2) 只要"这个符号存在过"（不关心文件）时：
git grep -n -- "<锚点>"

# 3) 全量核对：抽出 `...` 里的 token → 去重 → 逐个在
#    （源码 + 测试 + data/*.json + *.toml，docs/ 除外）里做子串匹配；
#    路径型 token 用 Test-Path 核存在性；结果见下面的分类统计。
```

**核对结果（本文 596 个去重 token，0 个未命中）**：

| 类别 | 数量 | 判定方式 |
|---|---|---|
| 整串命中 | **544** | token 原样出现在源码/测试/配置里（如 `EVENT_LEVELS`、`RELOAD_DETAIL_TIER_RANK`、`malformed_truncated`） |
| 文件路径 | **11** | Test-Path 存在（含本文/`PIPELINE.md`） |
| 调用签名 | **32** | token 里 `(` 前的部分（`_announce(` / `Cue(` / `gap(` …）在源码里；括号内是示意实参 |
| 赋值/常量示意 | **1** | 形如「名字 =」的前缀在源码里 |
| 日志/格式示意 | **8** | 省略号 `…` 前的前缀在源码里（如 `drop <id> reason=`、`clear_queue n=`） |

git grep 抽样复核（18 个代表锚点，18/18 命中、0 未命中）：
`observe`、`_announce`、`_pick`、`EVENT_LEVELS`、`RELOAD_DETAIL_TIER_RANK`、
`type_cooldown(`、`death_quiet(`、`speech_burst(`、`drum_full_not_topped_up(`、
`_reload_detail_block_reason`、`read_state_file`、`malformed_truncated`、`PENDING_TTL_S`、
`_queued_ready`、`coalesce_key_for`、`push_message rejected`、`[dry-run] 本应说出`、
`deadline = loop.time()`。

> ⚠️ 本文与仓库里其它文档的差异（README / config.example.toml / GATE_MATRIX / READING /
> MAINLINE 的过时处）不写进本文 —— 那些属于"文档之间打架"，逐条列在交付说明里，
> 本文只以**代码**为准。
