"""v2.52：齐射话术不许被模式切换吞掉 —— 四条仲裁规格（用户 2026-11-21 拍板）。

规格（可观察，逐条对应本文件的一个用例）：

1. `you_salvo` 是**独立事件 id**：warning 档 / 档内 PRIORITY **24**（夹在
   `mode_switched` 15 与 `you_shot` 26 之间）；同一帧两者都有 → 只说齐射，
   `mode_switched` 记 `same_tier_lost_to_you_salvo`（不报错）；
2. 进 `DEFERRABLE` + `LATEST_WINS`：被 `min_gap` 拦住就排队（≤4s）补说，
   连续齐射只留最新一条；
3. **搭车豁免**：`you_salvo` 且**队列为空**时，允许在 `min_gap_s` 未满时直接出口
   （`_announce` 正常路径），日志 `gap bypass: you_salvo wait=%.1fs`；
4. **反向让位**：`you_salvo` 触发时把队列里还没出口的 `mode_switched` 作废
   （`_discard('mode_switched')`，日志 `discard mode_switched reason=you_salvo`）。
"""

from __future__ import annotations

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
state_reader = _pkg.state_reader

SALVO_ID = arbiter_mod.YOU_SALVO_EVENT_ID
# ⚠️ 本文件只锁**仲裁**（谁出口 / 能不能越过 gap / 队列怎么让位），不锁话术口径，
# 这里的句子只是"出声了"的凭据。v2.57 起 `you_salvo` 分四档，而下面这些用例喂的是
# 一条 `dmg=411` 的 `you_shot`（开火序列里 `dmg > 0` 记**穿**）⇒ payload 是
# fired=1 / hit=1 / pen=1 ⇒ 归"打穿了"档（只开一管，不算"齐射2穿1"）。
TEXT_PEN = "齐射，打穿了。"
TEXT_MODE = "切到双管了"       # 只是占位断言用，真实文本不在这里锁


def _arb(min_gap_s: float = 2.0, **kwargs):
    logger = sdk_stub.RecordingLogger("neko_wot.tests.companion252")
    return arbiter_mod.Arbiter(min_gap_s=min_gap_s, logger=logger, **kwargs), logger


def _frame(seq, events=()):
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode="battle",
        arena_id="arena-v252",
        me={"vehicle_name": "703工程", "health_ratio": 0.9, "alive": True},
        team={},
        arena={"period": 3},
        mode_kind="standard",
        events=tuple(events),
    )


def _salvo(seq, idx=1, hit=None):
    payload = {"fire_idx": idx, "gun": 0, "salvo": True}
    events = [{"seq": seq, "id": "you_fired", "ts": 1000.0, "payload": payload}]
    if hit is not None:
        events.append({"seq": seq + 1, "id": "you_shot", "ts": 1000.0,
                       "payload": {"victim_id": 555, "dmg": hit, "gun": 0, "src": "onVehicleHit"}})
    return events


def _mode(seq):
    return {"seq": seq, "id": "mode_switched", "ts": 1000.0,
            "payload": {"mech": "dual_gun", "activated": True}}


def _lines(logger):
    return [record.split(": ", 1)[1] if ": " in record else record for record in logger.records]


def _drive_to_sequence_close(arb, first_seq, t0, hit, steps=8):
    """喂一帧齐射（you_fired + 可选 you_shot），再推进到序列收口 → 返回说出口的句子。"""
    said = [arb.observe(_frame(first_seq, _salvo(first_seq, 1, hit)), t0)]
    for i in range(1, steps):
        said.append(arb.observe(_frame(first_seq + i), t0 + i * 0.2))
    return [text for text in said if text]


# ---------------------------------------------------------------- ① 同帧优先级
def test_same_frame_salvo_beats_mode_switched():
    """同一收口帧里 ``you_salvo``(24) 与 ``mode_switched``(15) 同时到 → 只说齐射。

    ``you_salvo`` 是**收口时派生**的事件，所以"同帧"要这么造：先喂 ``you_fired``
    把序列撑起来（这一帧不出句子），等收口那一帧再把 ``mode_switched`` 塞进去。
    """
    arb, log = _arb(min_gap_s=0.0)
    said = [arb.observe(_frame(1, _salvo(1, 1, 411)), 0.0)]
    # t=1.0：序列收口（派生 you_salvo）与 mode_switched 同帧
    said.append(arb.observe(_frame(5, [_mode(6)]), 1.0))
    for i in range(6, 10):
        said.append(arb.observe(_frame(10 + i), 1.0 + i * 0.2))
    spoken = [text for text in said if text]
    assert spoken and spoken[0] == TEXT_PEN, said
    assert not any(TEXT_MODE in text for text in spoken), spoken
    lines = _lines(log)
    assert any("same_tier_lost_to_you_salvo" in line for line in lines), lines


# --------------------------------------------------- ② 队列空 → 搭车越过 min_gap
def test_salvo_bypasses_gap_when_queue_is_empty():
    arb, log = _arb(min_gap_s=2.0)
    # 先说一句模式切换（占掉 gap 锚点）
    first = arb.observe(_frame(1, [_mode(1)]), 0.0)
    assert first, "前提：mode_switched 必须先说出口"
    # 0.5s 后齐射：gap 还剩 1.5s，但队列空 → 豁免直接出口
    spoken = _drive_to_sequence_close(arb, 10, 0.5, 411)
    assert spoken and spoken[0] == TEXT_PEN, spoken
    lines = _lines(log)
    assert any(line.startswith("gap bypass: you_salvo wait=") for line in lines), lines


# ------------------------------------------- ③ 队列里有 mode_switched → 作废它
def test_salvo_discards_queued_mode_switched():
    arb, log = _arb(min_gap_s=2.0)
    # ① 先说一句模式切换，把 gap 锚点占住（这样后面齐射会想走"豁免"）
    assert arb.observe(_frame(1, [_mode(1)]), 0.0), "前提：mode_switched 必须先说出口"
    # ② 手工往队列里压一条没出口的 mode_switched（模拟"上一帧被拦、还在排队"）
    arb._enqueue("mode_switched", "切到双管了。", 0.25, force=True)
    assert any(item[0] == "mode_switched" for item in arb._queue), list(arb._queue)

    spoken = _drive_to_sequence_close(arb, 10, 0.5, 411)
    assert spoken and spoken[0] == TEXT_PEN, spoken
    assert not any(item[0] == "mode_switched" for item in arb._queue), list(arb._queue)
    lines = _lines(log)
    assert any("discard mode_switched reason=you_salvo" in line for line in lines), lines


# ------------------------------------------------ ④ 连续两发齐射 1s 内只念一条
def test_two_salvos_within_one_second_speak_once():
    arb, log = _arb(min_gap_s=2.0)
    spoken = _drive_to_sequence_close(arb, 10, 0.0, 411)
    assert spoken and spoken[0] == TEXT_PEN, spoken
    # 1s 后再来一发齐射（空放）：同类冷却 2s → 一条都不许再说
    spoken2 = _drive_to_sequence_close(arb, 30, 1.0, None)
    assert spoken2 == [], spoken2
    lines = _lines(log)
    assert any("type_cooldown" in line and SALVO_ID in line for line in lines), lines
    # 配置层也写死：LATEST_WINS 必须包含它（排队时只留最新一条）
    assert SALVO_ID in arbiter_mod.LATEST_WINS
    assert SALVO_ID in arbiter_mod.DEFERRABLE


# ---------------------------------------------------- ⑤ 老 mod：一条都不出
def test_old_mod_without_salvo_key_stays_silent():
    # 老 mod 打**飞**（没有 you_shot）：唯一该出现的事件是静默 —— 若误判成齐射就会出声。
    # ⚠️ 不要用"命中未穿"当静默依据：v2.53 起单管车的未穿**会播**「没打穿他。」。
    arb, log = _arb(min_gap_s=0.0)
    events = [{"seq": 1, "id": "you_fired", "ts": 1000.0,
               "payload": {"fire_idx": 1, "gun": 0}}]
    said = [arb.observe(_frame(1, events), 0.0)]
    for i in range(2, 8):
        said.append(arb.observe(_frame(i), float(i) * 1.0))
    assert [text for text in said if text] == [], said
    assert not any(SALVO_ID in line for line in _lines(log)), _lines(log)


# ------------------------------------------------------------ 规格表本身
def test_spec_table_numbers_are_wired():
    assert arbiter_mod.EVENT_LEVELS[SALVO_ID] == arbiter_mod.LEVEL_WARNING
    assert arbiter_mod.PRIORITY[SALVO_ID] == 24
    assert arbiter_mod.PRIORITY["mode_switched"] < 24 < arbiter_mod.PRIORITY["you_shot"]
    assert SALVO_ID in arbiter_mod.DERIVED_EVENT_IDS
    assert SALVO_ID in arbiter_mod.DEFERRABLE
    assert SALVO_ID in arbiter_mod.LATEST_WINS
    assert arbiter_mod.DERIVED_COOLDOWN_S[SALVO_ID] == 2.0
