"""v2.60：消费 ``mech_boost``（火箭 / 可充能两支话术）+ 修 ``seq_regress`` 吞开场句。

背景（2026-11-22 真机 + 用户口述）：

* mod 端新增事件 ``mech_boost``，payload 四键 ``{mech, state, source, uses_left}``；
* **BZ-75（神威勇武）火箭 = 限次、不可关**：按一次扣 1（屏上数字 = 剩余），~11 s 自动结束
  ⇒ ``state=off`` 只能读成"助推结束了"，⛔ 一个字都不许说"关/收了"；
* **BZ-79 = 可充能（冷却）、可开关**（``mech = nitro_charge``）⇒ on/off 照实说"开了/收了"；
* 现状缺陷 1：助推**零播报**（v2.20 那两句 ``mode_switched.rocket_*`` 是死代码，没有事件能触发）；
* 现状缺陷 2：``silent_prime reason=seq_regress n=1``（17:20:33）把**新一局第一帧整帧静默**
  → 客户端重开后第一局开场句丢失。

| 行为 | 用例 |
|---|---|
| rocket on（有 / 无 ``uses_left``） | ``test_rocket_on_*`` |
| rocket off 不说"关/收了" | ``test_rocket_off_*`` |
| nitro on / off | ``test_nitro_*`` |
| 未知 mech 静默（只留一行日志） | ``test_unknown_mech_*`` |
| 抖动丢弃（on→on / on→off < 1.5 s） | ``test_jitter_*`` |
| v2.68：间隔够的 on→on 是两次独立按键，不许 same_state 吞 | ``test_two_ons_apart_*`` |
| 同一局同样文本不重复说 | ``test_same_text_*`` |
| seq 回退：新局放行开场 / 局内重放静默 | ``test_seq_regress_*`` |

一句话口径：**只读 mod 已经发出来的事实，说一句中文；认不出来就一个字都不说，
但日志里必须能看出是哪道真闸拦的**（不是含糊的 ``no_text``）。
"""

from __future__ import annotations

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

MECH_BOOST = arbiter_mod.MECH_BOOST_EVENT_ID
ROCKET_ON = "火箭助推开了。"
ROCKET_ENDED = "助推结束了。"
NITRO_ON = "助推开了。"
NITRO_OFF = "助推收了。"


# ------------------------------------------------------------------ 公共设施
class _RecordingLogger:
    """收集仲裁器的决策日志（``_log`` 走 ``logger.info``）。"""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, template: str, *args: object) -> None:
        self.lines.append(template % args if args else template)

    def warning(self, template: str, *args: object) -> None:  # pragma: no cover - 本文件不该用它
        self.lines.append("WARN " + (template % args if args else template))


def _event(seq: int, event_id: str, payload: dict | None = None, ts: float = 1000.0) -> dict:
    return {"seq": seq, "id": event_id, "ts": ts, "payload": payload or {}}


def _boost(seq: int, mech: str, state: str, uses_left: object = None) -> dict:
    return _event(seq, MECH_BOOST, {"mech": mech, "state": state, "uses_left": uses_left})


def _frame(
    events: tuple[dict, ...] = (),
    *,
    mode: str = "battle",
    arena: str = "arena-1",
    seq: int = 1,
    me: dict | None = None,
) -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=arena,
        me={"vehicle_name": "WZ-219", "health_ratio": 0.8} if me is None else me,
        events=tuple(events),
    )


def _arb(log: _RecordingLogger, **kwargs: object):
    """助推默认是开的（生产默认 ``settings.DEFAULTS["mech_switch_enabled"] = True``）。"""
    options: dict[str, object] = {"min_gap_s": 0.0, "mech_switch_enabled": True, "logger": log}
    options.update(kwargs)
    return arbiter_mod.Arbiter(**options)


def _drops(log: _RecordingLogger) -> list[str]:
    return [line for line in log.lines if line.startswith("drop ")]


def _speaks(log: _RecordingLogger) -> list[str]:
    return [line for line in log.lines if line.startswith("speak ")]


@pytest.fixture
def log() -> _RecordingLogger:
    return _RecordingLogger()


# ============================================================ rocket（限次、不可关）
def test_rocket_on_with_uses_left_appends_the_remaining_count(log):
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, "rocket", "on", 3)]), 0.0) == "火箭助推开了，还剩 3 次。"
    assert arb.observe(_frame([_boost(2, "rocket", "off")], seq=2), 12.0) == ROCKET_ENDED
    # 第二条命里再按：剩余次数照实念（这会得到一句**新**文本，不该被去重吞掉）
    assert arb.observe(_frame([_boost(3, "rocket", "on", 2)], seq=3), 20.0) == (
        "火箭助推开了，还剩 2 次。"
    )


def test_rocket_on_without_uses_left_never_invents_a_count(log):
    """``uses_left`` 缺失 / None / 脏值 → 只说"开了"，⛔ 绝不补一个 0 或默认次数。"""
    for index, bad in enumerate((None, -1, True, "3", 2.5), start=1):
        arb = _arb(log)
        text = arb.observe(_frame([_boost(index, "rocket", "on", bad)]), 0.0)
        assert text == ROCKET_ON, (bad, text)


def test_rocket_off_only_says_it_ended(log):
    """⛔ 这车关不掉：``off`` 句里一个字都不许出现"关"或"收"。"""
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, "rocket", "on", 1)]), 0.0) == "火箭助推开了，还剩 1 次。"
    text = arb.observe(_frame([_boost(2, "rocket", "off")], seq=2), 11.0)

    assert text == ROCKET_ENDED
    assert "关" not in text and "收" not in text, text
    # 整档都不许回流这两类说法（不只这一句）
    for line in phrases_mod.PHRASE_BOOK.lines(MECH_BOOST, "rocket_off"):
        assert "关" not in line and "收" not in line, line


def test_the_dead_mode_switched_rocket_off_is_also_the_auto_end_wording():
    """v2.20 那对死代码里 ``rocket_off`` 的旧文「助推收了。」一并退役 —— 口径只有一条。

    ⚠️ 「助推收了。」作为 **nitro_charge 的 off 档**仍然合法存在（可充能车真的能关），
    所以这里只锁"**rocket 支**的 off 档不许是它"，不是"全表不许出现这五个字"。
    """
    retired = "助推收了。"
    assert phrases_mod.PHRASE_BOOK.lines("mode_switched", "rocket_off") == (ROCKET_ENDED,)
    assert phrases_mod.PHRASE_BOOK.lines(MECH_BOOST, "rocket_off") == (ROCKET_ENDED,)
    # 可充能那支保留"关了"的说法（它真的能关）
    assert phrases_mod.PHRASE_BOOK.lines(MECH_BOOST, "nitro_off") == (retired,)


# ============================================================ nitro_charge（可充能、可开关）
def test_nitro_on_and_off_follow_the_switch(log):
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, "nitro_charge", "on")]), 0.0) == NITRO_ON
    assert arb.observe(_frame([_boost(2, "nitro_charge", "off")], seq=2), 6.0) == NITRO_OFF


def test_nitro_never_borrows_the_rocket_remaining_count(log):
    """可充能没有"次数"这一维：payload 里带了 ``uses_left`` 也**不许**念出来。"""
    arb = _arb(log)
    text = arb.observe(_frame([_boost(1, "nitro_charge", "on", 2)]), 0.0)

    assert text == NITRO_ON
    assert "次" not in text


# ============================================================ 未知 / 脏 payload → 静默
def test_unknown_mech_stays_silent_with_exactly_one_log_line(log):
    arb = _arb(log)

    assert arb.observe(_frame([_boost(1, "eaf", "on", 1)]), 0.0) is None
    assert _speaks(log) == []
    drops = _drops(log)
    assert drops == [f"drop {MECH_BOOST} reason=unknown_mech(eaf)"], drops


def test_unknown_state_is_silent_instead_of_guessing(log):
    arb = _arb(log)

    assert arb.observe(_frame([_boost(1, "rocket", "toggled", 1)]), 0.0) is None
    assert _drops(log) == [f"drop {MECH_BOOST} reason=bad_state(toggled)"], _drops(log)

    # 布尔 state 不是协议形状（会被白名单当数字丢掉）→ 同样闭嘴，不许念成"开了"
    assert arb.observe(_frame([_boost(2, "rocket", True, 1)], seq=2), 10.0) is None
    assert _drops(log)[-1] == f"drop {MECH_BOOST} reason=bad_state(?)", _drops(log)


def test_mech_and_state_are_matched_case_and_space_insensitive(log):
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, " Rocket ", " ON ", 2)]), 0.0) == (
        "火箭助推开了，还剩 2 次。"
    )


def test_the_mech_switch_toggle_also_silences_the_boost(log):
    """复用 v2.20 的机制开关（⛔ 不新增配置键）：关掉 = 连候选都不渲染。"""
    arb = _arb(log, mech_switch_enabled=False)

    assert arb.observe(_frame([_boost(1, "rocket", "on", 1)]), 0.0) is None
    assert _drops(log) == [f"drop {MECH_BOOST} reason=mech_switch_off"], _drops(log)


# ============================================================ 防抖 / 去重
def test_jitter_between_two_ons_is_dropped(log):
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, "nitro_charge", "on")]), 0.0) == NITRO_ON

    # 0.4 s 后的第二条 on：同向 + 落在 1.5 s 抖动窗内 → 丢（不念第二遍）
    assert arb.observe(_frame([_boost(2, "nitro_charge", "on")], seq=2), 0.4) is None
    assert _drops(log) == [f"drop {MECH_BOOST} reason=jitter(剩1.1s)"], _drops(log)


def test_short_on_off_flip_is_dropped_and_a_real_one_passes(log):
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, "nitro_charge", "on")]), 0.0) == NITRO_ON

    # on → off 只隔 0.8 s：抖动 → 丢（这一下来不及真的关掉，日志里能看见还剩多久）
    assert arb.observe(_frame([_boost(2, "nitro_charge", "off")], seq=2), 0.8) is None
    assert _drops(log)[-1].startswith(f"drop {MECH_BOOST} reason=jitter(剩0.7s)"), _drops(log)

    # 1.5 s 之后真的关了 → 照常念
    assert arb.observe(_frame([_boost(3, "nitro_charge", "off")], seq=3), 3.0) == NITRO_OFF


def test_two_ons_apart_are_two_independent_presses(log):
    """v2.68：间隔过了 1.5s 抖动窗 → ``on → on`` 是**两次独立按键**，不许 same_state 吞。

    真机依据（BZ-75 一局 6 次神威勇武）：旧 ``same_state`` 让第 2~6 次零播报；
    现在只保留抖动窗 + 同文本去重，限次车的 ``uses_left`` 每按一次都会变。
    """
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, "rocket", "on", 6)]), 0.0) == "火箭助推开了，还剩 6 次。"

    assert arb.observe(_frame([_boost(2, "rocket", "on", 5)], seq=2), 9.0) == (
        "火箭助推开了，还剩 5 次。"
    )
    assert _drops(log) == [], _drops(log)


def test_same_text_is_not_repeated_in_one_battle_and_resets_next_battle(log):
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, "rocket", "on", 2)]), 0.0) == "火箭助推开了，还剩 2 次。"
    assert arb.observe(_frame([_boost(2, "rocket", "off")], seq=2), 11.0) == ROCKET_ENDED
    # 第二次按（还剩 1 次）→ 新文本，照说
    assert arb.observe(_frame([_boost(3, "rocket", "on", 1)], seq=3), 22.0) == (
        "火箭助推开了，还剩 1 次。"
    )
    # 又一次自动结束：文本与这一局第一句完全相同 → 同一局同样文本不重复说
    assert arb.observe(_frame([_boost(4, "rocket", "off")], seq=4), 33.0) is None
    assert _drops(log)[-1] == f"drop {MECH_BOOST} reason=repeated_text", _drops(log)

    # 换局：同文本去重归零 —— 同一句「助推结束了。」在新一局里必须能再说
    assert arb.observe(_frame([_boost(5, "rocket", "on", 1)], seq=5, arena="arena-2"), 60.0) == (
        "火箭助推开了，还剩 1 次。"
    )
    assert arb.observe(_frame([_boost(6, "rocket", "off")], seq=6, arena="arena-2"), 71.0) == ROCKET_ENDED


def test_boost_state_and_texts_reset_when_the_battle_changes(log):
    arb = _arb(log)
    assert arb.observe(_frame([_boost(1, "nitro_charge", "on")]), 0.0) == NITRO_ON

    # 新一局第一按就是 on（上一局留下的 state=on 不许把它当重复）
    assert arb.observe(_frame([_boost(2, "nitro_charge", "on")], seq=2, arena="arena-9"), 30.0) == NITRO_ON


# ============================================================ 接线 / 白名单
def test_payload_whitelist_allows_state_and_uses_left_but_not_source():
    allowed = arbiter_mod._allowed_payload(
        {"mech": "rocket", "state": "on", "uses_left": 2, "source": "player", "attacker": "enemy"}
    )

    assert allowed == {"mech": "rocket", "state": "on", "uses_left": 2}, allowed


def test_boost_is_a_first_class_event_with_its_own_tier_table():
    assert arbiter_mod.EVENT_LEVELS[MECH_BOOST] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.PRIORITY[MECH_BOOST] == arbiter_mod.PRIORITY["mode_switched"]
    # 不做时间防抖（0.0 = 只看自己的 1.5 s 抖动窗）+ 不占机制话术的单局 6 句额度
    assert arbiter_mod.TYPE_COOLDOWN_S[MECH_BOOST] == 0.0
    assert MECH_BOOST not in arbiter_mod.DERIVED_EVENT_IDS
    assert phrases_mod.PHRASE_BOOK.tiers(MECH_BOOST) == (
        "rocket_on",
        "rocket_on_uses",
        "rocket_off",
        "nitro_on",
        "nitro_off",
    )


# ============================================================ seq_regress：新局放行 / 局内静默
def test_seq_regress_on_a_new_battle_first_frame_keeps_the_opening_line(log):
    """真机 17:20:33 那一帧：客户端重开 → seq 从 1 重来 + 新一局 ``battle_start``。

    旧行为是 ``silent_prime reason=seq_regress`` 把整帧吞掉，开场句一个音都没有。
    现在：换基线、**照常出开场句**，窗口里残留的上一局 ``you_died`` 一个字都不重播。
    """
    arb = _arb(log)
    arb.prime(_frame([_event(11, "battle_start")], seq=11))
    assert arb.observe(_frame([_event(20, "you_killed")], seq=20), 10.0) is not None
    # 客户端重开：先回到不在战斗里（battle True → False）
    assert arb.observe(_frame([], mode="hangar", seq=21), 20.0) is None

    text = arb.observe(
        _frame([_event(18, "you_died", {"deaths": 2}), _event(1, "battle_start", {"vehicle": "WZ-219"})], seq=1),
        30.0,
    )

    assert text is not None, "新一局的开场句又被 seq_regress 吞了"
    assert "开打了" in text, text
    assert "被击毁" not in text, f"上一局的残留 you_died 被重放了：{text!r}"
    assert any("new_battle reason=seq_regress" in line for line in log.lines), log.lines


def test_seq_regress_inside_the_same_battle_stays_silent(log):
    """同一局内的 seq 回退/重放**继续静默**（防重放能力不许丢）。"""
    arb = _arb(log)
    arb.prime(_frame([_event(11, "battle_start")], seq=11))
    assert arb.observe(_frame([_event(20, "you_killed")], seq=20), 10.0) is not None

    # battle 一直 True、窗口里也没有 battle_start → 只能当"同一局的老事件重放"
    assert arb.observe(
        _frame([_event(1, "you_died", {"deaths": 1}), _event(2, "battle_end")], seq=21), 60.0
    ) is None
    assert any("silent_prime reason=seq_regress" in line for line in log.lines), log.lines
    assert not any("new_battle reason=seq_regress" in line for line in log.lines), log.lines


def test_a_battle_start_event_alone_recognises_the_new_battle(log):
    """没看见 hangar 帧也认得出新一局：这一帧带了 ``battle_start`` 就够。"""
    arb = _arb(log)
    arb.prime(_frame([_event(11, "battle_start")], seq=11))
    assert arb.observe(_frame([_event(20, "you_killed")], seq=20), 10.0) is not None

    text = arb.observe(_frame([_event(1, "battle_start")], seq=1), 60.0)

    assert text is not None and "开打了" in text, text
    # 残留事件同样不重播（这里没有 battle_start 之外的残留，只锁"没有第二句"）
    assert arb.observe(_frame([_event(1, "battle_start")], seq=2), 61.0) is None


def test_normal_events_keep_working_right_after_the_new_battle_frame(log):
    """换基线之后不许"连着几帧都判回退"：新序列的事件必须立刻能说。"""
    arb = _arb(log)
    arb.prime(_frame([_event(11, "battle_start")], seq=11))
    assert arb.observe(_frame([_event(20, "you_killed")], seq=20), 10.0) is not None
    assert arb.observe(_frame([], mode="hangar", seq=21), 20.0) is None
    assert arb.observe(_frame([_event(1, "battle_start")], seq=1), 30.0) is not None

    text = arb.observe(_frame([_event(1, "battle_start"), _event(2, "you_killed")], seq=2), 40.0)

    assert text == "击毁一台。{MASTER_NAME}，这一局第 1 个。", text
    assert not any("silent_prime" in line for line in log.lines), log.lines
