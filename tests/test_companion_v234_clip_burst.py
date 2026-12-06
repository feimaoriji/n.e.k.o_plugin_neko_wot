"""v2.34 引入、v2.35 口径更新：弹夹/连发「整梭」复合播报。

本文件保留 v2.34 的基础回归；v2.35 的完整 a~h 验收见
``test_companion_v235_clip_burst.py``。这里覆盖：

| 闸 | 用例 |
|---|---|
| a) 短装填 0.5s 三连发 → 只 1 条、伤害求和、带 burst 标记 | ``test_a_fast_clip_three_shots_become_one_burst`` |
| b) 短装填 2.5s 两发也累计成 1 条 | ``test_b_slow_clip_also_accumulates`` |
| c) 长窗口不再按 3s 切分 | ``test_c_long_window_no_longer_splits_at_three_seconds`` |
| d) 一梭打 A/B 两个目标 → 不合并；同目标才合并 | ``test_d_different_victims_are_not_merged`` |
| e) 窗口内 critical → 立即插队，窗口不被打断、结束照常出口 | ``test_e_critical_interjects_without_breaking_the_window`` |
| f) 协助静默 3.0s 内不出声，且不重置伤害窗口 deadline | ``test_f_assist_quiet_does_not_touch_the_damage_window`` |
| g) 车辆参数缺失 → 逐发实时 + 一行 WARN，不抛异常 | ``test_g_missing_vehicle_params_fall_back_with_one_warn`` |

另加一条数据表完整性闸（生成脚本产物必须真的能读、能区分 drum）。
"""

from __future__ import annotations

import re

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
clip_params = _pkg.clip_params
state_reader = _pkg.state_reader

ARENA = "arena-v234"
FAST = "test:ClipFast"      # 0.5s 短装填 / 3 发
SLOW = "test:ClipSlow"      # 2.5s 短装填 / 3 发
LONG = "test:ClipLong"      # 0.9s 短装填 / 8 发（v2.35 用软上限，不再 3s 切）
UNKNOWN = "test:NoSuchCar"
TABLE = {
    FAST: {"short_reload_s": 0.5, "clip_capacity": 3, "drum": False},
    SLOW: {"short_reload_s": 2.5, "clip_capacity": 3, "drum": False},
    LONG: {"short_reload_s": 0.9, "clip_capacity": 8, "drum": False},
}
BURST_TEXT = "连中 {n} 发，打了 {total}。"
SINGLE_TEXT = "打了 {dmg}。"


def _frame(seq, events, *, vehicle, alive=True, mode="battle"):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me={"vehicle": vehicle, "health_ratio": 0.9, "alive": alive},
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


class _Drive:
    """按顺序喂帧；帧 seq 与事件 seq 各自递增（事件 seq 必须全局单调，否则判重启）。"""

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v234")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        # v2.73：本文件验的是整梭累计/分梭，`you_shot` 的 20 秒密度闸另有
        # tests/test_companion_v273_you_shot_throttle.py；这里只把这一条冷却归零。
        kwargs.setdefault(
            "type_cooldown_s",
            {**arbiter_mod.TYPE_COOLDOWN_S, arbiter_mod.YOU_SHOT_EVENT_ID: 0.0},
        )
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.said: list[str | None] = []

    def _next(self) -> int:
        self.event_seq += 1
        return self.event_seq

    def _event(self, event_id, payload=None):
        return {"seq": self._next(), "id": event_id, "ts": 1000.0, "payload": payload or {}}

    def _shot(self, victim, dmg):
        return self._event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, shots=(), events=(), *, vehicle=None):
        self.frame_seq += 1
        fresh = [self._shot(victim, dmg) for victim, dmg in shots]
        fresh.extend(self._event(event[0], event[1]) if isinstance(event, tuple) else event for event in events)
        text = self.arb.observe(_frame(self.frame_seq, fresh, vehicle=vehicle or self.vehicle), now)
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def shot_lines(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("speak you_shot")]


# ============================================================ a) 快速三连发 → 一条
def test_a_fast_clip_three_shots_become_one_burst():
    d = _Drive(FAST)
    assert d.step(0.0, [(101, 100)]) is None
    assert d.step(0.5, [(101, 200)]) is None
    assert d.step(1.0, [(101, 300)]) is None
    # v2.35：0.5s 车的软上限 = min(0.5×2×1.2, 10) = 1.2s
    assert d.step(1.2) == BURST_TEXT.format(n=3, total=600)
    assert d.step(2.0) is None
    assert d.speak() == [BURST_TEXT.format(n=3, total=600)]
    speak = d.shot_lines()
    assert len(speak) == 1, speak
    assert "shots=3" in speak[0] and "total=600" in speak[0], speak
    assert "burst=1" in speak[0] and "focus=1" in speak[0], speak


# ============================================================ b) 慢装填也累计
def test_b_slow_clip_also_accumulates():
    d = _Drive(SLOW)
    assert d.step(0.0, [(201, 100)]) is None
    assert d.step(2.5, [(201, 200)]) is None
    assert d.step(3.2) is None
    assert d.step(5.6) == BURST_TEXT.format(n=2, total=300)
    assert d.speak() == [BURST_TEXT.format(n=2, total=300)]
    assert d.arb._clip_window is None
    assert not d.arb._queue


# ============================================================ c) 长窗口不再 3s 切
def test_c_long_window_no_longer_splits_at_three_seconds():
    d = _Drive(LONG)
    assert d.step(0.0, [(301, 100)]) is None
    assert d.step(1.2, [(301, 100)]) is None
    assert d.step(2.4, [(301, 100)]) is None
    # 0.9s × 7 × 1.2 = 7.56s 软上限；deadline = 2.4+0.9+0.6 = 3.9s
    assert d.step(3.9) == BURST_TEXT.format(n=3, total=300)
    assert len(d.speak()) == 1
    spans = [float(match) for line in d.shot_lines() for match in re.findall(r"span=([0-9.]+)s", line)]
    assert spans and all(0.0 < span <= arbiter_mod.CLIP_BURST_MAX_S for span in spans), spans


# ============================================================ d) 多目标不合并
def test_d_different_victims_are_not_merged():
    d = _Drive(FAST)
    assert d.step(0.0, [(401, 100)]) is None
    assert d.step(0.5, [(402, 200)]) is None
    assert d.step(1.0, [(401, 300)]) is None
    assert d.step(1.6) == BURST_TEXT.format(n=2, total=400)   # 401 同目标合并
    assert d.step(1.7) == SINGLE_TEXT.format(dmg=200)          # 402 单独一条
    assert d.speak() == [BURST_TEXT.format(n=2, total=400), SINGLE_TEXT.format(dmg=200)]
    assert all("600" not in text for text in d.speak()), d.speak()
    merged = d.shot_lines()[0]
    assert "victim=401" in merged and "victims=2" in merged, merged
    assert "focus=1" not in merged, "多目标的一梭不许标成 burst_focus"


# ============================================================ e) critical 插队
def test_e_critical_interjects_without_breaking_the_window():
    d = _Drive(FAST)
    assert d.step(0.0, [(501, 100)]) is None
    critical = d.step(0.2, events=[("on_fire", {})])
    assert critical is not None and "着火" in critical
    assert d.arb._clip_window is not None, "critical 不许打断伤害窗口"
    assert d.step(0.5, [(501, 200)]) is None
    assert d.step(1.6) == BURST_TEXT.format(n=2, total=300)
    assert d.arb._clip_window is None
    assert d.speak() == [critical, BURST_TEXT.format(n=2, total=300)]


# ============================================================ f) 协助静默
def test_f_assist_quiet_does_not_touch_the_damage_window():
    d = _Drive(FAST, assist_quiet_s=3.0)
    first = d.step(0.0, events=[("you_assisted", {"total": 100, "delta": 50})])
    assert first is not None and "一百" in first
    assert d.step(0.5, [(601, 100)]) is None
    assert d.step(0.8, events=[("you_assisted", {"total": 200, "delta": 100})]) is None
    assert d.step(1.2, events=[("you_assisted", {"total": 300, "delta": 100})]) is None
    # 协助事件没有把 deadline 推后：窗口仍按 0.5 + 0.5 + 0.6 = 1.6s 收口
    assert d.step(1.6) == SINGLE_TEXT.format(dmg=100)
    assert d.step(2.0) is None
    assists = [text for text in d.speak() if "协助" in text]
    assert assists == [first], assists
    assert any("type_cooldown" in line for line in d.lines() if "drop you_assisted" in line), d.lines()


# ============================================================ g) 参数缺失兜底
def test_g_missing_vehicle_params_fall_back_with_one_warn():
    d = _Drive(UNKNOWN)
    assert d.step(0.0, [(701, 100)]) is None
    assert d.step(1.0) == SINGLE_TEXT.format(dmg=100)
    assert d.arb._clip_window is None
    warns = [line for line in d.lines() if "车辆参数缺失" in line]
    assert len(warns) == 1, warns
    # 同一台车再出现不许刷第二行 WARN
    assert d.step(2.0, [(701, 200)]) is None
    assert d.step(3.0) == SINGLE_TEXT.format(dmg=200)
    assert len([line for line in d.lines() if "车辆参数缺失" in line]) == 1


# ============================================================ 数据表完整性
def test_generated_vehicle_clip_table_is_loadable_and_marks_drums():
    table = clip_params.load_vehicle_clip_table()
    assert len(table) >= 100, "生成脚本产物太小，疑似没读到客户端包"
    amx = table.lookup("F64_AMX_50Fosh_B")
    assert amx is not None
    assert amx.clip_capacity == 6
    assert amx.short_reload_s == pytest.approx(2.0)
    assert amx.drum is False
    autoreload = table.lookup("italy:It15_Rinoceronte")
    assert autoreload is not None and autoreload.drum is True
