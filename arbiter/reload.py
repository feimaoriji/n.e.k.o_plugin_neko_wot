# 纯函数/纯数据，无状态；Arbiter 仍是唯一状态持有者
"""装填细分（M4）：GunState / 弹鼓分型 / reload_detail 边沿与 trace。

S2 拆分：本模块**不持有任何状态**（没有模块级可变全局、没有计时器）；
方法以 ``self`` 显式接收 :class:`~.Arbiter` 实例，状态仍只有 ``Arbiter`` 一份。
"""

from __future__ import annotations

import math
from typing import Any, NamedTuple

from ..state_reader import Frame
from ._values import _as_count, _as_number, _own_state_gate
from .config_speech import SHELL_SWAP_LATCH_S
from .derive import _is_battle_period


def _fire_interrupt_enabled() -> bool:
    """S2：这个总闸的**唯一一份**在 ``arbiter/__init__.py``。

    本模块不能 ``from . import X``（包还在初始化 → 循环 import），所以调用点按包属性
    动态读 —— 与拆分前"读同一个模块全局"语义一致：排障时把
    ``arbiter.RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED`` 置位仍然生效（用例也这么 patch）。
    """
    from . import RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED as enabled

    return enabled


# ============================================================ v2.25 / M4 装填细分
#
# 数据源**只有一个**：``state.me.gun``（只读字段，**自己车**的炮/弹鼓状态）。
# v1.48 定稿字段（全部实测过，字段名由 mod 侧定死，读端不改名、不做别名表；
# 读不到就是 ``None``，**不猜**）：
#
#   {
#     "shell_type":  "AP"/"APCR"/"HE"/"HEAT"/"HESH"（读不到 null）,
#     "clip_now":    int（鼓内**已装**发数 = 客户端 quantityInClip，读不到 null）,
#     "clip_size":   int（鼓容量，读不到 null）,
#     "autoreloader": bool,
#     "next_eta":    float（★ 枪机/循环装填剩余秒，getGunReloadingState().getTimeLeft()）,
#     "next_total":  float（★ 这一枪机循环的整段时长，getActualValue()）,
#     "clip_eta":    float（★ 下一发**补进弹夹**的剩余秒，getPartiallyReloadingClipState().getTimeLeft()）,
#     "clip_total":  float（★ 整夹补满那一段的整段时长，getActualValue()）,
#     "etas":        null（⛔ 已废弃 v1.48：恒 null。读端**一个字节都不读**，只为兼容留键）,
#     "reloading":   bool
#   }
#
# v2.50 追加一个只读键（mod v1.60 起；老 mod 没有 → ``None``，⛔ 不猜）：
#
#   "quick_shell_swap": bool|null   ← True = 这一次换弹种走爆发装填（直觉）快装
#
#   客户端真值在 ``Vehicle.quickShellChangerIsActive``（只读 property）：满弹夹换弹种时
#   客户端把它翻成 True，装填 23.1s → 5.5s（2026-11-10 20:40 T57 毒刺真机）。读端只用它
#   **选话术档位**（``shell_swap_quick`` vs ``shell_swap``），不进任何时间判读。
#
# v2.27 判读口径（2026-11-08 14:17–14:19 回放 Rhino 实测，**不许自己重推**）：
#
#   ① ``clip_now`` 就是"已装发数"：弹夹计数在 ``clip_eta`` **归零那一刻 +1**；
#   ② ``next_eta`` 是**枪机循环**（Rhino 恒 ~4.0s，决定"还能不能马上再打"），
#      **不是补弹时间** —— ⛔ 对弹夹车它进不了任何播报/判读；
#   ③ ``clip_eta`` 才是"下一发补进弹夹还要多久"（Rhino 13.2~14.5s，随 boost 变）。
#
#   ⇒ 弹夹车（``autoreloader is True`` 或 ``clip_size >= 2``）：下一发 = ``clip_eta``；
#     ``clip_eta`` 读不到就**不报时间**（宁缺勿错，⛔ 绝不拿 ``next_eta`` 顶替）。
#     普通单发车（``clip_size`` 为 1 / None 且不是自动装填机）：``next_eta`` 就是下一发。
#   口径集中在 :class:`GunState`（``next_round_eta`` / ``eta_src``）—— 别在别处再抄一份。
#
# ⛔ 只读 ``me.gun``：读敌方状态是硬约束（和 ``me.reload_ratio`` / ``me.health_ratio``
# 同一条口径 —— 观战/回放里 ``me`` 永远是被观察的"自己车"，本模块不碰 ``team``）。
# ⛔ 老版本 mod **没有 me.gun**：整块静默（字段缺失 / 是 null / 类型不对一律不猜），
# 且只在**首次**缺字段时打一行 INFO —— 绝不每帧刷 warning（4Hz 下那就是刷屏）。
#
# 出声条件（两道，缺一不可）：
#   ① ``me.gun`` 是 dict；
#   ② ``autoreloader is True`` **或** ``clip_size >= 2`` —— 普通单发车一声不出。
#
# v2.28：mod v1.49 给 ``me.gun`` 补了两个**只读**键（弹鼓分型），本版把它们读进
# :class:`GunState`，只服务于「开火打断装填」那三个新档位：
#
#   "drum":       {"shape": "rising"|"falling"|"flat"|"unknown",
#                  "revert": float|null,        ← 这一发会不会把正在补的那发退回
#                  "boost": {"fraction":…, "start":…, "residue":…}|null}
#   "boost_ready": bool|null
#
# ⛔ 一个字节都不许猜：老 mod 没有这两个键 → 四个字段全 ``None``，走 ``interrupt_unknown``
# 或不进这一支；⛔ 拿 ``flat`` / ``0`` / ``False`` 顶替"读不到"，等于替 mod 编事实。
DRUM_SHAPES = frozenset({"rising", "falling", "flat", "unknown"})


class GunState(NamedTuple):
    """v2.27：``me.gun`` 的**只读读数**（v1.48 定稿字段）+ 判读口径。

    只做两件事：把脏值一律读成 ``None``（不转型、不猜），以及回答
    "**下一发补进弹夹还要多久**"。⛔ 这里没有 ``etas``：v1.48 起它恒 ``null``、
    读端一个字节都不读（兼容只体现在"键还在、我们不读"）。

    v2.28 / 弹鼓分型（mod v1.49 新增的两个键，**全部只读、缺失即 ``None``**）：

    * ``drum`` = ``{shape, revert, boost}`` —— ``shape`` ∈ :data:`DRUM_SHAPES`，
      ``revert`` 是 float|null，``boost`` 是 ``{fraction, start, residue}``|null；
    * ``boost_ready`` = bool|null。

    ⛔ 这四个字段**只用来选话术档位**（见 :func:`_reload_interrupt_tier_for`），
    不进任何播报文本、不参与时间判读、也不许拿默认值顶替"读不到"。
    """

    shell_type: str | None
    clip_now: int | None
    clip_size: int | None
    autoreloader: bool
    # ``next_eta`` / ``next_total`` 是**枪机循环**（getGunReloadingState），不是补弹时间。
    next_eta: float | None
    next_total: float | None
    # ``clip_eta`` / ``clip_total`` 是**下一发补进弹夹**（getPartiallyReloadingClipState）。
    clip_eta: float | None
    clip_total: float | None
    reloading: bool
    # ---- v2.28：弹鼓分型（mod v1.49；老 mod 一律 None，⛔ 不猜）----
    drum_shape: str | None = None
    drum_revert: float | None = None
    drum_boost: dict[str, Any] | None = None
    boost_ready: bool | None = None
    # ---- v2.50：爆发装填（直觉）快装标记（mod v1.60；True = 这一次换弹种走快装）----
    # 老 mod 没有这个键 → None（"不知道"不是 False，⛔ 不许当 True 也不许当 False 断言）。
    quick_shell_swap: bool | None = None

    @property
    def swap_is_quick(self) -> bool:
        """这一次换弹种是不是**快装**（只认写端明确说的 ``True``）。

        ``False`` / ``None``（老 mod、脏值）一律当"不是快装" → 走原来的 ``shell_swap``
        慢装档，行为与 v2.49 一个字节不差。
        """
        return self.quick_shell_swap is True

    @property
    def drum(self) -> bool:
        """弹夹车（自动装填机或弹鼓）：``autoreloader is True`` **或** ``clip_size >= 2``。

        和 ``_reload_detail_step`` 的出声总闸同一个判据 —— 单发车（``clip_size`` 为 1/None
        且不是自动装填机）不按弹夹口径判读。
        """
        if self.autoreloader:
            return True
        return self.clip_size is not None and self.clip_size >= 2

    @property
    def eta_src(self) -> str:
        """这一辆车的"下一发"读的是哪个字段（日志 ``src=`` 用，永远是二选一）。"""
        return "clip_eta" if self.drum else "next_eta"

    @property
    def next_round_eta(self) -> float | None:
        """**下一发补进弹夹还要多久**（秒；``None`` = 读不到，宁可不报）。

        弹夹车**只认 ``clip_eta``**：它读不到就返回 ``None`` —— ⛔ 绝不拿 ``next_eta``
        顶替（那是枪机循环，Rhino 上只有 ~4s，说出来就是假信息）。
        普通单发车的枪机循环 == 下一发，所以直接用 ``next_eta``（v2.25 及以前的原语义）。
        """
        return self.clip_eta if self.drum else self.next_eta


def gun_state_from(raw: object) -> GunState | None:
    """``me.gun`` → :class:`GunState`；不是 dict（老 mod / 该车读不到）→ ``None``。

    数值字段只收"非 bool 的有限数字且 ≥0"：字符串 ``"2"`` / ``true`` / ``NaN`` / 负数
    一律读成 ``None``（脏值不是事实，绝不转型、绝不 clamp 成 0）。

    v2.28：``drum`` 里的 ``shape`` / ``revert`` / ``boost`` 与顶层 ``boost_ready``
    同样"读不到就是 ``None``"—— 老 mod 没有这两个键，**不许**用 ``flat`` / ``0`` /
    ``False`` 顶替（那会把"不知道"说成"没有补偿"）。
    """
    if not isinstance(raw, dict):
        return None
    return GunState(
        shell_type=_reload_shell_type(raw.get("shell_type")),
        clip_now=_as_count(raw.get("clip_now")),
        clip_size=_as_count(raw.get("clip_size")),
        autoreloader=raw.get("autoreloader") is True,
        next_eta=_as_seconds(raw.get("next_eta")),
        next_total=_as_seconds(raw.get("next_total")),
        clip_eta=_as_seconds(raw.get("clip_eta")),
        clip_total=_as_seconds(raw.get("clip_total")),
        reloading=raw.get("reloading") is True,
        drum_shape=_drum_shape(raw.get("drum")),
        drum_revert=_drum_revert(raw.get("drum")),
        drum_boost=_drum_boost(raw.get("drum")),
        boost_ready=_as_tristate_bool(raw.get("boost_ready")),
        quick_shell_swap=_as_tristate_bool(raw.get("quick_shell_swap")),
    )


def _as_seconds(value: object) -> float | None:
    """秒数字段（``me.gun`` 的 eta/total 四件套）：脏值一律 ``None``，不转型不猜。

    mod 侧写端已经 clamp ≥0；读端再挡一次**负数 / NaN / Inf / bool / 字符串** ——
    负的"剩余秒"尤其危险：会被当成"已经归零"，于是"刚打完没补"被误判成"补满了"。
    """
    number = _as_number(value)
    if number is None:
        return None
    seconds = float(number)
    if not math.isfinite(seconds) or seconds < 0.0:
        return None
    return seconds


def _as_tristate_bool(value: object) -> bool | None:
    """真布尔三态：``True`` / ``False`` 原样，其余（缺键 / ``None`` / 0 / "true"）→ ``None``。"""
    if value is True:
        return True
    if value is False:
        return False
    return None


def _trace_text(value: object) -> str:
    """``reload trace`` 行里的一个字段值（元组展开成 ``(a,b,c)``，bool/None 原样）。

    * 元组 → ``(3,4,True)``（不换行、不加空格，字段多时也短）；
    * ``None`` → ``None``（读不到就是读不到，⛔ 不印成 0 / False）；
    * 其余 → ``str(value)``（数字、已经 repr 过的字符串都原样）。
    """
    if isinstance(value, bool):
        return "True" if value else "False"
    if value is None:
        return "None"
    if isinstance(value, tuple):
        return "(" + ",".join(_trace_text(item) for item in value) + ")"
    return str(value)


def _reload_shell_type(value: object) -> str | None:
    """``me.gun.shell_type`` → 规整后的字符串（``None`` = 读不到）。

    只做大小写/首尾空白归一：``ap`` 和 ``AP`` 是同一个弹种，归一之后不会因为写端
    大小写变化而误报"换弹种"。不是字符串 / 空串 → ``None``（不猜）。
    """
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    return text[:16] or None


def _reload_full_edge(prev_now: int, clip_now: int, clip_size: int) -> bool:
    """「鼓补满」的**边沿**：``clip_size >= 2`` 且 ``clip_now`` 从 <size 走到 ==size。

    只管计数（纯边沿），"这一发到底补到位没有"由 ``_reload_detail_tier_for`` 用
    ``clip_eta`` 再判一道（v2.27 闸门）。
    """
    return clip_size >= 2 and prev_now < clip_size and clip_now == clip_size


def _reload_detail_tier_for(
    prev_now: int,
    clip_now: int,
    clip_size: int,
    *,
    reloading: bool,
    prev_shell: str | None,
    shell: str | None,
    clip_eta: float | None = None,
) -> str | None:
    """M4 的**边沿**档位判定（纯函数，**只看自己车的字段**；T2 不在这里）。

    全部是边沿，且"值不合法"一律不猜：

    * ``last_round``：``clip_size >= 2`` 且 ``prev_now > 1 → clip_now == 1``
      （从 2 掉到 1、或一次连射从 3 掉到 1 都算"只剩最后一发"）；
    * ``drum_full``：``clip_size >= 2`` 且 ``prev_now < clip_size → clip_now == clip_size``
      （一次装填周期只发一次：停在满弹状态不会每帧重复）。v2.27 再叠一道**到位闸**：
      ``clip_eta`` 必须已经收干净（``None`` 或 ``≤ RELOAD_DETAIL_FULL_CLIP_ETA_MAX_S``）——
      计数刚到满、补弹还没到位时**不报**（否则"刚打完"会被说成"装满了"）。
      边沿到了但闸没过 → 返回 ``None``（静默），也不往下判 ``shell_swap``；
    * ``shell_swap``：``shell_type`` 变了且 ``reloading is True``（换弹种必然重新装，
      但只有写端明确说"正在装"时才算，避免把"切弹种预览"当成换弹）。

    ``drum_empty`` 是**状态**不是边沿（鼓空着会持续到补弹开始），由
    ``_reload_detail_step`` 用 ``_reload_empty_latched`` 处理，别在这里再加一份。
    """
    if clip_size >= 2 and prev_now > 1 and clip_now == 1:
        return RELOAD_DETAIL_TIER_LAST
    if _reload_full_edge(prev_now, clip_now, clip_size):
        if clip_eta is None or clip_eta <= RELOAD_DETAIL_FULL_CLIP_ETA_MAX_S:
            return RELOAD_DETAIL_TIER_FULL
        # 计数满了但补弹还没到位（v2.27）：宁可不报，也不说"装满了"。
        return None
    if prev_shell is not None and shell is not None and shell != prev_shell and reloading:
        return RELOAD_DETAIL_TIER_SWAP
    return None


def _reload_interrupt_tier_for(
    prev_reloading: bool | None,
    prev_now: int,
    prev_size: int,
    clip_now: int,
    state: GunState,
) -> str | None:
    """v2.28：**补弹过程中又开炮**的档位判定（纯函数，只看自己车的字段）。

    边沿（三个条件缺一不可，规格 v2.28 定死）：

    1. ``prev_reloading is True`` —— 上一帧写端还说"正在装"；
    2. ``prev_now < prev_size`` —— 上一帧鼓没满（所以"正在装"是在补弹，而不是空转）；
    3. ``clip_now == prev_now - 1`` —— 这一帧鼓里正好少一发 = 开了一炮。

    ⇒ 这一炮是在补弹过程中打出去的，装填被打断了。档位只按 ``drum`` / ``boost_ready``
    的**事实**分型（⛔ 不评价、不建议、不报秒）：

    * 有补偿（``drum.boost is not None`` 或 ``boost_ready is True``）→ ``interrupt_boost``；
      **两轴同时存在时 boost 优先** —— 有补偿是更完整的那个事实；
    * 没补偿（``drum.revert == 1.0``：这一发把正在补的那发退回去了）→ ``interrupt_revert``；
    * 两轴都读不到（``drum`` 缺 / 老 mod，或 boost、revert 都是 ``null``）→
      ``interrupt_unknown``。⛔ 不许把"读不到"说成"没有补偿"（那是替 mod 编事实）。

    边界一律"不猜就不算"：``prev_reloading`` 为 ``None``（首帧 / 上一帧没有 ``me.gun``）
    或不为 ``True`` → ``None``（不是这一档）。``revert`` 只认**恰好 1.0**：0.5 这种
    中间值没有语义（不知道退几发），当作读不到。
    """
    if prev_reloading is not True:
        return None
    if prev_now >= prev_size:
        return None
    if clip_now != prev_now - 1:
        return None
    if state.drum_boost is not None or state.boost_ready is True:
        return RELOAD_DETAIL_TIER_INTERRUPT_BOOST
    if state.drum_revert == 1.0:
        return RELOAD_DETAIL_TIER_INTERRUPT_REVERT
    return RELOAD_DETAIL_TIER_INTERRUPT_UNKNOWN


def _drum_field(drum: object, key: str) -> object:
    """``me.gun.drum`` 里的一个子键；``drum`` 不是 dict / 缺键 → ``None``（不猜）。"""
    if not isinstance(drum, dict):
        return None
    return drum.get(key)


def _drum_shape(drum: object) -> str | None:
    """``drum.shape`` → :data:`DRUM_SHAPES` 四个值之一；其余（含缺键、大小写脏值）→ ``None``。

    ⚠️ ``"unknown"`` 是**mod 明确告诉我们"认不出"**，按原值保留（它不是"没给"）；
    读端自己的静默一律用 ``None`` 表示 —— 两者不能混。
    """
    value = _drum_field(drum, "shape")
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    return text if text in DRUM_SHAPES else None


def _drum_revert(drum: object) -> float | None:
    """``drum.revert`` → 有限数字；bool / 字符串 / NaN / Inf → ``None``（不转型、不猜）。"""
    number = _as_number(_drum_field(drum, "revert"))
    if number is None:
        return None
    value = float(number)
    return value if math.isfinite(value) else None


def _drum_boost(drum: object) -> dict[str, Any] | None:
    """``drum.boost`` → dict（**原样**保留 ``fraction`` / ``start`` / ``residue``）。

    判据只有一条："它是不是 null"。所以这里只回答"有没有一段 boost 描述"，
    **不**去猜 ``fraction`` 的单位、也**不**补默认值：不是 dict → ``None``。
    """
    value = _drum_field(drum, "boost")
    return dict(value) if isinstance(value, dict) else None


def _reload_suffix(self, event_id: str) -> str:
    """``reload_detail`` 的判据尾巴（v2.27）：``clip=1/3 eta=13.9 src=clip_eta``。

    * ``clip=已装/容量`` —— 就是 ``clip_now`` / ``clip_size``（v1.48：已装发数）；
    * ``eta=`` —— **下一发补进弹夹**还剩多久，弹夹车**只认 ``clip_eta``**；
      读不到写 ``?``（⛔ 不拿枪机 ``next_eta`` 顶替，也不写 0 冒充"到了"）；
    * ``src=`` —— 这个时间读的是哪一路（``clip_eta`` / 单发车的 ``next_eta``）。

    快照在 ``_reload_detail_step`` 每帧算好（静默帧置 None），这里只排版 ——
    于是 ``speak reload_detail ...`` 与 ``drop reload_detail reason=...`` 都能直接
    看出"这句话是拿哪个数判的"。⛔ 只有自己车的弹夹计数与补弹剩余秒。
    ⚠️ 和 ``suppressed`` 一样，快照是**当前帧**的：排队补说时以说出口那一帧为准。
    """
    if event_id != RELOAD_DETAIL_EVENT_ID or self._reload_diag is None:
        return ""
    clip_now, clip_size, eta, src = self._reload_diag
    eta_text = "?" if eta is None else f"{eta:.1f}"
    return f" clip={clip_now}/{clip_size} eta={eta_text} src={src}"


# --------------------------------------------- v2.25 / M4 装填细分（弹鼓）
def _reload_baseline(self, raw: object) -> None:
    """把这一帧的 ``me.gun`` 记成"边沿基线"，一句话都不说（prime / 换局用）。

    读不到 / 不是 dict / 字段是 null → 基线置 ``None``：下一帧的有效值只重建基线，
    不会凭空产出一个假边沿（"读不到"和"读到 0"是两件事）。
    """
    state = gun_state_from(raw)
    if state is None:
        self._reload_prev_clip_now = None
        self._reload_prev_clip_size = None
        self._reload_prev_shell = None
        self._reload_prev_reloading = None
        return
    self._reload_prev_clip_now = state.clip_now
    self._reload_prev_clip_size = state.clip_size
    self._reload_prev_shell = state.shell_type
    self._reload_prev_reloading = state.reloading


def _reload_detail_step(
    self,
    out: list[dict[str, Any]],
    frame: Frame,
    me: dict[str, Any],
    alive: object,
    battle: bool,
    now: float,
) -> None:
    """v2.25 / M4：从 ``me.gun`` 的边沿/状态推导 4 个档位（最多一帧一条）。

    闸门顺序（缺一条就静默，**绝不拿 0 / 默认值顶替**）：

    1. 开关关掉（``m4_reload_detail=False``）；
    2. ``me.gun`` 不是 dict（老 mod / 该车读不到）→ 清基线；**全程只打一次 INFO**；
    3. 先推进边沿基线 —— 死亡 / 非战斗帧**也要推进**，否则死亡期鼓里的变化会在
       复活第一帧变成一个假边沿；
    4. 死亡闸门：复用 ``_own_state_gate``（``battle and alive is True``，和
       ``reload_done`` 同一条路，⛔ 不许绕过）；
    4'. v2.49 相位闸门：``arena.period`` 读得到、且不在正式战斗期（1=加载 / 2=开局准备 /
       4=结算）→ 静默（``reason=pre_battle``）；读不到 → 放行。见方法内现场记录。
    5. 出声总闸：``autoreloader is True`` **或** ``clip_size >= 2``（普通单发车
       一声不出）；``clip_now`` / ``clip_size`` 任一读不到 → 静默；
    6. ``clip_size`` 变了（换车/换炮）→ 本帧只重建基线，不跨尺寸比"还剩几发"；
    7. T2（鼓空了）按**状态锁存**判（``reloading`` 允许晚一帧出现）；v2.63 起锁存
       **只在鼓补满时放开**（一鼓一次，补一发打一发不再重复报；被锁存挡下的那一支
       留 ``reload trace: reason=drum_empty_not_refilled(clip=x/y)``）。T1/T3/T4 按边沿；
    8. v2.30：八档**共用**一条 10 秒冷却（绑在"说出口"上，见 ``_commit``）；
       冷却内 rank 更高的档位可插队；单局句数上限**已取消**。

    v2.27：判据全部走 :class:`GunState`；"下一发补进弹夹还有多久"只认 ``clip_eta``
    （``speak`` / ``drop`` 行尾的 ``clip=1/3 eta=13.9 src=clip_eta`` 就是它）。

    v2.28 / 开火打断装填：T2 之后、T1/T3/T4 之前插一道**更窄的边沿** ——
    "上一帧还在装（``prev_reloading is True``）、鼓没满（``prev_now < prev_size``）、
    这一帧却少了一发（``clip_now == prev_now - 1``）"= 补弹过程中又开了炮。
    档位由 :func:`_reload_interrupt_tier_for` 按 ``drum`` / ``boost_ready`` 的事实分型：
    有补偿 → ``interrupt_boost``；``revert == 1.0`` → ``interrupt_revert``；
    两轴都读不到 → ``interrupt_unknown``（⛔ 不猜"没有补偿"）。

    v2.50：换弹种那一支（v2.47 的 ``shell_changed``）**只换档位名**，判据与话术分流的
    其余部分一字未动 —— ``me.gun.quick_shell_swap is True`` → ``shell_swap_quick``
    （快装），否则仍是 ``shell_swap``（慢装，20 秒专属窗照旧）。

    ⚠️ 为什么 interrupt 排在 T1/T3/T4 前面：同一个 2→1 的下降沿既满足 ``last_round``
    也满足 interrupt 边沿，而"补弹被你打断了"才是这一帧**新发生的事**（``last_round``
    只是鼓里剩多少的常规播报，下一秒还在）。T2 仍排最前 —— 它的状态锁存语义没动。

    v2.29 / 诊断（**只加日志，判据与话术一个字没动**）：上面每一个静默 ``return``
    都挂一行 ``reload trace: reason=…``（:meth:`_reload_trace_change`），reason 依次是
    ``m4_off`` / ``gun_absent`` / ``state_gate`` / ``field_none`` / ``out_of_range`` /
    ``size_changed`` / ``not_drum``；只要"上一帧在装 + 鼓没满 + 这一帧少一发"这条
    **边沿成立**，再补一行 ``reason=edge_candidate … tier=<选中的档位或 None>
    block=<密度闸的返回或 None>`` —— 于是"被闸挡"和"边沿成立却没有档位"能一眼分开。
    两条限噪规则：同一 reason 5 秒内最多一行；**稳态原因**（老 mod 没有 ``me.gun`` /
    单发车 / 车库 / ``m4_reload_detail=false``）只在"现场签名"变化时打一行 ——
    否则单发车一局会白刷上百行，v2.15 的"安静帧一个字都不打"就没了。
    """
    # 每帧先清判据快照：静默帧不留上一帧的尾巴（``_suppress_diag`` 同一条规矩）。
    self._reload_diag = None
    if not self.m4_reload_detail:
        self._reload_trace_change(
            now, "m4_off", (), prev=self._reload_prev_pose(), cur=(None, None, None)
        )
        return
    state = gun_state_from(me.get("gun"))
    if state is None:
        # 老版本 mod（没有 me.gun）/ 该车读不到：整块静默。**只在首次**打一行 INFO
        # —— 4Hz 下每帧一条 warning 会直接把日志刷满，而且玩家看不懂。
        # v2.29：trace 仍要能看出"这一帧又读不到"（限流 + 每次"有→无"跳变各一行）。
        self._reload_trace_change(
            now,
            "gun_absent",
            ("absent",),
            prev=self._reload_prev_pose(),
            cur=(None, None, None),
            auto=None,
            battle=battle,
            alive=repr(alive),
        )
        if not self._reload_gun_absent_logged:
            self._reload_gun_absent_logged = True
            self._log("m4_reload_detail: me.gun 缺失（老版 mod 或本车无此字段）→ 本块静默")
        self._reload_baseline(None)
        self._reload_empty_latched = False
        return
    # 又读得到了：把"缺失"签名撤掉，下次再丢字段能重新打一行（而不是一局只响一次）。
    self._reload_trace_sig.pop("gun_absent", None)

    clip_now = state.clip_now
    clip_size = state.clip_size
    shell = state.shell_type
    autoreloader = state.autoreloader
    reloading = state.reloading
    prev_now = self._reload_prev_clip_now
    prev_size = self._reload_prev_clip_size
    prev_shell = self._reload_prev_shell
    prev_reloading = self._reload_prev_reloading
    # ③ 基线每帧推进（含死亡 / 非战斗帧）：见方法 docstring 第 3 条。
    self._reload_prev_clip_now = clip_now
    self._reload_prev_clip_size = clip_size
    self._reload_prev_shell = shell
    self._reload_prev_reloading = reloading

    # ---- v2.29 诊断（只加日志，判据一个字没动）----
    # ``edge`` 就是判据 3 的那条窄边沿；这里**只用来打 trace**，真正选档位仍在下面
    # 走 ``_reload_interrupt_tier_for``（那边自己再判一遍，两边同源同义）。
    prev_pose = (prev_now, prev_size, prev_reloading)
    cur_pose = (clip_now, clip_size, reloading)
    edge = (
        prev_reloading is True
        and prev_now is not None
        and prev_size is not None
        and clip_now is not None
        and clip_now == prev_now - 1
    )

    def _trace_edge(tier: str | None = None, block: str | None = None) -> None:
        """边沿候选：只要 ``edge`` 成立就一行（含最终 tier 与 block 判定）。"""
        if not edge:
            return
        self._reload_trace(now, "edge_candidate", prev=prev_pose, cur=cur_pose, tier=tier, block=block)

    def _stop(reason: str, signature: tuple[Any, ...] = (), **extra: Any) -> None:
        """静默出口：先打"为什么停"（同签名一局一次，再叠 5 秒限流），
        边沿成立再补一行 edge_candidate。"""
        self._reload_trace_change(
            now,
            reason,
            signature,
            prev=prev_pose,
            cur=cur_pose,
            auto=autoreloader,
            battle=battle,
            alive=repr(alive),
            **extra,
        )
        _trace_edge()

    # ---- v2.49（2026-11-21 作者实机）：**开局准备期（period 1/2）一声不出** ----
    # 现场（mod.log ``PHASE`` 行 + 插件日志逐条对齐，同一晚 5 局同一个死法）：
    #   * 19:28:40 进图 period=1 → 19:28:48 period=2（30 秒开局倒计时）→ 19:29:18
    #     才 period=3 正式开打；作者在**倒计时里**换弹种 → 19:29:00 说「换弹种，重新装。」
    #   * 同 5 局，开局 3~8 秒各一条「弹鼓空了。」（18:32:35 / 18:50:41 / 19:09:46 /
    #     19:18:08 / 19:28:46）—— 全落在 period=1 或 2，鼓本来还没装起来，
    #     不是"打空了"。**这两条噪声同一个根因。**
    # 判据：``arena.period`` **读得到且不在正式战斗期** → 整块静默（trace 记
    # ``reason=pre_battle``）。``period`` 读不到时**放行**（维持原行为）：
    # 读不到相位 ≠ "不是战斗"，绝不拿默认值把真战斗一起掐了。
    # ⛔ "正式战斗期"只认 ``_is_battle_period`` **那唯一一份**判据（1=加载 / 2=准备 /
    # 3=战斗 / 4=结算，2026-11-08 实测）—— 本模块不再抄一个 ``>= 3`` 出来，
    # 两份判据迟早分叉（v2.23 就是照错文档抄出"2=战斗"的）。
    # ⛔ 基线已在上面推进，倒计时 → 正式开打那一帧不会补出假边沿。
    arena = frame.arena if isinstance(frame.arena, dict) else {}
    period = _as_count(arena.get("period"))
    if period is not None and not _is_battle_period(period):
        # 倒计时里被"换弹种 / 清空"弄空的鼓，顺手合上「空鼓锁存」（v2.47 同一条思路）：
        # 否则正式开打第一帧 clip=0 还在补 → 会补一句假「弹鼓空了。」。
        # 锁存在**鼓补满**（``clip_now >= clip_size``）那一帧自然放开（见下面 T2 分支
        # 上方；v2.63 起不再是"clip_now > 0"）。
        if reloading is True:
            self._reload_empty_latched = True
        _stop("pre_battle", (period,))
        return
    # ④ 死亡闸门：和 ``reload_done`` 同一道 ``_own_state_gate``（battle + alive）。
    if not _own_state_gate(battle, alive):
        _stop("state_gate", (battle, alive is True))
        return
    # ⑤ 字段缺失 / null → 静默；"读不到"不是 0。
    if clip_now is None or clip_size is None or prev_now is None or prev_size is None:
        if clip_now is None:
            # 鼓内计数读不到的这段，"上次是不是已经说过鼓空了"不再可判 → 放开锁存。
            self._reload_empty_latched = False
        missing = "/".join(
            name
            for name, value in (
                ("clip_now", clip_now),
                ("clip_size", clip_size),
                ("prev_now", prev_now),
                ("prev_size", prev_size),
            )
            if value is None
        )
        _stop("field_none", ("missing", missing), missing=missing)
        return
    # ⑤' 值域校验：负值 / 容量 0 / clip_now > clip_size 都是脏数据（不猜、不编）。
    #    负的 clip_now 尤其危险：``-5 → clip_size`` 会被边沿逻辑当成"补满了"。
    if clip_size < 1 or not 0 <= clip_now <= clip_size or not 0 <= prev_now <= clip_size:
        _stop("out_of_range", (clip_now, clip_size, prev_now))
        return
    # ⑥ 尺寸变了（换车/换炮）：这一帧只重建基线，不跨尺寸比。
    if prev_size != clip_size:
        _stop("size_changed", (prev_size, clip_size))
        return
    # ⑥' 出声总闸：普通单发车（autoreloader false 且 clip_size < 2）一声不出。
    if not state.drum:
        _stop("not_drum", (autoreloader, clip_size))
        return
    # v2.27 判据快照：``speak`` / ``drop`` 行尾的 ``clip=已装/容量 eta=… src=…``。
    #   ``eta`` 是 **next_round_eta**（弹夹车 = ``clip_eta``，读不到就是 None →
    #   日志写 ``eta=?``，⛔ 不拿枪机 ``next_eta`` 顶替）。
    self._reload_diag = (clip_now, clip_size, state.next_round_eta, state.eta_src)
    # T2 是**状态锁存**：鼓空着等自动装填机开始补，写端的 ``reloading`` 可能晚
    # 一帧才变 true。
    #
    # ---- v2.63（2026-11-22 18:45 作者真机）：「弹鼓空了」改成**一鼓一次** ----
    # 现场（犀牛 It15_Rinoceronte）：18:34:18 / 18:34:39 / 18:35:00 连着三句
    # 「弹鼓空了。」，而 mod.log 是 `clip 0/3 → 1 → 0 → 1 → 0` —— 他"清空弹鼓后每装好
    # 一发就打出去"，旧口径只要 ``clip_now > 0`` 就放开锁存，于是**每循环一次就再报一次**
    # （节奏 21~29 秒，共用 10 秒冷却根本挡不住）。
    # 新口径：**锁存只在鼓补满那一帧放开**（``clip_now >= clip_size``，值域校验后等价于
    # ``==``）—— 这一整鼓被打空、开始长装填才算一次；补满之前的"补一发打一发"一律不说。
    if clip_now >= clip_size:
        self._reload_empty_latched = False
    # ---- v2.47（2026-11-21 作者拍板）：**换弹种的优先级高于「弹鼓空了」** ----
    # 实机现场（19:11:14 / 19:11:35，45t 弹鼓车训练房）：换弹种会把弹鼓直接清空
    # （mod.log ``shell=APCR clip=3/4 → 0/4``、``shell=AP clip=1/4 → 0/4``，且
    # ``loading=True``），而 T2 原本排在第一道闸，于是"主动换弹种"被说成"弹鼓空了"，
    # ``shell_swap`` 连 v2.46 的 20 秒专属窗都没机会走（那次冷却因此一直没被验证）。
    # 判据：**同一帧弹种变了且在装** → 先判 ``shell_swap``；并**顺手合上空鼓锁存**
    # （这一轮清空由"换弹种"负责说明，不合的话下一帧 shell 不再变 → T2 会再补一句
    # "弹鼓空了"，变成一句正经 + 一句错报）。
    # ⛔ 只把这一个组合让给 ``shell_swap``：弹种没变时 T2 照旧走老路，``drum_full`` /
    # ``interrupt_*`` / ``last_round`` 的判据与话术一个字节没动。
    # v2.65（2026-11-22 20:03 犀牛真机）：**换弹种边沿的晚一帧补偿**。
    # 现场：`shell` 从 APCR 变 HEAT 的那一帧，写端 `reloading` 还是 False（装填下一帧才起），
    # 该帧判不出 shell_changed；而基线在③是无条件推进的 → 下一帧 shell 不再变、
    # reloading 变 True 也**永远补不回来**，整次换弹种一句话都没有（只剩 T2 / 静默）。
    # 口径（只放宽弹种这一条边沿，⛔ clip 记账与其它档一个字节不动）：
    #   * 弹种变了但还没在装 → 记 `_reload_shell_pending = (shell, now)`（基线照常推进）；
    #   * 之后某帧 `reloading is True` 且弹种**还是 pending 那个** → 补出这一次换弹种；
    #   * 窗口内弹种又变回去（切弹种预览 / 切了又切回）→ 丢弃 pending，一声不出；
    #   * 超过 `SHELL_SWAP_LATCH_S`（0.6s ≈ 2 帧）还没开装 → 丢弃 + `shell_swap_pending_expired` trace。
    shell_changed_now = (
        prev_shell is not None and shell is not None and shell != prev_shell
    )
    shell_changed = bool(shell_changed_now and reloading)
    pending = self._reload_shell_pending
    if shell_changed_now and not reloading:
        if pending is not None and shell == pending[2]:
            # 窗口内又**切回原弹种**（切了又切回 / 预览完撤回）：丢掉，一声不出。
            self._reload_shell_pending = None
        elif pending is None or pending[0] != shell:
            # 记下"想换到哪个弹种 + 从哪个弹种换的"（第三项只用来识别"切回原样"）。
            self._reload_shell_pending = (shell, now, prev_shell)
            self._reload_trace(now, "shell_swap_pending(shell=%r)" % (shell,))
        shell_changed = False
    elif pending is not None:
        pend_shell, pend_at = pending[0], pending[1]
        if shell is None or shell != pend_shell:
            # 切回去了（或字段读不到）：预览/切错弹，丢掉，绝不出声。
            self._reload_shell_pending = None
        elif reloading:
            # 装填真的起来了，且弹种还是那次换的 → 补齐这条边沿。
            shell_changed = True
            self._reload_shell_pending = None
        elif now - pend_at > SHELL_SWAP_LATCH_S:
            self._reload_shell_pending = None
            self._reload_trace(now, "shell_swap_pending_expired(shell=%r)" % (pend_shell,))
    tier: str | None = None
    if shell_changed:
        self._reload_empty_latched = True
        # v2.50：写端明确说"这一次换弹种走快装"（爆发装填/直觉）→ 独立档位；
        # `False` / `None`（老 mod、脏值）一律走原来的 `shell_swap` 慢装档，行为不变。
        tier = RELOAD_DETAIL_TIER_SWAP_QUICK if state.swap_is_quick else RELOAD_DETAIL_TIER_SWAP
    elif autoreloader and clip_now == 0 and reloading:
        # v2.63：「一鼓一次」—— 锁存已经合上（这一鼓说过了、还没补满）→ 不再说，
        # 但**必须留一行真实原因**（沿用 ``RELOAD_TRACE_INTERVAL_S`` 限流），
        # 否则以后又会问"为什么没说"。reason 里带现场计数，便于和 mod.log 对齐。
        if self._reload_empty_latched:
            self._reload_trace(now, f"drum_empty_not_refilled(clip={clip_now}/{clip_size})")
        else:
            self._reload_empty_latched = True
            tier = RELOAD_DETAIL_TIER_EMPTY
    if tier is None and _fire_interrupt_enabled():
        # v2.28：开火打断装填（见方法 docstring 末段）。
        tier = _reload_interrupt_tier_for(prev_reloading, prev_now, prev_size, clip_now, state)
    if tier is None:
        tier = _reload_detail_tier_for(
            prev_now,
            clip_now,
            clip_size,
            reloading=reloading,
            prev_shell=prev_shell,
            shell=shell,
            clip_eta=state.clip_eta,
        )
    if tier is None:
        # v2.27：计数到了满、但补弹还没到位的这一帧，要留下**真实闸门名**
        # （否则"为什么没报装满"在日志里查不到）。
        if _reload_full_edge(prev_now, clip_now, clip_size):
            eta = state.clip_eta
            _trace_edge()
            self._log_drop(
                RELOAD_DETAIL_EVENT_ID,
                "drum_full_not_topped_up(clip_eta=%s)" % ("?" if eta is None else f"{eta:.1f}"),
            )
            return
        # 这一帧**本来就没有边沿**（4Hz 里绝大多数帧都这样）：安静帧不打日志 ——
        # 这是 v2.15 的"安静帧一个字都不打"。真正需要证据的是"边沿成立却没成话"，
        # 那种情况由上面的 ``_trace_edge`` / 下面的 block 行 / ``_pick`` 的 drop 行覆盖。
        _trace_edge()
        return
    # v2.36 装填降噪（BURST_SPEECH.md #8）：**弹夹车**每梭打完必然补满，
    # 「装满了」就等于每梭一次的心跳噪声 —— 删掉这一档，只留「最后一发」/「鼓空了」。
    # ⛔ 只压 ``autoreloader`` 为假的弹夹车：真·自动装填机（弹鼓车）鼓补满是有信息量的。
    if tier == RELOAD_DETAIL_TIER_FULL and not autoreloader:
        _stop("clip_full_muted", (tier, clip_size))
        return
    # ---- v2.41：整梭窗口打开期间压掉「最后一发」 ----
    # 背景（2026-11-15 17:38 绝密信号局，T50 4 发弹夹打空）：整梭窗口要 3~5s 才收口，
    # 而「最后一发」在 ``clip 2→1`` 那一刻就成立 → **必然**抢在整梭总结前面出口，
    # 同一次爆发变成两句、听感只剩「最后一发」。这里在**出口前**加一道窄闸：
    # 只要还有一条未收口的开火序列（``_fire_seq`` 非空），这条 ``last_round`` 就
    # **静默丢弃** —— ⛔ 不排队、不延迟、不补报（窗口出口后也不回头补）：
    # 整梭总结本身就说明了这一梭的结果（含空梭分级话术）。
    #
    # ---- v2.41b（2026-11-15 22:2x 作者拍板 A）：**取消"只压弹夹车"的例外** ----
    # 现场（22:18 45t 弹鼓局，4 发弹鼓）：第 3 发之后 ``clip 2→1`` 说「最后一发。」，
    # 整梭总结 6 秒后才出口（第 4 发才打空）→ 听感就是"被最后一发抢了"；而且这句还
    # 占掉 ``speech_burst`` 30 秒 3 句的预算，连带「鼓空了」/受击/伤害一起被饿死。
    # 作者原话：「A吧」= 弹鼓车/自动装填机的「最后一发」也一并压掉。
    # 代价（他已接受）：45t 这类车不会再听到"还剩最后一发"——鼓里剩 1 发也只能打完，
    # 这句没有行动价值，整梭总结本身就说了结果。
    # ⛔ 其它档（``drum_empty`` / ``drum_full`` / ``interrupt_*`` / ``shell_swap``）一个
    # 字节都不动；窗口已收口（``_maybe_close_fire_sequence`` 在本帧更早跑过）时
    # ``_fire_seq`` 已是 None，这条闸自然放行。
    if tier == RELOAD_DETAIL_TIER_LAST:
        sequence = self._fire_seq
        if sequence is not None:
            _stop(
                "clip_window_open",
                (tier, sequence.fired),
                fired=sequence.fired,
                left=f"{max(0.0, sequence.deadline - now):.1f}s",
            )
            return
    reason = self._reload_detail_block_reason(tier, now)
    if reason is not None:
        # 边沿是稀疏事件，一行 drop 不会刷屏；行尾照旧只写真实闸门名。
        _trace_edge(tier, reason)
        self._log_drop(RELOAD_DETAIL_EVENT_ID, reason)
        return
    _trace_edge(tier)
    self._emit(out, RELOAD_DETAIL_EVENT_ID, frame, {"tier": tier})


# ------------------------------------------- v2.29：M4 诊断（只加日志，不改判据）
def _reload_prev_pose(self) -> tuple[int | None, int | None, bool | None]:
    """上一帧的 ``(clip_now, clip_size, reloading)``（只给 trace 排版用）。"""
    return (self._reload_prev_clip_now, self._reload_prev_clip_size, self._reload_prev_reloading)


def _reload_trace(self, now: float, reason: str, **fields: Any) -> None:
    """``reload_detail`` 的**限流**诊断行：说明这一帧为什么静默 / 为什么有边沿。

    背景（2026-11-08 15:33~15:38 实机）：mod.log 里三处满足"开火打断"边沿，
    插件日志里那几帧却**一条候选都没有**（既没 ``speak`` 也没 ``drop``），
    而当时的静默 ``return`` 一个字都不打 —— 分不清是字段 None、尺寸变化、死亡闸
    还是老 mod。这里补上"哪一帧、被哪道闸挡下"。

    三条硬规矩（和播报本身同一条口径）：

    * 只走 :meth:`_log` —— ``debug_log=False`` 时整条不打；异常在 ``_log`` 里吞掉，
      ⛔ 诊断永远不许把播报弄挂。
    * **同一个 reason 5 秒内最多一行**（:data:`RELOAD_TRACE_INTERVAL_S`，钟用
      ``observe()`` 的 ``now``）—— 4Hz 下逐帧打会把日志刷爆；换局由
      ``_clear_derived`` 清零，新一局第一帧能立刻再打一行。
    * 字段只放**小标量 / 三元组**（``prev`` / ``cur`` / ``auto`` / ``battle`` /
      ``alive`` + 少量补充），⛔ 不塞 frame / payload 之类的大对象。

    ⚠️ 这是**诊断**，不是判据：本方法不返回任何值、不参与任何 if。
    """
    last = self._reload_trace_at.get(reason)
    if last is not None and now - last < RELOAD_TRACE_INTERVAL_S:
        return
    self._reload_trace_at[reason] = now
    rest = "".join(f" {key}={_trace_text(value)}" for key, value in fields.items())
    # 整行拼成**一个字符串**再交给 ``_log``（不传格式参数）：字段里万一带 ``%``
    # 也不会被当成格式串。
    self._log(f"reload trace: reason={reason}{rest}")


def _reload_trace_change(self, now: float, reason: str, signature: tuple[Any, ...], **fields: Any) -> None:
    """**稳态原因**专用的 trace：同一个"现场签名"一局只打一行（再叠加 5 秒限流）。

    为什么需要它：``gun_absent``（老 mod）/ ``not_drum``（普通单发车，**大多数车**）/
    ``state_gate``（车库里挂着）/ ``m4_off`` 这些条件是**持续成立**的，只按"每 5 秒
    一行"打就是心跳：单发车一局会白刷 ~180 行，正好违反 v2.15 的"安静帧一个字都不打"。
    所以只在签名变化时打一次 —— 例如 ``not_drum`` 的签名是 ``(autoreloader, clip_size)``，
    换车 / 换炮才会再打一行；``gun_absent`` 在每次"有 → 无"跳变时打一行。

    ``signature`` 要放**会变的那几个事实**（别放 ``now``），否则等于不生效。
    """
    if self._reload_trace_sig.get(reason) == signature:
        return
    self._reload_trace_sig[reason] = signature
    self._reload_trace(now, reason, **fields)


def _reload_detail_block_reason(self, tier: str, now: float) -> str | None:
    """M4 自己的密度闸（v2.30）：八档**共用**一条 10 秒冷却，冷却内可插队。

    * 从没说过，或距最后一句已满 :data:`RELOAD_DETAIL_TIER_COOLDOWN_S` → 放行；
    * 仍在冷却内，但这一档的 rank 比"最后一句"高 → 放行（插队）；
    * 否则拦下（未知档位 rank 按 0，冷却内一律拦）。

    账只记"真说出口"的那一句（见 ``_commit``）：被别的句子顶掉的不算，
    下一轮同样的边沿还能说；插队说出的那一句同样刷新冷却。

    v2.46：``shell_swap`` 先过一条**专属** 20 秒窗（:data:`SHELL_SWAP_COOLDOWN_S`）。
    它 rank 最高（7 = 永远能插队），所以共用冷却对"连续换两次弹种"等于不设防；
    专属窗在插队判定**之前**返回，冷却内第二次连插队都不许。同局不设次数上限 ——
    20 秒之后照说。

    v2.50：``shell_swap_quick``（快装换弹种）**另记一条** 20 秒窗
    （:data:`SHELL_SWAP_QUICK_COOLDOWN_S`），与慢装那条完全分开 —— 慢装的账本只由慢装
    真说出口刷新，语义与 v2.46 一个字节不差。
    """
    if tier == RELOAD_DETAIL_TIER_SWAP:
        last_swap = self._reload_swap_last_at
        if last_swap is not None and now - last_swap < SHELL_SWAP_COOLDOWN_S:
            left = SHELL_SWAP_COOLDOWN_S - (now - last_swap)
            # 复用共用冷却的 reason 形状（日志/复盘只认这一种前缀），last 恒 shell_swap。
            return f"reload_detail_cooldown(剩{left:.1f}s, last={tier})"
    if tier == RELOAD_DETAIL_TIER_SWAP_QUICK:
        # v2.50：快装换弹种**自己的** 20 秒窗（与慢装分开记账，互不影响）。
        last_quick = self._reload_swap_quick_last_at
        if last_quick is not None and now - last_quick < SHELL_SWAP_QUICK_COOLDOWN_S:
            left = SHELL_SWAP_QUICK_COOLDOWN_S - (now - last_quick)
            return f"reload_detail_cooldown(剩{left:.1f}s, last={tier})"
    last_at = self._reload_last_at
    if last_at is None or now - last_at >= RELOAD_DETAIL_TIER_COOLDOWN_S:
        return None
    last_tier = self._reload_last_tier
    if RELOAD_DETAIL_TIER_RANK.get(tier, 0) > RELOAD_DETAIL_TIER_RANK.get(last_tier or "", 0):
        return None
    left = RELOAD_DETAIL_TIER_COOLDOWN_S - (now - last_at)
    return f"reload_detail_cooldown(剩{left:.1f}s, last={last_tier})"


# 四个档位（一个派生事件 id + 四个 tier，和 ``countdown`` / ``team_numbers`` 同一种
# 组织方式）。全部是**边沿**：值跨过状态才产出一条，4Hz 连续读到同一个不动帧也只出一次。
RELOAD_DETAIL_EVENT_ID = "reload_detail"
# 鼓内只剩 1 发：``clip_size >= 2`` 且 ``clip_now`` 从 >1 掉到 ==1（下降沿）。
RELOAD_DETAIL_TIER_LAST = "last_round"
# 弹鼓打空：``clip_now`` 从 >0 掉到 ==0 且 ``reloading is True``；只给自动装填机。
RELOAD_DETAIL_TIER_EMPTY = "drum_empty"
# 鼓补满：``clip_now`` 从 <clip_size 变到 ==clip_size，**且**这一发真的补到位了
# （v2.27 闸门：``clip_eta`` 为 None 或 ≤ ``RELOAD_DETAIL_FULL_CLIP_ETA_MAX_S``）。
# 一个装填周期只发一次；"刚打完还没补"不会被当成"装满了"。
RELOAD_DETAIL_TIER_FULL = "drum_full"
# 换弹种：``shell_type`` 变了且 ``reloading is True``。
RELOAD_DETAIL_TIER_SWAP = "shell_swap"
# v2.50：**快装**换弹种（爆发装填 / 直觉）—— 判据与 ``shell_swap`` 同一条边沿，只在
# ``me.gun.quick_shell_swap is True`` 时取这一档。真机（2026-11-10 20:40 T57 毒刺）：
# 满弹夹换弹种时客户端把装填压到 5.5s（而不是 23.1s），这一档**允许在装填间隙里出口**
# （见 ``Arbiter.observe`` 的 gap 让步），慢装 ``shell_swap`` 一个字节都不动。
RELOAD_DETAIL_TIER_SWAP_QUICK = "shell_swap_quick"
# ---- v2.28：开火打断装填（三档，判据是同一个窄边沿，只按 drum 事实分型）----
# 边沿：**上一帧 reloading 为 True** 且 ``prev_now < prev_size``（鼓没满、正在补）
# 且 ``clip_now == prev_now - 1``（补弹过程中又开了一炮）。三个条件缺一条都不算。
RELOAD_DETAIL_TIER_INTERRUPT_BOOST = "interrupt_boost"
RELOAD_DETAIL_TIER_INTERRUPT_REVERT = "interrupt_revert"
RELOAD_DETAIL_TIER_INTERRUPT_UNKNOWN = "interrupt_unknown"
RELOAD_DETAIL_TIERS: tuple[str, ...] = (
    RELOAD_DETAIL_TIER_LAST,
    RELOAD_DETAIL_TIER_EMPTY,
    RELOAD_DETAIL_TIER_FULL,
    RELOAD_DETAIL_TIER_SWAP,
    RELOAD_DETAIL_TIER_SWAP_QUICK,
    RELOAD_DETAIL_TIER_INTERRUPT_BOOST,
    RELOAD_DETAIL_TIER_INTERRUPT_REVERT,
    RELOAD_DETAIL_TIER_INTERRUPT_UNKNOWN,
)
RELOAD_DETAIL_TIER_SET = frozenset(RELOAD_DETAIL_TIERS)
# v2.30：单局句数上限**已取消**（``_reload_lines_used`` 只留作统计/诊断，不再参与
# 任何拦截）。这个常量保留下来只作历史口径参考（README / 旧用例仍引用），⛔ 别再拿它判闸。
RELOAD_DETAIL_MAX_LINES = 6
# 所有 reload_detail 档位**共用**一条 10 秒冷却：任何一句真说出口都会刷新它；
# 冷却内只有**更高优先级**的档位能插队（见 :data:`RELOAD_DETAIL_TIER_RANK`）。
RELOAD_DETAIL_TIER_COOLDOWN_S = 10.0
# v2.46：``shell_swap`` 自己的**专属**冷却（20 秒）。理由：换弹种必然重新装、而且玩家
# 会连续换两次（AP→HEAT→AP），共用 10 秒冷却挡不住"两句换弹种"。20 秒内第二次
# **直接压掉**（连插队都不行 —— 它是 rank 最高的档，插队规则对它等于没有冷却）。
# ⛔ 同局**不设次数上限**：20 秒窗口之外照说（v2.30 取消的单局句数上限不复活）。
SHELL_SWAP_COOLDOWN_S = 20.0
# v2.50：``shell_swap_quick`` 的**专属**冷却，和慢装那条**各记各的账**（两个时间戳分开存）。
# 为什么不是共用 v2.46 那条：慢装的 20 秒窗只由"慢装真说出口"刷新，语义一个字节不变；
# 快装自己也需要一道防连说（它的 rank 同样是 7，共用 10 秒窗只在"上一次也是换弹种"时
# 才拦得住，中间插过 ``drum_empty`` / ``interrupt_*`` 之后它又能插队）。
SHELL_SWAP_QUICK_COOLDOWN_S = 20.0
# v2.30：档位优先级（数字越大 = 越"新发生 / 越该马上说"）。冷却内
# ``rank > 上次档位``才允许插队；未知档位按 0，冷却内一律拦。
RELOAD_DETAIL_TIER_RANK: dict[str, int] = {
    "shell_swap": 7,
    # v2.50：快装换弹种与慢装**同 rank** —— 同一件事（换弹种），只是快慢不同；
    # ⛔ 不许用它去抢别的档位（优先级/入队策略本轮一个字都没动）。
    "shell_swap_quick": 7,
    "drum_empty": 6,
    "interrupt_revert": 5,
    "interrupt_boost": 4,
    "last_round": 3,
    "interrupt_unknown": 2,
    "drum_full": 1,
}
# v2.27：「鼓补满」的到位闸。``clip_now == clip_size`` 只是"计数满了"，还要
# ``clip_eta`` 已经收干净（≤0.5s 或读不到）才算"装满了" —— 否则刚打完那一瞬间
# 计数跳到满、补弹却还没到，会误报"装满了。"。0.5s = 客户端 0.1s 粒度的
# 安全边（mod 侧已 clamp ≥0，这里只判"收没收到 0 附近"）。
RELOAD_DETAIL_FULL_CLIP_ETA_MAX_S = 0.5
# v2.29：``reload trace:`` 诊断行的限流窗口（秒）—— **同一个 reason** 在这段时间内
# 最多一行（钟用 ``observe()`` 的 ``now``）。4Hz 逐帧打会把日志刷爆；而排障要的是
# "哪道闸、哪一帧、字段长什么样"，5 秒粒度足够定位。换局（``_clear_derived``）清零，
# 新一局第一帧能立刻再打一行。
RELOAD_TRACE_INTERVAL_S = 5.0
