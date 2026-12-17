"""对局层常量：整局提醒阈值 / ``arena.period`` 语义 / 人数差档位 /
剩余时间键名 / 受击方位带 / 倒计时三档。

纯数据表，无副作用；由 :mod:`.arbiter` 导入使用。
"""

# ---- v2.4：整局层面三个提醒的阈值（全部只读公开计数/公开时间）----
ENEMY_LOW_AT = 2             # team.enemy_alive ≤ 2 → "对面快清完了"
TEAM_BEHIND_AT = -3          # 我方存活 - 敌方存活 ≤ -3 → "我们这边落后了"
TEAM_BEHIND_MAX_PER_BATTLE = 2   # 落后提醒每局最多两次（回落再成立算一次）

# v2.64（作者 2026-11-22 19:2x）：``team_numbers`` 的**跨档翻转**豁免 15 秒同类冷却，
# 但翻转本身也有每局额度 —— 局面反复横跳时不能靠翻转把播报刷成每 3 秒一句。
# 额度**只在真说出口时扣**（与 v2.55 低效整梭同一口径），换局归零。
TEAM_NUMBERS_FLIP_MAX_PER_BATTLE = 6
TIME_LOW_S = 60.0            # 剩余时间 ≤ 60 秒 → "时间不多了"

# ---- ``arena.period`` 的真实语义（2026-11-08 实机 + ``mod.log`` 实测）----
#   1 = 加载（``periodLength`` 60）
#   2 = 开局准备（30）
#   3 = 正式战斗（standard 900；frontline 720 → 960 加时）
#   4 = 结算（60）
# ⛔ 旧常量 ``ARENA_PERIOD_BATTLE = 2`` 抄的是 docs 里那张**已订正**的错表
#   （"0=等待 1=准备 2=战斗 3=结算"）—— **双端同时被污染**：读端把"准备期"当成
#   战斗期（22:25:06 在准备阶段误报「剩最后半分钟。」），真实战斗期（period 3）
#   整条倒计时链反而不跑（实测 ``t_left`` = 119.82 / 59.82 / 29.76 三档一句都没说）。
#   数值取**实测最小的战斗期**，别按那张错表推。
ARENA_PERIOD_BATTLE_MIN = 3  # 正式战斗期从 3 起（⛔ 不是 2）
ARENA_PERIOD_SETTLE = 4      # 4 = 结算：不是战斗期，时间播报一个字都不许说

# ---- v1.30 / US-005：人数差话术矩阵（6 档 + 波次降级）----
# 档位名字**就是 phrases.json 里的 tier 名**，改一个等于改话术，两处一起改。
NUMBERS_BIG_ADV = "big_advantage"          # 敌方 0，或 我方-敌方 ≥ 3
NUMBERS_SMALL_ADV = "small_advantage"      # 差 +1 ~ +2
NUMBERS_EVEN = "even"                      # 差 0
NUMBERS_SMALL_DIS = "small_disadvantage"   # 差 -1 ~ -2
NUMBERS_BIG_DIS = "big_disadvantage"       # 差 ≤ -3
NUMBERS_WAVE = "wave"                      # 波次局：敌人会一直补，只说我方
NUMBERS_UNKNOWN = "unknown"                # 判不出来：只说我方，不报敌方数字
NUMBERS_TIERS: tuple[str, ...] = (
    NUMBERS_BIG_ADV,
    NUMBERS_SMALL_ADV,
    NUMBERS_EVEN,
    NUMBERS_SMALL_DIS,
    NUMBERS_BIG_DIS,
    NUMBERS_WAVE,
    NUMBERS_UNKNOWN,
)
NUMBERS_BIG_DIFF = 3         # 差 ≥3 / ≤-3 算"大优/大劣"
# 档位切换防抖（秒）：同一侧的档位来回跳（+3 ↔ +2）时至少隔这么久才再说一遍。
# **只压重复/同侧抖动**：从优势翻到劣势（或翻成"人数看不到"）是局面反转，
# 必须立刻说 —— 见 ``_numbers_should_speak``。
NUMBERS_MIN_GAP_S = 3.0

# 队伍事件（队友击杀 / 队友阵亡）：默认不播（settings.team_events_enabled）。
# 这两个 id 由派生层从 ``team`` 计数合成 —— 是"别人打掉的车"，不是游戏里的本人战果。
TEAM_EVENT_IDS = frozenset({"enemy_killed", "ally_killed"})

# 剩余时间：**只认一个键** —— ``arena.time_left``（DATA_PROTOCOL #2.2，mod v1.27 起
# 写端显式给整数剩余秒）。**故意不做别名表**（``timeLeft`` / ``remaining`` /
# ``seconds_left`` 之类）：写端只写这一个名字，多认一个键就多一份"把别的字段误当
# 剩余秒"的风险，而读错的倒计时比没有更糟。
#
# ⛔ 硬约束（作者拍板）：**读不到 ``time_left`` 就一条都不报**（缺键 ≠ 剩余 0，≠ 时间到）；
# 绝不用 ``period`` / ``periodLength`` / ``phase`` 反推剩余时间（推算要知道开局时刻，
# 一局从加载就开表、BR/重生模式还会中途跳相位 → 必然偏）。
#
# 同帧的 ``overtime``（加时标记，mod v1.27）只当**闸**用、不参与取值：
# ``overtime is True`` → 这一帧不报，并且把本局的锁合上（见 ``_derive`` ⑧）。
# ``time_probe`` 是写端排障用的探针，读端**不读**（判定不许依赖探针）。
ARENA_TIME_LEFT_KEY = "time_left"
ARENA_OVERTIME_KEY = "overtime"

# ---------------------------------------------------------------- v2.22 / M1 受击方位
# **v2.21 及以前这里有一处参考系错误**：``_hit_sector(payload["yaw_deg"])`` 把写端给的
# **世界系「敌→我」**的角直接当成"相对车体的方位"（还配了一个 ``HIT_SECTOR_OFFSET_DEG``
# 修正量，实测该量从定义上就不该存在）。结果"右边挨了一下"取决于车头朝哪个世界方向。
#
# 定标报告：mod 仓 ``docs/HIT_DIRECTION.md``（7 个实测样本，最大残差 0.92°）。
#   #1 结论：``hitDirYaw`` 是世界系**从攻击者指向我**的入射方向，与 ``atan2(dx, dz)``
#           同系同号，``hitDirYaw == bearing_to_attacker + π``；
#   #5 公式：``rel_deg = degrees(wrap_pi(hitDirYaw + pi - hull_yaw))``
#           （0 = 正前方，+90 = 右，±180 = 后，-90 = 左）；
#   #6 第 2 条（**2026-11-08 已标定**，单边标定）："+90 = 右手边"成立，证据链：
#           ① ``AvatarInputHandler/cameras.py:535-542`` ``_vec3fFromYawPitch`` 返回
#              ``(cosPitch*sinYaw, ..., cosPitch*cosYaw)`` → ``forward(yaw) = (sin, cos)``，
#              +yaw 朝 +X 转；
#           ② ``AvatarInputHandler/DynamicCameras/ArcadeCamera.py:1336-1341`` 把
#              ``KEY_A/D/W/S`` 映射成局部 ``(-1,0,0)/(1,0,0)/(0,0,1)/(0,0,-1)`` →
#              **A=左=-X、D=右=+X、W=前=+Z**；
#           ③ 两式合起来：``rel_deg > 0``（朝 +X）= 坦克右手边。
#           真实样本回归（33 条去重受击里的 16 条）见 ``tests/test_hit_direction_sign_v226.py``。
#
# 所以默认档位（``hit_direction_lr_enabled = false``）只按 ``|rel_deg|`` 分前/侧/后三档，
# **与符号无关**；八格左右仍由用户显式打开（现在是**产品开关**，不再是证据缺口），
# 判定按 ``|rel_deg|`` 分段，±180 附近不看符号（+179.9 与 -179.9 是同一侧）。
#
# 合规：方位话术里只有方位词 —— 距离、角度数值、攻击者、弹种、战术建议一个都没有。
HIT_SECTORS = ("正前方", "右前方", "右边", "右后方", "正后方", "左后方", "左边", "左前方")
# 八格档位 id（与 :data:`HIT_SECTORS` 逐位对应）。只在 ``hit_direction_lr_enabled``
# 打开时使用；默认三档用的是 ``sector_front`` / ``sector_side`` / ``sector_rear``。
HIT_SECTOR_BANDS = ("front", "right_front", "right", "right_rear", "rear", "left_rear", "left", "left_front")
HIT_SECTOR_WORDS = dict(zip(HIT_SECTOR_BANDS, HIT_SECTORS))
# 三档（默认）的边界（度，**只看 |rel_deg|**）：
#   |rel| <= 45      → 正前方
#   45 < |rel| < 135 → 侧面
#   |rel| >= 135     → 正后方
# 45.0 / 135.0 两个端点各归哪一档就写死在下面的比较号里，注释与代码必须一致。
HIT_DIRECTION_FRONT_MAX_DEG = 45.0
HIT_DIRECTION_REAR_MIN_DEG = 135.0
# 八格（打开左右后）的边界（度，仍按 |rel_deg| 分段；符号只在非正后档里决定左右）：
#   |rel| <= 22.5     → 正前方
#   22.5 < |rel| < 67.5  → 右前 / 左前
#   67.5 <= |rel| < 112.5 → 右 / 左
#   112.5 <= |rel| < 157.5 → 右后 / 左后
#   |rel| >= 157.5    → 正后方（**不看符号**）
HIT_DIRECTION_SECTOR_EDGE_DEG = 22.5
# 同一方位档 8 秒内只报一次（和 ``TYPE_COOLDOWN_S["you_hit"]`` 同一个窗口，
# 不新开一层密度闸）：档位没变就别把同一个方位再说一遍。
HIT_DIRECTION_SAME_BAND_S = 8.0
# 渲染时记进 ``_rendered_tier`` 的前缀：``_commit`` 靠它认出"刚刚说的是方位句"。
HIT_DIRECTION_TIER_PREFIX = "sector:"

# ==================================================== v2.23 / M3 前线 / 整局倒计时
#
# 一句话：``time_low``（v2.4）只认 ``arena.time_left``，而**前线局那个键整局都不存在**
# （DATA_PROTOCOL #4.2 注 3：客户端只给 ``periodEndTime`` / ``periodLength`` 这类
# **绝对时间**，写端按硬约束不做减法反推）→ 前线一局都不会说倒计时。
# mod v1.40 补了 ``arena.t_left`` / ``t_src`` / ``t_period``：写端照客户端自己的口径
# ``max(0, periodEndTime - serverTime)`` 每 tick 现算，**是推导值**（协议 #2.2）。
#
# 读端只用它做**播报**，四道闸缺一条就不用（见 ``_countdown_step``）：
#   ① 取不到（None / 缺键 / 非数字）→ 跳过，**不是 0**；
#   ② ``t_left == 0`` → 一个字都不说（⛔ 推导值不许判结束，结束只认 battle_end）；
#   ③ 本局见过 ``overtime is True`` → ``t_left`` 驱动的播报整局静音（**独立的锁**，
#      不碰 ``time_low`` 那把；加时没有确定终点，"还剩两分钟"就是假信息）；
#   ④ 换局（``arena_id`` 变 / ``_clear_derived``）→ 基线、档位额度、锁全部清零。
#
# 数据源是**三级、取到就停**（实现就在 ``_derive`` ⑧ 那一段 if/else 里）：
#   ``arena.time_left``（显式剩余秒，v1.27）→ ``arena.t_left``（推导值，v1.40）→ 静音。
# ⛔ 绝不按 ``period`` / ``periodLength`` / ``phase`` 反推剩余秒；⛔ 两源同帧都缺就闭嘴。
ARENA_T_LEFT_KEY = "t_left"
ARENA_T_SRC_KEY = "t_src"
ARENA_T_PERIOD_KEY = "t_period"
# 写端只在"用服务器时钟算出来的"时候才写这个值（协议 #2.2：``"server_clock" | null``）。
ARENA_T_SRC_SERVER_CLOCK = "server_clock"

# 这一句由哪条链路供数（写进 ``speak`` / ``drop`` 行的 ``src=`` 尾巴）：
#   * ``time_left`` —— v1.27 的显式剩余秒（常规 15 分钟局），行为与 v2.22 一字不差；
#   * ``t_left``    —— v1.40 的推导值（前线局），只在 ``time_left`` 缺位时才用。
TIME_SRC_TIME_LEFT = "time_left"
TIME_SRC_T_LEFT = "t_left"
TIME_SRC_EVENT_IDS = frozenset({"time_low", "countdown"})

# 倒计时事件：**一个事件 id + 三个档位**（和 ``team_numbers`` / ``team_behind`` 同一种
# 组织方式：同一件事的不同情形用 tier 分，不是三条互不相干的事件）。理由：
#   ① 三档共用一条下降沿链与同一把"本局已加时"锁，拆成三个 id 就要在
#      EVENT_LEVELS / PRIORITY / DERIVED_EVENT_IDS / 冷却表里各抄三份；
#   ② 额度模型与 ``time_low`` 不同（``time_low`` 一局 1 句；这里是 3 档、另外一把锁），
#      挂到 ``time_low`` 下面会让 ``_commit`` 的分支把两套额度搅在一起（规格 D 点名不许）；
#   ③ 日志里 ``speak countdown ...`` 一眼能看出是倒计时链，``time_low`` 保持原样。
COUNTDOWN_EVENT_ID = "countdown"
# (阈值秒, tier)。**tier 名就是 phrases.json 里的档名**，改一个等于改话术，两处一起改。
COUNTDOWN_TIERS: tuple[tuple[float, str], ...] = (
    (120.0, "countdown_2min"),
    (60.0, "countdown_1min"),
    (30.0, "countdown_30s"),
)
COUNTDOWN_TIER_SET = frozenset(tier for _seconds, tier in COUNTDOWN_TIERS)
# 一局总上限 = 档位数（"一局最多 3 句"，见规格 C）。
COUNTDOWN_MAX_LINES = len(COUNTDOWN_TIERS)
