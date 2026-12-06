"""v2.68：击杀提 critical + 免窗、mech_boost 拆 same_state、三态 siege 话术、burst 参数表。

覆盖任务书 ① ② ③ ⑫ ⑬（⑧ 的三种 siege_kind 也在这里先落，v2.69 再补边界）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader
clip_params = _pkg.clip_params

KILLED = "you_killed"
MODE = "mode_switched"


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, template: str, *args: object) -> None:
        self.lines.append(template % args if args else template)

    def warning(self, template: str, *args: object) -> None:
        self.lines.append("WARN " + (template % args if args else template))


def _event(seq: int, event_id: str, payload: dict | None = None, ts: float = 1000.0) -> dict:
    return {"seq": seq, "id": event_id, "ts": ts, "payload": payload or {}}


def _frame(
    events: tuple[dict, ...] = (),
    *,
    seq: int = 1,
    arena: str = "arena-1",
    mode: str = "battle",
    me: dict | None = None,
) -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena,
        me={"vehicle_name": "WZ-219", "health_ratio": 0.8, "alive": True}
        if me is None
        else me,
        events=tuple(events),
    )


def _arb(log: _Log, **kwargs: object):
    options: dict[str, object] = {
        "min_gap_s": 0.0,
        "logger": log,
        "type_cooldown_s": {**arbiter_mod.TYPE_COOLDOWN_S, MODE: 0.0},
        "mech_switch_enabled": True,
    }
    options.update(kwargs)
    return arbiter_mod.Arbiter(**options)


def _fill_window(arb, now: float = 0.0) -> None:
    # 第一帧 observe 会按 arena 调 ``_reset``；先对齐，避免把填好的窗清掉。
    arb._arena = "arena-1"
    for _ in range(3):
        arb._budget_record(now)


# ============================================================ ② 击杀：critical + 免窗
def test_kill_is_critical_priority_34_and_window_exempt():
    assert arbiter_mod.EVENT_LEVELS[KILLED] == arbiter_mod.LEVEL_CRITICAL
    assert arbiter_mod.PRIORITY[KILLED] == 34
    assert arbiter_mod.PRIORITY["hp_critical"] == 33
    assert arbiter_mod.PRIORITY["on_fire"] == 40
    assert arbiter_mod.PRIORITY["you_died"] == 50
    assert arbiter_mod.BURST_WINDOW_EXEMPT == frozenset({KILLED})


def test_kill_still_speaks_when_the_thirty_second_window_is_full():
    log = _Log()
    arb = _arb(log, speech_burst_max=3)
    _fill_window(arb)

    text = arb.observe(_frame([_event(1, KILLED)], seq=1), 1.0)

    assert text is not None and "击毁" in text, text
    assert not any(f"drop {KILLED} reason=speech_burst" in line for line in log.lines), log.lines
    # 免窗不等于免账：这一句照样计入单局总量 / 窗内计数。
    assert arb._budget_used == 4


def test_kill_beats_hp_critical_on_the_same_frame():
    log = _Log()
    arb = _arb(log, speech_burst_max=0)

    text = arb.observe(
        _frame([_event(1, "hp_critical"), _event(2, KILLED)], seq=1),
        1.0,
    )

    assert text is not None and "击毁" in text, text
    assert arb.last_cue.event_id == KILLED
    assert any("same_tier_lost_to_you_killed" in line for line in log.lines), log.lines


def test_only_kill_is_window_exempt_other_events_still_get_dropped():
    log = _Log()
    arb = _arb(log, speech_burst_max=3)
    _fill_window(arb)

    assert arb._announce("you_hit", 1.0, "挨了一下。") is None
    assert arb._announce("team_numbers", 1.1, "人数差报点。") is None
    drops = [line for line in log.lines if "reason=speech_burst" in line]
    assert len(drops) == 2, drops


def test_kill_window_exemption_does_not_bypass_the_battle_budget():
    log = _Log()
    arb = _arb(log, speech_burst_max=0, speech_budget_per_battle=1)
    arb._arena = "arena-1"
    arb._budget_record(0.0)

    assert arb.observe(_frame([_event(1, KILLED)], seq=1), 1.0) is None
    assert any(
        f"drop {KILLED} reason=speech_budget(used=1/1)" in line for line in log.lines
    ), log.lines


def test_whole_burst_exempt_window_regression_is_unchanged():
    log = _Log()
    arb = _arb(log, speech_burst_max=3)
    _fill_window(arb)

    text = arb._announce("you_shot", 1.0, "二发一穿，500。", exempt_window=True)

    assert text == "二发一穿，500。", text
    assert not any("reason=speech_burst" in line for line in log.lines), log.lines


# ============================================================ ① mech_boost 不吃 same_state
def test_six_rocket_presses_are_six_independent_events():
    log = _Log()
    arb = _arb(log, speech_burst_max=0)
    texts = []
    for index, uses in enumerate(range(6, 0, -1)):
        text = arb.observe(
            _frame(
                [
                    _event(
                        index + 1,
                        "mech_boost",
                        {"mech": "rocket", "state": "on", "uses_left": uses},
                    )
                ],
                seq=index + 1,
            ),
            float(index) * 2.0,
        )
        if text is not None:
            texts.append(text)

    assert texts == [f"火箭助推开了，还剩 {uses} 次。" for uses in range(6, 0, -1)], texts
    assert not any("same_state" in line for line in log.lines), log.lines


def test_mech_boost_jitter_is_still_the_density_gate():
    log = _Log()
    arb = _arb(log, speech_burst_max=0)
    assert arb.observe(
        _frame([_event(1, "mech_boost", {"mech": "rocket", "state": "on", "uses_left": 3})]),
        0.0,
    )
    assert (
        arb.observe(
            _frame(
                [_event(2, "mech_boost", {"mech": "rocket", "state": "on", "uses_left": 2})],
                seq=2,
            ),
            1.0,
        )
        is None
    )
    assert any("reason=jitter(剩0.5s)" in line for line in log.lines), log.lines


# ============================================================ ③/⑧ siege_kind 三态话术
def _mode_payload(**kwargs: object) -> dict:
    payload = {"mech": "siege"}
    payload.update(kwargs)
    return payload


def test_siege_kind_turbine_uses_turbine_words():
    log = _Log()
    arb = _arb(log)
    text = arb.observe(
        _frame(
            [
                _event(
                    1,
                    MODE,
                    _mode_payload(
                        activated=True,
                        from_state=0,
                        to_state=2,
                        siege_kind="turbine",
                    ),
                )
            ],
            seq=1,
        ),
        1.0,
    )
    assert text == "涡轮模式展开。", text


def test_siege_kind_pillbox_uses_pillbox_words_and_to_state_wins():
    log = _Log()
    arb = _arb(log)
    enter = arb.observe(
        _frame(
            [
                _event(
                    1,
                    MODE,
                    _mode_payload(
                        activated=True,
                        from_state=2,
                        to_state=4,
                        siege_kind="pillbox",
                    ),
                )
            ],
            seq=1,
        ),
        1.0,
    )
    # activated=True，但这是 4→2 = 退出碉堡；to_state 必须压过布尔。
    leave = arb.observe(
        _frame(
            [
                _event(
                    2,
                    MODE,
                    _mode_payload(
                        activated=True,
                        from_state=4,
                        to_state=2,
                        siege_kind="pillbox",
                    ),
                )
            ],
            seq=2,
        ),
        25.0,
    )
    assert enter == "碉堡模式展开。", enter
    assert leave == "碉堡模式收起。", leave


def test_siege_kind_siege_and_missing_fields_fall_back_to_siege_words():
    log = _Log()
    arb = _arb(log)
    siege = arb.observe(
        _frame(
            [
                _event(
                    1,
                    MODE,
                    _mode_payload(
                        activated=True,
                        from_state=0,
                        to_state=2,
                        siege_kind="siege",
                    ),
                )
            ],
            seq=1,
        ),
        1.0,
    )
    old_mod = arb.observe(
        _frame([_event(2, MODE, {"mech": "siege", "activated": False})], seq=2),
        25.0,
    )
    assert siege == "攻城模式展开。", siege
    assert old_mod == "攻城模式收起。", old_mod


def test_pillbox_without_to_state_still_uses_activated_fallback():
    log = _Log()
    arb = _arb(log)
    text = arb.observe(
        _frame(
            [
                _event(
                    1,
                    MODE,
                    _mode_payload(activated=True, siege_kind="pillbox"),
                )
            ],
            seq=1,
        ),
        1.0,
    )
    assert text == "碉堡模式展开。", text


# ============================================================ ⑬ 参数表：burst / 新车 aim
def test_vehicle_table_contains_burst_vehicles_and_new_single_shot_aim():
    table = clip_params.load_vehicle_clip_table()

    durendal = table.lookup("france:F141_Durendal")
    mbt_b = table.lookup("usa:A150_MBT_B")
    j53 = table.lookup("japan:J53_Ho_Ri_Shugo")
    ptz = table.lookup("china:Ch70_PTZ_78")

    assert durendal is not None and mbt_b is not None, "burst 车必须进表"
    assert durendal.burst_count == 2 and durendal.burst_interval_s == 0.5
    assert durendal.clip_capacity == 4 and durendal.short_reload_s == 4.0
    assert mbt_b.burst_count == 2 and mbt_b.burst_interval_s == 0.5
    assert mbt_b.clip_capacity == 6 and mbt_b.short_reload_s == 3.501
    assert j53 is not None and j53.aim_time_s == 2.4, j53
    assert j53.clip_capacity == 1
    assert ptz is not None and ptz.aim_time_s == 2.4, ptz


def test_burst_alias_and_old_entries_stay_compatible():
    plain = clip_params.VehicleClipParams("x", 1.0, 1)
    burst = clip_params.VehicleClipParams("y", 4.0, 4, False, "data", 2.9, 2, 0.5)
    assert plain.burst == 1 and plain.is_burst is False
    assert burst.burst == 2 and burst.is_burst is True
    assert phrases_mod.PHRASE_BOOK.lines("you_shot", "clip_hit_pen") == (
        "{fired}发{hit}中{pen}穿，{total}。",
    )
