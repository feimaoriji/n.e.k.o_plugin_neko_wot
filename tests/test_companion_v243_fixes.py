"""v2.43：空梭劈梭修复 / 三层计数口径 / 单发未穿留痕 / CLIP_AIM_K 1.0。

四单各一组回归（每条都能反向对照打红）：

| 任务 | 用例 |
|---|---|
| 1 空梭最后一发不被劈成新梭 | ``test_empty_snapshot_before_last_fired_does_not_split`` |
| 1 真打光仍立刻收口 | ``test_empty_all_accounted_still_fast_when_full_clip`` |
| 1 反向对照：没有"真打光"约束就会劈 | ``test_reverse_control_without_the_capacity_guard_it_splits`` |
| 2 发 / 中 / 穿三层不混 | ``test_two_fired_one_hit_zero_pen_says_two_fired_one_hit`` / ``test_pen_only_wording_says_how_many_fired`` / ``test_three_layer_wording_is_unambiguous`` |
| 2 冻结文本逐字节不变 | ``test_frozen_phrases_are_byte_identical`` |
| 3 单发未穿静默但留痕 | ``test_single_hit_no_pen_is_silent_but_logs_a_drop`` |
| 3 单发打飞同样留痕 | ``test_single_miss_is_silent_but_logs_a_drop`` |
| 4 K=1.0 + 参数锚点 | ``test_clip_aim_k_is_one`` / ``test_vz64_window_is_three_point_one`` / ``test_tvp_t50_window_still_three`` |

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

ARENA = "arena-v243"
FAST4 = "test:Fast4_243"     # short=0.02 / cap=4（空梭闸的形状）
VZ64 = "test:Vz64_243"       # short=0.02 / cap=160 / aim=2.5（Vz.64 B）
T50 = "test:T50_243"         # short=1.5 / cap=4 / aim=2.1（TVP T50 形状）
SOLO1 = "test:Solo1_253"     # short=2.0 / cap=1（单管车：单发未穿恢复播报，v2.53）
TABLE = {
    FAST4: {"short_reload_s": 0.02, "clip_capacity": 4, "drum": False},
    VZ64: {"short_reload_s": 0.02, "clip_capacity": 160, "drum": False, "aim_time_s": 2.5},
    T50: {"short_reload_s": 1.5, "clip_capacity": 4, "drum": False, "aim_time_s": 2.1},
}


def _frame(seq, events, *, vehicle, gun=None):
    me = {"vehicle": vehicle, "health_ratio": 0.9, "alive": True}
    if gun is not None:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=ARENA,
        me=me,
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


def _gun(clip_now, *, clip_size=4, clip_eta=None, autoreloader=False):
    gun = {
        "shell_type": "AP",
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "reloading": False,
    }
    if clip_now is not None:
        gun["clip_now"] = clip_now
    if clip_eta is not None:
        gun["clip_eta"] = clip_eta
    return gun


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判数据端重启）。"""

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v243")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        # v2.73：本文件验的是容量守卫的反向对照（一梭/两梭），`you_shot` 的 20 秒
        # 密度闸另有 tests/test_companion_v273_you_shot_throttle.py；这里只把这一条冷却归零。
        kwargs.setdefault(
            "type_cooldown_s",
            {**arbiter_mod.TYPE_COOLDOWN_S, arbiter_mod.YOU_SHOT_EVENT_ID: 0.0},
        )
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.said: list[str | None] = []

    def _event(self, event_id, payload):
        self.event_seq += 1
        return {"seq": self.event_seq, "id": event_id, "ts": 1000.0, "payload": payload}

    def fired(self):
        self.fire_idx += 1
        return self._event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg):
        return self._event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, gun=None, vehicle=None):
        self.frame_seq += 1
        text = self.arb.observe(
            _frame(self.frame_seq, events, vehicle=vehicle or self.vehicle, gun=gun), now
        )
        self.said.append(text)
        return text

    def lines(self) -> list[str]:
        return [rec.split(": ", 1)[1] if ": " in rec else rec for rec in self.log.records]

    def closes(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq close")]

    def drops(self, reason: str) -> list[str]:
        return [
            line for line in self.lines()
            if line.startswith("drop you_shot ") and ("reason=%s" % reason) in line
        ]


# ================================================= 任务 1：快照先到，不许劈梭
def test_empty_snapshot_before_last_fired_does_not_split():
    """TVP T50 实测形状：clip 归零快照先到（fired=3 / 3 发全落账），第 4 发 0.4s 后到。

    旧逻辑会当场收口（3 发全落账）→ 第 4 发被劈成新梭；v2.43 要求 fired(3) < cap(4)
    时老老实实等 1.0s 宽限，第 4 发继续留在同一梭。
    """
    d = _Drive(FAST4)
    assert d.step(0.00, gun=_gun(4)) is None                     # 基线
    for moment in (0.05, 0.15, 0.25):
        assert d.step(moment, [d.fired()], gun=_gun(4)) is None
    for moment in (0.10, 0.20, 0.30):
        assert d.step(moment, [d.shot(901, 321)], gun=_gun(4)) is None
    # 弹夹归零的快照比第 4 发先到：此刻 fired=3、3 发全落账 —— 但不许当场收口
    assert d.step(0.32, gun=_gun(0)) is None, d.lines()
    assert d.arb._fire_seq is not None, "fired=3 < cap=4，空梭快照不许当场收口"
    assert d.closes() == [], d.closes()
    # 第 4 发在宽限内到达（0.32 + 1.0 = 1.32）→ 必须并入同一梭
    assert d.step(0.72, [d.fired()], gun=_gun(0)) is None, d.lines()
    assert d.arb._fire_seq is not None, "宽限内的 you_fired 不许被劈成新梭"
    assert d.step(0.76, [d.shot(901, 297)], gun=_gun(0)) is None
    # 宽限到点才收口：一条 close，4 发，963+297
    assert d.step(1.40, gun=_gun(0)) == "四穿四，1260。"
    closes = d.closes()
    assert len(closes) == 1, closes
    assert "fired=4" in closes[0] and "total=1260" in closes[0], closes
    assert "reason=empty" in closes[0], closes


def test_empty_all_accounted_still_fast_when_full_clip():
    """真把弹夹打光（fired == clip_capacity）且全落账 → 仍然立刻收口，不等 1.0s。"""
    d = _Drive(FAST4)
    assert d.step(0.00, gun=_gun(4)) is None
    for moment in (0.05, 0.15, 0.25, 0.35):
        assert d.step(moment, [d.fired()], gun=_gun(4)) is None
    for moment in (0.10, 0.20, 0.30, 0.40):
        assert d.step(moment, [d.shot(901, 300)], gun=_gun(4)) is None
    said = d.step(0.45, gun=_gun(0))                             # 第 4 发在第 1 帧之前已开
    assert said is not None, d.lines()
    closes = d.closes()
    assert len(closes) == 1 and "reason=empty_all_accounted" in closes[0], closes
    assert "fired=4" in closes[0], closes
    assert d.arb._fire_seq is None


def test_reverse_control_without_the_capacity_guard_it_splits(monkeypatch):
    """反向对照：把"真打光"约束摘掉（恢复 v2.42 旧判据）→ 同一条时间线必须劈成两梭。

    这条保证上面 ``test_empty_snapshot_before_last_fired_does_not_split`` 真能打红：
    旧判据（只看"全落账"）在 0.32s 就收口，0.72s 的第 4 发只能开新梭。
    """
    original = arbiter_mod.Arbiter._fire_sequence_deadline

    def old_rule(self, sequence, now, gun):
        if (
            gun is not None
            and gun.clip_now == 0
            and sequence.fired > 0
            and sequence.hits + sequence.pens >= sequence.fired
        ):
            sequence.empty_seen_at = now
            sequence.close_reason_hint = "empty_all_accounted"
            return now
        return original(self, sequence, now, gun)

    monkeypatch.setattr(arbiter_mod.Arbiter, "_fire_sequence_deadline", old_rule)
    d = _Drive(FAST4)
    assert d.step(0.00, gun=_gun(4)) is None
    for moment in (0.05, 0.15, 0.25):
        assert d.step(moment, [d.fired()], gun=_gun(4)) is None
    for moment in (0.10, 0.20, 0.30):
        assert d.step(moment, [d.shot(901, 321)], gun=_gun(4)) is None
    assert d.step(0.32, gun=_gun(0)) is not None                 # 旧逻辑：当场收口
    assert d.step(0.72, [d.fired()], gun=_gun(0)) is None        # 第 4 发只能开新梭
    # 旧逻辑对新梭同样"全落账立刻收口" → 单发 297 当场变成一句新播报
    assert d.step(0.76, [d.shot(901, 297)], gun=_gun(0)) == "打了 297。"
    closes = d.closes()
    assert len(closes) == 2, closes
    # v2.46：第一梭的发数由弹夹差修正 —— clip 4→0 掉了 4 发（``you_fired`` 只来了 3 条），
    # 所以这里是 fired=4 而不是 3。反向对照看的是"劈成两梭"，发数口径按新规则走。
    assert "fired=4" in closes[0] and "fired=1" in closes[1], closes


# ================================================= 任务 2：发 / 中 / 穿三层口径
def test_two_fired_one_hit_zero_pen_says_two_fired_one_hit():
    """实机 bug：fired=2 hit=1 pen=0 曾播成「二中零穿」（把发数当命中数）。"""
    d = _Drive(FAST4)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.1, [d.shot(701, 0)]) is None
    assert d.step(0.5, [d.fired()]) is None
    assert d.step(1.8) == "二发一中零穿，全跳开了……"


def test_pen_only_wording_says_how_many_fired():
    """4 发 3 穿（1 发打飞）→「四发三穿」；没有"中"时也要把发数说出来。"""
    d = _Drive(FAST4)
    for moment in (0.0, 0.1, 0.2, 0.3):
        assert d.step(moment, [d.fired()]) is None
    for moment in (0.35, 0.40, 0.45):
        assert d.step(moment, [d.shot(801, 300)]) is None
    assert d.step(0.70) == "四发三穿，900。"


def test_three_layer_wording_is_unambiguous():
    """5 发 3 未穿 1 穿 →「五发四中一穿」（v2.45 起「中」= 命中总数，含穿透）。

    旧「五中三穿一」的语序会把三层读混；v2.43 改语序、v2.45 改口径，模板不再动。
    """
    d = _Drive(FAST4, shot_hit_in_report=True)
    for moment in (0.0, 0.05, 0.10, 0.15, 0.20):
        assert d.step(moment, [d.fired()]) is None
    for moment, dmg in ((0.25, 0), (0.35, 0), (0.45, 0), (0.55, 620)):
        assert d.step(moment, [d.shot(901, dmg)]) is None
    # v2.69：同样 5/4/1 → 低效判据成立，但 pen>=1 用中性句（「全在跳」只给零穿）
    assert d.step(0.70) == "五发四中一穿，620。"


def test_frozen_phrases_are_byte_identical():
    """冻结文本逐字节不变：二穿二 / 三穿三 / 二发全飞。"""
    book = _pkg.phrases.PHRASE_BOOK
    assert book.text("you_shot", "clip_pen", fired="二", pen="二", total=592) == "二穿二，592。"
    assert book.text("you_shot", "clip_pen", fired="三", pen="三", total=963) == "三穿三，963。"
    assert book.text("you_shot", "clip_empty_1", fired="二") == "二发全飞，这梭子白打了。"


# ================================================= 任务 3：单发未穿静默留痕
def test_single_hit_no_pen_is_silent_but_logs_a_drop():
    """fired=1 hit=1 pen=0 + **弹夹车**（容量 4）→ 不播，留 ``reason=single_hit_no_pen_burst``。

    v2.53：只豁免弹夹/弹鼓车（本梭容量 >= 2）；单管车会播（见下一条对照用例）。
    """
    d = _Drive(FAST4)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.1, [d.shot(701, 0)]) is None
    assert d.step(1.8) is None
    assert d.said == [None, None, None], d.said
    drops = d.drops("single_hit_no_pen_burst")
    assert len(drops) == 1, d.lines()
    # 旧原因不许再出现（前缀相同，必须显式排掉）
    assert not [line for line in d.lines()
                if "reason=single_hit_no_pen " in line or line.rstrip().endswith("reason=single_hit_no_pen")], d.lines()
    assert "no_text" not in "\n".join(d.lines()), d.lines()


def test_single_hit_no_pen_is_spoken_on_a_single_barrel_tank():
    """v2.53 对照：容量 1 的单管车同 payload → 说出「没打穿他。」，且不留任何 drop。"""
    d = _Drive(SOLO1)
    assert d.step(0.0, [d.fired()], vehicle=SOLO1) is None
    assert d.step(0.1, [d.shot(701, 0)], vehicle=SOLO1) is None
    assert d.step(1.8, vehicle=SOLO1) == "没打穿他。", d.said
    assert not [line for line in d.lines() if "reason=single_hit_no_pen" in line], d.lines()


def test_single_miss_is_silent_but_logs_a_drop():
    """单发打飞同样不播，但留 ``reason=single_miss``（不再只剩含糊的 no_text）。"""
    d = _Drive(FAST4)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(1.8) is None
    assert d.said == [None, None], d.said
    assert len(d.drops("single_miss")) == 1, d.lines()


# ================================================= 任务 4：CLIP_AIM_K = 1.0
def test_clip_aim_k_is_one():
    assert arbiter_mod.CLIP_AIM_K == pytest.approx(1.0)
    assert arbiter_mod.CLIP_AIM_K * 2.5 + arbiter_mod.CLIP_AIM_JITTER_S == pytest.approx(3.1)


def test_vz64_window_is_three_point_one():
    """Vz.64 B（short 0.02 / aim 2.5）→ idle 窗口 max(0.62, 1.0×2.5+0.6) = 3.10。"""
    params = arbiter_mod.VehicleClipParams(
        key=VZ64, short_reload_s=0.02, clip_capacity=160, drum=False, aim_time_s=2.5
    )
    sequence = arbiter_mod.FireSequence(params, 0.0, drum=False, margin_s=0.6, max_s=10.0)
    assert sequence.add_fired(0.0, margin_s=0.6, max_s=10.0) is True
    first_bound = 0.02 * (160 - 1) + 0.6
    assert sequence.deadline == pytest.approx(min(first_bound, 3.10, 10.0))


def test_real_table_sample_vz64_and_t50():
    """真实参数表抽样：Vz.64 B → 3.10；TVP T50 的窗口在 K=0.8/1.0 下都不变。"""
    table = arbiter_mod.default_vehicle_clip_table()
    vz = table.lookup("czech:Cz24_Vz_64_Blesk")
    assert vz is not None and vz.short_reload_s == pytest.approx(0.02)
    assert vz.aim_time_s == pytest.approx(2.5)
    vz_seq = arbiter_mod.FireSequence(vz, 0.0, drum=False, margin_s=0.6, max_s=10.0)
    assert vz_seq.add_fired(0.0, margin_s=0.6, max_s=10.0) is True
    assert vz_seq.deadline == pytest.approx(3.10)

    t50 = table.lookup("czech:Cz02_TVP_T50")
    assert t50 is not None
    margin = arbiter_mod.fire_margin_for(t50.short_reload_s, base_margin_s=0.6)
    short_bound = t50.short_reload_s + margin
    aim_term_new = arbiter_mod.CLIP_AIM_K * t50.aim_time_s + arbiter_mod.CLIP_AIM_JITTER_S
    aim_term_old = 0.8 * t50.aim_time_s + arbiter_mod.CLIP_AIM_JITTER_S
    # 锚点：新旧 K 的瞄准项都小于"短装填+分档余量" → T50 窗口不变
    assert aim_term_new < short_bound and aim_term_old < short_bound
    t50_seq = arbiter_mod.FireSequence(t50, 0.0, drum=False, margin_s=0.6, max_s=10.0)
    assert t50_seq.add_fired(0.0, margin_s=0.6, max_s=10.0) is True
    assert t50_seq.deadline == pytest.approx(short_bound)


def test_tvp_t50_window_still_three():
    """TVP T50（short 1.5 / aim 2.1）→ 仍是 max(3.0, 2.7) = 3.0（K 改了但 T50 不变）。"""
    params = arbiter_mod.VehicleClipParams(
        key=T50, short_reload_s=1.5, clip_capacity=4, drum=False, aim_time_s=2.1
    )
    sequence = arbiter_mod.FireSequence(params, 0.0, drum=False, margin_s=0.6, max_s=10.0)
    assert sequence.add_fired(0.0, margin_s=0.6, max_s=10.0) is True
    margin = arbiter_mod.fire_margin_for(1.5, base_margin_s=0.6)
    assert margin == pytest.approx(1.5)
    assert sequence.deadline == pytest.approx(3.0), sequence.deadline
