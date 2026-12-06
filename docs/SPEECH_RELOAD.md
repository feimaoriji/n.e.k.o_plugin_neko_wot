# 播报能力：装填细分（M4）

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## M4 装填细分（v2.25，读 `me.gun`；v2.27 起时间量读 `clip_eta`；v2.28 七档 + 事实型话术）

**口径**：只读 mod v1.45 的 `state.me.gun`（**自己车**的炮/弹鼓状态，只读字段；
字段名由 mod 侧定死，读端不改名、不做别名表）。观战/回放里 `me` 就是被观察的那台车，
所以"只在回放的自车上说、绝不读敌方"是靠**数据源只有 `me.gun`** 保证的：
`team` / `enemy_*` / 事件 payload 里的任何"敌方弹鼓"一个字节都不读。

| 字段 | 语义 | 读不到时 |
| --- | --- | --- |
| `shell_type` | `AP` / `APCR` / `HE` / `HEAT` / `HESH` | `null` → 不判"换弹种" |
| `clip_now` | 鼓内**已装**发数（int，客户端 `quantityInClip`） | `null` → 整块静默（**不是 0**） |
| `clip_size` | 鼓容量（int） | `null` → 整块静默（**不是 0**） |
| `autoreloader` | 是否自动装填机 | 非 `true` → 不当自动装填机 |
| `reloading` | 是否正在装 | 非 `true` → 不当"正在装" |
| `next_eta` | ★ **枪机/循环装填**剩余秒（`getGunReloadingState().getTimeLeft()`） | 单发车的"下一发"；弹夹车不消费 |
| `next_total` | ★ 这一枪机循环的整段时长（`getActualValue()`） | `null` → 只是读不到 |
| `clip_eta` | ★ **下一发补进弹夹**的剩余秒（`getPartiallyReloadingClipState().getTimeLeft()`） | `null` → 不报时间（⛔ 不拿 `next_eta` 顶替） |
| `clip_total` | ★ 整夹补满那一段的整段时长（`getActualValue()`） | `null` → 只是读不到 |
| `drum` | ★ mod v1.49：`{shape, revert, boost}` —— 弹鼓分型事实（只用于选档位，不进播报文本） | `null`/缺键 → 该轴读不到（⛔ 不拿 `flat`/`0`/`false` 顶替） |
| `boost_ready` | ★ mod v1.49：`bool\|null` —— 有补偿可用的**事实**位 | `null` → 只按 `drum` 判 |
| `quick_shell_swap` | ★ mod v1.60：`bool\|null` —— **这一次换弹种走爆发装填（直觉）快装** | `null`（老 mod / 读不到）/ `false` → 一律当**慢装**，退回原话术 |
| `etas` | ⛔ **已废弃**（v1.48 恒 `null`）：读端一个字节都不读，仅为兼容留键 | —— |

出声总闸：`me.gun` 存在且（`autoreloader is True` **或** `clip_size >= 2`）。
普通单发车（`autoreloader=false` 且 `clip_size=1`）**一声不出**。

| 档位 | 触发（边沿，一帧最多一条） | 话术 |
| --- | --- | --- |
| T1 `last_round` | `clip_size >= 2` 且 `clip_now` 从 >1 掉到 ==1 | 最后一发。 |
| T2 `drum_empty` | 自动装填机、`clip_now == 0` 且 `reloading`（状态锁存，`reloading` 可晚一帧出现）。**v2.63 起「一鼓一次」**：锁存只在**鼓补满**（`clip_now == clip_size`）那一帧放开，所以"清空后每补一发就打出去"的反复打空只报第一句；被锁存挡下的那一支留 `reload trace: reason=drum_empty_not_refilled(clip=x/y)`（5 秒限流） | 弹鼓空了。 |
| T3 `drum_full` | `clip_now` 从 <`clip_size` 补到 ==`clip_size`，**且** `clip_eta` 已收干净（`null` 或 ≤ `0.5`；一个装填周期只发一次） | 装满了。 |
| T4a `shell_swap` | `shell_type` 变化且 `reloading`（大小写不敏感，`ap`→`AP` 不算换），且**不是**快装 | 换弹种，重新装。 |
| T4b `shell_swap_quick` | 同 T4a 的边沿，且 `quick_shell_swap is True`（爆发装填 / 直觉） | 爆发装填，快！ |
| T5 `interrupt_boost` | **开火打断**：上一帧 `reloading is True` 且 `prev_now < prev_size` 且 `clip_now == prev_now - 1`；且 `drum.boost` 非 `null` **或** `boost_ready is True` | 装填中断，有补偿。 |
| T6 `interrupt_revert` | 同上边沿；且 `drum.boost`/`boost_ready` 都不可用、`drum.revert == 1.0`（这一发把正在补的那发退回） | 装填中断，这发白装，少一发。 |
| T7 `interrupt_unknown` | 同上边沿；且 `drum` 缺 / 两轴都是 `null`（⛔ 不把"读不到"说成"没有补偿"） | 装填中断了。 |

T5~T7 的档位优先级与判据：

- 边沿的三个条件**缺一不可**（`prev_reloading` 只在**上一帧**读，首帧/上一帧没有 `me.gun` → 不算）；
- `boost` 与 `revert` **同时存在时以 boost 优先**（有补偿是更完整的那个事实）；
- 同一帧同时满足 T1 与 T5~T7 时**先说 interrupt**：`last_round` 是"鼓里还剩多少"的常规播报
  （下一秒还在），而"补弹被打断"才是这一帧新发生的事；T2（鼓空锁存）仍排最前；
- 三档与 T1~T4 **共用**同一张额度表：单局 6 句、同档位 10 秒内不重复（不新开表）。

### v2.50：快装换弹种（爆发装填 / 直觉）单独成档

现场（2026-11-10 20:40，T57 毒刺真机，满弹夹换弹种）：客户端把
`quickShellChangerIsActive` 从 `False` 翻成 `True`（爆发装填/直觉），这一次换弹种只要
5.5s（普通换弹种 23.1s）；插件这边那一句正好落在上一句的间隔里，被
`drop reload_detail reason=gap(剩1.5s)` 丢掉，随后那次 23.1s 的普通换弹种反而说了出来
——"快的没声、慢的才有声"。

改法（只动两处）：

1. **档位分流**：`me.gun.quick_shell_swap is True` → `shell_swap_quick`（T4b，
   「爆发装填，快！」）；`false` / **缺字段** / 脏值 → 仍是 `shell_swap`（T4a，
   「换弹种，重新装。」+ 20 秒专属窗 `SHELL_SWAP_COOLDOWN_S`，一个字节没动）。
2. **只给 T4b 一条 gap 让步**：`Arbiter.observe` 的 warning 出口里，T4b 在**队列为空**时
   允许在 `min_gap_s` 没满时出口（日志留一行
   `gap bypass: reload_detail tier=shell_swap_quick wait=…`）。其它任何事件/档位
   （含 T4a 慢装、`drum_empty`、`interrupt_*`）照旧被 gap 拦，入队与优先级策略没动。

T4b 也有自己的 20 秒窗 `SHELL_SWAP_QUICK_COOLDOWN_S`，与 T4a 那条**分开记账**：
慢装的时间戳只由慢装真说出口刷新，快装不写它。

**话术与时效（v2.28）**：

- **所有台词只说事实**（v2.28）：不报剩余秒数、不带数字、不给建议/劝告/评价/安慰
  （旧句里的"稳住""慢慢来""可以再来"已删）。原因很实在：宿主一句要 7~10 秒，安慰话
  晚到十秒就成了马后炮，而"还剩 x 秒"必然不准。
- **每句带 `expires_in_s` 时效闸门**（v2.28）：`critical` 14 / `warning` 8 / `info` 6 /
  `battle_end` 60 / `battle_start` 20 秒（键见配置表）。宿主侧 `proactive_bridge` 转发给
  `character_runtime` 换算截止时间，`ProactiveDeliveryManager._drop_stale` 一到点就**不念**
  —— **过期由宿主丢弃**，插件只负责说"这句话还能成立多久"。同时 `you_died` 之后
  `death_quiet_s`（默认 6 秒）内不再提交除结算以外的任何一句。

限流与静默：

- **单局最多 6 句**；**同一档位 10 秒内不重复**（按档位分别计，不是按事件 id）。
  两个额度都绑在"说出口"上：被别的句子顶掉的那句不算用掉。
- **死亡后一律静默**：复用 `_own_state_gate(battle, alive)`（`reload_done` 走同一道闸，
  `mode` 不是 `battle` 或 `alive is not True` 都不出声）。死亡期的边沿**照旧推进基线**，
  复活第一帧不会补放"死亡期发生的变化"。
- 老版本 mod 没有 `me.gun` / 该字段是 `null` / 类型不对 → **整块静默、绝不抛异常**；
  首次缺字段只打**一行 INFO**（不每帧刷 warning）。
- `m4_reload_detail = false` → 一个候选都不生成（不是"生成了再丢"）。
- **「开火打断装填」自 v2.28 起已接上**（不再是 TODO）：判据是"上一帧 `reloading` 为
  `true` + 鼓没满 + 这一帧少一发"，档位由 mod v1.49 的 `drum` / `boost_ready` 分型
  （见上表 T5~T7）。总闸是**代码常量** `RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED`（默认
  `true`，不接配置键）：排障时置 `False` 可一键回到 v2.27 的四档观感。

### v2.27：时间量只认 `clip_eta`（`next_eta` 是枪机循环，不是补弹）

mod v1.48 实测（2026-11-08 14:17–14:19 回放 Rhino，3 发鼓，两轮连续开火）定死了三件事：

```
14:18:15  clip=1/3  next=3.6  nexttot=4.0  clipeta=13.9  cliptot=14.3   ← 刚打出一发
14:18:29  clip=1/3  next=0.0  nexttot=4.0  clipeta=0.6   cliptot=14.3   ← 补弹快到位
14:18:30  clip=2/3  next=6.9  nexttot=7.0  clipeta=0.0   cliptot=14.3   ← clip 1→2（clip_eta 归零那一刻）
```

1. `clip_now` 就是"**已装**发数"——弹夹计数在 `clip_eta` 归零那一刻 +1；
2. `next_eta` 是**枪机循环**（Rhino 恒 ~4.0s，决定"还能不能马上再打"），**不是**补弹时间；
3. `clip_eta` 才是"**下一发补进弹夹**还要多久"（Rhino 13.2~14.5s，随 boost 变）。

所以判读口径（集中在 `arbiter.GunState`，别在别处再抄一份）：

- 弹夹车（`autoreloader is True` 或 `clip_size >= 2`）的**下一发**只读 `clip_eta`；
  `clip_eta` 读不到就**不报时间**（⛔ 绝不拿 `next_eta` 顶替，宁缺勿错）；
- 普通单发车（`clip_size` 为 1 / `null`）的枪机循环就是下一发，照旧用 `next_eta`；
- `next_eta` **不进任何播报文本**，只作内部（枪机是否就绪）用途；
- T3 `drum_full` 加一道**到位闸**：`clip_now == clip_size` 且（`clip_eta` 为 `null` 或 ≤ 0.5）
  才算"补满"，避免"刚打完还没补"被误报"装满了"；
- **v2.27 当时话术一个字没改**（四档仍 ≤14 字、零数字），时间量只进日志行尾
  （v2.28 起四句改写成事实型、并新增三档，见上一节）：

```
speak reload_detail level=warning text="最后一发。" clip=1/3 eta=13.9 src=clip_eta
drop  reload_detail reason=drum_full_not_topped_up(clip_eta=6.0) clip=3/3 eta=6.0 src=clip_eta
```

`eta=?` = 该车读不到补弹剩余秒（**不是 0**）；`src=` 标明这一路读的是 `clip_eta` 还是
单发车的 `next_eta`。自检闸见 `tests/test_companion_v227_clip_eta.py`（另有
`tests/test_companion_v225.py` 的 a~h：v2.28 改文案/加档位时同步更新了断言，
新增的七档判据与时效/静默窗见 `tests/test_companion_v228.py`）。

### v2.29：``reload trace:`` 诊断行（只加日志，判据/话术一个字没动）

2026-11-08 15:33~15:38 那局（4 发自动装填车）`mod.log` 里有三处满足"开火打断"边沿，
插件日志里那几帧却**一条候选都没有** —— 当时的静默 `return` 一个字都不打，分不清是
字段 `null`、尺寸变化、死亡闸还是老 mod。v2.29 给 `_reload_detail_step` 的**每个静默
出口**补一行限流诊断，并给"边沿成立"单独留一行：

```
reload trace: reason=field_none prev=(None,None,None) cur=(3,4,True) auto=True battle=True alive=True missing=prev_now/prev_size
reload trace: reason=edge_candidate prev=(3,4,True) cur=(2,4,True) tier=interrupt_unknown block=None
speak reload_detail level=warning text="装填中断了。" clip=2/4 eta=5.0 src=clip_eta
reload trace: reason=field_none prev=(2,4,True) cur=(None,4,True) auto=True battle=True alive=True missing=clip_now
reload trace: reason=size_changed prev=(2,4,True) cur=(2,3,True) auto=True battle=True alive=True
```

| 项 | 口径 |
| --- | --- |
| reason 清单 | `m4_off` / `gun_absent` / `state_gate` / `field_none`（带 `missing=` 点名哪个字段为 `null`）/ `out_of_range` / `size_changed` / `not_drum` / `edge_candidate` |
| `edge_candidate` | 只要"上一帧 `reloading` 为真 + 鼓没满 + 这一帧少一发"成立就打，带 `tier=<最终选中的档位或 None>` 与 `block=<密度闸的返回或 None>` —— "边沿被闸挡"和"边沿成立却没档位"一眼分开 |
| 限流 | **同一个 reason 5 秒内最多一行**（`RELOAD_TRACE_INTERVAL_S`，钟用 `observe()` 的 `now`）；换局（`_clear_derived`）清零 |
| 开关 | 走 `self._log` → `debug_log=false` 时**一行都不打**；异常吞掉，诊断绝不影响播报 |
| 安静帧 | 没有任何边沿的帧依然不打（v2.15 的"安静帧一个字都不打"）。已经会留证据的路径不重复打：`drum_full_not_topped_up` 与 `block` 走原有 `drop` 行，`speak` 走原有 `speak` 行 |

自检闸：`tests/test_companion_v228.py` 的 ⑤ 节（实测边沿 3/4→2/4 只留一行 `edge_candidate` /
脏 `clip_now` 的 `field_none` 点名 / `debug_log=false` 零行 / 同 reason 限流 / 其余闸位各留一行）。

日志：`speak reload_detail level=warning text="…"` / `drop reload_detail
reason=reload_detail_tier_cooldown(剩8.0s)` / `reason=reload_detail_cap(used=6/6)`。
自检闸 a~h 见 `tests/test_companion_v225.py`。
