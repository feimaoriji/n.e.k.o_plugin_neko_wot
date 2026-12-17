"""v2.58：N.E.K.O 面板（Hosted UI）—— schema / 预设 / 热更新 / 打断三档 / 急停 / 测试开口。

对应规格 §四.5 的八条自检闸（每条一个用例，逐条可跑）：

1. schema / 白名单里的每个键在 ``settings.DEFAULTS`` 里**存在**（防拼错）；
2. 三档预设逐值断言，「标准」== ``DEFAULTS``；
3. ``update_config``：拒未知键、非法枚举 → ``Err``、数值越界被裁剪；
4. 热生效：改完 ``min_gap_s`` 真的变了，且 ``id(plugin._arbiter)`` 不变（没重建）；
5. ``interrupt_mode`` 三档：``off`` / ``critical`` 与老键逐字节等价；``all`` 档
   warning 能无视 gap 插话、队列非空时仍排队；
6. 暂停：``_paused=True`` 时 ``_push_voice`` 零调用，恢复后不回放；
7. ``test_say``：``dry_run`` 返回 skipped、关掉后真调一次 ``_push_voice``；
8. ``on_decision`` 回调：说出口与 drop 各触发一次、字段齐全；默认 ``None`` 不报错。

额外补两条（面板上下文形状 / 账本开关就地挂摘），都属于"面板说的状态必须是真的"。
"""

from __future__ import annotations

import asyncio
import inspect

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
panel_mod = _pkg.panel
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

PANEL_KEYS = panel_mod.PANEL_KEYS


# --------------------------------------------------------------------- 造数据
def _started(section: dict | None = None):
    """启动一个插件实例（走真 ``startup()``，``Arbiter`` 真接线）。"""
    host = sdk_stub.FakeHostCtx(section)
    plugin = _pkg.NekoWotPlugin(host)
    result = asyncio.run(plugin.startup())
    assert result.is_ok()
    return plugin, host


def _me(**overrides) -> dict:
    me = {"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True}
    me.update(overrides)
    return me


def _frame(events=(), *, me=None, seq=1) -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id="arena-v258",
        me=_me() if me is None else me,
        result=None,
        events=tuple(events),
    )


def _event(seq: int, event_id: str, payload: dict | None = None) -> dict:
    return {"seq": seq, "id": event_id, "ts": 1000.0, "payload": payload or {}}


def _patch_config_update(monkeypatch, plugin, written: list | None = None) -> None:
    """把 ``config.update`` 换成记录器（证明"真的走了落盘那条路"）。

    挂在**类**上（实例属性在真 SDK 的 ``PluginConfig`` 上不一定可写），所以签名要
    带 ``_self``：类属性换成普通函数后，实例访问会把它绑定上去。
    """

    async def fake_update(_self, patch, *, timeout=5.0):
        if written is not None:
            written.append(dict(patch))
        return dict(patch)

    monkeypatch.setattr(type(plugin.config), "update", fake_update)


# ------------------------------------------- ① schema / 白名单 ↔ DEFAULTS
def test_schema_and_whitelist_keys_all_exist_in_defaults():
    schema_keys = [item["key"] for item in panel_mod.schema_payload()]
    assert schema_keys == list(PANEL_KEYS), "schema 顺序必须等于白名单顺序（面板顺序就是它）"
    assert len(PANEL_KEYS) == 18
    for key in PANEL_KEYS:
        assert key in settings_mod.DEFAULTS, f"{key} 拼错或没进 DEFAULTS"
    # 每个键都必须能被 Settings 取到（面板的 settings 是从 Settings 上 getattr 的）
    settings = settings_mod.parse_settings({})
    for key in PANEL_KEYS:
        assert hasattr(settings, key), f"Settings 上没有 {key}"
    # 渲染元数据齐全：kind 合法、数值带边界、枚举带三个选项
    for item in panel_mod.schema_payload():
        assert item["kind"] in {"bool", "slider", "number", "enum"}, item
        assert item["label"] and item["label_en"], item
        assert item["help"] and item["help_en"], item
        assert item["group"] in {"speech", "interrupt", "mod"}, item
        if item["kind"] in {"slider", "number"}:
            assert item["min"] < item["max"] and item["step"] > 0, item
        if item["kind"] == "enum":
            assert [option["value"] for option in item["options"]] == ["off", "critical", "all"], item


def test_whitelist_keys_map_to_real_arbiter_attributes():
    """每个可写键都必须真的落在 ``Arbiter`` 上（防拼错；规格 §2.5）。

    几个例外是**插件层**的键：``dry_run`` 由 ``_speak`` 读 ``self._settings``，
    ``history_enabled`` 是账本对象本身的挂/摘（``arbiter.history``），
    ``auto_scan`` 只在 ``probe_mod`` 里读（仲裁器不关心）。
    """
    plugin_only = {"dry_run", "history_enabled", "auto_scan"}
    params = set(inspect.signature(arbiter_mod.Arbiter.__init__).parameters)
    probe = arbiter_mod.Arbiter(debug_log=False)
    for key in PANEL_KEYS:
        if key in plugin_only:
            assert not hasattr(probe, key), f"{key} 不该同时是 Arbiter 属性"
            continue
        assert key in params, f"{key} 不是 Arbiter.__init__ 的参数（拼错？）"
        assert hasattr(probe, key), f"Arbiter 上没有 {key}，热应用会静默失效"


# ------------------------------------------------------------ ② 三档预设
def test_presets_match_the_spec_and_normal_equals_defaults():
    assert set(panel_mod.PRESETS) == {"quiet", "normal", "talkative"}
    assert panel_mod.PRESETS["quiet"] == {
        "min_gap_s": 8.0,
        "idle_fill_s": 45.0,
        "idle_deep_s": 0.0,
        "speech_budget_per_battle": 15,
        "speech_burst_max": 2,
        "team_events_enabled": False,
        "m4_reload_detail": False,
    }
    assert panel_mod.PRESETS["normal"] == {
        "min_gap_s": 2.0,
        "idle_fill_s": 10.0,
        "idle_deep_s": 60.0,
        "speech_budget_per_battle": 40,
        "speech_burst_max": 3,
        "team_events_enabled": False,
        "m4_reload_detail": True,
    }
    assert panel_mod.PRESETS["talkative"] == {
        "min_gap_s": 1.0,
        "idle_fill_s": 5.0,
        "idle_deep_s": 45.0,
        "speech_budget_per_battle": 0,
        "speech_burst_max": 6,
        "team_events_enabled": True,
        "m4_reload_detail": True,
    }
    # 「标准」必须逐值等于出厂默认（规格 §2.3）
    for key, value in panel_mod.PRESETS["normal"].items():
        assert settings_mod.DEFAULTS[key] == value, key
    # 预设只碰白名单里的键，而且都能过同一条收口
    for values in panel_mod.PRESETS.values():
        assert set(values) <= set(PANEL_KEYS)
        assert panel_mod.normalize_updates(values) == values
    assert panel_mod.defaults_for_panel() == {key: settings_mod.DEFAULTS[key] for key in PANEL_KEYS}


# --------------------------------- ③ update_config 的三种拒绝 + 数值裁剪
def test_update_config_rejects_unknown_keys_and_bad_values():
    plugin, _host = _started()

    unknown = asyncio.run(plugin.update_config_entry(updates={"output_mode": "llm"}))
    assert unknown.is_err()
    assert "output_mode" in str(unknown.error)

    bad_enum = asyncio.run(plugin.update_config_entry(updates={"interrupt_mode": "sometimes"}))
    assert bad_enum.is_err()
    assert "interrupt_mode" in str(bad_enum.error)

    bad_number = asyncio.run(plugin.update_config_entry(updates={"min_gap_s": "一会儿"}))
    assert bad_number.is_err()

    bad_bool = asyncio.run(plugin.update_config_entry(updates={"dry_run": "yes"}))
    assert bad_bool.is_err()

    # 扁平写法也要能认（面板外的手工调用/老形状）；一个可写键都没有 → 明确报错
    empty = asyncio.run(plugin.update_config_entry(nope=1))
    assert empty.is_err()

    # 抛 PanelError 的收口函数本身不静默吞
    with pytest.raises(panel_mod.PanelError):
        panel_mod.normalize_updates({"output_mode": "llm"})


# ------------------------------------------ ④ 热生效（就地 setattr，不重建）
def test_update_config_applies_hot_without_rebuilding_the_arbiter(monkeypatch):
    plugin, _host = _started()
    arbiter = plugin._arbiter
    before_id = id(arbiter)
    written: list[dict] = []

    _patch_config_update(monkeypatch, plugin, written)

    result = asyncio.run(
        plugin.update_config_entry(updates={"min_gap_s": 999, "speech_burst_max": 0, "dry_run": False})
    )
    assert result.is_ok()
    applied = result.value["applied"]
    assert applied["min_gap_s"] == 20.0, "越界必须裁剪到面板上限（20 秒）"
    assert applied["speech_burst_max"] == 1
    assert result.value["needs_restart"] == []

    # 落盘走的是同一条 config.update，且 key 是 [neko_wot]
    assert written and written[0]["neko_wot"]["min_gap_s"] == 20.0

    # 就地热生效：属性变了、对象没换
    assert plugin._arbiter is arbiter
    assert id(plugin._arbiter) == before_id, "⛔ 不许重建 Arbiter（会丢配额/队列/账本）"
    assert arbiter.min_gap_s == 20.0
    assert arbiter.speech_burst_max == 1
    assert plugin._settings.min_gap_s == 20.0
    assert plugin._settings.dry_run is False
    # 队列时效跟着 min_gap_s 一起重算
    assert arbiter.pending_ttl_s == max(
        arbiter_mod.PENDING_TTL_S, 20.0 + arbiter_mod.PENDING_TTL_S / 2
    )


def test_update_config_toggles_history_in_place(monkeypatch):
    plugin, _host = _started({"history_enabled": True})
    arbiter = plugin._arbiter
    assert arbiter.history is not None, "前提：默认开着账本"

    _patch_config_update(monkeypatch, plugin)

    off = asyncio.run(plugin.update_config_entry(updates={"history_enabled": False}))
    assert off.is_ok() and off.value["applied"]["history_enabled"] is False
    assert arbiter.history is None, "关掉 = 就地摘掉，不删账本文件"
    assert id(plugin._arbiter) == id(arbiter)

    on = asyncio.run(plugin.update_config_entry(updates={"history_enabled": True}))
    assert on.is_ok() and on.value["applied"]["history_enabled"] is True
    assert arbiter.history is not None


# -------------------------------------- ⑤ interrupt_mode 三档（兼容 + all 档）
def test_interrupt_mode_resolver_precedence():
    resolve = arbiter_mod.resolve_interrupt_mode
    assert settings_mod.INTERRUPT_MODES == arbiter_mod.INTERRUPT_MODES, "两层的三档枚举必须同一张表"
    assert settings_mod.DEFAULT_INTERRUPT_MODE == arbiter_mod.DEFAULT_INTERRUPT_MODE
    assert resolve("all", False) == "all", "显式 interrupt_mode 压过老键"
    assert resolve(None, False) == "off"
    assert resolve(None, True) == "critical"
    assert resolve("bogus", False) == "off", "认不出来的 mode 落到下一级"
    assert resolve(None, None) == "critical"
    assert resolve("off", True) == "off"
    assert settings_mod.parse_settings({"interrupt_mode": "all"}).interrupt_enabled is True
    assert settings_mod.parse_settings({"interrupt_mode": "off"}).interrupt_enabled is False
    # 老配置继续生效
    assert settings_mod.parse_settings({"interrupt_enabled": False}).interrupt_mode == "off"
    assert settings_mod.parse_settings({"interrupt_enabled": True}).interrupt_mode == "critical"


def _run_salvo_frames(arbiter):
    """一串固定帧（critical + warning + 间隔后补说），返回逐帧说出口的文本。"""
    frames = [
        (_frame([_event(1, "on_fire")], seq=1), 0.0),
        (_frame([_event(2, "module_damaged")], seq=2), 1.0),
        (_frame([_event(3, "you_died")], me=_me(alive=False), seq=3), 2.0),
        (_frame(seq=4), 11.0),
        (_frame([_event(5, "crew_dead")], seq=5), 12.0),
    ]
    return [arbiter.observe(frame, now) for frame, now in frames]


def test_interrupt_mode_off_and_critical_are_byte_identical_to_the_legacy_flag():
    legacy_off = _run_salvo_frames(arbiter_mod.Arbiter(min_gap_s=10.0, interrupt_enabled=False, debug_log=False))
    mode_off = _run_salvo_frames(
        arbiter_mod.Arbiter(min_gap_s=10.0, interrupt_mode="off", debug_log=False)
    )
    assert legacy_off == mode_off

    legacy_on = _run_salvo_frames(arbiter_mod.Arbiter(min_gap_s=10.0, interrupt_enabled=True, debug_log=False))
    mode_critical = _run_salvo_frames(
        arbiter_mod.Arbiter(min_gap_s=10.0, interrupt_mode="critical", debug_log=False)
    )
    assert legacy_on == mode_critical
    # 老属性仍是派生值
    assert arbiter_mod.Arbiter(interrupt_mode="off").interrupt_enabled is False
    assert arbiter_mod.Arbiter(interrupt_mode="critical").interrupt_enabled is True
    assert arbiter_mod.Arbiter(interrupt_mode="all").interrupt_enabled is True


def test_interrupt_mode_all_lets_warning_bypass_the_gap():
    quiet = arbiter_mod.Arbiter(min_gap_s=10.0, interrupt_mode="critical", debug_log=False)
    assert quiet.observe(_frame([_event(1, "module_damaged")], seq=1), 0.0)
    assert quiet.observe(_frame([_event(2, "crew_dead")], seq=2), 1.0) is None, "critical 档：gap 里不许说"

    loud = arbiter_mod.Arbiter(min_gap_s=10.0, interrupt_mode="all", debug_log=False)
    assert loud.observe(_frame([_event(1, "module_damaged")], seq=1), 0.0)
    text = loud.observe(_frame([_event(2, "crew_dead")], seq=2), 1.0)
    assert text is not None, "all 档：warning 必须能无视 gap 插话"
    assert loud.last_cue.event_id == "crew_dead"


def test_interrupt_mode_all_still_queues_when_the_queue_is_busy():
    loud = arbiter_mod.Arbiter(min_gap_s=10.0, interrupt_mode="all", debug_log=False)
    assert loud.observe(_frame([_event(1, "module_damaged")], seq=1), 0.0)
    loud._enqueue("mode_switched", "切到双管了。", 0.25, force=True)
    # ``you_assisted`` 是 DEFERRABLE 的 warning 事件（会被排队，而不是像 crew_dead 那样直接丢）。
    # v2.68 起 ``you_killed`` 是 critical / 直发，不再适合这条 warning 队列用例。
    assert loud.observe(_frame([_event(2, "you_assisted", {"total": 120})], seq=2), 1.0) is None, (
        "队列非空 → 不许插队"
    )
    assert any(item[0] == "you_assisted" for item in loud._queue), list(loud._queue)


def test_interrupt_mode_all_is_applied_hot_and_logged(monkeypatch):
    plugin, host = _started()
    arbiter = plugin._arbiter
    assert arbiter.interrupt_mode == "critical"

    _patch_config_update(monkeypatch, plugin)
    result = asyncio.run(plugin.update_config_entry(updates={"interrupt_mode": "all"}))
    assert result.is_ok()
    assert result.value["applied"]["interrupt_mode"] == "all"
    assert result.value["applied"]["interrupt_enabled"] is True
    assert arbiter.interrupt_mode == "all"
    assert id(plugin._arbiter) == id(arbiter)


# ------------------------------------------------ ⑥ 急停：零投递、恢复不回放
def test_pause_blocks_every_push_and_resume_never_replays(monkeypatch):
    plugin, _host = _started({"dry_run": False})
    pushes: list[dict] = []
    monkeypatch.setattr(plugin, "_push_voice", lambda *args, **kwargs: pushes.append(kwargs))

    now = 100.0
    frame = _frame(seq=1)
    monkeypatch.setattr(_pkg, "read_state_file", lambda *args, **kwargs: frame)
    assert plugin._poll_once(plugin._settings, plugin._arbiter, now) is None, "首帧只对齐基线"

    assert asyncio.run(plugin.pause_speech_entry()).is_ok()
    assert plugin._paused is True

    frame = _frame([_event(2, "on_fire")], seq=2)
    monkeypatch.setattr(_pkg, "read_state_file", lambda *args, **kwargs: frame)
    spoken = plugin._poll_once(plugin._settings, plugin._arbiter, now + 1.0)
    assert spoken, "仲裁器照常判定（决策照记）"
    assert pushes == [], "急停期间一个字节都不许投给猫娘（含 critical）"
    last = list(plugin._decisions)[-1]
    assert last["decision"] == "dropped" and last["reason"] == "paused", last
    assert last["text"] == ""
    assert plugin._ui_status(plugin._settings)["paused"] is True

    # 再压一条"没出口"的队列，证明恢复时不会把它读出来
    plugin._arbiter._enqueue("mode_switched", "切到双管了。", 0.25, force=True)
    assert asyncio.run(plugin.resume_speech_entry()).is_ok()
    assert plugin._paused is False
    assert list(plugin._arbiter._queue) == [], "恢复后不许回放暂停期的积压"

    frame = _frame([_event(3, "you_died")], me=_me(alive=False), seq=3)
    monkeypatch.setattr(_pkg, "read_state_file", lambda *args, **kwargs: frame)
    spoken2 = plugin._poll_once(plugin._settings, plugin._arbiter, now + 2.0)
    assert spoken2 and pushes, "恢复后新事件的 critical 必须真的投出去"


# ------------------------------------------------------ ⑦ 测试开口（含试跑）
def test_test_say_respects_dry_run_then_really_pushes(monkeypatch):
    plugin, _host = _started({"dry_run": True})
    pushes: list[dict] = []
    monkeypatch.setattr(plugin, "_push_voice", lambda *args, **kwargs: pushes.append(kwargs))

    skipped = asyncio.run(plugin.test_say_entry())
    assert skipped.is_ok()
    assert skipped.value == {"skipped": "dry_run"}
    assert pushes == []

    _patch_config_update(monkeypatch, plugin)
    assert asyncio.run(plugin.update_config_entry(updates={"dry_run": False})).is_ok()

    result = asyncio.run(plugin.test_say_entry())
    assert result.is_ok()
    assert result.value["spoken"] == _pkg.TEST_SAY_TEXT
    assert len(pushes) == 1, "关掉 dry_run 后必须真的走一次投递链"
    assert len(_pkg.TEST_SAY_TEXT) <= 14
    last = list(plugin._decisions)[-1]
    assert last["decision"] == "spoken" and last["reason"] == "test_say", last
    assert plugin._ui_status(plugin._settings)["last_spoken"]["text"] == _pkg.TEST_SAY_TEXT


def test_test_say_works_while_paused(monkeypatch):
    plugin, _host = _started({"dry_run": False})
    pushes: list[dict] = []
    monkeypatch.setattr(plugin, "_push_voice", lambda *args, **kwargs: pushes.append(kwargs))
    assert asyncio.run(plugin.pause_speech_entry()).is_ok()
    result = asyncio.run(plugin.test_say_entry())
    assert result.is_ok() and pushes, "急停中也能测（这是排障按钮）"


# ------------------------------------------------ ⑧ on_decision 决策回调
def test_on_decision_reports_spoken_and_dropped_with_full_fields():
    seen: list[dict] = []
    arbiter = arbiter_mod.Arbiter(min_gap_s=10.0, on_decision=seen.append, debug_log=False)

    text = arbiter.observe(_frame([_event(1, "module_damaged")], seq=1), 0.0)
    assert text and seen[-1]["decision"] == "spoken"
    assert seen[-1]["event_id"] == "module_damaged"
    assert seen[-1]["level"] == arbiter_mod.LEVEL_WARNING
    assert seen[-1]["text"] == text
    assert seen[-1]["reason"] == ""
    assert isinstance(seen[-1]["ts"], float)

    arbiter.observe(_frame([_event(2, "fire_out")], seq=2), 0.5)
    dropped = [entry for entry in seen if entry["decision"] == "dropped"]
    assert dropped, seen
    assert dropped[-1]["event_id"] == "fire_out"
    assert dropped[-1]["text"] == ""
    assert "gap" in dropped[-1]["reason"], dropped[-1]

    for entry in seen:
        assert set(entry) == {"ts", "event_id", "level", "decision", "reason", "text"}


def test_on_decision_is_optional_and_never_breaks_speech():
    arbiter = arbiter_mod.Arbiter(min_gap_s=0.0, debug_log=False)
    assert arbiter._on_decision is None
    assert arbiter.observe(_frame([_event(1, "module_damaged")], seq=1), 0.0)

    def boom(_entry):
        raise RuntimeError("回调炸了也不许影响播报")

    broken = arbiter_mod.Arbiter(min_gap_s=0.0, on_decision=boom, debug_log=False)
    assert broken.observe(_frame([_event(2, "crew_dead")], seq=2), 0.0)


# ------------------------------------------- 面板上下文（形状 + 状态 + recent）
def test_dashboard_context_shape_and_recent(monkeypatch):
    plugin, _host = _started()
    context = asyncio.run(plugin.get_dashboard_ui_context())
    assert set(context) == {"settings", "defaults", "presets", "schema", "status"}
    assert set(context["settings"]) == set(PANEL_KEYS)
    assert set(context["defaults"]) == set(PANEL_KEYS)
    assert set(context["presets"]) == {"quiet", "normal", "talkative"}
    assert [item["key"] for item in context["schema"]] == list(PANEL_KEYS)

    status = context["status"]
    assert set(status) == {"mod", "battle", "paused", "dry_run", "last_spoken", "recent"}
    assert set(status["mod"]) == {"state_path", "last_read_age_s", "data_age_s", "stale", "stale_after_s", "error"}
    assert set(status["battle"]) == {"in_battle", "dead", "vehicle"}
    assert status["paused"] is False
    assert status["last_spoken"] is None
    assert status["recent"] == []

    # 喂一句 → recent 里必须出现，且新 → 旧
    monkeypatch.setattr(_pkg, "read_state_file", lambda *args, **kwargs: _frame([_event(1, "on_fire")], seq=1))
    plugin._poll_once(plugin._settings, plugin._arbiter, 10.0)
    monkeypatch.setattr(_pkg, "read_state_file", lambda *args, **kwargs: _frame([_event(2, "on_fire")], seq=2))
    plugin._poll_once(plugin._settings, plugin._arbiter, 11.0)
    context = asyncio.run(plugin.get_dashboard_ui_context())
    assert context["status"]["last_spoken"] is not None
    assert context["status"]["recent"], "recent 必须有记录"
    assert len(context["status"]["recent"]) <= _pkg.RECENT_FOR_PANEL
    timestamps = [entry["ts"] for entry in context["status"]["recent"]]
    assert timestamps == sorted(timestamps, reverse=True), "recent 必须是新 → 旧"
