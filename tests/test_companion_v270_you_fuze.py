"""v2.70：新增 ``you_fuze`` 话术（Vz.63P 引信换弹）。

任务书（2026-11-24）口径，逐条落成用例：

| 约束 | 用例 |
|---|---|
| ``kind=damage`` → 「引信换了，下一发更疼。」 | ``test_damage_kind_says_the_exact_line`` |
| ``kind=pen`` → 「上一发没穿，这发加穿深。」 | ``test_pen_kind_says_the_exact_line`` |
| 表外 ``kind`` 不播、不报错（也不大小写归一） | ``test_unknown_kind_is_silent_and_never_raises`` |
| 同类冷却 15 秒（两种 kind 共用一条，按 event id 判） | ``test_same_type_cooldown_is_fifteen_seconds`` |
| 每局 6 句封顶 + 到顶静默 + 整局只一行 ``fuze cap hit`` | ``test_six_lines_per_battle_then_silent`` |
| 封顶按**局**算（换局归零）、只按**说出口**计数 | ``test_cap_is_per_battle`` / ``test_cap_only_counts_spoken_lines`` |
| 与 ``you_assisted`` 同档 25、低于击杀/死亡 | ``test_priority_level_and_cooldown_match_the_contract`` |
| ⛔ 不新增队列语义（不进 ``DEFERRABLE`` / ``LATEST_WINS``） | 同上 |
| ``value`` 原样整数、**不进台词**（两句都零数字） | ``test_value_is_never_spoken`` |
| 两份话术源（内置表 + ``phrases.json``）逐字一致 | ``test_both_phrase_sources_carry_the_final_wording`` |
"""

from __future__ import annotations

import json

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

FUZE = arbiter_mod.FUZE_EVENT_ID
DAMAGE_LINE = "引信换了，下一发更疼。"
PEN_LINE = "上一发没穿，这发加穿深。"
# 文案的**权威副本**：任务书表格逐字照抄（⛔ 不许在别处再抄一遍别的写法）。
EXPECTED_LINES = {"damage": (DAMAGE_LINE,), "pen": (PEN_LINE,)}


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, template: str, *args: object) -> None:
        self.lines.append(template % args if args else template)

    def warning(self, template: str, *args: object) -> None:
        self.lines.append("WARN " + (template % args if args else template))


def _event(seq: int, payload: dict | None = None) -> dict:
    return {"seq": seq, "id": FUZE, "ts": 1000.0, "payload": payload or {}}


def _frame(events: tuple[dict, ...] = (), *, seq: int = 1, arena: str = "arena-v270") -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena,
        me={"vehicle_name": "WZ-219", "health_ratio": 0.8, "alive": True},
        events=tuple(events),
    )


def _arb(log: _Log) -> object:
    """真冷却表（``TYPE_COOLDOWN_S`` 里的 15 秒）—— 本单的密度闸就是要被验证的东西。"""
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=log)


# ============================================================ ① 两句定稿文案
def test_damage_kind_says_the_exact_line():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"kind": "damage", "value": 420}),)), 0.0)

    assert said == DAMAGE_LINE, said
    assert any(line.startswith('speak you_fuze level=warning text="' + DAMAGE_LINE) for line in log.lines), log.lines


def test_pen_kind_says_the_exact_line():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"kind": "pen", "value": 18}),)), 0.0)

    assert said == PEN_LINE, said
    assert any(line.startswith('speak you_fuze level=warning text="' + PEN_LINE) for line in log.lines), log.lines


# ============================================================ ② 表外 kind 静默
@pytest.mark.parametrize(
    "payload",
    [
        {},                              # 缺键
        {"kind": ""},                    # 空串
        {"kind": "armor"},               # 别的值
        {"kind": "Damage"},              # 大小写变体**也不认**（严格按任务书）
        {"kind": " damage "},            # 带空格也不认（不做归一）
        {"kind": 5},                     # 数字
        {"kind": True},                  # 布尔（bool 是 int 子类，单独钉）
        {"kind": None},                  # null
    ],
)
def test_unknown_kind_is_silent_and_never_raises(payload):
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, payload),)), 0.0)

    assert said is None, said
    assert any(line.startswith("drop you_fuze reason=unknown_kind(") for line in log.lines), log.lines
    # ⛔ "不报错"：没有任何 WARNING/异常，只有一行 INFO 级 drop
    assert not any(line.startswith("WARN ") for line in log.lines), log.lines


def test_value_must_not_gate_the_line():
    """``value`` 不参与判据：脏类型也照说（⛔ 不解释单位、不换算、不拿它选句）。"""
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"kind": "damage", "value": "8"}),)), 0.0)

    assert said == DAMAGE_LINE, said


# ============================================================ ③ 同类 15 秒冷却
def test_same_type_cooldown_is_fifteen_seconds():
    log = _Log()
    arb = _arb(log)

    assert arb.observe(_frame((_event(1, {"kind": "damage", "value": 1}),)), 0.0) == DAMAGE_LINE
    # 14.9 秒：还在同类冷却里 —— 换成 pen 也是**同一个 id 的冷却**，一起丢。
    assert arb.observe(_frame((_event(2, {"kind": "pen", "value": 2}),), seq=2), 14.9) is None
    assert any("drop you_fuze reason=type_cooldown" in line for line in log.lines), log.lines
    # 满 15.0 秒：照说
    assert arb.observe(_frame((_event(3, {"kind": "pen", "value": 3}),), seq=3), 15.0) == PEN_LINE


# ============================================================ ④ 每局 6 句封顶
def test_six_lines_per_battle_then_silent():
    log = _Log()
    arb = _arb(log)

    said = [
        arb.observe(
            _frame((_event(index + 1, {"kind": "damage" if index % 2 == 0 else "pen", "value": index}),),
                   seq=index + 1),
            15.0 * index,
        )
        for index in range(8)
    ]

    assert said[:6] == [DAMAGE_LINE, PEN_LINE, DAMAGE_LINE, PEN_LINE, DAMAGE_LINE, PEN_LINE], said
    assert said[6:] == [None, None], said
    assert [line for line in log.lines if line == "fuze cap hit"] == ["fuze cap hit"], log.lines
    assert any(line.startswith("drop you_fuze reason=fuze_cap") for line in log.lines), log.lines


def test_cap_is_per_battle():
    log = _Log()
    arb = _arb(log)
    for index in range(6):
        assert arb.observe(
            _frame((_event(index + 1, {"kind": "damage", "value": index}),), seq=index + 1),
            15.0 * index,
        ) == DAMAGE_LINE
    assert arb.observe(_frame((_event(7, {"kind": "pen", "value": 7}),), seq=7), 90.0) is None

    # 换局（arena 变化 → ``_reset``）：6 句额度重新给，封顶日志锁也打开。
    said = arb.observe(
        _frame((_event(90, {"kind": "pen", "value": 9}),), seq=90, arena="arena-v270-b"),
        120.0,
    )

    assert said == PEN_LINE, said
    assert arb._fuze_count == 1


def test_cap_only_counts_spoken_lines():
    """额度绑在**说出口**上：被同类冷却挡下的候选不烧额度。"""
    log = _Log()
    arb = _arb(log)

    assert arb.observe(_frame((_event(1, {"kind": "damage", "value": 1}),)), 0.0) == DAMAGE_LINE
    for index in range(3):
        assert arb.observe(
            _frame((_event(2 + index, {"kind": "pen", "value": 2}),), seq=2 + index),
            1.0 + index,
        ) is None

    assert arb._fuze_count == 1


# ============================================================ ⑤ 优先级 / 队列语义
def test_priority_level_and_cooldown_match_the_contract():
    assert arbiter_mod.EVENT_LEVELS[FUZE] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.PRIORITY[FUZE] == 25
    assert arbiter_mod.PRIORITY[FUZE] == arbiter_mod.PRIORITY["you_assisted"]
    # 低于击杀/死亡类（"25 附近、低于击杀/死亡"）
    assert arbiter_mod.PRIORITY[FUZE] < arbiter_mod.PRIORITY["you_killed"]
    assert arbiter_mod.PRIORITY[FUZE] < arbiter_mod.PRIORITY["you_died"]
    assert arbiter_mod.TYPE_COOLDOWN_S[FUZE] == 15.0
    assert arbiter_mod.FUZE_MAX_PER_BATTLE == 6
    # ⛔ 不新增队列语义：它不是 mod 的派生事件，也不进排队/只留最新两张表。
    assert FUZE not in arbiter_mod.DERIVED_EVENT_IDS
    assert FUZE not in arbiter_mod.DEFERRABLE
    assert FUZE not in arbiter_mod.LATEST_WINS


def test_other_events_are_untouched():
    """只加这一条：受击/协助/击杀的优先级与冷却一个字节都没动。"""
    assert arbiter_mod.PRIORITY["you_assisted"] == 25
    assert arbiter_mod.PRIORITY["you_killed"] == 34
    assert arbiter_mod.PRIORITY["you_died"] == 50
    assert arbiter_mod.TYPE_COOLDOWN_S["you_assisted"] == 15.0
    assert arbiter_mod.TYPE_COOLDOWN_S["battle_start"] == 20.0
    assert arbiter_mod.EVENT_LEVELS["you_killed"] == arbiter_mod.LEVEL_CRITICAL


# ============================================================ ⑥ value / 文案源
def test_value_is_never_spoken():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"kind": "damage", "value": 987654}),)), 0.0)

    assert said == DAMAGE_LINE
    assert "987654" not in said
    assert not any(char.isdigit() for char in said), said


def test_both_phrase_sources_carry_the_final_wording():
    assert phrases_mod.DEFAULT_PHRASES["you_fuze"] == EXPECTED_LINES
    shipped = json.loads((sdk_stub.PLUGIN_DIR / "data" / "phrases.json").read_text(encoding="utf-8"))
    assert shipped["events"]["you_fuze"] == {
        kind: list(lines) for kind, lines in EXPECTED_LINES.items()
    }
    # 逐档取句也必须是这两句（外置表加载成功的生产路径）
    for kind, lines in EXPECTED_LINES.items():
        assert phrases_mod.PHRASE_BOOK.lines("you_fuze", kind) == lines
