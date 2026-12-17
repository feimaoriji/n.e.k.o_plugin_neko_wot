"""取值卫生：``object → int/float | None`` 的最小转换（bool 一律不算数字）。

本包最底层模块，不 import 本包内任何东西；供 :mod:`.hitdir` 与
:mod:`.render.values` 共用。
"""

import math


def _event_timestamp(event: object) -> float | None:
    """事件 ``ts`` → 有限 float；缺键 / bool / 脏值 / NaN / Inf → ``None``。

    v2.69 同 tick 死亡豁免只认**事件时间戳**（不是帧时刻、不是墙钟）：
    两个时间戳都能读出来才有资格比较，否则退回原闸门（不猜）。
    """
    if not isinstance(event, dict):
        return None
    ts = event.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    value = float(ts)
    if not math.isfinite(value):
        return None
    return value


def _as_number(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _as_count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _as_ratio(value: object) -> float | None:
    """0..1 的比值字段：不是数字就当没有（字符串 "0.42" 也当没有，不转型不猜）。"""
    number = _as_number(value)
    if number is None:
        return None
    return float(number)


def _own_state_gate(
    battle: bool,
    alive: object,
    *,
    event_ts: float | None = None,
    death_ts: float | None = None,
) -> bool:
    """自己车状态话术的**死亡闸门**：只在战斗阶段、且自己活着时为真。

    复用点：``reload_done``（装填完成）与 ``reload_detail``（v2.25 / M4）走同一道闸。
    别在两个 detector 里各写一份 ``battle and alive is True`` —— 两份就是两个真相，
    以后改死亡语义（例如观战帧）时必然漏掉一处。⛔ 本函数只回答"能不能说自己车的状态"，
    与"敌人是谁/在哪"无关：M4 的数据源只有 ``me.gun``。

    v2.69（#29.60-2 / #29.61-3）：**同 tick 死亡豁免** —— 帧里的 ``alive=False`` 只代表
    "这一帧读到你已经死了"，不代表"这条事件发生在死后"。事件时间戳
    ``event_ts <= death_ts``（同 tick 或更早）→ 放行；严格晚于死亡才丢。
    两个时间戳任一缺失 → 不豁免（退回原判据，绝不猜）。
    """
    if battle and alive is True:
        return True
    if event_ts is None or death_ts is None:
        return False
    return float(event_ts) <= float(death_ts)
