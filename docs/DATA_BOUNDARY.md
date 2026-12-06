# 数据边界与协议来源

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 数据边界（合规自述）

一句话：**只读文件、只说话**。

| 做 | 不做 |
| --- | --- |
| 读本机 `state.json`（只读打开） | 读写游戏进程内存、注入 DLL、hook 渲染 |
| 读自己车况、队伍四个计数、已发生事件、结算数据 | 读任何敌方单位的位置/朝向/装弹/血量 |
| 输出中文自然语言（含 `{MASTER_NAME}` 占位符） | 输出坐标、距离、方位、预判、"建议打谁" |
| 事件去重 + 冷却 + 全局最小间隔 | 自动开火/自动瞄准/自动走位/任何输入注入 |
| 默认 `dry_run=true` | 联网、上传、遥测 |

- 话术模板里**不允许**出现敌方信息：敌人、敌方、敌军、敌车、对面、位置、坐标、方位、
  来袭、预测、建议、透视、瞄准、弱点、可见性、透明度、标记、箭头
  （v2.7 起这张表在 `arbiter.FORBIDDEN_WORD_GROUPS["ENEMY"]`，**只有一处**）。
- 我方说法**允许**：`FORBIDDEN_WORD_GROUPS["SELF"]`（`我方`/`我们这边`/`我们少了`/
  `我被击毁了`/`我这台没了`/`我数到击毁`）—— 说自己挨打、自己战损不算泄密。
  判定只有一个入口 `preach_is_forbidden`：同时命中 SELF 与 ENEMY 时**按 ENEMY 组从严判红**。
  `tests/test_arbiter.py` 有硬门槛用例逐词校验，`tests/test_detectors_mvp2.py` 把
  PRIORITY/派生模板全渲染一遍再过闸。
- **机械黑话单独一层**（v2.28 改动 5）：`装填` / `reload` 从 ENEMY 组**移出**，进
  `FORBIDDEN_WORD_GROUPS["JARGON"]`。它**不是泄密**：`preach_is_forbidden` 只看 ENEMY，
  JARGON **不判红、运行时零拦截**（不新增任何丢句逻辑）；它只是**文案风格**规则 ——
  人格化话术（机制开场 25 类）**不许**用术语，战斗实时机制回执（`reload_detail` /
  `countdown` / 受击这类"报事实"的句子）**允许**用。查询入口 `preach_jargon_hits(text)`，
  只在 `tests/test_companion_v221.py` 里对 `MECH_OPENING` 全表扫一遍（必须为空）。
- 事件 payload 只放行白名单键（`map` / `vehicle` / `ratio_after` / `total`），
  塞进来的 `victim_name`、`enemy_position`、`tracer` 之类一律丢弃，不会进话术
  （`test_event_payload_cannot_smuggle_enemy_fields`）。
- 不做任何"画面标记/叠加层"：这个插件没有 UI，也不碰渲染。

## 协议来源（两个仓库唯一的同步点）

插件**不定义协议，只消费协议**。权威源在 mod 仓库：

| 项目 | 位置 |
| --- | --- |
| 协议文档 | `wot-copilot-data-mod` → `docs/DATA_PROTOCOL.md` |
| 协议版本 | **v1**（`schema = 1`） |
| 本插件对应的 mod 提交 | `1b64f7f`（mod 仓库 `main`，2026-10-27） |
| 可执行契约 | `tests/test_protocol_snapshot.py` |
| 协议样本 | `tests/fixtures/frame_v1_battle.json` / `frame_v1_battle_end.json` |

mod 端与插件端是两个独立 git 仓库、各自独立的版本树，靠协议解耦 —— 这是全项目
**唯一需要人工同步的地方**。改协议的顺序：

1. 在 mod 仓库改 `docs/DATA_PROTOCOL.md`，并升 `schema` 版本；
2. 同步更新本仓库的快照文件和契约断言（`tests/test_protocol_snapshot.py`）；
3. 两边分别提交，插件版本号至少升 minor。

漏掉第 2 步的后果由 `test_protocol_snapshot.py` 兜住：**它先红**，不用等到晚上
打游戏时才发现"它不说话了"。
