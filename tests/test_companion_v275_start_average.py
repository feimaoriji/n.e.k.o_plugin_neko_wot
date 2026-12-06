"""v2.75：`battle_start` 的「均伤」两档暂时关掉（`battle_start_average_enabled`）。

任务书 X（2026-11-29 10:2x 开发派单，用户拍板"既然数据还不准就先不播报"）。
真机账本 156 局实测：``dmg`` 长期是 ``null``（11-22 之前 0/N，11-28 才 12/47、11-29 2/5），
同车样本极少，而且**口径与营地不同**（我们只算伤害，营地是标伤）—— 念出来是误导。

四道闸（任务书 §验收）：

| 闸 | 用例 |
|---|---|
| ① 开关 False → 有均伤样本也**不**出"均伤"句 | ``test_switch_off_skips_the_average_tier_even_with_samples`` / ``…the_battles_tier…`` |
| ② 开关 True → 恢复原行为（样本 ≥3 才说） | ``test_switch_on_restores_the_average_tier`` / ``…the_battles_tier`` / ``…still_needs_three_samples`` |
| ③ 开关 False 时"今天第 N 局"照旧 | ``test_switch_off_keeps_the_today_count_tiers`` |
| ④ 默认值断言 | ``test_default_is_false_and_dirty_values_fall_back_to_false`` |

外加面板一行 + 接线就地热生效（``test_panel_exposes_the_switch_and_it_hot_applies``）。
"""

from __future__ import annotations

import asyncio

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
panel_mod = _pkg.panel
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

Battle = _pkg.history.Battle
History = _pkg.history.History


# ------------------------------------------------------------------ 造帧 / 造器 / 造账本
def _frame(seq: int = 1, *, vehicle: str | None = "WZ-219", events=()) -> object:
    me: dict = {"health_ratio": 0.9, "alive": True}
    if vehicle is not None:
        me["vehicle_name"] = vehicle
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id="arena-v275",
        me=me,
        team={"enemy_alive": 15, "enemy_total": 15, "ally_alive": 15, "ally_total": 15},
        arena={"period": 2, "time_left": 300, "map": "荒蛮之地"},
        mode_kind="standard",
        result=None,
        events=tuple(events),
    )


def _start(seq: int = 700) -> dict:
    return {"seq": seq, "id": "battle_start", "ts": 1000.0, "payload": {}}


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.v275")
    return arbiter_mod.Arbiter(logger=logger, **kwargs), logger


def _battle(*, vehicle: str = "WZ-219", dmg: int | None = 1000, ts: float = 100.0) -> Battle:
    return Battle(
        ts=ts,
        map="荒蛮之地",
        vehicle=vehicle,
        mode_kind="standard",
        result="win",
        kills=1,
        dmg=dmg,
        deaths=0,
        seconds=300,
    )


def _seed(tmp_path, rows, name: str = "ledger") -> History:
    book = History(tmp_path / name / "neko_battles.jsonl")
    for row in rows:
        assert book.append(row) is True
    return book


# ------------------------------------------------ ① 开关 False：有样本也不说均伤
def test_switch_off_skips_the_average_tier_even_with_samples(tmp_path):
    """同车 4 局、均伤 1000（开关 True 时本该说「这台车均伤 1000」）→ False 时必须不说。"""
    history = _seed(tmp_path, [_battle(dmg=1000, ts=100.0 + index) for index in range(4)])
    arb, _ = _arb(
        min_gap_s=0.0,
        history=history,
        battle_start_persona_enabled=True,
        battle_start_average_enabled=False,
    )

    said = arb.observe(_frame(events=[_start()]), 1000.0)

    assert said is not None
    assert "均伤" not in said, said
    assert "台车" not in said, said  # 两档的开头都是「这台车…」，一起钉住
    # ⛔ 但"今天第 N 局"这条线必须照旧（4 局已打完 + 本局 = 第 5 局）
    assert "今天第 5 局" in said, said


def test_switch_off_skips_the_battles_tier_even_with_samples(tmp_path):
    """同车 4 局但都没伤害（avg=None，开关 True 时该说「这台车 4 局」）→ False 时必须不说。"""
    history = _seed(tmp_path, [_battle(dmg=None, ts=100.0 + index) for index in range(4)])
    arb, _ = _arb(
        min_gap_s=0.0,
        history=history,
        battle_start_persona_enabled=True,
        battle_start_average_enabled=False,
    )

    said = arb.observe(_frame(events=[_start()]), 1000.0)

    assert said is not None
    assert "台车" not in said, said
    assert "今天第 5 局" in said, said


# ------------------------------------------------ ② 开关 True：恢复 v2.19 原行为
def test_switch_on_restores_the_average_tier(tmp_path):
    history = _seed(tmp_path, [_battle(dmg=1000, ts=100.0 + index) for index in range(4)])
    arb, _ = _arb(
        min_gap_s=0.0,
        history=history,
        battle_start_persona_enabled=True,
        battle_start_average_enabled=True,
    )

    said = arb.observe(_frame(events=[_start()]), 1000.0)

    assert said is not None and "均伤 1000" in said, said
    assert "今天第 5 局" in said, said


def test_switch_on_restores_the_battles_tier(tmp_path):
    history = _seed(tmp_path, [_battle(dmg=None, ts=100.0 + index) for index in range(4)])
    arb, _ = _arb(
        min_gap_s=0.0,
        history=history,
        battle_start_persona_enabled=True,
        battle_start_average_enabled=True,
    )

    said = arb.observe(_frame(events=[_start()]), 1000.0)

    assert said is not None and "这台车 4 局" in said, said


def test_switch_on_still_needs_three_samples(tmp_path):
    """⛔ 开关打开也不放宽样本门槛：同车只有 2 局 → 一个字不提均伤（回到"今天第 N 局"）。"""
    history = _seed(tmp_path, [_battle(dmg=1000, ts=100.0 + index) for index in range(2)])
    arb, _ = _arb(
        min_gap_s=0.0,
        history=history,
        battle_start_persona_enabled=True,
        battle_start_average_enabled=True,
    )

    said = arb.observe(_frame(events=[_start()]), 1000.0)

    assert said is not None
    assert "均伤" not in said, said
    assert "今天第 3 局" in said, said


# ------------------------------------------------ ③ 开关 False：今天第 N 局照旧
def test_switch_off_keeps_the_today_count_tiers(tmp_path):
    """⛔ 任务书硬要求：只关均伤两档，"今天第 N 局"（含按车计数）一个字都不许跟着哑。"""
    history = _seed(tmp_path, [_battle(dmg=1000, ts=100.0 + index) for index in range(4)])

    # (a) 读不到车名 → 最朴素的「今天第 N 局」档（day）
    arb, _ = _arb(
        min_gap_s=0.0,
        history=history,
        battle_start_persona_enabled=True,
        battle_start_average_enabled=False,
    )
    said = arb.observe(_frame(vehicle=None, events=[_start()]), 1000.0)
    assert said is not None and said.startswith("今天第 5 局"), said

    # (b) 读得到车名 → 按车计数那档（day_vehicle）照旧，只是不再带均伤
    arb2, _ = _arb(
        min_gap_s=0.0,
        history=history,
        battle_start_persona_enabled=True,
        battle_start_average_enabled=False,
    )
    said2 = arb2.observe(_frame(events=[_start()]), 1000.0)
    assert said2 is not None and "今天第 5 局" in said2, said2
    assert "WZ-219" in said2, said2
    assert "均伤" not in said2, said2


# ------------------------------------------------ ④ 默认值 / 脏值回落
def test_default_is_false_and_dirty_values_fall_back_to_false():
    assert settings_mod.DEFAULTS["battle_start_average_enabled"] is False
    assert settings_mod.Settings().battle_start_average_enabled is False
    assert settings_mod.parse_settings({}).battle_start_average_enabled is False

    for raw in ("true", "TRUE", " 1 ", "yes", "on", 1, 2.5):
        assert settings_mod.parse_settings({"battle_start_average_enabled": raw}).battle_start_average_enabled is True, raw
    for raw in ("false", "no", "off", 0):
        assert (
            settings_mod.parse_settings({"battle_start_average_enabled": raw}).battle_start_average_enabled is False
        ), raw
    # 脏值一律回落 **False**（"数据不准就先别说"那一侧，和 team_events_enabled 同一口径）
    for dirty in ("maybe", "", "   ", None, [], {}, object()):
        assert (
            settings_mod.parse_settings({"battle_start_average_enabled": dirty}).battle_start_average_enabled
            is False
        ), dirty


# ------------------------------------------------ 面板 / 接线
def test_panel_exposes_the_switch_and_it_hot_applies(make_plugin):
    keys = [item["key"] for item in panel_mod.schema_payload()]
    assert "battle_start_average_enabled" in keys
    assert keys.index("battle_start_average_enabled") == list(panel_mod.PANEL_KEYS).index(
        "battle_start_average_enabled"
    )
    entry = next(item for item in panel_mod.schema_payload() if item["key"] == "battle_start_average_enabled")
    # group 与开场/账本那几个开关同一组（「说话多少」卡片）
    assert entry["group"] == "speech"
    assert entry["kind"] == "bool"
    assert entry["help"] == "开场念本车历史均伤（数据未稳，默认关）。"
    assert entry["label"] and entry["label_en"] and entry["help_en"]
    assert panel_mod.defaults_for_panel()["battle_start_average_enabled"] is False

    plugin, host = make_plugin({"dry_run": True})
    asyncio.run(plugin.startup())
    assert plugin._arbiter.battle_start_average_enabled is False
    records = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert records, host.logger.records
    assert "start_avg=False" in records[0], records[0]

    # 面板改这一行要真的落到活着的仲裁器上（不重建 Arbiter）
    arbiter_id = id(plugin._arbiter)
    applied = plugin._apply_updates({"battle_start_average_enabled": True})
    assert applied["battle_start_average_enabled"] is True
    assert plugin._arbiter.battle_start_average_enabled is True
    assert id(plugin._arbiter) == arbiter_id
