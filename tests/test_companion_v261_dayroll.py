"""v2.61：开场句「又上了」误判 + 日界改到本地 08:00 + 账本 `vehicle` 恒 null。

三条都是真机实证（2026-11-22）：

1. **17:32 开场句说错**：今天**第一次**开犀牛，插件说「今天第 22 局，"犀牛" 又上了。」
   ——"又"没有任何数据支撑（`day_vehicle` 的旧文案，`_battle_start_context()` 只算了
   今天总局数，没算"这台车今天开过几局"）。
2. **17:5x 用户拍板日界改 08:00**：头天 18:39 → 次日 02:06 是**同一次连续会话**，
   零点切日把它劈成两天（按 00:00 今天 21 局、按 08:00 今天 13 局）。跨零点算同一场。
3. **账本 69 行 `vehicle` 全是 null**：结算那一帧客户端里已经没有自己的车实体
   （`_collect_me()` → `me=None` → `_own_vehicle(frame)` → None），于是"按车计数"
   与 `vehicle_average` / `vehicle_battles` 两档从来没生效过。

| 行为 | 用例 |
|---|---|
| 今天头一回开这台车 | `test_first_time_in_the_car_today_*` |
| 今天已经开过一次 | `test_second_time_in_the_car_today_*` |
| 账本不可用 → 通用开场（不猜 0） | `test_ledger_unavailable_*` |
| 今天只有本局（today == 1）不变 | `test_today_only_this_battle_*` |
| 08:00 日界四个边界 | `test_session_day_*` / `test_rows_*` |
| 账本按车记名 | `test_ledger_stores_*` / `test_ledger_never_*` / `test_switching_cars_*` |
| 端到端「第 2 次」 | `test_end_to_end_second_time_today` |
"""

from __future__ import annotations

from datetime import datetime

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
state_reader = _pkg.state_reader
Battle = _pkg.history.Battle
History = _pkg.history.History

DAY = "2026-11-22"
PREV_DAY = "2026-11-21"
# 今天头一回开的那台车（真机 17:32 就是它）
RHINO = "犀牛"


# ------------------------------------------------------------------ 造时间 / 造器
def _ts(day: str, hour: int, minute: int = 0) -> float:
    """本地墙钟 → 时间戳（日界测试一律用本地时间构造，⛔ 不用 UTC）。"""
    year, month, date_ = (int(part) for part in day.split("-"))
    return datetime(year, month, date_, hour, minute).timestamp()


def _battle(ts: float, *, vehicle: str | None = "WZ-219", dmg: int | None = 1000) -> Battle:
    return Battle(
        ts=ts,
        map=None,
        vehicle=vehicle,
        mode_kind="standard",
        result="win",
        kills=1,
        dmg=dmg,
        deaths=0,
        seconds=200,
    )


def _start(seq: int = 700) -> dict:
    return {"seq": seq, "id": "battle_start", "ts": 1000.0, "payload": {}}


def _end(seq: int = 701) -> dict:
    return {"seq": seq, "id": "battle_end", "ts": 1000.0, "payload": {"result": "win", "kills": 1}}


def _frame(events=(), *, me: dict | None = None, seq: int = 1, arena: str = "arena-v261") -> object:
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id=arena,
        me={"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True} if me is None else me,
        events=tuple(events),
    )


def _arb(**kwargs: object):
    options: dict[str, object] = {
        "min_gap_s": 0.0,
        "battle_start_persona_enabled": True,
        "logger": sdk_stub.RecordingLogger("neko_wot.tests.v261"),
    }
    options.update(kwargs)
    return arbiter_mod.Arbiter(**options)


def _seed(tmp_path, rows: list[Battle], name: str) -> History:
    history = History(tmp_path / name / "neko_battles.jsonl")
    for row in rows:
        assert history.append(row) is True
    return history


def _context(rows: list[Battle], now: float, *, vehicle: str = "WZ-219") -> dict:
    arb = _arb()
    arb._history_rows = list(rows)
    return arb._battle_start_context(_frame(me={"vehicle_name": vehicle}), now)


# ============================================================ ① 开场句：头一回 / 第 K 次
def test_first_time_in_the_car_today_says_first_time(tmp_path):
    """今天 21 局**都不是**犀牛，本局犀牛 → 必须说「头一回开」，⛔ 一个字都不许提"又"。"""
    history = _seed(tmp_path, [_battle(_ts(DAY, 12, 0) + index * 60, vehicle="T-54") for index in range(21)], "first")
    arb = _arb(history=history)

    said = arb.observe(_frame([_start()], me={"vehicle_name": RHINO}), _ts(DAY, 20, 0))

    assert said == "今天第 22 局，头一回开 犀牛。", said
    assert "又" not in said
    assert "第 2 次" not in said and "次。" not in said


def test_second_time_in_the_car_today_says_the_count(tmp_path):
    """今天已经开过 1 次犀牛 → 「犀牛 第 2 次。」（不是"又上了"）。"""
    rows = [_battle(_ts(DAY, 12, 0) + index * 60, vehicle="T-54") for index in range(20)]
    rows.append(_battle(_ts(DAY, 19, 0), vehicle=RHINO))
    arb = _arb(history=_seed(tmp_path, rows, "second"))

    said = arb.observe(_frame([_start()], me={"vehicle_name": RHINO}), _ts(DAY, 20, 0))

    assert said == "今天第 22 局，犀牛 第 2 次。", said
    assert "又" not in said


def test_ledger_unavailable_falls_back_to_the_generic_opening(tmp_path):
    """⛔ 反向对照：账本关掉 / 读不到 / 全坏 → 退回通用开场句，一个"次"字都不提。"""
    broken = tmp_path / "broken" / "neko_battles.jsonl"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_bytes(b"\xff\x00 not a jsonl \n")

    for history in (None, History(broken), History(tmp_path / "missing" / "neko_battles.jsonl")):
        arb = _arb(history=history)
        said = arb.observe(_frame([_start()], me={"vehicle_name": RHINO}), _ts(DAY, 20, 0))
        assert said is not None and "开打了" in said, (history, said)
        for fragment in ("今天第", "次", "又", "头一回"):
            assert fragment not in said, (history, fragment, said)


def test_today_only_this_battle_keeps_the_old_non_vehicle_day_behavior(tmp_path):
    """今天只有本局（today == 1）→ 一个"今天第几局"都不说，保持 v2.18 的通用开场句。"""
    history = _seed(tmp_path, [_battle(_ts(PREV_DAY, 20, 0)), _battle(_ts(PREV_DAY, 21, 0))], "only")
    arb = _arb(history=history)

    said = arb.observe(_frame([_start()], me={"vehicle_name": RHINO}), _ts(DAY, 20, 0))

    assert said == "开打了！{MASTER_NAME}，犀牛 上场，稳住。", said
    assert "今天第" not in said


# ============================================================ ② 日界 = 本地 08:00
def test_session_day_rolls_over_at_eight():
    assert arbiter_mod.DAY_ROLLOVER_HOUR == 8
    # 07:59 打完的局算**昨天**；08:00 打完的局算**今天**
    assert arbiter_mod._session_day(_ts(DAY, 7, 59)) == arbiter_mod._session_day(_ts(PREV_DAY, 23, 50))
    assert arbiter_mod._session_day(_ts(DAY, 8, 0)) == arbiter_mod._session_day(_ts(DAY, 20, 0))
    assert arbiter_mod._session_day(_ts(DAY, 8, 0)) != arbiter_mod._session_day(_ts(DAY, 7, 59))


def test_rows_before_eight_are_yesterday():
    rows = [_battle(_ts(DAY, 1, 30)), _battle(_ts(DAY, 7, 59))]

    assert _context(rows, _ts(DAY, 20, 0))["today"] == 1


def test_a_row_at_eight_counts_today():
    assert _context([_battle(_ts(DAY, 8, 0))], _ts(DAY, 20, 0))["today"] == 2


def test_thirteen_battles_today_is_the_fourteenth():
    """真机口径对齐：按 08:00 日界今天 13 局（本局 = 第 14）。"""
    rows = [_battle(_ts(DAY, 12, 0) + index * 60) for index in range(13)]

    assert _context(rows, _ts(DAY, 20, 0))["today"] == 14


def test_cross_midnight_session_counts_as_one_day():
    """头天 23:50 + 今天 01:30 + 今天 07:50 → 全部"昨天"，今天一局都没打。"""
    rows = [
        _battle(_ts(PREV_DAY, 23, 50)),
        _battle(_ts(DAY, 1, 30)),
        _battle(_ts(DAY, 7, 50)),
    ]

    assert _context(rows, _ts(DAY, 20, 0))["today"] == 1
    yesterday = arbiter_mod._session_day(_ts(PREV_DAY, 23, 50))
    assert arbiter_mod._same_local_day(_ts(DAY, 1, 30), yesterday) is True
    assert arbiter_mod._same_local_day(_ts(DAY, 7, 50), yesterday) is True


def test_bad_timestamps_are_never_today():
    assert arbiter_mod._same_local_day(float("inf"), arbiter_mod._session_day(_ts(DAY, 20, 0))) is False


# ============================================================ ③ 账本 `vehicle` 恒 null
def test_ledger_stores_the_vehicle_seen_during_the_battle(tmp_path):
    """开局帧有车名、结算帧 `me=None` → 账本里必须是开局那台车（不是 null）。"""
    history = History(tmp_path / "ledger" / "neko_battles.jsonl")
    arb = _arb(history=history)
    arb.observe(_frame([_start(1)], me={"vehicle_name": "WZ-219"}), 0.0)
    arb.observe(_frame([], me={"vehicle_name": "WZ-219"}, seq=2), 1.0)
    arb.observe(_frame([_end(3)], me={}, seq=3), 2.0)

    rows = history.recent()

    assert len(rows) == 1, rows
    assert rows[0].vehicle == "WZ-219"


def test_ledger_never_invents_a_vehicle_name(tmp_path):
    """全程读不到车名 → 账本写 ``None``（⛔ 不许猜占位串）。"""
    history = History(tmp_path / "league" / "neko_battles.jsonl")
    arb = _arb(history=history)
    arb.observe(_frame([_start(1)], me={}, seq=1), 0.0)
    arb.observe(_frame([_end(2)], me={}, seq=2), 1.0)

    rows = history.recent()

    assert len(rows) == 1
    assert rows[0].vehicle is None


def test_switching_cars_keeps_each_name_in_its_own_row(tmp_path):
    """换车：两局结算帧都读不到车名 → 账本分别记甲、乙（不许串）。"""
    history = History(tmp_path / "switch" / "neko_battles.jsonl")
    arb = _arb(history=history)
    arb.observe(_frame([_start(1)], me={"vehicle_name": "甲车"}, seq=1, arena="arena-a"), 0.0)
    arb.observe(_frame([_end(2)], me={}, seq=2, arena="arena-a"), 1.0)
    arb.observe(_frame([_start(3)], me={"vehicle_name": "乙车"}, seq=3, arena="arena-b"), 2.0)
    arb.observe(_frame([_end(4)], me={}, seq=4, arena="arena-b"), 3.0)

    assert [row.vehicle for row in history.recent()] == ["甲车", "乙车"]


def test_end_to_end_second_time_today(tmp_path):
    """端到端：第一局的账本记住了车名 → 第二局同一台车说「第 2 次」。"""
    history = History(tmp_path / "e2e" / "neko_battles.jsonl")
    arb = _arb(history=history)
    arb.observe(_frame([_start(1)], me={"vehicle_name": "WZ-219"}, seq=1, arena="arena-a"), 0.0)
    arb.observe(_frame([_end(2)], me={}, seq=2, arena="arena-a"), 1.0)

    said = arb.observe(_frame([_start(3)], me={"vehicle_name": "WZ-219"}, seq=3, arena="arena-b"), 2.0)

    assert said == "今天第 2 局，WZ-219 第 2 次。", said


# ============================================================ 话术表
def test_the_new_tier_exists_and_the_old_wording_is_retired():
    assert phrases_mod.PHRASE_BOOK.lines("battle_start", "day_vehicle_first") == (
        "今天第 {today} 局，头一回开 {vehicle}。",
    )
    assert phrases_mod.PHRASE_BOOK.lines("battle_start", "day_vehicle") == (
        "今天第 {today} 局，{vehicle} 第 {vehicle_times} 次。",
    )
    shipped = [
        line
        for tiers in phrases_mod.DEFAULT_PHRASES.values()
        for texts in tiers.values()
        for line in texts
    ]
    assert all("又上了" not in line for line in shipped)
