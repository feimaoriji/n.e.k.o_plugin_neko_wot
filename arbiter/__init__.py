"""要不要说话、说什么 —— 纯函数式仲裁器。

输入一帧（:class:`~.state_reader.Frame`）+ 当前时刻，输出一句要说的话或 ``None``。
不做 IO、不取时钟、不替换 ``{MASTER_NAME}``（占位符留给宿主在注入边界展开）。
**唯一的 IO 例外**是 v2.15 的决策日志：只往**注入进来的 logger** 写一行 INFO
（见下面「决策日志」一节），不读文件、不写文件、不取时钟，``debug_log=False`` 时连这行都没有。
**文本不在这个文件里**（v2.8 / US-006）：所有台词都在 ``data/phrases.json``，由
:class:`~.phrases.PhraseBook` 读进来并按 ``event_id / tier`` 取句。本模块只决定
"这一帧说不说、说哪个事件的哪一档、占位符填什么"，以及占位符的**取值**（中文
数字、方位词这类"算出来的东西"）。话术表读不到 → 自动退化为内置默认表，不崩。

合规是硬约束：文本只允许来自白名单信息源（``me.*``、``team`` 四个计数、已发生
``events``、``result.*``），并且只读事件 payload 里白名单内的键。事件 payload
再花哨也进不了输出——这是"敌方字段绝不入话术"的实现层保证。

紧急度分三级（v2.12 / US-002）：:data:`EVENT_LEVELS` 把每个事件 id 归进
``critical`` / ``warning`` / ``info`` 之一，:data:`LEVEL_PRIORITY` 给出三档在通道层的
数值（90 / 50 / 10，越大越急），:data:`PRIORITY` 只剩"同一档内谁先念"的作用域。
未登记的 id 一律按 ``warning``（:data:`DEFAULT_LEVEL`）处理，**不抛异常** —— 老版本
mod 发来个新事件 id 只该少说话，不该把整个插件打哑。档位判定要跨模块复用，请
``from .arbiter import EVENT_LEVELS, LEVEL_PRIORITY``，别在别处再抄一张表。

每帧判定顺序（v2.12 / US-003）：**一帧最多一条**。有 ``critical`` 时按
``interrupt_enabled`` 决定"无视 ``min_gap_s`` 当场说"还是"排队不抢话"；没有才看
``warning``（受 ``min_gap_s``，被拦排队）；最后才轮到 ``info``（还要过
``idle_fill_s`` 空闲闸，被拦直接丢）。同帧跨档永远高档压低档。最后真的说出口的
那句会记进 :attr:`Arbiter.last_cue`（event_id / level / text / priority），
``observe()`` 的返回类型仍是 ``str | None``。

## 决策日志（v2.15 / P0，2026-11-01 夜）

**成功推送原来一个字都不打**，实机出事只能靠耳朵 —— 这是当时最大的观测盲区。
现在 :meth:`Arbiter.observe` 的每个决策点都留一行 INFO（``logger`` 由插件在
``startup()`` 里传进来 = 插件自己的 logger，落进 ``N.E.K.O_Plugin_neko_wot_*.log``）：

* ``arbiter: fresh=[you_hit,you_damaged] derived=[team_numbers]`` —— 这一帧到了什么
* ``arbiter: pick critical=None warning=you_hit info=None`` —— 每档选中谁
* ``drop <id> reason=<真闸门名>`` —— **每个被丢的候选一行**，原因只许写真实闸门
  （``team_events_off`` / ``type_cooldown(剩3.2s)`` / ``gap(剩0.8s)`` / ``queue_not_empty(n=2)`` /
  ``idle_fill(剩6.0s)`` / ``no_text`` / ``forbidden_text`` / ``repeated_text`` /
  ``death_already_spoken(deaths=1)`` / ``same_tier_lost_to_<胜者>`` /
  ``level_lost_to_<胜出档>`` / ``interrupt_off`` / ``quota_used`` / ``seen(seq=123)`` /
  ``frontline_team_behind`` / ``queue_full``）；真的进了队列的会在行尾加 `` -> enqueued``
* ``speak <id> level=<档> text="<原文>"`` / ``enqueue|expire|discard|clear_queue …``

**安静帧一个字都不打**（poll 每秒一帧；没有新候选且队列为空就直接返回，见
``observe()`` 的早退），所以正常一局是几十到一两百行，不是每秒几十行。
``debug_log=False`` 时整组关掉（配置层默认 true，见 ``settings.DEFAULT_DEBUG_LOG``）。
"""

from __future__ import annotations

import logging
import math
import re
from collections import OrderedDict, deque
from datetime import date, datetime, timedelta
from typing import Any, Callable, Mapping, NamedTuple, Sequence

from ..clip_params import (
    DEFAULT_SHORT_RELOAD_S,
    VehicleClipParams,
    VehicleClipTable,
    default_vehicle_clip_table,
)
from ..clip_params import (
    # S2：shot.py 内部直接用 ``clip_params.is_autocannon``；这里保留拆分前的命名空间
    # （用例/排障会从 ``arbiter`` 取），``as`` 同名是显式 re-export 的写法。
    is_autocannon as is_autocannon,
)
from ..history import Battle, History, last_results, vehicle_average_damage
from ..phrases import DEFAULT_PHRASES, PHRASE_BOOK, PhraseBook
from ..state_reader import STATUS_OK, Frame
from . import derive as _derive_impl
from . import reload as _reload_impl
from . import shot as _shot_impl
from ._values import _as_count, _as_number, _as_ratio, _event_timestamp, _own_state_gate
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
    COUNTDOWN_TIER_SET,
    COUNTDOWN_TIERS,
    ENEMY_LOW_AT,
    HIT_DIRECTION_FRONT_MAX_DEG,
    HIT_DIRECTION_REAR_MIN_DEG,
    HIT_DIRECTION_SAME_BAND_S,
    HIT_DIRECTION_SECTOR_EDGE_DEG,
    HIT_DIRECTION_TIER_PREFIX,
    HIT_SECTOR_BANDS,
    HIT_SECTOR_WORDS,
    HIT_SECTORS,
    NUMBERS_BIG_ADV,
    NUMBERS_BIG_DIFF,
    NUMBERS_BIG_DIS,
    NUMBERS_EVEN,
    NUMBERS_MIN_GAP_S,
    NUMBERS_SMALL_ADV,
    NUMBERS_SMALL_DIS,
    NUMBERS_TIERS,
    NUMBERS_UNKNOWN,
    NUMBERS_WAVE,
    TEAM_BEHIND_AT,
    TEAM_BEHIND_MAX_PER_BATTLE,
    TEAM_EVENT_IDS,
    TEAM_NUMBERS_FLIP_MAX_PER_BATTLE,
    TIME_LOW_S,
    TIME_SRC_EVENT_IDS,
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
    MECH_BOOST_EVENT_ID,
    MECH_BOOST_JITTER_S,
    MECH_BOOST_MECHS,
    MECH_BOOST_ON_TIERS,
    MECH_BOOST_STATE_OFF,
    MECH_BOOST_STATE_ON,
    MECH_BOOST_STATES,
    MECH_BOOST_TIERS,
    MECH_MAX_LINES_PER_BATTLE,
    MECH_OPENING_ORDER,
    MECH_OPENING_TIERS,
    MECH_SWITCH_TIERS,
    TRACK_BREAK_MAX_PER_WINDOW,
    TRACK_BREAK_TIER_SET,
    TRACK_BREAK_TIERS,
    TRACK_BREAK_WINDOW_S,
    TRACK_DESTROYED_SHIFT,
    TRACK_DEVICE_BITS,
)
from .config_speech import (
    _COUNT_NUMERAL,
    _ENEMY_COUNT_PHRASE,
    _EPS,
    _MAX_TEXT_FIELD,
    ASSIST_QUIET_S,
    AUTO_ALL_RICOCHET_MAX_PER_BATTLE,
    AUTO_ALL_RICOCHET_MIN_FIRED,
    BATTLE_START_VEHICLE_MIN_BATTLES,
    BURST_GAP_S,
    BURST_WINDOW_EXEMPT,
    CLIP_AIM_JITTER_S,
    CLIP_AIM_K,
    CLIP_BURST_MARGIN_S,
    CLIP_BURST_MAX_S,
    CLIP_CAP_BASE_S,
    CLIP_CAP_HARD_S,
    CLIP_CAP_K,
    CLIP_DROP_HOLD_S,
    CLIP_LOW_EFF_MAX_PER_BATTLE,
    CLIP_PENDING_EPS_S,
    COUNT_MASK,
    DEATH_QUIET_BYPASS,
    DEFAULT_COOLDOWN_S,
    DEFAULT_DEBUG_LOG,
    DEFAULT_LEVEL,
    DEFAULT_PRIORITY,
    DEFERRABLE,
    DERIVED_COOLDOWN_S,
    DERIVED_EVENT_IDS,
    EMPTY_CLIP_TIERS,
    EMPTY_GRACE_S,
    ENEMY_COUNT_WORDS,
    EVENT_LEVELS,
    FIRE_EVENT_ID,
    FIRE_FLIGHT_OFFSET_S,
    FIRE_MARGIN_OVER_5_S,
    FIRE_MARGIN_TIERS,
    FIRE_MAX_SHOTS,
    FORBIDDEN_WORD_GROUPS,
    FRONTLINE_TEAM_COOLDOWN_S,
    FUZE_EVENT_ID,
    FUZE_KINDS,
    FUZE_MAX_PER_BATTLE,
    GAP_BYPASS,
    HIT_REACTION_BURST_SAMPLES,
    HIT_REACTION_COOLDOWN_S,
    HIT_REACTION_CRITICAL_RATIO,
    HIT_REACTION_EVENT_IDS,
    HIT_REACTION_FULL_CRITICAL_RATIO,
    HIT_REACTION_FULL_HEAVY_RATIO,
    HIT_REACTION_HEAVY_RATIO,
    HIT_REACTION_MAX_PER_BATTLE,
    HIT_REACTION_MERGE_HITS,
    HIT_REACTION_MERGE_WINDOW_S,
    HIT_SAMPLES,
    HP_CRITICAL,
    HP_REARM,
    JUDGED_GROUPS,
    LATEST_WINS,
    LEVEL_CRITICAL,
    LEVEL_INFO,
    LEVEL_PRIORITY,
    LEVEL_WARNING,
    LEVELS,
    MAX_DERIVED_SEEN,
    MAX_SEEN,
    MODE_SWITCHED_EVENT_ID,
    PAYLOAD_ALLOWED_BOOL_KEYS,
    PAYLOAD_ALLOWED_KEYS,
    PAYLOAD_ALLOWED_LIST_KEYS,
    PENDING_MAX,
    PENDING_TTL_S,
    PRIORITY,
    QUOTA_EVENT_IDS,
    RECAP_AVG_MIN_BATTLES,
    RECAP_CARRY_KILLS,
    RECAP_SHORT_BATTLE_S,
    RELOAD_READY,
    SEEN_LOG_IDS,
    SHELL_PARAMS_EVENT_ID,
    SHELL_PARAMS_MAX_PER_BATTLE,
    SHELL_PARAMS_SUBTYPES,
    SHOT_HIT_IN_REPORT,
    SIGHT_READY_EVENT_ID,
    SIGHT_READY_MAX_PER_BATTLE,
    SPEECH_BURST_WINDOW_S,
    STREAK_COOLDOWN_S,
    STREAK_LEN,
    SUPPRESS_LOG_YAWS,
    SUPPRESS_MAX_PER_BATTLE,
    SUPPRESS_MIN_DROP,
    SUPPRESS_MIN_HITS,
    SUPPRESS_SPREAD_DEG,
    SUPPRESS_WINDOW_S,
    TEAM_BEHIND_ENDGAME_ALLY,
    TEAM_BEHIND_ENDGAME_DIFF,
    TEAM_BEHIND_TIER_BIG,
    TEAM_BEHIND_TIER_ENDGAME,
    TEAM_BEHIND_TIER_MAX_PER_BATTLE,
    TEAM_BEHIND_TIER_MILD,
    TEAM_BEHIND_TIERS,
    TYPE_COOLDOWN_S,
    YOU_SALVO_EVENT_ID,
    YOU_SHOT_ALPHA_RATIO,
    YOU_SHOT_EVENT_ID,
    YOU_SHOT_MAX_DMG,
    YOU_SHOT_MAX_SHOTS,
    YOU_SHOT_THROTTLE_EXEMPT,
    clip_cap_eff,
    fire_margin_for,
)
from .derive import (
    _NUMBERS_SIDES,
    _arena_overtime,
    _arena_t_left,
    _arena_time_left,
    _countdown_band_for,
    _is_battle_period,
    _is_frontline,
    _numbers_flip,
    _numbers_side,
    _numbers_snapshot,
    _outcome_from_payload,
    _outcome_from_state,
    _resolve_outcome,
    _team_behind,
    _team_behind_severity,
    _team_behind_tier,
)
from .hitdir import (
    _HIT_THREE_TIER_OF,
    _angle_gap,
    _directions_spread,
    _finite_float,
    _format_yaws,
    _hit_band_text,
    _hit_direction_band,
    _hit_direction_band_for,
    _hit_relative_deg,
    _hit_yaw_deg,
    _hit_yaws,
    wrap_pi,
)
from .reload import (
    DRUM_SHAPES,
    RELOAD_DETAIL_EVENT_ID,
    RELOAD_DETAIL_FULL_CLIP_ETA_MAX_S,
    RELOAD_DETAIL_MAX_LINES,
    RELOAD_DETAIL_TIER_COOLDOWN_S,
    RELOAD_DETAIL_TIER_EMPTY,
    RELOAD_DETAIL_TIER_FULL,
    RELOAD_DETAIL_TIER_INTERRUPT_BOOST,
    RELOAD_DETAIL_TIER_INTERRUPT_REVERT,
    RELOAD_DETAIL_TIER_INTERRUPT_UNKNOWN,
    RELOAD_DETAIL_TIER_LAST,
    RELOAD_DETAIL_TIER_RANK,
    RELOAD_DETAIL_TIER_SET,
    RELOAD_DETAIL_TIER_SWAP,
    RELOAD_DETAIL_TIER_SWAP_QUICK,
    RELOAD_DETAIL_TIERS,
    RELOAD_TRACE_INTERVAL_S,
    SHELL_SWAP_COOLDOWN_S,
    SHELL_SWAP_LATCH_S,
    SHELL_SWAP_QUICK_COOLDOWN_S,
    GunState,
    _as_seconds,
    _as_tristate_bool,
    _drum_boost,
    _drum_field,
    _drum_revert,
    _drum_shape,
    _reload_detail_tier_for,
    _reload_full_edge,
    _reload_interrupt_tier_for,
    _reload_shell_type,
    _trace_text,
    gun_state_from,
)
from .render.lines import (
    BIG_ASSIST_DELTA,
    BIG_HIT_DELTA,
    _render_assisted,
    _render_damage,
    _render_mode_switched,
    _render_team_loss,
    _render_team_numbers,
    _render_you_hit,
    _render_you_shot,
)
from .render.values import (
    _CN_DIGITS,
    LOW_HP_LINES,
    _cn_number,
    _display_vehicle,
    _fmt,
    _low_hp_line,
    _own_vehicle,
    _spoken_health,
)
from .shot import (
    ClipBurstWindow,
    FireSequence,
    ShotBurst,
    _alpha_ratio_threshold,
    _count_invariant_violation,
    _you_fired_fields,
    _you_shot_alpha,
    _you_shot_arc,
    _you_shot_fields,
    _you_shot_result_fields,
)

__all__ = [
    "_CN_DIGITS",
    "_COUNT_NUMERAL",
    "_ENEMY_COUNT_PHRASE",
    "_EPS",
    "_HIT_THREE_TIER_OF",
    "_MAX_TEXT_FIELD",
    "_NUMBERS_SIDES",
    "ARENA_OVERTIME_KEY",
    "ARENA_PERIOD_BATTLE_MIN",
    "ARENA_PERIOD_SETTLE",
    "ARENA_T_LEFT_KEY",
    "ARENA_T_PERIOD_KEY",
    "ARENA_T_SRC_KEY",
    "ARENA_T_SRC_SERVER_CLOCK",
    "ARENA_TIME_LEFT_KEY",
    "ASSIST_QUIET_S",
    "BATTLE_START_VEHICLE_MIN_BATTLES",
    "BIG_ASSIST_DELTA",
    "BIG_HIT_DELTA",
    "BURST_GAP_S",
    "BURST_WINDOW_EXEMPT",
    "CLIP_AIM_JITTER_S",
    "CLIP_AIM_K",
    "CLIP_BURST_MARGIN_S",
    "CLIP_BURST_MAX_S",
    "CLIP_CAP_BASE_S",
    "CLIP_CAP_HARD_S",
    "CLIP_CAP_K",
    "AUTO_ALL_RICOCHET_MAX_PER_BATTLE",
    "AUTO_ALL_RICOCHET_MIN_FIRED",
    "CLIP_DROP_HOLD_S",
    "CLIP_LOW_EFF_MAX_PER_BATTLE",
    "CLIP_PENDING_EPS_S",
    "COUNT_MASK",
    "COUNTDOWN_EVENT_ID",
    "COUNTDOWN_MAX_LINES",
    "COUNTDOWN_TIER_SET",
    "TEAM_NUMBERS_FLIP_MAX_PER_BATTLE",
    "COUNTDOWN_TIERS",
    "DEATH_QUIET_BYPASS",
    "DEFAULT_COOLDOWN_S",
    "DEFAULT_DEBUG_LOG",
    "DEFAULT_LEVEL",
    "DEFAULT_PHRASES",
    "DEFAULT_PRIORITY",
    "DEFAULT_SHORT_RELOAD_S",
    "DEFERRABLE",
    "DERIVED_COOLDOWN_S",
    "DERIVED_EVENT_IDS",
    "DRUM_SHAPES",
    "EMPTY_CLIP_TIERS",
    "EMPTY_GRACE_S",
    "ENEMY_COUNT_WORDS",
    "ENEMY_LOW_AT",
    "EVENT_LEVELS",
    "FIRE_EVENT_ID",
    "FIRE_FLIGHT_OFFSET_S",
    "FIRE_MARGIN_OVER_5_S",
    "FIRE_MARGIN_TIERS",
    "FIRE_MAX_SHOTS",
    "FORBIDDEN_WORD_GROUPS",
    "FRONTLINE_TEAM_COOLDOWN_S",
    "GAP_BYPASS",
    "HEAT_COOLED_EVENT_ID",
    "HEAT_COOLED_VALUE",
    "HEAT_COOLED_PEAK_RATIO",
    "HEAT_PEAK_STEP",
    "HEAT_TRACE_INTERVAL_S",
    "HEAT_DROP_LOG_INTERVAL_S",
    "HEAT_LINE_GAP_S",
    "HEAT_OVERHEATED_EVENT_ID",
    "HEAT_OVERHEAT_RATIO",
    "HIT_DIRECTION_FRONT_MAX_DEG",
    "HIT_DIRECTION_REAR_MIN_DEG",
    "HIT_DIRECTION_SAME_BAND_S",
    "HIT_DIRECTION_SECTOR_EDGE_DEG",
    "HIT_DIRECTION_TIER_PREFIX",
    "HIT_REACTION_BURST_SAMPLES",
    "HIT_REACTION_COOLDOWN_S",
    "HIT_REACTION_CRITICAL_RATIO",
    "HIT_REACTION_EVENT_IDS",
    "HIT_REACTION_FULL_CRITICAL_RATIO",
    "HIT_REACTION_FULL_HEAVY_RATIO",
    "HIT_REACTION_HEAVY_RATIO",
    "HIT_REACTION_MAX_PER_BATTLE",
    "HIT_REACTION_MERGE_HITS",
    "HIT_REACTION_MERGE_WINDOW_S",
    "HIT_SAMPLES",
    "HIT_SECTOR_BANDS",
    "HIT_SECTOR_WORDS",
    "HIT_SECTORS",
    "HP_CRITICAL",
    "HP_REARM",
    "JUDGED_GROUPS",
    "LATEST_WINS",
    "LEVEL_CRITICAL",
    "LEVEL_INFO",
    "LEVEL_PRIORITY",
    "LEVEL_WARNING",
    "LEVELS",
    "LOGGER",
    "LOW_HP_LINES",
    "MAX_DERIVED_SEEN",
    "MAX_SEEN",
    "MECH_BOOST_EVENT_ID",
    "MECH_BOOST_JITTER_S",
    "MECH_BOOST_MECHS",
    "MECH_BOOST_ON_TIERS",
    "MECH_BOOST_STATE_OFF",
    "MECH_BOOST_STATE_ON",
    "MECH_BOOST_STATES",
    "MECH_BOOST_TIERS",
    "MECH_MAX_LINES_PER_BATTLE",
    "MECH_OPENING_ORDER",
    "MECH_OPENING_TIERS",
    "MECH_SWITCH_TIERS",
    "NUMBERS_BIG_ADV",
    "NUMBERS_BIG_DIFF",
    "NUMBERS_BIG_DIS",
    "NUMBERS_EVEN",
    "NUMBERS_MIN_GAP_S",
    "NUMBERS_SMALL_ADV",
    "NUMBERS_SMALL_DIS",
    "NUMBERS_TIERS",
    "NUMBERS_UNKNOWN",
    "NUMBERS_WAVE",
    "PAYLOAD_ALLOWED_BOOL_KEYS",
    "PAYLOAD_ALLOWED_KEYS",
    "PAYLOAD_ALLOWED_LIST_KEYS",
    "PENDING_MAX",
    "PENDING_TTL_S",
    "PHRASE_BOOK",
    "PRIORITY",
    "QUOTA_EVENT_IDS",
    "RECAP_AVG_MIN_BATTLES",
    "RECAP_CARRY_KILLS",
    "RECAP_SHORT_BATTLE_S",
    "RELOAD_DETAIL_EVENT_ID",
    "RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED",
    "RELOAD_DETAIL_FULL_CLIP_ETA_MAX_S",
    "RELOAD_DETAIL_MAX_LINES",
    "RELOAD_DETAIL_TIER_COOLDOWN_S",
    "RELOAD_DETAIL_TIER_EMPTY",
    "RELOAD_DETAIL_TIER_FULL",
    "RELOAD_DETAIL_TIER_INTERRUPT_BOOST",
    "RELOAD_DETAIL_TIER_INTERRUPT_REVERT",
    "RELOAD_DETAIL_TIER_INTERRUPT_UNKNOWN",
    "RELOAD_DETAIL_TIER_LAST",
    "RELOAD_DETAIL_TIER_RANK",
    "RELOAD_DETAIL_TIER_SET",
    "RELOAD_DETAIL_TIER_SWAP",
    "RELOAD_DETAIL_TIER_SWAP_QUICK",
    "RELOAD_DETAIL_TIERS",
    "RELOAD_READY",
    "RELOAD_TRACE_INTERVAL_S",
    "SHELL_PARAMS_EVENT_ID",
    "SHELL_PARAMS_MAX_PER_BATTLE",
    "SHELL_PARAMS_SUBTYPES",
    "SHELL_SWAP_COOLDOWN_S",
    "SHELL_SWAP_QUICK_COOLDOWN_S",
    "SHELL_SWAP_LATCH_S",
    "SEEN_LOG_IDS",
    "SHOT_HIT_IN_REPORT",
    "SIGHT_READY_EVENT_ID",
    "SIGHT_READY_MAX_PER_BATTLE",
    "SPEECH_BURST_WINDOW_S",
    "STATUS_OK",
    "STREAK_COOLDOWN_S",
    "STREAK_LEN",
    "SUPPRESS_LOG_YAWS",
    "SUPPRESS_MAX_PER_BATTLE",
    "SUPPRESS_MIN_DROP",
    "SUPPRESS_MIN_HITS",
    "SUPPRESS_SPREAD_DEG",
    "SUPPRESS_WINDOW_S",
    "TEAM_BEHIND_AT",
    "TEAM_BEHIND_ENDGAME_ALLY",
    "TEAM_BEHIND_ENDGAME_DIFF",
    "TEAM_BEHIND_MAX_PER_BATTLE",
    "TEAM_BEHIND_TIER_BIG",
    "TEAM_BEHIND_TIER_ENDGAME",
    "TEAM_BEHIND_TIER_MAX_PER_BATTLE",
    "TEAM_BEHIND_TIER_MILD",
    "TEAM_BEHIND_TIERS",
    "TEAM_EVENT_IDS",
    "TIME_LOW_S",
    "TIME_SRC_EVENT_IDS",
    "TIME_SRC_T_LEFT",
    "TIME_SRC_TIME_LEFT",
    "TRACK_BREAK_MAX_PER_WINDOW",
    "TRACK_BREAK_TIER_SET",
    "TRACK_BREAK_TIERS",
    "TRACK_BREAK_WINDOW_S",
    "TRACK_DESTROYED_SHIFT",
    "TRACK_DEVICE_BITS",
    "TYPE_COOLDOWN_S",
    "YOU_SALVO_EVENT_ID",
    "YOU_SHOT_ALPHA_RATIO",
    "YOU_SHOT_EVENT_ID",
    "YOU_SHOT_MAX_DMG",
    "YOU_SHOT_MAX_SHOTS",
    "YOU_SHOT_THROTTLE_EXEMPT",
    "Any",
    "Arbiter",
    "Battle",
    "ClipBurstWindow",
    "Cue",
    "FireSequence",
    "Frame",
    "GunState",
    "History",
    "INTERRUPT_MODES",
    "DEFAULT_INTERRUPT_MODE",
    "resolve_interrupt_mode",
    "Mapping",
    "NamedTuple",
    "OrderedDict",
    "PhraseBook",
    "Sequence",
    "ShotBurst",
    "VehicleClipParams",
    "VehicleClipTable",
    "_allowed_payload",
    "_alpha_ratio_threshold",
    "_angle_gap",
    "_arena_overtime",
    "_arena_t_left",
    "_arena_time_left",
    "_as_count",
    "_as_number",
    "_as_ratio",
    "_as_seconds",
    "_as_tristate_bool",
    "_brief_ids",
    "_cn_number",
    "_countdown_band_for",
    "_directions_spread",
    "_display_vehicle",
    "_drum_boost",
    "_drum_field",
    "_drum_revert",
    "_drum_shape",
    "_finite_float",
    "_fmt",
    "_format_yaws",
    "_hit_band_text",
    "_hit_direction_band",
    "_hit_direction_band_for",
    "_hit_relative_deg",
    "_hit_yaw_deg",
    "_hit_yaws",
    "_is_battle_period",
    "_is_duplicate_hit",
    "_is_frontline",
    "_low_hp_line",
    "_mask_enemy_count_phrases",
    "_max_event_seq",
    "_mech_opening_tier",
    "_numbers_flip",
    "_numbers_side",
    "_numbers_snapshot",
    "_outcome_from_payload",
    "_outcome_from_state",
    "_own_state_gate",
    "_own_vehicle",
    "_pick_id",
    "_recap_tier",
    "_reload_detail_tier_for",
    "_reload_full_edge",
    "_reload_interrupt_tier_for",
    "_reload_shell_type",
    "_render_assisted",
    "_render_damage",
    "_render_mode_switched",
    "_render_team_loss",
    "_render_team_numbers",
    "_render_you_hit",
    "_render_you_shot",
    "_resolve_outcome",
    "_same_local_day",
    "_spoken_health",
    "_team_behind",
    "_team_behind_severity",
    "_team_behind_tier",
    "_trace_text",
    "_walking_device_parts",
    "_you_fired_fields",
    "_you_shot_alpha",
    "_you_shot_alpha_reason",
    "_you_shot_arc",
    "_you_shot_fields",
    "_you_shot_result_fields",
    "clip_cap_eff",
    "datetime",
    "default_vehicle_clip_table",
    "deque",
    "enemy_count_phrase_allowed",
    "fire_margin_for",
    "gun_state_from",
    "last_results",
    "logging",
    "math",
    "preach_is_forbidden",
    "preach_jargon_hits",
    "preach_word_hits",
    "re",
    "vehicle_average_damage",
    "wrap_pi",
]


LOGGER = logging.getLogger("neko_wot.arbiter")

# v2.61：**游戏日界 = 本地 08:00**（写死常量，不做旋钮）。
# 为什么不是 00:00（作者 2026-11-22 17:5x 当场拍板）：头天 18:39 → 次日 02:06 是
# **同一次连续会话**，零点切日会把这一场劈成两天 —— 于是真机 17:32 说出"今天第 22 局"，
# 按 08:00 口径其实只打了 13 局。跨零点算同一场 = 先把时刻减掉 8 小时再取日期，
# 见 :func:`_session_day`。
DAY_ROLLOVER_HOUR = 8


def preach_word_hits(text: str) -> frozenset[str]:
    """这句话命中的**合规**分组（``SELF`` / ``ENEMY`` 的子集，也可能是空集）。

    v1.30 / US-005 的**唯一一次放宽**：先按 :func:`_mask_enemy_count_phrases` 把
    「敌方/敌人/对面 + 数量」整段挖掉再比词表 —— 双方人数在记分板/小地图上是
    直接可见的（作者 2026-11-01 拍板），说"敌方还剩 3 个"不算泄密。
    ⛔ 吐出来的只是那一小段：`敌方` 后面**没有数字**、或者夹带了别的敌方词
    （位置/方位…）照旧判红。

    v2.28：``JARGON`` **不在本函数的返回里**（术语不是合规问题）；术语请用
    :func:`preach_jargon_hits` —— 两个函数各管一件事，别混。
    """
    lowered = _mask_enemy_count_phrases(str(text or "")).lower()
    return frozenset(
        group
        for group in JUDGED_GROUPS
        if any(word.lower() in lowered for word in FORBIDDEN_WORD_GROUPS[group])
    )


def preach_jargon_hits(text: str) -> frozenset[str]:
    """这句话命中了哪些**机械黑话**（``JARGON`` 组里的词本身，可能为空集）。

    ⚠️ 这**不是**合规判定：返回非空**不代表**这句话该被拦，运行时也一个字节都不读它。
    它只服务**文案风格**：人格化话术（:data:`MECH_OPENING_TIERS` 那 25 类开场白）
    必须说人话 → 这里必须为空；战斗实时机制回执（``reload_detail`` / ``countdown`` /
    受击）允许术语 → 用例不扫。
    """
    lowered = str(text or "").lower()
    return frozenset(word for word in FORBIDDEN_WORD_GROUPS["JARGON"] if word.lower() in lowered)


def preach_is_forbidden(text: str) -> bool:
    """口播合规判定（唯一入口）。命中 ENEMY 组 → 红；SELF 组单独命中 → 不算问题。

    两组同时命中时**按 ENEMY 组从严判红**：一句话里既有"我被击毁了"这种允许的
    己方说法、又夹带了敌方情报，整句作废。

    v2.28：``JARGON``（装填 / reload）**不参与**这个判定 —— 自己车的装填状态不是
    敌方情报，不该按泄密嫌疑处理。
    """
    return "ENEMY" in preach_word_hits(text)


def _mask_enemy_count_phrases(text: str) -> str:
    """把「敌方/敌人/对面 + 数量」整段替换成 :data:`COUNT_MASK`。

    只挖**连词带数字的整段** —— 单独一个「敌方」不会被挖掉，所以
    「敌方在左边」照样命中 ENEMY 组。这是"放开人数"和"放开敌方情报"的分界线。
    """
    return _ENEMY_COUNT_PHRASE.sub(COUNT_MASK, text)


def enemy_count_phrase_allowed(text: str) -> bool:
    """这句话里**存在**可豁免的人数句式吗（用例/排障用，不参与判定）。"""
    return bool(_ENEMY_COUNT_PHRASE.search(str(text or "")))


class Cue(NamedTuple):
    """最近一次真的说出口的那句的只读快照（``Arbiter.last_cue``）。

    ``observe()`` 的返回类型**不许动**（既有用例几十条直接 ``== "某句话"`` 断言），
    所以"这句属于哪个事件、哪一档、通道层该给多少 priority"只能挂在实例属性上往外传。
    ``priority`` 取的是**档位数值**（``LEVEL_PRIORITY[level]``，90/50/10），不是档内
    排序数字 —— 通道层只认跨档可比的三个数。
    """

    event_id: str      # 事件 id（含派生层合成的 id）
    level: str         # critical / warning / info（未登记 id 落到 DEFAULT_LEVEL）
    text: str          # 说出口的原文（占位符还没展开）
    priority: int      # LEVEL_PRIORITY[level]
















# 「开火打断装填」总闸（**内部开关，不接配置键**）。
#
# v2.25 时这里是 ``False`` + TODO：当时 mod 侧没有可信字段能说明"这一炮有没有打断补弹"，
# ``clip_eta`` 只能看出"还要多久"，看不出"为什么变久了"。
# v2.28 起 mod v1.49 给了 ``drum`` / ``boost_ready``（见上面 :data:`DRUM_SHAPES` 那段），
# 判据变成"边沿 + drum 事实分型"，于是这条闸**打开**；留着它是为了让排障时能一键
# 回到 v2.27 的观感（三个 interrupt 档位一个候选都不生成），不去动话术表。
# 2026-11-08 作者实机反馈：装填中断三档实战是噪音，暂时默认关闭（翻回 True 即恢复）。
RELOAD_DETAIL_FIRE_INTERRUPT_ENABLED = False

# ---- v2.58：打断策略三档（面板可调；``interrupt_enabled`` 退化成它的派生值）----
# ``off``      —— 完全等于 v2.12 的 ``interrupt_enabled=False``：连 critical 也排队
#                 （``interrupt_off`` + force 入队）、通道 priority 降 50；
# ``critical`` —— 完全等于 v2.12 的 ``interrupt_enabled=True``：critical 无视 ``min_gap_s``
#                 当场说（同类冷却照旧）；
# ``all``      —— critical 同上一档，**且 warning 档也能无视 ``min_gap_s`` 直接插话**
#                 （队列非空时仍排队；同类冷却不解除）。默认**不开**：它是"我要它现在就说"
#                 的显式选择，会让两句话挤在一起。
INTERRUPT_MODES = ("off", "critical", "all")
DEFAULT_INTERRUPT_MODE = "critical"


def resolve_interrupt_mode(interrupt_mode: object = None, interrupt_enabled: object = None) -> str:
    """``interrupt_mode`` 三档的**唯一解析口**（老键兼容也在这里）。

    优先级（v2.58 规格定死）：``interrupt_mode`` 显式且合法 > ``interrupt_enabled``
    （``True``→``critical``、``False``→``off``）> 默认 ``critical``。
    认不出来的值一律落到下一级，最后兜底默认档 —— 和配置层"读不懂时按默认走"同一条规矩。
    """
    if isinstance(interrupt_mode, str) and interrupt_mode in INTERRUPT_MODES:
        return interrupt_mode
    if isinstance(interrupt_enabled, bool):
        return DEFAULT_INTERRUPT_MODE if interrupt_enabled else "off"
    return DEFAULT_INTERRUPT_MODE


class Arbiter:
    """有状态的仲裁器：去重、冷却、选优先级都在这里。"""

    def __init__(
        self,
        *,
        min_gap_s: float = 2.0,
        max_seen: int = MAX_SEEN,
        type_cooldown_s: dict[str, float] | None = None,
        pending_ttl_s: float | None = None,
        pending_max: int = PENDING_MAX,
        phrases: PhraseBook | None = None,
        interrupt_enabled: bool = True,
        interrupt_mode: str | None = None,
        on_decision: Callable[[dict[str, Any]], None] | None = None,
        idle_fill_s: float = 0.0,
        team_events_enabled: bool = False,
        debug_log: bool = DEFAULT_DEBUG_LOG,
        logger: Any | None = None,
        history: History | None = None,
        recap_enabled: bool = True,
        idle_deep_s: float = 0.0,
        idle_deep_hold_s: float = 0.0,
        speech_budget_per_battle: int = 0,
        speech_burst_max: int = 0,
        hit_reaction_enabled: bool = False,
        hit_reaction_level: str = "quiet",
        team_behind_tiers_enabled: bool = False,
        battle_start_persona_enabled: bool = False,
        battle_start_average_enabled: bool = True,
        track_break_enabled: bool = False,
        mech_opening_enabled: bool = False,
        mech_switch_enabled: bool = False,
        hit_direction_enabled: bool = True,
        hit_direction_lr_enabled: bool = False,
        countdown_enabled: bool = True,
        m4_reload_detail: bool = True,
        death_quiet_s: float = 0.0,
        clip_burst_margin_s: float = CLIP_BURST_MARGIN_S,
        clip_burst_max_s: float = CLIP_BURST_MAX_S,
        clip_cap_k: float = CLIP_CAP_K,
        clip_cap_hard: float = CLIP_CAP_HARD_S,
        clip_cap_base: float = CLIP_CAP_BASE_S,
        assist_quiet_s: float = ASSIST_QUIET_S,
        shot_hit_in_report: bool = SHOT_HIT_IN_REPORT,
        replay_silent: bool = True,
        vehicle_clip_table: VehicleClipTable | None = None,
        vehicle_clip_params: Mapping[str, Any] | None = None,
    ) -> None:
        self.min_gap_s = max(0.0, float(min_gap_s))
        # ---- v2.18 / P1 陪伴四件套 ----
        # ``history`` 注入才启用账本（None = US-1/US-2 的均伤档/US-3 全关，一个字节不碰盘）。
        # 构造默认全部取"关/不限"：这一层不替配置层做决定（同 ``idle_fill_s`` 的理由），
        # 生产默认值由 ``settings.DEFAULTS`` + ``startup()`` 接线。
        self.history = history
        self.recap_enabled = bool(recap_enabled)
        self.idle_deep_s = max(0.0, float(idle_deep_s))
        # v2.50：开局冷静期（本局开始后多少秒内禁止 ``idle_company``）。构造层默认
        # **关**（0.0）：生产默认 180 秒由配置层 ``settings.DEFAULTS["idle_deep_hold_s"]``
        # + ``__init__.py::startup()`` 提供（和 ``idle_fill_s`` 同一条规矩）—— 这一层
        # 不替配置层做决定，既有用例构造 ``Arbiter(...)`` 的观感才不会被动到。
        self.idle_deep_hold_s = max(0.0, float(idle_deep_hold_s))
        self.speech_budget_per_battle = max(0, int(speech_budget_per_battle))
        self.speech_burst_max = max(0, int(speech_burst_max))
        # ---- v2.19 / P2：C5 / C6 / C7 ----
        # 构造层默认**关**（和 ``idle_fill_s`` / ``recap_enabled`` 同一条规矩）：
        # 既有用例构造 ``Arbiter(min_gap_s=...)`` 时期望 v2.18 的观感；生产默认值由
        # ``settings.DEFAULTS`` + ``startup()`` 接线（三条默认都是“开”）。
        self.hit_reaction_enabled = bool(hit_reaction_enabled)
        self.hit_reaction_level = (
            hit_reaction_level if hit_reaction_level in ("quiet", "full") else "quiet"
        )
        self.team_behind_tiers_enabled = bool(team_behind_tiers_enabled)
        self.battle_start_persona_enabled = bool(battle_start_persona_enabled)
        # v2.75：``battle_start`` 的「本车均伤 / 本车打过几局」两档单独一把闸。
        # 构造层默认 **开**（不是"不传就关"）：既有用例构造
        # ``Arbiter(history=..., battle_start_persona_enabled=True)`` 时期望的正是 v2.19
        # 那句"这台车均伤"；**产品默认关**由 ``settings.DEFAULTS`` + ``startup()``
        # 显式传进来（账本 ``dmg`` 样本太少、口径也不同，见 settings.py 的 v2.75 段）。
        self.battle_start_average_enabled = bool(battle_start_average_enabled)
        # ---- v2.20 / P3：断带双层 + 机制分档（构造层同样默认关，生产默认开）----
        self.track_break_enabled = bool(track_break_enabled)
        self.mech_opening_enabled = bool(mech_opening_enabled)
        self.mech_switch_enabled = bool(mech_switch_enabled)
        # ---- v2.22 / M1：受击方位 ----
        # 这一个开关**构造层默认开**（和上面几个"默认关、生产开"的 v2.19/v2.20 开关
        # 不同）：默认关的话"挨了一下"就是唯一输出，等于把修复过的方位话术整体藏起来；
        # 而产品默认（``settings.DEFAULTS``）本来就是开。左右八格仍默认关 ——
        # **产品开关**（符号已于 2026-11-08 标定为 rel>0=右；见模块顶部 M1 注释）。
        self.hit_direction_enabled = bool(hit_direction_enabled)
        self.hit_direction_lr_enabled = bool(hit_direction_lr_enabled)
        # ---- v2.23 / M3：倒计时（两个时间源的总开关）----
        # ``countdown_enabled`` 一关，``time_low`` 也一起闭嘴（规格 E："关掉 = 两个源
        # 都不说倒计时"）。构造层默认**开**：``time_low`` 是 v2.4 起的既有行为，
        # 默认关等于把老功能一起藏起来，也会让几十条既有用例集体变哑。
        self.countdown_enabled = bool(countdown_enabled)
        # ---- v2.25 / M4：装填细分（弹鼓 / 自动装填机）----
        # 构造层默认**开**（和 ``countdown_enabled`` 同一条理由）：它只读一个**老 mod
        # 根本没有的字段**，老帧上天然静默，不会改变任何既有用例的输出；产品默认值
        # 同样由 ``settings.DEFAULTS`` + ``startup()`` 提供（``m4_reload_detail=True``）。
        self.m4_reload_detail = bool(m4_reload_detail)
        # ---- v2.28：死后静默窗口 ----
        # 构造层默认 **0**（= 不传就不管）：既有几十条用例构造 ``Arbiter(...)`` 后立刻
        # 断言"阵亡之后下一句还能说"，默认 6 秒会把它们集体打红 —— 那不是用例写错，
        # 是这一层不该替配置层做决定（和 ``idle_fill_s`` 同一条规矩）。
        # 生产默认值由 ``settings.DEFAULTS["death_quiet_s"]`` + ``startup()`` 提供。
        self.death_quiet_s = max(0.0, float(death_quiet_s))
        # 窗口的右端点（绝对时刻）；``None`` = 不在静默期。跨局也按**时间**走，
        # 换局时一并清掉（``_clear_derived``）：新一局的开场白不该被上一局的阵亡挡住。
        self._death_quiet_until: float | None = None
        # v2.69：本局 ``you_died`` 事件的时间戳（事件时间，不是帧时刻）。同 tick 死亡
        # 豁免只认它：``event_ts <= _death_event_ts`` 才允许说。换局清零，没读到就是 None。
        self._death_event_ts: float | None = None
        # ---- v2.34/v2.35：全部非弹鼓车的「整梭累计」窗口 ----
        # 三个参数都是实测初值（见模块顶部常量注释）；构造默认取产品初值，
        # 生产路径仍由 ``settings.DEFAULTS`` + ``startup()`` 显式传进来。
        self.clip_burst_margin_s = max(0.0, float(clip_burst_margin_s))
        # v2.44：``clip_burst_max_s`` 仍是**老 mod 累计窗口**（``ClipBurstWindow``）的绝对
        # 软上限；现在的开火序列（``FireSequence``）改用下面三个量按本车算上限
        # （:func:`clip_cap_eff`）。老路径故意不跟着放宽 —— 它只在"数据端没发
        # ``you_fired``"时走，口径与余量都维持 v2.38 的定稿值。
        self.clip_burst_max_s = max(0.0, float(clip_burst_max_s))
        # v2.44：本梭上限 ``min(hard, max(base, short × capacity × k))`` 的三个配置量。
        self.clip_cap_k = max(0.0, float(clip_cap_k))
        self.clip_cap_hard = max(0.0, float(clip_cap_hard))
        self.clip_cap_base = max(0.0, float(clip_cap_base))
        self.assist_quiet_s = max(0.0, float(assist_quiet_s))
        # v2.37：「中」要不要进整梭播报（配置键 ``shot_hit_in_report``）。
        # True = 三层口径（``clip_hit_pen``）；False = 退回「X发X穿」（``clip_pen_missed``）+ 一行
        # ``hit_in_report_off`` 日志。只影响"未穿+穿同时存在"那一档，见 ``_render_fire_burst``。
        # ⚠️ v2.45：这一档的「中」= 命中总数（含穿透），"未穿"= ``hit − pen``（派生）。
        self.shot_hit_in_report = bool(shot_hit_in_report)
        # ---- v2.76：回放（录像）期间完全静音 ----
        # 构造层默认 **True**（产品默认就是"回放别吵"）：只有 ``Frame.replay is True``
        # 的帧才可能触发，既有用例构造的帧没有这个字段（``None``）→ 一个字节都不受影响。
        # 关掉（``False``）= 完全回到 v2.75 的行为（回放里的 ``battle_end`` 结果仍可播）。
        self.replay_silent = bool(replay_silent)
        # 进/出回放的**边沿**标记：只用来保证"每次进回放只打一行日志"，不参与判定。
        self._replay_silent_active = False
        if vehicle_clip_table is not None:
            self._vehicle_clip_table: VehicleClipTable | None = vehicle_clip_table
        elif vehicle_clip_params is not None:
            self._vehicle_clip_table = VehicleClipTable(vehicle_clip_params)
        else:
            # 延迟到第一次真正需要时再读盘（见 ``_resolve_clip_context``）。
            self._vehicle_clip_table = None
        self._clip_window: ClipBurstWindow | None = None
        # 本帧解析出来的分流上下文（窗口 / 逐发 / 弹鼓）；由 ``observe`` 每帧刷新。
        self._clip_ctx: dict[str, Any] | None = None
        # "车辆参数缺失" WARN 的会话级去重表（同 ``_reload_gun_absent_logged`` 的规矩）。
        self._clip_missing_logged: set[str] = set()
        # 本帧 ``_pick`` 选中的 warning 是不是"已关闭窗口的攒射"（允许 force 进队列）。
        self._pick_clip_burst = False
        # M4 的局内账本：上一帧的炮/弹鼓快照（边沿基线）+ 每档上次**说出口**的时刻 +
        # 本局已说句数。三者都在 ``_clear_derived`` 换局归零；``_gun_absent_logged``
        # 是**会话级**的一次性日志闸（不是局内状态），换局不清。
        self._reload_prev_clip_now: int | None = None
        self._reload_prev_clip_size: int | None = None
        self._reload_prev_shell: str | None = None
        # v2.28：上一帧的 ``reloading``（开火打断的边沿判据要用"上一帧还在装"）。
        self._reload_prev_reloading: bool | None = None
        # v2.30：八档**共用**一条冷却 —— 只记"最后说出口的那一句"的时刻与档位；
        # 冷却内 rank 更高的档位可以插队（见 ``_reload_detail_block_reason``）。
        self._reload_last_at: float | None = None
        self._reload_last_tier: str | None = None
        # v2.46：``shell_swap`` 专属冷却的"最后说出口时刻"（20 秒窗，见
        # :data:`SHELL_SWAP_COOLDOWN_S`）。与共用冷却的 ``_reload_last_at`` 分开记：
        # 共用冷却会被别的档位刷新，不能拿来判"换弹种说了几次"。
        self._reload_swap_last_at: float | None = None
        # v2.50：``shell_swap_quick``（快装换弹种）**独立**的 20 秒窗，见
        # :data:`SHELL_SWAP_QUICK_COOLDOWN_S`。与慢装那条完全分开记 —— 慢装的专属窗
        # 只由慢装真说出口刷新（v2.46 语义一个字节不差）。
        self._reload_swap_quick_last_at: float | None = None
        # 只留统计/诊断：v2.30 起**不再**参与任何拦截（单局句数上限已取消）。
        self._reload_lines_used = 0
        self._reload_gun_absent_logged = False
        # v2.29 诊断限流表：``reason -> 上次打 trace 的时刻``（局内状态，换局清零）。
        # 见 :meth:`_reload_trace`：同一个 reason 5 秒内最多一行。
        self._reload_trace_at: dict[str, float] = {}
        # v2.29 诊断签名表：``reason -> 上次打过的"现场签名"``。**稳态原因**（老 mod 没有
        # me.gun / 单发车 not_drum / 车库里 state_gate / m4 关掉）会一直成立，只靠 5 秒
        # 限流会变成"每 5 秒一行"的心跳，把 v2.15 的"安静帧一个字都不打"整条废掉 ——
        # 所以稳态原因只在**签名变化**时打一次（换局清零，新一局还会再打一行）。
        self._reload_trace_sig: dict[str, tuple[Any, ...]] = {}
        # v2.27 判据快照：``(clip_now, clip_size, next_round_eta, eta_src)``，每帧由
        # ``_reload_detail_step`` 重算（静默帧置 None），只给 ``speak`` / ``drop`` 的
        # 行尾排版用 —— 和 ``_suppress_diag`` 同一条规矩。
        self._reload_diag: tuple[int, int, float | None, str] | None = None
        # T2「鼓空了」是**状态锁存**而不是一帧边沿：鼓空着等自动装填机开始补，
        # 写端的 ``reloading`` 可能晚一帧才变 true（实测时序没法假设同帧）。
        # 锁存只在真正判过 T2 后合上；**v2.63 起只在鼓补满（``clip_now == clip_size``）
        # 那一帧才打开** —— 「一鼓一次」，补一发打一发的反复打空不再重复报。
        self._reload_empty_latched = False
        self._reload_shell_pending = None      # v2.65：换弹种边沿补偿窗
        # 方位档的"同档 8 秒内只一次"状态（说出口时才推进，见 ``_commit``）。
        self._last_hit_dir_band: str | None = None
        self._last_hit_dir_at: float | None = None
        # C5 局内状态：受击时间环 / 说出口几句 / 上次开口时刻 / 合并锁。
        self._hit_burst_times: deque[float] = deque(maxlen=HIT_REACTION_BURST_SAMPLES)
        self._hit_lines_used = 0
        self._last_hit_line_at: float | None = None
        self._hit_merged_at: float | None = None
        # C6 局内状态：当前档位 + 已经说过的档位（每档一局一次）。
        self._behind_tier: str | None = None
        self._behind_tiers_used: set[str] = set()
        # C7：``battle_start`` 那一帧按账本算好的开场上下文（空 dict = 没历史）。
        self._start_ctx: dict[str, Any] = {}
        # v2.61：本局见过的车名（**显示名**，与账本里存的口径同一个）。
        # 为什么需要它：结算那一帧客户端里已经没有自己的车实体（``_collect_me()`` 的
        # ``_my_vehicle()`` 返回 None）→ ``me=None`` → ``_own_vehicle(frame)`` 为 None，
        # 于是 ``neko_battles.jsonl`` 从建账本起**69 行 vehicle 全是 null**，
        # ``vehicle_average`` / ``vehicle_battles`` 两档话术因此从来没触发过。
        # 每帧（结算帧除外）记一次，写账本/开场时当帧读不到就退回它；
        # ⛔ 两边都空仍然是 None —— 不许拿占位串或上一台车顶替（换局清空，见 ``_reset``）。
        self._own_vehicle_seen: str | None = None
        # v2.20：断带话术的 15 秒窗口（最多 2 句）+ 机制话术单局计数（开场/切换共用）。
        self._track_line_times: deque[float] = deque(maxlen=TRACK_BREAK_MAX_PER_WINDOW)
        self._mech_lines_used = 0
        # ---- v2.60：助推回执（``mech_boost``）的局内状态 ----
        # 三个量都**只在说出口时**推进（``_commit``，被同档顶掉/被间隔拦下的不算）：
        #   * ``_mech_boost_state``：最后说出口的 state（on/off）→ 两次同向 = 重复；
        #   * ``_mech_boost_at``：最后说出口的时刻 → 1.5 s 抖动窗；
        #   * ``_mech_boost_texts``：本局说过的句子 → 同一局同样文本不重复说。
        self._mech_boost_state: str | None = None
        self._mech_boost_at: float | None = None
        self._mech_boost_texts: set[str] = set()
        # ``_render`` 判"这一条为什么没说"给 ``_no_text_reason`` 用（每次渲染先清）。
        self._mech_boost_reason: str | None = None
        # ---- v2.70：引信换弹（``you_fuze``）的局内状态 ----
        # ``_fuze_count``：本局**真说出口**的句数（两种 kind 共用；到 ``FUZE_MAX_PER_BATTLE``
        #   就静默丢弃，换局归零）。只在 ``_commit`` 推进 —— 被间隔/预算挡下的不烧额度。
        # ``_fuze_cap_logged``：封顶日志只打一次的锁（换局归零）。
        # ``_fuze_reason``：这一条为什么没说，喂 ``_no_text_reason``（每次渲染先清）。
        self._fuze_count = 0
        self._fuze_cap_logged = False
        self._fuze_reason: str | None = None
        # ---- v2.71：校炮系统（``you_shell_params``）的局内状态 ----
        # ``_shell_params_count``：本局**真说出口**的句数（四个 subtype 共用；到
        #   ``SHELL_PARAMS_MAX_PER_BATTLE`` 就静默丢弃，换局归零）。只在 ``_commit`` 推进
        #   —— 被间隔/预算挡下的不烧额度（同 v2.55 / v2.70 口径）。
        # ``_shell_params_cap_logged``：封顶日志只打一次的锁（换局归零）。
        # ``_shell_params_reason``：这一条为什么没说，喂 ``_no_text_reason``（每次渲染先清）。
        self._shell_params_count = 0
        self._shell_params_cap_logged = False
        self._shell_params_reason: str | None = None
        # ---- v2.72：红外搜索就绪（``you_sight_ready``）的局内状态 ----
        # ``_sight_ready_count``：本局**真说出口**的句数（到 ``SIGHT_READY_MAX_PER_BATTLE``
        #   就静默丢弃，换局归零）。只在 ``_commit`` 推进 —— 被同类冷却 / 间隔 / 预算挡下的
        #   候选不烧额度（同 v2.55 / v2.70 / v2.71 口径）。
        # ``_sight_ready_cap_logged``：封顶日志只打一次的锁（换局归零）。
        # ``_sight_ready_reason``：这一条为什么没说，喂 ``_no_text_reason``（每次渲染先清）。
        self._sight_ready_count = 0
        self._sight_ready_cap_logged = False
        self._sight_ready_reason: str | None = None
        # ---- v2.62：过热 A/C 两档（``me.heat`` 的边沿）的局内状态 ----
        # ``_heat_prev_value`` / ``_heat_prev_overheated`` 是**上一帧**的基线（换局清空，
        # 第一帧只建基线不出声）；``_heat_last_at`` 是 A/C **共用**的 10 秒间隔；
        # v2.67：每局不限句数，两个 counter 只作诊断；pending 给"被间隔挡掉的 C 补说一次"。
        self._heat_prev_value: float | None = None
        self._heat_prev_overheated: bool | None = None
        self._heat_overheated_seen = False
        # v2.66：本轮峰值（与 me.heat.value 同单位）+ trace 账本（5 秒限流 / 0.1 台阶）
        self._heat_peak_value = 0.0
        self._heat_trace_at = None
        self._heat_trace_step = 0
        self._heat_a_count = 0
        self._heat_c_count = 0
        self._heat_last_at: float | None = None
        self._heat_c_pending = False
        self._heat_drop_at: dict[str, float] = {}
        # 渲染时记下"这句属于哪个档"，``_commit`` 用它在**说出口**时记额度。
        self._rendered_tier: dict[str, str] = {}
        # 本帧时刻（``_pick`` 写、``_render`` 读）。**故意不给 ``_render`` 加参数**：
        # 既有用例 monkeypatch 了 ``_render(event, frame)`` 的形状，改签名会误伤闸门测试。
        self._now = 0.0
        # 局内计数（换局归零，见 ``_clear_derived``）；``_streak_last_at`` 跨局保留。
        self._budget_used = 0
        self._budget_dropped = 0
        self._speak_times: deque[float] = deque()
        self._deep_used = False
        self._deep_try_at = 0.0
        # v2.50：本局第一帧 ``battle`` 的时刻（``_derive`` 懒赋值，换局归零）。
        # 只给 ``idle_company`` 的开局冷静期用；别的 info 档播报一概不看它。
        self._battle_t0: float | None = None
        self._recap_ctx: dict[str, Any] = {}
        self._care_used = False
        self._streak_last_at: dict[str, float] = {}
        self._history_rows: list[Battle] = []
        self._history_written_key: tuple[str, int | None] | None = None
        # ---- 决策日志（v2.15 / P0）----
        # ``logger`` 默认是模块自己的 logger（用例/独立调用够用）；生产路径由
        # ``__init__.py::startup()`` 传入**插件自己的** logger —— 只有它落进
        # ``N.E.K.O_Plugin_neko_wot_*.log``（模块 logger 是另一棵树，不一定有 handler）。
        self.debug_log = bool(debug_log)
        self.logger: Any = LOGGER if logger is None else logger
        # 打断开关（v2.12 / US-003）：critical 档是否**无视 min_gap_s 立刻说**。
        # 开（默认）= "我被击毁了"这种局面已经变了的话，不等间隔、当场说；
        # 关 = 连 critical 也排队（不抢话），玩家只想听"慢慢说"的时候用。
        # 注意它**不解除同类冷却**：on_fire 的 15 秒照旧生效，否则着火会变成复读机。
        # v2.58：改由 ``interrupt_mode`` 三档决定；``interrupt_enabled`` 退化成派生属性
        # （``!= "off"``），老调用点/老用例一个都不用改（见下面的 property）。
        self.interrupt_mode = resolve_interrupt_mode(interrupt_mode, interrupt_enabled)
        # v2.58：决策回调（面板的「最近 12 条」用它）。默认 ``None`` = 一个字节都不多跑；
        # 回调本身抛异常也不许影响播报（见 ``_emit_decision``）。
        self._on_decision: Callable[[dict[str, Any]], None] | None = on_decision
        # info 档的空闲填空闸（秒）：距上一句话不足这么久，info 一律不补位（直接丢）。
        #
        # ⚠️ 默认值是 ``0.0``（= 不传就是"不管闲"），**不是生产默认的 10 秒**：
        #    · 产品默认值（10 秒）属于**配置层**：``settings.DEFAULTS["idle_fill_s"]``，
        #      由 ``__init__.py::startup()`` 读出来传进来（v2.12 / US-001 已做）；
        #    · 仲裁器这一层几十条既有用例构造 ``Arbiter(min_gap_s=...)`` 后立刻断言
        #      ``reload_done`` / ``battle_start`` 这类 info 档的话说出来 —— 默认 10 秒
        #      会把它们集体打红，那不是"用例写错了"，是这一层不该替配置层做决定。
        self.idle_fill_s = max(0.0, float(idle_fill_s))
        # 队伍事件开关（v1.30 / US-004）：False = 队友击杀/队友阵亡**一律不出声**
        # （连候选都不进）。True = 按 info 档说 —— 不抢 critical/warning 的话。
        # 语义差别只在"说不说 + 哪一档"，判据（``team`` 计数边沿）一个字没动。
        self.team_events_enabled = bool(team_events_enabled)
        # 排队时效：默认间隔 2 秒 → 4 秒；间隔调大时跟着放宽半个间隔。
        self.pending_ttl_s = max(
            PENDING_TTL_S,
            self.min_gap_s + PENDING_TTL_S / 2,
        ) if pending_ttl_s is None else max(0.0, float(pending_ttl_s))
        self._pending_max = max(1, int(pending_max))
        self._max_seen = max(1, int(max_seen))
        # 话术表（v2.8）：默认是模块级单例（``phrases.PHRASE_BOOK``，支持热更新）；
        # 用例可以注入临时表来验证"换表/分档/热更新"。仲裁器自己**不读盘**。
        self._phrases = PHRASE_BOOK if phrases is None else phrases
        # 局内"每个 id 说出口几次"：多句变体按它轮换（见 ``_say``），换局归零。
        self._said_counts: dict[str, int] = {}
        base_cooldown = dict(TYPE_COOLDOWN_S if type_cooldown_s is None else type_cooldown_s)
        for derived_id, seconds in DERIVED_COOLDOWN_S.items():
            base_cooldown.setdefault(derived_id, seconds)
        self._cooldown = base_cooldown
        self._arena: str | None = None
        # 本帧的计数语义（顶层 ``mode_kind``，DATA_PROTOCOL #4.2）：同类冷却要看局模式
        # （frontline 的 30v30 复活局把队伍事件放宽到 25 秒）。每帧由 ``observe`` /
        # ``prime`` 更新 —— ``_type_ready`` 在 ``_pick`` 和队列补说两处都要用，拿不到 frame。
        # ``None`` = 老 mod 没有这个键 / 还没读到第一帧 → 一律按非 frontline 处理。
        self._mode_kind: str | None = None
        # 去重身份 = ``event.seq``（v2.2）。**不再带 arena_id**：
        # ① 实测 seq 在一次 mod 加载期间一路递增、跨局不清零（22:21 局 11 起、22:51 局续到 34）；
        # ② 带 arena 的键在**换局那一刻**会把上一局的残留事件当成"新事件"重放 ——
        #    2026-10-28 22:51:56 新一局刚开打，插件对着残留的 `you_died` 喊了
        #    "被击毁了…缓一下"，而真正的 `battle_start`（"开打了！"）一句都没播
        #    （同帧取优先级最高的一条，you_died 50 把 battle_start 10 挤掉了）。
        self._seen: OrderedDict[int, set[str]] = OrderedDict()
        # 见过的最大 event.seq：用来区分"换局"（seq 继续涨）和"数据端重启"（seq 回退）。
        self._max_seq_seen: int | None = None
        # v2.60：上一帧在不在战斗里（``frame.mode == "battle"``）。只用来判
        # "这一帧是不是新一局的第一帧"（False→True）—— seq 回退时它决定
        # "照常出开场句"还是"继续静默 prime"，见 ``observe`` ⓪。
        self._prev_battle: bool | None = None
        self._last_spoken_at: float | None = None
        self._last_type_at: dict[str, float] = {}
        # 最近一次**真的说出口**的那句的只读快照（v2.12 / US-003）。通道层要
        # event_id / level / priority，而 ``observe()`` 的返回类型不许动（既有用例
        # 几十条直接比字符串），所以挂在这里。只有 ``_announce`` 会更新它 ——
        # 直发、插队、队列补说三条出口都走那一个落点。
        # 初始 ``None``（还没说过话）；**跨局不清**：它描述的是"最近一次说出口的"。
        self.last_cue: Cue | None = None
        self._kills = 0
        # 被全局间隔压住、等下一次机会再说的那几句：
        # ``(event_id, 已渲染文本, 过期时刻, 免窗闸标记)``。
        # v2.4 从"一个格子"换成有界队列：同一秒连出三条时只丢一条太亏，而一帧只能
        # 说一句；排队的句子按优先级补说，过了时效就扔（旧消息没价值）。
        # v2.36：第 4 项是"整梭结果免 30 秒窗闸"的标记 —— 它必须跟着条目一起排队，
        # 否则补说那一刻 ``_announce`` 会拿不到豁免、把整梭再饿死一次。
        self._queue: deque[tuple[str, str, float, bool]] = deque()
        # 上一句说出去的血量话术，用来避免"一千八百"连念三遍
        self._last_damage_text: str | None = None
        # ---- 派生层（v2.3）：边沿比较用的基线 + 固定大小的受击样本环 ----
        self._prev_reload: float | None = None
        self._prev_health: float | None = None
        self._prev_fires: int | None = None
        self._prev_enemy_alive: int | None = None
        self._prev_ally_alive: int | None = None
        self._hp_armed = True
        # (取样的 now, 来弹方向（**度**）| None, 挨这一下**之前**的血量)。
        # v2.24：方向只来自 ``you_hit``（``yaw_deg`` 优先，其次 ``yaw`` 弧度换算）；
        # ``you_damaged`` 的 payload 上**没有**任何方向键 —— 取不到就记 None，绝不猜。
        self._hit_samples: deque[tuple[float, float | None, float | None]] = deque(maxlen=HIT_SAMPLES)
        self._suppressed_count = 0
        # 最近一次 suppressed 判据的快照 (窗内受击帧数, 方向是否分散, 有效方向样本)，
        # 只给 ``speak`` / ``drop`` 行做尾巴（v2.24），**不参与判定**。
        self._suppress_diag: tuple[int, bool, tuple[float, ...]] | None = None
        # ---- 整局层面提醒的额度（v2.4）：按"说出口"计数，换局归零 ----
        self._enemy_low_count = 0
        self._time_low_count = 0
        # 时间告急的"本局已经用掉"锁（v2.10 / B5）：**只会开、不会关**（除换局）。
        # 为什么不能只靠上面那个计数：加时那一帧我们故意不说话，那时 count 还是 0，
        # 可这一局的时钟已经走到头了 —— 必须有一把独立的锁把它合上，否则
        # "说了一次 → 归零 → 加时 → 又回到 60"会复活第二次（2026-11-01 验收）。
        self._time_low_locked = False
        # ---- v2.23 / M3：倒计时的局内账本（**独立于 time_low 的那两把**，规格 D）----
        # ``_countdown_locked``：本局见过一次 ``overtime is True`` 就合上，只有换局能开。
        # ``_countdown_prev``：上一帧**可用**的 t_left（换局/启动为 None → 首帧只建基线）。
        # ``_countdown_band``：上一帧所在的档位（只在"进了一个新档"时打一行 drop，防刷屏）。
        # ``_countdown_tiers_used`` / ``_countdown_count``：每档一局一次 + 总上限 3 句，
        # 两个都绑在**说出口**上（被顶掉的那一档，下一帧还在同一档里就能补）。
        self._countdown_locked = False
        self._countdown_prev: float | None = None
        self._countdown_band: str | None = None
        self._countdown_tiers_used: set[str] = set()
        self._countdown_count = 0
        # 本帧的时间来源（只写进 ``speak`` / ``drop`` 行的 ``src=`` 尾巴，不参与判定）。
        self._time_src: str | None = None
        self._behind_count = 0
        # 阵亡的**身份**（v2.14）：写端 payload 的 ``deaths`` = "这一局第几次阵亡"。
        # ``TYPE_COOLDOWN_S["you_died"]`` 现在是 0.0（不吃时间闸），防复读全靠这个数：
        # 同一次阵亡重复投递（抖动/多路投递）还是同一个 ``deaths`` → 只说一遍；
        # 真·下一次阵亡 ``deaths`` 会涨 → 一秒之后也照样说。换局归零（见 ``_clear_derived``）。
        # ``None`` = 本局还没说过 / 写端没给这个字段（那就按事件本身算一次，宁可多说也不丢）。
        # 只用来做身份：不进话术，所以不必进 ``PAYLOAD_ALLOWED_KEYS``。
        self._last_death_count: int | None = None
        # 落后提醒是**边沿**：None = 还没有基线（换局后第一帧、启动 prime 之前）。
        self._behind_active: bool | None = None
        # 人数差档位（v1.30 / US-005）：上一档 + 上次**报出去**的时刻。
        # ``None`` = 本局还没报过（换局/启动首帧只建基线，不出声）。
        self._numbers_tier: str | None = None
        self._numbers_at: float | None = None
        # 合成事件的自增 seq（只当渲染种子）与"同一帧只出一次"的有界兜底表
        self._derived_seq = 0
        self._derived_seen: OrderedDict[str, None] = OrderedDict()
        # ---- v2.33：我造成的伤害（you_shot）的 burst 缓存 ----
        # ``_shot_bursts``: victim_id → 正在攒的这一梭（最后命中时刻决定"静默满没有"）。
        # ``_shot_done``: 已经攒完、等着出口的梭（**一帧只出一条**，避免同帧两条被
        # ``_pick`` 的"同档只留一条"顶掉一条；下一条下一帧就说）。第三项是窗口
        # 攒射的标记（``clip_burst`` / ``burst`` / ``burst_focus`` / ``victims`` /
        # ``span_s``）；逐发实时那路径是 ``None``。
        # 两者都是**局内**状态：换局 / 重启 / 阵亡一律清空（见 ``_clear_derived``）。
        self._shot_bursts: dict[int, ShotBurst] = {}
        self._shot_done: deque[tuple[int, ShotBurst, dict[str, Any] | None]] = deque()
        # 最近一次出口的梭（victim_id, 发数, 合计, burst, focus, victims, span），
        # 只给 ``speak`` 行做尾巴（不参与判定）。
        self._shot_diag: tuple[int, int, int, bool, bool, int, float] | None = None
        # ---- v2.36：开火序列（you_fired）骨架 ----
        # ``_fire_seen``: 本局是否已经见过**合法** ``you_fired``。False = 老 mod / 字段脏
        #   → 整条链走 v2.35 的 ``you_shot`` 骨架（兼容闸就这一个）。
        # ``_fire_seq``: 正在累计的这一梭（None = 没有进行中的序列）。
        # ``_fire_done``: 已收口、等出口的梭（元素是 ``(payload, 该梭的唯一 victim 或 -1)``）。
        #   一帧只放一条，和 ``_shot_done`` 同一条规矩。
        self._fire_seen = False
        self._fire_seq: FireSequence | None = None
        self._fire_done: deque[tuple[dict[str, Any], int]] = deque()
        # 最近一次开火序列出口的三层计数（只给 ``speak you_shot`` 行做尾巴）。
        self._fire_diag: tuple[int, int, int] | None = None
        # 本局空梭次数（P12 分级：1 调侃 / 2 陪伴 / 3 起闭嘴）。
        self._empty_clip_count = 0
        # v2.55：低效整梭档 / 机关炮全跳档的每局计数（**只在说出口时**推进）
        self._clip_low_eff_count = 0
        self._auto_ricochet_count = 0
        # v2.36：``_pick`` 记下"这一档被选中的那条算不算免费句"（单发 you_shot 不占池子）。
        self._pick_free: dict[str, bool] = {}

    # ------------------------------------------------------------------ 打断策略
    @property
    def interrupt_enabled(self) -> bool:
        """v2.58：``interrupt_mode != "off"`` 的**派生属性**（老名字继续可读）。

        老用例/老调用点读它、也有人在构造参数里传它 —— 传的那条走
        :func:`resolve_interrupt_mode` 的兼容分支；**赋值**则改写 ``interrupt_mode``，
        保证"只有一个真相"（``interrupt_mode``）。
        """
        return self.interrupt_mode != "off"

    @interrupt_enabled.setter
    def interrupt_enabled(self, value: object) -> None:
        self.interrupt_mode = resolve_interrupt_mode(None, bool(value))

    def observe(self, frame: Frame | None, now: float) -> str | None:
        """返回这一帧该说的话；不说是常态，返回 ``None``。

        判定顺序（v2.12 / US-003，规格 G2 五步）。**一帧最多产出一条**，
        任何路径都不会出现"说完一句接着补一句"：

        ① 收本帧候选（mod 事件 + 派生层）→ 过同类冷却 → 过每局额度；
        ② 有 ``critical`` 候选：``interrupt_enabled`` 开 → 无视 ``min_gap_s`` 直接说
           （同类冷却照旧生效）；关 → 进延迟队列等下一次机会，**这一帧不抢话**；
        ③ 否则取 ``warning`` 里 ``PRIORITY`` 最高的一条，受 ``min_gap_s`` 管；
           被拦则按 ``DEFERRABLE`` + ``pending_ttl_s`` 排队；
           **唯一例外（v2.50）**：``reload_detail`` 的 ``shell_swap_quick`` 档
           （爆发装填快装换弹种）在队列为空时**允许在 gap 里出口**，其余事件/档位一个字
           都没松 —— 见下面 ③ 的注释与 ``docs/SPEECH_RELOAD.md``。
        ④ 否则 ``info`` 只在 ``now - last_spoken_at >= idle_fill_s`` 时补位
           （``min_gap_s`` 也要过；被拦就**直接丢**，不排队）；
        ⑤ 上面都没说话时，才轮到补说队列里那句。

        同帧跨档时**永远高档压低档**：critical 压 warning 压 info，哪怕低档的
        ``PRIORITY`` 数字更高（``PRIORITY`` 的作用域只剩档内）。
        """
        if frame is None or frame.status != STATUS_OK:
            return None
        # 每一帧都刷新局模式：同类冷却（``_effective_cooldown``）要在 ``_pick`` 和
        # 队列补说两处按它判，那两处都拿不到 frame。判定本身只走 ``_is_frontline``。
        self._mode_kind = frame.mode_kind

        # ⓪ 数据端重启兜底：最大 seq 变回小值 = 计数器归零/换了 state 文件。
        #    这时去重表里的旧 seq 全部作废（不清就会把新一局的 1..N 当成"见过"）。
        #
        #    v2.60 修的是**另一种情形**（真机 2026-11-22 17:20:33）：客户端重开后
        #    mod 侧 seq 从 1 重来，那一帧只有一条新的 ``battle_start`` —— 旧代码把它
        #    也当"历史残留"整帧静默（``silent_prime reason=seq_regress n=1``），
        #    于是**新一局的开场句一个音都没有**（连"火箭车，助推在。"都没说）。
        #    现在分两种：
        #      * **新一局首帧**（``battle`` False→True，或本帧带 ``battle_start``）
        #        → 换 seq 基线 + 换局状态，**照常往下走**：只让开场句出口，
        #        其余残留事件照样登记成"已见"（老事件一个都不重播）；
        #      * **同一局内 seq 回退/重放** → 保持原样：静默 prime 一帧。
        in_battle = frame.mode == "battle"
        new_battle = self._prev_battle is False and in_battle
        self._prev_battle = in_battle
        if self._restarted(frame.events):
            if new_battle or _has_battle_start(frame.events):
                self._rebaseline_new_battle(frame)
            else:
                self._log("silent_prime reason=seq_regress n=%d", len(frame.events))
                self._restart_quietly(frame.arena_id or "", frame.events)
                return None

        arena = frame.arena_id or ""
        if arena != self._arena:
            self._reset(arena)

        # v2.34：先解析本帧车辆的短装填/容量，``_absorb_shots`` 才知道该走累计窗口
        # 还是 v2.33 的逐发实时。解析失败一律落到 1.0s 默认值（绝不抛异常）。
        self._clip_ctx = self._resolve_clip_context(frame)
        fresh = self._consume(frame.events)
        # v2.69：记录本局阵亡事件的时间戳（同一帧里可能同时有死亡前最后一炮）。
        death_event = next((event for event in fresh if str(event.get("id")) == "you_died"), None)
        if death_event is not None:
            death_ts = _event_timestamp(death_event)
            if death_ts is not None:
                self._death_event_ts = death_ts
        # v2.61：车名缓存（只读 ``me``，不猜）。结算帧**不动它** —— 那一帧客户端里已经
        # 没有自己的车实体；新一局的 ``battle_start`` 帧若当帧读不到车名就清空缓存，
        # 免得上一台车的名字串进这一局的账本。
        new_ids = {str(event.get("id")) for event in fresh}
        own_vehicle = _own_vehicle(frame)
        if "battle_end" not in new_ids:
            if own_vehicle is not None:
                self._own_vehicle_seen = own_vehicle
            elif "battle_start" in new_ids:
                self._own_vehicle_seen = None
        # v2.36：``you_fired`` **不进候选** —— 每开一发收一次，攒成一条「开火序列」。
        # 放在 ``_absorb_shots`` 前面：同一帧里的 fired / 命中都要落到同一个序列上。
        # v2.42：把本帧 ``me`` 传进去，物理闸（打空/没补完）才能拦住"把一梭劈成两段"。
        fresh = self._absorb_fired(fresh, now, me=frame.me if isinstance(frame.me, dict) else None)
        # v2.33：``you_shot`` **不进候选** —— 先按 victim 收进 burst 缓存，静默满
        # ``BURST_GAP_S`` 才由派生层合成一条 `{n, total}`（见 ``_derive`` ⑪）。
        # 放在 ``_absorb_hits`` 前面：受击样本与伤害播报是两条互不相干的链。
        # v2.36：见过 ``you_fired`` 之后，这里改走「结果只做计数」那条分支。
        fresh = self._absorb_shots(fresh, now)
        # 受击样本必须在 _derive 之前采：此刻 ``_prev_health`` 还是"这一下之前"的血量。
        self._absorb_hits(fresh, now)
        # v2.64：翻转豁免是**单帧一次性**旗标 —— 每帧开头清，由本帧 derive 重新置；
        # 漏清就会常驻、对所有帧生效（派单明令禁止）。
        self._numbers_flip_pending = False
        derived = self._derive(frame, now)
        fresh_ids = {str(event.get("id")) for event in fresh}
        fresh_ids.update(str(event.get("id")) for event in derived)
        all_fresh = [*fresh, *derived]

        # ---- v2.76：回放（录像）期间完全静音 ----
        # 放在**所有状态机更新之后**、``_note_history`` / ``_pick`` 之前：
        #   * 去重（``_consume``）、受击样本（``_absorb_hits``）、派生边沿（``_derive``）
        #     照常推进 → 退出回放后不重播、不重复、基线不倒退；
        #   * 战报账本**一个字节都不碰**（回放不是真战：写进去会污染"均伤"等统计）；
        #   * ``_pick`` / ``_announce`` 一步都不走 → 任何档位（含 ``battle_end``）都不出声。
        #   * 进回放的那一帧顺带清空待播队列：那些句子说的是"刚才那场真打"，在录像里
        #     播出去就是错位。
        # ``frame.replay`` 是 ``state_reader`` 严格解析的布尔（缺键/脏值 = ``None``）；
        # 只有 ``replay_silent`` 开**且**帧内明确 ``True`` 才静音，``False`` 时这一段
        # 除了一个布尔判断之外**不产生任何可观测行为**（v2.75 逐字节不变）。
        if self.replay_silent and getattr(frame, "replay", None) is True:
            if not self._replay_silent_active:
                self._replay_silent_active = True
                self._clear_queue(reason="replay_silent")
                # 每次**进**回放只打这一行（``debug_log`` 与其它决策日志同一个口径）。
                self._log("replay_silent: on (帧内 replay=True → 全程静音)")
            return None
        # 已经离开回放（或本来就不在）：清边沿标记，下一次进回放才再打一行。
        self._replay_silent_active = False

        # ⓪' 战绩账本（v2.18 / US-1~US-3）：**只在 battle_start / battle_end 这两帧碰盘**。
        #    放在 _pick 之前：结算分档要用"本局之前"的历史均伤，而渲染发生在 _pick 里。
        self._note_history(all_fresh, frame, now)

        # 安静帧早退（v2.15 / P0）：没有新候选、队列也空 —— 这一帧**一个字都不打**。
        # poll 每秒一帧，不这么拦的话日志会被空转帧淹掉，"一局几十到一两百行"就不可能。
        if not all_fresh and not self._queue:
            return None

        self._log("arbiter: fresh=%s derived=%s", _brief_ids(fresh), _brief_ids(derived))

        # ① 收候选：``_pick`` 已经过完同类冷却 + 禁词闸 + you_damaged 复读抑制，
        #    并按档位分好（每档只留自己 PRIORITY 最高的一条）。
        picks = self._pick(all_fresh, frame, now)
        # 话术预算（v2.18 / C8）：**在挑赢家之前**把超预算的档位摘掉，否则日志会出现
        # "pick critical=you_died" 却一句都没说（`_announce` 还会再拦一次，那是队列那条路）。
        for level in LEVELS:
            if level in picks:
                # v2.36：整梭（窗口攒射 / 开火序列）**免 30 秒窗闸**，单发不占池子。
                # v2.68：击杀也免窗（BURST_WINDOW_EXEMPT），但仍计入单局总量。
                whole_burst = level == LEVEL_WARNING and self._pick_clip_burst
                event_id = picks[level][2]
                exempt = whole_burst or event_id in BURST_WINDOW_EXEMPT
                free = self._pick_free.get(level, False)
                if not self._budget_allows(level, now, exempt_window=exempt, free=free):
                    self._budget_dropped += 1
                    self._log_drop(event_id, self._budget_reason(level, now))
                    picks.pop(level)
        self._log(
            "arbiter: pick critical=%s warning=%s info=%s",
            _pick_id(picks, LEVEL_CRITICAL),
            _pick_id(picks, LEVEL_WARNING),
            _pick_id(picks, LEVEL_INFO),
        )
        # 一帧只出口一条：没抢到这一帧的档位，逐个说明是被谁压下的（真实档位名）。
        winner = next((level for level in LEVELS if level in picks), None)
        for level in LEVELS:
            if level == winner or level not in picks:
                continue
            self._log_drop(picks[level][2], f"level_lost_to_{winner}")

        # 队列维护先做，和这一帧选出谁无关：过期的扔、同类"只留最新"的作废。
        self._purge_expired(now)
        # 同类排队只留最新：这一帧带了更新的血线/战况（哪怕它自己不值得说，
        # 比如血已归零要让位给 you_died），排队里那条一律作废。
        for fresh_id in tuple(LATEST_WINS.intersection(fresh_ids)):
            self._discard(fresh_id)

        # ② critical：打断开关决定"当场说"还是"排队等"。
        critical = picks.get(LEVEL_CRITICAL)
        if critical is not None:
            _, text, event_id = critical
            if not self.interrupt_enabled:
                # 关掉打断：连 critical 也不抢话。它**必须进队列**（不能按
                # DEFERRABLE 过滤）—— 这几条事件只活一帧，丢了就永远没有第二次。
                self._log_drop(event_id, "interrupt_off", tail=" -> enqueued")
                self._enqueue(event_id, text, now, force=True)
                return None
            if event_id in GAP_BYPASS:
                # 生死/结算把叙事翻篇：还在排队的那几句一起作废（没说出来 → 额度还回去）。
                self._clear_queue(reason="gap_bypass")
            return self._announce(event_id, now, text)

        # ②' v2.35：累计窗口**不再挡其它事件**。窗口只延后"造成伤害"这一组；
        # enemy_low / warning / critical 等照常走下面的既有出口，不许被窗口推迟。
        # （窗口内的 you_shot 根本不产候选，所以这里不需要额外闸门。）

        # ③ warning：受全局最小间隔管，被拦就排队。
        warning = picks.get(LEVEL_WARNING)
        if warning is not None:
            _, text, event_id = warning
            # v2.36：整梭（窗口攒射 / 开火序列）**免 30 秒窗闸**；单发 you_shot 不占池子。
            # v2.68：击杀同样免窗（按 event_id 判，不按 level 判），且照样计入总量。
            whole_burst = bool(self._pick_clip_burst)
            exempt = whole_burst or event_id in BURST_WINDOW_EXEMPT
            free = self._pick_free.get(LEVEL_WARNING, False)
            # v2.50：**快装换弹种**是唯一一条允许在装填间隙（``min_gap_s`` 未满）里出口的句子。
            # 现场（2026-11-10 20:40 T57 毒刺真机）：满弹夹换弹种、客户端走爆发装填快装
            # （5.5s 而不是 23.1s），这一句正好卡在上一句的 gap 里，被
            # ``drop reload_detail reason=gap(剩1.5s)`` 丢掉 → "快的没声、慢的有声"。
            # ⛔ 让步**只给这一档**（tier 由渲染时记下的真实档位判定，别的档位/别的
            # 事件 id 一律走原路）；⛔ 入队与优先级策略一个字都没动：队列里还有话时
            # 照旧走下面的排队分支（不插队、不抢占）。
            quick_swap_gap_pass = (
                event_id == RELOAD_DETAIL_EVENT_ID
                and self._rendered_tier.get(RELOAD_DETAIL_EVENT_ID) == RELOAD_DETAIL_TIER_SWAP_QUICK
            )
            # v2.52：**齐射搭车**（作者 2026-11-21 拍板）—— 齐射不许被模式切换吞掉：
            #   ① 反向让位：队列里还压着没出口的 ``mode_switched`` 一律作废
            #      （齐射是战果，旧提示不许占位；已经说出口的不追回）；
            #   ② 队列**空**时允许越过 ``min_gap_s`` 直接出口（它就是那句"刚刚发生"的事，
            #      等两秒再说等于没说），日志留 ``gap bypass: you_salvo wait=…`` 便于排障。
            # ⛔ 让步只给这一个 id；别的档位/别的事件仍走原路（入队策略一个字没动）。
            if event_id == YOU_SALVO_EVENT_ID:
                self._discard(MODE_SWITCHED_EVENT_ID, reason="you_salvo")
            salvo_gap_pass = event_id == YOU_SALVO_EVENT_ID
            if self._gap_ready(now) and not self._queue:
                return self._announce(event_id, now, text, exempt_window=exempt, free=free)
            if quick_swap_gap_pass and not self._queue:
                self._log(
                    "gap bypass: %s tier=%s wait=%.1fs",
                    event_id,
                    RELOAD_DETAIL_TIER_SWAP_QUICK,
                    self._gap_wait(now),
                )
                return self._announce(event_id, now, text, exempt_window=exempt, free=free)
            if salvo_gap_pass and not self._queue:
                # 真机排障只看这一行：`gap bypass: you_salvo wait=1.4s`
                self._log("gap bypass: you_salvo wait=%.1fs", self._gap_wait(now))
                return self._announce(event_id, now, text, exempt_window=exempt, free=free)
            # v2.58：``interrupt_mode="all"`` —— **只有这一档**给 warning 开"无视 min_gap_s
            # 直接插话"。队列里还有话在前头时照旧排队（不在别人前面插队）；同类冷却也不解除
            # （``_pick`` 已经挡过，这里不再碰）。``off``/``critical`` 两档走不到这里，
            # 所以它们的行为与 v2.57 **逐字节相同**。
            if self.interrupt_mode == "all" and not self._queue:
                self._log("gap bypass: %s mode=all wait=%.1fs", event_id, self._gap_wait(now))
                return self._announce(event_id, now, text, exempt_window=exempt, free=free)
            # 两个原因都走排队：间隔没到，或者队列里还有话在前头（按优先级补说，
            # 不看新旧 —— "后来的更重要就把前面那句挤掉"正是丢播报的老毛病）。
            # 非 DEFERRABLE 的照旧直接丢：它们本来就会反复出现。
            # v2.34/v2.35：窗口结束的攒射（``_pick_clip_burst``）即使被拦也 force 进队列 ——
            # 它是"一梭"的最终结果，不能因为队列里有一句旧话就整梭丢掉。
            # v2.36：整梭的"免窗闸"标记要跟着排队走，否则补说那一刻会被窗闸再饿死一次。
            force = whole_burst
            tail = " -> enqueued" if (event_id in DEFERRABLE or force) else ""
            self._log_drop(event_id, self._block_reason(now), tail=tail)
            self._enqueue(event_id, text, now, force=force, exempt_window=force)
        elif picks.get(LEVEL_INFO) is not None:
            # ④ info：只在"很久没说过话"时补位，两个闸都要过。
            _, text, event_id = picks[LEVEL_INFO]
            if self._idle_ready(now) and self._gap_ready(now) and not self._queue:
                return self._announce(event_id, now, text)
            # 被拦下的 info **直接丢**（v2.12 / US-003）：晚几秒说"装填好了"没有价值，
            # 而且 info 一进队列就会把 warning 的位置顶掉（队列上限只有 3 条）。
            self._log_drop(event_id, self._info_block_reason(now))

        # ⑤ 队列补说：间隔一过就先补说排队里的那句（这一帧有新句子排在后面时也一样）。
        if self._queue and self._gap_ready(now):
            index = self._queued_ready(now)
            if index is not None:
                return self._take(index, now)
        return None

    def prime(self, frame: Frame | None) -> None:
        """启动基线：把盘上已有的事件登记成"已消费"，一句话都不说。

        ``events`` 是最近 N 条的滑动窗口而不是增量，插件重启后去重表是空的，
        所以第一次读到的 16 条全是历史。这里只登记不渲染、也不计击杀数，
        免得开局第一句就变成"这一局第 7 个"。
        """
        if frame is None or frame.status != STATUS_OK:
            return
        self._mode_kind = frame.mode_kind
        # v2.60：启动这一帧的战斗态也要记成基线 —— 否则"插件启动时就在战斗里、
        # 之后客户端重开"这条路上，``False→True`` 永远判不出来（``_prev_battle`` 留 None）。
        self._prev_battle = frame.mode == "battle"
        arena = frame.arena_id or ""
        if arena != self._arena:
            self._reset(arena)
        # 启动基线：以这一帧的 seq 为起点（prime 之前 _max_seq_seen 是 None，不会误判重启）
        self._max_seq_seen = None
        self._track_seq(frame.events)
        self._consume(frame.events, count_kills=False)
        self._kills = 0
        self._clear_queue(reason="prime")
        # 派生层也要对齐基线：盘上这一帧的血量/装填/队伍计数是"我启动之前的状态"，
        # 拿它做边沿比较等于复述历史（和上面事件同一套道理）。
        self._prime_derived(frame)

    def _pick(
        self, fresh: list[dict[str, Any]], frame: Frame, now: float
    ) -> dict[str, tuple[int, str, str]]:
        """同帧多事件按档取最高：每档只留自己 ``PRIORITY`` 最高的那条。

        返回 ``{档位: (档内 PRIORITY, 文本, event_id)}``；这一帧没有候选的档位
        **不出现在字典里**（调用方一律 ``picks.get(档位)``）。

        **冷却中的 id 直接跳过**（v2.4）：同一炮会同时送来 ``you_hit``（受击方向）
        和 ``you_damaged``（血线），两条必然同帧。如果只比优先级，那么方向句的
        8 秒冷却里，被它压住的掉血句就再也说不出来 —— 优先级高但**说不了**的那条
        把说得了的挤掉，是这个架构最容易踩的饿死坑。

        v2.12 / US-003 把"全局取一个最大数"改成"按档取"：档位由 ``EVENT_LEVELS``
        决定，``PRIORITY`` 只在**同档内**比 —— 跨档比数字这种错配从此不可能发生。
        出口闸一条都没丢：同类冷却、:func:`preach_is_forbidden`、
        ``you_damaged`` 复读抑制，以及 v2.14 给阵亡补的**身份闸**（``deaths``）。
        """
        best: dict[str, tuple[int, str, str]] = {}
        best_clip: dict[str, bool] = {}
        best_free: dict[str, bool] = {}
        self._pick_clip_burst = False
        self._pick_free = {}
        self._now = now
        for event in fresh:
            event_id = str(event.get("id"))
            # 队伍事件出口闸（v1.30 / US-004）：关着的时候连候选都不算 ——
            # 派生层那边已经不发它们，这里是第二道（老 mod 直接塞同 id 事件也挡）。
            if event_id in TEAM_EVENT_IDS and not self.team_events_enabled:
                self._log_drop(event_id, "team_events_off")
                continue
            # 前线模式的"落后"语义不成立（30v30 复活局里人数差会被预备队补平）：
            # 派生层已经不生成这条；这里是第二道 —— 老 mod 若直接塞同 id 事件也挡。
            if event_id == "team_behind" and _is_frontline(frame.mode_kind):
                self._log_drop(event_id, "frontline_team_behind")
                continue
            # v2.19 / C5：受击话术自己再算一层闸（15 秒同类冷却 + 单局 8 句）。
            # 合并句只**绕过冷却**（合并本身就是“别再逐发喊”），8 句硬上限照样管它。
            # v2.20：断带/断轮是独立事件链（自己的 15s≤2 与 burst 闸），不吃 C5 的
            # 冷却/8 句额度 —— 否则一次断带可能被 15 秒前的普通掉血吞掉。
            track_tier = (
                self._track_tier_for(_allowed_payload(event.get("payload")), now)
                if event_id == "you_hit" and self.track_break_enabled
                else None
            )
            if self.hit_reaction_enabled and event_id in HIT_REACTION_EVENT_IDS and track_tier is None:
                blocked = self._hit_reaction_block_reason(now)
                if blocked is not None:
                    self._log_drop(event_id, blocked)
                    continue
            # v2.64：`team_numbers` 的**跨档翻转**豁免 15 秒同类冷却（每局 6 次额度）。
            # 翻转判定仍然只有一处：`derive._numbers_flip`（derive 侧判出来才置旗标），
            # 这里只消费"本帧的一次性旗标"，⛔ 不另写一套比较。
            # 额度用完 → 旗标作废（退回被 15 秒压），并留一行可辨识的证词。
            flip_exempt = event_id == "team_numbers" and self._numbers_flip_pending
            if flip_exempt:
                if self._numbers_flip_count >= TEAM_NUMBERS_FLIP_MAX_PER_BATTLE:
                    self._log_drop(event_id, "numbers_flip_capped")
                    flip_exempt = False
                else:
                    # 记账走 `_rendered_tier`：只有真说出口（`_commit`）才扣额度，
                    # 被预算/队列顶掉的候选不烧额度（与 v2.55 低效整梭同一口径）。
                    self._log("numbers flip exempt n=%d/%d wait=%.1fs",
                              self._numbers_flip_count + 1,
                              TEAM_NUMBERS_FLIP_MAX_PER_BATTLE,
                              self._cooldown_left(event_id, now))
                    self._rendered_tier[event_id] = "numbers_flip"
            # ---- v2.73：you_shot 比例门槛（**全仓唯一落点**，在渲染/裁决之前）----
            # 整梭伤害和 < 0.3×alpha → 不播（`alpha_ratio(0.3*550=165)` 一行落日志）。
            # ⛔ 只拦"打穿了但太小"（total > 0）；未击穿按规则 3 归同一条 20 秒冷却、
            # 照旧出声。alpha 缺失/0/非数值 → 本闸直接放行（见 `_you_shot_alpha`）。
            # 放在同类冷却之前：先判"值不值得说"，再判"是不是刚说过"，日志原因更准。
            if event_id == YOU_SHOT_EVENT_ID:
                alpha_blocked = _you_shot_alpha_reason(event.get("payload"))
                if alpha_blocked is not None:
                    self._log_drop(event_id, alpha_blocked)
                    continue
            if track_tier is None and not flip_exempt and not self._type_ready(event_id, now):
                self._log_drop(event_id, f"type_cooldown(剩{self._cooldown_left(event_id, now):.1f}s)")
                continue
            text = self._render(event, frame)
            if text is None:
                # 渲染不出来（血已归零 / 字数字段缺失 / 表里没这一档）：宁可不说，不许编。
                # v2.43：单发 you_shot 的"故意不播"也要留具体原因，别再只剩含糊的 no_text。
                self._rendered_tier.pop(event_id, None)
                self._log_drop(event_id, self._no_text_reason(event, event_id))
                continue
            # 合规硬闸（v2.7）：渲染出来的句子必须过 :func:`preach_is_forbidden`。
            # 这是**所有**话术的唯一出口（排队补说的文本也是先在这里过闸的），
            # 所以档位上"命中 ENEMY 组 → 一个字都不说"，而不是说了再遮。
            # v2.28：这里**只拦 ENEMY**；``装填``/``reload`` 属 JARGON，不判红、不丢句
            # （否则"装填中断了"这种自己车的机制回执永远说不出话）。
            if preach_is_forbidden(text):
                self._rendered_tier.pop(event_id, None)
                self._log_drop(event_id, "forbidden_text")
                continue
            # 阵亡的**身份**闸（v2.14）：``you_died`` 不吃同类冷却（``TYPE_COOLDOWN_S``
            # 里是 0.0），防复读改看写端 payload 的 ``deaths`` = "这一局第几次阵亡"。
            # 同一次阵亡被重复投递（抖动 / 多路投递）还是同一个数 → 只说一遍；
            # 真·下一次阵亡 ``deaths`` 会涨 → 哪怕只隔一秒也照样说出来。
            # 这是"时间闸"换"身份闸"：时间既会吞掉真阵亡，也拦不住换了 seq 的重复投递。
            # 写端没给这个字段（老 mod / 脏帧）→ 没有身份可比，按事件本身算一次
            # （``event.seq`` 已由 ``_consume`` 精确去重）—— 宁可多说，不许无声丢弃。
            if event_id == "you_died":
                payload_obj = event.get("payload")
                deaths = _as_count(payload_obj.get("deaths")) if isinstance(payload_obj, dict) else None
                if deaths is not None:
                    if deaths == self._last_death_count:
                        self._log_drop(event_id, f"death_already_spoken(deaths={deaths})")
                        continue
                    self._last_death_count = deaths
            # 同一句话刚说过就别复读：血量取整后 1834/1819/1804 都会念成"还有
            # 一千八百血"，连念三遍等于卡带（2026-10-28 回放抓到）。v2.12 挪进
            # 候选过滤：被抑制的那条不该占着名额，让同帧的次优候选顶上来。
            if event_id == "you_damaged" and text == self._last_damage_text:
                self._rendered_tier.pop(event_id, None)
                self._log_drop(event_id, "repeated_text")
                continue
            level = self._level_of(event_id)
            rank = PRIORITY.get(event_id, DEFAULT_PRIORITY)
            current = best.get(level)
            if current is None:
                best[level] = (rank, text, event_id)
                best_clip[level] = self._is_clip_burst_event(event)
                best_free[level] = self._is_free_budget_event(event)
            elif rank > current[0]:
                self._rendered_tier.pop(current[2], None)
                self._log_drop(current[2], f"same_tier_lost_to_{event_id}")
                best[level] = (rank, text, event_id)
                best_clip[level] = self._is_clip_burst_event(event)
                best_free[level] = self._is_free_budget_event(event)
            else:
                self._rendered_tier.pop(event_id, None)
                self._log_drop(event_id, f"same_tier_lost_to_{current[2]}")
        self._pick_clip_burst = best_clip.get(LEVEL_WARNING, False)
        self._pick_free = best_free
        return best

    @staticmethod
    def _is_clip_burst_event(event: Mapping[str, Any]) -> bool:
        """这条派生事件是不是"一梭的结果"（允许被拦时 force 进队列 + 免窗闸）。

        v2.35 的 ``ClipBurstWindow`` 收口带 ``clip_burst``；v2.36 的
        :class:`FireSequence` 收口带 ``fire_burst`` —— 两者都是"整梭"，语义相同。
        ⚠️ **单发**（``fired == 1``）不算整梭：它保持 v2.33 的实时语义（被间隔拦下
        直接丢、不排队补说），只是预算上免费（见 :meth:`_is_free_budget_event`）。
        """
        if str(event.get("id")) != YOU_SHOT_EVENT_ID:
            return False
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            return False
        if payload.get("fire_burst") is True:
            return (_as_count(payload.get("fired")) or 0) >= 2
        return payload.get("clip_burst") is True

    @staticmethod
    def _is_free_budget_event(event: Mapping[str, Any]) -> bool:
        """这条事件算不算"不占池子"的免费句（v2.36 预算修正）。

        只有**单发** ``you_shot``（不足 2 发）是免费的：它是最便宜的一句
        （``打了 420。``），却在 v2.33~v2.35 和整梭抢同一个 3 句/30 秒的窗，
        抢输的又恰是最值钱的整梭。v2.36 把单发从池子里摘出来 —— 不占窗、
        不吃单局总量、也不被窗闸拦（``min_gap`` 与同类冷却照旧管它）。
        """
        if str(event.get("id")) != YOU_SHOT_EVENT_ID:
            return False
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            return False
        if payload.get("fire_burst") is True:
            return _as_count(payload.get("fired")) == 1
        return _as_count(payload.get("n")) == 1

    def _no_text_reason(self, event: Mapping[str, Any], event_id: str) -> str:
        """``_render`` 返回 None 时的**具体**原因（v2.43；v2.45 补计数不变量）。

        单发 ``you_shot`` 是**故意不播**（不是渲染失败）：命中未穿 / 打飞两条路
        以前都只留 ``reason=no_text``，复盘时分不清"没这句"还是"这句被吞"。
        现在按 payload 的计数给自解释原因，其它事件仍是 ``no_text``。

        v2.45：整梭 payload 违反 ``穿 ⊆ 中 ⊆ 发`` 时返回
        ``bad_count_invariant(fired=… hit=… pen=… total=…)`` —— 四个原始数一起进日志，
        一眼能看出是数据端把哪一层串了（「中」= 命中总数，含穿透）。

        v2.55：改成**实例方法**（原来是 ``@staticmethod``）—— 两个新 reason
        ``clip_low_eff_capped`` / ``auto_all_ricochet_capped`` 要读每局计数器。
        调用口径不变（``self._no_text_reason(event, event_id)`` / ``arb._no_text_reason(...)``）。
        """
        if event_id != YOU_SHOT_EVENT_ID:
            # v2.60：助推回执的"为什么没说"由渲染层写好（认不出车种 / 抖动 / 重复…），
            # 其它事件仍是 ``no_text``。
            if event_id == MECH_BOOST_EVENT_ID and self._mech_boost_reason:
                return self._mech_boost_reason
            # v2.70：引信换弹同理 —— 表外 kind / 每局 6 句封顶都要有可辨识的原因。
            if event_id == FUZE_EVENT_ID and self._fuze_reason:
                return self._fuze_reason
            # v2.71：校炮系统同理 —— 表外 to / from == to / 每局 6 句封顶。
            if event_id == SHELL_PARAMS_EVENT_ID and self._shell_params_reason:
                return self._shell_params_reason
            # v2.72：红外搜索就绪同理 —— 每局 6 句封顶要有可辨识的原因。
            if event_id == SIGHT_READY_EVENT_ID and self._sight_ready_reason:
                return self._sight_ready_reason
            return "no_text"
        payload = event.get("payload")
        if not isinstance(payload, Mapping) or payload.get("fire_burst") is not True:
            return "no_text"
        violation = _count_invariant_violation(payload)
        if violation is not None:
            return violation
        fired = _as_count(payload.get("fired"))
        hits = _as_count(payload.get("hit"))
        pens = _as_count(payload.get("pen"))
        # v2.55：机关炮整梭**全跳**档的静默原因（每局上限用掉之后）。
        if payload.get("autocannon") is True and fired is not None and fired >= 2:
            if (
                pens == 0
                and hits is not None
                and hits >= 3
                and fired >= AUTO_ALL_RICOCHET_MIN_FIRED
                and self._auto_ricochet_count >= AUTO_ALL_RICOCHET_MAX_PER_BATTLE
            ):
                return "auto_all_ricochet_capped"
            return "autocannon_no_damage"
        # v2.55：弹夹车低效档的静默原因（每局上限用掉之后；判据与 `_render_fire_burst` 同源）。
        if fired is not None and hits is not None and pens is not None and fired >= 2 and pens >= 1:
            if (hits >= 3 and pens * 3 <= hits or fired >= 3 and pens * 4 <= fired) and (
                self._clip_low_eff_count >= CLIP_LOW_EFF_MAX_PER_BATTLE
            ):
                return "clip_low_eff_capped"
        if fired != 1:
            return "no_text"
        # v2.45：``hit`` 是命中总数（含穿透）→ "命中未穿"要减掉穿数（脏数据钳在 >= 0）。
        hit_no_pen = max(0, (_as_count(payload.get("hit")) or 0) - (_as_count(payload.get("pen")) or 0))
        if hit_no_pen >= 1:
            # v2.53：单发命中未穿现在**会播**（「没打穿他。」），只有弹夹/弹鼓车
            # （容量 >= 2）在爆发期间被静默 —— 那一种才是 ``single_hit_no_pen_burst``。
            capacity = payload.get("clip_capacity")
            if isinstance(capacity, int) and not isinstance(capacity, bool) and capacity >= 2:
                return "single_hit_no_pen_burst"
            return "single_hit_no_pen"      # 理论兜底（容量 < 2 不会走到这里）
        return "single_miss"

    def _announce(
        self,
        event_id: str,
        now: float,
        text: str,
        *,
        exempt_window: bool = False,
        free: bool = False,
    ) -> str | None:
        """**所有出口的唯一落点**：直发 / 插队 / 队列补说都从这里出去。

        做三件事：过话术预算（v2.18 / C8）→ 记账（``_commit``：间隔、同类冷却、
        额度、变体轮换）→ 更新只读快照 :attr:`last_cue`。
        ⚠️ 别在别的分支里直接 ``_commit`` 再 ``return`` —— 那条路径会漏更新
        ``last_cue``，通道层（US-004）就拿不到 level/priority。
        超预算时返回 ``None``（**丢弃、不排队**：排队必在关键时刻爆发）。

        v2.36 两个预算标志（只能由调用方给，⛔ 不从文本里反推）：

        * ``exempt_window=True`` —— 这一句是**整梭的结果**，免 30 秒窗闸（单局总量照旧）；
          队列补说时由 ``_take`` 从队列条目里取回来（``_enqueue`` 存的就是它）。
        * ``free=True`` —— 单发 ``you_shot``：不占池子（不记总量、不记窗），也不吃窗闸。
        """
        # ---- v2.28：死后静默窗 ----
        # 阵亡那句本身够玩家消化几秒；这期间的"还有八百血 / 挨了一下"排到队列里，
        # 出口时早就过时（宿主一句 ≈ 7~10 秒，见 ``__init__.py`` 顶部与 README）。
        # 所以**这一段直接丢**，只在 ``battle_end`` 上放行（结算是这一局的落点，
        # 晚到也成立，而且它本来就走 ``GAP_BYPASS``）。
        quiet = self._death_quiet_reason(now)
        if quiet is not None and event_id not in DEATH_QUIET_BYPASS:
            self._log_drop(event_id, quiet)
            return None
        level = self._level_of(event_id)
        # v2.68：**按 event_id** 再判一次（不能只看 level）—— 队列补说 / critical 直发
        # 都不带 whole_burst，若只看 level 就会把击杀的免窗资格漏掉。
        exempt = exempt_window or event_id in BURST_WINDOW_EXEMPT
        if not self._budget_allows(level, now, exempt_window=exempt, free=free):
            self._budget_dropped += 1
            self._log_drop(event_id, self._budget_reason(level, now))
            return None
        self._commit(event_id, now, text)
        self._budget_record(now, free=free)
        # v2.58：说出口的那一条也要进决策流（面板「最近 12 条」的另一半）。
        self._emit_decision(event_id, level, "spoken", "", text, now)
        # v2.23 / M3：时间类句子在 `speak` 行末尾带 `src=time_left|t_left` ——
        # "这句是谁供的数"必须能从日志直接看出来（规格 D）。
        # v2.24：``suppressed`` 再补 ``hits=n spread=yes|no yaws=[...]``。
        # v2.27：``reload_detail`` 补 ``clip=已装/容量 eta=… src=clip_eta``。
        # v2.33：``you_shot`` 补 ``victim=… shots=n total=…``（burst 合并的判据）。
        self._log(
            'speak %s level=%s text="%s"%s%s%s%s',
            event_id,
            level,
            text,
            self._src_suffix(event_id),
            self._suppress_suffix(event_id),
            self._reload_suffix(event_id),
            self._shot_suffix(event_id),
        )
        self.last_cue = Cue(
            event_id=event_id,
            level=level,
            text=text,
            priority=LEVEL_PRIORITY[level],
        )
        return text

    def _death_quiet_reason(self, now: float) -> str | None:
        """现在还在死后静默窗里吗？在 → 返回**真实闸门名**（喂 ``drop`` 日志）。

        返回的是 ``death_quiet(剩x.xs)``：和 ``type_cooldown(剩x.xs)`` 同一种写法，
        日志里一眼能看出"这句是被阵亡后的静默窗挡下的、还剩多久"，而不是含糊的"没说话"。
        窗口由 :meth:`_commit` 在 ``you_died`` 真说出口时合上，``death_quiet_s <= 0``
        时永不打开（= v2.27 的行为）。
        """
        until = self._death_quiet_until
        if until is None:
            return None
        left = until - now
        if left <= 0.0:
            # 窗已过：顺手清掉，后面每帧不再多判一次。
            self._death_quiet_until = None
            return None
        return f"death_quiet(剩{left:.1f}s)"

    def _level_of(self, event_id: str) -> str:
        """事件 id → 档位（**唯一的档位查询口**，含队伍事件的运行时降档）。

        * 未登记的 id → ``DEFAULT_LEVEL``（warning），不抛异常；
        * 队伍事件（``enemy_killed`` / ``ally_killed``）在开关打开时**强制 info 档**
          （v1.30 / US-004）：它们是"别人打掉的车"，只配垫底报一句，绝不占
          warning/critical 的位置。开关关着时它们根本到不了这里（``_pick`` 已挡）。
        """
        if event_id in TEAM_EVENT_IDS and self.team_events_enabled:
            return LEVEL_INFO
        return EVENT_LEVELS.get(event_id, DEFAULT_LEVEL)

    # ------------------------------------------------------------------ 内部
    # ------------------------------------------------- 决策日志（v2.15 / P0）
    def _log(self, template: str, *args: Any) -> None:
        """一行决策日志（INFO）。``debug_log=False`` 时整条不打。

        日志**永远不许**把播报弄挂：logger 是宿主注入的对象，签名可能变、
        也可能已经关掉了底层 handler —— 这里吞掉异常，宁可少一行日志。
        """
        if not self.debug_log:
            return
        try:
            self.logger.info(template, *args)
        except Exception:  # pragma: no cover - 只有坏掉的 logger 才会走到
            pass

    def _emit_decision(
        self,
        event_id: str,
        level: str,
        decision: str,
        reason: str,
        text: str,
        now: float,
    ) -> None:
        """v2.58：把一条决策（``spoken`` / ``queued`` / ``dropped``）交给注入的回调。

        **默认 ``None`` = 一个字节都不多跑**（既有行为完全不变）。回调是插件自己的
        环形缓冲，写坏了也不许把播报弄挂 —— 和 :meth:`_log` 同一条规矩：吞异常。
        字段固定六个：``ts / event_id / level / decision / reason / text``（被挡的
        ``text`` 留空串，只有说出口的才带原文）。
        """
        callback = self._on_decision
        if callback is None:
            return
        try:
            callback(
                {
                    "ts": float(now),
                    "event_id": event_id,
                    "level": level,
                    "decision": decision,
                    "reason": reason,
                    "text": text,
                }
            )
        except Exception:  # pragma: no cover - 只有坏掉的回调才会走到
            pass

    def _log_drop(self, event_id: str, reason: str, *, tail: str = "") -> None:
        """``drop <id> reason=<真闸门名>``。``reason`` 只许写真实闸门名，不许写"未知"。"""
        # v2.58：被挡的候选也进决策流。``tail`` 里带 `` -> enqueued`` 的是"排队等补说"，
        # 不是丢掉 —— 面板上这两件事必须分得开（``queued`` vs ``dropped``）。
        self._emit_decision(
            event_id,
            self._level_of(event_id),
            "queued" if "enqueued" in tail else "dropped",
            reason,
            "",
            self._now,
        )
        self._log(
            "drop %s reason=%s%s%s%s%s",
            event_id,
            reason,
            self._src_suffix(event_id),
            self._suppress_suffix(event_id),
            self._reload_suffix(event_id),
            tail,
        )

    def _src_suffix(self, event_id: str) -> str:
        """时间类句子在日志里要能看出**谁供的数**（规格 D）。

        只加在 ``time_low`` / ``countdown`` 上：``src=time_left`` = v1.27 的显式剩余秒
        （常规局），``src=t_left`` = v1.40 的推导值（前线局）。别的 id 一个字节都不多。
        """
        if event_id in TIME_SRC_EVENT_IDS and self._time_src is not None:
            return f" src={self._time_src}"
        return ""

    def _shot_suffix(self, event_id: str) -> str:
        """``you_shot`` 的判据尾巴（v2.33）：``victim=… shots=n total=…``。

        读的是 ``_flush_shot_bursts``（v2.36 起还有 ``_flush_fire_bursts``）刚合成那条梭
        的快照 —— 于是"这一句是哪台车、几发、合计多少"在 ``speak you_shot`` 行里一眼可查，
        不必回头翻 burst 缓存。⛔ ``victim`` 是写端的**不透明 id**，只进日志，
        绝不进话术（那等于报敌方身份）。

        v2.36：开火序列出口再多一段 ``fired=… hit=… pen=…``（三层计数），
        只有 :attr:`_fire_diag` 非空时才拼（v2.35 的逐发/累计出口不拼）。
        v2.45：这里的 ``hit=`` 取的是 payload 的 ``hit`` = **命中总数（含穿透）**，
        与播报口径一致；内部 ``FireSequence.hits``（未穿数）不是同一个量，别拿日志对错。
        """
        if event_id != YOU_SHOT_EVENT_ID or self._shot_diag is None:
            return ""
        victim, shots, total = self._shot_diag[:3]
        suffix = f" victim={victim} shots={shots} total={total}"
        if len(self._shot_diag) >= 7:
            burst, focus, victims, span = self._shot_diag[3:7]
            if burst:
                suffix += " burst=1"
            if focus:
                suffix += " focus=1"
            if victims:
                suffix += f" victims={victims}"
            if span:
                suffix += f" span={span:.2f}s"
        if self._fire_diag is not None:
            fired, hits, pens = self._fire_diag
            suffix += f" fired={fired} hit={hits} pen={pens}"
        return suffix

    def _suppress_suffix(self, event_id: str) -> str:
        """``suppressed`` 的判据尾巴（v2.24）：``hits=n spread=yes|no yaws=[...]``。

        快照在 ``_derive`` ⑥ 每帧算好（:attr:`_suppress_diag`），这里只负责排版 ——
        于是 ``drop suppressed reason=type_cooldown(...)`` 与 ``speak suppressed ...``
        都能直接看出"当时窗内有几帧受击、方向散没散、有效方向样本是多少"。
        角度保留 1 位小数、最多 :data:`SUPPRESS_LOG_YAWS` 个。
        ⛔ 只有"自己被挨了几帧 + 来弹方向"，**不含**攻击者 / 距离 / 角度话术。
        """
        if event_id != "suppressed" or self._suppress_diag is None:
            return ""
        hits, spread, yaws = self._suppress_diag
        verdict = "yes" if spread else "no"
        return f" hits={hits} spread={verdict} yaws={_format_yaws(yaws)}"


    def _reset(self, arena: str) -> None:
        """换局：只重置**局内话术状态**。

        ⚠️ **故意不清 `_seen`**（v2.2）：换局那一刻 `events` 窗口里还留着上一局的
        11 条（含残留的 `you_died`），清空去重表 = 把它们当"新事件"重放，于是
        新一局第一句就是"被击毁了"。`event.seq` 跨局单调，残留事件本来就已经在表里，
        不动它就是最正确的做法。
        """
        self._arena = arena
        self._last_type_at.clear()
        self._last_spoken_at = None
        self._kills = 0
        self._clear_queue(reason="arena_reset")
        self._last_damage_text = None
        # v2.61：换局把"见过的车名"清掉 —— 上一台车的名字绝不许串进新一局的账本
        # （这一帧自己的车名会在 ``observe`` 里重新记上）。
        self._own_vehicle_seen = None
        # 派生层基线必须清：上一局的"敌方还剩 3 个"拿来比这一局，会当场喊
        # "一口气干掉 12 个"。清空后第一帧只建基线、不出声。
        self._clear_derived()

    def _restarted(self, events: tuple[dict[str, Any], ...]) -> bool:
        """这一帧像不像"数据端重启"（最大 seq 比见过的最大值还小）。

        只会发生在这两种情形：mod 进程重开（`_event_seq` 从 0 起）、或插件被指到
        另一个 state 文件。换局**不会**触发 —— 实测 seq 跨局一路递增（11→34）。
        """
        max_seq = _max_event_seq(events)
        if max_seq is None:
            return False
        if self._max_seq_seen is not None and max_seq < self._max_seq_seen:
            self._max_seq_seen = max_seq      # 新序列的新起点，别一直判重启
            return True
        self._max_seq_seen = max_seq if self._max_seq_seen is None else max(
            self._max_seq_seen, max_seq
        )
        return False

    def _track_seq(self, events: tuple[dict[str, Any], ...]) -> None:
        """只更新"见过最大 seq"，不判重启（prime 专用）。"""
        max_seq = _max_event_seq(events)
        if max_seq is None:
            return
        self._max_seq_seen = max_seq if self._max_seq_seen is None else max(
            self._max_seq_seen, max_seq
        )

    def _restart_quietly(self, arena: str, events: tuple[dict[str, Any], ...]) -> None:
        """数据端重启后的第一帧：清空已见 + 静默 prime（一句都不说）。

        为什么不直接说点什么：这一帧的事件全是"重启前就发生的"，播报等于复述历史
        （和插件启动时 `prime()` 是同一个道理）。重启后真正的新事件下一帧才出现。
        """
        self._seen.clear()
        self._reset(arena)
        self._consume(events, count_kills=False)
        self._kills = 0
        self._clear_queue(reason="restart")

    def _rebaseline_new_battle(self, frame: Frame) -> None:
        """v2.60：seq 回退**且**是新一局首帧 → 换基线，但**不静默整帧**。

        与 :meth:`_restart_quietly` 只差一件事：``battle_start`` **不**登记成"已见"，
        所以正常流程会把它渲染成开场句；其余事件（重启前那一局的滑动窗口残留，
        可能还带着 ``you_died`` / ``battle_end``）照旧登记去重，一句都不重播。

        ``_max_seq_seen`` 不在这里归零：``_restarted`` 已经把它落到本帧的最大 seq
        （新序列的起点），而归零会让"窗口里还压着旧高 seq"的下一帧再次判成回退，
        连着吞掉后面几秒 —— 和 v2.2 起 ``_restart_quietly`` 的口径保持一致。
        """
        arena = frame.arena_id or ""
        self._seen.clear()                     # 新序列从 1 起：旧表全部作废
        self._reset(arena)
        stale = tuple(event for event in frame.events if str(event.get("id")) != "battle_start")
        self._consume(stale, count_kills=False)
        self._kills = 0
        self._clear_queue(reason="restart")
        self._log(
            "new_battle reason=seq_regress n=%d stale=%d arena=%s",
            len(frame.events),
            len(stale),
            arena or "?",
        )

    def _consume(
        self,
        events: tuple[dict[str, Any], ...],
        *,
        count_kills: bool = True,
    ) -> list[dict[str, Any]]:
        fresh: list[dict[str, Any]] = []
        for event in events:
            event_id = event.get("id")
            if not isinstance(event_id, str) or not event_id:
                continue
            seq = event.get("seq")
            if isinstance(seq, bool) or not isinstance(seq, int):
                key = None            # 没有可用身份：不参与去重（照旧放行）
            else:
                key = seq
                if key in self._seen:
                    # 写端 ``events`` 是 16 条**滑动窗口**：同一批事件每 250ms 重新出现一次。
                    # 非锚点逐条打会一秒刷几十行（把真信号淹掉），只有锚点被当成"见过"
                    # 才是真事故 —— 那意味着一条必须说的话被去重吃掉了。
                    # v2.16（2026-11-01 夜实测）：锚点**也只打一行** —— 结算/观战帧里 seq
                    # 不再增长，同一批事件每 5 秒重发一次，逐帧打就是每 5 秒一对
                    # you_died+battle_end，一局结束能刷几百行（实测 22:54→23:06 共 205 行）。
                    # 同一 (event_id, seq) 只记一次；不同 seq 照旧各记一行 —— 信号不丢，噪声归零。
                    if event_id in SEEN_LOG_IDS:
                        logged = self._seen[key]
                        if event_id not in logged:
                            logged.add(event_id)
                            self._log("drop %s reason=seen(seq=%s)", event_id, key)
                    continue
                self._seen[key] = set()
                while len(self._seen) > self._max_seen:
                    self._seen.popitem(last=False)
            # 协议 #5.1 读端义务（v1.30 / US-002）：``dup == 1`` 的 ``you_hit`` 是
            # **同一发炮弹**的多路投递 → 直接丢弃：不播报、不进受击样本环、
            # 不参与任何累计。seq 已经在上面登记过，所以它下一帧也不会复活。
            if _is_duplicate_hit(event):
                continue
            fresh.append(event)
            if count_kills and event_id == "you_killed":
                self._kills += 1
        return fresh

    def _gap_ready(self, now: float) -> bool:
        """全局最小间隔是否已过。"""
        if self._last_spoken_at is None:
            return True
        return now - self._last_spoken_at >= self.min_gap_s

    def _effective_cooldown(self, event_id: str) -> float:
        """这个 id 此刻的同类冷却秒数（**唯一**按局模式分支的地方）。

        标准 / 未知 / 老 mod（``mode_kind`` 缺失或为 ``None``）一律走原表
        （``self._cooldown``，可被构造参数 ``type_cooldown_s`` 注入，行为不变）；
        只有前线模式（30v30 复活局）把 ``TEAM_EVENT_IDS`` 放宽到
        :data:`FRONTLINE_TEAM_COOLDOWN_S`。判定只走 :func:`_is_frontline` 一处。
        """
        # v2.34：协助播报的静默期是**平铺**的 3.0 秒，不按等级/伤害分档；
        # 0 = 不启用（回落到原表的 15 秒）。
        if event_id == "you_assisted" and self.assist_quiet_s > 0.0:
            return self.assist_quiet_s
        if event_id in TEAM_EVENT_IDS and _is_frontline(self._mode_kind):
            return FRONTLINE_TEAM_COOLDOWN_S
        return self._cooldown.get(event_id, DEFAULT_COOLDOWN_S)

    def _type_ready(self, event_id: str, now: float) -> bool:
        """同类事件冷却是否已过。

        实际秒数由 :meth:`_effective_cooldown` 决定（前线模式放宽队伍事件）。
        冷却为 ``0.0`` 的 id（``TYPE_COOLDOWN_S["you_died"]``）这里恒真 —— 那是
        "绝不许静默丢弃的边沿事件"，防复读由 ``_pick`` 的身份闸负责。
        """
        last = self._last_type_at.get(event_id)
        if last is None:
            return True
        return now - last >= self._effective_cooldown(event_id)

    def _cooldown_left(self, event_id: str, now: float) -> float:
        """同类冷却还剩几秒（只给日志用；``_type_ready`` 才是判定）。"""
        last = self._last_type_at.get(event_id)
        if last is None:
            return 0.0
        return max(0.0, self._effective_cooldown(event_id) - (now - last))

    def _gap_wait(self, now: float) -> float:
        """全局最小间隔还剩几秒（只给日志用）。"""
        if self._last_spoken_at is None:
            return 0.0
        return max(0.0, self.min_gap_s - (now - self._last_spoken_at))

    # ------------------------------------------------- v2.19 / C5 受击分档闸
    def _hit_burst_count(self, now: float) -> int:
        """最近 :data:`HIT_REACTION_MERGE_WINDOW_S` 秒内挨了几下（一帧最多算一下）。"""
        window_start = now - HIT_REACTION_MERGE_WINDOW_S
        while self._hit_burst_times and self._hit_burst_times[0] <= window_start:
            self._hit_burst_times.popleft()
        return len(self._hit_burst_times)

    def _hit_should_merge(self, now: float) -> bool:
        """15 秒内已经 ≥3 下 → 这一下换成合并句（不逐发喊）。"""
        return self._hit_burst_count(now) >= HIT_REACTION_MERGE_HITS

    def _hit_reaction_tier(self, delta: float | int | None, max_health: float) -> str | None:
        """掉血面值 / 最大血量 → ``heavy`` / ``critical`` / ``None``（保持轻量句）。

        ``delta`` 缺失 / 非正数 / ``max_health`` 非正 → ``None``（不猜）。
        ``quiet``（默认）按路线图口径：≥25% heavy、≥50% critical；
        ``full`` 只是把阈值下移到 15% / 35%（更敏感），密度上限不变。
        """
        if delta is None or max_health <= 0:
            return None
        ratio = float(delta) / float(max_health)
        if ratio < 0.0:
            return None
        if self.hit_reaction_level == "full":
            heavy_at = HIT_REACTION_FULL_HEAVY_RATIO
            critical_at = HIT_REACTION_FULL_CRITICAL_RATIO
        else:
            heavy_at = HIT_REACTION_HEAVY_RATIO
            critical_at = HIT_REACTION_CRITICAL_RATIO
        if ratio >= critical_at:
            return "critical"
        if ratio >= heavy_at:
            return "heavy"
        return None

    def _hit_reaction_block_reason(self, now: float) -> str | None:
        """C5 自己的出口闸：``None`` = 放行，否则返回**真实**的丢弃原因。

        顺序有意义：
        1. 刚合并过 → 窗口内不再逐发喊（``hit_merged``）；
        2. 单局 8 句用光 → ``hit_reaction_cap``（合并句也不能顶破）；
        3. 窗口内已经 ≥3 下 → **放行合并句**（它本身就是“别再逐发喊”，不吃冷却）；
        4. 距上次受击话术不足 ``HIT_REACTION_COOLDOWN_S``（v2.65 起 30 秒）→ ``hit_reaction_cooldown``。
        """
        if self._hit_merged_at is not None:
            left = HIT_REACTION_MERGE_WINDOW_S - (now - self._hit_merged_at)
            if left > 0.0:
                return f"hit_merged(剩{left:.1f}s)"
        # 单局 8 句是**硬上限**：合并句也不能把它顶破（它同样计入 8 句）。
        if self._hit_lines_used >= HIT_REACTION_MAX_PER_BATTLE:
            return f"hit_reaction_cap(used={self._hit_lines_used}/{HIT_REACTION_MAX_PER_BATTLE})"
        if self._hit_burst_count(now) >= HIT_REACTION_MERGE_HITS:
            return None
        if self._last_hit_line_at is not None:
            left = HIT_REACTION_COOLDOWN_S - (now - self._last_hit_line_at)
            if left > 0.0:
                return f"hit_reaction_cooldown(剩{left:.1f}s)"
        return None

    # ------------------------------------------- v2.22 / M1 受击方位
    def _hit_dir_band_repeated(self, band: str, now: float) -> bool:
        """同一个方位档在 8 秒内是否已经说过（``HIT_DIRECTION_SAME_BAND_S``）。

        "方向档没变就别说第二遍"：这里只压**方位句**，不压整条 ``you_hit``
        —— 被压时退回"挨了一下"（仍告诉玩家挨打了，只是不再重复同一个方位）。
        8 秒和 ``TYPE_COOLDOWN_S["you_hit"]`` 是同一个窗口（复用现有密度闸，
        不新开一层）；档位只在**说出口**时推进（见 ``_commit``），让位过的不算。
        """
        if self._last_hit_dir_band is None or self._last_hit_dir_band != band:
            return False
        if self._last_hit_dir_at is None:
            return False
        return 0.0 <= now - self._last_hit_dir_at < HIT_DIRECTION_SAME_BAND_S

    # ------------------------------------------- v2.20 / P3 断带 / 断轮
    def _track_tier_for(self, payload: dict[str, Any], now: float) -> str | None:
        """这一下该不该报断带/断轮，以及报哪一档（``None`` = 不出断带句）。

        闸门顺序（缺一条就退回普通受击句）：
        1. 开关关掉；
        2. ``blocked == true`` —— 跳弹不可能断带；
        3. ``crits_count != 1`` —— 只认新 burst / 设备集合变化，同一串连击不逐发喊；
        4. ``crits_devices`` 里没有 ``track`` / ``wheel``（gun/turret 等非行走机构不算）；
        5. 15 秒内已经报过 2 句（断带话术自己的密度上限）。

        严重度只从协议已有的原始 ``crits`` 掩码解：``(mask >> 12) & 4095`` 是
        destroyedDevices，``mask & 4095`` 是 criticalDevices。只是“设备名列表”本身
        没有严重度，所以不能只靠 ``crits_devices`` 判层。
        """
        if not self.track_break_enabled:
            return None
        if payload.get("blocked") is True:
            return None
        if _as_count(payload.get("crits_count")) != 1:
            return None
        parts = _walking_device_parts(payload)
        if not parts:
            return None
        window_start = now - TRACK_BREAK_WINDOW_S
        while self._track_line_times and self._track_line_times[0] <= window_start:
            self._track_line_times.popleft()
        if len(self._track_line_times) >= TRACK_BREAK_MAX_PER_WINDOW:
            return None
        crits = _as_count(payload.get("crits"))
        if crits is not None:
            for part in parts:
                if crits & (TRACK_DEVICE_BITS[part] << TRACK_DESTROYED_SHIFT):
                    return f"{part}_destroyed"
            for part in parts:
                if crits & TRACK_DEVICE_BITS[part]:
                    return f"{part}_critical"
        # 有设备名但没有可用的原始掩码：只说“伤了”，不猜“断了”（宁可轻，不许重）。
        return f"{parts[0]}_critical"

    def _render_mode_switched(self, payload: dict[str, Any]) -> str | None:
        """v2.20 / P3 + v2.68：``mode_switched`` 按 mech / siege_kind / to_state 分档。

        v2.68 两个新判据（mod v1.70）：
          * ``siege_kind``（turbine / pillbox / siege）决定"涡轮 / 碉堡 / 攻城"话术，
            零硬编码（不按车名/车型）；
          * ``to_state`` / ``from_state`` 决定方向（0 行军 / 2 战斗 / 4 碉堡，忽略过渡态）。
            ``to_state=4`` → 进碉堡；``from_state=4`` 且离开 4 → 退碉堡；其余 0=收、非 0=展。

        ⚠️ **降级策略**：缺 ``to_state`` / ``siege_kind``（老 mod）或脏值 → 逐字节回到
        v2.20 的 ``activated`` 两态话术；缺 ``activated`` 又缺 ``to_state`` → 走通用三句。
        表里认不出的 mech → 同样回退，⛔ 不许抛 KeyError、不许整条静默。
        """
        raw_mech = payload.get("mech")
        mech = raw_mech.strip() if isinstance(raw_mech, str) else ""
        activated = payload.get("activated")
        to_state = _as_count(payload.get("to_state"))
        from_state = _as_count(payload.get("from_state"))
        raw_kind = payload.get("siege_kind")
        kind = raw_kind.strip().lower() if isinstance(raw_kind, str) else ""
        if (
            self.mech_switch_enabled
            and self._mech_lines_used < MECH_MAX_LINES_PER_BATTLE
            and mech in MECH_SWITCH_TIERS
        ):
            tier_key = mech
            if mech == "siege" and kind in ("turbine", "pillbox"):
                tier_key = kind
            active: bool | None = activated if isinstance(activated, bool) else None
            # 三态车以 to_state 为**唯一方向真相**；to_state 缺位才退回 activated。
            if to_state is not None and tier_key in ("siege", "turbine", "pillbox"):
                if to_state == 4:
                    tier_key, active = "pillbox", True
                elif from_state == 4 and to_state != 4:
                    tier_key, active = "pillbox", False
                elif to_state == 0:
                    active = False
                else:
                    active = True
            elif to_state is not None:
                # 其它机制（如 shellCalibration）没有 0/2/4 语义：0 = 未生效，非 0 = 生效。
                active = to_state != 0
            elif mech == "shellCalibration" and active is None:
                # mod 若只带状态机原值 ``state``（0 / 2）也认：同样只做状态陈述。
                state_value = _as_count(payload.get("state"))
                if state_value is not None:
                    active = state_value != 0
            if active is not None:
                on_tier, off_tier = MECH_SWITCH_TIERS[tier_key]
                self._rendered_tier["mode_switched"] = "mech"
                return self._say("mode_switched", on_tier if active else off_tier)
        self._rendered_tier["mode_switched"] = ""
        return _render_mode_switched(payload, book=self._phrases)

    # ------------------------------------------- v2.60 助推回执（mech_boost）
    def _render_mech_boost(self, payload: dict[str, Any]) -> str | None:
        """``mech_boost`` → 一句机制回执；**认不出来一个字都不说**（只留真实原因）。

        判据顺序（前一条命中就返回 ``None``，原因写进 ``_mech_boost_reason`` 供
        ``_no_text_reason`` 打日志 —— 日志里永远是真实闸门名，不是含糊的 ``no_text``）：

        1. ``mech_switch_enabled`` 关掉 → ``mech_switch_off``（复用 v2.20 的机制开关，
           ⛔ 不新增配置键：玩家把"机制回执"关了就不该再听见助推）；
        2. ``mech`` 不在 :data:`MECH_BOOST_TIERS`（``rocket`` / ``nitro_charge``）→
           ``unknown_mech(...)`` —— 别的车种一律**静默**，⛔ 不许拿车名硬套；
        3. ``state`` 不是 ``"on"``/``"off"`` → ``bad_state(...)``；
        4. 距上一次**说出口**不足 :data:`MECH_BOOST_JITTER_S`（1.5 s）→ ``jitter(...)`` ——
           **这是唯一的间隔闸**；玩家每次按键都是独立意图，超过 1.5 s 的**同向状态**
           （两次 ``on`` / 两次 ``off``）**不再按 same_state 丢弃**（v2.68 修
           BZ-75 第 2~6 次助推零播报；#29.47 B1）；
        5. 这一句本局已经说过 → ``repeated_text``（同一局同样文本不重复说）。

        ⛔ 不再按"状态没变"去重：限次火箭每次按键扣一次 ``uses_left``，文本本来就不同；
        同向的第二次按键是**又一次独立使用**，吞掉就是"按了没反应"。密度仍由 1.5 s
        抖动窗 + 本局同文本去重 + 全局 ``min_gap_s`` 三层管着。

        车种语义（⛔ 两支不许混，见 ``config_mech`` 的同名长注释）：
        ``rocket`` 是**限次、不可关**（BZ-75）：``on`` 有 ``uses_left`` 就说「还剩 N 次」，
        ``off`` 只能读成"结束了"；``nitro_charge`` 是**可充能、可开关**（BZ-79）：
        ``on``/``off`` 照实说"开了/收了".

        ``uses_left`` 只认 ``int`` 且 ``>= 0``（``bool`` 是 int 的子类，显式排除）；
        ``None``/缺失/脏值一律**不提次数**，⛔ 绝不拿 0 顶替。
        """
        self._mech_boost_reason = None
        if not self.mech_switch_enabled:
            self._mech_boost_reason = "mech_switch_off"
            return None
        raw_mech = payload.get("mech")
        mech = raw_mech.strip().lower() if isinstance(raw_mech, str) else ""
        if mech not in MECH_BOOST_TIERS:
            self._mech_boost_reason = f"unknown_mech({mech or '?'})"
            return None
        raw_state = payload.get("state")
        state = raw_state.strip().lower() if isinstance(raw_state, str) else ""
        if state not in MECH_BOOST_STATES:
            self._mech_boost_reason = f"bad_state({state or '?'})"
            return None
        now = self._now
        if self._mech_boost_at is not None:
            elapsed = now - self._mech_boost_at
            if elapsed < MECH_BOOST_JITTER_S:
                self._mech_boost_reason = f"jitter(剩{MECH_BOOST_JITTER_S - elapsed:.1f}s)"
                return None
        on_tier, uses_tier, off_tier = MECH_BOOST_TIERS[mech]
        tier = on_tier
        fields: dict[str, Any] = {}
        if state == MECH_BOOST_STATE_OFF:
            tier = off_tier
        elif uses_tier is not None:
            uses = payload.get("uses_left")
            if isinstance(uses, int) and not isinstance(uses, bool) and uses >= 0:
                tier = uses_tier
                fields["uses"] = uses
        text = self._say(MECH_BOOST_EVENT_ID, tier, **fields)
        if text is None:
            self._mech_boost_reason = f"no_line({tier})"
            return None
        if text in self._mech_boost_texts:
            self._mech_boost_reason = "repeated_text"
            return None
        self._rendered_tier[MECH_BOOST_EVENT_ID] = tier
        return text

    # ------------------------------------------- v2.70 引信换弹（you_fuze）
    def _render_fuze(self, payload: dict[str, Any]) -> str | None:
        """``you_fuze`` → 两句之一；表外 kind 静默，说满 6 句封顶（只留真实原因）。

        判据顺序（前一条命中就返回 ``None``，原因写进 ``_fuze_reason`` 供
        ``_no_text_reason`` 打日志 —— 日志里是真实闸门名，不是含糊的 ``no_text``）：

        1. ``kind`` 不是 ``damage`` / ``pen``（缺键 / 别的字符串 / 数字 / 布尔）→
           ``unknown_kind(...)``：**不播、不报错**（规格 #1），只留一行 drop；
        2. 本局已经说满 :data:`FUZE_MAX_PER_BATTLE`（6）句 → ``fuze_cap``：静默丢弃，
           整局只打一行 ``fuze cap hit``（``_fuze_cap_logged`` 保证只一次）。

        ⛔ ``value`` 一个字节都不读：两句文案都没数字（不解释单位），它也不参与判据。
        计数绑定在**说出口**（``_commit``）—— 被同类冷却 / 间隔 / 预算挡下的候选不烧
        额度（与 v2.55 低效整梭同一口径）。
        """
        self._fuze_reason = None
        kind = payload.get("kind")
        # 严格按规格：只有 ``"damage"`` / ``"pen"`` 两个值认；大小写变体、带空格、
        # 数字、布尔、缺键一律**不播不报错**（⛔ 不做大小写/去空格归一 —— "不是这两个值
        # 就忽略"是产品口径，宽松匹配等于替写端猜）。
        if not isinstance(kind, str) or kind not in FUZE_KINDS:
            self._fuze_reason = f"unknown_kind({kind if isinstance(kind, str) and kind else '?'})"
            return None
        if self._fuze_count >= FUZE_MAX_PER_BATTLE:
            if not self._fuze_cap_logged:
                self._fuze_cap_logged = True
                self._log("fuze cap hit")
            self._fuze_reason = "fuze_cap"
            return None
        self._rendered_tier[FUZE_EVENT_ID] = kind
        return self._say(FUZE_EVENT_ID, kind)

    # ------------------------------------- v2.71 校炮系统（you_shell_params）
    def _render_shell_params(self, payload: dict[str, Any]) -> str | None:
        """``you_shell_params`` → 四句之一；表外 ``to`` / 同态静默，说满 6 句封顶。

        判据顺序（前一条命中就返回 ``None``，原因写进 ``_shell_params_reason`` 供
        ``_no_text_reason`` 打日志 —— 日志里是真实闸门名，不是含糊的 ``no_text``）：

        1. ``to`` 不是四个 subtype 之一（缺键 / 空串 / 别的字符串 / 数字 / 布尔）→
           ``unknown_subtype(...)``：**不播、不报错**（规格 #1），只留一行 drop；
        2. ``from == to`` → ``same_subtype``：状态没变，说了等于复读，同样**不播不报错**；
        3. 本局已经说满 :data:`SHELL_PARAMS_MAX_PER_BATTLE`（6）句 → ``shell_params_cap``：
           静默丢弃，整局只打一行 ``shell_params cap hit``（``_shell_params_cap_logged``
           保证只一次）。

        判据顺序把 ① ② 放在封顶之前：``from == to`` 这种"根本不该开口"的事件不许把
        封顶日志打出来（否则日志会指着一句本来就不该说的状态，误导排障）。

        ⛔ 两个 subtype 都**原样比对**：大小写变体、带空格一律不认（规格 #1
        "原样字符串，不要解释"）。⛔ 它们也不进任何台词 —— 只决定说哪一句。
        计数绑定在**说出口**（``_commit``）—— 被同类冷却 / 间隔 / 预算挡下的候选不烧
        额度（与 v2.55 低效整梭、v2.70 引信换弹同一口径）。
        """
        self._shell_params_reason = None
        raw_to = payload.get("to")
        to = raw_to if isinstance(raw_to, str) else ""
        # 严格按规格：只有四个 subtype 认；空串 / 别的字符串 / 数字 / 布尔 / 缺键
        # 一律**不播不报错**（⛔ 不做大小写/去空格归一 —— "其它值就忽略"是产品口径，
        # 宽松匹配等于替写端猜）。
        if to not in SHELL_PARAMS_SUBTYPES:
            self._shell_params_reason = f"unknown_subtype({to or '?'})"
            return None
        raw_from = payload.get("from")
        if isinstance(raw_from, str) and raw_from == to:
            # 状态没变（同一档再按一次 / 写端原样重复投递）→ 忽略，不播不报错。
            self._shell_params_reason = "same_subtype"
            return None
        if self._shell_params_count >= SHELL_PARAMS_MAX_PER_BATTLE:
            if not self._shell_params_cap_logged:
                self._shell_params_cap_logged = True
                self._log("shell_params cap hit")
            self._shell_params_reason = "shell_params_cap"
            return None
        self._rendered_tier[SHELL_PARAMS_EVENT_ID] = to
        return self._say(SHELL_PARAMS_EVENT_ID, to)

    # --------------------------------- v2.72 红外搜索就绪（you_sight_ready）
    def _render_sight_ready(self) -> str | None:
        """``you_sight_ready`` → 那一句；说满 6 句封顶，其余情况照说。

        mod 只在「红外搜索与跟踪系统」**进入可用态**时发一条空 payload（``{}``）：
        ``0→1``（部署完成）/ ``4→1``（冷却结束再就绪），⛔ 不发开始扫描、不发结束。
        所以这一条**没有任何判据**——无条件说这一句；唯一会把它咽回去的是每局额度：

        * 本局已经说满 :data:`SIGHT_READY_MAX_PER_BATTLE`（6）句 → ``sight_ready_cap``：
          静默丢弃，整局只打一行 ``sight_ready cap hit``（``_sight_ready_cap_logged``
          保证只一次）。

        原因写进 ``_sight_ready_reason`` 供 ``_no_text_reason`` 打日志 —— 日志里是真实
        闸门名，不是含糊的 ``no_text``。计数绑定在**说出口**（``_commit``）—— 被同类
        冷却 / info 空闲闸 / 话术预算挡下的候选不烧额度（同 v2.55 / v2.70 / v2.71 口径）。

        ⛔ payload 一个键都不读：空 ``{}`` 是协议形状，不是"读不到的状态"；⛔ 不因为
        缺字段而闭嘴（也没有可缺的字段）。
        """
        self._sight_ready_reason = None
        if self._sight_ready_count >= SIGHT_READY_MAX_PER_BATTLE:
            if not self._sight_ready_cap_logged:
                self._sight_ready_cap_logged = True
                self._log("sight_ready cap hit")
            self._sight_ready_reason = "sight_ready_cap"
            return None
        return self._say(SIGHT_READY_EVENT_ID)

    def _block_reason(self, now: float) -> str:
        """warning 被拦下的**真实**原因（间隔 / 队列还有话）。"""
        if not self._gap_ready(now):
            return f"gap(剩{self._gap_wait(now):.1f}s)"
        return f"queue_not_empty(n={len(self._queue)})"

    def _info_block_reason(self, now: float) -> str:
        """info 被拦下的**真实**原因（空闲闸 / 间隔 / 队列）。"""
        if not self._idle_ready(now):
            # ⚠️ 不能写 ``self._last_spoken_at or now``：0.0 是合法时刻，会被当成 None。
            spoken_at = self._last_spoken_at if self._last_spoken_at is not None else now
            wait = max(0.0, self.idle_fill_s - (now - spoken_at))
            return f"idle_fill(剩{wait:.1f}s)"
        return self._block_reason(now)

    def _idle_ready(self, now: float) -> bool:
        """info 档的"空闲填空"闸：距上一句话至少 ``idle_fill_s`` 秒。

        从没说过话（``_last_spoken_at is None``）= 空闲无限长 → 放行。
        ``idle_fill_s=0.0``（构造默认）时这个闸恒真，等于"不传就不管闲"。
        """
        if self._last_spoken_at is None:
            return True
        return now - self._last_spoken_at >= self.idle_fill_s

    # ------------------------------------------------- v2.18 / C8 话术预算
    def _budget_allows(
        self,
        level: str,
        now: float,
        *,
        exempt_window: bool = False,
        free: bool = False,
    ) -> bool:
        """这一档还能不能说（单局总量 + 滑动窗）。

        * 单局总量用完 → 一律不许（**含 critical**：产品口径是"一局最多 N 句"，
          被丢的那句会在日志里留 ``reason=speech_budget(...)``，不是无声消失）。
        * 滑动窗：``critical`` **不受限**（阵亡/结算不许被"话太密"压掉），但照样计入总量。
        * v2.36：``free``（单发 you_shot）**完全不占池子** —— 不查窗、不记账；
          ``exempt_window``（整梭结果）**只免窗闸**，单局总量照旧。
        """
        if self.speech_budget_per_battle > 0 and self._budget_used >= self.speech_budget_per_battle:
            return False
        if free:
            return True
        if self.speech_burst_max > 0 and level != LEVEL_CRITICAL and not exempt_window:
            return self._burst_used(now) < self.speech_burst_max
        return True

    def _burst_used(self, now: float) -> int:
        """最近一个滑动窗内说出口几句（队列很短，逐个比较就够）。"""
        window_start = now - SPEECH_BURST_WINDOW_S
        return sum(1 for moment in self._speak_times if moment > window_start)

    def _budget_reason(self, level: str, now: float) -> str:
        """→ 真实的丢弃原因（日志用，不许写"未知"）。"""
        if self.speech_budget_per_battle > 0 and self._budget_used >= self.speech_budget_per_battle:
            return f"speech_budget(used={self._budget_used}/{self.speech_budget_per_battle})"
        return f"speech_burst(n={self._burst_used(now)}/{self.speech_burst_max},窗{SPEECH_BURST_WINDOW_S:.0f}s)"

    def _budget_record(self, now: float, *, free: bool = False) -> None:
        """记一句"说出去了"（单局总量 +1、滑动窗加一个时间点、顺手清窗外的）。

        ``free=True``（v2.36 的单发 you_shot）**一个字都不记**：它不占池子，也就不该
        把后面的整梭挤出去。
        """
        if free:
            return
        self._budget_used += 1
        self._speak_times.append(now)
        window_start = now - SPEECH_BURST_WINDOW_S
        while self._speak_times and self._speak_times[0] <= window_start:
            self._speak_times.popleft()

    # ------------------------------------------- v2.18 / C2~C3 战绩账本与关怀
    def _note_history(self, fresh: list[dict[str, Any]], frame: Frame, now: float) -> None:
        """账本只在 ``battle_start`` / ``battle_end`` 两帧碰盘（**绝不每 tick 读**）。

        * ``battle_start``：读一次，缓存到 ``_history_rows``（供本局参考；这一版只打日志，
          为 C7「开场人格化」留好数据，不新增播报）。
        * ``battle_end``：先读一次（分档要用**本局之前**的均伤）→ 追加本局（按 seq 去重，
          一局绝不允许写两行）→ 算连败/连胜。

        ⚠️ **复盘分档不依赖账本**（C1 的五档里只有"高于历史均伤"那一档需要它）：
        所以 ``_recap_ctx`` 在 ``history is None`` 时也照算 —— 否则关掉账本会顺手把
        "赢得很猛/搭进去一条命/输得太快"三档一起关掉，那越权了（那是 ``recap_enabled`` 的事）。
        """
        ids = {str(event.get("id")) for event in fresh}
        if "battle_start" in ids:
            # v2.19 / C7：开场人格化只用 C2 账本，不新增任何数据源。
            # 账本关着 / 读不到 / 坏了 → ``_start_ctx`` 留空，``_render`` 退回通用开场句。
            self._history_rows = self._history_read() if self.history is not None else []
            self._start_ctx = self._battle_start_context(frame, now)
            self._log(
                "history load n=%d reason=battle_start ctx=%s",
                len(self._history_rows),
                "none" if not self._start_ctx else "ok",
            )
        end = next((event for event in fresh if str(event.get("id")) == "battle_end"), None)
        if end is None:
            return

        rows = self._history_read()      # history=None → 空表（= 没有历史）
        payload = end.get("payload") if isinstance(end.get("payload"), dict) else {}
        battle = self._battle_from_frame(frame, payload, now)
        self._recap_ctx = {
            "tier": _recap_tier(battle, vehicle_average_damage(rows, battle.vehicle)),
            "care": self._streak_care(rows, battle, now),
        }
        if self.history is not None:
            self._append_history(battle, end)
        if self.speech_budget_per_battle > 0:
            # 每局结束一行统计（只在 debug_log 开时打，`_log` 自己会挡）。
            self._log("speech budget: used=%d dropped=%d", self._budget_used, self._budget_dropped)

    def _history_read(self) -> list[Battle]:
        """读账本；任何异常都当成"没有历史"（相关话术整句不出现，绝不猜）。"""
        try:
            return list(self.history.recent()) if self.history is not None else []
        except Exception:  # pragma: no cover - History 自己已经吞了，这里再兜一层
            return []

    def _start_vehicle(self, frame: Frame) -> str | None:
        """这一帧的车名：**当帧优先**，读不到退回本局见过的缓存（v2.61）。

        两边都空 → ``None``（⛔ 不许拿占位串或上一台车顶替）。
        结算帧/开场帧读不到自己的车是常态（客户端那时候没有车实体），退回缓存是
        唯一能让"按车计数"和"账本记车名"真正成立的办法。
        """
        return _own_vehicle(frame) or self._own_vehicle_seen

    def _battle_start_context(self, frame: Frame, now: float) -> dict[str, Any]:
        """C7 开场人格化的判据（**只用账本 + 本帧自己的车**）。

        * ``today``：今天（**本地 08:00 日界**，见 :func:`_session_day`）+ 本局 = 第几局；
        * ``battles`` / ``avg``：同一台车的历史局数与均伤（只统计有 ``dmg`` 的局）；
        * ``today_vehicle``（v2.61）：**今天**、**同一台车**已经打完的局数（**不含本局**，
          没有就是 0）—— 用来区分"头一回开"和"第 K 次"；
        * ``vehicle_times``（v2.61）：``today_vehicle + 1``（含本局，念"第 K 次"用）。

        账本为空 / 行全坏 / 时间戳读不出来 → ``{}``（调用方退回通用开场句）。
        ⛔ 绝不拿 0 或别的字段顶：没有可信历史就不提历史；``today_vehicle`` 只在
        ``vehicle`` 读得到时才给（车名都没有，"按车计数"就是猜）。
        """
        if not self.battle_start_persona_enabled or not self._history_rows:
            return {}
        try:
            today = _session_day(now)
        except (OverflowError, OSError, ValueError):
            return {}
        today_count = 1
        for row in self._history_rows:
            if _same_local_day(row.ts, today):
                today_count += 1
        vehicle = self._start_vehicle(frame)
        context: dict[str, Any] = {"today": today_count, "vehicle": vehicle}
        if vehicle:
            samples = [row for row in self._history_rows if row.vehicle == vehicle]
            damages = [row.dmg for row in samples if row.dmg is not None]
            context["battles"] = len(samples)
            context["avg"] = int(round(sum(damages) / len(damages))) if damages else None
            today_vehicle = sum(1 for row in samples if _same_local_day(row.ts, today))
            context["today_vehicle"] = today_vehicle
            context["vehicle_times"] = today_vehicle + 1
        return context

    def _append_history(self, battle: Battle, event: dict[str, Any]) -> None:
        """追加本局账目（**按事件 seq 去重**：同一局绝不允许写两行）。"""
        if self.history is None:
            return
        seq = event.get("seq")
        key = (self._arena or "", seq if isinstance(seq, int) and not isinstance(seq, bool) else None)
        if self._history_written_key == key:
            return
        self._history_written_key = key
        try:
            written = self.history.append(battle)
        except Exception:  # pragma: no cover - 账本失败绝不影响播报
            written = False
        self._log("history append result=%s ok=%s", battle.result, written)

    def _battle_from_frame(self, frame: Frame, payload: dict[str, Any], now: float) -> Battle:
        """这一帧的结算数据 → 一行账目 / 复盘分档的输入。

        **来源单一化**（v1.30 的老规矩，别在这里破）：``state.result`` 优先、payload 兜底，
        且**每一格都按同一顺位取** —— 不允许"胜负来自 state、击杀来自 payload"这种半掺，
        否则分档用的数字和念出来的数字会对不上（``test_state_result_wins_over_a_contradicting_payload``）。
        ``battle_seconds`` 只有 payload 有（面板的 ``result`` 里没有这个键）。
        """
        result = frame.result if isinstance(frame.result, dict) else {}
        arena = frame.arena if isinstance(frame.arena, dict) else {}
        outcome, _ = _resolve_outcome(result, payload)
        kills = _as_count(result.get("kills"))
        if kills is None:
            kills = _as_count(payload.get("kills"))
        dmg = _as_count(result.get("damage"))
        if dmg is None:
            dmg = _as_count(payload.get("dmg_dealt_total"))
        deaths = _as_count(result.get("deaths"))
        if deaths is None:
            deaths = _as_count(payload.get("deaths"))
        map_name = arena.get("map") if isinstance(arena.get("map"), str) else None
        return Battle(
            ts=float(now),
            map=map_name,
            # v2.61：当帧读不到就退回**本局见过的**车名（结算帧天然读不到）。
            # 两边都空 → 仍然是 None（⛔ 不许编一个占位车名）。
            vehicle=self._start_vehicle(frame),
            mode_kind=frame.mode_kind,
            result=outcome,
            kills=kills,
            dmg=dmg,
            deaths=deaths if deaths is not None else 0,
            seconds=_as_count(payload.get("battle_seconds")),
        )

    def _streak_care(self, rows: list[Battle], battle: Battle, now: float) -> str | None:
        """连败 / 连胜关怀（v2.18 / C3）→ 话术档位名，或 ``None``。

        三个条件缺一不可：最近 3 局（含本局）结果**完全相同且只能是 win/lose**、
        本局还没用过（``_care_used``）、同类 30 分钟内没说过（``_streak_last_at``）。
        含 ``draw``/``unknown`` 的历史一律不触发（判不清就别提）。
        """
        if battle.result not in ("win", "lose") or self._care_used:
            return None
        history_tail = last_results(rows, STREAK_LEN - 1)
        chain = [*history_tail, battle.result]
        if len(chain) < STREAK_LEN or any(item != battle.result for item in chain):
            return None
        tier = "care_win" if battle.result == "win" else "care_lose"
        last = self._streak_last_at.get(tier)
        if last is not None and now - last < STREAK_COOLDOWN_S:
            return None
        self._care_used = True
        self._streak_last_at[tier] = now
        return tier

    def _numbers_should_speak(self, tier: str, now: float) -> bool:
        """人数差档位该不该报（v1.30 / US-005 的防抖）。

        规则只有三条，其余一律"不说"：

        1. 本局第一次拿到档位（``_numbers_tier is None``）→ **只建基线**，不出声
           （和 ``enemy_low`` / ``team_behind`` 的"换局首帧只建基线"同一条规矩：
           接手的局面不是"刚发生的事"）；
        2. 档位没变 → 重复，不说（这是最主要的"少说"来源：一直 13v3 不吭声）；
        3. 档位变了：距上次**报出去**不足 ``NUMBERS_MIN_GAP_S``（3 秒）→ 压掉，
           **除非**是优势↔劣势的关键翻转（局面反转必须立刻说）。

        被压掉的变化**不吞档位**：``_numbers_tier`` 只在真的报出去时推进，
        所以抖动过去之后，下一次比较仍然对着"最后说出口的那一档"。
        """
        if tier == self._numbers_tier:
            return False
        if self._numbers_tier is None:
            self._numbers_tier = tier
            return False
        if self._numbers_at is not None and now - self._numbers_at < NUMBERS_MIN_GAP_S:
            return _numbers_flip(self._numbers_tier, tier)
        return True

    def _commit(self, event_id: str, now: float, text: str | None = None) -> None:
        """记下"这句话说出去了"，供间隔/冷却判断使用。

        ⚠️ 正常路径请走 :meth:`_announce`（它在这里之外还要更新 ``last_cue``）。
        直接调本方法只用于"没文本、只记账"的场合（例如用例手工铺时间线）。
        """
        self._last_spoken_at = now
        self._last_type_at[event_id] = now
        # ---- v2.28：阵亡说出口 → 开一个静默窗（``death_quiet_s`` 秒）----
        # 只在**真说出口**时开（本方法就是"记账 = 说出去了"），被挡下/被顶掉的不开。
        if event_id == "you_died" and self.death_quiet_s > 0.0:
            self._death_quiet_until = now + self.death_quiet_s
        # "局内说了几次"：多句变体的轮换种子（换局归零，见 ``_clear_derived``）。
        self._said_counts[event_id] = self._said_counts.get(event_id, 0) + 1
        if event_id == "idle_company":
            # 二阶静默（v2.18 / C4）：**说出口**才算用掉那一局一次的机会（没说出来还会重试）。
            self._deep_used = True
        if event_id == "you_damaged" and text is not None:
            self._last_damage_text = text
        # v2.20：渲染时记的档位在这里一次性取走（断带 / 机制 / C5 / C6 共用）。
        tier = self._rendered_tier.pop(event_id, None)

        # v2.64：翻转豁免的每局额度**只在真说出口时**扣（被预算/队列顶掉的不算）。
        if event_id == "team_numbers" and tier == "numbers_flip":
            self._numbers_flip_count += 1
        # ---- v2.55：低效整梭档的每局额度**只在说出口时**扣 ----
        # （候选只活一帧，被预算/同档顶掉的不许烧额度；与 ``_empty_clip_count`` 的
        #   "渲染即计数"故意不同 —— 派单 #2.4 明确要求绑在"说出口"上。）
        if tier in ("clip_low_pen", "clip_low_hit"):
            self._clip_low_eff_count += 1
        elif tier == "auto_all_ricochet":
            self._auto_ricochet_count += 1
        # ---- v2.20 / P3：断带话术单独计数（15 秒 ≤2）；不占 C5 的 8 句额度 ----
        if event_id == "you_hit" and tier in TRACK_BREAK_TIER_SET:
            self._track_line_times.append(now)
        # ---- v2.19 / C5：受击话术自己记账（单局 8 句 / 15 秒冷却 / 合并锁）----
        elif self.hit_reaction_enabled and event_id in HIT_REACTION_EVENT_IDS:
            self._hit_lines_used += 1
            self._last_hit_line_at = now
            if tier == "swarm":
                self._hit_merged_at = now
        # ---- v2.20 / P3：机制话术（开场 + 切换）单局 ≤6 句 ----
        if tier == "mech":
            self._mech_lines_used += 1
        # ---- v2.22 / M1：受击方位档（"同档 8 秒内只一次"的状态只在说出口时推进）----
        if event_id == "you_hit" and isinstance(tier, str) and tier.startswith(HIT_DIRECTION_TIER_PREFIX):
            self._last_hit_dir_band = tier[len(HIT_DIRECTION_TIER_PREFIX):]
            self._last_hit_dir_at = now
        # "每局上限"在这里记账（v2.4）：额度要绑在**说出口**上，而不是"检测到"那一刻。
        # 检测到就扣额度的话，一句被排队覆盖/过期就整局哑了（hp_critical 踩过）。
        if event_id == "enemy_low":
            self._enemy_low_count += 1
        elif event_id == "time_low":
            self._time_low_count += 1
            # 说出口才算"这一局用掉了"。锁一旦合上，剩余时间再怎么变长（加时/换阶段）
            # 都不许把它掰回来 —— 只有换局（``_clear_derived``）能重置。
            self._time_low_locked = True
        elif event_id == COUNTDOWN_EVENT_ID:
            # v2.23 / M3：额度绑在**说出口**上（被顶掉的那一档下一帧还能补），
            # 档位名从渲染时记下的 ``_rendered_tier`` 取（``_commit`` 已弹出）。
            self._countdown_count += 1
            if tier in COUNTDOWN_TIER_SET:
                self._countdown_tiers_used.add(tier)
        elif event_id == "team_behind":
            self._behind_count += 1
            self._behind_active = True       # 边沿到此才算被消费（让位过的不算）
            # v2.19 / C6：每档一局一次 —— 同样绑在“说出口”上（让位过的不算用过）。
            if tier in TEAM_BEHIND_TIERS:
                self._behind_tiers_used.add(tier)
                self._behind_tier = tier
        elif event_id == RELOAD_DETAIL_EVENT_ID:
            # v2.30：单局句数上限已取消 —— 这里只留统计/诊断，不参与任何拦截。
            # 八档共用一条冷却：真说出口才刷新"最后一句"的时刻与档位；被别的句子
            # 顶掉的不算（下一轮同样的边沿还能说），插队说出的那一句同样刷新。
            self._reload_lines_used += 1
            self._reload_last_at = now
            self._reload_last_tier = tier
            # v2.46：``shell_swap`` 另外记一笔专属窗（20 秒），只由**真说出口**的那一句刷新。
            if tier == RELOAD_DETAIL_TIER_SWAP:
                self._reload_swap_last_at = now
            # v2.50：快装换弹种记到**自己**那本账上（两者互不刷新，互不遮挡）。
            elif tier == RELOAD_DETAIL_TIER_SWAP_QUICK:
                self._reload_swap_quick_last_at = now
        elif event_id == MECH_BOOST_EVENT_ID:
            # v2.60：抖动窗 / 状态去重 / 同文本去重**都绑在说出口**上 —— 候选只活一帧，
            # 被同档顶掉或被间隔拦下的那条不许推进任何状态（否则下一帧同样的按法
            # 会被"刚才说过了"假吞噬）。``tier`` 从渲染时记下的 ``_rendered_tier`` 取。
            self._mech_boost_at = now
            if isinstance(tier, str):
                self._mech_boost_state = (
                    MECH_BOOST_STATE_ON if tier in MECH_BOOST_ON_TIERS else MECH_BOOST_STATE_OFF
                )
            if text is not None:
                self._mech_boost_texts.add(text)
        # ---- v2.70：引信换弹的每局 6 句额度**只在说出口时**推进 ----
        # 候选只活一帧：被同类冷却 / 间隔 / 预算挡下的那条不许烧额度（同 v2.55 口径）。
        if event_id == FUZE_EVENT_ID:
            self._fuze_count += 1
        # ---- v2.71：校炮系统的每局 6 句额度同样**只在说出口时**推进 ----
        # 四个 subtype 共用一个额度；被同类冷却 / 间隔 / 预算挡下的候选不烧额度。
        if event_id == SHELL_PARAMS_EVENT_ID:
            self._shell_params_count += 1
        # ---- v2.72：红外搜索就绪的每局 6 句额度同样**只在说出口时**推进 ----
        # 候选只活一帧：被同类冷却 / 空闲闸 / 预算挡下的那条不许烧额度。
        if event_id == SIGHT_READY_EVENT_ID:
            self._sight_ready_count += 1

    # ----------------------------------------------------------- 排队（v2.4）
    def _refund(self, event_id: str) -> None:
        """没说出来就别记账：把自己的"每局一次"额度还回去。

        ``hp_critical`` 的额度在 ``_derive`` 触发那一刻就划掉了；如果这句话
        被排队覆盖/过期/换局清掉，等于整局再也不会响 —— 所以扔掉时补一次。
        """
        if event_id in QUOTA_EVENT_IDS:
            self._hp_armed = True

    def _enqueue(
        self,
        event_id: str,
        text: str,
        now: float,
        *,
        force: bool = False,
        exempt_window: bool = False,
    ) -> None:
        """间隔没到就把这句塞进队列；不排队的 id 直接丢（它们会反复出现）。

        ``force=True``（v2.12 / US-003）无视 ``DEFERRABLE``：关掉打断时 critical 档
        必须照样进队列 —— 那几条事件只活一帧，丢了就永远没有第二次机会。
        ``exempt_window=True``（v2.36）把"整梭免 30 秒窗闸"的标记一起存进队列。
        """
        if not force and event_id not in DEFERRABLE:
            return
        # 预算检查**不在这里**：``observe`` 已经在挑赢家之前把超预算的档位摘掉了
        # （``_budget_allows``），队列补说的那句由 ``_announce`` 再拦一次 —— 同一个
        # 判定不做第三遍，否则日志会把一句话丢两次。
        if event_id in LATEST_WINS:
            self._discard(event_id)  # 同类只留最新，别让队列里躺着两句旧数字
        self._queue.append((event_id, text, now + self.pending_ttl_s, bool(exempt_window)))
        while len(self._queue) > self._pending_max:
            dropped_id, _dropped_text, _expires, _exempt = self._queue.popleft()
            self._refund(dropped_id)
            self._log_drop(dropped_id, "queue_full")
        self._log("enqueue %s ttl=%.1f len=%d", event_id, self.pending_ttl_s, len(self._queue))

    def _discard(self, event_id: str, *, reason: str = "latest_wins") -> None:
        """扔掉排队里所有同 id 的句子（没说出来 → 额度还回去）。

        ``reason`` 默认 ``latest_wins``（老行为，字节级不变）；v2.52 起齐射出口时
        会用 ``reason=you_salvo`` 作废队列里那句旧的 ``mode_switched`` —— 日志里
        "谁把谁挤掉了"必须能直接看出来。
        """
        kept = [item for item in self._queue if item[0] != event_id]
        if len(kept) == len(self._queue):
            return
        self._queue.clear()
        self._queue.extend(kept)
        self._refund(event_id)
        self._log("discard %s reason=%s", event_id, reason)

    def _clear_queue(self, *, reason: str) -> None:
        """清空队列（换局/重启/生死翻篇）；没说出来的一律还额度。

        ``reason`` 是**必填**的真实来由（``gap_bypass`` / ``arena_reset`` / ``restart`` /
        ``prime``）：日志里"队列为什么被清了"必须能直接看出来。
        """
        count = len(self._queue)
        while self._queue:
            dropped_id, _dropped_text, _expires, _exempt = self._queue.popleft()
            self._refund(dropped_id)
        if count:
            self._log("clear_queue n=%d reason=%s", count, reason)

    def _purge_expired(self, now: float) -> None:
        """过了时效的排队直接扔 —— 旧消息没价值（数字类的更没价值）。"""
        for item in tuple(self._queue):
            if item[2] <= now:
                self._queue.remove(item)
                self._refund(item[0])
                self._log("expire %s", item[0])

    def _queued_ready(self, now: float) -> int | None:
        """挑一条现在能说的排队句子：同类冷却已过 + 档位高者先（同档看 PRIORITY、再取最早）。

        排序键是 ``(档位数值, 档内 PRIORITY)`` 的元组，不是单个数字（v2.12 / US-003）：
        队列里同时躺着 critical 和 warning 时，先补说急的那档 —— 单看 ``PRIORITY``
        会出现"warning 的 30 压过 critical 的 40"这种跨档错比（其实数字不可比）。
        """
        best_index: int | None = None
        best_rank: tuple[int, int] | None = None
        for index, (event_id, _text, _expires, _exempt) in enumerate(self._queue):
            if not self._type_ready(event_id, now):
                continue
            level = self._level_of(event_id)
            rank = (LEVEL_PRIORITY[level], PRIORITY.get(event_id, DEFAULT_PRIORITY))
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best_index = index
        return best_index

    def _take(self, index: int, now: float) -> str:
        """把队列里第 ``index`` 条说出来（并记账 + 更新 ``last_cue``）。"""
        event_id, text, _expires, exempt_window = self._queue[index]
        del self._queue[index]
        return self._announce(event_id, now, text, exempt_window=exempt_window)

    # --------------------------------------------------------------- 派生层
    def _clear_derived(self) -> None:
        """换局/启动：派生状态一律回到"没有基线"。

        基线留着比清掉更危险 —— 上一局的队伍计数/血量拿来跟这一局比，会当场喊
        "一口气干掉 12 个"。清空之后第一帧只建基线、不出声。
        """
        self._prev_reload = None
        self._prev_health = None
        self._prev_fires = None
        self._prev_enemy_alive = None
        self._prev_ally_alive = None
        self._hp_armed = True
        self._hit_samples.clear()
        self._suppressed_count = 0
        self._suppress_diag = None
        # ---- 整局层面提醒的额度（v2.4）：按"说出口"计数，换局归零 ----
        self._enemy_low_count = 0
        self._time_low_count = 0
        # 换局才把"时间告急"重新上膛（v2.10 / B5）：上一局说过、或者加时过，
        # 都不许把锁带进新一局（这里是**唯一**解锁点）。
        self._time_low_locked = False
        # v2.23 / M3：倒计时那条链的账本同样只在换局/启动时清零（规格 B4 / I）。
        self._countdown_locked = False
        self._countdown_prev = None
        self._countdown_band = None
        self._countdown_tiers_used.clear()
        self._countdown_count = 0
        self._time_src = None
        self._behind_count = 0
        # 阵亡身份（``deaths``）属于局内状态：换局/重启后第一个 ``deaths`` 必须重新算一次。
        self._last_death_count = None
        # 落后提醒是**边沿**：None = 还没有基线（换局后第一帧、启动 prime 之前）。
        self._behind_active: bool | None = None
        # 人数差档位（v1.30 / US-005）：换局一律回到"没有基线"，新局首帧只建基线。
        self._numbers_tier = None
        self._numbers_at = None
        # v2.64：翻转豁免 —— `_numbers_flip_pending` 是**单帧一次性**旗标（每帧开头清），
        # `_numbers_flip_count` 是每局额度（只在真说出口时 +1，换局归零）。
        self._numbers_flip_pending = False
        self._numbers_flip_count = 0
        self._derived_seen.clear()
        # 话术变体的轮换种子是"局内次数"，同样属于局内状态。
        self._said_counts.clear()
        # ---- v2.18：话术预算 / 二阶静默 / 复盘上下文都是**局内**状态 ----
        self._budget_used = 0
        self._budget_dropped = 0
        self._speak_times.clear()
        self._deep_used = False
        self._deep_try_at = 0.0
        # v2.50：开局冷静期的起点属于**本局**状态 —— 换局必须重新计时。
        self._battle_t0 = None
        self._recap_ctx = {}
        self._care_used = False
        # ⚠️ ``_streak_last_at``（连败/连胜 30 分钟冷却）**故意不在这里清**：它跨局有效，
        # 一局一清的话"30 分钟内第二局不许再提"就成了空话。
        self._history_written_key = None
        # ---- v2.19 / P2：C5 / C6 / C7 的局内状态 ----
        self._hit_burst_times.clear()
        self._hit_lines_used = 0
        self._last_hit_line_at = None
        self._hit_merged_at = None
        self._behind_tier = None
        self._behind_tiers_used.clear()
        self._start_ctx = {}
        self._rendered_tier.clear()
        # v2.20 / P3：断带窗口与机制计数都是局内状态。
        self._track_line_times.clear()
        self._mech_lines_used = 0
        # v2.22 / M1：受击方位档的"同档 8 秒"也是局内状态（换局重新上膛）。
        self._last_hit_dir_band = None
        self._last_hit_dir_at = None
        # ---- v2.25 / M4：换局把装填细分的基线 / 最后一句 / 句数一起归零 ----
        # 基线必须清：上一局的"鼓里还剩几发"拿来跟这一局比，第一帧就会喊"最后一发"。
        self._reload_prev_clip_now = None
        self._reload_prev_clip_size = None
        self._reload_prev_shell = None
        # v2.65：换弹种边沿的补偿窗（弹种变了但 reloading 还晚一帧）
        self._reload_shell_pending = None
        self._reload_prev_reloading = None
        # v2.30：共用冷却的"最后一句"也清零 —— 新一局第一句必须立即可说。
        self._reload_last_at = None
        self._reload_last_tier = None
        # v2.46：换弹种专属冷却也是局内状态 —— 新一局第一句必须立即可说。
        self._reload_swap_last_at = None
        # v2.50：快装换弹种那本账同理（换局清零，新局第一句快装照说）。
        self._reload_swap_quick_last_at = None
        self._reload_lines_used = 0
        self._reload_empty_latched = False
        self._reload_diag = None
        # v2.29：诊断限流表同样换局清零 —— 新一局第一帧的 trace 必须能打出来，
        # 否则"上一局最后 5 秒刚打过"会把新一局的关键一行吃掉。
        self._reload_trace_at.clear()
        self._reload_trace_sig.clear()
        # v2.28：死后静默窗属于**局内**状态（换局 = 新的一局，开场白不该被上一局
        # 的阵亡挡住）。进程重启/prime 走的也是这条路，所以一起清。
        self._death_quiet_until = None
        # v2.69：同 tick 死亡豁免的时间基准也是局内状态。
        self._death_event_ts = None
        # ---- v2.33：伤害 burst 缓存也是局内状态 ----
        # 上一局攒了一半的梭绝不能带进新一局（会合成一句"连中 N 发"的假战果）；
        # 阵亡/结算时那条"打了 X"也已经过时，同样在这里丢掉。
        self._shot_bursts.clear()
        self._shot_done.clear()
        self._shot_diag = None
        # v2.34：累计窗口也是局内状态（换局/prime/重启一律清空）。
        self._clip_window = None
        self._clip_ctx = None
        self._pick_clip_burst = False
        # v2.36：开火序列 + 空梭计数同样是局内状态。
        # ``_fire_seen`` 必须一起清 —— 换局后如果 mod 不再发 ``you_fired``（降级/换车），
        # 新一局要能干净地退回 v2.35 骨架，而不是带着"上局见过"的旗子去吞命中。
        self._fire_seen = False
        self._fire_seq = None
        self._fire_done.clear()
        self._fire_diag = None
        self._empty_clip_count = 0
        # v2.55：低效档额度换局归零（与空梭分级同一生命周期）
        self._clip_low_eff_count = 0
        self._auto_ricochet_count = 0
        self._pick_free = {}
        # v2.60：助推回执的抖动窗 / 状态去重 / 同文本去重都是**局内**状态 ——
        # 新一局第一按必须能说（上一局的"火箭助推开了。"不该让这一局闭嘴）。
        self._mech_boost_state = None
        self._mech_boost_at = None
        self._mech_boost_texts.clear()
        self._mech_boost_reason = None
        # v2.70：引信换弹的每局额度 / 封顶日志锁 / 诊断原因都是**局内**状态 —— 新一局
        # 重新给 6 句额度，上一局的 "fuze cap hit" 不许把这一局也锁死。
        self._fuze_count = 0
        self._fuze_cap_logged = False
        self._fuze_reason = None
        # v2.71：校炮系统的每局额度 / 封顶日志锁 / 诊断原因同样是**局内**状态 ——
        # 新一局重新给 6 句额度，上一局的 "shell_params cap hit" 不许把这一局也锁死。
        self._shell_params_count = 0
        self._shell_params_cap_logged = False
        self._shell_params_reason = None
        # v2.72：红外搜索就绪的每局额度 / 封顶日志锁 / 诊断原因同样是**局内**状态 ——
        # 新一局重新给 6 句额度，上一局的 "sight_ready cap hit" 不许把这一局也锁死。
        self._sight_ready_count = 0
        self._sight_ready_cap_logged = False
        self._sight_ready_reason = None
        # v2.62：过热的基线 / 是否过热过 / 每局额度 / 共用间隔全是**局内**状态。
        self._heat_prev_value = None
        self._heat_prev_overheated = None
        self._heat_overheated_seen = False
        self._heat_peak_value = 0.0
        self._heat_trace_at = None
        self._heat_trace_step = 0
        self._heat_a_count = 0
        self._heat_c_count = 0
        self._heat_last_at = None
        self._heat_c_pending = False
        self._heat_drop_at.clear()

    def _prime_derived(self, frame: Frame) -> None:
        """启动基线：把这一帧的状态字段当成"已经发生过的"，一句话都不说。"""
        self._clear_derived()
        me = frame.me if isinstance(frame.me, dict) else {}
        team = frame.team if isinstance(frame.team, dict) else {}
        self._prev_reload = _as_ratio(me.get("reload_ratio"))
        self._prev_health = _as_ratio(me.get("health_ratio"))
        self._prev_fires = _as_count(me.get("fires"))
        self._prev_enemy_alive = _as_count(team.get("enemy_alive"))
        self._prev_ally_alive = _as_count(team.get("ally_alive"))
        # 启动时就已经"血线告急"：那不是我们看见的"跌破"，先别上膛。
        health = self._prev_health
        self._hp_armed = not (health is not None and 0.0 < health < HP_CRITICAL)
        # 启动/换局那一刻就已经落后 → 记成"已经在落后里"，等**再**恶化才出声。
        # 否则重启/换局后的第一句就是坏消息（MVP-2 B 组的"prime 帧不许说话"）。
        self._behind_active = _team_behind(team)
        # v2.19 / C6：当前档位也算基线（第一帧只接住局面，不评价）。
        self._behind_tier = _team_behind_tier(team) if self.team_behind_tiers_enabled else None
        # 人数差（v1.30 / US-005）：启动那一刻的局面是"接手的"，不是"刚发生的" →
        # 只把当前档位记成基线，一句话都不说（``_numbers_at`` 留 None 表示"没报过"）。
        snapshot = _numbers_snapshot(frame.mode_kind, team)
        self._numbers_tier = None if snapshot is None else snapshot[0]
        self._numbers_at = None
        # v2.25 / M4：启动那一刻鼓里有几发是"我接手时的状态"，不是"刚打掉/刚装满" →
        # 只建边沿基线，一句话都不说（和 ``_prev_reload`` 同一条规矩）。
        self._reload_baseline(me.get("gun"))
        # v2.62：启动那一刻的炮管温度也是"我接手的状态" —— 只建基线、不出声
        # （否则插件一启动就会对着"已经在过热里"的车喊"炮管烫了"）。
        heat = me.get("heat") if isinstance(me.get("heat"), dict) else None
        value = _as_number(heat.get("value")) if heat else None
        maximum = _as_number(heat.get("max")) if heat else None
        if value is not None and maximum is not None and float(maximum) > 0.0:
            raw = heat.get("overheated")
            self._heat_prev_value = float(value)
            self._heat_prev_overheated = (
                raw if isinstance(raw, bool) else float(value) / float(maximum) >= HEAT_OVERHEAT_RATIO
            )
        else:
            self._heat_prev_value = None
            self._heat_prev_overheated = None


















    def _absorb_hits(self, fresh: list[dict[str, Any]], now: float) -> None:
        """把这一帧**新出现**的受击事件记进固定大小的环（suppressed 用）。

        复用 ``_consume`` 的去重结果：同一条事件在滑动窗口里反复出现也只记一次。
        时间基准统一用 observe 的 ``now``（和冷却同一个钟），不掺事件自带的 ts。

        v2.19 / C5：同一个环的 ``_hit_burst_times`` 还用来判"15 秒内挨了 ≥3 次"。
        一炮通常同时送来 ``you_hit`` + ``you_damaged``，所以**一帧最多记一次**
        （按帧计"挨打次数"，不按事件条数），否则同一炮会被数成两下。

        v2.24 / 被夹击判据：受击样本（:attr:`_hit_samples`）**只由 ``you_hit`` 记**
        —— 一次物理受击正好一条 ``you_hit``（``dup`` 闸已先挡掉重复投递），
        而 ``you_damaged`` 可能缺席（跳弹）、也可能晚一帧到，拿它记样本会把同一炮
        数成两次。方向也从 ``you_hit`` 取（协议 #5.1 的 ``yaw_deg``，缺了才用弧度的
        ``yaw`` 换算成度）；``you_damaged`` 的 payload 上**根本没有**方向键，
        一个都不读。帧里同时有这两条时，只算**同一次受击**、只记一条样本。
        """
        frame_hit = False
        has_you_hit = False
        yaw_deg: float | None = None
        direction_read = False
        for event in fresh:
            event_id = event.get("id")
            if event_id not in ("you_hit", "you_damaged"):
                continue
            frame_hit = True
            if event_id == "you_hit":
                has_you_hit = True
                if not direction_read:
                    # 一帧里只认第一条 ``you_hit``（重复投递已由 ``dup`` 闸先挡掉）。
                    direction_read = True
                    yaw_deg = _hit_yaw_deg(event.get("payload"))
        if frame_hit:
            # C5 的"15 秒内 ≥3 次"按**帧**计，两条事件同帧仍只算一次。
            self._hit_burst_times.append(now)
        if has_you_hit:
            self._hit_samples.append((now, yaw_deg, self._prev_health))

    def _emit(self, out: list[dict[str, Any]], event_id: str, frame: Frame, payload: dict[str, Any]) -> None:
        """造一条合成事件。seq 走自己的自增序列，绝不进 ``_max_event_seq``。"""
        if frame.seq is not None:
            key = f"{event_id}@{frame.seq}"
            if key in self._derived_seen:
                return  # 同一帧重复调用（重复帧兜底）只出一次
            self._derived_seen[key] = None
            while len(self._derived_seen) > MAX_DERIVED_SEEN:
                self._derived_seen.popitem(last=False)
        self._derived_seq += 1
        out.append(
            {
                "seq": self._derived_seq,
                "id": event_id,
                "ts": frame.ts,
                "payload": payload,
                "derived": True,
            }
        )









    # ------------------------------------------------------------------ 话术
    def _say(
        self,
        event_id: str,
        tier: str = "default",
        *,
        seed: int | None = None,
        **fields: Any,
    ) -> str | None:
        """取一句台词并填占位符；这一档没有句子 → ``None``（宁可不说，不许编）。

        ``seed`` 决定"同一档里放了几句变体"时挑第几句（``lines[seed % len]``）：
        默认用**局内已说出口次数**（``_commit`` 记账、换局归零），所以同输入同输出、
        可测；个别话术要保住历史行为（低血俏皮话按 ``event.seq`` 轮换），由调用点
        显式把 ``seq`` 传进来。单句档位下 ``seed`` 不影响结果。
        """
        if seed is None:
            seed = self._said_counts.get(event_id, 0)
        return self._phrases.text(event_id, tier, seed=seed, **fields)

    def _render_salvo(self, payload: dict[str, Any]) -> str | None:
        """v2.52：蓄力齐射的一句话（**独立 id ``you_salvo``**）。

        口径（作者 2026-11-21 拍板）：齐射命中 / 齐射空放都要播，短、口语、零数字。

        **v2.57 四档（作者 2026-11-22 拍板）** —— 下面 ①~⑤ 的顺序就是优先级：

        ① ``hit`` 取不到 / 负数 → 沉默（宁可不说，不许把"不知道"念成"打空了"）；
        ② ``pen == 1`` 且（``fired >= 2`` 或 ``hit >= 2``）→ ``pen_partial``
           「齐射2穿1。」= "齐射只穿了一发"。
           ⛔ 为什么要 ``or hit >= 2``：蓄力型真机出现过 ``fired=1 / hit=2``
           （2026-11-21 13:52:52 那条 you_salvo），``fired`` 会漏报成 1，光看 fired 会漏判。
           ⛔ 文案恒念"2穿1"：交出去的 ``fired`` 取 ``max(fired, 2)``（齐射就是两管，
           fired 漏报不许念成"1穿1"）。
        ③ 其余 ``pen >= 1`` → ``pen``「齐射，打穿了。」；
        ④ ``hit >= 1`` 但零穿 → ``hit``「齐射，打中了。」（"打中没打穿" ≠ "打穿"）；
        ⑤ 其余 → ``miss``「齐射打空了。」。

        ``pen`` 缺键（老 mod / 老 payload）按 0 处理，归"打中了"，绝不因少字段而沉默。
        蓄力型（mod v1.62）与模式切换型 twinGun（mod v1.64）都走同一条 ``you_salvo``
        路径：两类车在 mod 侧各自置 ``you_fired.salvo=True``，插件端只认
        ``payload.salvo is True``，所以**四档天然共用**。
        ⛔ 不套整梭的 发/中/穿 三层（salvo 只回一条 `you_fired`，`中 > 发` 天然成立），
        也不借用单发静默那套（单发打飞仍然静默）。
        """
        hits = _as_count(payload.get("hit"))
        if hits is None or hits < 0:
            return None
        pens = _as_count(payload.get("pen"))
        fired = _as_count(payload.get("fired"))
        # ② 齐射只穿了一发：pen == 1，且确认是"两管一起打"（fired / hit 任一 >= 2）。
        if pens == 1 and ((fired is not None and fired >= 2) or hits >= 2):
            return self._say(
                YOU_SALVO_EVENT_ID,
                "pen_partial",
                fired=max(fired or 0, 2),   # 齐射就是两管：fired 漏报也不许念成"1穿1"
                pen=1,
            )
        if pens is not None and pens >= 1:
            return self._say(YOU_SALVO_EVENT_ID, "pen")
        if hits >= 1:
            return self._say(YOU_SALVO_EVENT_ID, "hit")
        return self._say(YOU_SALVO_EVENT_ID, "miss")

    def _render_fire_burst(self, payload: dict[str, Any]) -> str | None:
        """v2.36：开火序列（发 / 中 / 穿）→ 一句整梭话术。

        **计数口径（v2.45，作者 2026-11-15 21:3x：「计数口径必须改」）**::

            发（fired） ⊇ 中（hit） ⊇ 穿（pen）        # 即 0 <= pen <= hit <= fired
            「中」= 命中总数（**含穿透**；打穿的那几发也算中）
            「未穿」= hit − pen（**派生值**，钳在 >= 0）
            「打飞」= fired − hit（模板里本来就不出现这个词）

        payload 的 ``hit`` 已经是命中总数（见 :meth:`_close_fire_sequence`）；本方法里
        凡"原本要未穿数"的内部判据一律用派生值 ``hit_no_pen``，凡**播报给用户看的「中」**
        一律用总数 ``hit``。⛔ 话术模板一个字都没改（``{fired}发{hit}中{pen}穿``），
        改的只是填进去的数 —— LTC II 2026-11-15 21:08:02 那梭（fired=5 / 2 发未穿 /
        3 发穿透 / 653 伤害）旧口径说成「五发二中三穿」，现在必须是
        「**五发五中三穿，653。**」。

        选档规则（BURST_SPEECH.md #6 的四种基本形，模板一律在 ``phrases.json``；
        条件里的"未穿"= ``hit − pen``，**不是**播报里的「中」）：

        ==================================  ==========================================
        情形（内部判据）                     档位 / 话术
        ==================================  ==========================================
        ``穿 == 发``（全穿）                 ``clip_pen`` → ``四穿四，1680。``
        ``未穿 == 0`` 且 ``0 < 穿 < 发``     ``clip_pen_missed`` → ``四发三穿，1230。``
        ``未穿 > 0`` 且 ``穿 > 0``           ``clip_hit_pen`` → ``五发四中一穿，620。``
        ``未穿 > 0`` 且 ``穿 == 0``          ``clip_hit_no_pen`` → ``五发五中零穿，全跳开了……``
        ``未穿 == 0`` 且 ``穿 == 0``         ``clip_empty_1`` / ``clip_empty_2``（P12 分级）
        ==================================  ==========================================

        **出口前的硬不变量**：``穿 ⊆ 中 ⊆ 发`` 不成立（数据端把同一发既算中又算穿、
        或命中数多于开火数）→ **一句都不说**，只留一行
        ``drop you_shot reason=bad_count_invariant(fired=… hit=… pen=… total=…)``
        （见 :func:`_count_invariant_violation` 与 :meth:`_no_text_reason`）。

        单发（``fired == 1``）是退化情形，不套整梭模板：打穿 → ``single``（``打了 420。``）；
        命中未穿 → **不播**（v2.43 产品决定：单发不值得播，留 ``single_hit_no_pen``）；
        打飞 → 同样不播（留 ``single_miss``）—— 单发炮每次打飞都念一句就是噪音，
        P12 说的是"空梭"不是"这一发"。

        ⛔ v2.40：我方"没打穿"只许取**我方键** ``you_shot.shot_blocked``。受击侧的
        ``you_hit.blocked_plain``（「没打穿你。」）是"敌方打我未穿"，一个字都不借过来 ——
        主语一串，作者就会听成"我们没打穿"（2026-11-14 拍板拆键）；v2.43 起单发这一档
        连播都不播了，键仍留在表里（供以后重新启用）。

        空梭分级（P12）：一局第 1 次调侃、第 2 次换陪伴、**第 3 次起闭嘴**。
        ⚠️ 计数在**渲染**这一刻推进（候选只活一帧，被同档顶掉也算一次"这局空梭了"），
        这样同一梭不会被念两遍不同的话。
        """
        fired = _as_count(payload.get("fired"))
        hits = _as_count(payload.get("hit"))        # v2.45：命中总数（含穿透）
        pens = _as_count(payload.get("pen"))
        total = _as_count(payload.get("total"))
        # ---- v2.69：副武器单独降级（no_fire_seq + gun != 0 的合成事件）----
        # 它没有主炮开火序列，不能套 fired/hit/pen 三层；只报这一发的命中/伤害。
        if payload.get("coax_rocket") is True:
            dmg = _as_count(payload.get("total"))
            if dmg is not None and dmg > 0:
                return self._say(YOU_SHOT_EVENT_ID, "coax_rocket", dmg=dmg)
            return self._say(YOU_SHOT_EVENT_ID, "coax_rocket_hit")
        # ---- v2.52：蓄力齐射走**自己**的 id / 档位，不再混进整梭三层 ----
        # 为什么必须放在不变量闸**之前**：齐射两管一起打、写端只回一条 `you_fired`，
        # 所以 `中 > 发` 天然成立（真机 22:20:16 就是 1 条 you_fired + 两管）；
        # 套 `穿 ⊆ 中 ⊆ 发` 会把整句丢掉。这一档只看"有没有命中"。
        # （v2.52 起 salvo 由 ``_flush_fire_bursts`` 直接发成 ``you_salvo`` 事件，
        #   这里保留分支只是兜底：万一有人把 salvo payload 塞进 you_shot。）
        if payload.get("salvo") is True:
            return self._render_salvo(payload)
        # v2.45：发 ⊇ 中 ⊇ 穿 不成立 → 不播；具体 reason 由 ``_no_text_reason`` 落一行。
        if _count_invariant_violation(payload) is not None:
            return None
        if fired is None or fired < 1:
            return None
        # v2.46：小口径机关炮 → **整梭只报总伤害**（「一梭糊了 N。」），不报发数/中/穿。
        # 判据在 ``clip_params.is_autocannon``（发数已由弹夹差修正，这里不再看 fired 上限：
        # Ares 350 发的弹夹本来就超过 ``FIRE_MAX_SHOTS``，拿 64 去卡它等于把它整梭丢掉）。
        # ⛔ 只压"整梭"（fired >= 2）：单发点射仍走下面的单发路径，与小弹夹车一个口径。
        if payload.get("autocannon") is True and fired >= 2:
            # ---- v2.55：机关炮整梭**全跳**单独一档（「一梭全跳了。」）----
            # 现行实现里 `pens == 0` + `total == 0` 会落到 `autocannon_no_damage` **一句都不说**
            # （2026-11-22 01:42:38 Vz.71 实测 fired=43 hit=32 pen=0 total=0 就是全静音）。
            # 判据（派单 #2.2）：pens == 0 且 hits >= 3 且 fired >= AUTO_ALL_RICOCHET_MIN_FIRED(10)。
            # `fired < 10` 的算点射，继续走原规则；`pens >= 1` 的机关炮维持 `clip_auto_total`，
            # 不做"低穿"细分（避免过度设计）。
            if (
                pens is not None
                and pens == 0
                and hits is not None
                and hits >= 3
                and fired >= AUTO_ALL_RICOCHET_MIN_FIRED
            ):
                if self._auto_ricochet_count >= AUTO_ALL_RICOCHET_MAX_PER_BATTLE:
                    return None          # 每局上限；``_no_text_reason`` 落 *_capped
                self._rendered_tier[YOU_SHOT_EVENT_ID] = "auto_all_ricochet"
                return self._say(YOU_SHOT_EVENT_ID, "auto_all_ricochet")
            if total is None or total < 1 or total > YOU_SHOT_MAX_DMG * FIRE_MAX_SHOTS:
                return None
            return self._say(YOU_SHOT_EVENT_ID, "clip_auto_total", total=total)
        if not 1 <= fired <= FIRE_MAX_SHOTS:
            return None
        if hits is None or not 0 <= hits <= fired:
            return None
        if pens is None or not 0 <= pens <= fired:
            return None
        if total is None or not 0 <= total <= YOU_SHOT_MAX_DMG * FIRE_MAX_SHOTS:
            return None
        # v2.45：「未穿」是**派生值**（v2.44 及以前「中」记的就是它）。
        # ⛔ 判据继续按未穿数走，只有播报填的数换成总数；脏数据钳在 >= 0，绝不出负数。
        hit_no_pen = max(0, hits - pens)
        if fired == 1:
            if pens >= 1 and total >= 1:
                return self._say(YOU_SHOT_EVENT_ID, "single", dmg=total)
            if hits >= 1:
                # v2.53（作者 2026-11-22 拍板）：恢复「没打穿他。」—— 但**弹夹/弹鼓车**
                # 在爆发期间静默（一梭几发、逐发念"没打穿"就是噪音，这类车本来就该由
                # 整梭模板说话）。判据只用 payload 里**开梭时定死**的 ``clip_capacity``：
                # 容量 >= 2 静默；容量 == 1 / 缺键 / 脏值 → 照播（单管车、双管车的单发模式）。
                # ⛔ 不用 ``drum`` 标记：运行时 ``autoreloader`` 为真的单管车也会是 drum，
                # 拿它当判据会把"单发该播"的那一类误静音（派单里明令不许）。
                capacity = payload.get("clip_capacity")
                if isinstance(capacity, int) and not isinstance(capacity, bool) and capacity >= 2:
                    return None          # 静默；``_no_text_reason`` 落 single_hit_no_pen_burst
                return self._say(YOU_SHOT_EVENT_ID, "shot_blocked")
            # 打飞（一发没中）仍然静默：``_no_text_reason`` 落 ``single_miss``。
            return None
        spoken_fired = _cn_number(fired)
        if pens <= 0 and hit_no_pen <= 0:
            self._empty_clip_count += 1
            if self._empty_clip_count > EMPTY_CLIP_TIERS:
                return None  # 第三次起闭嘴（P12）
            tier = "clip_empty_1" if self._empty_clip_count == 1 else "clip_empty_2"
            return self._say(YOU_SHOT_EVENT_ID, tier, fired=spoken_fired)
        if pens <= 0:
            # 一枪没穿：``{hit}`` = 命中总数（此时必然等于未穿数，改口径后数值不变）。
            return self._say(
                YOU_SHOT_EVENT_ID,
                "clip_hit_no_pen",
                fired=spoken_fired,
                hit=_cn_number(hits),
            )
        # ---- v2.55：低效整梭单独一档（弹夹/弹鼓车；机关炮在上面的分支已经分流）----
        # 位置严格在 ``pens <= 0`` 之后：全跳/空梭已经有「全跳开了……」「这梭子白打了。」两句，
        # 不许再叠一层（派单 #2.3 第 8 步）。判据是**两个独立信号，任一成立**（#2.1）：
        #   ① 击穿率低：hits >= 3 且 pens*3 <= hits（命中不少、穿得极少，≤1/3）
        #   ② 兑现率低：fired >= 3 且 pens*4 <= fired（开得不少、穿得极少，≤1/4）
        # 分档只看"命中算不算多"：hits*2 >= fired → 跳弹型，否则 → 打飞型。
        # 纯整数运算（不含口径/单发伤害数据，所以只能拿"穿/发"这个无口径代理量当判据）；
        # `shot_hit_in_report=False` 时**整条退回旧话术**（那两句模板里有 {hit}，与"隐藏中数"冲突）。
        # 计数器只在说出口时推进（`_commit` 按 `_rendered_tier` 记账），被顶掉的候选不烧额度。
        if (
            payload.get("autocannon") is not True
            and fired >= 2
            and pens >= 1
            and (hits >= 3 and pens * 3 <= hits or fired >= 3 and pens * 4 <= fired)
            and self.shot_hit_in_report
        ):
            low_tier = "clip_low_pen" if hits * 2 >= fired else "clip_low_hit"
            if low_tier == "clip_low_pen" and pens >= 1:
                # v2.69：「全在跳」只在 pen == 0 时成立。这一档现在只可能在
                # `pens >= 1` 的低穿场景被选中；有穿透却说"全在跳"是说反话 ——
                # 落回下面的中性数字句（`clip_hit_pen` / `clip_pen_missed`）。
                pass
            else:
                if self._clip_low_eff_count >= CLIP_LOW_EFF_MAX_PER_BATTLE:
                    return None          # 每局上限；``_no_text_reason`` 落 clip_low_eff_capped
                self._rendered_tier[YOU_SHOT_EVENT_ID] = low_tier
                return self._say(
                    YOU_SHOT_EVENT_ID,
                    low_tier,
                    fired=spoken_fired,
                    hit=_cn_number(hits),
                    pen=_cn_number(pens),
                    total=total,
                )
        if hit_no_pen <= 0:
            # 命中的全穿了：只说「X穿X」/「X发X穿」，不报"中"（穿了当然都算中）。
            if pens >= fired:
                # 全穿：冻结文本「二穿二，592。」「三穿三，963。」逐字节不变。
                return self._say(
                    YOU_SHOT_EVENT_ID,
                    "clip_pen",
                    fired=spoken_fired,
                    pen=_cn_number(pens),
                    total=total,
                )
            # 有发没中（pens < fired）：把"几发"写出来，避免「四穿三」被听成
            # "第四发怎么了"（v2.43 三层口径）。
            return self._say(
                YOU_SHOT_EVENT_ID,
                "clip_pen_missed",
                fired=spoken_fired,
                pen=_cn_number(pens),
                total=total,
            )
        if not self.shot_hit_in_report:
            # v2.37：配置关掉「中」→ 播报里只留穿（「X发X穿」），"中"这一维**只写日志**。
            # ⛔ 只在"未穿 + 穿同时存在"这一档生效；``clip_hit_no_pen``（零穿）与
            # 空梭分级的口径一个字都不动 —— 那两句没有"穿"可报，藏掉"中"就变成假话。
            # v2.45：判据仍是"有未穿、也有穿"（``hit_no_pen > 0 and pens > 0``）。
            self._log_drop(YOU_SHOT_EVENT_ID, "hit_in_report_off")
            return self._say(
                YOU_SHOT_EVENT_ID,
                "clip_pen_missed",
                fired=spoken_fired,
                pen=_cn_number(pens),
                total=total,
            )
        return self._say(
            YOU_SHOT_EVENT_ID,
            "clip_hit_pen",
            fired=spoken_fired,
            hit=_cn_number(hits),          # v2.45：命中总数（含穿透），模板未改
            pen=_cn_number(pens),
            total=total,
        )

    def _render(self, event: dict[str, Any], frame: Frame) -> str | None:
        event_id = str(event.get("id"))
        payload = _allowed_payload(event.get("payload"))
        now = self._now

        if event_id == "battle_start":
            # 优先用 me.vehicle_name（写端取的是客户端本地化串，如 "WZ219"），
            # 事件 payload 里的 vehicle 是内部 ID（"china:Ch71_WZ_219"），只当兜底。
            # v2.61：当帧读不到车名时先退回**本局见过的**车名（见 ``_start_vehicle``）。
            vehicle = self._start_vehicle(frame) or _display_vehicle(payload.get("vehicle"))
            self._rendered_tier["battle_start"] = ""
            # v2.19 / C7：有可信账本时**替换**这一句的选句（仍然只有一句）。
            # 账本空/坏/关 → 一个“今天/均伤”都不提，退回 v2.18 的通用开场句。
            if self.battle_start_persona_enabled and self._start_ctx:
                ctx = self._start_ctx
                today = ctx.get("today")
                battles = ctx.get("battles")
                average = ctx.get("avg")
                # v2.75：``battle_start_average_enabled=False`` → **只跳过**
                # ``vehicle_average`` / ``vehicle_battles`` 两档（账本 ``dmg`` 样本太少、
                # 口径也与营地不同）；后面这条"今天第 N 局"的线（``day_vehicle_first`` /
                # ``day_vehicle`` / ``day``）一个字都不动 —— 规格硬要求。
                if (
                    self.battle_start_average_enabled
                    and vehicle
                    and isinstance(battles, int)
                    and battles >= BATTLE_START_VEHICLE_MIN_BATTLES
                ):
                    if isinstance(average, int):
                        return self._say(
                            "battle_start",
                            "vehicle_average",
                            vehicle=vehicle,
                            avg=average,
                            today=today,
                        )
                    return self._say(
                        "battle_start",
                        "vehicle_battles",
                        vehicle=vehicle,
                        battles=battles,
                        today=today,
                    )
                if isinstance(today, int) and today >= 2:
                    if vehicle:
                        # v2.61：**今天这台车第几次**决定说哪一档 —— 今天头一回开这台车
                        # 就不许说"又上了"/"第 K 次"（真机 17:32「今天第 22 局，
                        # "犀牛"又上了。」就是这句话错了）。
                        today_vehicle = ctx.get("today_vehicle")
                        vehicle_times = ctx.get("vehicle_times")
                        if today_vehicle == 0:
                            return self._say(
                                "battle_start", "day_vehicle_first", vehicle=vehicle, today=today
                            )
                        if isinstance(today_vehicle, int) and isinstance(vehicle_times, int):
                            return self._say(
                                "battle_start",
                                "day_vehicle",
                                vehicle=vehicle,
                                today=today,
                                vehicle_times=vehicle_times,
                            )
                        # 账本不可用 / 缺这两个键 → 不猜"头一回"也不猜"第几次"：
                        # 退回不带车名的通用句（"今天第 N 局。"）。
                        return self._say("battle_start", "day", today=today)
                    return self._say("battle_start", "day", today=today)
            # v2.20 / P3：C7 不可用（没历史/关掉）时才轮到机制自述；
            # 两者都可用时**只出 C7**（本单硬判据）。
            mech_tier = _mech_opening_tier(frame)
            if (
                self.mech_opening_enabled
                and mech_tier is not None
                and self._mech_lines_used < MECH_MAX_LINES_PER_BATTLE
            ):
                self._rendered_tier["battle_start"] = "mech"
                return self._say("battle_start", mech_tier)
            if vehicle:
                return self._say("battle_start", "with_vehicle", vehicle=vehicle)
            return self._say("battle_start")
        if event_id == "you_killed":
            # v1.30 / US-003：先看特殊死因（殉爆 / 烧穿），再按"这一局第几个"分级。
            # ⛔ 死因字段本轮写端**恒给 null**（协议 #5.2，没有确凿来源）→ 读到 null
            # 就走普通档；绝不把"不知道"说成"不是被烧死的"（那是断言）。
            kills = self._kills
            if payload.get("was_ammo") is True:
                return self._say("you_killed", "ammo", kills=kills)
            if payload.get("was_fire") is True:
                return self._say("you_killed", "fire", kills=kills)
            if kills >= 2:
                return self._say("you_killed", "streak", kills=kills)
            return self._say("you_killed", "default", kills=kills)
        if event_id == "you_died":
            # 不能顺口说"下一局再打回来"：重生模式（巴比伦这类）死了几秒就回来，
            # 而普通模式死了就是死了。写端这两者都是 mode=dead，所以话术必须中性，
            # 真回来了会有 you_respawned 单独说一句。
            # v2.7 拆表后己方战损属于 SELF 组（允许）：说"我被击毁了"是说自己，
            # 不是敌方情报 —— 旧版因为把两组混成一张表，这句只能退成"被击毁了"。
            return self._say("you_died")
        if event_id == "you_respawned":
            return self._say("you_respawned")
        if event_id == "on_fire":
            return self._say("on_fire")
        if event_id == "fire_out":
            return self._say("fire_out")
        if event_id == "you_damaged":
            seq = event.get("seq")
            health = _as_number(payload.get("health"))
            # 血归零那一下不说：紧接着的 you_died 才是该说的话（v2.0 起的规矩，
            # C5 分档也不许把它抢走）。
            if health is not None and health <= 0:
                return None
            if self.hit_reaction_enabled:
                max_health = _as_number(payload.get("max_health"))
                if max_health is None or max_health <= 0:
                    me = frame.me if isinstance(frame.me, dict) else {}
                    max_health = _as_number(me.get("max_health"))
                # ⛔ 拿不到最大血量 = 算不出“这一下占了几成”，**闭嘴**；
                # 绝不按 0% 处理（那会把一记狠招说成“挨了一下”）。
                if max_health is None or max_health <= 0:
                    return None
                self._rendered_tier[event_id] = ""
                if self._hit_should_merge(now):
                    self._rendered_tier[event_id] = "swarm"
                    return self._say("you_damaged", "swarm")
                tier = self._hit_reaction_tier(_as_number(payload.get("delta")), float(max_health))
                if tier is not None:
                    self._rendered_tier[event_id] = tier
                    return self._say("you_damaged", tier)
            return _render_damage(
                payload,
                seq if isinstance(seq, int) and not isinstance(seq, bool) else 0,
                book=self._phrases,
            )
        if event_id == "you_assisted":
            return _render_assisted(payload, book=self._phrases)
        if event_id == "module_damaged":
            return self._say("module_damaged")
        if event_id == "crew_dead":
            return self._say("crew_dead")
        if event_id == "ammo_low":
            total = payload.get("total")
            if isinstance(total, int) and not isinstance(total, bool):
                return self._say("ammo_low", "with_total", total=total)
            return self._say("ammo_low")
        if event_id == "battle_end":
            return self._render_result(frame, payload)
        # ---- v2.4：mod 早就在发、插件一直没消费的两个事件 ----
        if event_id == "you_hit":
            self._rendered_tier[event_id] = ""
            # v2.20 / P3：断带/断轮优先于方向/跳弹句；`crits_count != 1`、
            # `blocked`、非行走机构、15 秒内已 2 句时 helper 返回 None，退回下面的句。
            track_tier = self._track_tier_for(payload, now)
            if track_tier is not None:
                self._rendered_tier[event_id] = track_tier
                return self._say("you_hit", track_tier)
            if self.hit_reaction_enabled:
                self._rendered_tier[event_id] = ""
                # 连续挨打合并优先于“跳弹/方向”：15 秒内已经 ≥3 下时，
                # 这一下不再单独喊，换一句“连着挨了几下”。
                if self._hit_should_merge(now):
                    self._rendered_tier[event_id] = "swarm"
                    return self._say("you_hit", "swarm")
                if payload.get("blocked") is True:
                    # 跳弹口径：**只说没打穿，一个数字都不带**（you_hit.damage 是面值）。
                    return self._say("you_hit", "blocked_plain")
            # ---- v2.22 / M1：受击方位（优先级最低：断带 > swarm > 跳弹 > 方位）----
            # 判定全在 ``_hit_direction_band_for`` 里：开关关掉 / ``hull_yaw`` 或
            # ``yaw`` 缺一个 → 返回 None，走 ``no_yaw``（硬闸，一个方位词都不说）。
            if payload.get("blocked") is True:
                # 跳弹优先于方位（C5 打开时上面已经说过 blocked_plain，这里兜关掉时的老路）。
                return _render_you_hit(payload, book=self._phrases, direction_enabled=False)
            band = _hit_direction_band_for(
                payload,
                direction_enabled=self.hit_direction_enabled,
                lr_enabled=self.hit_direction_lr_enabled,
            )
            if band is not None and self._hit_dir_band_repeated(band, now):
                # 方向档没变 → 8 秒内不再重复同一个方位（退回"挨了一下"，不是整条丢掉）。
                band = None
            if band is None:
                return _render_you_hit(payload, book=self._phrases, direction_enabled=False)
            # 记下这一句的方位档：``_commit`` 只在**真说出口**时推进"同档 8 秒"状态。
            self._rendered_tier[event_id] = f"{HIT_DIRECTION_TIER_PREFIX}{band}"
            return _render_you_hit(
                payload,
                book=self._phrases,
                direction_enabled=True,
                lr_enabled=self.hit_direction_lr_enabled,
            )
        if event_id == "mode_switched":
            return self._render_mode_switched(payload)
        # ---- v2.60：助推回执（mod 新事件 ``mech_boost``）----
        if event_id == MECH_BOOST_EVENT_ID:
            return self._render_mech_boost(payload)
        # ---- v2.70：引信换弹（mod 新事件 ``you_fuze``：``{kind, value}``）----
        if event_id == FUZE_EVENT_ID:
            return self._render_fuze(payload)
        # ---- v2.71：校炮系统（mod 新事件 ``you_shell_params``：``{from, to}``）----
        if event_id == SHELL_PARAMS_EVENT_ID:
            return self._render_shell_params(payload)
        # ---- v2.72：红外搜索就绪（mod 新事件 ``you_sight_ready``：空 payload ``{}``）----
        if event_id == SIGHT_READY_EVENT_ID:
            return self._render_sight_ready()
        # ---- 派生层（v2.3）：话术要短、像人话，不说"检测到"这种机器腔 ----
        # v2.25 / M4：tier 由派生层放进 payload；认不出来就不说（和 countdown 同形）。
        if event_id == RELOAD_DETAIL_EVENT_ID:
            tier = payload.get("tier")
            if isinstance(tier, str) and tier in RELOAD_DETAIL_TIER_SET:
                self._rendered_tier[event_id] = tier
                return self._say(RELOAD_DETAIL_EVENT_ID, tier)
            return None
        # ---- v2.33：我造成的伤害（**只认 burst 合并后的形状**）----
        # 原始 ``you_shot``（``{victim_id, dmg}``）在 ``_absorb_shots`` 就被摘掉了，
        # 走不到这里；到这里的一定是 ``{n, total}``。形状不对 → 不说（不猜）。
        # v2.36：``fire_burst`` = 开火序列收口（三层计数）→ 走另一套模板，别混。
        if event_id == YOU_SHOT_EVENT_ID:
            if payload.get("fire_burst") is True or payload.get("coax_rocket") is True:
                return self._render_fire_burst(payload)
            return _render_you_shot(payload, book=self._phrases)
        # v2.52：蓄力齐射 —— 独立 id、独立四档（齐射2穿1 / 打穿 / 打中没穿 / 空放都要念）。
        if event_id == YOU_SALVO_EVENT_ID:
            return self._render_salvo(payload)
        if event_id == "reload_done":
            # v2.7 B4：语义不变（自己的炮准备好了），去掉禁词表上的机械黑话"装填"。
            return self._say("reload_done")
        if event_id == "hp_critical":
            return self._say("hp_critical")
        if event_id == "enemy_killed":
            return _render_team_loss(payload, enemy=True, book=self._phrases)
        if event_id == "ally_killed":
            return _render_team_loss(payload, enemy=False, book=self._phrases)
        if event_id == "fire_cleared":
            return self._say("fire_cleared")
        if event_id == "suppressed":
            return self._say("suppressed")
        # ---- v2.4：整局层面的三个提醒（都不报数字：口径是"已知"，不是"全部"）----
        if event_id == "enemy_low":
            # v2.7 B3：这句话只说**我方处境**，一个敌方数字/敌方状态都不带
            # （v2.4 的"对面没几台了"就把敌方剩余说了出去，虽然只是"已知"）。
            # 判定条件没动：battle + alive + enemy_total > 0 的闸见 ``_derive`` ⑦。
            return self._say("enemy_low")
        if event_id == "team_behind":
            # v2.19 / C6：payload 带 tier 时按档说；老路径/开关关着 → 原默认句。
            tier = payload.get("tier")
            if self.team_behind_tiers_enabled and isinstance(tier, str) and tier in TEAM_BEHIND_TIERS:
                self._rendered_tier["team_behind"] = tier
                return self._say("team_behind", tier)
            self._rendered_tier["team_behind"] = ""
            return self._say("team_behind")
        if event_id == "time_low":
            return self._say("time_low")
        # ---- v2.23 / M3：倒计时三档（tier 由派生层放进 payload；认不出来就不说）----
        # 档位名同时记进 ``_rendered_tier``，``_commit`` 靠它在**说出口**时记额度。
        if event_id == COUNTDOWN_EVENT_ID:
            tier = payload.get("tier")
            if isinstance(tier, str) and tier in COUNTDOWN_TIER_SET:
                self._rendered_tier[event_id] = tier
                return self._say(COUNTDOWN_EVENT_ID, tier)
            return None
        # ---- v1.30 / US-005：人数差档位（6 档 + 波次/未知降级）----
        if event_id == "team_numbers":
            return _render_team_numbers(payload, book=self._phrases)
        # ---- v2.18 / C4：二阶静默的陪伴句（不依赖任何战况）----
        if event_id == "idle_company":
            return self._say("idle_company")
        # ---- v2.62：过热 A/C 两档（派生事件，payload 为空）----
        if event_id == HEAT_OVERHEATED_EVENT_ID:
            return self._say(HEAT_OVERHEATED_EVENT_ID)
        if event_id == HEAT_COOLED_EVENT_ID:
            return self._say(HEAT_COOLED_EVENT_ID)
        return None

    def _render_result(self, frame: Frame, payload: dict[str, Any]) -> str | None:
        """结算话术：数据来源单一化 + 三档胜负 + 战报数字（v1.30 / US-001）。

        来源顺序：``state.result``（面板快照，本局最近一份）优先，``battle_end.payload``
        （写端在结算那一刻的证词，协议 #5.3 的 15 键）兜底。**两者矛盾以 state 为准**，
        只留一条 DEBUG 日志 —— 不吵，但也不悄悄吞掉矛盾。

        胜负只有四个值（协议 #5.3）：``win`` / ``lose`` / ``draw`` / ``unknown``。
        ``unknown`` **绝不猜**：只说事实（击毁几台、打了多少伤害），输赢一个字不提。
        数字缺哪个就少说哪个 ——「击毁 0 台」和「不知道几台」是两件事。
        """
        result = frame.result if isinstance(frame.result, dict) else {}
        outcome, source = _resolve_outcome(result, payload)
        parts = [self._say("battle_end", "head")]
        if outcome == "draw":
            parts.append(self._say("battle_end", "draw"))
        elif outcome == "win":
            parts.append(self._say("battle_end", "win"))
        elif outcome == "lose":
            parts.append(self._say("battle_end", "lose"))
        else:
            # unknown 档（v1.30 新增）：只交代"打完了"，输赢不下结论。
            parts.append(self._say("battle_end", "unknown"))

        kills = _as_count(result.get("kills"))
        if kills is None:
            kills = _as_count(payload.get("kills"))
        damage = _as_count(result.get("damage"))
        if damage is None:
            damage = _as_count(payload.get("dmg_dealt_total"))
        if kills is not None:
            if damage is not None:
                parts.append(self._say("battle_end", "kills_with_damage", kills=kills, damage=damage))
            else:
                parts.append(self._say("battle_end", "kills_only", kills=kills))
        elif self._kills > 0:
            # 面板和写端都没给击杀数，但我自己数到过 —— 明说"我数到"，不冒充实数。
            parts.append(self._say("battle_end", "counted", kills=self._kills))
        assist = _as_count(result.get("assist"))
        if assist is None:
            assist = _as_count(payload.get("assist"))
        if assist is not None and assist > 0:
            parts.append(self._say("battle_end", "assist", assist=assist))
        # ---- v2.18 / C1 复盘分档 + C3 连败/连胜关怀（同一句结算的收尾）----
        # 分档在 ``_note_history`` 里一次算好（它才拿得到 now 与账本）；这里只取句子。
        # ``recap_enabled=False`` → 回到 v2.17 那句默认文案（这一段一个字都不加）。
        if self.recap_enabled:
            recap = self._recap_ctx.get("tier")
            if recap:
                parts.append(self._say("battle_end", str(recap)))
        care = self._recap_ctx.get("care")
        if care:
            parts.append(self._say("battle_end", str(care)))
        if source == "payload":
            LOGGER.debug("battle_end 胜负取自 payload.result（state.result 判不出）")
        # 表里一片都取不到（用户把 battle_end 整段删了）→ 宁可整句不说，别吐空串。
        return "".join(part for part in parts if part) or None

    # ---- S2（reload 段）：实现已搬到 arbiter/reload.py；下面保留同名类属性，
    #      调用点与测试里的私有 API 一字不变（函数体逐字在新模块）。
    _reload_suffix = _reload_impl._reload_suffix
    _reload_baseline = _reload_impl._reload_baseline
    _reload_detail_step = _reload_impl._reload_detail_step
    _reload_prev_pose = _reload_impl._reload_prev_pose
    _reload_trace = _reload_impl._reload_trace
    _reload_trace_change = _reload_impl._reload_trace_change
    _reload_detail_block_reason = _reload_impl._reload_detail_block_reason

    # ---- S2（shot 段）：实现已搬到 arbiter/shot.py；下面保留同名类属性，
    #      调用点与测试里的私有 API 一字不变（函数体逐字在新模块）。
    _absorb_shots = _shot_impl._absorb_shots
    _absorb_shot_results = _shot_impl._absorb_shot_results
    _absorb_fired = _shot_impl._absorb_fired
    _note_fired = _shot_impl._note_fired
    _switch_to_fire_engine = _shot_impl._switch_to_fire_engine
    _clip_cap_eff = _shot_impl._clip_cap_eff
    _start_fire_sequence = _shot_impl._start_fire_sequence
    _maybe_close_fire_sequence = _shot_impl._maybe_close_fire_sequence
    _fire_sequence_deadline = _shot_impl._fire_sequence_deadline
    _close_fire_sequence = _shot_impl._close_fire_sequence
    _flush_fire_bursts = _shot_impl._flush_fire_bursts
    _resolve_clip_context = _shot_impl._resolve_clip_context
    _start_clip_window = _shot_impl._start_clip_window
    _maybe_close_clip_window = _shot_impl._maybe_close_clip_window
    _close_clip_window = _shot_impl._close_clip_window
    _finish_shot_burst = _shot_impl._finish_shot_burst
    _flush_shot_bursts = _shot_impl._flush_shot_bursts

    # ---- S2（derive 段）：实现已搬到 arbiter/derive.py；下面保留同名类属性，
    #      调用点与测试里的私有 API 一字不变（函数体逐字在新模块）。
    _derive = _derive_impl._derive
    _countdown_step = _derive_impl._countdown_step
    _heat_step = _derive_impl._heat_step
    _heat_drop = _derive_impl._heat_drop
    _heat_emit = _derive_impl._heat_emit
    _heat_trace = _derive_impl._heat_trace





def _max_event_seq(events: tuple[dict[str, Any], ...]) -> int | None:
    """这一帧里最大的合法 ``event.seq``（没有合法 seq 就返回 None，不猜）。"""
    best: int | None = None
    for event in events:
        seq = event.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            continue
        if best is None or seq > best:
            best = seq
    return best


def _has_battle_start(events: tuple[dict[str, Any], ...]) -> bool:
    """本帧窗口里有没有 ``battle_start``（v2.60：seq 回退时判"新一局首帧"的第二条判据）。

    为什么要它：客户端重开得很快时，插件可能**没看见** ``mode`` 从 battle 掉下去
    （前一帧还是旧局的 battle，下一帧就是新局的 battle）—— 那时候 False→True 判不出来，
    只能靠"这一帧带了开场事件"认出新一局。
    """
    return any(str(event.get("id")) == "battle_start" for event in events)


# --------------------------------------------------------- 决策日志的小格式化（v2.15）
def _recap_tier(battle: Battle, average: tuple[float | None, int]) -> str | None:
    """复盘分档（v2.18 / C1）→ ``battle_end`` 的子档名，或 ``None``（= 用默认文案）。

    **判据只许用结算数据**（``battle_end.payload`` 的 ``result/kills/dmg_dealt_total/``
    ``deaths/battle_seconds``，缺字段时允许同名字段从 ``state.result`` 兜底）+ 本机历史，
    优先级严格按规格 C1 的五档自上而下（第一条命中就返回）：

    1. ``unknown`` → 不加任何分档句：事实由 ``battle_end.unknown`` + 战报数字负责
       （那一档的文案里**一个输/赢/胜/败字都没有**）；
    2. ``win`` 且 ``kills ≥ 3`` → 夸战果；
    3. ``win`` 且 ``deaths > 0`` → "搭进去一条命也值了"式调侃；
    4. ``lose`` 且本局伤害 > 本车历史均伤（同车样本 ≥ 3 局、本局 ``dmg`` 非空）→ 安慰；
    5. ``lose`` 且时长 < 180 秒 → 短局安慰（**不评价打法**）；
    6. 其余 → ``None``（默认文案）。

    ⛔ 五个分档句都在 ``preach_is_forbidden`` 的闸下面（``_pick`` 统一过闸），
    而且都不许出现"建议/应该/下次你"这类指导口吻。
    """
    if battle.result == "unknown":
        return None
    if battle.result == "win":
        if battle.kills is not None and battle.kills >= RECAP_CARRY_KILLS:
            return "recap_win_carry"
        if battle.deaths > 0:
            return "recap_win_death"
        return None
    if battle.result == "lose":
        avg, samples = average
        if battle.dmg is not None and avg is not None and samples >= RECAP_AVG_MIN_BATTLES and battle.dmg > avg:
            return "recap_lose_above_avg"
        if battle.seconds is not None and battle.seconds < RECAP_SHORT_BATTLE_S:
            return "recap_lose_short"
        return None
    return None


def _brief_ids(events: list[dict[str, Any]]) -> str:
    """``fresh`` / ``derived`` 的候选清单：``[you_hit,you_damaged]``（到达顺序）。"""
    return "[" + ",".join(str(event.get("id")) for event in events) + "]"


def _pick_id(picks: dict[str, tuple[int, str, str]], level: str) -> str:
    """这一档选中了谁（没选中就是 ``None`` —— 日志里要能直接看出来是"没选"）。"""
    found = picks.get(level)
    return "None" if found is None else found[2]


def _you_shot_alpha_reason(payload: object) -> str | None:
    """v2.73：``you_shot`` 的**比例门槛**（全仓唯一判定点，在 ``_pick`` 渲染前调用）。

    作者 2026-11-28 拍板（规格 v2.73 #规则 2）::

        total >= round(0.3 × alpha)        # total = 这一梭的击穿伤害和
        alpha  = you_shot.payload.alpha    # None / 缺失 / 0 / 非数值 → 跳过本闸

    * **只拦"打穿了但伤害太小"**：``total <= 0``（未击穿 / 全跳 / 打飞）一律放行 ——
      未击穿按规则 3 并进同一条 20 秒冷却、照旧出声（「没打穿他。」）；
    * ``alpha`` 读成 ``None``（None / 缺键 / 0 / 非数值）→ **不做比例门槛**：
      动态伤害车、自行火炮、查不到表的车由 mod 给 None，⛔ 不许拿默认值顶替，
      也⛔ 不许把"不知道"当成"伤害太小"；
    * 返回可对账的 reason ``alpha_ratio(0.3*550=165)``（判定与日志用同一个阈值），
      ``None`` = 放行。

    ⚠️ 调用点在 ``_pick`` 里、``_render`` **之前**，且只有这一处 —— 渲染层不再各判一次。
    """
    if not isinstance(payload, Mapping):
        return None
    alpha = _you_shot_alpha(payload)
    if alpha is None:
        return None
    total = _as_count(payload.get("total"))
    if total is None or total <= 0:
        return None
    threshold = _alpha_ratio_threshold(alpha)
    if total >= threshold:
        return None
    return f"alpha_ratio({YOU_SHOT_ALPHA_RATIO:g}*{_fmt(alpha)}={threshold})"


def _allowed_payload(payload: object) -> dict[str, Any]:
    """只放行白名单键的标量/字符串列表值；其余（尤其是敌方字段）直接丢掉。"""
    if not isinstance(payload, dict):
        return {}
    allowed: dict[str, Any] = {}
    for key, value in payload.items():
        if (
            key not in PAYLOAD_ALLOWED_KEYS
            and key not in PAYLOAD_ALLOWED_BOOL_KEYS
            and key not in PAYLOAD_ALLOWED_LIST_KEYS
        ):
            continue
        # 布尔默认一律丢掉（True 当数字 1 用是最经典的静默 bug），只有白名单里
        # 明确标了"这个键就是布尔"的才放行。
        if isinstance(value, bool):
            if key in PAYLOAD_ALLOWED_BOOL_KEYS:
                allowed[key] = value
            continue
        # v2.20：``crits_devices`` 是 list[str]，只收非空字符串；空列表/脏元素丢。
        if key in PAYLOAD_ALLOWED_LIST_KEYS:
            if isinstance(value, list):
                cleaned = [item[:_MAX_TEXT_FIELD] for item in value if isinstance(item, str) and item.strip()]
                if cleaned:
                    allowed[key] = cleaned
            continue
        if not isinstance(value, (str, int, float)):
            continue
        if isinstance(value, str):
            value = value[:_MAX_TEXT_FIELD]
        allowed[key] = value
    return allowed


def _walking_device_parts(payload: dict[str, Any]) -> list[str]:
    """``crits_devices`` → 只保留 ``track`` / ``wheel``（#5.1b 的设备名原文）。

    大小写/空格容错（``" Track "`` 也算），但**精确匹配**设备名：gun / turretRotator
    这类非行走机构一个都不收；空列表/缺键 → ``[]``（调用方闭嘴）。
    """
    raw = payload.get("crits_devices")
    if not isinstance(raw, list):
        return []
    parts: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        token = re.sub(r"\s+", "", item).lower()
        if token in TRACK_DEVICE_BITS and token not in parts:
            parts.append(token)
    return parts


def _mech_opening_tier(frame: Frame) -> str | None:
    """``me.mech`` → 开场机制档位；空/认不出来 → ``None``（说通用开场句）。

    ``me.mech`` 是固定 key 的 list（#4.2 / mod v1.40 起；v2.21 起 25 类里有话术），
    多机制车只挑 :data:`MECH_OPENING_ORDER` 里第一个认识的 key，不拼接、不按车名猜。
    表外的 key（``fuze_setter`` 等）**一个字都不说** —— 返回 ``None`` 走通用开场句。
    """
    me = frame.me if isinstance(frame.me, dict) else {}
    raw = me.get("mech")
    if not isinstance(raw, list):
        return None
    labels = {item.strip().lower() for item in raw if isinstance(item, str) and item.strip()}
    for key in MECH_OPENING_ORDER:
        if key in labels:
            return MECH_OPENING_TIERS[key]
    return None


def _is_duplicate_hit(event: dict[str, Any]) -> bool:
    """``you_hit`` 的 ``dup == 1`` = 同一发炮弹的第二条投递（协议 #5.1）。

    读端义务：**直接丢弃**——不播报、不进受击统计、不参与任何累计。写端已经做了
    250ms 同键去重（M2），这里是双保险：写端哪天真漏了一条，这边也不出声。
    只认 ``dup == 1``（``True`` 也算）：缺键 / 0 / 别的脏值一律当"不是重复"。
    """
    if event.get("id") != "you_hit":
        return False
    payload = event.get("payload")
    return isinstance(payload, dict) and payload.get("dup") == 1
















def _session_day(ts: float) -> date:
    """本地时间的"游戏日"：日界 = 本地 ``DAY_ROLLOVER_HOUR``（早上 08:00，v2.61）。

    头天傍晚到次日凌晨的连续会话算**同一场**（作者 2026-11-22 拍板）：
    ``00:30`` / ``01:30`` 这类凌晨局属于"昨天"，``08:00`` 之后的局才算新的一天。
    ``23:50`` 与次日 ``01:30`` 落在同一个游戏日里 —— 这就是"跨零点算同一场"。

    ⛔ 时区一律走**本地**时间（``datetime.fromtimestamp``），不许用 UTC / ``utcfromtimestamp``：
    日界的语义是"玩家几点睡觉"，那是本地墙钟。
    """
    return (datetime.fromtimestamp(float(ts)) - timedelta(hours=DAY_ROLLOVER_HOUR)).date()


def _same_local_day(ts: float, day: Any) -> bool:
    """时间戳是否落在本地 ``day`` 这一天（C7“今天第几局”用；v2.61 起按 08:00 日界）。

    坏时间戳 → False（不猜、不抛）。
    """
    try:
        return _session_day(float(ts)) == day
    except (OverflowError, OSError, ValueError, TypeError):
        return False




















































