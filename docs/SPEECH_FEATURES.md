# 播报能力：陪伴 / 机制 / 受击方位

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 陪伴四件套（v2.18，路线图 P1）

一句话：**不新增"播什么"，只让现有事件"说得更像人"**。五条都能单独关掉，关掉就完全回到 v2.17 的观感。
设计依据与"为什么不做"的边界见 [`COMPANION_ROADMAP.md`](COMPANION_ROADMAP.md)。

| 能力 | 触发 | 说什么 | 硬约束 |
|---|---|---|---|
| **C1 复盘分档** | `battle_end`（一局一句） | 赢得很猛（`kills ≥ 3`）/ 赢了但搭进去一条命（`deaths > 0`）/ 输得可惜（本局伤害高于本车历史均伤，同车样本 ≥ 3 局）/ 输得太快（`battle_seconds < 180`）/ 结果没看清（`result=unknown`，**只报事实**） | 判据只用结算数据 + 本机历史；`unknown` 话术里**一个输/赢/胜/败字都没有**；不许"建议/应该/下次你" |
| **C2 战绩账本** | 每局 `battle_end` 追加一行 | 不直接说话（它是 C1/C3 的数据源） | 只写本机 `neko_battles.jsonl`，**绝不碰 `state.json`**；500 行上限 + `.tmp` → `os.replace` 原子替换（绝不先删再写）；坏行/坏文件/没权限一律"没有历史"，永不抛异常。v2.61：`vehicle` 记的是**本局见过的车名**（结算帧客户端已经没有车实体，读不到就退回缓存；两边都空仍是 `null`，⛔ 不编占位串） |
| **C3 连败/连胜关怀** | 最近 3 局结果相同（含本局） | 连败："三局了，手是不是有点僵。" / 连胜："连着三局，这状态可以啊。" | 一局最多一次；同类 30 分钟冷却（进程内计时，跨局有效）；含 `draw`/`unknown` 一律不触发；不劝"换车换线" |
| **C4 二阶静默** | 战斗中、距上次说话 ≥ `idle_deep_s`、本局还没用过 | `"{MASTER_NAME}，{LANLAN_NAME}在呢，慢慢来。"`（v2.68 双呼语；新派生 id `idle_company`，`info` 档垫底） | 只在 `mode=battle` 且 `mode_kind` 可判定时说；车库/结算/观战一律不说；一局最多一次；不评价战局、不提敌方 |
| **C8 话术预算** | 每次真的说出口 | —— | 单局 ≤ 40 句（`0` = 不限）、任意 30 秒 ≤ 3 句；`critical` 不受窗闸限制但计入总量；超预算**直接丢**（不排队），日志里留 `drop <id> reason=speech_budget(...)` / `speech_burst(...)`；每局结算打一行 `speech budget: used=N dropped=M` |

三条实现上的老规矩没动：**一帧只出口一条**、**禁词闸是唯一出口**（新话术同样要过
`preach_is_forbidden`）、**`min_gap_s` 与队列语义不变**。账本只在 `battle_start` / `battle_end`
两帧读（`tests/test_companion_v218.py::test_the_ledger_is_only_touched_on_battle_start_and_battle_end` 盯着），
**绝不每 tick 读盘**。

## 回放静音（v2.76，`replay_silent` 默认**开**）

| 项 | 口径 |
|---|---|
| 生效条件 | `replay_silent = true` **且**该帧 `state.json` 顶层 `replay == true`（`state_reader.Frame.replay` 严格解析：缺键 / 脏值 = `None`，**绝不**当成回放） |
| 行为 | **一个 cue 都不产生**（`battle_start` / `you_*` / `team_*` / `battle_end` **全部**，含结算）；**不写** `neko_battles.jsonl`（回放不是真战，避免污染「均伤 / 连败」统计）；去重 / 受击样本 / 派生基线 / 换局这些内部状态**照常推进**（退出回放不重播、不重复）；进回放那一帧清空待播队列；每次**进**回放只打一行 `replay_silent: on (帧内 replay=True → 全程静音)` |
| 为什么默认开 | 回放时插件以前只做到"部分静音"：多数事件靠"回放三键 null"被挡，但 `battle_end` 仍会播、账本仍会追加（见 `tests/test_result_shapes_v125.py::test_replay_shaped_result_still_speaks` 的旧口径）。画面是录像，念出来只会错位 |
| 关掉 | `replay_silent = false` = **完全回到 v2.75 的行为**（回放里的结算结果仍可播，其余靠回放三键 null 挡）；脏值回落 `true`（"回放别吵"那一侧） |

## P2 三项（v2.19，路线图 C5/C6/C7）

三条都只改"同一件事怎么说"，**零协议变更**（mod 一行不改、`docs/DATA_PROTOCOL.md` 一个字不改）。

| 能力 | 触发 / 判据 | 说什么 | 硬约束 |
|---|---|---|---|
| **C5 受击反应分档** | `you_damaged.delta / me.max_health`：`≥25%` 重、`≥50%` critical、`<25%` 保持现有量级；`you_hit.blocked=true` | 重："这一下不轻。" / critical："这一下够呛。" / 跳弹："跳弹了，没打穿。" | ⛔ 跳弹**一个数字都不许出现**（`you_hit.damage` 是面值）；`max_health` 缺失或 0 → **闭嘴**（不按 0% 猜）；同类冷却 30 秒（v2.65 起；之前 15 秒）、单局 ≤8 句（C5 自己再算一层）；15 秒内 ≥3 下 → 合并成一句"连着挨了几下，稳住。"，不逐发喊；合并句仍计入 C8 预算与 C5 的 8 句 |
| **C6 劣势/残局细分** | `team_behind` + `ally_alive / enemy_alive` | `mild`（差 1~2）："我们这边少一两个，还早。" / `big`（差 ≥3）："人差得有点多，慢慢打。" / `endgame`（我方 ≤2 且对方多 ≥3）："就剩咱们几个了，我陪着。" | 每档**一局只一次**，且只在档位继续变差时开口（最多 3 句；旧单句模式仍 2 句上限）；任一计数缺失 → **闭嘴**（不拿别的字段顶）；⛔ 不劝"换线/绕后/该怎么办"；前线模式（`mode_kind=frontline`）仍整局不发 |
| **C7 开场人格化** | `battle_start` + C2 账本 | "今天第 N 局了。" / "今天第 N 局，头一回开 WZ-219。"（今天头一回开这台车）/ "今天第 N 局，WZ-219 第 2 次。"（今天第几次，`vehicle_times` = 已打完 + 1）/ "这台车均伤 1234，今天第 N 局。" / "这台车 7 局，今天第 N 局。" | **替换**现有那句的选句逻辑，一局仍然只有一句；账本缺失/损坏/为空/`history_enabled=false` → 退回通用开场句（**不降级成猜数字**）；⛔ 不许出问句（"今天状态不错吧？"会打断操作）；同车样本 ≥3 局才说均伤；**日界 = 本地 08:00**（v2.61：头天傍晚到次日凌晨的连续会话算同一场，跨零点不切日） |
| **`battle_start_average_enabled`（v2.75，默认关）** | `battle_start` + 该开关 | 关掉时**不说** `vehicle_average` / `vehicle_battles` 两档（"这台车均伤 N / 这台车打过 N 局"），直接落到"今天第 N 局"那条线 / 机制自述 / 通用开场句 | ⛔ **只关这两档**："今天第 N 局"（`day_vehicle_first` / `day_vehicle` / `day`）、`mech_*`、`with_vehicle`、`default` 与账本读写一个字不动；为什么默认关（v2.75）：账本 `dmg` 长期 `null`（11-22 前 0/N，11-28 才 12/47），样本极少且口径与营地不同（我们只算伤害，营地是标伤），**数据未稳先不播报**；改 `true` 即恢复 v2.19 原行为 |

## P3 两项（v2.20，断带双层 + 机制分档）

只消费协议已有字段（`you_hit.crits_devices` / `crits_count` / `crits` / `blocked`、
`me.mech`、`mode_switched.mech`），**零协议变更**；清单外的 `canMakeDualShot`、过热温度
一个都不造（`hull_yaw` 是 mod **v1.44 已有的只读字段**，v2.22 / M1 才开始消费，见下一节）。

| 能力 | 触发 / 判据 | 说什么 | 硬约束 |
|---|---|---|---|
| **断带 / 断轮双层** | `you_hit` + `crits_count == 1` + `crits_devices` 含 `track`/`wheel` | `critical`（受损）："履带伤了。" / "轮子伤了。"；`destroyed`（打断）："履带断了。" / "轮子断了。" | 设备名以 `DATA_PROTOCOL.md 见设计文档b` 为准（`track`/`wheel`，大小写/空格容错）；严重度只从原始 `crits` 掩码解（`16/512` 受损、`65536/2097152` 打断）；⛔ `blocked=true`、`crits_devices=[]`、gun/turretRotator 等非行走机构**一个字都不说**；同一 burst 只说一次；15 秒内最多 2 句；话术**不带数字** |
| **机制开场自述** | `battle_start` + `me.mech` | 25 类固定 key 各一句（v2.21 起）：9 类通用（双管 / 双管切换 / 火箭 / 液气 / 自动液压 / 轮式 / 弹鼓 / 自动补弹 / 机关炮）+ 16 类 XI 专属（见下节） | `me.mech == []` 或表外 key → 通用开场句（**不猜**）；**C7 人格化优先**，两者都可用只出 C7；一局最多一句；与切换共用单局 6 句上限 |
| **机制切换分档** | `mode_switched.mech` + v2.68 的 `siege_kind` / `to_state` | `turbine` → 涡轮展开/收起；`pillbox` → 碉堡展开/收起；`siege`/缺失 → 攻城展开/收起；`twinGun`/`dualGun` → 双管模式切过来了/切回单发；`autocannon` → 机关炮模式开/收；`rocket` → 火箭助推开 / **助推结束了**（v2.60：不可关的车只能说"结束"）；`shellCalibration` → 「引信校准好了，下一发吃加成。」/「引信未校准。」 | ⛔ 双管切换**不许说"齐射"**（协议没有 `canMakeDualShot`）；`unknown`/缺键 → 现状三句；`to_state`/`siege_kind` 缺失 → 回退旧两态（不 KeyError）；⛔ 引信只播状态陈述，不倒计时/不催打（P14）；保留 20 秒冷却与"只报人工切换"的既有闸门；与开场共用单局 6 句上限；两个开关各自独立 |

## 助推回执（v2.60，`mech_boost`）

mod 新事件 `mech_boost`，payload `{mech, state, source, uses_left}`。**两支车种语义完全不同**，
话术绝不许混（权威注释在 `arbiter/config_mech.py` 的 v2.60 段）：

| 车种（`mech`） | 语义 | `state=on` | `state=off` |
|---|---|---|---|
| `rocket`（BZ-75「神威勇武」） | **限次、不可关**：按一次扣 1（屏上数字 = 剩余），~11 s **自动结束** | 「火箭助推开了。」；`uses_left` 是合法非负整数 → 「火箭助推开了，还剩 N 次。」（`None`/脏值 **不提次数**） | 「助推结束了。」⛔ 一个"关/收"字都不许有（这车关不掉） |
| `nitro_charge`（BZ-79） | **可充能（冷却）、可开关** | 「助推开了。」 | 「助推收了。」 |

| 项 | 口径 |
|---|---|
| 未知 / 表外车种 | **整条静默**，只留一行 `drop mech_boost reason=unknown_mech(...)`；`state` 不是 `on`/`off` → `bad_state(...)` |
| 防抖（全部只在**说出口**时推进） | ① **1.5 s 抖动窗**（两次 `on` 之间、`on`↔`off` 间隔不足 → `jitter(剩x.xs)`）；② **同一局同样文本只说一次**（`repeated_text`，换局归零）；③ 全局 `min_gap_s`。v2.68 起**删掉** `same_state` 同向去重：间隔够的两次 `on` 是两次独立按键（BZ-75 一局 6 次都要能说） |
| 开关 / 额度 | 复用 v2.20 的 `mech_switch_enabled`（关 → `mech_switch_off`，**零新配置键**）；**不占**机制话术单局 6 句额度；同类冷却 `0.0`（不做时间防抖，密度全由上面几层管） |
| 档位 / 话术 | `EVENT_LEVELS` = warning、档内 `PRIORITY=15`（与 `mode_switched` 同族）；五档文案全部外置在 `data/phrases.json` 的 `mech_boost` 组 |

## 引信换弹（v2.70，`you_fuze`）

mod 新事件 `you_fuze`：`{"kind": "damage" | "pen", "value": <int>}`（`value` 原样整数，
⛔ 不解释单位、**不进任何台词**）。两句文案由产品 2026-11-23 22:4x 定稿，**逐字照抄**：

| `kind` | 播报 |
|---|---|
| `damage` | 「引信换了，下一发更疼。」 |
| `pen` | 「上一发没穿，这发加穿深。」 |

| 项 | 口径 |
|---|---|
| 档位 / 优先级 | `EVENT_LEVELS` = warning、档内 `PRIORITY=25`（与 `you_assisted` 同档；低于 `you_killed` 34 / `you_died` 50） |
| 密度 | 同类冷却 **15 s**（`TYPE_COOLDOWN_S`，按 event id 判 → 两种 kind **共用**一条）+ **每局 6 句封顶**（`FUZE_MAX_PER_BATTLE`；只在**说出口**时计数，到顶静默丢弃、整局只一行 `fuze cap hit`） |
| 表外 `kind` | **不播、不报错**（缺键 / 大小写变体 / 带空格 / 数字 / 布尔一视同仁），只留一行 `drop you_fuze reason=unknown_kind(...)` |
| 既有规则 | 走现有 `min_gap_s` / 话术预算；⛔ **不新增队列语义**（不进 `DEFERRABLE` / `LATEST_WINS`）；零新配置键 |
| 话术源 | 两档全部外置在 `data/phrases.json` 的 `you_fuze` 组（内置默认表逐字相同） |

## 校炮系统（v2.71，`you_shell_params`）

mod 新事件 `you_shell_params`（Pz.70-120 校炮系统）：`{"from": "<subtype>", "to": "<subtype>"}`
—— 两个都是**写端原样的 subtype 字符串**，⛔ 不解释、不归一、不进任何台词。四句文案由产品
2026-11-28 02:1x 定稿，**逐字照抄**，按 `to` 分派：

| `to` | 播报 |
|---|---|
| `straight_armor` | 「切常规了，专打垂直装甲。」 |
| `angled_armor` | 「校炮了，专打倾斜装甲。」 |
| `screen` | 「校炮了，能啃间隙装甲。」 |
| `noscreen` | 「切常规了，打不带间隙的。」 |

| 项 | 口径 |
|---|---|
| 档位 / 优先级 | `EVENT_LEVELS` = warning、档内 `PRIORITY=15`（与 `mode_switched` / `mech_boost` 同级；低于 `you_killed` 34 / `you_died` 50） |
| 密度 | 同类冷却 **15 s**（`TYPE_COOLDOWN_S`，按 event id 判 → 四个 subtype **共用**一条）+ **每局 6 句封顶**（`SHELL_PARAMS_MAX_PER_BATTLE`；只在**说出口**时计数，到顶静默丢弃、整局只一行 `shell_params cap hit`） |
| 表外 `to` | **不播、不报错**（缺键 / 空串 / 大小写变体 / 带空格 / 数字 / 布尔一视同仁），只留一行 `drop you_shell_params reason=unknown_subtype(...)` |
| `from == to` | **忽略**（状态没变，说了等于复读）：`reason=same_subtype`；⛔ 不烧额度、不打封顶日志 |
| 既有规则 | 走现有 `min_gap_s` / 话术预算；⛔ **不新增队列语义**（不进 `DEFERRABLE` / `LATEST_WINS`）；零新配置键 |
| 话术源 | 四档全部外置在 `data/phrases.json` 的 `you_shell_params` 组（内置默认表逐字相同） |

## 红外搜索就绪（v2.72，`you_sight_ready`）

mod 新事件 `you_sight_ready`（WZ-219 的「红外搜索与跟踪系统」，官方组件
`sightPointer` / 机制键 `irst`），**空 payload** `{}`：只在系统**进入可用态**
（状态机 `state == 1`：`0→1` 部署完成 / `4→1` 冷却结束）时发一条，写端按边沿幂等
（停在 1 态不重复发）。**只播"就绪"**，⛔ 不播开始扫描（`3`）、不播结束/冷却（`4`）——
插件 → TTS 链路实测约 **15 秒**延迟，播"开始"时扫描可能已经结束（产品 2026-11-28 拍板）。

| 项 | 口径 |
|---|---|
| 播报 | 「红外搜索就绪，随时能开。」（产品 2026-11-28 13:3x 逐字定稿，**照抄**） |
| 命名 | 与官方机制名对齐（官方名：**红外搜索与跟踪系统**）—— ⛔ 不许改写成"扫描" |
| 档位 / 优先级 | `EVENT_LEVELS` = **info**、档内 `PRIORITY=9`（任务书 见设计文档：放在 `idle_company`(8) 那一档之上、`you_shot`(26) 之下）；⛔ 不压 `battle_start`（默认 10）/ `reload_done`(12)，跨档时 critical（`you_killed` 34 / `you_died` 50 / 结算）永远优先 —— 即"不打断 critical" |
| 密度 | 同类冷却 **5 s**（`TYPE_COOLDOWN_S`，按 event id 判，只做防重投递/抖动）+ **每局 6 句封顶**（`SIGHT_READY_MAX_PER_BATTLE`；只在**说出口**时计数，到顶静默丢弃、整局只一行 `sight_ready cap hit`） |
| payload | 就是空 `{}`：渲染层**一个键都不读**（也没有可读的键），不因为"没字段"而闭嘴；`PAYLOAD_ALLOWED_KEYS` 不为它加任何键 |
| 既有规则 | 走现有 `min_gap_s` / info 空闲闸（`idle_fill_s`，被拦直接丢、不排队）/ 话术预算；⛔ **不新增队列语义**（不进 `DEFERRABLE` / `LATEST_WINS`），既有闸（含 `you_assisted` 的 3 s 平铺静默）一个字节没动；零新配置键 |
| 话术源 | 单句全部外置在 `data/phrases.json` 的 `you_sight_ready` 组（内置默认表逐字相同） |

## 过热（v2.62，`me.heat` 的 A/C 两档）

数据源：`state.json` 的 `me.heat = {"max": 100.0, "value": <float>, "overheated": <bool>}`
（自己的炮管，屏幕上看得到；`Frame.me` 就是原始 dict，**读端不改 `state_reader`**）。
真机 2026-11-22 17:49（Ares 90 C）：温度每 ~0.3 s **+11**，撞到 `max` 触发过热；松手后
`100 → 99.5 → 86.9 → 48.8 → 0`，约 **18 秒回零**。

> ⚠️ **为什么没有 80%/90% 预警**（产品 2026-11-22 亲口拍板）：插件把文本推给猫娘 → 她真正
> 用 TTS 说出来，链路实测**约 15 秒**；临界提示说出来时温度早就过了，纯废。所以只做
> **A（到顶）+ C（凉回来）** 两档，且话术一律是**状态陈述**，⛔ 不许写"立刻/马上停止"
> 这类时限指令（十五秒后才听到"快停"很可笑）。

| 档 | 事件 id | 触发（边沿） | 说什么 |
|---|---|---|---|
| **A 到顶** | `mech_heat_overheated` | `heat["overheated"]` 由 falsy → truthy（**权威信号优先**）；缺键/脏值才回退 `value >= 0.99 × max` | 「炮管烫了，停一下。」 |
| **C 凉回来** | `mech_heat_cooled` | v2.66：① 当前不过热 ② `value <= 1.0` ③ **本轮峰值 >= 50% × max**（`HEAT_COOLED_PEAK_RATIO`）—— ⛔ 不看说过烫了没（A 被压掉也照说）；⛔ 20% 小波动不报；同一过热周期只说一次 | 「凉下来了。」 |

| 项 | 口径 |
|---|---|
| 静默闸 | `me.heat` 缺键 / 非 dict / `max` 不是正数 / `value` 不是数字 → 整块当"没这机制"，全程静默（⛔ 不拿 0 顶替、不推进基线） |
| 密度 | **每局不限句数（v2.67 取消 2 句额度）**；唯一密度闸 = **A/C 共用 10 秒间隔**（不足 → `heat_gap(剩x.xs)`，drop 日志同 reason 每 10 秒最多一行）；状态都是**局内**，换局归零；启动/换局首帧只建基线（接手时就在过热里也**不喊**） |
| 档位 / 排队 | `EVENT_LEVELS` = warning、档内 `PRIORITY=12`；`DERIVED_EVENT_IDS` + `DEFERRABLE`（"可以等"，走正常排队；被更高优先级顶掉按现有规则丢，⛔ 不为它动队列语义）；`DERIVED_COOLDOWN_S = 0.0` |
| 未做的 | ⛔ 临界预警档（已否）；⛔ 改 `config_mech.py` 里 `overheat → mech_overheat` 那条**开场静态提示**（那是"这车会过热"，另一件事）；⛔ 动枪械/弹鼓/齐射任何现有判定 |

## P3 扩展（v2.21，机制开场 9 类 → 25 类）

只加**静态话术表 + 顺序表**，协议一个字段都没加（`me.mech` 仍是 mod v1.40 那串 key）。
key 的权威清单**只有一个**：mod 仓 `data/vehicles_mech.json` 的 `classes`（v2.21 时 36 类、
XI 28 台全覆盖），⛔ 不许按公告/车名自造 key。

| 项 | 内容 |
|---|---|
| 新增 16 类（按 `MECH_OPENING_ORDER` 优先） | `eaf`（外部供弹）/ `mpcs`（多包充能）/ `jet_boost`（分级喷气助推）/ `coax_rocket`（同轴火箭）/ `forced_load`（强制装填）/ `propellant`（感应推进器）/ `burst_charge`（蓄能连发）/ `charge_shot`（蓄力射击）/ `nitro_charge`（可充能火箭助推）/ `overheat`（过热冷却）/ `pillbox`（三态碉堡）/ `irst`（红外搜索跟踪）/ `auto_siege`（自动模式切换）/ `shell_switch`（弹种参数切换）/ `power_mode`（动力模式）/ `wheeled_dash`（轮式冲刺） |
| 顺序 | XI 专属排最前（一台车同时有 `wheeled` 和 `wheeled_dash` → 说"轮式冲刺"）；再排老 9 类；**每车只出一句**（取第一个认识的 key，不拼接） |
| 故意不加（静默） | `limited_repair` / `accuracy_stacks` / `target_designator` / `stance_dance` / `extra_reload` / `reload_bonus` / `concentration` / `improved_ramming` / `controllable_reload` / `battle_fury` / `fuze_setter` —— 话术越少越好，这些车走通用开场句 |
| 文案口径 | 一句中文口语、**≤14 字**、**零数字**（血量/穿深/系数一个都没有）、只提示怎么打不承诺效果、不出现"必胜/无敌/稳了"这类绝对话、不说按键；ENEMY 禁词闸整份表都过，另外**开场白是人话**：`装填`/`reload` 这类机械黑话（`JARGON` 组）在这里**不许出现**（战斗实时回执如 `reload_detail` 允许，见 [`DATA_BOUNDARY.md`](DATA_BOUNDARY.md) 的「数据边界」一节） |
| 自检闸 | ① 每个 tier 都能在 `phrases.json` 找到；② 16 个新 key 逐字出现在 mod `classes`（防自造）；③ 表外 key（`fuze_setter`）保持静默；④ 单局仍 ≤6 句、多机制车只出一句 —— 见 `tests/test_companion_v221.py` |

⚠️ 订正一条历史叫法：BZ-79 那门"可充能火箭助推"在 mod 侧叫 `nitro_charge`，**不是** `turbo_energy`（后者在 mod 仓全库零命中）；Executor 的"高压涡轮助冲"在 mod 侧是 `wheeled_dash`。

## M1 受击方位（v2.22，修参考系 BUG + 前/侧/后三档）

**这一版修的是 BUG，不是"功能没做"。** v2.21 及以前 `_hit_sector(payload["yaw_deg"])` 把写端
给的**世界系「敌→我」**的角直接当成"相对车体的方位"（还配了一个 `HIT_SECTOR_OFFSET_DEG = 0.0`
的"修正量"）。结果"右边挨了一下"取决于车头朝哪个世界方向 —— 方位词是错的。

定标报告在 mod 仓（`wot-copilot-data-mod` → `docs/HIT_DIRECTION.md`）
（7 个实测样本，残差最大 **0.92°**；别的假设残差都是 90°/180° 量级）：

* **见设计文档 结论**：`hitDirYaw` 是世界系**从攻击者指向我**的入射方向，和本 mod `_bearing_to()` 的
  `atan2(dx, dz)` 同系同号，`hitDirYaw == bearing_to_attacker + π`；
* **见设计文档 公式**（直接照抄，不自己推）：
  `rel_deg = degrees(wrap_pi(yaw + π - hull_yaw))` —— `0` 正前、`+90` 右、`±180` 后、`-90` 左；
* **见设计文档 第 2 条（2026-11-08 已单边标定）**：`+90 = 右手边` **成立** → `rel_deg > 0` = 右。
  证据链见下面「M1 左右符号标定」一节；默认档仍只给前/侧/后（那是产品口径，不是证据缺口）。

### M1 左右符号标定（2026-11-08，结论：正 rel = 右）

用的是**客户端自己的坐标系**，不是"几何上应该如此"的假设：

1. `AvatarInputHandler/cameras.py:535-542` `_vec3fFromYawPitch` 返回
   `Vector3(cosPitch*sinYaw, sinPitch, cosPitch*cosYaw)` ⇒ `forward(yaw) = (sin, cos)`：
   `yaw=0` 朝 `+Z`、**`+yaw` 朝 `+X` 转**（`+X` 是哪个物理方向由下一条钉死）。
2. `AvatarInputHandler/DynamicCameras/ArcadeCamera.py:1336-1341` 的 `movementMappings`：
   `KEY_A -> (-1,0,0)`、`KEY_D -> (1,0,0)`、`KEY_W -> (0,0,1)`、`KEY_S -> (0,0,-1)`。
   WoT 默认键位 A=左、D=右、W=前 ⇒ **左 = `-X`、右 = `+X`、前 = `+Z`**。
3. 所以 `rel_deg > 0`（朝 `+X`）就是坦克右手边。`bearing = atan2(dx, dz)`（mod
   `wot_copilot_collector.py:8082`）与 `hitDirYaw` 同系同号，`rel = bearing - hull_yaw`
   的符号即物理左右 —— 与 mod 仓 `HIT_DIRECTION.md 见设计文档` 的公式**同一个符号**。

客户端 Python 消费链（只搬运、**没有任何取反**）：`OwnVehicleBase.py:411-419` 取
`data.hitDirYaw` → `Avatar.py:2158-2175` → `battle_session.py:501-504` →
`hit_direction_ctrl/ctrl.py:126-140` → `hit_data.py:39-43`（原样存 yaw）→
`base.py:94-141` → Scaleform `indicators.py:553-562`
`self.as_setYawS(idx, hitData.getYaw())`（世界系原值交给 Flash）。符号判定不需要读 Flash
内部：世界系的 `+X`/`+Z` 已由上面两处客户端代码钉死。

真实样本回归：`tests/test_hit_direction_sign_v226.py` 读取
`tests/fixtures/hit_direction_calib_v226.json` —— 19 条来自 `mod.log` `hit calib:` 原文的
`(yaw, hull_yaw)`（其中 2026-11-08 02:49:09 的四条 6 连受击由产品本人确认为**右方**，
带 `human_label` / `label_source` 人证字段；覆盖 7 个档位；`right_front` 在整份 169 条
样本里没有真值，只由合成边界用例覆盖，不伪造）。`DEFAULT_HIT_DIRECTION_LR_ENABLED` 自
**v2.27 起默认 `True`**；要关就显式写 `hit_direction_lr_enabled = false`（回到三档，
一个左右词都不说）。

六档话术（`you_hit.sector` 的 `{sector}` 占位由 `arbiter.HIT_SECTOR_WORDS` 填；英文键 ↔ 中文原句）：

| 英文键 | 话术原文 |
| --- | --- |
| `right_front` | 右前方挨了一下。 |
| `right` | 右边挨了一下。 |
| `right_rear` | 右后方挨了一下。 |
| `left_front` | 左前方挨了一下。 |
| `left` | 左边挨了一下。 |
| `left_rear` | 左后方挨了一下。 |

六句均 ≤14 字、零数字、无距离/角度/弹种/教练口吻，并过 ENEMY 禁词闸；覆盖测试见
`tests/test_companion_v227.py`（缺档会直接红）。

⚠️ **mod 仓 `docs/HIT_DIRECTION.md 见设计文档 第 2 条` 的文字同步没有在本单做**：那一侧现在有另一个
会话在跑，本单对 `<本机路径>\wot-copilot-data-mod` **只读**（红线）。建议把上面第 1~3 条
（含行号与日期）原样补进 见设计文档 第 2 条，结论改为"已标定：`+90 = 右`"。

| 情形 | 行为 | 为什么 |
| --- | --- | --- |
| `hull_yaw` 或 `yaw`（含 `yaw_deg` 兜底）**缺失 / `null` / 不是数字** | `no_yaw`："挨了一下。"，**一个方位词都不说** | 没有车体朝向就算不出相对方位；⛔ 不许拿 `me.hull_yaw` 的上一帧顶替、不许拿 0 顶替、不许"猜个大概" |
| 默认（`hit_direction_lr_enabled = false`） | `\|rel\| <= 45` → `sector_front`；`45 < \|rel\| < 135` → `sector_side`；`\|rel\| >= 135` → `sector_rear` | 默认档不承担左右（八格是产品开关；符号本身已标定） |
| 打开（`hit_direction_lr_enabled = true`） | 八格：`<= 22.5` 正前；`< 67.5` 右前/左前；`< 112.5` 右/左；`< 157.5` 右后/左后；`>= 157.5` 正后 | 判定**仍按 `\|rel_deg\|` 分段**，符号只在非正后档里决定左右；⚠️ ±180 附近符号会抖（`+179.9` 与 `-179.9` 是同一侧），所以"正后"不看符号 |
| `hit_direction_enabled = false` | 永远 `no_yaw` | 不想听方位 = 和"读不到方位"走同一条退路 |
| 密度 | 仍走 `you_hit` 现有同类冷却（8 秒）；**同一方位档 8 秒内只说一次**（档没变时退回"挨了一下"） | 复用既有密度闸，不新开一层；优先级仍是 **断带 > swarm > 跳弹 > 方位** |

合规：新话术 ≤14 字、**零数字**，不含距离、角度数值、攻击者、弹种、"往哪边躲"这类战术建议；
整份表照旧过 ENEMY 禁词闸。**零协议变更** —— 只消费 v1.44 已有的 `you_hit.yaw` /
`you_hit.yaw_deg` / `you_hit.hull_yaw`。

自检闸见 `tests/test_companion_v222.py`（任务书 a~f 逐条）：8 个合成样本（正前/正后/正左/正右/
缺 `hull_yaw`/缺 `yaw`+`yaw_deg`/`hull_yaw=null`/`yaw` 是字符串）、`hull_yaw=None` 闭嘴、
左右关时 360 个角度只落三档、老格式 payload 绝不出现八格词、方位开关关掉永远 `no_yaw`、
45.0 / 135.0 / 157.5 边界归属。

## 协助（you_assisted，局内实时源）

| 项 | 口径 |
| --- | --- |
| 数据源 | mod 侧**局内实时**读数（协助总量 = 点亮/断带协助 + 眩晕协助），不是战后结算；战局中随打随涨 |
| 触发 | 协助累计值上涨，按批聚合：连续 1.5 s 没有新进账就“关批”，一批只报一句 |
| 门槛 | 一批增量 ≥ 本局门槛（按本局双方车型池的中位数算，最少 10）；不足门槛**静默丢弃**（不报碎账） |
| 密度 | 每局最多 6 句；到顶后只累计不播 |
| 回落 | 实时读数拿不到时退回旧的三条取值路径（本机统计 / 车辆字段），并在日志里标明来源；**读不到就不播**，绝不填 0 |
| 数值 | 	otal 只增不减；一旦发现回退（换局/计数异常）→ 重置基线、不播 |

## 重生（you_respawned）

| 项 | 口径 |
| --- | --- |
| 触发 | 自己阵亡后回到战场（重生模式） |
| 档位 | warning |
| 密度 | 走全局 min_gap_s 与话术预算；同类不额外限频（重生本身是低频事件） |
| 回放 | 回放期间静音（
eplay_silent 默认开，整帧不产生任何 cue） |
