"""v2.33：我造成的伤害实时播报（mod v1.53 ``you_shot``，一梭子合并成一句）。

用户 2026-11-08 23:40 现场拍板的三条口径，就是本文件的三个主题：

1. **实时、不许累计**（"伤害不能累计播报，这样就失去了实时的意义"）：
   每一梭打完就说，不做里程碑、不做"累计到 N 千"——被全局间隔挡住时**直接丢**
   （不排队：排到 2 秒后那句就过时了）。
   ⚠️ v2.73 起 ``you_shot`` **有 20 秒同类冷却**（用户 2026-11-28 拍板：黑岩局
   6 分 47 秒说了 21 段）；本文件验的是"分梭 / 合并 / 一梭一句"，所以驱动里把
   **这一条**冷却归零，20 秒闸与比例门槛的用例见 ``test_companion_v273_you_shot_throttle.py``。
2. **一梭子合并**（"针对弹夹、连发炮应该把一次连续射击的结果收集完再播报"）：
   同一 ``victim_id`` 的连续命中间隔 < :data:`arbiter.BURST_GAP_S` 算同一梭，
   静默满 ``BURST_GAP_S``（实测取值 **1.0 秒**；弹夹/连发炮相邻发间隔实测 0.3~0.6s）
   才出口；不同 victim 各自独立缓存、互不吞并。
3. **优先级**：``you_killed``(30) > ``you_shot``(26) > ``reload_detail``(11)
   —— "比装填播报高、比击毁播报低"。

自检闸（a~j）：

| 闸 | 用例 |
|---|---|
| a) 单发：静默 1.0s 后恰好一句 | ``test_single_shot_speaks_once_after_the_burst_gap`` |
| b) 三连发 368/143/143（0.4s 间隔）→ 只 1 句、合计 654、n=3 | ``test_three_shot_burst_becomes_a_single_line`` |
| c) 两发间隔 1.5s → 2 句 | ``test_shots_farther_apart_than_the_gap_are_two_lines`` |
| d) 两个 victim 交错 → 各自一句，互不吞并 | ``test_two_victims_keep_separate_bursts`` |
| e) ``you_killed`` 与 ``you_shot`` 同 tick → 只说击毁 | ``test_you_killed_from_the_same_tick_discards_the_damage_line`` |
| f) 伤害 vs 装填：伤害先出；装填下一轮照说 | ``test_damage_outranks_reload_detail_in_the_same_frame`` |
| g) 观战 / 死亡 / 回放 → 零输出 | ``test_dead_and_non_battle_phases_drop_the_burst`` / ``test_replay_shaped_frames_say_nothing`` |
| h) 脏 payload 一律丢弃、不崩 | ``test_dirty_payloads_are_dropped_without_crashing`` |
| i) 换局 / 实时语义（不排队） | ``test_new_battle_clears_a_half_finished_burst`` / ``test_a_blocked_damage_line_is_dropped_not_queued`` |
| j) 表 / 话术 / 文档 | ``test_tables_pin_the_burst_gap_priority_and_cooldowns`` / ``test_phrases_are_shipped_short_and_compliant`` / ``test_readme_documents_v233`` |

⚠️ 时间只用 ``observe(frame, now)`` 传进去的（单调）时刻：写端每发一条、读端按
``BURST_GAP_S`` 合梭，没有任何墙钟睡眠、没有事件回调里的阻塞。
"""

from __future__ import annotations

import re

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

ARENA = "arena-v233"
TEXT_FULL = "装满了。"
_MISSING = object()

# 话术口径（任务书）：单发 / 一梭
SINGLE_TEXT = "打了 {dmg}。"
BURST_TEXT = "连中 {n} 发，打了 {total}。"


# ------------------------------------------------------------------ 造帧/驱动
def _frame(seq, events=(), *, alive=True, mode="battle", arena_id=ARENA, gun=_MISSING):
    me = {"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": alive}
    if gun is not _MISSING:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena_id,
        me=me,
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


def _shot(event_seq, victim, dmg, *, gun=1):
    """写端一条 ``you_shot``（每发一条；同值连发也是多条不同 seq）。"""
    return {
        "seq": event_seq,
        "id": "you_shot",
        "ts": 1000.0,
        "payload": {"victim_id": victim, "dmg": dmg, "gun": gun, "src": "onVehicleHit"},
    }


def _gun(clip_now, clip_size=3, *, reloading=False):
    return {
        "shell_type": "AP",
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": True,
        "next_eta": 1.5,
        "reloading": reloading,
    }


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion233")
    kwargs.setdefault("min_gap_s", 0.0)
    # v2.73：本文件验"分梭 / 合并 / 一梭一句"的口径，``you_shot`` 的 **20 秒密度闸**
    # 另有 ``tests/test_companion_v273_you_shot_throttle.py``。这里把这条同类冷却归零
    # （只归零这一条，其余冷却表原样合并）—— 否则 20 秒内的第二梭会被新闸挡掉，
    # 本文件所有"两句/两梭"断言都会变成在测新闸而不是在测分梭。
    kwargs.setdefault(
        "type_cooldown_s",
        {**arbiter_mod.TYPE_COOLDOWN_S, arbiter_mod.YOU_SHOT_EVENT_ID: 0.0},
    )
    return arbiter_mod.Arbiter(logger=logger, **kwargs), logger


def _lines(logger) -> list[str]:
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


class _Drive:
    """按顺序喂帧的小驱动器：帧 seq / 事件 seq 各自递增（否则 ``_emit`` 的
    ``you_shot@frame.seq`` 去重会把同一帧号上的第二条伤害句吞掉）。"""

    def __init__(self, **kwargs) -> None:
        self.arb, self.log = _arb(**kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.said: list[str | None] = []

    def step(self, now, shots=(), *, events=(), **frame_kw):
        self.frame_seq += 1
        fresh = []
        for victim, dmg in shots:
            self.event_seq += 1
            fresh.append(_shot(self.event_seq, victim, dmg))
        fresh.extend(events)
        text = self.arb.observe(_frame(self.frame_seq, fresh, **frame_kw), now)
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]


# ============================================================ a) 单发
def test_single_shot_speaks_once_after_the_burst_gap():
    """一发 368：**当场不说**，静默满 ``BURST_GAP_S``（1.0 秒）后恰好一句「打了 368。」。"""
    d = _Drive()
    assert d.step(0.0, [(101, 368)]) is None          # 收进缓存
    assert d.step(0.9) is None                        # 还没静默满
    assert d.step(1.0) == "打了 368。"                # 静默满 → 出口
    assert d.step(1.25) is None                       # 不会重复
    assert d.step(5.0) is None
    assert d.speak() == ["打了 368。"]
    assert d.arb._shot_bursts == {} and not d.arb._shot_done


# ============================================================ b) 三连发合一句
def test_three_shot_burst_becomes_a_single_line():
    """368 / 143 / 143（间隔 0.4s）→ **只 1 句**：连中 3 发，打了 654。"""
    d = _Drive()
    assert d.step(0.0, [(201, 368)]) is None
    assert d.step(0.4, [(201, 143)]) is None
    assert d.step(0.8, [(201, 143)]) is None
    assert d.step(1.2) is None                        # 0.8 + 0.4，还在一梭里
    assert d.step(1.6) is None                        # 0.8 + 0.8，仍然不到 1.0
    assert d.step(1.8) == "连中 3 发，打了 654。"      # 0.8 + 1.0 → 一梭打完
    assert d.step(2.0) is None
    assert d.speak() == ["连中 3 发，打了 654。"]
    speak = [line for line in _lines(d.log) if line.startswith("speak you_shot ")]
    assert len(speak) == 1, speak
    assert "victim=201" in speak[0] and "shots=3" in speak[0] and "total=654" in speak[0], speak


# ============================================================ c) 间隔 > gap → 两句
def test_shots_farther_apart_than_the_gap_are_two_lines():
    """两发间隔 1.5s > 1.0s → 各算一梭，**两句**（各自单发）。"""
    d = _Drive()
    assert d.step(0.0, [(301, 368)]) is None
    # 第二发到来时，第一发的静默期已经够了 → 第一梭先出口，这一发开新梭
    assert d.step(1.5, [(301, 143)]) == "打了 368。"
    assert d.step(2.5) == "打了 143。"
    assert d.speak() == ["打了 368。", "打了 143。"]


# ============================================================ d) 不同 victim 互不吞并
def test_two_victims_keep_separate_bursts():
    """两个 victim 交错（间隔 0.4s）→ **各自一句**，互不吞并、互不合并。"""
    d = _Drive()
    assert d.step(0.0, [(401, 100)]) is None
    assert d.step(0.4, [(402, 200)]) is None
    assert d.step(0.8, [(401, 50)]) is None
    assert d.step(1.2, [(402, 60)]) is None
    assert d.step(1.6) is None
    assert d.step(1.8) == "连中 2 发，打了 150。"      # victim 401：0.8 + 1.0
    assert d.step(2.0) is None
    assert d.step(2.2) == "连中 2 发，打了 260。"      # victim 402：1.2 + 1.0
    assert d.speak() == ["连中 2 发，打了 150。", "连中 2 发，打了 260。"]


# ============================================================ e) 击毁优先
def test_you_killed_from_the_same_tick_discards_the_damage_line():
    """``you_killed`` 与 ``you_shot`` 同 tick → 只说击毁，伤害那句**丢弃**（不排队）。"""
    d = _Drive()
    assert d.step(0.0, [(501, 368)]) is None
    # 静默满的那一刻正好也挨了击毁：v2.68 起击杀是 critical，跨档压 warning 的伤害句
    kill = {"seq": 900, "id": "you_killed", "ts": 1000.0, "payload": {}}
    said = d.step(1.0, events=(kill,))
    assert said is not None and "击毁" in said, said
    assert "打了" not in said, said
    assert d.arb.last_cue is not None and d.arb.last_cue.event_id == "you_killed"
    drops = [line for line in _lines(d.log) if line.startswith("drop you_shot ")]
    assert any("level_lost_to_critical" in line for line in drops), drops
    # 后面也不会补一句（没进队列）
    assert d.step(2.0) is None
    assert not [text for text in d.speak() if "打了" in text]


# ============================================================ f) 伤害 vs 装填
def test_damage_outranks_reload_detail_in_the_same_frame():
    """同一窗口内伤害与装填都成立 → **伤害先出**；装填下一轮照样说。"""
    d = _Drive()
    # 建两条基线：鼓里有 2 发（等下要 2→3 的"鼓补满"边沿）
    assert d.step(0.0, [(601, 500)], gun=_gun(2)) is None
    # 静默满的那一帧同时出现 drum_full 边沿：warning 档内 26 > 11 → 伤害赢，装填让位
    said = d.step(1.0, gun=_gun(3, reloading=True))
    assert said == "打了 500。", said
    drops = [line for line in _lines(d.log) if line.startswith("drop reload_detail ")]
    assert any("same_tier_lost_to_you_shot" in line for line in drops), drops
    # 装填只是"这一帧让位"，不是坏了：再走一轮 2→3，它就说得出来
    assert d.step(2.0, gun=_gun(2)) is None
    assert d.step(3.0, gun=_gun(3, reloading=True)) == TEXT_FULL


# ============================================================ g) 观战 / 死亡 / 回放
@pytest.mark.parametrize(("mode", "alive"), [("dead", False), ("result", True), ("garage", True)])
def test_dead_and_non_battle_phases_drop_the_burst(mode, alive):
    """死亡 / 结算 / 车库（``_own_state_gate`` 任意一条不成立）→ 攒好的梭**丢掉**。"""
    d = _Drive()
    assert d.step(0.0, [(701, 368)]) is None
    assert d.step(1.0, mode=mode, alive=alive) is None
    assert d.step(2.5, mode=mode, alive=alive) is None
    assert d.speak() == []
    assert not d.arb._shot_bursts and not d.arb._shot_done
    drops = [line for line in _lines(d.log) if "reason=own_state_gate" in line]
    assert drops, _lines(d.log)


def test_replay_shaped_frames_say_nothing():
    """回放：写端**不发货** ``you_shot`` → 伤害链一句都没有（也不许拿别的字段凑）。

    回放帧的形状与真局同形（``mode="battle"``、只有别的历史事件），所以这里逐帧喂
    "有受击历史、但没有 you_shot 的战斗帧"：别的句子照旧，但 ``speak you_shot`` 一行都不许有。
    """
    d = _Drive()
    history = [
        {"seq": 1, "id": "you_damaged", "ts": 1000.0, "payload": {"health": 900, "max_health": 1900}},
        {"seq": 2, "id": "you_hit", "ts": 1000.0, "payload": {}},
    ]
    for index, now in enumerate((0.0, 1.0, 2.0, 3.0)):
        events = tuple(dict(event, seq=event["seq"] + index * 10) for event in history)
        d.step(now, events=events)
    assert not [line for line in _lines(d.log) if line.startswith("speak you_shot")]
    assert not [text for text in d.speak() if "打了" in text], d.speak()
    assert not d.arb._shot_bursts and not d.arb._shot_done


# ============================================================ h) 脏 payload
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"dmg": 368},                       # 缺 victim_id
        {"victim_id": 801},                 # 缺 dmg
        {"victim_id": 801, "dmg": 0},       # dmg 非正
        {"victim_id": 801, "dmg": -5},
        {"victim_id": 801, "dmg": "368"},   # 类型不对
        {"victim_id": 801, "dmg": True},    # bool 不是数字
        {"victim_id": "801", "dmg": 368},   # victim_id 类型不对
        {"victim_id": None, "dmg": 368},
        [],                                 # 整个 payload 都不是 dict
    ],
)
def test_dirty_payloads_are_dropped_without_crashing(payload):
    """读端义务：``victim_id`` 缺失 / ``dmg`` 非正整数 → **丢弃**（不猜、不崩、不说话）。"""
    d = _Drive()
    event = {"seq": 1, "id": "you_shot", "ts": 1000.0, "payload": payload}
    assert d.step(0.0, events=(event,)) is None
    assert d.step(1.0) is None
    assert d.step(2.0) is None
    assert d.speak() == []
    drops = [line for line in _lines(d.log) if line.startswith("drop you_shot reason=bad_payload")]
    assert drops, _lines(d.log)


# ============================================================ i) 换局 / 不排队
def test_new_battle_clears_a_half_finished_burst():
    """换局（``arena_id`` 变）：上一局攒了一半的梭不许带进新一局（不合成假战果）。"""
    d = _Drive()
    assert d.step(0.0, [(901, 368)]) is None
    assert d.step(1.0, arena_id=f"{ARENA}-next") is None   # 换局 → 缓存清零
    assert d.step(2.0, arena_id=f"{ARENA}-next") is None
    assert d.speak() == []


def test_a_blocked_damage_line_is_dropped_not_queued():
    """被全局最小间隔挡住 → **直接丢**（实时语义：不排队补说一句过时的伤害）。

    这一条同时钉住"不许累计"的反面：被丢掉的伤害**不会**攒进下一句。
    """
    d = _Drive(min_gap_s=2.0)
    kill = {"seq": 1, "id": "you_killed", "ts": 1000.0, "payload": {}}
    assert d.step(0.0, events=(kill,)) is not None       # t=0 先说击毁
    assert d.step(0.1, [(1001, 368)]) is None            # 收进缓存
    assert d.step(1.1) is None                           # 静默满，但 min_gap(2.0) 还没到 → 丢
    assert d.step(3.0) is None                           # 间隔过了也**不补说**
    assert d.step(4.0) is None
    assert not [text for text in d.speak() if "打了" in text]
    assert not d.arb._queue, d.arb._queue


# ============================================================ j) 表 / 话术 / 文档
def test_tables_pin_the_burst_gap_priority_and_cooldowns():
    """常量与表：BURST_GAP_S=1.0；warning 档；档内 you_killed > you_shot > reload_detail；
    v2.73 起**同类 20 秒**（用户 2026-11-28 拍板）；不排队、不插队（不新造一套队列）。"""
    assert arbiter_mod.BURST_GAP_S == 1.0
    assert arbiter_mod.YOU_SHOT_EVENT_ID == "you_shot"
    assert arbiter_mod.EVENT_LEVELS[arbiter_mod.YOU_SHOT_EVENT_ID] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.YOU_SHOT_EVENT_ID in arbiter_mod.PRIORITY
    assert arbiter_mod.YOU_SHOT_EVENT_ID in arbiter_mod.DERIVED_EVENT_IDS

    priority = arbiter_mod.PRIORITY
    assert priority["you_killed"] > priority["you_shot"] > priority["reload_detail"]
    assert priority["you_shot"] == 26, "档内位次变了等于改了排序口径"

    # v2.73：**同类 20 秒**（用户 2026-11-28 拍板：黑岩局 6 分 47 秒说了 21 段）。
    # 密度闸 = 20 秒同类冷却 + 比例门槛（`YOU_SHOT_ALPHA_RATIO`，见 v273 用例）。
    assert arbiter_mod.DERIVED_COOLDOWN_S[arbiter_mod.YOU_SHOT_EVENT_ID] == 20.0
    assert arbiter_mod.YOU_SHOT_EVENT_ID not in arbiter_mod.TYPE_COOLDOWN_S
    # 不排队（过时的伤害没有价值） / 不抢间隔 / 不是派生 cooldown 之外的第二套队列
    assert arbiter_mod.YOU_SHOT_EVENT_ID not in arbiter_mod.DEFERRABLE
    assert arbiter_mod.YOU_SHOT_EVENT_ID not in arbiter_mod.GAP_BYPASS
    assert arbiter_mod.YOU_SHOT_EVENT_ID not in arbiter_mod.QUOTA_EVENT_IDS
    assert arbiter_mod.YOU_SHOT_EVENT_ID not in arbiter_mod.TEAM_EVENT_IDS


def test_phrases_are_shipped_short_and_compliant():
    """话术：单发/一梭两档，逐字锁定；零多余数字、不过 14 汉字、过 ENEMY / JARGON 闸。"""
    single = phrases_mod.PHRASE_BOOK.lines("you_shot", "single")
    burst = phrases_mod.PHRASE_BOOK.lines("you_shot", "burst")
    assert single == (SINGLE_TEXT,)
    assert burst == (BURST_TEXT,)
    assert single == phrases_mod.DEFAULT_PHRASES["you_shot"]["single"]
    assert burst == phrases_mod.DEFAULT_PHRASES["you_shot"]["burst"]

    samples = [single[0].format(dmg=368), single[0].format(dmg=143), burst[0].format(n=2, total=143)]
    for text in samples:
        # "≤14 字"按汉字计：数字/空格/标点不算"字"（"连中 3 发，打了 654。" 的汉字是 5 个）
        cjk = re.sub(r"[^\u4e00-\u9fff]", "", text)
        assert len(cjk) <= 14, (text, cjk)
        assert len(text) <= 20, text
        assert not arbiter_mod.preach_is_forbidden(text), text
        assert arbiter_mod.preach_jargon_hits(text) == frozenset(), text
        for banned in ("敌人", "敌方", "对面", "位置", "距离", "建议", "弹种", "血量", "米"):
            assert banned not in text, (banned, text)

    # 占位符只有该有的那几个（多一个数字 = 多说了一句事实）
    assert re.sub(r"\{[a-z_]+\}", "", single[0]).find("{") == -1
    assert set(re.findall(r"\{([a-z_]+)\}", single[0])) == {"dmg"}
    assert set(re.findall(r"\{([a-z_]+)\}", burst[0])) == {"n", "total"}
    for template in (single[0], burst[0]):
        assert re.search(r"[0-9]", template) is None, template


def test_readme_documents_v233():
    """行为变化必须写进话术表 + 版本记录。

    S5：README 拆分后，正文在 ``docs/SPEECH_DAMAGE.md``、版本行在 ``docs/CHANGELOG_DETAIL.md``
    （断言内容一条没改，只换读取目标）。
    """
    from pathlib import Path

    docs_dir = Path(phrases_mod.PHRASES_PATH).parents[1] / "docs"
    damage_doc = (docs_dir / "SPEECH_DAMAGE.md").read_text(encoding="utf-8")
    changelog = (docs_dir / "CHANGELOG_DETAIL.md").read_text(encoding="utf-8")
    assert "| v2.33 |" in changelog, "版本记录缺 v2.33"
    assert "you_shot" in damage_doc
    assert "打了 {dmg}。" in damage_doc
    assert "连中 {n} 发，打了 {total}。" in damage_doc
