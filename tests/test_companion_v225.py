"""v2.25 / M4：装填细分（自动装填机 / 弹鼓）—— 只读 ``me.gun``，向后兼容。

数据源（mod v1.45 定死的只读字段，**字段名不许改**）::

    state.me.gun = {
      "shell_type": "AP"/"APCR"/"HE"/"HEAT"/"HESH"（读不到 null）,
      "clip_now":   int（鼓内已装发数，读不到 null）,
      "clip_size":  int（鼓容量，读不到 null）,
      "autoreloader": bool,
      "next_eta":   float（下一发装填剩余秒，>0 表示正在装）,
      "etas":       [float, ...] 或 null（autoreloader 专用，每发还要多久）,
      "reloading":  bool
    }

口径（任务书 M4；v2.28 起文案改事实型、并新增三档「开火打断装填」，见
``test_companion_v228.py``）：

| 档位 | 触发（边沿） | 话术 |
|---|---|---|
| T1 ``last_round`` | ``clip_size >= 2`` 且 ``clip_now`` 从 >1 掉到 ==1 | 最后一发。 |
| T2 ``drum_empty`` | 自动装填机、``clip_now == 0`` 且 ``reloading``（状态锁存：允许 reloading 晚一帧出现） | 弹鼓空了。 |
| T3 ``drum_full`` | ``clip_now`` 从 < ``clip_size`` 到 == ``clip_size``（一个周期一次） | 装满了。 |
| T4 ``shell_swap`` | ``shell_type`` 变化且 ``reloading`` | 换弹种，重新装。 |

硬约束（每条都有用例）：

* 只有 ``me.gun`` 存在、且（``autoreloader`` 为 true 或 ``clip_size >= 2``）才可能出声；
  普通单发车一声不出。
* v2.30：单局句数上限已取消（``_reload_lines_used`` 只统计）；七档共用一条 10 秒冷却，
  冷却内高 rank 档位可插队；死亡后一律静默（复用 ``_own_state_gate``）。
* 观战/回放：只读 ``me.gun``（自己车），绝不读敌方；不另认 replay 标志。
* 老版本 mod 没有 ``me.gun`` → 整块静默，最多首次一行 INFO，**不许每帧刷 warning**。
* 「开火打断装填」自 v2.28 起已接上（读 mod v1.49 的 ``drum`` / ``boost_ready``），
  三档与这四档共用同一张额度表 —— 判据与文案在 ``test_companion_v228.py`` 里。

自检闸对照：``a`` 完整序列 / ``b`` 向后兼容 / ``c`` 限流 / ``d`` 死亡 / ``e`` 单发车 /
``f`` 换弹种 / ``g`` 配置与接线 / ``h`` 话术与表。
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

TEXT_LAST = "最后一发。"
TEXT_EMPTY = "弹鼓空了。"
TEXT_FULL = "装满了。"
TEXT_SWAP = "换弹种，重新装。"
ARENA = "arena-v225"

_MISSING = object()


# ------------------------------------------------------------------ 造帧
def _gun(
    clip_now=3,
    clip_size=3,
    *,
    shell="AP",
    autoreloader=True,
    reloading=False,
    **extra,
):
    """一条 ``me.gun``（默认是一辆 3 发鼓的自动装填机）。"""
    gun = {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "next_eta": 1.5,
        "etas": [1.5, 3.0, 4.5],
        "reloading": reloading,
    }
    gun.update(extra)
    return gun


def _frame(
    seq,
    gun=_MISSING,
    *,
    alive=True,
    mode="battle",
    arena_id=ARENA,
    team=None,
):
    """一帧"自己车在打"的 mock；``gun=_MISSING`` = 整个 ``me.gun`` 键都不存在。"""
    me = {"vehicle_name": "Progetto 65", "health_ratio": 0.9, "alive": alive}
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
        team=team or {},
        arena={"period": 3},
        mode_kind="standard",
        events=(),
    )


def _step(gun=_MISSING, *, now=0.0, alive=True, mode="battle", arena_id=ARENA, team=None):
    return {"gun": gun, "now": now, "alive": alive, "mode": mode, "arena_id": arena_id, "team": team}


def _run(arbiter, steps):
    """按给定的 ``now`` 依次喂帧，返回每帧说出口的话（``None`` = 没说）。"""
    said: list[str | None] = []
    for index, spec in enumerate(steps):
        frame = _frame(
            index + 1,
            spec["gun"],
            alive=spec["alive"],
            mode=spec["mode"],
            arena_id=spec["arena_id"],
            team=spec["team"],
        )
        said.append(arbiter.observe(frame, spec["now"]))
    return said


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion225")
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=logger, **kwargs), logger


def _lines(logger) -> list[str]:
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


# ============================================================ a) 完整序列
def test_full_autoreloader_sequence_says_each_tier_exactly_once():
    """3→2→1→0→1→2→3：T1 / T2 / T3 各一句，其余帧一个字都不说。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(2), now=5.0),
            _step(_gun(1), now=10.0),
            _step(_gun(0, reloading=True), now=15.0),
            _step(_gun(1, reloading=True), now=20.0),
            _step(_gun(2, reloading=True), now=25.0),
            _step(_gun(3, reloading=True), now=30.0),
        ],
    )

    assert said == [None, None, TEXT_LAST, TEXT_EMPTY, None, None, TEXT_FULL], said
    assert arb._reload_lines_used == 3
    assert arb._reload_last_at == 30.0
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_FULL
    speaks = [line for line in _lines(log) if line.startswith("speak reload_detail")]
    assert len(speaks) == 3, speaks
    assert all("level=warning" in line for line in speaks), speaks


def test_last_round_needs_a_falling_edge_not_just_one_round_left():
    """一开局鼓里就是 1 发（接管局面）不算下降沿；停在 1 发也不复读。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(1), now=0.0),
            _step(_gun(1), now=5.0),
            _step(_gun(2), now=10.0),
            _step(_gun(1), now=15.0),
        ],
    )
    assert said == [None, None, None, TEXT_LAST], said


def test_full_line_needs_a_fill_edge_not_just_a_full_drum():
    """开局就是满弹（或换局首帧满弹）不报；必须从 <size 补到 ==size 才算。"""
    arb, _ = _arb()
    said = _run(arb, [_step(_gun(3), now=0.0), _step(_gun(3), now=5.0), _step(_gun(2), now=10.0)])
    assert said == [None, None, None], said
    assert arb._reload_lines_used == 0


# ============================================================ b) 向后兼容
def test_missing_me_gun_is_silent_and_logs_only_one_info():
    """老版本 mod 没有 ``me.gun``：零输出、零异常、**全程最多一行 INFO**、零 warning。"""
    arb, log = _arb()
    said = [_run(arb, [_step(_MISSING, now=index * 0.25)])[0] for index in range(24)]

    assert said == [None] * 24
    assert arb._reload_lines_used == 0
    infos = [record for record in log.records if "m4_reload_detail" in record]
    assert len(infos) == 1, infos
    assert infos[0].startswith("info:"), infos
    assert not [record for record in log.records if record.startswith("warning")], log.records


@pytest.mark.parametrize(
    "gun",
    [
        None,
        {},
        {
            "shell_type": None,
            "clip_now": None,
            "clip_size": None,
            "autoreloader": None,
            "next_eta": None,
            "etas": None,
            "reloading": None,
        },
        {
            "shell_type": "AP",
            "clip_now": 2,
            "clip_size": None,
            "autoreloader": True,
            "next_eta": 1.5,
            "etas": None,
            "reloading": False,
        },
    ],
)
def test_null_or_incomplete_gun_is_silent_and_never_raises(gun):
    """``me.gun`` 全 null / 缺键 / 类型不对 → 一个候选都不生成，也不抛异常。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(gun, now=0.0),
            _step(gun, now=5.0),
            _step(gun, now=10.0),
        ],
    )
    assert said == [None, None, None], (gun, said)
    assert arb._reload_lines_used == 0
    assert not [line for line in _lines(log) if line.startswith("speak reload_detail")]


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("clip_now", ("2", 2.5, True)),
        ("clip_size", (3.0, "3", True)),
    ],
)
def test_dirty_field_types_are_not_promoted_to_numbers(field, values):
    """``"2"`` / ``True`` / ``2.5`` 一律"读不到"，绝不转成 2 —— 不拿脏值编事实。

    三帧的脏值分别换一种写法（字符串 / 浮点 / bool），且**每一帧都脏**：只要有一帧被
    悄悄转型，序列里就会出现一个假边沿（2→1→0），这条用例就会红。
    """
    arb, _ = _arb()
    steps = []
    for index, value in enumerate(values):
        gun = _gun(2)
        gun[field] = value
        if index == 2:
            gun["reloading"] = True
        steps.append(_step(gun, now=5.0 * index))

    said = _run(arb, steps)

    assert said == [None, None, None], (field, values, said)
    assert arb._reload_lines_used == 0


def test_out_of_range_clip_values_are_silent():
    """负的 ``clip_now`` / 容量 0 都是脏数据：⛔ 不许被边沿逻辑当成"打空/补满"。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(-5), now=0.0),
            _step(_gun(3), now=5.0),
            _step(_gun(0, 0, reloading=True), now=10.0),
            _step(_gun(1, 0, reloading=True), now=15.0),
        ],
    )
    assert said == [None, None, None, None], said
    assert arb._reload_lines_used == 0


def test_frame_with_me_none_does_not_raise():
    """``me`` 整块缺失（老/脏帧）→ 静默，不抛。"""
    arb, _ = _arb()
    frame = state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=1,
        ts=1000.0,
        mode="battle",
        arena_id=ARENA,
        me=None,
        events=(),
    )
    assert arb.observe(frame, 0.0) is None


# ============================================================ c) 限流
def test_empty_drum_state_is_caught_even_if_reloading_appears_one_frame_later():
    """T2 是状态不是一帧边沿：``clip_now=0`` 先到、``reloading`` 晚一帧也照样说一次。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(2), now=0.0),
            _step(_gun(0, reloading=False), now=5.0),
            _step(_gun(0, reloading=True), now=10.0),
            _step(_gun(0, reloading=True), now=15.0),
        ],
    )
    assert said == [None, None, TEXT_EMPTY, None], said
    assert arb._reload_lines_used == 1


def test_empty_drum_latch_reopens_after_the_drum_refills():
    """鼓补满（v2.63 起：只有补满才放开锁存）→ 下一次打空还能再说。

    ⚠️ v2.63 改的是**放开条件**（``clip_now > 0`` → ``clip_now == clip_size``）：
    这条序列中间正好经过了 3/3，所以断言不变。
    """
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(2), now=0.0),
            _step(_gun(0, reloading=True), now=5.0),
            _step(_gun(1, reloading=True), now=10.0),
            _step(_gun(3, reloading=True), now=15.0),
            _step(_gun(0, reloading=True), now=25.0),
        ],
    )
    # 0→1 不触发 T3（clip_size=3），1→3 触发 T3；最后一次打空在 10 秒窗之外 → T2 再说。
    assert said == [None, TEXT_EMPTY, None, TEXT_FULL, TEXT_EMPTY], said


def test_same_tier_three_triggers_in_three_seconds_speak_once():
    """同一档位（T4）3 秒内连触发 3 次 → 只出 1 句（七档共用 10 秒冷却）。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(2, shell="AP"), now=0.0),
            _step(_gun(2, shell="HEAT", reloading=True), now=1.0),
            _step(_gun(2, shell="AP", reloading=True), now=2.0),
            _step(_gun(2, shell="HEAT", reloading=True), now=3.0),
        ],
    )

    assert said == [None, TEXT_SWAP, None, None], said
    assert arb._reload_lines_used == 1
    drops = [line for line in _lines(log) if line.startswith("drop reload_detail")]
    assert len(drops) == 2, drops
    assert all("reload_detail_cooldown" in line for line in drops), drops
    assert all("last=shell_swap" in line for line in drops), drops


def test_same_tier_speaks_again_after_the_shell_swap_window():
    """正向对照：过了 ``SHELL_SWAP_COOLDOWN_S``（v2.46 起 20 秒）的专属窗就能再说。

    窗口内（哪怕已经过了共用 10 秒冷却、且 shell_swap 是 rank 最高档）第二次一律压掉，
    见 ``test_companion_v246_autocannon_and_contract`` 里的冷却用例。
    """
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(2, shell="AP"), now=0.0),
            _step(_gun(2, shell="HEAT", reloading=True), now=1.0),
            _step(_gun(2, shell="AP", reloading=True), now=22.0),
        ],
    )
    assert said == [None, TEXT_SWAP, TEXT_SWAP], said


def test_extra_lines_are_not_blocked_by_a_per_battle_cap():
    """v2.30：单局句数上限已取消 —— 第 7 句照说，日志里不再出现 ``reload_detail_cap``。

    v2.46：换弹种多了 20 秒专属冷却，所以间隔取 21 秒（仍只证明"没有单局上限"）。
    """
    arb, log = _arb()
    steps = [_step(_gun(2, shell="AP"), now=0.0)]
    for index, shell in enumerate(["HEAT", "AP", "HEAT", "AP", "HEAT", "AP", "HEAT"]):
        steps.append(_step(_gun(2, shell=shell, reloading=True), now=21.0 * (index + 1)))

    said = _run(arb, steps)

    assert said == [None, *([TEXT_SWAP] * 7)], said
    assert arb._reload_lines_used == 7
    drops = [line for line in _lines(log) if line.startswith("drop reload_detail")]
    assert not any("reload_detail_cap" in line for line in drops), drops


# ============================================================ d) 死亡静默
def test_dead_frames_are_silent_on_a_full_drum_cycle():
    """死亡后 T1/T2/T3 全部不许出声；基线照旧推进，复活第一帧不许补放"死亡期"的边沿。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(2), now=5.0, alive=False, mode="dead"),
            _step(_gun(1), now=10.0, alive=False, mode="dead"),
            _step(_gun(0, reloading=True), now=15.0, alive=False, mode="dead"),
            _step(_gun(1, reloading=True), now=20.0, alive=False, mode="dead"),
            _step(_gun(2, reloading=True), now=25.0, alive=False, mode="dead"),
            _step(_gun(3, reloading=True), now=30.0, alive=False, mode="dead"),
            # 复活第一帧：鼓里还是 3 发（死亡期已经补满）→ 不许补放"装满了"。
            _step(_gun(3, reloading=True), now=35.0),
        ],
    )

    assert said == [None] * 8, said
    assert arb._reload_lines_used == 0
    assert not [line for line in _lines(log) if line.startswith("speak reload_detail")]


@pytest.mark.parametrize("mode", ["garage", "result", "unknown"])
def test_non_battle_phases_are_silent(mode):
    """车库 / 结算 / 判不出的相位：哪怕鼓里在变，也一句不说（_own_state_gate）。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0, mode=mode),
            _step(_gun(2), now=5.0, mode=mode),
            _step(_gun(1), now=10.0, mode=mode),
        ],
    )
    assert said == [None, None, None], (mode, said)


# ============================================================ e) 单发车静默
def test_single_shot_tank_is_silent_through_a_reload_cycle():
    """普通单发车（autoreloader=false 且 clip_size=1）：一声不出。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            _step(_gun(1, 1, autoreloader=False), now=0.0),
            _step(_gun(0, 1, autoreloader=False, reloading=True), now=5.0),
            _step(_gun(1, 1, autoreloader=False), now=10.0),
            _step(_gun(1, 1, autoreloader=False, shell="HEAT", reloading=False), now=15.0),
        ],
    )
    assert said == [None, None, None, None], said
    assert arb._reload_lines_used == 0
    assert not [line for line in _lines(log) if line.startswith("speak reload_detail")]


def test_empty_drum_line_requires_autoreloader():
    """T2 只给自动装填机：同一个 3 发鼓，autoreloader=false 时打空也不说。"""
    manual, _ = _arb()
    said = _run(
        manual,
        [
            _step(_gun(2, autoreloader=False), now=0.0),
            _step(_gun(0, autoreloader=False, reloading=True), now=5.0),
        ],
    )
    assert said == [None, None], said

    auto, _ = _arb()
    said = _run(
        auto,
        [
            _step(_gun(2), now=0.0),
            _step(_gun(0, reloading=True), now=5.0),
        ],
    )
    assert said == [None, TEXT_EMPTY], said


# ============================================================ f) 换弹种
def test_shell_swap_line_requires_reloading():
    """``shell_type`` 变了但写端没说"正在装" → 不报（切弹种预览 ≠ 换弹）。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(2, shell="AP"), now=0.0),
            _step(_gun(2, shell="HEAT", reloading=False), now=5.0),
            _step(_gun(2, shell="AP", reloading=True), now=15.0),
        ],
    )
    assert said == [None, None, TEXT_SWAP], said


def test_shell_type_comparison_is_case_insensitive():
    """``ap`` → ``AP`` 是同一个弹种（写端大小写抖动不算"换弹种"）。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(2, shell="ap"), now=0.0),
            _step(_gun(2, shell="AP", reloading=True), now=5.0),
        ],
    )
    assert said == [None, None], said
    assert arb._reload_lines_used == 0


# ============================================================ g) 配置与接线
def test_switch_off_silences_the_whole_block():
    """``m4_reload_detail=False`` → 一个候选都不生成（老 mod 也不打那行 INFO）。"""
    arb, log = _arb(m4_reload_detail=False)
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0),
            _step(_gun(2), now=5.0),
            _step(_gun(1), now=10.0),
            _step(_gun(0, reloading=True), now=15.0),
            _step(_gun(3, reloading=True), now=20.0),
            _step(_MISSING, now=25.0),
        ],
    )
    assert said == [None] * 6, said
    assert arb._reload_lines_used == 0
    assert not [record for record in log.records if "m4_reload_detail" in record], log.records


def test_v225_settings_defaults_and_dirty_values():
    assert settings_mod.DEFAULTS["m4_reload_detail"] is True
    assert settings_mod.parse_settings({}).m4_reload_detail is True
    assert settings_mod.parse_settings({"m4_reload_detail": False}).m4_reload_detail is False
    assert settings_mod.parse_settings({"m4_reload_detail": "no"}).m4_reload_detail is False
    # 读不懂 → 保持默认（开）：关掉是显式动作，不该被一个坏值顺手完成。
    for dirty in (None, "", "maybe", [], {}, 2):
        assert settings_mod.parse_settings({"m4_reload_detail": dirty}).m4_reload_detail is True, dirty


def test_config_example_and_readme_document_the_new_key():
    from pathlib import Path

    plugin_dir = Path(phrases_mod.PHRASES_PATH).parents[1]
    example = (plugin_dir / "config.example.toml").read_text(encoding="utf-8")
    # S5：配置键表在 docs/CONFIG_REFERENCE.md，版本记录在 docs/CHANGELOG_DETAIL.md。
    config_doc = (plugin_dir / "docs" / "CONFIG_REFERENCE.md").read_text(encoding="utf-8")
    changelog = (plugin_dir / "docs" / "CHANGELOG_DETAIL.md").read_text(encoding="utf-8")
    assert "m4_reload_detail" in example
    assert "m4_reload_detail" in config_doc
    assert "me.gun" in example and "me.gun" in config_doc
    # 版本记录要有 v2.25 这一行（"改句子要顺手动版本记录"）。
    assert "| v2.25 |" in changelog


def test_plugin_wires_the_m4_switch_into_the_arbiter(make_plugin):
    plugin, host = make_plugin({"dry_run": True, "m4_reload_detail": False})
    asyncio.run(plugin.startup())
    arbiter = plugin._arbiter
    assert arbiter.m4_reload_detail is False
    records = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert records, host.logger.records
    assert "m4_reload_detail=False" in records[0], records[0]


# ============================================================ h) 话术与表
def test_shipped_phrases_json_matches_the_builtin_table():
    from pathlib import Path

    path = Path(phrases_mod.PHRASES_PATH)
    table = json.loads(path.read_text(encoding="utf-8"))["events"]["reload_detail"]
    assert table == {
        "last_round": [TEXT_LAST],
        "drum_empty": [TEXT_EMPTY],
        "drum_full": [TEXT_FULL],
        "shell_swap": [TEXT_SWAP],
        # v2.50：快装换弹种（爆发装填/直觉），判据见 test_companion_v250_quick_swap.py
        "shell_swap_quick": ["爆发装填，快！"],
        # v2.28：开火打断装填三档（判据/文案见 test_companion_v228.py）
        "interrupt_boost": ["装填中断，有补偿。"],
        "interrupt_revert": ["装填中断，这发白装，少一发。"],
        "interrupt_unknown": ["装填中断了。"],
    }
    builtin = {tier: list(lines) for tier, lines in phrases_mod.DEFAULT_PHRASES["reload_detail"].items()}
    assert builtin == table


@pytest.mark.parametrize(
    ("tier", "text"),
    [
        ("last_round", TEXT_LAST),
        ("drum_empty", TEXT_EMPTY),
        ("drum_full", TEXT_FULL),
        ("shell_swap", TEXT_SWAP),
    ],
)
def test_four_phrases_are_shipped_short_and_compliant(tier, text):
    """口径：≤14 字、零数字、无禁词、不提敌方/位置/战术。"""
    lines = phrases_mod.PHRASE_BOOK.lines("reload_detail", tier)
    assert lines == (text,), (tier, lines)
    assert text in phrases_mod.DEFAULT_PHRASES["reload_detail"][tier]
    assert len(text) <= 14, (tier, text, len(text))
    assert re.search(r"\d", text) is None, (tier, text)
    assert not arbiter_mod.preach_is_forbidden(text), (tier, text)
    # v2.28（改动 5）：`装填`/`reload` 属 JARGON（机械黑话），不判红、也不在这里禁 ——
    # 战斗实时机制回执允许用术语；这四句本来就没用，列在这里的只剩真"敌方/教练"词。
    for banned in ("敌人", "敌方", "对面", "位置", "方位", "距离", "建议"):
        assert banned not in text, (tier, banned, text)


def test_fire_interrupt_tiers_are_shipped_and_the_switch_defaults_off():
    """v2.28：「开火打断装填」已接上（mod v1.49 的 drum/boost_ready 到位）。

    v2.25 时这里断言的是"开关默认关、话术不进正文"——那条 TODO 已被 v2.28 兑现，
    所以当时断言反过来（总闸开）。v2.29 起默认**关**（2026-11-08 用户实机反馈：
    装填中断三档实战是噪音），三档话术仍必须在表里，翻回 True 即恢复。
    """
    assert arbiter_mod.RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED is False
    assert set(phrases_mod.DEFAULT_PHRASES["reload_detail"]) == set(arbiter_mod.RELOAD_DETAIL_TIER_SET)
    interrupt_tiers = {tier for tier in arbiter_mod.RELOAD_DETAIL_TIER_SET if tier.startswith("interrupt_")}
    assert interrupt_tiers == {"interrupt_boost", "interrupt_revert", "interrupt_unknown"}


def test_reload_detail_is_wired_into_the_tables():
    """新 id 进派生表 / 档位表 / 档内排序表，但**不进** TYPE_COOLDOWN_S（那是 mod 真事件表）。"""
    event_id = arbiter_mod.RELOAD_DETAIL_EVENT_ID
    assert event_id in arbiter_mod.DERIVED_EVENT_IDS
    assert event_id not in arbiter_mod.TYPE_COOLDOWN_S
    arb = arbiter_mod.Arbiter(min_gap_s=0.0)
    assert arb._cooldown[event_id] == arbiter_mod.DERIVED_COOLDOWN_S[event_id] == 0.0
    assert arbiter_mod.EVENT_LEVELS[event_id] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.PRIORITY[event_id] < arbiter_mod.PRIORITY["battle_end"]
    assert arbiter_mod.PRIORITY[event_id] < arbiter_mod.PRIORITY["you_hit"]
    assert arbiter_mod.RELOAD_DETAIL_MAX_LINES == 6
    assert arbiter_mod.RELOAD_DETAIL_TIER_COOLDOWN_S == 10.0
    assert arbiter_mod.RELOAD_DETAIL_TIERS == (
        "last_round",
        "drum_empty",
        "drum_full",
        "shell_swap",
        # v2.50：快装换弹种（爆发装填/直觉）—— 与 shell_swap 同一条边沿，只是档位名分开
        "shell_swap_quick",
        # v2.28：开火打断装填（同一张额度表，不新开）
        "interrupt_boost",
        "interrupt_revert",
        "interrupt_unknown",
    )


def test_derived_event_shape_and_tier_payload():
    """合成事件：``id=reload_detail`` + ``payload.tier`` + ``derived=True``。"""
    arb, _ = _arb()
    arb._derive(_frame(1, _gun(3)), 0.0)
    arb._derive(_frame(2, _gun(2)), 1.0)
    emitted = arb._derive(_frame(3, _gun(1)), 2.0)
    assert [event["id"] for event in emitted] == ["reload_detail"], emitted
    assert emitted[0]["payload"] == {"tier": "last_round"}
    assert emitted[0]["derived"] is True


def test_reads_only_me_gun_never_team_or_enemy_blocks():
    """敌方/队伍块里就算塞一份"完美弹鼓状态"，也一个字节都不读。"""
    enemyish = _gun(1, shell="HEAT", reloading=True)
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_MISSING, now=0.0, team={"gun": enemyish, "enemy_gun": enemyish, "enemy_alive": 9}),
            _step(_MISSING, now=5.0, team={"gun": _gun(2), "enemy_gun": _gun(2)}),
        ],
    )
    assert said == [None, None], said


def test_replay_of_own_car_uses_the_same_logic():
    """回放里 ``me`` 就是被观察的那台车（和 reload_done 同一条口径）：只对自己的 gun 说话。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            _step(_gun(3), now=0.0, team={"enemy_alive": 10, "enemy_total": 10}),
            _step(_gun(2), now=5.0, team={"enemy_alive": 10, "enemy_total": 10}),
            _step(_gun(1), now=10.0, team={"enemy_alive": 10, "enemy_total": 10}),
        ],
    )
    assert said == [None, None, TEXT_LAST], said
