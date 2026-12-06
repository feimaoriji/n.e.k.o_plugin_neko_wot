"""v2.27：autoreloader 的「下一发补进弹夹」改读 ``clip_eta``（``next_eta`` 只是枪机循环）。

mod v1.48 定稿 ``me.gun``（2026-11-08 14:17–14:19 回放 Rhino，全部实测过）::

    state.me.gun = {
      "shell_type":  "AP"/"APCR"/"HE"/"HEAT"/"HESH"（读不到 null）,
      "clip_now":    int（鼓内**已装**发数 = 客户端 quantityInClip）,
      "clip_size":   int（鼓容量）,
      "autoreloader": bool,
      "next_eta":    float（★ 枪机/循环装填剩余秒 = getGunReloadingState().getTimeLeft()）,
      "next_total":  float（★ 这一枪机循环的整段时长 = getActualValue()）,
      "clip_eta":    float（★ 下一发补进弹夹的剩余秒 = getPartiallyReloadingClipState().getTimeLeft()）,
      "clip_total":  float（★ 整夹补满那一段的整段时长 = getActualValue()）,
      "etas":        null（⛔ 已废弃 v1.48：恒 null，读端**一个字节都不读**）,
      "reloading":   bool
    }

实测口径（Rhino，3 发鼓，两轮连续开火）：

* ``clip_now`` 就是"已装发数" —— 弹夹计数在 ``clip_eta`` **归零那一刻 +1**；
* ``next_eta`` 恒 ~4.0s = **枪机循环**（决定"还能不能马上再打"），**不是**补弹时间；
* ``clip_eta`` 才是"下一发补进弹夹还要多久"（13.2~14.5s，随 boost 变）。

⇒ 弹夹车（``autoreloader is True`` 或 ``clip_size >= 2``）的**下一发**只能读
``clip_eta``；它读不到就**不报时间**（宁缺勿错，⛔ 绝不拿 ``next_eta`` 顶替）。
普通单发车（``clip_size`` 为 1 / None 且不是自动装填机）照旧用 ``next_eta``。

本文件逐条覆盖任务书 见设计文档：

1. ``autoreloader`` 车播报里的时间量是 ``clip_eta``（13.9），**绝不**出现 ``next_eta``（3.6）；
2. ``clip_eta`` 读不到（含脏值）→ 不报时间；
3. ``clip_size=1, next_eta=5.2`` → 普通车照旧用 5.2；
4. ``etas`` 已废弃：读端不读、传什么值都不影响既有输出；
5. ``drum_full`` 到位闸：``clip_now == clip_size`` 但 ``clip_eta=6.0`` → **不报装满**。
"""

from __future__ import annotations

import json
import re

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

TEXT_LAST = "最后一发。"
TEXT_EMPTY = "弹鼓空了。"
TEXT_FULL = "装满了。"
TEXT_SWAP = "换弹种，重新装。"
ARENA = "arena-v227-clip-eta"

_MISSING = object()


# ------------------------------------------------------------------ 造帧
def _gun(
    clip_now=1,
    clip_size=3,
    *,
    shell="AP",
    autoreloader=True,
    reloading=False,
    **extra,
):
    """一条 v1.48 的 ``me.gun``（默认：3 发鼓的自动装填机，一发正在补）。"""
    gun = {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "next_eta": 0.0,
        "next_total": 4.0,
        "clip_eta": 0.0,
        "clip_total": 14.3,
        "reloading": reloading,
    }
    gun.update(extra)
    return gun


def _frame(seq, gun=_MISSING, *, alive=True, mode="battle", arena_id=ARENA):
    me = {"vehicle_name": "Rinoceronte", "health_ratio": 0.9, "alive": alive}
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
        arena={"period": 3},
        mode_kind="standard",
        events=(),
    )


def _run(arbiter, steps):
    """按给定的 ``now`` 依次喂帧，返回每帧说出口的话（``None`` = 没说）。"""
    said = []
    for index, (gun, now) in enumerate(steps):
        said.append(arbiter.observe(_frame(index + 1, gun), now))
    return said


def _arb(**kwargs):
    logger = kwargs.pop("logger", None) or sdk_stub.RecordingLogger("neko_wot.tests.companion227eta")
    return arbiter_mod.Arbiter(min_gap_s=0.0, logger=logger, **kwargs), logger


def _lines(logger):
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _reload_lines(logger):
    return [line for line in _lines(logger) if line.startswith(("speak reload_detail", "drop reload_detail"))]


def _state(**fields):
    """只造 ``GunState``（读端矩阵用）：缺的字段一律 null。"""
    payload = {
        "shell_type": None,
        "clip_now": None,
        "clip_size": None,
        "autoreloader": False,
        "next_eta": None,
        "next_total": None,
        "clip_eta": None,
        "clip_total": None,
        "reloading": False,
    }
    payload.update(fields)
    state = arbiter_mod.gun_state_from(payload)
    assert state is not None
    return state


# ============================================================ 1) 弹夹车的"下一发" = clip_eta
def test_autoreloader_next_round_time_is_clip_eta_and_never_next_eta():
    """``clip_now 3→2→1`` 时说"最后一发"，行里的时间量必须是 ``clip_eta=13.9``。

    真值来自任务书 见设计文档 的 14:18:15 那一行：``clip=1/3 next=3.6 clipeta=13.9`` ——
    枪机还剩 3.6s，但**下一发补进弹夹**还要 13.9s。播报只许用后者。
    """
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, clip_eta=0.0), 0.0),
            (_gun(2, next_eta=0.0, clip_eta=13.2), 5.0),
            # ★ 实测那一帧：枪机 3.6s / 补弹 13.9s
            (_gun(1, next_eta=3.6, next_total=4.0, clip_eta=13.9, clip_total=14.3), 10.0),
        ],
    )

    assert said == [None, None, TEXT_LAST], said
    speaks = [line for line in _lines(log) if line.startswith("speak reload_detail")]
    assert len(speaks) == 1, speaks
    line = speaks[0]
    assert "eta=13.9" in line, line
    assert "src=clip_eta" in line, line
    assert "clip=1/3" in line, line
    assert "3.6" not in line, line
    # 播报文本本身仍然是零数字（不带时间，只带档位）。
    assert re.search(r"\d", said[2]) is None, said[2]
    # 判据快照里存的也是 clip_eta，不是枪机循环。
    assert arb._reload_diag == (1, 3, 13.9, "clip_eta"), arb._reload_diag


@pytest.mark.parametrize("tier", [TEXT_EMPTY, TEXT_SWAP])
def test_every_autoreloader_tier_reports_clip_eta_in_the_log(tier):
    """打空 / 换弹种的句子，行尾时间量同样只认 ``clip_eta``（不是 ``next_eta``）。"""
    arb, log = _arb()
    if tier == TEXT_EMPTY:
        said = _run(
            arb,
            [
                (_gun(2, clip_eta=13.2), 0.0),
                (_gun(0, reloading=True, next_eta=3.1, clip_eta=0.6), 5.0),
            ],
        )
    else:
        said = _run(
            arb,
            [
                (_gun(2, shell="AP", clip_eta=13.2), 0.0),
                (_gun(2, shell="HEAT", reloading=True, next_eta=3.1, clip_eta=12.0), 5.0),
            ],
        )

    assert said == [None, tier], said
    line = [item for item in _lines(log) if item.startswith("speak reload_detail")][0]
    assert "src=clip_eta" in line, line
    assert "3.1" not in line, line
    assert "eta=0.6" in line or "eta=12.0" in line, line


# ============================================================ 2) clip_eta 读不到 → 不报时间
@pytest.mark.parametrize(
    "dirty",
    [None, "13.9", True, -1.0, float("nan"), float("inf")],
    ids=["null", "str", "bool", "negative", "nan", "inf"],
)
def test_missing_or_dirty_clip_eta_never_falls_back_to_next_eta(dirty):
    """``clip_eta`` 读不到 → 行里写 ``eta=?``；⛔ 绝不拿枪机的 ``next_eta=3.6`` 顶替。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, clip_eta=0.0), 0.0),
            (_gun(2, clip_eta=13.2), 5.0),
            (_gun(1, next_eta=3.6, clip_eta=dirty), 10.0),
        ],
    )

    # 档位照旧说（"最后一发"不依赖时间），但时间一栏不许编。
    assert said == [None, None, TEXT_LAST], (dirty, said)
    line = [item for item in _lines(log) if item.startswith("speak reload_detail")][0]
    assert "eta=?" in line, line
    assert "src=clip_eta" in line, line
    assert "3.6" not in line, line
    assert "eta=0.0" not in line, line
    assert arb._reload_diag == (1, 3, None, "clip_eta"), arb._reload_diag


def test_clip_eta_zero_is_a_real_reading_not_a_missing_value():
    """``clip_eta=0.0`` 是"补到位了"，**不是**读不到 —— 写成 ``eta=0.0``，不写 ``?``。"""
    arb, log = _arb()
    _run(
        arb,
        [
            (_gun(3, clip_eta=0.0), 0.0),
            (_gun(2, clip_eta=13.2), 5.0),
            (_gun(1, next_eta=3.6, clip_eta=0.0), 10.0),
        ],
    )
    line = [item for item in _lines(log) if item.startswith("speak reload_detail")][0]
    assert "eta=0.0" in line, line
    assert "3.6" not in line, line


# ============================================================ 3) 普通单发车：next_eta 原语义
def test_single_shot_car_keeps_next_eta_as_the_next_round():
    """``clip_size=1`` 的普通车：下一发就是枪机装填，``next_eta=5.2`` 原样用。"""
    state = arbiter_mod.gun_state_from(
        _gun(0, 1, autoreloader=False, next_eta=5.2, clip_eta=13.9)
    )
    assert state is not None
    assert state.drum is False
    assert state.eta_src == "next_eta"
    assert state.next_round_eta == 5.2

    # ``clip_size`` 读不到（None）但也不是自动装填机 → 仍然按单发车口径。
    unknown_size = arbiter_mod.gun_state_from({"autoreloader": False, "next_eta": 5.2, "clip_eta": 13.9})
    assert unknown_size is not None
    assert unknown_size.drum is False
    assert unknown_size.next_round_eta == 5.2


def test_single_shot_car_stays_silent_in_the_m4_block():
    """单发车一声不出（v2.25 口径不变）：口径改了也不许让它开始说话。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(1, 1, autoreloader=False, next_eta=0.0, clip_eta=0.0), 0.0),
            (_gun(0, 1, autoreloader=False, reloading=True, next_eta=5.2, clip_eta=13.9), 5.0),
            (_gun(1, 1, autoreloader=False, next_eta=0.0, clip_eta=0.0), 10.0),
        ],
    )
    assert said == [None, None, None], said
    assert not _reload_lines(log), _lines(log)


@pytest.mark.parametrize(
    ("autoreloader", "clip_size", "expected"),
    [
        (True, None, True),
        (True, 1, True),
        (False, 2, True),
        (False, 3, True),
        (False, 1, False),
        (False, None, False),
    ],
)
def test_drum_switch_follows_the_documented_rule(autoreloader, clip_size, expected):
    """弹夹车判据 = ``autoreloader is True`` **或** ``clip_size >= 2``（任务书 见设计文档）。"""
    state = _state(autoreloader=autoreloader, clip_size=clip_size)
    assert state.drum is expected, (autoreloader, clip_size)
    assert state.eta_src == ("clip_eta" if expected else "next_eta")


# ============================================================ 4) etas 已废弃
def test_etas_is_not_even_a_field_of_the_read_layer():
    """``etas`` 在 v1.48 恒 ``null``：读端连字段都不声明（兼容只体现在"键还在、不读"）。"""
    assert "etas" not in arbiter_mod.GunState._fields
    state = _state(autoreloader=True, clip_now=1, clip_size=3, etas=[1.5, 3.0, 4.5], clip_eta=13.9)
    assert not hasattr(state, "etas")
    assert state.next_round_eta == 13.9


@pytest.mark.parametrize(
    "etas",
    [None, [], [1.5, 3.0, 4.5], "garbage", {"nested": 1}],
    ids=["null", "empty", "list", "str", "dict"],
)
def test_etas_values_never_change_any_output(etas):
    """同一段弹夹序列，``etas`` 传什么都必须逐字相同（旧数据 / 坏数据都能跑）。"""
    baseline, baseline_log = _arb()
    baseline_said = _run(
        baseline,
        [
            (_gun(3, clip_eta=0.0), 0.0),
            (_gun(2, clip_eta=13.2), 5.0),
            (_gun(1, next_eta=3.6, clip_eta=13.9), 10.0),
            (_gun(0, reloading=True, clip_eta=0.6), 20.0),
            (_gun(3, clip_eta=0.0), 40.0),
        ],
    )

    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, clip_eta=0.0, etas=etas), 0.0),
            (_gun(2, clip_eta=13.2, etas=etas), 5.0),
            (_gun(1, next_eta=3.6, clip_eta=13.9, etas=etas), 10.0),
            (_gun(0, reloading=True, clip_eta=0.6, etas=etas), 20.0),
            (_gun(3, clip_eta=0.0, etas=etas), 40.0),
        ],
    )

    assert said == baseline_said, (etas, said, baseline_said)
    assert said == [None, None, TEXT_LAST, TEXT_EMPTY, TEXT_FULL], said
    assert _reload_lines(log) == _reload_lines(baseline_log), (etas, _reload_lines(log))


# ============================================================ 5) drum_full 的到位闸
def test_drum_full_is_not_reported_while_clip_eta_still_has_meat_on_it():
    """``clip_now`` 到了满、但 ``clip_eta=6.0``（补弹没到位）→ **不许**说"装满了"。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, clip_eta=0.0), 0.0),
            (_gun(2, clip_eta=13.2), 5.0),
            (_gun(3, next_eta=4.0, clip_eta=6.0, clip_total=14.3), 10.0),
        ],
    )

    assert said == [None, None, None], said
    assert arb._reload_lines_used == 0
    drops = [line for line in _lines(log) if line.startswith("drop reload_detail")]
    assert any("drum_full_not_topped_up(clip_eta=6.0)" in line for line in drops), drops
    # drop 行也照样带判据（能看出当时是 3/3、用的 6.0 是 clip_eta）。
    assert any("clip=3/3 eta=6.0 src=clip_eta" in line for line in drops), drops
    assert not [line for line in _lines(log) if line.startswith("speak reload_detail")]


@pytest.mark.parametrize(
    ("clip_eta", "expected"),
    [
        (0.0, TEXT_FULL),
        (0.5, TEXT_FULL),
        (0.51, None),
        (13.2, None),
        (None, TEXT_FULL),  # 老 mod 没有这个键：维持 v2.25 的"补满"（不能因为升级就哑掉）
    ],
)
def test_drum_full_gate_boundary(clip_eta, expected):
    """到位闸的边界：``<=0.5`` 或读不到才算补满；``0.51`` 就不算。"""
    arb, _ = _arb()
    said = _run(
        arb,
        [
            (_gun(3, clip_eta=0.0), 0.0),
            (_gun(2, clip_eta=13.2), 5.0),
            (_gun(3, clip_eta=clip_eta), 10.0),
        ],
    )
    assert said == [None, None, expected], (clip_eta, said)


def test_full_edge_gate_lives_in_the_pure_tier_function():
    """闸门在纯函数里，不靠调用方记着：边沿到了但 ``clip_eta`` 没过 → ``None``。"""
    tier_for = arbiter_mod._reload_detail_tier_for
    kwargs = {"reloading": False, "prev_shell": "AP", "shell": "AP"}
    assert tier_for(2, 3, 3, clip_eta=6.0, **kwargs) is None
    assert tier_for(2, 3, 3, clip_eta=0.5, **kwargs) == arbiter_mod.RELOAD_DETAIL_TIER_FULL
    assert tier_for(2, 3, 3, clip_eta=None, **kwargs) == arbiter_mod.RELOAD_DETAIL_TIER_FULL
    assert arbiter_mod.RELOAD_DETAIL_FULL_CLIP_ETA_MAX_S == 0.5


# ============================================================ 读端：v1.48 字段与脏值
def test_read_layer_takes_all_v148_fields_including_the_two_totals():
    """``next_total`` / ``clip_total`` 也进数据类（读不到就是 None，不猜）。"""
    state = _state(
        shell_type="heat",
        clip_now=1,
        clip_size=3,
        autoreloader=True,
        next_eta=0.0,
        next_total=4.0,
        clip_eta=13.9,
        clip_total=14.3,
        reloading=True,
    )
    assert state == arbiter_mod.GunState(
        shell_type="HEAT",
        clip_now=1,
        clip_size=3,
        autoreloader=True,
        next_eta=0.0,
        next_total=4.0,
        clip_eta=13.9,
        clip_total=14.3,
        reloading=True,
    )
    # 读不到就 None，一个字节都不编。
    empty = _state()
    assert empty.next_total is None and empty.clip_total is None
    assert empty.next_round_eta is None


@pytest.mark.parametrize(
    "value",
    ["13.9", True, False, -1.0, float("nan"), float("inf"), [1.0], {"t": 1.0}],
    ids=["str", "true", "false", "negative", "nan", "inf", "list", "dict"],
)
def test_dirty_seconds_are_read_as_missing(value):
    """eta/total 四件套只收"非 bool 的有限非负数"；其余一律读不到。"""
    for field in ("next_eta", "next_total", "clip_eta", "clip_total"):
        state = _state(**{field: value})
        assert getattr(state, field) is None, (field, value)


def test_gun_state_from_rejects_non_dict_payloads():
    for raw in (None, [], "gun", 3, True):
        assert arbiter_mod.gun_state_from(raw) is None, raw


# ============================================================ 话术仍然是零数字
def test_reload_detail_phrases_are_zero_digit_and_fact_only():
    """v2.27 定的是"时间只进日志/判据"，v2.28 把文案改成事实型（句子本身换了，口径不变）：
    四句话**零数字**、≤14 字、过禁词闸 —— ⛔ 不许为了塞时间而带数字。"""
    assert phrases_mod.PHRASE_BOOK.lines("reload_detail", "last_round") == (TEXT_LAST,)
    assert phrases_mod.PHRASE_BOOK.lines("reload_detail", "drum_empty") == (TEXT_EMPTY,)
    assert phrases_mod.PHRASE_BOOK.lines("reload_detail", "drum_full") == (TEXT_FULL,)
    assert phrases_mod.PHRASE_BOOK.lines("reload_detail", "shell_swap") == (TEXT_SWAP,)
    for text in (TEXT_LAST, TEXT_EMPTY, TEXT_FULL, TEXT_SWAP):
        assert re.search(r"\d", text) is None, text
        assert len(text) <= 14, text
        assert not arbiter_mod.preach_is_forbidden(text), text


def test_no_autoreloader_tier_ever_puts_a_time_into_the_spoken_text():
    """把整段 Rhino 序列真跑一遍：说出口的每一个字都不许带数字（时间只在日志/判据里）。"""
    arb, log = _arb()
    said = _run(
        arb,
        [
            (_gun(3, clip_eta=0.0), 0.0),
            (_gun(2, next_eta=3.1, clip_eta=13.2), 5.0),
            (_gun(1, next_eta=3.6, clip_eta=13.9), 10.0),
            (_gun(0, reloading=True, next_eta=0.0, clip_eta=0.6), 20.0),
            (_gun(1, next_eta=6.9, clip_eta=0.0), 30.0),
            (_gun(3, next_eta=0.0, clip_eta=0.0), 40.0),
        ],
    )
    spoken = [text for text in said if text]
    assert spoken == [TEXT_LAST, TEXT_EMPTY, TEXT_FULL], said
    assert all(re.search(r"\d", text) is None for text in spoken), spoken
    # 日志里才是数字（判据），而且每句都标了来源。
    speaks = [line for line in _lines(log) if line.startswith("speak reload_detail")]
    assert len(speaks) == 3, speaks
    assert all("src=clip_eta" in line for line in speaks), speaks
    assert not any("3.6" in line or "6.9" in line for line in speaks), speaks


def test_reload_diag_is_cleared_on_silent_frames():
    """判据快照每帧重算：静默帧（读不到 me.gun）不许带上一帧的尾巴。"""
    arb, log = _arb()
    _run(
        arb,
        [
            (_gun(3, clip_eta=0.0), 0.0),
            (_gun(1, next_eta=3.6, clip_eta=13.9), 5.0),
        ],
    )
    assert arb._reload_diag == (1, 3, 13.9, "clip_eta")
    arb.observe(_frame(9, _MISSING), 10.0)
    assert arb._reload_diag is None
    assert json.dumps(arb._reload_diag) == "null"
