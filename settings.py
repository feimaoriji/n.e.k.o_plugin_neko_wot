"""``[neko_wot]`` 配置段的默认值、容错与裁剪。

配置是用户手写的 TOML，什么脏值都可能出现：字符串、负数、NaN、整个段不存在。
这里的规矩是"永不抛异常"——读不懂就用默认值，越界就裁剪到边界内。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

SECTION = "neko_wot"

# ---- 阶段 1：游戏目录（面板「mod 状态」卡用的唯一一个新配置键）----
#
# 为什么要有它：插件能自动找到游戏目录（注册表 / 常见路径），但玩家的安装位置
# 千奇百怪（移动硬盘、绿色版、国服/外服两个客户端），自动找不到时面板必须能把
# 玩家**亲手确认过**的目录记下来 —— 否则每次打开面板都只能说"没找到游戏"。
#
# 默认空串 = **不指定，走自动发现**。脏值（非字符串 / 空白）一律当空串处理
# （配置层一贯口径：读不懂就当没配，绝不抛异常、也绝不猜某个盘符）。
# ⚠️ 这个键**不在面板可写白名单**（``panel.PANEL_KEYS``）里：它是自由文本路径，
# 不适合走那套滑块/开关/枚举的 schema，改由专门的 ``set_game_dir`` 动作写入。
DEFAULT_WOT_GAME_DIR = ""

# 输出模式（v2.9 起；v2.12 起三模式）：决定"这句审过的台词怎么送出去"。
#
# * ``verbatim``（默认）—— **原文被复述出来**：``ai_behavior="respond"`` + ``visibility=[]``，
#   靠 metadata 里的推荐句（``plugin_recommended_reply``）+ 字数上限（``max_reply_chars``）
#   + 约束文本（``reply_contract``）把 LLM 的活退化成"照这句说"。**会出声**。
#   v2.9 曾用 ``blind`` + ``["chat"]`` 直接显示原文，代价是永远不出声；插件侧没有
#   "直接朗读固定文本"的入口，要出声就只能走 ``respond`` —— 通道结论与改动理由见
#   ``docs/OUTPUT_CHANNEL.md``「v2.12 结论更新」一节。
# * ``bubble``（v2.12）—— **只弹气泡、不发声**：``blind`` + ``visibility=["chat"]``，
#   0 token、不进模型上下文、不被 LLM 改写（不建 callback、不起 turn、不碰 TTS）。
#   给"看着就行、别在我耳边说话"的场景用。
# * ``llm`` —— 现状：``ai_behavior="respond"``，交给宿主 LLM 润色后再回复（不带复述契约）。
#
# 写错/留空/不是字符串 → 一律回落到 ``verbatim``（不抛异常），并在 startup 打一条 WARNING。
# 测试期默认 ``verbatim``：要验的是"台词表本身好不好"，任何 LLM 改写都会把
# 台词问题（措辞、长度、禁用词）跟润色效果混在一起，测不出结论。
DEFAULT_OUTPUT_MODE = "verbatim"
OUTPUT_MODE_VERBATIM = "verbatim"
OUTPUT_MODE_BUBBLE = "bubble"
OUTPUT_MODE_LLM = "llm"
# 顺序即文档顺序（README 配置表 / 输出模式一节按这个次序排）。
OUTPUT_MODES = (OUTPUT_MODE_VERBATIM, OUTPUT_MODE_BUBBLE, OUTPUT_MODE_LLM)

# 信息类播报（v2.12）走哪条通道：``voice`` = 出声（走 TTS），``bubble`` = 只弹气泡。
#
# 默认 ``voice`` 是"保持既有体验"的选择：v2.11 及以前只有出声一条路，玩家升级
# 不该突然变成哑巴。想清静的人显式写 ``info_channel = "bubble"``。
DEFAULT_INFO_CHANNEL = "voice"
INFO_CHANNEL_VOICE = "voice"
INFO_CHANNEL_BUBBLE = "bubble"
INFO_CHANNELS = (INFO_CHANNEL_VOICE, INFO_CHANNEL_BUBBLE)

# ---- v2.58：打断策略三档（面板「插话与急停」；仲裁层唯一看 ``interrupt_mode``）----
#
# * ``off``      = 完全等于 v2.12 的 ``interrupt_enabled=False``（critical 也排队）；
# * ``critical`` = 完全等于 v2.12 的 ``interrupt_enabled=True``（critical 无视 min_gap）；
# * ``all``      = critical 同上，**且 warning 档也能无视 min_gap_s 直接插话**（不推荐）。
#
# 老键 ``interrupt_enabled`` 继续可读，解析顺序：
# ``interrupt_mode`` 显式且合法 > ``interrupt_enabled``（True→critical / False→off）> 默认 critical。
# 读不懂的值**不报错**（配置层一贯口径：写错不该让插件起不来），按下一级兜底。
INTERRUPT_MODES = ("off", "critical", "all")
DEFAULT_INTERRUPT_MODE = "critical"

# 队伍事件（队友击杀 / 队友阵亡）默认**不出声**（v1.30 / 规格 US-004）。
#
# 作者 2026-11-01 原话：「没必要，击杀播报只聚焦用户本人」—— 那一局 15 次队友击杀
# 全播了。所以这两个派生 id 默认零播报，想听的人显式打开。
#
# 打开后只按 ``info`` 档说（不占 warning/critical，也不抢那两档的话），仍受同类
# 冷却与 ``min_gap_s`` 管。脏值一律回退 ``False``（"没说清"要按"静音"处理：这条
# 配置的存在意义就是少说话，读不懂时不该反而更吵）。
DEFAULT_TEAM_EVENTS_ENABLED = False

# 决策日志（v2.15 / P0）：仲裁器每帧的候选 / 选中 / 丢弃原因 / 说出口 / 队列动作
# 要不要打进插件日志。**默认 true**：2026-11-01 那晚两个实机缺陷全靠耳朵排查，
# 因为"成功推送"原来一个字都不打 —— 观测盲区比日志噪音贵得多。
# 关掉只影响这些 INFO 行，不影响播报行为；脏值一律回退 true（这条开关的存在意义
# 是排障，读不懂时应当保留日志，而不是悄悄变哑）。
DEFAULT_DEBUG_LOG = True

# ---- v2.18 / P1「陪伴四件套」的五把旋钮 ----
#
# 路线图 `docs/COMPANION_ROADMAP.md` #3 的 C1/C2/C3/C4/C8。五条都是"说得更像人"，
# 不新增任何"播什么"的敌方情报；默认值一律取**更安静/更克制**的那一档：
#
# * ``history_enabled``（C2 战绩账本）：False = **不写不读、一个字节都不落盘**。
#   关掉时 C1 的"历史均伤"档与 C3 的连败关怀一并失效（它们的数据源就是账本）。
# * ``recap_enabled``（C1 复盘分档）：False = 回到 v2.17 那句默认结算文案。
# * ``idle_deep_s``（C4 静默二阶）：0 = 关。它是"一局最多一次"的不依赖战况的陪伴，
#   所以给 0~300 秒的边界（和 ``idle_fill_s`` 同量级），越界裁剪而不是报错。
# * ``speech_budget_per_battle``（C8 单局总量）：0 = 不限。超了**直接丢**（不排队）。
# * ``speech_burst_max``（C8 滑动窗）：窗口固定 :data:`SPEECH_BURST_WINDOW_S` 秒，
#   ``critical`` 不受它限制（但计入单局总量）。1~20；配置层**不允许**关掉窗闸
#   （要"完全放开"就把单局总量设 0 并自己接受话痨，而不是偷偷让窗闸失效）。
DEFAULT_HISTORY_ENABLED = True
DEFAULT_RECAP_ENABLED = True
DEFAULT_IDLE_DEEP_S = 60.0
# v2.50：开局冷静期 —— 本局开始后这么多秒内**禁止** ``idle_company``。默认 180 秒：
# 2026-11-21 19:45:40 实机，开局 60 秒刚出发就把蹲坑时该用的那句冷场破冰花掉了。
DEFAULT_IDLE_DEEP_HOLD_S = 180.0
DEFAULT_SPEECH_BUDGET_PER_BATTLE = 40
DEFAULT_SPEECH_BURST_MAX = 3

# ---- v2.19 / P2「C5 受击分档 / C6 劣势细分 / C7 开场人格化」的四把旋钮 ----
#
# * ``hit_reaction_enabled``（C5 受击反应分档）：默认 **开**。关掉 = 回到 v2.18 的
#   纯血量播报（heavy/critical 档、跳弹“没打穿”、连续挨打合并都不再出现）。
# * ``hit_reaction_level``（C5 档位）：默认 ``quiet``（**更安静的那一档**）。
#   ``quiet`` = 按路线图口径（≥25% 重档 / ≥50% critical）；``full`` = 阈值下移到
#   15% / 35%（更敏感）。两个档位共用同一套密度上限（15 秒 / 单局 8 句），
#   差别只在“多早开始升级口径”。
# * ``team_behind_tiers_enabled``（C6 劣势细分）：默认 **开**（现状 team_behind
#   本来就会说话，本单只是把它分成 mild/big/endgame 三档，不新增事件 id）。
#   关掉 = 回到 v2.18 那句“我们这边落后了，稳住。”。
# * ``battle_start_persona_enabled``（C7 开场人格化）：默认 **开**。开 = 有可信账本时
#   把开场那句换成“今天第 N 局 / 本车均伤”的选句；账本缺失/损坏/为空/关掉账本 →
#   退回 v2.18 的通用开场句（**绝不猜数字**）。
DEFAULT_HIT_REACTION_ENABLED = True
DEFAULT_HIT_REACTION_LEVEL = "quiet"
HIT_REACTION_QUIET = "quiet"
HIT_REACTION_FULL = "full"
HIT_REACTION_LEVELS = (HIT_REACTION_QUIET, HIT_REACTION_FULL)
DEFAULT_TEAM_BEHIND_TIERS_ENABLED = True
DEFAULT_BATTLE_START_PERSONA_ENABLED = True

# ---- v2.75：暂时关掉开场「均伤」两档（账本数据未稳）----
#
# * ``battle_start_average_enabled``：默认 **关**。关 = ``battle_start`` **只跳过**
#   ``vehicle_average``（"这台车均伤 N，今天第 K 局。"）/ ``vehicle_battles``
#   （"这台车 N 局，今天第 K 局。"）两档，直接落到后面的档（``day_vehicle_first`` /
#   ``day_vehicle`` / ``day`` / mech / ``with_vehicle`` / ``default``）。
#   ⛔ **"今天第 N 局"这条线一个字都不许跟着哑** —— 那是账本里唯一稳的数据。
# * 为什么默认关（2026-11-29 开发派单，真机账本 156 局实测）：11-08~11-22 的
#   ``dmg`` 全是 ``null``（0/N），11-23 起才零星有值（11-28: 12/47、11-29: 2/5）——
#   样本极少，而且**口径与营地不同**（我们只算伤害，营地是标伤），念出来就是误导。
#   根因是历史遗留：``battle_end.dmg`` 在 `.dat` 解析修复前恒 None，账本没值。
#   数据回稳后把开关写成 ``true`` 即可恢复（代码不删、账本读写不动）。
# * 脏值回落 **False**（和 ``team_events_enabled`` 同一条口径）：这条开关的存在意义
#   就是"数据不准就先别说"，读不懂时落到"不说"那一侧才安全。
DEFAULT_BATTLE_START_AVERAGE_ENABLED = False

# ---- v2.20 / P3「断带双层播报 + 机制话术分档」的三把旋钮 ----
#
# * ``track_break_enabled``（断带/断轮双层播报）：默认 **开**。只消费协议已有的
#   ``you_hit.crits_devices`` / ``crits_count`` / ``crits``；``crits_devices == []``、
#   ``crits_count != 1``、``blocked == true``、非行走机构一律不说“履带/轮子”。
#   关掉 = 回到 v2.19 的普通受击方向句（不新增任何断带话术）。
# * ``mech_opening_enabled``（机制开场自述）：默认 **开**。只在 ``me.mech`` 非空且能
#   认出 9 类固定 key 时把开场句换成机制自述；C7 人格化开场优先于它（两者都可用
#   时只出 C7）。``me.mech == []`` / 认不出来 → 通用开场句。
# * ``mech_switch_enabled``（机制切换分档）：默认 **开**。按 ``mode_switched.mech``
#   的五个已知值选句；``unknown`` / 缺键 → 退回 v2.19 那三句。20 秒冷却与
#   “只报人工切换”的既有闸门一个字都不动。
DEFAULT_TRACK_BREAK_ENABLED = True
DEFAULT_MECH_OPENING_ENABLED = True
DEFAULT_MECH_SWITCH_ENABLED = True
# 滑动窗长度（秒）。**故意不做成配置键**：多一个键就多一种"窗和上限对不上"的错配，
# 而 30 秒是"两句话之间的最小呼吸"这个产品口径的一部分。
SPEECH_BURST_WINDOW_S = 30.0

# ---- v2.22 / M1「受击方位」的两把旋钮 ----
#
# * ``hit_direction_enabled``：默认 **开**。开 = ``you_hit`` 按**相对车体**的方位说一句
#   （默认只分前/侧/后三档）；关 = 永远只说"挨了一下"，一个方位词都不带。
#   关掉时连 ``hull_yaw`` 都不看 —— "不想听方位"和"读不到方位"走同一条退路。
# * ``hit_direction_lr_enabled``：默认 **开**。开 = 八格（右前/右/右后/左前/左/左后）。
#   2026-11-08 已标定（正 rel = 右，单边标定）：客户端 ``_vec3fFromYawPitch``
#   （cameras.py:535-542）给出 ``forward(yaw)=(sin,cos)``，``ArcadeCamera._readConfigs``
#   （ArcadeCamera.py:1336-1341）把 A/D/W/S 映射成局部 ``(-1,0,0)/(1,0,0)/(0,0,1)/(0,0,-1)``
#   ⇒ **+X = 右、+Z = 前** ⇒ ``rel_deg > 0`` = 右。真实样本回归见
#   ``tests/test_hit_direction_sign_v226.py``。
#   **要关就显式设 false**（回到只分前/侧/后三档，一个左右词都不说）；
#   写错/留空时仍回落到默认开（配置写错不该顺手把已标定的功能关掉）。
DEFAULT_HIT_DIRECTION_ENABLED = True
DEFAULT_HIT_DIRECTION_LR_ENABLED = True

# ---- v2.23 / M3「前线 / 整局倒计时」的一把旋钮 ----
#
# * ``countdown_enabled``：默认 **开**。开 = 两个时间源都按各自的档位说话：
#   ① ``arena.time_left`` 存在（常规 15 分钟局）→ 沿用 v2.22 的 ``time_low``
#      （≤60 秒一局一句，**不新增 120/30 档**）；
#   ② ``time_left`` 缺位（前线局那个键整局都没有）→ 用 mod v1.40 的推导值
#      ``arena.t_left``，120 / 60 / 30 三档各一局一次，最多 3 句。
#   关掉 = **两个源都不说倒计时**（``time_low`` 也一起闭嘴），不是"只关前线那一档"。
#   脏值回落 True：这条开关的意义是"不想听倒计时"，写错一个字母不该顺手把功能关掉。
DEFAULT_COUNTDOWN_ENABLED = True

# ---- v2.25 / M4「装填细分（自动装填机 / 弹鼓）」的一把旋钮 ----
#
# * ``m4_reload_detail``：默认 **开**。开 = 只有 ``me.gun`` 存在、且
#   （``autoreloader is True`` 或 ``clip_size >= 2``）时，才按七个边沿说一句话：
#   鼓里只剩最后一发 / 弹鼓打空 / 鼓补满 / 换弹种 / 补弹中又开炮（三型）。普通单发车一声不出。
#   关掉 = **整块不报**（一个候选都不生成，不是"生成了再丢"）。
# * 老版本 mod 没有 ``me.gun`` → 无论开关如何都整块静默；首次缺字段只打一行 INFO。
# * 脏值回落 True：这条开关的用意是"不想听弹鼓碎碎念"，写错一个字母不该顺手把
#   功能关掉（和 ``countdown_enabled`` 同一条理由）。
# * v2.28 起「开火打断装填」已接上（读 mod v1.49 的 ``me.gun.drum`` / ``boost_ready``）：
#   新增三个 ``interrupt_*`` 档位，与上面四档**共用**同一张额度表（单局 6 句 / 同档 10 秒），
#   所以**不新开配置键** —— 总闸是代码常量 ``arbiter.RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED``。
DEFAULT_M4_RELOAD_DETAIL = True

# ---- v2.28：播报时效（``metadata.expires_in_s``）+ 死后静默窗口 ----
#
# 由来（宿主日志已逐条验证，别再重新调研）：宿主把每句 ``push_message(ai_behavior="respond")``
# 当成一次完整 LLM turn，实测 submit → tts_done ≈ 7~10 秒；而插件 ``min_gap_s`` 默认才 2 秒
# → 队列越积越长，2026-11-08 14:19 那局 14:19:07 提交的"还有四百十血"到 14:19:29 才念出来，
# 中间 14:19:11 已经念过"我被击毁了"。宿主 ``ProactiveDeliveryManager`` 默认回收时效 90 秒，
# 所以 20 秒前的旧句子照样会被念 = "播报过时"。
#
# 主手段是**每句带 ``expires_in_s``**（宿主 ``proactive_bridge`` 转给
# ``character_runtime._resolve_callback_expiry``，过期的直接 ``_drop_stale`` 丢掉，不念）。
# 值按"这句话还能成立多久"给，**不是**按"多久送到"给：
#
# * ``critical``（阵亡/着火/残血/结算）—— 局面已经变了，晚十几秒说还算数，但不能更久；
# * ``warning``（战况：击毁/掉血/受击/机制）—— 一次交火窗口的量级；
# * ``info``（装填完成/火灭/开场这类回执）—— 晚几秒就纯属噪音；
# * ``battle_end``（结算复盘是长句，TTS 要念很久）—— 放宽到一分钟，否则最容易在
#   最该听的那一句上"过期被丢"；
# * ``battle_start``（开场白）—— 20 秒内进局还说得出，再晚就不像开场了。
#
# 非法值（``<= 0`` / NaN / Inf / 非数字）**回落默认**（"没有时效"等于回到 v2.27 的老毛病，
# 不能让一个手滑的 0 把这道闸整个关掉）。这里**不设上限**：想放宽的人自己承担"说到过时话"，
# 宿主的 90 秒兜底仍然在。
DEFAULT_SPEECH_TTL_CRITICAL = 14.0
DEFAULT_SPEECH_TTL_WARNING = 8.0
DEFAULT_SPEECH_TTL_INFO = 6.0
DEFAULT_SPEECH_TTL_BATTLE_END = 60.0
DEFAULT_SPEECH_TTL_BATTLE_START = 20.0
# 死后静默窗口（秒）：``you_died`` 说出口之后这么久之内不再提交任何一句（结算除外）。
# 为什么不是 0：阵亡那一句本身就够玩家消化三秒了，紧接着的"还有八百血/挨了一下"只会
# 在队列里排到 10 秒后，说的全是过时话 —— 这段时间的候选**直接丢**比排队更诚实。
# 0 = 关（回到 v2.27 的行为）；上限 60 秒（再长就不是"缓一下"而是整局闭嘴了）。
DEFAULT_DEATH_QUIET_S = 6.0
DEATH_QUIET_BOUNDS = (0.0, 60.0)

# ---- v2.34/v2.35：弹夹/连发「整梭累计」的三个实测初值 ----
# 三个值都是**实测初值**，后续要用大量弹夹车实战数据校准（不是拍脑袋的最终值）：
#   * clip_burst_margin_s —— 最后一发之后的收口余量（实测相邻发间隔 0.02~0.4s）；
#   * clip_burst_max_s   —— 窗口总跨度的**软上限**（默认 10 秒；v2.34 的 3 秒硬上限
#     在 v2.35 已改成软上限：超了就强制出口并开新窗口，后面的发不丢）；
#   * assist_quiet_s     —— 协助播报静默（平铺 3 秒，不按等级/伤害分档）。
# 0 = 关闭对应效果：margin=0 没有余量；max=0 会让窗口在起点立即收口（等于关掉
# 累计），assist_quiet=0 回落到原表的 15 秒同类冷却。
DEFAULT_CLIP_BURST_MARGIN_S = 0.6
DEFAULT_CLIP_BURST_MAX_S = 10.0
DEFAULT_ASSIST_QUIET_S = 3.0
CLIP_BURST_MARGIN_BOUNDS = (0.0, 5.0)
CLIP_BURST_MAX_BOUNDS = (0.0, 60.0)
ASSIST_QUIET_BOUNDS = (0.0, 60.0)

# ---- v2.44：整梭窗口上限「按弹夹容量放宽」的三个配置量 ----
# 开梭时算本梭上限（纯函数 ``arbiter/config_speech.py:clip_cap_eff``）::
#
#     cap_eff = min(clip_cap_hard, max(clip_cap_base, 短装填 × 弹夹容量 × clip_cap_k))
#
#   * clip_cap_k    —— 松量系数：LTC II（2.0s × 10 发）→ 2.0×10×1.15 = 23.0s，
#     足够装下打满一梭的 ~18s 跨度（+ 相邻发 0.02~0.4s 抖动）；
#   * clip_cap_hard —— 谁的窗口都不许超过 30s（防长装填弹鼓车把一梭闷太久）；
#   * clip_cap_base —— 谁的窗口都不许窄于 10s（= v2.43 之前的绝对软上限，慢车不倒退）。
# 车辆参数取不到（容量 / 短装填缺失或 <= 0）时同样按 base 兜底：**绝不放宽**。
# 0 有明确语义（沿用 ``clip_burst_max_s=0`` 的历史口径）：hard=0 等于关掉累计。
DEFAULT_CLIP_CAP_K = 1.15
DEFAULT_CLIP_CAP_HARD = 30.0
DEFAULT_CLIP_CAP_BASE = 10.0
CLIP_CAP_K_BOUNDS = (0.0, 10.0)
CLIP_CAP_HARD_BOUNDS = (0.0, 120.0)
CLIP_CAP_BASE_BOUNDS = (0.0, 120.0)

# ---- v2.37：「中」要不要进整梭播报（作者 2026-11-10 要求可退）----
# 作者原话：「如果后面实战发现'中'太吵了可能还是X穿X这样最好」——所以它必须是**配置键**，
# 实战觉得吵就写 ``shot_hit_in_report = false`` 退回「X穿X」，不用改代码。
#
# * True（默认）—— 维持三层口径：**有未穿、也有穿**（``hit - pen > 0 且 pen > 0``）
#   → 「五发四中一穿，620。」（v2.45 起「中」= 命中总数，含穿透）；
# * False —— 播报里忽略"中"，走「五发一穿，620。」，并留一行
#   ``drop you_shot reason=hit_in_report_off``（只写日志、不播报）。
#
# ⛔ 只影响"未穿 + 穿同时存在"那一档：``clip_hit_no_pen``（零穿）与空梭分级
# （``clip_empty_1/2``）的口径不动 —— 那两句本来就只有"中/飞"，藏掉"中"会变成假话。
# 读不懂时回落**默认档（True）**：这条开关的用意是"实战觉得吵再关"，写错一个字母
# 不该把 v2.36 刚定稿的三层口径悄悄改成另一种。
DEFAULT_SHOT_HIT_IN_REPORT = True

# ---- v2.76：回放（录像）期间完全静音 ----
#
# 背景（2026-11-29 开发派单，作者："战雷插件是写死回放不播报"）：``state.json`` 顶层
# 有 ``replay``（mod ``payload["replay"] = self._replay_flag()``，真机实测 ``replay: true``），
# 插件原来只做到"部分静音"：多数事件靠"回放三键 null"被挡，但 ``battle_end``（结果）仍会播
# （见 ``tests/test_result_shapes_v125.py::test_replay_shaped_result_still_speaks``）。
#
# * ``replay_silent=True``（默认）且**该帧** ``replay is True`` → **一个 cue 都不产生**
#   （``battle_start`` / ``you_*`` / ``team_*`` / ``battle_end`` 全部），也**不写战绩账本**
#   （``neko_battles.jsonl`` 不追加，避免回放污染"均伤"等统计）；去重 / 派生基线 / 换局
#   这些内部状态照常推进，每次**进**回放只打一行日志。
# * ``replay_silent=False`` → **完全回到 v2.75 的行为**（回放里的 ``battle_end`` 结果仍可播）。
# * 脏值回落 **True**（和 ``team_events_enabled`` 同一条口径）：这条开关的存在意义就是
#   "回放别吵"，读不懂时落到"静音"那一侧才安全；想听回放的人显式写 ``false`` 即可。
DEFAULT_REPLAY_SILENT = True

# v2.80 追加：允许自动扫描游戏目录（默认开）。
#
# 关掉 = 只查配置 / 启动器 ``preferences.xml`` / 注册表（含卸载信息），
# 完全跳过固定盘扫描段 —— 手里有移动硬盘 / 大盘 / 慢盘，或者不想让面板多等一会儿时用。
# 脏值回落 **True**：这个开关的默认就是"开"，读不懂时保持原行为更安全；
# 要关的人显式写 ``false``。
DEFAULT_AUTO_SCAN = True

# ---- 阶段 2：mod 一键安装（0.1.1）----
# 打开面板时是否**自动查一次**最新版（只查不装）。
#
# 默认 **True**（2026-12-06 已拍板）：面板打开就是"有没有新版"的入口，要手动点一次才知道
# 有没有更新的话，大多数人根本不会点。它只读发布源的版本索引：
# GitHub 一步（``releases/latest/download/latest.json`` 稳定别名，302 到资产）、
# Gitee 两步（OpenAPI 取 ``tag_name`` → 该 tag 的 ``latest.json``），每个响应 ≤256 KB；
# 不下载发布包、不写游戏目录、不装任何东西。
# 脏值回落 **True**：这条开关的语义是"帮我看一眼有没有新版"，读不懂时按默认值来；
# 不想让它联网的人显式写 ``false``。
DEFAULT_MOD_AUTO_CHECK = True

# mod 发布源渠道：``auto``（先 Gitee 再 GitHub）/ ``gitee`` / ``github``。
# 默认 ``auto``：两个源的内容由发布者保证一致，谁先通就用谁 —— 只写一个源等于把一半
# 玩家的安装按钮绑在"那个源今天能不能打开"上。
DEFAULT_MOD_CHANNEL = "auto"
#: ``mod_channel`` 的合法值（顺序即"自动检查"的尝试顺序）。
MOD_CHANNELS: tuple[str, ...] = ("auto", "gitee", "github")

DEFAULTS: dict[str, Any] = {
    "dry_run": True,
    "state_path": "",
    # 阶段 1：游戏目录（空串 = 自动发现；见上面 DEFAULT_WOT_GAME_DIR 的注释）。
    "wot_game_dir": DEFAULT_WOT_GAME_DIR,
    # v2.80 追加：自动扫描开关（False = 跳过盘符扫描段）。
    "auto_scan": DEFAULT_AUTO_SCAN,
    # 阶段 2：打开面板自动检查更新（只查不装）+ 发布源渠道。
    "mod_auto_check": DEFAULT_MOD_AUTO_CHECK,
    "mod_channel": DEFAULT_MOD_CHANNEL,
    "poll_interval_s": 0.25,
    "stale_seconds": 5.0,
    "min_gap_s": 2.0,
    "output_mode": DEFAULT_OUTPUT_MODE,
    # v2.58：新键在旧键**前面**（显式 mode 优先）；旧键保留只为兼容老配置。
    "interrupt_mode": DEFAULT_INTERRUPT_MODE,
    "interrupt_enabled": True,
    "idle_fill_s": 10.0,
    "info_channel": DEFAULT_INFO_CHANNEL,
    "team_events_enabled": DEFAULT_TEAM_EVENTS_ENABLED,
    "debug_log": DEFAULT_DEBUG_LOG,
    "history_enabled": DEFAULT_HISTORY_ENABLED,
    "recap_enabled": DEFAULT_RECAP_ENABLED,
    "idle_deep_s": DEFAULT_IDLE_DEEP_S,
    # v2.50：开局冷静期（只影响 idle_company，别的 info 档播报一概不看它）。
    "idle_deep_hold_s": DEFAULT_IDLE_DEEP_HOLD_S,
    "speech_budget_per_battle": DEFAULT_SPEECH_BUDGET_PER_BATTLE,
    "speech_burst_max": DEFAULT_SPEECH_BURST_MAX,
    # ---- v2.19 / P2 ----
    "hit_reaction_enabled": DEFAULT_HIT_REACTION_ENABLED,
    "hit_reaction_level": DEFAULT_HIT_REACTION_LEVEL,
    "team_behind_tiers_enabled": DEFAULT_TEAM_BEHIND_TIERS_ENABLED,
    "battle_start_persona_enabled": DEFAULT_BATTLE_START_PERSONA_ENABLED,
    # v2.75：开场「均伤 / 本车局数」两档的总闸（默认关，见上面的常量注释）。
    "battle_start_average_enabled": DEFAULT_BATTLE_START_AVERAGE_ENABLED,
    # ---- v2.20 / P3 ----
    "track_break_enabled": DEFAULT_TRACK_BREAK_ENABLED,
    "mech_opening_enabled": DEFAULT_MECH_OPENING_ENABLED,
    "mech_switch_enabled": DEFAULT_MECH_SWITCH_ENABLED,
    # ---- v2.22 / M1 ----
    "hit_direction_enabled": DEFAULT_HIT_DIRECTION_ENABLED,
    "hit_direction_lr_enabled": DEFAULT_HIT_DIRECTION_LR_ENABLED,
    # ---- v2.23 / M3 ----
    "countdown_enabled": DEFAULT_COUNTDOWN_ENABLED,
    # ---- v2.25 / M4 ----
    "m4_reload_detail": DEFAULT_M4_RELOAD_DETAIL,
    # ---- v2.28：播报时效 + 死后静默 ----
    "speech_ttl_critical": DEFAULT_SPEECH_TTL_CRITICAL,
    "speech_ttl_warning": DEFAULT_SPEECH_TTL_WARNING,
    "speech_ttl_info": DEFAULT_SPEECH_TTL_INFO,
    "speech_ttl_battle_end": DEFAULT_SPEECH_TTL_BATTLE_END,
    "speech_ttl_battle_start": DEFAULT_SPEECH_TTL_BATTLE_START,
    "death_quiet_s": DEFAULT_DEATH_QUIET_S,
    # ---- v2.34：一梭累计窗口 + 协助静默（三个实测初值）----
    "clip_burst_margin_s": DEFAULT_CLIP_BURST_MARGIN_S,
    "clip_burst_max_s": DEFAULT_CLIP_BURST_MAX_S,
    # v2.44：整梭窗口上限按弹夹容量放宽的三个量（见上面的常量注释）。
    "clip_cap_k": DEFAULT_CLIP_CAP_K,
    "clip_cap_hard": DEFAULT_CLIP_CAP_HARD,
    "clip_cap_base": DEFAULT_CLIP_CAP_BASE,
    "assist_quiet_s": DEFAULT_ASSIST_QUIET_S,
    # ---- v2.37：整梭播报里要不要带「中」（false = 退回 X 穿 X）----
    "shot_hit_in_report": DEFAULT_SHOT_HIT_IN_REPORT,
    # ---- v2.76：回放（录像）期间完全不播报、也不写战报账本 ----
    "replay_silent": DEFAULT_REPLAY_SILENT,
}

# 一轮 tick 预算 1s，所以 tick 内的采样间隔不能超过它，也不能小到空转。
POLL_INTERVAL_BOUNDS = (0.05, 1.0)
STALE_BOUNDS = (0.5, 300.0)
MIN_GAP_BOUNDS = (0.0, 300.0)
# 空闲填空的间隔（v2.12）：0 = 不填（等于关掉这个功能），上限 5 分钟 —— 再长就不是
# "填空"而是"玩家已经忘了你在陪他"。和 ``MIN_GAP_BOUNDS`` 同量级，越界裁剪而不是报错。
IDLE_FILL_BOUNDS = (0.0, 300.0)
# 二阶静默（v2.18 / C4）：和 ``IDLE_FILL_BOUNDS`` 同一把尺子 —— 再长就不是"填空"
# 而是"玩家已经忘了你在陪他"。0 = 关。
IDLE_DEEP_BOUNDS = (0.0, 300.0)
# 开局冷静期（v2.50）：本局开始后多少秒内禁止 ``idle_company``。0 = 关；上限 600 秒
# （10 分钟）—— 再长就整局都听不到那句陪伴了。和 ``idle_deep_s`` 同一把尺子：
# 有限越界**裁剪**到边界，非数字 / NaN / Inf 才回落默认值。
IDLE_DEEP_HOLD_BOUNDS = (0.0, 600.0)
# 单局话术总量（v2.18 / C8）：0 = 不限；上限 500 是"防呆"而不是"推荐值"
# （正常一局 15~30 句，40 已经是很宽的口径）。
SPEECH_BUDGET_BOUNDS = (0, 500)
# 滑动窗内上限（v2.18 / C8）：1~20。**最小值是 1，不是 0** —— 关掉窗闸的唯一办法
# 是把单局总量设 0（"我就要它一直说"是产品决策，不该藏在窗闸的 0 值里）。
SPEECH_BURST_BOUNDS = (1, 20)


@dataclass(frozen=True)
class Settings:
    dry_run: bool = DEFAULTS["dry_run"]
    state_path: str = DEFAULTS["state_path"]
    # 阶段 1：游戏根目录（空串 = 自动找；面板「填入游戏目录」写的就是它）。
    wot_game_dir: str = DEFAULTS["wot_game_dir"]
    # v2.80 追加：自动扫描开关（False = 跳过固定盘扫描段，只查配置/启动器/注册表）。
    auto_scan: bool = DEFAULTS["auto_scan"]
    # ---- 阶段 2：mod 一键安装（0.1.1）----
    # 打开面板时自动查一次最新版（只查不装）；False = 一个请求都不发，面板只显示"已关闭"。
    mod_auto_check: bool = DEFAULTS["mod_auto_check"]
    # 发布源渠道：auto / gitee / github（脏值在 parse_settings 里回落 auto）。
    mod_channel: str = DEFAULTS["mod_channel"]
    poll_interval_s: float = DEFAULTS["poll_interval_s"]
    stale_seconds: float = DEFAULTS["stale_seconds"]
    min_gap_s: float = DEFAULTS["min_gap_s"]
    output_mode: str = DEFAULTS["output_mode"]
    # 派生标志，**不是配置键**（所以不进 ``DEFAULTS``，也不进 config.example.toml）：
    # ``output_mode`` 写过但没写对、已经静默回落到默认值时为 True。回落本身不吵，
    # "我明明写了 llm 它却不说话"这类问题只能靠启动日志里的这一句定位。
    output_mode_invalid: bool = False
    # v2.58：打断策略三档（仲裁层看的**唯一**真相）；``interrupt_enabled`` 是派生值
    # （``mode != "off"``），保留它只为老调用点/老用例继续可读。
    interrupt_mode: str = DEFAULTS["interrupt_mode"]
    interrupt_enabled: bool = DEFAULTS["interrupt_enabled"]
    idle_fill_s: float = DEFAULTS["idle_fill_s"]
    info_channel: str = DEFAULTS["info_channel"]
    # 队伍事件开关（v1.30 / US-004）：默认 False = 队友击杀/队友阵亡不出声。
    team_events_enabled: bool = DEFAULTS["team_events_enabled"]
    # 决策日志（v2.15 / P0）：默认 True = 仲裁器的候选/丢弃/说出口都写进插件日志。
    debug_log: bool = DEFAULTS["debug_log"]
    # ---- v2.18 / P1：陪伴四件套 ----
    # 战绩账本（C2）：默认 True；False = 不写不读（历史均伤档与连败关怀一并失效）。
    history_enabled: bool = DEFAULTS["history_enabled"]
    # 复盘分档（C1）：默认 True；False = 回到 v2.17 那句默认结算文案。
    recap_enabled: bool = DEFAULTS["recap_enabled"]
    # 静默二阶（C4）：默认 60 秒；0 = 关。
    idle_deep_s: float = DEFAULTS["idle_deep_s"]
    # 开局冷静期（v2.50）：默认 180 秒；0 = 关（开局就能说 idle_company）。
    idle_deep_hold_s: float = DEFAULTS["idle_deep_hold_s"]
    # 单局话术总量（C8）：默认 40；0 = 不限。
    speech_budget_per_battle: int = DEFAULTS["speech_budget_per_battle"]
    # 滑动窗上限（C8）：默认 3 句 / 30 秒；1~20。
    speech_burst_max: int = DEFAULTS["speech_burst_max"]
    # ---- v2.19 / P2：C5 / C6 / C7 ----
    # 受击反应分档（C5）：默认 True；False = 回到 v2.18 的纯血量播报。
    hit_reaction_enabled: bool = DEFAULTS["hit_reaction_enabled"]
    # 受击档位（C5）：默认 quiet；只认 quiet/full，脏值回落 quiet。
    hit_reaction_level: str = DEFAULTS["hit_reaction_level"]
    # 劣势细分（C6）：默认 True；False = 回到 v2.18 的单句“落后了”。
    team_behind_tiers_enabled: bool = DEFAULTS["team_behind_tiers_enabled"]
    # 开场人格化（C7）：默认 True；False = 永远用通用开场句。
    battle_start_persona_enabled: bool = DEFAULTS["battle_start_persona_enabled"]
    # v2.75：开场「均伤 / 本车局数」两档（默认 False；False = 跳过这两档，其它档不变）。
    battle_start_average_enabled: bool = DEFAULTS["battle_start_average_enabled"]
    # ---- v2.20 / P3：断带双层 + 机制分档 ----
    # 断带/断轮双层播报：默认 True；False = 只保留普通受击方向句。
    track_break_enabled: bool = DEFAULTS["track_break_enabled"]
    # 机制开场自述：默认 True；False = 永远用通用开场句（C7 仍可生效）。
    mech_opening_enabled: bool = DEFAULTS["mech_opening_enabled"]
    # 机制切换分档：默认 True；False = 回到“战斗模式开了/切回普通了”。
    mech_switch_enabled: bool = DEFAULTS["mech_switch_enabled"]
    # ---- v2.22 / M1：受击方位 ----
    # 方位话术：默认 True；False = 永远只说"挨了一下"（一个方位词都不带）。
    hit_direction_enabled: bool = DEFAULTS["hit_direction_enabled"]
    # 左右八格：默认 True（2026-11-08 已标定；要关就显式设 false）。
    hit_direction_lr_enabled: bool = DEFAULTS["hit_direction_lr_enabled"]
    # ---- v2.23 / M3：倒计时 ----
    # 时间播报总开关：默认 True；False = time_left 与 t_left **两个源都不说**（含 time_low）。
    countdown_enabled: bool = DEFAULTS["countdown_enabled"]
    # ---- v2.25 / M4：装填细分（弹鼓 / 自动装填机）----
    # 默认 True；False = 整块不报（连候选都不生成）。老 mod 无 me.gun 时同样整块静默。
    m4_reload_detail: bool = DEFAULTS["m4_reload_detail"]
    # ---- v2.28：播报时效（宿主 metadata.expires_in_s，过期即丢）----
    # 每条台词"还能成立多久"（秒）。全部 > 0：0 = 永远不过期 = 回到"播报过时"的老毛病。
    speech_ttl_critical: float = DEFAULTS["speech_ttl_critical"]
    speech_ttl_warning: float = DEFAULTS["speech_ttl_warning"]
    speech_ttl_info: float = DEFAULTS["speech_ttl_info"]
    speech_ttl_battle_end: float = DEFAULTS["speech_ttl_battle_end"]
    speech_ttl_battle_start: float = DEFAULTS["speech_ttl_battle_start"]
    # 死后静默窗口：默认 6 秒；0 = 关。
    death_quiet_s: float = DEFAULTS["death_quiet_s"]
    # ---- v2.34：一梭累计窗口 + 协助静默 ----
    # 窗口尾部余量 / 窗口总跨度软上限（秒）；assist_quiet_s=0 回落到原表 15 秒。
    clip_burst_margin_s: float = DEFAULTS["clip_burst_margin_s"]
    clip_burst_max_s: float = DEFAULTS["clip_burst_max_s"]
    # ---- v2.44：整梭窗口上限（按本车弹夹容量放宽）----
    # 「短装填 × 容量 × k」的松量 / 上限 / 下限（秒）；缺失车辆参数时按 base 兜底。
    clip_cap_k: float = DEFAULTS["clip_cap_k"]
    clip_cap_hard: float = DEFAULTS["clip_cap_hard"]
    clip_cap_base: float = DEFAULTS["clip_cap_base"]
    assist_quiet_s: float = DEFAULTS["assist_quiet_s"]
    # ---- v2.37：整梭播报里要不要带「中」----
    # 默认 True = 「五中三穿一」；False = 退回「五穿一」（只留日志 hit_in_report_off）。
    shot_hit_in_report: bool = DEFAULTS["shot_hit_in_report"]
    # ---- v2.76：回放静音 ----
    # 默认 True = 帧内 replay=True 时全程不播报、不写账本；False = 回到 v2.75 的行为。
    replay_silent: bool = DEFAULTS["replay_silent"]


def load_settings(config: object) -> Settings:
    """从 ``config.dump()`` 的整份配置里取 ``[neko_wot]`` 段。"""
    section = config.get(SECTION) if isinstance(config, Mapping) else None
    return parse_settings(section)


def parse_settings(section: object) -> Settings:
    raw: Mapping[str, Any] = section if isinstance(section, Mapping) else {}
    output_mode, output_mode_fell_back = _resolve_output_mode(raw.get("output_mode"))
    interrupt_mode = _resolve_interrupt_mode(raw)
    return Settings(
        dry_run=_as_bool(raw.get("dry_run"), DEFAULTS["dry_run"]),
        state_path=_as_path(raw.get("state_path")),
        # 阶段 1：脏值（非字符串 / 空白）当空串 —— 空串的含义是"走自动发现"，
        # 比"记下一个猜出来的盘符"安全得多（``mod_probe`` 找不到也不会抛异常）。
        wot_game_dir=_as_path(raw.get("wot_game_dir")),
        # v2.80 追加：读不懂时回落 True（默认就是开；关掉要显式写 false）。
        auto_scan=_as_bool(raw.get("auto_scan"), DEFAULTS["auto_scan"]),
        # 阶段 2：读不懂时回落 True（"帮我看一眼有没有新版"）；关掉要显式写 false。
        mod_auto_check=_as_bool(raw.get("mod_auto_check"), DEFAULTS["mod_auto_check"]),
        # 阶段 2：渠道只认 auto / gitee / github，脏值回落 auto（两个源都试）。
        mod_channel=_as_channel(raw.get("mod_channel")),
        poll_interval_s=_as_float(raw.get("poll_interval_s"), DEFAULTS["poll_interval_s"], POLL_INTERVAL_BOUNDS),
        stale_seconds=_as_float(raw.get("stale_seconds"), DEFAULTS["stale_seconds"], STALE_BOUNDS),
        min_gap_s=_as_float(raw.get("min_gap_s"), DEFAULTS["min_gap_s"], MIN_GAP_BOUNDS),
        output_mode=output_mode,
        # 键整个缺失**不算**回落：那是"没配"，不是"配错"。混为一谈的话默认配置每次
        # 启动都会告警，真写错时那条告警反而被噪音淹掉。
        output_mode_invalid=output_mode_fell_back and "output_mode" in raw,
        # v2.58：``interrupt_mode`` 是**唯一真相**，``interrupt_enabled`` 由它派生
        # （老字段继续可读，老配置继续生效 —— 兼容解析见 :func:`_resolve_interrupt_mode`）。
        interrupt_mode=interrupt_mode,
        interrupt_enabled=interrupt_mode != "off",
        idle_fill_s=_as_float(raw.get("idle_fill_s"), DEFAULTS["idle_fill_s"], IDLE_FILL_BOUNDS),
        info_channel=_as_info_channel(raw.get("info_channel")),
        # 认不出来的值（"maybe" 这种字符串、``None``）→ False。理由见常量注释：
        # 这条开关的本意是少说话，读不懂时落到"更安静"的一侧。
        team_events_enabled=_as_bool(raw.get("team_events_enabled"), DEFAULTS["team_events_enabled"]),
        # 决策日志（v2.15）：认不出来的值 → True（这条开关的意义是排障，读不懂时留日志）。
        debug_log=_as_bool(raw.get("debug_log"), DEFAULTS["debug_log"]),
        # ---- v2.18 / P1：陪伴四件套 ----
        # 两个开关认不出来 → True（"没配"= 保持路线图的默认档；关掉是显式动作）。
        history_enabled=_as_bool(raw.get("history_enabled"), DEFAULTS["history_enabled"]),
        recap_enabled=_as_bool(raw.get("recap_enabled"), DEFAULTS["recap_enabled"]),
        idle_deep_s=_as_float(raw.get("idle_deep_s"), DEFAULTS["idle_deep_s"], IDLE_DEEP_BOUNDS),
        idle_deep_hold_s=_as_float(
            raw.get("idle_deep_hold_s"), DEFAULTS["idle_deep_hold_s"], IDLE_DEEP_HOLD_BOUNDS
        ),
        speech_budget_per_battle=_as_int(
            raw.get("speech_budget_per_battle"),
            DEFAULTS["speech_budget_per_battle"],
            SPEECH_BUDGET_BOUNDS,
        ),
        speech_burst_max=_as_int(raw.get("speech_burst_max"), DEFAULTS["speech_burst_max"], SPEECH_BURST_BOUNDS),
        # ---- v2.19 / P2：C5 / C6 / C7 ----
        # 三个开关认不出来 → 默认档（“没配”= 按路线图默认；关掉是显式动作）。
        hit_reaction_enabled=_as_bool(raw.get("hit_reaction_enabled"), DEFAULTS["hit_reaction_enabled"]),
        hit_reaction_level=_as_hit_reaction_level(raw.get("hit_reaction_level")),
        team_behind_tiers_enabled=_as_bool(
            raw.get("team_behind_tiers_enabled"), DEFAULTS["team_behind_tiers_enabled"]
        ),
        battle_start_persona_enabled=_as_bool(
            raw.get("battle_start_persona_enabled"), DEFAULTS["battle_start_persona_enabled"]
        ),
        # v2.75：读不懂时回落到**默认档（关）**：这条开关的用意是"账本数据不准就先别说
        # 均伤"，写错一个字母不该反而把它打开（和 team_events_enabled 同一条口径）。
        battle_start_average_enabled=_as_bool(
            raw.get("battle_start_average_enabled"), DEFAULTS["battle_start_average_enabled"]
        ),
        # ---- v2.20 / P3：断带双层 + 机制分档 ----
        # 三个开关认不出来 → True（“没配”= 保持路线图默认；关掉是显式动作）。
        track_break_enabled=_as_bool(raw.get("track_break_enabled"), DEFAULTS["track_break_enabled"]),
        mech_opening_enabled=_as_bool(raw.get("mech_opening_enabled"), DEFAULTS["mech_opening_enabled"]),
        mech_switch_enabled=_as_bool(raw.get("mech_switch_enabled"), DEFAULTS["mech_switch_enabled"]),
        # ---- v2.22 / M1：受击方位 ----
        # 两个开关认不出来 → 默认档（方位开、左右开）。左右那条读不懂时**回落到开**：
        # 符号已标定（2026-11-08），配置写错不该顺手把八格关掉；要静音请显式设 false。
        hit_direction_enabled=_as_bool(
            raw.get("hit_direction_enabled"), DEFAULTS["hit_direction_enabled"]
        ),
        hit_direction_lr_enabled=_as_bool(
            raw.get("hit_direction_lr_enabled"), DEFAULTS["hit_direction_lr_enabled"]
        ),
        # ---- v2.23 / M3：倒计时 ----
        # 读不懂时回落到**默认档（开）**：这条开关的用意是"想关的人显式关掉"，
        # 写错一个字母不该把 time_low 这条既有行为一起弄哑。
        countdown_enabled=_as_bool(raw.get("countdown_enabled"), DEFAULTS["countdown_enabled"]),
        # ---- v2.25 / M4：装填细分 ----
        # 读不懂时回落到**默认档（开）**：这条开关的用意是"不想听弹鼓碎碎念"，
        # 写错一个字母不该顺手把功能关掉（和 countdown_enabled 同一条理由）。
        m4_reload_detail=_as_bool(raw.get("m4_reload_detail"), DEFAULTS["m4_reload_detail"]),
        # ---- v2.28：播报时效 + 死后静默 ----
        # 五个 TTL 都是"必须 > 0"的量：``<= 0`` / NaN / Inf / 非数字 → 回落默认
        # （0 会让宿主永不过期，正是本版要修的那个毛病）。
        speech_ttl_critical=_as_positive_float(
            raw.get("speech_ttl_critical"), DEFAULTS["speech_ttl_critical"]
        ),
        speech_ttl_warning=_as_positive_float(raw.get("speech_ttl_warning"), DEFAULTS["speech_ttl_warning"]),
        speech_ttl_info=_as_positive_float(raw.get("speech_ttl_info"), DEFAULTS["speech_ttl_info"]),
        speech_ttl_battle_end=_as_positive_float(
            raw.get("speech_ttl_battle_end"), DEFAULTS["speech_ttl_battle_end"]
        ),
        speech_ttl_battle_start=_as_positive_float(
            raw.get("speech_ttl_battle_start"), DEFAULTS["speech_ttl_battle_start"]
        ),
        # 死后静默是**时长**（0 = 关），越界裁剪（和 idle_fill_s 同一把尺子）。
        death_quiet_s=_as_float(raw.get("death_quiet_s"), DEFAULTS["death_quiet_s"], DEATH_QUIET_BOUNDS),
        # ---- v2.34：三个实测初值（0 有明确语义，越界裁剪而不是回落）----
        clip_burst_margin_s=_as_float(
            raw.get("clip_burst_margin_s"), DEFAULTS["clip_burst_margin_s"], CLIP_BURST_MARGIN_BOUNDS
        ),
        clip_burst_max_s=_as_float(
            raw.get("clip_burst_max_s"), DEFAULTS["clip_burst_max_s"], CLIP_BURST_MAX_BOUNDS
        ),
        # ---- v2.44：本梭上限的三个量（同样"0 有语义"，越界裁剪而不是回落）----
        clip_cap_k=_as_float(raw.get("clip_cap_k"), DEFAULTS["clip_cap_k"], CLIP_CAP_K_BOUNDS),
        clip_cap_hard=_as_float(
            raw.get("clip_cap_hard"), DEFAULTS["clip_cap_hard"], CLIP_CAP_HARD_BOUNDS
        ),
        clip_cap_base=_as_float(
            raw.get("clip_cap_base"), DEFAULTS["clip_cap_base"], CLIP_CAP_BASE_BOUNDS
        ),
        assist_quiet_s=_as_float(
            raw.get("assist_quiet_s"), DEFAULTS["assist_quiet_s"], ASSIST_QUIET_BOUNDS
        ),
        # ---- v2.37：整梭播报里的「中」----
        # 读不懂时回落**默认档（True）**：这条开关是"觉得吵再关"，写错不该顺手改口径。
        shot_hit_in_report=_as_bool(
            raw.get("shot_hit_in_report"), DEFAULTS["shot_hit_in_report"]
        ),
        # ---- v2.76：回放静音 ----
        # 读不懂时回落到**默认档（True = 静音）**：这条开关的用意是"回放别吵"，
        # 写错一个字母不该反而让回放整局开麦（和 team_events_enabled 同一条口径）。
        replay_silent=_as_bool(raw.get("replay_silent"), DEFAULTS["replay_silent"]),
    )


def _resolve_output_mode(value: object) -> tuple[str, bool]:
    """→ ``(模式, 是否回落过)``。第二个返回值只喂 ``Settings.output_mode_invalid``。"""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in OUTPUT_MODES:
            return text, False
    return DEFAULT_OUTPUT_MODE, True


def _resolve_interrupt_mode(raw: Mapping[str, Any]) -> str:
    """``interrupt_mode`` 三档的唯一解析口（含老键 ``interrupt_enabled`` 兼容）。

    顺序（v2.58 规格）：``interrupt_mode`` 显式且合法 > ``interrupt_enabled``
    （沿用 :func:`_as_bool` 的口径：``"no"``/``0`` → ``off``，读不懂 → 默认 True →
    ``critical``）> 默认 ``critical``。**永不抛异常**（配置层一贯口径）。
    """
    mode = raw.get("interrupt_mode")
    if isinstance(mode, str):
        text = mode.strip().lower()
        if text in INTERRUPT_MODES:
            return text
    if "interrupt_enabled" in raw:
        enabled = _as_bool(raw.get("interrupt_enabled"), True)
        return DEFAULT_INTERRUPT_MODE if enabled else "off"
    return DEFAULT_INTERRUPT_MODE


def _as_output_mode(value: object) -> str:
    """只认 ``OUTPUT_MODES``（大小写、首尾空白宽容）。

    其它一律回退默认 —— 空串、数字、``None``、``"bogus"`` 都**不抛异常**：
    配置是用户手写的，写错一个字母不该让插件起不来。
    """
    return _resolve_output_mode(value)[0]


def _as_info_channel(value: object) -> str:
    """只认 ``voice`` / ``bubble``（大小写、首尾空白宽容），其它回退 ``voice``。

    回退到 ``voice`` 而不是 ``bubble``：出声是玩家的既有体验，配置写错时宁可保持
    原样，也不要让插件毫无征兆地"哑掉"。
    """
    if isinstance(value, str):
        text = value.strip().lower()
        if text in INFO_CHANNELS:
            return text
    return DEFAULT_INFO_CHANNEL


def _as_hit_reaction_level(value: object) -> str:
    """只认 :data:`HIT_REACTION_LEVELS`（大小写、首尾空白宽容），其它回退 ``quiet``。

    回退到**更安静**的那一档：这个键存在的意义就是控制“挨打时喊多大声”，读不懂时
    不该反而喊得更响（和 ``team_events_enabled`` 的回退方向同一条理由）。
    """
    if isinstance(value, str):
        text = value.strip().lower()
        if text in HIT_REACTION_LEVELS:
            return text
    return DEFAULT_HIT_REACTION_LEVEL


def _as_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1", "yes", "on"}:
            return True
        if text in {"false", "0", "no", "off"}:
            return False
    return default


def _as_path(value: object) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _as_channel(value: object) -> str:
    """``mod_channel`` 的收口：只认 auto / gitee / github，其它一律回落 auto。

    回落方向选 ``auto``（不是 gitee / github 里任一个）：脏值意味着"不知道想要哪个源"，
    这时两个源都试比赌一个更安全 —— 赌错了就是"检查更新永远失败"。
    """
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if text in MOD_CHANNELS else DEFAULT_MOD_CHANNEL


def _as_float(value: object, default: float, bounds: tuple[float, float]) -> float:
    """非数字 / NaN / 无穷 → 默认值；有限但越界 → 裁剪到边界。"""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return default
    else:
        return default
    if not math.isfinite(number):
        return default
    low, high = bounds
    return min(max(number, low), high)


def _as_positive_float(value: object, default: float) -> float:
    """"必须为正的时长"（v2.28 的五个 ``speech_ttl_*``）。

    和 :func:`_as_float` 的区别只有一个，但很重要：**越界不裁剪、直接回落默认**。
    这几个键的下界是"必须 > 0"——``0`` 在语义上不是"最小"而是"关掉闸门"
    （宿主拿到 0/缺失就永不过期 = 又回到"播报过时"），所以手滑写个 0 绝不能被
    悄悄当成"很短的时效"，也不能被裁剪成某个小正数冒充用户意图。

    字符串数字照收（``"12"``）；bool / 非数字 / NaN / Inf / ``<= 0`` → 默认值。
    """
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return default
    else:
        return default
    if not math.isfinite(number) or number <= 0.0:
        return default
    return number


def _as_int(value: object, default: int, bounds: tuple[int, int]) -> int:
    """整数配置项：非数字 / NaN / 无穷 → 默认值；有限但越界 → 裁剪到边界。

    浮点按**向零截断**（``40.9`` → 40）：这些键是"几句/几次"的计数而不是时长，
    截断比四舍五入更保守（宁可少说一句）。
    """
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not math.isfinite(value):
            return default
        number = int(value)
    elif isinstance(value, str):
        try:
            number = int(float(value.strip()))
        except (ValueError, OverflowError):
            return default
    else:
        return default
    low, high = bounds
    return min(max(number, low), high)
