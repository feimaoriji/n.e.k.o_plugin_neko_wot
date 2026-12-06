"""v2.69：同 tick 死亡豁免、burst 整梭不按 deadline 收口、pen>=1 中性句、
siege/fuze 话术、副武器 you_shot 降级。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

SHOT = arbiter_mod.YOU_SHOT_EVENT_ID
MODE = "mode_switched"


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, template: str, *args: object) -> None:
        self.lines.append(template % args if args else template)

    def warning(self, template: str, *args: object) -> None:
        self.lines.append("WARN " + (template % args if args else template))


def _event(seq: int, event_id: str, payload: dict | None = None, ts: float | None = None) -> dict:
    event = {"seq": seq, "id": event_id, "ts": 1000.0 if ts is None else ts, "payload": payload or {}}
    return event


def _frame(
    events: tuple[dict, ...] = (),
    *,
    seq: int = 1,
    arena: str = "arena-v269",
    me: dict | None = None,
    mode: str = "battle",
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
    options: dict[str, object] = {"min_gap_s": 0.0, "logger": log, "type_cooldown_s": {}}
    options.update(kwargs)
    return arbiter_mod.Arbiter(**options)


# ============================================================ ④ 同 tick 死亡豁免
def _death_exchange(log: _Log, shot_ts: float):
    arb = _arb(log, vehicle_clip_params={"test:Two": {"clip_capacity": 2, "short_reload_s": 2.0}})
    events = (
        _event(1, "you_fired", {"fire_idx": 1, "gun": 0}, ts=shot_ts),
        _event(2, SHOT, {"victim_id": 7, "dmg": 437, "gun": 0}, ts=shot_ts),
        _event(3, "you_died", {"deaths": 1}, ts=1000.0),
    )
    text = arb.observe(
        _frame(
            events,
            me={"vehicle": "test:Two", "vehicle_name": "WZ-219", "health_ratio": 0.0, "alive": False},
        ),
        2.0,
    )
    return arb, text


def test_same_tick_death_still_flushes_the_shot_but_death_wins_the_frame():
    log = _Log()
    arb, text = _death_exchange(log, 1000.0)

    assert text is not None and "被击毁" in text, text
    assert not any("drop you_shot reason=own_state_gate" in line for line in log.lines), log.lines
    assert any("level_lost_to_critical" in line for line in log.lines), log.lines


def test_shot_before_death_by_a_hair_is_still_allowed():
    log = _Log()
    arb, _ = _death_exchange(log, 999.9)

    assert not any("drop you_shot reason=own_state_gate" in line for line in log.lines), log.lines


def test_shot_strictly_after_death_is_still_dropped():
    log = _Log()
    arb, _ = _death_exchange(log, 1000.1)

    assert any("drop you_shot reason=own_state_gate n=1" in line for line in log.lines), log.lines
    assert not any("level_lost_to_critical" in line for line in log.lines), log.lines


# ============================================================ ⑤/⑦ burst 整梭
def _burst_car(log: _Log, **kwargs: object):
    options = {
        "vehicle_clip_params": {
            "test:Burst6": {
                "clip_capacity": 6,
                "short_reload_s": 3.5,
                "burst_count": 2,
                "burst_interval_s": 0.5,
            }
        }
    }
    options.update(kwargs)
    return _arb(log, **options)


def _me(vehicle: str = "test:Burst6") -> dict:
    return {"vehicle": vehicle, "vehicle_name": "MBT-B", "health_ratio": 0.8, "alive": True}


def test_six_round_burst_across_three_triggers_is_one_line_with_fired_six():
    log = _Log()
    arb = _burst_car(log)
    said = []
    seq = 0
    for base in (0.0, 4.5, 9.0):
        for offset in (0.0, 0.2):
            seq += 1
            fired = _event(seq, "you_fired", {"fire_idx": seq, "gun": 0})
            said.append(arb.observe(_frame((fired,), seq=seq, me=_me()), base + offset))
            seq += 1
            shot = _event(seq, SHOT, {"victim_id": 9, "dmg": 100 + offset, "gun": 0})
            said.append(arb.observe(_frame((shot,), seq=seq, me=_me()), base + offset + 0.05))

    assert all(text is None for text in said), said
    close_lines = [line for line in log.lines if line.startswith("fire seq close")]
    assert close_lines == [], close_lines
    final = arb.observe(_frame((), seq=99, me=_me()), 25.0)

    assert final is not None, "整梭必须出口"
    close_lines = [line for line in log.lines if line.startswith("fire seq close")]
    assert len(close_lines) == 1, close_lines
    assert "fired=6" in close_lines[0] and "reason=soft_cap" in close_lines[0], close_lines[0]
    assert len([line for line in log.lines if line.startswith("speak you_shot")]) == 1, log.lines


def test_ordinary_clip_still_closes_on_deadline():
    """burst=1 的弹夹车继续按短装填 deadline 收口（防回归改坏别人）。"""
    log = _Log()
    arb = _arb(
        log,
        vehicle_clip_params={
            "test:Normal4": {"clip_capacity": 4, "short_reload_s": 1.5, "aim_time_s": 2.1}
        },
    )
    me = {"vehicle": "test:Normal4", "vehicle_name": "T50", "health_ratio": 0.8, "alive": True}
    assert arb.observe(_frame((_event(1, "you_fired", {"fire_idx": 1, "gun": 0}),), seq=1, me=me), 0.0) is None
    assert arb.observe(_frame((_event(2, SHOT, {"victim_id": 3, "dmg": 400, "gun": 0}),), seq=2, me=me), 0.05) is None
    # deadline = short(1.5) + margin(1.5) = 3.0s；3.1s 必须收口，不能等到 cap。
    arb.observe(_frame((), seq=3, me=me), 3.1)

    close_lines = [line for line in log.lines if line.startswith("fire seq close")]
    assert len(close_lines) == 1, close_lines
    assert "reason=deadline" in close_lines[0], close_lines[0]


# ============================================================ ⑥ pen>=1 中性句
def test_pen_one_never_uses_all_ricochet_words():
    log = _Log()
    arb = _arb(log)
    text = arb._render_fire_burst(
        {"fired": 4, "hit": 3, "pen": 1, "total": 463, "fire_burst": True}
    )
    assert text == "四发三中一穿，463。", text


def test_pen_zero_all_ricochet_is_still_a_separate_state():
    log = _Log()
    arb = _arb(log)
    text = arb._render_fire_burst({"fired": 5, "hit": 5, "pen": 0, "total": 0, "fire_burst": True})
    assert text == "五发五中零穿，全跳开了……", text


# ============================================================ ⑩ 可调引信 / ⑨ 开场
def test_fuze_only_says_a_state_statement():
    log = _Log()
    arb = _arb(log, mech_switch_enabled=True, type_cooldown_s={MODE: 0.0})
    on = arb.observe(
        _frame((_event(1, MODE, {"mech": "shellCalibration", "activated": True}),), seq=1),
        1.0,
    )
    off = arb.observe(
        _frame((_event(2, MODE, {"mech": "shellCalibration", "activated": False}),), seq=2),
        25.0,
    )
    # mod 只带状态机原值 state=2（没有 activated/to_state）时也要认。
    state_on = arb.observe(
        _frame((_event(3, MODE, {"mech": "shellCalibration", "state": 2}),), seq=3),
        50.0,
    )
    assert on == "引信校准好了，下一发吃加成。", on
    assert off == "引信未校准。", off
    assert state_on == "引信校准好了，下一发吃加成。", state_on
    for line in phrases_mod.PHRASE_BOOK.lines(MODE, "fuze_on") + phrases_mod.PHRASE_BOOK.lines(MODE, "fuze_off"):
        assert "秒" not in line and "还剩" not in line and "快" not in line, line


def test_nitro_charge_opening_no_longer_says_turbine():
    assert phrases_mod.DEFAULT_PHRASES["battle_start"]["mech_nitro_charge"] == (
        "带助推，能自己回充。",
    )


# ============================================================ ⑪ 副武器 you_shot
def _prime_main_gun(arb, log: _Log) -> None:
    me = {"vehicle": "japan:J53_Ho_Ri_Shugo", "vehicle_name": "五式4型", "health_ratio": 0.8, "alive": True}
    assert arb.observe(_frame((_event(1, "you_fired", {"fire_idx": 1, "gun": 0}),), seq=1, me=me), 0.0) is None
    arb.observe(_frame((), seq=2, me=me), 2.0)
    assert any(line.startswith("fire seq close") for line in log.lines), log.lines


def test_secondary_gun_hit_is_spoken_instead_of_no_fire_seq():
    log = _Log()
    arb = _arb(log)
    _prime_main_gun(arb, log)
    text = arb.observe(
        _frame(
            (_event(3, SHOT, {"victim_id": 11, "dmg": 97, "gun": 1}),),
            seq=3,
            me={"vehicle": "japan:J53_Ho_Ri_Shugo", "vehicle_name": "五式4型", "health_ratio": 0.8, "alive": True},
        ),
        3.0,
    )
    assert text == "副炮打中 97。", text
    assert not any("no_fire_seq" in line for line in log.lines), log.lines


def test_main_gun_no_fire_seq_stays_silent():
    log = _Log()
    arb = _arb(log)
    _prime_main_gun(arb, log)
    text = arb.observe(
        _frame(
            (_event(3, SHOT, {"victim_id": 11, "dmg": 97, "gun": 0}),),
            seq=3,
            me={"vehicle": "japan:J53_Ho_Ri_Shugo", "vehicle_name": "五式4型", "health_ratio": 0.8, "alive": True},
        ),
        3.0,
    )
    assert text is None, text
    assert any("drop you_shot reason=no_fire_seq" in line for line in log.lines), log.lines
