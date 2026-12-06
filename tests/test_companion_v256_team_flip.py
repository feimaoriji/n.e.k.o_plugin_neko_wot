"""v2.64：`team_numbers` **跨档翻转**豁免 15 秒同类冷却（每局 6 次额度）。

背景（2026-11-22 19:2x 用户拍板）：`team_numbers` 的 15 秒同类冷却是为了压"同侧抖动"，
但它连**局面反转**（优势↔劣势）也一起压了 —— 13v3 突然变成 8v9 这种必须立刻说的翻转，
只要距上句 <15 秒就被吞。derive 层那 3 秒防抖早已对翻转豁免（`derive._numbers_flip`），
缺的只是 15 秒这一层。

本单要的可观察行为：

1. 跨档翻转（`_numbers_side` adv↔dis）在 15 秒冷却内**照说**；
2. 同侧换档（big_advantage → small_advantage）/ 与 even 的变化**仍被压**；
3. 翻转每局 6 次额度（`TEAM_NUMBERS_FLIP_MAX_PER_BATTLE`），**只在说出口时扣**，换局归零；
4. 额度用完 → 翻转退回被 15 秒压，drop 原因含 `flip_capped`（面板有中文文案）。

⚠️ 翻转判定只有一处：`arbiter/derive.py::_numbers_flip`（derive 置一次性旗标，`_pick` 消费）。
⚠️ 帧间隔一律 4 秒（> derive 的 `NUMBERS_MIN_GAP_S = 3`）：让"15 秒冷却"这一层成为唯一
   可能拦住它的人；否则 3 秒防抖会先一步把变化吞掉，测的就不是本单那道闸了。
⚠️ 只用 **小优势↔小劣势**（15v14 ↔ 15v17）：大劣势会先触发 `team_behind`（warning 档），
   人数报点是 info 档、按设计要让位，那就看不到本单要验的那句了。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

FLIP_CAP = arbiter_mod.TEAM_NUMBERS_FLIP_MAX_PER_BATTLE
ARENA = "arena-v256"
ADV = 14      # 15v14 = 小优势（再多 1 台）
DIS = 17      # 15v17 = 小劣势（少 2 台）
STEP = 4.0    # > NUMBERS_MIN_GAP_S(3)，让"15 秒同类冷却"成为唯一变量


def _frame(seq, ally, enemy, *, arena=ARENA):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena,
        mode_kind="standard",
        me={"vehicle_name": "WZ-219", "health_ratio": 0.8, "alive": True},
        team={
            "ally_alive": ally,
            "ally_total": 15,
            "enemy_alive": enemy,
            "enemy_total": 15,
            "enemy_total_known": True,
        },
        events=(),
    )


class _Drive:
    def __init__(self, **kwargs) -> None:
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v256")
        kwargs.setdefault("min_gap_s", 0.0)
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.seq = 0
        self.said: list[str | None] = []

    def step(self, now, ally, enemy, *, arena=ARENA):
        self.seq += 1
        text = self.arb.observe(_frame(self.seq, ally, enemy, arena=arena), now)
        self.said.append(text)
        return text

    def lines(self):
        return [rec.split(": ", 1)[1] if ": " in rec else rec for rec in self.log.records]

    def drops(self, reason: str):
        return [line for line in self.lines()
                if line.startswith("drop team_numbers ") and ("reason=%s" % reason) in line]

    def flips(self) -> int:
        return int(getattr(self.arb, "_numbers_flip_count", 0))


# ------------------------------------------------- ① 两种翻转都能说出口
def test_flip_advantage_to_disadvantage_speaks_inside_the_cooldown():
    """小优势 → 小劣势（2 秒内）：v2.64 起翻转豁免 15 秒冷却，照说。"""
    d = _Drive()
    assert d.step(0.0, 15, 15) is None                    # 首帧只建基线
    assert d.step(4.0, 15, ADV) == "多 1 个，压上去。"     # even → adv（不算翻转，但首换档照说）
    said = d.step(6.0, 15, DIS)                           # adv → dis = 翻转，距上句 2 秒
    assert said == "少 2 个，稳一稳，等支援。", (said, d.lines())
    assert d.flips() == 1, d.flips()


def test_flip_disadvantage_to_advantage_speaks_inside_the_cooldown():
    """反方向（小劣势 → 小优势）同样豁免。"""
    d = _Drive()
    assert d.step(0.0, 15, 15) is None
    assert d.step(4.0, 15, DIS) == "少 2 个，稳一稳，等支援。"
    said = d.step(6.0, 15, ADV)
    assert said == "多 1 个，压上去。", (said, d.lines())
    assert d.flips() == 1, d.flips()


# ------------------------------------------------- ② 同侧 / 非翻转仍被 15 秒压
def test_same_side_tier_change_is_still_suppressed():
    """大优势 → 小优势（同侧换档）：不是翻转，仍被 15 秒同类冷却压掉。"""
    d = _Drive()
    assert d.step(0.0, 15, 15) is None
    assert d.step(4.0, 15, 12) == "收尾了，敌方还剩 12 个。"   # even → big adv（首次换档）
    assert d.step(8.0, 15, ADV) is None, "同侧换档必须继续被 15 秒冷却压"
    assert d.drops("type_cooldown"), d.lines()


def test_even_to_advantage_is_not_a_flip_and_stays_suppressed():
    """与 even 之间的变化不算翻转（`_numbers_flip` 只认 adv↔dis）。"""
    d = _Drive()
    assert d.step(0.0, 15, 15) is None
    assert d.step(4.0, 15, ADV) == "多 1 个，压上去。"
    assert d.step(8.0, 15, 15) is None, "adv → even 不是翻转，必须被压"
    assert d.drops("type_cooldown"), d.lines()
    # 再退回 adv 也不算翻转（even↔adv 永远是"非翻转"），仍然被压
    assert d.step(12.0, 15, ADV) is None


# ------------------------------------------------- ③ 每局额度
def _exhaust(d, start_t=4.0):
    """把翻转额度跑满：先 even→dis 打底（不算翻转），再 dis↔adv 交替。"""
    assert d.step(0.0, 15, 15) is None
    assert d.step(start_t, 15, DIS) == "少 2 个，稳一稳，等支援。"
    spoken = 0
    t = start_t
    for index in range(FLIP_CAP + 1):
        t += STEP
        enemy = ADV if index % 2 == 0 else DIS
        if d.step(t, 15, enemy):
            spoken += 1
    return spoken, t


def test_flip_quota_runs_out_and_degrades_to_cooldown():
    d = _Drive()
    spoken, _t = _exhaust(d)
    assert spoken == FLIP_CAP, "翻转额度 %d：应当只说 %d 次，实际 %d" % (FLIP_CAP, FLIP_CAP, spoken)
    assert d.flips() == FLIP_CAP, d.flips()
    capped = d.drops("numbers_flip_capped")
    assert capped, "额度用完必须留 `numbers_flip_capped` 证词：%r" % (d.lines(),)


def test_flip_quota_resets_on_a_new_battle():
    d = _Drive()
    _exhaust(d)
    assert d.flips() == FLIP_CAP, d.flips()
    # 换局（arena_id 变）→ `_clear_derived` 把额度清零 → 新局第一次翻转还能说
    assert d.step(60.0, 15, 15, arena="arena-v256-b") is None     # 新局首帧只建基线
    assert d.step(64.0, 15, DIS, arena="arena-v256-b") == "少 2 个，稳一稳，等支援。"
    assert d.step(66.0, 15, ADV, arena="arena-v256-b") == "多 1 个，压上去。"
    assert d.flips() == 1, "换局后额度必须归零，实际 %d" % d.flips()


# ------------------------------------------------- ④ 只对翻转豁免：不改变既有 15 秒口径
def test_cooldown_still_applies_to_non_flip_changes():
    """非翻转变化在 15 秒内一律被压（翻转豁免不许外溢）。"""
    d = _Drive()
    assert d.step(0.0, 15, 15) is None
    assert d.step(4.0, 15, DIS) == "少 2 个，稳一稳，等支援。"
    # 8 秒：dis → even（不翻转）→ 压
    assert d.step(8.0, 15, 15) is None
    # 12 秒：even → adv（不翻转）→ 仍压
    assert d.step(12.0, 15, ADV) is None
    assert len(d.drops("type_cooldown")) >= 1, d.lines()
