# 播报话术与调参

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 紧急度分级（`arbiter.EVENT_LEVELS`，v2.12 起）

一帧里可能同时挤着"我被击毁了"和"装填完成"，只比一个裸数字既说不出**为什么**谁赢，
也回答不了"这条事件到底算不算急"。所以紧急度拆成两层，各有唯一真相：

- **档位**（`arbiter.EVENT_LEVELS`）—— 跨档的硬边界：`critical` > `warning` > `info`；
- **档内排序**（`arbiter.PRIORITY`）—— 同档里谁先念，数字作用域**只剩档内**，
  别拿两条不同档的数字比大小。

全部 **28** 个事件 id：`critical` 4 / `warning` 18 / `info` 6。三档一句话：`critical` = 局面已经变了、不改动作就吃亏；`warning` = 战况与战术提醒，晚一帧说依然成立；`info` = 机制回执与开场白，垫底。

> **全表见** [`EVENT_MATRIX.md`](EVENT_MATRIX.md)（由 `tools/gen_event_matrix.py` 从代码 + 人工列生成，**勿手抄**）—— 档位 / 档内值 / 通道 priority / 同类冷却 / 触发条件 / 闸门都在那里。

- **唯一真相是代码**：档位与档内数值只从 `arbiter.EVENT_LEVELS` / `arbiter.LEVEL_PRIORITY` / `arbiter.PRIORITY` 取，成员由 `tests/test_event_levels.py` 逐档锁死；本页不再维护全表。
- **队伍事件是唯一会"运行时降档"的两个 id**：`enemy_killed` / `ally_killed` 在
  `team_events_enabled=false`（默认）时连候选都不进（`_pick` 里挡掉）；打开后由
  `arbiter._level_of` **强制降到 `info` 档** —— 静态表 `EVENT_LEVELS` 里它们**仍然是
  `warning`**（表是静态事实，降档只有 `_level_of` 一处实现）。两面分别由
  `tests/test_team_events_v130.py::test_enabled_speaks_teammate_kills_on_the_info_tier` 和
  `::test_static_table_is_untouched_it_is_only_a_runtime_downgrade` 锁死。
- **未登记的 id 默认 `warning`**（`arbiter.DEFAULT_LEVEL`）：老版本 mod 发来一个新事件
  id 时，宁可按"普通战况"说出来，也不抛异常 —— 少一句话是产品问题，抛异常把整帧吞掉
  是整个插件哑火。加新事件 id 请顺手补进 `EVENT_LEVELS`。
- **每帧最多一句**：三档之间是"谁能抢到这一帧"的关系，不是"能不能同时说"。

三档在"被拦下"时的待遇也不一样（`arbiter.observe()`）：

| 档 | 受 `min_gap_s` | 被拦下怎么办 | 还受什么闸 |
| --- | --- | --- | --- |
| `critical` | 打断开启时**无视** | 打断关闭 → 进延迟队列（最多 3 条、时效 4 秒） | 同类冷却 `TYPE_COOLDOWN_S` 照旧生效 —— **`you_died` 例外**：它是 `0.0`（不吃时间闸），防复读改由写端 `deaths` 计数做**身份去重**（v2.14：时间闸会把重生模式的第二次真阵亡一起吞掉） |
| `warning` | 受 | 间隔没到**或队列里还有话** → 进延迟队列，间隔一到按档补说 | 同类冷却 |
| `info` | 受 | **直接丢，不排队**（垫底的句子不值得晚两秒再念，而且会把 warning 的位置顶掉） | 同类冷却 + `idle_fill_s` 空闲闸（刚说过话就先不说）+ 队列必须为空 |

> **打断（`interrupt_enabled`）**：打开时 `critical` 无视 `min_gap_s` 直发（通道层
> `priority=90`，并靠 `coalesce_key` 顶替还没说出口的旧战况 —— 阵亡/结算这两个锚点
> 用自己的 key，不会被别的句子顶掉）；关闭时 `critical`
> 在通道层降为 `priority=50`、进延迟队列等间隔，不抢话。

这一轮新立的闸（分级表 / 打断开关 / `idle_fill` 闸 / `info_channel` / verbatim 出声 /
priority 降级）见 [`GATE_MATRIX.md`](GATE_MATRIX.md) 的 v2.12 一节。

## 话术表（`data/phrases.json`，v2.8 起）

**所有台词都在 `data/phrases.json` 里，代码里一句台词都没有**（`arbiter.py` 只决定"这一帧
说不说、说哪个事件的哪一档、占位符填什么"）。文件在插件包的 `data/` 子目录下、UTF-8 **无 BOM**；
路径由 `phrases.py` 从 `__file__` 推出来（不依赖进程 CWD），并且**随发布包一起打进去**。

### 字段

```json
{
  "version": 1,
  "events": {
    "you_died":  { "default": ["我被击毁了…{MASTER_NAME}，缓一下。"] },
    "you_hit":   {
      "blocked": ["弹开了，没打穿你。"], "no_yaw": ["挨了一下。"],
      "sector": ["{sector}挨了一下。"],
      "sector_front": ["正前方挨了一下。"],
      "sector_side": ["侧面挨了一下。"],
      "sector_rear": ["后边挨了一下。"]
    },
    "you_damaged": {
      "low_hp": ["就剩个方向盘了", "剩颗螺丝钉了", "只剩一副履带了", "剩个喇叭了"],
      "low_hp_wrapped": ["血量见底了，{low_hp}。"]
    }
  }
}
```

| 层级 | 含义 |
| --- | --- |
| 第一层 `events.<事件 id>` | 事件 id 与 `arbiter.PRIORITY` / `DERIVED_EVENT_IDS` 一套（`you_died`、`enemy_low`…） |
| 第二层 `<档位 tier>` | **同一事件的不同情形**：`you_hit` 的 `blocked`（跳弹）/ `no_yaw`（拿不到方位）/ `sector_front` / `sector_side` / `sector_rear`（v2.22 默认三档）/ `sector`（八格，左右开关打开时才用）；`battle_end` 的 `head` / `win` / `lose` / `kills_with_damage`… |
| 第三层 `[句子, …]` | **同一档的多个变体**。一句就是"只有这一种说法"；多句则按**局内已说次数**取 `lines[次数 % 句数]`，同输入同输出（不随机）。低血俏皮话是唯一按 `event.seq` 轮换的档（保住 v2.0 的既有顺序）。 |

### 占位符

| 占位符 | 谁填 | 说明 |
| --- | --- | --- |
| `{MASTER_NAME}` | **宿主**，在注入边界展开 | 插件**绝不替换**它 |
| `{vehicle}` | 插件 | 自己车的本地化型号名（`WZ219`） |
| `{kills}` / `{damage}` / `{n}` / `{total}` / `{percent}` | 插件 | 战果、伤害、掉血百分比等数字 |
| `{spoken}` | 插件 | 中文口语数字（`1834` → `一千八百`，`340` → `三百四十`） |
| `{sector}` | 插件 | 八格方位词（`正前方` / `右后方`…，仅 `hit_direction_lr_enabled=true` 时用） |
| `{low_hp}` | 插件 | 低血俏皮话里的一句（本文件 `low_hp` 档） |

- **不认识的占位符不会报错，原样保留**（`{kils}` 打错了就显示 `{kils}`）。理由：
  在这一层"宿主的占位符"和"打错的键"分不开，而 `str.format` 式的 `KeyError` 会让
  整句消失甚至抛进 tick；原样保留最坏只是把那串花括号显示出来。
- **不支持 format spec**（`{kills:>3}` 不会被替换）—— 台词是短句，用不上对齐补零；
  真要格式化就先在代码里算好再塞进来。

### 怎么改话术

1. 改 `data/phrases.json` 里对应事件的句子（存成 UTF-8 无 BOM）；
2. **插件每帧都会 `os.stat` 一下这个文件**，`mtime`/`size` 变了就重读 —— 下一帧
   （≤ `poll_interval_s`）生效，**不用重启插件**；
3. 内置默认表在 `phrases.py` 的 `DEFAULT_PHRASES`，**要与 json 逐字一致**
   （`tests/test_phrases_table.py::test_shipped_phrases_file_matches_the_builtin_default_table`
   会红）；它只在"文件丢了 / JSON 被改坏 / 结构不对"时兜底，退化时会 `WARNING` 并写进
   启动日志（`话术表：source=file|builtin`）；
4. **改句子 = 改产品行为**，要顺手动版本记录（见下）；`tests/fixtures/phrases_render_v27.json`
   是"话术外置化之前的逐字快照"，用 `python tools/snapshot_phrases.py --check` 可以看差异，
   确实要改台词时才 `python tools/snapshot_phrases.py` 重新生成。

合规红线：**整份 `data/phrases.json`（含所有档位、所有变体）逐条过 `FORBIDDEN_WORD_GROUPS["ENEMY"]`**，
命中即测试失败 —— 外置化之后文本源头只有这一个文件，所以闸扫文件而不是扫渲染结果
（见 `tests/test_phrases_table.py`）。

⚠️ v2.28 起禁词表是**三层**：`SELF`（允许）/ `ENEMY`（判红）/ `JARGON`（机械黑话，
**不判红**）。上面这条红线只扫 ENEMY；`JARGON` 只在**人格化话术**（机制开场 25 类）上扫
文案风格，`reload_detail` / `countdown` 这类战斗实时回执**允许**出现「装填」。
