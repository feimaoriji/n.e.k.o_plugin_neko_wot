"""v2.64：`FireSequence.note_clip` 的**退弹清零防护**（补 见设计文档 已知残余）。

现场风险：v2.48 只处理"**同一帧**里弹种变化 + clip 掉零"，代码注释里写明的残余是
"若读法变成 clip 先掉到 0、下一帧才变 shell，那段掉弹会被算成发数" —— 一梭还没开过火
却整夹清零，`clip_fired` 虚高、整梭话术的 `fired` 数字就错了。

v2.64 的闸（**全满足才拦**）：
``clip_now == 0`` 且 ``fired == 0``（本梭至今没有一条 you_fired）且 ``clip_ref >= 2``
→ 视为退弹/换弹清零：**只重置参照值**（``clip_ref = 0``）、不累加 ``clip_fired``、
不写 ``clip_drop_at``（闸 C 也不许被它点着），并留一行可辨识 trace
（``clip_drop_to_zero_ignored``）。⛔ 不新增任何用户可见话术。

明确不拦（行为与改前必须完全一致）：
``fired >= 1`` 的真打空（照旧记账）、``clip_ref < 2``、脏值（原本整帧跳过）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter

PARAMS = arbiter_mod.VehicleClipParams(
    key="test:ClipZero256", short_reload_s=0.5, clip_capacity=6, drum=False)


def _sequence():
    return arbiter_mod.FireSequence(PARAMS, 0.0, drum=False, margin_s=0.6, max_s=10.0)


# --------------------------------------------------------- ① 未开火就清零 → 不记发数
def test_drop_to_zero_before_any_shot_is_ignored():
    sequence = _sequence()
    assert sequence.note_clip(3) is None            # 建参照值
    reason = sequence.note_clip(0)
    assert reason == "clip_drop_to_zero_ignored", reason
    assert sequence.clip_fired == 0, sequence.clip_fired
    assert sequence.fired_effective == 0, sequence.fired_effective
    assert sequence.clip_ref == 0, sequence.clip_ref
    assert sequence.clip_drop_at is None, "闸 C 的时间戳也不许被它点着"
    assert sequence.clip_zero_ignored == 1, sequence.clip_zero_ignored


# --------------------------------------------------------- ② 真打空照旧记账
def test_drop_to_zero_after_a_shot_still_counts():
    sequence = _sequence()
    assert sequence.note_clip(3) is None
    assert sequence.add_fired(0.1, margin_s=0.6, max_s=10.0) is True
    reason = sequence.note_clip(0, now=0.2)
    assert reason is None, "已有 you_fired 的掉零是真打空，不许拦"
    assert sequence.clip_fired == 3, sequence.clip_fired
    assert sequence.fired_effective == 3, sequence.fired_effective
    assert sequence.clip_drop_at == 0.2, sequence.clip_drop_at
    assert sequence.clip_zero_ignored == 0, sequence.clip_zero_ignored


# --------------------------------------------------------- ③ 老 mod（shell=None）同样适用
def test_old_mod_without_shell_is_guarded_too():
    sequence = _sequence()
    assert sequence.note_clip(4, shell=None) is None
    reason = sequence.note_clip(0, shell=None)
    assert reason == "clip_drop_to_zero_ignored", reason
    assert sequence.clip_fired == 0, sequence.clip_fired
    assert sequence.clip_ref == 0, sequence.clip_ref


# --------------------------------------------------------- ④ 参照值 < 2 不拦（原路径）
def test_small_reference_is_not_guarded():
    sequence = _sequence()
    assert sequence.note_clip(1) is None            # ref = 1
    reason = sequence.note_clip(0)
    assert reason is None, "clip_ref < 2 走原路径"
    assert sequence.clip_fired == 1, sequence.clip_fired
    assert sequence.clip_zero_ignored == 0, sequence.clip_zero_ignored


# --------------------------------------------------------- ⑤ 拦过之后：新参照、后续照常
def test_after_the_guard_a_later_real_burst_still_counts():
    sequence = _sequence()
    assert sequence.note_clip(5) is None
    assert sequence.note_clip(0) == "clip_drop_to_zero_ignored"
    # 补满 → 打掉 4 发（有 you_fired）→ 照旧记账
    assert sequence.note_clip(6) is None
    assert sequence.add_fired(1.0, margin_s=0.6, max_s=10.0) is True
    assert sequence.note_clip(2, now=1.1) is None
    assert sequence.clip_fired == 4, sequence.clip_fired
    assert sequence.clip_zero_ignored == 1, sequence.clip_zero_ignored
