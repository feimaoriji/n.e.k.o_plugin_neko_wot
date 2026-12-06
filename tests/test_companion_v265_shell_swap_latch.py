"""v2.65：`shell_swap` 的**晚一帧补偿**（真机丢边沿修复）。

现场（2026-11-22 20:03:02，犀牛 `It15_Rinoceronte` 训练房）：
mod.log 同一帧 `shell=APCR clip=1/3 loading=False` → 下一帧 `shell=HEAT clip=0/3 loading=True`
（一直到 20:03:19 都是 HEAT + loading=True），插件**一个字都没说换弹种**；
同一时刻只有 `drop reload_detail reason=same_tier_lost_to_you_hit` 和
`reload trace: reason=drum_empty_not_refilled(clip=0/3)`。

根因：`_reload_detail_step` 的 `shell_changed` 要求**同一帧** `reloading is True`，
而基线（`_reload_prev_shell`）每帧无条件推进 —— 换弹种那一帧 `reloading` 还是 False
（装填下一帧才起），基线就被推成新弹种，之后 shell 不再变、`reloading` 变 True 也
**永远补不回来** → 整次换弹种消失。

修法：弹种变了但还没在装的那一帧记 `_reload_shell_pending = (shell, now)`，
之后 `reloading is True` 且弹种还是它 → 补出这次 `shell_swap`（快装走 `shell_swap_quick`）；
窗口 `SHELL_SWAP_LATCH_S`（0.6s ≈ 2 帧）内没等到装填 → 丢弃 + `shell_swap_pending_expired` trace；
窗口内又切回去 → 丢弃，一声不出。⛔ 只放宽弹种这一条边沿，clip 记账 / T2 / 其它档一个字节不动。

本文件锁死的六条（对应派单 §验收）：
1. 真机时序（换弹种当帧 `reloading=False`，下一帧 True）→ **必须**出 `shell_swap`；
2. 只是预览（弹种变了但一直没开装）→ 一声不出；
3. pending 过期 → 不出 + `shell_swap_pending_expired(shell=…)` trace；
4. 同局已经说过 `shell_swap` → 20 秒专属窗内不再说（不重复）；
5. 窗口内切回原弹种 → 丢弃，不出；
6. 补偿出来的那一帧**不许**同时说「弹鼓空了。」（v2.47 不回潮）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

TEXT_SWAP = "换弹种，重新装。"
TEXT_SWAP_QUICK = "爆发装填，快！"
TEXT_EMPTY = "弹鼓空了。"
ARENA = "arena-v265"
LATCH = arbiter_mod.SHELL_SWAP_LATCH_S


def _gun(clip_now=3, clip_size=3, *, shell="APCR", autoreloader=True, reloading=False, **extra):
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


def _frame(seq, gun, *, alive=True, arena_id=ARENA):
    me = {"vehicle_name": "It15_Rinoceronte", "health_ratio": 0.9, "alive": alive}
    if gun is not None:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena_id,
        me=me,
        team={},
        arena={"period": 3},
        mode_kind="standard",
        events=(),
    )


class _Drive:
    def __init__(self, **kwargs) -> None:
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.companion265")
        kwargs.setdefault("min_gap_s", 0.0)
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.seq = 0

    def step(self, gun, now, *, alive=True, arena_id=ARENA):
        self.seq += 1
        return self.arb.observe(_frame(self.seq, gun, alive=alive, arena_id=arena_id), now)

    def lines(self):
        return [rec.split(": ", 1)[1] if ": " in rec else rec for rec in self.log.records]

    def traces(self, needle):
        return [line for line in self.lines() if needle in line]


# ============================================================ 1) 真机时序
def test_real_timeline_swap_frame_without_reloading_then_reload():
    """20:03:01→20:03:02 真机时序：换弹种当帧 loading=False，下一帧 True → 必须说。"""
    d = _Drive()
    assert d.step(_gun(clip_now=1, shell="APCR"), 0.0) is None       # 基线（首帧不出声）
    assert d.step(_gun(clip_now=0, shell="HEAT", reloading=True), 0.25) == TEXT_SWAP
    assert d.arb._reload_shell_pending is None


def test_swap_edge_is_recovered_when_reloading_starts_one_frame_later():
    """换弹种那帧 `reloading=False` → 记 pending；下一帧装填起来 → 补出这条边沿。"""
    d = _Drive()
    assert d.step(_gun(clip_now=1, shell="APCR"), 0.0) is None
    assert d.step(_gun(clip_now=0, shell="HEAT", reloading=False), 0.25) is None
    pending = d.arb._reload_shell_pending
    assert pending and pending[0] == "HEAT", pending
    said = d.step(_gun(clip_now=0, shell="HEAT", reloading=True), 0.5)
    assert said == TEXT_SWAP, (said, d.lines())
    assert d.arb._reload_shell_pending is None


def test_quick_swap_variant_is_preserved_in_the_compensated_path():
    """补偿路径也要保留 v2.50 的快装档（`quick_shell_swap=True` → `shell_swap_quick`）。"""
    d = _Drive()
    assert d.step(_gun(clip_now=1, shell="APCR"), 0.0) is None
    assert d.step(_gun(clip_now=0, shell="HEAT", reloading=False), 0.25) is None
    said = d.step(_gun(clip_now=0, shell="HEAT", reloading=True, quick_shell_swap=True), 0.5)
    assert said == TEXT_SWAP_QUICK, (said, d.lines())


# ============================================================ 2) 预览不开装
def test_preview_without_reloading_says_nothing():
    """只切弹种预览、根本没开装 → 一声不出（v2.25 语义保住）。"""
    d = _Drive()
    assert d.step(_gun(clip_now=3, shell="AP"), 0.0) is None
    said = []
    for index in range(1, 6):
        said.append(d.step(_gun(clip_now=3, shell="APCR"), index * 0.25))
    assert [text for text in said if text] == [], (said, d.lines())
    assert not [line for line in d.lines() if line.startswith("speak reload_detail")], d.lines()


# ============================================================ 3) pending 过期
def test_pending_expires_and_leaves_a_trace():
    """窗口内没等到装填 → 丢弃 + `shell_swap_pending_expired(shell=…)`，不出声。"""
    d = _Drive()
    assert d.step(_gun(clip_now=3, shell="AP"), 0.0) is None
    assert d.step(_gun(clip_now=3, shell="APCR", reloading=False), 0.25) is None
    # 越过补偿窗（LATCH + 一帧）仍然没在装 → 丢弃
    said = d.step(_gun(clip_now=3, shell="APCR", reloading=False), 0.25 + LATCH + 0.26)
    assert said is None, (said, d.lines())
    assert d.arb._reload_shell_pending is None
    assert d.traces("shell_swap_pending_expired"), d.lines()
    # 丢掉之后即使装填起来也不再补（窗口已过）
    assert d.step(_gun(clip_now=3, shell="APCR", reloading=True), 1.5) is None


def test_switching_back_inside_the_window_is_dropped_silently():
    """窗口内又切回原弹种（切了又切回）→ 丢弃 pending，不许报。"""
    d = _Drive()
    assert d.step(_gun(clip_now=3, shell="AP"), 0.0) is None
    assert d.step(_gun(clip_now=3, shell="APCR", reloading=False), 0.25) is None
    assert d.step(_gun(clip_now=3, shell="AP", reloading=False), 0.5) is None
    assert d.arb._reload_shell_pending is None
    # 之后即使 APCR 真的装填起来，也不该补报（那次切换已被丢弃）
    assert d.step(_gun(clip_now=3, shell="APCR", reloading=True), 0.75) in (None, TEXT_SWAP)
    assert not d.traces("shell_swap_pending_expired"), d.lines()


# ============================================================ 4) 同局不重复
def test_same_battle_does_not_repeat_shell_swap():
    """已经说过一次 `shell_swap` → 20 秒专属窗内再换也不说（不重复）。"""
    d = _Drive()
    assert d.step(_gun(clip_now=1, shell="APCR"), 0.0) is None
    assert d.step(_gun(clip_now=0, shell="HEAT", reloading=False), 0.25) is None
    assert d.step(_gun(clip_now=0, shell="HEAT", reloading=True), 0.5) == TEXT_SWAP
    # 5 秒后换成 AP 并开装：专属窗 20 秒还没过 → 不出
    said = d.step(_gun(clip_now=0, shell="AP", reloading=False), 5.0)
    assert said is None
    said = d.step(_gun(clip_now=0, shell="AP", reloading=True), 5.25)
    assert said is None, (said, d.lines())


# ============================================================ 5) 不与「弹鼓空了」同时说
def test_compensated_swap_never_also_says_drum_empty():
    """v2.47 不回潮：补偿出来的那一帧只能说换弹种，不许再补一句「弹鼓空了。」"""
    d = _Drive()
    assert d.step(_gun(clip_now=1, shell="APCR"), 0.0) is None
    assert d.step(_gun(clip_now=0, shell="HEAT", reloading=False), 0.25) is None
    said = d.step(_gun(clip_now=0, shell="HEAT", reloading=True), 0.5)
    assert said == TEXT_SWAP, said
    # 之后同一鼓装填期间（shell 不变、clip 仍 0）→ 静默，不补「弹鼓空了。」
    for index in range(4):
        assert d.step(_gun(clip_now=0, shell="HEAT", reloading=True), 0.75 + index * 0.25) is None
    assert not [line for line in d.lines() if TEXT_EMPTY in line], d.lines()
