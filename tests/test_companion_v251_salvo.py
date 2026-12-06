"""v2.51/v2.52/v2.57：蓄力齐射话术 —— **独立事件 id ``you_salvo``** 的四档口径。

真机依据（2026-11-21 22:20:16 训练房 · 703工程 = 蓄力型 dualGun 族）：
`v161 showShooting: guns=-1` 与 `you_fired {'fire_idx': 1, 'gun': 0}` 同刻 ⇒
`currentGuns == -1` 就是齐射判据；mod v1.62 把它落成 `you_fired.salvo`（bool）。

v2.52 起齐射**不再是 you_shot 的一个 tier**（那样会被 `mode_switched` 的 warning
档和同类规则搅在一起），而是自己的事件 id。本文件只锁"话术与兼容"三件事：

1. `you_salvo` **四档**（v2.57，用户 2026-11-22 拍板）：`pen_partial`「齐射2穿1。」
   （只穿一发）/ `pen`「齐射，打穿了。」/ `hit`「齐射，打中了。」/ `miss`「齐射打空了。」，
   **空放也必须出声**（用户 2026-11-21 拍板）；
2. 老 mod（`you_fired` **没有** `salvo` 字段）→ 一条齐射都不出，静默兼容
   （单发路径行为一个字节不变）；
3. 外置话术表 == 内置默认表；`pen` / `hit` / `miss` 三句都 ≤14 字、零数字、无禁词，
   `pen_partial` **允许数字**（与整梭 "5穿3" 同一种数字风格）但必须过 `preach_is_forbidden`。

仲裁行为（优先级 / 队列 / 搭车豁免 / 连续去重）在
``test_companion_v252_you_salvo.py`` 里单独锁，两件事分开看。
"""

from __future__ import annotations

import json
import re

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

# `pen_partial` 是**唯一带数字**的一档：模板 + 渲染结果都逐字锁死（"齐射2穿1。"）。
TEXT_PEN_PARTIAL_TEMPLATE = "齐射{fired}穿{pen}。"
TEXT_PEN_PARTIAL = "齐射2穿1。"
TEXT_PEN = "齐射，打穿了。"
TEXT_HIT = "齐射，打中了。"
TEXT_MISS = "齐射打空了。"
SALVO_ID = arbiter_mod.YOU_SALVO_EVENT_ID


def _arb(min_gap_s: float = 0.0):
    logger = sdk_stub.RecordingLogger("neko_wot.tests.companion251")
    return arbiter_mod.Arbiter(min_gap_s=min_gap_s, logger=logger), logger


def _frame(seq, events=(), gun=None):
    me = {"vehicle_name": "703工程", "vehicle": "ussr:R165_Object_703_II",
          "health_ratio": 0.9, "alive": True}
    if gun is not None:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id="arena-v251",
        me=me,
        team={},
        arena={"period": 3},
        mode_kind="standard",
        events=tuple(events),
    )


def _fired(seq, idx, salvo):
    payload = {"fire_idx": idx, "gun": 0}
    if salvo is not None:
        payload["salvo"] = salvo
    return {"seq": seq, "id": "you_fired", "ts": 1000.0, "payload": payload}


def _shot(seq, dmg):
    return {"seq": seq, "id": "you_shot", "ts": 1000.0,
            "payload": {"victim_id": 555, "dmg": dmg, "gun": 0, "src": "onVehicleHit"}}


def _lines(logger):
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


# ---------------------------- ① 四档：齐射2穿1 / 打穿 / 打中没穿 / 空放都要念
def test_you_salvo_four_tiers_texts():
    arb, _ = _arb()
    frame = _frame(1)

    def said(payload):
        return arb._render({"id": SALVO_ID, "payload": payload}, frame)

    # ---- pen_partial「齐射2穿1。」：齐射只穿了一发（v2.57 新增的第四档）----
    # 两管都开、两发都中、只穿一发
    assert said({"fired": 2, "hit": 2, "pen": 1}) == TEXT_PEN_PARTIAL
    # fired 漏报兜底：蓄力型真机出现过 fired=1 / hit=2（2026-11-21 13:52:52 那条 you_salvo）
    assert said({"fired": 1, "hit": 2, "pen": 1}) == TEXT_PEN_PARTIAL
    # 一发穿一发飞：fired=2 / hit=1 / pen=1
    assert said({"fired": 2, "hit": 1, "pen": 1}) == TEXT_PEN_PARTIAL
    # 缺 fired 但 hit >= 2 → 仍然认作齐射两管，文案照念"2穿1"
    assert said({"hit": 2, "pen": 1}) == TEXT_PEN_PARTIAL

    # ---- pen「齐射，打穿了。」：其余打穿情形 ----
    assert said({"fired": 2, "hit": 2, "pen": 2}) == TEXT_PEN
    # 只开一管（fired=1 / hit=1）→ 不算"齐射二穿一"，归打穿
    assert said({"fired": 1, "hit": 1, "pen": 1}) == TEXT_PEN

    # ---- hit「齐射，打中了。」：打中但零穿 ----
    assert said({"fired": 2, "hit": 2, "pen": 0}) == TEXT_HIT
    assert said({"hit": 1}) == TEXT_HIT          # 缺 pen 键 → 按 0 归"打中了"，不许沉默
    assert said({"hit": 1, "total": 411}) == TEXT_HIT

    # ---- miss「齐射打空了。」 ----
    assert said({"hit": 0, "pen": 0}) == TEXT_MISS
    assert said({"hit": 0}) == TEXT_MISS

    # ---- 沉默：宁可不说，也不许把"不知道"念成"打空了" ----
    assert said({"total": 411}) is None          # 没有 hit
    assert said({"pen": 1}) is None              # 只有 pen、没有 hit
    assert said({"hit": -1}) is None             # 负数按"读不到"处理


# ------------------------------------- ② 老 mod（没有 salvo 字段）→ 静默兼容
def test_old_mod_without_salvo_field_says_nothing():
    arb, log = _arb()
    # 只有 you_fired（老 mod 形状）+ 一条未命中 → 开火序列照旧走 you_shot 单发路径
    said = [arb.observe(_frame(1, [_fired(1, 1, None)]), 0.0)]
    for i in range(2, 8):
        said.append(arb.observe(_frame(i), float(i) * 1.0))
    assert [text for text in said if text] == [], said
    assert not any("you_salvo" in line for line in _lines(log)), _lines(log)


def test_old_mod_single_shot_path_is_untouched():
    """老 mod 打穿一发 → 仍然只说「打了 411。」（单发路径一个字节没变）。"""
    arb, _ = _arb()
    said = [arb.observe(_frame(1, [_fired(1, 1, None), _shot(2, 411)]), 0.0)]
    for i in range(2, 8):
        said.append(arb.observe(_frame(i), float(i) * 1.0))
    spoken = [text for text in said if text]
    assert spoken and spoken[0] == "打了 411。", said


# ------------------------------------------------------ ③ 外置表 + 文案口径
def test_shipped_phrases_carry_the_four_you_salvo_tiers():
    table = json.loads(phrases_mod.PHRASES_PATH.read_text(encoding="utf-8"))["events"]
    builtin = {event: {tier: list(lines) for tier, lines in tiers.items()}
               for event, tiers in phrases_mod.DEFAULT_PHRASES.items()}
    assert table == builtin
    # 四档一个都不许少：外置表 == 内置表（含 v2.57 新增的 pen_partial）
    assert set(table["you_salvo"]) == {"pen_partial", "pen", "hit", "miss"}, table["you_salvo"]
    assert table["you_salvo"]["pen_partial"] == [TEXT_PEN_PARTIAL_TEMPLATE]
    assert table["you_salvo"]["pen"] == [TEXT_PEN]
    assert table["you_salvo"]["hit"] == [TEXT_HIT]
    assert table["you_salvo"]["miss"] == [TEXT_MISS]
    # pen / hit / miss：≤14 字、零数字、过禁词闸（v2.52 口径，一个字都没动）
    for text in (TEXT_PEN, TEXT_HIT, TEXT_MISS):
        assert len(text) <= 14, (text, len(text))
        assert re.search(r"\d", text) is None, text
        assert not arbiter_mod.preach_is_forbidden(text), text
    # pen_partial：**允许数字**（与整梭 "5穿3" 同一种数字风格），但仍要过禁词闸；
    # 单独锁渲染结果 —— 恒为"齐射2穿1。"（{fired} 由 _render_salvo 钳到 >= 2）。
    assert re.search(r"\d", TEXT_PEN_PARTIAL) is not None, TEXT_PEN_PARTIAL
    assert len(TEXT_PEN_PARTIAL) <= 14, (TEXT_PEN_PARTIAL, len(TEXT_PEN_PARTIAL))
    assert not arbiter_mod.preach_is_forbidden(TEXT_PEN_PARTIAL), TEXT_PEN_PARTIAL
    assert phrases_mod.render_line(TEXT_PEN_PARTIAL_TEMPLATE, {"fired": 2, "pen": 1}) == TEXT_PEN_PARTIAL


def test_mode_switch_tiers_never_say_salvo():
    """v2.20 守卫不变：模式切换话术里仍然不许出现"齐射"（只有新 id 才有）。"""
    for tier in ("twin_gun_on", "twin_gun_off", "dual_gun_on", "dual_gun_off"):
        lines = phrases_mod.PHRASE_BOOK.lines("mode_switched", tier)
        assert lines, tier
        for text in lines:
            assert "齐射" not in text, (tier, text)
