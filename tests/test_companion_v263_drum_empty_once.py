"""v2.63：`弹鼓空了` 改成「一鼓一次」—— 锁存只在**鼓补满**时放开。

真机现场（2026-11-22 18:28~18:35，犀牛 `It15_Rinoceronte`，auto=True）：

```
18:28:27 speak reload_detail text="弹鼓空了。" clip=0/3 eta=16.7
18:33:49 speak reload_detail text="弹鼓空了。" clip=0/3 eta=16.8
18:34:18 speak reload_detail text="弹鼓空了。" clip=0/3 eta=8.5
18:34:39 speak reload_detail text="弹鼓空了。" clip=0/3 eta=7.9
18:35:00 speak reload_detail text="弹鼓空了。" clip=0/3 eta=8.8
```

mod.log 同一段是 `clip 0/3 → 1 → 0 → 1 → 0`（18:35:00 空、18:35:09 补回 1 发、
立刻打掉、18:35:36 才 3/3）。用户原话：「我在清空弹鼓后，每装填好一发就打出去……
每一发都会播报弹鼓空了，我感觉会怪怪的。」

根因：旧口径只要 ``clip_now > 0`` 就放开「空鼓锁存」，于是"空 → 补 1 发 → 立刻打掉 →
又空"每循环一次都能再出 T2；节奏 21~29 秒，共用 10 秒冷却根本挡不住。

新口径（**一鼓一次**）：`"弹鼓空了"` = 这一整鼓被打空、开始长装填；锁存**只在鼓补满**
（``clip_now >= clip_size``）那一帧放开。补满之前的反复「补一发打一发」一律不再说。
共用 10 秒冷却 / rank 插队 / 其它七档 / 话术文本一个字节都没动。

| 口径 | 用例 |
|---|---|
| 3→0 说 → 1 不放锁存 → 0 **冷却已过也不说** | ``test_refill_one_round_does_not_reopen_the_latch`` |
| 「空→1→0」连来 4 轮只说第一句 | ``test_four_rounds_of_fire_one_reload_one_speak_once`` |
| 补满 3/3 → 冷却后 3→0 能再说 | ``test_refilled_drum_can_speak_again`` |
| `pre_battle` 静默且合上锁存（v2.49 不变） | ``test_pre_battle_still_silent_and_latches`` |
| 换弹种出 `shell_swap` / `shell_swap_quick`、不出 `drum_empty` | ``test_shell_swap_never_reports_drum_empty`` |
| 新局第一句能说（锁存/冷却不带过来） | ``test_new_battle_can_speak_again_immediately`` |
| 静默原因可诊断 + 5 秒限流 | ``test_suppressed_branch_logs_one_rate_limited_trace`` |
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

TEXT_EMPTY = "弹鼓空了。"
TEXT_FULL = "装满了。"
TEXT_SWAP = "换弹种，重新装。"
TEXT_QUICK = "爆发装填，快！"
ARENA = "arena-v263"
NEXT_ARENA = "arena-v263-next"


# ------------------------------------------------------------------ 造帧 / 造器
def _gun(
    clip_now: int = 3,
    clip_size: int = 3,
    *,
    shell: str = "AP",
    autoreloader: bool = True,
    reloading: bool = False,
    **extra: object,
) -> dict:
    """一条 ``me.gun``（默认 = 犀牛那辆 3 发弹鼓的自动装填机）。"""
    gun: dict = {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "next_eta": 1.5,
        "reloading": reloading,
    }
    gun.update(extra)
    return gun


def _frame(
    seq: int,
    gun: dict,
    *,
    period: int = 3,
    arena: str = ARENA,
    alive: bool = True,
    mode: str = "battle",
) -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena,
        me={"vehicle_name": "It15_Rinoceronte", "health_ratio": 0.9, "alive": alive, "gun": gun},
        team={},
        arena={"period": period},
        mode_kind="standard",
        events=(),
    )


def _step(gun: dict, *, now: float, period: int = 3, arena: str = ARENA) -> dict:
    return {"gun": gun, "now": now, "period": period, "arena": arena}


def _run(arbiter, steps: list[dict]) -> list[str | None]:
    said: list[str | None] = []
    for index, spec in enumerate(steps):
        frame = _frame(index + 1, spec["gun"], period=spec["period"], arena=spec["arena"])
        said.append(arbiter.observe(frame, spec["now"]))
    return said


def _arb(**kwargs: object):
    options: dict[str, object] = {
        "min_gap_s": 0.0,
        "logger": sdk_stub.RecordingLogger("neko_wot.tests.v263"),
    }
    options.update(kwargs)
    return arbiter_mod.Arbiter(**options)


def _lines(log) -> list[str]:
    return [record.split(": ", 1)[1] if ": " in record else record for record in log.records]


def _speaks(log) -> list[str]:
    return [line for line in _lines(log) if line.startswith("speak reload_detail")]


# ============================================================ 1) 补一发不放锁存
def test_refill_one_round_does_not_reopen_the_latch():
    """3→0（说）→ 1（**不放开锁存**）→ 0：**即使冷却早就过了也不许再说**。

    这是 v2.63 的关键差异：旧口径 ``clip_now > 0`` 就放开锁存，而这一轮 25 秒早就
    超过共用 10 秒冷却 —— 旧行为会再说第二句。
    """
    log = sdk_stub.RecordingLogger("neko_wot.tests.v263.once")
    arb = _arb(logger=log)
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(0, reloading=True), now=5.0),        # 整鼓打空 → 说
            _step(_gun(1, reloading=False), now=20.0),      # 补回 1 发：**不放锁存**
            _step(_gun(0, reloading=True), now=25.0),       # 又打空：20 秒 > 10 秒，仍不许说
        ],
    )

    assert said == [None, TEXT_EMPTY, None, None], said
    assert len(_speaks(log)) == 1, _speaks(log)
    assert any(
        "reload trace: reason=drum_empty_not_refilled(clip=0/3)" in line for line in _lines(log)
    ), _lines(log)


def test_four_rounds_of_fire_one_reload_one_speak_once():
    """「空 → 1 → 0」连来 4 轮：全场只有**第一句**（四轮间隔都 > 10 秒）。"""
    log = sdk_stub.RecordingLogger("neko_wot.tests.v263.rounds")
    arb = _arb(logger=log)
    steps = [
        _step(_gun(3), now=0.0),
        _step(_gun(0, reloading=True), now=5.0),            # 第 1 句
    ]
    for index in range(4):
        base = 16.0 + index * 11.0
        steps.append(_step(_gun(1, reloading=False), now=base))
        steps.append(_step(_gun(0, reloading=True), now=base + 1.0))
    said = _run(arb, steps)

    assert said.count(TEXT_EMPTY) == 1, said
    assert said[1] == TEXT_EMPTY, said
    assert len(_speaks(log)) == 1, _speaks(log)


# ============================================================ 2) 补满才放开
def test_refilled_drum_can_speak_again():
    """补满 3/3 → 冷却过后 3→0：**能再说**（证明锁存确实在满鼓时放开了）。"""
    arb = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(0, reloading=True), now=5.0),        # 第 1 句
            _step(_gun(1, reloading=False), now=10.0),
            _step(_gun(3, reloading=False), now=11.0),      # 补满 → 放开锁存
            _step(_gun(0, reloading=True), now=30.0),       # 下一梭打空 → 再说
        ],
    )

    assert said[1] == TEXT_EMPTY, said
    assert said[-1] == TEXT_EMPTY, said
    assert said.count(TEXT_EMPTY) == 2, said


# ============================================================ 3) 相位闸（v2.49 不变）
def test_pre_battle_still_silent_and_latches():
    """倒计时期（``period=2`` + 正在装）仍然静默，且**把锁存合上**（v2.49 行为不变）。"""
    log = sdk_stub.RecordingLogger("neko_wot.tests.v263.prebattle")
    arb = _arb(logger=log)
    said = _run(
        arb,
        [
            _step(_gun(0, reloading=True), now=0.0, period=2),
            _step(_gun(0, reloading=True), now=5.0, period=3),   # 正式开打：锁存已合上 → 不说
        ],
    )

    assert said == [None, None], said
    assert arb._reload_empty_latched is True
    lines = _lines(log)
    assert any("reason=pre_battle" in line for line in lines), lines
    assert any("reason=drum_empty_not_refilled(clip=0/3)" in line for line in lines), lines
    assert not _speaks(log), _speaks(log)


# ============================================================ 4) 换弹种照旧
def test_shell_swap_never_reports_drum_empty():
    """换弹种（``shell`` 变了 + ``reloading``）→ 出 ``shell_swap`` / ``shell_swap_quick``，
    ⛔ 不出 ``drum_empty``，并且顺手合上锁存（v2.47 的口径）。"""
    slow_log = sdk_stub.RecordingLogger("neko_wot.tests.v263.slowswap")
    slow = _arb(logger=slow_log)
    said = _run(
        slow,
        [
            _step(_gun(3, shell="AP"), now=0.0),
            _step(_gun(0, shell="APCR", reloading=True), now=1.0),
        ],
    )
    assert said == [None, TEXT_SWAP], said
    assert slow._reload_empty_latched is True
    assert TEXT_EMPTY not in "".join(_speaks(slow_log)), _speaks(slow_log)
    assert slow._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_SWAP

    quick_log = sdk_stub.RecordingLogger("neko_wot.tests.v263.quickswap")
    quick = _arb(logger=quick_log)
    said = _run(
        quick,
        [
            _step(_gun(3, shell="AP"), now=0.0),
            _step(_gun(0, shell="APCR", reloading=True, quick_shell_swap=True), now=1.0),
        ],
    )
    assert said == [None, TEXT_QUICK], said
    assert quick._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_SWAP_QUICK
    assert TEXT_EMPTY not in "".join(_speaks(quick_log)), _speaks(quick_log)


# ============================================================ 5) 新局清账
def test_new_battle_can_speak_again_immediately():
    """换局（``_clear_derived``）之后第一句能说：上一局的锁存/共用冷却不带过来。"""
    arb = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(0, reloading=True), now=1.0),                   # 第 1 句（last_at=1）
            _step(_gun(3), now=2.0, arena=NEXT_ARENA),                 # 新局：只重建基线
            _step(_gun(0, reloading=True), now=3.0, arena=NEXT_ARENA),  # 2 秒 < 10 秒也照说
        ],
    )

    assert said == [None, TEXT_EMPTY, None, TEXT_EMPTY], said


# ============================================================ 6) 可诊断性
def test_suppressed_branch_logs_one_rate_limited_trace():
    """被锁存挡下的那一支要留真实原因，且**4Hz 逐帧不许刷屏**（同 reason 5 秒一行）。"""
    log = sdk_stub.RecordingLogger("neko_wot.tests.v263.trace")
    arb = _arb(logger=log)
    steps = [_step(_gun(3), now=0.0), _step(_gun(0, reloading=True), now=1.0)]
    # 锁存合上之后的 8 帧（0.25 秒一帧，跨度 > 5 秒）→ 只该有 2 行 trace
    steps.extend(_step(_gun(0, reloading=True), now=1.25 + 0.75 * index) for index in range(8))
    said = _run(arb, steps)

    assert said.count(TEXT_EMPTY) == 1, said
    traces = [
        line
        for line in _lines(log)
        if "reason=drum_empty_not_refilled(clip=0/3)" in line
    ]
    assert len(traces) == 2, traces


def test_the_shared_ten_second_cooldown_is_untouched():
    """新口径是**更严的额外闸**，不是替代：共用 10 秒冷却与八档 rank 表一个字节都没动。"""
    log = sdk_stub.RecordingLogger("neko_wot.tests.v263.cooldown")
    arb = _arb(logger=log)
    # 补满放开锁存后，5 秒内再打空 → 仍被共用冷却挡（旧行为不变）
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(0, reloading=True), now=1.0),        # 第 1 句（last_at=1）
            _step(_gun(3), now=2.0),                        # 补满 → 放开锁存
            _step(_gun(0, reloading=True), now=6.0),        # 5 秒内 → 共用冷却拦
        ],
    )

    assert said == [None, TEXT_EMPTY, None, None], said
    assert any("reload_detail_cooldown" in line for line in _lines(log)), _lines(log)
    assert arbiter_mod.RELOAD_DETAIL_TIER_RANK["drum_empty"] == 6
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_EMPTY
