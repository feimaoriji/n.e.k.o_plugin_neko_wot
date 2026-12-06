# -*- coding: utf-8 -*-
"""v2.73：``you_shot`` 降频（同类冷却 **20 s** + 比例门槛 ``0.3 × alpha``）。

任务书 G-插件（2026-11-28，毛线线团派单）。**现场**：黑岩局 6 分 47 秒说了 **21 段**
（``you_shot`` 每梭一句）→ 用户拍板：**降频，照旧出声**（⛔ 不走气泡通道、⛔ 不做累计播报）。

规则（本文件逐条落用例）：

1. **同类冷却 20 秒**（整类一档：击穿 / 未击穿 / 连发都算同一类）；
2. **比例门槛**：``total < 0.3 × alpha`` → 不播（``alpha`` = ``you_shot.payload.alpha``，
   由 mod 给；``None`` / 缺失 / ``0`` / 非数值 → **跳过比例门槛**；比较用
   ``total >= round(0.3 × alpha)``，四舍五入到 int）；**只拦打穿但伤害太小**（``total > 0``）；
3. **未击穿（``dmg == 0`` / 「没打穿他。」）并入同一条 20 秒冷却**，不单独开档、
   也**不吃**比例门槛；
4. **豁免（不受本单任何限制）**：``you_killed`` / ``you_died`` / ``hp_critical`` /
   ``battle_end`` / ``you_fuze`` / ``you_shell_params`` / ``you_sight_ready``；
5. 其余事件一律不变（本单没碰它们的档位 / 冷却 / 文案）。

| 闸 | 用例 |
|---|---|
| a) 20 秒内第二梭被冷却挡；过了 20 秒能再说（冷却不是永久静音） | ``test_a_second_burst_within_twenty_seconds_is_dropped`` |
| b) ``dmg=2 / alpha=550`` → 挡，留 ``alpha_ratio(0.3*550=165)`` | ``test_b_tiny_pen_is_blocked_by_the_alpha_ratio`` |
| c) ``dmg=200 / alpha=550`` → 过；边界 165 过、164 挡 | ``test_c_big_pen_passes_and_the_boundary_is_inclusive`` |
| d) ``alpha`` 为 None/0/负数/字符串/布尔/NaN → 跳过门槛；但 20 秒冷却仍生效 | ``test_d_missing_or_dirty_alpha_skips_the_ratio_gate_only`` |
| e) 未穿与击穿**共用**一条冷却（两个方向都验）；未穿不吃比例门槛 | ``test_e_non_pen_and_pen_share_the_same_cooldown`` |
| f) 7 个豁免事件在 ``you_shot`` 冷却中照常出声 | ``test_f_the_seven_exempt_events_still_speak`` |
| g) ``alpha`` 从原始 ``you_shot`` 带进派生 payload（未穿不带） | ``test_g_alpha_rides_into_the_derived_payload`` |
| h) 老 mod 路径（无 ``you_fired`` 的累计窗口）同样受门槛与冷却管 | ``test_h_legacy_clip_window_obeys_the_same_gate`` |
| i) 表 / 常量 / 纯函数逐值锁定 | ``test_i_tables_and_pure_helpers_are_pinned`` |

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）；
本文件**不**归零 ``you_shot`` 的同类冷却 —— 那正是本单要验的东西。
"""

from __future__ import annotations

import math

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

ARENA = "arena-v273"
# 2.0s 短装填 / 容量 1（单管车）：一发一梭、未穿会播「没打穿他。」；收口 = 首发 + 1.3s
SOLO = "test:Solo273"
# 0.02s 短装填 / 容量 4（弹夹车）：老 mod 路径的累计窗口用
CLIP4 = "test:Clip273"
TABLE = {
    SOLO: {"short_reload_s": 2.0, "clip_capacity": 1, "drum": False},
    CLIP4: {"short_reload_s": 0.02, "clip_capacity": 4, "drum": False},
}

EXEMPT = (
    "you_killed",
    "you_died",
    "hp_critical",
    "battle_end",
    "you_fuze",
    "you_shell_params",
    "you_sight_ready",
)

# ``alpha`` 的"键都没给"（与显式 ``None`` 分开：老 mod 是缺键，新 mod 给 None）
_MISSING = object()


def _frame(
    seq,
    events,
    *,
    vehicle,
    alive=True,
    mode="battle",
    health_ratio=0.9,
    result=None,
):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me={"vehicle": vehicle, "health_ratio": health_ratio, "alive": alive},
        team={},
        arena=None,
        result=result,
        mode_kind="standard",
        events=tuple(events),
    )


class _Drive:
    """帧 seq / 事件 seq 各自递增（事件 seq 必须全局单调，否则 arbiter 判数据端重启）。

    额外记下 ``_emit`` 出去的每条派生 payload（验 alpha 是否跟着派生事件走）。
    """

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v273")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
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
        """一条 ``you_fired``（mod v1.54：每开一发一条）。"""
        self.fire_idx += 1
        return self.event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg, *, alpha=_MISSING):
        """一条 ``you_shot``；``dmg == 0`` = 命中未穿，``dmg > 0`` = 穿。

        ``alpha`` 缺省 = **payload 里根本没有这个键**（老 mod）；显式给 ``None``
        才是新 mod 的"这车没有基准伤害"。
        """
        payload = {"victim_id": victim, "dmg": dmg}
        if alpha is not _MISSING:
            payload["alpha"] = alpha
        return self.event("you_shot", payload)

    def step(self, now, events=(), *, vehicle=None, alive=True, mode="battle", health_ratio=0.9, result=None):
        self.frame_seq += 1
        text = self.arb.observe(
            _frame(
                self.frame_seq,
                events,
                vehicle=vehicle or self.vehicle,
                alive=alive,
                mode=mode,
                health_ratio=health_ratio,
                result=result,
            ),
            now,
        )
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def drops(self, reason: str) -> list[str]:
        return [
            line
            for line in self.lines()
            if line.startswith("drop you_shot") and ("reason=%s" % reason) in line
        ]

    def said_event(self, event_id: str) -> list[str]:
        return [line for line in self.lines() if line.startswith(f"speak {event_id} ")]


def _solo_volley(d: _Drive, start: float, dmg: int, *, alpha=_MISSING, victim: int = 901):
    """单管车一发：``start`` 开火 → +0.1s 命中 → +1.3s 收口（返回收口那一帧的台词）。"""
    assert d.step(start, [d.fired()], vehicle=SOLO) is None
    assert d.step(start + 0.1, [d.shot(victim, dmg, alpha=alpha)], vehicle=SOLO) is None
    return d.step(start + 1.3, vehicle=SOLO)


# ============================================================ a) 20 秒同类冷却
def test_a_second_burst_within_twenty_seconds_is_dropped():
    """第一梭出声后，20 秒内的第二梭**丢弃**（留 ``type_cooldown(剩…s)``）；过了 20 秒能再说。

    黑岩局 6 分 47 秒 21 段的那条密度闸就是这一条：整类一档，击穿/未穿/连发都算同类。
    """
    d = _Drive(SOLO)
    assert _solo_volley(d, 0.0, 400) == "打了 400。"
    # 第二梭在 11.3s 收口：距上一句（1.3s）只有 10 秒 < 20 秒 → 被同类冷却挡。
    assert _solo_volley(d, 10.0, 400) is None
    dropped = d.drops("type_cooldown")
    assert len(dropped) == 1, d.lines()
    assert "type_cooldown(剩10.0s)" in dropped[0], dropped
    assert d.speak() == ["打了 400。"], d.speak()

    # 冷却不是永久静音：21.5s 开火、22.8s 收口（距上一句 21.5 秒 ≥ 20）→ 照说。
    assert _solo_volley(d, 21.5, 400) == "打了 400。"
    assert d.speak() == ["打了 400。", "打了 400。"], d.speak()


# ============================================================ b) 比例门槛：挡
def test_b_tiny_pen_is_blocked_by_the_alpha_ratio():
    """``dmg=2 / alpha=550`` → 门槛 165，2 < 165 → **不播**，留可对账的 ``alpha_ratio``。

    任务书 §规则 2 的实例；日志里 ``0.3*550=165`` 与判定用**同一个** threshold。
    """
    d = _Drive(SOLO)
    assert _solo_volley(d, 0.0, 2, alpha=550) is None
    assert d.speak() == [], d.speak()
    dropped = d.drops("alpha_ratio")
    assert len(dropped) == 1, d.lines()
    assert "alpha_ratio(0.3*550=165)" in dropped[0], dropped
    # 是比例门槛挡的，不是冷却挡的（两者原因必须能分开对账）
    assert not d.drops("type_cooldown"), d.lines()
    # 一句都没说 → 冷却没被烧掉：紧接着的一发大伤害照说。
    assert _solo_volley(d, 2.0, 200, alpha=550) == "打了 200。"


# ============================================================ c) 比例门槛：过 + 边界
def test_c_big_pen_passes_and_the_boundary_is_inclusive():
    """``dmg=200 / alpha=550`` → 过；边界 ``total == 165`` 过、``164`` 挡（``>=``，不是 ``>``）。"""
    d = _Drive(SOLO)
    assert _solo_volley(d, 0.0, 200, alpha=550) == "打了 200。"
    assert not d.drops("alpha_ratio"), d.lines()

    boundary = _Drive(SOLO)
    assert _solo_volley(boundary, 0.0, 165, alpha=550) == "打了 165。"
    assert not boundary.drops("alpha_ratio"), boundary.lines()

    below = _Drive(SOLO)
    assert _solo_volley(below, 0.0, 164, alpha=550) is None
    assert below.drops("alpha_ratio(0.3*550=165)"), below.lines()


# ============================================================ d) alpha 缺失/脏值 → 跳过门槛
def test_d_missing_or_dirty_alpha_skips_the_ratio_gate_only():
    """``alpha`` 为 None/缺键/0/负数/字符串/布尔/NaN → **不做比例门槛**（照说）。

    动态伤害车、自行火炮、查不到表的车都由 mod 给 None ——"不知道基准"不等于
    "伤害太小"，⛔ 不许拿默认值顶替。但 **20 秒同类冷却照旧生效**（任务书 §规则 2 末句）。
    """
    for alpha in (None, 0, -5, "550", True, math.nan, math.inf):
        d = _Drive(SOLO)
        assert _solo_volley(d, 0.0, 2, alpha=alpha) == "打了 2。", alpha
        assert not d.drops("alpha_ratio"), (alpha, d.lines())

    # 老 mod：payload 里根本没有 alpha 键
    legacy = _Drive(SOLO)
    assert _solo_volley(legacy, 0.0, 2) == "打了 2。"
    assert not legacy.drops("alpha_ratio"), legacy.lines()

    # 但 20 秒冷却仍生效：第二梭 10 秒后被挡（alpha 缺失不影响冷却那道闸）
    assert _solo_volley(legacy, 10.0, 2) is None
    assert legacy.drops("type_cooldown"), legacy.lines()


# ============================================================ e) 未穿共用冷却
def test_e_non_pen_and_pen_share_the_same_cooldown():
    """未击穿与击穿**共用**一条 20 秒冷却（两个方向都验）；未穿不吃比例门槛。

    任务书 §规则 3：``dmg == 0`` /「没打穿他」并入同一档，不单独开档。
    """
    # ① 未穿先说 → 10 秒后的击穿被同一条冷却挡
    first = _Drive(SOLO)
    assert _solo_volley(first, 0.0, 0) == "没打穿他。"
    assert _solo_volley(first, 10.0, 400) is None
    assert first.drops("type_cooldown"), first.lines()
    assert first.speak() == ["没打穿他。"], first.speak()

    # ② 反向：击穿先说 → 10 秒后的未穿同样被挡
    second = _Drive(SOLO)
    assert _solo_volley(second, 0.0, 400) == "打了 400。"
    assert _solo_volley(second, 10.0, 0) is None
    assert second.drops("type_cooldown"), second.lines()
    assert second.speak() == ["打了 400。"], second.speak()

    # ③ 未穿不吃比例门槛：dmg=0 + alpha=550 照旧出声（0 < 165 也不许挡）
    zero = _Drive(SOLO)
    assert _solo_volley(zero, 0.0, 0, alpha=550) == "没打穿他。"
    assert not zero.drops("alpha_ratio"), zero.lines()

    # ④ 冷却过了之后未穿照旧能说
    assert _solo_volley(zero, 21.5, 0, alpha=550) == "没打穿他。"


# ============================================================ f) 7 个豁免事件
def test_f_the_seven_exempt_events_still_speak():
    """``you_shot`` 正在 20 秒冷却里时，7 个豁免事件**照常出声**（任务书 §规则 4）。

    每个事件在**各自的一局**里验：先让 ``you_shot`` 说一句（进入冷却），再喂豁免事件。
    ⛔ 本单只加 ``you_shot`` 的闸，豁免清单一字节都不能被牵连 —— 这条用例就是那个承诺。
    """
    assert arbiter_mod.YOU_SHOT_THROTTLE_EXEMPT == frozenset(EXEMPT)

    def _locked_drive() -> _Drive:
        d = _Drive(SOLO)
        assert _solo_volley(d, 0.0, 400) == "打了 400。"
        # 冷却**确实**已经开始（不是靠下一句才发现）：1.3s 那句说出口的时刻被记下了。
        assert d.arb._last_type_at.get(arbiter_mod.YOU_SHOT_EVENT_ID) == 1.3
        return d

    # ① you_killed（critical / 击毁）
    killed = _locked_drive()
    assert killed.step(2.0, [killed.event("you_killed", {"kills": 1})]) is not None
    assert killed.said_event("you_killed"), killed.lines()

    # ② you_died（critical / 阵亡，GAP_BYPASS）
    died = _locked_drive()
    assert died.step(2.0, [died.event("you_died", {"deaths": 1})]) is not None
    assert died.said_event("you_died"), died.lines()

    # ③ hp_critical（派生 / 每局一次额度）：血量比 0.9 → 0.2
    critical = _locked_drive()
    assert critical.step(2.0, health_ratio=0.2) is not None
    assert critical.said_event("hp_critical"), critical.lines()

    # ④ battle_end（critical / 结算）
    ended = _locked_drive()
    end_payload = {
        "result": "win",
        "kills": 1,
        "dmg_dealt_total": 1200,
        "battle_seconds": 300,
        "ally_alive": 10,
        "ally_total": 15,
        "hits_taken": 2,
        "blocked_count": 0,
        "shots_fired": 5,
    }
    assert ended.step(2.0, [ended.event("battle_end", end_payload)]) is not None
    assert ended.said_event("battle_end"), ended.lines()

    # ⑤ you_fuze（warning / 引信换弹）
    fuze = _locked_drive()
    assert fuze.step(2.0, [fuze.event("you_fuze", {"kind": "damage", "value": 10})]) is not None
    assert fuze.said_event("you_fuze"), fuze.lines()

    # ⑥ you_shell_params（warning / 校炮）
    shell = _locked_drive()
    assert shell.step(
        2.0, [shell.event("you_shell_params", {"from": "screen", "to": "straight_armor"})]
    ) is not None
    assert shell.said_event("you_shell_params"), shell.lines()

    # ⑦ you_sight_ready（info / 红外就绪）
    sight = _locked_drive()
    assert sight.step(2.0, [sight.event("you_sight_ready", {})]) is not None
    assert sight.said_event("you_sight_ready"), sight.lines()

    # 每一个豁免 id 都不是 you_shot，也不吃 you_shot 的那条 20 秒闸。
    for event_id in EXEMPT:
        assert event_id != arbiter_mod.YOU_SHOT_EVENT_ID
        assert event_id in arbiter_mod.EVENT_LEVELS, event_id
        probe = arbiter_mod.Arbiter(min_gap_s=0.0)
        assert probe._cooldown.get(event_id) != 20.0, event_id


# ============================================================ g) alpha 跟着派生事件走
def test_g_alpha_rides_into_the_derived_payload():
    """``alpha`` 必须从原始 ``you_shot`` 带进派生的整梭 payload；未穿（``total == 0``）不带。

    比例门槛在 ``_pick`` 里读的是**派生 payload**（原始事件早在 ``_absorb_shots`` 就被摘掉了），
    所以接线断了的话门槛会静默失效 —— 这条用例专门盯接线。
    """
    d = _Drive(SOLO)
    assert _solo_volley(d, 0.0, 200, alpha=550) == "打了 200。"
    payloads = [payload for event_id, payload in d.emitted if event_id == "you_shot"]
    assert payloads, d.emitted
    assert payloads[0]["total"] == 200
    assert payloads[0]["alpha"] == 550, payloads[0]

    # 未穿不带 alpha（规则 3：不吃比例门槛），也就不会被误判成"伤害太小"
    zero = _Drive(SOLO)
    assert _solo_volley(zero, 0.0, 0, alpha=550) == "没打穿他。"
    zero_payloads = [payload for event_id, payload in zero.emitted if event_id == "you_shot"]
    assert zero_payloads and "alpha" not in zero_payloads[0], zero_payloads


# ============================================================ h) 老 mod 累计窗口同样受管
def test_h_legacy_clip_window_obeys_the_same_gate():
    """没有 ``you_fired`` 的老 mod 路径（``ClipBurstWindow``）也受比例门槛与 20 秒冷却管。

    两发 3 + 5 = 8：``alpha=20`` → 门槛 6 → 8 ≥ 6 过；``alpha=100`` → 门槛 30 → 挡。
    """
    passed = _Drive(CLIP4)
    assert passed.step(0.0, [passed.shot(1, 3, alpha=20), passed.shot(1, 5, alpha=20)], vehicle=CLIP4) is None
    assert passed.step(0.7, vehicle=CLIP4) == "连中 2 发，打了 8。"
    assert not passed.drops("alpha_ratio"), passed.lines()

    blocked = _Drive(CLIP4)
    assert blocked.step(
        0.0, [blocked.shot(1, 3, alpha=100), blocked.shot(1, 5, alpha=100)], vehicle=CLIP4
    ) is None
    assert blocked.step(0.7, vehicle=CLIP4) is None
    assert blocked.speak() == [], blocked.speak()
    assert blocked.drops("alpha_ratio(0.3*100=30)"), blocked.lines()

    # 同一台老路径的第二梭（10 秒后）→ 同一条 20 秒冷却
    assert passed.step(10.0, [passed.shot(1, 300, alpha=20)], vehicle=CLIP4) is None
    assert passed.step(10.7, vehicle=CLIP4) is None
    assert passed.drops("type_cooldown"), passed.lines()


# ============================================================ i) 表 / 常量 / 纯函数
def test_i_tables_and_pure_helpers_are_pinned():
    """常量与纯函数逐值锁定：20.0 / 0.3 / 四舍五入 / 脏值 → None / reason 与判定同源。"""
    assert arbiter_mod.DERIVED_COOLDOWN_S[arbiter_mod.YOU_SHOT_EVENT_ID] == 20.0
    assert arbiter_mod.YOU_SHOT_EVENT_ID not in arbiter_mod.TYPE_COOLDOWN_S
    assert arbiter_mod.YOU_SHOT_ALPHA_RATIO == 0.3

    # 0.3 × alpha，四舍五入到 int（550 → 165；165 → 49.5 → 50；2 → 0.6 → 1）
    assert arbiter_mod._alpha_ratio_threshold(550) == 165
    assert arbiter_mod._alpha_ratio_threshold(165) == 50
    assert arbiter_mod._alpha_ratio_threshold(2) == 1

    # alpha 读值：None / 缺键 / 0 / 负数 / 布尔 / 字符串 / NaN / Inf → None（跳过门槛）
    assert arbiter_mod._you_shot_alpha({"alpha": 550}) == 550.0
    assert arbiter_mod._you_shot_alpha({"alpha": 550.0}) == 550.0
    for dirty in (None, 0, -1, True, "550", math.nan, math.inf):
        assert arbiter_mod._you_shot_alpha({"alpha": dirty}) is None, dirty
    assert arbiter_mod._you_shot_alpha({}) is None
    assert arbiter_mod._you_shot_alpha(None) is None

    # reason 与判定同源：164 挡、165 过，日志里的 threshold 就是比较用的那个数
    assert (
        arbiter_mod._you_shot_alpha_reason({"total": 164, "alpha": 550})
        == "alpha_ratio(0.3*550=165)"
    )
    assert arbiter_mod._you_shot_alpha_reason({"total": 165, "alpha": 550}) is None
    # 未击穿 / 全跳（total == 0）与 alpha 缺失 → 本闸放行
    assert arbiter_mod._you_shot_alpha_reason({"total": 0, "alpha": 550}) is None
    assert arbiter_mod._you_shot_alpha_reason({"total": 2}) is None
    assert arbiter_mod._you_shot_alpha_reason({"total": 2, "alpha": 0}) is None
