"""v2.36：弹夹爆发播报改「开火序列」骨架（发 / 中 / 穿 三层）+ 弹鼓车双性格 + 空梭分级。

依据：``docs/BURST_SPEECH.md``（拍板台账 P1~P13）与 v2.36 任务书。这一批用例守六件事：

| 闸 | 用例 |
|---|---|
| a) 一梭里夹着 miss（只有 fired 没有 shot）仍然合成一句 | ``test_a_burst_with_a_miss_is_still_one_line`` |
| a2) 同一梭里两发相隔 3 秒不被劈成两条（T57 实测缺口） | ``test_a2_two_shots_three_seconds_apart_stay_in_one_burst`` |
| b) 弹鼓车：爆发段整梭、持续段逐发 | ``test_b_drum_burst_segment_and_sustained_segment`` |
| c) 空梭三级（首次调侃 / 二次陪伴 / 三次起闭嘴） | ``test_c_empty_clip_three_levels`` |
| d) 单发 you_shot 不占池子、整梭不被窗闸饿死 | ``test_d_single_shot_lines_never_eat_the_speech_pool`` |
| e) 老 mod 没有 ``you_fired`` → 整条链退回 v2.35（脏 payload 只丢那一条） | ``test_e_old_mod_without_you_fired_keeps_the_v235_path`` |

另加：三层话术四种基本形、命中归属、按本车放宽的窗口上限（v2.44）、装填降噪（弹夹车不再说"装满了"）。

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

ARENA = "arena-v236"
FAST = "test:FireFast"         # 0.5s / 3 发
SLOW = "test:FireSlow"         # 2.5s / 3 发（整梭窗口 5.6s）
LONG = "test:FireLong"         # 8.0s / 5 发（v2.44 起本梭上限 = 30.0s）
DRUM = "test:FireDrum"         # 2.5s / 3 发，drum=True（弹鼓车双性格）
WIDE = "test:FireWide"         # 1.0s / 5 发（三层口径样例：四中一穿）
SOLO = "test:FireSolo"         # 2.0s / 1 发（纯单发炮）
UNKNOWN = "test:NoSuchCar236"
TABLE = {
    FAST: {"short_reload_s": 0.5, "clip_capacity": 3, "drum": False},
    SLOW: {"short_reload_s": 2.5, "clip_capacity": 3, "drum": False},
    LONG: {"short_reload_s": 8.0, "clip_capacity": 5, "drum": False},
    DRUM: {"short_reload_s": 2.5, "clip_capacity": 3, "drum": True},
    WIDE: {"short_reload_s": 1.0, "clip_capacity": 5, "drum": False},
    SOLO: {"short_reload_s": 2.0, "clip_capacity": 1, "drum": False},
}


def _frame(seq, events, *, vehicle, alive=True, mode="battle", team=None, gun=None):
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
        team=team or {},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判数据端重启）。"""

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v236")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        # v2.73：本文件验的是开火序列（发/中/穿、空梭分级、预算），`you_shot` 的
        # 20 秒密度闸另有 tests/test_companion_v273_you_shot_throttle.py；
        # 这里只把这一条冷却归零，其余冷却表原样合并。
        kwargs.setdefault(
            "type_cooldown_s",
            {**arbiter_mod.TYPE_COOLDOWN_S, arbiter_mod.YOU_SHOT_EVENT_ID: 0.0},
        )
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.said: list[str | None] = []

    def _next(self) -> int:
        self.event_seq += 1
        return self.event_seq

    def _event(self, event_id, payload=None):
        return {"seq": self._next(), "id": event_id, "ts": 1000.0, "payload": payload or {}}

    def fired(self):
        """一条 ``you_fired``（mod v1.54：每开一发一条）。"""
        self.fire_idx += 1
        return self._event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg):
        """一条 ``you_shot``；``dmg == 0`` = 命中未穿（中），``dmg > 0`` = 穿。"""
        return self._event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, vehicle=None, team=None, gun=None, alive=True, mode="battle"):
        self.frame_seq += 1
        text = self.arb.observe(
            _frame(
                self.frame_seq,
                events,
                vehicle=vehicle or self.vehicle,
                team=team,
                gun=gun,
                alive=alive,
                mode=mode,
            ),
            now,
        )
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def shot_lines(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("speak you_shot")]

    def fire_closes(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq close")]


# ============================================================ a) 一梭里夹着 miss
def test_a_burst_with_a_miss_is_still_one_line():
    """三发里只中两发（第三发只有 fired、没有 shot）→ **一句**「三穿二，830。」。

    这是 v2.36 的核心缺口：v2.35 拿 ``you_shot`` 当骨架，第三发打飞就等于这一梭
    在第二发之后就结束了（T57 被劈成两条的同一个病根）。
    """
    d = _Drive(SLOW)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.1, [d.shot(101, 400)]) is None
    assert d.step(2.5, [d.fired()]) is None
    assert d.step(2.6, [d.shot(101, 430)]) is None
    assert d.step(5.0, [d.fired()]) is None          # 第三发：打飞，没有 you_shot
    assert d.step(6.0) is None                       # 窗口还没到（deadline=6.1 = 5.0 + 2.5 + 1.1）
    assert d.step(6.1) == "三发二穿，830。"
    assert d.step(7.0) is None
    assert d.speak() == ["三发二穿，830。"]
    speak = d.shot_lines()
    assert len(speak) == 1, speak
    assert "fired=3" in speak[0] and "hit=2" in speak[0] and "pen=2" in speak[0], speak
    assert "shots=3" in speak[0] and "total=830" in speak[0], speak


def test_a2_two_shots_three_seconds_apart_stay_in_one_burst():
    """T57 实测（23:30:59 打了 399 / 23:31:02 打了 438，相隔 3s，同一台车）→ **一句**。

    短装填 2.5 → 余量 1.1（v2.38 分档）= 3.6 ≥ 3.0 → 仍然同一梭；旧的 v2.35 会因为中间那发打飞
    提前收口，把它劈成两条。
    """
    d = _Drive(SLOW)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.2, [d.shot(101, 399)]) is None
    assert d.step(3.0, [d.fired()]) is None
    assert d.step(3.2, [d.shot(101, 438)]) is None
    assert d.step(6.0) is None
    assert d.step(6.1) == "二穿二，837。"
    assert d.speak() == ["二穿二，837。"]
    assert len(d.shot_lines()) == 1
    # 报出来的跨度是**开火**跨度，不是"第一发命中的瞬间"（旧 bug 的 span=0.00s）
    assert "span=3.00s" in d.shot_lines()[0], d.shot_lines()


# ============================================================ b) 弹鼓车双性格
def test_b_drum_burst_segment_and_sustained_segment():
    """P13：弹鼓车 = 「弹夹爆发 + 持续输出」两种性格并存。

    * 爆发段（鼓内连发，间隔 ≤ 鼓内间隔 + 余量）→ **整梭一句**（三穿三，1200。）；
    * 持续段（逐发装填，间隔超出）→ **逐发实时**（打了 400。）。

    ⛔ 反向断言：不许因为"它是弹鼓车"就整体退回逐发（那会丢掉整梭播报）。
    """
    d = _Drive(DRUM)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.2, [d.shot(701, 400)]) is None
    assert d.step(2.5, [d.fired()]) is None
    assert d.step(2.6, [d.shot(701, 400)]) is None
    assert d.step(5.0, [d.fired()]) is None
    assert d.step(5.1, [d.shot(701, 400)]) is None
    assert d.step(6.0) is None
    assert d.step(6.1) == "三穿三，1200。"
    # 持续段：孤零零一发（间隔 15s，远超鼓内 2.5s），收口后逐发实时
    assert d.step(20.0, [d.fired()]) is None
    assert d.step(20.2, [d.shot(702, 400)]) is None
    assert d.step(23.0) is None
    assert d.step(23.6) == "打了 400。"
    assert d.speak() == ["三穿三，1200。", "打了 400。"]
    says = d.shot_lines()
    assert len(says) == 2, says
    assert "fired=3" in says[0] and "burst=1" in says[0], says
    assert "fired=1" in says[1], says


# ============================================================ c) 空梭三级
def test_c_empty_clip_three_levels():
    """P12：一局第一次空梭 → 调侃；第二次 → 换陪伴；第三次起**闭嘴**。

    对象是梭子不是人（"这梭子白打了" / "别急，下一梭还在"），所以三句里
    一个"你"字都不该出现。
    """
    d = _Drive(SLOW)

    def empty_volley(start: float):
        for offset in (0.0, 2.5, 5.0):
            assert d.step(start + offset, [d.fired()]) is None
        assert d.step(start + 6.0) is None
        return d.step(start + 6.1)

    first = empty_volley(0.0)
    assert first == "三发全飞，这梭子白打了。", first
    second = empty_volley(10.0)
    assert second == "三发又飞了，别急，下一梭还在。", second
    third = empty_volley(20.0)
    assert third is None, "第三次起必须闭嘴（P12）"
    assert d.speak() == [first, second]
    assert d.arb._empty_clip_count == 3
    assert not [line for line in d.lines() if "你打" in line or "你空" in line], d.lines()


# ============================================================ d) 预算修正
def test_d_single_shot_lines_never_eat_the_speech_pool():
    """单发 ``you_shot`` 不足 2 发**不占池子**；整梭**不被 30 秒窗闸饿死**。

    反例（v2.33~v2.35，BURST_SPEECH.md 见设计文档 第五行）：值 1230 的整梭被
    ``speech_burst(n=3/3,窗30s)`` 丢弃。这里把窗闸塞满，整梭照样要说出来。
    """
    d = _Drive(SOLO, speech_burst_max=2)
    # 四发单发炮：每发一个自己的序列，走 single 档
    for index, moment in enumerate((0.0, 5.0, 10.0, 15.0)):
        assert d.step(moment, [d.fired()]) is None
        assert d.step(moment + 0.1, [d.shot(801 + index, 400)]) is None
        assert d.step(moment + 1.3) == "打了 400。"
    assert d.arb._budget_used == 0, "单发 you_shot 不占池子（不记总量）"
    assert d.arb._burst_used(16.0) == 0, "也不进 30 秒窗"
    assert d.speak() == ["打了 400。"] * 4

    # 用两条**付费**句子把 30 秒窗塞满（window=2）
    assert d.arb._announce("you_assisted", 20.0, "协助一句。") == "协助一句。"
    assert d.arb._announce("you_assisted", 20.5, "协助两句。") == "协助两句。"
    assert d.arb._burst_used(21.0) == 2

    # 整梭（4 发穿 3，900 伤害）落在窗满的时候：免窗闸，照样说
    assert d.step(22.0, [d.fired()], vehicle=WIDE) is None
    assert d.step(22.1, [d.shot(901, 300)], vehicle=WIDE) is None
    assert d.step(23.0, [d.fired()], vehicle=WIDE) is None
    assert d.step(23.1, [d.shot(901, 300)], vehicle=WIDE) is None
    assert d.step(24.0, [d.fired()], vehicle=WIDE) is None
    assert d.step(24.1, [d.shot(901, 300)], vehicle=WIDE) is None
    assert d.step(25.0, [d.fired()], vehicle=WIDE) is None    # 第四发打飞
    assert d.step(26.5, vehicle=WIDE) is None
    burst = d.step(26.6, vehicle=WIDE)
    assert burst == "四发三穿，900。", burst
    assert d.arb._budget_dropped == 0, d.lines()


def test_d2_single_you_shot_is_free_in_the_legacy_engine_too():
    """老 mod（没有 you_fired）的单发 ``you_shot`` 同样不占池子 —— 口径不分引擎。"""
    d = _Drive(SLOW, speech_burst_max=1)
    assert d.step(0.0, [d.shot(1001, 368)]) is None
    assert d.step(3.1) == "打了 368。"
    assert d.arb._budget_used == 0
    assert d.arb._burst_used(3.2) == 0


def test_d3_single_fire_line_is_realtime_not_queued():
    """单发炮的实时语义（P6）：被 ``min_gap_s`` 拦下就**直接丢**，不排队补说。

    整梭才排队（它是"一梭的最终结果"，晚两秒仍然成立）；单发补说一句过时的
    "打了 400。" 没有价值，还会把队列位置顶掉。
    """
    d = _Drive(SOLO, min_gap_s=2.0)
    kill = d._event("you_killed")
    assert d.step(0.0, [kill]) is not None            # t=0 先说击毁，锁住 2 秒间隔
    assert d.step(0.1, [d.fired()]) is None
    assert d.step(0.2, [d.shot(1101, 400)]) is None
    assert d.step(0.9) is None                        # 还没到窗口 deadline（0.1 + 1.3 = 1.4）
    assert d.step(1.5) is None                        # 窗口到点，但 min_gap 没到（< 2.0）→ 丢
    assert d.step(3.0) is None                        # 间隔过了也**不补说**
    assert len(d.speak()) == 1 and "击毁" in d.speak()[0], d.speak()
    assert not d.arb._queue, d.arb._queue


def test_d4_whole_burst_blocked_by_gap_is_queued_with_its_window_exemption():
    """整梭被 ``min_gap_s`` 拦下 → ``force`` 进队列，且"免窗闸"标记跟着排队走。

    这是 4 元组队列（``event_id / text / expires / exempt_window``）的回归闸：
    补说那一刻窗里已经有 1 句（``speech_burst_max=1``），没有标记就会被
    ``speech_burst`` 再饿死一次 —— 正是 见设计文档 第五行那个事故。
    """
    d = _Drive(FAST, min_gap_s=2.0, speech_burst_max=1)
    assert d.step(0.0, [d._event("you_killed")]) is not None
    assert d.step(0.1, [d.fired()]) is None
    assert d.step(0.1, [d.shot(1301, 100)]) is None
    assert d.step(0.2, [d.fired()]) is None
    assert d.step(0.2, [d.shot(1301, 100)]) is None
    assert d.step(0.3, [d.fired()]) is None
    assert d.step(0.3, [d.shot(1301, 100)]) is None
    assert d.step(1.4) is None                        # 收口，但 min_gap 没到 → 排队
    assert len(d.arb._queue) == 1, d.arb._queue
    assert d.arb._queue[0][3] is True, "整梭的免窗闸标记必须跟着条目进队列"
    assert d.step(2.0) == "三穿三，300。"             # 间隔一过就补说，且不被窗闸拦
    assert d.arb._budget_dropped == 0, d.lines()


# ============================================================ e) 老 mod 兼容
def test_e_old_mod_without_you_fired_keeps_the_v235_path():
    """没有合法 ``you_fired`` → v2.35 骨架照跑；脏 payload 只丢那一条，不静默整链。"""
    d = _Drive(SLOW)
    assert d.step(0.0, [d.shot(501, 368)]) is None
    # 老 mod 形状（缺 fire_idx）→ 丢这一条 + 一行 drop，绝不抛异常、也不翻引擎闸
    bad = {"seq": 900, "id": "you_fired", "ts": 1000.0, "payload": {"gun": 1}}
    assert d.step(0.2, [bad]) is None
    assert d.step(3.1) == "打了 368。"
    assert d.arb._fire_seen is False
    assert [line for line in d.lines() if line.startswith("drop you_fired reason=bad_payload")], d.lines()
    assert d.speak() == ["打了 368。"]


# ============================================================ 三层话术四种基本形
def test_five_fired_four_hit_one_pen_counts_hits_including_pen():
    """见设计文档 模板：5 发 / 3 发未穿 + 1 发穿 → 「五发四中一穿，620。」（v2.45：中 = 命中总数)."""
    d = _Drive(WIDE)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.5, [d.shot(301, 0)]) is None
    assert d.step(1.0, [d.fired()]) is None
    assert d.step(1.5, [d.shot(301, 0)]) is None
    assert d.step(2.0, [d.fired()]) is None
    assert d.step(2.5, [d.shot(301, 0)]) is None
    assert d.step(3.0, [d.fired()]) is None
    assert d.step(4.0, [d.fired()]) is None
    assert d.step(4.2, [d.shot(301, 620)]) is None
    assert d.step(4.5) is None
    # v2.69：5/4/1 仍命中低效判据，但 pen>=1 不许说「全在跳」；用中性数字句。
    assert d.step(4.6) == "五发四中一穿，620。"
    line = d.shot_lines()[0]
    assert "fired=5" in line and "hit=4" in line and "pen=1" in line, line


def test_all_hit_no_pen_uses_the_all_ricochet_line():
    """见设计文档：3 中 0 穿 → 「三中零穿，全跳开了……」"""
    d = _Drive(SLOW)
    for moment in (0.0, 2.5, 5.0):
        assert d.step(moment, [d.fired()]) is None
    assert d.step(5.1, [d.shot(401, 0)]) is None
    assert d.step(5.2, [d.shot(401, 0)]) is None
    assert d.step(5.3, [d.shot(401, 0)]) is None
    assert d.step(6.1) == "三发三中零穿，全跳开了……"


# ============================================================ 命中归属
def test_hits_are_attributed_to_the_shot_whose_window_they_fall_in():
    """命中记到「本发到下一发之间」那一发头上（含飞行时间偏移）。"""
    d = _Drive(SLOW)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(1.0, [d.shot(601, 0)]) is None      # 落在第 0 发窗口
    assert d.step(2.5, [d.fired()]) is None
    assert d.step(3.5, [d.shot(601, 0)]) is None      # 落在第 1 发窗口
    sequence = d.arb._fire_seq
    assert sequence is not None
    assert sequence.shot_hits == [1, 1], sequence.shot_hits
    assert sequence.hits == 2
    assert d.step(6.1) == "二发二中零穿，全跳开了……"


def test_a_pen_after_the_window_closes_is_dropped_with_a_reason():
    """窗口已收口后到的命中**不回头改数**：只留一行 ``no_fire_seq``，不说假话。"""
    d = _Drive(SOLO)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(1.3) is None                        # 单发：窗口 1.3s 收口（2.0 短装填 + 1.3 余量；打飞 → 不说话）
    assert d.step(5.0, [d.shot(1101, 368)]) is None
    assert d.speak() == []
    assert [line for line in d.lines() if "reason=no_fire_seq" in line], d.lines()


# ============================================================ 窗口上限（v2.44 起按本车容量放宽）
def test_the_soft_cap_is_widened_by_the_vehicle_clip_capacity():
    """v2.44：8s/5 发的本梭上限 = ``min(30, max(10, 8×5×1.15))`` = **30.0s**。

    v2.43 之前这里是"10.0s 绝对软上限"，两发跨 8s 会在 10.0s 处被切开。LTC II
    （2.0s / 10 发，打满 ~18s）正是被那条绝对上限劈成两句的（见
    ``test_companion_v244_clip_cap.py``）。放宽的只是上限，idle 边界照旧 = 8.0+8.0+0.8。
    """
    d = _Drive(LONG)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.1, [d.shot(201, 100)]) is None
    assert d.step(8.0, [d.fired()]) is None
    assert d.step(8.1, [d.shot(201, 200)]) is None
    assert d.step(9.9) is None                        # 10.0s 不再是边界
    assert d.step(16.7) is None                       # idle 边界 = 8.0 + 8.0 + 0.8 = 16.8s
    assert d.step(16.8) == "二穿二，300。"
    closes = d.fire_closes()
    assert closes and "reason=deadline" in closes[-1], closes
    assert "cap=30.00s" in closes[-1], closes
    assert arbiter_mod.CLIP_BURST_MAX_S == 10.0        # 老键/老路径的常量没动


def test_default_window_parameters_are_the_ledger_values():
    """见设计文档 参数表：``clip_margin = 0.6``（含瞄准期）；窗口上限 v2.44 起按本车算。

    ``clip_burst_max_s = 10.0`` 与三个 ``clip_cap_*`` 各自的语义见 v2.44 用例。
    """
    assert arbiter_mod.CLIP_BURST_MARGIN_S == 0.6
    assert arbiter_mod.CLIP_BURST_MAX_S == 10.0
    assert arbiter_mod.CLIP_CAP_K == 1.15
    assert arbiter_mod.CLIP_CAP_HARD_S == 30.0
    assert arbiter_mod.CLIP_CAP_BASE_S == 10.0
    assert arbiter_mod.FIRE_EVENT_ID == "you_fired"
    assert arbiter_mod.EMPTY_CLIP_TIERS == 2
    arb = arbiter_mod.Arbiter(min_gap_s=0.0, logger=sdk_stub.RecordingLogger("neko_wot.tests.v236.def"))
    assert arb.clip_burst_margin_s == 0.6
    assert arb.clip_burst_max_s == 10.0
    assert (arb.clip_cap_k, arb.clip_cap_hard, arb.clip_cap_base) == (1.15, 30.0, 10.0)


# ============================================================ 装填降噪
def _gun(clip_now, clip_size=3, *, autoreloader=False, reloading=True, **extra):
    gun = {
        "shell_type": "AP",
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "reloading": reloading,
    }
    gun.update(extra)
    return gun


def test_clip_vehicle_no_longer_repeats_drum_full():
    """弹夹车每梭打完必然补满 → 不再说「装满了」；鼓车（自动装填机）照旧说。"""
    manual = _Drive(SLOW)
    assert manual.step(0.0, gun=_gun(2, autoreloader=False)) is None
    assert manual.step(5.0, gun=_gun(3, autoreloader=False)) is None
    assert "装满了。" not in manual.speak(), manual.speak()
    assert [
        line for line in manual.lines() if "reason=clip_full_muted" in line
    ], manual.lines()

    auto = _Drive(SLOW)
    assert auto.step(0.0, gun=_gun(2, autoreloader=True)) is None
    assert auto.step(5.0, gun=_gun(3, autoreloader=True)) == "装满了。"


# ============================================================ 话术表（外置，不许硬编码）
def test_new_tiers_live_in_the_phrase_table_and_are_not_hardcoded():
    """四种基本形 + 单发未穿 + 空梭两句，全部来自 ``phrases.json``（与内置默认逐字相同）。

    v2.40：单发命中未穿那一档由 ``single_hit`` 改名 ``shot_blocked``（文本「没打穿他。」），
    与受击侧 ``blocked_plain``「没打穿你。」成对 —— 本用例只锁"表里有、渲染得出"，
    主语不串的硬闸见 ``tests/test_companion_v240_blocked_plain.py``。
    """
    tiers = phrases_mod.DEFAULT_PHRASES["you_shot"]
    for tier in (
        "single",
        "burst",
        "shot_blocked",
        "clip_pen",
        "clip_pen_missed",
        "clip_hit_pen",
        "clip_hit_no_pen",
        "clip_empty_1",
        "clip_empty_2",
    ):
        assert tier in tiers, tier
        assert phrases_mod.PHRASE_BOOK.lines("you_shot", tier) == tiers[tier], tier

    book = phrases_mod.PHRASE_BOOK
    assert book.text("you_shot", "clip_pen", fired="四", pen="三", total=1230) == "四穿三，1230。"
    # 模板本身没改；v2.45 起 ``hit`` 传的是**命中总数**（含穿透）。
    assert (
        book.text("you_shot", "clip_hit_pen", fired="五", hit="四", pen="一", total=620)
        == "五发四中一穿，620。"
    )
    assert book.text("you_shot", "clip_hit_no_pen", fired="四", hit="四") == "四发四中零穿，全跳开了……"
    assert book.text("you_shot", "clip_pen_missed", fired="四", pen="三", total=1230) == "四发三穿，1230。"
    assert book.text("you_shot", "clip_empty_1", fired="四") == "四发全飞，这梭子白打了。"
    assert book.text("you_shot", "shot_blocked") == "没打穿他。"
