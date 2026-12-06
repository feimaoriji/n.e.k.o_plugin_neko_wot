"""US-006 话术矩阵：每个事件 × 代表性入参 → "这句话应该长什么样"。

为什么要单独一个模块（而不是塞进某个 test_*.py）：

* ``tests/test_phrases_table.py`` 拿它跟**改动前快照**
  （``tests/fixtures/phrases_render_v27.json``）逐字比对 —— 话术外置化（v2.8）
  最容易悄悄改字，这条闸就是防这个。快照是用**改动前的 arbiter.py** 跑这份矩阵
  生成的，所以"渲染结果 == 快照" = "一句话都没被改写"。
* ``tools/snapshot_phrases.py`` 用同一份矩阵重新生成快照 / 做 ``--check``。

矩阵本身是**纯数据 + 纯函数**：每格一个全新 ``Arbiter``、显式传 ``now``，
不依赖文件、时钟、随机数、测试顺序（``pytest-randomly`` 在跑）。
"""

from __future__ import annotations

import math
from typing import Any

# 每格：``name`` 唯一（用作快照的键）、``event`` 是被喂进去的事件 id，
# 其余是可选覆盖：``payload`` / ``me`` / ``team`` / ``arena`` / ``result`` /
# ``kills``（预置"这一局我已经数到几个"）/ ``seq``（决定低血俏皮话轮换、去重身份）/
# ``rel_deg``（受击相对方位，度；``_render_one`` 按 HIT_DIRECTION 见设计文档 反算 payload）/
# ``arbiter``（构造参数覆盖，例如 ``{"hit_direction_lr_enabled": True}``）/
# ``flush_s``（v2.33：喂完那一条之后再喂一帧**没有事件**的状态帧，时刻取这个秒数 ——
#   burst 合并类事件（``you_shot``）靠"静默满 ``BURST_GAP_S``"才出口，单帧喂进去
#   只是把它收进缓存，拿不到句子）。
# 定标报告里的一个真实车体朝向（见设计文档 的跳弹样本）。快照里**不允许**手写 yaw 猜角度。
_HULL_YAW = -1.5383

CASES: tuple[dict[str, Any], ...] = (
    # ------------------------------------------------------------ 开局/战果
    {
        "name": "battle_start|payload_vehicle",
        "event": "battle_start",
        "payload": {"vehicle": "china:Ch71_WZ_219"},
        "me": {},
    },
    {
        "name": "battle_start|me_vehicle_name",
        "event": "battle_start",
        "payload": {},
        "me": {"vehicle_name": "WZ219"},
    },
    {"name": "battle_start|no_vehicle", "event": "battle_start", "payload": {}, "me": {}},
    {"name": "you_killed|first", "event": "you_killed", "kills": 0},
    {"name": "you_killed|fifth", "event": "you_killed", "kills": 4},
    # v1.30 / US-003：连杀与"特殊死因"两档（字段真给 true 才走特殊档）
    {"name": "you_killed|streak", "event": "you_killed", "kills": 2},
    {"name": "you_killed|ammo", "event": "you_killed", "kills": 1, "payload": {"was_ammo": True}},
    {"name": "you_killed|fire", "event": "you_killed", "kills": 1, "payload": {"was_fire": True}},
    {"name": "you_died|default", "event": "you_died"},
    {"name": "you_respawned|default", "event": "you_respawned"},
    {"name": "on_fire|default", "event": "on_fire"},
    {"name": "fire_out|default", "event": "fire_out"},
    # ------------------------------------------------------------ 掉血四档
    {
        "name": "you_damaged|absolute",
        "event": "you_damaged",
        "payload": {"health": 1834, "max_health": 1900, "delta": 66},
    },
    {
        "name": "you_damaged|absolute_no_big_hit",
        "event": "you_damaged",
        "payload": {"health": 841, "max_health": 1900, "delta": 400},
    },
    {
        "name": "you_damaged|big_hit",
        "event": "you_damaged",
        "payload": {"health": 841, "max_health": 1900, "delta": 520},
    },
    {
        "name": "you_damaged|hundred",
        "event": "you_damaged",
        "payload": {"health": 105, "max_health": 1900, "delta": 10},
    },
    {
        "name": "you_damaged|thousand",
        "event": "you_damaged",
        "payload": {"health": 1000, "max_health": 1900, "delta": 10},
    },
    {
        "name": "you_damaged|low_hp_1",
        "event": "you_damaged",
        "seq": 1,
        "payload": {"health": 99, "max_health": 1900, "delta": 20},
    },
    {
        "name": "you_damaged|low_hp_2",
        "event": "you_damaged",
        "seq": 2,
        "payload": {"health": 99, "max_health": 1900, "delta": 20},
    },
    {
        "name": "you_damaged|low_hp_3",
        "event": "you_damaged",
        "seq": 3,
        "payload": {"health": 99, "max_health": 1900, "delta": 20},
    },
    {
        "name": "you_damaged|low_hp_4",
        "event": "you_damaged",
        "seq": 4,
        "payload": {"health": 99, "max_health": 1900, "delta": 20},
    },
    {
        "name": "you_damaged|low_hp_5_wraps",
        "event": "you_damaged",
        "seq": 5,
        "payload": {"health": 99, "max_health": 1900, "delta": 20},
    },
    {"name": "you_damaged|percent_965", "event": "you_damaged", "payload": {"ratio_after": 0.965}},
    {"name": "you_damaged|percent_957", "event": "you_damaged", "payload": {"ratio_after": 0.957}},
    {"name": "you_damaged|no_number", "event": "you_damaged", "payload": {}},
    {
        "name": "you_damaged|terminal",
        "event": "you_damaged",
        "payload": {"health": 0, "max_health": 1900, "delta": 388},
    },
    # ------------------------------------------------------------ 协助/弹药
    {"name": "you_assisted|plain", "event": "you_assisted", "payload": {"total": 340, "delta": 60}},
    {"name": "you_assisted|big", "event": "you_assisted", "payload": {"total": 1240, "delta": 260}},
    {"name": "you_assisted|small", "event": "you_assisted", "payload": {"total": 50, "delta": 10}},
    {"name": "you_assisted|single_digit", "event": "you_assisted", "payload": {"total": 5, "delta": 1}},
    {"name": "you_assisted|no_total", "event": "you_assisted", "payload": {}},
    {"name": "you_assisted|negative", "event": "you_assisted", "payload": {"total": -5}},
    # ---- v2.70：引信换弹（mod 新事件 ``you_fuze``）两档各一句 ----
    # ``value`` 是写端原样整数，⛔ 不进台词、不解释单位；选句只看 ``kind``。
    {"name": "you_fuze|damage", "event": "you_fuze", "payload": {"kind": "damage", "value": 420}},
    {"name": "you_fuze|pen", "event": "you_fuze", "payload": {"kind": "pen", "value": 18}},
    # ---- v2.71：校炮系统（mod 新事件 ``you_shell_params``）四个 subtype 各一句 ----
    # 选句只看 ``to``（``from`` 只用于"``from == to`` 就不说"这一条同态去重）；
    # ⛔ 两个 subtype 都原样字符串，不进台词。
    {"name": "you_shell_params|straight_armor", "event": "you_shell_params",
     "payload": {"from": "noscreen", "to": "straight_armor"}},
    {"name": "you_shell_params|angled_armor", "event": "you_shell_params",
     "payload": {"from": "noscreen", "to": "angled_armor"}},
    {"name": "you_shell_params|screen", "event": "you_shell_params",
     "payload": {"from": "angled_armor", "to": "screen"}},
    {"name": "you_shell_params|noscreen", "event": "you_shell_params",
     "payload": {"from": "screen", "to": "noscreen"}},
    # 反例两格：同态（from == to）与表外 to 都必须**一个字都不说**（快照里是 null）。
    {"name": "you_shell_params|same_subtype", "event": "you_shell_params",
     "payload": {"from": "screen", "to": "screen"}},
    {"name": "you_shell_params|unknown_subtype", "event": "you_shell_params",
     "payload": {"from": "screen", "to": "armor"}},
    # ---- v2.72：红外搜索就绪（mod 新事件 ``you_sight_ready``）单句 ----
    # 空 payload ``{}`` 就是协议形状：渲染层一个字段都不读，无条件说这一句。
    {"name": "you_sight_ready|default", "event": "you_sight_ready", "payload": {}},
    {"name": "ammo_low|with_total", "event": "ammo_low", "payload": {"total": 3}},
    {"name": "ammo_low|without_total", "event": "ammo_low", "payload": {}},
    {"name": "ammo_low|bool_total", "event": "ammo_low", "payload": {"total": True}},
    {"name": "module_damaged|default", "event": "module_damaged"},
    {"name": "crew_dead|default", "event": "crew_dead"},
    # ------------------------------------------------------------ 结算四档
    {
        "name": "battle_end|win_with_numbers",
        "event": "battle_end",
        "result": {"won": True, "kills": 3, "damage": 2870},
    },
    {
        "name": "battle_end|lose_with_numbers",
        "event": "battle_end",
        "result": {"won": False, "kills": 1, "damage": 300},
    },
    {"name": "battle_end|draw", "event": "battle_end", "result": {"draw": True}},
    {"name": "battle_end|zero_kills_from_result", "event": "battle_end", "result": {"won": True, "kills": 0}},
    {"name": "battle_end|counted_kills", "event": "battle_end", "result": {}, "kills": 2},
    {"name": "battle_end|null_result", "event": "battle_end", "result": None},
    # v1.30 / US-001：payload 兜底 + 三档胜负 + 协助伤害
    {
        "name": "battle_end|unknown_with_payload_numbers",
        "event": "battle_end",
        "result": None,
        "payload": {"result": "unknown", "kills": 2, "dmg_dealt_total": 800},
    },
    {
        "name": "battle_end|payload_wins_when_state_is_silent",
        "event": "battle_end",
        "result": {},
        "payload": {"result": "lose", "kills": 1},
    },
    {
        "name": "battle_end|state_beats_contradicting_payload",
        "event": "battle_end",
        "result": {"won": True, "kills": 1, "damage": 300},
        "payload": {"result": "lose", "kills": 9, "dmg_dealt_total": 9999},
    },
    {
        "name": "battle_end|with_assist",
        "event": "battle_end",
        "result": {"won": True, "kills": 1, "damage": 300, "assist": 415},
    },
    # ------------------------------------------------------------ 受击/模式
    # v2.33 / you_shot：写端每发一条、读端按 victim 合并 —— 单发必须是"打了 368。"。
    # ``flush_s`` 让矩阵在喂完那一发之后再喂一帧空的（静默满 BURST_GAP_S）才拿到句子；
    # ``me.alive=True`` 是出口闸（``_own_state_gate``）要求的"自己还活着"。
    {"name": "you_shot|single", "event": "you_shot", "payload": {"victim_id": 7, "dmg": 368},
     "me": {"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True}, "flush_s": 1.0},
    # ---- v2.55：低效整梭两档 + 机关炮整梭全跳（黄金快照只新增这三格）----
    # 判据要真计数（穿/发/中）才成立，所以用 pre_events 把开火序列铺出来：
    # 低效两档用 short=2.0 / cap=5 的假车（窗口 9.3s，13 帧内不会提前收口）；
    # 机关炮用 cap=64（`is_autocannon` 只认容量/短装填，不看车名）。
    {
        "name": "you_shot|low_pen",
        "event": "you_shot",
        "payload": {"victim_id": 7, "dmg": 320},
        "pre_events": (
            {"id": "you_fired", "payload": {"fire_idx": 1, "gun": 1}},
            {"id": "you_fired", "payload": {"fire_idx": 2, "gun": 1}},
            {"id": "you_fired", "payload": {"fire_idx": 3, "gun": 1}},
            {"id": "you_fired", "payload": {"fire_idx": 4, "gun": 1}},
            {"id": "you_fired", "payload": {"fire_idx": 5, "gun": 1}},
            {"id": "you_shot", "payload": {"victim_id": 7, "dmg": 0}},
            {"id": "you_shot", "payload": {"victim_id": 7, "dmg": 0}},
            {"id": "you_shot", "payload": {"victim_id": 7, "dmg": 0}},
        ),
        "me": {"vehicle": "test:MatrixLow", "vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True},
        "arbiter": {"vehicle_clip_params": {"test:MatrixLow": {
            "short_reload_s": 2.0, "clip_capacity": 5, "drum": False}}},
        "flush_s": 6.0,
    },
    {
        "name": "you_shot|low_hit",
        "event": "you_shot",
        "payload": {"victim_id": 7, "dmg": 750},
        "pre_events": (
            {"id": "you_fired", "payload": {"fire_idx": 1, "gun": 1}},
            {"id": "you_fired", "payload": {"fire_idx": 2, "gun": 1}},
            {"id": "you_fired", "payload": {"fire_idx": 3, "gun": 1}},
            {"id": "you_fired", "payload": {"fire_idx": 4, "gun": 1}},
            {"id": "you_fired", "payload": {"fire_idx": 5, "gun": 1}},
        ),
        "me": {"vehicle": "test:MatrixLow", "vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True},
        "arbiter": {"vehicle_clip_params": {"test:MatrixLow": {
            "short_reload_s": 2.0, "clip_capacity": 5, "drum": False}}},
        "flush_s": 6.0,
    },
    {
        "name": "you_shot|auto_all_ricochet",
        "event": "you_shot",
        "payload": {"victim_id": 7, "dmg": 0},
        "pre_events": tuple(
            [{"id": "you_fired", "payload": {"fire_idx": index, "gun": 1}} for index in range(1, 11)]
            + [{"id": "you_shot", "payload": {"victim_id": 7, "dmg": 0}} for _ in range(3)]
        ),
        "me": {"vehicle": "test:MatrixAuto", "vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True},
        "arbiter": {"vehicle_clip_params": {"test:MatrixAuto": {
            "short_reload_s": 0.05, "clip_capacity": 64, "drum": False}}},
        "flush_s": 5.0,
    },
    # v2.52：蓄力齐射（**独立事件 id**，不是 you_shot 的 tier）：命中 / 空放各一句。
    # payload 形状与开火序列收口时一致（``hit`` 是命中总数，``salvo`` 由派生层置位）。
    {"name": "you_salvo|hit", "event": "you_salvo", "payload": {"hit": 1, "total": 411},
     "me": {"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True}},
    {"name": "you_salvo|miss", "event": "you_salvo", "payload": {"hit": 0},
     "me": {"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True}},
    # v2.57：齐射只穿了一发 → 「齐射2穿1。」（四档里**唯一带数字**的一档；
    # payload 用开火序列收口的真形状：fired / hit / pen 三层计数）。
    {"name": "you_salvo|pen_partial", "event": "you_salvo",
     "payload": {"fired": 2, "hit": 2, "pen": 1},
     "me": {"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True}},
    # v2.40：我方命中未穿（``dmg == 0``）→ 独立键 ``you_shot.shot_blocked``「没打穿他。」。
    # 需要一发 ``you_fired`` 先把开火序列撑起来 —— ``dmg == 0`` 只有在序列里才读成"中"
    # （老路径 ``_you_shot_fields`` 会把它当脏值丢掉）。
    {"name": "you_shot|blocked_single", "event": "you_shot", "payload": {"victim_id": 7, "dmg": 0},
     "pre_events": ({"id": "you_fired", "payload": {"fire_idx": 1, "gun": 1}},),
     "me": {"vehicle_name": "WZ-219", "health_ratio": 0.9, "alive": True}, "flush_s": 1.0},
    # v2.22 / M1：方位按**相对车体**算（HIT_DIRECTION.md 见设计文档）；默认三档、左右八格另开。
    {"name": "you_hit|blocked", "event": "you_hit", "payload": {"blocked": True}},
    {"name": "you_hit|no_yaw", "event": "you_hit", "payload": {}},
    # 老格式（只有世界系 yaw_deg、没有 hull_yaw）→ 硬闸：只说"挨了一下"。
    {"name": "you_hit|old_format_yaw_only", "event": "you_hit", "payload": {"yaw_deg": 90.0}},
    # 三档：正前 / 侧面（±90 都算侧面）/ 正后；边界 45 / 135。
    {"name": "you_hit|front", "event": "you_hit", "rel_deg": 0.0},
    {"name": "you_hit|side", "event": "you_hit", "rel_deg": 90.0},
    {"name": "you_hit|rear", "event": "you_hit", "rel_deg": 180.0},
    {"name": "you_hit|boundary_45_front", "event": "you_hit", "rel_deg": 45.0},
    {"name": "you_hit|boundary_45_1_side", "event": "you_hit", "rel_deg": 45.1},
    {"name": "you_hit|boundary_135_rear", "event": "you_hit", "rel_deg": 135.0},
    # 八格（左右打开）：右前 / 右边 / 右后 / 左前 / 左边 / 左后。
    {"name": "you_hit|lr_right", "event": "you_hit", "rel_deg": 90.0,
     "arbiter": {"hit_direction_lr_enabled": True}},
    {"name": "you_hit|lr_left", "event": "you_hit", "rel_deg": -90.0,
     "arbiter": {"hit_direction_lr_enabled": True}},
    {"name": "you_hit|lr_right_rear", "event": "you_hit", "rel_deg": 130.0,
     "arbiter": {"hit_direction_lr_enabled": True}},
    {"name": "you_hit|lr_left_front", "event": "you_hit", "rel_deg": -40.0,
     "arbiter": {"hit_direction_lr_enabled": True}},
    {"name": "mode_switched|on", "event": "mode_switched", "payload": {"activated": True}},
    {"name": "mode_switched|off", "event": "mode_switched", "payload": {"activated": False}},
    {"name": "mode_switched|unknown", "event": "mode_switched", "payload": {}},
    # ---- v2.60：助推回执（``mech_boost``，mod 新事件；两支车种语义不同）----
    # rocket = 限次、不可关（BZ-75）：有合法 ``uses_left`` 就念剩余次数，``off`` 只能读成
    # "结束了"；nitro_charge = 可充能、可开关（BZ-79）：开了 / 收了，没有"次数"这一维。
    # ⚠️ 仲裁器构造层默认 ``mech_switch_enabled=False``（生产默认是 true），这里显式打开。
    {"name": "mech_boost|rocket_on_uses", "event": "mech_boost",
     "payload": {"mech": "rocket", "state": "on", "uses_left": 3},
     "arbiter": {"mech_switch_enabled": True}},
    {"name": "mech_boost|rocket_on", "event": "mech_boost",
     "payload": {"mech": "rocket", "state": "on", "uses_left": None},
     "arbiter": {"mech_switch_enabled": True}},
    {"name": "mech_boost|rocket_off", "event": "mech_boost",
     "payload": {"mech": "rocket", "state": "off"},
     "arbiter": {"mech_switch_enabled": True}},
    {"name": "mech_boost|nitro_on", "event": "mech_boost",
     "payload": {"mech": "nitro_charge", "state": "on"},
     "arbiter": {"mech_switch_enabled": True}},
    {"name": "mech_boost|nitro_off", "event": "mech_boost",
     "payload": {"mech": "nitro_charge", "state": "off"},
     "arbiter": {"mech_switch_enabled": True}},
    # ---- v2.62：过热两档（派生事件，payload 为空；detector 读 ``me.heat``）----
    # ⛔ 不做 80%/90% 临界预警（链路约 15 秒），只有"到顶"与"凉回来"两个**状态陈述**。
    {"name": "mech_heat_overheated|default", "event": "mech_heat_overheated", "payload": {}},
    {"name": "mech_heat_cooled|default", "event": "mech_heat_cooled", "payload": {}},
    # ------------------------------------------------------------ 派生层
    {"name": "reload_done|default", "event": "reload_done"},
    # v2.25 / M4：一个事件 id + 四个 tier（me.gun 的边沿驱动）。
    {"name": "reload_detail|last_round", "event": "reload_detail", "payload": {"tier": "last_round"}},
    {"name": "reload_detail|drum_empty", "event": "reload_detail", "payload": {"tier": "drum_empty"}},
    {"name": "reload_detail|drum_full", "event": "reload_detail", "payload": {"tier": "drum_full"}},
    {"name": "reload_detail|shell_swap", "event": "reload_detail", "payload": {"tier": "shell_swap"}},
    # v2.28：开火打断装填三档（判据在 arbiter._reload_interrupt_tier_for）
    {"name": "reload_detail|interrupt_boost", "event": "reload_detail",
     "payload": {"tier": "interrupt_boost"}},
    {"name": "reload_detail|interrupt_revert", "event": "reload_detail",
     "payload": {"tier": "interrupt_revert"}},
    {"name": "reload_detail|interrupt_unknown", "event": "reload_detail",
     "payload": {"tier": "interrupt_unknown"}},
    {"name": "hp_critical|default", "event": "hp_critical"},
    {"name": "fire_cleared|default", "event": "fire_cleared"},
    {"name": "suppressed|default", "event": "suppressed"},
    {"name": "enemy_killed|one", "event": "enemy_killed", "payload": {"n": 1, "left": 3}},
    {"name": "enemy_killed|three", "event": "enemy_killed", "payload": {"n": 3, "left": 1}},
    {"name": "enemy_killed|no_payload", "event": "enemy_killed", "payload": {}},
    {"name": "ally_killed|one", "event": "ally_killed", "payload": {"n": 1, "left": 3}},
    {"name": "ally_killed|two", "event": "ally_killed", "payload": {"n": 2, "left": 0}},
    {"name": "enemy_low|default", "event": "enemy_low", "payload": {"left": 2}},
    {"name": "time_low|default", "event": "time_low"},
    # ------------------------------------------------------------ v2.23 / M3 倒计时三档
    # 一个事件 id + 三个 tier（t_left 推导值驱动；只在 time_left 缺位时用）。
    {"name": "countdown|2min", "event": "countdown", "payload": {"tier": "countdown_2min"}},
    {"name": "countdown|1min", "event": "countdown", "payload": {"tier": "countdown_1min"}},
    {"name": "countdown|30s", "event": "countdown", "payload": {"tier": "countdown_30s"}},
    {"name": "team_behind|default", "event": "team_behind"},
    # ------------------------------------------------------------ 人数差 6 档（v1.30 / US-005）
    # 6 档判定本身在 ``test_numbers_matrix_v130``；这里只留"每档长什么样"的逐字快照。
    {"name": "team_numbers|big_advantage", "event": "team_numbers",
     "payload": {"tier": "big_advantage", "ally": 13, "enemy": 3}},
    {"name": "team_numbers|cleared", "event": "team_numbers",
     "payload": {"tier": "big_advantage", "ally": 13, "enemy": 0}},
    {"name": "team_numbers|small_advantage", "event": "team_numbers",
     "payload": {"tier": "small_advantage", "ally": 13, "enemy": 11}},
    {"name": "team_numbers|even", "event": "team_numbers",
     "payload": {"tier": "even", "ally": 8, "enemy": 8}},
    {"name": "team_numbers|small_disadvantage", "event": "team_numbers",
     "payload": {"tier": "small_disadvantage", "ally": 6, "enemy": 8}},
    {"name": "team_numbers|big_disadvantage", "event": "team_numbers",
     "payload": {"tier": "big_disadvantage", "ally": 3, "enemy": 9}},
    {"name": "team_numbers|wave", "event": "team_numbers",
     "payload": {"tier": "wave", "ally": 5}},
    {"name": "team_numbers|unknown", "event": "team_numbers",
     "payload": {"tier": "unknown", "ally": 5}},
    {"name": "team_numbers|missing_numbers", "event": "team_numbers",
     "payload": {"tier": "even", "ally": 8}},
    {"name": "team_numbers|bogus_tier", "event": "team_numbers",
     "payload": {"tier": "sure_win", "ally": 8, "enemy": 8}},
    # ------------------------------------------------------------ 二阶静默（v2.18 / C4）
    {"name": "idle_company|default", "event": "idle_company"},
)


def render_matrix(arbiter_mod: Any, state_reader: Any) -> dict[str, str | None]:
    """跑完整份矩阵，返回 ``{case_name: 渲染出来的句子或 None}``。"""
    return {case["name"]: _render_one(arbiter_mod, state_reader, case) for case in CASES}


def _render_one(arbiter_mod: Any, state_reader: Any, case: dict[str, Any]) -> str | None:
    """单格：全新仲裁器 + 显式 ``now``，保证"同输入同输出"。"""
    # v1.30 / US-004：队伍事件默认静音；矩阵要逐字留证它们的措辞，所以显式打开
    # （产品默认值由 ``test_team_events_v130`` 单独锁）。
    arbiter = arbiter_mod.Arbiter(min_gap_s=0.0, team_events_enabled=True, **(case.get("arbiter") or {}))
    # 先用一个空帧把"局"定下来：``observe`` 第一帧会走 ``_reset``（arena 变化），
    # 把 ``_kills`` 清零 —— 预置的击杀数必须写在它之后，否则"第 N 个"永远是 1。
    arbiter.observe(
        state_reader.Frame(
            status=state_reader.STATUS_OK,
            schema=1,
            seq=0,
            ts=999.0,
            mode="battle",
            arena_id="arena-golden",
            me={},
            events=(),
        ),
        -1.0,
    )
    arbiter._kills = int(case.get("kills", 0))
    seq = int(case.get("seq", 1))
    main_seq = seq
    me = case.get("me", {"vehicle_name": "WZ-219", "health_ratio": 0.9})
    pre_events = tuple(case.get("pre_events") or ())
    main_at = 0.0
    # v2.40：``pre_events`` = 主事件之前要喂的事件（每条独占一帧）。
    # 目前只给 ``you_shot|blocked_single`` 用：先来一发 ``you_fired`` 撑起开火序列，
    # 再来 ``you_shot dmg=0``；两帧之间留 0.1s，事件 seq 仍然全局单调。
    # ⚠️ 没有 pre_events 的格子 seq / 时刻**一个字节都不动**（快照锚点）。
    for offset, pre in enumerate(pre_events):
        main_seq += 1
        arbiter.observe(
            state_reader.Frame(
                status=state_reader.STATUS_OK,
                schema=1,
                seq=main_seq,
                ts=1000.0,
                mode=case.get("mode", "battle"),
                arena_id="arena-golden",
                me=me,
                team=case.get("team"),
                arena=case.get("arena"),
                result=case.get("result"),
                events=(
                    {
                        "seq": main_seq,
                        "id": pre["id"],
                        "ts": 1000.0,
                        "payload": dict(pre.get("payload") or {}),
                    },
                ),
            ),
            0.1 * offset,
        )
        main_at = 0.1 * (offset + 1)
    if pre_events:
        main_seq += 1
    payload = dict(case.get("payload") or {})
    rel_deg = case.get("rel_deg")
    if rel_deg is not None:
        yaw = arbiter_mod.wrap_pi(math.radians(float(rel_deg)) + _HULL_YAW - math.pi)
        payload = {"yaw": yaw, "yaw_deg": math.degrees(yaw), "hull_yaw": _HULL_YAW, **payload}
    event = {
        "seq": main_seq,
        "id": case["event"],
        "ts": 1000.0,
        "payload": payload,
    }
    frame = state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=main_seq,
        ts=1000.0,
        mode=case.get("mode", "battle"),
        arena_id="arena-golden",
        me=me,
        team=case.get("team"),
        arena=case.get("arena"),
        result=case.get("result"),
        events=(event,),
    )
    text = arbiter.observe(frame, main_at)
    flush_s = case.get("flush_s")
    if flush_s is not None:
        # v2.33：burst 合并类事件要等"静默满 BURST_GAP_S"才出口 —— 再喂一帧**不带任何
        # 事件**的同局面帧（不构造新事件、不改任何状态），让那条边沿成立。
        quiet = state_reader.Frame(
            status=frame.status,
            schema=frame.schema,
            seq=main_seq + 1,
            ts=frame.ts,
            mode=frame.mode,
            arena_id=frame.arena_id,
            me=frame.me,
            team=frame.team,
            arena=frame.arena,
            result=frame.result,
            events=(),
        )
        text = arbiter.observe(quiet, float(flush_s))
    return text
