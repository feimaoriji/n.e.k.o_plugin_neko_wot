"""v2.62：过热（``me.heat``）A/C 两档播报 —— **只做到顶 + 凉回来，不做临界预警**。

背景（真机 2026-11-22 17:49，Ares 90 C / ``usa:A191_Ares_90_C``）：

* ``state.json`` 的 ``me.heat = {"max": 100.0, "value": <float>, "overheated": <bool>}``
  **数据一直在采**，插件从未消费 → 过热零播报；
* 完整一轮（17:49:55→17:50:17）：温度每 ~0.3 s **+11**，33→44→…→**100** 到顶触发过热；
  松手后 ``100 → 99.5 → 86.9 → 48.8 → 0``，约 **18 秒回零**；
* ⚠️ 链路实测**约 15 秒**（插件推给猫娘 → 她真正用 TTS 说出来）。所以「80% 预警」纯废
  —— **用户拍板只做 A（到顶）+ C（凉回来）两档，不做预警**；话术一律是**状态陈述**，
  ⛔ 不写"立刻停止"这类时限指令。

| 行为 | 用例 |
|---|---|
| A 档：`overheated` false→true | ``test_a_fires_on_the_overheated_edge`` |
| 连续 5 帧 `overheated=true` 只说一次 | ``test_a_speaks_only_once_while_it_stays_overheated`` |
| C 档：过热后 `value` 87 → 0 | ``test_c_fires_when_the_barrel_really_returns_to_zero`` |
| 没过热、只有 `value` 20→0（峰值 20% < 50%）→ 不说 C（v2.66 峰值口径） | ``test_c_never_fires_without_a_real_overheat`` |
| 没有 `heat` 键 → 全程静默 | ``test_no_heat_block_is_silent_everywhere`` |
| v2.67：每局不限句数，第 3 次到顶照样说（只受 10 秒间隔约束） | ``test_a_is_not_capped_per_battle`` |
| v2.67：C 被间隔挡掉后峰值立刻清零，同一周期不再逐帧 drop | ``test_c_clears_its_peak_even_when_blocked`` |
| v2.67：代码里不再有每局额度 / `quota_used` | ``test_no_quota_drop_reason_anymore`` |
| v2.67：三次过热间隔 >10 秒 → 三句都说 | ``test_overheat_speaks_again_after_ten_seconds`` |
| `overheated` 缺键 + `value=100/max=100` → 回退判据 | ``test_a_falls_back_to_the_ratio_when_the_flag_is_missing`` |
| A/C 共用 10 秒间隔 | ``test_a_and_c_share_the_ten_second_gap`` |
| 换局状态归零 / 启动基线不出声 | ``test_heat_state_resets_next_battle`` / ``test_prime_does_not_speak_a_running_heat`` |
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

A_TEXT = "炮管烫了，停一下。"
C_TEXT = "凉下来了。"
A_ID = arbiter_mod.HEAT_OVERHEATED_EVENT_ID
C_ID = arbiter_mod.HEAT_COOLED_EVENT_ID
_MISSING = object()


# ------------------------------------------------------------------ 造帧 / 造器
def _frame(
    seq: int,
    *,
    heat: object = _MISSING,
    me: dict | None = None,
    mode: str = "battle",
    arena: str = "arena-v262",
) -> object:
    base_me: dict = {
        "vehicle_name": "Ares 90 C",
        "health_ratio": 0.9,
        "alive": True,
        "reload_ratio": 0.5,
        "fires": 0,
    }
    if heat is not _MISSING:
        base_me["heat"] = heat
    base_me.update(me or {})
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena,
        me=base_me,
        events=(),
    )


def _heat(value: float, *, maximum: float = 100.0, overheated: object = _MISSING) -> dict:
    heat: dict = {"max": maximum, "value": value}
    if overheated is not _MISSING:
        heat["overheated"] = overheated
    return heat


def _arb(**kwargs: object):
    options: dict[str, object] = {
        "min_gap_s": 0.0,
        "logger": sdk_stub.RecordingLogger("neko_wot.tests.v262"),
    }
    options.update(kwargs)
    return arbiter_mod.Arbiter(**options)


def _lines(log) -> list[str]:
    return [record.split(": ", 1)[1] if ": " in record else record for record in log.records]


# ============================================================ A 档：到顶
def test_a_fires_on_the_overheated_edge():
    log = sdk_stub.RecordingLogger("neko_wot.tests.v262.a")
    arb = _arb(logger=log)
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None

    said = arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 0.5)

    assert said == A_TEXT, said
    assert any("speak mech_heat_overheated" in line for line in _lines(log)), _lines(log)


def test_a_speaks_only_once_while_it_stays_overheated():
    """连续 5 帧 ``overheated=true`` 只是同一个状态，不是五次过热。"""
    arb = _arb()
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None

    said = [arb.observe(_frame(2 + index, heat=_heat(100.0, overheated=True)), 0.5 * (index + 1)) for index in range(5)]

    assert said.count(A_TEXT) == 1, said
    assert [text for text in said if text is not None] == [A_TEXT], said


def test_a_falls_back_to_the_ratio_when_the_flag_is_missing():
    """``overheated`` 缺键时才回退数值判据：``value >= 0.99 × max``。"""
    arb = _arb()
    assert arb.observe(_frame(1, heat=_heat(90.0)), 0.0) is None      # 0.90 < 0.99 → 没到顶

    said = arb.observe(_frame(2, heat=_heat(100.0)), 1.0)            # 1.00 → 到顶

    assert said == A_TEXT, said


def test_a_is_not_capped_per_battle():
    """v2.67：每局不限句数 —— 第三次到顶照样说，只受 10 秒间隔约束。"""
    log = sdk_stub.RecordingLogger("neko_wot.tests.v262.cap")
    arb = _arb(logger=log)
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) == A_TEXT
    assert arb.observe(_frame(3, heat=_heat(50.0, overheated=False)), 2.0) is None
    assert arb.observe(_frame(4, heat=_heat(100.0, overheated=True)), 20.0) == A_TEXT
    assert arb.observe(_frame(5, heat=_heat(50.0, overheated=False)), 21.0) is None

    third = arb.observe(_frame(6, heat=_heat(100.0, overheated=True)), 40.0)

    assert third == A_TEXT, third
    assert not any("quota_used" in line for line in _lines(log)), _lines(log)


# ============================================================ C 档：凉回来
def test_c_fires_when_the_barrel_really_returns_to_zero():
    arb = _arb()
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) == A_TEXT
    assert arb.observe(_frame(3, heat=_heat(87.0, overheated=False)), 2.0) is None

    said = arb.observe(_frame(4, heat=_heat(0.0, overheated=False)), 20.0)

    assert said == C_TEXT, said


def test_c_never_fires_without_a_real_overheat():
    """全程没过热（只有 20 → 0 的回落）→ ⛔ 不许说"凉下来了"。"""
    arb = _arb()
    assert arb.observe(_frame(1, heat=_heat(20.0, overheated=False)), 0.0) is None

    assert arb.observe(_frame(2, heat=_heat(0.0, overheated=False)), 5.0) is None


def test_c_stays_silent_while_the_value_is_still_above_one():
    """``87 → 48`` 还不是"回到 0"那次跳变 —— C 档要等 ``value`` 真正落回 0。"""
    arb = _arb()
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) == A_TEXT

    assert arb.observe(_frame(3, heat=_heat(48.8, overheated=False)), 12.0) is None
    assert arb.observe(_frame(4, heat=_heat(0.0, overheated=False)), 19.0) == C_TEXT


# ============================================================ 两道闸
def test_a_and_c_share_the_ten_second_gap():
    """A → C 不足 10 秒只算同一次：丢弃 + 一行 ``reason=heat_gap(剩…)``。"""
    log = sdk_stub.RecordingLogger("neko_wot.tests.v262.gap")
    arb = _arb(logger=log)
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) == A_TEXT
    assert arb.observe(_frame(3, heat=_heat(87.0, overheated=False)), 2.0) is None

    too_soon = arb.observe(_frame(4, heat=_heat(0.0, overheated=False)), 5.0)

    assert too_soon is None, too_soon
    assert any(f"drop {C_ID} reason=heat_gap(剩6.0s)" in line for line in _lines(log)), _lines(log)


def test_two_overheats_closer_than_ten_seconds_are_dropped():
    log = sdk_stub.RecordingLogger("neko_wot.tests.v262.gap2")
    arb = _arb(logger=log)
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) == A_TEXT
    assert arb.observe(_frame(3, heat=_heat(50.0, overheated=False)), 2.0) is None

    second = arb.observe(_frame(4, heat=_heat(100.0, overheated=True)), 5.0)

    assert second is None, second
    assert any(f"drop {A_ID} reason=heat_gap(剩6.0s)" in line for line in _lines(log)), _lines(log)


def test_heat_state_resets_next_battle():
    """换局后计时 / 峰值归零、启动基线不出声（v2.67：不再有额度语义）。"""
    arb = _arb()
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) == A_TEXT
    assert arb.observe(_frame(3, heat=_heat(50.0, overheated=False)), 2.0) is None
    assert arb.observe(_frame(4, heat=_heat(100.0, overheated=True)), 20.0) == A_TEXT
    assert arb.observe(_frame(5, heat=_heat(50.0, overheated=False)), 21.0) is None
    assert arb.observe(_frame(6, heat=_heat(100.0, overheated=True)), 40.0) == A_TEXT

    # 新一局：间隔 / 峰值 / 发生过热标记 / 基线全部归零 —— 第一帧只建基线，第二次到顶照说
    assert arb.observe(_frame(7, heat=_heat(50.0, overheated=False), arena="arena-new"), 60.0) is None
    said = arb.observe(_frame(8, heat=_heat(100.0, overheated=True), arena="arena-new"), 61.0)

    assert said == A_TEXT, said


# ============================================================ 静默 / 基线
def test_no_heat_block_is_silent_everywhere():
    """``me`` 里没有 ``heat``（老 mod / 普通车）→ 全程一个字都不说。"""
    arb = _arb()

    said = [arb.observe(_frame(index + 1, heat=_MISSING), float(index)) for index in range(5)]

    assert said == [None] * 5, said


def test_broken_heat_blocks_are_silent_instead_of_guessing():
    """``max`` 不是正数 / ``value`` 读不到 → 整块当"没这机制"（⛔ 不许拿 0 顶替）。"""
    for heat in (
        {"max": 0.0, "value": 100.0, "overheated": True},
        {"max": -1.0, "value": 100.0},
        {"max": 100.0, "value": None, "overheated": True},
        {"max": 100.0, "value": "100", "overheated": True},
        {"max": 100.0, "value": True},
        {},
    ):
        arb = _arb()
        assert arb.observe(_frame(1, heat=heat), 0.0) is None, heat
        assert arb.observe(_frame(2, heat=heat), 1.0) is None, heat


def test_prime_does_not_speak_a_running_heat():
    """插件启动时就已经在过热里 → 只建基线，第一帧不许喊"炮管烫了"。

    ⚠️ v2.66 起 C 档改判据（用户 2026-11-22 20:1x）：**删掉"本局说过烫了才准说凉"**，
    只看**本轮峰值**（`peak >= 50% × max`）。所以本用例里启动接手的 100 度也算本轮峰值，
    `99 → 0` 这一刻 `凉下来了` **该说**（"又能开火了"不能因为 A 没出口就永远哑掉）。
    旧口径（v2.62~v2.65）在这一帧是不说的 —— 那是已被否掉的 A/C 配对语义。
    """
    arb = _arb()

    arb.prime(_frame(1, heat=_heat(100.0, overheated=True)))

    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) is None
    assert arb.observe(_frame(3, heat=_heat(99.0, overheated=False)), 2.0) is None
    # v2.66：峰值 100（启动接手的那一帧）>= 50% → C 档照说；这是产品变更后的正确行为
    assert arb.observe(_frame(4, heat=_heat(0.0, overheated=False)), 30.0) == C_TEXT


# ============================================================ v2.67 回归
def test_c_clears_its_peak_even_when_blocked():
    """C 被 10 秒间隔挡掉后：同一周期不再逐帧记 drop，间隔过后补说一次。"""
    import inspect

    log = sdk_stub.RecordingLogger("neko_wot.tests.v262.c_latch")
    arb = _arb(logger=log)
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) == A_TEXT

    # 0 度那一帧 C 判据成立，但被 A 的 10 秒间隔挡下（第 1 行 heat_gap）
    assert arb.observe(_frame(3, heat=_heat(0.0, overheated=False)), 2.0) is None
    # 之后 5 秒内仍持续 0 度（4Hz 形状）：判据不许再次成立，drop 也不许逐帧刷
    said = [
        arb.observe(_frame(4 + index, heat=_heat(0.0, overheated=False)), 2.1 + index * 0.25)
        for index in range(20)
    ]
    assert said == [None] * 20, said
    lines = _lines(log)
    gap_lines = [line for line in lines if "heat_gap" in line]
    assert len(gap_lines) <= 1, gap_lines
    assert not any("speak mech_heat_cooled" in line for line in lines), lines

    # 间隔（10 秒）过后补说一次，然后 pending 清除
    assert arb.observe(_frame(30, heat=_heat(0.0, overheated=False)), 12.5) == C_TEXT
    # 再说？峰值已清零且 pending 已清 → 不会重复
    assert arb.observe(_frame(31, heat=_heat(0.0, overheated=False)), 13.0) is None

    # 源码里也不能再出现"每帧都判一次"的旧写法（峰值清零必须在 emit 之外）
    source = inspect.getsource(arbiter_mod.Arbiter._heat_step)
    assert "self._heat_peak_value = 0.0" in source


def test_no_quota_drop_reason_anymore():
    """v2.67：过热取消每局 2 句额度 —— 常量、源码、行为里都不许再有 quota_used。"""
    import inspect

    assert not hasattr(arbiter_mod, "HEAT_MAX_LINES_PER_BATTLE")
    source = inspect.getsource(arbiter_mod.Arbiter._heat_emit)
    assert "HEAT_MAX_LINES_PER_BATTLE" not in source
    assert "quota_used" not in source

    log = sdk_stub.RecordingLogger("neko_wot.tests.v262.no_quota")
    arb = _arb(logger=log)
    # 连续 5 次到顶（每次间隔 >10 秒）都要说 → 不存在"到 2 句就静默"
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    said = []
    for index in range(5):
        said.append(arb.observe(_frame(2 + index * 2, heat=_heat(100.0, overheated=True)), 1.0 + index * 15.0))
        arb.observe(_frame(3 + index * 2, heat=_heat(50.0, overheated=False)), 2.0 + index * 15.0)
    assert said == [A_TEXT] * 5, said
    assert not any("quota_used" in line for line in _lines(log)), _lines(log)


def test_overheat_speaks_again_after_ten_seconds():
    """三次过热、每次间隔 >10 秒 → 三句都说出（唯一密度闸是 10 秒间隔）。"""
    arb = _arb()
    assert arb.observe(_frame(1, heat=_heat(88.0, overheated=False)), 0.0) is None
    assert arb.observe(_frame(2, heat=_heat(100.0, overheated=True)), 1.0) == A_TEXT
    assert arb.observe(_frame(3, heat=_heat(50.0, overheated=False)), 2.0) is None
    assert arb.observe(_frame(4, heat=_heat(100.0, overheated=True)), 20.0) == A_TEXT
    assert arb.observe(_frame(5, heat=_heat(50.0, overheated=False)), 21.0) is None
    assert arb.observe(_frame(6, heat=_heat(100.0, overheated=True)), 40.0) == A_TEXT


# ============================================================ 接线 / 话术表
def test_the_two_ids_are_wired_into_the_tables():
    assert arbiter_mod.EVENT_LEVELS[A_ID] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.EVENT_LEVELS[C_ID] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.PRIORITY[A_ID] == arbiter_mod.PRIORITY[C_ID] == 12
    assert {A_ID, C_ID} <= set(arbiter_mod.DERIVED_EVENT_IDS)
    assert {A_ID, C_ID} <= arbiter_mod.DEFERRABLE
    assert arbiter_mod.DERIVED_COOLDOWN_S[A_ID] == arbiter_mod.DERIVED_COOLDOWN_S[C_ID] == 0.0
    # ⛔ 派生 id 不许进 TYPE_COOLDOWN_S（那张表是"mod 真发的事件"清单）
    assert A_ID not in arbiter_mod.TYPE_COOLDOWN_S
    assert C_ID not in arbiter_mod.TYPE_COOLDOWN_S


def test_the_two_lines_are_state_statements_not_deadline_orders():
    """⛔ 链路约 15 秒：话术不许出现"立刻/马上/快停"这类时限指令（说出来时早过了）。"""
    for event_id in (A_ID, C_ID):
        lines = phrases_mod.PHRASE_BOOK.lines(event_id, "default")
        assert lines, event_id
        for line in lines:
            for banned in ("立刻", "马上", "快点", "快停", "现在就"):
                assert banned not in line, (event_id, line, banned)
            assert not arbiter_mod.preach_is_forbidden(line), (event_id, line)


def test_no_warning_tier_is_shipped():
    """⛔ 用户已否：不许有 80%/90% 临界预警档（说出来也没用）。"""
    heat_ids = {event_id for event_id in phrases_mod.DEFAULT_PHRASES if "heat" in event_id}
    assert heat_ids == {A_ID, C_ID}, heat_ids
