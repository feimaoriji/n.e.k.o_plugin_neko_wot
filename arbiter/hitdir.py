"""受击方向纯函数族：世界系来弹角 → 相对车体方位 → 方位档位 → 话术。

公式照抄 mod 仓 ``docs/HIT_DIRECTION.md #5``
（``rel_deg = degrees(wrap_pi(yaw + pi - hull_yaw))``），一条都不改；
档位边界全部读 :mod:`.config_arena` 里的常量。无状态、不写日志、不取时钟。
"""

import math
from typing import Any, Sequence

from ..phrases import PHRASE_BOOK, PhraseBook
from ._values import _as_number
from .config_arena import (
    HIT_DIRECTION_FRONT_MAX_DEG,
    HIT_DIRECTION_REAR_MIN_DEG,
    HIT_DIRECTION_SECTOR_EDGE_DEG,
    HIT_SECTOR_WORDS,
)
from .config_speech import SUPPRESS_LOG_YAWS, SUPPRESS_SPREAD_DEG


def _finite_float(value: object) -> float | None:
    """数字 → **有限** ``float``；bool / 非数字 / 溢出 / 非有限一律 ``None``。

    ``json`` 能把 ``10**400`` 这种整数原样读进来，``float()`` 会抛 ``OverflowError``；
    弧度换度也可能溢出成 ``inf``。这些都不是"方向"，返回 ``None`` 让调用方走"不猜"。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _hit_yaw_deg(payload: object) -> float | None:
    """``you_hit.payload`` → 来弹方向（**度**，世界系「攻击者 → 我」），取不到就 ``None``。

    v2.24 / 被夹击判据的**唯一方向源**。协议 #5.1 的优先级，一点不改：

    1. ``yaw_deg``（同一个量的度数版，数字）→ 直接用；
    2. 否则 ``yaw``（**弧度**，数字）→ ``math.degrees(yaw)``；
    3. 都没有 / 不是数字 / 非有限值 → ``None``（**不猜**，也不拿 0 顶替）。

    ⛔ 绝不读 ``you_damaged`` 的任何方向键 —— 协议里那条 payload 只有
    ``health / delta / ratio_after / hits / last_ts``，根本没有方向。v2.23 及以前
    读的 ``hitDirYaw`` 在 ``you_damaged`` 上恒为 ``None``，于是"被夹击"判据恒走
    "方向数据缺失"的降级路径（退化成"6 秒内挨 ≥2 下 + 掉 ≥10% 血"）。
    """
    if not isinstance(payload, dict):
        return None
    degrees = _finite_float(payload.get("yaw_deg"))
    if degrees is not None:
        return degrees
    radians = _finite_float(payload.get("yaw"))
    if radians is None:
        return None
    return _finite_float(math.degrees(radians))


def _hit_yaws(hits: list[tuple[float, float | None, float | None]]) -> list[float]:
    """样本环里的**有效**方向（度），保持取样顺序（``None`` 一律跳过）。"""
    return [yaw for _, yaw, _ in hits if yaw is not None]


def _format_yaws(yaws: Sequence[float]) -> str:
    """日志用：``[90.0, 260.0]``（1 位小数，最多 :data:`SUPPRESS_LOG_YAWS` 个）。"""
    shown = ", ".join(f"{yaw:.1f}" for yaw in yaws[:SUPPRESS_LOG_YAWS])
    return f"[{shown}]"


def _angle_gap(first: float, second: float) -> float:
    """两个偏航角之间的**最小**夹角（0..180，照顾好 350° 和 10° 只差 20°）。

    v2.24：两个入参**必须同为度**（:func:`_hit_yaw_deg` 已统一），否则 60° 阈值没意义。
    """
    diff = abs(first - second) % 360.0
    return min(diff, 360.0 - diff)


def _directions_spread(hits: list[tuple[float, float | None, float | None]]) -> bool:
    """最近的受击方向是否分散（来弹不在同一条线上）。

    判据是"存在一对夹角 > 60°"：两下都从同一个方向来是磨血，从两侧来才叫被夹。

    **降级语义（v2.24 反过来了）**：有效方向样本 **< 2** → ``False``。
    以前是"没方向数据就当作已分散"（``True``），而 ``you_damaged`` 上取不到方向，
    于是只要能凑够两下 + 掉 10% 血，同一个方向连打两炮也会念"被夹击/被盯上了"。
    现在**证据不足就不许报** —— 宁可少报，也不许把"没有数据"当成"方向分散"。

    样本环最多 8 条，这里是常数级比较，4Hz 里没有 O(n²) 风险。
    """
    yaws = _hit_yaws(hits)
    if len(yaws) < 2:
        return False
    for index, first in enumerate(yaws):
        for second in yaws[index + 1:]:
            if _angle_gap(first, second) > SUPPRESS_SPREAD_DEG:
                return True
    return False


# ---------------------------------------------------------------- v2.4 新话术
# ---- v2.22 / M1：受击方位（照抄 mod 仓 HIT_DIRECTION.md #5，别自己推）----
def wrap_pi(angle: float) -> float:
    """归一化到 ``(-pi, pi]``（``HIT_DIRECTION.md #5`` 原文实现）。"""
    value = math.fmod(float(angle) + math.pi, 2.0 * math.pi)
    if value <= 0.0:
        value += 2.0 * math.pi
    return value - math.pi


def _hit_relative_deg(payload: dict[str, Any]) -> float | None:
    """``you_hit.payload`` → 敌方相对**我车体**的方位角（度，``(-180, 180]``）。

    ``HIT_DIRECTION.md #5`` 的公式，一点不改：

    ``rel_deg = degrees(wrap_pi(yaw + pi - hull_yaw))``

    * ``yaw``      —— 客户端官方回调 ``hitDirYaw`` 原值，**弧度、世界系、敌→我**（协议 v1.44）；
    * ``hull_yaw`` —— 受击那一刻的 ``vehicle.yaw``，弧度、世界系（``you_hit.hull_yaw``）；
    * 返回 0 = 正前方，+90 = 右，±180 = 后，-90 = 左。
      符号（+90=右）已于 2026-11-08 单边标定，证据链见本文件 ``HIT_DIRECTION`` 注释
      上方（客户端 ``_vec3fFromYawPitch`` + ``ArcadeCamera`` 的 A/D/W/S 局部轴）。

    ⛔ **缺字段就是 ``None``**，一个字节都不猜：``hull_yaw`` / ``yaw`` 任一缺失、
    为 ``null``、不是数字、不是有限值 → 这里返回 ``None``，调用方退回"挨了一下"。
    绝不用 ``me.hull_yaw`` 的上一帧顶替、绝不拿 0 顶替。
    ``yaw`` 不是数字时才用 ``yaw_deg``（同一个量的度数版，协议 v1.44）兜底。
    """
    yaw = _as_number(payload.get("yaw"))
    if yaw is None:
        yaw_deg = _as_number(payload.get("yaw_deg"))
        if yaw_deg is None:
            return None
        yaw = math.radians(float(yaw_deg))
    hull_yaw = _as_number(payload.get("hull_yaw"))
    if hull_yaw is None:
        return None
    hit_dir_yaw = float(yaw)
    hull = float(hull_yaw)
    if not (math.isfinite(hit_dir_yaw) and math.isfinite(hull)):
        return None
    return math.degrees(wrap_pi(hit_dir_yaw + math.pi - hull))


def _hit_direction_band(rel_deg: float, *, lr_enabled: bool) -> str:
    """相对角（度） → 方位档位 id（默认三档 / 打开左右后八格）。

    判定**一律按 ``|rel_deg|`` 分段**（±180 附近符号会抖，+179.9 与 -179.9 是同一侧）：

    * 默认（``lr_enabled=False``）三档，符号无关：
      ``|rel| <= 45`` → ``front``；``45 < |rel| < 135`` → ``side``；``|rel| >= 135`` → ``rear``。
    * ``lr_enabled=True`` 八格（边界见 :data:`HIT_DIRECTION_SECTOR_EDGE_DEG` 上方注释）：
      ``|rel| <= 22.5`` → ``front``；``< 67.5`` → 右前/左前；``< 112.5`` → 右/左；
      ``< 157.5`` → 右后/左后；``|rel| >= 157.5`` → ``rear``（不看符号）。

    浮点卫生：由 payload 反算出来的 ``rel_deg`` 带 ~1e-13 的噪声，正好压在边界上会让
    "45.0 归正前"这种约定变成掷硬币。所以先按 1e-9 度取整再比 —— 1e-9 度远小于写端
    ``hull_yaw`` 4 位小数的精度量级（4 位小数弧度 ≈ 0.006°），只用来让注释里的边界
    真的可复现，不改变任何实际方位。
    """
    rounded = round(float(rel_deg), 9)
    absolute = abs(rounded)
    if not lr_enabled:
        if absolute <= HIT_DIRECTION_FRONT_MAX_DEG:
            return "front"
        if absolute < HIT_DIRECTION_REAR_MIN_DEG:
            return "side"
        return "rear"
    if absolute <= HIT_DIRECTION_SECTOR_EDGE_DEG:
        return "front"
    if absolute < HIT_DIRECTION_SECTOR_EDGE_DEG * 3.0:
        return "right_front" if rounded > 0 else "left_front"
    if absolute < HIT_DIRECTION_SECTOR_EDGE_DEG * 5.0:
        return "right" if rounded > 0 else "left"
    if absolute < HIT_DIRECTION_SECTOR_EDGE_DEG * 7.0:
        return "right_rear" if rounded > 0 else "left_rear"
    return "rear"


def _hit_direction_band_for(
    payload: dict[str, Any],
    *,
    direction_enabled: bool = True,
    lr_enabled: bool = False,
) -> str | None:
    """``you_hit.payload`` → 方位档位 id；开关关着 / 缺字段 → ``None``（闭嘴）。"""
    if not direction_enabled:
        return None
    rel_deg = _hit_relative_deg(payload)
    if rel_deg is None:
        return None
    return _hit_direction_band(rel_deg, lr_enabled=lr_enabled)


def _hit_band_text(band: str, *, lr_enabled: bool, book: PhraseBook = PHRASE_BOOK) -> str | None:
    """档位 id → 话术。默认三档走 ``sector_front/side/rear``；打开左右走 ``sector``。"""
    if lr_enabled:
        word = HIT_SECTOR_WORDS.get(band)
        if word is None:
            return None
        return book.text("you_hit", "sector", sector=word)
    tier = _HIT_THREE_TIER_OF.get(band)
    if tier is None:
        return None
    return book.text("you_hit", tier)


# 三档档位 id ↔ 话术 tier。八格模式下不会用到。
_HIT_THREE_TIER_OF = {
    "front": "sector_front",
    "side": "sector_side",
    "rear": "sector_rear",
}
