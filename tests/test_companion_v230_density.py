"""v2.30：``reload_detail`` 取消单局句数上限，七档改共用一条 10 秒冷却 + 优先级插队。

背景（实机三局 45t / TVP T50 / KV-1SA）：旧口径"单局 6 句 + 同档 10 秒"导致中后期
装填播报全部静默 —— 三局都撞满 6 句上限。v2.30 起：

* 单局句数上限**取消**：``_reload_lines_used`` 只留统计，日志里不再出现
  ``reload_detail_cap``；
* 七档**共用**一条 10 秒冷却：任何一句真说出口都会刷新 ``_reload_last_at`` /
  ``_reload_last_tier``；
* 冷却内只有 rank 更高的档位能插队（``RELOAD_DETAIL_TIER_RANK``），未知档位 rank
  按 0、冷却内一律拦。

本文件守五条（a~e）：

a) 12 次装填边沿（每次间隔 11 秒）→ 全部说出，cap 零命中；
b) ``drum_full`` 后 5 秒：再来 ``drum_full`` 被拦；``drum_empty`` 插队放行；
c) ``drum_empty`` 后 5 秒：``drum_full`` 被拦；
d) 距上次满 10 秒 → ``drum_full`` 放行（边界是 ``>=``）；
e) 换局后 ``last_at`` / ``last_tier`` / ``lines_used`` 全部清零，新局第一句立即可说。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

TEXT_EMPTY = "弹鼓空了。"
TEXT_FULL = "装满了。"
TEXT_SWAP = "换弹种，重新装。"
ARENA = "arena-v230"
_MISSING = object()


# ------------------------------------------------------------------ 造帧
def _gun(
    clip_now=3,
    clip_size=3,
    *,
    shell="AP",
    autoreloader=True,
    reloading=False,
    **extra,
):
    """一条 ``me.gun``（默认是一辆 3 发鼓的自动装填机）。"""
    gun = {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "next_eta": 1.5,
        "etas": [1.5, 3.0, 4.5],
        "reloading": reloading,
    }
    gun.update(extra)
    return gun


def _frame(seq, gun=_MISSING, *, alive=True, mode="battle", arena_id=ARENA):
    me = {"vehicle_name": "Progetto 65", "health_ratio": 0.9, "alive": alive}
    if gun is not _MISSING:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena_id,
        me=me,
        team={},
        arena={"period": 3},
        mode_kind="standard",
        events=(),
    )


def _step(gun=_MISSING, *, now=0.0, alive=True, mode="battle", arena_id=ARENA):
    return {"gun": gun, "now": now, "alive": alive, "mode": mode, "arena_id": arena_id}


def _run(arbiter, steps):
    """按给定的 ``now`` 依次喂帧，返回每帧说出口的话（``None`` = 没说）。"""
    said: list[str | None] = []
    for index, spec in enumerate(steps):
        frame = _frame(
            index + 1,
            spec["gun"],
            alive=spec["alive"],
            mode=spec["mode"],
            arena_id=spec["arena_id"],
        )
        said.append(arbiter.observe(frame, spec["now"]))
    return said


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion230")
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=logger, **kwargs), logger


def _lines(logger) -> list[str]:
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _drops(logger) -> list[str]:
    return [line for line in _lines(logger) if line.startswith("drop reload_detail")]


# ============================================================ a) 取消单局上限
def test_twelve_reload_edges_all_speak_and_never_hit_a_cap():
    """a) 单局 12 次换弹种边沿（每次间隔 21 秒）→ 全部说出，``reload_detail_cap`` 零命中。

    v2.46：``shell_swap`` 多了 20 秒专属冷却，所以间隔从 11 秒改成 21 秒 —— 这条用例
    守的是"没有单局句数上限"，不是"20 秒窗不存在"（那条另有用例）。
    """
    arb, log = _arb()
    steps = [_step(_gun(2, shell="AP"), now=0.0)]
    shells = ["HEAT" if index % 2 == 0 else "AP" for index in range(12)]
    for index, shell in enumerate(shells):
        steps.append(_step(_gun(2, shell=shell, reloading=True), now=21.0 * (index + 1)))

    said = _run(arb, steps)

    assert said == [None, *([TEXT_SWAP] * 12)], said
    assert arb._reload_lines_used == 12
    lines = _lines(log)
    assert not any("reload_detail_cap" in line for line in lines), lines
    assert not _drops(log), _drops(log)
    # 最后一句同样刷新共用冷却（插队/正常放行都是这一条账）。
    assert arb._reload_last_at == 252.0
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_SWAP


# ============================================================ b) 高 rank 插队
def test_higher_rank_tier_can_jump_the_shared_cooldown():
    """b) ``drum_full`` 说出后 5 秒：再来 ``drum_full`` → 拦；``drum_empty`` → 放行。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(2), now=1.0),
            _step(_gun(3, reloading=True), now=5.0),     # drum_full 说出口
            _step(_gun(2), now=6.0),
            _step(_gun(3, reloading=True), now=10.0),    # 5 秒后，同档 → 拦
            _step(_gun(0, reloading=True), now=10.5),    # drum_empty（rank 6 > 1）插队 → 放行
        ],
    )

    assert said == [None, None, TEXT_FULL, None, None, TEXT_EMPTY], said
    drops = _drops(log)
    assert len(drops) == 1, drops
    assert "reload_detail_cooldown(剩5.0s, last=drum_full)" in drops[0], drops
    # 插队说出的那一句同样刷新 last_at / last_tier。
    assert arb._reload_last_at == 10.5
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_EMPTY
    assert arb._reload_lines_used == 2


# ============================================================ c) 低 rank 照拦
def test_lower_rank_tier_stays_blocked_during_the_cooldown():
    """c) ``drum_empty`` 说出后 5 秒：``drum_full`` → 拦（rank 1 < 6）。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(0, reloading=True), now=1.0),     # drum_empty 说出口
            _step(_gun(3, reloading=True), now=6.0),     # 5 秒后，低 rank → 拦
        ],
    )

    assert said == [None, TEXT_EMPTY, None], said
    drops = _drops(log)
    assert len(drops) == 1, drops
    assert "reload_detail_cooldown(剩5.0s, last=drum_empty)" in drops[0], drops
    assert arb._reload_last_at == 1.0
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_EMPTY
    assert arb._reload_lines_used == 1


# ============================================================ d) 10 秒边界
def test_cooldown_expires_at_exactly_ten_seconds():
    """d) 距上次正好 10 秒：``drum_full`` → 放行（边界是 ``>=``，不是 ``>``）。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(0, reloading=True), now=1.0),     # drum_empty 说出口
            _step(_gun(3, reloading=True), now=6.0),     # 5 秒 → full 被拦
            _step(_gun(2, reloading=True), now=10.0),    # 安静帧：只掉一发
            _step(_gun(3, reloading=True), now=11.0),    # 距 last_at=1 正好 10 秒 → 放行
        ],
    )

    assert said == [None, TEXT_EMPTY, None, None, TEXT_FULL], said
    assert arb._reload_last_at == 11.0
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_FULL
    assert arb._reload_lines_used == 2
    drops = _drops(log)
    assert len(drops) == 1 and "last=drum_empty" in drops[0], drops


# ============================================================ e) 换局清零
def test_new_battle_clears_the_shared_cooldown_and_counters():
    """e) 换局后 ``last_at`` / ``last_tier`` / ``lines_used`` 全部清零，新局第一句立即可说。"""
    arb, _log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(0, reloading=True), now=1.0),     # drum_empty 说出口
        ],
    )
    assert said == [None, TEXT_EMPTY], said
    assert arb._reload_last_at == 1.0
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_EMPTY
    assert arb._reload_lines_used == 1

    # 换 arena：第一帧只重建基线，同时把上一局的共用冷却 / 句数清零。
    next_arena = "arena-v230-next"
    assert _run(arb, [_step(_gun(3), now=2.0, arena_id=next_arena)]) == [None]
    assert arb._reload_last_at is None
    assert arb._reload_last_tier is None
    assert arb._reload_lines_used == 0

    # 新局第一句：上一局 drum_empty 的冷却不许带过来。
    said = _run(
        arb,
        [
            _step(_gun(2), now=3.0, arena_id=next_arena),
            _step(_gun(3, reloading=True), now=4.0, arena_id=next_arena),
        ],
    )
    assert said == [None, TEXT_FULL], said
    assert arb._reload_lines_used == 1


# ============================================================ f) 优先级表/未知档
def test_rank_table_and_unknown_tiers_follow_the_spec():
    """f) rank 表逐档对任务书；未知档位 rank=0，冷却内一律拦。"""
    assert arbiter_mod.RELOAD_DETAIL_TIER_RANK == {
        "shell_swap": 7,
        # v2.50：快装换弹种与慢装同 rank（同一件事，只是快慢）
        "shell_swap_quick": 7,
        "drum_empty": 6,
        "interrupt_revert": 5,
        "interrupt_boost": 4,
        "last_round": 3,
        "interrupt_unknown": 2,
        "drum_full": 1,
    }

    arb, _log = _arb()
    arb._reload_last_at = 100.0
    arb._reload_last_tier = arbiter_mod.RELOAD_DETAIL_TIER_FULL
    assert arb._reload_detail_block_reason("not_a_tier", 105.0) == (
        "reload_detail_cooldown(剩5.0s, last=drum_full)"
    )
    # 冷却结束后未知档位也放行（不拦正常边沿）。
    assert arb._reload_detail_block_reason("not_a_tier", 110.0) is None
