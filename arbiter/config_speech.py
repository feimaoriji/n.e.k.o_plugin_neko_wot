"""话术层常量：禁词表 / 紧急度档位 / 优先级 / 队列与 TTL / payload 白名单 /
派生事件清单与冷却 / 决策日志 / 陪伴四件套与受击反应阈值。

纯数据表，无副作用；由 :mod:`.arbiter` 导入使用。
"""

import math
import re

# ------------------------------------------------------- 口播禁词规则（v2.7 B1/B4；v2.28 拆三层）
# **产品规则只写在这一处**：话术重写、用例矩阵、CI 闸全部从这里取。别在别处再抄
# 一份词表 —— 两份词表就是两个真相，改一处必漂。
#
# 三层（v2.28 / 改动 5：把「机械黑话」从敌方情报里拆出来）：
#
# * ``SELF``   —— "我们自己这侧"的**规范说法**（我方单位 / 我方损失 / 我方剩余 /
#   我被击毁），**允许**说出口。拆表就是为了放行"我被击毁了""我们这边少了一个"
#   这类己方话术；旧版把"我方战损"和"敌方情报"混成一张表，正常己方话术也一起被禁。
# * ``ENEMY``  —— **只放敌方情报**：敌方单位 / 敌方剩余数量 / 敌方处境 / 预测 /
#   战术建议。一律**判红**：敌方的位置、数量、状态、预测一个字都不许出现在口播里。
#   ⛔ 这一组**一个字都没松**（判红规则、人数豁免都没动）。
# * ``JARGON`` —— **机械黑话 / 书面术语**（``装填`` / ``reload``），**与泄密无关**。
#   它**不判红、运行时零拦截**（``_pick`` 只用 :func:`preach_is_forbidden`，那个函数
#   只看 ENEMY）；它是一条**文案风格**规则，供 :func:`preach_jargon_hits` 使用：
#     - **人格化话术**（机制开场 25 类 ``MECH_OPENING_TIERS`` 这种"跟玩家闲聊"的句子）
#       **不许**用术语 —— 开场白要说人话；
#     - **战斗实时机制回执**（``reload_detail`` 装填细分 / ``countdown`` 倒计时 /
#       受击这类"报事实"的句子）**允许**用术语 —— 说"装填中断了"是在陈述状态，不是泄密。
#   落地方式：**只在测试里**对 ``MECH_OPENING`` 全表扫 JARGON（必须为空），
#   ``reload_detail`` / ``countdown`` 等**不扫**；运行时**不新增**任何丢句逻辑。
#
# 判定入口 :func:`preach_is_forbidden` **只看 ENEMY**；同时命中 SELF 与 ENEMY 时仍按
# ENEMY 从严判红（前面有一句允许的己方说法，不能给整句洗白）。
FORBIDDEN_WORD_GROUPS: dict[str, tuple[str, ...]] = {
    "SELF": (
        # 我方单位 / 我方损失 / 我方剩余 / 我被击毁 的规范说法（允许）
        "我方",
        "我们这边",
        "我们少了",
        "我被击毁了",
        "我这台没了",
        "我数到击毁",
    ),
    "ENEMY": (
        # 敌方单位
        "敌人",
        "敌方",
        "敌军",
        "敌车",
        "对面",
        # 敌方位置 / 情报 / 预测
        "位置",
        "坐标",
        "方位",
        "来袭",
        "预测",
        "建议",
        "透视",
        "瞄准",
        "弱点",
        "可见性",
        "透明度",
        "标记",
        "箭头",
    ),
    # v2.28：机械黑话单独一组。**不判红**（见上面那段），只喂文案风格检查。
    "JARGON": (
        "装填",
        "reload",
    ),
}

# 判红只看这两组（JARGON 不在里面：它不参与合规判定，加进来就等于把"装填"重新当泄密处理）。
JUDGED_GROUPS: tuple[str, ...] = ("SELF", "ENEMY")


# ------------------------------------------- 人数句豁免（v1.30 / US-005，唯一一次放宽）
# 作者原话：「对敌方队伍剩余数量的播报禁词可以适当放宽，因为双方人数是可以直接看到的」。
#
# 放开的**只有一种句式**：「敌方/敌人/对面 + 数量」，例如
#   「敌方还剩 3 个」「敌人只剩两台」「对面 1 个」
# ⛔ 边界（一个字都没松，词表里那些词一个都没删）：
#   * 位置 / 坐标 / 方位 / 来袭 / 预测 / 建议 / 透视 / 瞄准 / 弱点 / 可见性 / 透明度 /
#     标记 / 箭头 —— 照旧一律判红；
#   * 「敌方」后面**没有数量**（「敌方在左边」）→ 不豁免 → 红；
#   * 血量百分比照旧禁（名单见人数矩阵用例：6 档文案不许出现「血」「%」）；
#   * 豁免靠"先把整段挖掉再比词表"实现，所以 `敌方还剩 3 个位置已知` 只会挖掉前半段，
#     剩下的「位置」照旧命中 —— 不会给"夹带"洗白。
#   * v2.28：`装填` / `reload` 已移出 ENEMY（属 JARGON，与泄密无关）→ 这句话
#     `敌方还剩 3 个，装填中断了` 的判红与否只由「敌方+数量」决定，术语不参与。
ENEMY_COUNT_WORDS = ("敌方", "敌人", "对面")
# 数字：阿拉伯 / 全角 / 中文（含「两」与「几」，口语里很正常）。
_COUNT_NUMERAL = r"[0-9０-９零〇一二三四五六七八九十百两几]"
_ENEMY_COUNT_PHRASE = re.compile(
    r"(?:%s)\s*(?:还剩|只剩|就剩|剩下|剩|只有|还有|共|是)?\s*%s+(?:\s*(?:个|台|辆|人))?"
    % ("|".join(ENEMY_COUNT_WORDS), _COUNT_NUMERAL)
)
# 挖掉的那一段用这个占位符顶替（不参与词表比对，也不改原句长度语义）。
COUNT_MASK = "⟨人数⟩"


# ================================================== v2.33：我造成的伤害（you_shot）
#
# 数据源：mod v1.53 的 ``you_shot`` 事件（写端**每发一条**、不合并）：
#   ``{"victim_id": int, "dmg": int, "gun": int, "src": "onVehicleHit"}``
#   * ``dmg`` = **这一发**造成的伤害（实测 368 / 143，客户端 onVehicleHit arg1）；
#   * 观战 / 回放 / 死亡期写端不发货。
#
# 播报口径（作者 2026-11-08 23:40 现场拍板）：
#   * **实时，不许累计**（"伤害不能累计播报，这样就失去了实时的意义"）→ 不做里程碑、
#     不做每 N 千报一次，每一梭打完就说一句；
#   * **一梭子合并成一句**（"针对弹夹、连发炮应该把一次连续射击的结果收集完再播报"）
#     → 同一 victim 的连续命中先缓存，静默满 :data:`BURST_GAP_S` 才算这一梭打完；
#   * 不同 victim 各自独立缓存（互不吞并）。
#
# 为什么是 1.0 秒：弹夹 / 连发炮相邻两发的间隔实测 **0.3~0.6 秒**（连发炮更快），
# 所以 1.0 秒 = "明显比一梭子内部的间隔长、又短到不会把下一梭并进来"；
# 静默满 1.0 秒即认为这一梭打完。⛔ 这只是**合并窗口**，不是限流：它不会吞掉任何
# 一梭的结果（每梭都有且只有一句）。
#
# ⚠️ 时间只用 ``observe(frame, now)`` 传进来的（单调）时刻，⛔ 不取墙钟、⛔ 不睡眠、
# ⛔ 不在事件回调里阻塞 —— 本模块仍然是纯函数式的（见模块 docstring）。
#
# ⚠️ 这个 id 同时是 **mod 真发的事件**（原始形状）和**派生层合成的条目**（``{n, total}``）：
# 原始事件只进 burst 缓存、绝不直接渲染，出口永远是合成的那一条（见 ``_absorb_shots``）。
YOU_SHOT_EVENT_ID = "you_shot"
# v2.52：蓄力齐射**独立事件 id**（mod v1.62 的 you_fired.salvo 派生而来）。
# 为什么必须独立：`you_shot` 是 warning/26、`mode_switched` 是 warning/15，
# 齐射是"战果级"的一句，既不能被模式切换（15）顶掉，也不该和整梭三层计数混在
# 同一条路径上（齐射两管只回一条 you_fired，`中 > 发` 天然成立）。
YOU_SALVO_EVENT_ID = "you_salvo"
MODE_SWITCHED_EVENT_ID = "mode_switched"
BURST_GAP_S = 1.0
# v2.35「整梭累计」：**全部非弹鼓车**都走累计窗口（不再按短装填 1.0s 分流）；
# 弹鼓/自动装填车仍走它自己的逐发实时 + BURST_GAP_S 合并，参数缺失同样回落逐发。
# 窗口参数是**实测初值**，后续要用大量弹夹车实战数据校准：
#   * CLIP_BURST_MARGIN_S = 0.6 —— 最后一发之后的收口余量（实测发间隔 0.02~0.4s）；
#   * CLIP_BURST_MAX_S = 10.0   —— 窗口总跨度的**软上限**（防长爆发闷太久）；
#     ⚠️ v2.44 起这个绝对值只留给**老 mod 累计窗口**（``ClipBurstWindow``）；现在的
#     开火序列（``FireSequence``）按本车算 :func:`clip_cap_eff`（下限 10 / 上限 30）。
#   * deadline = 最后一发 + 短装填 + 余量（每来一发刷新）；
#   * 总跨度软上限 = min(短装填 × (容量 − 1) × 1.2, CLIP_BURST_MAX_S)，超了就
#     强制出口并开新窗口继续累计（后面的发不丢）。
CLIP_BURST_MARGIN_S = 0.6
CLIP_BURST_MAX_S = 10.0

# ---- v2.42：整梭窗口加「瞄准时间」+ 两道物理闸 ----
#
# 作者 2026-11-15 18:2x 拍板（`WOT_TODO.md` #15，⛔ 口径不许自行更改）：
#
#   * ``aimingTime`` = 坦克**完全缩圈**所需时间（静态白板值）；玩家实际的瞄准耗时 =
#     **上一发开火完 → 下一发开火的间隔**，与短装填是**并行**关系。
#     ⇒ 窗口的 idle 边界取 ``max(短装填 + 分档余量, K × aim + 抖动余量)``；
#     ⛔ **绝不写成** ``短装填 + K×aim``（那是把同一段时间算两遍，当天被明确否掉）。
#   * ``K = 1.0``：2026-11-15 拍板（用户实测："我现在经常差不多缩完圈才开火" ——
#     两发之间的实际间隔接近完整 ``aimingTime``，K=0.8 会把本该合并的同一次爆发劈开）。
#     公式结构**一字未动**，仍是 ``max(short + margin, K×aim + JITTER)``（⛔ 绝不相加）。
#     锚点：TVP T50（``short=1.5`` / ``aim=2.1``）窗口仍 ``max(3.0, 2.7) = 3.0``（不变）；
#     Vz.64 B / Blesk（``short=0.02`` / ``aim=2.5``）窗口由 ``0.62`` 变为
#     ``max(0.62, 1.0×2.5+0.6) = 3.10``。
#     （v2.42 的 K=0.8 影响面：放宽 56 台 / 不变 149；短装填 >2s 的 100 台一台不动 —
#      这条结论在 K=1.0 下对 T50/51 仍然成立，只是速射炮放宽得更多。）
#   * 抖动余量 ``CLIP_AIM_JITTER_S`` = :data:`CLIP_BURST_MARGIN_S`（0.6s，帧/事件抖动）。
#   * ``aim_time`` 读不到（老表 / 未覆盖新车）→ 这一项**整个不参与**，退回 v2.38 原公式
#     （⛔ 不猜、不拿默认 aim 顶替）。
CLIP_AIM_K = 1.0
CLIP_AIM_JITTER_S = CLIP_BURST_MARGIN_S

# 闸 A（打空）：``me.gun.clip_now == 0`` 后给的命中宽限（秒）。命中比开火晚到
# （飞行时间；``FIRE_FLIGHT_OFFSET_S``），立刻收口会让后到的 ``you_shot`` 走
# ``drop reason=no_fire_seq``，整梭最后几发的伤害就丢了。
EMPTY_GRACE_S = 1.0
# 闸 B（没补完）：``clip_eta`` 大于这个值才算"子弹还没进膛"（0 附近的抖动不算）。
CLIP_PENDING_EPS_S = 0.05

# ---- v2.38：收口余量按**短装填分档**（不再全体 0.6）----
#
# 为什么改（2026-11-10 T50/51 实测）：0.6s 只比"写端 4Hz + 读端 ``poll_interval_s=0.25``"
# 的检测抖动（~0.5s）大一点点 —— 对 1.5s 短装填的弹夹炮等于**没给瞄准留余量**。
# 玩家瞄一下再打第 4 发（间隔 2.2~3.0s 很常见）→ 窗口提前收口，一梭被劈成 3+1：
# 那一局 4 个弹夹里 3 个被劈开（21:06:22 / 21:07:15 / 21:08:44），本该一句「四穿二，633」
# 变成两句；其中 21:08:44 的后段还被 1.0s 出口 gap 闸直接丢掉，数字漏念。
#
# 分档（**定稿，⛔ 不许改数**）：短装填越短，余量越小 —— 长装填本身就够玩家瞄了。
#   ``short ≤ 1.0``        → 0.6（连发/速射弹夹 0.1~0.6s：PzII、Ares、Blesk…；**现状不变**）
#   ``short ∈ (1.0, 1.5]`` → 1.5（T50/51 1.5 → 生效 idle 3.0s）
#   ``short ∈ (1.5, 2.0]`` → 1.3（TVP T50 1.796 → 3.1；T57/58、LTC II 2.0 → 3.3、Vz.55 CN）
#   ``short ∈ (2.0, 3.0]`` → 1.1（AMX 50B 2.5 → 3.6；Bat 25t 2.727 → 3.8、Vz.55）
#   ``short ∈ (3.0, 5.0]`` → 0.9（犀牛类弹鼓 4.0 → 4.9）
#   ``short > 5.0``        → 0.8（155 炮 8.0/10.0，已被 ``clip_burst_max_s=10s`` 兜住）
#
# ⓘ 弹鼓车（``drum=True``）走**同一条** ``FireSequence``，同样受益。
# ⓘ ≤1.0s 档的 0.6 与 :data:`CLIP_BURST_MARGIN_S` 同值：那个常量/配置键（``clip_burst_margin_s``）
#   仍是"**≤1.0s 档**的余量"，语义与默认值都不动（见 ``FireSequence._recompute_deadline``）。
FIRE_MARGIN_TIERS: tuple[tuple[float, float], ...] = (
    (1.0, 0.6),
    (1.5, 1.5),
    (2.0, 1.3),
    (3.0, 1.1),
    (5.0, 0.9),
)
# > 5.0s 的档（155 炮那种长装填；10s 软上限仍由调用方传 ``max_s`` 兜住）。
FIRE_MARGIN_OVER_5_S = 0.8
# 配置覆盖（``clip_burst_margin_s``）**只作用于这一档** —— 更长的短装填用表里的定稿值。
FIRE_MARGIN_BASE_MAX_SHORT_S = 1.0


def fire_margin_for(short_reload_s: float, *, base_margin_s: float = FIRE_MARGIN_TIERS[0][1]) -> float:
    """短装填 → 开火序列的收口余量（秒）。

    **纯函数**：无副作用、无 IO、不读任何运行时状态（只看入参 + 本模块的常量表）。

    * ``short ≤ 1.0`` → ``base_margin_s``（默认 0.6；调用方传配置里的
      ``clip_burst_margin_s``，那个键的语义不动）；
    * 更长的短装填 → :data:`FIRE_MARGIN_TIERS` 里按**闭区间上界**逐段比
      （1.5 → 1.5 / 1.796 → 1.3 / 2.0 → 1.3 / 2.727 → 1.1 / 4.0 → 0.9）；
    * ``> 5.0`` → :data:`FIRE_MARGIN_OVER_5_S`。

    ⚠️ 脏值（``None`` / 字符串 / NaN / ±Inf / 负数）一律按 **≤1.0s 档** 处理：
    降级时**不放宽**（宁可少并一梭，也不要凭空拉长窗口）。
    """
    if isinstance(short_reload_s, bool) or not isinstance(short_reload_s, (int, float)):
        return base_margin_s
    short = float(short_reload_s)
    if not math.isfinite(short):
        return base_margin_s
    if short <= FIRE_MARGIN_BASE_MAX_SHORT_S:
        # ≤1.0s 档：用调用方的 base（= 配置 ``clip_burst_margin_s``，默认 0.6）。
        return base_margin_s
    for upper, margin in FIRE_MARGIN_TIERS[1:]:
        if short <= upper:
            return margin
    return FIRE_MARGIN_OVER_5_S


# ---- v2.44：整梭窗口上限「按弹夹容量放宽」（只改窗口上限，其余判据一个字节都不动）----
#
# 为什么改（2026-11-15 21:06~21:08 LTC II 实机）：``clip_burst_max_s`` 是**绝对秒数**
# （默认 10.0），与车无关；LTC II（``usa:A175_LTC_II``，弹夹 10 发 / 短装填 2.0s）打满
# 一梭要 ~20s，于是第一梭 ``fired=5 reason=soft_cap``（span 9.09s）、第二梭
# ``fired=5 reason=empty`` —— **满弹夹被打成两句**。
#
# 新口径：每次**开梭**时按本车算这一梭的上限::
#
#     cap_eff = min(HARD, max(BASE, 短装填 × 弹夹容量 × K))
#
#   * ``K = 1.15``   —— 在"短装填 × 容量"上再留 15% 松量（实测相邻发间隔 0.02~0.4s
#     抖动，玩家偶尔还多瞄一下）；LTC II → 2.0 × 10 × 1.15 = 23.0s（≥ 打满的 18s 跨度）。
#   * ``HARD = 30.0`` —— 谁都不许超过（防长装填弹鼓车把一梭闷太久）。
#   * ``BASE = 10.0`` —— 谁都不许窄于 10.0s（= v2.43 之前的绝对软上限，慢车不倒退）。
#
# ⛔ 车辆参数取不到（``capacity`` / ``short_reload_s`` 缺失、脏值、``<= 0``）→ 回落
#    ``BASE``（10.0），**绝不放宽** —— 拿一个默认容量去拉长窗口只会让两句合并得更久。
# ⛔ 这里只算**窗口上限**：``empty`` 立刻收口、"短装填未完不收口"、``CLIP_AIM_K``
#    瞄准加成、``clip_margin_s = 0.6`` 一律不动（v2.44 规格第 4 条）。
CLIP_CAP_K = 1.15
CLIP_CAP_HARD_S = 30.0
CLIP_CAP_BASE_S = 10.0


def _cap_positive(value: object) -> float | None:
    """正的有限数字才算"读到了"；bool / 负 / 0 / NaN / Inf / 非数字一律 ``None``。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        return None
    return number


def _cap_capacity(value: object) -> int | None:
    """弹夹容量只认 ``>= 1`` 的整数（与 ``clip_params._as_capacity`` 同一把尺子）。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 1 else None


def _cap_config(value: object, fallback: float) -> float:
    """``K`` / ``HARD`` / ``BASE`` 三个配置量的兜底：脏值回落常量。

    ⚠️ 不能直接把它们塞进 ``min/max``：``NaN`` 会让比较静默跑偏（结果变成"看谁先比"），
    一个手滑的配置就能把窗口算成 ``nan`` 或者负数。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        return fallback
    return number


def clip_cap_eff(
    short_reload_s: object,
    capacity: object,
    *,
    k: float = CLIP_CAP_K,
    hard: float = CLIP_CAP_HARD_S,
    base: float = CLIP_CAP_BASE_S,
) -> float:
    """本梭窗口上限（秒）：``min(HARD, max(BASE, 短装填 × 容量 × K))``。

    **纯函数**：只看入参 + 本模块常量，无副作用、无 IO（同 :func:`fire_margin_for`）。

    * 参数取不到（``short_reload_s`` / ``capacity`` 缺失、脏值、``<= 0``）→ 直接返回
      ``base``（默认 10.0）。⛔ 降级方向永远是**不放宽**（见上面那段注释）。
    * ``k`` / ``hard`` / ``base`` 本身是脏值 → 用常量兜底（不让 NaN 污染 ``min/max``）。
    * ``base > hard``（配置写反了）→ 公式照算，结果就是 ``hard``（以硬顶为准）。
    * ``hard = 0`` → 上限 0，窗口在起点立即收口（= 关掉累计，与 ``clip_burst_max_s=0``
      的历史语义一致）。
    """
    short = _cap_positive(short_reload_s)
    count = _cap_capacity(capacity)
    base_s = _cap_config(base, CLIP_CAP_BASE_S)
    if short is None or count is None:
        return base_s
    hard_s = _cap_config(hard, CLIP_CAP_HARD_S)
    k_value = _cap_config(k, CLIP_CAP_K)
    width = short * count * k_value
    # 舍到微秒级：23.0 / 11.5 这类值别以 22.999999999999996 的形状进日志与断言。
    return round(min(hard_s, max(base_s, width)), 6)


# ============================================ v2.36：开火序列（you_fired）骨架
#
# 为什么换骨架（BURST_SPEECH.md #1，三局实测）：v2.33~v2.35 拿 ``you_shot`` 当爆发
# 骨架，而 ``you_shot`` 只在 ``onVehicleHit`` 里发 —— **打穿才有**。于是：
#   * 打飞 / 跳弹在数据里根本不存在；
#   * 一梭里空一发就被劈成两条（T57：399 / 3 秒后 438，同一台车）；
#   * 单发各自结账（LTC II 整局 ``shots=1 span=0.00s reason=deadline`` 连出 5 次）；
#   * 最值钱的整梭反而被 ``speech_burst(3/3, 窗30s)`` 饿死。
#
# v2.36 换成**开火事实**当骨架：mod v1.54 的 ``you_fired`` 每开一发一条
# （``{"fire_idx": int, "gun": int}``，与中没中无关）。一梭 = 一串 ``you_fired``；
# 命中/击穿只做**计数**（发 / 中 / 穿三层），谁先谁后都不改骨架。
#
# ⚠️ 兼容：老 mod 没有这个事件 → ``_fire_seen`` 永远是 False → 整条链走 v2.35 原路
# （``_absorb_shots`` 的累计窗口 / 逐发合并一个字节都不动）。**绝不抛异常、
# 绝不整条链静默**（payload 脏只丢那一条，见 :func:`_you_fired_fields`）。
FIRE_EVENT_ID = "you_fired"
# 飞行时间偏移（命中归属用）：TODO(v1.54 跳弹探针) —— 现在**借用**窗口余量常量，
# 等拿到 ``onVehicleHit`` / ``showDamageFromShot`` 的真实时间差再定值（#9.2）。
# 它只影响"这一发算到哪一发头上"，三层**总数**与它无关。
FIRE_FLIGHT_OFFSET_S = CLIP_BURST_MARGIN_S
# 一梭最多记几发（脏 ``fire_idx`` 刷屏兜底；不是产品阈值）。
FIRE_MAX_SHOTS = 64
# 空梭话术的档数（P12）：一局第 1 次调侃、第 2 次换陪伴、第 3 次起闭嘴。
EMPTY_CLIP_TIERS = 2
# ---- v2.37：「中」要不要进整梭播报（默认进；可一键退回 X 穿 X）----
#
# 作者 2026-11-10 原话：「如果后面实战发现'中'太吵了可能还是X穿X这样最好」
# → 所以它必须能靠**改配置**退回，而不是改代码。
#
# * True（默认）—— 维持三层口径：**有未穿、也有穿**（``hit - pen > 0 且 pen > 0``）
#   走 ``clip_hit_pen``（v2.45 起「中」= 命中总数（含穿透）→「五发四中一穿，620。」）；
# * False —— 播报里**忽略"中"**，退回「X发X穿」形态走 ``clip_pen_missed``
#   （5 发 1 穿 →「五发一穿，620。」），并在 ``drop you_shot reason=hit_in_report_off``
#   留一行（**只写日志、不播报**）。
#
# ⛔ 只影响"未穿 + 穿同时存在"那一档。``clip_hit_no_pen``（零穿，P12 的"全是跳弹"）
#  与 ``clip_empty_1/2``（空梭分级）的口径一个字都不动 —— 那两句本来就只有"中/飞"，
#  把"中"藏掉会让它们变成无法理解的话（「四穿零」/「四发全飞」都不是事实）。
# ⚠️ v2.45：判据里的 ``hit`` 是 payload 的命中总数（含穿透），"未穿"= ``hit - pen``。
SHOT_HIT_IN_REPORT = True

# 协助播报静默：任意一条协助说出口后，3.0 秒内不再说协助（不按等级/伤害分级）。
ASSIST_QUIET_S = 3.0
# 发数 / 伤害的数字上限：只给"脏 payload 里的天文数字不进话术"兜底，不是产品阈值。
YOU_SHOT_MAX_DMG = 99999
YOU_SHOT_MAX_SHOTS = 99

# ================================================== v2.73：you_shot 降频（作者 2026-11-28 拍板）
#
# 现场：黑岩局 6 分 47 秒说了 **21 段**（``you_shot`` 每梭一句）→ 太密。
# 定调：**降频，照旧出声**（⛔ 不走气泡通道、⛔ 不合并成"累计播报"）。两道闸互不替代：
#
#   ① 同类冷却 **20 秒**（``DERIVED_COOLDOWN_S[YOU_SHOT_EVENT_ID]``）——整类一档：
#      击穿 / 未击穿 / 连发都算同一类（这条闸本来按**事件 id** 判，不分开档）；
#   ② 比例门槛：**整梭伤害和** ``total < 0.3 × alpha`` → 不播（``alpha`` 由 mod 在
#      ``you_shot.payload.alpha`` 给出）。alpha 为 ``None`` / 缺失 / ``0`` / 非数值 →
#      **跳过比例门槛**（动态伤害车、自行火炮、查不到表的车都由 mod 给 None）。
#      比较口径 ``total >= round(0.3 × alpha)``；**只拦"打穿了但太小"**（``total > 0``），
#      未击穿（``total == 0``）按规则并进同一条 20 秒冷却、照旧出声。
#
# ⚠️ 这两道闸只作用于 ``you_shot``，下面这 7 个事件**一个字节都不受影响**（规格 #4）：
#     ``you_killed`` / ``you_died`` / ``hp_critical`` / ``battle_end`` /
#     ``you_fuze`` / ``you_shell_params`` / ``you_sight_ready``。
#     ``YOU_SHOT_THROTTLE_EXEMPT`` 只是把这份豁免清单写死成**可断言的口径**
#     （代码路径上这些 id 根本不经过 ``you_shot`` 的两道闸，别拿它当开关用）。
YOU_SHOT_ALPHA_RATIO = 0.3
YOU_SHOT_THROTTLE_EXEMPT = frozenset(
    {
        "you_killed",
        "you_died",
        "hp_critical",
        "battle_end",
        "you_fuze",
        "you_shell_params",
        "you_sight_ready",
    }
)


# --------------------------------------------------- 三级紧急度表（v2.12 / US-002）
# 一帧里可能同时挤着"我被击毁了"和"装填完成"，只比一个裸数字说不出**为什么**谁赢，
# 也没法回答"这条事件到底算不算急"。所以紧急度拆成两层，两层各有唯一真相：
#   * **档位**（本节的 ``EVENT_LEVELS``）—— 跨档的硬边界，critical > warning > info；
#   * **档内排序**（下面的 ``PRIORITY``）—— 同档里谁先念，数字作用域**只剩档内**。
# 于是 ``PRIORITY`` 里的 50 和 10 不再代表"一个比另一个急"，只代表"同档内的次序"；
# ⚠️ 别拿两条不同档的 ``PRIORITY`` 比大小，那样的比较没有定义。
#
# **为什么要单开一张表**：仲裁层（``_pick`` / ``_queued_ready``）和通道层
# （``push_message(priority=...)``）说的是同一件事 —— 这句话多急。判定散在两处
# 就会漂：迟早一句"结算"被一句"装填完成"顶掉，而且现场复现不出来（事件只活一帧）。
#
# 分档依据是"玩家下一秒要不要改动作"，不是"事件多不多"：
#   * ``critical`` —— 局面已经变了：不改动作就吃亏，或这局已经结束
#     （阵亡 / 结算 / 着火 / 血线告急）。一帧只该说一条，别的不许抢。
#   * ``warning`` —— 战况与战术信息：战果、受伤、被压制、时间/人数/落后这类提醒。
#     该说，但晚一帧说依然成立。
#   * ``info`` —— 机制回执与开场白（装填好了 / 火灭了 / 开打了）。
#     有别的可念就先念别的，垫底。
#
# **未登记的 id 默认 ``warning``**（见 ``DEFAULT_LEVEL``）：老版本 mod 发来一个
# 新事件 id 时，宁可当"普通战况"说出来，也不要抛异常 —— 少一句话是产品问题，
# 抛异常把整帧吞掉是整个插件哑火。加新事件 id 请顺手补进 ``EVENT_LEVELS``。
LEVEL_CRITICAL = "critical"
LEVEL_WARNING = "warning"
LEVEL_INFO = "info"
# 由急到缓（顺序有意义：判"更高档"时按索引比，别自己再排一份）。
LEVELS: tuple[str, ...] = (LEVEL_CRITICAL, LEVEL_WARNING, LEVEL_INFO)
DEFAULT_LEVEL = LEVEL_WARNING

# event_id → 档位。**全部 35 个 id 一个不落**（mod 真发的 + 派生层合成的 + 开场白）。
# 按 critical / warning / info 分组排列；组内顺序无意义，只为好读，别据此推断急缓
# ——组内急缓看 ``PRIORITY``。数量由 ``test_event_levels`` 逐档锁死（多一个少一个都红）。
#
# v2.12 / US-003 补登最后 4 个 id（``fire_out`` / ``module_damaged`` / ``crew_dead`` /
# ``ammo_low``）：它们在 ``data/phrases.json`` 里本来就有话术（实测 23 个事件 id），
# ``TYPE_COOLDOWN_S`` 里也有冷却，只是 US-002 建表时漏了档位 —— 漏档等于它们只能吃
# ``DEFAULT_LEVEL``（warning），"火灭了"这种回执就永远轮不到 info 的空闲档。
EVENT_LEVELS: dict[str, str] = {
    # ---------------------------------------------------------------- critical
    "you_died": LEVEL_CRITICAL,      # 我这台没了（**每次阵亡一条**：重生模式一局可能多条）
    "battle_end": LEVEL_CRITICAL,    # 结算：事件只活一帧，被压过就永远没有第二次
    "on_fire": LEVEL_CRITICAL,       # 着火：不处理就烧完
    "hp_critical": LEVEL_CRITICAL,   # 派生层：血线告急（每局一次额度，走 _refund）
    # v2.68：击杀是玩家刚打出来的战果，不能跟普通提示抢 30 秒窗；档位提到 critical，
    # 档内位次 34（见 PRIORITY），低于 on_fire(40) / you_died(50)，高于 hp_critical(33)。
    "you_killed": LEVEL_CRITICAL,
    # ----------------------------------------------------------------- warning
    "you_respawned": LEVEL_WARNING,  # 重生回来了，可以再打
    # v2.33：我造成的伤害（``you_shot`` 一梭子合并后的一句）。和战果同档，但档内位次
    # 压在 ``you_killed`` 之下（击毁那句已经含战果，别再补一句伤害）——
    # 见 ``PRIORITY["you_shot"]``。
    "you_shot": LEVEL_WARNING,
    # v2.52：蓄力齐射（mod v1.62 `you_fired.salvo` 的派生事件）。和 you_shot 同档，
    # 档内位次 **24** —— 夹在 ``mode_switched``(15) 与 ``you_shot``(26) 之间：
    # 齐射是战果（必须压过"你切了模式"这种提示），但同一帧真有一梭 ``you_shot``
    # 三层计数时让位（那一句信息量更大）。
    "you_salvo": LEVEL_WARNING,
    "enemy_killed": LEVEL_WARNING,   # 敌方少人（含队友战果）
    "you_assisted": LEVEL_WARNING,   # 协助计数
    # v2.70：引信换弹回执（mod 新事件 ``you_fuze``，payload ``{kind, value}``）——
    # 玩家自己按的机制回执，和 ``mech_boost`` / ``mode_switched`` 同族，所以归 warning。
    # 只有 damage / pen 两句，表外 ``kind`` 一个字都不说（不报错）。
    "you_fuze": LEVEL_WARNING,
    # v2.71：校炮系统回执（mod 新事件 ``you_shell_params``，payload ``{from, to}``）——
    # 和 ``mech_boost`` / ``mode_switched`` 同一族（玩家自己按的机制切换，不是战况），
    # 所以同样归 warning；档内位次也放在模式切换那一档（见 ``PRIORITY``）。
    # 只有四个 subtype 四句，表外 ``to`` 一个字都不说（不报错）。
    "you_shell_params": LEVEL_WARNING,
    "ally_killed": LEVEL_WARNING,    # 我方少人
    "you_damaged": LEVEL_WARNING,    # 掉血（同一炮常和 you_hit 同帧）
    "you_hit": LEVEL_WARNING,        # 受击方位："往哪边躲"是战术，不是局面
    "suppressed": LEVEL_WARNING,     # 被夹击（30 秒冷却 + 每局 3 次）
    "enemy_low": LEVEL_WARNING,      # 收尾提醒
    "time_low": LEVEL_WARNING,       # 时间告急
    # v2.23 / M3：前线/整局倒计时（t_left 驱动的 3 个档位）。和 time_low 同档 ——
    # 两者互斥（time_left 在就不看 t_left），不会在同一局里抢位置。
    "countdown": LEVEL_WARNING,
    "team_behind": LEVEL_WARNING,    # 落后提醒
    # v2.25 / M4：装填细分（弹鼓/自动装填机的 4 个档位）。和 reload_done 一样是
    # "自己车的机制回执"，但它是**边沿**、且有"最后一发/鼓空了"这种需要立刻改动作的
    # 提醒，所以按 warning 排（晚一帧说依然成立，但比机制回执更该听见）。
    "reload_detail": LEVEL_WARNING,
    "mode_switched": LEVEL_WARNING,  # 玩家自己按的机制切换（不是战况）
    # v2.60：助推回执（mod 新事件 ``mech_boost``）—— 和 ``mode_switched`` 同一族
    # （玩家自己按的、不是战况），所以同样归 warning；抖动/去重自己另算一层。
    "mech_boost": LEVEL_WARNING,
    # v2.62：过热两档（派生：``me.heat`` 的边沿；A = 到顶、C = 凉回来）。
    # 同样是"自己车的机制回执"，但它是**可以等**的信息（链路约 15 秒），
    # 所以档内位次压在战况之下（见 PRIORITY）。
    "mech_heat_overheated": LEVEL_WARNING,
    "mech_heat_cooled": LEVEL_WARNING,
    # v2.12 / US-003 补登：mod 真发、phrases.json 里有话术的三个战损/弹药提醒。
    # 都不是"下一秒不改动作就吃亏"，但都比机制回执急 —— 所以是 warning，不抢 critical。
    "module_damaged": LEVEL_WARNING,  # 部件被打坏（15 秒冷却，同一部位不会连着报）
    "crew_dead": LEVEL_WARNING,       # 车组减员（15 秒冷却）
    "ammo_low": LEVEL_WARNING,        # 弹药见底（20 秒冷却，够低频）
    # -------------------------------------------------------------------- info
    "reload_done": LEVEL_INFO,       # 最高频，垫底：有别的可念就先念别的
    "fire_cleared": LEVEL_INFO,      # 松口气
    "battle_start": LEVEL_INFO,      # 开场白（同帧有阵亡时让位给 critical）
    # v2.12 / US-003 补登：火灭了是"松口气"的机制回执，和 fire_cleared 同档。
    "fire_out": LEVEL_INFO,          # 火全灭（mod 事件，与派生 fire_cleared 同一件事）
    # v1.30 / US-005 新增：人数差播报（派生层合成）。它是**报点**，不是战果也不是危险，
    # 所以按 info 档排 —— 真有击杀/阵亡/结算时一个字都不抢。
    "team_numbers": LEVEL_INFO,
    # v2.18 / C4 新增：二阶静默的陪伴句（派生层合成）。它**不依赖任何战况**，也不评价
    # 战局 —— 所以只能垫底：有装填/火灭/人数这类真回执时一律让位。
    "idle_company": LEVEL_INFO,
    # v2.72：红外搜索与跟踪系统就绪（mod 新事件 ``you_sight_ready``，**空 payload** ``{}``）——
    # 它是"这机制现在能用了"的机制回执，不是战况，所以归 info（规格 #2）；
    # 档内位次只比 ``idle_company`` 高一位（见 ``PRIORITY``），⛔ 不压过开场句 / 装填 /
    # 火灭，更不压任何 warning / critical（``you_killed`` / ``you_died`` 一帧都不让）。
    # 只播"就绪"：⛔ 不播开始扫描、不播结束/冷却（TTS 约 15 s 延迟，播"开始"时可能已扫完）。
    "you_sight_ready": LEVEL_INFO,
}

# 档位 → 通道层数值。**只为"跨档可比"而存在**：宿主侧 ``push_message(priority=...)``
# 只认一个数字，所以三档必须定死成一个数（90 / 50 / 10，越大越急）。
# 三档之间故意留大间隔：将来要插"介于两档之间"的东西不用挪动已有数值。
# ⚠️ 通道层**只许**从这里取（``LEVEL_PRIORITY[EVENT_LEVELS[event_id]]``，未登记 id
# 用 ``DEFAULT_LEVEL``），别在别处硬编码 90/50/10 —— 两处各写一份就是两个真相。
LEVEL_PRIORITY: dict[str, int] = {
    LEVEL_CRITICAL: 90,
    LEVEL_WARNING: 50,
    LEVEL_INFO: 10,
}


# 档内排序：数字越大越优先。**作用域只有同一档**（v2.12 起跨档由 EVENT_LEVELS 决定，
# 不同档的两条不再比这个数）。同帧多事件时先看档、档内再看这个数，其余视为已消费。
PRIORITY: dict[str, int] = {
    "you_died": 50,
    "on_fire": 40,
    "you_respawned": 35,
    # ↓ 以下 6 个 id 由**派生层**从状态字段合成（见 DERIVED_EVENT_IDS），不是 mod 事件。
    # 血线告急：得马上改打法，比任何战果都急；但不能压过阵亡/着火。
    "hp_critical": 33,
    # v2.68（2026-11-22 真局两次被 speech_burst 吞）：击杀提到 critical 档内 34 ——
    # 语义 = **战果比血线先出口**（34 > hp_critical 33），但低于 on_fire(40) / you_died(50)。
    # 只改优先级与 30 秒窗豁免，单局总量、队列、TTL、LATEST_WINS 一个字节不动。
    "you_killed": 34,
    # 我造成的伤害（v2.33）：作者拍板"比装填播报高、比击毁播报低" ——
    # 所以夹在 ``you_killed``(30) 之下、``reload_detail``(11) 之上。
    # 同 tick 与 ``you_killed`` 撞车时由 ``_pick`` 按这个数分胜负：击毁赢，伤害那句
    # **直接丢**（不进队列）—— 击毁话术本身就报了战果，再补一句伤害是重复。
    "you_shot": 26,
    # 蓄力齐射（v2.52）：夹在 mode_switched(15) 与 you_shot(26) 之间 —— 齐射是战果，
    # 不许被"你切了模式"顶掉；但同一帧真有整梭 you_shot 时让它先说（信息量更大）。
    "you_salvo": 24,
    # 敌方少人（含队友战果）：低于 you_killed，真有自己击杀时先念自己的。
    "enemy_killed": 28,
    "you_assisted": 25,
    # 引信换弹（v2.70，mod 事件 you_fuze）：与 ``you_assisted`` 同档 25 —— 都是"刚发生的
    # 机制回执"。同帧让位给 ``you_shot``(26) / ``enemy_killed``(28) / 击杀(34)，但压过
    # ``you_salvo``(24) / ``mode_switched``(15) / ``you_hit``(13)；跨档时 critical（死亡/
    # 击杀/结算）永远优先。同值并列时先到先得（``_pick`` 只在 ``>`` 时替换）。
    "you_fuze": 25,
    # 受击方向（v2.4，mod 事件 you_hit）：同一炮会**同时**送来 ``you_hit`` 和
    # ``you_damaged``，两条挤在同一帧里，所以"念哪个"是真问题。方向比"还剩多少血"
    # 可操作（往哪边躲立刻有用），排在掉血之上；但仍然远低于战果/阵亡/着火。
    "you_hit": 13,
    # 战斗模式切换（v2.4，mod 事件 mode_switched）：玩家自己按的，不是战况，
    # 只是机制提示；压在"被盯上了"（16）之下、"火灭/装填"之上。
    "mode_switched": 15,
    # 助推回执（v2.60，mod 事件 mech_boost）：和 mode_switched 同一位次 —— 都是
    # "我自己按的机制"，谁也不该压过战况；同帧并存时按到达顺序先到先得。
    "mech_boost": 15,
    # 校炮系统回执（v2.71，mod 事件 you_shell_params）：**与模式切换同一档 15**
    # （规格 #2：放在 mode_switched / mech_switch 那一档）。它和 mech_boost 一样是
    # "我自己按的机制"，⛔ 不许压过任何战况；同帧并存时同样先到先得（``_pick`` 只在
    # ``>`` 时替换）。跨档时 critical（``you_killed`` 34 / ``you_died`` 50 / 结算）永远优先 ——
    # 这正满足规格"低于击杀/死亡"。
    "you_shell_params": 15,
    # 过热两档（v2.62，派生 mech_heat_*）：档内 12 —— 比"最后一发"（11）高一点、
    # 比"挨了一下"（13）低。口径是"**可以等**"：被战况/装填顶掉就按现有规则丢弃，
    # ⛔ 不许为它动队列语义（它自己另有"每局 ≤2 句 + A/C 之间 ≥10 s"两道闸）。
    "mech_heat_overheated": 12,
    "mech_heat_cooled": 12,
    # 我方少人：坏消息排在自己战果之后，别盖掉高光。
    "ally_killed": 18,
    # 被压制是提醒不是战果；同帧有结算（20）时让结算先说。
    "suppressed": 16,
    # 火灭属于"松口气"，排在结算/战果之后。
    "fire_cleared": 14,
    # 装填细分（v2.25 / M4）：warning 档里垫底 —— "最后一发/鼓空了"值得说，但任何
    # 战况（受击/击杀/落后/时钟）都该排在它前面。档内数字 11 只和 warning 档比。
    "reload_detail": 11,
    # 装填完成最高频（每十几秒就可能一次），垫底：有别的可念就先念别的。
    "reload_done": 12,
    # 人数差播报（v1.30 / US-005）：info 档里也排最后 —— 它是"报点"，不是战果。
    "team_numbers": 9,
    # 二阶静默（v2.18 / C4）：info 档里也排最后（比人数报点还低），它是最不值钱的一句，
    # 任何真回执（装填/火灭/开场白）在同帧都能把它顶掉。
    "idle_company": 8,
    # 红外搜索就绪（v2.72，mod 事件 you_sight_ready）：规格 #2 的口径是「放在
    # ``idle_company`` 那一档之上、``you_shot``(26) 之下」。取 **9** —— info 档里只比
    # ``idle_company``(8) 高一位（与 ``team_numbers``(9) 并列；同帧按到达顺序先到先得，
    # mod 事件排在派生事件前面，所以就绪句先出口，人数报点下一帧还能自己补）。
    # ⛔ 刻意**不取** 10 / 11：``battle_start`` 没有 PRIORITY 条目、取 ``DEFAULT_PRIORITY``(10)，
    # 取 10 会让"就绪句先到"的那一帧把开场句顶掉（开场一局只有一次，顶掉就永远没有），
    # 取 11 更是稳赢它；``reload_done``(12) / ``fire_cleared``(14) 是"马上能打/火灭了"
    # 的回执，同样该排在它前面。跨档时 critical（``you_killed`` 34 / ``you_died`` 50 /
    # ``battle_end`` 20）永远优先 —— 这正满足规格"不打断 critical"。
    "you_sight_ready": 9,
    # 收尾提醒（v2.4 派生层）：**压在战况计数之下**——对面掉到 2 台的那一帧通常
    # 就是"干掉一个"的那一帧，击杀确认必须先说（那是玩家刚干的事）。收尾这句
    # 不排队、也不在检测时扣额度，所以下一帧条件还在，它会自己补上。
    "enemy_low": 17,
    # 时间告急（v2.4 派生层）：一局一次的时钟闸，比"我方少人"重要（打不完就白打），
    # 但**必须低于 battle_end(20)** —— 结算走 GAP_BYPASS，一旦被更高的 id 压过，
    # 那一局就再也没有结算播报了（事件只活一帧）。同理也不抢"自己击毁"。
    "time_low": 19,
    # 倒计时三档（v2.23 / M3）：和 time_low 同为"时钟闸"，取同一个档内位次；两条链路
    # 互斥（time_left 在 → 只走 time_low），不存在同帧比自己。同样必须低于 battle_end(20)。
    "countdown": 19,
    # 落后提醒（v2.4 派生层）：坏消息，但比"我方少了一个"这种即时边沿更宏观、
    # 更新更慢；同样压在 battle_end 之下。
    "team_behind": 17,
    "battle_end": 20,
}
DEFAULT_PRIORITY = 10

# 能突破全局最小间隔的事件：一局最多一次的"锚点"。
# 事件只存活一帧（写端下一帧就把 events 清空），被间隔闸拦下就**永远没有
# 第二次机会**；而结算/阵亡又恰恰最可能紧跟在上一句话之后（打完最后一炮就结束）。
# 每局各只一次，绕开间隔不会造成刷屏。
#
# v2.12 / US-003：**"绕开 min_gap"这件事本身已经交给 critical 档 + ``interrupt_enabled``
# 开关**（不再按 id 逐个开特权），这个常量保留下来干两件更窄的事：
#   ① 它标记"这一帧的叙事翻篇" —— critical 直发时**只有这两个 id 会清空延迟队列**
#      （排队的战况话术作废、额度还回去）；别的 critical（着火 / 血线告急）只插队，
#      不砸掉玩家已经该听到的那句；
#   ② 它是"事件只活一帧、绝不能丢"的锚点清单 —— 关掉打断时它俩照样**进队列**
#      （``_enqueue(force=True)`` 无视 ``DEFERRABLE``），只是不再插队。
# 既有用例断言这个常量非空且恰好是 critical 档的子集，别删、别改成员。
GAP_BYPASS = frozenset({"battle_end", "you_died"})

# v2.68：**只免 30 秒滑动窗、不免单局总量**的 id。
# 击杀是玩家刚干成的战果（2026-11-22 真局两次 `drop you_killed reason=speech_burst`），
# 已经在 critical 档拿到直发资格；这里再把窗闸摘掉，句数仍照常计入 `_speak_times`。
# ⛔ 不改队列语义 / PENDING_MAX / TTL / LATEST_WINS，也不扩大成"所有 critical"。
BURST_WINDOW_EXEMPT = frozenset({"you_killed"})

# 死后静默窗里**仍然放行**的 id（v2.28）：只有结算。
# 结算是这一局的落点，晚几秒说依然成立，而且它自己就走 ``GAP_BYPASS``（不会被
# min_gap 拦）；把结算一起挡掉的后果很实在 —— 阵亡后 6 秒内结束的局会一句结算都没有。
DEATH_QUIET_BYPASS = frozenset({"battle_end"})

# 被全局间隔拦下时"排队等下一次机会"的事件（稀有高光）。
# 直接丢的话玩家会觉得"我明明击毁了，它没反应"；排队只会把这句话推迟几秒。
# ``you_damaged`` 也排队，但语义不同：同类排队只保留**最新**一条（血量话术要说
# "现在剩多少"，报一条过期的血线毫无意义 —— 2026-10-28 实机：93% 之后直接 44%）。
# ``you_assisted``（v2.2）同理：连续协助只念最新那句"攒到多少"，中间过程没人关心。
# v2.3 的派生战况（``enemy_killed`` / ``ally_killed``）也排队：它们是**边沿**事件，
# 状态一变就再也不会出现第二次，直接丢就成了"队友打掉两个它没反应"。
# ``suppressed`` 也是边沿（30 秒冷却 + 每局 3 次），丢了就真没了；它的文本不带
# 数字，晚几秒说依然成立。
# v2.4 把派生的 ``hp_critical`` 从 GAP_BYPASS 挪到这里（间隔闸从 8 秒降到 2 秒，
# 排队+时效已经能保证它在两秒内说出来）。走队列的好处是它**可以被排队覆盖**：
# 真要没说出来，额度会还回去（见 ``_refund``），不会白白烧掉"每局一次"。
DEFERRABLE = frozenset(
    {
        "you_killed",
        "you_damaged",
        "you_assisted",
        "enemy_killed",
        "ally_killed",
        "suppressed",
        "hp_critical",
        # v2.52：齐射。它自己还有一条"队列空 → 可越过 min_gap"的搭车豁免
        # （见 ``Arbiter._announce`` 前的 warning 分支），这里进 DEFERRABLE 是为了
        # **队列非空**（别的句子还压着）那一种情形：排到后面补说，而不是丢。
        "you_salvo",
        # v2.62：过热 A/C 两档 —— "可以等"的机制回执，走**正常排队**（时效 4 秒），
        # 被更高优先级顶掉照旧丢弃。⛔ 队列的其余语义（上限/时效/LATEST_WINS）一个字节没动。
        "mech_heat_overheated",
        "mech_heat_cooled",
    }
)

# 排队时"只保留最新"的同类：新的一条直接顶掉旧的。
# 战况计数只有最新那一条还有意义，排队的旧值一过期就是错的（和血线同理）。
# v2.52：连续齐射同理 —— 只念最新那一发，旧的那句已经过期。
LATEST_WINS = frozenset({"you_damaged", "you_assisted", "enemy_killed", "ally_killed", "you_salvo"})

# "每局一次"的额度（v2.4）：这些 id 一旦说出来就算用掉，**没说出来要还回去**。
# 2026-11-01 实机的教训是反过来的：额度在"触发"那一刻就烧掉，被排队覆盖/过期就
# 白白没有了 —— "血不多了"整局再也不会响。
QUOTA_EVENT_IDS = frozenset({"hp_critical"})

# 排队时效（秒）：被间隔拦下的句子最多等这么久，过了就扔（旧消息没价值）。
# 默认间隔 2 秒时正好是 4 秒；间隔调大时按 ``min_gap + TTL/2`` 放宽，
# 否则"间隔 8 秒 + 时效 4 秒"等于排了也白排。
PENDING_TTL_S = 4.0
# 队列上限：同帧/连击的瞬时堆积最多三条，再多就是噪声。
PENDING_MAX = 3

# v2.54（2026-11-22 01:32 真机 Vz.71 T 机关炮拆梭）：**闸 C —— 弹夹还在掉就不许收口**。# 现场：一梭 64 发打成 `fired=16 total=220` + `fired=38 total=458` 两句（实际 678 伤），
# 因为静态表 `short_reload_s=0.05`（理论整梭 3.75s）比真机节奏（~0.1s/发、实际 6.4s）快，
# 时间先到 → 强行收口；而闸 A（`clip_now == 0`）和闸 B（`clip_eta`）都覆盖不了
# "弹夹还在持续下降"这个事实（机关炮 `clip_eta` 常为 None/0）。
# 取值依据：插件 `wot_poll` **每 1s** 采样一次弹夹 → 1.8 = 1.0 采样间隔 + 0.6 余量 + 抖动。
# ⚠️ 它**只**用于"弹夹还在掉时不许收口"，不参与任何其它口径（发数、命中归属、话术都不读）。
CLIP_DROP_HOLD_S = 1.8

# ---- v2.55（作者 2026-11-22 01:5x）：「低效整梭」单独一档话术 ----
# 现状问题：整梭话术是中性陈述，「五发四中一穿，320。」和「五发三中三穿，2250。」语气一模一样，
# 听不出这梭子打废了；机关炮整梭全跳（`pens == 0`）更是**完全没有声音**（`autocannon_no_damage`）。
# 判据本身写在 ``Arbiter._render_fire_burst``（纯整数，无浮点）；这里只放"每局上限"，
# 精神同 P12（空梭分级）：同一个梗连着念太多遍就不是陪伴了。
# ⚠️ 计数器只在**真正说出口**时推进（``_commit`` 里按 ``_rendered_tier`` 记账），
# 被预算/同档顶掉的候选不计数 —— 否则"没说出来"也把额度烧了。
# 取值 5（2026-11-22 13:36~13:39 LTC II 训练房实测）：一个 10 发弹夹拆成两段 5 发爆发，
# 四梭 5/5/1/185、5/3/1/225、5/2/1/209、5/5/1/174 前 3 梭都对、第 4 梭被旧值 3 静默
# （`drop you_shot reason=clip_low_eff_capped`）→ 作者拍板放宽到 5（第 6 梭才闭嘴）。
CLIP_LOW_EFF_MAX_PER_BATTLE = 5      # clip_low_pen / clip_low_hit **共用**这一个计数器
AUTO_ALL_RICOCHET_MAX_PER_BATTLE = 2  # auto_all_ricochet 单独计数
AUTO_ALL_RICOCHET_MIN_FIRED = 10     # 机关炮 < 10 发算"点射"，不触发「一梭全跳了。」


# 同类事件冷却（秒）。全局最小间隔另由构造参数 ``min_gap_s`` 控制。
#
# ⚠️ **0.0 = 不做时间防抖**（``_type_ready`` 恒真），只给"身份唯一、绝不许丢"的边沿事件用。
# ``you_died`` 就是这一类（v2.14 / 2026-11-01 实机）：
#   * 阵亡是**边沿**，一局死几次就得说几次（巴比伦那类重生模式一局死 2~3 次）；
#   * 旧的 10 秒时间闸是 ``_pick`` 里**唯一**还能把 critical 静默丢掉的出口，而它按
#     **时间**判重、不按**身份**：第二次真阵亡只要落在 10 秒内就被吞掉，那一帧顺势
#     去补说队列里那句旧的（"协助伤害攒到…"）—— 玩家听到旧话、阵亡没播。
#     实测复现见 ``tests/test_death_never_dropped.py``（8.5 秒处的第二死）；
#   * 防复读改由**身份**负责：``_pick`` 用写端 payload 的 ``deaths``（"第几次阵亡"）
#     去重，同一次阵亡重复投递仍然只说一遍。时间闸做不到这件事（它既会吞真阵亡，
#     也拦不住换了 seq 的重复投递）。
TYPE_COOLDOWN_S: dict[str, float] = {
    "battle_start": 20.0,
    "you_killed": 4.0,
    "you_died": 0.0,
    "you_respawned": 5.0,
    "on_fire": 15.0,
    "fire_out": 10.0,
    "you_damaged": 12.0,
    "you_assisted": 15.0,
    # 引信换弹（v2.70，mod 事件 you_fuze）：**同类 15 秒**，两种 kind 共用 —— 这条闸
    # 按**事件 id** 判，所以 damage → pen 的连按也算同类（同一发换弹只说一句）。
    # 到顶另有每局 6 句硬闸（``FUZE_MAX_PER_BATTLE``），两道互不替代。
    "you_fuze": 15.0,
    # 校炮系统（v2.71，mod 事件 you_shell_params）：**同类 15 秒**，四个 subtype 共用 ——
    # 与 ``you_fuze`` 同一条口径：这条闸按**事件 id** 判，所以 straight_armor → screen
    # 的连按也算同类（一次校炮动作只说一句）。到顶另有每局 6 句硬闸
    # （``SHELL_PARAMS_MAX_PER_BATTLE``），两道互不替代。
    "you_shell_params": 15.0,
    # 红外搜索就绪（v2.72，mod 事件 you_sight_ready）：**同类 5 秒** —— 规格 #2 的口径。
    # mod 侧一次就绪只发一条（``0→1`` 部署完成 / ``4→1`` 冷却结束，停在 1 态不重复发），
    # 插件这条闸只做防重投递/防抖动，所以比 v2.70/v2.71 的 15 秒短得多；
    # 到顶另有每局 6 句硬闸（``SIGHT_READY_MAX_PER_BATTLE``），两道互不替代。
    "you_sight_ready": 5.0,
    # 受击方向（v2.4，mod 事件 you_hit）：一炮一条，挨打密集时会连着来。8 秒是
    # "同一片方向连着挨两下只说一次"的量；再长会漏掉"换了方向"这种真信息。
    "you_hit": 8.0,
    # 战斗模式切换（v2.4，mod 事件 mode_switched）：写端只报**人工**切换（自动液压
    # 不发，见 DATA_PROTOCOL #5 v1.20），本来就低频；5 秒只是防抖。
    "mode_switched": 20.0,
    # 助推回执（v2.60，mod 事件 mech_boost）：**不做时间防抖**（0.0）。
    # 密度控制全在自己的抖动窗（``MECH_BOOST_JITTER_S = 1.5``）+ 局内同文本去重上：
    # 这里若给 10 秒默认冷却，可充能车（BZ-79）"开了 → 收了 → 又开了"的第二轮
    # 会被按 id 的时间闸整个吞掉 —— 那是这条事件最该说清的动作。
    "mech_boost": 0.0,
    "module_damaged": 15.0,
    "crew_dead": 15.0,
    "ammo_low": 20.0,
    "battle_end": 10.0,
}

# 前线模式（``mode_kind == "frontline"``，mod v1.38 的新取值）的队伍事件冷却。
#
# 前线是 30v30 + 每人可复活多次（预备队最多 2 台、每 5 分钟 +1），一局轻松 20+ 分钟；
# 击杀/损失几乎连续发生。沿用标准局的 4 秒冷却 = 每 4 秒念一句"干掉一个 / 少了一个"，
# 实机就是刷屏。25 秒约等于"每半分钟最多一句"：战况的明显转折仍然听得见，但不再
# 追着每一台车念。
#
# ⚠️ 只覆盖 ``TEAM_EVENT_IDS``（``enemy_killed`` / ``ally_killed``）；标准局、未知
# ``mode_kind``、老 mod（没有这个键）一律走 ``DERIVED_COOLDOWN_S`` 的原值 ——
# standard 的行为一个字节都不许变（见 ``Arbiter._effective_cooldown``）。
FRONTLINE_TEAM_COOLDOWN_S = 25.0

DEFAULT_COOLDOWN_S = 10.0

# 事件 payload 里允许被读的键。加键必须先想清楚"屏幕上看得见吗"。
# ``health``/``max_health``/``delta`` 都是自己车的血量（屏幕左下角血条上的数字），
# v1.9 起写端会带上；读到就直接说具体数字，比"还剩 96% 的血"有用得多。
# ``n``/``left`` 只由派生层自己合成（自家战况计数，屏幕右上角就看得见），mod 从不发。
PAYLOAD_ALLOWED_KEYS = frozenset(
    {
        "map",
        "vehicle",
        "ratio_after",
        "total",
        "health",
        "max_health",
        "delta",
        "n",
        "left",
        # 受击粗方位（v2.4，``you_hit``）：屏幕上本来就有那个受击指示箭头，
        # 八格方位是它显示的同一件事。**绝不**放行 attacker/attacker_vehicle/he。
        # v2.22 / M1：``yaw``（弧度，世界系敌→我）+ ``hull_yaw``（受击那一刻的车体朝向）
        # 是算**相对车体**方位必须的输入（HIT_DIRECTION.md #5）；``yaw_deg`` 只在
        # ``yaw`` 不是数字时兜底。三个键都是"自己车/自己受到的攻击"，不是敌方情报。
        "yaw",
        "yaw_deg",
        "hull_yaw",
        # ---- v1.30 / US-001：``battle_end`` 的 15 键战果（协议 #5.3）----
        # 全是**结算面板上本人看得见**的数：胜负、击杀、本人伤害、战斗秒数、双方存活。
        # ``src``（来源表）是给真机标定用的对象，不是标量 → 被下面"只收标量"的
        # 规则挡掉，读端一个字都不念它。
        "result",
        "kills",
        "dmg_dealt_total",
        "battle_seconds",
        "ally_alive",
        "ally_total",
        "hits_taken",
        "blocked_count",
        "shots_fired",
        # ---- v1.30 / US-003：``you_killed`` 的累计伤害（协议 #5.2）----
        "dmg_acc",
        # ---- v1.30 / US-005：人数差档位（派生事件，双方人数在记分板上可见）----
        # 只放行"档位名 + 两边的整数人数 + 差值"；敌方位置/血量/车型一个都不在此列。
        "tier",
        "ally",
        "enemy",
        "diff",
        # ---- v2.20 / P3：断带/断轮 + 机制分档（协议 #5.1b / #5.4）----
        # ``crits`` 是官方回调的原始位掩码（自己车受到的模块伤害），
        # ``crits_count`` 是同一 (attacker, 设备集合) 的 3s burst 序号。
        # ``crits_devices`` 是 list[str]（设备名），单独走下面的"列表键"白名单。
        "crits",
        "crits_count",
        # ``mode_switched.mech``：六值，来源是客户端声明（#5.4），不是车名猜的。
        "mech",
        # ---- v2.68（mod v1.70）：三态模式/攻城亚型的零硬编码判据 ----
        # ``from_state`` / ``to_state`` = 真终态（0 行军 / 2 战斗 / 4 碉堡，忽略过渡态）；
        # ``siege_kind`` = turbine / pillbox / siege（客户端组件与音效声明，不是车名）。
        # 缺字段（老 mod）时渲染层必须回退到现有 on/off 两态，⛔ 不许 KeyError。
        "from_state",
        "to_state",
        "siege_kind",
        # ---- v2.60：``mech_boost`` 的两个必读键（协议 #5.5）----
        # ``state`` = "on"/"off"（字符串，不是布尔 —— 布尔会在 ``_allowed_payload`` 里
        # 被当数字丢掉，这里显式收字符串）；``uses_left`` = 屏幕上那个剩余次数（限次车
        # 才有，``None``/缺失一律"不提次数"，⛔ 绝不拿 0 顶替）。
        # ⛔ ``source`` **故意不放行**：它只是 mod 侧的来源标记，不进任何一句台词，
        # 多放一个键就等于给"以后顺手念出来"开了口子（白名单口径见本节开头）。
        "state",
        "uses_left",
        # ---- v2.36：开火序列的三层计数（派生事件 ``you_shot`` 的新形状）----
        # ``fired`` = 这一梭开了几发 / ``hit`` = 命中未穿 / ``pen`` = 击穿。
        # 三个都是"我自己开了几炮、中了几发"的己方事实，不含任何敌方字段。
        "fired",
        "hit",
        "pen",
        # ``victims`` / ``span_s`` 只给 ``speak`` 行的尾巴用（v2.34 起就在 payload 里，
        # 但渲染层一直没放行 —— 它们不进话术，这里放行只是为了让 ``_shot_suffix`` 之外的
        # 读端（用例/排障）拿到原值；⛔ 绝不进任何一句话术模板）。
        "victims",
        "span_s",
        # v2.53：本梭开梭时定死的**弹夹容量**（"单发命中未穿"播报豁免的唯一判据）。
        # 是自己车的弹夹大小（屏幕上就看得见），不是敌方情报。
        "clip_capacity",
        # ---- v2.70：``you_fuze`` 的两个必读键（mod 新事件，协议 ``{kind, value}``）----
        # ``kind`` = ``"damage"`` / ``"pen"`` —— 选句的唯一判据，表外值整条静默；
        # ``value`` = 写端原样整数。⛔ **不进任何一句台词**：两句文案本来一个数字都没有
        # （规格：不要解释单位）；放行只是让排障/用例能拿到原值，绝不念出来。
        "kind",
        "value",
        # ---- v2.71：``you_shell_params`` 的两个必读键（mod 新事件，协议 ``{from, to}``）----
        # ``to`` = 目标 subtype，**选句的唯一判据**（straight_armor / angled_armor /
        # screen / noscreen 四值，表外一律整条静默）；``from`` = 原 subtype，只用于
        # "``from == to`` 就不说"这一条同态去重。
        # ⛔ 两个都**原样字符串、不做解释**（规格 #1：不要解释 subtype）：不大小写归一、
        # 不去空格、不映射成人话；两句文案里也没有任何槽位接它们。
        "from",
        "to",
    }
)

# 白名单里的**列表**键：只收"非空字符串列表"（例如 ``crits_devices``）。
# 其它对象/嵌套 dict 一律丢弃，防止把整个 payload 塞进话术。
PAYLOAD_ALLOWED_LIST_KEYS = frozenset({"crits_devices"})

# 白名单里的**布尔**键单独一张表：默认 ``_allowed_payload`` 会把 bool 一律丢掉
# （防止 True 被当成数字 1），但这两个键本身语义就是布尔，读端要的就是真假。
PAYLOAD_ALLOWED_BOOL_KEYS = frozenset(
    {
        # 跳弹/未击穿（有受击、无掉血）：屏幕上会闪"未击穿"，念一句不算泄密。
        "blocked",
        # 战斗模式切换后的档位（``mode_switched`` 的派生布尔，见 DATA_PROTOCOL #5）。
        "activated",
        # v1.30 / US-003：``you_killed`` 的两个"死因"布尔（协议 #5.2）。
        # ⚠️ 本轮写端**恒给 null**（没有确凿来源），所以这里放行的是"键"，不是"结论"：
        # 读到 null 就走普通档，绝不把"不知道"当成 false 来说。
        "was_fire",
        "was_ammo",
        # v2.36：这条派生 ``you_shot`` 是"开火序列收口"（三层计数），不是 v2.33 的逐发合并。
        # 渲染层靠它分流到 ``_render_fire_burst``；也靠它拿"整梭"的预算优先权。
        "fire_burst",
        # v2.46：本梭的车是「小口径机关炮」（判据 ``clip_params.is_autocannon``）。
        # 渲染层据此整梭只报总伤害（「一梭糊了 N。」），不报发数/中/穿。
        "autocannon",
        # v2.51：这一次是**蓄力齐射**（mod v1.62 的 ``you_fired.salvo``）。
        # 渲染层据此走 ``salvo_hit`` / ``salvo_miss`` 两档，**不套**整梭三层计数
        # （两管一起打只回一条 ``you_fired``，``中 > 发`` 天然成立）。
        "salvo",
        # v2.69：副武器 `you_shot` 在 `no_fire_seq` 时的降级合成标记（模板 coax_rocket）。
        "coax_rocket",
    }
)
_MAX_TEXT_FIELD = 40

# 去重表有界，防止一局打太久内存慢慢涨。
MAX_SEEN = 512

# ----------------------------------------------------------------- 派生层（v2.3）
# mod 只发**原始事实**（开打/掉血/击毁/阵亡…）；下面这九个语义事件由插件从
# ``Frame`` 的**状态字段**推导出来，喂进同一套 _pick/_gap/_type/_commit 流程。
#
# 合成事件**不参与 event.seq 去重**：它们带自己的自增 seq（只当渲染种子），并且
# 从不进入 ``frame.events``，所以永远不会污染 ``_max_event_seq`` 的重启判定
# —— 否则一条合成 seq 就能把"数据端重启"判成永真，插件立刻哑巴。
# 边沿去重靠各 detector 自己的基线（见 ``_derive``），另有一张有界
# ``_derived_seen`` 兜"同一帧重复调用"。
DERIVED_EVENT_IDS = frozenset(
    {
        "reload_done",
        "hp_critical",
        "enemy_killed",
        "ally_killed",
        "fire_cleared",
        "suppressed",
        # ---- v2.4：整局层面的三个提醒（对面快清完了 / 时间不多了 / 我们落后了）----
        "enemy_low",
        "time_low",
        "team_behind",
        # ---- v2.23 / M3：前线/整局倒计时（t_left 推导值驱动的 120/60/30 三档）----
        "countdown",
        # ---- v1.30 / US-005：人数差档位播报（6 档 + 波次降级）----
        "team_numbers",
        # ---- v2.18 / C4：二阶静默的陪伴句（不依赖任何战况，只报"我在"）----
        "idle_company",
        # ---- v2.25 / M4：装填细分（弹鼓 / 自动装填机；读 me.gun 只读字段）----
        "reload_detail",
        # ---- v2.33：我造成的伤害（**派生层合成**，一梭子一句）----
        # ⚠️ mod 也发同名的 ``you_shot`` 事件，但那条**只进 burst 缓存、绝不直接渲染**
        # （``_absorb_shots`` 按 victim_id 合并，静默满 ``BURST_GAP_S`` 才由本条目出口）。
        # 所以这个 id 只有**一个**出口形状：``{n, total}``；原始 ``{victim_id, dmg}`` 不播。
        YOU_SHOT_EVENT_ID,
        # ---- v2.52：蓄力齐射（由开火序列收口时 ``salvo=True`` 派生；独立 id、
        # 独立优先级 24、独立话术两档 hit/miss）----
        YOU_SALVO_EVENT_ID,
        # ---- v2.62：过热两档（``me.heat`` 的边沿；A = 到顶、C = 凉回来）----
        # ⛔ 不做 80%/90% 临界预警：链路实测约 15 秒，预警说出来时早就过了（作者拍板）。
        "mech_heat_overheated",
        "mech_heat_cooled",
    }
)

# 派生事件自己的同类冷却。**故意不并进 TYPE_COOLDOWN_S**：那张表是"mod 真发的
# 事件 id"清单，``test_every_template_is_free_of_forbidden_words`` 会逐条渲染它，
# 而派生事件只靠状态变化产生，拿一个没有状态的帧去渲染必然为空。
DERIVED_COOLDOWN_S: dict[str, float] = {
    "reload_done": 10.0,
    "hp_critical": 10.0,
    # 队伍事件（enemy_killed / ally_killed）：标准局 4.0 秒；前线模式（30v30 复活局）
    # 由 ``FRONTLINE_TEAM_COOLDOWN_S`` 在运行时覆盖成 25 秒 —— 见 ``_effective_cooldown``。
    "enemy_killed": 4.0,
    "ally_killed": 4.0,
    "fire_cleared": 10.0,
    "suppressed": 30.0,
    # ---- v2.4：整局层面三个提醒的冷却 ----
    # 这三个**真正的闸是每局上限**（1/1/2 次），冷却只做防抖，所以给得很小：
    # 给成 30 秒的话，"让位给战况计数后重试"会被自己的冷却挡住，一局就少说一次。
    "enemy_low": 5.0,
    "time_low": 5.0,
    "team_behind": 5.0,
    # 倒计时三档（v2.23 / M3）：**真正的闸是"每档一局一次" + 总上限 3 句**，冷却只做
    # 防抖（给成 30 秒的话，被别的句子顶掉之后这一档就再也补不上了）。5 秒和 time_low
    # 同一个量级：下一帧还在同一档里，就能接着试。
    "countdown": 5.0,
    # 人数差播报（v1.30 / US-005）：v2.46 起补一条**同类冷却 15 秒**。
    # 之前这里是 0.0（只靠 ``idle_fill_s`` + ``_numbers_should_speak`` 的 3 秒防抖）；
    # 作者 2026-11-15 拍板"补同类冷却 15 秒"：人数报点是 info 档，3 秒防抖挡不住
    # "刚说完就又换一档"的连播，而人数变化本身没有实时价值。
    # ⚠️ 代价（已知、已记录）：优势↔劣势**翻转**在 15 秒内会被这条同类冷却压掉
    # （``_derive`` 已经推进了 ``_numbers_tier``，这一档不会再补说）。要恢复"翻转必说"
    # 就得给翻转留豁免 —— 那是产品决定，本版按规格原样加冷却。
    "team_numbers": 15.0,
    # 二阶静默（v2.18 / C4）：一局只一次（靠 ``_deep_used`` 锁），**不用**时间冷却 ——
    # 时间冷却会和"等 idle_deep_s 才允许开口"叠成两层闸，把唯一一次机会再削掉。
    "idle_company": 0.0,
    # 装填细分（v2.25 / M4）：**不用同类冷却** —— 防抖口径是八档**共用**一条 10 秒冷却
    # （v2.30 起；见 ``_reload_detail_block_reason``）。若在这里给 10 秒，它按
    # **事件 id** 判，会把"最后一发"后面紧跟着的"鼓空了"一起吞掉（两档不是同一条闸）。
    "reload_detail": 0.0,
    # 伤害播报（v2.33）：v2.73 起 **同类 20 秒**（作者 2026-11-28 拍板）。
    # 现场：黑岩局 6 分 47 秒说了 21 段（``you_shot`` 每梭一句）→ 太密；口径是
    # **降频、照旧出声**，不是改成气泡、也不是累计播报。整类一档：击穿 / 未击穿 /
    # 连发都算同一类（这条闸按**事件 id** 判，本来就不分档）。
    # ⚠️ 这不是"防抖"而是**真正的密度闸**：20 秒内的第二梭直接丢、不排队
    # （沿用 v2.33 的"实时，过时信息没有价值"口径；丢时留 ``type_cooldown(剩…s)``）。
    # 另一道闸是比例门槛（``YOU_SHOT_ALPHA_RATIO``，唯一落点在 ``Arbiter._pick``），
    # 两道互不替代：比例门槛只拦"打穿但伤害太小"，20 秒冷却管**所有** ``you_shot``。
    YOU_SHOT_EVENT_ID: 20.0,
    # 蓄力齐射（v2.52，派生事件）：防抖 = 全局最小间隔（2.0s）。两发齐射相隔 1s
    # 只念一条 —— 它是高光句，连着说两遍就是复读。
    # ⚠️ 必须放这张表、不许塞 ``TYPE_COOLDOWN_S``：那张表是"mod 真发的事件"清单，
    # 派生事件混进去会让逐条模板扫描拿空帧渲染（v2.52 自己的坑，已踩过）。
    YOU_SALVO_EVENT_ID: 2.0,
    # 过热两档（v2.62，派生）：**不用同类冷却**（0.0）—— 真正的闸是"每局各 ≤2 句" +
    # "A/C 之间 ≥10 秒"（``HEAT_LINE_GAP_S``），两道都在 detector 里按**跨 id** 判。
    # 若在这里给 10 秒，它按单 id 判，会把"过热 → 凉回来"这一对里的第二句吞掉。
    "mech_heat_overheated": 0.0,
    "mech_heat_cooled": 0.0,
}

# 判定阈值。全是"屏幕上看得见的事实"，不含任何敌方信息。
RELOAD_READY = 0.99          # 装填条满（写端 0..1，末位抖动很常见，别卡 1.0）
HP_CRITICAL = 0.25           # 血线告急
HP_REARM = 0.35              # 回到这以上才允许再报一次"血不多了"
SUPPRESS_WINDOW_S = 6.0      # 被压制的观察窗
SUPPRESS_MIN_HITS = 2        # 窗内至少挨两下
SUPPRESS_SPREAD_DEG = 60.0   # 两个来弹方向夹角（**度**）超过这个才叫"被夹"
SUPPRESS_MIN_DROP = 0.1      # 且窗内至少掉 10% 血
SUPPRESS_MAX_PER_BATTLE = 3  # 每局最多念三次"被盯上了"
# v2.24：判据日志最多列几个来弹方向（``yaws=[90.0, 260.0]``，1 位小数）。
SUPPRESS_LOG_YAWS = 4
HIT_SAMPLES = 8              # 受击样本环大小（固定，4Hz 里不做任何增长式分配）
MAX_DERIVED_SEEN = 64        # 合成事件去重表（只兜重复帧）
_EPS = 1e-9                  # 0.9 - 0.8 在 float 里是 0.09999999999999998

# 决策日志默认开关（v2.15 / P0）。**默认开**：出事时才有得复盘；配置层
# ``settings.DEFAULT_DEBUG_LOG`` 与它同值，``[neko_wot] debug_log = false`` 可关掉。
DEFAULT_DEBUG_LOG = True
# ``seen`` 只对这几个 id 逐条打：写端 ``events`` 是 16 条**滑动窗口**，每 250ms 把同一批
# 事件重发一遍 —— 非锚点逐条打会在一秒内刷几十行，把真信号淹掉。锚点（阵亡/结算）被
# 当成"已见过"才是真事故（一句必须说的话被去重吃掉），所以只有它们值得一行。
SEEN_LOG_IDS = frozenset({"you_died", "battle_end"})

# ============================================================ v2.18 / P1 陪伴四件套
#
# 路线图 `docs/COMPANION_ROADMAP.md` #3 的 C1/C2/C3/C4/C8。**不新增"播什么"的敌方情报**，
# 只在既有事件上补"说得更像人"：结算复盘分档 / 本地战绩记忆 / 连败关怀 / 二阶静默 /
# 全局话术预算。所有开关的默认值都在 `settings.py`（更安静的那一档），这里只放常量与阈值。

# ---- C1 复盘分档（判据只许用结算数据 + 本机历史）----
RECAP_CARRY_KILLS = 3          # win 且 kills ≥ 3 → 夸战果
RECAP_SHORT_BATTLE_S = 180     # lose 且 battle_seconds < 180 → 短局安慰
RECAP_AVG_MIN_BATTLES = 3      # "高于本车历史均伤"至少要有 3 局同车样本

# ---- C3 连败 / 连胜关怀 ----
STREAK_LEN = 3                 # 最近 3 局结果相同才触发
STREAK_COOLDOWN_S = 30 * 60.0  # 同类（连败/连胜各自）30 分钟内只说一次

# ---- C8 全局话术预算 ----
# 滑动窗长度。配置层不再单开一个键（`settings.SPEECH_BURST_WINDOW_S` 是同一把尺子）：
# 窗和上限拆成两个键就会出现"窗 5 秒 + 上限 3 句"这种自相矛盾的配置。
SPEECH_BURST_WINDOW_S = 30.0

# ============================================================ v2.19 / P2 C5~C7
#
# 路线图 `docs/COMPANION_ROADMAP.md` #3 的 C5/C6/C7。仍然**零协议变更**：
# 只消费既有的 `you_damaged.delta / me.max_health`、`you_hit.blocked`、
# `team.ally_alive / enemy_alive`、`battle_start` + 本机 C2 账本。

# ---- C5 受击反应分档 ----
# 分档依据**只有一个**：这一下的面值掉血 / 自己车的最大血量。
# 阈值是产品口径（路线图 #3 C5），别在别处再写一份。
HIT_REACTION_HEAVY_RATIO = 0.25     # quiet（默认）：≥25% → 重话术
HIT_REACTION_CRITICAL_RATIO = 0.50  # quiet（默认）：≥50% → critical 档
# full 档只是“更敏感”（阈值下移），密度上限与 quiet 完全一样。
HIT_REACTION_FULL_HEAVY_RATIO = 0.15
HIT_REACTION_FULL_CRITICAL_RATIO = 0.35
# 受这两条事件驱动（`you_hit.blocked` 也算一次受击，但不算掉血面值）。
HIT_REACTION_EVENT_IDS = frozenset({"you_damaged", "you_hit"})
# 同类冷却 15 秒 / 单局 8 句：C5 **自己再算一层**，不指望 C8 的 40 句兜底。
# v2.65（2026-11-22 20:0x 作者真机）：**15 → 30 秒**。现场犀牛训练房 3 分钟内 5 句受击
# （19:59:13 / 19:59:28 / 20:00:00 / 20:02:52 / 20:03:02，「正前方挨了一下。」「右边挨了一下。」…）
# —— 太密。`you_hit` / `you_damaged` 共用这一条，⛔ 只改数值、不改分档/合并/单局 8 句的口径；
# 合并句那条「15 秒内 ≥3 下」是**另一个**窗口（`HIT_MERGE_WINDOW_S`），本单没动。
HIT_REACTION_COOLDOWN_S = 30.0

# v2.65：换弹种边沿的**补偿窗**（秒）。真机 2026-11-22 20:03:02 犀牛现场：
# mod.log 同一帧是 `shell=HEAT clip=0/3 loading=True`，但写端在**换弹种那一帧**
# `reloading` 还是 False（装填下一帧才起）→ `_reload_detail_step` 判不出 shell_changed，
# 基线又被无条件推进成新弹种 → 整次换弹种消失（只剩 T2 / 什么都不说）。
# 取值 0.6s ≈ 2 帧（写端 4Hz tick）：弹种变了而没在装 → 先记 pending，等装填真的起来，
# 窗口一到还没起来就丢弃并留 `shell_swap_pending_expired` trace。
# ⛔ 只放宽**弹种边沿**这一条；clip 记账 / T2 / 其它档一律不动。
SHELL_SWAP_LATCH_S = 0.6
HIT_REACTION_MAX_PER_BATTLE = 8
# 连续挨打合并：15 秒内 ≥3 次（任意档）→ 合并成一句，不逐发喊。
HIT_REACTION_MERGE_WINDOW_S = 15.0
HIT_REACTION_MERGE_HITS = 3
# 受击时间环的大小：最多留 16 个时间戳（4Hz 下 15 秒窗最多 60 帧，但真正的
# “挨打”远少于帧数；16 足够判断“≥3 次”且不随战斗时长增长）。
HIT_REACTION_BURST_SAMPLES = 16

# ---- C6 劣势/残局安抚细分 ----
# 差值 = 敌方存活 - 我方存活。三档每档每局最多一次；旧单句模式仍用
# ``TEAM_BEHIND_MAX_PER_BATTLE``（2 次），分档模式只在“档位继续变差”时开口，
# 所以最多 3 句且不会重复同一档。
TEAM_BEHIND_TIER_MILD = "mild"        # 差 1~2：轻描淡写
TEAM_BEHIND_TIER_BIG = "big"          # 差 ≥3：沉一点，但不劝战术
TEAM_BEHIND_TIER_ENDGAME = "endgame"  # 我方极少且对方明显多：只陪、不评价
TEAM_BEHIND_TIERS: tuple[str, ...] = (
    TEAM_BEHIND_TIER_MILD,
    TEAM_BEHIND_TIER_BIG,
    TEAM_BEHIND_TIER_ENDGAME,
)
TEAM_BEHIND_TIER_MAX_PER_BATTLE = len(TEAM_BEHIND_TIERS)
TEAM_BEHIND_ENDGAME_ALLY = 2          # 我方存活 ≤2 才算“残局”
TEAM_BEHIND_ENDGAME_DIFF = 3          # 且敌方比我方多 ≥3

# ---- C7 开场人格化 ----
# 同一台车至少要有这么多局历史，才配说“本车均伤”（样本太少等于编）。
BATTLE_START_VEHICLE_MIN_BATTLES = 3


# ============================================================ v2.70 引信换弹（you_fuze）
#
# mod 新事件 ``you_fuze``，payload 两键（``value`` 是**原样整数，不解释单位**）::
#
#     {"kind": "damage" | "pen", "value": <int>}
#
# 文案（作者 2026-11-23 22:4x 定稿，**逐字照抄，不许改写**）：
#   * ``damage`` —— 「引信换了，下一发更疼。」
#   * ``pen``    —— 「上一发没穿，这发加穿深。」
# ⛔ 表外 ``kind``（缺键 / 别的字符串 / 数字 / 布尔）**一个字都不说**，也不报错 ——
#    只留一行 ``drop you_fuze reason=unknown_kind(...)`` 供排障。
# ⛔ ``value`` 不参与任何判据、不进任何台词（不换算、不解释单位）。
#
# 密度：同类冷却 15 秒（``TYPE_COOLDOWN_S``，复用既有类型冷却机制 —— 按 event id 判，
# 两种 kind 共用）+ 每局 6 句封顶（``FUZE_MAX_PER_BATTLE``）。封顶只在**真说出口**时
# 计数（``_commit``），到顶后**静默丢弃**，整局只打一行 ``fuze cap hit``。
# ⛔ 不新增队列语义：走既有的 ``min_gap_s`` / 优先级 / 预算那一套（``DEFERRABLE`` 与
# ``LATEST_WINS`` 都不进 —— 这条事件不会排队，也就没有"只留最新"这回事）。
FUZE_EVENT_ID = "you_fuze"
# 认得的 kind（顺序 = 文档/用例里的枚举顺序，不参与选句）。
FUZE_KINDS: tuple[str, ...] = ("damage", "pen")
# 每局最多说几句（两种 kind **共用**这一个额度；换局归零）。
FUZE_MAX_PER_BATTLE = 6


# ============================================ v2.71 校炮系统（you_shell_params）
#
# mod 新事件 ``you_shell_params``（Pz.70-120 校炮系统），payload 两键，**原样字符串**::
#
#     {"from": "<subtype>", "to": "<subtype>"}
#
# 文案（作者 2026-11-28 02:1x 定稿，**逐字照抄，不许改写**），按 ``to`` 分派：
#   * ``straight_armor`` —— 「切常规了，专打垂直装甲。」
#   * ``angled_armor``   —— 「校炮了，专打倾斜装甲。」
#   * ``screen``         —— 「校炮了，能啃间隙装甲。」
#   * ``noscreen``       —— 「切常规了，打不带间隙的。」
# ⛔ ``to`` 是空串或其它值 → **忽略**（不播、不报错），只留一行
#    ``drop you_shell_params reason=unknown_subtype(...)`` 供排障。
# ⛔ ``from == to`` → **忽略**（状态没变，说了等于复读），只留 ``reason=same_subtype``。
# ⛔ 两个 subtype 都**原样比对**：不做大小写归一、不去空格、不解释成人话。
#    文案里也没有任何槽位接它们 —— 它们只决定"说哪一句"。
#
# 密度：同类冷却 15 秒（``TYPE_COOLDOWN_S``，复用既有类型冷却机制 —— 按 event id 判，
# 四个 subtype 共用）+ 每局 6 句封顶（``SHELL_PARAMS_MAX_PER_BATTLE``）。封顶只在
# **真说出口**时计数（``_commit``），到顶后**静默丢弃**，整局只打一行
# ``shell_params cap hit``。
# ⛔ 不新增队列语义：走既有的 ``min_gap_s`` / 优先级 / 预算那一套，四个 subtype 都是
#    "边沿回执"（状态一变才有下一条），因此不进 ``DEFERRABLE`` / ``LATEST_WINS``。
SHELL_PARAMS_EVENT_ID = "you_shell_params"
# 认得的 subtype（顺序 = ``to`` 的四个取值，也是文档/用例里的枚举顺序）。
SHELL_PARAMS_SUBTYPES: tuple[str, ...] = (
    "straight_armor",
    "angled_armor",
    "screen",
    "noscreen",
)
# 每局最多说几句（四个 subtype **共用**这一个额度；换局归零）。
SHELL_PARAMS_MAX_PER_BATTLE = 6


# ====================================== v2.72 红外搜索就绪（you_sight_ready）
#
# mod 新事件 ``you_sight_ready``（WZ-219 的「红外搜索与跟踪系统」，机制键 ``irst``，
# 官方组件名 ``SightPointerComponent``），**空 payload** ``{}``。只在系统**进入可用态**
# （状态机 ``state == 1``）时发一条：``0→1``（战斗开始部署完成）与 ``4→1``（冷却结束
# 再就绪）各一次，停在 1 态不重复发。
# ⛔ **只播"就绪"**：不播开始扫描（state 3）、不播结束/冷却（state 4）—— 插件 → TTS
#    链路实测约 15 秒延迟，播"开始"时扫描可能已经结束（作者 2026-11-28 拍板）。
#
# 文案（作者 2026-11-28 13:3x 定稿，**逐字照抄，不许改写**）：
#   「红外搜索就绪，随时能开。」
# ⛔ 与官方机制名对齐（官方名：**红外搜索与跟踪系统**）—— 不许改写成"扫描"。
# ⛔ payload 一个键都不读（就是空 ``{}``）：渲染层不看任何字段，只说这一句；
#    也没有任何事件字段进台词（``PAYLOAD_ALLOWED_KEYS`` 不为它加键）。
#
# 密度：同类冷却 **5 秒**（``TYPE_COOLDOWN_S``，复用既有类型冷却机制 —— 按 event id 判）
# + **每局 6 句封顶**（``SIGHT_READY_MAX_PER_BATTLE``）。封顶只在**真说出口**时计数
# （``_commit``），到顶后**静默丢弃**，整局只打一行 ``sight_ready cap hit``。
# mod 侧自己也限每局 ≤6 条；插件这一侧按规格**再算一遍** —— 写端的上限挡不住重投递、
# 多路投递和热重载后的重放（同 v2.70 / v2.71 的口径）。
# ⛔ 不新增队列语义：走既有的 ``min_gap_s`` / info 空闲闸 / 话术预算那一套。它**不进**
#    ``DEFERRABLE``（info 档被拦本来就是直接丢、不排队，进了也只是躺着）**也不进**
#    ``LATEST_WINS``（不排队就没有"只留最新"这回事）；既有闸（含 ``you_assisted`` 的
#    3 s 平铺静默）一个字节都没动。
SIGHT_READY_EVENT_ID = "you_sight_ready"
# 每局最多说几句（换局归零；额度只按"说出口"计数，被冷却/预算挡下的不烧额度）。
SIGHT_READY_MAX_PER_BATTLE = 6
