"""v2.53：重新启用「单发命中未穿」播报（弹夹/弹鼓车在爆发期间豁免）。

产品口径（用户 2026-11-22 拍板）：

* **单管车 / 双管车的单发模式**：一发没穿就说「没打穿他。」（恢复 v2.40 的行为）；
* **弹夹车 / 弹鼓车**（本梭 ``clip_capacity >= 2``，含机关炮）在爆发期间**静默** ——
  一梭几发、连续开火，逐发念"没打穿他"就是噪音，这类车本来就该由整梭模板说话；
* **打飞**（一发没中）**维持静默**，reason 仍是 ``single_miss``；
* **整梭**（``fired >= 2``）各档一个字节都不动（含 ``autocannon`` / ``salvo`` / ``clip_*``）。

判据只用一个静态量：``_close_fire_sequence`` 出口 payload 里的 ``clip_capacity``
（开梭时按本车有效容量定死）。⛔ 不用 ``drum`` 标记 —— 运行时 ``autoreloader`` 为真的
单管车也会被标成 drum，拿它当判据会把"该播"的那一类误静音。

本文件八条：

1. 单管（容量 1）→ 播「没打穿他。」、无 drop；
2. **缺键**（老 payload / 非弹夹车）→ 同样播（保守方向：缺键不能把单管车静音）；
3. 弹夹车（容量 4）→ 静默 + ``single_hit_no_pen_burst``；
4. 机关炮（容量 64）→ 静默 + 同上；
5. 打飞（``hit=0``）→ 静默 + ``single_miss``，且**绝不**念「没打穿他」；
6. 打穿（``pen>=1``）→ 仍是「打了 N。」、无 drop；
7. 整梭（``fired>=2``，含 ``autocannon``）→ 与 v2.52 **逐字节一致**；
8. **端到端**：真实路径（``_close_fire_sequence`` → ``_flush_fire_bursts``）跑一台表里查不到、
   ``me.gun.clip_size=1`` 的单管车 → 出口 payload **带 ``clip_capacity`` 键且值 < 2**、
   日志尾巴有 ``cap=1``、并真的说出「没打穿他。」（防"永远静默"）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

ARENA = "arena-v253"
SOLO = "test:Solo253"        # short 2.0 / cap 1（单管车：会播）
CLIP = "test:Clip253"        # short 0.02 / cap 4（弹夹车：静默）
AUTO = "test:Auto253"        # short 0.02 / cap 64（机关炮：静默）
WIDE = "test:Wide253"        # short 1.0 / cap 5（整梭不动）
TABLE = {
    SOLO: {"short_reload_s": 2.0, "clip_capacity": 1, "drum": False},
    CLIP: {"short_reload_s": 0.02, "clip_capacity": 4, "drum": False},
    AUTO: {"short_reload_s": 0.02, "clip_capacity": 64, "drum": False},
    WIDE: {"short_reload_s": 1.0, "clip_capacity": 5, "drum": False},
}

OWN_LINE = "没打穿他。"


def _frame(seq, events, *, vehicle, gun=None, alive=True):
    me = {"vehicle": vehicle, "health_ratio": 0.9, "alive": alive}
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
    """帧/事件 seq 各自递增；额外记下 `_emit` 出去的每条**派生 payload**（端到端用例要查）。"""

    def __init__(self, vehicle, *, table=None, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v253")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE if table is None else table)
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.said: list[str | None] = []
        self.emitted: list[tuple[str, dict]] = []
        original = self.arb._emit

        def _spy(out, event_id, frame, payload):
            self.emitted.append((event_id, dict(payload or {})))
            return original(out, event_id, frame, payload)

        self.arb._emit = _spy

    def event(self, event_id, payload=None):
        self.event_seq += 1
        return {"seq": self.event_seq, "id": event_id, "ts": 1000.0, "payload": payload or {}}

    def fired(self):
        self.fire_idx += 1
        return self.event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg):
        return self.event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, gun=None):
        self.frame_seq += 1
        text = self.arb.observe(_frame(self.frame_seq, events, vehicle=self.vehicle, gun=gun), now)
        self.said.append(text)
        return text

    def lines(self):
        return [rec.split(": ", 1)[1] if ": " in rec else rec for rec in self.log.records]

    def drops(self, reason: str) -> list[str]:
        return [line for line in self.lines()
                if line.startswith("drop you_shot ") and ("reason=%s" % reason) in line]


def _render(payload: dict, *, fire_burst: bool = True) -> str | None:
    """直接喂 ``_render_fire_burst`` 的纯函数口径（payload 形状 = 出口那一份）。"""
    drive = _Drive(SOLO)
    body = dict(payload)
    if fire_burst:
        body["fire_burst"] = True
    return drive.arb._render_fire_burst(body)


# ------------------------------------------------------- ①② 单管 / 缺键 → 播
def test_single_barrel_capacity_one_is_spoken():
    assert _render({"fired": 1, "hit": 1, "pen": 0, "total": 0, "clip_capacity": 1}) == OWN_LINE


def test_missing_clip_capacity_still_speaks():
    """缺键 = 拿不到"这是弹夹车"的证据 → 按单管口径播（⛔ 不许把该播的静音掉）。"""
    assert _render({"fired": 1, "hit": 1, "pen": 0, "total": 0}) == OWN_LINE
    # 脏值同样按"不是弹夹车"处理（bool 是 int 子类，必须排掉）
    for dirty in (True, "4", 4.0, None):
        assert _render({"fired": 1, "hit": 1, "pen": 0, "total": 0, "clip_capacity": dirty}) == OWN_LINE, dirty


# -------------------------------------------------- ③④ 弹夹 / 机关炮 → 静默
def test_clip_tank_is_silent():
    assert _render({"fired": 1, "hit": 1, "pen": 0, "total": 0, "clip_capacity": 4}) is None


def test_autocannon_is_silent_too():
    assert _render({"fired": 1, "hit": 1, "pen": 0, "total": 0, "clip_capacity": 64}) is None


# ----------------------------------------------------------- ⑤ 打飞 → 静默
def test_miss_is_still_silent():
    assert _render({"fired": 1, "hit": 0, "pen": 0, "total": 0, "clip_capacity": 1}) is None


# ----------------------------------------------------------- ⑥ 打穿 → 照旧
def test_penetration_is_unchanged():
    assert _render({"fired": 1, "hit": 1, "pen": 1, "total": 411, "clip_capacity": 4}) == "打了 411。"


# --------------------------------------------------- ⑦ 整梭各档逐字节不变
def test_whole_clip_tiers_are_byte_identical():
    # 2 发全中零穿（整梭档，与 容量 无关）
    assert _render({"fired": 2, "hit": 2, "pen": 0, "total": 0, "clip_capacity": 2}) == "二发二中零穿，全跳开了……"
    # 机关炮整梭：只报总伤害
    assert _render({"fired": 3, "hit": 3, "pen": 0, "total": 240,
                    "clip_capacity": 64, "autocannon": True}) == "一梭糊了 240。"
    # 有发没中（pens < fired）→ 仍走 ``clip_pen_missed``（「二发一穿，500。」），不许被单发档抢走
    assert _render({"fired": 2, "hit": 1, "pen": 1, "total": 500, "clip_capacity": 2}) == "二发一穿，500。"
    # 中而未穿 + 有穿 → ``clip_hit_pen``
    assert _render({"fired": 2, "hit": 2, "pen": 1, "total": 500, "clip_capacity": 2}) == "二发二中一穿，500。"


# ------------------------------------------------------------- ⑧ 端到端
def test_end_to_end_single_barrel_payload_carries_capacity_and_speaks():
    """真实路径：表里查不到 + ``me.gun.clip_size=1`` → payload 带 ``clip_capacity=1`` → 播。

    这条专治"字段没填/被白名单吞掉"：只要 ``clip_capacity`` 漏了或被过滤，渲染就会走
    "缺键 → 播"，看起来仍然是播 —— 所以这里**同时**断言出口 payload 里真有这个键。
    """
    d = _Drive(SOLO, table={})          # 空表 → 走 fallback 参数
    assert d.step(0.0, [d.fired()], gun={"clip_size": 1}) is None
    assert d.step(0.1, [d.shot(701, 0)], gun={"clip_size": 1}) is None
    assert d.step(2.5, gun={"clip_size": 1}) == OWN_LINE, d.said
    payloads = [payload for event_id, payload in d.emitted if event_id == "you_shot"]
    assert payloads, d.emitted
    burst = [payload for payload in payloads if payload.get("fire_burst") is True]
    assert burst, payloads
    assert burst[0].get("clip_capacity") == 1, burst[0]
    closes = [line for line in d.lines() if line.startswith("fire seq close")]
    assert closes and closes[-1].rstrip().endswith("cap=1"), closes


def test_end_to_end_clip_tank_stays_silent_and_logs_the_burst_reason():
    d = _Drive(CLIP)
    assert d.step(0.0, [d.fired()], gun={"clip_size": 4}) is None
    assert d.step(0.1, [d.shot(702, 0)], gun={"clip_size": 4}) is None
    assert d.step(1.8, gun={"clip_size": 4}) is None
    assert d.said == [None, None, None], d.said
    assert len(d.drops("single_hit_no_pen_burst")) == 1, d.lines()
    payloads = [payload for event_id, payload in d.emitted if event_id == "you_shot"]
    burst = [payload for payload in payloads if payload.get("fire_burst") is True]
    assert burst and burst[0].get("clip_capacity") == 4, burst
