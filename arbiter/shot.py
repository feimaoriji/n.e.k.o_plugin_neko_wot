# 纯函数/纯数据，无状态；Arbiter 仍是唯一状态持有者
"""开火/命中/弹夹窗口：ShotBurst / ClipBurstWindow / FireSequence 与其调度。

S2 拆分：本模块**不持有任何状态**（没有模块级可变全局、没有计时器）；
方法以 ``self`` 显式接收 :class:`~.Arbiter` 实例，状态仍只有 ``Arbiter`` 一份。
"""

from __future__ import annotations

import math
from typing import Any, Mapping

from ..clip_params import DEFAULT_SHORT_RELOAD_S, VehicleClipParams, default_vehicle_clip_table, is_autocannon
from ..state_reader import Frame
from ._values import _as_count, _event_timestamp, _own_state_gate
from .config_speech import (
    BURST_GAP_S,
    CLIP_AIM_JITTER_S,
    CLIP_AIM_K,
    CLIP_DROP_HOLD_S,
    CLIP_PENDING_EPS_S,
    EMPTY_GRACE_S,
    FIRE_EVENT_ID,
    FIRE_FLIGHT_OFFSET_S,
    FIRE_MAX_SHOTS,
    YOU_SALVO_EVENT_ID,
    YOU_SHOT_ALPHA_RATIO,
    YOU_SHOT_EVENT_ID,
    YOU_SHOT_MAX_DMG,
    clip_cap_eff,
    fire_margin_for,
)
from .reload import GunState, gun_state_from


class ShotBurst:
    """一个 victim 的一梭子（v2.33；v2.34 起也用于累计窗口内的分组）。

    只活在 :attr:`Arbiter._shot_bursts` / :attr:`Arbiter._clip_window` 里，出口时
    **转成** ``{n, total}`` 的派生事件；类本身不进话术、不进日志格式串。用可变对象
    而不是 NamedTuple：每来一发都要就地累加（``shots += 1``），每发都新建一个对象
    在 4Hz 下纯属浪费。

    v2.73：多一个 ``alpha``（mod 在 ``you_shot.payload.alpha`` 给的基准伤害），
    只给比例门槛用；同一梭多目标时取**最大**的 alpha（门槛最保守、与降频同向）。
    """

    __slots__ = ("shots", "total", "first_ts", "last_ts", "alpha")

    def __init__(
        self,
        shots: int,
        total: int,
        last_ts: float,
        first_ts: float | None = None,
        alpha: float | None = None,
    ) -> None:
        self.shots = shots
        self.total = total
        self.first_ts = last_ts if first_ts is None else first_ts
        self.last_ts = last_ts
        self.alpha = alpha

    def add(self, dmg: int, now: float, alpha: float | None = None) -> None:
        """同一梭又中一发（v2.73：``alpha`` 缺失不覆盖已有值）。"""
        self.shots += 1
        self.total += dmg
        self.last_ts = now
        if alpha is not None and (self.alpha is None or alpha > self.alpha):
            self.alpha = alpha


class ClipBurstWindow:
    """v2.35：全部非弹鼓车的一次「整梭累计」窗口。

    窗口里按 ``victim_id`` 分组（同目标合并、不同目标各一条），窗口结束才把每组
    一次性转成待出口的 burst。窗口本身**不进话术**，只保存计时与分组。

    * ``deadline = 最后一发 + 短装填 + 余量``，每来一发刷新；
    * ``soft_cap_s = min(短装填 × (容量 − 1) × 1.2, clip_burst_max_s)``，
      从窗口起点算总跨度；到点强制出口后由调用方开新窗口继续累计。

    ⛔ **v2.44 没有跟着放宽这一条**：现在的开火序列（``FireSequence``）按本车算
    :func:`clip_cap_eff`，本类仍用绝对 ``clip_burst_max_s``（10.0）。它只在"老 mod /
    数据端没发 ``you_fired``"时才走；2026-11-10 作者拍板的"老路径口径维持原样"
    同样适用于上限 —— 一处放宽、一处不放宽会变成两个真相。**要改先问作者。**

    ⛔ **老 mod 回退路径，余量故意不分档**：本类只用 ``margin_s``（``clip_burst_margin_s``，
    默认 0.6），**不接** :func:`fire_margin_for`。它只在"老 mod / 数据端没发
    ``you_fired``"时才走；当前机上 mod 早已 v1.55，几乎不会触发。单独给它分档 =
    多一处要同步维护的余量口径，收益极小、反而容易和 ``FireSequence`` 的分档打架。
    2026-11-10 作者拍板：**维持 0.6**。**要改先问作者，别顺手统一。**
    """

    __slots__ = ("params", "started_at", "last_shot_at", "groups", "soft_cap_s", "deadline")

    def __init__(self, params: VehicleClipParams, now: float, *, margin_s: float, max_s: float) -> None:
        self.params = params
        self.started_at = now
        self.last_shot_at = now
        self.groups: dict[int, ShotBurst] = {}
        # v2.36：容量 1 的单发炮 ``full_clip_s == 0`` → 软上限塌成 0，窗口在**同一帧**
        # 就收口（实测 LTC II 整局 ``shots=1 span=0.00s reason=deadline`` 连出 5 次）。
        # 软上限至少留一个余量，让"这一发"有机会等到它的命中/下一发。
        self.soft_cap_s = min(max(params.full_clip_s * 1.2, margin_s), max_s)
        self.deadline = self._deadline(margin_s=margin_s)

    def _deadline(self, *, margin_s: float) -> float:
        # 停手边界：最后一发 + 短装填 + 余量；同时不许超过窗口总跨度软上限。
        idle = self.last_shot_at + self.params.short_reload_s + margin_s
        return min(idle, self.started_at + self.soft_cap_s)

    def add(
        self,
        victim: int,
        dmg: int,
        now: float,
        *,
        margin_s: float,
        max_s: float,
        alpha: float | None = None,
    ) -> None:
        burst = self.groups.get(victim)
        if burst is None:
            self.groups[victim] = ShotBurst(1, dmg, now, alpha=alpha)
        else:
            burst.add(dmg, now, alpha=alpha)
        self.last_shot_at = now
        self.deadline = self._deadline(margin_s=margin_s)


class FireSequence:
    """v2.36：一次「开火序列」＝ 一串 ``you_fired``（一梭）。

    骨架是**开火事实**，命中只是三层计数里的两层（BURST_SPEECH.md #3）：

    * ``fired`` —— 这一梭开了几发（``you_fired`` 的条数，与中没中无关）；
    * ``hits``  —— **内部判据**：命中但没穿（``you_shot`` 的 ``dmg == 0``）；
    * ``pens``  —— **击穿**（``you_shot`` 的 ``dmg > 0``），``total`` 是这几发的伤害和。

    v2.46：``fired`` 不再只数 ``you_fired`` —— 小口径机关炮一梭只回调**一次**
    ``onVehicleShot``（写端 ``fired`` 恒 1~2），而同一窗口里 ``clip_now`` 从 64 掉到 3。
    所以出口的发数取::

        fired = max(you_fired 条数, 弹夹单调递减段内累计的差值)

    细则见 :meth:`note_clip`。⛔ 只改**发数**这一层：命中/穿透的内部裸计数
    （:attr:`hits` / :attr:`pens`）与所有判据一个字节都不动。

    ⚠️ v2.45：**出口 payload 的 ``hit`` 是"命中总数（含穿透）"= ``hits + pens``**，
    与上面这个内部字段不是同一个口径（作者 2026-11-15 21:3x：「计数口径必须改」）。
    内部判据（打空闸 A 的 ``hits + pens >= fired``、逐发归属）一律仍用裸计数，
    ⛔ 不因为播报口径改了就去动它们；"命中未穿"在播报层是派生值 ``hit − pen``。

    窗口（#2 的 P2 / P3，⛔ 口径不许自行更改）::

        deadline = min(首发 + 短装填 × (容量 − 1) + clip_margin,
                       上一发 + max(短装填 + 分档余量, K×aim + 抖动余量),
                       首发 + 本梭上限 cap_s)

    第三项是 P10 的软上限：到点强制出口（后面的发开新序列，不丢）。**v2.44 起这一项
    不再固定 10.0s**，而是开梭时按本车算出来的 :func:`clip_cap_eff`（下限 10.0s /
    上限 30.0s）—— LTC II 那种"弹夹 10 发 × 短装填 2.0s"的车打满一梭 ~18s，再按
    绝对 10s 切就会把满弹夹劈成两句（2026-11-15 实机）。**开梭即定**，一梭中途不按发
    重算（⛔ 打一半改上限比切两梭更难解释）。
    短装填取静态表白板值（P4，不做实测校准）。

    v2.42：idle 那一项把**瞄准时间**并进来 —— 玩家实际的瞄准耗时与短装填是**并行**的，
    所以取 ``max``（⛔ 绝不写成 ``短装填 + K×aim``）。``aim_time_s`` 读不到时这一项
    整个不参与，逐字节退回 v2.38 公式。另有两道**物理闸**（打空 / 没补完）在
    ``Arbiter._fire_sequence_deadline`` 里叠到收口判定上（不写进本类的 ``deadline``）。

    命中归属（#3）：每一发占据 ``[本发, 下一发)`` 的时间窗，落在这个窗里的命中记到
    **那一发**头上 —— 用 ``now - FIRE_FLIGHT_OFFSET_S`` 把飞行时间折回去，于是"中"和
    "穿"天然对齐到同一发，不用猜。偏移目前借的是 :data:`FIRE_FLIGHT_OFFSET_S`（TODO）。

    只活在 :attr:`Arbiter._fire_seq` 里，出口时**转成** ``{fired, hit, pen, total}``
    的派生事件；类本身不进话术、不进日志格式串。
    """

    __slots__ = (
        "params",
        "drum",
        "started_at",
        "last_fired_at",
        "deadline",
        "margin_s",
        "cap_s",
        "fired",
        "hits",
        "pens",
        "total",
        "victims",
        "fired_at",
        "shot_hits",
        "shot_pens",
        # ---- v2.46：弹夹递减段的发数修正（只在出口用，不进 __eq__/窗口）----
        "clip_ref",
        "clip_fired",
        # ---- v2.48：换弹种退弹与开火的区分（同上的"只在出口用"）----
        "clip_shell",
        # ---- v2.51：蓄力齐射标记（mod v1.62 的 you_fired.salvo；整梭有一条为 True 即 True）----
        "salvo",
        # ---- v2.64：退弹清零防护的命中次数（只给 trace 用，不进出口 payload）----
        "clip_zero_ignored",
        # ---- v2.54：最近一次"真的掉弹"的时刻（闸 C：弹夹还在掉 → 不许收口）----
        "clip_drop_at",
        # ---- v2.42：两道物理闸的记账（只在收口判定里用，不影响 __eq__/话术）----
        "empty_seen_at",
        "pending_until",
        "close_reason_hint",
        # ---- v2.69：本梭最近一条事件的时间戳（同 tick 死亡豁免用）----
        "last_event_ts",
        # ---- v2.73：本梭的 alpha（比例门槛的唯一输入；None = 这梭没给/给的是脏值）----
        "alpha",
    )

    def __init__(
        self,
        params: VehicleClipParams,
        now: float,
        *,
        drum: bool,
        margin_s: float,
        max_s: float,
    ) -> None:
        self.params = params
        self.drum = drum
        self.started_at = now
        self.last_fired_at = now
        self.fired = 0
        self.hits = 0
        self.pens = 0
        self.total = 0
        self.victims: set[int] = set()
        self.fired_at: list[float] = []
        self.shot_hits: list[int] = []
        self.shot_pens: list[int] = []
        # v2.46：``clip_ref`` = 当前"单调递减段"的参照值（上一次看到的 ``clip_now``）；
        # ``clip_fired`` = 本梭在递减段里累计掉了几发。**只增不减**（回升 = 新段，只重
        # 置参照值），出口时与 ``fired`` 取 max（见 :meth:`fired_effective`）。
        self.clip_ref: int | None = None
        self.clip_fired = 0
        # v2.48：上一次记账时看到的弹种 —— 弹种变了就说明"这一段掉的是换弹种退掉的弹"。
        self.clip_shell: str | None = None
        # v2.51：蓄力齐射（mod v1.62）—— 整梭里任意一发 `salvo=True` 就置位，只增不减。
        self.salvo = False
        # v2.54：最近一次"真的掉弹"的时刻（``note_clip`` 的记账分支里写；``None`` = 还没掉过）。
        # 闸 C 只认它：弹夹还在掉 = 这一梭物理上没结束（真机 01:32 Vz.71 机关炮被劈成两句）。
        self.clip_drop_at: float | None = None
        # v2.64：被"退弹清零防护"拦下的次数（只用于 trace；⛔ 不进任何话术/payload）。
        self.clip_zero_ignored = 0
        self.deadline = now
        # v2.44：本梭的窗口上限（秒）。**开梭那一刻**由 :meth:`Arbiter._start_fire_sequence`
        # 按本车算好传进来（= :func:`clip_cap_eff`），之后每来一发都沿用同一个值 ——
        # 中途换车/换炮绝不动这一梭的上限，否则同一梭会被两种上限切成两段。
        self.cap_s = max(0.0, float(max_s))
        # v2.42：``clip_now == 0`` 第一次被看到的那一刻（闸 A 的 1.0s 命中宽限起点）与
        # 闸 B 推出来的"最早收口时刻"（只在物理上还没补完时有效），以及收口原因提示。
        self.empty_seen_at: float | None = None
        self.pending_until: float | None = None
        self.close_reason_hint: str | None = None
        # v2.69：最近一条 you_fired / you_shot 的事件时间戳（不是 `now`）。收口时写进
        # payload 的 `_event_ts`，与 `_death_event_ts` 比 —— 只有「≤ 死亡」才放行。
        self.last_event_ts: float | None = None
        # v2.73：比例门槛的输入（``you_shot.payload.alpha``）。整梭取**最大**的那个：
        # 同一梭同一门炮本来就是同一个值；多目标时按最保守的门槛算（与降频同向）。
        # ⛔ None 不参与合并：老 mod / None / 0 / 脏值都不许把已有的 alpha 冲掉。
        self.alpha: float | None = None
        self._recompute_deadline(margin_s=margin_s, max_s=max_s)

    def note_alpha(self, alpha: float | None) -> None:
        """v2.73：记下这一梭的 alpha（只增不减的合并，口径见 :attr:`alpha`）。"""
        if alpha is not None and (self.alpha is None or alpha > self.alpha):
            self.alpha = alpha

    def _recompute_deadline(self, *, margin_s: float, max_s: float) -> None:
        """P2 的窗口公式；每来一发都重算。

        v2.38：余量按**短装填分档**（:func:`fire_margin_for`）—— 短装填越短余量越小，
        T50/51（1.5s）拿到 1.5s（生效 idle = 3.0s），不再被 0.6s 的检测抖动余量劈梭。
        ``short ≤ 1.0s`` 的连发炮仍用配置里的 ``margin_s``（``clip_burst_margin_s``，
        默认 0.6）—— 那个键的语义与默认值都不动。

        v2.44：第三项的上限取 ``max_s``（= 调用方按本车算好的 :func:`clip_cap_eff`，
        下限 10s / 上限 30s），不再是固定的 ``clip_burst_max_s``。``max_s`` 同时记进
        :attr:`cap_s`，``_fire_sequence_deadline`` / ``_maybe_close_fire_sequence`` /
        ``_close_fire_sequence`` 都读它，保证"这一梭按哪条上限收的口"全程一致。

        车辆参数缺失（``clip_capacity`` / ``short_reload_s`` 为 ``None`` 或脏值）时与
        :func:`clip_cap_eff` 同一把尺子：容量按 1 发、短装填按 0 秒兜底，绝不抛异常。
        """
        capacity = self.params.clip_capacity
        if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1:
            capacity = 1
        short = self.params.short_reload_s
        if isinstance(short, bool) or not isinstance(short, (int, float)):
            short = 0.0
        short = max(0.0, float(short)) if math.isfinite(float(short)) else 0.0
        margin = fire_margin_for(short, base_margin_s=margin_s)
        self.margin_s = margin
        first_bound = self.started_at + short * (capacity - 1) + margin
        idle_bound = self.last_fired_at + short + margin
        # v2.42：瞄准时间只与短装填**取 max**（并行关系，⛔ 绝不相加）。
        # 缺失 / 脏值（None / bool / 非数字 / NaN / Inf / <=0）→ 这一项整个不参与，
        # idle_bound 与 v2.38 逐字节相同（回归锚点）。
        aim = self.params.aim_time_s
        if isinstance(aim, (int, float)) and not isinstance(aim, bool):
            aim_value = float(aim)
            if math.isfinite(aim_value) and aim_value > 0.0:
                idle_bound = self.last_fired_at + max(
                    short + margin, CLIP_AIM_K * aim_value + CLIP_AIM_JITTER_S
                )
        self.cap_s = max(0.0, float(max_s))
        self.deadline = min(first_bound, idle_bound, self.started_at + self.cap_s)

    def add_fired(
        self,
        now: float,
        *,
        margin_s: float,
        max_s: float,
        event_ts: float | None = None,
    ) -> bool:
        """又开了一发；超过 :data:`FIRE_MAX_SHOTS` 返回 ``False``（脏数据兜底）。"""
        if len(self.fired_at) >= FIRE_MAX_SHOTS:
            return False
        self.fired += 1
        self.fired_at.append(now)
        self.shot_hits.append(0)
        self.shot_pens.append(0)
        self.last_fired_at = now
        if event_ts is not None:
            self.last_event_ts = event_ts
        self._recompute_deadline(margin_s=margin_s, max_s=max_s)
        return True

    def note_clip(
        self,
        clip_now: int | None,
        *,
        shell: str | None = None,
        now: float | None = None,
    ) -> str | None:
        """v2.46：把这一帧的 ``me.gun.clip_now`` 折进本梭的发数（**纯记账，不判窗口**）。

        返回：v2.64 起被"退弹清零防护"拦下时返回原因串 ``"clip_drop_to_zero_ignored"``
        （调用方只拿它写一行 trace），其余一律 ``None``（老调用方忽略返回值，行为不变）。

        背景（2026-11-15 实测）：机关炮一梭只回调一次 ``onVehicleShot``，``you_fired``
        于是恒 1~2 条，而同一窗口里 ``clip_now`` 从 64 掉到 3 —— 旧口径下出口
        ``fired=1 / hit=25``，被 ``bad_count_invariant``（``hit > fired``）整梭丢掉。

        规则（规格原文）::

            fired = max(you_fired 条数, clip 单调递减段内的累计差值)

        * **只在单调递减段内累加**：``clip_now < 参照值`` → ``clip_fired += 差值``；
        * ``clip_now > 参照值``（重装 / 补弹 / 弹鼓回升）→ **视为新段**：只重置参照值，
          已经打出去的 ``clip_fired`` 不清零（这一梭确实打了那么多发；清零会少算）；
        * ``clip_now == 参照值`` → 没事发生；
        * 第一帧（``clip_ref is None``）只建参照值 —— 这一发的发数已经由 ``you_fired``
          记过了，绝不重复计；
        * ``None`` / bool / 负数 → 整帧跳过（脏值不是事实，⛔ 不猜、不 clamp 成 0）。

        单一数据源：只由 :meth:`Arbiter._maybe_close_fire_sequence` 每帧喂一次；窗口
        截止时间、两道物理闸、命中归属**一个字节都不读这里**（发数只影响出口口径）。
        """
        if isinstance(clip_now, bool) or not isinstance(clip_now, int) or clip_now < 0:
            # v2.48：脏帧也要把弹种记账推进，否则下一帧"弹种变了"会被判重
            if shell is not None:
                self.clip_shell = shell
            return
        # ---- v2.48（2026-11-21 实机）：**换弹种不是开火** ----
        # 现场（19:19:55 那一梭）：打掉 1 发（``clip 4→3``）后切弹种，弹鼓被退空
        # （``3→0``，同一帧 mod 已经报 ``shell=AP``），v2.46 的递减段把这次"退弹"
        # 记成 2 发 → 出口 ``fired = max(you_fired=1, clip_fired=3) = 3`` → 说
        # 「三发全飞，这梭子白打了。」（玩家实际只打了 1 发，甚至可能 0 发）。
        # 判据：本帧弹种与上次记账的弹种**不同** → 这一段掉的是"换弹种退掉的弹"，
        # **只重置参照值，一个发数都不记**；``clip_fired`` 不清零（换弹种之前真打出去
        # 的发数还得留着）。
        # ⚠️ 实机两次换弹种（19:11:14 / 19:19:58）mod 都是**同一帧**报出
        # ``shell`` 与 ``clip=0/4``，所以"退弹差值"落在这一帧里；若将来出现
        # "先掉 0、下一帧才变弹种"的读法，那一段仍会被算成发数（已知残余风险）。
        if shell is not None and self.clip_shell is not None and shell != self.clip_shell:
            self.clip_shell = shell
            self.clip_ref = clip_now
            return
        if shell is not None:
            self.clip_shell = shell
        ref = self.clip_ref
        if ref is None:
            self.clip_ref = clip_now
            return
        # ---- v2.64：退弹清零防护（补 #29.7 已知残余）----
        # 现场风险：读法若是"clip 先掉到 0、下一帧才变 shell"，v2.48 那条"同帧换弹种"的闸
        # 拦不住 → 掉到 0 的那段会被算成发数（`fired` 虚高、整梭话术数字错）。
        # 判据（全满足才拦）：`clip_now == 0` 且本梭至今**没有一条 you_fired**（`fired == 0`）
        # 且参照值 >= 2 —— 一梭还没开过火却整夹清零，只能是退弹/换弹，不是打空。
        # 动作：只重置参照值、**不累加 `clip_fired`**、**不写 `clip_drop_at`**（闸 C 也不许被它点着）。
        # ⛔ 不新增任何用户可见话术；`fired >= 1` 的真打空、`ref < 2`、脏值一律走原路径。
        if clip_now == 0 and self.fired == 0 and ref >= 2:
            self.clip_ref = 0
            self.clip_zero_ignored += 1
            return "clip_drop_to_zero_ignored"
        if clip_now < ref:
            self.clip_fired += ref - clip_now
            self.clip_ref = clip_now
            # v2.54（闸 C 的唯一数据源）：**真的掉弹**了 → 记下这一帧的时刻。
            # ⛔ 只在这条"真正记账"的分支里写：换弹种退弹（上面那条 early-return）、
            # 建参照值的第一帧、脏值都不算"还在打"。
            if now is not None:
                self.clip_drop_at = now
        elif clip_now > ref:
            # 回升 = 重装/补弹 → 新段：参照值跟着抬上去，否则后面的递减会被"参照值
            # 还停在低位"吃掉（64→60 相对旧参照 24 会被判成回升，一发都不记）。
            self.clip_ref = clip_now

    @property
    def fired_effective(self) -> int:
        """这一梭**实际开了几发**（v2.46）：``you_fired`` 条数与弹夹差值的较大者。

        ``max`` 而不是相加：``you_fired`` 已经数过的那几发，弹夹差值里同样含着，
        相加等于把同一发数两遍。单发/弹夹 2~6 发的车两条路的值通常相等，取 max 后
        行为与 v2.45 逐字节相同。
        """
        return max(self.fired, self.clip_fired)

    def attribute(self, now: float) -> int:
        """命中时刻 → 该记到**第几发**头上（#3 的时间窗）。"""
        moment = now - FIRE_FLIGHT_OFFSET_S
        index = 0
        for position, fired_at in enumerate(self.fired_at):
            if fired_at <= moment:
                index = position
            else:
                break
        return index

    def add_pen(self, index: int, victim: int, dmg: int, *, event_ts: float | None = None) -> None:
        """一击穿：穿数 +1、伤害累加，并记到那一发头上。"""
        self.pens += 1
        self.total += dmg
        self.victims.add(victim)
        self.shot_pens[index] += 1
        if event_ts is not None:
            self.last_event_ts = event_ts

    def add_hit(self, index: int, victim: int, *, event_ts: float | None = None) -> None:
        """一次命中未穿（``dmg == 0``）：中数 +1，并记到那一发头上。"""
        self.hits += 1
        self.victims.add(victim)
        self.shot_hits[index] += 1
        if event_ts is not None:
            self.last_event_ts = event_ts


def _you_shot_fields(payload: object) -> tuple[int | None, int | None]:
    """``you_shot`` 的 payload → ``(victim_id, dmg)``；读不懂就 ``(None, None)``。

    读端义务（协议 v1.53，⛔ 不猜、不拿别的字段顶）：
      * ``victim_id`` 必须是**整数**（``bool`` 不算，``"12"`` / ``None`` / 缺键都不算）；
      * ``dmg`` 必须是**正整数**（``0`` / 负数 / ``bool`` / 字符串 / 缺键 → 丢弃）——
        ``dmg=0`` 是"没打穿/0 伤害"的脏值，报"打了 0"没有任何意义。

    两个字段缺任何一个都返回 ``None``：调用方（``_absorb_shots``）据此丢弃并记一行
    ``drop you_shot reason=bad_payload(...)``，**绝不**拿 ``gun`` / ``victim_id`` 去凑数字。
    """
    if not isinstance(payload, dict):
        return None, None
    victim = payload.get("victim_id")
    if isinstance(victim, bool) or not isinstance(victim, int):
        return None, None
    dmg = payload.get("dmg")
    if isinstance(dmg, bool) or not isinstance(dmg, int) or not 1 <= dmg <= YOU_SHOT_MAX_DMG:
        return None, None
    return victim, dmg


def _you_shot_result_fields(payload: object) -> tuple[int | None, int | None]:
    """v2.36：``you_shot`` → ``(victim_id, dmg)``，**保留 ``dmg == 0``**（命中未穿）。

    与 :func:`_you_shot_fields` 的唯一区别就是 ``0`` 的语义：v2.33 把 ``dmg=0`` 当
    "脏值/没打穿"直接丢，v2.36 在**开火序列引擎**里把它读成"中"（三层计数里的中层）。

    ⚠️ TODO(BURST_SPEECH.md #9.1)：跳弹到底响哪个回调（``onVehicleHit`` 带 0 伤害 /
    ``showDamageFromShot`` / 其它）**还没取证** —— 这里按"带 0 伤害"读，等 v1.54 的
    探针数据回来再改这一行；读不到就只影响"中"这一层，发/穿两层不受影响。

    v2.74：``_fire_seq is None``（命中回来时序列已关）时 —— ``arc == true``（火炮弹道）
    合成一条**单发**形状（``fire_burst`` + ``fired=1``）走既有单发档，**不再**丢
    ``no_fire_seq``；``arc != true`` 仍按 v2.69 的 ``coax_rocket`` / 主炮静默原样处理。
    """
    if not isinstance(payload, dict):
        return None, None
    victim = payload.get("victim_id")
    if isinstance(victim, bool) or not isinstance(victim, int):
        return None, None
    dmg = payload.get("dmg")
    if isinstance(dmg, bool) or not isinstance(dmg, int):
        return None, None
    if dmg == 0:
        return victim, 0
    if not 1 <= dmg <= YOU_SHOT_MAX_DMG:
        return None, None
    return victim, dmg


def _you_shot_gun(payload: object) -> int | None:
    """``you_shot.gun`` → 炮管编号；缺键 / 非 int / bool → ``None``。

    v2.69 只认 ``gun != 0`` 的副武器降级；缺键（老 mod）不猜成主炮，也不猜成副炮。
    """
    if not isinstance(payload, dict):
        return None
    gun = payload.get("gun")
    if isinstance(gun, bool) or not isinstance(gun, int):
        return None
    return gun


def _you_shot_arc(payload: object) -> bool:
    """v2.74：``you_shot.payload.arc`` → 这一发是不是**火炮弹道**（``bool``，mod 给）。

    读端义务（规格 J-插件 #规则 1，⛔ 不猜）：
      * **只认字面量 ``True``**：``False`` / **缺键** / ``1`` / ``"true"`` / 其它脏值
        一律 ``False`` —— 缺省视为 ``false``，弹夹车 / 普通车的行为一个字节都不变；
      * 只有 ``arc == True`` 时，``no_fire_seq``（命中回来时开火序列已关）才允许
        回落到**单发命中**渲染，其余情况仍照原样丢弃并记 ``drop … reason=no_fire_seq``。

    ⚠️ 协议里它是布尔；不把 ``1`` 当 ``True`` 是有意的（``_allowed_payload`` 也一律
    丢布尔 = 防"True 当数字 1"那类静默 bug 的同一条纪律）。
    """
    if not isinstance(payload, Mapping):
        return False
    return payload.get("arc") is True


def _you_shot_alpha(payload: object) -> float | None:
    """v2.73：``you_shot.payload.alpha`` → 正有限 float；其余一律 ``None``（**跳过比例门槛**）。

    ``alpha`` 是 mod 给的"这一发/这一梭的基准伤害"（``you_shot.payload.alpha``）。
    读端义务（规格 v2.73 #规则 2，⛔ 不猜、不拿默认值顶替）：
      * ``None`` / **缺键** / ``0`` / 负数 / bool / 字符串 / NaN / Inf → ``None``；
        ——None 不是"伤害太小"，而是"这车没有基准"（动态伤害车、自行火炮、查不到表的车），
        调用方据此**不做**比例门槛；
      * 只有 int / float 且 ``> 0`` 才算有效值（bool 不算数字）。
    """
    if not isinstance(payload, Mapping):
        return None
    alpha = payload.get("alpha")
    if isinstance(alpha, bool) or not isinstance(alpha, (int, float)):
        return None
    value = float(alpha)
    if not math.isfinite(value) or value <= 0.0:
        return None
    return value


def _alpha_ratio_threshold(alpha: float) -> int:
    """v2.73：``0.3 × alpha`` → int 门槛（**四舍五入**，正数 half-up ≈ py2 ``round``）。

    ⛔ 全仓只此一处把比例换算成整数：判定（``total >= threshold``）与日志
    ``alpha_ratio(0.3*550=165)`` 用的是**同一个**数，复盘时不会出现"日志写 49、
    判定按 50 比"这种对不上的账。
    """
    return int(YOU_SHOT_ALPHA_RATIO * float(alpha) + 0.5)


def _you_fired_fields(payload: object) -> tuple[int | None, int | None]:
    """``you_fired`` 的 payload → ``(fire_idx, gun)``；读不懂就 ``(None, None)``。

    协议 v1.54：``{"fire_idx": int, "gun": int}``，**每开一发一条**（与中没中无关）。

    * ``fire_idx`` 是写端的本局序号：只当身份/排障用，**不参与**窗口判定
      （窗口只看时间，见 :class:`FireSequence`）；
    * ``gun`` 是炮管编号（多管车会变），只进日志，缺了也不影响开火计数（给 ``None``）；
    * ``fire_idx`` 缺键 / 不是非负整数 → ``(None, None)``：调用方丢弃这一条并记一行
      ``drop you_fired reason=bad_payload(fire_idx)``，**绝不抛异常**。
    """
    if not isinstance(payload, dict):
        return None, None
    index = payload.get("fire_idx")
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        return None, None
    gun = payload.get("gun")
    if isinstance(gun, bool) or not isinstance(gun, int):
        gun = None
    return index, gun


def _you_fired_salvo(payload: object) -> bool:
    """v2.51：``you_fired.payload.salvo`` → 这一次是不是**蓄力齐射**。

    协议 v1.62：``salvo`` 是 bool；**缺字段（老 mod）/ 脏值一律按 False**（向后兼容）。
    ⛔ 只认字面 ``True``：``"true"`` / ``1`` / ``None`` 都不算齐射 —— 宁可当单发，
    也不许把"不知道"念成"齐射"。
    """
    if not isinstance(payload, dict):
        return False
    return payload.get("salvo") is True


def _count_invariant_violation(payload: object) -> str | None:
    """v2.45：整梭汇总的硬不变量 **穿 ⊆ 中 ⊆ 发**；破了返回带原始四个数的原因串。

    「中」= 命中总数（**含穿透**），所以合法关系是::

        0 <= pen <= hit <= fired        # 穿 ⊆ 中 ⊆ 发
        「未穿」= hit - pen             # 派生值
        「打飞」= fired - hit

    数据端把同一发既算"中"又算"穿"、或者命中数多于开火数（``hit=2 / pen=3``、
    ``pen=6 / fired=5``）时，任何一句播报都会是假话（「五发二中三穿」）——
    调用方据此**不播**，只留一行
    ``drop you_shot reason=bad_count_invariant(fired=… hit=… pen=… total=…)``。

    返回 ``None`` = 不变量成立**或**关键计数读不出来（脏 payload 交给各自的校验分支，
    这里不抢它们的 reason）。纯函数：只看 payload，无副作用、不取时钟。
    """
    if not isinstance(payload, Mapping):
        return None
    fired = _as_count(payload.get("fired"))
    hits = _as_count(payload.get("hit"))
    pens = _as_count(payload.get("pen"))
    if fired is None or hits is None or pens is None:
        return None
    if 0 <= pens <= hits <= fired:
        return None
    total = _as_count(payload.get("total"))
    return (
        f"bad_count_invariant(fired={fired} hit={hits} pen={pens} "
        f"total={'?' if total is None else total})"
    )


def _absorb_shots(self, fresh: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """v2.33：把本帧的 ``you_shot`` 收进 burst 缓存，并从候选里**摘掉**。

    v2.35 起分流只剩两档（不再按短装填 1.0s 分）：

      * **非弹鼓车** → 进 :class:`ClipBurstWindow` 整梭累计窗口，窗口结束才一次性
        转成待出口的 burst（同目标合并、不同目标各一条）；
      * **弹鼓 / 自动装填 / 参数缺失** → 维持 v2.33 的逐发实时 +
        ``BURST_GAP_S`` 合并，时序一个字节都不动。

    返回"剩下的候选"（除了 ``you_shot`` 全部原样保留、顺序不变）。原始事件**绝不**
    直接渲染（否则一梭子会变成一句一发），出口只有派生层合成的 ``{n, total}`` 那一条。

    读端义务（协议 v1.53，⛔ 不猜、不拿别的字段顶）：
      * ``victim_id`` 必须是 int（bool 不算）；缺键 / null / 字符串 → 丢弃；
      * ``dmg`` 必须是 **正整数**（``0`` / 负数 / bool / 字符串 → 丢弃）；
      * 脏 payload 只在 ``drop you_shot reason=bad_payload(...)`` 里留一行，**不崩**。

    v2.36：本局见过 ``you_fired`` 之后，这里只做**计数**（见
    :meth:`_absorb_shot_results`）—— 窗口与逐发合并都不再参与，骨架已经是开火事实。
    """
    if self._fire_seen:
        return self._absorb_shot_results(fresh, now)
    ctx = self._clip_ctx or {}
    window_mode = bool(ctx.get("window"))
    params = ctx.get("params")
    if (
        window_mode
        and self._clip_window is not None
        and isinstance(params, VehicleClipParams)
        and self._clip_window.params.key != params.key
    ):
        # 换车/换炮：上一台车的窗口不能借给新炮用。
        self._close_clip_window(reason="vehicle_changed")
    if window_mode:
        # 换到累计模式前，把逐发缓存里可能攒了一半的梭先收干净（不丢）。
        for victim in list(self._shot_bursts):
            self._finish_shot_burst(victim)
    elif self._clip_window is not None:
        # 换到弹鼓/参数缺失的逐发路径：上一梭已攒的部分照常出口，窗口到此为止。
        self._close_clip_window(reason="vehicle_changed")
    self._maybe_close_clip_window(now)

    kept: list[dict[str, Any]] = []
    for event in fresh:
        if str(event.get("id")) != YOU_SHOT_EVENT_ID:
            kept.append(event)
            continue
        victim, dmg = _you_shot_fields(event.get("payload"))
        if victim is None or dmg is None:
            self._log_drop(YOU_SHOT_EVENT_ID, "bad_payload(victim_id/dmg)")
            continue
        # v2.73：比例门槛的输入（None = 这车没有基准 → 跳过门槛，别拿 0 顶替）。
        alpha = _you_shot_alpha(event.get("payload"))
        if window_mode:
            window = self._clip_window
            if window is None or now >= window.deadline:
                # 上一窗已到点（或这一发就是窗口后的新一梭）：先把它转成待出口。
                self._maybe_close_clip_window(now)
                self._start_clip_window(ctx, now)
                window = self._clip_window
            if window is not None:
                window.add(
                    victim,
                    dmg,
                    now,
                    margin_s=self.clip_burst_margin_s,
                    max_s=self.clip_burst_max_s,
                    alpha=alpha,
                )
            continue
        burst = self._shot_bursts.get(victim)
        if burst is not None and now - burst.last_ts >= BURST_GAP_S:
            # 上一梭的静默期已经够了：这一发属于**新的一梭**。
            self._finish_shot_burst(victim)
            burst = None
        if burst is None:
            self._shot_bursts[victim] = ShotBurst(1, dmg, now, alpha=alpha)
        else:
            burst.add(dmg, now, alpha=alpha)
    return kept


def _absorb_shot_results(self, fresh: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """v2.36：``you_shot`` 只做**计数**（中 / 穿），记进当前开火序列。

    与 v2.33 的区别：这里**不**开窗口、**不**按 victim 分梭 —— 骨架已经由
    ``you_fired`` 定好了。``dmg == 0`` 是"命中但没穿"（中），``dmg > 0`` 是"穿"。
    ⚠️ ``dmg == 0`` 的口径等 v1.54 的跳弹探针取证（BURST_SPEECH.md #3 / #9.1）：
    现在按"onVehicleHit 带 0 伤害 = 未击穿"读，取证后可能要改这一行。
    """
    kept: list[dict[str, Any]] = []
    for event in fresh:
        if str(event.get("id")) != YOU_SHOT_EVENT_ID:
            kept.append(event)
            continue
        victim, dmg = _you_shot_result_fields(event.get("payload"))
        if victim is None or dmg is None:
            self._log_drop(YOU_SHOT_EVENT_ID, "bad_payload(victim_id/dmg)")
            continue
        # v2.73：比例门槛的输入（None = 这车没有基准 → 跳过门槛）。
        alpha = _you_shot_alpha(event.get("payload"))
        sequence = self._fire_seq
        if sequence is None:
            # ---- v2.74：火炮弹道（arc == true）的 no_fire_seq 不再丢弃 ----
            # 真机 T92 HMC（2026-11-28 17:15–17:22）：火炮弹道飞行时间远超射击序列
            # 窗口（short 2.5s / cap 10s），命中回来时序列已关 → 整局命中一句都没播。
            # 规格 J-插件 #规则 2/3：**只对火炮放开**，按**单发命中**渲染（沿用
            # ``you_shot`` 单发档话术）；``arc != true``（含缺键）走下面原路径，
            # 弹夹车 / 普通车行为一个字节不变。
            if _you_shot_arc(event.get("payload")):
                # 形状照抄 ``_flush_fire_bursts`` 的单发出口（``fired == 1``）：
                # 渲染层因此复用既有单发档 —— 打穿 → ``single``「打了 N。」；
                # 未穿 → ``shot_blocked``「没打穿他。」。⛔ 不新造模板、不新造事件 id。
                total = dmg if dmg > 0 else 0
                pen = 1 if dmg > 0 else 0
                payload: dict[str, Any] = {
                    "fired": 1,
                    "hit": 1,
                    "pen": pen,
                    "total": total,
                    "n": pen,
                    "fire_burst": True,
                }
                # v2.73：比例门槛照旧（只有真打穿才带 alpha；火炮通常给 None → 只受冷却）。
                if alpha is not None and total > 0:
                    payload["alpha"] = alpha
                kept.append(
                    {
                        "seq": event.get("seq"),
                        "id": YOU_SHOT_EVENT_ID,
                        "ts": event.get("ts"),
                        "payload": payload,
                    }
                )
                self._shot_diag = (victim, 1, total, False, False, 1, 0.0)
                self._fire_diag = (1, 1, pen)
                self._log("arc hit victim=%d dmg=%d", victim, dmg)
                continue
            # v2.69：副武器（gun != 0）没有 you_fired，不能把整条命中静默丢掉。
            # 主炮（gun == 0 / 缺键）维持原样：晚到的结果只留一行 no_fire_seq。
            gun = _you_shot_gun(event.get("payload"))
            if gun is not None and gun != 0:
                total = dmg if dmg > 0 else 0
                payload: dict[str, Any] = {
                    "coax_rocket": True,
                    "n": 1,
                    "total": total,
                }
                # v2.73：只有真打穿才带 alpha（未穿不吃比例门槛，与其它出口同一口径）。
                if alpha is not None and total > 0:
                    payload["alpha"] = alpha
                kept.append(
                    {
                        "seq": event.get("seq"),
                        "id": YOU_SHOT_EVENT_ID,
                        "ts": event.get("ts"),
                        "payload": payload,
                    }
                )
                self._shot_diag = (victim, 1, total, False, False, 0, 0.0)
                self._fire_diag = None
                self._log("coax_rocket hit victim=%d dmg=%d gun=%d", victim, dmg, gun)
                continue
            # 这一发的结果晚到了（窗口已收口）：不回头改已经说出口的数，只留一行。
            self._log_drop(YOU_SHOT_EVENT_ID, "no_fire_seq")
            continue
        sequence.note_alpha(alpha)
        index = sequence.attribute(now)
        event_ts = _event_timestamp(event)
        if dmg > 0:
            sequence.add_pen(index, victim, dmg, event_ts=event_ts)
        else:
            sequence.add_hit(index, victim, event_ts=event_ts)
    return kept


# ------------------------------------------------ v2.36：开火序列（you_fired）
def _absorb_fired(
    self, fresh: list[dict[str, Any]], now: float, me: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """把本帧的 ``you_fired`` 收进 :class:`FireSequence`，并从候选里**摘掉**。

    一梭 = 一串 ``you_fired``（BURST_SPEECH.md #0：爆发骨架是"开火事实"，不是
    "命中结果"）。返回"剩下的候选"（除了 ``you_fired`` 全部原样保留、顺序不变）——
    原始事件**绝不**直接渲染，出口只有序列收口时合成的那一条。

    读端义务（协议 v1.54）：``fire_idx`` 必须是 int；缺键 / 脏值只丢那一条并记一行
    ``drop you_fired reason=bad_payload(fire_idx)``，**不抛异常、不整条链静默** ——
    状态旗 ``_fire_seen`` 也不翻，于是这一局继续按 v2.35 骨架降级。

    v2.42：``me`` 传进来只为一件事 —— 如果上一梭到了时间但在**物理上还没完**
    （闸 A/B，见 ``_fire_sequence_deadline``），这一发要接着算同一梭，不能劈开。
    """
    kept: list[dict[str, Any]] = []
    for event in fresh:
        if str(event.get("id")) != FIRE_EVENT_ID:
            kept.append(event)
            continue
        index, gun = _you_fired_fields(event.get("payload"))
        if index is None:
            self._log_drop(FIRE_EVENT_ID, "bad_payload(fire_idx)")
            continue
        self._note_fired(
            now,
            index,
            gun,
            salvo=_you_fired_salvo(event.get("payload")),
            me=me,
            event_ts=_event_timestamp(event),
        )
    return kept


def _note_fired(
    self,
    now: float,
    index: int,
    gun: int | None,
    *,
    salvo: bool = False,
    me: dict[str, Any] | None = None,
    event_ts: float | None = None,
) -> None:
    """收一发开火：第一条合法 ``you_fired`` 顺手把引擎从 v2.35 切过来。

    ⚠️ 只在**开新序列**和**收口**时各打一行日志：``you_fired`` 是每发一条，
    机关炮一秒十几条，逐发打会把 ``arbiter:`` 那套安静帧日志淹掉。

    v2.42：判断"上一梭已经结束"时同样走 :meth:`_fire_sequence_deadline` ——
    物理上还没打空/还没补完的一梭不会因为时间到了就被这一发劈成两段。
    """
    if not self._fire_seen:
        self._switch_to_fire_engine()
    sequence = self._fire_seq
    if sequence is not None:
        gun_state = gun_state_from((me or {}).get("gun"))
        if now >= self._fire_sequence_deadline(sequence, now, gun_state):
            # 上一梭已经到点（停手超时 / 撞软上限 / 打空宽限到）：先收口，这一发开新的一梭。
            self._close_fire_sequence(reason=sequence.close_reason_hint or "deadline", gun=gun_state)
            sequence = None
    if sequence is None:
        sequence = self._start_fire_sequence(now)
        if sequence is None:
            return
        self._log(
            "fire seq start vehicle=%s gun=%s idx=%d deadline=%.2fs margin=%.2fs short=%.2fs cap=%.2fs",
            sequence.params.key,
            "?" if gun is None else gun,
            index,
            sequence.deadline,
            sequence.margin_s,
            sequence.params.short_reload_s,
            sequence.cap_s,
        )
    if not sequence.add_fired(
        now,
        margin_s=self.clip_burst_margin_s,
        max_s=sequence.cap_s,
        event_ts=event_ts,
    ):
        self._log_drop(FIRE_EVENT_ID, f"too_many_shots(n={FIRE_MAX_SHOTS})")
    if salvo:
        # v2.51：整梭里只要有一发是齐射就置位（只增不减）；出口由 ``_close_fire_sequence``
        # 写进 payload，渲染端据此走 `salvo_hit` / `salvo_miss` 两档。
        sequence.salvo = True


def _switch_to_fire_engine(self) -> None:
    """本局第一次见到合法 ``you_fired``：骨架从 v2.35 切到开火序列。

    切换时把 v2.35 攒着的那点状态**清掉**（记一行日志）：同一梭马上会被
    ``you_fired`` 重新数一遍，不清理就会重复播报（同一发既算"命中"又算"开了火"）。
    一次性代价，且只在"写端升到 v1.54 的那一梭"发生。
    """
    dropped = len(self._shot_bursts) + len(self._shot_done)
    if self._clip_window is not None:
        dropped += len(self._clip_window.groups)
    self._shot_bursts.clear()
    self._shot_done.clear()
    self._clip_window = None
    self._shot_diag = None
    self._fire_seen = True
    if dropped:
        self._log("drop %s reason=engine_switch n=%d", YOU_SHOT_EVENT_ID, dropped)


def _clip_cap_eff(self, params: VehicleClipParams) -> float:
    """v2.44：本梭窗口上限（秒）—— 按本车弹夹容量放宽。

    纯计算，委托给 :func:`clip_cap_eff`；三个配置量取自构造参数
    （``clip_cap_k`` / ``clip_cap_hard`` / ``clip_cap_base``）。
    ⛔ 只影响**窗口上限**：打空立刻收口、短装填未完不收口、瞄准加成、余量都不经这里。
    """
    return clip_cap_eff(
        params.short_reload_s,
        params.clip_capacity,
        k=self.clip_cap_k,
        hard=self.clip_cap_hard,
        base=self.clip_cap_base,
    )


def _start_fire_sequence(self, now: float) -> FireSequence | None:
    """按本帧车辆的短装填 / 容量开一条新序列（参数缺失走 1.0s / 单发兜底）。

    v2.38：这里传的 ``margin_s`` 是**≤1.0s 档的 base**（``clip_burst_margin_s``，默认 0.6）；
    更长的短装填由 :meth:`FireSequence._recompute_deadline` 用
    :func:`fire_margin_for` 分档解析，所以调用方不需要自己算。

    v2.44：``max_s`` 传的是**按本车算好的** :func:`clip_cap_eff`（不是全局
    ``clip_burst_max_s``）—— 开梭即定，之后每一发都沿用这一条上限。
    """
    ctx = self._clip_ctx or {}
    params = ctx.get("params")
    if not isinstance(params, VehicleClipParams):
        return None
    self._fire_seq = FireSequence(
        params,
        now,
        drum=bool(ctx.get("drum")),
        margin_s=self.clip_burst_margin_s,
        max_s=self._clip_cap_eff(params),
    )
    return self._fire_seq


def _maybe_close_fire_sequence(self, now: float, me: dict[str, Any] | None = None) -> None:
    """窗口到点就收口（每帧都调：**没有新事件也要收**）。

    v2.42：收口时刻不再只看时间 —— 叠上两道**物理闸**（打空 / 没补完），
    见 :meth:`_fire_sequence_deadline`。``me`` 只用来读本帧 ``me.gun`` 的只读字段；
    拿不到就等于"没有物理闸"，退回纯时间判据（与 v2.41 完全一致）。
    """
    sequence = self._fire_seq
    if sequence is None:
        return
    gun = gun_state_from((me or {}).get("gun"))
    # v2.69：同 tick 死亡 —— 帧里的 alive=False 不代表「这条开火发生在死后」。
    # 本梭最近一条事件 ≤ 阵亡时间 → 立刻收口，交给 `_flush_fire_bursts` 的同一道豁免；
    # 严格晚于死亡（或任一时刻缺失）→ 不在这里收口，交给原死亡闸整梭丢掉。
    if (
        isinstance(me, dict)
        and me.get("alive") is False
        and sequence.last_event_ts is not None
        and self._death_event_ts is not None
        and sequence.last_event_ts <= self._death_event_ts
    ):
        self._close_fire_sequence(reason="death", gun=gun)
        return
    # v2.46：先记这一帧的弹夹读数（机关炮一梭只回调一次 you_fired，发数只能靠它补）。
    # ⛔ 顺序：**先记账、再判窗口** —— 收口那一帧的弹夹读数也要落进这一梭的发数。
    if gun is not None:
        # v2.48：把弹种带进去 —— 换弹种会把弹鼓退空，那一段掉的是"退弹"，不是开火。
        # v2.54：把本帧 now 也传进去 —— 闸 C（弹夹还在掉 → 不许收口）只认这个时刻。
        clip_guard = sequence.note_clip(gun.clip_now, shell=gun.shell_type, now=now)
        if clip_guard:
            # v2.64：退弹清零防护触发 → 留一行可辨识的 trace（⛔ 不是 `_log_drop`，
            # 它不影响播报、不进面板原因表）。
            self._log("clip guard: reason=%s fired=%d clip=%s ref=%s n=%d",
                      clip_guard, sequence.fired, gun.clip_now,
                      sequence.clip_ref, sequence.clip_zero_ignored)
    if now < self._fire_sequence_deadline(sequence, now, gun):
        return
    # 只为日志可读：撞的是本梭的总跨度上限（v2.44 起 = 按容量放宽后的 clip_cap_eff），
    # 还是 P2 的发数/停手边界。
    hit_cap = sequence.cap_s > 0.0 and now >= sequence.started_at + sequence.cap_s - 1e-9
    self._close_fire_sequence(
        reason=sequence.close_reason_hint or ("soft_cap" if hit_cap else "deadline"),
        gun=gun,
    )


def _fire_sequence_deadline(self, sequence: FireSequence, now: float, gun: GunState | None) -> float:
    """v2.42：时间 deadline + 两道物理闸 → 这一帧的**有效收口时刻**（顺带记账）。

    闸 A（打空）：``clip_now == 0`` 且本梭 ≥1 发 —— 这一梭物理上已经结束。

      * 例外（优先）：``pen + hit >= fired`` **且** ``fired >= max(1, clip_capacity)``
        （**真把弹夹打光**）→ **立刻**收口（``reason=empty_all_accounted``）；
      * 否则收口时刻钉在 ``empty_seen_at + EMPTY_GRACE_S``（**1.0s 命中宽限**）：
        命中比开火晚到（飞行时间 ``FIRE_FLIGHT_OFFSET_S≈0.6s``），一打空就关窗口会让
        后到的 ``you_shot`` 走 ``drop reason=no_fire_seq``，整梭最后几发的伤害丢掉。
        ⚠️ v2.74：火炮弹道（``you_shot.payload.arc == true``）的命中本来就可能晚于
        整个序列窗口（飞行以秒计），那里不再丢 —— 见 ``_absorb_shot_results`` 的单发兜底。
        ⚠️ 这里**不**用字面上的 ``min(deadline, now + 宽限)``：短装填很短的车
        （Blesk ``short=0.02``）deadline 只比打空晚 ~0.62s，取 min 等于**没有宽限**；
        宽限的用途正是"保证至少等 1s"，所以钳在 ``empty_seen_at + EMPTY_GRACE_S``。

      v2.43（2026-11-15 19:29 TVP T50 实测）：**"立刻收口"必须再加一条物理约束** ——
      ``clip_now == 0`` 的**轮询快照**可能比最后一发的 ``you_fired`` 先到：此时
      ``fired=3``、3 发又全落账，旧逻辑当场收口，第 4 发只能开新梭（297 伤害被
      ``drop reason=gap`` 吞掉）。所以只有 ``fired >= max(1, clip_capacity)``
      （弹夹确实打光）才允许立刻收口；否则老老实实等 1.0s 宽限，宽限内到的
      ``you_fired`` 继续留在同一梭。弹夹容量读不到（``None``）→ 同"等宽限"。
      超大弹夹（Blesk 160 / Ares 75 350）该条件永不成立 → 永远等满宽限（1s 延迟
      出口，可接受，⛔ 不许为"快 1 秒"再引新分支）。

    闸 B（没补完）：``clip_now > 0`` 且 ``clip_eta > CLIP_PENDING_EPS_S`` —— 下一发还
      没进膛，物理上打不出下一发，这一梭**还没完**（哪怕时间到了也不许收口）：:

          pending_until = max(pending_until, min(now + clip_eta + margin, 首发 + 软上限))

      ``pending_until`` **只增不减**：于是 ``clip_eta`` 归零之后还要再等 margin 才收
      （``reason=clip_pending``）。⛔ 本梭上限 ``sequence.cap_s``（v2.44 起按本车容量
      算出来的 :func:`clip_cap_eff`）仍是硬顶。

    读不到 ``me.gun`` / ``clip_now`` 为 ``None`` → 两道闸都不触发，直接返回时间
    deadline（逐字节等于 v2.41 行为）。
    """
    effective = sequence.deadline
    burst = sequence.params.burst_count > 1
    if gun is None or sequence.fired <= 0:
        # v2.69：点射/爆发族不按 deadline 收口 —— 只看 clip 见底或撞本梭 cap。
        return sequence.started_at + sequence.cap_s if burst else effective
    clip_now = gun.clip_now
    if clip_now is None:
        return sequence.started_at + sequence.cap_s if burst else effective
    if burst and clip_now > 0:
        # 杜兰达尔 / MBT-B：两次扳机之间常隔 4~7s，按 short+margin 的 deadline 会把
        # 「同一个装满 6 发的弹夹」劈成两句。弹夹还有弹 → 只等 cap（或打空）。
        # ⛔ 只给 `<burst>` 车（burst_count > 1）；普通弹夹车 deadline 保持原样。
        return sequence.started_at + sequence.cap_s
    if clip_now == 0:
        # 闸 A 的例外只在**首次看到打空那一刻**判定：那一刻都没全落账，就老老实实等
        # 宽限（宽限内到的命中照样计入），不再提前收口 —— 否则"第 4 发的命中在宽限里
        # 到达"会把宽限缩短成"命中一到就收"，与"给晚到的命中留 1s"的初衷相悖。
        if sequence.empty_seen_at is None:
            sequence.empty_seen_at = now
            # v2.43：立刻收口还必须**真把弹夹打光**。轮询快照可能比最后一发的
            # you_fired 先到（TVP T50 19:29：fired=3 且 3 发全落账 → 旧逻辑当场
            # 收口，第 4 发被劈成新梭）。容量读不到（None）→ 同"等宽限"。
            capacity = sequence.params.clip_capacity
            fired_all = False
            if isinstance(capacity, (int, float)) and not isinstance(capacity, bool):
                fired_all = sequence.fired >= max(1, int(capacity))
            if fired_all and sequence.hits + sequence.pens >= sequence.fired:
                sequence.close_reason_hint = "empty_all_accounted"
                return now
            sequence.close_reason_hint = "empty"
        return sequence.empty_seen_at + EMPTY_GRACE_S
    clip_eta = gun.clip_eta
    # #15 只对**非自动装填机**生效：auto-loader 可以在补弹途中继续开火，
    # "子弹没进膛就打不出下一发"对它不成立，按旧口径（纯时间）走。
    if not gun.autoreloader and clip_eta is not None and clip_eta > CLIP_PENDING_EPS_S:
        floor = now + clip_eta + sequence.margin_s
        cap = sequence.started_at + sequence.cap_s
        floor = min(floor, cap)
        if sequence.pending_until is None or floor > sequence.pending_until:
            sequence.pending_until = floor
    # ``pending_until`` 只增不减：``clip_eta`` 归零之后这一条**仍然生效**，
    # 于是"子弹进膛后再等 margin"才收口（收口原因也固定成 clip_pending）。
    # v2.54：**闸 C（弹夹还在掉）** —— 最近一次真掉弹之后 hold 秒内不许收口
    # （``clip_drop_at + max(short + margin, CLIP_DROP_HOLD_S)``，硬顶仍是本梭 ``cap_s``）。
    # 位置：闸 A 已经 return 了（打空优先），这里与闸 B **取大**（只抬不压）。
    # 真机依据见 ``CLIP_DROP_HOLD_S`` 的注释（2026-11-22 01:32 Vz.71 被劈成两句）。
    hold = None
    if sequence.clip_drop_at is not None:
        hold = sequence.clip_drop_at + max(
            sequence.params.short_reload_s + sequence.margin_s, CLIP_DROP_HOLD_S)
        hold = min(hold, sequence.started_at + sequence.cap_s)
        if hold > effective:
            effective = hold
            sequence.close_reason_hint = "clip_dropping"
    if sequence.pending_until is not None and sequence.pending_until > effective:
        sequence.close_reason_hint = "clip_pending"
        return sequence.pending_until
    return effective


def _close_fire_sequence(self, *, reason: str, gun: GunState | None = None) -> None:
    """把这一梭转成待出口的 payload：发 / 中 / 穿三层 + 伤害和 + 跨度。

    ``gun``（可选）只用于**收口那一行日志**的判据尾巴：``clip= eta= aim=``
    （每梭一条，不会每帧刷）。
    """
    sequence = self._fire_seq
    if sequence is None:
        return
    self._fire_seq = None
    if sequence.fired <= 0:
        return
    # v2.46：出口的 ``fired`` = max(you_fired 条数, 弹夹递减段累计差值)。机关炮整梭
    # 只有 1~2 条 ``you_fired``，靠弹夹差补到 40~60 发，``hit <= fired`` 才成立。
    # ⛔ 只换这一个数；``hits`` / ``pens`` / ``total`` 与所有内部判据原样不动。
    fired_total = sequence.fired_effective
    span = max(0.0, sequence.last_fired_at - sequence.started_at)
    victims = len(sequence.victims)
    # ``n`` / ``total`` 是 v2.33 起就有的形状（``n`` = 中了几发）。v2.36 起
    # ``n`` 取**穿数**（三层里的第一层口径变了，但键还在），另加 fired/hit/pen。
    # v2.45：出口的 ``hit`` 改成**命中总数（含穿透）**= 内部 ``hits``（未穿）+ ``pens``。
    # 层层包含：``pen <= hit <= fired``；"未穿"是派生值 ``hit − pen``，"打飞" = ``fired − hit``。
    # ⛔ 只换这一层的口径，内部计数器（``hits`` / ``pens``）与所有判据一个字节都不动。
    hits_total = sequence.hits + sequence.pens
    payload: dict[str, Any] = {
        "fired": fired_total,
        "hit": hits_total,
        "pen": sequence.pens,
        "total": sequence.total,
        "n": sequence.pens,
        "fire_burst": True,
        "burst": fired_total >= 2,
        "burst_focus": fired_total >= 2 and victims == 1,
        "victims": victims,
        "span_s": round(span, 3),
        # v2.51：这一次是不是蓄力齐射（mod v1.62 的 you_fired.salvo；缺键即 False）。
        "salvo": bool(sequence.salvo),
        # v2.46：小口径机关炮 → 整梭只报总伤害（判据见 ``clip_params.is_autocannon``）。
        # 开梭即按本车参数定死（和 ``cap_s`` 同一个理由）：收口后换车也不改这一梭的口径。
        "autocannon": is_autocannon(sequence.params),
        # v2.53：本梭**开梭时定死**的弹夹容量（``_resolve_clip_context`` 已用运行时
        # ``clip_size`` 覆盖过，这里就是"有效容量"）。单发「没打穿他」的播报豁免判据
        # 只认它：容量 >= 2（弹夹/弹鼓/机关炮）在爆发期间静默，容量 1 / 缺键 → 照播。
        # ⛔ 不读 ``me.gun`` 的实时读数（收口时换车/换炮会串）。
        "clip_capacity": sequence.params.clip_capacity,
        # v2.69：本梭最近一条事件的时间戳（私有键，只给同 tick 死亡豁免用；
        # 渲染白名单不放行它，不会进任何一句话）。
        "_event_ts": sequence.last_event_ts,
    }
    # v2.73：整梭的 alpha（比例门槛的输入；None = 这梭没给/给的是脏值 → 跳过门槛）。
    # ⚠️ 只在这一梭真有击穿伤害（``total > 0``）时才写：未击穿按规则 3 并进同一条
    # 20 秒冷却、**不吃比例门槛**，payload 里也就不该出现 alpha（免得被误读成"这梭太小"）。
    if sequence.alpha is not None and sequence.total > 0:
        payload["alpha"] = sequence.alpha
    # 出口时只剩一个目标才敢把它写进日志的 ``victim=``（多个目标写 -1）。
    victim = next(iter(sequence.victims)) if victims == 1 else -1
    self._fire_done.append((payload, victim))
    # v2.42：收口那一行补 ``clip= eta= aim=`` —— 真局复盘时能直接看出这一梭是按
    # 哪条判据收的（打空宽限 / 没补完 / 纯时间）。每梭只有这一行，绝不每帧刷。
    clip_text = "?" if gun is None or gun.clip_now is None else str(gun.clip_now)
    eta_text = "?" if gun is None or gun.clip_eta is None else "%.2f" % gun.clip_eta
    aim_text = "?" if sequence.params.aim_time_s is None else "%.2f" % sequence.params.aim_time_s
    self._log(
        "fire seq close vehicle=%s drum=%d fired=%d hit=%d pen=%d total=%d victims=%d "
        "span=%.2fs cap=%.2fs reason=%s clip=%s eta=%s aim=%s cap=%s",
        sequence.params.key,
        int(sequence.drum),
        fired_total,
        # v2.45：日志里的 ``hit=`` 与播报口径一致 = 命中总数（含穿透）。
        hits_total,
        sequence.pens,
        sequence.total,
        victims,
        span,
        sequence.cap_s,
        reason,
        clip_text,
        eta_text,
        aim_text,
        # v2.53：末尾这个 ``cap=`` 是**弹夹容量**（前面那个 ``cap=…s`` 是时间上限），
        # 真机复盘时一眼能看出"这一梭按哪条判据出口"（容量 >= 2 的单发未穿会静默）。
        sequence.params.clip_capacity,
    )


def _flush_fire_bursts(
    self,
    out: list[dict[str, Any]],
    frame: Frame,
    battle: bool,
    alive: object,
    now: float,
) -> bool:
    """待出口的开火序列 → 一条派生 ``you_shot``（一帧最多一条）。

    闸门沿用 v2.33 那套（⛔ 不新造一套）：
      * ``_own_state_gate(battle, alive)`` —— 非战斗相位 / 自己死了 → 攒好的**全部丢掉**
        （阵亡之后再说"四穿三"是马后炮；写端死亡期本来也不发货，这是读端兜底）；
      * 一帧只放一条：剩下的留在 ``_fire_done`` 里，下一帧接着说 —— 不丢、不并。
    """
    if not self._fire_seen:
        return False
    gate_ok = _own_state_gate(battle, alive)
    if not gate_ok and self._fire_done:
        # v2.69：同 tick 死亡豁免 —— 只看**这一梭的事件时间戳**，≤ 死亡时间才放行。
        item_ts = self._fire_done[0][0].get("_event_ts")
        gate_ok = _own_state_gate(
            True,
            False,
            event_ts=item_ts if isinstance(item_ts, (int, float)) else None,
            death_ts=self._death_event_ts,
        )
    if not gate_ok:
        dropped = len(self._fire_done) + (0 if self._fire_seq is None else 1)
        self._fire_seq = None
        self._fire_done.clear()
        self._fire_diag = None
        if dropped:
            self._log("drop %s reason=own_state_gate n=%d", YOU_SHOT_EVENT_ID, dropped)
        return False
    if not self._fire_done:
        return False
    payload, victim = self._fire_done.popleft()
    fired = int(payload.get("fired") or 0)
    total = int(payload.get("total") or 0)
    victims = int(payload.get("victims") or 0)
    # 只给 ``speak you_shot`` 行做尾巴：victim / shots=发数 / total / burst / focus /
    # victims / span，再加 v2.36 的三层计数（fired / hit / pen）。
    self._shot_diag = (
        victim,
        fired,
        total,
        bool(payload.get("burst")),
        bool(payload.get("burst_focus")),
        victims,
        float(payload.get("span_s") or 0.0),
    )
    self._fire_diag = (fired, int(payload.get("hit") or 0), int(payload.get("pen") or 0))
    # v2.52：齐射走**独立事件 id**（warning / PRIORITY 24 / 自己的两档话术）。
    # 为什么不是 you_shot 的一个 tier：同一帧齐射要压过 mode_switched(15)，
    # 又不能让两层计数规则互相污染（齐射两管只回一条 you_fired）。
    event_id = YOU_SALVO_EVENT_ID if payload.get("salvo") is True else YOU_SHOT_EVENT_ID
    self._emit(out, event_id, frame, payload)
    return True


# ------------------------------------------------- v2.34 一梭累计窗口
def _resolve_clip_context(self, frame: Frame) -> dict[str, Any]:
    """本帧车的分流上下文：窗口 / 逐发 / 弹鼓，以及缺失兜底。

    车辆标识只认 ``me.vehicle``（mod 发的内部 Tag，如 ``Ch71_WZ_219``）；表里没有
    → 短装填 1.0s、容量 1、逐发实时，并**只 WARN 一次**（绝不抛异常）。
    """
    me = frame.me if isinstance(frame.me, dict) else {}
    vehicle = me.get("vehicle")
    table = self._vehicle_clip_table
    if table is None:
        table = default_vehicle_clip_table(logger=self.logger)
        self._vehicle_clip_table = table
    params = table.lookup(vehicle) if table is not None else None
    gun = me.get("gun")
    runtime_autoreload = isinstance(gun, dict) and gun.get("autoreloader") is True
    runtime_capacity: int | None = None
    if isinstance(gun, dict):
        raw_capacity = gun.get("clip_size")
        if isinstance(raw_capacity, int) and not isinstance(raw_capacity, bool) and raw_capacity >= 1:
            runtime_capacity = raw_capacity
    if params is None:
        key = vehicle.strip() if isinstance(vehicle, str) else ""
        if key and key not in self._clip_missing_logged:
            self._clip_missing_logged.add(key)
            try:
                self.logger.warning(
                    "neko_wot 车辆参数缺失 vehicle=%r，按短装填 %.1fs 逐发实时（WARN 仅一次）",
                    key,
                    DEFAULT_SHORT_RELOAD_S,
                )
            except Exception:  # pragma: no cover - logger 坏掉也不能让插件哑火
                pass
        short = DEFAULT_SHORT_RELOAD_S
        capacity = runtime_capacity or 1
        drum = runtime_autoreload
        params_obj = VehicleClipParams(
            key=key or "<unknown>",
            short_reload_s=short,
            clip_capacity=capacity,
            drum=drum,
            source="fallback",
        )
    else:
        short = params.short_reload_s
        capacity = runtime_capacity or params.clip_capacity
        drum = params.drum or runtime_autoreload
        if capacity != params.clip_capacity:
            params = VehicleClipParams(
                key=params.key,
                short_reload_s=params.short_reload_s,
                clip_capacity=capacity,
                drum=params.drum,
                source=params.source,
            )
        params_obj = params
    return {
        "vehicle": vehicle if isinstance(vehicle, str) else "",
        "params": params_obj,
        "short_reload_s": short,
        "clip_capacity": capacity,
        "drum": drum,
        # v2.35：全部非弹鼓车都累计；参数缺失（params is None）仍回落逐发实时。
        "window": params is not None and not drum,
    }


def _start_clip_window(self, ctx: dict[str, Any], now: float) -> None:
    params = ctx.get("params")
    if not isinstance(params, VehicleClipParams):
        return
    self._clip_window = ClipBurstWindow(
        params,
        now,
        margin_s=self.clip_burst_margin_s,
        max_s=self.clip_burst_max_s,
    )


def _maybe_close_clip_window(self, now: float) -> None:
    window = self._clip_window
    if window is None or now < window.deadline:
        return
    # 只为日志可读：是"停手超时"还是"撞到总跨度软上限"。
    hit_cap = window.soft_cap_s >= 0.0 and now >= window.started_at + window.soft_cap_s - 1e-9
    reason = "soft_cap" if hit_cap and window.soft_cap_s < window.params.short_reload_s + self.clip_burst_margin_s else "deadline"
    self._close_clip_window(reason=reason)


def _close_clip_window(self, *, reason: str) -> None:
    """把窗口里按 victim 分好的组转成待出口 burst；窗口本身清空。"""
    window = self._clip_window
    if window is None:
        return
    groups = list(window.groups.items())
    self._clip_window = None
    if not groups:
        return
    victims = len(groups)
    span = max(0.0, window.last_shot_at - window.started_at)
    total_hits = sum(burst.shots for _victim, burst in groups)
    for victim, burst in groups:
        meta = {
            "clip_burst": True,
            "burst": burst.shots >= 2,
            "burst_focus": burst.shots >= 2 and victims == 1,
            "victims": victims,
            "span_s": round(span, 3),
        }
        # v2.73：这组的 alpha（比例门槛输入；只有真打穿（``total > 0``）才带 ——
        # 未击穿按规则 3 走同一条 20 秒冷却，不吃比例门槛）。
        if burst.alpha is not None and burst.total > 0:
            meta["alpha"] = burst.alpha
        self._shot_done.append((victim, burst, meta))
    self._log(
        "clip burst close vehicle=%s shots=%d victims=%d span=%.2fs cap=%.2fs reason=%s",
        window.params.key,
        total_hits,
        victims,
        span,
        window.soft_cap_s,
        reason,
    )


def _finish_shot_burst(self, victim: int) -> None:
    """把某个 victim 正在攒的那一梭移进"待出口"队列（没有就什么都不做）。"""
    burst = self._shot_bursts.pop(victim, None)
    if burst is not None:
        self._shot_done.append((victim, burst, None))


def _flush_shot_bursts(
    self, out: list[dict[str, Any]], frame: Frame, battle: bool, alive: object, now: float
) -> None:
    """v2.33 / ⑪：静默满 ``BURST_GAP_S`` 的梭 → 合成一条派生 ``you_shot``（一帧最多一条）。

    v2.35 起 ``_shot_done`` 里还有 ``ClipBurstWindow`` 收口的攒射（带
    ``clip_burst`` 标记）；两条来源共用同一个出口，仍然一帧只放一条。

    闸门沿用它自己的那套（⛔ 不新造一套）：
      * ``_own_state_gate(battle, alive)`` —— 非战斗相位 / 自己死了 → 攒好的梭**全部丢掉**
        （阵亡之后再说"连中三发"是马后炮；写端死亡期本来也不发货，这是读端兜底）。
        死亡期间每帧都走这一条，所以"死前攒了一半的梭"不会在复活后突然开口；
      * 一帧只放一条：同一帧两条会被 ``_pick`` 的"同档只留一条"顶掉一条，所以
        剩下的留在 ``_shot_done`` 里，下一帧（250ms 后）接着说 —— 不丢、不并。

    v2.36：本局见过 ``you_fired`` 之后，v2.35 的逐发/累计缓存**不再产出**
    （切换那一刻已经在 :meth:`_switch_to_fire_engine` 里清空）。
    """
    if self._fire_seen:
        return
    if not _own_state_gate(battle, alive):
        window_groups = 0 if self._clip_window is None else len(self._clip_window.groups)
        dropped = len(self._shot_bursts) + len(self._shot_done) + window_groups
        if self._clip_window is not None:
            self._clip_window = None
        self._shot_bursts.clear()
        self._shot_done.clear()
        self._shot_diag = None
        if dropped:
            self._log("drop %s reason=own_state_gate n=%d", YOU_SHOT_EVENT_ID, dropped)
        return
    for victim in [victim for victim, burst in self._shot_bursts.items() if now - burst.last_ts >= BURST_GAP_S]:
        self._finish_shot_burst(victim)
    if not self._shot_done:
        return
    victim, burst, meta = self._shot_done.popleft()
    payload = {"n": burst.shots, "total": burst.total}
    if meta:
        payload.update(meta)
    # v2.73：逐发/累计路径同理 —— 真打穿才带 alpha（未击穿不吃比例门槛）。
    if "alpha" not in payload and burst.alpha is not None and burst.total > 0:
        payload["alpha"] = burst.alpha
    # v2.36：这条是 v2.35 的逐发/累计出口，三层计数不适用 —— 别让上一梭的
    # ``fired/hit/pen`` 尾巴挂到这一句上（``_shot_suffix`` 只看这两个快照）。
    self._fire_diag = None
    self._shot_diag = (
        victim,
        burst.shots,
        burst.total,
        bool(payload.get("burst")),
        bool(payload.get("burst_focus")),
        int(payload.get("victims") or 0),
        float(payload.get("span_s") or 0.0),
    )
    self._emit(out, YOU_SHOT_EVENT_ID, frame, payload)
