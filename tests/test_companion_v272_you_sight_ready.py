"""v2.72：新增 ``you_sight_ready`` 话术（WZ-219「红外搜索与跟踪系统」就绪）。

任务书（2026-11-28）口径，逐条落成用例：

| 约束 | 用例 |
|---|---|
| 空 payload `{}` → 「红外搜索就绪，随时能开。」 | ``test_ready_line_is_spoken`` |
| 同类冷却 5 秒（4.9 s 被拦、5.0 s 照说） | ``test_same_type_cooldown_is_five_seconds`` |
| 每局 6 句封顶 + 到顶静默 + 整局只一行 ``sight_ready cap hit`` | ``test_six_lines_per_battle_then_silent`` |
| 封顶按**局**算（换局归零）、只按**说出口**计数 | ``test_cap_is_per_battle`` / ``test_cap_only_counts_spoken_lines`` |
| 封顶日志只打一次 | ``test_cap_hit_is_logged_only_once`` |
| 档位 info / 档内 9（`idle_company` 之上、`you_shot` 之下）/ 5 s / 6 句 | ``test_level_priority_and_density_match_the_contract`` |
| ⛔ 不打断 critical（同帧 critical 优先，且不进 `DEFERRABLE` / `LATEST_WINS`） | ``test_critical_wins_the_same_frame`` |
| info 档被拦**直接丢**（不排队） | ``test_info_idle_gate_drops_instead_of_queueing`` |
| 只播"就绪"：文案与官方机制名对齐，⛔ 不写"扫描"、零数字 | ``test_wording_matches_the_official_mechanism_name`` |
| payload 就是空的（白名单不为它加键，也绝不因"没字段"闭嘴） | ``test_payload_stays_empty_by_protocol`` |
| 同一 seq 重复投递只算一次（插件侧幂等） | ``test_same_seq_redelivery_speaks_once`` |
| 两份话术源（内置表 + ``phrases.json``）逐字一致 | ``test_both_phrase_sources_carry_the_final_wording`` |
| 只加这一条：其它事件的优先级 / 冷却一个字节没动 | ``test_other_events_are_untouched`` |
"""

from __future__ import annotations

import json

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

SIGHT = arbiter_mod.SIGHT_READY_EVENT_ID
READY_LINE = "红外搜索就绪，随时能开。"


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, template: str, *args: object) -> None:
        self.lines.append(template % args if args else template)

    def warning(self, template: str, *args: object) -> None:
        self.lines.append("WARN " + (template % args if args else template))


def _event(seq: int, payload: dict | None = None) -> dict:
    """mod 侧这一条就发空 payload ``{}``（协议形状），这里默认就是它。"""
    return {"seq": seq, "id": SIGHT, "ts": 1000.0, "payload": {} if payload is None else payload}


def _frame(
    events: tuple[dict, ...] = (),
    *,
    seq: int = 1,
    arena: str = "arena-v272",
    me: dict | None = None,
) -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena,
        me={"vehicle_name": "WZ219", "health_ratio": 0.8, "alive": True} if me is None else me,
        events=tuple(events),
    )


def _arb(log: _Log, **options: object) -> object:
    """真冷却表（``TYPE_COOLDOWN_S`` 里的 5 秒）—— 本单的密度闸就是要被验证的东西。"""
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=log, **options)


# ============================================================ ① 那句话
def test_ready_line_is_spoken():
    log = _Log()
    arb = _arb(log)

    said = arb.observe(_frame((_event(1),)), 0.0)

    assert said == READY_LINE, said
    assert any(line.startswith('speak you_sight_ready level=info text="' + READY_LINE) for line in log.lines), (
        log.lines
    )
    # "就绪"是 info 档：通道层 priority 只能是 10（跨档数字唯一来源 LEVEL_PRIORITY）。
    assert arb.last_cue is not None
    assert arb.last_cue.level == arbiter_mod.LEVEL_INFO
    assert arb.last_cue.priority == 10


def test_wording_matches_the_official_mechanism_name():
    """⛔ 只播"就绪"、与官方机制名对齐：不许改写成"扫描"，也不带任何数字。"""
    assert READY_LINE == phrases_mod.DEFAULT_PHRASES[SIGHT]["default"][0]
    assert "红外搜索" in READY_LINE
    assert "扫描" not in READY_LINE
    assert not any(char.isdigit() for char in READY_LINE), READY_LINE
    assert READY_LINE.endswith("。")
    # 只有一句：不许静默偷偷加变体（多句会按 `_said_counts` 轮换，等于改产品口径）。
    assert phrases_mod.DEFAULT_PHRASES[SIGHT] == {"default": (READY_LINE,)}


# ============================================================ ② 同类 5 秒冷却
def test_same_type_cooldown_is_five_seconds():
    log = _Log()
    arb = _arb(log)

    assert arb.observe(_frame((_event(1),)), 0.0) == READY_LINE
    # 4.9 秒：还在同类冷却里（按 event id 判，跟 payload 无关）
    assert arb.observe(_frame((_event(2),), seq=2), 4.9) is None
    assert any("drop you_sight_ready reason=type_cooldown" in line for line in log.lines), log.lines
    # 满 5.0 秒：照说
    assert arb.observe(_frame((_event(3),), seq=3), 5.0) == READY_LINE


# ============================================================ ③ 每局 6 句封顶
def test_six_lines_per_battle_then_silent():
    log = _Log()
    arb = _arb(log)

    said = [arb.observe(_frame((_event(index + 1),), seq=index + 1), 10.0 * index) for index in range(8)]

    assert said[:6] == [READY_LINE] * 6, said
    assert said[6:] == [None, None], said
    assert [line for line in log.lines if line == "sight_ready cap hit"] == ["sight_ready cap hit"], log.lines
    assert any("drop you_sight_ready reason=sight_ready_cap" in line for line in log.lines), log.lines


def test_cap_is_per_battle():
    log = _Log()
    arb = _arb(log)
    for index in range(6):
        assert arb.observe(_frame((_event(index + 1),), seq=index + 1), 10.0 * index) == READY_LINE
    assert arb.observe(_frame((_event(7),), seq=7), 70.0) is None

    # 换局（arena 变化 → ``_clear_derived``）：6 句额度重新给，封顶日志锁也打开。
    said = arb.observe(_frame((_event(90),), seq=90, arena="arena-v272-b"), 80.0)

    assert said == READY_LINE, said
    assert arb._sight_ready_count == 1
    assert arb._sight_ready_cap_logged is False


def test_cap_only_counts_spoken_lines():
    """额度绑在**说出口**上：被同类冷却挡下的候选不烧额度。"""
    log = _Log()
    arb = _arb(log)

    assert arb.observe(_frame((_event(1),)), 0.0) == READY_LINE
    for index in range(3):
        assert arb.observe(_frame((_event(2 + index),), seq=2 + index), 1.0 + index) is None

    assert arb._sight_ready_count == 1


def test_cap_hit_is_logged_only_once():
    log = _Log()
    arb = _arb(log)
    for index in range(6):
        assert arb.observe(_frame((_event(index + 1),), seq=index + 1), 10.0 * index) == READY_LINE

    # 到顶之后连来三条：三条都静默，``sight_ready cap hit`` 只许一行。
    assert arb.observe(_frame((_event(7),), seq=7), 60.0) is None
    assert arb.observe(_frame((_event(8),), seq=8), 70.0) is None
    assert arb.observe(_frame((_event(9),), seq=9), 80.0) is None

    assert [line for line in log.lines if line == "sight_ready cap hit"] == ["sight_ready cap hit"], log.lines
    assert arb._sight_ready_cap_logged is True


# ============================================================ ④ 档位 / 优先级
def test_level_priority_and_density_match_the_contract():
    assert arbiter_mod.EVENT_LEVELS[SIGHT] == arbiter_mod.LEVEL_INFO
    # 任务书 见设计文档：放在 ``idle_company`` 那一档之上、``you_shot`` 之下。
    assert arbiter_mod.PRIORITY[SIGHT] > arbiter_mod.PRIORITY["idle_company"]
    assert arbiter_mod.PRIORITY[SIGHT] < arbiter_mod.PRIORITY["you_shot"]
    # ⛔ 不压开场句（无 PRIORITY 条目 = 默认 10）/ 装填 / 火灭：它们都该先出口。
    assert arbiter_mod.PRIORITY[SIGHT] < arbiter_mod.DEFAULT_PRIORITY
    assert arbiter_mod.PRIORITY[SIGHT] < arbiter_mod.PRIORITY["reload_done"]
    assert arbiter_mod.PRIORITY[SIGHT] < arbiter_mod.PRIORITY["fire_cleared"]
    # 低于击杀 / 死亡（跨档由 LEVELS 决定，这里只是把数字关系也钉住）。
    assert arbiter_mod.PRIORITY[SIGHT] < arbiter_mod.PRIORITY["you_killed"]
    assert arbiter_mod.PRIORITY[SIGHT] < arbiter_mod.PRIORITY["you_died"]
    assert arbiter_mod.TYPE_COOLDOWN_S[SIGHT] == 5.0
    assert arbiter_mod.SIGHT_READY_MAX_PER_BATTLE == 6
    # ⛔ 不新增队列语义：不是派生事件，也不进排队 / 只留最新两张表。
    assert SIGHT not in arbiter_mod.DERIVED_EVENT_IDS
    assert SIGHT not in arbiter_mod.DEFERRABLE
    assert SIGHT not in arbiter_mod.LATEST_WINS
    assert SIGHT not in arbiter_mod.GAP_BYPASS


def test_other_events_are_untouched():
    """只加这一条：击杀 / 阵亡 / 开场 / 装填的档位、优先级与冷却一个字节都没动。"""
    assert arbiter_mod.PRIORITY["you_killed"] == 34
    assert arbiter_mod.PRIORITY["you_died"] == 50
    assert arbiter_mod.PRIORITY["you_shot"] == 26
    assert arbiter_mod.PRIORITY["idle_company"] == 8
    assert arbiter_mod.TYPE_COOLDOWN_S["you_killed"] == 4.0
    assert arbiter_mod.TYPE_COOLDOWN_S["battle_start"] == 20.0
    assert arbiter_mod.EVENT_LEVELS["you_died"] == arbiter_mod.LEVEL_CRITICAL
    assert arbiter_mod.EVENT_LEVELS["battle_start"] == arbiter_mod.LEVEL_INFO


# ============================================================ ⑤ 不打断 critical
def test_critical_wins_the_same_frame():
    """同帧同时来：critical 说、就绪句让位（⛔ 它不许抢一帧只有一次的位置）。"""
    log = _Log()
    arb = _arb(log)
    died = {"seq": 1, "id": "you_died", "ts": 1000.0, "payload": {}}

    said = arb.observe(_frame((died, _event(2))), 0.0)

    assert said is not None and "被击毁" in said, said
    assert any(
        "drop you_sight_ready reason=level_lost_to_critical" in line for line in log.lines
    ), log.lines
    # 让位不算"说出口"：额度一分都没烧。
    assert arb._sight_ready_count == 0


# ============================================================ ⑥ info 闸：丢弃不排队
def test_info_idle_gate_drops_instead_of_queueing():
    """info 档被拦**直接丢**（不排队）：晚几秒说"搜索就绪"没有价值，也不许占队列位置。"""
    log = _Log()
    arb = _arb(log, idle_fill_s=10.0)

    assert arb.observe(_frame((_event(1),)), 0.0) == READY_LINE
    # 5 秒后同类冷却已过，但空闲闸还差 5 秒 → 丢掉，且**不进队列**。
    assert arb.observe(_frame((_event(2),), seq=2), 5.0) is None

    assert any("drop you_sight_ready reason=idle_fill(" in line for line in log.lines), log.lines
    assert len(arb._queue) == 0


# ============================================================ ⑦ payload 空就是空
def test_payload_stays_empty_by_protocol():
    """payload 就是 ``{}``：白名单不为它加任何键，渲染层也绝不因"没字段"闭嘴。"""
    # 空 payload 照说
    log = _Log()
    arb = _arb(log)
    assert arb.observe(_frame((_event(1, {}),)), 0.0) == READY_LINE

    # 表外键一律被 ``_allowed_payload`` 丢掉（这一条什么字段都不读）
    assert arbiter_mod._allowed_payload({"angle": 12.5, "stage": 3, "attacker": "T-62"}) == {}
    # 就算写端多塞了白名单里的键，这一条也一个都不读：照说同一句
    noise = arbiter_mod._allowed_payload({"total": 3, "vehicle": "WZ219"})
    assert noise == {"total": 3, "vehicle": "WZ219"}, noise
    log2 = _Log()
    arb2 = _arb(log2)
    assert arb2.observe(_frame((_event(1, noise),)), 0.0) == READY_LINE


def test_same_seq_redelivery_speaks_once():
    """写端 ``events`` 是滑动窗口：同一 seq 每帧重发，插件按 seq 去重（幂等靠它）。"""
    log = _Log()
    arb = _arb(log)

    assert arb.observe(_frame((_event(1),)), 0.0) == READY_LINE
    assert arb.observe(_frame((_event(1),), seq=2), 0.5) is None
    assert arb.observe(_frame((_event(1),), seq=3), 1.0) is None

    assert arb._sight_ready_count == 1


# ============================================================ ⑧ 文案源
def test_both_phrase_sources_carry_the_final_wording():
    assert phrases_mod.DEFAULT_PHRASES[SIGHT] == {"default": (READY_LINE,)}
    shipped = json.loads((sdk_stub.PLUGIN_DIR / "data" / "phrases.json").read_text(encoding="utf-8"))
    assert shipped["events"][SIGHT] == {"default": [READY_LINE]}
    # 外置表加载成功的生产路径同样取到这一句
    assert phrases_mod.PHRASE_BOOK.lines(SIGHT, "default") == (READY_LINE,)
    assert phrases_mod.PHRASE_BOOK.text(SIGHT) == READY_LINE
