"""v2.66：过热 C 档改判据为**本轮峰值**（`HEAT_COOLED_PEAK_RATIO = 0.5`）。

用户 2026-11-22 20:1x 的三条原话口径（照抄）：

1. "C 档如果配对就会必定先后有过热和凉下来了，在过热冷却期间玩家除了协助和手机播报
   不会有其他消息" → **配对否掉**：要求"先说过「烫了」才准说「凉」"，就会在 A 被
   gap/额度压掉时把"凉下来了（=又能开火了）"永远吞掉 —— 该说的没说。
2. "正常开火控制在极限没有过热并冷却也没有播报会导致，这不符合预期" → 卡临界、没过热
   但接近过热后冷下来，**也要能说一句**。
3. "每次开两发让 20->0 就播报凉下来了也不行" → 小幅波动（峰值只到 20%）**不许**报。

⇒ 唯一同时满足三条的判据 = **本轮峰值占比**（peak ratio），不是配对、也不是"只要从
>1 掉到 <=1"。

C 档新判据（全部成立才出）：
  ① 当前 `overheated` 为 falsy；② 当前 `value <= HEAT_COOLED_VALUE`（1.0）；
  ③ `_heat_peak_value >= HEAT_COOLED_PEAK_RATIO(0.5) × max`（**唯一阀门**）；
  ④ 同一个过热周期只出一次（出完立刻把 peak 归零）。

本文件覆盖派单 §验收的 5 条 + trace + "A 被 gap 压掉但 C 照说"。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

A_TEXT = "炮管烫了，停一下。"
C_TEXT = "凉下来了。"
A_ID = arbiter_mod.HEAT_OVERHEATED_EVENT_ID
C_ID = arbiter_mod.HEAT_COOLED_EVENT_ID
PEAK_RATIO = arbiter_mod.HEAT_COOLED_PEAK_RATIO
ARENA = "arena-v266"


def _heat(value, *, overheated=False, maximum=100.0):
    return {"max": maximum, "value": value, "overheated": overheated}


def _frame(seq, heat, *, arena_id=ARENA):
    me = {"vehicle_name": "Ares 90 C", "health_ratio": 0.9, "alive": True}
    if heat is not None:
        me["heat"] = heat
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena_id,
        me=me,
        team={},
        arena={"period": 3},
        mode_kind="standard",
        events=(),
    )


class _Drive:
    def __init__(self) -> None:
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.companion266")
        self.arb = arbiter_mod.Arbiter(min_gap_s=0.0, logger=self.log)
        self.seq = 0

    def step(self, value, now, *, overheated=False, heat=None, arena_id=ARENA):
        self.seq += 1
        payload = heat if heat is not None else _heat(value, overheated=overheated)
        return self.arb.observe(_frame(self.seq, payload, arena_id=arena_id), now)

    def lines(self):
        return [rec.split(": ", 1)[1] if ": " in rec else rec for rec in self.log.records]


# ================================================== ① 峰值 20% → 不说
def test_small_fluctuation_never_says_cooled():
    """`0→20→0`（峰值 20% < 50%）：一句都不出（用户第 3 条原话）。"""
    d = _Drive()
    assert d.step(20.0, 0.0) is None
    assert d.step(0.0, 5.0) is None
    assert not [line for line in d.lines() if line.startswith("speak mech_heat_cooled")], d.lines()


# ================================================== ② 真过热 → 烫 + 凉
def test_real_overheat_says_both_tiers():
    """`0→100(过热)→48→0`：出「炮管烫了」+ 出「凉下来了」。"""
    d = _Drive()
    assert d.step(0.0, 0.0) is None
    assert d.step(100.0, 1.0, overheated=True) == A_TEXT
    assert d.step(48.8, 12.0) is None
    said = d.step(0.0, 20.0)
    assert said == C_TEXT, (said, d.lines())


# ================================================== ③ A 被 gap 压掉，C 照说
def test_cooled_still_speaks_when_the_hot_line_was_gapped():
    """A 被 `heat_gap` 压掉时，C **仍然**要说 —— 本条就是"配对否掉"的正面证据。"""
    d = _Drive()
    assert d.step(50.0, 0.0) is None                          # 基线（不过热）
    assert d.step(100.0, 0.5, overheated=True) == A_TEXT      # 第一次 A：说出口，占住 10 秒间隔
    assert d.step(50.0, 2.0) is None
    assert d.step(100.0, 3.0, overheated=True) is None         # 第二次 A：被 heat_gap 压掉
    assert any("heat_gap" in line for line in d.lines()), d.lines()
    assert d.step(0.0, 4.0) is None                            # C 也被同一条间隔压掉
    said = d.step(0.0, 14.0)                                   # 间隔过去 → C 补说
    assert said == C_TEXT, (said, d.lines())


# ================================================== ④ 卡临界后冷下来 → 说
def test_near_limit_without_overheat_still_says_cooled():
    """`0→60→0`（没过热、峰值 60% ≥ 50%）：**出**「凉下来了」（用户第 2 条原话）。"""
    d = _Drive()
    assert d.step(0.0, 0.0) is None
    assert d.step(60.0, 1.0) is None
    said = d.step(0.0, 5.0)
    assert said == C_TEXT, (said, d.lines())


# ================================================== ⑤ 同一周期只出一次
def test_cooled_is_said_only_once_per_cycle():
    """一次完整过热周期内「凉下来了」只出一次；之后一直 0 也不再重复。"""
    d = _Drive()
    assert d.step(50.0, 0.0) is None
    assert d.step(100.0, 0.5, overheated=True) == A_TEXT
    assert d.step(0.0, 12.0) == C_TEXT
    for index in range(3):
        assert d.step(0.0, 20.0 + index * 5.0) is None, d.lines()
    speaks = [line for line in d.lines() if line.startswith("speak mech_heat_cooled")]
    assert len(speaks) == 1, d.lines()


# ================================================== ⑥ 冷车全程静默
def test_cold_car_is_silent_all_the_way():
    d = _Drive()
    said = [d.step(0.0, index * 5.0) for index in range(4)]
    assert [text for text in said if text] == [], said


# ================================================== ⑦ 诊断 trace
def test_heat_trace_covers_peak_flip_and_zero():
    """`heat trace:` 三因都能出现（帧间隔 2 秒 > 5 秒限流的一半，逐步放行），字段齐全。"""
    d = _Drive()
    for index, value in enumerate((10.0, 40.0, 70.0, 100.0)):
        d.step(value, index * 2.0, overheated=(value >= 100.0))
    d.step(48.8, 7.0)                                # 松手回落（这一帧被 5 秒限流吃掉）
    d.step(0.0, 13.0)                                # 归零 → cause=zero
    lines = [line for line in d.lines() if "heat trace:" in line]
    assert lines, d.lines()
    assert any("cause=peak" in line for line in lines), lines
    assert any("cause=flip" in line for line in lines), lines
    assert any("cause=zero" in line for line in lines), lines
    assert all("peak=" in line and " r=" in line and "over=" in line for line in lines), lines


def test_heat_trace_is_throttled_to_five_seconds():
    """4Hz 逐帧升温：5 秒限流内最多 1 行（别把真机日志刷爆）。"""
    d = _Drive()
    for index in range(1, 11):                       # 10 → 100，每 0.3 秒一帧
        d.step(index * 10.0, index * 0.3, overheated=(index == 10))
    lines = [line for line in d.lines() if "heat trace:" in line]
    assert len(lines) == 1, lines


def test_heat_trace_is_pure_log_and_never_touches_the_protocol():
    d = _Drive()
    d.step(100.0, 0.0, overheated=True)
    d.step(0.0, 12.0)
    assert not [line for line in d.lines() if line.startswith("heat trace:") and "state" in line]
    assert not [event for event in d.log.records if "heat trace" in event and "event" in event]
