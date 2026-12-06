"""v2.44：整梭窗口上限「按弹夹容量放宽」（只改窗口上限，不动其余判据）。

依据：2026-11-15 21:06~21:08 LTC II（``usa:A175_LTC_II``，弹夹 10 发 / 短装填 2.0s）实机：

    第一梭 fired=5 reason=soft_cap（span 9.09s）、第二梭 fired=5 reason=empty

根因：``clip_burst_max_s`` 是**绝对秒数**（10.0），与车无关；LTC II 打满 10 发要 ~18s。
新口径（每次开梭时按本车算）：:

    cap_eff = min(HARD, max(BASE, 短装填 × 弹夹容量 × K))     # 1.15 / 30.0 / 10.0

| 闸 | 用例 |
|---|---|
| a) 2.0s × 10 发（跨 18s）→ **一句**、fired=10、reason=empty、全程无 soft_cap | ``test_a_ltc2_full_clip_is_one_line`` |
| b) 反向对照：``clip_cap_k=0.5`` → **同一组数据**切两句（证明它不是恒绿） | ``test_b_reverse_k_half_splits_the_same_volley`` |
| c) 4 发 × 2.5s 车单梭仍一句 | ``test_c_four_by_2_5s_vehicle_is_still_one_line`` |
| d) 连打中途停 3s 仍分两句（idle 判据一个字节没动） | ``test_d_three_second_pause_still_splits`` |
| e) 缺车辆参数 → ``cap_eff == 10.0``（绝不放宽） | ``test_e_missing_params_fall_back_to_ten_seconds`` |
| f) HARD=30s 仍是硬顶（16 发 × 2.0s 在 30s 处 soft_cap） | ``test_f_hard_cap_still_binds_at_thirty`` |

另加：三个配置键的默认值/脏值/接线、``clip_burst_max_s`` 不再管开火序列（只留给老路径）。

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import asyncio

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

ARENA = "arena-v244"
# LTC II：弹夹 10 发 / 短装填 2.0s（2026-11-15 实机那台）→ cap_eff = 2.0×10×1.15 = 23.0s
LTC2 = "usa:A175_LTC_II"
# 4 发 × 2.5s（T57/50B 那种）→ cap_eff = 11.5s；first_bound = 2.5×3+1.1 = 8.6s
FOUR_BY_25 = "test:FourBy25_244"
# 连发车：0.5s / 5 发（idle = 0.5 + 0.6 = 1.1s —— 停 3s 必然切开）
FAST = "test:Fast244"
# 16 发 × 2.0s → 2.0×16×1.15 = 36.8 > HARD 30，用来证明硬顶还在
DEEP = "test:SixteenBy2_244"
UNKNOWN = "test:NoSuchCar244"
TABLE = {
    LTC2: {"short_reload_s": 2.0, "clip_capacity": 10, "drum": False},
    FOUR_BY_25: {"short_reload_s": 2.5, "clip_capacity": 4, "drum": False},
    FAST: {"short_reload_s": 0.5, "clip_capacity": 5, "drum": False},
    DEEP: {"short_reload_s": 2.0, "clip_capacity": 16, "drum": False},
}


def _frame(seq, events, *, vehicle, alive=True, mode="battle", gun=None):
    me = {"vehicle": vehicle, "health_ratio": 0.9, "alive": alive}
    if gun is not None:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me=me,
        team={},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


def _gun(clip_now, clip_size=10):
    """``me.gun`` 的最小形状：闸 A（打空）只读 ``clip_now``。"""
    return {
        "shell_type": "AP",
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": False,
        "reloading": False,
        "clip_eta": 0.0,
    }


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判数据端重启）。"""

    def __init__(self, vehicle, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v244")
        kwargs.setdefault("min_gap_s", 0.0)
        kwargs.setdefault("vehicle_clip_params", TABLE)
        # v2.73：本文件验的是整梭窗口上限（一句/两句的切分），`you_shot` 的 20 秒
        # 密度闸另有 tests/test_companion_v273_you_shot_throttle.py；这里只把这一条冷却归零。
        kwargs.setdefault(
            "type_cooldown_s",
            {**arbiter_mod.TYPE_COOLDOWN_S, arbiter_mod.YOU_SHOT_EVENT_ID: 0.0},
        )
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.said: list[str | None] = []

    def _next(self) -> int:
        self.event_seq += 1
        return self.event_seq

    def _event(self, event_id, payload=None):
        return {"seq": self._next(), "id": event_id, "ts": 1000.0, "payload": payload or {}}

    def fired(self):
        """一条 ``you_fired``（mod v1.54：每开一发一条）。"""
        self.fire_idx += 1
        return self._event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg):
        """一条 ``you_shot``；``dmg == 0`` = 命中未穿（中），``dmg > 0`` = 穿。"""
        return self._event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, vehicle=None, gun=None, alive=True, mode="battle"):
        self.frame_seq += 1
        text = self.arb.observe(
            _frame(self.frame_seq, events, vehicle=vehicle or self.vehicle, gun=gun, alive=alive, mode=mode),
            now,
        )
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def shot_lines(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("speak you_shot")]

    def closes(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq close")]

    def starts(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq start")]


def _ltc2_volley(
    d: _Drive, *, victim: int = 501, dmg: int = 400, poll_before: float | None = None
) -> list[str | None]:
    """2.0s 一发打满 LTC II 的 10 发弹夹（跨度 18s）；最后一发的命中晚 0.1s 到。

    ``me.gun.clip_now`` 跟着递减到 0 —— 这就是闸 A（打空）看到的物理事实。
    ``poll_before``：在那一发的**同一个时刻**先插一帧轮询（真实 poll 是 ~1Hz，
    那一帧完全可能比 4Hz 写端的这一发早到）—— 反向用例靠它复现 ``reason=soft_cap``。

    返回每一步的台词（正常路径应该全是 ``None``；切两梭时第 10 步就会冒出第一句）。
    """
    texts: list[str | None] = []
    for index in range(10):
        moment = 2.0 * index
        gun = _gun(10 - 1 - index)
        if poll_before is not None and moment == poll_before:
            texts.append(d.step(moment, gun=gun))
        texts.append(d.step(moment, [d.fired()], gun=gun))
        texts.append(d.step(moment + 0.1, [d.shot(victim, dmg)], gun=gun))
    return texts


# ============================================================ a) LTC II 满弹夹一句
def test_a_ltc2_full_clip_is_one_line():
    """2.0s × 10 发（跨 18s）→ **一句收口**：fired=10、reason=empty、全程没有 soft_cap。

    这就是 2026-11-15 21:06 被劈成「fired=5 / fired=5」的那一梭。旧口径的绝对 10s
    软上限会在 10.0s 处强制出口（fired=5 reason=soft_cap），新口径按本车算 23.0s。
    """
    d = _Drive(LTC2)
    texts = _ltc2_volley(d)
    assert texts == [None] * 20, texts                # 打满 10 发之前一句都不许出
    # 打空之后还有 1.0s 命中宽限（EMPTY_GRACE_S）：18.9 还没到 19.0
    assert d.step(18.9, gun=_gun(0)) is None
    assert d.step(19.0, gun=_gun(0)) == "十穿十，4000。"
    assert d.speak() == ["十穿十，4000。"], d.speak()

    closes = d.closes()
    assert len(closes) == 1, closes
    close = closes[0]
    assert "fired=10" in close, close
    assert "pen=10" in close and "total=4000" in close, close
    assert "reason=empty" in close, close            # 打空立刻收口的口径没动
    assert "span=18.00s" in close, close
    assert "cap=23.00s" in close, close              # 2.0 × 10 × 1.15
    # ⛔ 全程一条 soft_cap 都不许出现（那正是实机里的劈梭原因）
    assert not [line for line in d.lines() if "soft_cap" in line], d.lines()
    assert len(d.shot_lines()) == 1, d.shot_lines()
    starts = d.starts()
    assert len(starts) == 1, starts
    assert "cap=23.00s" in starts[0], starts


# ============================================================ b) 反向对照（红/绿的分界）
def test_b_reverse_k_half_splits_the_same_volley():
    """``clip_cap_k=0.5`` → 同一组 10 发数据**必须**切两句（证明放宽是真的在起作用）。

    cap_eff = min(30, max(10, 2.0×10×0.5)) = 10.0s —— 回到旧口径，前 5 发在 10.0s 处
    被切走、后 5 发另起一梭（fired=5 + fired=5）。**如果 a) 也能过这一条，a) 就是恒绿的**。
    """
    d = _Drive(LTC2, clip_cap_k=0.5)
    texts = _ltc2_volley(d, poll_before=10.0)
    assert texts[10] == "五穿五，2000。"              # 10.0s = 绝对上限，前 5 发被切走
    assert [text for text in texts if text] == ["五穿五，2000。"], texts
    assert d.step(19.0, gun=_gun(0)) == "五穿五，2000。"

    closes = d.closes()
    assert len(closes) == 2, closes
    assert "fired=5" in closes[0] and "cap=10.00s" in closes[0], closes
    assert "fired=5" in closes[1] and "reason=empty" in closes[1], closes
    assert len(d.speak()) == 2, d.speak()
    assert d.speak() == ["五穿五，2000。", "五穿五，2000。"], d.speak()
    # 只有"被切"时才出现 soft_cap —— 这条反向用例守的就是它（= 实机那条日志）
    assert "reason=soft_cap" in closes[0], closes
    assert len(d.starts()) == 2, d.starts()


# ============================================================ c) 4 发 × 2.5s 仍一句
def test_c_four_by_2_5s_vehicle_is_still_one_line():
    """4 发 × 2.5s（cap_eff = 11.5s，first_bound = 8.6s）→ 仍是一句「四穿四，1600。」。"""
    d = _Drive(FOUR_BY_25)
    for index in range(4):
        moment = 2.5 * index
        assert d.step(moment, [d.fired()]) is None
        assert d.step(moment + 0.1, [d.shot(601, 400)]) is None
    assert d.step(8.5) is None
    assert d.step(8.6) == "四穿四，1600。"
    assert d.speak() == ["四穿四，1600。"], d.speak()
    closes = d.closes()
    assert len(closes) == 1 and "fired=4" in closes[0], closes
    assert "cap=11.50s" in closes[0], closes          # 2.5 × 4 × 1.15
    assert "reason=deadline" in closes[0], closes
    assert not [line for line in d.lines() if "soft_cap" in line], d.lines()


# ============================================================ d) 停 3s 仍分两句
def test_d_three_second_pause_still_splits():
    """连发车（0.5s / 5 发）连打两发 → 停 3s → 再打两发：**两句**。

    idle 判据（``上一发 + 短装填 + 分档余量``）一个字节都没动：0.5 + 0.6 = 1.1s，
    停 3s 早就收口了。放宽的只有**窗口总跨度上限**，不是"停手边界"。
    ⓘ 2.5s 车停 3.0s 属于 3.6s idle 窗内（v2.38 分档定稿），不在本条的口径里。
    """
    d = _Drive(FAST)
    assert d.step(0.0, [d.fired()]) is None
    assert d.step(0.1, [d.shot(701, 400)]) is None
    assert d.step(0.5, [d.fired()]) is None
    assert d.step(0.6, [d.shot(701, 400)]) is None
    assert d.step(1.6) == "二穿二，800。"            # 0.5 + 0.5 + 0.6 = 1.6s 收口
    # 停 3s（最后一发之后 3.0s）再打两发 → 新的一梭
    assert d.step(3.5, [d.fired()]) is None
    assert d.step(3.6, [d.shot(701, 400)]) is None
    assert d.step(4.0, [d.fired()]) is None
    assert d.step(4.1, [d.shot(701, 400)]) is None
    assert d.step(5.1) == "二穿二，800。"
    assert d.speak() == ["二穿二，800。", "二穿二，800。"], d.speak()
    closes = d.closes()
    assert len(closes) == 2 and all("fired=2" in line for line in closes), closes
    assert not [line for line in d.lines() if "soft_cap" in line], d.lines()


# ============================================================ e) 缺参数回落 10.0
def test_e_missing_params_fall_back_to_ten_seconds():
    """车辆参数取不到 → ``cap_eff == 10.0``（**绝不放宽**），且窗口公式不抛异常。"""
    # 纯函数：容量 / 短装填 缺失、0、脏值
    assert arbiter_mod.clip_cap_eff(2.0, None) == 10.0
    assert arbiter_mod.clip_cap_eff(None, 10) == 10.0
    assert arbiter_mod.clip_cap_eff(None, None) == 10.0
    assert arbiter_mod.clip_cap_eff(0.0, 10) == 10.0
    assert arbiter_mod.clip_cap_eff(2.0, 0) == 10.0
    assert arbiter_mod.clip_cap_eff(-1.0, 10) == 10.0
    assert arbiter_mod.clip_cap_eff("2.0", 10) == 10.0
    assert arbiter_mod.clip_cap_eff(2.0, True) == 10.0
    assert arbiter_mod.clip_cap_eff(float("nan"), 10) == 10.0
    assert arbiter_mod.clip_cap_eff(float("inf"), 10) == 10.0

    # 公式：LTC II 放宽 / 慢车不低于 10 / 超过 30 按 30
    assert arbiter_mod.clip_cap_eff(2.0, 10) == pytest.approx(23.0)
    assert arbiter_mod.clip_cap_eff(2.5, 4) == pytest.approx(11.5)
    assert arbiter_mod.clip_cap_eff(2.0, 16) == pytest.approx(30.0)
    assert arbiter_mod.clip_cap_eff(0.02, 1) == pytest.approx(10.0)
    # 配置量本身是脏值 → 用常量兜底（NaN 不许污染 min/max）
    assert arbiter_mod.clip_cap_eff(2.0, 10, k=float("nan")) == pytest.approx(23.0)
    assert arbiter_mod.clip_cap_eff(2.0, 10, hard=-5.0) == pytest.approx(23.0)
    assert arbiter_mod.clip_cap_eff(2.0, 10, base=float("inf")) == pytest.approx(23.0)

    # 端到端：表里没有这台车 → 兜底参数（short 1.0 / cap 1）→ 本梭上限 10.0
    d = _Drive(UNKNOWN)
    assert d.step(0.0, [d.fired()]) is None
    sequence = d.arb._fire_seq
    assert sequence is not None
    assert sequence.cap_s == pytest.approx(10.0), sequence.cap_s

    # 极端形状（dataclass 被塞了 None）：窗口公式按 1 发 / 0 秒兜底，不抛异常
    broken = arbiter_mod.VehicleClipParams(
        key="test:Broken244", short_reload_s=None, clip_capacity=None, drum=False
    )
    sequence = arbiter_mod.FireSequence(
        broken, 0.0, drum=False, margin_s=0.6, max_s=arbiter_mod.clip_cap_eff(None, None)
    )
    assert sequence.cap_s == pytest.approx(10.0)
    assert sequence.deadline == pytest.approx(0.0 + 0.0 * (1 - 1) + 0.6)


# ============================================================ f) HARD 仍是硬顶
def test_f_hard_cap_still_binds_at_thirty():
    """16 发 × 2.0s（算出来 36.8s）→ HARD 30.0s 仍然是硬顶：30s 处 ``reason=soft_cap``。"""
    d = _Drive(DEEP)
    for index in range(15):                     # 15 发到 28.0s；第 16 发"还没打出去"
        assert d.step(2.0 * index, [d.fired()]) is None
    # 首发 + 容量边界 = 2.0×15 + 1.3 = 31.3s，idle = 28.0+2.0+1.3 = 31.3s —— 都晚于 30.0s
    assert d.step(29.9) is None
    assert d.step(30.0) == "十五发全飞，这梭子白打了。"
    closes = d.closes()
    assert closes, d.lines()
    assert "reason=soft_cap" in closes[0], closes
    assert "fired=15" in closes[0] and "cap=30.00s" in closes[0], closes
    assert "span=28.00s" in closes[0], closes


# ============================================================ g) 三个配置键
def test_g_three_keys_defaults_parse_and_wiring():
    """默认值 / 脏值 / 越界裁剪 / 插件接线（settings → Arbiter）四处对齐。"""
    assert settings_mod.DEFAULTS["clip_cap_k"] == 1.15
    assert settings_mod.DEFAULTS["clip_cap_hard"] == 30.0
    assert settings_mod.DEFAULTS["clip_cap_base"] == 10.0
    assert settings_mod.DEFAULT_CLIP_CAP_K == 1.15
    assert settings_mod.CLIP_CAP_K_BOUNDS == (0.0, 10.0)
    assert settings_mod.CLIP_CAP_HARD_BOUNDS == (0.0, 120.0)
    assert settings_mod.CLIP_CAP_BASE_BOUNDS == (0.0, 120.0)

    parsed = settings_mod.parse_settings(
        {"clip_cap_k": "0.5", "clip_cap_hard": 40, "clip_cap_base": 12.5}
    )
    assert parsed.clip_cap_k == 0.5
    assert parsed.clip_cap_hard == 40.0
    assert parsed.clip_cap_base == 12.5

    dirty = settings_mod.parse_settings(
        {"clip_cap_k": "abc", "clip_cap_hard": None, "clip_cap_base": float("nan")}
    )
    assert (dirty.clip_cap_k, dirty.clip_cap_hard, dirty.clip_cap_base) == (1.15, 30.0, 10.0)

    clamped = settings_mod.parse_settings(
        {"clip_cap_k": 99, "clip_cap_hard": 999, "clip_cap_base": -3}
    )
    assert clamped.clip_cap_k == 10.0
    assert clamped.clip_cap_hard == 120.0
    assert clamped.clip_cap_base == 0.0

    # 构造层：不传就走常量（既有用例一个都不用改）
    arb = arbiter_mod.Arbiter(logger=sdk_stub.RecordingLogger("neko_wot.tests.v244.arb"))
    assert (arb.clip_cap_k, arb.clip_cap_hard, arb.clip_cap_base) == (1.15, 30.0, 10.0)


def test_g2_plugin_startup_passes_the_three_keys(make_plugin):
    """``[neko_wot]`` 里的三个键必须真的接到 Arbiter 上（并在启动日志里能看见）。"""
    plugin, host = make_plugin({"dry_run": True, "clip_cap_k": 0.5, "clip_cap_hard": 20.0})
    asyncio.run(plugin.startup())

    arbiter = plugin._arbiter
    assert arbiter is not None
    assert arbiter.clip_cap_k == 0.5
    assert arbiter.clip_cap_hard == 20.0
    assert arbiter.clip_cap_base == 10.0
    startup = [record for record in host.logger.records if "neko_wot startup:" in record]
    assert startup and "clip_cap=k:0.5/hard:20.0s/base:10.0s" in startup[0], startup


# ============================================================ h) 老键只管老路径
def test_h_clip_burst_max_s_no_longer_caps_the_fire_sequence():
    """``clip_burst_max_s`` 只留给老 mod 的累计窗口：调小它**不该**再切现在的开火序列。

    v2.44 的"只改窗口上限"是**换了一条上限来源**，不是"多叠一道闸"——
    两个键各管一条路径，否则又会变成两个真相。
    """
    d = _Drive(LTC2, clip_burst_max_s=3.0)
    assert _ltc2_volley(d) == [None] * 20
    assert d.step(19.0, gun=_gun(0)) == "十穿十，4000。"
    closes = d.closes()
    assert len(closes) == 1 and "fired=10" in closes[0], closes
    assert "cap=23.00s" in closes[0], closes
