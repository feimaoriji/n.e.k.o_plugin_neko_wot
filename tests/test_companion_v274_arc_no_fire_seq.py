"""v2.74：火炮命中兜底（``you_shot.payload.arc == true`` 时 ``no_fire_seq`` 回落单发）。

任务书 J-插件（2026-11-28 17:5x 开发派单）。背景（真机 T92 HMC 17:15–17:22）：
火炮弹道飞行时间远超射击序列窗口（short 2.5s / cap 10s），命中回来时序列已关 →
``drop you_shot reason=no_fire_seq`` ×7，**整局命中一句都没播**。

规则（用户拍板：只对火炮放开，弹夹车零影响）：

| 闸 | 用例 |
|---|---|
| ① ``arc=true`` + 无 fire seq + ``dmg>0`` → **播**单发 | ``test_arc_hit_without_fire_sequence_is_spoken_as_single_shot`` |
| ② ``arc=false`` + 无 fire seq → **仍丢**（回归） | ``test_arc_false_without_fire_sequence_is_still_dropped`` |
| ③ 弹夹车两发合并成一句的行为**不变** | ``test_clip_car_two_hits_still_merge_into_one_line`` |
| ④ ``arc=true`` 20 秒内第二发 → 被冷却挡 | ``test_arc_second_hit_within_twenty_seconds_is_blocked`` |
| ⑤ ``arc`` 字段缺失 → 当 false 处理 | ``test_missing_arc_field_is_treated_as_false`` |
| ⑥ 比例门槛照旧（``0.3 × alpha``） | ``test_arc_hit_still_obeys_the_alpha_ratio_gate`` |
| ⑦ 一炮多目标溅射 → 同帧只一句、后续被 20 秒冷却合并 | ``test_splash_hits_never_become_a_machine_gun`` |
| ⑧ ``arc`` 只认字面 ``True``（脏值 / 缺键 → false） | ``test_arc_reader_only_accepts_literal_true`` |
| ⑨ 未击穿回落单发档「没打穿他。」 | ``test_arc_hit_without_pen_uses_the_single_hit_line`` |

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

SHOT = arbiter_mod.YOU_SHOT_EVENT_ID
ARTY = "test:Arty274"
CLIP = "test:Clip274"
ARENA = "arena-v274"
TABLE = {
    # 火炮弹夹：容量 1、短装填 2.5s（真机 T92 HMC 一类）。
    ARTY: {"clip_capacity": 1, "short_reload_s": 2.5},
    # 弹夹车：容量 2、短装填 1.0s（用例 ③ 的对照）。
    CLIP: {"clip_capacity": 2, "short_reload_s": 1.0},
}


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, template: str, *args: object) -> None:
        self.lines.append(template % args if args else template)

    def warning(self, template: str, *args: object) -> None:
        self.lines.append("WARN " + (template % args if args else template))


def _event(seq: int, event_id: str, payload: dict | None = None, ts: float | None = None) -> dict:
    return {
        "seq": seq,
        "id": event_id,
        "ts": 1000.0 if ts is None else ts,
        "payload": payload or {},
    }


def _frame(events: tuple[dict, ...] = (), *, seq: int = 1, me: dict | None = None) -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=ARENA,
        me={"vehicle": ARTY, "vehicle_name": "T92 HMC", "health_ratio": 0.8, "alive": True}
        if me is None
        else me,
        events=tuple(events),
    )


def _me(vehicle: str = ARTY) -> dict:
    return {"vehicle": vehicle, "vehicle_name": "T92 HMC", "health_ratio": 0.8, "alive": True}


def _arb(log: _Log, **kwargs: object):
    """真实冷却表（``type_cooldown_s={}`` → 派生层补上 ``you_shot`` 的 20 秒）。"""
    options: dict[str, object] = {
        "min_gap_s": 0.0,
        "logger": log,
        "type_cooldown_s": {},
        "vehicle_clip_params": TABLE,
    }
    options.update(kwargs)
    return arbiter_mod.Arbiter(**options)


def _close_sequence(arb, log: _Log, *, vehicle: str = ARTY) -> None:
    """先开一梭再让它在时间上收口：``_fire_seen=True`` 且 ``_fire_seq is None``。

    这正是火炮真机的状态 —— 命中回来时射击序列已经关掉了。
    """
    assert arb.observe(_frame((_event(1, "you_fired", {"fire_idx": 1, "gun": 0}),), seq=1, me=_me(vehicle)), 0.0) is None
    arb.observe(_frame((), seq=2, me=_me(vehicle)), 20.0)
    assert any(line.startswith("fire seq close") for line in log.lines), log.lines


def _hit(seq: int, *, victim: int = 11, dmg: int = 97, vehicle: str = ARTY, **extra: object) -> dict:
    return _event(seq, SHOT, {"victim_id": victim, "dmg": dmg, "gun": 0, **extra})


def _speak_lines(log: _Log) -> list[str]:
    return [line for line in log.lines if line.startswith("speak you_shot")]


# ============================================================ ① arc=true → 播单发
def test_arc_hit_without_fire_sequence_is_spoken_as_single_shot():
    log = _Log()
    arb = _arb(log)
    _close_sequence(arb, log)

    text = arb.observe(_frame((_hit(3, dmg=97, arc=True),), seq=3, me=_me()), 21.0)

    assert text == "打了 97。", text
    assert not any("no_fire_seq" in line for line in log.lines), log.lines
    # 判据落点可诊断：命中被当成单发出口，而不是"神秘地少了一条"。
    assert any("arc hit victim=11 dmg=97" in line for line in log.lines), log.lines
    assert len(_speak_lines(log)) == 1, log.lines


# ============================================================ ② arc=false → 仍丢
def test_arc_false_without_fire_sequence_is_still_dropped():
    log = _Log()
    arb = _arb(log)
    _close_sequence(arb, log)

    text = arb.observe(_frame((_hit(3, dmg=97, arc=False),), seq=3, me=_me()), 21.0)

    assert text is None, text
    assert any("drop you_shot reason=no_fire_seq" in line for line in log.lines), log.lines
    assert not any("arc hit" in line for line in log.lines), log.lines


# ============================================================ ③ 弹夹车行为不变
def test_clip_car_two_hits_still_merge_into_one_line():
    """弹夹车两发（都打穿）→ 仍然**一句**「二穿二，830。」，与 v2.36 起一致。"""
    log = _Log()
    arb = _arb(log)
    me = _me(CLIP)

    assert arb.observe(_frame((_event(1, "you_fired", {"fire_idx": 1, "gun": 0}),), seq=1, me=me), 0.0) is None
    assert arb.observe(_frame((_hit(2, victim=7, dmg=400, vehicle=CLIP),), seq=2, me=me), 0.1) is None
    assert arb.observe(_frame((_event(3, "you_fired", {"fire_idx": 2, "gun": 0}),), seq=3, me=me), 1.1) is None
    assert arb.observe(_frame((_hit(4, victim=7, dmg=430, vehicle=CLIP),), seq=4, me=me), 1.2) is None

    text = arb.observe(_frame((), seq=5, me=me), 20.0)

    assert text == "二穿二，830。", text
    assert len(_speak_lines(log)) == 1, log.lines
    assert not any("no_fire_seq" in line for line in log.lines), log.lines


# ============================================================ ④ 20 秒冷却照旧
def test_arc_second_hit_within_twenty_seconds_is_blocked():
    log = _Log()
    arb = _arb(log)
    _close_sequence(arb, log)

    first = arb.observe(_frame((_hit(3, dmg=97, arc=True),), seq=3, me=_me()), 21.0)
    second = arb.observe(_frame((_hit(4, victim=12, dmg=120, arc=True),), seq=4, me=_me()), 22.0)

    assert first == "打了 97。", first
    assert second is None, second
    assert any("drop you_shot reason=type_cooldown" in line for line in log.lines), log.lines
    assert len(_speak_lines(log)) == 1, log.lines

    # 20 秒过了照旧能说 —— 冷却不是永久静音。
    third = arb.observe(_frame((_hit(5, victim=13, dmg=150, arc=True),), seq=5, me=_me()), 41.5)
    assert third == "打了 150。", third
    assert len(_speak_lines(log)) == 2, log.lines


# ============================================================ ⑤ arc 缺键 → false
def test_missing_arc_field_is_treated_as_false():
    log = _Log()
    arb = _arb(log)
    _close_sequence(arb, log)

    text = arb.observe(_frame((_hit(3, dmg=97),), seq=3, me=_me()), 21.0)

    assert text is None, text
    assert any("drop you_shot reason=no_fire_seq" in line for line in log.lines), log.lines


# ============================================================ ⑥ 比例门槛照旧
def test_arc_hit_still_obeys_the_alpha_ratio_gate():
    log = _Log()
    arb = _arb(log)
    _close_sequence(arb, log)

    tiny = arb.observe(
        _frame((_hit(3, dmg=2, arc=True, alpha=550),), seq=3, me=_me()),
        21.0,
    )
    ok = arb.observe(
        _frame((_hit(4, victim=12, dmg=200, arc=True, alpha=550),), seq=4, me=_me()),
        22.0,
    )

    assert tiny is None, tiny
    assert any("drop you_shot reason=alpha_ratio(0.3*550=165)" in line for line in log.lines), log.lines
    assert ok == "打了 200。", ok


# ============================================================ ⑦ 溅射不连珠炮
def test_splash_hits_never_become_a_machine_gun():
    log = _Log()
    arb = _arb(log)
    _close_sequence(arb, log)

    text = arb.observe(
        _frame(
            (
                _hit(3, victim=11, dmg=97, arc=True),
                _hit(4, victim=12, dmg=88, arc=True),
            ),
            seq=3,
            me=_me(),
        ),
        21.0,
    )
    later = arb.observe(_frame((_hit(5, victim=13, dmg=60, arc=True),), seq=4, me=_me()), 22.0)

    assert text == "打了 97。", text
    assert later is None, later
    assert len(_speak_lines(log)) == 1, log.lines
    assert any("drop you_shot reason=type_cooldown" in line for line in log.lines), log.lines


# ============================================================ ⑧ 只认字面 True
def test_arc_reader_only_accepts_literal_true():
    assert arbiter_mod._you_shot_arc({"arc": True}) is True
    for dirty in (False, None, 1, 0, "true", "yes", [], {}, 1.0):
        assert arbiter_mod._you_shot_arc({"arc": dirty}) is False, dirty
    assert arbiter_mod._you_shot_arc({}) is False
    assert arbiter_mod._you_shot_arc(None) is False


# ============================================================ ⑨ 未击穿走单发档
def test_arc_hit_without_pen_uses_the_single_hit_line():
    log = _Log()
    arb = _arb(log)
    _close_sequence(arb, log)

    text = arb.observe(_frame((_hit(3, dmg=0, arc=True),), seq=3, me=_me()), 21.0)

    assert text == "没打穿他。", text
    assert not any("no_fire_seq" in line for line in log.lines), log.lines
