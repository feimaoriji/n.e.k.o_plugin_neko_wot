"""v2.21：机制开场话术从 9 类扩到 25 类（XI 专属 16 类，零协议变更）。

只动**静态话术表 + 顺序表**，协议一个字段都没加（``me.mech`` 仍是 mod v1.40 那串 key）。
四条自检闸在这里落成用例：

| 闸 | 判据 | 用例 |
|---|---|---|
| a 话术闭环 | 每个 ``MECH_OPENING_TIERS`` 的 value 都能在 ``data/phrases.json`` 找到 | ``test_every_opening_tier_has_a_phrase`` |
| b 不自造 key | 16 个新 key 逐字出现在 mod ``vehicles_mech.json`` 的 ``classes`` | ``test_every_new_key_exists_in_the_mod_library`` |
| c 未知 key 静默 | ``fuze_setter`` 等表外 key 一个字都不说 | ``test_keys_outside_the_table_stay_silent`` |
| d 每车一句 / 单局 6 句 | 多机制车只取顺序表第一个认识的；总句数 ≤ 6 | ``test_multi_mech_vehicle_says_only_one_line`` / ``test_mech_lines_still_cap_at_six`` |

另按产品口径扫文案：≤14 字、零数字、无绝对话、不说按键、过 ENEMY 禁词闸、一句一个 tier。
v2.28（改动 5）起**再加一道风格闸**：机制开场属"人格化话术"，``装填`` / ``reload``
这类机械黑话（``JARGON`` 组，**不判红**）全表必须为空 —— ``test_every_mechanism_opening_line_is_free_of_jargon``。

⚠️ 闸 b 要读**另一个仓**（mod 仓）。那份数据不在本机时（CI / 别人的机器）**跳过**，
不判红 —— 跨仓核对只在本机能做，本机跑必然真执行（不是 skip）。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

# v2.21 新增的 16 个 key。**权威来源是 mod 仓**：``vehicles_mech.json`` 的 ``classes``
# （v2.21 时 36 类）。⛔ 别按公告/车名的叫法自己造 —— 例如 ``turbo_energy`` 在 mod 侧
# 根本不存在，BZ-79 的可充能火箭助推叫 ``nitro_charge``。
NEW_MECH_KEYS: tuple[str, ...] = (
    "eaf",
    "mpcs",
    "jet_boost",
    "coax_rocket",
    "forced_load",
    "propellant",
    "burst_charge",
    "charge_shot",
    "nitro_charge",
    "overheat",
    "pillbox",
    "irst",
    "auto_siege",
    "shell_switch",
    "power_mode",
    "wheeled_dash",
)

# 故意**不加**的 key（话术越少越好）：这些车要是有它们，也只落通用开场句。
# 写成反例表，防止以后有人"顺手补全"。
EXCLUDED_MECH_KEYS: tuple[str, ...] = (
    "limited_repair",
    "accuracy_stacks",
    "target_designator",
    "stance_dance",
    "extra_reload",
    "reload_bonus",
    "concentration",
    "improved_ramming",
    "controllable_reload",
    "battle_fury",
    "fuze_setter",
)

# 跨仓路径：默认本机 mod 仓，允许用环境变量覆盖（CI 上一般不存在 → 跳过）。
MOD_MECH_JSON = Path(
    os.environ.get("NEKO_WOT_MOD_MECH_JSON") or r"X:\workspace\wot-copilot-data-mod\data\vehicles_mech.json"
)

# 文案口径：绝对话 / 承诺效果 / 按键 / 机械黑话，一个都不许出现。
ABSOLUTE_WORDS = ("必胜", "无敌", "稳了", "肯定", "一定", "绝对", "随便打", "碾压", "包赢")
PUNCTUATION = "，。！？、；：…—-～「」（）,.!?;:"


def _bare(line: str) -> str:
    """去掉标点后的字数口径（「≤14 个字」按字数算，不把逗号句号算进去）。"""
    return "".join(ch for ch in line if ch not in PUNCTUATION)


# ------------------------------------------------------------------ 造帧 / 造器
def _frame(seq: int, *, events=(), me: dict | None = None):
    base_me = {"vehicle_name": "BV-111", "health_ratio": 0.9, "alive": True, "reload_ratio": 0.5, "fires": 0}
    base_me.update(me or {})
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id="arena-v221",
        me=base_me,
        team={"enemy_alive": 15, "enemy_total": 15, "ally_alive": 15, "ally_total": 15, "enemy_total_known": True},
        arena={"period": 2, "time_left": 300, "map": "荒蛮之地"},
        mode_kind="standard",
        events=tuple(events),
    )


def _start(seq: int = 700) -> dict:
    return {"seq": seq, "id": "battle_start", "ts": 1000.0, "payload": {}}


def _mode(seq: int, *, activated=True, mech: str = "siege") -> dict:
    return {
        "seq": seq,
        "id": "mode_switched",
        "ts": 1000.0,
        "payload": {"state": 2 if activated else 0, "prev": 0 if activated else 2, "activated": activated, "mech": mech},
    }


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion221")
    return arbiter_mod.Arbiter(logger=logger, **kwargs), logger


def _opening_for(mech: list[str]) -> str | None:
    arb, _ = _arb(min_gap_s=0.0, mech_opening_enabled=True)
    return arb.observe(_frame(1, events=[_start()], me={"mech": mech}), 0.0)


# ============================================================ 闸 a：话术表闭环
def test_every_opening_tier_has_a_phrase():
    """每个 ``MECH_OPENING_TIERS`` 的 value 都必须在话术表里（内置表 + 外置 json 都要）。"""
    missing_builtin = [
        tier for tier in arbiter_mod.MECH_OPENING_TIERS.values() if tier not in phrases_mod.DEFAULT_PHRASES["battle_start"]
    ]
    assert missing_builtin == [], missing_builtin

    shipped = set(phrases_mod.PHRASE_BOOK.tiers("battle_start"))
    missing_file = [tier for tier in arbiter_mod.MECH_OPENING_TIERS.values() if tier not in shipped]
    assert missing_file == [], missing_file


def test_builtin_and_shipped_tables_agree_on_the_new_tiers():
    """内置默认表 ↔ ``data/phrases.json`` 逐字一致（改一处漏一处会在这里红）。"""
    for key in NEW_MECH_KEYS:
        tier = arbiter_mod.MECH_OPENING_TIERS[key]
        assert phrases_mod.PHRASE_BOOK.lines("battle_start", tier) == phrases_mod.DEFAULT_PHRASES["battle_start"][tier], tier


def test_tier_count_and_order_cover_exactly_the_same_keys():
    assert len(arbiter_mod.MECH_OPENING_TIERS) == 25, len(arbiter_mod.MECH_OPENING_TIERS)
    assert set(arbiter_mod.MECH_OPENING_ORDER) == set(arbiter_mod.MECH_OPENING_TIERS)
    assert len(arbiter_mod.MECH_OPENING_ORDER) == len(set(arbiter_mod.MECH_OPENING_ORDER))
    for key in NEW_MECH_KEYS:
        assert key in arbiter_mod.MECH_OPENING_TIERS, key
        assert key in arbiter_mod.MECH_OPENING_ORDER, key


def test_xi_specific_keys_come_first_in_the_order():
    order = arbiter_mod.MECH_OPENING_ORDER
    last_xi = max(order.index(key) for key in NEW_MECH_KEYS)
    first_generic = min(order.index(key) for key in ("twin_gun", "twin_gun_switch", "auto_cannon", "drum", "autoreload") if key in order)
    assert last_xi < first_generic, order


# ============================================================ 闸 b：不自造 key
def _mod_classes() -> dict:
    if not MOD_MECH_JSON.is_file():
        pytest.skip(f"mod 数据仓不在本机，跳过跨仓核对：{MOD_MECH_JSON}")
    data = json.loads(MOD_MECH_JSON.read_text(encoding="utf-8"))
    return data["classes"]


def test_every_new_key_exists_in_the_mod_library():
    """⛔ 防自造：16 个新 key 必须逐字出现在 mod 的 ``classes`` 里。"""
    classes = _mod_classes()

    invented = [key for key in NEW_MECH_KEYS if key not in classes]
    assert invented == [], f"这些 key 在 mod 侧不存在（不许自造）：{invented}"


def test_no_table_key_is_outside_the_mod_library():
    """整张表一起核：老 9 类 + 新 16 类，一个都不许是 mod 侧没有的。"""
    classes = _mod_classes()

    stray = sorted(key for key in arbiter_mod.MECH_OPENING_TIERS if key not in classes)
    assert stray == [], f"话术表里有 mod 不认识的 key：{stray}"


def test_excluded_keys_were_not_smuggled_in():
    """反例：那一串"故意不加"的 key，一个都不许进表。"""
    assert not (set(EXCLUDED_MECH_KEYS) & set(arbiter_mod.MECH_OPENING_TIERS))


def test_silent_xi_tanks_are_silent_by_design():
    """XI 28 台里，哑掉的车只能是因为它的机制全在"故意不加"那张表里。"""
    if not MOD_MECH_JSON.is_file():
        pytest.skip(f"mod 数据仓不在本机，跳过跨仓核对：{MOD_MECH_JSON}")
    vehicles = json.loads(MOD_MECH_JSON.read_text(encoding="utf-8"))["vehicles"]

    silent = {}
    for vehicle_id, entry in vehicles.items():
        if entry.get("tier") != 11:
            continue
        mechs = entry.get("mech") or []
        if not any(key in arbiter_mod.MECH_OPENING_TIERS for key in mechs):
            silent[vehicle_id] = mechs

    not_by_design = {vid: mechs for vid, mechs in silent.items() if not set(mechs) <= set(EXCLUDED_MECH_KEYS)}
    assert not_by_design == {}, f"这些 XI 哑得没道理（机制 key 既不在表里、也不在反例表）：{not_by_design}"


# ============================================================ 闸 c：未知 key 静默
@pytest.mark.parametrize("mech", EXCLUDED_MECH_KEYS)
def test_keys_outside_the_table_stay_silent(mech):
    """⛔ 反例：``fuze_setter`` 这类表外 key 一个字都不说，走通用开场句。"""
    arb, _ = _arb(min_gap_s=0.0, mech_opening_enabled=True)

    said = arb.observe(_frame(1, events=[_start()], me={"mech": [mech]}), 0.0)

    assert said is not None and "开打了" in said, (mech, said)
    for forbidden in ("外部供弹", "涡轮能量", "三态碉堡", "双管车", "弹鼓车"):
        assert forbidden not in said, (mech, forbidden, said)


def test_unknown_key_cannot_produce_a_tier():
    """接线闸：``_mech_opening_tier`` 对表外 key 必须返回 ``None``（不猜）。"""
    for mech in ("fuze_setter", "not_a_real_mech", "STUN_PLACEHOLDER"):
        frame = _frame(1, events=[_start()], me={"mech": [mech]})
        assert arbiter_mod._mech_opening_tier(frame) is None, mech


# ============================================================ 闸 d：每车一句 / 单局 6 句
@pytest.mark.parametrize(
    ("mechs", "expected_key"),
    [
        (("wheeled", "wheeled_dash"), "wheeled_dash"),
        (("hydro", "pillbox"), "pillbox"),
        (("auto_siege", "eaf", "hydro"), "eaf"),
        (("autoreload", "forced_load"), "forced_load"),
        (("drum", "fuze_setter"), "drum"),
        (("twin_gun", "burst_charge"), "burst_charge"),
        (("susp_auto", "irst"), "irst"),
        (("coax_rocket", "twin_gun"), "coax_rocket"),
    ],
)
def test_multi_mech_vehicle_says_only_one_line(mechs, expected_key):
    """多机制车只出一句，且必须是顺序表里**第一个**认识的 key（不拼接）。"""
    said = _opening_for(list(mechs))

    expected = phrases_mod.DEFAULT_PHRASES["battle_start"][arbiter_mod.MECH_OPENING_TIERS[expected_key]][0]
    assert said == expected, (mechs, said, expected)


def test_multi_mech_line_is_not_a_concatenation():
    """⛔ 反例：三个机制同时命中，也只有一个 tier 的那一句话。"""
    said = _opening_for(["drum", "twin_gun", "rocket"])

    assert said is not None
    assert said.count("。") == 1, said
    assert said == "双管车，记得能齐射。", said


def test_mech_lines_still_cap_at_six():
    """闸 d：机制话术（开场 + 切换共用）单局 6 句，第 7 句退回通用句。"""
    arb, _ = _arb(min_gap_s=0.0, mech_opening_enabled=True, mech_switch_enabled=True, type_cooldown_s={"mode_switched": 0.0})
    assert arb.observe(_frame(1, events=[_start()], me={"mech": ["eaf"]}), 0.0) == "外部供弹，一发一发来。"

    spoken = []
    for index in range(6):
        text = arb.observe(_frame(2 + index, events=[_mode(900 + index)]), 1.0 + index)
        if text:
            spoken.append(text)

    assert spoken[:5] == ["攻城模式展开。"] * 5, spoken
    assert spoken[5] == "战斗模式开了。", spoken
    assert arb._mech_lines_used == arbiter_mod.MECH_MAX_LINES_PER_BATTLE == 6


# ============================================================ 文案口径
def _new_tier_lines():
    for key in NEW_MECH_KEYS:
        tier = arbiter_mod.MECH_OPENING_TIERS[key]
        for line in phrases_mod.DEFAULT_PHRASES["battle_start"][tier]:
            yield key, tier, line


def test_each_new_tier_is_exactly_one_short_line():
    for key, tier, line in _new_tier_lines():
        assert isinstance(line, str) and line, (key, tier)
        assert len(_bare(line)) <= 14, (key, tier, len(_bare(line)), line)


def test_new_lines_carry_no_numbers_and_no_absolute_promises():
    for key, tier, line in _new_tier_lines():
        assert re.search(r"[0-9０-９%]", line) is None, (key, tier, line)
        for word in ABSOLUTE_WORDS:
            assert word not in line, (key, tier, word, line)
        for word in ("建议", "应该", "下次你", "按键", "键位"):
            assert word not in line, (key, tier, word, line)


def test_new_lines_pass_the_enemy_gate():
    """闸 e：ENEMY 禁词闸（敌方情报）—— 合规红线，一个字都不许过。

    ⚠️ v2.28 起「装填」/「reload」**不在这道闸里**（它们属 ``JARGON`` 机械黑话，
    不判红）；它们由下面 ``test_every_mechanism_opening_line_is_free_of_jargon``
    单独按**风格**扫 —— 两条闸各管一件事，别混。
    """
    for key, tier, line in _new_tier_lines():
        assert arbiter_mod.preach_is_forbidden(line) is False, (key, tier, line)
        assert "齐射" not in line, (key, tier, line)


def _all_mech_opening_lines():
    """``MECH_OPENING_TIERS`` **全表**（25 类）的每一句台词。"""
    for key, tier in arbiter_mod.MECH_OPENING_TIERS.items():
        for line in phrases_mod.DEFAULT_PHRASES["battle_start"][tier]:
            yield key, tier, line


def test_every_mechanism_opening_line_is_free_of_jargon():
    """闸 f（v2.28 改动 5）：人格化话术**不许用机械黑话**。

    机制开场是"跟玩家闲聊"的一句（"弹鼓车，一梭子很猛。"），不是战斗实时回执 ——
    说"装填中断，有补偿"是陈述事实，说"强制装填"就变成念说明书了。
    判据走 ``preach_jargon_hits``（JARGON 组，**不判红**），这里要求全表为空。
    """
    assert arbiter_mod.MECH_OPENING_TIERS, "机制开场表空了"
    for key, tier, line in _all_mech_opening_lines():
        assert arbiter_mod.preach_jargon_hits(line) == frozenset(), (key, tier, line)


def test_each_new_tier_speaks_its_own_line():
    """16 个 key 各说各的（文案不许复制粘贴到别的 tier）。"""
    seen = {}
    for key, tier, line in _new_tier_lines():
        assert line not in seen, (key, tier, line, seen.get(line))
        seen[line] = key


def test_opening_switched_off_still_goes_generic_for_the_new_tiers():
    """开关关掉时，25 类一起闭嘴（新 key 不许绕过 ``mech_opening_enabled``）。"""
    for key in NEW_MECH_KEYS:
        arb, _ = _arb(min_gap_s=0.0, mech_opening_enabled=False)
        said = arb.observe(_frame(1, events=[_start()], me={"mech": [key]}), 0.0)
        assert said is not None and "开打了" in said, (key, said)
