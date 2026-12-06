"""v2.27：M1 左右八格**默认打开**（`hit_direction_lr_enabled = true`）+ 六档话术自检。

背景：v2.26（632c7d9）已用客户端字节码把「正 rel_deg = 坦克右手边」标定死
（`cameras.py:535-542` + `ArcadeCamera.py:1336-1341`），所以 v2.27 把八格从"默认关"
翻成"默认开"。显式 `hit_direction_lr_enabled = false` 仍然回到三档（一个左右词都不说）。

本文件只测**这一版的行为**，不复述 v2.22 的参考系/边界矩阵：
* 默认值（Settings/DEFAULTS/parse）是开；
* 显式 false → 360° 只出三档、零左右词；
* 默认开 → 八格 8 个方向 + 边界 ±22.5/67.5/112.5/157.5 归属；
* 缺 `hull_yaw` → 仍然只说"挨了一下。"（这次改动不能绕开硬闸）；
* 六档话术（`right_front` / `right` / `right_rear` / `left_front` / `left` / `left_rear`）
  全部由 `you_hit.sector` 的 `{sector}` 占位 + `HIT_SECTOR_WORDS` 生成，且过口径/禁词闸。
"""

from __future__ import annotations

import asyncio
import json
import math
import re

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

PLUGIN_DIR = sdk_stub.PLUGIN_DIR
ARENA = "arena-v227"

THREE_TEXT = {
    "sector_front": "正前方挨了一下。",
    "sector_side": "侧面挨了一下。",
    "sector_rear": "后边挨了一下。",
}
SIX_BANDS = ("right_front", "right", "right_rear", "left_front", "left", "left_rear")
SIX_TEXT = {
    "right_front": "右前方挨了一下。",
    "right": "右边挨了一下。",
    "right_rear": "右后方挨了一下。",
    "left_front": "左前方挨了一下。",
    "left": "左边挨了一下。",
    "left_rear": "左后方挨了一下。",
}
EIGHT_TEXT = {
    "front": "正前方挨了一下。",
    "rear": "正后方挨了一下。",
    **SIX_TEXT,
}


# ------------------------------------------------------------------ 造帧
def _frame(seq: int, events=(), arena: str = ARENA):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena,
        me={"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True},
        team={},
        arena={"period": 3},
        mode_kind="standard",
        events=tuple(events),
    )


def _event(seq: int, payload: dict):
    return {"seq": seq, "id": "you_hit", "ts": 1000.0, "payload": dict(payload)}


def _hit_payload(rel_deg: float) -> dict:
    """按 HIT_DIRECTION 见设计文档 反算：``rel = wrap(yaw + pi - hull)``。"""
    hull = -1.5383
    yaw = arbiter_mod.wrap_pi(math.radians(float(rel_deg)) + hull - math.pi)
    return {"yaw": yaw, "yaw_deg": math.degrees(yaw), "hull_yaw": hull}


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion227")
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=logger, **kwargs), logger


def _band(rel_deg: float, *, lr_enabled: bool) -> str:
    return arbiter_mod._hit_direction_band(float(rel_deg), lr_enabled=lr_enabled)


def _text(rel_deg: float, *, lr_enabled: bool) -> str:
    band = _band(rel_deg, lr_enabled=lr_enabled)
    text = arbiter_mod._hit_band_text(band, lr_enabled=lr_enabled)
    assert text is not None, (rel_deg, lr_enabled, band)
    return text


# ============================================================ 默认值
def test_default_is_open_and_explicit_false_still_wins():
    assert settings_mod.DEFAULT_HIT_DIRECTION_LR_ENABLED is True
    assert settings_mod.DEFAULTS["hit_direction_lr_enabled"] is True
    assert settings_mod.parse_settings({}).hit_direction_lr_enabled is True
    assert settings_mod.Settings().hit_direction_lr_enabled is True
    assert settings_mod.parse_settings({"hit_direction_lr_enabled": False}).hit_direction_lr_enabled is False
    assert settings_mod.parse_settings({"hit_direction_lr_enabled": "false"}).hit_direction_lr_enabled is False


def test_dirty_values_fall_back_to_the_new_default_open():
    """写错/留空 → 回落到默认（开）；要关必须显式写 false。"""
    for dirty in (None, "", "maybe", []):
        assert settings_mod.parse_settings({"hit_direction_lr_enabled": dirty}).hit_direction_lr_enabled is True, dirty


# ============================================================ 显式关掉
def test_explicit_false_keeps_three_tiers_and_never_says_left_or_right():
    """显式 false：360° 只允许三档，任何角度都不许出现"左/右"。"""
    allowed = set(THREE_TEXT.values())
    seen = set()
    for angle in range(-180, 180):  # 360 个整数角
        text = _text(angle, lr_enabled=False)
        assert text in allowed, (angle, text)
        assert "左" not in text and "右" not in text, (angle, text)
        seen.add(text)
    assert seen == allowed, seen

    # 走真 Arbiter（不是只测纯函数）：每 15° 一帧，全部三档、零左右词。
    for angle in range(0, 360, 15):
        arb, _ = _arb(hit_direction_enabled=True, hit_direction_lr_enabled=False)
        said = arb.observe(_frame(1, [_event(1, _hit_payload(angle - 180))]), 0.0)
        assert said in allowed, (angle, said)
        assert "左" not in said and "右" not in said, (angle, said)


# ============================================================ 默认开：八格
@pytest.mark.parametrize(
    ("rel_deg", "band"),
    [
        (0.0, "front"),
        (45.0, "right_front"),
        (90.0, "right"),
        (135.0, "right_rear"),
        (180.0, "rear"),
        (-45.0, "left_front"),
        (-90.0, "left"),
        (-135.0, "left_rear"),
    ],
)
def test_default_open_speaks_all_eight_sectors(rel_deg, band):
    lr_enabled = settings_mod.parse_settings({}).hit_direction_lr_enabled
    assert lr_enabled is True
    assert _band(rel_deg, lr_enabled=lr_enabled) == band
    assert _text(rel_deg, lr_enabled=lr_enabled) == EIGHT_TEXT[band]


@pytest.mark.parametrize(
    ("rel_deg", "band"),
    [
        (0.0, "front"),
        (22.5, "front"),
        (-22.5, "front"),
        (22.6, "right_front"),
        (-22.6, "left_front"),
        (67.5, "right"),
        (-67.5, "left"),
        (112.5, "right_rear"),
        (-112.5, "left_rear"),
        (157.4, "right_rear"),
        (-157.4, "left_rear"),
        (157.5, "rear"),
        (-157.5, "rear"),
        (180.0, "rear"),
        (-180.0, "rear"),
    ],
)
def test_default_open_boundaries_keep_the_documented_ownership(rel_deg, band):
    text = _text(rel_deg, lr_enabled=True)
    assert _band(rel_deg, lr_enabled=True) == band
    assert text == EIGHT_TEXT[band]
    if band in ("front", "rear"):
        assert "左" not in text and "右" not in text, (rel_deg, text)


def test_default_open_reaches_a_real_arbiter():
    """真 Arbiter 打开八格：90° 说"右边"，-90° 说"左边"（不是三档的"侧面"）。"""
    arb, _ = _arb(hit_direction_enabled=True, hit_direction_lr_enabled=True, type_cooldown_s={"you_hit": 0.0})
    assert arb.observe(_frame(1, [_event(1, _hit_payload(90.0))]), 0.0) == EIGHT_TEXT["right"]

    arb2, _ = _arb(hit_direction_enabled=True, hit_direction_lr_enabled=True, type_cooldown_s={"you_hit": 0.0})
    assert arb2.observe(_frame(1, [_event(1, _hit_payload(-90.0))]), 0.0) == EIGHT_TEXT["left"]


def test_plugin_startup_uses_the_new_default_and_writes_it_to_the_log(make_plugin):
    plugin, host = make_plugin({"dry_run": True})
    asyncio.run(plugin.startup())
    assert plugin._arbiter.hit_direction_lr_enabled is True
    records = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert records, host.logger.records
    assert "hit_direction=True/lr=True" in records[0], records[0]


# ============================================================ 硬闸：缺 hull_yaw
@pytest.mark.parametrize(
    "payload",
    [
        {k: v for k, v in _hit_payload(90.0).items() if k != "hull_yaw"},
        {**_hit_payload(90.0), "hull_yaw": None},
        {"yaw_deg": 90.0},
        {},
    ],
)
def test_missing_hull_yaw_is_still_no_yaw_under_the_new_default(payload):
    """默认打开八格不能绕开"读不到车体朝向就闭嘴"的硬闸。"""
    assert arbiter_mod._hit_direction_band_for(payload, lr_enabled=True) is None

    arb, _ = _arb(hit_direction_enabled=True, hit_direction_lr_enabled=True)
    said = arb.observe(_frame(1, [_event(1, payload)]), 0.0)
    assert said == "挨了一下。", (payload, said)
    assert "左" not in said and "右" not in said, said


# ============================================================ 六档话术
def test_six_band_phrases_are_all_covered_by_the_sector_template():
    """六档不是六份重复台词：全部由 `you_hit.sector` 的 `{sector}` 占位生成。"""
    table = json.loads((PLUGIN_DIR / "data" / "phrases.json").read_text(encoding="utf-8"))["events"]
    sector_lines = table["you_hit"]["sector"]
    assert len(sector_lines) == 1
    assert "{sector}" in sector_lines[0]

    assert set(SIX_BANDS) == {
        "right_front",
        "right",
        "right_rear",
        "left_front",
        "left",
        "left_rear",
    }
    assert set(SIX_BANDS) <= set(arbiter_mod.HIT_SECTOR_WORDS)
    assert set(arbiter_mod.HIT_SECTOR_WORDS) == set(arbiter_mod.HIT_SECTOR_BANDS)
    for band in SIX_BANDS:
        assert band.isascii(), band
        assert arbiter_mod.HIT_SECTOR_WORDS[band]
        assert arbiter_mod._hit_band_text(band, lr_enabled=True) == SIX_TEXT[band]


@pytest.mark.parametrize("band", SIX_BANDS)
def test_each_of_the_six_phrases_is_short_clean_and_compliant(band):
    """≤14 字、零数字、口语、无距离/角度/弹种/教练口吻，并过 ENEMY 禁词闸。"""
    text = arbiter_mod._hit_band_text(band, lr_enabled=True)
    assert text == SIX_TEXT[band]
    assert len(text) <= 14, (band, text, len(text))
    assert re.search(r"\d", text) is None, (band, text)
    assert not arbiter_mod.preach_is_forbidden(text), (band, text)
    # v2.28（改动 5）：`装填`/`reload` 属 JARGON（不判红），受击句也属战斗实时回执 →
    # 允许术语，不再列在这里；这里只钉"距离/角度/弹种/教练口吻/敌方词"。
    for banned in ("距离", "角度", "弹种", "建议", "应该", "米", "AP", "HEAT", "敌人", "敌方"):
        assert banned not in text, (band, banned, text)


def test_all_six_bands_are_reachable_through_the_default_open_path():
    """默认开路：六个 band 都能从角度映射到、且每条话术互不相同。"""
    reached = {
        _band(angle, lr_enabled=True)
        for angle in range(-180, 180, 3)
        if _band(angle, lr_enabled=True) in SIX_BANDS
    }
    assert reached == set(SIX_BANDS)
    texts = [arbiter_mod._hit_band_text(band, lr_enabled=True) for band in SIX_BANDS]
    assert len(set(texts)) == len(SIX_BANDS)


# ============================================================ 配置/文档
def test_config_example_and_readme_show_the_new_default_open():
    example = (PLUGIN_DIR / "config.example.toml").read_text(encoding="utf-8")
    # S5：配置键表在 docs/CONFIG_REFERENCE.md，版本记录在 docs/CHANGELOG_DETAIL.md。
    config_doc = (PLUGIN_DIR / "docs" / "CONFIG_REFERENCE.md").read_text(encoding="utf-8")
    changelog = (PLUGIN_DIR / "docs" / "CHANGELOG_DETAIL.md").read_text(encoding="utf-8")
    assert "hit_direction_lr_enabled = true" in example
    assert "| `hit_direction_lr_enabled` | `true` |" in config_doc
    assert "| v2.27 |" in changelog
    assert "已标定" in example and "2026-11-08" in example
