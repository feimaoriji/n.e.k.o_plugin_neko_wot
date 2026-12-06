"""v2.76：回放（录像）期间完全静音（`replay_silent`，默认开）。

任务书 AA（2026-11-29 15:4x 开发派单，用户："战雷插件是写死回放不播报"）。

背景：``state.json`` 顶层**本来就有** ``replay``（真机实测回放时 ``replay: true``），
插件以前只做到"部分静音" —— 多数事件靠"回放三键 null"被挡，但 ``battle_end``（结果）
仍会播（旧口径锁在 ``test_result_shapes_v125.py::test_replay_shaped_result_still_speaks``），
而且每局还会往 ``neko_battles.jsonl`` 追加一行。

本文件的十道闸（对应任务书 §验收）：

| # | 要锁的东西 | 用例 |
|---|---|---|
| ① | 默认值 / 脏值回落 | ``test_defaults_and_parsing`` |
| — | 帧内 ``replay`` 严格解析（缺键/脏值 ≠ 回放） | ``test_frame_replay_flag_is_strictly_parsed`` |
| ② | ``replay=True`` 全套帧（开场 / you_shot / 结算）**一句都不出**，进回放只一行日志 | ``test_replay_frames_emit_no_cue_and_log_once`` |
| ③ | ``replay=True`` 的 ``battle_end`` **不写**账本；之后真战照写 | ``test_replay_battle_end_does_not_touch_the_ledger`` |
| — | 进回放清空待播队列 | ``test_entering_replay_drops_the_pending_queue`` |
| ④ | ``replay_silent=False`` + ``replay=True`` → 旧行为（结果仍播、其它照旧） | ``test_replay_silent_false_restores_the_old_behaviour`` |
| ⑤ | ``replay=False`` 正常对局 → 开关开/关逐句一致（回归） | ``test_normal_battle_is_identical_with_switch_on_or_off`` |
| — | 面板白名单 / schema / 取值收口 | ``test_panel_ships_the_switch`` |
| — | 插件接线 + 就地热生效 | ``test_plugin_wires_and_hot_applies_the_switch`` |
| — | 文档（example / README / SPEECH_FEATURES / CONFIG_REFERENCE） | ``test_docs_ship_the_key`` |
"""

from __future__ import annotations

import asyncio
import json

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
history_mod = _pkg.history
panel_mod = _pkg.panel
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

PLUGIN_DIR = sdk_stub.PLUGIN_DIR
ARENA = "replay-v276"
VEHICLE = "test:ReplayV276"
# 单管车：``you_fired`` + ``you_shot`` 收口后是一句「打了 450。」（证明旧行为真的会出声）。
CLIP_TABLE = {VEHICLE: {"short_reload_s": 2.0, "clip_capacity": 1, "drum": False}}
END_RESULT = {
    "won": True,
    "draw": None,
    "survived": False,
    "kills": 3,
    "damage": 2870,
    "deaths": 1,
    "outcome": "win",
    "my_team": 1,
}


# ------------------------------------------------------------------ 造数据
def _event(seq: int, event_id: str, payload: dict | None = None) -> dict:
    return {"seq": seq, "id": event_id, "ts": 1000.0, "payload": payload or {}}


def _frame(
    seq: int,
    events=(),
    *,
    replay: bool | None = None,
    mode: str = "battle",
    result: dict | None = None,
):
    """一帧；``replay=None`` 表示"老 mod 没写这个键"（解析成 ``None``）。"""
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me={"vehicle": VEHICLE, "health_ratio": 0.9, "alive": True},
        team={},
        arena=None,
        result=result,
        mode_kind="standard",
        events=tuple(events),
        replay=replay,
    )


#: 一套"正常会出声"的帧：开场 → 开火 → 命中 → 窗口收口 → 结算。
BATTLE_SCRIPT = (
    (1, (_event(1, "battle_start", {"vehicle": "WZ-219"}),), 0.0, "battle", None),
    (2, (_event(2, "you_fired", {"fire_idx": 1, "gun": 1}),), 1.0, "battle", None),
    (3, (_event(3, "you_shot", {"victim_id": 701, "dmg": 450}),), 1.1, "battle", None),
    (4, (), 2.4, "battle", None),
    (5, (_event(4, "battle_end"),), 3.0, "battle_end", END_RESULT),
)


def _drive(*, replay: bool | None, replay_silent: bool, logger=None):
    """跑一遍 ``BATTLE_SCRIPT``，返回 ``(逐帧文本, speak 日志行, arbiter)``。"""
    log = logger if logger is not None else sdk_stub.RecordingLogger("neko_wot.tests.v276")
    arbiter = arbiter_mod.Arbiter(
        min_gap_s=0.0,
        logger=log,
        vehicle_clip_params=CLIP_TABLE,
        replay_silent=replay_silent,
    )
    said = [
        arbiter.observe(
            _frame(seq, events, replay=replay, mode=mode, result=result),
            now,
        )
        for seq, events, now, mode, result in BATTLE_SCRIPT
    ]
    speaks = [record for record in log.records if ": speak " in record]
    return said, speaks, arbiter


def _replay_logs(logger) -> list[str]:
    return [record for record in logger.records if "replay_silent: on" in record]


# ===================================================== ① 默认值 / 脏值回落
def test_defaults_and_parsing():
    assert settings_mod.DEFAULTS["replay_silent"] is True
    assert settings_mod.Settings().replay_silent is True
    assert settings_mod.parse_settings({}).replay_silent is True
    # 显式关掉是唯一会回到旧行为的写法
    for raw in (False, "false", "no", "0", "off", 0):
        assert settings_mod.parse_settings({"replay_silent": raw}).replay_silent is False, raw
    # 脏值回落 True（"回放别吵"那一侧）
    for dirty in (None, "", "   ", "maybe", [], {}, object(), float("nan")):
        assert settings_mod.parse_settings({"replay_silent": dirty}).replay_silent is True, dirty
    # 仲裁器构造层默认也是 True（只有帧内 replay is True 才可能触发）
    assert arbiter_mod.Arbiter(debug_log=False).replay_silent is True


# ================================== replay 只有在 JSON 里明确 true 才算回放
def test_frame_replay_flag_is_strictly_parsed(tmp_path):
    base = {
        "schema": 1,
        "seq": 7,
        "ts": 1000.0,
        "mode": "battle",
        "events": [],
    }
    path = tmp_path / "state.json"

    def _read(**extra):
        path.write_text(json.dumps({**base, **extra}), encoding="utf-8")
        return state_reader.read_state_file(path, now=1000.0)

    assert _read(replay=True).replay is True
    assert _read(replay=False).replay is False
    assert _read().replay is None, "老 mod 不写 replay → None，绝不猜成回放"
    for dirty in (1, 0, "true", "false", None, [], {}):
        assert _read(replay=dirty).replay is None, dirty


# ======================== ② 全套回放帧一句都不出，且只打一行「进回放」日志
def test_replay_frames_emit_no_cue_and_log_once():
    logger = sdk_stub.RecordingLogger("neko_wot.tests.v276.silent")
    said, speaks, _arbiter = _drive(replay=True, replay_silent=True, logger=logger)

    assert said == [None, None, None, None, None], "回放（含 battle_end）一个 cue 都不许产生"
    assert speaks == [], f"回放里出现了 speak：{speaks}"
    logs = _replay_logs(logger)
    assert len(logs) == 1, f"每次进回放只许一行，实际 {logs}"
    assert "replay_silent: on (帧内 replay=True → 全程静音)" in logs[0]

    # 离开回放之后再进一次 → 才允许第二行（边沿触发，不是每帧刷屏）
    _arbiter.observe(_frame(6, replay=False), 4.0)
    said2 = [
        _arbiter.observe(_frame(7, (_event(5, "you_killed", {"dmg_dealt": 400}),), replay=True), 5.0),
        _arbiter.observe(_frame(8, replay=True), 5.2),
    ]
    assert said2 == [None, None]
    assert len(_replay_logs(logger)) == 2, "同一段回放里只打一行；重新进回放才再打一行"
    assert all(": speak " not in record for record in logger.records)


# ================================= ③ 回放 battle_end 不写账本；真战照写
def test_replay_battle_end_does_not_touch_the_ledger(tmp_path):
    book = history_mod.History(tmp_path / "WoT_Copilot" / "neko_battles.jsonl")
    arbiter = arbiter_mod.Arbiter(
        min_gap_s=0.0,
        history=book,
        logger=sdk_stub.RecordingLogger("neko_wot.tests.v276.ledger"),
        replay_silent=True,
    )

    replay_end = [_event(1, "battle_end")]
    said = arbiter.observe(_frame(1, replay_end, replay=True, mode="battle_end", result=END_RESULT), 10.0)

    assert said is None
    assert book.recent() == [], "回放不是真战：账本不许追加"
    assert not book.path.exists(), "回放这一帧连账本文件都不该被创建"
    # 内部状态机照常推进（事件已登记成"见过"、局 ID 已对齐）—— 否则退出回放会重播
    assert 1 in arbiter._seen
    assert arbiter._arena == ARENA

    # 之后同一进程里的真战照旧记一行（证明账本没被回放搞坏）
    real_end = [_event(2, "battle_end")]
    spoken = arbiter.observe(_frame(2, real_end, replay=False, mode="battle_end", result=END_RESULT), 20.0)
    assert spoken, "replay=False 的结算必须照常出声"
    rows = book.recent()
    assert len(rows) == 1, f"回放不许留痕，真战只写一行：{rows}"
    assert rows[0].result == "win"


# ============================================= 进回放那一帧清空待播队列
def test_entering_replay_drops_the_pending_queue():
    logger = sdk_stub.RecordingLogger("neko_wot.tests.v276.queue")
    arbiter = arbiter_mod.Arbiter(min_gap_s=10.0, logger=logger, replay_silent=True)
    # 先对齐局 ID（换局本身也会清队列，所以别把"arena_reset"误当成回放的功劳）。
    assert arbiter.observe(_frame(1, replay=False), 0.0) is None
    arbiter._enqueue("mode_switched", "切到双管了。", 0.0, force=True)
    assert list(arbiter._queue)

    assert arbiter.observe(_frame(2, [_event(1, "on_fire")], replay=True), 1.0) is None
    assert list(arbiter._queue) == [], "回放里不许把上一场真打的积压念出来"
    assert any("clear_queue n=1 reason=replay_silent" in record for record in logger.records)


# ============================ ④ replay_silent=False：完全恢复 v2.75 的行为
def test_replay_silent_false_restores_the_old_behaviour():
    replay_said, replay_speaks, _ = _drive(replay=True, replay_silent=False)
    normal_said, normal_speaks, _ = _drive(replay=False, replay_silent=False)

    assert replay_said == normal_said, "关掉开关后，replay=True 与 replay=False 必须逐句一致"
    assert replay_speaks == normal_speaks
    # 旧行为的关键三条：开场说、you_shot 说、结算（结果）说
    assert replay_said[0], "开场句必须还在"
    assert replay_said[3], "you_shot 收口必须还在"
    assert replay_said[4] and "赢了" in replay_said[4], f"回放里的结算结果仍可播：{replay_said[4]!r}"
    joined = "\n".join(replay_speaks)
    for event_id in ("battle_start", "you_shot", "battle_end"):
        assert f"speak {event_id}" in joined, f"缺 {event_id} 的旧行为：{joined}"


# ========================= ⑤ replay=False 正常对局：开关开/关逐句一致（回归）
def test_normal_battle_is_identical_with_switch_on_or_off():
    on_said, on_speaks, _ = _drive(replay=False, replay_silent=True)
    off_said, off_speaks, _ = _drive(replay=False, replay_silent=False)

    assert on_said == off_said
    assert on_speaks == off_speaks
    assert on_said[4] and "赢了" in on_said[4], "正常对局的结算句不许被新日志/新闸影响"
    assert all("replay_silent: on" not in record for record in on_speaks + off_speaks)


# ============================================ 面板：白名单 / schema / 收口
def test_panel_ships_the_switch():
    assert "replay_silent" in panel_mod.PANEL_KEYS
    assert "replay_silent" in panel_mod.INTERRUPT_KEYS, "与 dry_run（急停/试跑）同组"
    assert "replay_silent" in panel_mod.BOOL_KEYS
    assert panel_mod.defaults_for_panel()["replay_silent"] is True
    assert panel_mod.normalize_updates({"replay_silent": False}) == {"replay_silent": False}
    entry = next(item for item in panel_mod.schema_payload() if item["key"] == "replay_silent")
    assert entry["kind"] == "bool" and entry["group"] == "interrupt"
    assert "回放" in entry["help"] and "账本" in entry["help"]
    assert settings_mod.parse_settings({"replay_silent": False}).replay_silent is False


# ====================================== 插件接线 + 面板就地热生效（唯一一处 mock）
def test_plugin_wires_and_hot_applies_the_switch(monkeypatch):
    host = sdk_stub.FakeHostCtx({"replay_silent": False})
    plugin = _pkg.NekoWotPlugin(host)
    assert asyncio.run(plugin.startup()).is_ok()
    assert plugin._arbiter.replay_silent is False, "配置值必须真的传给 Arbiter"
    startup = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert startup and "replay_silent=False" in startup[0], startup

    async def fake_update(_self, patch, *, timeout=5.0):
        return dict(patch)

    monkeypatch.setattr(type(plugin.config), "update", fake_update)
    before = id(plugin._arbiter)
    result = asyncio.run(plugin.update_config_entry(updates={"replay_silent": True}))
    assert result.is_ok()
    assert result.value["applied"]["replay_silent"] is True
    assert plugin._arbiter.replay_silent is True, "热更新必须就地生效"
    assert id(plugin._arbiter) == before, "⛔ 不许重建 Arbiter（会丢配额/队列/账本）"
    assert result.value["needs_restart"] == []


# ============================================================ 文档
def test_docs_ship_the_key():
    example = (PLUGIN_DIR / "config.example.toml").read_text(encoding="utf-8")
    readme = (PLUGIN_DIR / "README.md").read_text(encoding="utf-8")
    features = (PLUGIN_DIR / "docs" / "SPEECH_FEATURES.md").read_text(encoding="utf-8")
    config_doc = (PLUGIN_DIR / "docs" / "CONFIG_REFERENCE.md").read_text(encoding="utf-8")

    for name, text in (
        ("config.example.toml", example),
        ("README.md", readme),
        ("docs/SPEECH_FEATURES.md", features),
        ("docs/CONFIG_REFERENCE.md", config_doc),
    ):
        assert "replay_silent" in text, f"{name} 少了 replay_silent"
    assert "回放" in features
