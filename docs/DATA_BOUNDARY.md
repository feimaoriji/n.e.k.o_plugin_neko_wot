# 数据边界与协议来源

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 数据边界（合规自述）

一句话：**只读遥测 + 仅下载（不上传、不遥测）+ 只说话**。

| 做 | 不做 |
| --- | --- |
| 读本机 `state.json`（只读打开） | 读写游戏进程内存、注入 DLL、hook 渲染 |
| 读自己车况、队伍四个计数、已发生事件、结算数据 | 读任何敌方单位的位置/朝向/装弹/血量 |
| 读游戏目录里的 `version.xml` 与 `res_mods/.../mods` 文件（只读体检） | 上传任何数据、统计使用情况、发遥测 |
| 输出中文自然语言（含 `{MASTER_NAME}` 占位符） | 输出坐标、距离、方位、预判、"建议打谁" |
| 事件去重 + 冷却 + 全局最小间隔 | 自动开火/自动瞄准/自动走位/任何输入注入 |
| 写本机账本 `neko_battles.jsonl`（`history_enabled=false` 即完全不写） | 后台常驻联网、定时上报、云端存档 |
| 检查更新 / 安装 mod 时**下载** `latest.json` 与发布包 | 把本机任何文件或数据发到网上 |
| 写/删游戏目录 `res_mods/<版本>/scripts/client/gui/mods`（仅 9 个 mod 文件 + `LICENSE.txt` + `mod_manifest.json`，共 11 项；写前备份、失败回滚、不删目录） | 改游戏其它目录、改 `res_mods` 里别人的 mod、删目录 |

### 联网：只在两件事上发生（都能关 / 都能不出网）

| 动作 | 什么时候联网 | 连哪里 | 怎么关掉 |
| --- | --- | --- | --- |
| 检查更新（只读） | 打开面板「mod 安装」页时自动查一次，或手动点「检查更新」 | `latest.json` 发布源 | `mod_auto_check = false` → 打开面板**一个请求都不发**（手动点仍然可用） |
| 安装 / 更新 mod（下载） | 玩家在确认框点「确认安装」之后 | 发布包下载地址 | 不点就不会发生；不装 mod 的用户零联网 |

* 只走 **HTTPS**，域名白名单写死在 `mod_install.py`（`ALLOWED_HOSTS` / `ALLOWED_GITHUB_CDN_PREFIXES` /
  `ALLOWED_GITEE_SUFFIX`）：`gitee.com` / `*.gitee.com`（Gitee 自己的下载 CDN）、`github.com` /
  GitHub 下载 CDN 的已知主机（`objects.` / `release-assets.` / `github-releases.` 开头的
  `*.githubusercontent.com`；**不放行** `raw.githubusercontent.com` 这类用户可自建内容）；重定向每一跳
  都重新过白名单、最多 3 跳，整条链还有总时限（检查 120 秒 / 安装 240 秒）。
* **只下载，不上传**：请求里除了标准的 `User-Agent` 之外不带任何本机信息（没有机器码、没有
  对局数据、没有路径），也不发 `POST`。下载下来的包只落在插件自己的数据目录
  （`data/mod/tmp/`），校验 sha256 之后才写进游戏目录。
* **不遥测**：没有统计上报、没有"使用情况"、没有崩溃上报；插件的全部日志都在本机。
* 玩家手动装 mod（不点面板）时，插件**完全不联网** —— 联网只在上面那两件事里发生。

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
- 不做任何"画面标记/叠加层"：插件只有 N.E.K.O 的 4 个面板页，不碰游戏渲染。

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
