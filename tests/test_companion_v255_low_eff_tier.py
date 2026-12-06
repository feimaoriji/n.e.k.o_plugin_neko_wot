"""v2.55：低效整梭单独一档话术（弹夹车两档 + 机关炮整梭全跳）。

派单 `task_v255_low_eff_tier.md`（用户 2026-11-22 01:5x 拍板）：

* 现状：整梭话术是中性陈述，「五发四中一穿，320。」和「五发三中三穿，2250。」语气一样，
  听不出这梭打废了；机关炮整梭全跳（`pens == 0`）更是**一句都不说**。
* 判据（纯整数，无浮点）：弹夹/弹鼓车 `fired >= 2 且 pens >= 1`，两个独立信号任一成立：
  击穿率低 `hits >= 3 且 pens*3 <= hits`／兑现率低 `fired >= 3 且 pens*4 <= fired`；
  命中算多（`hits*2 >= fired`）→ 跳弹型 `clip_low_pen`，否则 → 打飞型 `clip_low_hit`。
* 机关炮：`pens == 0 且 hits >= 3 且 fired >= 10` → `auto_all_ricochet`（取代静默）。
* 顺序严格按派单 见设计文档：低效档排在 `pens <= 0`（全跳/空梭）**之后**，不抢那两句。
* 每局上限（P12 精神）：低效两档共用 3 次、机关炮全跳 2 次，**只在说出口时扣**。

本文件十三条，逐条对应派单 见设计文档 的可观察清单 + 两条反向锚点（额度、配置退回）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

LOW_PEN = "clip_low_pen"
LOW_HIT = "clip_low_hit"
AUTO_ALL = "auto_all_ricochet"
SHOT = arbiter_mod.YOU_SHOT_EVENT_ID
#: 每局上限**只认这一份真相**（`arbiter/config_speech.py`）；测试一律按它推导，
#: 不写死数字 —— 改额度时这里不用动，反过来"额度改了测试没改"也会立刻红。
MAX_LOW_EFF = arbiter_mod.CLIP_LOW_EFF_MAX_PER_BATTLE


def _arb(**kwargs):
    log = sdk_stub.RecordingLogger("neko_wot.tests.v255")
    kwargs.setdefault("min_gap_s", 0.0)
    return arbiter_mod.Arbiter(logger=log, **kwargs), log


def _payload(fired, hit, pen, total=0, **extra):
    body = {"fired": fired, "hit": hit, "pen": pen, "total": total, "fire_burst": True}
    body.update(extra)
    return body


def _render(fired, hit, pen, total=0, **extra):
    arb, _ = _arb()
    return arb._render_fire_burst(_payload(fired, hit, pen, total, **extra))


def _reason(fired, hit, pen, total=0, arb=None, **extra):
    own = arb is not None
    arb = arb or _arb()[0]
    reason = arb._no_text_reason({"id": SHOT, "payload": _payload(fired, hit, pen, total, **extra)}, SHOT)
    if own:
        return reason
    return reason


def _say_then_commit(arb, text, now):
    """模拟"这句真说出去了"：渲染 → 记账（`_announce` 走的就是 `_commit` 这一条）。"""
    if text is None:
        return None
    arb._commit(SHOT, now, text)
    return text


# ---------------------------------------------------- ① 两档话术逐字
def test_pen_one_uses_neutral_wording_not_all_ricochet():
    """v2.69：有穿透（pen >= 1）绝不说「全在跳」——落回中性数字句。"""
    assert _render(5, 4, 1, 320) == "五发四中一穿，320。"


def test_low_hit_tier_is_spoken_verbatim():
    assert _render(5, 1, 1, 750) == "五发才中一，750，这梭散了。"


# ---------------------------------------------------- ② 阈值边界 / 不误报
def test_low_pen_boundary_fired_four_hit_three_pen_one():
    """`hits=3` 且 `pen*3 == hits`（等号）→ 仍在低效判据内，但 pen>=1 用中性句。"""
    assert _render(4, 3, 1, 300) == "四发三中一穿，300。"


def test_good_volley_is_not_low_efficiency():
    """5 发 5 中 3 穿：击穿率不低、兑现率也不低 → 仍是原 `clip_hit_pen`。

    （派单 见设计文档 这一条写的"仍是 clip_pen_missed"是笔误：`hit_no_pen = 2 > 0` 且 `pen > 0`
    时现行链路给的是 `clip_hit_pen` =「五发五中三穿，653。」，v2.45 起的既有用例也这么锁。）
    """
    assert _render(5, 5, 3, 653) == "五发五中三穿，653。"


def test_two_round_burst_is_not_low():
    """fired=2 时两个信号都不成立（hits<3 且 fired<3）→ 走原 `clip_hit_pen`。"""
    assert _render(2, 2, 1, 500) == "二发二中一穿，500。"


def test_zero_pen_keeps_the_old_hit_no_pen_tier():
    """全跳（`pen == 0`）已有自己的句子，低效档**不许抢**（派单 见设计文档 第 7 步优先）。"""
    assert _render(5, 5, 0) == "五发五中零穿，全跳开了……"


# ---------------------------------------------------- ③ 每局上限（说出口才扣）
def test_low_eff_capped_after_max_spoken():
    """前 `MAX_LOW_EFF` 梭都说、第 `MAX_LOW_EFF + 1` 梭才 `clip_low_eff_capped`。

    ⚠️ 数字**按常量推导**（`CLIP_LOW_EFF_MAX_PER_BATTLE`），不写死 5：
    真机 2026-11-22 13:36 LTC II 那四梭（5/5/1/185、5/3/1/225、5/2/1/209、5/5/1/174）
    第 4 梭被旧值 3 静默，用户拍板放宽到 5 —— 额度再变时这里自动跟上。
    """
    arb, _ = _arb()
    for index in range(MAX_LOW_EFF):
        text = arb._render_fire_burst(_payload(5, 1, 1, 750))
        assert text == "五发才中一，750，这梭散了。", (index, text)
        _say_then_commit(arb, text, float(index))
    assert arb._clip_low_eff_count == MAX_LOW_EFF, arb._clip_low_eff_count
    assert arb._render_fire_burst(_payload(5, 1, 1, 750)) is None
    assert _reason(5, 1, 1, 750, arb=arb) == "clip_low_eff_capped"


def test_low_eff_quota_is_five_by_product_decision():
    """产品口径锁：2026-11-22 用户拍板 = 5（第 6 梭才闭嘴）。

    这条**故意写死 5**：额度是产品决定，若有人手滑改回 3/改成别的数，这里要红并提醒去拍板。
    """
    assert arbiter_mod.CLIP_LOW_EFF_MAX_PER_BATTLE == 5


def test_not_spoken_does_not_burn_the_quota():
    """候选被顶掉（没走 `_commit`）不扣额度 —— 派单 见设计文档 硬要求。"""
    arb, _ = _arb()
    for _ in range(MAX_LOW_EFF + 1):
        assert arb._render_fire_burst(_payload(5, 1, 1, 750)) == "五发才中一，750，这梭散了。"
    assert arb._clip_low_eff_count == 0, arb._clip_low_eff_count


# ---------------------------------------------------- ④ 机关炮整梭全跳
def test_autocannon_all_ricochet_is_spoken():
    assert _render(43, 32, 0, 0, autocannon=True) == "一梭全跳了。"


def test_autocannon_below_ten_rounds_stays_silent():
    """`fired < 10` 算点射，不触发全跳档，仍按现行规则静默（`autocannon_no_damage`）。"""
    assert _render(6, 6, 0, 0, autocannon=True) is None
    assert _reason(6, 6, 0, 0, autocannon=True) == "autocannon_no_damage"


def test_autocannon_with_penetration_keeps_total_tier():
    """`pens >= 1` 的机关炮维持现状：「一梭糊了 150。」（不做低穿细分）。"""
    assert _render(43, 32, 5, 150, autocannon=True) == "一梭糊了 150。"


def test_auto_ricochet_capped_after_two_spoken():
    arb, _ = _arb()
    for index in range(2):
        text = arb._render_fire_burst(_payload(43, 32, 0, 0, autocannon=True))
        assert text == "一梭全跳了。", (index, text)
        _say_then_commit(arb, text, float(index))
    assert arb._auto_ricochet_count == 2, arb._auto_ricochet_count
    assert arb._render_fire_burst(_payload(43, 32, 0, 0, autocannon=True)) is None
    assert _reason(43, 32, 0, 0, autocannon=True, arb=arb) == "auto_all_ricochet_capped"


# ---------------------------------------------------- ⑤ 配置例外 + 表
def test_hit_in_report_off_falls_back_to_old_wording():
    """`shot_hit_in_report=False` → 低效档整条退回旧话术（不新增无"中"的变体）。"""
    arb, _ = _arb(shot_hit_in_report=False)
    assert arb._render_fire_burst(_payload(5, 4, 1, 320)) == "五发一穿，320。"


def test_three_phrases_are_byte_exact_in_both_tables():
    book = phrases_mod.PHRASE_BOOK
    assert book.lines("you_shot", LOW_PEN) == ("{fired}发{hit}中{pen}穿，{total}，全在跳。",)
    assert book.lines("you_shot", LOW_HIT) == ("{fired}发才中{hit}，{total}，这梭散了。",)
    assert book.lines("you_shot", AUTO_ALL) == ("一梭全跳了。",)
    assert phrases_mod.DEFAULT_PHRASES["you_shot"][LOW_PEN] == book.lines("you_shot", LOW_PEN)
    assert phrases_mod.DEFAULT_PHRASES["you_shot"][LOW_HIT] == book.lines("you_shot", LOW_HIT)
    assert phrases_mod.DEFAULT_PHRASES["you_shot"][AUTO_ALL] == book.lines("you_shot", AUTO_ALL)
