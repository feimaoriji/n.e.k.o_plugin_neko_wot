"""v2.38：开火序列「余量分档」—— 收口余量按短装填分档，不再全体 0.6s。

依据：用户 2026-11-10 T50/51 实测 + v2.38 任务书定稿档位表。要解决的是：

* v2.37 及以前 ``deadline = 上一发 + 短装填 + 0.6`` —— 对 1.5s 短装填的弹夹炮，
  0.6s 只比"写端 4Hz + 读端 ``poll_interval_s=0.25``"的检测抖动（~0.5s）大一点点，
  等于**没给瞄准留余量**：玩家瞄一下再打第 4 发（间隔 2.2~3.0s 很常见）→ 一梭被劈成 3+1。
  那一局 4 个弹夹里 3 个被劈开（21:06:22 / 21:07:15 / 21:08:44），本该一句「四穿二，633」
  变成两句；21:08:44 的后段还被 1.0s 出口 gap 闸丢掉，数字漏念。

档位表（定稿，⛔ 不许改数）::

    short ≤ 1.0      → 0.6   （连发/速射弹夹，现状不变）
    (1.0, 1.5]       → 1.5   （T50/51 → idle 3.0s）
    (1.5, 2.0]       → 1.3   （TVP T50 / T57/58 / LTC II / Vz.55 CN）
    (2.0, 3.0]       → 1.1   （AMX 50B / Bat 25t / Vz.55）
    (3.0, 5.0]       → 0.9   （犀牛类弹鼓）
    > 5.0            → 0.8   （155 炮，已被 clip_max=10s 兜住）

四条验收（对应任务书 见设计文档）：① 六档逐值断言；② T50 正例（1.5/1.5/2.6 → 一梭 4 发）；
③ 反向对照（第 4 发晚 4.0s → 必须切两梭，证明没有无限放宽）；④ 参数缺失仍 0.6（回归锚点）。
另加两条：配置键 ``clip_burst_margin_s`` 只作用于 ≤1.0s 档；``fire seq start`` 行带
``margin=`` / ``short=``（可观测）。

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

ARENA = "arena-v238"
T50 = "test:T50_51"        # 1.5s 短装填 / 4 发 —— 2026-11-10 被劈梭的那台
FAST = "test:RapidFire"    # 0.5s / 3 发（≤1.0s 档：配置键仍决定余量）
UNKNOWN = "test:NoSuchCar238"
TABLE = {
    T50: {"short_reload_s": 1.5, "clip_capacity": 4, "drum": False},
    FAST: {"short_reload_s": 0.5, "clip_capacity": 3, "drum": False},
}


# ============================================================ ① 分档表（纯函数）
def test_fire_margin_tiers_match_the_documented_table():
    """六档逐值：1.0 / 1.5 / 1.796 / 2.0 / 2.727 / 4.0 / 8.0。"""
    cases = (
        (0.5, 0.6),
        (1.0, 0.6),
        (1.5, 1.5),
        (1.796, 1.3),
        (2.0, 1.3),
        (2.727, 1.1),
        (4.0, 0.9),
        (8.0, 0.8),
    )
    for short, expected in cases:
        assert arbiter_mod.fire_margin_for(short) == expected, short


def test_tier_boundaries_are_inclusive_upper_bounds():
    """边界是**闭区间上界**：恰好在线上归上一档，多一点点就归下一档。"""
    assert arbiter_mod.fire_margin_for(1.0001) == 1.5
    assert arbiter_mod.fire_margin_for(1.5001) == 1.3
    assert arbiter_mod.fire_margin_for(2.0001) == 1.1
    assert arbiter_mod.fire_margin_for(3.0001) == 0.9
    assert arbiter_mod.fire_margin_for(5.0001) == 0.8
    # 五档上界本身各归自己那一档
    assert arbiter_mod.fire_margin_for(1.5) == 1.5
    assert arbiter_mod.fire_margin_for(2.0) == 1.3
    assert arbiter_mod.fire_margin_for(3.0) == 1.1
    assert arbiter_mod.fire_margin_for(5.0) == 0.9


def test_the_le_1s_tier_keeps_the_existing_constant():
    """≤1.0s 档的 0.6 与既有常量同值 —— 连发炮的观感与 v2.37 完全一致。"""
    assert arbiter_mod.CLIP_BURST_MARGIN_S == 0.6
    assert arbiter_mod.FIRE_MARGIN_TIERS[0] == (1.0, 0.6)
    assert arbiter_mod.fire_margin_for(1.0) == arbiter_mod.CLIP_BURST_MARGIN_S
    assert arbiter_mod.fire_margin_for(0.0) == arbiter_mod.CLIP_BURST_MARGIN_S


@pytest.mark.parametrize("dirty", [None, "1.5", float("nan"), float("inf"), float("-inf"), -3.0, True])
def test_dirty_short_reload_falls_back_to_the_le_1s_tier(dirty):
    """脏值一律按 ≤1.0s 档（0.6）：降级时**不放宽**。"""
    assert arbiter_mod.fire_margin_for(dirty) == arbiter_mod.CLIP_BURST_MARGIN_S, dirty


def test_base_margin_is_only_used_by_the_le_1s_tier():
    """``base_margin_s``（= 配置 ``clip_burst_margin_s``）只作用于 ≤1.0s 档。"""
    assert arbiter_mod.fire_margin_for(0.9, base_margin_s=0.9) == 0.9
    assert arbiter_mod.fire_margin_for(1.5, base_margin_s=0.9) == 1.5
    assert arbiter_mod.fire_margin_for(4.0, base_margin_s=0.9) == 0.9
    # 默认参数 = 表里 ≤1.0s 档的值
    assert arbiter_mod.fire_margin_for(1.5) == arbiter_mod.fire_margin_for(1.5, base_margin_s=0.6)


# ============================================================ 造帧 / 驱动
def _frame(seq, events, *, vehicle, alive=True, mode="battle"):
    me = {"vehicle": vehicle, "health_ratio": 0.9, "alive": alive}
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me=me,
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判数据端重启）。"""

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v238")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        # v2.73：本文件验的是收口余量分档（一梭/两梭的边界），`you_shot` 的 20 秒
        # 密度闸另有 tests/test_companion_v273_you_shot_throttle.py；这里只把这一条冷却归零。
        kwargs.setdefault(
            "type_cooldown_s",
            {**arbiter_mod.TYPE_COOLDOWN_S, arbiter_mod.YOU_SHOT_EVENT_ID: 0.0},
        )
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.said: list[str | None] = []

    def _next(self) -> int:
        self.event_seq += 1
        return self.event_seq

    def _event(self, event_id, payload=None):
        return {"seq": self._next(), "id": event_id, "ts": 1000.0, "payload": payload or {}}

    def fired(self):
        """一条 ``you_fired``（mod v1.54：每开一发一条）。"""
        self.fire_idx += 1
        return self._event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg):
        """一条 ``you_shot``；``dmg == 0`` = 命中未穿（中），``dmg > 0`` = 穿。"""
        return self._event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, vehicle=None, alive=True, mode="battle"):
        self.frame_seq += 1
        text = self.arb.observe(
            _frame(self.frame_seq, events, vehicle=vehicle or self.vehicle, alive=alive, mode=mode),
            now,
        )
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def shot_lines(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("speak you_shot")]

    def fire_closes(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq close")]

    def fire_starts(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq start")]


# ============================================================ ② 正例：T50 一梭 4 发
def test_t50_four_shots_with_a_2_6s_pause_stay_one_burst():
    """T50（short 1.5 / cap 4）间隔 1.5 / 1.5 / **2.6**s → ``fired=4``、只出一条 you_shot。

    2.6s > 1.5 + 0.6（v2.37 的 idle 2.1s）但 < 1.5 + 1.5（v2.38 的 idle 3.0s）——
    这正是 2026-11-10 被劈开的那一梭。
    """
    d = _Drive(T50)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.2, [d.shot(201, 400)]) is None
    assert d.step(1.5, [d.fired()]) is None
    assert d.step(1.7, [d.shot(201, 233)]) is None
    assert d.step(3.0, [d.fired()]) is None
    assert d.step(3.2, [d.shot(201, 0)]) is None      # 第三发：命中未穿
    assert d.step(5.5) is None                        # 还没到 deadline（6.0）
    assert d.step(5.6, [d.fired()]) is None           # 第 4 发：晚 2.6s 仍并入同一梭
    assert d.step(6.0) == "四发三中二穿，633。"          # 整梭收口，一句（v2.45：中 = 命中总数）

    closes = d.fire_closes()
    assert len(closes) == 1, closes
    assert "fired=4" in closes[0] and "hit=3" in closes[0] and "pen=2" in closes[0], closes
    assert "total=633" in closes[0], closes
    assert len(d.shot_lines()) == 1, d.shot_lines()


def test_fire_seq_start_line_carries_margin_and_short_reload():
    """可观测：``fire seq start`` 行尾补 ``margin=`` / ``short=``（前面的字段顺序没动）。"""
    d = _Drive(T50)
    d.step(0.0, [d.fired()])
    starts = d.fire_starts()
    assert len(starts) == 1, starts
    assert starts[0].startswith("fire seq start vehicle=test:T50_51 gun=1 idx=1 deadline="), starts
    assert "margin=1.50s" in starts[0], starts
    assert "short=1.50s" in starts[0], starts


# ============================================================ ③ 反向对照：没有无限放宽
def test_t50_fourth_shot_four_seconds_later_splits_into_two_bursts():
    """同车第 4 发晚 **4.0s**（> idle 3.0s）→ 必须切两梭：``fired=3`` + ``fired=1``。

    这条证明分档只是"给瞄准留够余量"，不是"一梭无限长"。
    """
    d = _Drive(T50)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(1.5, [d.fired()]) is None
    assert d.step(3.0, [d.fired()]) is None
    assert d.step(3.2, [d.shot(201, 400)]) is None
    # 第 3 发之后 deadline = min(0+4.5+1.5, 3.0+1.5+1.5) = 6.0 → 6.0 那一帧先收口
    assert d.step(6.0) is not None
    # 4.0s 之后才来的第 4 发：开新的一梭
    assert d.step(7.0, [d.fired()]) is None
    assert d.step(7.2, [d.shot(201, 388)]) is None
    assert d.step(10.0) is not None

    closes = d.fire_closes()
    assert len(closes) == 2, closes
    assert "fired=3" in closes[0], closes
    assert "fired=1" in closes[1], closes


# ============================================================ ④ 回归锚点：参数缺失仍 0.6
def test_missing_params_keep_the_v237_margin():
    """表里没有这台车（``params is None`` → 兜底短装填 1.0s）→ 余量仍是 0.6。

    这是 v2.37 行为的**回归锚点**：参数缺失时一个字节都不许放宽。
    """
    assert arbiter_mod.DEFAULT_SHORT_RELOAD_S == 1.0
    assert arbiter_mod.fire_margin_for(arbiter_mod.DEFAULT_SHORT_RELOAD_S) == 0.6

    d = _Drive(UNKNOWN)
    assert d.step(0.0, [d.fired()]) is None
    starts = d.fire_starts()
    assert len(starts) == 1, starts
    assert "margin=0.60s" in starts[0], starts
    assert "short=1.00s" in starts[0], starts

    # 1.7s > 1.0 + 0.6（兜底 idle 1.6s）→ 第 2 发必须开新的一梭（与 v2.37 一致）
    assert d.step(1.7, [d.fired()]) is None
    # 只有 1 发开火、没有任何 you_shot 的梭是"空梭"：P12 只在长装填期才出口 → 这一帧不出话
    assert d.step(3.0) is None
    closes = d.fire_closes()
    assert len(closes) == 2, closes
    assert all("fired=1" in line for line in closes), closes


# ============================================================ 配置键语义不变
def test_clip_burst_margin_key_only_moves_the_le_1s_tier():
    """``clip_burst_margin_s`` 仍是"≤1.0s 档的余量"：改它只动连发炮，不动 1.5s 档。"""
    fast = _Drive(FAST, clip_burst_margin_s=0.9)
    fast.step(0.0, [fast.fired()])
    starts = fast.fire_starts()
    assert "margin=0.90s" in starts[0], starts
    assert "short=0.50s" in starts[0], starts

    t50 = _Drive(T50, clip_burst_margin_s=0.9)
    t50.step(0.0, [t50.fired()])
    starts = t50.fire_starts()
    assert "margin=1.50s" in starts[0], starts   # 分档表优先，配置不越界改长装填档
