"""US-002 / v2.12：三级紧急度表（``EVENT_LEVELS`` + ``LEVEL_PRIORITY``）。

这一批用例守的是"**档位只有一个真相**"，四件事：

1. **成员精确**：三档各自的 id 集合逐条比对任务书 G1 —— 多一个少一个都红；
2. **数值固定**：``LEVEL_PRIORITY`` 就是 90 / 50 / 10，键必须是那三个档位常量
   （不许出现字面量 ``"critical"`` 之外的第四种写法）；
3. **覆盖完整**：``PRIORITY``（档内排序）与 ``DERIVED_EVENT_IDS``（派生层合成）里的
   每个 id 都必须在 ``EVENT_LEVELS`` 里登记过 —— 漏一个就是"这条事件没有档位"；
4. **默认档**：未登记的 id 取 ``warning``、不抛异常（新事件 id 不能把插件打哑）。

⚠️ 本文件**不测仲裁行为**（按档选谁说是 US-003 的事），只锁常量表本身。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter

# 任务书 G1 的三档成员，**在测试里写死一份**（不跟实现互抄）：实现改表，这里先红。
# v2.12 / US-003 补登 4 个 id：fire_out → info；module_damaged / crew_dead /
# ammo_low → warning（它们本来就在 phrases.json 里，只是 US-002 建表时漏了档位）。
CRITICAL_IDS = frozenset({"you_died", "battle_end", "on_fire", "hp_critical", "you_killed"})
WARNING_IDS = frozenset(
    {
        "you_respawned",
        "you_damaged",
        "you_hit",
        "you_assisted",
        # v2.70：引信换弹（mod 新事件 ``you_fuze``）—— 玩家自己按的机制回执，与
        # ``you_assisted`` 同档内位次 25；只有 damage / pen 两句，表外 kind 静默。
        "you_fuze",
        # v2.71：校炮系统（mod 新事件 ``you_shell_params``）—— 玩家自己按的机制切换回执，
        # 档内位次 15（与 ``mode_switched`` / ``mech_boost`` 同级）；四个 subtype 各一句。
        "you_shell_params",
        "enemy_killed",
        "ally_killed",
        "suppressed",
        "time_low",
        # v2.23 / M3：前线/整局倒计时（t_left 推导值驱动的 120/60/30 三档）——
        # 和 time_low 同为"时钟闸"，两者互斥（time_left 在就不看 t_left）。
        "countdown",
        "team_behind",
        "enemy_low",
        "mode_switched",
        "module_damaged",
        "crew_dead",
        "ammo_low",
        # v2.25 / M4：装填细分（弹鼓 / 自动装填机）—— 边沿提醒，比机制回执更该听见，
        # 但仍排在受击/击杀/时钟之后（warning 档内 PRIORITY=11）。
        "reload_detail",
        # v2.33：我造成的伤害（``you_shot`` 一梭子一句）—— 档内位次 26：低于击毁(30)、
        # 高于装填(11)，正是用户拍板的"比装填高、比击毁低"。
        "you_shot",
        # v2.52：蓄力齐射（独立 id）—— 档内位次 **24**，夹在 mode_switched(15) 与
        # you_shot(26) 之间：齐射是战果，不许被"你切了模式"这种提示吞掉。
        "you_salvo",
        # v2.60：助推回执（mod 新事件 ``mech_boost``）—— 和 ``mode_switched`` 同一族
        # （玩家自己按的机制回执），档内位次同为 15；抖动/去重自己另算一层。
        "mech_boost",
        # v2.62：过热 A/C 两档（派生，``me.heat`` 的边沿）—— "可以等"的机制回执，
        # 档内位次 12，走正常排队（``DEFERRABLE``）。
        "mech_heat_overheated",
        "mech_heat_cooled",
    }
)
INFO_IDS = frozenset(
    {
        "reload_done",
        "fire_cleared",
        "battle_start",
        "fire_out",
        "team_numbers",
        # v2.18 / C4：二阶静默的陪伴句 —— 不依赖任何战况，只能垫底，所以进 info。
        "idle_company",
        # v2.72：红外搜索与跟踪系统就绪（mod 新事件 ``you_sight_ready``）—— 机制回执
        # （"这功能现在能用了"），不是战况；档内位次 9（只比 ``idle_company`` 高一位）。
        "you_sight_ready",
    }
)


def _ids_in(level: str) -> frozenset[str]:
    """当前实现里归在这一档下的全部 id。"""
    return frozenset(event_id for event_id, value in arbiter_mod.EVENT_LEVELS.items() if value == level)


def test_critical_tier_members_are_exact():
    """critical 五个：阵亡 / 结算 / 着火 / 血线告急 / 击杀（v2.68 提档）。"""
    assert _ids_in(arbiter_mod.LEVEL_CRITICAL) == CRITICAL_IDS


def test_warning_tier_members_are_exact():
    """warning 是战况与战术提醒，共 23 个（v2.71 新增 ``you_shell_params``）。"""
    assert _ids_in(arbiter_mod.LEVEL_WARNING) == WARNING_IDS


def test_info_tier_members_are_exact():
    """info 只有机制回执 + 开场白 + 人数报点（v2.12 补登 fire_out，v1.30 加 team_numbers，
    v2.72 加 ``you_sight_ready``）。"""
    assert _ids_in(arbiter_mod.LEVEL_INFO) == INFO_IDS


def test_tiers_partition_the_table_without_leftovers():
    """三档合起来正好覆盖整张表：没有第四个档位，也没有落单的 id。"""
    assert CRITICAL_IDS | WARNING_IDS | INFO_IDS == set(arbiter_mod.EVENT_LEVELS)
    # v2.18 / C4：24 → 25（新增派生 id ``idle_company``，info 档）；
    # v2.23 / M3：25 → 26（新增派生 id ``countdown``，warning 档）；
    # v2.25 / M4：26 → 27（新增派生 id ``reload_detail``，warning 档）；
    # v2.33：27 → 28（新增派生 id ``you_shot``，warning 档）。
    # v2.52：28 → 29（新增派生 id ``you_salvo``，warning 档）。
    # v2.60：29 → 30（新增 mod 事件 ``mech_boost``，warning 档）。
    # v2.62：30 → 32（新增派生 ``mech_heat_overheated`` / ``mech_heat_cooled``，warning 档）。
    # v2.70：32 → 33（新增 mod 事件 ``you_fuze``，warning 档）。
    # v2.71：33 → 34（新增 mod 事件 ``you_shell_params``，warning 档）。
    # v2.72：34 → 35（新增 mod 事件 ``you_sight_ready``，info 档）。
    assert len(arbiter_mod.EVENT_LEVELS) == 35
    assert CRITICAL_IDS.isdisjoint(WARNING_IDS)
    assert CRITICAL_IDS.isdisjoint(INFO_IDS)
    assert WARNING_IDS.isdisjoint(INFO_IDS)


def test_level_constants_and_levels_order():
    """档位字符串是小写字面量；``LEVELS`` 由急到缓排列（判高低档时按它比）。"""
    assert arbiter_mod.LEVEL_CRITICAL == "critical"
    assert arbiter_mod.LEVEL_WARNING == "warning"
    assert arbiter_mod.LEVEL_INFO == "info"
    assert tuple(arbiter_mod.LEVELS) == (
        arbiter_mod.LEVEL_CRITICAL,
        arbiter_mod.LEVEL_WARNING,
        arbiter_mod.LEVEL_INFO,
    )
    # 表里出现的值只能是这三个常量之一，不许有拼写变体（"Critical" / "warn"）。
    assert set(arbiter_mod.EVENT_LEVELS.values()) == set(arbiter_mod.LEVELS)


def test_level_priority_is_90_50_10():
    """通道层数值定死 90 / 50 / 10，键用三个档位常量，且严格递减。"""
    level_priority = arbiter_mod.LEVEL_PRIORITY

    assert level_priority == {
        arbiter_mod.LEVEL_CRITICAL: 90,
        arbiter_mod.LEVEL_WARNING: 50,
        arbiter_mod.LEVEL_INFO: 10,
    }
    assert set(level_priority) == set(arbiter_mod.LEVELS)
    assert (
        level_priority[arbiter_mod.LEVEL_CRITICAL]
        > level_priority[arbiter_mod.LEVEL_WARNING]
        > level_priority[arbiter_mod.LEVEL_INFO]
    )


def test_every_priority_id_has_a_level():
    """``PRIORITY`` 里的每个 id 都必须登记档位 —— 否则它没有"跨档"这一维。"""
    missing = sorted(set(arbiter_mod.PRIORITY) - set(arbiter_mod.EVENT_LEVELS))
    assert missing == []
    # 反过来不要求：battle_start 有档位但不参与档内排序（它是开场白特例）。
    assert "battle_start" in arbiter_mod.EVENT_LEVELS
    assert "battle_start" not in arbiter_mod.PRIORITY


def test_every_derived_event_id_has_a_level():
    """派生层合成的事件 id 也一个不少地登记了档位。"""
    missing = sorted(set(arbiter_mod.DERIVED_EVENT_IDS) - set(arbiter_mod.EVENT_LEVELS))
    assert missing == []


def test_unknown_event_id_falls_back_to_warning():
    """未登记的 id → ``warning``，**不抛异常**（老 mod 冒出新事件别把插件打哑）。"""
    assert arbiter_mod.DEFAULT_LEVEL == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.EVENT_LEVELS.get("no_such_event", arbiter_mod.DEFAULT_LEVEL) == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.LEVEL_PRIORITY[arbiter_mod.DEFAULT_LEVEL] == 50


def test_critical_tier_covers_the_gap_bypass_anchors():
    """critical 必须包含全部"无视间隔的锚点"，外加着火 / 血线告急 / 击杀。"""
    assert set(arbiter_mod.GAP_BYPASS) <= CRITICAL_IDS
    assert _ids_in(arbiter_mod.LEVEL_CRITICAL) == set(arbiter_mod.GAP_BYPASS) | {
        "on_fire",
        "hp_critical",
        "you_killed",
    }


def test_protected_arbiter_tables_are_still_intact():
    """US-002 只加表，不许动既有闸表：这些 id 少一个就是行为变更，必须挡下。"""
    assert {"battle_end", "you_died"} <= set(arbiter_mod.GAP_BYPASS)
    assert "hp_critical" in arbiter_mod.QUOTA_EVENT_IDS
    assert {"you_damaged", "you_assisted"} <= set(arbiter_mod.LATEST_WINS)
    assert {"you_killed", "hp_critical"} <= set(arbiter_mod.DEFERRABLE)
    assert {"battle_start", "you_died", "you_killed"} <= set(arbiter_mod.TYPE_COOLDOWN_S)
    assert {"reload_done", "hp_critical", "suppressed"} <= set(arbiter_mod.DERIVED_COOLDOWN_S)
