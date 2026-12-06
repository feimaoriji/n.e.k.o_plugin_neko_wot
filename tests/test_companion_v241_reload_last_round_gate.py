"""v2.41：整梭窗口打开期间压制 ``reload_detail`` 的「最后一发」。

背景（2026-11-15 17:38 绝密信号局，T50 4 发弹夹打空）：整梭窗口要 3~5s 才收口，
而「最后一发」在 ``clip 2→1`` 那一刻就成立 → **必然**抢在整梭总结前面出口，
同一次爆发变成两句、听感只剩「最后一发」（mod 侧 replay 误判是另一半原因，另单修）。

本单只加一道窄闸（不改任何其它档）：

* 有**未收口**的开火序列（``Arbiter._fire_seq`` 非空）→ 这条 ``last_round``
  **静默丢弃**（⛔ 不排队、不延迟、不补报）＋一行 ``reload trace: reason=clip_window_open``；
* **v2.41b（2026-11-15 22:2x 用户拍板 A）**：原先"只压非自动装填机"的例外**取消** ——
  45t 那类 4 发弹鼓车每梭也照样说「最后一发」抢戏（22:18 现场），而且白占
  ``speech_burst`` 预算。现在弹鼓车/自动装填机同样压掉。
* ``drum_empty`` / ``drum_full`` / ``interrupt_*`` / ``shell_swap`` 一个字都不动。

自检闸（a~d）：

| 闸 | 用例 |
|---|---|
| a) 窗口开着时 last_round 不出声（并留 trace） | ``test_a_last_round_is_muted_while_the_fire_window_is_open`` |
| b) 反向对照 A：没有窗口时照常出口 | ``test_b_last_round_still_speaks_without_a_fire_window`` |
| c) 反向对照 B：窗口已收口后再来 → 照常出口 | ``test_c_last_round_speaks_after_the_fire_window_closed`` |
| d) 弹鼓车（autoreloader=True）**同样**被压（v2.41b） | ``test_d_autoloader_last_round_is_also_muted`` |


⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

ARENA = "arena-v241"
# T50/51 口径：短装填 1.5s / 容量 4 → v2.38 分档余量 1.5s → 单发序列窗口 = 1.5+1.5 = 3.0s
CLIP_CAR = "test:Clip4_241"
TABLE = {CLIP_CAR: {"short_reload_s": 1.5, "clip_capacity": 4, "drum": False}}
LAST_TEXT = "最后一发。"


def _frame(seq, events=(), *, vehicle=CLIP_CAR, gun=None, alive=True, mode="battle"):
    me = {"vehicle": vehicle, "health_ratio": 0.9, "alive": alive}
    if gun is not None:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me=me,
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


def _gun(clip_now, *, clip_size=4, autoreloader=False, reloading=False, shell="AP"):
    """一帧 ``me.gun``：默认是 4 发弹夹车（``autoreloader`` 为假）。"""
    return {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "reloading": reloading,
    }


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判数据端重启）。"""

    def __init__(self, **kwargs) -> None:
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v241")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.said: list[str | None] = []

    def fired(self):
        """一条 ``you_fired``（mod v1.54：每开一发一条）。"""
        self.fire_idx += 1
        self.event_seq += 1
        return {
            "seq": self.event_seq,
            "id": "you_fired",
            "ts": 1000.0,
            "payload": {"fire_idx": self.fire_idx, "gun": 1},
        }

    def step(self, now, events=(), *, gun=None, vehicle=CLIP_CAR):
        self.frame_seq += 1
        text = self.arb.observe(_frame(self.frame_seq, events, vehicle=vehicle, gun=gun), now)
        self.said.append(text)
        return text

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def traces(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("reload trace: reason=clip_window_open")]

    def reload_speaks(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("speak reload_detail")]


def _climb_to_one_round(d, start, *, autoreloader=False):
    """把弹夹从 4 打到 1（基线 → 3 → 2 → 1），返回 ``clip 2→1`` 那一帧的返回值。"""

    def gun(clip_now):
        return _gun(clip_now, autoreloader=autoreloader)

    assert d.step(start, gun=gun(4)) is None       # 基线帧
    assert d.step(start + 0.4, gun=gun(3)) is None
    assert d.step(start + 0.7, gun=gun(2)) is None
    return d.step(start + 1.0, gun=gun(1))         # clip 2→1 = last_round 边沿


# ============================================================ a) 窗口开着 → 压掉
def test_a_last_round_is_muted_while_the_fire_window_is_open():
    """开火序列还没收口时，``clip 2→1`` 那句「最后一发。」**不出声**，只留一行 trace。"""
    d = _Drive()
    assert d.step(0.0, gun=_gun(4)) is None
    assert d.step(0.1, [d.fired()], gun=_gun(4)) is None
    assert d.arb._fire_seq is not None, "这一发之后窗口应当开着"

    said = _climb_to_one_round(d, 0.3)

    assert said is None, said
    assert all(text is None for text in d.said), d.said
    assert not d.reload_speaks(), d.lines()
    assert not [line for line in d.lines() if line.startswith("drop reload_detail")], "静默丢弃，不排队"
    traces = d.traces()
    assert traces, d.lines()
    assert "fired=1" in traces[0], traces[0]
    assert "left=" in traces[0], traces[0]

    # 改动 2「绝不补报」：窗口收口之后也不许回头补这句（整梭总结已说明这一梭的结果）。
    # v2.46：这一梭的 ``fired`` 现在是 3（``you_fired`` 1 条 + clip 4→3→2→1 的三发差值；
    # 见 ``FireSequence.note_clip``）→ 收口时照实说一句空梭总结。这正是"窗口开着只压
    # last_round、收口后由整梭总结说话"的设计，不是回归。
    # v2.54 闸 C：本梭最后一次真掉弹在 1.3s（climb 的 4→3→2→1 最后一滴）→
    # hold = 1.3 + max(short 1.5 + margin 1.5, CLIP_DROP_HOLD_S 1.8) = 4.3s → 3.2s 收不了口
    assert d.step(3.2, gun=_gun(1)) is None
    assert d.arb._fire_seq is not None, "闸 C 期间窗口必须还开着"
    assert d.step(4.31, gun=_gun(1)) == "三发全飞，这梭子白打了。"   # 4.31：越过 4.3 的浮点边界
    assert d.arb._fire_seq is None
    assert d.step(5.3, gun=_gun(1)) is None
    assert d.step(5.6, gun=_gun(1)) is None
    assert not d.reload_speaks(), "窗口收口后不许补报「最后一发」"
    assert not any(LAST_TEXT in (text or "") for text in d.said), d.said


# ============================================================ b) 没有窗口 → 照常说
def test_b_last_round_still_speaks_without_a_fire_window():
    """反向对照 A：没有开火序列（老 mod / 没开炮）时，``last_round`` 必须照常出口。"""
    d = _Drive()
    said = _climb_to_one_round(d, 0.0)

    assert d.arb._fire_seq is None
    assert said == LAST_TEXT, said
    assert len(d.reload_speaks()) == 1, d.lines()
    assert not d.traces(), d.lines()


# ============================================================ c) 窗口已收口 → 照常说
def test_c_last_round_speaks_after_the_fire_window_closed():
    """反向对照 B：窗口收口之后再来的 ``last_round`` 照常出口（闸只看"未收口"）。"""
    d = _Drive()
    assert d.step(0.0, gun=_gun(4)) is None
    assert d.step(0.1, [d.fired()], gun=_gun(4)) is None
    assert d.arb._fire_seq is not None
    # 单发窗口 deadline = 0.1 + 1.5 + 1.5 = 3.1s；v2.54 闸 C：3.2s 那一帧 clip 4→3 真掉弹 →
    # hold = 3.2 + max(short 1.5 + margin 1.5, 1.8) = 6.2s（闸 C 只抬不压，收口仍只有一次）
    assert d.step(3.2, gun=_gun(3)) is None
    assert d.arb._fire_seq is not None, "闸 C 期间窗口必须还开着"
    # 这一梭只掉 1 发（you_fired=1 + clip 4→3）→ 单发打飞，按 v2.43/v2.53 口径**静默**收口
    assert d.step(6.21, gun=_gun(3)) is None
    assert d.arb._fire_seq is None, "窗口应当在 6.21s 这一帧收口"
    assert d.step(6.4, gun=_gun(2)) is None
    said = d.step(6.6, gun=_gun(1))

    assert said == LAST_TEXT, said
    assert not d.traces(), d.lines()


# ============================================================ d) 弹鼓车同样被压
def test_d_autoloader_last_round_is_also_muted():
    """v2.41b：``autoreloader=True``（真·自动装填机 / 弹鼓车，如 45t）的「最后一发」照样压掉。

    现场：45t 4 发弹鼓第 3 发之后 ``clip 2→1`` 说「最后一发。」，整梭总结 6 秒后才出口
    → 听感"被最后一发抢了"，还白占 ``speech_burst`` 预算（连带饿死「鼓空了」/受击）。
    鼓里剩 1 发没有行动价值（只能打完），整梭总结本身会说结果。
    """
    d = _Drive()
    assert d.step(0.0, gun=_gun(4, autoreloader=True)) is None
    assert d.step(0.1, [d.fired()], gun=_gun(4, autoreloader=True)) is None
    assert d.arb._fire_seq is not None, "这一发之后窗口应当开着"

    said = _climb_to_one_round(d, 0.3, autoreloader=True)

    assert said is None, said
    assert not d.reload_speaks(), d.lines()
    traces = d.traces()
    assert traces, d.lines()
    # 窗口收口后也不许补报（与 a) 同一条"绝不补报"规矩）
    # v2.46：fired 按 clip 4→1 修正成 3 → 收口时是一句空梭总结（不是「最后一发」）。
    # v2.54 闸 C：最后一次真掉弹在 1.3s → 收口 hold 到 1.3 + max(3.0, 1.8) = 4.3s
    assert d.step(3.2, gun=_gun(1, autoreloader=True)) is None
    assert d.step(4.31, gun=_gun(1, autoreloader=True)) == "三发全飞，这梭子白打了。"
    assert not d.reload_speaks(), d.lines()
    assert not any(LAST_TEXT in (text or "") for text in d.said), d.said


# ============================================================ e) 弹鼓车没窗口 → 照常说
def test_e_autoloader_last_round_still_speaks_without_a_fire_window():
    """反向对照 C（v2.41b）：弹鼓车没有开火序列时「最后一发」照常出口 —— 闸只看窗口，不看车型。"""
    d = _Drive()
    said = _climb_to_one_round(d, 0.0, autoreloader=True)

    assert d.arb._fire_seq is None
    assert said == LAST_TEXT, said
    assert len(d.reload_speaks()) == 1, d.lines()
    assert not d.traces(), d.lines()

