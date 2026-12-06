# 排障：决策日志

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 决策日志（`debug_log`，v2.15 起默认开）

**为什么有这一节**：v2.15 之前，插件"成功推送"时**一个字都不打**（只有 `dry_run` 会打
`[dry-run] 本应说出：…`）。2026-11-01 那晚两个实机缺陷（队友击杀被播 / 阵亡没播）全靠耳朵
排查 —— 这是当时最大的观测盲区。现在仲裁器在每个决策点写一行 INFO，落进
`N.E.K.O_Plugin_neko_wot_<日期>.log`（用的是**插件自己的 logger**，不是模块 logger）。

| 行 | 含义 |
|---|---|
| `arbiter: fresh=[you_hit,you_damaged] derived=[team_numbers]` | 这一帧到了什么（mod 事件 / 派生层合成） |
| `arbiter: pick critical=None warning=you_hit info=None` | 每档选中谁（`None` = 这一档没选出候选） |
| `drop <id> reason=<真闸门名>` | **每个被丢的候选一行**（见下表）；真进了队列的行尾带 ` -> enqueued` |
| `speak <id> level=<档> text="<原文>"` | 真说出口的那句（`<原文>` 与 `data/phrases.json` 一致、占位符未展开） |
| `enqueue <id> ttl=4.0 len=2` / `expire <id>` / `discard <id> reason=latest_wins` / `clear_queue n=2 reason=gap_bypass` | 队列动作（`clear_queue` 的 `reason` 还会是 `arena_reset` / `restart` / `prime`） |

`reason` 只许写**真实闸门名**（不许"未知"）：

| reason | 闸在哪 |
|---|---|
| `team_events_off` | `_pick` 的 `TEAM_EVENT_IDS` 出口闸（`team_events_enabled=false`） |
| `type_cooldown(剩3.2s)` | `_pick` 的同类冷却（`TYPE_COOLDOWN_S`） |
| `no_text` | 渲染不出句子（血已归零 / 数字缺字段 / 表里没这一档） |
| `forbidden_text` | 禁词硬闸 `preach_is_forbidden` |
| `repeated_text` | `you_damaged` 复读抑制（同一句血量刚说过） |
| `death_already_spoken(deaths=1)` | 阵亡身份闸（同一次阵亡重复投递） |
| `same_tier_lost_to_<胜者>` | 同一档里被 `PRIORITY` 更高的候选挤掉 |
| `level_lost_to_<胜出档>` | 跨档：这一帧只有一条出口，被更高档抢走 |
| `interrupt_off` / `gap(剩0.8s)` / `queue_not_empty(n=2)` / `idle_fill(剩6.0s)` | 出手机制：打断关闭 / 全局间隔 / 队列还有话 / info 空闲闸 |
| `quota_used` | 每局额度用掉（`hp_critical` 的 `_hp_armed`） |
| `queue_full` | 队列超上限，挤掉最旧的那条 |
| `seen(seq=123)` | 写端滑动窗口重放（**只对 `you_died` / `battle_end` 逐条打**，见下） |

三条纪律：

1. **安静帧一个字都不打**：没有新候选、队列也空 → `observe()` 直接返回，一行都不写。
   正常一局是**几十到一两百行**（实测 90 个事件 ≈ 284 行，约 3 行/事件），不是每秒几十行。
2. **`seen` 只对锚点逐条打**：写端 `events` 是 16 条**滑动窗口**，每 250ms 把同一批事件重发
   一遍；非锚点逐条打会一秒刷几十行、把真信号淹掉。只有 `you_died` / `battle_end` 被当成
   "已见过"才意味着**一句必须说的话被去重吃掉**，才值得一行。
3. **日志永远不许把播报弄挂**：`_log` 里吞掉一切异常（logger 是宿主注入的对象）。

排查用法（今晚那两个问题的标准问法）：

```bash
# 「为什么队友击杀说了？」→ 生成过、但被出口闸挡掉了没有
grep 'enemy_killed' N.E.K.O_Plugin_neko_wot_*.log
# 「为什么死亡没说？」→ 死亡那一帧到底被哪道闸拦了
grep 'you_died'         N.E.K.O_Plugin_neko_wot_*.log
grep 'drop you_died'    N.E.K.O_Plugin_neko_wot_*.log
```
