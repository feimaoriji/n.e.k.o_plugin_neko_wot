"""v2.48：**换弹种退掉的弹不算开火**（2026-11-21 实机，用户拍板 "那个三发打飞的播报"）。

现场（第 4 局训练房，19:19:55~19:20:01）：玩家打掉 1 发（``clip 4→3``）后切弹种，
弹鼓被退空（``3→0``，同一帧 mod 报 ``shell=AP``），v2.46 的"弹夹递减段差值"把这次
退弹记成 2 发 → 出口 ``fired = max(you_fired=1, clip_fired=3) = 3``
→ 说出「三发全飞，这梭子白打了。」（玩家根本没打这一梭）。

修法（只动发数记账，判窗口/命中/话术一个字节没动）：``note_clip`` 多收一个 ``shell``，
本帧弹种与上次记账的弹种**不同** → 这一段是换弹种退掉的弹，**只重置参照值、不记发数**
（``clip_fired`` 不清零：换弹种之前真打出去的发数还得留着）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter

PARAMS = arbiter_mod.VehicleClipParams(key="italy:It20_Carro_Combattimento_45t", short_reload_s=4.0, clip_capacity=4)


def _seq():
    return arbiter_mod.FireSequence(PARAMS, 0.0, drum=True, margin_s=0.9, max_s=18.4)


def _fire(sequence, now=0.5):
    sequence.add_fired(now, margin_s=0.9, max_s=18.4)


# ============================================================ 1) 换弹种退弹不发数
def test_shell_swap_dump_is_not_counted_as_fired():
    """打 1 发 → 换弹种把鼓退空（4→3→0）→ 这一梭只有 1 发，绝不是 3 发。"""
    sequence = _seq()
    _fire(sequence)
    sequence.note_clip(4, shell="APCR")
    sequence.note_clip(3, shell="APCR")  # 真打掉 1 发
    assert sequence.clip_fired == 1

    sequence.note_clip(0, shell="AP")  # 换弹种 → 退空，不算开火
    assert sequence.clip_fired == 1, "换弹种退掉的弹不许记成开火"
    assert sequence.fired_effective == 1


def test_swap_on_a_full_drum_is_not_counted_as_fired():
    """满弹 4/4 直接换弹种（同一帧 ``shell`` 变 + ``clip=0``）→ 一发都不记。"""
    sequence = _seq()
    _fire(sequence)
    sequence.note_clip(4, shell="APCR")
    sequence.note_clip(0, shell="AP")
    assert sequence.clip_fired == 0
    assert sequence.fired_effective == 1


# ============================================================ 2) 老口径不许被改坏
def test_same_shell_drops_still_count():
    """弹种没变时，递减段照旧累加（v2.46 机关炮那套口径一字不动）。"""
    sequence = _seq()
    _fire(sequence)
    sequence.note_clip(4, shell="AP")
    sequence.note_clip(1, shell="AP")
    assert sequence.clip_fired == 3


def test_missing_shell_falls_back_to_the_old_behaviour():
    """老 mod / 读不到弹种（``shell=None``）→ 退回 v2.46 口径（照旧按递减差值算）。"""
    sequence = _seq()
    _fire(sequence)
    sequence.note_clip(4)
    sequence.note_clip(0)
    assert sequence.clip_fired == 4


# ============================================================ 3) 换完之后照常记账
def test_firing_after_the_swap_counts_again():
    """换弹种退空（参照重置到 0）→ 补满 4 → 再打 2 发 → 只记那 2 发。"""
    sequence = _seq()
    _fire(sequence)
    sequence.note_clip(4, shell="APCR")
    sequence.note_clip(0, shell="AP")  # 换弹种
    sequence.note_clip(4, shell="AP")  # 补满 → 新段参照抬到 4
    assert sequence.clip_fired == 0
    sequence.note_clip(2, shell="AP")
    assert sequence.clip_fired == 2
