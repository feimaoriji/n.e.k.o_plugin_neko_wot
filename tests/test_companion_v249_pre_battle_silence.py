"""v2.49：**开局准备期（period 1/2）装填细分一声不出**（2026-11-21 用户实机）。

现场（同一晚 5 局，插件日志与 mod.log 的 ``PHASE`` 行逐条对齐）：

* 19:28:40 进图 ``period=1`` → 19:28:48 ``period=2``（30 秒开局倒计时）→ 19:29:18
  才 ``period=3`` 正式开打；
* 用户在**倒计时里**换弹种 → 19:29:00 说「换弹种，重新装。」（当时他的原话：
  「开局倒计时时切单种也会播报」）；
* 同一晚 5 局的「弹鼓空了。」（18:32:35 / 18:50:41 / 19:09:46 / 19:18:08 / 19:28:46）
  **全部**落在 ``period=1/2`` —— 鼓还没装起来，不是"打空了"，是同一个根因。

修法：``reload_detail`` 在"``arena.period`` 读得到、且不是正式战斗期"时整块静默
（``reason=pre_battle``）；``period`` 读不到 → **放行**（维持原行为，绝不拿默认值
把真战斗一起掐了）。倒计时里被清空的鼓顺手合上「空鼓锁存」，正式开打那一帧
不再补一句「弹鼓空了」。

本文件锁死的五条：

1. 准备期换弹种（clip 4/4 → 0/4 + loading）→ **一句不说**，trace 记 ``pre_battle``；
2. 准备期自动装填机的鼓空着 → **不报**「弹鼓空了」；
3. 同样两条序列换到 ``period=3`` → 照说（反向对照，证明闸只掐相位）；
4. ``arena`` 里没有 ``period`` 键（读不到相位）→ 照说（放行，不改老行为）；
5. 倒计时里清的鼓，正式开打后**不补报**假「弹鼓空了」；鼓重新有弹再打空 → 照说。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

TEXT_EMPTY = "弹鼓空了。"
TEXT_SWAP = "换弹种，重新装。"
ARENA = "arena-v249"


# ------------------------------------------------------------------ 造帧
def _gun(
    clip_now=4,
    clip_size=4,
    *,
    shell="AP",
    autoreloader=True,
    reloading=False,
    **extra,
):
    """45t 那类 4 发弹鼓 / 自动装填机的一条 ``me.gun``。"""
    gun = {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "next_eta": 1.5,
        "etas": [1.5, 3.0, 4.5, 6.0],
        "reloading": reloading,
    }
    gun.update(extra)
    return gun


def _frame(seq, gun, *, alive=True, mode="battle", arena_id=ARENA, arena=None):
    """``arena=None`` → 本帧**没有** ``arena``（= 相位读不到，走放行分支）。"""
    me = {"vehicle_name": "45吨主战坦克", "health_ratio": 0.9, "alive": alive}
    if gun is not None:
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
        arena=arena,
        mode_kind="standard",
        events=(),
    )


def _arb():
    logger = sdk_stub.RecordingLogger("neko_wot.tests.companion249")
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=logger), logger


def _lines(logger):
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _drive(arb, frames):
    """逐帧喂，返回每帧说出口的话（``None`` = 没说）。"""
    said = []
    for index, (spec, now) in enumerate(frames):
        gun, kwargs = spec
        frame = _frame(index + 1, gun, **kwargs)
        said.append(arb.observe(frame, now))
    return said


def _speaks(logger):
    return [line for line in _lines(logger) if line.startswith("speak reload_detail")]


# ============================================================ 1) 准备期换弹种：静音
def test_countdown_shell_swap_is_silent():
    """事实现场 19:29:00：``period=2`` 里换弹种 → 一句话都不许说。"""
    arb, log = _arb()
    said = _drive(
        arb,
        [
            ((_gun(4, shell="AP"), {"arena": {"period": 2}}), 0.0),
            ((_gun(4, shell="APCR"), {"arena": {"period": 2}}), 0.5),  # 换弹种前的那一帧
            ((_gun(0, shell="APCR", reloading=True), {"arena": {"period": 2}}), 1.0),
            ((_gun(0, shell="APCR", reloading=True), {"arena": {"period": 2}}), 2.0),
        ],
    )

    assert said == [None, None, None, None], said
    assert not _speaks(log), log.records
    traces = [line for line in _lines(log) if "reason=pre_battle" in line]
    assert traces, log.records
    assert "battle=True" in traces[0], traces[0]  # 相位闸在死亡闸**之前**：mode 仍是 battle


def test_countdown_drum_empty_is_silent():
    """5 局开局的「弹鼓空了」全落在 period 1/2：鼓还没装起来，不是打空了。"""
    arb, log = _arb()
    said = _drive(
        arb,
        [
            ((_gun(0, reloading=True), {"arena": {"period": 1}}), 0.0),
            ((_gun(0, reloading=True), {"arena": {"period": 2}}), 5.0),
            ((_gun(2, reloading=True), {"arena": {"period": 2}}), 10.0),
        ],
    )

    assert said == [None, None, None], said
    assert not _speaks(log), log.records


# ============================================================ 2) 反向对照：正式战斗期照说
def test_same_sequences_in_battle_period_speak():
    """同样的两条边沿换到 ``period=3`` → 照说（闸只认相位，不误伤战斗）。

    v2.63：``drum_empty`` 改「一鼓一次」（锁存只在**鼓补满**时放开），所以这里
    第 5 步先把鼓补满 4/4，第 6 步再打空才该说 —— 判据没变，只是补全了"一整鼓"。
    """
    arb, log = _arb()
    said = _drive(
        arb,
        [
            ((_gun(4, shell="AP"), {"arena": {"period": 3}}), 0.0),
            ((_gun(0, shell="APCR", reloading=True), {"arena": {"period": 3}}), 1.0),
            ((_gun(0, shell="APCR", reloading=True), {"arena": {"period": 3}}), 30.0),
            ((_gun(2, reloading=True), {"arena": {"period": 3}}), 31.0),
            ((_gun(4, reloading=True), {"arena": {"period": 3}}), 60.0),   # 补满 → 放开锁存
            ((_gun(0, reloading=True), {"arena": {"period": 3}}), 90.0),   # 这一梭真打空
        ],
    )

    assert said[1] == TEXT_SWAP, said
    assert said[5] == TEXT_EMPTY, said
    assert [line for line in _speaks(log) if TEXT_SWAP in line], log.records
    assert [line for line in _speaks(log) if TEXT_EMPTY in line], log.records


# ============================================================ 3) 读不到相位：放行
def test_missing_period_keeps_old_behaviour():
    """``arena`` 缺 ``period``（读不到相位）→ 照说：读不到 ≠ 不是战斗。"""
    arb, log = _arb()
    said = _drive(
        arb,
        [
            ((_gun(4, shell="AP"), {"arena": None}), 0.0),
            ((_gun(0, shell="APCR", reloading=True), {"arena": None}), 1.0),
        ],
    )

    assert said[1] == TEXT_SWAP, said
    traces = [line for line in _lines(log) if "reason=pre_battle" in line]
    assert not traces, log.records


# ============================================================ 4) 开打那一帧不补假边沿
def test_drum_emptied_during_countdown_is_not_reported_after_the_bell():
    """倒计时里被换弹种清空的鼓 → 正式开打第一帧**不许**补一句「弹鼓空了」。"""
    arb, log = _arb()
    said = _drive(
        arb,
        [
            ((_gun(4, shell="AP"), {"arena": {"period": 2}}), 0.0),
            ((_gun(0, shell="APCR", reloading=True), {"arena": {"period": 2}}), 1.0),
            # 开打：鼓还在补（0/4），锁存已合 → 静音
            ((_gun(0, shell="APCR", reloading=True), {"arena": {"period": 3}}), 30.0),
            ((_gun(2, shell="APCR", reloading=True), {"arena": {"period": 3}}), 32.0),
        ],
    )

    assert said == [None, None, None, None], said
    assert not _speaks(log), log.records

    # v2.63：锁存只在**鼓补满**时放开 —— 补到 2/4 再打空仍属同一鼓周期 → 仍不说
    said2 = _drive(
        arb,
        [
            ((_gun(0, shell="APCR", reloading=True), {"arena": {"period": 3}}), 100.0),
        ],
    )
    assert said2 == [None], said2

    # 补满 4/4 之后才放开锁存 → 下一梭真打空照说（补满那一帧本身会说「装满了。」）
    said3 = _drive(
        arb,
        [
            ((_gun(4, shell="APCR", reloading=True), {"arena": {"period": 3}}), 140.0),
            ((_gun(0, shell="APCR", reloading=True), {"arena": {"period": 3}}), 200.0),
        ],
    )
    assert said3[-1] == TEXT_EMPTY, said3


# ============================================================ 5) 判据本身
def test_phase_gate_matches_the_only_battle_period():
    """闸用的是 ``_is_battle_period`` 那一份判据（1=加载 2=准备 3=战斗 4=结算）。"""
    assert arbiter_mod._is_battle_period(1) is False
    assert arbiter_mod._is_battle_period(2) is False
    assert arbiter_mod._is_battle_period(3) is True
    assert arbiter_mod._is_battle_period(4) is False
