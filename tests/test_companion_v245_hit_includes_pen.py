"""v2.45：整梭汇总的「中」改成**命中总数（含穿透）**（判据改动，不是改字）。

用户 2026-11-15 21:3x：「计数口径必须改」。三层的定义（唯一真源）::

    发（fired） ⊇ 中（hit） ⊇ 穿（pen）        # 0 <= pen <= hit <= fired
    「中」= 打中几发 —— 命中就算，**打穿的也算中**
    「穿」= 命中的里面打穿几发
    「未穿」= hit − pen（派生）    「打飞」= fired − hit

背景：LTC II 2026-11-15 21:08:02 那梭（fired=5 / 2 发命中未穿 / 3 发穿透 / 653 伤害）
旧口径说成「五发二中三穿」—— 自相矛盾（中比穿还少）。改后必须是
「五发五中三穿，653。」。**话术模板一个字都没改**，只改填进去的数。

| 闸 | 用例 |
|---|---|
| a) 真值样本：fired=5 / 3 穿 / 2 未穿 → 「五中三穿」，绝不出现「二中」 | ``test_a_ltc2_truth_sample_says_five_hits_three_pens`` |
| b) 反向对照：零穿档（fired=5 / 未穿 5 / 穿 0）仍是「五发五中零穿」 | ``test_b_all_hits_no_pen_is_unchanged`` |
| c) 不变式闸：``pen > hit`` / ``hit > fired`` 不播，留 ``bad_count_invariant`` 一行 | ``test_c_count_invariant_gate_drops_bad_payloads`` |
| d) 协议不动：``shot_hit_in_report=false`` → 「五发一穿」；单发未穿仍静默 | ``test_d_report_off_and_single_shot_paths_are_untouched`` |
| e) LTC II 两梭回放（5 发全跳 / 5 发 2未穿+3穿=653）逐字断言 | ``test_e_ltc2_two_volleys_replay_verbatim`` |

另加：十发大弹夹（`fired=10 / 未穿1 / 穿2`）、全穿冻结文本、零穿判据等价性、
payload/日志里的 ``hit=`` 也是总数（口径边界别漂）。

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

ARENA = "arena-v245"
# LTC II：弹夹 10 发 / 短装填 2.0s（2026-11-15 21:08:02 那台，真实表值）
LTC2 = "usa:A175_LTC_II"
# 1.0s / 5 发（三层口径的四种基本形都在这一台上跑）
WIDE = "test:Hit245"
# 2.0s / 1 发（单管车：命中未穿 v2.53 起会播；打飞仍静默）
SOLO = "test:Solo245"
# 2.0s / 4 发（弹夹车：命中未穿在爆发期间静默 → single_hit_no_pen_burst）
CLIP253 = "test:Clip253"
TABLE = {
    LTC2: {"short_reload_s": 2.0, "clip_capacity": 10, "drum": False},
    WIDE: {"short_reload_s": 1.0, "clip_capacity": 5, "drum": False},
    SOLO: {"short_reload_s": 2.0, "clip_capacity": 1, "drum": False},
    # 短装填 0.02（与 FAST4 同形）：容量 4 的窗口 ≈ 1.36s，1.8s 才收口
    CLIP253: {"short_reload_s": 0.02, "clip_capacity": 4, "drum": False},
}


def _frame(seq, events, *, vehicle, alive=True, mode="battle"):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me={"vehicle": vehicle, "health_ratio": 0.9, "alive": alive},
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判数据端重启）。"""

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v245")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        # v2.73：本文件验的是计数口径（发/中/穿与模板），`you_shot` 的 20 秒密度闸
        # 另有 tests/test_companion_v273_you_shot_throttle.py；这里只把这一条冷却归零
        # （否则 21:07:51 / 21:08:02 那两梭回放里第二句会被新闸挡掉）。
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
        """一条 ``you_shot``；``dmg == 0`` = 命中未穿，``dmg > 0`` = 穿。"""
        return self._event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, vehicle=None, alive=True, mode="battle"):
        self.frame_seq += 1
        text = self.arb.observe(
            _frame(self.frame_seq, events, vehicle=vehicle or self.vehicle, alive=alive, mode=mode),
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

    def closes(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq close")]

    def drops(self, reason: str) -> list[str]:
        return [line for line in self.lines() if line.startswith("drop you_shot") and reason in line]


def _wide_volley(d: _Drive, start: float, shots: tuple[int | None, ...]):
    """5 发 × 1.0s；``shots`` 每项是一个伤害，``None`` = 那一发打飞（没有 ``you_shot``）。"""
    for index, dmg in enumerate(shots):
        moment = start + 1.0 * index
        assert d.step(moment, [d.fired()], vehicle=WIDE) is None
        if dmg is not None:
            assert d.step(moment + 0.1, [d.shot(701, dmg)], vehicle=WIDE) is None
    # 最后一发之后 idle = 4.0 + 1.0 + 0.6 = 5.6s（相对 start）
    return d.step(start + 5.6, vehicle=WIDE)


def _ltc2_volley(d: _Drive, start: float, shots: tuple[int | None, ...]):
    """5 发 × 2.0s（LTC II 的 10 发弹夹只打一半）；``None`` = 那一发打飞（没有任何 you_shot）。"""
    for index, dmg in enumerate(shots):
        moment = start + 2.0 * index
        assert d.step(moment, [d.fired()], vehicle=LTC2) is None
        if dmg is not None:
            assert d.step(moment + 0.1, [d.shot(801, dmg)], vehicle=LTC2) is None
    # idle = start + 8.0 + 2.0 + 1.3 = start + 11.3s
    return d.step(start + 11.3, vehicle=LTC2)


# ============================================================ a) 真值样本（21:08:02）
def test_a_ltc2_truth_sample_says_five_hits_three_pens():
    """fired=5 / 3 发穿透 / 2 发命中共 3 穿 → 「五发五中三穿，653。」。

    「中」= 命中总数（含穿透）：2 发未穿 + 3 发穿透 = **5 中**，不是 2 中。旧口径
    （``hit`` = 只算未穿）会说成「五发二中三穿」—— 中比穿还少，自相矛盾。
    ⛔ 反向断言：句子里**绝不许**出现「二中」。
    """
    d = _Drive(LTC2)
    text = _ltc2_volley(d, 0.0, (0, 0, 300, 200, 153))
    assert text == "五发五中三穿，653。", text
    assert "五中三穿" in text, text
    assert "二中" not in text, text
    assert d.speak() == [text]

    closes = d.closes()
    assert len(closes) == 1, closes
    assert "fired=5" in closes[0] and "hit=5" in closes[0] and "pen=3" in closes[0], closes
    assert "total=653" in closes[0], closes
    speak = d.shot_lines()
    assert len(speak) == 1 and "hit=5" in speak[0] and "pen=3" in speak[0], speak


# ============================================================ b) 零穿档不变
def test_b_all_hits_no_pen_is_unchanged():
    """零穿（fired=5 / 命中未穿 5 / 穿 0）→ 仍是「五发五中零穿，全跳开了……」。

    这一档穿数恒为 0，所以「中」的总数 == 未穿数 —— 口径改了、数值与判定都**不变**，
    这是"改口径不许带偏其它档"的回归锚点。
    """
    d = _Drive(WIDE)
    text = _wide_volley(d, 0.0, (0, 0, 0, 0, 0))
    assert text == "五发五中零穿，全跳开了……", text
    closes = d.closes()
    assert "hit=5" in closes[0] and "pen=0" in closes[0], closes


# ============================================================ c) 不变式闸
def test_c_count_invariant_gate_drops_bad_payloads():
    """``穿 ⊆ 中 ⊆ 发`` 不成立（``pen > hit`` 或 ``hit > fired``）→ **不播** + 一行 drop。

    数据端把同一发既算"中"又算"穿"时，任何一句都会是假话（「五发二中三穿」）。
    闸把这一梭整个丢掉，理由里带**原始四个数**，复盘时一眼能看出是哪一层串了。
    同时验证：干净的 payload 照常播（闸不是"全拦"）。
    """
    d = _Drive(WIDE)
    dirty = (
        {"fired": 5, "hit": 2, "pen": 3, "total": 800, "fire_burst": True},
        {"fired": 5, "hit": 0, "pen": 6, "total": 800, "fire_burst": True},
        {"fired": 5, "hit": 6, "pen": 0, "total": 800, "fire_burst": True},
    )
    for payload in dirty:
        assert d.arb._render_fire_burst(dict(payload)) is None, payload
        reason = d.arb._no_text_reason({"id": "you_shot", "payload": payload}, "you_shot")
        assert reason == (
            "bad_count_invariant(fired=%d hit=%d pen=%d total=%d)"
            % (payload["fired"], payload["hit"], payload["pen"], payload["total"])
        ), reason

    # 走真正的出口（``_pick`` → ``_render`` → ``_log_drop``）：一句都不许说，
    # 但必须留下可检索的那一行（带四个原始数）。
    bad = {"fired": 5, "hit": 2, "pen": 3, "total": 800, "fire_burst": True}
    picks = d.arb._pick([{"id": "you_shot", "payload": bad}], _frame(1, [], vehicle=WIDE), 1.0)
    assert picks == {}, picks
    assert d.speak() == [], d.speak()
    assert d.drops("bad_count_invariant(fired=5 hit=2 pen=3 total=800)"), d.lines()

    # 干净的 payload 照常出声（否则这道闸就成了"整梭全哑"）
    assert d.arb._render_fire_burst(
        {"fired": 5, "hit": 5, "pen": 3, "total": 653, "fire_burst": True}
    ) == "五发五中三穿，653。"


# ============================================================ d) 协议不动
def test_d_report_off_and_single_shot_paths_are_untouched():
    """``shot_hit_in_report=false`` 仍输出「X发X穿」；单发未穿（单管车 v2.53 恢复播报 /
    弹夹车静默）与打飞（静默）各走各的路。"""
    off = _Drive(WIDE, shot_hit_in_report=False)
    # 3 发未穿 + 1 发穿 620 + 1 发打飞（fired=5）：关掉「中」→ 只报发数/穿数
    assert _wide_volley(off, 0.0, (0, 0, 0, 620, None)) == "五发一穿，620。"
    assert off.drops("hit_in_report_off"), off.lines()

    # 单发命中未穿 · 单管车（容量 1）：v2.53 起**恢复播报**「没打穿他。」
    single_hit = _Drive(SOLO)
    assert single_hit.step(0.0, [single_hit.fired()], vehicle=SOLO) is None
    assert single_hit.step(0.1, [single_hit.shot(901, 0)], vehicle=SOLO) is None
    assert single_hit.step(1.3, vehicle=SOLO) == "没打穿他。", single_hit.speak()
    assert not [line for line in single_hit.lines() if "reason=single_hit_no_pen" in line], single_hit.lines()
    assert not single_hit.drops("bad_count_invariant"), single_hit.lines()

    # 单发命中未穿 · **弹夹车**（容量 4）：爆发期间静默，留 ``single_hit_no_pen_burst``
    clip_hit = _Drive(CLIP253)
    assert clip_hit.step(0.0, [clip_hit.fired()], vehicle=CLIP253) is None
    assert clip_hit.step(0.1, [clip_hit.shot(901, 0)], vehicle=CLIP253) is None
    assert clip_hit.step(1.8, vehicle=CLIP253) is None
    assert clip_hit.speak() == [], clip_hit.speak()
    assert len(clip_hit.drops("single_hit_no_pen_burst")) == 1, clip_hit.lines()
    assert not clip_hit.drops("bad_count_invariant"), clip_hit.lines()

    # 单发打飞：同样不播，留 ``single_miss``
    single_miss = _Drive(SOLO)
    assert single_miss.step(0.0, [single_miss.fired()], vehicle=SOLO) is None
    assert single_miss.step(1.3, vehicle=SOLO) is None
    assert single_miss.speak() == [], single_miss.speak()
    assert len(single_miss.drops("single_miss")) == 1, single_miss.lines()


# ============================================================ e) LTC II 两梭回放
def test_e_ltc2_two_volleys_replay_verbatim():
    """2026-11-15 21:07:51「5 发全跳」+ 21:08:02「2 未穿 + 3 穿 = 653」两梭逐字回放。"""
    d = _Drive(LTC2)
    first = _ltc2_volley(d, 0.0, (None, None, None, None, None))   # 21:07:51：全飞
    second = _ltc2_volley(d, 12.0, (0, 0, 300, 200, 153))         # 21:08:02：2 未穿 + 3 穿
    assert first == "五发全飞，这梭子白打了。", first
    assert second == "五发五中三穿，653。", second
    assert d.speak() == ["五发全飞，这梭子白打了。", "五发五中三穿，653。"], d.speak()

    closes = d.closes()
    assert len(closes) == 2, closes
    assert "hit=0" in closes[0] and "pen=0" in closes[0], closes[0]
    assert "hit=5" in closes[1] and "pen=3" in closes[1], closes[1]
    # 旧口径的那句一个字都不许再出现
    assert not [line for line in d.lines() if "二中" in line], d.lines()


# ============================================================ 十发口径（大弹夹）
def test_ten_fired_three_hits_two_pens_says_ten_three_two():
    """fired=10 / 未穿 1 / 穿 2 → 「十发三中二穿」：中 = 1 + 2 = 3，不是「十发一中二穿」。"""
    d = _Drive(LTC2)
    damages: tuple[int | None, ...] = (0, 400, 500) + (None,) * 7   # 1 未穿 + 2 穿（900）+ 7 打飞
    for index, dmg in enumerate(damages):
        moment = 2.0 * index
        assert d.step(moment, [d.fired()], vehicle=LTC2) is None
        if dmg is not None:
            assert d.step(moment + 0.1, [d.shot(802, dmg)], vehicle=LTC2) is None
    # first_bound = 0 + 2.0×9 + 1.3 = 19.3s（< idle 21.3s、< cap 23.0s）
    text = d.step(19.3, vehicle=LTC2)
    # v2.55：10 发只穿 2（`pens*4 <= fired`）→ 低效档「打飞型」（hit*2=6 < 10）
    assert text == "十发才中三，900，这梭散了。", text
    assert d.closes() and "hit=3" in d.closes()[0] and "pen=2" in d.closes()[0], d.closes()


# ============================================================ 其它档位等价性
def test_pen_only_and_frozen_texts_are_equivalent_under_the_new_count():
    """全穿 / 有发没中两条路在"中 = 总数"下仍等价：``hit == pen`` 时不报"中"。"""
    all_pen = _Drive(WIDE)
    for index, dmg in enumerate((300, 300, 300)):
        moment = 1.0 * index
        assert all_pen.step(moment, [all_pen.fired()], vehicle=WIDE) is None
        assert all_pen.step(moment + 0.1, [all_pen.shot(702, dmg)], vehicle=WIDE) is None
    assert all_pen.step(3.0 + 1.0 + 0.6, vehicle=WIDE) == "三穿三，900。"   # 冻结文本
    assert all_pen.arb._fire_seq is None

    missed = _Drive(WIDE)
    for index in range(4):
        assert missed.step(1.0 * index, [missed.fired()], vehicle=WIDE) is None
    assert missed.step(0.35, [missed.shot(703, 300)], vehicle=WIDE) is None
    assert missed.step(0.45, [missed.shot(703, 300)], vehicle=WIDE) is None
    assert missed.step(0.55, [missed.shot(703, 300)], vehicle=WIDE) is None
    assert missed.step(3.0 + 1.0 + 0.6, vehicle=WIDE) == "四发三穿，900。"
