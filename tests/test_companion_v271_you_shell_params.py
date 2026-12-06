"""v2.71：新增 ``you_shell_params`` 话术（Pz.70-120 校炮系统）。

任务书（2026-11-28）口径，逐条落成用例：

| 约束 | 用例 |
|---|---|
| ``to=straight_armor`` → 「切常规了，专打垂直装甲。」 | ``test_straight_armor_render`` |
| ``to=angled_armor`` → 「校炮了，专打倾斜装甲。」 | ``test_angled_armor_render`` |
| ``to=screen`` → 「校炮了，能啃间隙装甲。」 | ``test_screen_render`` |
| ``to=noscreen`` → 「切常规了，打不带间隙的。」 | ``test_noscreen_render`` |
| ``to`` 空串 / 表外值 → 不播、不报错（不做大小写归一） | ``test_unknown_to_is_silent_and_never_raises`` |
| ``from == to`` → 忽略（不播、不报错） | ``test_same_subtype_is_silent`` |
| ``from`` 缺失 / 脏值 → 不影响选句 | ``test_from_is_only_used_for_same_state`` |
| 同类冷却 15 秒（四个 subtype 共用一条，按 event id 判） | ``test_same_type_cooldown_is_fifteen_seconds`` |
| 每局 6 句封顶 + 到顶静默 + 整局只一行 ``shell_params cap hit`` | ``test_six_lines_per_battle_then_silent`` |
| 封顶按**局**算（换局归零）、只按**说出口**计数 | ``test_cap_is_per_battle`` / ``test_cap_only_counts_spoken_lines`` |
| 与 ``mode_switched`` / ``mech_boost`` 同级 15、低于击杀/死亡 | ``test_priority_level_and_cooldown_match_the_contract`` |
| ⛔ 不新增队列语义（不进 ``DEFERRABLE`` / ``LATEST_WINS``） | 同上 |
| 两个 subtype 原样字符串、**一个都不进台词** | ``test_subtypes_are_never_spoken`` |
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

SHELL = arbiter_mod.SHELL_PARAMS_EVENT_ID
STRAIGHT_LINE = "切常规了，专打垂直装甲。"
ANGLED_LINE = "校炮了，专打倾斜装甲。"
SCREEN_LINE = "校炮了，能啃间隙装甲。"
NOSCREEN_LINE = "切常规了，打不带间隙的。"
# 文案的**权威副本**：任务书表格逐字照抄（⛔ 不许在别处再抄一遍别的写法）。
EXPECTED_LINES: dict[str, str] = {
    "straight_armor": STRAIGHT_LINE,
    "angled_armor": ANGLED_LINE,
    "screen": SCREEN_LINE,
    "noscreen": NOSCREEN_LINE,
}


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, template: str, *args: object) -> None:
        self.lines.append(template % args if args else template)

    def warning(self, template: str, *args: object) -> None:
        self.lines.append("WARN " + (template % args if args else template))


def _event(seq: int, payload: dict | None = None) -> dict:
    return {"seq": seq, "id": SHELL, "ts": 1000.0, "payload": payload or {}}


def _frame(events: tuple[dict, ...] = (), *, seq: int = 1, arena: str = "arena-v271") -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena,
        me={"vehicle_name": "Pz.70-120", "health_ratio": 0.8, "alive": True},
        events=tuple(events),
    )


def _arb(log: _Log) -> object:
    """真冷却表（``TYPE_COOLDOWN_S`` 里的 15 秒）—— 本单的密度闸就是要被验证的东西。"""
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=log)


# ============================================================ ① 四句定稿文案
def test_straight_armor_render():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"from": "noscreen", "to": "straight_armor"}),)), 0.0)

    assert said == STRAIGHT_LINE, said
    assert any(line.startswith('speak you_shell_params level=warning text="' + STRAIGHT_LINE) for line in log.lines), (
        log.lines
    )


def test_angled_armor_render():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"from": "noscreen", "to": "angled_armor"}),)), 0.0)

    assert said == ANGLED_LINE, said


def test_screen_render():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"from": "angled_armor", "to": "screen"}),)), 0.0)

    assert said == SCREEN_LINE, said


def test_noscreen_render():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"from": "screen", "to": "noscreen"}),)), 0.0)

    assert said == NOSCREEN_LINE, said


def test_the_four_lines_are_the_shipped_four():
    """四句必须**恰好**是任务书那四句：少一句 / 多一句 / 换一句都算改台词。"""
    assert arbiter_mod.SHELL_PARAMS_SUBTYPES == ("straight_armor", "angled_armor", "screen", "noscreen")
    assert phrases_mod.DEFAULT_PHRASES[SHELL] == {
        subtype: (line,) for subtype, line in EXPECTED_LINES.items()
    }


# ============================================================ ② 表外 to 静默
@pytest.mark.parametrize(
    "payload",
    [
        {},                              # 缺键
        {"to": ""},                      # 空串（任务书明写：忽略）
        {"to": "armor"},                 # 别的值
        {"to": "Screen"},                # 大小写变体**也不认**（严格按任务书：原样字符串）
        {"to": " screen "},              # 带空格也不认（不做归一）
        {"to": "straight"},              # 前缀不算
        {"to": 5},                       # 数字
        {"to": True},                    # 布尔（bool 是 int 子类，单独钉）
        {"to": None},                    # null
        {"from": "screen"},              # 只有 from、没有 to
    ],
)
def test_unknown_to_is_silent_and_never_raises(payload):
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, payload),)), 0.0)

    assert said is None, said
    assert any(line.startswith("drop you_shell_params reason=unknown_subtype(") for line in log.lines), log.lines
    # ⛔ "不报错"：没有任何 WARNING/异常，只有一行 INFO 级 drop
    assert not any(line.startswith("WARN ") for line in log.lines), log.lines


# ============================================================ ③ from == to 静默
def test_same_subtype_is_silent():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"from": "screen", "to": "screen"}),)), 0.0)

    assert said is None, said
    assert any("drop you_shell_params reason=same_subtype" in line for line in log.lines), log.lines
    assert not any(line.startswith("WARN ") for line in log.lines), log.lines
    # 没开口就不烧额度
    assert arb._shell_params_count == 0
    # ⛔ 同态事件不许打封顶日志（它根本不该开口）
    assert "shell_params cap hit" not in log.lines, log.lines


@pytest.mark.parametrize(
    "payload",
    [
        {"to": "screen"},                          # from 缺键 → 照说
        {"from": None, "to": "screen"},            # from 是 null → 照说
        {"from": 3, "to": "screen"},               # from 是数字 → 照说
        {"from": "", "to": "screen"},              # from 是空串 → 照说
        {"from": "Screen", "to": "screen"},        # 大小写不同 → 不算同态（原样比对）
    ],
)
def test_from_is_only_used_for_same_state(payload):
    """``from`` 只用于同态去重：脏值 / 缺键一律照说，⛔ 不拿它当选句判据。"""
    log = _Log()
    arb = _arb(log)

    assert arb.observe(_frame((_event(1, payload),)), 0.0) == SCREEN_LINE


def test_same_subtype_wins_over_cap_reason():
    """封顶之后再来同态事件：原因仍是 ``same_subtype``，不是 ``shell_params_cap``。"""
    log = _Log()
    arb = _arb(log)
    for index in range(6):
        assert arb.observe(
            _frame((_event(index + 1, {"from": "noscreen", "to": "screen"}),), seq=index + 1),
            15.0 * index,
        ) == SCREEN_LINE
    assert arb.observe(_frame((_event(9, {"from": "screen", "to": "screen"}),), seq=9), 120.0) is None

    assert any("reason=same_subtype" in line for line in log.lines), log.lines
    assert not any("reason=shell_params_cap" in line for line in log.lines), log.lines


# ============================================================ ④ 同类 15 秒冷却
def test_same_type_cooldown_is_fifteen_seconds():
    log = _Log()
    arb = _arb(log)

    assert arb.observe(_frame((_event(1, {"from": "noscreen", "to": "screen"}),)), 0.0) == SCREEN_LINE
    # 14.9 秒：还在同类冷却里 —— 换成别的 subtype 也是**同一个 id 的冷却**，一起丢。
    assert arb.observe(_frame((_event(2, {"from": "screen", "to": "noscreen"}),), seq=2), 14.9) is None
    assert any("drop you_shell_params reason=type_cooldown" in line for line in log.lines), log.lines
    # 满 15.0 秒：照说
    assert arb.observe(_frame((_event(3, {"from": "noscreen", "to": "straight_armor"}),), seq=3), 15.0) == STRAIGHT_LINE


# ============================================================ ⑤ 每局 6 句封顶
def test_six_lines_per_battle_then_silent():
    log = _Log()
    arb = _arb(log)
    rotation = ("straight_armor", "angled_armor", "screen", "noscreen")

    said = [
        arb.observe(
            _frame(
                # ``from`` 取上一种 subtype，保证每一格都不是同态（``from == to`` 会被忽略）。
                (_event(index + 1, {"from": rotation[(index - 1) % 4], "to": rotation[index % 4]}),),
                seq=index + 1,
            ),
            15.0 * index,
        )
        for index in range(8)
    ]

    assert said[:6] == [EXPECTED_LINES[rotation[index % 4]] for index in range(6)], said
    assert said[6:] == [None, None], said
    assert [line for line in log.lines if line == "shell_params cap hit"] == ["shell_params cap hit"], log.lines
    assert any(line.startswith("drop you_shell_params reason=shell_params_cap") for line in log.lines), log.lines


def test_cap_is_per_battle():
    log = _Log()
    arb = _arb(log)
    for index in range(6):
        assert arb.observe(
            _frame((_event(index + 1, {"from": "noscreen", "to": "screen"}),), seq=index + 1),
            15.0 * index,
        ) == SCREEN_LINE
    assert arb.observe(_frame((_event(7, {"from": "noscreen", "to": "angled_armor"}),), seq=7), 90.0) is None

    # 换局（arena 变化 → ``_clear_derived``）：6 句额度重新给，封顶日志锁也打开。
    said = arb.observe(
        _frame((_event(90, {"from": "noscreen", "to": "angled_armor"}),), seq=90, arena="arena-v271-b"),
        120.0,
    )

    assert said == ANGLED_LINE, said
    assert arb._shell_params_count == 1


def test_cap_only_counts_spoken_lines():
    """额度绑在**说出口**上：被同类冷却挡下的候选不烧额度。"""
    log = _Log()
    arb = _arb(log)

    assert arb.observe(_frame((_event(1, {"from": "noscreen", "to": "screen"}),)), 0.0) == SCREEN_LINE
    for index in range(3):
        assert arb.observe(
            _frame((_event(2 + index, {"from": "screen", "to": "noscreen"}),), seq=2 + index),
            1.0 + index,
        ) is None

    assert arb._shell_params_count == 1


# ============================================================ ⑥ 优先级 / 队列语义
def test_priority_level_and_cooldown_match_the_contract():
    assert arbiter_mod.EVENT_LEVELS[SHELL] == arbiter_mod.LEVEL_WARNING
    # 任务书 见设计文档：放在模式切换那一档（与 mech_switch / mode_switched 同级）
    assert arbiter_mod.PRIORITY[SHELL] == 15
    assert arbiter_mod.PRIORITY[SHELL] == arbiter_mod.PRIORITY["mode_switched"]
    assert arbiter_mod.PRIORITY[SHELL] == arbiter_mod.PRIORITY["mech_boost"]
    # 低于击杀 / 死亡
    assert arbiter_mod.PRIORITY[SHELL] < arbiter_mod.PRIORITY["you_killed"]
    assert arbiter_mod.PRIORITY[SHELL] < arbiter_mod.PRIORITY["you_died"]
    assert arbiter_mod.TYPE_COOLDOWN_S[SHELL] == 15.0
    assert arbiter_mod.SHELL_PARAMS_MAX_PER_BATTLE == 6
    # ⛔ 不新增队列语义：它不是派生事件，也不进排队 / 只留最新两张表。
    assert SHELL not in arbiter_mod.DERIVED_EVENT_IDS
    assert SHELL not in arbiter_mod.DEFERRABLE
    assert SHELL not in arbiter_mod.LATEST_WINS


def test_other_events_are_untouched():
    """只加这一条：模式切换 / 击杀 / 阵亡的档位、优先级与冷却一个字节都没动。"""
    assert arbiter_mod.PRIORITY["mode_switched"] == 15
    assert arbiter_mod.PRIORITY["mech_boost"] == 15
    assert arbiter_mod.PRIORITY["you_killed"] == 34
    assert arbiter_mod.PRIORITY["you_died"] == 50
    assert arbiter_mod.TYPE_COOLDOWN_S["mode_switched"] == 20.0
    assert arbiter_mod.TYPE_COOLDOWN_S["you_killed"] == 4.0
    assert arbiter_mod.EVENT_LEVELS["you_killed"] == arbiter_mod.LEVEL_CRITICAL


# ============================================================ ⑦ subtype 不进台词
def test_subtypes_are_never_spoken():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1, {"from": "noscreen", "to": "straight_armor"}),)), 0.0)

    assert said == STRAIGHT_LINE
    # 台词里既没有 subtype 原文，也没有任何数字
    for subtype in arbiter_mod.SHELL_PARAMS_SUBTYPES:
        assert subtype not in said, said
    assert "_" not in said, said
    assert not any(char.isdigit() for char in said), said


def test_payload_whitelist_carries_from_and_to():
    """``from`` / ``to`` 必须过白名单（渲染层靠它们选句）；其它键照旧被丢。"""
    allowed = arbiter_mod._allowed_payload(
        {"from": "screen", "to": "noscreen", "attacker": "enemy", "attacker_vehicle": "T-62"}
    )

    assert allowed == {"from": "screen", "to": "noscreen"}, allowed


# ============================================================ ⑧ 文案源
def test_both_phrase_sources_carry_the_final_wording():
    assert phrases_mod.DEFAULT_PHRASES[SHELL] == {
        subtype: (line,) for subtype, line in EXPECTED_LINES.items()
    }
    shipped = json.loads((sdk_stub.PLUGIN_DIR / "data" / "phrases.json").read_text(encoding="utf-8"))
    assert shipped["events"][SHELL] == {
        subtype: [line] for subtype, line in EXPECTED_LINES.items()
    }
    # 逐档取句也必须是这四句（外置表加载成功的生产路径）
    for subtype, line in EXPECTED_LINES.items():
        assert phrases_mod.PHRASE_BOOK.lines(SHELL, subtype) == (line,)
