"""v2.28：修「播报过时（队列积压）」+ 弹鼓分型话术改事实型。

宿主日志逐条验证过的事实（**别再重新调研**）：

* 宿主把每句 ``push_message(ai_behavior="respond")`` 当一次完整 LLM turn，实测
  submit → tts_done ≈ **7~10 秒**；插件 ``min_gap_s`` 默认才 2 秒 → 队列越积越长。
  2026-11-08 14:19 那局：14:19:07 提交「还有四百十血」，14:19:29 才念出来，
  而 14:19:11 已经念过「我被击毁了」。
* 宿主 ``ProactiveDeliveryManager`` 默认回收时效 90 秒 → 20 秒前的旧句子照样会被念。
* 宿主**已经支持** ``metadata.expires_in_s``：``plugin/server/messaging/proactive_bridge.py``
  转发 → ``app/main_server/character_runtime.py::_resolve_callback_expiry`` 换算截止时间
  → ``ProactiveDeliveryManager._drop_stale`` 过期即丢。所以本单**不改宿主一行代码**。

本文件守三件事（每条都有用例）：

1. **每句都带时效**：``critical`` 14 / ``warning`` 8 / ``info`` 6 / ``battle_end`` 60 /
   ``battle_start`` 20 秒，五个 ``speech_ttl_*`` 可覆盖；``<= 0`` / NaN / Inf / 非数字
   回落默认（0 在宿主那边等于"永不过期"，正是要修的毛病）。
2. **死后静默窗**：``you_died`` 说出口后 ``death_quiet_s`` 秒内除结算（``battle_end``）
   外不再提交任何一句，日志 ``drop <id> reason=death_quiet(剩x.xs)``。
3. **弹鼓分型话术（事实型）**：读 mod v1.49 的 ``me.gun.drum`` / ``boost_ready``
   （缺失一律 ``None``，⛔ 不猜），四个旧档位改写成事实陈述，新增三档
   ``interrupt_boost`` / ``interrupt_revert`` / ``interrupt_unknown``
   （边沿 = 上一帧 ``reloading`` + 鼓没满 + 这一帧少一发），与旧四档共用同一条冷却。
"""

from __future__ import annotations

import asyncio
import re

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
plugin_mod = _pkg
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

TEXT_LAST = "最后一发。"
TEXT_EMPTY = "弹鼓空了。"
TEXT_FULL = "装满了。"
TEXT_SWAP = "换弹种，重新装。"
TEXT_BOOST = "装填中断，有补偿。"
TEXT_REVERT = "装填中断，这发白装，少一发。"
TEXT_UNKNOWN = "装填中断了。"

ARENA = "arena-v228"
_MISSING = object()


# ------------------------------------------------ v2.29：总闸默认关后的显式覆盖
@pytest.fixture(autouse=True)
def _interrupts_explicitly_on(request, monkeypatch):
    """v2.29 起 ``RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED`` 默认 **False**。

    本文件的三档用例必须有**显式覆盖**才能跑（不再依赖"默认恰好是开的"）：
    除声明 ``real_default_flag`` 的用例外，一律在本用例内 ``monkeypatch.setattr(..., True)``，
    保证三档逻辑继续被完整覆盖；默认值本身由默认关用例单独守。
    """
    if "real_default_flag" in request.fixturenames:
        return
    monkeypatch.setattr(arbiter_mod, "RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED", True)


@pytest.fixture
def real_default_flag():
    """占位 fixture：声明它的用例读**真实默认值**（不吃上面的 autouse 覆盖）。"""
    return None


# ------------------------------------------------------------------ 造帧
def _gun(
    clip_now=3,
    clip_size=3,
    *,
    autoreloader=True,
    reloading=False,
    shell="AP",
    clip_eta=5.0,
    drum=_MISSING,
    boost_ready=_MISSING,
):
    """一条 ``me.gun``（默认 3 发鼓的自动装填机）；``drum`` / ``boost_ready`` 缺省 = 键不存在。"""
    gun = {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "next_eta": 1.5,
        "next_total": 4.0,
        "clip_eta": clip_eta,
        "clip_total": 14.0,
        "reloading": reloading,
    }
    if drum is not _MISSING:
        gun["drum"] = drum
    if boost_ready is not _MISSING:
        gun["boost_ready"] = boost_ready
    return gun


def _boost(fraction: float = 0.35) -> dict:
    """一段典型的 boost 描述（字段名照 mod v1.49：``fraction`` / ``start`` / ``residue``）。"""
    return {"fraction": fraction, "start": 0.0, "residue": 0.4}


def _frame(seq, *, gun=_MISSING, events=(), alive=True, mode="battle", arena_id=ARENA, me_extra=None):
    me = {"vehicle_name": "Progetto 65", "alive": alive}
    if gun is not _MISSING:
        me["gun"] = gun
    if me_extra:
        me.update(me_extra)
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena_id,
        me=me,
        team={},
        arena={"period": 3},
        mode_kind="standard",
        events=tuple(events),
    )


def _run(arbiter, steps) -> list[str | None]:
    """按 ``(gun, now)`` 依次喂帧（``gun=_MISSING`` = 没有 ``me.gun``）。"""
    said: list[str | None] = []
    for index, (gun, now) in enumerate(steps):
        said.append(arbiter.observe(_frame(index + 1, gun=gun), now))
    return said


def _arb(**kwargs):
    logger = sdk_stub.RecordingLogger("neko_wot.tests.companion228")
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=logger, **kwargs), logger


def _lines(logger) -> list[str]:
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _event(seq: int, event_id: str, payload: dict | None = None) -> dict:
    return {"seq": seq, "id": event_id, "ts": 1000.0, "payload": payload or {}}


# ============================================================ ① 每句带时效
@pytest.mark.parametrize(
    ("level", "event_id", "expected"),
    [
        ("critical", "you_died", 14.0),
        ("warning", "you_damaged", 8.0),
        ("info", "reload_done", 6.0),
        ("critical", "battle_end", 60.0),
        ("info", "battle_start", 20.0),
    ],
)
def test_every_speech_carries_a_positive_expires_in_s(level, event_id, expected):
    """五档各给对的值：都是正 float，且**不是**宿主的 90 秒兜底。"""
    assert plugin_mod.speech_ttl_for(settings_mod.parse_settings({}), level, event_id) == expected


@pytest.mark.parametrize(
    ("level", "event_id", "expected"),
    [
        ("critical", "you_died", 14.0),
        ("warning", "you_damaged", 8.0),
        ("info", "reload_done", 6.0),
        ("critical", "battle_end", 60.0),
        ("info", "battle_start", 20.0),
    ],
)
def test_metadata_expires_in_s_end_to_end(make_plugin, level, event_id, expected):
    """真走一次 ``_speak`` → ``push_message``：metadata 里必须带这个键、这个值。"""
    section = _section(dry_run=False)
    plugin, host = make_plugin(section)
    plugin._settings = settings_mod.parse_settings(section)
    plugin._speak(plugin._settings, "测试台词", level=level, event_id=event_id)

    assert len(host.pushed) == 1
    ttl = host.pushed[0]["metadata"]["expires_in_s"]
    assert isinstance(ttl, float) and ttl > 0.0
    assert ttl == expected


def test_manual_calls_without_event_id_fall_back_to_the_level(make_plugin):
    """手工调用（没有 event_id）不是"没时效"：按档位给（未登记档位按 warning）。"""
    assert plugin_mod.speech_ttl_for(settings_mod.parse_settings({}), "warning", None) == 8.0
    assert plugin_mod.speech_ttl_for(settings_mod.parse_settings({}), "no-such-level", None) == 8.0


def test_both_channels_carry_the_ttl(make_plugin):
    """气泡 / llm 两条出口同样带 —— 少一条分支就少一个"为什么这句不按时过期"的坑。"""
    bubble = _speak_once(make_plugin, output_mode="bubble")
    assert bubble["ai_behavior"] == "blind"
    assert bubble["metadata"]["expires_in_s"] == 6.0

    llm = _speak_once(make_plugin, output_mode="llm")
    assert llm["ai_behavior"] == "respond"
    assert llm["metadata"]["expires_in_s"] == 6.0


def test_settings_override_each_ttl(make_plugin):
    """五个键都能覆盖，且覆盖后 metadata 立刻跟着变（不是抄了一份常量）。"""
    overrides = {
        "speech_ttl_critical": 3.5,
        "speech_ttl_warning": 4.5,
        "speech_ttl_info": 1.5,
        "speech_ttl_battle_end": 11.0,
        "speech_ttl_battle_start": 2.5,
    }
    cases = [
        ("critical", "you_died", 3.5),
        ("warning", "you_damaged", 4.5),
        ("info", "reload_done", 1.5),
        ("critical", "battle_end", 11.0),
        ("info", "battle_start", 2.5),
    ]
    section = _section(dry_run=False, **overrides)
    plugin, host = make_plugin(section)
    plugin._settings = settings_mod.parse_settings(section)
    for level, event_id, expected in cases:
        plugin._speak(plugin._settings, "测试台词", level=level, event_id=event_id)
        assert host.pushed[-1]["metadata"]["expires_in_s"] == expected, (level, event_id)


TTL_KEYS = (
    ("speech_ttl_critical", settings_mod.DEFAULT_SPEECH_TTL_CRITICAL, 14.0),
    ("speech_ttl_warning", settings_mod.DEFAULT_SPEECH_TTL_WARNING, 8.0),
    ("speech_ttl_info", settings_mod.DEFAULT_SPEECH_TTL_INFO, 6.0),
    ("speech_ttl_battle_end", settings_mod.DEFAULT_SPEECH_TTL_BATTLE_END, 60.0),
    ("speech_ttl_battle_start", settings_mod.DEFAULT_SPEECH_TTL_BATTLE_START, 20.0),
)


def test_v228_settings_defaults_are_the_documented_numbers():
    parsed = settings_mod.parse_settings({})
    for key, default, documented in TTL_KEYS:
        assert settings_mod.DEFAULTS[key] == documented
        assert default == documented
        assert getattr(parsed, key) == documented
    assert settings_mod.DEFAULTS["death_quiet_s"] == 6.0
    assert parsed.death_quiet_s == 6.0


@pytest.mark.parametrize(("key", "default", "_documented"), TTL_KEYS)
@pytest.mark.parametrize(
    "dirty",
    [0, 0.0, -1, -0.5, float("nan"), float("inf"), float("-inf"), "abc", "", None, [], {}, True],
)
def test_illegal_ttl_falls_back_to_the_default(key, default, _documented, dirty):
    """``<= 0`` / NaN / Inf / 非数字 → 默认值。⛔ 不许把 0 当成"很短的时效"。

    0 在宿主侧的含义是"永不过期"，那正是本版要修的毛病 —— 所以手滑写 0 必须回落。
    """
    assert getattr(settings_mod.parse_settings({key: dirty}), key) == default, dirty


@pytest.mark.parametrize(("raw", "expected"), [("12", 12.0), (2, 2.0), (0.5, 0.5), (1e-3, 1e-3)])
def test_positive_ttl_values_are_kept_verbatim(raw, expected):
    """正的有限值原样收下（**不做上下界裁剪**：想放宽的人自己承担"说过时话"）。"""
    assert settings_mod.parse_settings({"speech_ttl_warning": raw}).speech_ttl_warning == expected


def test_death_quiet_is_a_duration_with_bounds():
    """``death_quiet_s`` 是时长（0 = 关）：脏值回落 6.0，越界裁剪到 0~60。"""
    assert settings_mod.parse_settings({"death_quiet_s": -5}).death_quiet_s == 0.0
    assert settings_mod.parse_settings({"death_quiet_s": 0}).death_quiet_s == 0.0
    assert settings_mod.parse_settings({"death_quiet_s": 999}).death_quiet_s == 60.0
    assert settings_mod.parse_settings({"death_quiet_s": 2.5}).death_quiet_s == 2.5
    for dirty in (float("nan"), float("inf"), "abc", "", None, [], {}):
        assert settings_mod.parse_settings({"death_quiet_s": dirty}).death_quiet_s == 6.0, dirty


def test_plugin_wires_the_ttls_and_the_death_window_into_the_arbiter(make_plugin):
    """接线闸：配置 → ``Settings`` → ``Arbiter`` + 启动日志能一眼看见。"""
    plugin, host = make_plugin(
        {"dry_run": True, "speech_ttl_warning": 5.0, "death_quiet_s": 2.5}
    )
    asyncio.run(plugin.startup())

    assert plugin._arbiter.death_quiet_s == 2.5
    startup = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert startup, host.logger.records
    assert "ttl=14.0/5.0/6.0 end=60.0 start=20.0" in startup[0], startup[0]
    assert "death_quiet=2.5s" in startup[0], startup[0]


# ============================================================ ② 死后静默窗
def test_nothing_but_battle_end_is_submitted_inside_the_death_window():
    """阵亡后 6 秒内：受击句被丢（真实闸门名 + 剩余秒），6.5 秒后恢复正常。"""
    arb, log = _arb(death_quiet_s=6.0)
    died = arb.observe(
        _frame(1, events=[_event(1, "you_died", {"deaths": 1})], alive=False, mode="dead"), 0.0
    )
    assert died is not None and "被击毁" in died, "前提：阵亡这句必须说得出来"

    inside = arb.observe(_frame(2, events=[_event(2, "you_hit", {})], me_extra={"gun": _gun(3)}), 3.0)
    assert inside is None, f"静默窗内不该再提交任何一句：{inside!r}"
    drops = [line for line in _lines(log) if line.startswith("drop you_hit")]
    assert drops, _lines(log)
    assert "reason=death_quiet(剩3.0s)" in drops[0], drops[0]

    after = arb.observe(_frame(3, events=[_event(3, "you_hit", {})], me_extra={"gun": _gun(3)}), 6.5)
    assert after == "挨了一下。", f"6.5 秒后必须恢复正常：{after!r}"


def test_battle_end_is_never_blocked_by_the_death_window():
    """结算是这一局的落点：哪怕阵亡后 1 秒就结束，也必须说出来。"""
    arb, _log = _arb(death_quiet_s=6.0)
    assert arb.observe(_frame(1, events=[_event(1, "you_died", {"deaths": 1})], alive=False, mode="dead"), 0.0)
    text = arb.observe(
        _frame(2, events=[_event(2, "battle_end", {"result": "lose"})], alive=False, mode="result"), 1.0
    )
    assert text is not None and "这一局结束了" in text, text


def test_a_second_death_inside_the_window_is_also_quiet():
    """窗口的语义就是"这一段不再说话"：第二次阵亡（deaths 涨了）同样在窗内被丢。

    这是**有意的取舍**（任务书 v2.28）：阵亡那句本身够玩家缓几秒，窗内再喊一次只会
    在出口时变成"两条阵亡叠在一起"。
    """
    arb, log = _arb(death_quiet_s=6.0)
    assert arb.observe(_frame(1, events=[_event(1, "you_died", {"deaths": 1})], alive=False, mode="dead"), 0.0)
    second = arb.observe(_frame(2, events=[_event(2, "you_died", {"deaths": 2})], alive=False, mode="dead"), 3.0)

    assert second is None
    drops = [line for line in _lines(log) if line.startswith("drop you_died")]
    assert any("reason=death_quiet" in line for line in drops), drops


def test_zero_disables_the_window():
    """``death_quiet_s=0`` = 关（回到 v2.27）：3 秒后的受击照说。"""
    arb, _log = _arb(death_quiet_s=0.0)
    assert arb.observe(_frame(1, events=[_event(1, "you_died", {"deaths": 1})], alive=False, mode="dead"), 0.0)
    assert arb.observe(_frame(2, events=[_event(2, "you_hit", {})], me_extra={"gun": _gun(3)}), 3.0) is not None
    assert arb._death_quiet_until is None


def test_constructor_default_is_off_so_existing_callers_are_untouched():
    """仲裁器这一层不替配置层做决定：不传就是 0（生产默认 6 秒在 ``settings`` 里）。"""
    assert arbiter_mod.Arbiter(min_gap_s=0.0).death_quiet_s == 0.0


def test_the_window_is_cleared_when_a_new_battle_starts():
    """换局 = 新的一局：上一局的阵亡不该把新一局的开场白挡掉。"""
    arb, _log = _arb(death_quiet_s=6.0)
    assert arb.observe(_frame(1, events=[_event(1, "you_died", {"deaths": 1})], alive=False, mode="dead"), 0.0)
    assert arb._death_quiet_until is not None

    opening = arb.observe(
        _frame(2, events=[_event(2, "battle_start", {})], arena_id="arena-next"), 1.0
    )
    assert opening is not None and "开打了" in opening, opening


def test_the_window_expires_and_is_not_left_dangling():
    """窗过了要自己清掉（否则每帧都多判一次、日志里也说不清还在不在窗内）。"""
    arb, _log = _arb(death_quiet_s=6.0)
    assert arb.observe(_frame(1, events=[_event(1, "you_died", {"deaths": 1})], alive=False, mode="dead"), 0.0)
    assert arb._death_quiet_reason(3.0) == "death_quiet(剩3.0s)"
    assert arb._death_quiet_reason(6.5) is None
    assert arb._death_quiet_until is None


# ============================================================ ③ 弹鼓分型（读 drum）
def test_gun_state_reads_the_mod_v149_drum_fields():
    state = arbiter_mod.gun_state_from(
        {
            "clip_now": 1,
            "clip_size": 3,
            "drum": {"shape": "rising", "revert": 1.0, "boost": _boost()},
            "boost_ready": True,
        }
    )
    assert state.drum_shape == "rising"
    assert state.drum_revert == 1.0
    assert state.drum_boost == _boost()
    assert state.boost_ready is True


def test_missing_drum_keys_are_none_and_never_defaulted():
    """老 mod 没有 ``drum`` / ``boost_ready``：四个字段全 ``None``。

    ⛔ 不许拿 ``flat`` / ``0.0`` / ``False`` 顶替 —— 那等于替 mod 编"没有补偿"。
    """
    state = arbiter_mod.gun_state_from({"clip_now": 1, "clip_size": 3})
    assert (state.drum_shape, state.drum_revert, state.drum_boost, state.boost_ready) == (
        None,
        None,
        None,
        None,
    )


@pytest.mark.parametrize(
    ("drum", "boost_ready"),
    [
        (None, None),
        ("rising", None),  # drum 不是 dict
        ({"shape": "weird", "revert": "1.0", "boost": []}, 1),  # 全是脏值
        ({"shape": 3, "revert": True, "boost": "x"}, "true"),
    ],
)
def test_dirty_drum_payloads_read_as_none(drum, boost_ready):
    state = arbiter_mod.gun_state_from({"clip_now": 1, "clip_size": 3, "drum": drum, "boost_ready": boost_ready})
    assert state.drum_shape is None
    assert state.drum_revert is None
    assert state.drum_boost is None
    assert state.boost_ready is None


def test_drum_shape_keeps_the_explicit_unknown_and_normalises_case():
    """``unknown`` 是 mod 明确说"认不出"，按原值保留；大小写脏值归一到小写。"""
    assert arbiter_mod.gun_state_from({"drum": {"shape": "unknown"}}).drum_shape == "unknown"
    assert arbiter_mod.gun_state_from({"drum": {"shape": " FALLING "}}).drum_shape == "falling"


# ---------------------------------------------- 三型各出正确档位
@pytest.mark.parametrize(
    ("drum", "boost_ready", "expected"),
    [
        # 有补偿 → interrupt_boost（drum.boost 非 null）
        ({"shape": "rising", "revert": 0.0, "boost": _boost()}, None, TEXT_BOOST),
        # revert == 1.0 且 boost 为 null → interrupt_revert
        ({"shape": "flat", "revert": 1.0, "boost": None}, None, TEXT_REVERT),
        # drum 缺失 → interrupt_unknown（⛔ 不猜"没有补偿"）
        (_MISSING, None, TEXT_UNKNOWN),
        # 两轴都是 null → interrupt_unknown
        ({"shape": "unknown", "revert": None, "boost": None}, None, TEXT_UNKNOWN),
        # boost_ready 单独为 True 也算"有补偿"
        (_MISSING, True, TEXT_BOOST),
        # 两轴同时存在 → **boost 优先**（有补偿是更完整的那个事实）
        ({"shape": "falling", "revert": 1.0, "boost": _boost()}, True, TEXT_BOOST),
        # revert 只有"恰好 1.0"才算：0.5 这种中间值没有语义 → unknown
        ({"shape": "flat", "revert": 0.5, "boost": None}, None, TEXT_UNKNOWN),
    ],
)
def test_the_three_interrupt_tiers_are_chosen_by_drum_facts(drum, boost_ready, expected):
    """同一段"补弹中又开炮"的边沿，按 drum 事实分三型（boost 优先于 revert）。"""
    arb, _log = _arb()
    said = _run(
        arb,
        [
            # 基线：鼓里 2/3，上一帧还在装 → 下一帧 1/3 就是"补弹中又开炮"
            (_gun(2, reloading=True, drum=drum, boost_ready=boost_ready), 0.0),
            (_gun(1, reloading=False, drum=drum, boost_ready=boost_ready), 5.0),
        ],
    )
    assert said == [None, expected], (drum, boost_ready, said)


def test_interrupt_beats_last_round_on_the_same_edge():
    """2→1 同时满足 last_round，但"补弹被打断"才是这一帧新发生的事（T1 下一秒还在）。"""
    arb, _log = _arb()
    said = _run(
        arb,
        [
            (_gun(2, reloading=True, drum={"revert": 1.0}, boost_ready=None), 0.0),
            (_gun(1, reloading=False, drum={"revert": 1.0}, boost_ready=None), 5.0),
        ],
    )
    assert said == [None, TEXT_REVERT], said


def test_empty_drum_still_wins_because_its_latch_is_unchanged():
    """T2 的状态锁存语义一个字没动：1→0 且 autoreloader 在装 → 先说"鼓空了"。"""
    arb, _log = _arb()
    said = _run(
        arb,
        [
            (_gun(1, reloading=True, drum={"revert": 1.0}), 0.0),
            (_gun(0, reloading=True, drum={"revert": 1.0}), 5.0),
        ],
    )
    assert said == [None, TEXT_EMPTY], said


@pytest.mark.parametrize(
    ("prev_gun", "next_gun"),
    [
        # 上一帧没在装（reloading=False）→ 不是"补弹被打断"，退回 last_round
        (_gun(2, reloading=False, drum={"revert": 1.0}), _gun(1, reloading=False, drum={"revert": 1.0})),
        # 上一帧鼓是满的（prev_now == prev_size）→ 不算"正在补弹"
        (_gun(3, reloading=True, drum={"revert": 1.0}), _gun(2, reloading=False, drum={"revert": 1.0})),
    ],
)
def test_the_interrupt_edge_needs_all_three_conditions(prev_gun, next_gun):
    arb, _log = _arb()
    said = _run(arb, [(prev_gun, 0.0), (next_gun, 5.0)])
    assert said[1] != TEXT_REVERT, said


def test_a_two_round_drop_is_not_an_interrupt_edge():
    """``clip_now == prev_now - 1`` 只认**掉一发**：3→1 是一次连射，不是"这一炮打断补弹"。"""
    arb, _log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, 4, reloading=True, drum={"revert": 1.0}), 0.0),
            (_gun(1, 4, reloading=False, drum={"revert": 1.0}), 5.0),
        ],
    )
    assert said[1] == TEXT_LAST, said


def test_previous_reloading_is_read_from_the_previous_frame_only():
    """首帧没有"上一帧"：哪怕鼓里正在装、这一帧少一发，也不许凭空判一个边沿。"""
    arb, _log = _arb()
    assert _run(arb, [(_gun(1, reloading=True, drum={"revert": 1.0}), 0.0)]) == [None]


def test_the_code_switch_can_turn_the_three_tiers_off(monkeypatch):
    """``RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED=False`` → 一键回到 v2.27 的四档观感。"""
    monkeypatch.setattr(arbiter_mod, "RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED", False)
    arb, _log = _arb()
    said = _run(
        arb,
        [
            (_gun(2, reloading=True, drum={"revert": 1.0}), 0.0),
            (_gun(1, reloading=False, drum={"revert": 1.0}), 5.0),
        ],
    )
    assert said == [None, TEXT_LAST], said


def test_default_off_generates_no_interrupt_candidate_at_all(real_default_flag, monkeypatch):
    """v2.29 默认值 False：开火打断边沿**一个 interrupt_* 候选都不生成**。

    用例不吃 autouse 的 True 覆盖（``real_default_flag``），直接验模块默认值；
    再用 spy 钉住 ``_reload_interrupt_tier_for`` 一次都没被调用 —— "候选不生成"
    比"最后选了别的档"更强：连判据函数都不进。
    """
    assert arbiter_mod.RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED is False

    calls: list[tuple] = []

    def _spy(*args, **kwargs):
        calls.append(args)
        return None

    monkeypatch.setattr(arbiter_mod, "_reload_interrupt_tier_for", _spy)
    arb, log = _arb()
    said = _run(
        arb,
        [
            # 标准边沿：上一帧 2/3 在装 → 这一帧 1/3（少一发 = 开火打断装填）
            (_gun(2, reloading=True, drum={"revert": 1.0}), 0.0),
            (_gun(1, reloading=False, drum={"revert": 1.0}), 5.0),
        ],
    )
    assert said == [None, TEXT_LAST], said
    assert calls == [], calls
    assert not [line for line in _lines(log) if "tier=interrupt_" in line], _lines(log)


def test_interrupt_tiers_share_the_same_cooldown_fields():
    """三档不新开账本：说出口记进 ``_reload_last_at`` / ``_reload_last_tier`` / ``_reload_lines_used``。"""
    arb, _log = _arb()
    said = _run(
        arb,
        [
            (_gun(2, reloading=True, drum={"revert": 1.0}), 0.0),
            (_gun(1, reloading=False, drum={"revert": 1.0}), 5.0),
        ],
    )
    assert said == [None, TEXT_REVERT]
    assert arb._reload_lines_used == 1
    assert arb._reload_last_at == 5.0
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_INTERRUPT_REVERT


def test_same_interrupt_tier_respects_the_shared_ten_second_cooldown():
    """同档 10 秒冷却照旧（三档共用那张表）：7 秒内第二次同样的边沿被丢。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(2, reloading=True, drum={"revert": 1.0}), 0.0),
            (_gun(1, reloading=False, drum={"revert": 1.0}), 5.0),      # 说出口
            (_gun(2, reloading=True, drum={"revert": 1.0}), 6.0),       # 回升，不是边沿
            (_gun(1, reloading=False, drum={"revert": 1.0}), 7.0),      # 同样的边沿，仍在 10 秒窗内
        ],
    )
    assert said == [None, TEXT_REVERT, None, None], said
    drops = [line for line in _lines(log) if line.startswith("drop reload_detail")]
    assert any("reload_detail_cooldown" in line for line in drops), drops
    assert any("last=interrupt_revert" in line for line in drops), drops


def test_interrupt_lines_are_not_blocked_by_the_removed_six_line_cap():
    """v2.30：单局 6 句上限已取消 —— ``_reload_lines_used`` 只统计，不再拦任何一句。"""
    arb, log = _arb()
    assert arb.observe(_frame(1, gun=_gun(2, reloading=True, drum={"revert": 1.0})), 0.0) is None
    # 基线帧之后才改（第一帧会走 ``_reset`` → ``_clear_derived``，把它清回 0）
    arb._reload_lines_used = arbiter_mod.RELOAD_DETAIL_MAX_LINES
    said = arb.observe(_frame(2, gun=_gun(1, reloading=False, drum={"revert": 1.0})), 5.0)

    assert said == TEXT_REVERT, said
    assert arb._reload_lines_used == arbiter_mod.RELOAD_DETAIL_MAX_LINES + 1
    drops = [line for line in _lines(log) if line.startswith("drop reload_detail")]
    assert not any("reload_detail_cap" in line for line in drops), drops


# ---------------------------------------------- 话术：事实型 + 零数字
ALL_SEVEN = (
    ("last_round", TEXT_LAST),
    ("drum_empty", TEXT_EMPTY),
    ("drum_full", TEXT_FULL),
    ("shell_swap", TEXT_SWAP),
    ("interrupt_boost", TEXT_BOOST),
    ("interrupt_revert", TEXT_REVERT),
    ("interrupt_unknown", TEXT_UNKNOWN),
)


@pytest.mark.parametrize(("tier", "text"), ALL_SEVEN)
def test_reload_detail_lines_are_fact_only(tier, text):
    """七句都：≤14 字、零数字、无"秒"、无安慰/建议词、过 ENEMY 禁词闸。

    v2.28（改动 5）：「装填」属 ``JARGON``（机械黑话，**不判红**），三档 interrupt
    允许用它 —— 战斗实时机制回执是在陈述事实，不是泄密。所以要禁的只剩
    "安慰/建议"这类口吻；术语风格闸只落在人格化话术上（见 test_companion_v221）。
    """
    assert phrases_mod.PHRASE_BOOK.lines("reload_detail", tier) == (text,), tier
    assert phrases_mod.DEFAULT_PHRASES["reload_detail"][tier] == (text,)
    assert len(text) <= 14, (tier, text, len(text))
    assert re.search(r"\d", text) is None, (tier, text)
    assert "秒" not in text, (tier, text)
    # ⛔ 事实型：不许安慰/评价/劝告（旧句里的这三个词就是被点名的）
    for banned in ("稳住", "慢慢来", "再来", "建议", "应该", "下次", "别急", "不怪你"):
        assert banned not in text, (tier, banned, text)
    assert not arbiter_mod.preach_is_forbidden(text), (tier, text)


def test_interrupt_lines_carry_jargon_but_are_never_dropped():
    """反向对照 d（v2.28 改动 5）：「装填中断了。」走完真判据后**必须能说出口**。

    v2.27 的口径下这一句会命中 ENEMY 组 → ``_pick`` 打 ``reason=forbidden_text`` 丢掉，
    三档永远出不了声。现在 ``preach_is_forbidden`` 只看 ENEMY，这句必须真说出来，
    且日志里**不许**出现 ``forbidden_text``。
    """
    assert arbiter_mod.preach_jargon_hits(TEXT_UNKNOWN) == frozenset({"装填"})
    assert arbiter_mod.preach_is_forbidden(TEXT_UNKNOWN) is False

    arb, log = _arb()
    said = _run(
        arb,
        [
            # 基线：2/3 且正在装 → 下一帧 1/3 = 补弹中又开炮；drum 缺失 → unknown 档
            (_gun(2, reloading=True), 0.0),
            (_gun(1, reloading=False), 5.0),
        ],
    )
    assert said == [None, TEXT_UNKNOWN], said
    assert arb.last_cue.event_id == arbiter_mod.RELOAD_DETAIL_EVENT_ID
    assert not [line for line in _lines(log) if "forbidden_text" in line], _lines(log)


def test_drum_empty_line_never_reports_seconds_or_any_number():
    """``drum_empty`` 单独再钉一次：⛔ 台词里绝不许出现剩余秒数（TTS 有延迟，报秒必然不准）。"""
    lines = phrases_mod.PHRASE_BOOK.lines("reload_detail", "drum_empty")
    assert lines == ("弹鼓空了。",)
    for line in lines:
        assert "秒" not in line
        assert re.search(r"[0-9零一二三四五六七八九十百]", line) is None, line


def test_every_shipped_reload_detail_tier_is_present_and_has_one_line():
    """七个档位一一对应（缺档 = 某个边沿永远不说话）。"""
    assert set(phrases_mod.DEFAULT_PHRASES["reload_detail"]) == set(arbiter_mod.RELOAD_DETAIL_TIER_SET)
    for tier in arbiter_mod.RELOAD_DETAIL_TIER_SET:
        assert len(phrases_mod.PHRASE_BOOK.lines("reload_detail", tier)) == 1, tier


# ============================================================ ⑤ v2.29 诊断 trace（只加日志）
#
# 背景：2026-11-08 15:33~15:38 那局 4 发自动装填车，mod.log 里三处满足"开火打断"边沿，
# 插件日志里却一条 reload_detail 候选都没有 —— 静默 return 一个字都不打，无从定位。
# v2.29 给每个静默出口加一行**限流**的 ``reload trace: reason=…``，给边沿加一行
# ``reason=edge_candidate … tier=… block=…``。下面三条是任务书 a/b/c 的回归闸，
# 外加"限流"与"其余闸位都挂上了"的补充闸。


def _traces(logger, reason: str | None = None) -> list[str]:
    lines = [line for line in _lines(logger) if line.startswith("reload trace: reason=")]
    if reason is None:
        return lines
    return [line for line in lines if f"reason={reason} " in line or line.endswith(f"reason={reason}")]


def test_edge_candidate_trace_matches_the_3533_replay():
    """a) 15:35:24 的实测边沿（prev=3/4 在装 → cur=2/4 在装）→ 说出 interrupt_unknown，
    且日志里**有且只有一行** ``edge_candidate``（不是每帧一行），并带最终 tier/block。
    """
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, 4, reloading=True), 0.0),   # 基线
            (_gun(2, 4, reloading=True), 0.25),  # 边沿：3→2（4 发自动装填车）
        ],
    )

    assert said == [None, TEXT_UNKNOWN], said
    edges = _traces(log, "edge_candidate")
    assert len(edges) == 1, edges
    line = edges[0]
    assert "prev=(3,4,True)" in line, line
    assert "cur=(2,4,True)" in line, line
    assert "tier=interrupt_unknown" in line, line
    assert "block=None" in line, line


def test_dirty_clip_now_traces_field_none_with_the_missing_field_name():
    """b) ``clip_now=None``（脏帧）→ 不许出话，trace 必须写 ``reason=field_none`` 并点名
    **是哪个字段**为 None（这里就是 ``missing=clip_now``）。
    """
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, 4, reloading=True), 0.0),   # 基线（这一帧 prev_now=0 也是 None）
            # 5 秒之外才造脏：同 reason 限流 5 秒，太近会把真正的脏帧吃掉
            (_gun(None, 4, reloading=True), 6.0),
        ],
    )

    assert said == [None, None], said
    field_none = _traces(log, "field_none")
    assert len(field_none) == 2, field_none          # 0s 那条（prev_now）+ 6s 那条（clip_now）
    assert "missing=prev_now" in field_none[0], field_none
    assert "missing=clip_now" in field_none[-1], field_none
    assert "cur=(None,4,True)" in field_none[-1], field_none
    # 边沿不成立（clip_now 读不到）→ 一行 edge_candidate 都不许有
    assert _traces(log, "edge_candidate") == []


def test_debug_log_off_keeps_every_trace_line_out_of_the_log():
    """c) ``debug_log=False`` → 再多的闸/边沿也**一行都不许**漏到日志里。"""
    arb, log = _arb(debug_log=False)
    said = _run(
        arb,
        [
            (_gun(3, 4, reloading=True), 0.0),
            (_gun(2, 4, reloading=True), 0.25),      # 边沿（本会说 interrupt_unknown）
            (_gun(None, 4, reloading=True), 0.5),    # field_none
            (_gun(2, 4, reloading=True), 0.75),      # 又是一帧
            (_gun(2, 4), 1.0),                       # 基线回落
        ],
    )
    assert said[1] == TEXT_UNKNOWN, said
    assert log.records == [], log.records


def test_trace_lines_are_rate_limited_per_reason():
    """限流：同一 reason 5 秒内最多一行（这里用 edge_candidate 连打两次边沿）。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, 4, reloading=True), 0.0),   # 基线（鼓没满，才可能构成边沿）
            (_gun(2, 4, reloading=True), 0.25),  # 边沿 3→2：说话 + trace
            (_gun(1, 4, reloading=True), 0.5),   # 边沿 2→1：同档冷却 → drop；trace 被限流
            (_gun(3, 4, reloading=True), 6.0),   # 回升，不是边沿
            (_gun(2, 4, reloading=True), 6.25),  # 边沿 3→2：过了 5 秒 → 第二行 trace
        ],
    )
    assert said[1] == TEXT_UNKNOWN, said
    edges = _traces(log, "edge_candidate")
    assert len(edges) == 2, edges
    assert all("tier=interrupt_unknown" in line for line in edges), edges


def test_steady_state_reasons_do_not_heartbeat():
    """稳态原因（老 mod 没有 ``me.gun``）只在签名变化时打一行，**不按 5 秒心跳**。

    否则老 mod / 单发车 / 车库三种情况都会每 5 秒刷一行，把 v2.15 的
    "安静帧一个字都不打"整条废掉（``test_arbiter_logging::test_a_quiet_frame_writes_nothing``
    守的就是它）。
    """
    arb, log = _arb()
    _run(arb, [(_MISSING, 0.0), (_MISSING, 0.25), (_MISSING, 5.0), (_MISSING, 10.0), (_MISSING, 15.0)])
    assert len(_traces(log, "gun_absent")) == 1, _traces(log, "gun_absent")

    # 换局（arena 变）→ 签名表清零 → 新一局第一帧能再打一行
    arb.observe(_frame(99, arena_id="arena-v229-next"), 21.0)
    assert len(_traces(log, "gun_absent")) == 2, _traces(log, "gun_absent")

    # 中间"又读得到"过一次 → 再丢字段要能重新打（不是一局只响一次；27s 已过 5 秒限流窗）
    arb.observe(_frame(100, gun=_gun(3, 4), arena_id="arena-v229-next"), 22.0)
    arb.observe(_frame(101, arena_id="arena-v229-next"), 27.0)
    assert len(_traces(log, "gun_absent")) == 3, _traces(log, "gun_absent")


@pytest.mark.parametrize(
    ("first_gun", "second_gun", "expected_reason"),
    [
        (_gun(3, 4, reloading=True), _gun(2, 3, reloading=True), "size_changed"),
        (_gun(3, 4, reloading=True), _gun(5, 4, reloading=True), "out_of_range"),
        # 普通单发车：autoreloader=False 且 clip_size=1 → state.drum 为假
        (_gun(1, 1, autoreloader=False), _gun(0, 1, autoreloader=False), "not_drum"),
    ],
)
def test_the_remaining_silent_gates_each_leave_a_trace(first_gun, second_gun, expected_reason):
    """其余静默闸（尺寸变化 / 值域 / 非弹鼓）各留下真实闸门名。"""
    arb, log = _arb()
    said = _run(arb, [(first_gun, 0.0), (second_gun, 6.0)])
    assert said == [None, None], said
    lines = _traces(log, expected_reason)
    assert len(lines) == 1, (expected_reason, _traces(log))
    assert "auto=" in lines[0] and "battle=True" in lines[0], lines


def test_state_gate_traces_both_the_gate_and_the_edge_candidate():
    """阵亡帧：``state_gate`` 一行 + （边沿成立的）``edge_candidate`` 一行，tier=None。"""
    arb, log = _arb()
    arb.observe(_frame(1, gun=_gun(3, 4, reloading=True)), 0.0)
    arb.observe(_frame(2, gun=_gun(2, 4, reloading=True), alive=False, mode="dead"), 0.25)

    gates = _traces(log, "state_gate")
    assert len(gates) == 1, gates
    assert "alive=False" in gates[0], gates[0]
    edges = _traces(log, "edge_candidate")
    assert len(edges) == 1, edges
    assert "tier=None" in edges[0], edges[0]
    assert "block=None" in edges[0], edges[0]


def test_m4_off_leaves_a_trace_too():
    """``m4_reload_detail=False`` 不是"看不见"：trace 写明 ``reason=m4_off``。"""
    arb, log = _arb(m4_reload_detail=False)
    assert _run(arb, [(_gun(3, 4, reloading=True), 0.0)]) == [None]
    lines = _traces(log, "m4_off")
    assert len(lines) == 1, lines
    assert "prev=(None,None,None)" in lines[0], lines[0]


# ============================================================ ④ 文档闸
def test_readme_documents_the_fact_only_rule_and_the_expiry_gate():
    # S5：README 拆分后，正文在 docs/SPEECH_RELOAD.md、键表在 docs/CONFIG_REFERENCE.md、
    # 版本行在 docs/CHANGELOG_DETAIL.md（断言内容一条没改，只换读取目标）。
    root = sdk_stub.PLUGIN_DIR
    fact_doc = (root / "docs" / "SPEECH_RELOAD.md").read_text(encoding="utf-8")
    config_doc = (root / "docs" / "CONFIG_REFERENCE.md").read_text(encoding="utf-8")
    changelog = (root / "docs" / "CHANGELOG_DETAIL.md").read_text(encoding="utf-8")
    # 改动 4 要求的两条
    assert "不报剩余秒数" in fact_doc
    assert "过期由宿主丢弃" in fact_doc
    # 两个新机制在配置表里都必须出现
    assert "expires_in_s" in config_doc
    assert "death_quiet_s" in config_doc
    for key, _default, _documented in TTL_KEYS:
        assert key in config_doc, key
    # 话术改了就要有版本记录（本仓规矩）
    assert "| v2.28 |" in changelog


def test_config_example_lists_the_new_keys():
    example = (sdk_stub.PLUGIN_DIR / "config.example.toml").read_text(encoding="utf-8")
    for key, _default, _documented in TTL_KEYS:
        assert key in example, key
    assert "death_quiet_s" in example


# ------------------------------------------------------------------ 小工具
def _section(**overrides) -> dict:
    section = {
        "dry_run": True,
        "state_path": "unused.json",
        "poll_interval_s": 0.05,
        "stale_seconds": 5.0,
        "min_gap_s": 0.0,
    }
    section.update(overrides)
    return section


def _speak_once(make_plugin, **overrides) -> dict:
    """直接调一次 ``_speak``（info 档），返回那次 push 的全部 kwargs。"""
    section = _section(dry_run=False, **overrides)
    plugin, host = make_plugin(section)
    plugin._settings = settings_mod.parse_settings(section)
    plugin._speak(plugin._settings, "测试台词", level="info", event_id="reload_done")
    assert len(host.pushed) == 1
    return host.pushed[0]
