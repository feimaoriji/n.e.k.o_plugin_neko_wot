"""v2.22 / M1：受击方位的**参考系修复** + 前/侧/后三档（左右八格默认关；v2.27 起默认开）。

这一版修的是 BUG，不是"新功能没做"：v2.21 及以前 ``_hit_sector(payload["yaw_deg"])``
把写端给的**世界系「敌→我」**的角直接当成"相对车体的方位"。结果"右边挨了一下"
取决于车头朝哪个世界方向 —— 方位词是错的。协议明文写着"标定完成前读端不许自己
解释正负号"（DATA_MAP 见设计文档 旧结论），而标定报告已经出来了。

依据：mod 仓 ``docs/HIT_DIRECTION.md``
  见设计文档 结论：``hitDirYaw`` 是世界系**敌→我**，``== bearing_to_attacker + π``；
  见设计文档 公式：``rel_deg = degrees(wrap_pi(yaw + π - hull_yaw))``；
  见设计文档 第 2 条：``+90 = 右手边``这半个符号**还没做单边标定** → 默认档只给前/侧/后。
  （v2.26 已标定；v2.27 起 ``hit_direction_lr_enabled`` 默认 True，八格默认开。）

自检闸（任务书 见设计文档 的 a~f）逐条对应：

| 闸 | 用例 |
|---|---|
| a) 8 个合成样本 | ``test_a_eight_synthetic_samples_land_in_the_expected_band`` |
| b) ``hull_yaw=None`` → 闭嘴 | ``test_b_missing_hull_yaw_is_silence`` |
| c) 左右关时 360° 只落三档 | ``test_c_360_degrees_never_leave_the_three_tiers`` |
| d) 老格式 payload 不回潮 | ``test_d_old_format_payload_can_never_say_an_eight_grid_word`` |
| e) 方位开关关掉 → 永远 no_yaw | ``test_e_direction_switch_off_is_always_no_yaw`` |
| f) 45 / 135 / 157.5 边界 | ``test_f_boundaries_match_the_documented_intervals`` |
"""

from __future__ import annotations

import asyncio
import math
import re

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
settings_mod = _pkg.settings
plugin_mod = _pkg
state_reader = _pkg.state_reader

# 定标报告里出现过的一个真实车体朝向（见设计文档 的跳弹样本）。合成样本一律用它当 hull_yaw，
# **yaw 由 见设计文档 公式反算**，不手写、不猜。
HULL_YAW = -1.5383

NO_YAW_TEXT = "挨了一下。"
THREE_TIER_TEXT = {
    "front": "正前方挨了一下。",
    "side": "侧面挨了一下。",
    "rear": "后边挨了一下。",
}
THREE_TIER_PHRASES = {
    "sector_front": "正前方挨了一下。",
    "sector_side": "侧面挨了一下。",
    "sector_rear": "后边挨了一下。",
}
EIGHT_GRID_TEXT = {band: f"{word}挨了一下。" for band, word in arbiter_mod.HIT_SECTOR_WORDS.items()}
# 反向对照用的"任何一个方位词"（含"侧"）：命中的句子就算说了方位。
DIRECTION_WORDS = ("正前", "前", "后", "左", "右", "侧")


# ------------------------------------------------------------------ 造帧 / 造角
def _yaw_for(rel_deg: float, hull_yaw: float = HULL_YAW) -> float:
    """按 HIT_DIRECTION 见设计文档 反算写端 ``yaw``（弧度）：给定期望的 rel_deg + hull_yaw。

    ``rel = wrap_pi(yaw + π - hull)`` ⇒ ``yaw = wrap_pi(rel + hull - π)``。
    """
    return arbiter_mod.wrap_pi(math.radians(rel_deg) + hull_yaw - math.pi)


def _hit_payload(rel_deg: float, *, hull_yaw: float = HULL_YAW, **extra) -> dict:
    """合成一条**协议 v1.44 形状**的 ``you_hit.payload``（yaw / yaw_deg / hull_yaw）。"""
    yaw = _yaw_for(rel_deg, hull_yaw)
    payload: dict = {"yaw": yaw, "yaw_deg": math.degrees(yaw), "hull_yaw": hull_yaw}
    payload.update(extra)
    return payload


def _frame(seq: int, events=(), *, arena: str = "arena-v222") -> state_reader.Frame:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena,
        me={"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True},
        team={"enemy_alive": 15, "enemy_total": 15, "ally_alive": 15, "ally_total": 15, "enemy_total_known": True},
        arena={"period": 2, "time_left": 300, "map": "荒蛮之地"},
        mode_kind="standard",
        events=tuple(events),
    )


def _event(seq: int, payload: dict) -> dict:
    return {"seq": seq, "id": "you_hit", "ts": 1000.0, "payload": payload}


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion222")
    return arbiter_mod.Arbiter(logger=logger, **kwargs), logger


def _lines(logger) -> list[str]:
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _render(payload: dict, *, lr_enabled: bool = False, direction_enabled: bool = True) -> str | None:
    return arbiter_mod._render_you_hit(payload, direction_enabled=direction_enabled, lr_enabled=lr_enabled)


def _has_direction_word(text: str | None) -> bool:
    return bool(text) and any(word in text for word in DIRECTION_WORDS)


# ============================================================ a) 8 个合成样本
def test_a_eight_synthetic_samples_land_in_the_expected_band():
    """正前 / 正后 / 正左 / 正右 / 缺 hull / 缺 yaw+yaw_deg / hull=null / yaw 是字符串。

    正左/正右在**默认档**（左右关）都落在 ``side``（符号无关）；打开左右才分开。
    这四条"正X"的 ``yaw`` 全部由 ``_yaw_for`` 按 见设计文档 反算，不手写角度。
    """
    cases = [
        # (名字, payload, 默认档期望, 打开左右后的期望)
        ("front", _hit_payload(0.0), THREE_TIER_TEXT["front"], EIGHT_GRID_TEXT["front"]),
        ("rear", _hit_payload(180.0), THREE_TIER_TEXT["rear"], EIGHT_GRID_TEXT["rear"]),
        ("left", _hit_payload(-90.0), THREE_TIER_TEXT["side"], EIGHT_GRID_TEXT["left"]),
        ("right", _hit_payload(90.0), THREE_TIER_TEXT["side"], EIGHT_GRID_TEXT["right"]),
        ("missing_hull", {k: v for k, v in _hit_payload(0.0).items() if k != "hull_yaw"}, NO_YAW_TEXT, NO_YAW_TEXT),
        ("missing_yaw_and_yaw_deg", {"hull_yaw": HULL_YAW}, NO_YAW_TEXT, NO_YAW_TEXT),
        ("hull_null", {**_hit_payload(0.0), "hull_yaw": None}, NO_YAW_TEXT, NO_YAW_TEXT),
        # yaw 是字符串 → 按任务书 A 段用同一个量的 yaw_deg 兜底（这条样本的 yaw 仍可读）
        ("yaw_is_string", {**_hit_payload(0.0), "yaw": "1.6033"}, THREE_TIER_TEXT["front"], EIGHT_GRID_TEXT["front"]),
    ]
    for name, payload, want_default, want_lr in cases:
        assert _render(payload, lr_enabled=False) == want_default, (name, payload)
        assert _render(payload, lr_enabled=True) == want_lr, (name, payload)


def test_a_yaw_string_falls_back_to_yaw_deg():
    """``yaw`` 不是数字时按任务书 A 段用 ``yaw_deg`` 兜底（同一个量的度数版）。"""
    payload = _hit_payload(90.0)
    payload["yaw"] = "not-a-number"
    assert _render(payload, lr_enabled=True) == EIGHT_GRID_TEXT["right"]

    payload["yaw_deg"] = None  # 两个都不是数字 → 硬闸闭嘴
    assert _render(payload, lr_enabled=True) == NO_YAW_TEXT


def test_a_arbiter_path_uses_the_same_band():
    """接线闸：Arbiter 走白名单后 ``yaw`` / ``hull_yaw`` 仍然活着（不被丢键）。"""
    arb, _ = _arb(min_gap_s=0.0, hit_direction_enabled=True)
    said = arb.observe(_frame(1, [_event(1, _hit_payload(180.0))]), 0.0)
    assert said == THREE_TIER_TEXT["rear"], said


def test_a_world_frame_shift_does_not_change_the_band():
    """参考系修复的核心：整车+来弹一起转一个世界角，方位**不许变**。

    旧实现直接读 ``yaw_deg``，世界一转方位就变 —— 这条会红。
    """
    for shift in (-2.4, 0.7, 1.9):
        for rel_deg, want in ((0.0, "front"), (90.0, "right"), (-135.0, "left_rear"), (180.0, "rear")):
            hull = arbiter_mod.wrap_pi(HULL_YAW + shift)
            payload = _hit_payload(rel_deg, hull_yaw=hull)
            assert arbiter_mod._hit_direction_band_for(payload, lr_enabled=True) == want, (shift, rel_deg)


def test_a_same_world_yaw_different_hull_yaw_changes_the_band():
    """同一发世界系 yaw，车头一转，相对方位就该变（旧实现完全看不出这件事）。"""
    yaw = _yaw_for(90.0, HULL_YAW)
    right = {"yaw": yaw, "hull_yaw": HULL_YAW}
    rear = {"yaw": yaw, "hull_yaw": arbiter_mod.wrap_pi(HULL_YAW - math.pi / 2)}
    assert _render(right, lr_enabled=True) == EIGHT_GRID_TEXT["right"]
    assert _render(rear, lr_enabled=True) == EIGHT_GRID_TEXT["rear"]


# ============================================================ b) 缺 hull_yaw = 闭嘴
def test_b_missing_hull_yaw_is_silence():
    """``hull_yaw=None`` → 必须等于 ``no_yaw`` 文案，且**不含**任何方位词。"""
    for payload in (
        {**_hit_payload(90.0), "hull_yaw": None},
        {k: v for k, v in _hit_payload(90.0).items() if k != "hull_yaw"},
        {k: v for k, v in _hit_payload(180.0).items() if k != "hull_yaw"},
    ):
        for lr_enabled in (False, True):
            said = _render(payload, lr_enabled=lr_enabled)
            assert said == phrases_mod.PHRASE_BOOK.text("you_hit", "no_yaw"), said
            assert said == NO_YAW_TEXT, said
            assert not _has_direction_word(said), said


def test_b_arbiter_missing_hull_yaw_is_silence_too():
    arb, log = _arb(min_gap_s=0.0, hit_direction_enabled=True, hit_direction_lr_enabled=True)
    payload = {k: v for k, v in _hit_payload(90.0).items() if k != "hull_yaw"}
    said = arb.observe(_frame(1, [_event(1, payload)]), 0.0)
    assert said == NO_YAW_TEXT, said
    assert not _has_direction_word(said), said
    assert _lines(log)  # 至少有一行决策日志（不是静默吞掉）


# ============================================================ c) 360° × 左右关
def test_c_360_degrees_never_leave_the_three_tiers():
    """左右关闭时，整圈角度只能落在 ``sector_front`` / ``sector_side`` / ``sector_rear``。"""
    allowed = set(THREE_TIER_TEXT.values())
    seen = set()
    for angle in range(360):
        rel_deg = float(angle) - 180.0  # -180 ~ +179，覆盖整圈
        payload = _hit_payload(rel_deg)
        band = arbiter_mod._hit_direction_band_for(payload, lr_enabled=False)
        assert band in THREE_TIER_TEXT, (rel_deg, band)
        said = _render(payload, lr_enabled=False)
        assert said in allowed, (rel_deg, said)
        seen.add(said)
    assert seen == allowed, seen


def test_c_arbiter_with_lr_switch_off_never_says_left_or_right():
    """同一个闸走真 Arbiter（配置键 ``hit_direction_lr_enabled=false``）。"""
    for angle in range(0, 360, 15):
        arb, _ = _arb(min_gap_s=0.0, hit_direction_enabled=True, hit_direction_lr_enabled=False)
        said = arb.observe(_frame(1, [_event(1, _hit_payload(float(angle) - 180.0))]), 0.0)
        assert said in set(THREE_TIER_TEXT.values()), (angle, said)
        assert "左" not in said and "右" not in said, (angle, said)


def test_c_lr_switch_on_can_still_never_say_left_or_right_near_the_rear():
    """±180 附近**不看符号**：179.9 与 -179.9 都是"正后方"，不许说成右后/左后。"""
    for rel_deg in (179.9, -179.9, 180.0, -180.0, 158.0, -158.0, 170.0, -170.0):
        payload = _hit_payload(rel_deg)
        said = _render(payload, lr_enabled=True)
        assert said == EIGHT_GRID_TEXT["rear"], (rel_deg, said)


# ============================================================ d) 防回潮：老格式
def test_d_old_format_payload_can_never_say_an_eight_grid_word():
    """删掉 ``hull_yaw`` 后喂**旧格式** payload（只有 ``yaw_deg``）→ 八格方位一个都不许出现。"""
    eight_words = tuple(arbiter_mod.HIT_SECTORS)
    for yaw_deg in range(0, 360, 3):
        payload = {"yaw_deg": float(yaw_deg)}  # v1.17~v1.43 的老形状
        for lr_enabled in (False, True):
            said = _render(payload, lr_enabled=lr_enabled)
            assert said == NO_YAW_TEXT, (yaw_deg, lr_enabled, said)
            assert not any(word in said for word in eight_words), (yaw_deg, said)


def test_d_arbiter_old_format_payload_is_no_yaw():
    arb, _ = _arb(min_gap_s=0.0, hit_direction_enabled=True, hit_direction_lr_enabled=True)
    said = arb.observe(_frame(1, [_event(1, {"yaw_deg": 90.0, "damage": 560})]), 0.0)
    assert said == NO_YAW_TEXT, said


def test_d_old_format_payload_keeps_the_event_but_not_the_direction():
    """不是"整条吞掉"：事件照发、照样说"挨了一下"（信息没丢，只是不猜方位）。"""
    arb, _ = _arb(min_gap_s=0.0, hit_direction_enabled=True)
    said = arb.observe(_frame(1, [_event(1, {"yaw_deg": 225.0})]), 0.0)
    assert said == NO_YAW_TEXT, said


# ============================================================ e) 方位开关关掉
def test_e_direction_switch_off_is_always_no_yaw():
    """``hit_direction_enabled=false`` → ``you_hit`` 永远只说"挨了一下"。"""
    payloads = [
        _hit_payload(0.0),
        _hit_payload(45.0),
        _hit_payload(90.0),
        _hit_payload(-90.0),
        _hit_payload(135.0),
        _hit_payload(180.0),
        {**_hit_payload(90.0), "blocked": False},
        {"yaw_deg": 90.0},
        {},
    ]
    for payload in payloads:
        for lr_enabled in (False, True):
            assert _render(payload, direction_enabled=False, lr_enabled=lr_enabled) == NO_YAW_TEXT, payload


def test_e_arbiter_switch_off_is_always_no_yaw():
    for lr_enabled in (False, True):
        arb, _ = _arb(
            min_gap_s=0.0,
            hit_direction_enabled=False,
            hit_direction_lr_enabled=lr_enabled,
            type_cooldown_s={"you_hit": 0.0},
        )
        for index, rel_deg in enumerate((0.0, 90.0, 180.0, -90.0, 45.0, 135.0)):
            said = arb.observe(_frame(index + 1, [_event(index + 1, _hit_payload(rel_deg))]), float(index))
            assert said == NO_YAW_TEXT, (lr_enabled, rel_deg, said)


# ============================================================ f) 边界
# 边界归属**只由分档函数决定**，这里用十进制字面量精确喂（45.0 就是 float 45.0）。
# 反算 payload 时经过 radians/π 会有 ~1e-16 的浮点误差，正好落在边界上时归哪一档
# 由实数值决定 —— 所以 payload 那一路验的是"和分档函数同一套口径"，不是"猜一个边界"。
BOUNDARY_CASES = [
    # (rel_deg, 三档, 八格)
    (0.0, "front", "front"),
    (22.5, "front", "front"),
    (22.6, "front", "right_front"),
    (45.0, "front", "right_front"),
    (45.1, "side", "right_front"),
    (67.5, "side", "right"),
    (67.6, "side", "right"),
    (90.0, "side", "right"),
    (112.5, "side", "right_rear"),
    (134.9, "side", "right_rear"),
    (135.0, "rear", "right_rear"),
    (135.1, "rear", "right_rear"),
    (157.49, "rear", "right_rear"),
    (157.5, "rear", "rear"),
    (180.0, "rear", "rear"),
    (-22.5, "front", "front"),
    (-22.6, "front", "left_front"),
    (-45.0, "front", "left_front"),
    (-45.1, "side", "left_front"),
    (-67.5, "side", "left"),
    (-112.5, "side", "left_rear"),
    (-135.0, "rear", "left_rear"),
    (-157.49, "rear", "left_rear"),
    (-157.5, "rear", "rear"),
]


def test_f_boundaries_match_the_documented_intervals():
    """45.0 / 135.0 / 157.5 的归属必须与常量上方的注释**逐字一致**：

    * 三档：``|rel| <= 45`` 正前；``45 < |rel| < 135`` 侧面；``|rel| >= 135`` 正后。
    * 八格：``|rel| <= 22.5`` 正前；``< 67.5`` 右前/左前；``< 112.5`` 右/左；
      ``< 157.5`` 右后/左后；``|rel| >= 157.5`` 正后。
    """
    for rel_deg, want_three, want_eight in BOUNDARY_CASES:
        assert arbiter_mod._hit_direction_band(rel_deg, lr_enabled=False) == want_three, rel_deg
        assert arbiter_mod._hit_direction_band(rel_deg, lr_enabled=True) == want_eight, rel_deg


def test_f_boundary_payloads_use_the_same_rule_no_second_implementation():
    """喂三条恰好 45.0 / 135.0 / 157.5 的 payload：归属必须与注释一致。

    反算会带 ~1e-13 的浮点噪声（45.0 可能量成 44.99999999999999），分档函数按
    1e-9 度取整消掉它 —— 否则"45.0 归正前"就成了掷硬币。取整后实测值必须与
    十进制字面量一致，且 payload 路径与分档函数同一个口径。
    """
    expected = {
        45.0: ("front", "right_front"),
        135.0: ("rear", "right_rear"),
        157.5: ("rear", "rear"),
    }
    for rel_deg, (want_three, want_eight) in expected.items():
        payload = _hit_payload(rel_deg)
        measured = arbiter_mod._hit_relative_deg(payload)
        assert measured is not None
        assert abs(measured - rel_deg) < 1e-9, (rel_deg, measured)
        assert arbiter_mod._hit_direction_band_for(payload, lr_enabled=False) == want_three, rel_deg
        assert arbiter_mod._hit_direction_band_for(payload, lr_enabled=True) == want_eight, rel_deg
        assert _render(payload, lr_enabled=False) == THREE_TIER_TEXT[want_three], rel_deg
        assert _render(payload, lr_enabled=True) == EIGHT_GRID_TEXT[want_eight], rel_deg


def test_f_constants_and_comments_agree():
    """把注释里的端点钉成常量值 —— 改常量而不同步注释/用例，这里会红。"""
    assert arbiter_mod.HIT_DIRECTION_FRONT_MAX_DEG == 45.0
    assert arbiter_mod.HIT_DIRECTION_REAR_MIN_DEG == 135.0
    assert arbiter_mod.HIT_DIRECTION_SECTOR_EDGE_DEG == 22.5
    assert arbiter_mod.HIT_DIRECTION_SECTOR_EDGE_DEG * 7.0 == 157.5
    assert arbiter_mod.HIT_DIRECTION_SAME_BAND_S == 8.0


# ============================================================ 密度（E）
def test_e_same_band_is_not_repeated_within_eight_seconds():
    """方向档没变 → 8 秒内不说第二遍（退回"挨了一下"，不是整条吞掉）。"""
    arb, _ = _arb(
        min_gap_s=0.0,
        hit_direction_enabled=True,
        type_cooldown_s={"you_hit": 0.0},
    )
    first = arb.observe(_frame(1, [_event(1, _hit_payload(0.0))]), 0.0)
    second = arb.observe(_frame(2, [_event(2, _hit_payload(5.0))]), 3.0)
    third = arb.observe(_frame(3, [_event(3, _hit_payload(-5.0))]), 7.9)
    expired = arb.observe(_frame(4, [_event(4, _hit_payload(5.0))]), 8.1)
    other = arb.observe(_frame(5, [_event(5, _hit_payload(90.0))]), 9.0)

    assert first == THREE_TIER_TEXT["front"], first
    assert second == NO_YAW_TEXT, second  # 同一个 front 档，3 秒后不许再说
    assert third == NO_YAW_TEXT, third  # 7.9 秒仍在 8 秒窗内
    assert expired == THREE_TIER_TEXT["front"], expired  # 距上次真说出口已过 8 秒
    assert other == THREE_TIER_TEXT["side"], other  # 换了档 → 照说


def test_e_same_band_state_resets_between_battles():
    arb, _ = _arb(
        min_gap_s=0.0,
        hit_direction_enabled=True,
        type_cooldown_s={"you_hit": 0.0},
    )
    assert arb.observe(_frame(1, [_event(1, _hit_payload(0.0))], arena="arena-1"), 0.0) == THREE_TIER_TEXT["front"]
    # 换局（arena_id 变化）→ 同档状态清空，新一局第一发照说
    said = arb.observe(_frame(2, [_event(2, _hit_payload(0.0))], arena="arena-2"), 1.0)
    assert said == THREE_TIER_TEXT["front"], said


def test_e_type_cooldown_still_blocks_a_second_hit():
    """默认 8 秒同类冷却原样保留（这条不是新加的闸，是既有闸）。"""
    arb, _ = _arb(min_gap_s=0.0, hit_direction_enabled=True)
    assert arb.observe(_frame(1, [_event(1, _hit_payload(90.0))]), 0.0) is not None
    assert arb.observe(_frame(2, [_event(2, _hit_payload(180.0))]), 7.9) is None


def test_e_blocked_and_track_still_beat_direction():
    """优先级不变：断带 > swarm > 跳弹 > 方位。"""
    arb, _ = _arb(min_gap_s=0.0, hit_direction_enabled=True, hit_reaction_enabled=True, track_break_enabled=True)
    blocked = arb.observe(_frame(1, [_event(1, _hit_payload(90.0, blocked=True))]), 0.0)
    assert blocked == "没打穿你。", blocked

    arb2, _ = _arb(min_gap_s=0.0, hit_direction_enabled=True, hit_reaction_enabled=True, track_break_enabled=True)
    track = arb2.observe(
        _frame(1, [_event(1, _hit_payload(90.0, crits_devices=["track"], crits_count=1, crits=65536))]),
        0.0,
    )
    assert track == "履带断了。", track


# ============================================================ 话术 / 配置 / 接线
def test_three_tier_phrases_are_shipped_short_and_compliant():
    for tier, text in THREE_TIER_PHRASES.items():
        assert phrases_mod.PHRASE_BOOK.lines("you_hit", tier), tier
        assert text in phrases_mod.PHRASE_BOOK.lines("you_hit", tier), tier
        assert len(text) <= 14, (tier, text)
        assert re.search(r"\d", text) is None, (tier, text)
        assert not arbiter_mod.preach_is_forbidden(text), (tier, text)
        for banned in ("躲", "闪", "撤", "绕", "建议", "距离", "米", "角度", "穿深", "弹种", "AP", "HE"):
            assert banned not in text, (tier, banned, text)


def test_v222_settings_defaults_and_dirty_values():
    assert settings_mod.DEFAULTS["hit_direction_enabled"] is True
    # v2.27：符号已标定（正 rel=右），左右八格默认打开。
    assert settings_mod.DEFAULTS["hit_direction_lr_enabled"] is True

    parsed = settings_mod.parse_settings({})
    assert parsed.hit_direction_enabled is True
    assert parsed.hit_direction_lr_enabled is True

    assert settings_mod.parse_settings({"hit_direction_enabled": "no"}).hit_direction_enabled is False
    assert settings_mod.parse_settings({"hit_direction_lr_enabled": "no"}).hit_direction_lr_enabled is False
    # 左右这条读不懂时回落到默认（开）：要静音必须显式写 false。
    for dirty in (None, "", "maybe", []):
        assert settings_mod.parse_settings({"hit_direction_lr_enabled": dirty}).hit_direction_lr_enabled is True, dirty


def test_config_example_and_readme_document_the_two_new_keys():
    plugin_dir = plugin_mod.PHRASE_BOOK.path.parents[1]
    example = (plugin_dir / "config.example.toml").read_text(encoding="utf-8")
    # S5：配置键表在 docs/CONFIG_REFERENCE.md；M1 标定正文在 docs/SPEECH_FEATURES.md。
    config_doc = (plugin_dir / "docs" / "CONFIG_REFERENCE.md").read_text(encoding="utf-8")
    feature_doc = (plugin_dir / "docs" / "SPEECH_FEATURES.md").read_text(encoding="utf-8")
    for key in ("hit_direction_enabled", "hit_direction_lr_enabled"):
        assert key in example, key
        assert key in config_doc, key
    # 默认值/标定理由必须写出来，否则下一个人会以为可以随手关掉。
    assert "2026-11-08" in feature_doc and "已标定" in feature_doc
    assert "2026-11-08" in example and "已标定" in example
    assert "hit_direction_lr_enabled = true" in example


def test_plugin_wires_the_v222_switches_into_the_arbiter(make_plugin):
    plugin, host = make_plugin({"dry_run": True, "hit_direction_enabled": False, "hit_direction_lr_enabled": True})
    asyncio.run(plugin.startup())
    arbiter = plugin._arbiter

    assert arbiter.hit_direction_enabled is False
    assert arbiter.hit_direction_lr_enabled is True
    records = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert records, host.logger.records
    assert "hit_direction=False/lr=True" in records[0], records[0]


def test_payload_whitelist_keeps_yaw_and_hull_yaw_but_not_attacker():
    allowed = arbiter_mod._allowed_payload(
        {
            "yaw": 1.2,
            "yaw_deg": 68.75,
            "hull_yaw": -1.5,
            "attacker": "SENTINEL_ATTACKER",
            "attacker_vehicle": "SENTINEL_TANK",
            "damage": 481,
        }
    )
    assert allowed["yaw"] == 1.2
    assert allowed["yaw_deg"] == 68.75
    assert allowed["hull_yaw"] == -1.5
    assert "attacker" not in allowed and "attacker_vehicle" not in allowed


@pytest.mark.parametrize("rel_deg", [0.0, 45.0, 90.0, 135.0, 180.0, -90.0])
def test_no_direction_line_carries_any_number_or_enemy_word(rel_deg):
    """合规硬闸：方位句里零数字、零敌方词（render 出来直接过出口闸）。"""
    for lr_enabled in (False, True):
        said = _render(_hit_payload(rel_deg), lr_enabled=lr_enabled)
        assert said is not None
        assert re.search(r"\d", said) is None, said
        assert not arbiter_mod.preach_is_forbidden(said), said
