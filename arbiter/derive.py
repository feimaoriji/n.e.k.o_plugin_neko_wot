# 纯函数/纯数据，无状态；Arbiter 仍是唯一状态持有者
"""派生层：_derive 与它用到的纯判据（时间/人数/落后/结算/被夹击）。

S2 拆分：本模块**不持有任何状态**（没有模块级可变全局、没有计时器）；
方法以 ``self`` 显式接收 :class:`~.Arbiter` 实例，状态仍只有 ``Arbiter`` 一份。
"""

from __future__ import annotations

import logging
from typing import Any

from ..state_reader import Frame
from ._values import _as_count, _as_number, _as_ratio, _own_state_gate
from .config_arena import (
    ARENA_OVERTIME_KEY,
    ARENA_PERIOD_BATTLE_MIN,
    ARENA_PERIOD_SETTLE,
    ARENA_T_LEFT_KEY,
    ARENA_T_PERIOD_KEY,
    ARENA_T_SRC_KEY,
    ARENA_T_SRC_SERVER_CLOCK,
    ARENA_TIME_LEFT_KEY,
    COUNTDOWN_EVENT_ID,
    COUNTDOWN_MAX_LINES,
    COUNTDOWN_TIERS,
    ENEMY_LOW_AT,
    NUMBERS_BIG_ADV,
    NUMBERS_BIG_DIFF,
    NUMBERS_BIG_DIS,
    NUMBERS_EVEN,
    NUMBERS_SMALL_ADV,
    NUMBERS_SMALL_DIS,
    NUMBERS_UNKNOWN,
    NUMBERS_WAVE,
    TEAM_BEHIND_AT,
    TEAM_BEHIND_MAX_PER_BATTLE,
    TIME_LOW_S,
    TIME_SRC_T_LEFT,
    TIME_SRC_TIME_LEFT,
)
from .config_mech import (
    HEAT_COOLED_EVENT_ID,
    HEAT_COOLED_PEAK_RATIO,
    HEAT_COOLED_VALUE,
    HEAT_DROP_LOG_INTERVAL_S,
    HEAT_LINE_GAP_S,
    HEAT_OVERHEAT_RATIO,
    HEAT_OVERHEATED_EVENT_ID,
    HEAT_PEAK_STEP,
    HEAT_TRACE_INTERVAL_S,
)
from .config_speech import (
    _EPS,
    HP_CRITICAL,
    HP_REARM,
    RELOAD_READY,
    SUPPRESS_MAX_PER_BATTLE,
    SUPPRESS_MIN_DROP,
    SUPPRESS_MIN_HITS,
    SUPPRESS_WINDOW_S,
    TEAM_BEHIND_ENDGAME_ALLY,
    TEAM_BEHIND_ENDGAME_DIFF,
    TEAM_BEHIND_TIER_BIG,
    TEAM_BEHIND_TIER_ENDGAME,
    TEAM_BEHIND_TIER_MAX_PER_BATTLE,
    TEAM_BEHIND_TIER_MILD,
)
from .hitdir import _directions_spread, _hit_yaws

#: 与 ``arbiter/__init__.py`` 同一个 logger（logging 按名字单例，不是第二份状态）。
LOGGER = logging.getLogger("neko_wot.arbiter")

# --------------------------------------------------- 人数差档位（v1.30 / US-005）
# 「优势/劣势」这一维只用来判"要不要立刻说"（关键翻转），档位本身是 7 个值。
_NUMBERS_SIDES: dict[str, str] = {
    NUMBERS_BIG_ADV: "adv",
    NUMBERS_SMALL_ADV: "adv",
    NUMBERS_EVEN: "even",
    NUMBERS_SMALL_DIS: "dis",
    NUMBERS_BIG_DIS: "dis",
    NUMBERS_WAVE: "blind",
    NUMBERS_UNKNOWN: "blind",
}


def _outcome_from_state(result: dict[str, Any]) -> str:
    """``state.result`` → ``win`` / ``lose`` / ``draw`` / ``unknown``（不猜）。"""
    won = result.get("won")
    if won is True:
        return "win"
    if won is False:
        return "lose"
    outcome = result.get("outcome")
    if isinstance(outcome, str):
        text = outcome.strip().lower()
        if text in ("win", "lose"):
            return text
    if result.get("draw") is True:
        return "draw"
    return "unknown"


def _outcome_from_payload(value: object) -> str:
    """``battle_end.payload.result``（协议 #5.3 的四值）→ 同一套值。"""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("win", "lose", "draw", "unknown"):
            return text
    return "unknown"


def _resolve_outcome(result: dict[str, Any], payload: dict[str, Any]) -> tuple[str, str]:
    """→ ``(胜负四值, "state"|"payload")``；矛盾时以 ``state`` 为准并留 DEBUG。

    为什么 state 优先：``state.result`` 是面板钩子在**结算那一刻**的实时读数，
    ``battle_end.payload`` 是写端状态机打包时的拷贝，中间可能已经翻页/换局。
    """
    from_state = _outcome_from_state(result)
    from_payload = _outcome_from_payload(payload.get("result"))
    if from_state == "unknown" and from_payload != "unknown":
        return from_payload, "payload"
    if from_state != "unknown" and from_payload not in ("unknown", from_state):
        LOGGER.debug("battle_end 胜负矛盾：state.result=%s payload.result=%s → 以 state 为准", from_state, from_payload)
    return from_state, "state"


def _is_frontline(mode_kind: object) -> bool:
    """这一帧是不是前线模式（``mode_kind == "frontline"``，mod v1.38）。

    ``mode_kind`` 是**自由字符串**、将来还会加值（协议 #4.2），所以判定只留这一个
    入口，别在别处写 ``== "frontline"`` 或自己再抄一份取值表。认不出来（``None`` /
    老 mod 缺键 / ``standard`` / ``wave`` / 未来的新值）一律 **False** —— 按现状
    处理，绝不把"没见过"当成前线。
    """
    return mode_kind == "frontline"


def _team_behind(team: dict[str, Any]) -> bool | None:
    """我方存活 - 敌方存活 ≤ -3。任一计数读不到 → None（不猜）。"""
    ally = _as_count(team.get("ally_alive"))
    enemy = _as_count(team.get("enemy_alive"))
    if ally is None or enemy is None:
        return None
    return ally - enemy <= TEAM_BEHIND_AT


def _team_behind_tier(team: dict[str, Any]) -> str | None:
    """v2.19 / C6：劣势 → ``mild`` / ``big`` / ``endgame``；不落后或字段缺失 → ``None``。

    ⛔ 任一计数缺失（``ally_alive`` / ``enemy_alive``）→ ``None``：**闭嘴，绝不拿
    别的字段顶**。``endgame`` 先判（我方 ≤2 且对方多 ≥3），否则按差值：
    ≥3 → ``big``，1~2 → ``mild``。
    """
    ally = _as_count(team.get("ally_alive"))
    enemy = _as_count(team.get("enemy_alive"))
    if ally is None or enemy is None:
        return None
    diff = enemy - ally
    if diff <= 0:
        return None
    if 1 <= ally <= TEAM_BEHIND_ENDGAME_ALLY and diff >= TEAM_BEHIND_ENDGAME_DIFF:
        return TEAM_BEHIND_TIER_ENDGAME
    if diff >= NUMBERS_BIG_DIFF:
        return TEAM_BEHIND_TIER_BIG
    return TEAM_BEHIND_TIER_MILD


def _team_behind_severity(tier: str | None) -> int:
    """档位严重度（``None`` = 没落后）。只在“变差”时开口，避免追上来还报坏消息。"""
    return {
        None: 0,
        TEAM_BEHIND_TIER_MILD: 1,
        TEAM_BEHIND_TIER_BIG: 2,
        TEAM_BEHIND_TIER_ENDGAME: 3,
    }.get(tier, 0)


def _numbers_side(tier: str) -> str:
    """档位 → "哪一边"（adv / even / dis / blind）。未知档位按 blind。"""
    return _NUMBERS_SIDES.get(tier, "blind")


def _numbers_flip(previous: str, current: str) -> bool:
    """是不是"关键翻转"：优势 ↔ 劣势（局面反转，必须立刻说）。

    同侧换档（+3 → +2）不算翻转 —— 那正是防抖要压的抖动。
    """
    return {_numbers_side(previous), _numbers_side(current)} == {"adv", "dis"}


def _numbers_snapshot(mode_kind: object, team: dict[str, Any]) -> tuple[str, int, int | None] | None:
    """→ ``(档位, 我方存活, 敌方存活或 None)``；连我方人数都读不到 → ``None``。

    ⛔ 敌方数字只在 ``mode_kind == "standard"`` **且** ``enemy_total_known is True``
    时才给（协议 #4 的读端义务）。波次局 / 判不出来的局一律 ``None``，话术走
    ``wave`` / ``unknown`` 两档，只说我自己这边 —— 绝不拿 0 或"最后一帧"顶替。
    """
    ally = _as_count(team.get("ally_alive"))
    if ally is None:
        return None  # 连我方人数都没有：这句话一个字都编不出来
    kind = mode_kind if isinstance(mode_kind, str) else ""
    # 老版本 mod（v1.29 及以前）没有 ``mode_kind``：连"这局敌人能不能数"都不知道，
    # 那就一句话都不说 —— 「人数看不到」本身也是关于这局模式的一句断言（协议 #4.2：
    # 只有 ``unknown`` 才许说"看不到"，缺键不等于 ``unknown``）。
    # ⛔ 前线模式（v1.38 的 ``frontline``）**故意不在**下面这个白名单里：30v30 复活局
    # 的 ``enemy_alive`` / ``enemy_total`` 是显式 null，连"人数看不到"都不该断言 →
    # 整条人数播报静音，绝不改成"报我方 30 人"之类的新话术。别把 frontline 加进来。
    if kind not in ("standard", "wave", "unknown"):
        return None
    if kind == "wave":
        return NUMBERS_WAVE, ally, None
    if kind == "unknown":
        return NUMBERS_UNKNOWN, ally, None
    if team.get("enemy_total_known") is not True:
        return NUMBERS_UNKNOWN, ally, None
    enemy = _as_count(team.get("enemy_alive"))
    if enemy is None:
        return NUMBERS_UNKNOWN, ally, None
    diff = ally - enemy
    if enemy == 0 or diff >= NUMBERS_BIG_DIFF:
        return NUMBERS_BIG_ADV, ally, enemy
    if diff >= 1:
        return NUMBERS_SMALL_ADV, ally, enemy
    if diff == 0:
        return NUMBERS_EVEN, ally, enemy
    if diff > -NUMBERS_BIG_DIFF:
        return NUMBERS_SMALL_DIS, ally, enemy
    return NUMBERS_BIG_DIS, ally, enemy


def _arena_time_left(frame: Frame) -> float | None:
    """``arena.time_left`` = 显式剩余秒（协议 #2.2 / mod v1.27）。

    返回 ``None`` 的语义是**"看不到计时"**，不是"时间到了"：键不存在（写端没读到
    字段，或 ``>3600`` 的脏帧被写端整帧丢弃）、类型不对（bool / 字符串 / None）
    一律 ``None``，调用方必须因此闭嘴。**绝不回落到 period/periodLength 推算**。
    """
    arena = frame.arena if isinstance(frame.arena, dict) else {}
    value = _as_number(arena.get(ARENA_TIME_LEFT_KEY))
    return None if value is None else float(value)


def _arena_t_left(frame: Frame, period: int | None) -> float | None:
    """``arena.t_left`` = 前线局本阶段剩余秒（协议 #2.2 / mod v1.40，**推导值**）。

    取用条件（缺一条就返回 ``None``，**不是 0**）：
      ① ``t_src == "server_clock"`` —— 写端用服务器时钟现算的才可信；``null`` / 别的
         字符串 = 没有可信来源（回放、缺 ``periodEndTime``、首帧等）；
      ② ``t_period == 本帧 arena.period`` —— 不等说明这个值是**上一个阶段**算的，
         已经作废（换阶段时写端还没重建基线的那几帧）；
      ③ ``t_left`` 是非 bool 的数字 —— 缺键 / ``None`` / 字符串一律"看不到"。

    返回的 ``0`` 是**合法值**（写端把负数钳 0）：调用方必须按"时间到点了"处理成
    **静音**，⛔ 绝不许拿它判战斗结束（结束只认 ``battle_end`` / arena 状态）。
    ⛔ 这里也绝不按 ``period`` / ``periodLength`` / ``phase`` 反推剩余秒。
    """
    arena = frame.arena if isinstance(frame.arena, dict) else {}
    if arena.get(ARENA_T_SRC_KEY) != ARENA_T_SRC_SERVER_CLOCK:
        return None
    if period is None or _as_count(arena.get(ARENA_T_PERIOD_KEY)) != period:
        return None
    value = _as_number(arena.get(ARENA_T_LEFT_KEY))
    return None if value is None else float(value)


def _countdown_band_for(t_left: float) -> str | None:
    """剩余秒 → 倒计时的档位名；``>120`` 或 ``<=0`` → ``None``（不归任何档，不说）。

    边界归属写死在这里（``<=`` 归低一档，与 ``time_low`` 的 "≤60 报" 同一种口径）：
    ``120`` → 两分钟档；``60`` → 一分钟档；``30`` → 半分钟档。
    """
    if t_left <= 0.0:
        return None
    for seconds, tier in reversed(COUNTDOWN_TIERS):
        if t_left <= seconds:
            return tier
    return None


def _is_battle_period(period: int | None) -> bool:
    """``arena.period`` 是否落在**正式战斗期**（实测语义：3 = 战斗，4 = 结算）。

    用 ``>= ARENA_PERIOD_BATTLE_MIN`` 而不是写死 ``== 3``：多模式通用 —— 以后哪个模式
    从更高的编号起打，这条闸不漏（旧实现写死 ``== 2`` 抄的是错文档，见常量区注释）。

    ``period is None`` → False（缺键 ≠ 战斗期，⛔ 绝不拿 0 / 默认值顶）；
    ``ARENA_PERIOD_SETTLE``（4 = 结算，也有 60 秒倒计时）显式排除 —— 保留"结算期不播
    时间"这条既有行为：放进来就会在结算屏上喊"还有一分钟"。

    实测依据：2026-11-08 实机 + ``mod.log``（1=加载 / 2=准备 / 3=战斗 / 4=结算）。
    """
    return period is not None and ARENA_PERIOD_BATTLE_MIN <= period < ARENA_PERIOD_SETTLE


def _arena_overtime(frame: Frame) -> bool:
    """``arena.overtime`` 为真 = 这一帧的原始剩余秒是负数（加时）。

    只认 ``is True``：老版本 mod 没有这个键、或者写了 ``1`` / ``"true"`` 这类脏值，
    一律当"没有加时标记"（不猜，不把脏值当真）。
    """
    arena = frame.arena if isinstance(frame.arena, dict) else {}
    return arena.get(ARENA_OVERTIME_KEY) is True


def _derive(self, frame: Frame, now: float) -> list[dict[str, Any]]:
    """从 ``Frame`` 的**状态字段**推导语义事件。只读 frame，绝不改 frame/events。

    九个 detector 一律走"边沿"：值跨过阈值才产出一条事件，所以 4Hz 连读到同一
    个不动的帧也只出一次。字段缺失 / None / 类型不对 → 该 detector 本帧不出声
    （**绝不拿 0 或默认值顶替**，那是编事实）。
    """
    me = frame.me if isinstance(frame.me, dict) else {}
    # v2.34：累计窗口到点就收口（哪怕这一帧没有任何新事件）。
    self._maybe_close_clip_window(now)
    # v2.36：开火序列同理 —— 窗口只看时间，不看这一帧有没有新事件。
    # v2.42：把本帧 ``me`` 传进去 —— 打空 / 没补完这两道物理闸要读 ``me.gun``。
    self._maybe_close_fire_sequence(now, me)
    team = frame.team if isinstance(frame.team, dict) else {}
    arena = frame.arena if isinstance(frame.arena, dict) else {}
    battle = frame.mode == "battle"
    # v2.50：开局冷静期的起点 = **本局第一帧** ``battle``（懒赋值；换局由
    # ``_clear_derived`` 置回 None）。拿不到战斗帧（本帧不是 battle）就不赋，
    # 下一帧再试 —— 不拿非战斗帧的时刻冒充"开局"。
    if battle and self._battle_t0 is None:
        self._battle_t0 = now

    alive = me.get("alive")
    health = _as_ratio(me.get("health_ratio"))
    reload_ratio = _as_ratio(me.get("reload_ratio"))
    fires = _as_count(me.get("fires"))
    enemy_alive = _as_count(team.get("enemy_alive"))
    ally_alive = _as_count(team.get("ally_alive"))
    # v2.6：真实编制。mod v1.26 起 ``team.enemy_total`` 是面板条数（开局就 15），
    # 不再是从 0 慢慢爬的"认识过几台" —— 收尾提醒必须靠它当闸（见 ⑦）。
    enemy_total = _as_count(team.get("enemy_total"))

    derived: list[dict[str, Any]] = []

    # ① 装填完成：reload_ratio 由 <0.99 跨到 ≥0.99。只在自己活着、局内时算。
    if _own_state_gate(battle, alive) and reload_ratio is not None:
        prev_reload = self._prev_reload
        if prev_reload is not None and prev_reload < RELOAD_READY <= reload_ratio:
            self._emit(derived, "reload_done", frame, {})
    # ①' 装填细分（v2.25 / M4）：只读 ``me.gun``（自己车的弹鼓/自动装填机）。
    #     老 mod 没有这个键 → 本步整块静默（首次一行 INFO，绝不每帧刷 warning）；
    #     死亡 / 非战斗 → **仍然推进基线**，然后在闸门处静默（见方法内注释）。
    self._reload_detail_step(derived, frame, me, alive, battle, now)

    # ② 血线告急：跌破 0.25 报一次；回到 0.35 以上才重新上膛 —— 这样"擦着
    #    0.25 来回抖"不会变成复读机，而真回血再来一次也不是哑巴。
    if health is not None:
        if health >= HP_REARM:
            self._hp_armed = True
        elif alive is True and 0.0 < health < HP_CRITICAL:
            if self._hp_armed:
                self._hp_armed = False
                self._emit(derived, "hp_critical", frame, {})
            elif self._prev_health is not None and self._prev_health >= HP_CRITICAL:
                # 又一次跌破阈值（血量警戒线），可这一局的额度已经用掉（或启动时就在阈值下）——
                # 这是"候选被额度挡下"的真实时刻，只在**这一次跌破**记一行，不是每帧都记。
                self._log_drop("hp_critical", "quota_used")

    # ③ 敌方少人：只在局内比较。结算后 team 可能被清零，那时候说
    #    "一口气干掉 15 个"就是纯纯的编事实。
    #
    #    v1.30 / US-004：``team_events_enabled`` 关着（默认）时**不合成**这条事件 ——
    #    队友的击杀不是本人的战果，作者 2026-11-01 点名要静音。基线照旧推进，
    #    打开开关时不会因为"攒了很久"而一次报一串。
    if battle and self.team_events_enabled and enemy_alive is not None and self._prev_enemy_alive is not None:
        if enemy_alive < self._prev_enemy_alive:
            self._emit(
                derived,
                "enemy_killed",
                frame,
                {"n": self._prev_enemy_alive - enemy_alive, "left": enemy_alive},
            )

    # ④ 我方少人：自己死的那一帧 ``me.alive`` 是 False，那句交给真实的
    #    ``you_died``（同一件事说两遍最招人烦）。alive 缺失同样不猜。
    #    v1.30 / US-004：同样受 ``team_events_enabled`` 管（默认静音）。
    if (
        battle
        and self.team_events_enabled
        and alive is True
        and ally_alive is not None
        and self._prev_ally_alive is not None
    ):
        if ally_alive < self._prev_ally_alive:
            self._emit(
                derived,
                "ally_killed",
                frame,
                {"n": self._prev_ally_alive - ally_alive, "left": ally_alive},
            )

    # ⑤ 火灭了：**从状态边沿自己推**（``me.fires`` 由 ≥1 跨到 0），不只等 mod 的
    #    ``fire_out`` 事件。理由是事件只活一帧、且写端漏发/整帧丢弃都会让它永远
    #    没有第二次；而 fires 是这一帧的确定状态，"1→0 和 2→0 都是全灭了"。
    #    ``fire_out``（mod 事件）与 ``fire_cleared``（派生）说的是同一件事，两条
    #    同时到达时由 ``_pick`` 按档内 ``PRIORITY`` 只留一条（同属 info 档）。
    if battle and fires == 0 and self._prev_fires is not None and self._prev_fires >= 1:
        self._emit(derived, "fire_cleared", frame, {})

    # ⑥ 被压制（替代"集火"，真集火不好做）：窗内挨够两下 + 方向分散 + 掉了 10% 血。
    #    v2.24：方向只认 ``you_hit``（度）；窗内**有效方向样本 < 2** → 直接不报
    #    （证据不足就不许说"被夹击"，宁可少报）。判据快照只给 ``speak`` / ``drop`` 行。
    hits = [sample for sample in self._hit_samples if now - sample[0] <= SUPPRESS_WINDOW_S]
    spread = _directions_spread(hits)
    self._suppress_diag = (len(hits), spread, tuple(_hit_yaws(hits)))
    if health is not None and self._suppressed_count < SUPPRESS_MAX_PER_BATTLE:
        if len(hits) >= SUPPRESS_MIN_HITS and spread:
            start_health = hits[0][2]
            if start_health is not None and start_health - health >= SUPPRESS_MIN_DROP - _EPS:
                self._suppressed_count += 1
                self._emit(derived, "suppressed", frame, {})

    # ⑦ 收尾提醒（v2.4，v2.6 补闸）：已知的对面存活 ≤2 → 一局只说一次。
    #
    #    原话术口径是"已知"：``team.enemy_alive`` 只覆盖看得到的车（mod v1.24 的
    #    累积已知表），雾战里"就剩两台"是可能说错的 —— 所以话术**不报数字**
    #    （2026-11-01 03:00 那次"还剩 N 个"翻车就是同一个坑）。
    #    要求上一帧也有计数（``_prev_enemy_alive``）：换局/启动后的第一帧只建
    #    基线，不拿"接手的局面"当"刚发生的事"。
    #
    #    ⛔ v2.6 修的是"开局空枪"（2026-11-01 深夜）：旧判据只有
    #    ``enemy_alive <= 2``，而 mod v1.24 口径下**开局 `enemy_alive` 就是 0**
    #    （双方出生点隔老远，一台敌车都还没进 AoI）→ 0 ≤ 2 成立 → **每局开场
    #    第二帧就说"对面没几台了，收尾吧"**。这不是猜错数字，是把"编制还没
    #    拿到"当成了"对面快没了"。
    #    → 加 ``enemy_total > 0`` 这道闸：编制没拿到（缺失/0/加载期）本帧不出声。
    #    mod v1.26 起 ``enemy_total`` 是**真实编制**（面板条目数，开局即 15），
    #    所以真正的"对面全灭"照样说得出来（``enemy_alive=0, enemy_total=15`` 成立）。
    if (
        battle
        and alive is True
        and enemy_alive is not None
        and enemy_total is not None
        and enemy_total > 0
        and self._prev_enemy_alive is not None
        and enemy_alive <= ENEMY_LOW_AT
        and self._enemy_low_count < 1
    ):
        self._emit(derived, "enemy_low", frame, {"left": enemy_alive})

    # ⑧ 时间播报（v2.4 ``time_low``；v2.23 增 ``countdown``）—— **两条互斥的供数链**。
    #
    #    数据源**三级、取到就停**（规格 A）：
    #      ① ``arena.time_left``（mod v1.27 显式剩余秒）：存在 → **v2.22 的行为一字不差**
    #         （战斗期 + ≤60 秒一局一句 + 加时合锁），**不新增 120/30 档**（D：宁缺毋滥）；
    #      ② ``arena.t_left``（mod v1.40 推导值，前线局）：只在 ① 缺位时才启用，走
    #         ``_countdown_step`` 的 120/60/30 三档（四道闸见那里）；
    #      ③ 两源同帧都缺 → 一句都不说（⛔ 绝不按 period / periodLength / phase 反推）。
    #
    #    ``overtime is True`` 依旧是闸：``time_low`` 那帧不喊**并且合上自己的锁**；
    #    倒计时那条链另有一把 ``_countdown_locked``，同样一合到底（规格 B3）。
    #    ``time_probe`` 是写端排障探针，这里**一个字节都不读**（判定不许依赖探针）。
    #    ⛔ 硬约束：``t_left`` 是推导值，**绝不许拿来判战斗结束**（结束只认 battle_end）。
    period = _as_count(arena.get("period"))
    self._time_src = None
    if self.countdown_enabled and _arena_overtime(frame):
        # ③ 加时锁（规格 B3）：“本局见过一次 ``overtime is True``”就够 —— 不管那帧
        # 是不是战斗阶段、自己死没死（前线局很可能就是**人死了才进加时**）。
        # 这把锁独立于 ``time_low`` 的 ``_time_low_locked``，互不代管。
        self._countdown_locked = True
    if self.countdown_enabled and battle and _is_battle_period(period):
        remaining = _arena_time_left(frame)
        if remaining is not None:
            # ① 显式剩余秒在 → 只走老路（t_left 一帧都不看）。
            self._time_src = TIME_SRC_TIME_LEFT
            if _arena_overtime(frame):
                # 既有行为（v2.10 / B5）：加时那一帧合上 time_low 的锁。
                self._time_low_locked = True
            elif not self._time_low_locked and self._time_low_count < 1 and remaining <= TIME_LOW_S:
                self._emit(derived, "time_low", frame, {})
        else:
            # ② 显式剩余秒缺位（前线局的常态）→ 才轮到推导值。
            self._countdown_step(derived, frame, period)
    else:
        # 不在战斗阶段 / 总开关关掉：倒计时不留基线（换阶段回来重新建，不出假边沿）。
        self._countdown_prev = None
        self._countdown_band = None

    # ⑨ 落后提醒（v2.4）：我方存活 - 敌方存活 ≤ -3 的**边沿**。
    #    "边沿"= 回落再成立才算新的一次（一直落后不重复念），每局最多两次。
    #    ``_behind_active`` 只在**说出口**时（``_commit``）才置 True：这条提醒
    #    优先级压在战况计数之下，掉落那一帧通常让位给"我们这边少了一个" ——
    #    边沿当场就消费掉的话，这句话就永远没了。
    #
    #    ⛔ 前线模式（mod v1.38 的 ``frontline``）：30v30 复活局里"场上活着的少"
    #    不代表落后（预备队每 5 分钟 +1、人人可复活）→ 这条**整局不发**。
    #    判定只走 ``_is_frontline`` 一处；标准局/未知/老 mod 的路径一个字没动。
    behind = _team_behind(team)
    if battle and behind is not None and not _is_frontline(frame.mode_kind):
        if self.team_behind_tiers_enabled:
            # v2.19 / C6：按差值分 mild / big / endgame，每档一局一次。
            # 边沿判据从“落后/不落后”细化成“档位变差”，但**基线规则不变**：
            # 换局/启动第一帧只接住当前档位，不出声。
            tier = _team_behind_tier(team)
            if self._behind_active is None:
                self._behind_active = behind
                self._behind_tier = tier
            elif tier is None:
                self._behind_active = False       # 追上来了 → 允许下一次边沿
                self._behind_tier = None
            elif (
                tier != self._behind_tier
                and _team_behind_severity(tier) > _team_behind_severity(self._behind_tier)
                and self._behind_count < TEAM_BEHIND_TIER_MAX_PER_BATTLE
                and tier not in self._behind_tiers_used
            ):
                self._emit(derived, "team_behind", frame, {"tier": tier})
            elif tier != self._behind_tier:
                # 好转（big→mild）或已被额度/档位闸挡住：不开口，只更新当前档。
                self._behind_tier = tier
        elif self._behind_active is None:
            self._behind_active = behind      # 接管局面（换局首帧）：只建基线
        elif not behind:
            self._behind_active = False       # 追上来了 → 允许下一次边沿
        elif not self._behind_active and self._behind_count < TEAM_BEHIND_MAX_PER_BATTLE:
            self._emit(derived, "team_behind", frame, {})

    # ⑩ 人数差档位（v1.30 / US-005）：6 档 + 波次/未知降级。
    #
    #    ⛔ 判据（协议 #4 的读端义务）：说"敌方还剩 N 个"必须**同时**满足
    #    ``mode_kind == "standard"``、``enemy_total_known is True``、
    #    ``enemy_alive`` 是整数。波次局敌人会一直补、未知局数不出来 —— 那时候
    #    只说我方人数（``wave`` / ``unknown`` 两档），一个敌方数字都不出现。
    #    缺失/None/类型不对一律走 ``unknown``（不猜，不拿 0 顶替）。
    #
    #    防抖：只压"同一侧的档位抖动 + 重复"；从优势翻到劣势（或反过来）是
    #    局面反转，必须立刻说。首帧只建基线（和别的边沿 detector 一样）。
    if battle:
        snapshot = _numbers_snapshot(frame.mode_kind, team)
        if snapshot is not None:
            tier, ally_n, enemy_n = snapshot
            if self._numbers_should_speak(tier, now):
                # v2.64：这一发是不是**跨档翻转**（优势↔劣势）？判定只用既有
                # `_numbers_flip`，⛔ 不另写一套；置**单帧一次性**旗标给 `_pick` 豁免
                # 15 秒同类冷却（额度与"说出口才扣"在 `_pick` / `_commit` 里）。
                previous_tier = self._numbers_tier
                self._numbers_tier = tier
                self._numbers_at = now
                if previous_tier is not None and _numbers_flip(previous_tier, tier):
                    self._numbers_flip_pending = True
                self._emit(
                    derived,
                    "team_numbers",
                    frame,
                    {"tier": tier, "ally": ally_n, "enemy": enemy_n},
                )

    # ⑪ 二阶静默（v2.18 / C4）：距上次说话 ≥ ``idle_deep_s`` 时，说一句**不依赖任何
    #    战况**的陪伴（"我在呢"），一局最多一次。判据全部是"闸"，缺一条就不说：
    #    · 只在**战斗中**（``mode == battle``）且 ``mode_kind`` 是能判定的那几档
    #      —— 车库/结算/观战/判不出的局一律不说；
    #    · 本局必须**已经说过话**（``_last_spoken_at`` 非空）：否则开局那一秒就会
    #      冒出一句"我在呢"，那不是陪伴是打扰；
    #    · 空闲闸/间隔/队列都要过，且用 ``_deep_try_at`` 把重试压到 60 秒一次
    #      （被别的句子顶掉时**不丢**，下个窗口再试；但绝不逐帧重试刷日志）；
    #    · v2.50：**开局冷静期** —— 本局开始后 ``idle_deep_hold_s`` 秒内一律不说
    #      （默认 180；2026-11-21 19:45:40 开局赶路就把那句花掉了）。这条只加在
    #      这一组闸里：``idle_fill`` 补位、``team_numbers`` 等别的 info 档播报
    #      **一概不受影响**，``_deep_used`` 也照旧是"一局最多一次"。
    if (
        battle
        and self.idle_deep_s > 0.0
        and not self._deep_used
        and now >= self._deep_try_at
        and frame.mode_kind in ("standard", "wave", "frontline")
        and self._last_spoken_at is not None
        and now - self._last_spoken_at >= self.idle_deep_s
        and self._battle_t0 is not None
        and now - self._battle_t0 >= self.idle_deep_hold_s
        and self._idle_ready(now)
        and self._gap_ready(now)
        and not self._queue
    ):
        self._deep_try_at = now + self.idle_deep_s
        self._emit(derived, "idle_company", frame, {})

    # ⑪ 我造成的伤害（v2.33）：burst 合并 —— 同一 victim 静默满 ``BURST_GAP_S``
    #    才算一梭打完，一梭**只出一句**（`{n, total}`，见 ``_flush_shot_bursts``）。
    #    放在最后：它只依赖"这一帧到了什么 + 现在几点"，跟别的 detector 没有先后关系；
    #    一帧最多产出一条，真正的出口角逐仍在 ``_pick`` 里按档内 PRIORITY 走
    #    （``you_killed``(30) > ``you_shot``(26) > ``reload_detail``(11)）。
    #    v2.36：``you_fired`` 骨架优先（它一帧也只放一条）；两套引擎互斥
    #    （``_fire_seen`` 一翻，``_flush_shot_bursts`` 直接返回），所以不会同帧撞车。
    self._flush_fire_bursts(derived, frame, battle, alive, now)
    self._flush_shot_bursts(derived, frame, battle, alive, now)

    # ⑫ 过热（v2.62）：只做 **A 档（到顶）+ C 档（凉回来）**，⛔ 不做 80%/90% 预警
    #    （链路实测约 15 秒，临界提示说出来早就过了）。判据只读 ``me.heat``
    #    （``{max, value, overheated}``，自己的炮管），缺键/``max`` 不是正数 → 整块静默。
    self._heat_step(derived, frame, me, battle, now)

    # 基线最后推进：上面所有比较用的都是"上一帧的值"。
    if reload_ratio is not None:
        self._prev_reload = reload_ratio
    if health is not None:
        self._prev_health = health
    if fires is not None:
        self._prev_fires = fires
    if enemy_alive is not None:
        self._prev_enemy_alive = enemy_alive
    if ally_alive is not None:
        self._prev_ally_alive = ally_alive
    return derived


def _countdown_step(self, out: list[dict[str, Any]], frame: Frame, period: int | None) -> None:
    """``t_left`` 驱动的倒计时（v2.23 / M3）：**下降沿进档**才说，每档一局一次。

    四道读端闸（缺一条就不许用这个值，规格 B）：
      ① ``t_left`` 是 None / 缺键 / 非数字 → 跳过（**不是 0**）；``t_src`` 不是
         ``"server_clock"``、``t_period`` 不等于本帧 ``arena.period`` 同样作废
         —— 三个前置条件都在 :func:`_arena_t_left` 一处判，别在这里再写一份；
      ② ``t_left == 0`` → 一个字都不说（推导值**不许判结束**；哪怕刚跨过 30 也不说）；
      ③ 本局见过 ``overtime is True`` → 整局静音（``_countdown_locked``，换局才开）；
      ④ 换局由 ``_clear_derived`` 清账（基线 / 档位 / 锁 / 计数一起归零）。

    档位口径（规格 C）：看**当前值落在哪个档**，且必须比上一帧**变小**才开口 ——
      ``>120`` 秒   → 还不说；
      ``(60,120]``  → ``countdown_2min``（"还有两分钟。"）；
      ``(30,60]``   → ``countdown_1min``（"还有一分钟。"）；
      ``(0,30]``    → ``countdown_30s``（"剩最后半分钟。"）。

    为什么按"当前值所在档"而不是"跨过哪条线"：两帧之间跨好几档是协议允许的
    （resync 会 null 一帧、换阶段会换 t_period、插件也可能晚启动）。按阈值挑档会
    出现"130 → 25 时说两分钟"这种假信息；按当前档说，出口那句永远与**现在**的
    剩余秒相称。回弹（t_left 变大）不开口，已用掉的档位也不复活（额度不还）。
    """
    t_left = _arena_t_left(frame, period)
    if t_left is None:
        # ① 看不到 / 不可信：**不更新基线** —— resync 只是单帧 null，保留上一次
        # 可用的值，才能判断"之后这一跳是不是往下走"。
        return
    self._time_src = TIME_SRC_T_LEFT
    previous = self._countdown_prev
    self._countdown_prev = t_left
    band = _countdown_band_for(t_left)
    band_changed = band != self._countdown_band
    self._countdown_band = band
    if previous is None:
        # 换局/启动后的第一帧：只接住局面（和别的 detector 同一条规矩）。
        return
    if t_left >= previous:
        return  # 没往下走（回弹/不动）→ 一个字都不说
    if t_left <= 0.0:
        # ② 0 是"推导值到点了"，**不是**结束。静音，只在跨进来那一帧留一行日志。
        if band_changed:
            self._log_drop(COUNTDOWN_EVENT_ID, "t_left_zero")
        return
    if band is None:
        return  # >120 秒：还宽裕
    if self._countdown_locked:
        # ③ 本局加时过：加时没有确定终点，"还剩两分钟"就是假信息。只在"进了新档"
        # 的那一帧记一行（4Hz 下不许刷屏）。
        if band_changed and band not in self._countdown_tiers_used:
            self._log_drop(COUNTDOWN_EVENT_ID, "countdown_locked(overtime)")
        return
    if band in self._countdown_tiers_used:
        return  # 这一档已经说过了（回弹不复活）
    if self._countdown_count >= COUNTDOWN_MAX_LINES:
        self._log_drop(COUNTDOWN_EVENT_ID, "countdown_quota_used")
        return
    # 额度**不在这里**记账：绑在"说出口"上（``_commit``），被别的句子顶掉时
    # 下一帧只要还在同一档就能补说 —— 和 ``time_low`` 同一条规矩。
    self._emit(out, COUNTDOWN_EVENT_ID, frame, {"tier": band})


def _heat_step(
    self,
    out: list[dict[str, Any]],
    frame: Frame,
    me: dict[str, Any],
    battle: bool,
    now: float,
) -> None:
    """过热（v2.62）：只做 **A 档（炮管到顶）+ C 档（凉回来）**，⛔ 不做临界预警。

    数据源只有 ``me.heat``（自己的炮管，屏幕上看得到）::

        {"max": 100.0, "value": <float>, "overheated": <bool>}

    **为什么没有 80%/90% 预警**（作者 2026-11-22 亲口）：插件把文本推给猫娘 → 她真正
    用 TTS 说出来，链路实测**约 15 秒**；临界提示说出来时温度早就过了，纯废。所以话术
    是**状态陈述**（"炮管烫了"／"凉下来了"），不是"立刻停止"这种时限指令。

    判据（边沿，缺一条都不说）：

    * **A**：``overheated`` 由 falsy → truthy（**权威信号优先**）；``overheated``
      缺键/脏值时才回退数值判据 ``value >= 0.99 * max``（真机 17:49 就是撞到 100 触发）。
    * **C**（v2.66 改判据，作者 2026-11-22 20:1x）：① 当前 ``overheated`` 为 falsy；
      ② 当前 ``value <= HEAT_COOLED_VALUE``（回到零附近）；③ **本轮峰值**
      ``_heat_peak_value >= HEAT_COOLED_PEAK_RATIO(50%) × max`` —— 这条是"值不值得说"的
      **唯一阀门**。⛔ **不再**要求"本局说过「烫了」"（``_heat_overheated_seen`` 只留作状态
      记录）：A 被 10 秒间隔/额度压掉时，C 该说还得说（"凉下来了"= 又能开火了，不能说没就没）。
      ⛔ 也不是"只要从 >1 掉到 <=1"就算 —— 峰值只到 20% 的小幅波动不许报。

    两道闸（v2.67 起只剩一条）：A/C **共用** ``HEAT_LINE_GAP_S``（10 秒）间隔；
    不足只算同一次 → 丢弃并留 ``heat_gap(剩x.xs)``。**取消每局 2 句额度**
    （过热是战斗中频繁状况，设上限会把后面的播报吃掉）；``_heat_a_count`` /
    ``_heat_c_count`` 只作诊断计数。热管理 drop 日志按 ``HEAT_DROP_LOG_INTERVAL_S``
    （10 秒/同一 reason）限流，避免 4Hz 刷屏。

    缺键 / 非 dict / ``max`` 不是正数 / ``value`` 不是数字 → 整块当"没这机制"，
    全程静默、**不推进基线**（下一帧读到了仍然是"第一次"）。
    """
    heat = me.get("heat")
    if not isinstance(heat, dict):
        # 没有这个机制 / 老 mod / 车库帧：基线清空（含本轮峰值），整块静默。
        self._heat_prev_value = None
        self._heat_prev_overheated = None
        self._heat_peak_value = 0.0
        self._heat_c_pending = False
        return
    maximum = _as_number(heat.get("max"))
    value = _as_number(heat.get("value"))
    if maximum is None or float(maximum) <= 0.0 or value is None:
        # ``max`` 不是正数 / ``value`` 读不到：整块当"没这机制"（不猜、不动基线）。
        self._heat_peak_value = 0.0
        self._heat_c_pending = False
        return
    ratio = float(value) / float(maximum)
    raw_overheated = heat.get("overheated")
    authoritative = raw_overheated if isinstance(raw_overheated, bool) else None
    overheated = authoritative if authoritative is not None else ratio >= HEAT_OVERHEAT_RATIO
    prev_value = self._heat_prev_value
    prev_overheated = self._heat_prev_overheated
    # v2.66：本轮峰值（同一单位）——C 档唯一的"值不值得说"阀门。
    peak_before = self._heat_peak_value
    if float(value) > self._heat_peak_value:
        self._heat_peak_value = float(value)
    peak = self._heat_peak_value
    # 基线**先推进**：A/C 两个判据用的都是"上一帧"，这一帧的值从这里开始生效。
    self._heat_prev_value = float(value)
    self._heat_prev_overheated = overheated
    if self._heat_c_pending and float(value) > HEAT_COOLED_VALUE:
        # 温度重新升过"凉"的门槛 = 新的一轮，旧的 C 补说作废。
        self._heat_c_pending = False
    # v2.66 诊断 trace（纯日志、5 秒限流、⛔ 不进 state.json、不影响任何判据）。
    self._heat_trace(
        now,
        value=float(value),
        maximum=float(maximum),
        ratio=ratio,
        peak=peak,
        peak_ratio=peak / float(maximum),
        overheated=overheated,
        prev_value=prev_value,
        prev_overheated=prev_overheated,
        peak_grew=float(value) > peak_before,
    )
    if not battle:
        return
    if overheated and prev_overheated is False:
        # A 档：到顶的**边沿**（换局/启动首帧 prev 是 None → 只建基线，不报）。
        self._heat_overheated_seen = True
        self._heat_emit(out, frame, HEAT_OVERHEATED_EVENT_ID, now)
    c_peak_ok = peak >= HEAT_COOLED_PEAK_RATIO * float(maximum)
    if not overheated and float(value) <= HEAT_COOLED_VALUE and (self._heat_c_pending or c_peak_ok):
        # C 档（v2.67）：判据成立就**立刻清零峰值**（无论能不能说出口）——
        # 同一个过热周期只判定一次，避免"被 gap 挡住 → 下一帧判据再成立 → 4Hz 刷 drop"。
        self._heat_peak_value = 0.0
        if (
            self._heat_c_pending
            and self._heat_last_at is not None
            and now - self._heat_last_at < HEAT_LINE_GAP_S
        ):
            # pending 只在间隔过后补试一次；间隔内不重复判定、也不重复记 drop。
            return
        emitted = self._heat_emit(out, frame, HEAT_COOLED_EVENT_ID, now)
        if emitted:
            self._heat_c_pending = False
        else:
            # 只有 10 秒间隔能挡下它；留 pending，等间隔到点补说一次。
            self._heat_c_pending = True


def _heat_trace(
    self,
    now: float,
    *,
    value: float,
    maximum: float,
    ratio: float,
    peak: float,
    peak_ratio: float,
    overheated: bool,
    prev_value: float | None,
    prev_overheated: bool | None,
    peak_grew: bool,
) -> None:
    """v2.66：过热诊断 trace（**纯日志**，⛔ 不进 state.json、⛔ 不影响任何判据）。

    三种 cause（同一帧最多算一种，优先级 flip > zero > peak）：

    * ``flip``：``overheated`` 翻转（A 档的边沿就是这里；C 档也看得到"锁放下"）；
    * ``zero``：``value`` 跨过 ``HEAT_COOLED_VALUE``（回到零附近那一跳）；
    * ``peak``：本轮**峰值占比**跨过 ``HEAT_PEAK_STEP``（0.1/0.2/…/1.0）台阶。

    限流：``HEAT_TRACE_INTERVAL_S``（5 秒）内同一行只打一次 —— 4Hz 逐帧不刷屏。
    行格式（照派单）：``heat trace: value=88.0/100.0 r=0.88 peak=100.0/1.00 over=False cause=peak``
    """
    last = self._heat_trace_at
    if last is not None and 0.0 <= now - last < HEAT_TRACE_INTERVAL_S:
        return
    cause = None
    if prev_overheated is not None and prev_overheated != overheated:
        cause = "flip"
    elif prev_value is not None and prev_value > HEAT_COOLED_VALUE >= value:
        cause = "zero"
    elif peak_grew:
        step = int(peak_ratio / HEAT_PEAK_STEP + 1e-9)      # 0.1 → 1、0.3 → 3（台阶号）
        if step >= 1 and step > self._heat_trace_step:
            cause = "peak"
            self._heat_trace_step = step
    if cause is None:
        return
    self._heat_trace_at = now
    self._log(
        "heat trace: value=%.1f/%.1f r=%.2f peak=%.1f/%.2f over=%s cause=%s",
        value, maximum, ratio, peak, peak_ratio, overheated, cause,
    )


def _heat_emit(
    self,
    out: list[dict[str, Any]],
    frame: Frame,
    event_id: str,
    now: float,
) -> bool:
    """过热 A/C 的出口闸：**共用** 10 秒间隔（v2.67：每局不限句数）；被挡只留真实 reason。"""
    if self._heat_last_at is not None:
        left = HEAT_LINE_GAP_S - (now - self._heat_last_at)
        if left > 0.0:
            self._heat_drop(event_id, now, "heat_gap", f"heat_gap(剩{left:.1f}s)")
            return False
    if event_id == HEAT_OVERHEATED_EVENT_ID:
        self._heat_a_count += 1
    else:
        self._heat_c_count += 1
    self._heat_last_at = now
    self._emit(out, event_id, frame, {})
    return True


def _heat_drop(self, event_id: str, now: float, reason_key: str, reason: str) -> None:
    """热管理专用 drop 日志：**同一个 reason** 每 ``HEAT_DROP_LOG_INTERVAL_S`` 秒最多一行。

    照 ``_reload_trace`` 的写法（钟用 ``observe()`` 的 ``now``）：4Hz 逐帧 drop 会把
    日志刷爆，排障只需要"哪道闸、哪一帧"，10 秒粒度足够。
    """
    last = self._heat_drop_at.get(reason_key)
    if last is not None and now - last < HEAT_DROP_LOG_INTERVAL_S:
        return
    self._heat_drop_at[reason_key] = now
    self._log_drop(event_id, reason)
