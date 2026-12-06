# World of Tanks Copilot（坦克世界副驾驶）

把《坦克世界》里**你自己屏幕上本来就看得见**的事实，说成一句中文陪伴话术：
这一发穿没穿、整梭打了几中几穿、还剩几发、装填还有多久、队友少没少、这局结算赚没赚。

> **数据边界（一句话）**：只读本机一个遥测 JSON 文件（`%LOCALAPPDATA%\WoT_Copilot\state.json`），
> **不读写游戏进程内存、不注入、不做画面叠加**；**不提供任何敌方位置 / 距离 / 装填 / “该打谁”**，
> 也不读取任何敌方数据。详见 [隐私与合规](#隐私与合规)。

---

## 功能一览

### 实时（局内，0.25s 采样）

| 能力 | 说明 |
| --- | --- |
| 击穿 / 未穿 | 每一发的结果（穿深够不够、跳弹、未击穿） |
| 连发 / 弹夹整梭 | 整梭打了几发、中几发、穿几发（不逐发刷屏） |
| 伤害 | 单发与累计伤害（只算你自己打出的） |
| **协助（局内实时）** | 协助伤害**随战局增长**（点亮 + 断带 + 眩晕），不再等结算 |
| 阻挡 | 你挡下的伤害 |
| 眩晕 | 你造成的眩晕协助（与协助分列） |
| 血量 / 濒死 | 自己血量、被打得狠时的反应、濒死提醒 |
| 断带 / 部件 | 履带、炮塔、弹药架等模块受损与修复 |
| 起火 / 灭火 | 起火与火灭 |

### 车种机制（按已实现的能力）

| 机制 | 说明 |
| --- | --- |
| 引信（Vz.63P 类） | 换引信时播报（伤害引信 / 穿深引信） |
| 校炮 / 弹种参数（Pz.70-120 类） | 切换校炮模式时播报（垂直装甲 / 倾斜装甲 / 间隙装甲） |
| 红外搜索就绪（WZ-219 类） | 系统进入可用状态时播报「就绪」（只播就绪，不播开始/结束） |
| 过热 | 炮管过热到顶与冷却回零 |
| 弹鼓 / 自动装填机 | 弹鼓空了、装满、最后一发等细节（可关） |
| 双管 / 齐射 | 齐射与双管连发的整梭播报 |
| siege / 液气悬挂 | 模式切换（涡轮 / 碉堡 / 攻城） |
| 助推 | 火箭助推（限次）与可充能助推 |
| 副武器 | 副炮命中单独播报 |

### 战后

| 能力 | 说明 |
| --- | --- |
| 结算 | 伤害 / 协助 / 结果（胜、负、平） |
| 战报账本 | 本机 `neko_battles.jsonl` 记账：本车局数、连败等 |
| 本车均伤 | **默认关闭**（数据口径未稳，见 `battle_start_average_enabled`）；打开后开场念本车均伤 |

### 面板（N.E.K.O Hosted UI）

开关全部在面板里，**就地热生效、不用重启**：

| 开关 | 默认 | 作用 |
| --- | --- | --- |
| 安全试跑（只记日志）`dry_run` | **开** | 装好后默认不出声；想听播报必须自己关掉 |
| 回放静音 `replay_silent` | **开** | 回放/录像期间完全不播报（含结算）、不写账本 |
| 开场均伤 `battle_start_average_enabled` | **关** | 开场念本车历史均伤（数据未稳，默认关） |
| 急停 / 恢复 | — | 立刻停/恢复一切投递（暂停期间积压不回放） |
| 测试开口 | — | 用同一条投递链说一句测试台词 |
| 输出模式 `output_mode` | `verbatim` | `verbatim`（要出声）/ `bubble`（只气泡）/ `llm`（交给宿主改写）——**只在配置文件里改** |

面板另有「安静 / 标准 / 话多」三档预设，逐键可调；完整键表见 [`docs/CONFIG_REFERENCE.md`](docs/CONFIG_REFERENCE.md)。

---

## 安装

插件由两个部分组成，**必须都装**：

### 1. 插件本体（N.E.K.O 侧）

- **市场安装**：在 N.E.K.O 插件市场搜索「坦克世界副驾驶」安装（推荐）。
- **手动安装**：把本目录放到 `N.E.K.O/plugin/plugins/neko_wot`，重启 N.E.K.O。
- 装好后默认 `dry_run = true`（只写日志）；在面板里关掉「安全试跑」才会出声。

### 2. mod 数据端（游戏侧，**目前需要手动安装**）

> ⚠️ **一键安装 mod 目前尚未实现**，需要在游戏目录里手动放置文件。

1. 找到游戏目录下的 `res_mods\`：
   `...\World_of_Tanks_CN\res_mods\`
2. 里面通常有按客户端版本命名的目录（例如 `2.4.2.0`）。**选版本号最大、且与当前客户端一致的那个**；
   如果没有，就新建一个与客户端版本同名的目录（游戏根目录 `version.xml` 里有版本号）。
3. 把 mod 文件解压到：
   `res_mods\<版本号>\scripts\client\gui\mods\`
   解压后该目录下应直接看到 `mod_wot_copilot.pyc` 等文件（**扁平结构，不要再套一层文件夹**）。
4. **完全退出游戏再重开**（mod 是游戏进程内的脚本，不能热重载）。
5. 验证：进入战斗后，`%LOCALAPPDATA%\WoT_Copilot\state.json` 的 `mode` 应为 `battle`，面板状态区显示「数据已连接」。

> 数据端与插件版本不必严格一致，但**建议同版本**：状态字段是两边约定好的，跨大版本可能缺字段。

---

## 配置

配置文件是宿主的 `config.toml` 的 `[neko_wot]` 段（样例见 [`config.example.toml`](config.example.toml)），
面板里能改的 17 个键都在白名单内、就地生效；`output_mode` / `info_channel` 属输出通道，只在配置文件里改。

| 键 | 默认 | 作用 |
| --- | --- | --- |
| `min_gap_s` | 2 | 两句话之间至少隔多久 |
| `idle_fill_s` | 10 | 静默这么久后，info 档状态提示才允许补一句（0 = 不限） |
| `idle_deep_s` | 60 | 「我在」这类不依赖战况的句子间隔（0 = 关） |
| `speech_budget_per_battle` | 40 | 一局最多说几句（0 = 不限） |
| `speech_burst_max` | 3 | 任意 30 秒内最多几句 |
| `team_events_enabled` | 关 | 队友击杀 / 阵亡也念一句 |
| `m4_reload_detail` | 开 | 弹鼓 / 自动装填机细节 |
| `countdown_enabled` | 开 | 最后 2 分钟 / 1 分钟 / 30 秒提醒 |
| `hit_reaction_enabled` | 开 | 被打得狠时换更重的说法 |
| `team_behind_tiers_enabled` | 开 | 落后时按差距分档 |
| `history_enabled` | 开 | 记本机战报账本（关掉 = 不读不写） |
| `battle_start_average_enabled` | 关 | 开场念本车历史均伤 |
| `recap_enabled` | 开 | 结算时按战果说不同的话 |
| `debug_log` | 开 | 排障日志（不影响播报） |
| `interrupt_mode` | `critical` | 插话策略：`off` / `critical` / `all` |
| `dry_run` | 开 | 安全试跑：只写日志、不投递 |
| `replay_silent` | 开 | 回放期间完全不播报、不写账本 |

---

## 隐私与合规

- **只读本机遥测**：唯一数据来源是 mod 写出的 `state.json`（本机文件，4Hz），不联网、不上传。
- **不读游戏内存、不注入、不做画面叠加**：mod 只用游戏官方脚本接口读“你自己屏幕上已经能看见”的数据。
- **不提供敌方信息**：不输出任何敌方位置、距离、装填时间，也不存在“该打谁”的建议；敌方相关字段一律不读。
- **不修改游戏**：不发送输入、不改变游戏状态；所有播报只作用于语音/气泡通道。
- **本地账本**：`neko_battles.jsonl` 只在本机、只记你自己每局的结算数字；`history_enabled=off` 即完全不写。

---

## 已知限制

- **仅 Windows + 坦克世界客户端**：mod 是 py2.7 脚本，依赖客户端脚本接口。
- **客户端更新后可能失效**：游戏大版本更新会改脚本接口与结算文件格式，mod 需要跟着更新；插件侧的状态字段也可能缺项（缺字段时**不播**，不会瞎猜）。
- **mod 不随插件自动更新**：插件升级后，游戏侧文件需要用新版重新覆盖一次。
- **结算数据有延迟**：结算数字在战斗结束后几秒才写入，插件会等待（有上限），超时就跳过而不是编数字。
- **回放默认静音**：回放（录像）不是真实对局，默认完全不播报；想听可在面板里关掉「回放静音」。
- **语音链路有秒级延迟**：TTS 从文本到出声约十几秒，因此只播“当前仍然成立”的事实（例如只播红外搜索“就绪”，不播“开始扫描”）。

---

## 排障

| 现象 | 先看这里 |
| --- | --- |
| 一句话都不说 | 面板里 `dry_run` 是不是还开着；`output_mode` 是否为 `verbatim` |
| 面板显示「数据陈旧 / 读取错误」 | 游戏是否在战斗中、mod 是否装到了当前客户端版本目录、`state.json` 是否在更新 |
| 只有部分事件不播 | 对应开关是否关掉（如 `recap_enabled`、`countdown_enabled`）；`debug_log=true` 时插件日志里会写 `drop … reason=…` |
| 回放里没声音 | 默认行为（`replay_silent` 开），属预期 |

更细的字段与闸门说明见 [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) 与 [`docs/DATA_BOUNDARY.md`](docs/DATA_BOUNDARY.md)。

---

## 许可

- 代码许可：**Apache License 2.0**，见 [LICENSE](LICENSE)。
- 版权与免责：见 [NOTICE](NOTICE)（非官方粉丝作品，与 Wargaming 无关；不包含、不链接、不分发任何游戏客户端代码）。
- 贡献约定：见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [`docs/CONFIG_REFERENCE.md`](docs/CONFIG_REFERENCE.md) | 全部配置键、取值范围与默认值 |
| [`docs/SPEECH_FEATURES.md`](docs/SPEECH_FEATURES.md) | 每种播报的口径（事件、档位、冷却、额度） |
| [`docs/EVENT_MATRIX.md`](docs/EVENT_MATRIX.md) | 事件 × 档位 × 闸门总表 |
| [`docs/DATA_BOUNDARY.md`](docs/DATA_BOUNDARY.md) | 数据边界与合规口径 |
| [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) | 排障手册 |
| [`docs/CHANGELOG_DETAIL.md`](docs/CHANGELOG_DETAIL.md) | 版本变更记录 |
| [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) | 开发/构建/发布流程 |

## 版本

当前版本见 [`plugin.toml`](plugin.toml) 的 `version`。变更摘要见 [`docs/CHANGELOG_DETAIL.md`](docs/CHANGELOG_DETAIL.md) 顶部「0.2.0」一节。
