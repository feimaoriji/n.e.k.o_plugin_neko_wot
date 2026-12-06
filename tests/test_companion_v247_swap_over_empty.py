"""v2.47：**换弹种的优先级高于「弹鼓空了」**（2026-11-21 用户拍板）。

现场（2026-11-21 19:09~19:12，45t 弹鼓车训练房，第 3 局）：

* 19:09:52 换弹种 #1 → 说出「换弹种，重新装。」（这时鼓本来就空、空鼓锁存已合上）；
* 19:11:14 换弹种 #2（AP→APCR）、19:11:35 换弹种 #3（APCR→AP）→ **都没听到换弹种**，
  听到的是「弹鼓空了。」；mod.log 对应帧是 ``clip=3/4 → 0/4`` / ``1/4 → 0/4`` 且
  ``loading=True``。

根因：换弹种会把弹鼓直接清空，而 ``drum_empty``（T2，状态档）排在判据第一位，
把"主动清空"当成"打空了"；``shell_swap``（T4）永远轮不到（v2.46 的 20 秒专属窗
也因此一直没被验证）。

修法（只动判据顺序，话术一个字节没改）：**同一帧弹种变了且在装** → 先判 ``shell_swap``，
并顺手合上空鼓锁存（否则下一帧 shell 不再变，T2 会再补一句错报）。

本文件锁死的四条：

1. 弹鼓车"换弹种把鼓清空" → 只说「换弹种，重新装。」，**不说**「弹鼓空了。」；
2. 同一轮装填的后续帧（shell 不变、clip 仍 0）→ 静默（锁存已经合上）；
3. **真打空（弹种没变）照旧**说「弹鼓空了。」—— 老行为一个字不动，且鼓里重新有弹后
   下一梭还能再说；
4. 弹种变了但**没在装**（切弹种预览）→ 静默，不许误报成打空。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

TEXT_EMPTY = "弹鼓空了。"
TEXT_FULL = "装满了。"
TEXT_SWAP = "换弹种，重新装。"
ARENA = "arena-v247"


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
    """45t 那类 4 发弹鼓、自动装填机（``autoreloader=True``）的一条 ``me.gun``。"""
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


def _frame(seq, gun, *, alive=True, mode="battle", arena_id=ARENA):
    me = {"vehicle_name": "Progetto 65", "health_ratio": 0.9, "alive": alive}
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
        arena={"period": 3},
        mode_kind="standard",
        events=(),
    )


def _step(gun, *, now=0.0, alive=True, mode="battle", arena_id=ARENA):
    return {"gun": gun, "now": now, "alive": alive, "mode": mode, "arena_id": arena_id}


def _run(arbiter, steps):
    said = []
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


def _arb():
    logger = sdk_stub.RecordingLogger("neko_wot.tests.companion247")
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=logger), logger


def _lines(logger):
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


# ============================================================ 1) 换弹种压过弹鼓空了
def test_swap_that_empties_the_drum_says_swap_not_empty():
    """弹鼓车换弹种（``clip 3→0`` + ``reloading``）→ 出一句「换弹种」，绝不出「弹鼓空了」。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(4), now=0.0),
            _step(_gun(3), now=1.0),
            # 19:11:14 现场那一帧：AP → APCR，弹鼓被清空，同时写着"正在装"。
            _step(_gun(0, shell="APCR", reloading=True), now=2.0),
        ],
    )

    assert said == [None, None, TEXT_SWAP], said
    speaks = [line for line in _lines(log) if line.startswith("speak reload_detail")]
    assert len(speaks) == 1, speaks
    assert TEXT_SWAP in speaks[0], speaks
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_SWAP


def test_followup_frames_of_the_same_swap_reload_stay_silent():
    """换弹种之后鼓一直是 0、shell 也不再变 → 后面每一帧都不许补一句「弹鼓空了」。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(4), now=0.0),
            _step(_gun(0, shell="APCR", reloading=True), now=1.0),
            _step(_gun(0, shell="APCR", reloading=True), now=2.0),
            _step(_gun(0, shell="APCR", reloading=True), now=6.0),
            _step(_gun(0, shell="APCR", reloading=True), now=12.0),
        ],
    )

    assert said == [None, TEXT_SWAP, None, None, None], said
    assert arb._reload_lines_used == 1


# ============================================================ 2) 老行为不许被改坏
def test_real_empty_drum_without_shell_change_still_speaks():
    """真打空（弹种没变）照旧说「弹鼓空了。」——T2 的判据一个字没动。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(4, shell="APCR"), now=0.0),
            _step(_gun(3, shell="APCR"), now=1.0),
            _step(_gun(0, shell="APCR", reloading=True), now=2.0),
        ],
    )

    assert said == [None, None, TEXT_EMPTY], said
    drops_off = [line for line in _lines(log) if line.startswith("speak reload_detail")]
    assert len(drops_off) == 1, drops_off
    assert TEXT_EMPTY in drops_off[0], drops_off


def test_swap_latch_reopens_after_the_drum_refills():
    """换弹种合上的空鼓锁存，在鼓**补满**时打开（v2.63 口径）→ 下一梭真打空还能说。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(4, shell="APCR"), now=0.0),
            _step(_gun(0, shell="AP", reloading=True), now=1.0),
            _step(_gun(1, shell="AP", reloading=True), now=6.0),
            _step(_gun(4, shell="AP", reloading=True), now=20.0),
            _step(_gun(0, shell="AP", reloading=True), now=40.0),
        ],
    )

    assert said == [None, TEXT_SWAP, None, TEXT_FULL, TEXT_EMPTY], said


# ============================================================ 3) 只切预览不许误报
def test_shell_change_without_reloading_is_silent():
    """只切了弹种预览（``reloading`` 还是 False）→ 静默：既不说换弹种，也不许说打空。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(4, shell="AP"), now=0.0),
            _step(_gun(4, shell="HEAT", reloading=False), now=1.0),
        ],
    )

    assert said == [None, None], said
