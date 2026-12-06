"""每车「短装填 / 弹夹容量 / 瞄准时间」静态参数表（v2.34 引入；v2.35 起服务全部非弹鼓车，只读）。

数据源**只有一个**：客户端 ``客户端资源包`` 里
``scripts/item_defs/vehicles/<nation>/<Tag>.xml`` 的 ``gun.clip`` 与同一门炮的 ``aimingTime``：

* ``clip.count`` —— 弹夹容量；
* ``clip.rate``  —— 弹夹内连发速率（发/分钟）→ 短装填 = ``60 / rate`` 秒；
* ``burst.count`` / ``burst.rate`` —— 一次扳机打几发、burst 内两发间隔（v2.68；
  如杜兰达尔 2 发 / 0.5s、MBT-B 2 发 / 0.5s）；没有就是 ``1 / None``；
* ``aimingTime`` —— **完全缩圈时间**（秒，v2.42 起进窗口；读不到就是 ``None``）。

⚠️ v2.68 起表也收**无 ``<clip>`` 的单发车**（容量 1，短装填保持 1.0s 兜底值）：
补上 ``aimingTime`` 与 ``<burst>``，但不改变单发车原本 1.0s + 余量的窗口口径。

这张表由 ``tools/gen_vehicle_clip_params.py`` 生成，**绝不手抄**。生成脚本只读客户端
包，不修改客户端任何文件，也不把解包器/客户端资源入库。

读端纪律：

* 表读不到 / JSON 坏 / 字段脏 → **空表 + WARN**，绝不抛异常；调用方（arbiter）再按
  1.0 秒默认值走"逐发实时"。
* 车辆标识以 ``me.vehicle``（如 ``Ch71_WZ_219``）为准；表键是 ``nation:Tag``。
  先精确匹配，再去掉国家前缀按 Tag 匹配（``_by_tag``）。
* 表里 ``drum=True`` 的车（autoreload / 自动装填，短装填语义不同）由调用方排除在
  累计窗口之外，仍走它自己的逐发表。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Mapping

# 缺失兜底：短装填 1.0 秒 + 容量 1；调用方据此走「逐发实时」（drum 同一分支）。
DEFAULT_SHORT_RELOAD_S = 1.0
DEFAULT_CLIP_CAPACITY = 1
# ⚠️ v2.35 起这个常量**不再决定是否累计**（全部非弹鼓车都累计）。保留它只为
# 历史/外部引用与「短窗口 / 长窗口参数取舍」的文档口径：实际分流只看 ``drum``，
# 参数缺失走逐发实时。窗口参数统一用 margin + 软上限，不再按 1.0s 分两套。
SHORT_RELOAD_SPLIT_S = 1.0

SCHEMA = "vehicle_clip_params/1"
DATA_FILENAME = "vehicle_clip_params.json"
DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", DATA_FILENAME)


@dataclass(frozen=True)
class VehicleClipParams:
    """一台车的弹夹静态参数。``drum`` = 自动装填/连续供弹（不走累计窗口）。

    v2.42：``aim_time_s`` = 客户端 ``<aimingTime>``（**完全缩圈时间**，静态白板值；
    读不到就是 ``None``）。⚠️ 它只用于"玩家从上一发开火完到下一发"的**瞄准耗时**估计，
    与短装填是**并行**关系（窗口里取 ``max``，⛔ 不是相加）。
    """

    key: str
    short_reload_s: float
    clip_capacity: int
    drum: bool = False
    source: str = "data"
    # v2.42：放在**最后**——既有位置参数调用（``VehicleClipParams(key, short, capacity, drum, src)``）
    # 一个都不用改，缺省就是"表里没有瞄准时间"（老表 / 未覆盖的新车）。
    aim_time_s: float | None = None
    # v2.68：客户端 ``<burst>``（点射/爆发族）——``count`` = 一次扳机打几发，
    # ``interval_s`` = burst 内两发间隔（60 / rate）。没有 ``<burst>`` 的车保持 1 / None。
    # 只给 `FireSequence` 的 close 判据用（burst>1 不按 deadline 收口），
    # ⛔ 不参与发数/命中/穿深任何一层计数，也不改 ``classes`` 分类。
    burst_count: int = 1
    burst_interval_s: float | None = None

    @property
    def burst(self) -> int:
        """``burst_count`` 的短别名（任务/日志里写 ``burst > 1``，读端不另造一份）。"""
        return self.burst_count

    @property
    def is_burst(self) -> bool:
        """一次扳机多发的点射/爆发族（``<burst><count>`` > 1）。"""
        return self.burst_count > 1

    @property
    def full_clip_s(self) -> float:
        """整梭估算 = 短装填 × (容量 − 1)；容量 <2 时是 0。"""
        if self.clip_capacity < 2:
            return 0.0
        return self.short_reload_s * (self.clip_capacity - 1)


# ---- v2.46：小口径机关炮（一梭只回调一次 ``onVehicleShot``）的**静态**判据 ----
# 口径（2026-11-15 任务书，已按 ``data/vehicle_clip_params.json`` 实测校准）：
#
#   clip_capacity >= 20                                  → 机关炮
#   或 clip_capacity >= 8 且 short_reload_s <= 0.2       → 机关炮
#
# 这套尺子命中的 22 / 205 台车（Vz.71 Tesak 64 发、Blesk 160 发、Ares 75 350 …）。
# ⛔ 只看**静态表值**，不掺 ``me.gun`` 的运行时读数：同一台车不会因为某一梭没读到
# 弹夹就换一套话术。表里查不到的车型 → ``is_autocannon`` 返回 False（走原话术，保守）。
AUTOCANNON_MIN_CAPACITY = 20
AUTOCANNON_MIN_CAPACITY_FAST = 8
AUTOCANNON_MAX_SHORT_RELOAD_S = 0.2


def is_autocannon(params: VehicleClipParams | None) -> bool:
    """这台车是不是「小口径机关炮」（v2.46，纯函数）。

    命中者整梭收口只报**总伤害**（「一梭糊了 N。」），⛔ 不报发数/中/穿 —— 机关炮一梭
    几十发，报三层计数既没人听、又会和 ``you_fired`` 的稀疏回调口径打架。

    参数缺失 / 脏值（``None`` / bool / 非数字 / NaN / Inf）→ ``False``：**宁可走原话术**，
    也不拿"猜出来的机关炮"去换掉一台车的播报口径。

    ``source == "fallback"`` 的参数（表里查不到、由 ``_resolve_clip_context`` 拿运行时
    ``clip_size`` 兜底造出来的伪参数）同样 ``False`` —— **表里没有的车型一律走原话术**，
    哪怕它的运行时弹夹看起来像机关炮（保守口径，任务书第 2 条）。
    """
    if params is None:
        return False
    if params.source == "fallback":
        return False
    capacity = params.clip_capacity
    if isinstance(capacity, bool) or not isinstance(capacity, int):
        return False
    if capacity >= AUTOCANNON_MIN_CAPACITY:
        return True
    if capacity < AUTOCANNON_MIN_CAPACITY_FAST:
        return False
    short = params.short_reload_s
    if isinstance(short, bool) or not isinstance(short, (int, float)):
        return False
    seconds = float(short)
    if not (0.0 <= seconds < float("inf")):  # 负数 / NaN / Inf 一律不算"快炮"
        return False
    return seconds <= AUTOCANNON_MAX_SHORT_RELOAD_S


def _as_positive_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number <= 0.0 or not (number < float("inf")):
        return None
    return number


def _as_capacity(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 1:
        return None
    return value


def _as_burst_count(value: object) -> int:
    """``<burst>.count``：只认 >=2 的整数；缺失/脏值 → 1（不是爆发族）。"""
    count = _as_capacity(value)
    return count if count is not None and count >= 2 else 1


def _as_burst_interval(value: object) -> float | None:
    """burst 内两发间隔（秒）；只认正的有限数字，0 / 脏值 → None。"""
    return _as_positive_float(value)


def _parse_entry(key: str, raw: object) -> VehicleClipParams | None:
    """一条表项 → VehicleClipParams；认不出来返回 None（坏行跳过，不崩）。"""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        short = _as_positive_float(raw)
        if short is None:
            return None
        return VehicleClipParams(key=key, short_reload_s=short, clip_capacity=DEFAULT_CLIP_CAPACITY)
    if isinstance(raw, (list, tuple)):
        if len(raw) < 2:
            return None
        short = _as_positive_float(raw[0])
        capacity = _as_capacity(raw[1])
        if short is None or capacity is None:
            return None
        return VehicleClipParams(key=key, short_reload_s=short, clip_capacity=capacity)
    if not isinstance(raw, Mapping):
        return None
    short = _as_positive_float(raw.get("short_reload_s", raw.get("short_reload")))
    capacity = _as_capacity(raw.get("clip_capacity", raw.get("clip_size")))
    if short is None or capacity is None:
        return None
    drum = bool(raw.get("drum") is True or raw.get("autoreload") is True)
    # v2.68：字段名以 ``burst_count`` 为准；同时宽容 ``burst``（任务/旧草稿的口径）。
    # 只认 >=2；``burst_interval_s`` 缺失 → None（不是 0；0 会让日志像"同帧两发"）。
    burst_count = _as_burst_count(raw.get("burst_count", raw.get("burst", 1)))
    burst_interval_s = _as_burst_interval(raw.get("burst_interval_s"))
    if burst_interval_s is None:
        # 宽容只给 rate 的写法（发/分钟）：60 / rate 秒，只做一次转换。
        burst_rate = _as_positive_float(raw.get("burst_rate"))
        if burst_rate is not None:
            burst_interval_s = round(60.0 / burst_rate, 3)
    return VehicleClipParams(
        key=key,
        short_reload_s=short,
        clip_capacity=capacity,
        drum=drum,
        source=str(raw.get("source") or "data"),
        # v2.42：``aim_time_s`` 只认"正的有限数字"；bool / 字符串 / ``<=0`` / NaN / Inf
        # 一律 ``None``（读不到 ≠ 0 秒 —— 0 秒会让窗口公式里那一项变成常数余量）。
        aim_time_s=_as_positive_float(raw.get("aim_time_s")),
        burst_count=burst_count,
        burst_interval_s=burst_interval_s,
    )


class VehicleClipTable:
    """``nation:Tag`` / ``Tag`` → :class:`VehicleClipParams` 的只读查询表。"""

    def __init__(self, vehicles: Mapping[str, Any] | None = None) -> None:
        self._items: dict[str, VehicleClipParams] = {}
        self._by_tag: dict[str, VehicleClipParams] = {}
        for key, raw in (vehicles or {}).items():
            if not isinstance(key, str) or not key.strip():
                continue
            parsed = _parse_entry(key.strip(), raw)
            if parsed is None:
                continue
            self._items[parsed.key] = parsed
            tag = parsed.key.split(":", 1)[-1]
            # 同名 Tag 跨国家极少见；保留先出现的那条（生成脚本按排序输出，可复现）。
            self._by_tag.setdefault(tag, parsed)

    def __len__(self) -> int:
        return len(self._items)

    def __contains__(self, vehicle: object) -> bool:
        return self.lookup(vehicle) is not None

    def lookup(self, vehicle: object) -> VehicleClipParams | None:
        """``me.vehicle`` → 参数；认不出来返回 ``None``（调用方走缺失兜底）。"""
        if not isinstance(vehicle, str):
            return None
        tag = vehicle.strip()
        if not tag:
            return None
        found = self._items.get(tag)
        if found is not None:
            return found
        lowered = tag.lower()
        for key, item in self._items.items():
            if key.lower() == lowered:
                return item
        if ":" in tag:
            return self._by_tag.get(tag.split(":", 1)[-1])
        found = self._by_tag.get(tag)
        if found is not None:
            return found
        # 大小写不敏感的最后一道（客户端 Tag 大小写偶有差异）。
        folded = tag.lower()
        for candidate, item in self._by_tag.items():
            if candidate.lower() == folded:
                return item
        return None

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._items))


def load_vehicle_clip_table(path: str | None = None, *, logger: Any | None = None) -> VehicleClipTable:
    """读 ``data/vehicle_clip_params.json``；任何异常都变成空表 + WARN。"""
    target = path or DATA_PATH
    try:
        with open(target, "rb") as handle:
            raw = handle.read()
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, Mapping):
            raise ValueError("top-level is not an object")
        vehicles = data.get("vehicles")
        if not isinstance(vehicles, Mapping):
            raise ValueError("vehicles is not an object")
        return VehicleClipTable(vehicles)
    except Exception as error:  # noqa: BLE001 - 读端绝不许把插件打哑
        if logger is not None:
            try:
                logger.warning("neko_wot 车辆参数表读取失败 path=%s error=%s（按缺失兜底）", target, error)
            except Exception:  # pragma: no cover - logger 本身坏掉也不能抛
                pass
        return VehicleClipTable({})


_DEFAULT_TABLE: VehicleClipTable | None = None
_DEFAULT_LOGGED = False


def default_vehicle_clip_table(*, logger: Any | None = None) -> VehicleClipTable:
    """进程级默认表（首次调用才读盘；读失败只 WARN 一次）。"""
    global _DEFAULT_TABLE, _DEFAULT_LOGGED
    if _DEFAULT_TABLE is None:
        _DEFAULT_TABLE = load_vehicle_clip_table(logger=None if _DEFAULT_LOGGED else logger)
        _DEFAULT_LOGGED = True
    return _DEFAULT_TABLE
