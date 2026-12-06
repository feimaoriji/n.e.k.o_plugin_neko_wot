"""v2.54：闸 C「弹夹还在掉就不许收口」——修机关炮一梭被劈成两句。

真机证据（2026-11-22 01:32，Vz.71 T 机关炮，弹夹 64）：

    fire seq close ... fired=16 hit=12 pen=7  total=220 span=0.00s cap=10.00s reason=deadline clip=41
    fire seq close ... fired=38 hit=21 pen=15 total=458 span=0.00s cap=10.00s reason=empty    clip=0

同一梭被念成两句（「一梭糊了 220」+「一梭糊了 458」），而 mod.log 同一时段是 22 穿 / 678 伤 ——
数据没丢，是窗口把一梭劈开了。根因：`first_bound = 首发 + 短装填×(容量−1) + 余量`，
Vz.71 静态表 `short=0.05`（理论 3.75s）比真机节奏（~0.1s/发、实际 6.4s）快 → 时间先到；
闸 A 只看 `clip_now == 0`、闸 B 只看 `clip_eta`（机关炮常为 None/0），都不覆盖
"弹夹还在持续下降"这个事实。

v2.54 加**闸 C**：`clip_drop_at`（最近一次真掉弹的时刻）之后
`max(short+margin, CLIP_DROP_HOLD_S=1.8)` 秒内不许收口，硬顶仍是本梭 `cap_s`。

本文件四条：

1. 机关炮整梭不再被劈（7 帧、每帧掉 10 发 → **只出口 1 条**、`fired >= 60`）；
2. 停火后 `CLIP_DROP_HOLD_S` 一到**恰好**收口一次（不多不少）；
3. 单发车回归：闸 C 不改变 v2.53 行为（无掉弹证据时逐字段一致），且窗口内的两发仍合并；
4. 打空仍走闸 A（`reason=empty`、1.0s 宽限），闸 C 不许抢。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

ARENA = "arena-v254"
AUTO = "test:Vz71_254"     # short 0.05 / cap 64 / aim 2.0（真机 Vz.71 T 的形状）
SOLO = "test:Solo254"      # short 2.0 / cap 1（单发车）
TABLE = {
    AUTO: {"short_reload_s": 0.05, "clip_capacity": 64, "drum": False, "aim_time_s": 2.0},
    SOLO: {"short_reload_s": 2.0, "clip_capacity": 1, "drum": False},
}


def _frame(seq, events, *, vehicle, gun=None):
    me = {"vehicle": vehicle, "health_ratio": 0.9, "alive": True}
    if gun is not None:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=ARENA,
        me=me,
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


class _Drive:
    """一帧一次 `observe`；记下出口的 `you_shot` payload 与日志行。"""

    def __init__(self, vehicle: str, *, table: dict | None = None) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v254")
        self.arb = arbiter_mod.Arbiter(
            logger=self.log, min_gap_s=0.0, vehicle_clip_params=TABLE if table is None else table)
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.payloads: list[dict] = []
        original = self.arb._emit

        def _spy(out, event_id, frame, payload):
            if event_id == "you_shot":
                self.payloads.append(dict(payload or {}))
            return original(out, event_id, frame, payload)

        self.arb._emit = _spy

    def _event(self, event_id, payload):
        self.event_seq += 1
        return {"seq": self.event_seq, "id": event_id, "ts": 1000.0, "payload": payload}

    def step(self, now, *, clip=None, fired=False, vehicle=None):
        self.frame_seq += 1
        events = []
        if fired:
            self.fire_idx += 1
            events.append(self._event("you_fired", {"fire_idx": self.fire_idx, "gun": 0}))
        gun = None if clip is None else {"clip_now": clip}
        self.arb.observe(
            _frame(self.frame_seq, events, vehicle=vehicle or self.vehicle, gun=gun), now)

    def lines(self):
        return [rec.split(": ", 1)[1] if ": " in rec else rec for rec in self.log.records]

    def closes(self):
        return [line for line in self.lines() if line.startswith("fire seq close")]


# ------------------------------------------------ ① 机关炮整梭不许被劈
def test_autocannon_magazine_not_split():
    d = _Drive(AUTO)
    # 7 帧、1s 一帧、每帧掉 10 发（64 → 54 → … → 4），每帧一条 you_fired
    clips = [64, 54, 44, 34, 24, 14, 4]
    for index, clip in enumerate(clips):
        d.step(float(index), clip=clip, fired=True)
        assert d.payloads == [], "第 %d 帧就收口了（闸 C 没拦住）" % index
    # 停手（clip 不再掉）后再推进：此时才允许收口
    for moment in (8.0, 10.0, 12.0):
        d.step(moment, clip=4)
    assert len(d.payloads) == 1, d.payloads
    payload = d.payloads[0]
    assert payload.get("fired", 0) >= 60, payload
    assert len(d.closes()) == 1, d.closes()
    assert "reason=clip_dropping" in d.closes()[0], d.closes()


# ------------------------------------------------ ② 停火后 hold 到点收口
def test_clip_drop_hold_expires():
    d = _Drive(AUTO)
    d.step(0.0, clip=64, fired=True)      # 建参照值，不算掉弹
    d.step(1.0, clip=54, fired=True)      # 真掉弹 → clip_drop_at = 1.0
    d.step(2.0, clip=44, fired=True)      # clip_drop_at = 2.0 → hold = 3.8
    d.step(3.5, clip=44)                  # 还没到 3.8
    assert d.payloads == [], "hold 没到就收口了"
    d.step(3.8, clip=44)                  # 恰好到点 → 收口一次
    assert len(d.payloads) == 1, d.payloads
    d.step(5.0, clip=44)
    d.step(7.0, clip=44)
    assert len(d.payloads) == 1, d.payloads
    assert len(d.closes()) == 1, d.closes()
    assert "reason=clip_dropping" in d.closes()[0], d.closes()


# ------------------------------------------------ ③ 单发车回归（闸 C 不改变口径）
def test_single_shot_regression():
    """单发车：闸 C **不改变** v2.53 的行为，也不劈梭。

    * 无 `me.gun`（读不到弹夹）= v2.53 的时间路径；有 `me.gun` 但弹夹**没在掉**
      （`clip_drop_at` 恒 None）→ 两者的出口 payload 必须逐字段相同；
    * 窗口内的两发（1.2s < margin 1.3s）仍合并成一梭。
    """
    def _run(with_gun: bool, gap: float) -> list[dict]:
        d = _Drive(SOLO)
        d.step(0.0, clip=1 if with_gun else None, fired=True)
        d.step(gap, clip=1 if with_gun else None, fired=True)
        for moment in (gap + 1.0, gap + 2.0, gap + 3.0, gap + 4.0):
            d.step(moment, clip=1 if with_gun else None)
        return d.payloads

    merged_with = _run(False, 1.2)
    merged_without = _run(True, 1.2)
    assert merged_with == merged_without, (merged_with, merged_without)
    assert len(merged_with) == 1, merged_with
    assert merged_with[0].get("fired") == 2, merged_with[0]

    # 间隔超过 margin（1.5s > 1.3s）时 v2.53 本来就是两梭 —— 闸 C 不许把它变成"一梭"，
    # 但也不许多劈（两种读法都与 v2.53 的对照逐字段一致）。
    split_with = _run(False, 1.5)
    split_without = _run(True, 1.5)
    assert split_with == split_without, (split_with, split_without)


# ------------------------------------------------ ④ 打空仍走闸 A
def test_empty_still_closes():
    d = _Drive(AUTO)
    d.step(0.0, clip=64, fired=True)
    d.step(1.0, clip=54, fired=True)
    d.step(2.0, clip=20, fired=True)
    d.step(3.0, clip=0, fired=True)       # 打空 → 闸 A：empty_seen_at=3 → 宽限到 4.0
    assert d.payloads == [], d.payloads
    d.step(3.9, clip=0)                   # 宽限未到
    assert d.payloads == [], d.payloads
    d.step(4.0, clip=0)                   # 闸 A 的 1.0s 宽限到点
    assert len(d.payloads) == 1, d.payloads
    closes = d.closes()
    assert len(closes) == 1, closes
    assert "reason=empty" in closes[0], closes
    assert "reason=clip_dropping" not in closes[0], closes
