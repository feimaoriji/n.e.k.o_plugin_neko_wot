"""v2.42：整梭窗口加「瞄准时间」+ 两道物理闸（打空即收口 / 短装填未完不收口）。

规格唯一来源：``<本机路径>\\data\\workspaces\\default\\WOT_TODO.md`` 见设计文档（2026-11-15 用户拍板）。

一句话口径：

* **瞄准时间取 max，不相加** —— ``idle_bound = last_fired + max(short + margin_tier,
  K×aim + JITTER)``（``K = CLIP_AIM_K``：v2.42 曾是 0.8，**v2.43 起 1.0** —— 用户实测
  常缩完圈才开火，见 ``arbiter/config_speech.py``；``JITTER = CLIP_AIM_JITTER_S = 0.6``）。
  客户端 ``aimingTime`` 是"完全缩圈时间"，玩家实际瞄准耗时与短装填**并行**；
  写成 ``short + K×aim`` 是重复计算（当天被否）。
* **闸 A 打空**：``clip_now == 0`` → 钉在 ``empty_seen_at + EMPTY_GRACE_S(1.0s)``
  （命中比开火晚到，立刻收口会丢最后几发的伤害）；首次看到打空那一刻就
  ``pen + hit >= fired`` → 立刻收口（``reason=empty_all_accounted``）。
* **闸 B 没补完**：``clip_now > 0`` 且 ``clip_eta > CLIP_PENDING_EPS_S`` → 把收口时刻
  推到 ``now + clip_eta + margin``，但**仍受 ``clip_burst_max_s`` 硬顶**。
* 读不到 ``me.gun`` / ``clip_now`` → 两道闸都不触发，逐字节退回 v2.41。

自检闸（a~h）：

| 闸 | 用例 |
|---|---|
| a) Blesk 型 8 发（含 0.9s 瞄准停顿）→ 只出口一句 | ``test_a_blesk_eight_shots_with_an_aim_pause_stay_one_burst`` |
| a') 反向：aim=None 时同一串被劈成两梭 | ``test_a_prime_without_aim_the_same_stream_splits`` |
| b) 打空且全落账 → 同帧收口 ``empty_all_accounted`` | ``test_b_empty_but_all_accounted_closes_immediately`` |
| c) 打空只落账 3/4 → 1.0s 宽限，第 4 发仍计入 | ``test_c_empty_with_a_late_hit_waits_the_grace_and_keeps_it`` |
| d) ``clip_eta`` 没归零 → 不收口；归零后再等 margin（``clip_pending``） | ``test_d_clip_eta_pending_holds_the_burst_then_closes`` |
| e) 反向：``aim_time=None`` → 与 v2.41 逐字节相同 | ``test_e_without_aim_the_deadline_is_the_v241_formula`` |
| f) 反向：``clip_now=None`` → 纯时间判据 | ``test_f_missing_clip_now_falls_back_to_time_only`` |
| g) 反向：软上限优先 —— 闸 B 不许超过 ``started + 10s`` | ``test_g_soft_cap_still_wins_over_clip_pending`` |
| h) 参数表：dict 带 aim / 缺键 / 脏值 | ``test_h_param_table_parses_aim_time_three_ways`` |

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import math

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

ARENA = "arena-v242"
# Blesk：short=0.02 / cap=160 / aim=2.5（真实弹夹值；first_bound = 0.02×159+0.6 ≈ 3.78s）
BLESK = "test:Blesk242"
BLESK_NO_AIM = "test:BleskNoAim242"
# 两道物理闸用：short=1.5 / cap=2（单发 deadline = 1.5+1.5 = 3.0s）
DUO = "test:Duo242"
# 打空闸用：short=0.02 / cap=4（margin 0.6）
FAST4 = "test:Fast4_242"
TABLE = {
    BLESK: {"short_reload_s": 0.02, "clip_capacity": 160, "drum": False, "aim_time_s": 2.5},
    BLESK_NO_AIM: {"short_reload_s": 0.02, "clip_capacity": 160, "drum": False},
    DUO: {"short_reload_s": 1.5, "clip_capacity": 2, "drum": False},
    FAST4: {"short_reload_s": 0.02, "clip_capacity": 4, "drum": False},
}


def _frame(seq, events, *, vehicle, gun=None, alive=True, mode="battle"):
    me = {"vehicle": vehicle, "health_ratio": 0.9, "alive": alive}
    if gun is not None:
        me["gun"] = gun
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


def _gun(clip_now, *, clip_size=4, clip_eta=None, autoreloader=False, reloading=False):
    gun = {
        "shell_type": "AP",
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "reloading": reloading,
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
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v242")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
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
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def closes(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq close")]

    def speaks(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("speak you_shot")]


# ================================================= a) Blesk 8 发（含瞄准停顿）= 一句
def test_a_blesk_eight_shots_with_an_aim_pause_stay_one_burst():
    """8 发 / 0.15s 间隔，**第 4 发后有一次 0.9s 的瞄准停顿** → 仍然只收口一次。

    ⚠️ 严格等间隔 0.15s 的连发在 v2.41 下也不会劈（idle 0.62s > 0.15s）；真正会劈的是
    "打四发、瞄一下、再打四发"这种真实现象（0.9s > 0.62s）。本用例用这个形状才有区分度。

    v2.46：Blesk 是 160 发弹夹 → 属「小口径机关炮」，整梭只报总伤害；这 8 发全飞
    （``total=0``）→ **不出声**（「一梭糊了 0。」是废话）。窗口是否劈梭改由
    ``fire seq close`` 的条数来钉。
    """
    d = _Drive(BLESK)
    # 前 4 发：0 / 0.15 / 0.30 / 0.45；停顿 0.9s 后再 4 发
    for moment in (0.0, 0.15, 0.30, 0.45):
        assert d.step(moment, [d.fired()]) is None
    # 第 5 发落在 1.35s：v2.41 的 deadline 是 0.45+0.62=1.07 → 会被劈成两梭
    assert d.step(1.35, [d.fired()]) is None
    assert d.arb._fire_seq is not None, "瞄准停顿不许把这一梭劈开"
    for moment in (1.50, 1.65, 1.80):
        assert d.step(moment, [d.fired()]) is None
    # 收口：first_bound = 0 + 0.02×159 + 0.6 = 3.78s（aim 只放宽 idle 那一项）
    assert d.step(3.70) is None
    assert d.step(3.80) is None, "机炮 0 伤害不出声（v2.46）"
    closes = d.closes()
    assert len(closes) == 1, closes
    assert "fired=8" in closes[0], closes
    assert "aim=2.50" in closes[0], closes
    assert d.speaks() == [], d.speaks()


# ============================================ a') 反向：aim=None → 同一串被劈成两梭
def test_a_prime_without_aim_the_same_stream_splits():
    """反向对照：``aim_time`` 缺失时同一串开火被 0.62s 的 idle 边界劈成两梭。

    这条用来证明 a) 的"一句话"确实是瞄准时间带来的，而不是时间线本身不会劈。
    v2.46：Blesk 属机炮且两梭都是 0 伤害 → 都不出声（劈梭看 ``fire seq close`` 条数）。
    """
    d = _Drive(BLESK_NO_AIM)
    for moment in (0.0, 0.15, 0.30, 0.45):
        assert d.step(moment, [d.fired()]) is None
    assert d.arb._fire_seq is not None
    # 1.07s 之后到点却没新事件 → 下一帧收口成第一梭
    assert d.step(1.10) is None, "收口了，但机炮 0 伤害不出声"
    assert d.arb._fire_seq is None
    for moment in (1.35, 1.50, 1.65, 1.80):
        assert d.step(moment, [d.fired()]) is None
    assert d.step(2.60) is None
    closes = d.closes()
    assert len(closes) == 2, closes
    assert all("aim=?" in line for line in closes), closes
    assert d.speaks() == [], d.speaks()


# ============================================ b) 打空且全落账 → 同帧立刻收口
def test_b_empty_but_all_accounted_closes_immediately():
    """4 发全打空、4 发全部落账 → 同帧收口，``reason=empty_all_accounted``。"""
    d = _Drive(FAST4)
    assert d.step(0.0, gun=_gun(4)) is None                 # 基线
    for moment in (0.05, 0.15, 0.25, 0.35):
        assert d.step(moment, [d.fired()], gun=_gun(4)) is None
    for moment, victim in ((0.45, 901), (0.50, 901), (0.55, 901), (0.60, 901)):
        assert d.step(moment, [d.shot(victim, 300)], gun=_gun(4)) is None
    said = d.step(0.70, gun=_gun(0))                        # clip 打空：pen(4) >= fired(4)
    assert said is not None, d.lines()
    closes = d.closes()
    assert len(closes) == 1 and "reason=empty_all_accounted" in closes[0], closes
    assert "fired=4" in closes[0] and "pen=4" in closes[0], closes
    assert "clip=0" in closes[0], closes
    assert d.arb._fire_seq is None


# ============================================ c) 打空只落账 3/4 → 1.0s 宽限不丢第 4 发
def test_c_empty_with_a_late_hit_waits_the_grace_and_keeps_it():
    """打空时只落账 3/4 → 等 ``EMPTY_GRACE_S``；宽限内到的第 4 发命中**计入**。"""
    d = _Drive(FAST4)
    assert d.step(0.0, gun=_gun(4)) is None
    for moment in (0.05, 0.15, 0.25, 0.35):
        assert d.step(moment, [d.fired()], gun=_gun(4)) is None
    for moment in (0.45, 0.50, 0.55):
        assert d.step(moment, [d.shot(911, 300)], gun=_gun(4)) is None
    # 0.60s 这一帧看到 clip_now=0，但只落账 3/4 → 宽限到 1.60s，不许当场收口
    assert d.step(0.60, gun=_gun(0)) is None
    assert d.arb._fire_seq is not None, "只落账 3/4 时不许立刻收口"
    # 第 4 发的命中在宽限里到（飞行时间 ~0.6s）→ 必须计入这一梭
    assert d.step(0.90, [d.shot(911, 250)], gun=_gun(0)) is None
    assert d.arb._fire_seq is not None
    # 后续帧必须继续带 me.gun（真局每帧都有）：没有 gun 时两道闸不触发，会退回时间 deadline
    assert d.step(1.50, gun=_gun(0)) is None
    said = d.step(1.60, gun=_gun(0))
    assert said is not None and "穿" in said, said
    closes = d.closes()
    assert len(closes) == 1, closes
    assert "reason=empty" in closes[0], closes
    assert "fired=4" in closes[0] and "pen=4" in closes[0], closes
    assert not [line for line in d.lines() if "reason=no_fire_seq" in line], "第 4 发不许被丢"


# ============================================ d) clip_eta 没归零 → 不收口
def test_d_clip_eta_pending_holds_the_burst_then_closes():
    """``clip_now=1`` + ``clip_eta=2.0`` 且时间已过 deadline → 不收口；归零后再等 margin。"""
    d = _Drive(DUO)
    assert d.step(0.0, gun=_gun(2, clip_size=2)) is None     # 基线
    assert d.step(0.10, [d.fired()], gun=_gun(2, clip_size=2)) is None
    assert d.step(0.20, [d.shot(921, 500)], gun=_gun(2, clip_size=2)) is None
    # 单发 deadline = 0.10 + 1.5 + 1.5 = 3.10s；这一帧 clip_now=1、clip_eta=2.0
    assert d.step(3.10, gun=_gun(1, clip_size=2, clip_eta=2.0)) is None
    assert d.arb._fire_seq is not None, "子弹没进膛，物理上这一梭还没完"
    # pending_until = 3.10 + 2.0 + 1.5 = 6.60s
    assert d.step(6.50, gun=_gun(1, clip_size=2, clip_eta=0.0)) is None
    said = d.step(6.60, gun=_gun(1, clip_size=2, clip_eta=0.0))
    assert said is not None, d.lines()
    closes = d.closes()
    assert len(closes) == 1 and "reason=clip_pending" in closes[0], closes
    assert "clip=1" in closes[0] and "eta=0.00" in closes[0], closes


# ============================================ d') 自动装填机不被闸 B 拖住
def test_d_prime_autoloader_is_not_held_by_clip_eta():
    """闸 B 只对**非自动装填机**生效：auto-loader 补弹途中仍能开火，不该拖窗口。"""
    d = _Drive(DUO)
    assert d.step(0.0, gun=_gun(2, clip_size=2, autoreloader=True)) is None
    assert d.step(0.10, [d.fired()], gun=_gun(2, clip_size=2, autoreloader=True)) is None
    assert d.step(0.20, [d.shot(951, 500)], gun=_gun(2, clip_size=2, autoreloader=True)) is None
    # 时间 deadline = 3.10s；clip_eta=2.0 但 autoreloader=True → 闸 B 不参与
    # v2.54：这一帧**弹夹不许再掉**（clip 仍 2），否则闸 C 会把收口往后压 —— 本用例只测闸 B
    said = d.step(3.10, gun=_gun(2, clip_size=2, autoreloader=True, clip_eta=2.0))
    assert said is not None, d.lines()
    closes = d.closes()
    assert len(closes) == 1 and "reason=deadline" in closes[0], closes
    assert d.arb._fire_seq is None


# ============================================ e) 反向：aim=None 与 v2.41 逐字节相同
def test_e_without_aim_the_deadline_is_the_v241_formula():
    """``aim_time=None`` → ``deadline`` 与 v2.41（v2.38 分档）公式**逐字节**相等。"""
    params = arbiter_mod.VehicleClipParams(
        key="test:NoAim242",
        short_reload_s=0.02,
        clip_capacity=160,
        drum=False,
        aim_time_s=None,
    )
    sequence = arbiter_mod.FireSequence(params, 0.0, drum=False, margin_s=0.6, max_s=10.0)
    assert sequence.add_fired(0.15, margin_s=0.6, max_s=10.0) is True
    margin = arbiter_mod.fire_margin_for(0.02, base_margin_s=0.6)
    first_bound = 0.0 + 0.02 * (160 - 1) + margin
    idle_bound = 0.15 + 0.02 + margin          # v2.41：short + margin，没有 aim 项
    expected = min(first_bound, idle_bound, 0.0 + 10.0)
    assert sequence.deadline == expected, (sequence.deadline, expected)

    # 有 aim 时 idle 那一项才变：v2.43 起 K=1.0 → last + max(0.62, 1.0*2.5+0.6) = 0.15+3.1
    armed = arbiter_mod.VehicleClipParams(
        key="test:Aim242", short_reload_s=0.02, clip_capacity=160, drum=False, aim_time_s=2.5
    )
    aimed = arbiter_mod.FireSequence(armed, 0.0, drum=False, margin_s=0.6, max_s=10.0)
    assert aimed.add_fired(0.15, margin_s=0.6, max_s=10.0) is True
    assert aimed.deadline == min(first_bound, 0.15 + 3.1, 10.0)


# ============================================ f) 反向：clip_now=None → 纯时间判据
def test_f_missing_clip_now_falls_back_to_time_only():
    """``clip_now`` 读不到（老 mod / 观战）→ 闸 A/B 都不触发，行为与 v2.41 一致。"""
    d = _Drive(DUO)
    assert d.step(0.0, gun=_gun(2, clip_size=2)) is None
    assert d.step(0.10, [d.fired()], gun=_gun(2, clip_size=2)) is None
    assert d.step(0.20, [d.shot(931, 500)], gun=_gun(2, clip_size=2)) is None
    # 3.10s = 纯时间 deadline；这一帧的 me.gun 没有 clip_now / clip_eta
    said = d.step(3.10, gun=_gun(None, clip_size=2))
    assert said is not None, d.lines()
    closes = d.closes()
    assert len(closes) == 1 and "reason=deadline" in closes[0], closes
    assert "clip=?" in closes[0], closes


# ============================================ g) 反向：软上限仍是硬顶
def test_g_soft_cap_still_wins_over_clip_pending():
    """闸 B 把 deadline 往后推也不许超过 ``started_at + clip_burst_max_s``（10s）。"""
    d = _Drive(DUO)
    assert d.step(0.0, gun=_gun(2, clip_size=2)) is None
    assert d.step(0.10, [d.fired()], gun=_gun(2, clip_size=2)) is None
    assert d.step(0.20, [d.shot(941, 500)], gun=_gun(2, clip_size=2)) is None
    # clip_eta=20s → 物理上想推到 0.10+20+1.5，但软上限把它钉在 0.10+10=10.10s
    assert d.step(3.10, gun=_gun(1, clip_size=2, clip_eta=20.0)) is None
    assert d.arb._fire_seq is not None
    assert d.step(10.00, gun=_gun(1, clip_size=2, clip_eta=20.0)) is None
    said = d.step(10.10, gun=_gun(1, clip_size=2, clip_eta=20.0))
    assert said is not None, d.lines()
    closes = d.closes()
    assert len(closes) == 1 and "reason=clip_pending" in closes[0], closes
    assert "cap=10.00s" in closes[0], closes


# ============================================ h) 参数表：aim 三种形状
def test_h_param_table_parses_aim_time_three_ways():
    """``aim_time_s``：正数照收；缺键 / 脏值（bool / 字符串 / <=0 / NaN / Inf）→ None。"""
    table = arbiter_mod.VehicleClipTable(
        {
            "a:WithAim": {"short_reload_s": 1.5, "clip_capacity": 3, "aim_time_s": 2.4},
            "a:NoAim": {"short_reload_s": 1.5, "clip_capacity": 3},
            "a:BoolAim": {"short_reload_s": 1.5, "clip_capacity": 3, "aim_time_s": True},
            "a:StrAim": {"short_reload_s": 1.5, "clip_capacity": 3, "aim_time_s": "2.4"},
            "a:ZeroAim": {"short_reload_s": 1.5, "clip_capacity": 3, "aim_time_s": 0},
            "a:NegAim": {"short_reload_s": 1.5, "clip_capacity": 3, "aim_time_s": -1.0},
            "a:NaN": {"short_reload_s": 1.5, "clip_capacity": 3, "aim_time_s": float("nan")},
            "a:Inf": {"short_reload_s": 1.5, "clip_capacity": 3, "aim_time_s": float("inf")},
            "a:Number": 1.5,
            "a:List": [1.5, 3],
        }
    )
    assert table.lookup("a:WithAim").aim_time_s == 2.4
    for key in ("a:NoAim", "a:BoolAim", "a:StrAim", "a:ZeroAim", "a:NegAim", "a:NaN", "a:Inf"):
        assert table.lookup(key).aim_time_s is None, key
    # 老两种形状（数字 / [short, cap]）保持 aim=None（既有位置参数调用不炸）
    assert table.lookup("a:Number").aim_time_s is None
    assert table.lookup("a:List").aim_time_s is None
    # frozen dataclass 的字段顺序：aim_time_s 在最后，位置参数老调用照旧可用
    legacy = arbiter_mod.VehicleClipParams("x:Y", 1.5, 3, False, "data")
    assert legacy.aim_time_s is None
    assert math.isfinite(table.lookup("a:WithAim").aim_time_s)


def test_shipped_table_covers_aim_for_every_clip_vehicle():
    """真实参数表：**每一台**有 clip 的车都带上了正数 ``aim_time_s``（v2.42 生成）。"""
    table = arbiter_mod.default_vehicle_clip_table()
    assert len(table) >= 200, len(table)
    missing = [key for key in table.keys() if table.lookup(key).aim_time_s is None]
    assert missing == [], missing
    blesk = table.lookup("czech:Cz24_Vz_64_Blesk")
    assert blesk is not None and blesk.aim_time_s == pytest.approx(2.5)
    assert blesk.short_reload_s == pytest.approx(0.02)
