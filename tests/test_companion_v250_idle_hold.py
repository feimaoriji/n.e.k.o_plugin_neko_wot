"""v2.50：``idle_company`` 的**开局冷静期** ``idle_deep_hold_s`` + 说话人锚。

现场（2026-11-21 19:45:40 实机）：开局 60 秒刚出发，二阶静默那句「我在呢，慢慢来。」
就被花掉了 —— 蹲坑时最该用的冷场破冰，在赶路时说了。改成开局 ``idle_deep_hold_s``
秒内**禁止** ``idle_company``（默认 180），并且**只**掐这一句：``idle_fill`` 补位、
``team_numbers`` 等别的 info 档播报一概不受影响，``_deep_used`` 仍是"一局最多一次"。

本文件锁五条：

1. hold=180：开局 60 / 130 / 179.9 秒都不说；满 180 秒且其余闸满足 → 说，
   之后整局不再说第二次（``_deep_used`` 语义不变）；
2. hold=0（构造默认）：行为与改动前逐帧一致（回归，不许变松也不许变严）；
3. 配置层：默认 180 / 裁剪 0~600 / 脏值回落 180；
4. 台词锚：含 ``{MASTER_NAME}``、含「我在呢」、不含任何写死的角色自称；
5. 接线：``startup()`` 把 hold 传给仲裁器，启动日志里看得见。
"""

from __future__ import annotations

import asyncio

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
plugin_mod = _pkg
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

ARENA = "arena-v250-hold"


# ------------------------------------------------------------------ 造帧 / 造器
def _frame(
    seq,
    *,
    events=(),
    reload_ratio=0.5,
    mode="battle",
    mode_kind="standard",
    arena_id=ARENA,
):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena_id,
        me={
            "vehicle_name": "WZ-219",
            "health_ratio": 0.9,
            "alive": True,
            "reload_ratio": reload_ratio,
            "fires": 0,
        },
        team={"enemy_alive": 15, "enemy_total": 15, "ally_alive": 15, "enemy_total_known": True},
        arena={"period": 2, "time_left": 300},
        mode_kind=mode_kind,
        events=tuple(events),
    )


def _kill_event(seq=801):
    return {"seq": seq, "id": "you_killed", "ts": 1000.0, "payload": {}}


def _arb(**kwargs):
    logger = sdk_stub.RecordingLogger("neko_wot.tests.companion250_hold")
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=logger, **kwargs), logger


def _lines(logger):
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _idle_speaks(logger):
    return [line for line in _lines(logger) if line.startswith("speak idle_company")]


def _first_battle_line(arb, now=0.0):
    """先垫一句本局的话（``idle_company`` 要求"本局已经说过话"）。"""
    assert arb.observe(_frame(1, events=[_kill_event(801)]), now) is not None
    return now


# ============================================================ 1) hold=180
def test_hold_180_blocks_idle_company_until_three_minutes_in():
    arb, log = _arb(idle_deep_s=60.0, idle_deep_hold_s=180.0)
    _first_battle_line(arb)
    assert arb._battle_t0 == 0.0

    # 现场那一帧：开局 60 秒，其余闸全满足，只有冷静期拦着。
    assert arb.observe(_frame(2), 60.0) is None
    assert arb.observe(_frame(3), 130.0) is None
    # 边界锁死：``>=`` 不是 ``>`` —— 179.9 还不行。
    assert arb.observe(_frame(4), 179.9) is None
    assert _idle_speaks(log) == [], log.records

    text = arb.observe(_frame(5), 180.0)
    assert text == "{MASTER_NAME}，{LANLAN_NAME}在呢，慢慢来。", text
    assert len(_idle_speaks(log)) == 1, log.records

    # 一局仍只一次（``_deep_used`` 语义没动）。
    assert arb.observe(_frame(6), 400.0) is None
    assert len(_idle_speaks(log)) == 1, log.records


def test_hold_only_silences_idle_company_other_info_still_speaks():
    """冷静期**只**影响 ``idle_company``：装填完成的 info 播报照说。"""
    arb, log = _arb(idle_deep_s=60.0, idle_deep_hold_s=180.0)
    _first_battle_line(arb)

    text = arb.observe(_frame(2, reload_ratio=1.0), 60.0)

    assert text == "炮弹上膛了，{MASTER_NAME}。", text
    assert _idle_speaks(log) == [], log.records


def test_hold_is_reshaped_by_a_new_battle():
    """换局 = 冷静期重新计时（``_clear_derived`` 把 ``_battle_t0`` 置回 None）。"""
    arb, log = _arb(idle_deep_s=60.0, idle_deep_hold_s=180.0)
    _first_battle_line(arb)
    assert arb.observe(_frame(2), 180.0) is not None

    # 新一局从 1000 秒开始：上一局的起点不许带过来。
    assert arb.observe(_frame(9, events=[_kill_event(802)], arena_id="arena-v250-next"), 1000.0) is not None
    assert arb._battle_t0 == 1000.0
    assert arb.observe(_frame(10, arena_id="arena-v250-next"), 1060.0) is None
    assert arb.observe(_frame(11, arena_id="arena-v250-next"), 1180.0) is not None


# ============================================================ 2) hold=0 回归
def test_constructor_default_hold_zero_keeps_the_old_behaviour():
    arb, log = _arb(idle_deep_s=60.0, idle_fill_s=0.0)
    assert arb.idle_deep_hold_s == 0.0  # 构造层默认关，生产默认值由配置层给

    _first_battle_line(arb)
    assert arb.observe(_frame(2), 30.0) is None
    text = arb.observe(_frame(3), 61.0)

    assert text == "{MASTER_NAME}，{LANLAN_NAME}在呢，慢慢来。", text
    assert len(_idle_speaks(log)) == 1, log.records

    for index in range(5):  # 一局最多一次（与 v2.18 的既有口径逐字一致）
        assert arb.observe(_frame(4 + index), 120.0 + index * 60) is None


def test_explicit_hold_zero_behaves_like_the_default():
    arb, _ = _arb(idle_deep_s=60.0, idle_deep_hold_s=0.0, idle_fill_s=0.0)
    _first_battle_line(arb)

    assert arb.observe(_frame(2), 61.0) == "{MASTER_NAME}，{LANLAN_NAME}在呢，慢慢来。"


# ============================================================ 3) 配置层
def test_settings_default_bounds_and_clamping():
    assert settings_mod.DEFAULTS["idle_deep_hold_s"] == 180.0
    assert settings_mod.IDLE_DEEP_HOLD_BOUNDS == (0.0, 600.0)
    assert settings_mod.parse_settings({}).idle_deep_hold_s == 180.0

    # 越界裁剪（不是报错，也不是回默认值）
    assert settings_mod.parse_settings({"idle_deep_hold_s": 9999}).idle_deep_hold_s == 600.0
    assert settings_mod.parse_settings({"idle_deep_hold_s": -5}).idle_deep_hold_s == 0.0
    # 脏值回落默认 180
    for dirty in (None, "", "maybe", [], {}, float("nan"), float("inf")):
        assert settings_mod.parse_settings({"idle_deep_hold_s": dirty}).idle_deep_hold_s == 180.0, dirty
    # 字符串数字照收（和 idle_deep_s 同一把尺子）
    assert settings_mod.parse_settings({"idle_deep_hold_s": "12.5"}).idle_deep_hold_s == 12.5


# ============================================================ 4) 台词锚
def test_idle_company_line_anchors_the_speaker_without_a_hardcoded_self_name():
    line = phrases_mod.DEFAULT_PHRASES["idle_company"]["default"][0]

    assert "{MASTER_NAME}" in line
    # v2.68（§29.62-C7）：先喊他、再用第三人称报角色名；角色名必须走宿主占位符，
    # 插件侧不许硬编码"本插件/玩家"这类自称。
    assert "{LANLAN_NAME}" in line
    assert "在呢" in line
    assert "本喵" not in line
    assert "\u59d0\u59d0" not in line
    # ⚠️ 24 字上限按**宿主展开后**的实播长度算：模板原文 34 字符，
    # `{MASTER_NAME}`→"指挥官" + `{LANLAN_NAME}`→"兰兰" 后约 13 字。
    expanded = line.replace("{MASTER_NAME}", "指挥官").replace("{LANLAN_NAME}", "兰兰")
    assert len(expanded) <= plugin_mod.REPLY_MAX_CHARS, (expanded, len(expanded))
    # 插件侧认不出这两个键 → 原样保留（宿主注入层展开，见 phrases 模块 docstring）
    assert phrases_mod.render_line(line, {}) == line
    assert phrases_mod.render_line(line, {"kills": 2}) == line
    # 发出去的（外置表）也必须是这一句
    assert phrases_mod.PHRASE_BOOK.text("idle_company") == line


# ============================================================ 5) 接线
def test_plugin_wires_the_hold_into_the_arbiter_and_startup_log(make_plugin):
    plugin, host = make_plugin({"dry_run": True})
    asyncio.run(plugin.startup())

    assert plugin._arbiter.idle_deep_hold_s == 180.0
    assert any("hold=180.0s" in record for record in host.logger.records), host.logger.records
