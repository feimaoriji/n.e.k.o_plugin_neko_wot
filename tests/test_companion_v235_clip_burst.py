"""v2.35：整梭累计放开到「全部非弹鼓车」+ 10s 软上限。

验收断言 a~h 与任务书一致：

| 闸 | 用例 |
|---|---|
| a) 2.5s 短装填三发（0/2.5/5.0s）→ 1 条、伤害求和、burst | ``test_a_slow_clip_three_shots_become_one_burst`` |
| b) 8.0s/5 发（0/8/16/24/32s）→ 10.0s 软上限切 3 条，总和不重不漏 | ``test_b_long_clip_is_split_by_the_ten_second_soft_cap`` |
| c) <1s 连发三发 → 仍 1 条 | ``test_c_fast_clip_still_accumulates`` |
| d) 2.5s 两发后停手 → 不干等 10.0s | ``test_d_stopped_clip_closes_on_the_idle_deadline`` |
| e) 长窗口开着时 enemy_low 立即出口 | ``test_e_enemy_low_is_not_delayed_by_the_window`` |
| f) 长窗口开着时 critical 立即插队、窗口照常收口 | ``test_f_critical_interjects_and_the_window_still_closes`` |
| g) drum 车仍逐发实时（不累计） | ``test_g_drum_vehicle_keeps_realtime_merge`` |
| h) 参数缺失 → 逐发实时 + 一行 WARN | ``test_h_missing_vehicle_params_fall_back_with_one_warn`` |

另加一条配置默认值闸（`clip_burst_max_s=10.0`、`clip_burst_margin_s=0.6`）。
"""

from __future__ import annotations

import re

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
clip_params = _pkg.clip_params
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

ARENA = "arena-v235"
FAST = "test:ClipFast"       # 0.5s / 3 发
SLOW = "test:ClipSlow"       # 2.5s / 3 发
LONG = "test:ClipLong"       # 8.0s / 5 发（撞 10.0s 软上限）
DRUM = "test:ClipDrum"       # 2.5s / 3 发，drum=True
UNKNOWN = "test:NoSuchCar"
TABLE = {
    FAST: {"short_reload_s": 0.5, "clip_capacity": 3, "drum": False},
    SLOW: {"short_reload_s": 2.5, "clip_capacity": 3, "drum": False},
    LONG: {"short_reload_s": 8.0, "clip_capacity": 5, "drum": False},
    DRUM: {"short_reload_s": 2.5, "clip_capacity": 3, "drum": True},
}
BURST_TEXT = "连中 {n} 发，打了 {total}。"
SINGLE_TEXT = "打了 {dmg}。"


def _frame(seq, events, *, vehicle, alive=True, mode="battle", team=None):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me={"vehicle": vehicle, "health_ratio": 0.9, "alive": alive},
        team=team or {},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判重启）。"""

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v235")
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

    def step(self, now, shots=(), events=(), *, vehicle=None, team=None):
        self.frame_seq += 1
        fresh = [self._shot(victim, dmg) for victim, dmg in shots]
        fresh.extend(self._event(event[0], event[1]) if isinstance(event, tuple) else event for event in events)
        text = self.arb.observe(
            _frame(self.frame_seq, fresh, vehicle=vehicle or self.vehicle, team=team), now
        )
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def shot_lines(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("speak you_shot")]


# ============================================================ a) 慢弹夹整梭一条
def test_a_slow_clip_three_shots_become_one_burst():
    d = _Drive(SLOW)
    assert d.step(0.0, [(101, 100)]) is None
    assert d.step(2.5, [(101, 200)]) is None
    assert d.step(5.0, [(101, 300)]) is None
    assert d.step(5.9) is None                    # 还没到软上限 / deadline
    assert d.step(6.0) == BURST_TEXT.format(n=3, total=600)
    assert d.step(7.0) is None
    assert d.speak() == [BURST_TEXT.format(n=3, total=600)]
    speak = d.shot_lines()
    assert len(speak) == 1 and "shots=3" in speak[0] and "total=600" in speak[0], speak
    assert "burst=1" in speak[0] and "focus=1" in speak[0], speak


# ============================================================ b) 10s 软上限切分
def test_b_long_clip_is_split_by_the_ten_second_soft_cap():
    d = _Drive(LONG)
    assert d.step(0.0, [(201, 100)]) is None
    assert d.step(8.0, [(201, 200)]) is None
    assert d.step(10.0) == BURST_TEXT.format(n=2, total=300)   # 软上限 10s
    assert d.step(16.0, [(201, 300)]) is None
    assert d.step(24.0, [(201, 400)]) is None
    assert d.step(26.0) == BURST_TEXT.format(n=2, total=700)
    assert d.step(32.0, [(201, 500)]) is None
    assert d.step(40.6) == SINGLE_TEXT.format(dmg=500)
    assert len(d.speak()) == 3
    spans = [float(match) for line in d.shot_lines() for match in re.findall(r"span=([0-9.]+)s", line)]
    assert spans and all(0.0 <= span <= 10.0 for span in spans), spans
    assert 100 + 200 + 300 + 400 + 500 == 1500
    assert all("1500" not in text for text in d.speak())


# ============================================================ c) <1s 仍累计
def test_c_fast_clip_still_accumulates():
    d = _Drive(FAST)
    assert d.step(0.0, [(301, 100)]) is None
    assert d.step(0.5, [(301, 200)]) is None
    assert d.step(1.0, [(301, 300)]) is None
    assert d.step(1.2) == BURST_TEXT.format(n=3, total=600)
    assert d.speak() == [BURST_TEXT.format(n=3, total=600)]
    assert len(d.shot_lines()) == 1


# ============================================================ d) 停手收口
def test_d_stopped_clip_closes_on_the_idle_deadline():
    d = _Drive(SLOW)
    assert d.step(0.0, [(401, 100)]) is None
    assert d.step(2.5, [(401, 200)]) is None
    # 最后一发之后的收口边界 = 2.5 + 短装填 2.5 + 余量 0.6 = 5.6s（远早于 10.0s）
    assert d.step(3.2) is None
    assert d.step(5.6) == BURST_TEXT.format(n=2, total=300)
    assert d.speak() == [BURST_TEXT.format(n=2, total=300)]


# ============================================================ e) enemy_low 不被延后
def test_e_enemy_low_is_not_delayed_by_the_window():
    d = _Drive(LONG)
    # 先建敌方存活基线（3），否则 enemy_low 的下降沿不成立
    assert d.step(0.0, team={"enemy_alive": 3, "enemy_total": 3, "ally_alive": 5}) is None
    assert d.step(0.1, [(501, 100)], team={"enemy_alive": 3, "enemy_total": 3, "ally_alive": 5}) is None
    said = d.step(1.0, team={"enemy_alive": 2, "enemy_total": 3, "ally_alive": 5})
    assert said is not None and "收尾" in said, said
    assert d.arb._clip_window is not None, "enemy_low 不该结束伤害窗口"
    assert d.step(10.0) == SINGLE_TEXT.format(dmg=100)
    assert d.speak()[0] == said


# ============================================================ f) critical 插队
def test_f_critical_interjects_and_the_window_still_closes():
    d = _Drive(LONG)
    assert d.step(0.1, [(601, 100)]) is None
    critical = d.step(1.0, events=[("on_fire", {})])
    assert critical is not None and "着火" in critical
    assert d.arb._clip_window is not None, "critical 不许打断伤害窗口"
    assert d.step(10.0) == SINGLE_TEXT.format(dmg=100)
    assert d.speak() == [critical, SINGLE_TEXT.format(dmg=100)]


# ============================================================ g) drum 仍逐发
def test_g_drum_vehicle_keeps_realtime_merge():
    d = _Drive(DRUM)
    assert d.step(0.0, [(701, 100)]) is None
    assert d.step(0.5, [(701, 200)]) is None
    assert d.step(1.5) == BURST_TEXT.format(n=2, total=300)
    assert d.arb._clip_window is None
    assert not [line for line in d.lines() if line.startswith("clip burst close")], d.lines()


# ============================================================ h) 参数缺失兜底
def test_h_missing_vehicle_params_fall_back_with_one_warn():
    d = _Drive(UNKNOWN)
    assert d.step(0.0, [(801, 100)]) is None
    assert d.step(1.0) == SINGLE_TEXT.format(dmg=100)
    assert d.arb._clip_window is None
    warns = [line for line in d.lines() if "车辆参数缺失" in line]
    assert len(warns) == 1, warns
    assert d.step(2.0, [(801, 200)]) is None
    assert d.step(3.0) == SINGLE_TEXT.format(dmg=200)
    assert len([line for line in d.lines() if "车辆参数缺失" in line]) == 1


# ============================================================ 配置默认值
def test_soft_cap_default_and_settings_are_wired():
    assert arbiter_mod.CLIP_BURST_MAX_S == 10.0
    assert settings_mod.DEFAULTS["clip_burst_max_s"] == 10.0
    assert settings_mod.DEFAULTS["clip_burst_margin_s"] == 0.6
    assert clip_params.SHORT_RELOAD_SPLIT_S == 1.0  # 只保留历史口径，不再决定是否累计
