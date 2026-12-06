"""v2.24：修「被夹击」判据的方向源 BUG（读了一个不存在的键 + 弧度当度用）。

**v2.23 及以前的错误链**（两条，叠在一起才成了"永远误报"）：

1. ``Arbiter._absorb_hits`` 从 **``you_damaged``** 的 payload 里取
   ``payload.get("hitDirYaw")``，可协议 见设计文档 的 ``you_damaged`` 只有
   ``health / delta / ratio_after / hits / last_ts`` 这几个键 —— 那个键**恒为 None**；
2. ``_angle_gap`` / ``SUPPRESS_SPREAD_DEG = 60.0`` 是按**度**设计的，而方向真正长在
   ``you_hit.yaw`` 上（**弧度**），就算改对键名也不能直接喂（``% 360.0`` 会得到 0~6.28）。

结果：``_directions_spread()`` 的 ``yaws`` 恒为空 → ``len(yaws) < 2`` → 走
"没有方向数据 = 当作已分散"的降级路径返回 ``True``，"被夹击"退化成
"6 秒内挨 ≥2 下 + 掉 ≥10% 血" —— 同一个人、同一个方向连打两炮也会念"被盯上了"。

v2.24 的行为：

* 方向**只**从 ``you_hit`` 取：``yaw_deg``（度）优先，否则 ``degrees(yaw)``（弧度），
  都没有/不是数字/非有限 → ``None``（不猜）；⛔ 不再读 ``you_damaged`` 的任何方向键；
* 一帧最多记 **1** 条受击样本（样本由 ``you_hit`` 驱动；同帧的 ``you_damaged``
  只算"同一次受击"，不额外记）；
* 有效方向样本 **< 2** → ``_directions_spread`` 返回 ``False``（**证据不足不许说"被夹击"**）；
* 判据仍按**世界系绝对方向差**（不减 ``hull_yaw`` —— 那是 v2.22 受击方位话术的事）；
* ``speak`` / ``drop`` 的 ``suppressed`` 行尾带 ``hits=n spread=yes|no yaws=[...]``
  （角度 1 位小数、最多 4 个，⛔ 不含攻击者 / 距离 / 角度话术）。

自检闸（任务书 见设计文档 a~g；g = 全量 pytest + ruff，不在本文件里）：

| 闸 | 用例 |
|---|---|
| a) 同方向两炮（90° / 90°）不报 | ``test_a_same_direction_two_shots_do_not_report_suppressed`` |
| b) 左右夹击（90° / 260°，夹角 170°）报 + 每局 ≤3 | ``test_b_...`` / ``test_b_per_battle_cap_stays_three`` |
| c) 只给弧度 ``yaw`` → 换算成度再判 | ``test_c_radian_yaw_is_converted_to_degrees`` |
| d) 两帧 ``you_hit`` 都没方向 → 不报 | ``test_d_no_direction_never_reports_suppressed`` |
| e) 同帧 ``you_hit`` + ``you_damaged`` 只记 1 条 | ``test_e_same_frame_hit_and_damage_records_one_sample`` |
| f) v2.19 的 C5 "15 秒 ≥3 次"记账不变 | ``test_f_c5_burst_accounting_is_unchanged`` |
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

SUPPRESSED_LINE = "被盯上了，{MASTER_NAME}，先躲一下。"
_T0 = 1000.0


# ------------------------------------------------------------------ 造帧/造事件
def _frame(seq: int, *, health: float = 1.0, events=(), arena: str = "arena-v224"):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=_T0,
        mode="battle",
        arena_id=arena,
        me={"vehicle_name": "WZ-219", "health_ratio": health, "alive": True, "reload_ratio": 0.5, "fires": 0},
        team={"enemy_alive": 15, "enemy_total": 15, "ally_alive": 15, "ally_total": 15, "enemy_total_known": True},
        arena={"period": 2, "time_left": 300},
        mode_kind="standard",
        events=tuple(events),
    )


def _hit(seq: int, payload: dict | None = None) -> dict:
    """一条 ``you_hit``（方向唯一合法来源：``yaw_deg`` 度 / ``yaw`` 弧度）。"""
    return {"seq": seq, "id": "you_hit", "ts": _T0, "payload": dict(payload or {})}


def _damaged(seq: int, *, health: int = 1672, max_health: int = 1900, delta: int = 228) -> dict:
    """一条 ``you_damaged``：协议 见设计文档 的字段，**没有方向键**（v2.24 一个都不读）。"""
    return {
        "seq": seq,
        "id": "you_damaged",
        "ts": _T0,
        "payload": {
            "health": health,
            "max_health": max_health,
            "delta": delta,
            "ratio_after": health / max_health,
            "hits": 1,
        },
    }


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion224")
    return arbiter_mod.Arbiter(logger=logger, **kwargs), logger


def _lines(logger) -> list[str]:
    """``info: xxx`` → ``xxx``（只看内容，不看级别前缀）。"""
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _has_suppressed(text: str | None) -> bool:
    return "被盯上" in (text or "")


# =========================================================== 闸 a：同方向两炮不报
def test_a_same_direction_two_shots_do_not_report_suppressed():
    """同一 ``yaw``（90°）两帧 ``you_hit`` + 一帧 ``you_damaged``（掉 12% 血）→ **不报**。

    v2.23 及以前：方向取不到 → 降级判据 → 这两炮会误报"被盯上了"。v2.24 要求不报。
    """
    arb, _ = _arb(min_gap_s=0.0)
    assert arb.observe(_frame(1, health=1.0), 0.0) is None
    arb.observe(_frame(2, health=1.0, events=[_hit(1, {"yaw_deg": 90.0})]), 1.0)
    arb.observe(_frame(3, health=1.0, events=[_hit(2, {"yaw_deg": 90.0})]), 2.0)
    said = arb.observe(_frame(4, health=0.88, events=[_damaged(3)]), 3.0)

    assert not _has_suppressed(said), said
    assert arb._suppressed_count == 0
    hits, spread, yaws = arb._suppress_diag
    assert (hits, spread, yaws) == (2, False, (90.0, 90.0)), arb._suppress_diag


# =========================================================== 闸 b：左右夹击要报
def test_b_crossfire_from_two_sides_reports_suppressed():
    """``yaw`` = 90° 与 260°（夹角 170°）两炮 + 掉 12% 血 → **报** ``suppressed``。"""
    arb, _ = _arb(min_gap_s=0.0)
    assert arb.observe(_frame(1, health=1.0), 0.0) is None
    arb.observe(_frame(2, health=1.0, events=[_hit(1, {"yaw_deg": 90.0})]), 1.0)
    # 第二炮落在同一帧：``you_hit`` + ``you_damaged`` 各一条（真实一炮两条的形状）。
    said = arb.observe(
        _frame(3, health=0.88, events=[_hit(2, {"yaw_deg": 260.0}), _damaged(2)]), 2.0
    )

    assert said == SUPPRESSED_LINE, said
    assert arb._suppressed_count == 1
    hits, spread, yaws = arb._suppress_diag
    assert (hits, spread, yaws) == (2, True, (90.0, 260.0)), arb._suppress_diag
    # 同帧的 you_damaged 没有额外记样本：一帧一条。
    assert [yaw for _, yaw, _ in arb._hit_samples] == [90.0, 260.0]


def test_b_per_battle_cap_stays_three():
    """每局 **≤3 次** 不变：连来四轮夹击，计数停在 3。"""
    arb, _ = _arb(min_gap_s=0.0)
    assert arbiter_mod.SUPPRESS_MAX_PER_BATTLE == 3
    assert arb.observe(_frame(1, health=1.0), 0.0) is None
    health = 1.0
    for index in range(4):
        health -= 0.12
        yaw_deg = 90.0 if index % 2 == 0 else 260.0
        arb.observe(
            _frame(2 + index, health=health, events=[_hit(10 + index, {"yaw_deg": yaw_deg})]),
            1.0 + index * 2.0,
        )
    assert arb._suppressed_count == 3, arb._suppressed_count


# =========================================================== 闸 c：弧度 → 度
def test_c_radian_yaw_is_converted_to_degrees():
    """只给 ``yaw``（**弧度**，如 ``1.5708``）不给 ``yaw_deg`` → 换算成 90.0° 再判。

    ``1.5708 rad`` ≈ 90.0°，``4.5379 rad`` ≈ 260.0° → 夹角 170° → 报。若把弧度当度用，
    两者差值只有 ~3°（不报）—— 所以"报了"本身就是"换算对了"的证据。
    """
    arb, _ = _arb(min_gap_s=0.0)
    assert arb.observe(_frame(1, health=1.0), 0.0) is None
    arb.observe(_frame(2, health=1.0, events=[_hit(1, {"yaw": 1.5708})]), 1.0)
    said = arb.observe(_frame(3, health=0.88, events=[_hit(2, {"yaw": 4.5379})]), 2.0)

    yaws = [yaw for _, yaw, _ in arb._hit_samples]
    assert yaws[0] == pytest.approx(90.0, abs=0.01), yaws
    assert yaws[1] == pytest.approx(260.0, abs=0.01), yaws
    assert arbiter_mod._angle_gap(yaws[0], yaws[1]) > arbiter_mod.SUPPRESS_SPREAD_DEG, yaws
    assert said == SUPPRESSED_LINE, said


# =========================================================== 闸 d：没方向不许报
def test_d_no_direction_never_reports_suppressed():
    """两帧 ``you_hit`` 都不带 ``yaw`` / ``yaw_deg`` → **不报**（降级判据改成 False）。"""
    arb, _ = _arb(min_gap_s=0.0)
    assert arb.observe(_frame(1, health=1.0), 0.0) is None
    arb.observe(_frame(2, health=1.0, events=[_hit(1, {})]), 1.0)
    # 显式 null 也一样：缺键 / null 都当"没有方向"，不拿 0 顶替。
    arb.observe(_frame(3, health=1.0, events=[_hit(2, {"yaw": None, "yaw_deg": None})]), 2.0)
    said = arb.observe(_frame(4, health=0.88, events=[_damaged(3)]), 3.0)

    assert not _has_suppressed(said), said
    assert arb._suppressed_count == 0
    hits, spread, yaws = arb._suppress_diag
    assert (hits, spread, yaws) == (2, False, ()), arb._suppress_diag


# =========================================================== 闸 e：一帧一条样本
def test_e_same_frame_hit_and_damage_records_one_sample():
    """同一帧 ``you_hit`` + ``you_damaged`` → 样本环只 +1，且方向取 ``you_hit`` 的。"""
    arb, _ = _arb(min_gap_s=0.0)
    assert arb.observe(_frame(1, health=1.0), 0.0) is None
    assert len(arb._hit_samples) == 0

    arb.observe(_frame(2, health=0.88, events=[_hit(1, {"yaw_deg": 90.0}), _damaged(2)]), 1.0)
    assert len(arb._hit_samples) == 1, arb._hit_samples
    assert arb._hit_samples[0][1] == 90.0

    # 同帧两条 you_hit（写端重复/两发同帧）也只记一条，方向认第一条。
    arb.observe(
        _frame(3, health=0.76, events=[_hit(3, {"yaw_deg": 260.0}), _hit(4, {"yaw_deg": 10.0})]), 2.0
    )
    assert len(arb._hit_samples) == 2, arb._hit_samples
    assert arb._hit_samples[1][1] == 260.0

    # 只有 you_damaged 的帧**不进**样本环（它没有方向键，也不许把一炮数两次）。
    arb.observe(_frame(4, health=0.64, events=[_damaged(5)]), 3.0)
    assert len(arb._hit_samples) == 2, arb._hit_samples


# =========================================================== 闸 f：C5 记账不变
def test_f_c5_burst_accounting_is_unchanged():
    """v2.19 的"15 秒内挨 ≥3 次"仍按**帧**记账：you_hit / you_damaged 都算，合并句照旧。"""
    arb, log = _arb(min_gap_s=0.0, hit_reaction_enabled=True, hit_reaction_level="full")
    first = arb.observe(_frame(1, events=[_hit(1, {})]), 0.0)
    second = arb.observe(_frame(2, events=[_hit(2, {})]), 5.0)
    merged = arb.observe(_frame(3, events=[_hit(3, {})]), 10.0)
    after = arb.observe(_frame(4, events=[_hit(4, {})]), 12.0)

    assert first is not None and not _has_suppressed(first), first
    assert second is None, "15 秒冷却内的第二下不该逐发喊"
    assert merged == "连着挨了几下，稳住。", merged
    assert after is None, "合并句出口后，窗口内不许再逐发喊"
    assert len(arb._hit_burst_times) == 4, arb._hit_burst_times
    assert any("hit_merged" in line for line in _lines(log)), _lines(log)

    # ``you_damaged`` 独占一帧也照样记一次"挨打"（C5 不看方向、不进受击样本环）。
    arb2, _ = _arb(min_gap_s=0.0)
    arb2.observe(_frame(1, health=0.88, events=[_damaged(1)]), 1.0)
    assert len(arb2._hit_burst_times) == 1, arb2._hit_burst_times
    assert len(arb2._hit_samples) == 0, arb2._hit_samples


# =========================================================== 日志：判据看得见
def test_suppressed_log_lines_show_hits_spread_and_yaws():
    """``speak suppressed`` / ``drop suppressed`` 都要带 ``hits= spread= yaws=``。"""
    arb, log = _arb(min_gap_s=0.0)
    assert arb.observe(_frame(1, health=1.0), 0.0) is None
    arb.observe(_frame(2, health=1.0, events=[_hit(1, {"yaw_deg": 90.0})]), 1.0)
    assert arb.observe(_frame(3, health=0.88, events=[_hit(2, {"yaw_deg": 260.0}), _damaged(2)]), 2.0) == (
        SUPPRESSED_LINE
    )
    # 4 秒内又来一发：判据仍然成立，但同类冷却 30 秒 → 只能 drop（行里照样要看得见判据）。
    arb.observe(_frame(4, health=0.76, events=[_hit(3, {"yaw_deg": 10.0})]), 3.0)

    lines = _lines(log)
    speaks = [line for line in lines if line.startswith("speak suppressed")]
    drops = [line for line in lines if line.startswith("drop suppressed reason=type_cooldown")]
    assert speaks, lines
    assert "hits=2" in speaks[0], speaks[0]
    assert "spread=yes" in speaks[0], speaks[0]
    assert "yaws=[90.0, 260.0]" in speaks[0], speaks[0]
    assert drops, lines
    assert "hits=3" in drops[0], drops[0]
    assert "spread=yes" in drops[0], drops[0]
    assert "yaws=[90.0, 260.0, 10.0]" in drops[0], drops[0]
    # ⛔ 日志里也不许出现攻击者 / 距离这类敌方信息。
    for line in speaks + drops:
        lowered = line.lower()
        assert "attacker" not in lowered, line
        assert "distance" not in lowered, line
        assert "米" not in line, line


def test_yaws_log_format_is_one_decimal_and_at_most_four():
    assert arbiter_mod._format_yaws([90.0, 260.0]) == "[90.0, 260.0]"
    assert arbiter_mod._format_yaws([1.26, 2.0]) == "[1.3, 2.0]"
    assert arbiter_mod._format_yaws([1, 2, 3, 4, 5]) == "[1.0, 2.0, 3.0, 4.0]"
    assert arbiter_mod.SUPPRESS_LOG_YAWS == 4


def test_directions_spread_requires_two_valid_samples():
    """证据不足 → False；两两夹角 > 60° → True（350° 与 10° 只差 20° → False）。"""
    assert arbiter_mod._directions_spread([]) is False
    assert arbiter_mod._directions_spread([(0.0, 90.0, 0.9), (1.0, None, 0.9)]) is False
    assert arbiter_mod._directions_spread([(0.0, 90.0, 0.9), (1.0, 260.0, 0.9)]) is True
    assert arbiter_mod._directions_spread([(0.0, 90.0, 0.9), (1.0, 120.0, 0.9)]) is False
    assert arbiter_mod._directions_spread([(0.0, 350.0, 0.9), (1.0, 10.0, 0.9)]) is False


def test_hit_yaw_prefers_degrees_then_radians_then_none():
    """取值优先级：``yaw_deg``（数字）→ ``degrees(yaw)`` → ``None``，脏值一律不猜。"""
    assert arbiter_mod._hit_yaw_deg({"yaw_deg": 90.0, "yaw": 1.5708}) == 90.0
    assert arbiter_mod._hit_yaw_deg({"yaw_deg": "90", "yaw": 1.5708}) == pytest.approx(90.0, abs=0.01)
    assert arbiter_mod._hit_yaw_deg({"yaw": 1.5708}) == pytest.approx(90.0, abs=0.01)
    assert arbiter_mod._hit_yaw_deg({}) is None
    assert arbiter_mod._hit_yaw_deg({"yaw": None, "yaw_deg": None}) is None
    assert arbiter_mod._hit_yaw_deg({"yaw_deg": True}) is None
    assert arbiter_mod._hit_yaw_deg({"yaw_deg": float("nan")}) is None
    assert arbiter_mod._hit_yaw_deg({"yaw": float("inf")}) is None
    # 脏值也别把仲裁器弄挂：超大整数转 float 会 OverflowError，弧度换度会溢出成 inf。
    assert arbiter_mod._hit_yaw_deg({"yaw_deg": 10**400}) is None
    assert arbiter_mod._hit_yaw_deg({"yaw": 1e308}) is None
    assert arbiter_mod._hit_yaw_deg(None) is None
    # 世界系同一个量：弧度版与度数版必须换算成同一个角（不是"弧度当度用"）。
    assert arbiter_mod._hit_yaw_deg({"yaw": math.radians(260.0)}) == pytest.approx(260.0, abs=1e-6)


def test_no_suppress_config_key_was_added():
    """v2.24 不新增配置键（suppress 沿用现有阈值常量）。"""
    assert not [key for key in settings_mod.DEFAULTS if "suppress" in key]


def test_readme_and_roadmap_record_the_v224_behavior_change():
    """行为变化必须写进版本记录 + 正文 + ROADMAP 条目：**被夹击会变少报**。

    S5：README 拆分后，正文在 ``docs/SPEECH_COMBAT.md``、版本行在 ``docs/CHANGELOG_DETAIL.md``
    （断言内容一条没改，只换读取目标）。
    """
    plugin_dir = Path(__file__).resolve().parents[1]
    behavior_doc = (plugin_dir / "docs" / "SPEECH_COMBAT.md").read_text(encoding="utf-8")
    changelog = (plugin_dir / "docs" / "CHANGELOG_DETAIL.md").read_text(encoding="utf-8")
    roadmap = (plugin_dir / "docs" / "COMPANION_ROADMAP.md").read_text(encoding="utf-8")

    assert "| v2.24 |" in changelog, "版本记录缺 v2.24"
    assert "hitDirYaw" in behavior_doc and "you_hit" in behavior_doc
    assert "弧度" in behavior_doc and "yaw_deg" in behavior_doc
    assert "少报" in behavior_doc, "必须写清'被夹击'的报出条件变严、会少报"

    assert "v2.24" in roadmap, "ROADMAP 变更记录缺 v2.24"
    assert "被夹击" in roadmap and "少报" in roadmap
