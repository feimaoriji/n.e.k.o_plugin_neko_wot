"""v2.23 / M3：前线 / 整局倒计时 —— 读 ``arena.t_left``（v1.40 推导值），带四道读端闸。

这块的**缺口**不是"话术不好"，是"前线局一句话都没有"：``time_low``（v2.4）只认
``arena.time_left``（v1.27 显式剩余秒），而前线局那个键**整局都不存在**
（DATA_PROTOCOL 见设计文档 注 3：客户端只给 ``periodEndTime`` / ``periodLength`` 这类绝对
时间，写端按红线不做减法反推）→ 一局都不会说倒计时。mod v1.40 补了
``arena.t_left / t_src / t_period``（照客户端 ``max(0, periodEndTime - serverTime)``
每 tick 现算，**是推导值**），本版才开始消费它。

协议依据（``DATA_PROTOCOL.md`` 见设计文档「``t_left`` / ``t_src`` / ``t_period``」整段）：

* ``t_src == "server_clock"`` 才可信（回放/缺 ``periodEndTime``/首帧一律 null）；
* ``t_period`` 是算出这个值时的 ``arena.period`` —— **不等 = 上个阶段的值，作废**；
* ``t_left`` 是 ``int | null``，负数钳 0；**⛔ 绝不许用它判战斗结束**；
* 回放时三键显式 null。

自检闸（任务书 见设计文档 的 a~i）逐条对应：

| 闸 | 用例 |
|---|---|
| a) ``time_left`` 存在 → 与 v2.22 完全一致 | ``test_a_time_left_present_keeps_v222_behavior`` |
| b) ``t_left`` 三档下降沿 + 一局 3 句上限 | ``test_b_t_left_three_downward_edges_then_cap`` |
| c) ``t_src != "server_clock"`` → 一句不说 | ``test_c_t_src_must_be_server_clock`` |
| d) ``t_period != arena.period`` → 一句不说 | ``test_d_t_period_must_match_this_frame_period`` |
| e) ``t_left == 0`` → 一句不说 | ``test_e_t_left_zero_is_silence`` |
| f) 回放帧（``t_left`` 为 null）→ 一句不说 | ``test_f_replay_frame_with_null_t_left_is_silence`` |
| g) 加时锁（换局解） | ``test_g_overtime_latch_...`` |
| h) ``countdown_enabled=false`` → 两个源都不说 | ``test_h_countdown_disabled_silences_both_sources`` |
| i) 换局 → 三档额度清零 | ``test_i_new_battle_resets_the_three_tiers`` |
| j) 相位闸：只有 ``period=3``（战斗）开口 | ``test_preparation_period_is_total_silence`` / ``test_settlement_period_is_total_silence`` / ``test_phase_gate_accepts_the_measured_battle_period_only`` |

⚠️ **``arena.period`` 的真实语义**（2026-11-08 实机 + ``mod.log`` 实测）：
**1=加载 2=开局准备 3=正式战斗 4=结算**。旧用例一律用 ``period=2`` 构造 ——
那是跟着**错实现**（``ARENA_PERIOD_BATTLE = 2``，抄错文档）走的，所以全绿什么也证明不了；
现在"该说"的帧必须是 ``period=3``，``period=2``（准备）与 ``period=4``（结算）
是**反向对照**，一个字都不许说。

⚠️ 本文件只对 **mock 帧 + 协议语义**负责：现有 ``mod.log`` 里 **0 条** ``fl_clock``，
前线倒计时**还没有真局样本**（见 README 版本记录 v2.23）；但 22:25:06 那次误报
（准备期喊「剩最后半分钟。」）+ 真实战斗期三档全哑，是 ``period`` 语义错的实测铁证。
"""

from __future__ import annotations

import asyncio
import re

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

TEXT_2MIN = "还有两分钟。"
TEXT_1MIN = "还有一分钟。"
TEXT_30S = "剩最后半分钟。"
TIME_LOW_TEXT = "时间不多了。"

_MISSING = object()


# ------------------------------------------------------------------ 造帧
def _frame(seq: int, arena: dict | None, *, arena_id: str = "arena-v223", mode: str = "battle", events=()):
    """一帧"前线/常规战斗"的 mock：只带时间链需要的东西，别的事件一律不掺。"""
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena_id,
        me={"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True},
        team={
            "enemy_alive": 15,
            "enemy_total": 15,
            "ally_alive": 15,
            "ally_total": 15,
            "enemy_total_known": True,
        },
        arena=arena,
        mode_kind="standard",
        events=tuple(events),
    )


def _t_arena(
    t_left=_MISSING,
    *,
    period: int = 3,
    src=_MISSING,
    t_period=_MISSING,
    time_left=_MISSING,
    overtime=_MISSING,
) -> dict:
    """``arena`` 块：默认给出"可用的 t_left"三件套，按需逐键覆盖。

    ⚠️ 默认 ``period=3`` 是**正式战斗期**（2026-11-08 实测：1=加载 2=准备
    3=战斗 4=结算）。旧用例用 2 构造是跟着错实现走的，全绿说明不了任何事。
    """
    arena: dict = {"period": period}
    if src is _MISSING:
        src = "server_clock"
    if t_period is _MISSING:
        t_period = period
    if src is not _MISSING:
        arena["t_src"] = src
    if t_period is not _MISSING:
        arena["t_period"] = t_period
    if t_left is not _MISSING:
        arena["t_left"] = t_left
    if time_left is not _MISSING:
        arena["time_left"] = time_left
    if overtime is not _MISSING:
        arena["overtime"] = overtime
    return arena


def _time_arena(remaining, *, overtime=_MISSING) -> dict:
    """v1.27 的常规局：``time_left`` 显式剩余秒（可选 ``overtime``）。

    ``period=3`` = 正式战斗期（实测语义，见 ``_t_arena``）。
    """
    arena: dict = {"period": 3, "time_left": remaining}
    if overtime is not _MISSING:
        arena["overtime"] = overtime
    return arena


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion223")
    return arbiter_mod.Arbiter(logger=logger, **kwargs), logger


def _lines(logger) -> list[str]:
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _drive(arbiter, arenas, *, arena_id: str = "arena-v223", step: float = 10.0, start_seq: int = 1):
    """按顺序喂若干 arena 块，返回每一帧说出口的话（``None`` = 没说）。

    ``step`` 默认 10 秒：倒计时的闸是**数值下降沿**不是时间，秒数只用来清同类冷却，
    给足才不会让 5 秒冷却把"下一档"误伤掉（真局里 120→60→30 各隔一分钟）。
    """
    said: list[str | None] = []
    now = 0.0
    for index, arena in enumerate(arenas):
        said.append(arbiter.observe(_frame(start_seq + index, arena, arena_id=arena_id), now))
        now += step
    return said


# ============================================================ a) time_left 回归
def test_a_time_left_present_keeps_v222_behavior():
    """``time_left`` 在 → **v2.22 行为一字不差**：>60 不说、≤60 一局只说一次。

    同时锁 D 段：这条路径上**不许**出现 120/30 档（"宁缺毋滥"），哪怕同一帧
    ``t_left`` 也给了合法值 —— ``time_left`` 优先，``t_left`` 一帧都不看。
    """
    arb, log = _arb(min_gap_s=0.0)
    said = _drive(
        arb,
        [
            _time_arena(300),
            _time_arena(61),
            _time_arena(60),
            _time_arena(30),
            _time_arena(20),
        ],
    )
    assert said == [None, None, TIME_LOW_TEXT, None, None], said
    assert arb._time_low_count == 1
    assert arb._countdown_count == 0
    speak = [line for line in _lines(log) if line.startswith("speak time_low ")]
    assert len(speak) == 1 and "src=time_left" in speak[0], speak


def test_a_time_left_wins_over_a_perfectly_valid_t_left():
    """两个源同帧都有 → 只走 ``time_left``（A 段"取到就停"），绝不叠加播报。"""
    arb, _ = _arb(min_gap_s=0.0)
    said = _drive(
        arb,
        [
            _t_arena(130, time_left=300),
            _t_arena(119, time_left=300),
            _t_arena(59, time_left=59),
        ],
    )
    assert said == [None, None, TIME_LOW_TEXT], said
    assert arb._countdown_count == 0


# ============================================================ b) 三档下降沿 + 上限
def test_b_t_left_three_downward_edges_then_cap():
    """130 → 119 / 61 → 59 / 31 → 29 各说一句；之后 28、25 不再说（一局 3 句上限）。"""
    arb, log = _arb(min_gap_s=0.0)
    values = [130, 119, 61, 59, 31, 29, 28, 25]
    said = _drive(arb, [_t_arena(value) for value in values])
    assert said == [None, TEXT_2MIN, None, TEXT_1MIN, None, TEXT_30S, None, None], said
    assert arb._countdown_count == 3
    assert arb._countdown_tiers_used == set(arbiter_mod.COUNTDOWN_TIER_SET)

    speak = [line for line in _lines(log) if line.startswith("speak countdown ")]
    assert len(speak) == 3, speak
    assert all("src=t_left" in line for line in speak), speak
    assert all("level=warning" in line for line in speak), speak


def test_b_thresholds_are_lower_edge_inclusive():
    """边界归属：120 → 两分钟档；60 → 一分钟档；30 → 半分钟档（和 "≤60" 同一种口径）。"""
    assert arbiter_mod._countdown_band_for(120.0) == "countdown_2min"
    assert arbiter_mod._countdown_band_for(60.0) == "countdown_1min"
    assert arbiter_mod._countdown_band_for(30.0) == "countdown_30s"
    assert arbiter_mod._countdown_band_for(120.5) is None
    assert arbiter_mod._countdown_band_for(60.5) == "countdown_2min"
    assert arbiter_mod._countdown_band_for(30.5) == "countdown_1min"
    assert arbiter_mod._countdown_band_for(0.5) == "countdown_30s"
    assert arbiter_mod._countdown_band_for(0.0) is None
    assert arbiter_mod._countdown_band_for(-3.0) is None


def test_b_a_big_jump_says_the_band_the_value_is_actually_in():
    """两帧之间跨好几档（resync / 换阶段 / 插件晚启动）→ 说**当前值所在档**，不是被跨过的那档。

    130 → 25 说"剩最后半分钟"（此时再说"还有两分钟"就是假信息）；130 → 100 说两分钟。
    """
    arb, _ = _arb(min_gap_s=0.0)
    assert _drive(arb, [_t_arena(130), _t_arena(25)]) == [None, TEXT_30S]

    arb2, _ = _arb(min_gap_s=0.0)
    assert _drive(arb2, [_t_arena(130), _t_arena(100)]) == [None, TEXT_2MIN]


def test_b_rebound_never_revives_a_spent_tier():
    """``t_left`` 回弹（协议允许加时/换阶段）→ 已说过的档位不复活，额度不还。"""
    arb, _ = _arb(min_gap_s=0.0)
    said = _drive(arb, [_t_arena(130), _t_arena(119), _t_arena(59), _t_arena(200), _t_arena(100), _t_arena(29)])
    assert said == [None, TEXT_2MIN, TEXT_1MIN, None, None, TEXT_30S], said


# ============================================================ c) t_src 闸
@pytest.mark.parametrize("src", [None, "", "client_clock", "server", 1, True])
def test_c_t_src_must_be_server_clock(src):
    """``t_src`` 不是 ``"server_clock"``（null / 空串 / 别的字符串 / 脏值）→ 一句都不说。"""
    arb, log = _arb(min_gap_s=0.0)
    said = _drive(arb, [_t_arena(130, src=src), _t_arena(119, src=src), _t_arena(59, src=src)])
    assert said == [None, None, None], src
    assert not [line for line in _lines(log) if line.startswith("speak ")]


def test_c_missing_t_src_key_is_silence():
    """``t_src`` 整个缺键 = 老写端 / 脏帧 → 不许"没有就当 server_clock"。"""
    arena = {"period": 3, "t_left": 119, "t_period": 3}
    assert arbiter_mod._arena_t_left(_frame(1, arena), 3) is None


# ============================================================ d) t_period 闸
@ pytest.mark.parametrize("t_period", [1, 2, 0, None, "3"])
def test_d_t_period_must_match_this_frame_period(t_period):
    """``t_period != arena.period`` → 这个值属于上一个阶段，**作废**（一句都不说）。"""
    arb, log = _arb(min_gap_s=0.0)
    said = _drive(arb, [_t_arena(130, t_period=t_period), _t_arena(119, t_period=t_period)])
    assert said == [None, None], t_period
    assert not [line for line in _lines(log) if line.startswith("speak ")]


def test_d_mismatch_on_the_edge_frame_kills_that_edge():
    """基线那帧合法、下降沿那帧 ``t_period`` 变了 → 这一帧的边沿不成立。"""
    arb, _ = _arb(min_gap_s=0.0)
    said = _drive(arb, [_t_arena(130), _t_arena(119, t_period=1), _t_arena(118)])
    assert said == [None, None, TEXT_2MIN], said


def test_d_missing_t_period_key_is_silence():
    arena = {"period": 3, "t_left": 119, "t_src": "server_clock"}
    assert arbiter_mod._arena_t_left(_frame(1, arena), 3) is None


# ============================================================ e) t_left == 0
def test_e_t_left_zero_is_silence():
    """``t_left == 0`` → 一个字都不说，**哪怕前面从没过阈值**；⛔ 也不许判结束。"""
    arb, log = _arb(min_gap_s=0.0)
    assert _drive(arb, [_t_arena(0), _t_arena(0), _t_arena(0)]) == [None, None, None]
    assert not [line for line in _lines(log) if line.startswith("speak ")]

    arb2, _ = _arb(min_gap_s=0.0)
    # 200 → 0：跨过了全部三个阈值，仍然一声不吭（推导值 0 ≠ 结束）
    assert _drive(arb2, [_t_arena(200), _t_arena(0)]) == [None, None]
    assert arb2._countdown_count == 0


def test_e_t_left_zero_never_produces_a_battle_end():
    """⛔ 红线：``t_left == 0`` 不许合成/触发 ``battle_end``（结束只认 battle_end / arena）。"""
    arb, _ = _arb(min_gap_s=0.0)
    arb.observe(_frame(1, _t_arena(200)), 0.0)
    frame = _frame(2, _t_arena(0))
    derived = arb._derive(frame, 10.0)
    assert [event["id"] for event in derived] == [], derived
    assert arb.observe(frame, 10.0) is None


def test_e_missing_or_dirty_t_left_is_not_zero():
    """``t_left`` 的 None / 缺键 / 字符串 / bool 一律"看不到"，**不是 0**、不是"到点"。"""
    for value in (None, "119", True, [], {}):
        arena = _t_arena(value)
        assert arbiter_mod._arena_t_left(_frame(1, arena), 3) is None, value
    assert arbiter_mod._arena_t_left(_frame(1, {"period": 3, "t_src": "server_clock", "t_period": 3}), 3) is None


# ============================================================ f) 回放帧
def test_f_replay_frame_with_null_t_left_is_silence():
    """回放/离线：写端把三键写成**显式 null**（协议 见设计文档）→ 读端闭嘴。

    ⚠️ 读端这里**不另认 ``state.replay``**：协议把"回放不可信"落实成三键 null 这个
    可判定形状，读端只对"拿不到可信倒计时"负责。回放里若写端违约给了数，那是写端
    契约问题（本轮的闸是四道读端闸 + 协议，不是猜回放状态）。
    """
    replay = {"period": 3, "t_left": None, "t_src": None, "t_period": None}
    arb, log = _arb(min_gap_s=0.0)
    assert _drive(arb, [replay, replay, replay, replay]) == [None, None, None, None]
    assert not [line for line in _lines(log) if line.startswith("speak ")]


def test_f_replay_shape_is_the_documented_null_triplet():
    """把"三键显式 null"这个形状本身钉住：任何一键非 null 都不该被当成回放。"""
    replay = {"period": 3, "t_left": None, "t_src": None, "t_period": None}
    assert arbiter_mod._arena_t_left(_frame(1, replay), 3) is None


# ============================================================ g) 加时锁
def test_g_overtime_latch_silences_t_left_then_new_battle_unlocks():
    """``overtime=true`` 出现过一次 → 之后 ``t_left`` 驱动的话**整局**静音；换局解锁。"""
    arb, log = _arb(min_gap_s=0.0)
    said = _drive(arb, [_t_arena(200, overtime=True), _t_arena(110), _t_arena(59), _t_arena(29)])
    assert said == [None, None, None, None], said
    assert arb._countdown_locked is True
    drops = [line for line in _lines(log) if line.startswith("drop countdown ")]
    assert any("countdown_locked(overtime)" in line and "src=t_left" in line for line in drops), drops

    # 换局：锁解除，新一局从头开始照样能说
    said = _drive(arb, [_t_arena(200), _t_arena(119)], arena_id="arena-v223-next")
    assert said == [None, TEXT_2MIN], said
    assert arb._countdown_locked is False


def test_g_overtime_latch_survives_a_non_battle_frame():
    """加时很可能在"人死了"的时候到来（前线局）：锁**不论相位**都要合上。

    否则复活后 t_left 还剩 110 秒，就会在加时里说"还有两分钟"—— 加时没有确定终点。
    """
    arb, _ = _arb(min_gap_s=0.0)
    assert arb.observe(_frame(1, _t_arena(0, overtime=True), mode="dead"), 0.0) is None
    assert arb._countdown_locked is True
    assert _drive(arb, [_t_arena(200), _t_arena(110)], start_seq=2) == [None, None]


def test_g_overtime_latch_does_not_touch_the_time_low_lock():
    """两把锁**各管各的**（任务书 B3）：t_left 链的锁不碰 ``_time_low_locked``，反之亦然。"""
    arb, _ = _arb(min_gap_s=0.0)
    arb.observe(_frame(1, _t_arena(200, overtime=True)), 0.0)
    assert arb._countdown_locked is True
    # 这一帧在 t_left 链上，不该顺手把 time_low 的锁合上（那是另一条链的额度）
    assert arb._time_low_locked is False

    arb2, _ = _arb(min_gap_s=0.0)
    arb2.observe(_frame(1, _time_arena(60, overtime=True)), 0.0)
    assert arb2._time_low_locked is True
    assert arb2._countdown_locked is True  # 加时这件事对两条链都是"本局已加时"


# ============================================================ h) 总开关
def test_h_countdown_disabled_silences_both_sources():
    """``countdown_enabled=false`` → ``time_left`` 与 ``t_left`` **两个源都不说**（含 time_low）。"""
    arb, log = _arb(min_gap_s=0.0, countdown_enabled=False)
    assert _drive(arb, [_time_arena(300), _time_arena(59), _time_arena(30)]) == [None, None, None]
    assert arb._time_low_count == 0
    assert not [line for line in _lines(log) if line.startswith("speak ")]

    arb2, log2 = _arb(min_gap_s=0.0, countdown_enabled=False)
    assert _drive(arb2, [_t_arena(130), _t_arena(119), _t_arena(59), _t_arena(29)]) == [None, None, None, None]
    assert arb2._countdown_count == 0
    assert not [line for line in _lines(log2) if line.startswith("speak ")]


# ============================================================ i) 换局清零
def test_i_new_battle_resets_the_three_tiers():
    """``arena_id`` 变 → 三档额度清零，新一局同样的 130 → 119 能再说一次。"""
    arb, _ = _arb(min_gap_s=0.0)
    assert _drive(arb, [_t_arena(130), _t_arena(119), _t_arena(59)]) == [None, TEXT_2MIN, TEXT_1MIN]
    assert arb._countdown_tiers_used == {"countdown_2min", "countdown_1min"}

    said = _drive(arb, [_t_arena(130), _t_arena(119), _t_arena(59)], arena_id="arena-v223-2")
    assert said == [None, TEXT_2MIN, TEXT_1MIN], said
    assert arb._countdown_count == 2


def test_i_clear_derived_is_the_only_reset_point():
    """``_clear_derived`` 一处清空（换局/启动同一入口），不是每个 detector 各清各的。"""
    arb, _ = _arb(min_gap_s=0.0)
    _drive(arb, [_t_arena(130), _t_arena(119)])
    assert arb._countdown_tiers_used and arb._countdown_prev is not None
    arb._clear_derived()
    assert arb._countdown_prev is None
    assert arb._countdown_band is None
    assert arb._countdown_tiers_used == set()
    assert arb._countdown_count == 0
    assert arb._countdown_locked is False


# ============================================================ 两源全缺 = 静音
def test_no_clock_anywhere_is_silence():
    """两个源同帧都缺（``arena`` 只有 period）→ 一句都不说，也绝不反推。"""
    arb, log = _arb(min_gap_s=0.0)
    assert _drive(arb, [{"period": 3} for _ in range(5)]) == [None] * 5
    assert not [line for line in _lines(log) if line.startswith("speak ")]


def test_period_length_and_phase_are_never_used_to_derive_seconds():
    """⛔ 红线：``periodLength`` / ``phase`` / 别名键一个都不认（拿不到就闭嘴）。"""
    arena = {
        "period": 3,
        "periodLength": 900,
        "phase": 2,
        "timeLeft": 30,
        "remaining": 30,
        "seconds_left": 30,
    }
    arb, _ = _arb(min_gap_s=0.0)
    assert _drive(arb, [dict(arena) for _ in range(4)]) == [None] * 4


# ==================================================== 相位闸（实测 period 语义）
def test_preparation_period_is_total_silence():
    """⛔ 反向对照：``period=2``（开局准备，``periodLength`` 30）→ 一个字都不许说。

    这就是 2026-11-08 22:25:06 那次误报的形状：旧实现把"准备期"当成战斗期，
    在开打前的 30 秒里喊「剩最后半分钟。」。两个源都要压住（``time_left`` 与 ``t_left``）。
    """
    for arena in (
        {"period": 2, "periodLength": 30, "time_left": 29, "overtime": False},
        _t_arena(119, period=2, time_left=29),
    ):
        arb, log = _arb(min_gap_s=0.0)
        said = _drive(arb, [dict(arena), dict(arena), _t_arena(118, period=2)])
        assert said == [None, None, None], arena
        assert not [line for line in _lines(log) if line.startswith("speak ")]


def test_settlement_period_is_total_silence():
    """⛔ 反向对照：``period=4``（结算，60 秒）→ 时间播报一个字都不许说。

    结算那 60 秒**也有**倒计时，放进来就会在结算屏上喊"还有一分钟"。
    ``period`` 是 3（战斗）才开口；4 必须闭嘴，哪怕 ``mode`` 还是 ``battle``。
    """
    arb, log = _arb(min_gap_s=0.0)
    settle = {"period": 4, "periodLength": 60, "time_left": 30}
    assert _drive(arb, [dict(settle), dict(settle), _t_arena(29, period=4)]) == [None, None, None]
    assert not [line for line in _lines(log) if line.startswith("speak ")]

    # 反向钉住：同一组数值换成 period=3 就该说（证明上面不是"什么都没测到"的假绿）
    arb2, _ = _arb(min_gap_s=0.0)
    assert _drive(arb2, [_t_arena(130), _t_arena(119)]) == [None, TEXT_2MIN]


def test_phase_gate_accepts_the_measured_battle_period_only():
    """相位闸的判据本身：``_is_battle_period`` 只认 3（以后从更高编号起打也不漏）。"""
    assert arbiter_mod.ARENA_PERIOD_BATTLE_MIN == 3
    assert arbiter_mod.ARENA_PERIOD_SETTLE == 4
    for period in (None, 0, 1, 2, 4, 5):
        assert arbiter_mod._is_battle_period(period) is False, period
    assert arbiter_mod._is_battle_period(3) is True


@pytest.mark.parametrize("period", [0, 1, 2, 4, None])
def test_non_battle_phase_is_silence(period):
    """等待 / 准备 / 结算 / 缺键 → 不是"还在打但时间不多"，一句都不说。"""
    arb, _ = _arb(min_gap_s=0.0)
    arena = {"time_left": 10.0, "t_left": 10, "t_src": "server_clock"}
    if period is not None:
        arena["period"] = period
        arena["t_period"] = period
    said = _drive(arb, [dict(arena) for _ in range(2)])
    assert said == [None, None], period


# ============================================================ 派生事件形状
def test_countdown_event_shape_and_tier():
    """合成事件：``id=countdown`` + ``payload.tier`` + ``derived=True``（只走派生层）。"""
    arb, _ = _arb(min_gap_s=0.0)
    arb._derive(_frame(1, _t_arena(130)), 0.0)
    emitted = arb._derive(_frame(2, _t_arena(119)), 1.0)
    assert [event["id"] for event in emitted] == ["countdown"], emitted
    assert emitted[0]["payload"] == {"tier": "countdown_2min"}
    assert emitted[0]["derived"] is True
    assert arbiter_mod.COUNTDOWN_EVENT_ID in arbiter_mod.DERIVED_EVENT_IDS
    assert arbiter_mod.COUNTDOWN_EVENT_ID not in arbiter_mod.TYPE_COOLDOWN_S


# ============================================================ 日志 src 尾巴
def test_drop_lines_also_carry_the_source():
    """``drop`` 行同样要能看出是谁供的数（任务书 D）—— 两条链各验一次。

    同一帧塞一条 critical（``you_died``）把 warning 档的时钟句挤掉，看 drop 行的
    ``level_lost_to_critical`` 后面有没有 ``src=``。
    """
    dead = {"seq": 900, "id": "you_died", "ts": 1000.0, "payload": {"deaths": 1}}

    arb, log = _arb(min_gap_s=0.0)
    said = arb.observe(_frame(1, _time_arena(60), events=(dead,)), 0.0)
    assert said is not None and "被击毁" in said, said
    drops = [line for line in _lines(log) if line.startswith("drop time_low ")]
    assert any("level_lost_to_critical" in line and "src=time_left" in line for line in drops), drops

    arb2, log2 = _arb(min_gap_s=0.0)
    arb2.observe(_frame(1, _t_arena(130)), 0.0)
    edge = dict(dead, seq=901)
    said = arb2.observe(_frame(2, _t_arena(119), events=(edge,)), 10.0)
    assert said is not None and "被击毁" in said, said
    drops = [line for line in _lines(log2) if line.startswith("drop countdown ")]
    assert any("level_lost_to_critical" in line and "src=t_left" in line for line in drops), drops


# ============================================================ 话术 / 配置 / 接线
@pytest.mark.parametrize(
    ("tier", "text"),
    [
        ("countdown_2min", TEXT_2MIN),
        ("countdown_1min", TEXT_1MIN),
        ("countdown_30s", TEXT_30S),
    ],
)
def test_three_phrases_are_shipped_short_and_compliant(tier, text):
    """口径：≤14 字、零数字（不带具体秒数）、无禁词、不估算对手、不给战术建议。"""
    lines = phrases_mod.PHRASE_BOOK.lines("countdown", tier)
    assert lines == (text,), (tier, lines)
    assert text in phrases_mod.DEFAULT_PHRASES["countdown"][tier]
    assert len(text) <= 14, (tier, text, len(text))
    assert re.search(r"\d", text) is None, (tier, text)
    assert not arbiter_mod.preach_is_forbidden(text), (tier, text)
    # "分钟"本身是这三句的正当用词（任务书给的正是"还有两分钟"），禁的是**数字**
    # （上面 ``\d`` 那条）与敌方/位置/战术词。
    for banned in ("敌人", "敌方", "对面", "位置", "距离", "米", "秒", "建议", "躲", "撤", "绕"):
        assert banned not in text, (tier, banned, text)


def test_shipped_phrases_json_matches_the_builtin_table():
    """``data/phrases.json`` 与 ``phrases.DEFAULT_PHRASES`` 逐字一致（只改一边就红）。"""
    import json
    from pathlib import Path

    path = Path(phrases_mod.PHRASES_PATH)
    table = json.loads(path.read_text(encoding="utf-8"))["events"]
    assert table["countdown"] == {
        "countdown_2min": [TEXT_2MIN],
        "countdown_1min": [TEXT_1MIN],
        "countdown_30s": [TEXT_30S],
    }
    builtin = {tier: list(lines) for tier, lines in phrases_mod.DEFAULT_PHRASES["countdown"].items()}
    assert builtin == table["countdown"]


def test_v223_settings_defaults_and_dirty_values():
    assert settings_mod.DEFAULTS["countdown_enabled"] is True
    assert settings_mod.parse_settings({}).countdown_enabled is True
    assert settings_mod.parse_settings({"countdown_enabled": False}).countdown_enabled is False
    # 读不懂 → 保持默认（开）：关掉是显式动作，不该被一个坏值顺手完成。
    for dirty in (None, "", "maybe", [], {}, 2):
        assert settings_mod.parse_settings({"countdown_enabled": dirty}).countdown_enabled is True, dirty


def test_config_example_and_readme_document_the_new_key():
    from pathlib import Path

    plugin_dir = Path(phrases_mod.PHRASES_PATH).parents[1]
    example = (plugin_dir / "config.example.toml").read_text(encoding="utf-8")
    # S5：配置键表在 docs/CONFIG_REFERENCE.md，版本记录在 docs/CHANGELOG_DETAIL.md。
    config_doc = (plugin_dir / "docs" / "CONFIG_REFERENCE.md").read_text(encoding="utf-8")
    changelog = (plugin_dir / "docs" / "CHANGELOG_DETAIL.md").read_text(encoding="utf-8")
    assert "countdown_enabled" in example
    assert "countdown_enabled" in config_doc
    assert "t_left" in example and "t_left" in config_doc
    # 版本记录要有 v2.23 这一行（"改句子要顺手动版本记录"）。
    assert "| v2.23 |" in changelog


def test_plugin_wires_the_countdown_switch_into_the_arbiter(make_plugin):
    plugin, host = make_plugin({"dry_run": True, "countdown_enabled": False})
    asyncio.run(plugin.startup())
    arbiter = plugin._arbiter
    assert arbiter.countdown_enabled is False
    records = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert records, host.logger.records
    assert "countdown=False" in records[0], records[0]


def test_countdown_tables_agree():
    """常量与标注口径互相钉住：三档、顺序、上限。"""
    assert [tier for _seconds, tier in arbiter_mod.COUNTDOWN_TIERS] == [
        "countdown_2min",
        "countdown_1min",
        "countdown_30s",
    ]
    assert [seconds for seconds, _tier in arbiter_mod.COUNTDOWN_TIERS] == [120.0, 60.0, 30.0]
    assert arbiter_mod.COUNTDOWN_MAX_LINES == 3
    assert arbiter_mod.COUNTDOWN_MAX_LINES == len(arbiter_mod.COUNTDOWN_TIER_SET)
    assert arbiter_mod.EVENT_LEVELS["countdown"] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.PRIORITY["countdown"] < arbiter_mod.PRIORITY["battle_end"]
    assert arbiter_mod.DERIVED_COOLDOWN_S["countdown"] > 0.0
