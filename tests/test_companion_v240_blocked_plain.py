"""v2.40：``you_shot`` 未穿话术与受击话术**拆键** —— 主语不能串。

## 现场（为什么要有这一单）

mod v1.55 起把「我打上去、``dmg == 0``（中而未穿）」也当 ``you_shot`` 发出来（跳弹 /
打尸体都会走这条）。插件那一档原先叫 ``single_hit``（「打上去没穿。」），而受击侧
``you_hit.blocked_plain`` 是「没打穿你。」—— 两句话都只说"没打穿"，主语全靠听者自己
判断。用户 2026-11-14 拍板：

* **我方开炮未穿** = 「**没打穿他。**」（新键 ``you_shot.shot_blocked``）；
* **受击侧**（敌方打我未穿）保持「**没打穿你。**」（``you_hit.blocked_plain``，一个字都不动）。

## 三层（数据 / 代码 / 闸）

1. **数据**：``you_shot.shot_blocked = ["没打穿他。"]``（我方组）、
   ``you_hit.blocked_plain = ["没打穿你。"]``（受击组），两键**各自只存在于自己的组**；
2. **代码**：``_render_fire_burst`` 的单发"命中未穿"**v2.53 起恢复播报**（用户 2026-11-22
   拍板）—— 单管车 / 双管车的单发模式说「没打穿他。」；**弹夹/弹鼓车在爆发期间**
   （本梭 ``clip_capacity >= 2``）静默，只留 ``drop you_shot reason=single_hit_no_pen_burst``；
   ⛔ 不借受击键 ``blocked_plain``（我方走 ``you_shot.shot_blocked``，两键各自独立）；
3. **闸**（本文件）：我方路径渲染不出「没打穿你」，受击路径渲染不出「没打穿他」，
   两键都存在且非空；再用"记下取了哪些 ``(event_id, tier)``"的方式证明**走的是哪条键**。

| 闸 | 用例 |
|---|---|
| a) 两键都存在、都非空、文本逐字 | ``test_both_keys_exist_and_are_not_empty_in_both_sources`` |
| b) 各在自己的事件组（不串组） | ``test_each_key_lives_only_in_its_own_event_group`` |
| c) v2.36 的 ``single_hit`` / 「打上去没穿。」退役不回流 | ``test_the_v236_single_hit_tier_is_retired_and_does_not_flow_back`` |
| d) 数据层不串句（you_shot 无"你"句 / you_hit 无"他"句） | ``test_no_you_shot_line_ever_carries_the_victim_side_wording`` |
| e) 「没打穿他」全表只许出现在 you_shot 组 | ``test_the_own_side_wording_only_exists_in_the_you_shot_group`` |
| f) 端到端：**弹夹车**开炮未穿 → 不播 + ``drop reason=single_hit_no_pen_burst`` | ``test_clip_tank_own_shot_that_does_not_penetrate_is_exempt_but_logs_a_drop`` |
| f2) 端到端：**单管车**开炮未穿 → 播「没打穿他。」（v2.53 恢复） | ``test_single_barrel_own_shot_that_does_not_penetrate_is_spoken`` |
| g) 端到端：受击未穿 → 「没打穿你。」且只取 ``blocked_plain`` | ``test_incoming_blocked_shot_still_says_the_you_side_line`` |
| h) 全中零穿整梭不自作主张借用受击句 | ``test_all_hit_no_pen_clip_never_borrows_the_you_side_line`` |
| i) 黄金矩阵里两条路的句子都不串 | ``test_the_golden_matrix_never_crosses_the_two_wording_sides`` |

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import json

import phrase_matrix
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

PLUGIN_DIR = sdk_stub.PLUGIN_DIR
PHRASES_FILE = PLUGIN_DIR / "data" / "phrases.json"

ARENA = "arena-v240"
SOLO = "test:BlockedSolo240"   # 2.0s / 1 发（单管车：命中未穿**会播** shot_blocked，v2.53）
CLIP = "test:BlockedClip240"   # 2.0s / 4 发（弹夹车：爆发期间静默 → single_hit_no_pen_burst）
SLOW = "test:BlockedSlow240"   # 2.5s / 3 发（全中零穿走 clip_hit_no_pen）
TABLE = {
    SOLO: {"short_reload_s": 2.0, "clip_capacity": 1, "drum": False},
    # 短装填给 0.02：容量 4 的窗口 = 0.02×3 + 1.3 ≈ 1.36s，用例才能在同一段时钟里收口
    CLIP: {"short_reload_s": 0.02, "clip_capacity": 4, "drum": False},
    SLOW: {"short_reload_s": 2.5, "clip_capacity": 3, "drum": False},
}

OWN_LINE = "没打穿他。"
HIT_LINE = "没打穿你。"
RETIRED_LINE = "打上去没穿。"
RETIRED_TIER = "single_hit"


def _shipped_events() -> dict:
    return json.loads(PHRASES_FILE.read_text(encoding="utf-8"))["events"]


def _all_lines(events: dict):
    for event_id, tiers in events.items():
        for tier, lines in tiers.items():
            for line in lines:
                yield event_id, tier, line


class _RecordingBook(phrases_mod.PhraseBook):
    """真表（读 ``data/phrases.json``）+ 记下**取了哪些 ``(event_id, tier)``**。

    只旁路记录，取句结果一个字节都不改（``lines`` 原样转交父类）。
    """

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, str]] = []

    def lines(self, event_id: str, tier: str = "default") -> tuple[str, ...]:
        self.calls.append((event_id, tier))
        return super().lines(event_id, tier)


def _frame(seq, events, *, vehicle, alive=True):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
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

    def __init__(self, vehicle, *, book=None, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v240")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        if book is not None:
            kwargs["phrases"] = book
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.said: list[str | None] = []

    def event(self, event_id, payload=None):
        self.event_seq += 1
        return {"seq": self.event_seq, "id": event_id, "ts": 1000.0, "payload": payload or {}}

    def fired(self):
        """一条 ``you_fired``（mod v1.54：每开一发一条）。"""
        self.fire_idx += 1
        return self.event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg):
        """``dmg == 0`` = 命中未穿（中）；``dmg > 0`` = 穿。"""
        return self.event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, alive=True):
        self.frame_seq += 1
        text = self.arb.observe(_frame(self.frame_seq, events, vehicle=self.vehicle, alive=alive), now)
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]


# ============================================================ a) 两键存在且非空
def test_both_keys_exist_and_are_not_empty_in_both_sources():
    """``you_shot.shot_blocked`` 与 ``you_hit.blocked_plain`` 各一句，逐字锁死。"""
    assert phrases_mod.DEFAULT_PHRASES["you_shot"]["shot_blocked"] == (OWN_LINE,)
    assert phrases_mod.DEFAULT_PHRASES["you_hit"]["blocked_plain"] == (HIT_LINE,)

    shipped = _shipped_events()
    assert shipped["you_shot"]["shot_blocked"] == [OWN_LINE]
    assert shipped["you_hit"]["blocked_plain"] == [HIT_LINE]

    book = phrases_mod.PHRASE_BOOK
    assert book.lines("you_shot", "shot_blocked") == (OWN_LINE,)
    assert book.lines("you_hit", "blocked_plain") == (HIT_LINE,)
    # 非空 + 不是空白串（``_normalize_table`` 会把空白句丢掉，这里再钉一次）
    for lines in (book.lines("you_shot", "shot_blocked"), book.lines("you_hit", "blocked_plain")):
        assert lines and all(line.strip() for line in lines), lines
    # 两句必须真的不同 —— 同一个字面量就是"又串回去了"
    assert OWN_LINE != HIT_LINE
    assert HIT_LINE not in OWN_LINE and OWN_LINE not in HIT_LINE


# ============================================================ b) 不串组
def test_each_key_lives_only_in_its_own_event_group():
    """``shot_blocked`` 只许在 ``you_shot``（我方），``blocked_plain`` 只许在 ``you_hit``（受击）。"""
    shipped = _shipped_events()
    for source, events in (("shipped", shipped), ("builtin", phrases_mod.DEFAULT_PHRASES)):
        assert "shot_blocked" in events["you_shot"], source
        assert "shot_blocked" not in events["you_hit"], source
        assert "blocked_plain" in events["you_hit"], source
        assert "blocked_plain" not in events["you_shot"], source

        own_owners = {event_id for event_id, tiers in events.items() if "shot_blocked" in tiers}
        hit_owners = {event_id for event_id, tiers in events.items() if "blocked_plain" in tiers}
        assert own_owners == {"you_shot"}, (source, own_owners)
        assert hit_owners == {"you_hit"}, (source, hit_owners)


# ============================================================ c) 旧档退役
def test_the_v236_single_hit_tier_is_retired_and_does_not_flow_back():
    """v2.36 的 ``single_hit`` 与「打上去没穿。」一起退役（换键不换语义）。"""
    shipped = _shipped_events()
    assert RETIRED_TIER not in shipped["you_shot"]
    assert RETIRED_TIER not in phrases_mod.DEFAULT_PHRASES["you_shot"]
    assert RETIRED_TIER not in phrases_mod.PHRASE_BOOK.tiers("you_shot")
    for source, events in (("shipped", shipped), ("builtin", phrases_mod.DEFAULT_PHRASES)):
        offenders = [line for _, _, line in _all_lines(events) if RETIRED_LINE in line]
        assert offenders == [], (source, offenders)


# ============================================================ d) 数据层不串句
def test_no_you_shot_line_ever_carries_the_victim_side_wording():
    """我方组任何一档都不许出现受击句的"没打穿你"；受击组任何一档都不许出现"没打穿他"。"""
    for source, events in (("shipped", _shipped_events()), ("builtin", phrases_mod.DEFAULT_PHRASES)):
        for event_id, tier, line in _all_lines(events):
            if event_id == "you_shot":
                assert "没打穿你" not in line, (source, event_id, tier, line)
            if event_id == "you_hit":
                assert "没打穿他" not in line, (source, event_id, tier, line)


# ============================================================ e) 我方句只在我方组
def test_the_own_side_wording_only_exists_in_the_you_shot_group():
    """「没打穿他。」全表唯一归宿是 ``you_shot``；「没打穿你。」唯一归宿是 ``you_hit``。"""
    for source, events in (("shipped", _shipped_events()), ("builtin", phrases_mod.DEFAULT_PHRASES)):
        own = {event_id for event_id, _tier, line in _all_lines(events) if OWN_LINE in line}
        hit = {event_id for event_id, _tier, line in _all_lines(events) if HIT_LINE in line}
        assert own == {"you_shot"}, (source, own)
        assert hit == {"you_hit"}, (source, hit)


# ============================================================ f) 我方开炮未穿
def test_clip_tank_own_shot_that_does_not_penetrate_is_exempt_but_logs_a_drop():
    """**弹夹车**（容量 4）单发 + 一发 ``dmg == 0`` → 爆发期间**不播**（v2.53），但留一行 drop。

    v2.43～v2.52 是"所有单发未穿都不播"；v2.53 只豁免**弹夹/弹鼓车**（本梭 ``clip_capacity >= 2``），
    改留 ``drop you_shot reason=single_hit_no_pen_burst``（和"没这句"区分开）。
    受击键 ``blocked_plain`` 仍然一次都没被问到。
    """
    book = _RecordingBook()
    d = _Drive(CLIP, book=book)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.1, [d.shot(701, 0)]) is None
    assert d.step(1.8) is None
    assert d.speak() == [], d.speak()
    records = [rec.split(": ", 1)[1] if ": " in rec else rec for rec in d.log.records]
    drops = [line for line in records if "reason=single_hit_no_pen_burst" in line]
    assert drops, records
    assert drops[0].startswith("drop you_shot "), drops
    # 不许再落到"旧的不播原因"上（两个 reason 前缀相同，必须显式排掉）
    assert not [line for line in records
                if "reason=single_hit_no_pen " in line or line.rstrip().endswith("reason=single_hit_no_pen")], records
    assert ("you_shot", "shot_blocked") not in book.calls, book.calls
    assert ("you_hit", "blocked_plain") not in book.calls, book.calls


def test_single_barrel_own_shot_that_does_not_penetrate_is_spoken():
    """**单管车**（容量 1）同 payload → 恢复播报「没打穿他。」（v2.53 产品口径）。"""
    book = _RecordingBook()
    d = _Drive(SOLO, book=book)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.1, [d.shot(701, 0)]) is None
    assert d.step(2.0) == OWN_LINE, d.said
    assert ("you_shot", "shot_blocked") in book.calls, book.calls
    assert ("you_hit", "blocked_plain") not in book.calls, book.calls
    records = [rec.split(": ", 1)[1] if ": " in rec else rec for rec in d.log.records]
    assert not [line for line in records if "reason=single_hit_no_pen" in line], records


# ============================================================ g) 受击未穿（不动）
def test_incoming_blocked_shot_still_says_the_you_side_line():
    """``you_hit.blocked == true`` → 仍然是「没打穿你。」，且**只**取了 ``blocked_plain``。"""
    book = _RecordingBook()
    d = _Drive(SOLO, book=book, hit_reaction_enabled=True)
    hit = d.event("you_hit", {"blocked": True})
    assert d.step(0.0, [hit]) == HIT_LINE
    assert ("you_hit", "blocked_plain") in book.calls, book.calls
    assert ("you_shot", "shot_blocked") not in book.calls, book.calls


# ============================================================ h) 全中零穿
def test_all_hit_no_pen_clip_never_borrows_the_you_side_line():
    """三发全中零穿仍说整梭句「三中零穿，全跳开了……」，不自作主张改说受击句。"""
    book = _RecordingBook()
    d = _Drive(SLOW, book=book)
    for moment in (0.0, 2.5, 5.0):
        assert d.step(moment, [d.fired()]) is None
    assert d.step(5.1, [d.shot(801, 0)]) is None
    assert d.step(5.2, [d.shot(801, 0)]) is None
    assert d.step(5.3, [d.shot(801, 0)]) is None
    assert d.step(6.1) == "三发三中零穿，全跳开了……"
    assert HIT_LINE not in "".join(d.speak())
    assert ("you_hit", "blocked_plain") not in book.calls, book.calls


# ============================================================ i) 黄金矩阵
def test_the_golden_matrix_never_crosses_the_two_wording_sides():
    """整份话术矩阵：``you_shot`` 的行不许出"你"句，``you_hit`` 的行不许出"他"句。"""
    rendered = phrase_matrix.render_matrix(arbiter_mod, state_reader)
    for case in phrase_matrix.CASES:
        text = rendered.get(case["name"])
        if not text:
            continue
        if case["event"] == "you_shot":
            assert "没打穿你" not in text, (case["name"], text)
        if case["event"] == "you_hit":
            assert "没打穿他" not in text, (case["name"], text)
    # v2.53：单发未穿恢复播报（矩阵里这条 payload 没有 clip_capacity → 按单管车处理）
    assert rendered["you_shot|blocked_single"] == OWN_LINE
    assert rendered["you_hit|blocked"] == "弹开了，没打穿你。"
