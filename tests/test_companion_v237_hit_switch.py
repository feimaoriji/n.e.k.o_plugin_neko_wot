"""v2.37：整梭播报里的「中」可关（配置键 ``shot_hit_in_report``）+ 受击未击穿主语定稿。

两条线：

1. **话术主语**（本轮核心）：``you_hit.blocked`` / ``blocked_plain`` 把"你"当宾语
   （「弹开了，没打穿你。」/「没打穿你。」）—— 详见 ``tests/test_phrases_table.py`` 的
   两条话术闸，本文件只做端到端回归（真事件 → 真渲染）。
2. **「中」可关**（用户 2026-11-10：""如果后面实战发现'中'太吵了可能还是X穿X这样最好""）：
   ``shot_hit_in_report=True``（默认）→ 三层口径 ``clip_hit_pen``；
   ``False`` → 忽略"中"、退回 ``clip_pen``（「X穿X」），并留一行
   ``drop you_shot reason=hit_in_report_off``（只写日志、不播报）。
   ⛔ ``clip_hit_no_pen``（全中零穿）与空梭分级口径不变。

自检闸：

| 闸 | 用例 |
|---|---|
| a) 默认 True：五中三穿一原样播 | ``test_default_true_keeps_the_three_layer_wording`` |
| b) False：退回「五穿一」+ 日志一行 | ``test_report_off_falls_back_to_pen_only_wording`` |
| c) False 不动"全中零穿"/空梭分级 | ``test_report_off_leaves_all_hit_no_pen_and_empty_clip_untouched`` |
| d) 配置：默认值 / 显式 false / 脏值回落 True | ``test_settings_default_false_string_and_dirty_values`` |
| e) 构造默认 + 插件接线（含启动日志） | ``test_arbiter_and_plugin_wiring`` |
| f) 文档：config.example.toml + README 配置表 | ``test_docs_ship_the_new_key`` |

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import asyncio

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

ARENA = "arena-v237"
WIDE = "test:FireWide237"      # 1.0s / 5 发（三层口径样例：四中一穿）
SLOW = "test:FireSlow237"      # 2.5s / 3 发（全中零穿 / 空梭）
TABLE = {
    WIDE: {"short_reload_s": 1.0, "clip_capacity": 5, "drum": False},
    SLOW: {"short_reload_s": 2.5, "clip_capacity": 3, "drum": False},
}


def _frame(seq, events, *, vehicle, alive=True, mode="battle"):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me={"vehicle": vehicle, "health_ratio": 0.9, "alive": alive},
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判数据端重启）。"""

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v237")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.said: list[str | None] = []

    def _event(self, event_id, payload=None):
        self.event_seq += 1
        return {"seq": self.event_seq, "id": event_id, "ts": 1000.0, "payload": payload or {}}

    def fired(self):
        self.fire_idx += 1
        return self._event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg):
        """``dmg == 0`` = 命中未穿（中）；``dmg > 0`` = 穿。"""
        return self._event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, vehicle=None, alive=True, mode="battle"):
        self.frame_seq += 1
        text = self.arb.observe(
            _frame(self.frame_seq, events, vehicle=vehicle or self.vehicle, alive=alive, mode=mode),
            now,
        )
        self.said.append(text)
        return text

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def speak(self) -> list[str]:
        return [text for text in self.said if text]


def _five_fired_three_hit_one_pen(d) -> str | None:
    """一梭 5 发：3 发未穿 + 1 发穿 620 → 收口那一帧的返回值（deadline = 4.0 + 1.0 + 0.6）。

    v2.45 起「中」= 命中总数（含穿透）→ 这组数据播出来是「五发四中一穿，620。」。
    """
    assert d.step(0.0, [d.fired()], vehicle=WIDE) is None
    assert d.step(0.5, [d.shot(301, 0)], vehicle=WIDE) is None
    assert d.step(1.0, [d.fired()], vehicle=WIDE) is None
    assert d.step(1.5, [d.shot(301, 0)], vehicle=WIDE) is None
    assert d.step(2.0, [d.fired()], vehicle=WIDE) is None
    assert d.step(2.5, [d.shot(301, 0)], vehicle=WIDE) is None
    assert d.step(3.0, [d.fired()], vehicle=WIDE) is None
    assert d.step(4.0, [d.fired()], vehicle=WIDE) is None
    assert d.step(4.2, [d.shot(301, 620)], vehicle=WIDE) is None
    assert d.step(4.5, vehicle=WIDE) is None
    return d.step(4.6, vehicle=WIDE)


# ============================================================ a) 默认 True
def test_default_true_keeps_the_three_layer_wording():
    """默认（``shot_hit_in_report=True``）：5 发 / 3 未穿 + 1 穿 → 「五发四中一穿，620。」"""
    d = _Drive(WIDE)
    assert d.arb.shot_hit_in_report is True
    # v2.69：5 发 4 中 1 穿仍命中低效判据；pen>=1 改用中性数字句。
    assert _five_fired_three_hit_one_pen(d) == "五发四中一穿，620。"
    assert not [line for line in d.lines() if "hit_in_report_off" in line], d.lines()
    speak = [line for line in d.lines() if line.startswith("speak you_shot")]
    assert len(speak) == 1, speak
    assert "fired=5" in speak[0] and "hit=4" in speak[0] and "pen=1" in speak[0], speak


# ============================================================ b) False 退回 X穿X
def test_report_off_falls_back_to_pen_only_wording():
    """``shot_hit_in_report=False``：同一梭只说「五发一穿，620。」—— 且留一行日志。

    ⚠️ 这里故意不重新构造第二梭：``fired`` 的 ``fire_idx`` 与窗口状态都由驱动器推进，
    两次 ``_five_fired_three_hit_one_pen`` 会共用同一台车的开火序列（不是本用例要测的）。
    """
    d = _Drive(WIDE, shot_hit_in_report=False)
    assert d.arb.shot_hit_in_report is False
    said = _five_fired_three_hit_one_pen(d)
    assert said == "五发一穿，620。", said
    hits = [line for line in d.lines() if "reason=hit_in_report_off" in line]
    assert hits, d.lines()
    assert hits[0].startswith("drop you_shot "), hits
    # "中" 被藏掉：这一句里不许出现"中"字（「五穿一」只报两层 —— 发数 / 穿数）
    assert "中" not in said, said


# ============================================================ c) 其余两档不动
def test_report_off_leaves_all_hit_no_pen_and_empty_clip_untouched():
    """关掉「中」**不得**波及 ``clip_hit_no_pen``（全中零穿）与 ``clip_empty_1/2``。"""
    all_hit = _Drive(SLOW, shot_hit_in_report=False)
    for moment in (0.0, 2.5, 5.0):
        assert all_hit.step(moment, [all_hit.fired()]) is None
    assert all_hit.step(5.1, [all_hit.shot(401, 0)]) is None
    assert all_hit.step(5.2, [all_hit.shot(401, 0)]) is None
    assert all_hit.step(5.3, [all_hit.shot(401, 0)]) is None
    assert all_hit.step(6.1) == "三发三中零穿，全跳开了……"

    empty = _Drive(SLOW, shot_hit_in_report=False)
    for moment in (0.0, 2.5, 5.0):
        assert empty.step(moment, [empty.fired()]) is None
    assert empty.step(6.1) == "三发全飞，这梭子白打了。"
    assert not [line for line in empty.lines() if "hit_in_report_off" in line], empty.lines()


# ============================================================ d) 配置解析
def test_settings_default_false_string_and_dirty_values():
    """配置键：默认 True；显式 false（含 ``"false"`` 字符串）→ False；脏值回落 True、不抛异常。"""
    assert settings_mod.DEFAULTS["shot_hit_in_report"] is True
    assert settings_mod.parse_settings({}).shot_hit_in_report is True
    assert settings_mod.parse_settings({"shot_hit_in_report": False}).shot_hit_in_report is False
    assert settings_mod.parse_settings({"shot_hit_in_report": "false"}).shot_hit_in_report is False
    assert settings_mod.parse_settings({"shot_hit_in_report": "no"}).shot_hit_in_report is False
    for dirty in (None, "", "maybe", [], {}, object()):
        assert settings_mod.parse_settings({"shot_hit_in_report": dirty}).shot_hit_in_report is True, dirty


# ============================================================ e) 构造默认 + 插件接线
def test_arbiter_and_plugin_wiring(make_plugin):
    """仲裁器构造默认 True；插件把配置值传进仲裁器，并在启动日志里打出来。"""
    arb = arbiter_mod.Arbiter(min_gap_s=0.0, logger=sdk_stub.RecordingLogger("neko_wot.tests.v237.def"))
    assert arb.shot_hit_in_report is True
    assert arbiter_mod.SHOT_HIT_IN_REPORT is True

    plugin, host = make_plugin({"dry_run": True, "shot_hit_in_report": False})
    asyncio.run(plugin.startup())
    assert plugin._arbiter.shot_hit_in_report is False
    startup = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert startup and "shot_hit=False" in startup[0], startup


# ============================================================ f) 文档
def test_docs_ship_the_new_key():
    """``config.example.toml`` 与配置文档都必须带上这个键（首次初始化就拷它）。

    S5/S2：配置键表在 ``docs/CONFIG_REFERENCE.md``，受击话术示例在
    ``docs/SPEECH_DAMAGE.md``（断言内容一条没改，只换读取目标）。
    """
    from pathlib import Path

    plugin_dir = Path(phrases_mod.PHRASES_PATH).parents[1]
    example = (plugin_dir / "config.example.toml").read_text(encoding="utf-8")
    config_doc = (plugin_dir / "docs" / "CONFIG_REFERENCE.md").read_text(encoding="utf-8")
    speech_doc = (plugin_dir / "docs" / "SPEECH_DAMAGE.md").read_text(encoding="utf-8")
    assert "shot_hit_in_report" in example
    assert "shot_hit_in_report" in config_doc
    # 新两句受击话术也必须出现在话术示例里（文档不许落回旧主语）
    assert "没打穿你。" in speech_doc
