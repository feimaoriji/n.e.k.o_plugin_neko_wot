# 输出通道调查：N.E.K.O 有没有"不过 LLM、直接念固定文本"的路

调查范围：宿主仓 `<本机路径>\N.E.K.O`（只读）。本文所有行号都是该仓 **2026-11-01 的 HEAD** 时点的实际行号，
路径相对 `N.E.K.O/`。只做静态读码，没有起服务、没有跑实机。

## 结论摘要

1. **没有**任何插件 API 能让宿主"原样朗读"插件给的固定文本 —— `push_message` / `export_push` / `finish` /
   `reply_tail` / `create_card` 里都没有这一档。
2. 宿主内部**确实有**一条"绕过 LLM 直说"的通路：`proactive_message` 事件上的 `direct_reply=True`
   （`app/main_server/character_runtime.py:1542-1580`）。但它是**宿主自己发的**，插件侧没有字段能写它。
3. 插件能做到的最接近"只显示、不出声"的形态，是把 `ai_behavior="blind"` + `visibility=["chat"]` 推上去：
   文字**原文**变成一条 **system 气泡**，不进模型上下文，**代码路径上不经过 TTS**（详见证据表）。
   **v2.12 起这条只用于 `bubble` 模式（以及 `info_channel="bubble"` 时的 info 档）。**
4. `neko_warthunder` 的"插件直出"就是这一招，开关全是**插件自己的 config**，宿主没有配套开关。
5. **v2.12 的通道结论（改过一次，理由见下节）**：`verbatim` 要出声，而插件侧没有"直接朗读"的入口，
   所以 verbatim 改走 `respond` + 一组"复述契约" metadata —— 把 LLM 的活从"自由发挥"退化成
   "照推荐句复述"；`bubble`（`blind` + `["chat"]`）保留"只显示、不出声"这一档。
6. `neko_wot` 自己不再需要"插件直读"这种能力：能出声就够了，逐字靠契约约束（**实机待验**，见文末清单）。

## 证据表

| 入口 | 文件:行号 | 行为 | 结论 |
|---|---|---|---|
| `push_message` schema 词义 | `plugin/sdk/shared/core/push_message_schema.py:5-24` | `visibility` = parts **原文**渲染给用户；`blind` = "do NOT feed parts to the LLM at all" | 只有"显示"和"喂模型"两档，没有"朗读"档 |
| schema 常量 | `plugin/sdk/shared/core/push_message_schema.py:63-66` | `VISIBILITY_VALUES=("chat","hud")` / `AI_BEHAVIOR_VALUES=("respond","read","blind")` / 默认 `respond` | 可选值就这些，无 TTS 相关项 |
| SDK `ctx.push_message` | `plugin/sdk/shared/core/context.py:436-515` | 双轴语义与 schema 一致；返回的 `submitted` 只代表"本地收下了" | 文档明确不承诺送达/发声 |
| SDK `finish` / `export_push` | `plugin/sdk/shared/core/context.py:339-435` | `delivery` 三态：proactive / passive / silent | 同样是"喂模型 vs 不喂"，没有直读 |
| bridge 轴映射 | `plugin/server/messaging/proactive_bridge.py:37-54` | `respond→proactive`、`read→passive`、`blind→silent`；注释明写 `visibility` **不参与**这个判断 | blind 一定落到 silent（跳过 LLM） |
| bridge 事件字段 | `plugin/server/messaging/proactive_bridge.py:495-521` | 固定构造 `proactive_message`，带 `text/summary/detail/parts/visibility/ai_behavior/delivery_mode` | **没有 `direct_reply` 字段** → 插件无法伪造直说 |
| bridge 注释 | `plugin/server/messaging/proactive_bridge.py:524-529` | "blind + visibility=['chat'] renders the parts in chat and stays out of the HUD" | 官方承认 chat 直出这条路 |
| 宿主直说通路 | `app/main_server/character_runtime.py:1542-1580` | `event.direct_reply` 为真 → 取 detail/text，展开占位符，调 `mgr.send_lanlan_response(...)`，"bypasses the LLM" | 这是唯一"不过 LLM 直说"的实现 |
| 谁能置 `direct_reply` | `app/agent_server/channels/openclaw.py:860`（固定 ack 台词）、`brain/task_executor.py:2153`（magic intent） | 都是 agent_server / brain 内部 emit | 插件进程（plugin/server）没有任何写入口 |
| user_plugin 通道 | `app/agent_server/channels/user_plugin.py:389` | 插件任务结果一律 `direct_reply=False` | 插件跑成任务也拿不到直说 |
| 插件聊天直出渲染 | `app/main_server/character_runtime.py:1485-1539` | 只要 `"chat" in visibility` → `mgr.render_chat_blocks(...)`，**与 ai_behavior 无关** | 插件原文只走气泡 |
| blind 硬闸（宿主侧兜底） | `app/main_server/character_runtime.py:1598-1606` | `ai_behavior=="blind"` 时强制 `delivery_mode="silent"` | 就算 bridge 出错，blind 也进不了 LLM |
| silent 分支 | `app/main_server/character_runtime.py:1663-1694` | silent → 不入队 callback、不调度 proactive turn，日志写 "skipping LLM channel" | blind 不触发任何生成 = 0 token |
| HUD 闸 | `app/main_server/character_runtime.py:1729-1737` | HUD toast 只在 `"hud" in visibility` 时发 | 只 `["chat"]` 不会额外弹 HUD |
| `render_chat_blocks` | `main_logic/core/turn.py:3232-3285` | 只往 WebSocket 发一帧 `{"type":"chat_blocks", ...}`；docstring "Opens no assistant turn" | 全程没有 TTS/audio 调用 |
| 前端消费 chat_blocks | `static/app/app-websocket.js:3325-3348` | `chat_blocks` → `appendReactChatBlocks(...)` → `return`（不进 `gemini_response` 分支） | 不走助手消息链路 |
| 前端建气泡 | `static/app/app-chat-adapter.js:1080-1155` | `role:'system'`、`author=source_name`，注释 "the assistant did not respond, a plugin posted" | 纯展示，没有音频 hook |
| TTS 入队的三个点 | `main_logic/core/turn.py:508/592-608`（handle_text_data）、`:2718/2764-2793`（handle_output_transcript）、`:3406/3539-3545`（mirror_assistant_speech） | 只有"模型输出 / mirror 输出"进 TTS 队列 | chat_blocks 不在其中任何一条链上 |
| `send_lanlan_response` | `main_logic/core/turn.py:2795-3015` | 只写 `sync_message_queue` + 发 `gemini_response` 文本帧 | direct_reply 走的就是这个 → 文本有、TTS 入队没有 |
| 旧 blind 通路（已废） | `main_logic/core/turn.py:3138-3231`，3164 行写明 "**NO PRODUCTION CALLER remains**" | 旧实现发 `gemini_response`（会被当前端当助手消息）；现已换成 `render_chat_blocks` | 别再照着旧路径写 |
| 宿主测试里的设计说明 | `tests/unit/test_passthrough_to_chat_bubble.py:1-30` | 描述 #2835 把 chat 渲染挪到 `render_chat_blocks`、blind 内容不进模型 | 与上面读码一致 |
| `reply_tail` | `plugin/sdk/shared/core/reply_tail.py:36-50` + `docs/plugin-reply-tail.md:3-6,30-31` | 附着在**宿主自己那条回复**后面的 display-only parts，需要 `@llm_tool(reply_tail=True)` 与 `_ctx.host_reply` | "text presentation contract, not an audio playback completion contract" → 不是发声通路 |
| ambient 快照 | `app/main_server/character_runtime.py:1165-1275` | `metadata.context_type=="ambient"` → 只记事实给后续主动提示，不建气泡、不进 LLM、不说话 | 第三条"静默"通路，但不是给用户看的 |
| `neko_warthunder` 直出判定 | `plugin/plugins/neko_warthunder/adapters/neko_dispatcher.py:51`（`PLUGIN_OWNED_DIRECT_EVENTS` 起）、`:228-252`、`:1049`、`:1096-1102` | 命中 `PLUGIN_OWNED_DIRECT_EVENTS` 或开关打开 → 文本取 `recommended_reply` 短句，`visibility=["chat"]`、`ai_behavior="blind"` | "直出"就是 blind+chat，没有任何宿主 API |
| 直出开关归属 | `plugin/plugins/neko_warthunder/core/contracts.py:177-179, 216-218` | `plugin_owned_{battle,urgent,blind}_output_enabled` 是**该插件自己的 config schema** | 宿主仓内 `plugin_owned_*` 只出现在这个插件里，**没有宿主侧开关** |

## 三条建议路线 + 权衡

| 路线 | 调用 | 用户看到 | 会不会被念 | token 成本 | 适合 |
|---|---|---|---|---|---|
| **A. blind + chat**（v2.12 起 = `bubble` 模式 / `info_channel="bubble"`） | `push_message(visibility=["chat"], ai_behavior="blind", parts=[{"type":"text","text":...}])` | 原文 system 气泡，带插件名标签 | **代码上不会**（证据见上表 `render_chat_blocks` / TTS 入队那几行） | **0**（不建 callback、不起 turn） | 只想让玩家看到、不许出声 |
| **B. respond + 复述契约**（v2.12 起 = `verbatim` 模式） | `push_message(visibility=[], ai_behavior="respond", parts=[...], metadata={plugin_recommended_reply, max_reply_chars, reply_contract, …}, priority=…, coalesce_key=…)` | AI 的回复（应当就是那句台词） | **会**（LLM 输出走 TTS） | 1 次生成：输入含 callback 渲染（总量上限 `AGENT_CALLBACK_TOTAL_MAX_TOKENS=3000`，`config/agent_settings.py:55`）+ 主动提示词；输出一句短句 | 要出声、且希望句子不被改写（靠契约，实机待验） |
| **C. respond 自由发挥**（v2.12 起 = `llm` 模式） | 同 B，但**不带**复述契约 metadata | AI 自己的回复 | **会** | 同 B | 允许润色 |
| **D. read** | `push_message(ai_behavior="read", parts=[...])` | 默认看不到（除非同时 `visibility=["chat"]`） | 不会（不回复） | 下次用户开口时把它塞进上下文，按 parts 长度计 | 背景事实，等 AI 自然提 |

补充两条被排除的：

- **`reply_tail`**：只能挂在**宿主已经发出的那条回复**后面，且必须由 `@llm_tool(reply_tail=True)` 触发 —— 定时器/后台线程里用不了，也不是发声通路。
- **`direct_reply`**：语义最接近"直说"，但只有 `agent_server` 内部能发，插件仓里没有任何字段/HTTP 入口能置它（bridge 不转发，schema 没有）。**不要指望在 B3 里绕过它。**

## v2.12 结论更新：`verbatim` 从 `blind` 改回 `respond`（复述契约定型）

v2.9 把 verbatim 做成 `blind + ["chat"]`，理由是"原文必须逐字"。代价是**永远不出声**
（证据表 16-20 行：`chat_blocks` 只让前端建气泡，全程没有 TTS hook）。v2.12 的验收要求
台词要**出声**，而插件侧没有"直接朗读固定文本"的入口（结论摘要 1、2：`direct_reply`
只有宿主 `agent_server` 能置，bridge 固定构造事件时不带这个字段）。两条约束撞在一起，
只剩一个可行组合：

| 要什么 | 只能怎么做 | 代价 / 对策 |
|---|---|---|
| 出声 | `ai_behavior="respond"`（`blind` / `read` 都不建 turn） | 会走 LLM → 可能被改写 → **对策**：把 LLM 的活退化成复述（下面的 metadata） |
| 不被改写 | 没有"绕过 LLM 又发声"的通路 | 退而求其次：推荐句 + 字数上限 + 约束文本一起进 metadata，**实机待验** |
| 不重复显示 | `respond` 已含"说出来"，`visibility` 留 `[]` | 叠 `["chat"]` 会再渲一条 system 气泡 = 听一遍、屏幕再看一遍多余的块 |

所以现在三条路的落点（`__init__.py::NekoWotPlugin._speak` → `__init__.py::NekoWotPlugin._push_voice` / `__init__.py::NekoWotPlugin._push_bubble`）：

| `output_mode` | `ai_behavior` | `visibility` | 出声 | "逐字"靠什么 |
|---|---|---|---|---|
| `verbatim`（默认） | `respond` | `[]` | 会 | metadata 里的复述契约 |
| `bubble` | `blind` | `["chat"]` | 不会 | 宿主根本不见 LLM（parts 只渲染成气泡） |
| `llm` | `respond` | `[]` | 会 | 不保证（语义就是自由发挥） |

`info_channel = "bubble"` 是叠加规则：`info` 档那一句**不看 `output_mode`**，一律走 `bubble` 的落点。

### metadata 每个键在干什么

三模式共用同一份 `_build_metadata`，`recommend` 开关决定带不带复述契约块
（`llm` 故意不带 —— 否则等于把 verbatim 的约束偷偷塞进 llm 模式）。

| 键 | 出现于 | 作用 | 缺了会怎样 |
|---|---|---|---|
| `plugin` | 全模式 | 值为 `neko_wot`，供日志/宿主侧归因 | 排查时分不清是谁推的 |
| `event_id` | 全模式 | 逐句带真事件 id；拿不到 `last_cue` 时是**空串**（"不知道是哪条事件"比瞎填一个 id 安全） | 无法按事件统计 |
| `level` | 全模式 | `critical` / `warning` / `info` | 通道侧排障时没有档位可看 |
| `priority` | 全模式 | `LEVEL_PRIORITY[档]` → 90 / 50 / 10；`interrupt_enabled = false` 时 critical 降到 50 | 三条路各排各的队，谁先出口没定义 |
| `coalesce_key` | 全模式 | 战况统一 `neko_wot:battle_event`：同 key 的**新推送顶替还没说出口的旧句**；`GAP_BYPASS` 锚点（`you_died` / `battle_end`）各用 `neko_wot:battle_anchor:<event_id>`（v2.14，理由见下） | 会攒一串过时战报一起念；**全部**共用一个 key 时，还没出口的"阵亡"会被后来的结算整条顶掉（v2.14 修的就是这个） |
| `replace_pending` | 全模式 | 显式声明"同 key 顶替"（真值恒 `True`） | 取决于宿主默认值，等于赌 |
| `interrupt_pending` | 全模式 | 只在 `critical` 且 `interrupt_enabled = true` 时为 `True` | **宿主侧当前没有消费点**，见下 |
| `plugin_recommended_reply` | verbatim / bubble | 台词**原文**：宿主该说的就是这一句 | LLM 只能自己编 |
| `max_reply_chars` / `reply_max_chars` | verbatim / bubble | 同一个数 **24**（`REPLY_MAX_CHARS`）；两个键名照抄战雷的形状，宿主认哪个都行 | 复述可能被拉成一段 |
| `reply_contract` / `battle_reply_contract` / `live_reply_contract` | verbatim / bubble | 约束文本"照这句说，别扩写…不超过 24 字"（三个键同一份内容，理由同上） | 只有数字没有意图，模型容易把上限当参考 |

两个必须写清楚的点：

1. **`interrupt_pending` 是兼容位**：本插件照战雷的形状带上它，但宿主侧**没有消费点**
   （证据表里 bridge 构造 `proactive_message` 的字段清单就没有它）。真正让"急事顶掉旧句"
   生效的是 `coalesce_key`（同 key 顶替）+ `priority`（数值排序）。别把逻辑挂在
   `interrupt_pending` 上 —— 它现在的作用只是"宿主将来接的时候两边字段对得上"。
2. **"关掉打断"只有一条实现**：通道层把 `priority` 从 90 降到 50（`_resolve_priority`），
   `interrupt_pending` 随之变 `False`，但**别指望后者生效**；仲裁层那边同时把 critical
   挪进延迟队列（`arbiter.observe()`，不再无视 `min_gap_s`）。

## 待实机验证清单（按 v2.12 三通道语义重写）

静态读码只能证明"哪条路会进 TTS 队列、哪条路不会"；下面这些必须真机点一次。

**`verbatim`（`respond` + 复述契约）**

1. 宿主复述出来的句子与 `plugin_recommended_reply` 是否**逐字一致**；不一致时是"少了口语
   尾缀"还是"整句重写"（这决定契约文本够不够硬）。
2. 复述有没有**超 24 字**（`max_reply_chars` 宿主到底认不认）。
3. 从 `push_message` 到出声的端到端延迟（战况类台词晚两秒就没意义了）。
4. `visibility=[]` 下这句话会不会**只出声、屏幕上没有气泡** —— 这是预期行为，确认它不会
   让玩家觉得"AI 在自言自语"。
5. 连续推送时 `coalesce_key` 是否真的顶掉了还没说出口的旧句（而不是排队念一串）。

**`bubble`（`blind` + `["chat"]`）**

6. 语音模式下 system 气泡是否**完全无声**（听一次，确认没有半句被念）。
7. 没有活动会话时（模型没起）这条气泡还能不能渲染 —— `app-websocket.js:3325` 的注释说
   有专门处理，需实测确认。
8. 连续多条气泡的顺序与去重（`request_id` 为空的连续推送）。

**`info_channel = "bubble"`**

9. 只有 `info` 档变成气泡、`critical` / `warning` 仍出声；同一局里混着两种形态是否违和。

**不用验的（这次已经不需要）**

10. `["chat","hud"]` 双开：本插件只发 `["chat"]`，HUD 只在 `"hud" in visibility` 时发，没选就不用验。
11. `direct_reply` 是否发声：插件拿不到这个字段；除非宿主将来开放，否则与本插件无关。

## 一句话结论

**N.E.K.O 没有"插件直接朗读固定文本"的 API。** 于是三条路各管一件事：`verbatim`（默认）用
`respond` + 复述契约 metadata 让 LLM **只复述**那句审过的台词从而出声（逐字靠契约、**实机待验**）；
`bubble` 用 `blind` + `visibility=["chat"]` 把原文变成 system 气泡（0 token、不进上下文、不发声）；
`llm` 放开让模型自由发挥。真正让"急事顶掉旧句"生效的是 `coalesce_key` + `priority`，
`interrupt_pending` 只是宿主兼容位、当前无消费点。
