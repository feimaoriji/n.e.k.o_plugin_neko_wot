"""v2.50：**爆发装填（直觉）快装换弹种**单独成档 + 只给这一条的 gap 让步。

现场（2026-11-10 20:40，T57 毒刺真机，满弹夹换弹种）：

* 客户端把 ``quickShellChangerIsActive`` 从 ``False`` 翻到 ``True``（爆发装填/直觉），
  这一次换弹种只要 5.5s（普通换弹种要 23.1s）；
* 插件这边这一句正好落在上一句的间隔里 → ``drop reload_detail reason=gap(剩1.5s)``
  被丢掉；随后 20:41:50 那次**23.1s 的普通换弹种**反而说了出来 —— "快的没声、慢的才有声"。

修法（两处，别的什么都没动）：

1. 读 mod v1.60 的 ``me.gun.quick_shell_swap``：``is True`` → 档位
   ``shell_swap_quick``（话术「爆发装填，快！」），``False`` / 缺字段 / 脏值 → 仍是原来的
   ``shell_swap``（「换弹种，重新装。」+ 20 秒专属窗 ``SHELL_SWAP_COOLDOWN_S``）；
2. ``observe`` 的 warning 出口：**只有** ``shell_swap_quick`` 这一档允许在 ``min_gap_s``
   没满时出口（队列仍必须为空）。其它事件/档位一个字都没松，入队与优先级策略没动。

本文件锁死的六条：

1. 快装换弹种：**出声**，且不会被 ``gap`` 吃掉（日志留 ``gap bypass`` 证据）；
2. 慢装照旧：同样的 gap 情境下仍被 ``gap`` 拦（排队），话术仍是「换弹种，重新装。」，
   20 秒专属窗照旧；
3. 字段缺失（老 mod）/ ``quick_shell_swap=None`` / 脏值 → 退回旧行为，不崩、不当 True；
4. 优先级/入队策略不变：同帧 ``you_hit`` 仍压过 ``reload_detail``（快装档也一样）；
5. 快装档有**自己**的 20 秒窗，且不污染慢装那本账；
6. gap 让步不外溢：``drum_empty`` 等其它档在同样的 gap 情境下仍被拦。
"""

from __future__ import annotations

import re

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader

TEXT_SWAP = "换弹种，重新装。"
TEXT_QUICK = "爆发装填，快！"
TEXT_EMPTY = "弹鼓空了。"
ARENA = "arena-v250"

#: 实测那条 ``you_hit``（v1.30 真机 payload，只留渲染用得到的键）。
HIT_PAYLOAD = {"blocked": False, "damage": 721, "yaw": 0.033, "yaw_deg": 1.9,
               "attacker_id": 3966133, "crits": 65536, "he": False,
               "src": "onVehicleHit", "dup": 0}


# ------------------------------------------------------------------ 造帧
def _gun(
    clip_now=4,
    clip_size=4,
    *,
    shell="AP",
    autoreloader=True,
    reloading=False,
    quick=None,
    **extra,
):
    """4 发弹鼓、自动装填机（45t / T57 那一类）的一条 ``me.gun``。

    ``quick=None`` = **老 mod**（整条键不写），不是 ``null``。
    """
    gun = {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "next_eta": 1.5,
        "etas": [1.5, 3.0, 4.5, 6.0],
        "reloading": reloading,
    }
    if quick is not None:
        gun["quick_shell_swap"] = quick
    gun.update(extra)
    return gun


def _hit(seq=900, ts=1000.0):
    return {"seq": seq, "id": "you_hit", "ts": ts, "payload": dict(HIT_PAYLOAD)}


def _frame(seq, gun, *, events=(), alive=True, mode="battle", arena_id=ARENA):
    me = {"vehicle_name": "T57", "health_ratio": 0.9, "alive": alive}
    if gun is not None:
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
        events=tuple(events),
    )


def _arb(min_gap_s=0.0):
    logger = sdk_stub.RecordingLogger("neko_wot.tests.companion250")
    return arbiter_mod.Arbiter(min_gap_s=min_gap_s, logger=logger), logger


def _lines(logger):
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _speaks(logger):
    return [line for line in _lines(logger) if line.startswith("speak reload_detail")]


def _drops(logger):
    return [line for line in _lines(logger) if line.startswith("drop reload_detail")]


# ====================================================== 1) 快装：出声 + 不被 gap 丢
def test_quick_swap_is_spoken_even_inside_the_gap():
    """① 上一句只隔了 0.5s（``min_gap_s=2.0``）→ 快装换弹种**照说**，日志留 gap bypass 证据。"""
    arb, log = _arb(min_gap_s=2.0)
    # 第 1 帧：基线炮态 + 一条 you_hit（把"上一句话"定在 t=0）。
    assert arb.observe(_frame(1, _gun(4), events=[_hit()]), 0.0) is not None
    # 第 2 帧：0.5s 后爆发装填快装换弹种 —— gap 只剩 1.5s。
    said = arb.observe(_frame(2, _gun(4, shell="APCR", reloading=True, quick=True)), 0.5)

    assert said == TEXT_QUICK, said
    assert any("gap bypass: reload_detail tier=shell_swap_quick" in line for line in _lines(log)), _lines(log)
    assert arb._reload_last_tier == arbiter_mod.RELOAD_DETAIL_TIER_SWAP_QUICK
    assert arb._reload_swap_quick_last_at == 0.5
    assert arb._reload_swap_last_at is None, "慢装那本账不许被快装刷新"


def test_quick_swap_still_respects_a_non_empty_queue():
    """①' gap 让步**不**绕过队列：队列里有话时快装换弹种照旧走排队分支（不插队）。"""
    arb, log = _arb(min_gap_s=2.0)
    assert arb.observe(_frame(1, _gun(4), events=[_hit()]), 0.0) is not None
    # 先塞一句排队（you_assisted 受间隔管、可排队）。
    arb._enqueue("you_assisted", "三百四十。", 0.1)
    assert len(arb._queue) == 1

    said = arb.observe(_frame(2, _gun(4, shell="APCR", reloading=True, quick=True)), 0.5)
    assert said is None, "队列不空时不许当场抢话"
    assert not any("gap bypass" in line for line in _lines(log)), _lines(log)


# ================================================ 2) 慢装：一个字节都不许变
def test_slow_swap_is_still_dropped_by_the_gap():
    """② 同样的 gap 情境、``quick_shell_swap=False`` → 仍被 ``gap`` 拦（排队），不出声。"""
    arb, log = _arb(min_gap_s=2.0)
    assert arb.observe(_frame(1, _gun(4), events=[_hit()]), 0.0) is not None
    said = arb.observe(_frame(2, _gun(4, shell="APCR", reloading=True, quick=False)), 0.5)

    assert said is None, said
    drops = _drops(log)
    assert any("reason=gap(" in line for line in drops), drops
    assert not any("gap bypass" in line for line in _lines(log)), _lines(log)
    # 老路径：``reload_detail`` 不在 ``DEFERRABLE`` 里 → 被 gap 拦下就是**直接丢**（不排队），
    # 与 v2.49 一字不差（现场那条 ``drop reload_detail reason=gap(剩1.5s)`` 就是这个形状）。
    assert not any("-> enqueued" in line for line in drops), drops
    assert list(arb._queue) == [], arb._queue


def test_slow_swap_text_and_twenty_second_window_are_unchanged():
    """② 慢装话术仍是「换弹种，重新装。」；20 秒专属窗内第二次仍被压（``SHELL_SWAP_COOLDOWN_S``）。"""
    assert arbiter_mod.SHELL_SWAP_COOLDOWN_S == 20.0
    arb, log = _arb()
    said = [
        arb.observe(_frame(1, _gun(4), events=()), 0.0),
        arb.observe(_frame(2, _gun(4, shell="APCR", reloading=True, quick=False)), 1.0),
        arb.observe(_frame(3, _gun(4, shell="AP", reloading=True, quick=False)), 5.0),
    ]

    assert said == [None, TEXT_SWAP, None], said
    assert TEXT_SWAP in _speaks(log)[0], _speaks(log)
    drops = _drops(log)
    assert any("last=shell_swap" in line for line in drops), drops
    assert arb._reload_swap_last_at == 1.0


# ==================================================== 3) 字段缺失 / 脏值 → 旧行为
def test_missing_field_falls_back_to_the_old_behaviour():
    """③ 老 mod 整个键都没有 → 不崩、不 KeyError，仍说「换弹种，重新装。」。"""
    arb, log = _arb()
    said = [
        arb.observe(_frame(1, _gun(4), events=()), 0.0),
        arb.observe(_frame(2, _gun(4, shell="APCR", reloading=True)), 1.0),
    ]

    assert said == [None, TEXT_SWAP], said
    assert arb._reload_swap_quick_last_at is None


def test_null_and_dirty_values_are_not_treated_as_true():
    """③ ``quick_shell_swap=None`` / 脏值（``"true"``）都不许当 True → 仍走慢装档。"""
    for value in (None, "true", 1, 0):
        arb, _ = _arb()
        said = [
            arb.observe(_frame(1, _gun(4, quick=value), events=()), 0.0),
            arb.observe(_frame(2, _gun(4, shell="APCR", reloading=True, quick=value)), 1.0),
        ]
        assert said == [None, TEXT_SWAP], (value, said)


def test_quick_tier_and_phrase_exist_in_both_tables():
    """③ 新档位在代码表与外置话术表里成对存在，且老档位一个字没改。"""
    assert arbiter_mod.RELOAD_DETAIL_TIER_SWAP_QUICK == "shell_swap_quick"
    assert arbiter_mod.RELOAD_DETAIL_TIER_SWAP_QUICK in arbiter_mod.RELOAD_DETAIL_TIER_SET
    assert phrases_mod.DEFAULT_PHRASES["reload_detail"]["shell_swap_quick"] == (TEXT_QUICK,)
    assert phrases_mod.DEFAULT_PHRASES["reload_detail"]["shell_swap"] == (TEXT_SWAP,)
    assert phrases_mod.PHRASE_BOOK.lines("reload_detail", "shell_swap_quick") == (TEXT_QUICK,)
    # 口径与 reload_detail 其它句子一致：≤14 字、零数字、无 ENEMY 禁词。
    assert len(TEXT_QUICK) <= 14, (TEXT_QUICK, len(TEXT_QUICK))
    assert re.search(r"\d", TEXT_QUICK) is None
    assert not arbiter_mod.preach_is_forbidden(TEXT_QUICK)


# ===================================================== 4) 优先级 / 入队策略不变
def test_you_hit_still_beats_reload_detail_even_when_the_swap_is_quick():
    """④ 同帧 ``you_hit`` 压过 ``reload_detail``（快装档也一样）：一个事件 id 一个档。"""
    arb, log = _arb()
    said = [
        arb.observe(_frame(1, _gun(4), events=()), 0.0),
        # 同一帧：换弹种的边沿 + 一条受击。
        arb.observe(_frame(2, _gun(4, shell="APCR", reloading=True, quick=True), events=[_hit(901)]), 1.0),
    ]

    assert said[1] is not None
    assert said[1] != TEXT_QUICK, said
    assert arb._reload_last_tier is None, "reload_detail 这一帧根本没出口"
    drops = _drops(log)
    assert any("same_tier_lost_to_you_hit" in line for line in drops), drops


def test_event_level_priority_table_is_untouched():
    """④ ``reload_detail`` 仍是 warning 且 PRIORITY 低于 you_hit / you_shot（表一个字没动）。"""
    event_id = arbiter_mod.RELOAD_DETAIL_EVENT_ID
    assert arbiter_mod.EVENT_LEVELS[event_id] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.PRIORITY[event_id] == 11
    assert arbiter_mod.PRIORITY[event_id] < arbiter_mod.PRIORITY["you_hit"]
    assert arbiter_mod.PRIORITY[event_id] < arbiter_mod.PRIORITY["you_shot"]
    assert arbiter_mod.PRIORITY[event_id] < arbiter_mod.PRIORITY["you_killed"]
    assert event_id not in arbiter_mod.GAP_BYPASS


# ============================================ 5) 快装自己的 20 秒窗 / 6) 不外溢
def test_quick_swap_has_its_own_twenty_second_window():
    """⑤ 5 秒内第二次快装换弹种被自己的窗压掉，且慢装的账本仍是 None。"""
    assert arbiter_mod.SHELL_SWAP_QUICK_COOLDOWN_S == 20.0
    arb, log = _arb()
    said = [
        arb.observe(_frame(1, _gun(4), events=()), 0.0),
        arb.observe(_frame(2, _gun(4, shell="APCR", reloading=True, quick=True)), 1.0),
        arb.observe(_frame(3, _gun(4, shell="AP", reloading=True, quick=True)), 6.0),
    ]

    assert said == [None, TEXT_QUICK, None], said
    drops = _drops(log)
    assert any("last=shell_swap_quick" in line for line in drops), drops
    assert arb._reload_swap_quick_last_at == 1.0
    assert arb._reload_swap_last_at is None, "快装不许写慢装那本账"


def test_gap_concession_does_not_leak_to_other_tiers():
    """⑥ 同样的 gap 情境、``drum_empty``（弹种没变、真打空）→ 仍被 gap 拦，不出声。"""
    arb, log = _arb(min_gap_s=2.0)
    assert arb.observe(_frame(1, _gun(4, shell="APCR"), events=[_hit()]), 0.0) is not None
    said = arb.observe(_frame(2, _gun(0, shell="APCR", reloading=True)), 0.5)

    assert said is None, said
    drops = _drops(log)
    assert any("reason=gap(" in line for line in drops), drops
    assert not any("gap bypass" in line for line in _lines(log)), _lines(log)
    assert TEXT_EMPTY not in _lines(log)
