"""v2.26 / M1 收尾：受击方位「左右符号」单边标定（正 rel = 右）。

**结论（2026-11-08）**：`rel_deg = degrees(wrap_pi(hitDirYaw + π - hull_yaw))` 的
`rel_deg > 0` 是**坦克右手边**。`_hit_direction_band` 的符号判定**一个字都不用改**。

证据链（全部是客户端自己的代码，不是几何约定）：

1. `scripts/client/AvatarInputHandler/cameras.py:535-542` `_vec3fFromYawPitch`：
   `Vector3(cosPitch*sinYaw, sinPitch, cosPitch*cosYaw)` ⇒ `forward(yaw) = (sin, cos)`，
   即 yaw=0 朝 +Z、**+yaw 朝 +X 转**。
2. `scripts/client/AvatarInputHandler/DynamicCameras/ArcadeCamera.py:1336-1341`
   `_readConfigs` 的 `movementMappings`：
   `KEY_A -> (-1,0,0)`、`KEY_D -> (1,0,0)`、`KEY_W -> (0,0,1)`、`KEY_S -> (0,0,-1)`
   ⇒ **A=左=-X、D=右=+X、W=前=+Z**。
3. 两者合起来：`rel_deg > 0`（朝 +X）= 右。`bearing = atan2(dx, dz)`（mod
   `wot_copilot_collector.py:8082`）与 `hitDirYaw` 同系同号，所以 `rel = bearing - hull_yaw`
   的符号就是物理左右。

本文件用 **mod.log 里的真实受击样本**（`hit calib:` 原文的 `yaw` / `hullYaw`）做回归，
不造合成点；合成点只用于八格边界（22.5 / 67.5 / 112.5 / 157.5 / ±180）。

⚠️ v2.26 时开关仍默认 False；自 **v2.27 起默认 True**（八格默认打开），显式设 false 仍会回到三档。
"""

from __future__ import annotations

import json
import math

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
settings_mod = _pkg.settings

PLUGIN_DIR = sdk_stub.PLUGIN_DIR
FIXTURE = PLUGIN_DIR / "tests" / "fixtures" / "hit_direction_calib_v226.json"

DATA = json.loads(FIXTURE.read_text(encoding="utf-8"))
SAMPLES = DATA["samples"]

# 2026-11-08 02:49:09 同一袭击者（11004916）的 6 连受击，用户本人确认是**右方**：
# 这是 M1 左右符号的第一条人证。四条 yaw/hull_yaw 直接来自 mod.log 原文。
HUMAN_LOG_LINES = (2276, 2281, 2286, 2291)
HUMAN_REL_DEG = {2276: 114.0, 2281: 111.8, 2286: 106.2, 2291: 102.2}
HUMAN_BANDS = {2276: "right_rear", 2281: "right", 2286: "right", 2291: "right"}


def _rel(sample):
    """按被测代码同一公式复算相对角（弧度→度）。"""
    return math.degrees(
        arbiter_mod.wrap_pi(float(sample["yaw"]) + math.pi - float(sample["hull_yaw"]))
    )


def _three_tier(rel):
    absolute = abs(rel)
    if absolute <= arbiter_mod.HIT_DIRECTION_FRONT_MAX_DEG:
        return "front"
    if absolute < arbiter_mod.HIT_DIRECTION_REAR_MIN_DEG:
        return "side"
    return "rear"


# ============================================================ 真实样本回归
@pytest.mark.parametrize("sample", SAMPLES, ids=lambda s: "%s-%s" % (s["session"], s["time"]))
def test_real_samples_replay_the_calibrated_eight_sector_band(sample):
    """真实 `(yaw, hull_yaw)` → `_hit_direction_band(..., lr_enabled=True)` 逐条对上。

    `rel_deg` 由同一公式复算，与 fixture 里记录的值（从 mod.log 现算）差 < 0.06°。
    """
    rel = _rel(sample)
    assert rel == pytest.approx(float(sample["rel_deg"]), abs=0.06)
    assert arbiter_mod._hit_direction_band(rel, lr_enabled=True) == sample["band"]


def test_real_right_samples_are_right_and_left_samples_are_left():
    """符号闸：真实样本里**侧面**正 rel 必须全部落 `right*`、负 rel 必须全部落 `left*`。"""
    right = [sample for sample in SAMPLES if 22.5 < _rel(sample) < 135.0]
    left = [sample for sample in SAMPLES if -135.0 < _rel(sample) < -22.5]
    left_rear = [sample for sample in SAMPLES if -157.5 < _rel(sample) < -112.5]
    front = [sample for sample in SAMPLES if abs(_rel(sample)) <= 22.5]
    rear = [sample for sample in SAMPLES if abs(_rel(sample)) >= 157.5]

    assert len(right) >= 4, right
    assert len(left) >= 4, left
    assert all(sample["band"].startswith("right") for sample in right), right
    assert all(sample["band"].startswith("left") for sample in left), left
    # 正/负两侧都要有"远离正前/正后"的硬样本（不是只擦着 0 度）
    assert {sample["band"] for sample in right} >= {"right", "right_rear"}
    assert {sample["band"] for sample in left} >= {"left", "left_front"}
    assert left_rear and all(sample["band"] == "left_rear" for sample in left_rear), left_rear
    assert front and all(sample["band"] == "front" for sample in front), front
    # ±180 附近仍归"正后"：符号在那里不决定任何一侧（+179.9 与 -179.5 同档）。
    assert rear and all(sample["band"] == "rear" for sample in rear), rear


def test_real_samples_keep_the_default_three_tier_unchanged():
    """默认三档只看 |rel|，与左右符号无关 —— 标定不改既有行为。"""
    for sample in SAMPLES:
        rel = _rel(sample)
        assert arbiter_mod._hit_direction_band(rel, lr_enabled=False) == _three_tier(rel), sample


def test_fixture_covers_seven_of_eight_bands_without_faking_a_sample():
    """真实样本覆盖 7 档；缺的 `right_front` 只由合成边界用例覆盖（fixture 里写明原因）。"""
    bands = {sample["band"] for sample in SAMPLES}
    assert bands == {
        "front",
        "right",
        "right_rear",
        "left",
        "left_front",
        "left_rear",
        "rear",
    }
    assert DATA["source"]["missing_bands"] == ["right_front"]
    assert "right_front" in DATA["source"]["missing_reason"]
    assert "合成" in DATA["source"]["missing_reason"]


# ============================================================ 人证：2026-11-08 02:49:09 六连
def _human_samples():
    return [sample for sample in SAMPLES if sample["log_line"] in HUMAN_LOG_LINES]


def test_fixture_keeps_the_four_human_confirmed_lines_with_labels():
    """四条原文都在，且都带人类标注（这是第一条人证，别被后续改动冲掉）。"""
    rows = {sample["log_line"]: sample for sample in _human_samples()}
    assert set(rows) == set(HUMAN_LOG_LINES), rows
    for line, sample in rows.items():
        assert sample["human_label"] == "right", (line, sample)
        assert sample["label_source"] == "user-confirmed 2026-11-08 02:49:09", (line, sample)
        assert sample["time"] == "02:49:09", (line, sample)


def test_human_confirmed_right_burst_has_positive_rel_and_right_band():
    """四条 yaw/hull_yaw 代入公式得 +114.0 / +111.8 / +106.2 / +102.2（容差 0.05°）。"""
    for line in HUMAN_LOG_LINES:
        sample = next(item for item in _human_samples() if item["log_line"] == line)
        rel = _rel(sample)
        assert rel == pytest.approx(HUMAN_REL_DEG[line], abs=0.05), (line, rel)
        assert rel > 0, (line, rel)
        band = arbiter_mod._hit_direction_band(rel, lr_enabled=True)
        assert band == HUMAN_BANDS[line], (line, rel, band)
        assert band in ("right", "right_rear"), (line, band)
        assert not band.startswith("left"), (line, band)


def test_human_confirmed_right_burst_text_never_says_left():
    """人证四条渲染出来只能带"右"，绝不许出现"左"。"""
    for line in HUMAN_LOG_LINES:
        sample = next(item for item in _human_samples() if item["log_line"] == line)
        band = arbiter_mod._hit_direction_band(_rel(sample), lr_enabled=True)
        text = arbiter_mod._hit_band_text(band, lr_enabled=True)
        assert text is not None, (line, band)
        assert "左" not in text, (line, band, text)
        assert "右" in text, (line, band, text)


def test_reverse_control_sign_flip_of_the_human_burst_lands_left():
    """反向对照（**不是产品行为**）：证明符号一翻，这四条一定会掉到 left_*。

    数学提醒：``rel = yaw + π - hull``，所以**只把原始 yaw 取反不是符号翻转** ——
    取反 yaw 会被 ``+π-hull`` 平移吸收（这四条实测落到 front：+12.7° / +13.8° /
    +18.8° / +20.7°，不是 left_*）。真正的符号翻转是 ``rel → -rel``；在 payload 层
    等价于把 ``yaw`` 与 ``hull_yaw`` 一起取反（世界整体镜像）。本用例两种都断言。
    """
    for line in HUMAN_LOG_LINES:
        sample = next(item for item in _human_samples() if item["log_line"] == line)
        rel = _rel(sample)
        flipped = -rel
        band = arbiter_mod._hit_direction_band(flipped, lr_enabled=True)
        assert band.startswith("left"), (line, rel, flipped, band)

        mirrored_payload = {
            "yaw": arbiter_mod.wrap_pi(-float(sample["yaw"])),
            "hull_yaw": arbiter_mod.wrap_pi(-float(sample["hull_yaw"])),
        }
        mirrored_rel = arbiter_mod._hit_relative_deg(mirrored_payload)
        assert mirrored_rel is not None
        assert mirrored_rel == pytest.approx(flipped, abs=1e-6), (line, mirrored_rel, flipped)
        assert arbiter_mod._hit_direction_band(mirrored_rel, lr_enabled=True) == band, (line, band)


# ============================================================ 八格边界（合成点）
BOUNDARY_CASES = [
    (0.0, "front", "正前方"),
    (22.5, "front", "正前方"),
    (-22.5, "front", "正前方"),
    (22.500001, "right_front", "右前方"),
    (-22.500001, "left_front", "左前方"),
    (67.499999, "right_front", "右前方"),
    (-67.499999, "left_front", "左前方"),
    (67.5, "right", "右边"),
    (-67.5, "left", "左边"),
    (112.499999, "right", "右边"),
    (-112.499999, "left", "左边"),
    (112.5, "right_rear", "右后方"),
    (-112.5, "left_rear", "左后方"),
    (157.499999, "right_rear", "右后方"),
    (-157.499999, "left_rear", "左后方"),
    (157.5, "rear", "正后方"),
    (-157.5, "rear", "正后方"),
    (180.0, "rear", "正后方"),
    (-180.0, "rear", "正后方"),
]


@pytest.mark.parametrize(("rel", "band", "word"), BOUNDARY_CASES)
def test_eight_sector_boundaries_follow_the_documented_convention(rel, band, word):
    """边界约定：<=22.5 正前 / <67.5 右前左前 / <112.5 右左 / <157.5 右后左后 / >=157.5 正后。"""
    assert arbiter_mod._hit_direction_band(rel, lr_enabled=True) == band
    text = arbiter_mod._hit_band_text(band, lr_enabled=True)
    assert text is not None and word in text, (rel, band, text)


@pytest.mark.parametrize("rel", [0.0, 22.5, -22.5, 157.5, -157.5, 179.9, -179.9, 180.0, -180.0])
def test_front_and_rear_never_name_a_side(rel):
    """反向对照②：正前/正后档（含 ±180 与四条边界）**不许出现"左"或"右"**。"""
    band = arbiter_mod._hit_direction_band(rel, lr_enabled=True)
    assert band in ("front", "rear"), (rel, band)
    text = arbiter_mod._hit_band_text(band, lr_enabled=True)
    assert text is not None
    assert "左" not in text and "右" not in text, (rel, text)


def test_left_right_words_only_come_from_left_right_bands():
    """八格词表：right* 只出"右"、left* 只出"左"、front/rear 两侧都不带。"""
    for band, word in arbiter_mod.HIT_SECTOR_WORDS.items():
        text = arbiter_mod._hit_band_text(band, lr_enabled=True)
        assert text is not None and word in text, (band, text)
        if band.startswith("right"):
            assert "右" in text and "左" not in text, (band, text)
        elif band.startswith("left"):
            assert "左" in text and "右" not in text, (band, text)
        else:
            assert "左" not in text and "右" not in text, (band, text)


# ============================================================ 开关 / 文档
def test_lr_switch_default_is_on_and_explicit_false_still_works():
    """v2.27：标定完成后默认打开八格；显式 false 仍然能关回去。"""
    assert settings_mod.DEFAULTS["hit_direction_lr_enabled"] is True
    assert settings_mod.parse_settings({}).hit_direction_lr_enabled is True
    assert settings_mod.DEFAULT_HIT_DIRECTION_LR_ENABLED is True
    assert settings_mod.parse_settings({"hit_direction_lr_enabled": False}).hit_direction_lr_enabled is False
    assert "DEFAULT_HIT_DIRECTION_LR_ENABLED = True" in (PLUGIN_DIR / "settings.py").read_text(
        encoding="utf-8"
    )


def test_calibration_is_written_down_in_the_plugin_docs():
    """文档闸：标定结论、日期、证据出处必须能在插件仓里查到（mod 仓只读，见报告）。

    v2.37 / S1 拆分后标定正文随常量搬进 ``arbiter/`` 包，这里改为扫整包（断言一条没改）。
    S5：README 拆分后标定正文在 ``docs/SPEECH_FEATURES.md``、版本行在 ``docs/CHANGELOG_DETAIL.md``。
    """
    feature_doc = (PLUGIN_DIR / "docs" / "SPEECH_FEATURES.md").read_text(encoding="utf-8")
    changelog = (PLUGIN_DIR / "docs" / "CHANGELOG_DETAIL.md").read_text(encoding="utf-8")
    settings = (PLUGIN_DIR / "settings.py").read_text(encoding="utf-8")
    arbiter = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted((PLUGIN_DIR / "arbiter").rglob("*.py"))
    )

    assert "已标定" in feature_doc and "2026-11-08" in feature_doc
    assert "rel>0=右" in feature_doc or "rel_deg > 0" in feature_doc
    assert "| v2.26 |" in changelog
    assert "已标定" in settings
    assert "ArcadeCamera.py:1336-1341" in settings
    assert "已标定" in arbiter
    assert "cameras.py:535-542" in arbiter


def test_fixture_is_valid_utf8_json_and_has_provenance():
    raw = FIXTURE.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    parsed = json.loads(raw.decode("utf-8"))
    assert parsed["version"] == 1
    assert parsed["source"]["log"].endswith("mod.log")
    assert len(parsed["samples"]) == 19
    assert all({"yaw", "hull_yaw", "band", "log_line", "time"} <= set(sample) for sample in parsed["samples"])
