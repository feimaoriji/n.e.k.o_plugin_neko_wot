"""载具机制常量：断带/断轮设备位与分层阈值、机制开场/切换话术档位表。

纯数据表，无副作用；由 :mod:`.arbiter` 导入使用。
"""

# ============================================================ v2.20 / P3 断带 + 机制
#
# 只消费协议 #5.1b / #5.4 已经存在的字段：``you_hit.crits_devices`` /
# ``crits_count`` / ``crits`` / ``blocked``、``me.mech``、``mode_switched.mech``。
# ⛔ v2.20 这一块不造 ``canMakeDualShot`` / 过热温度这类清单外字段；
# ``hull_yaw`` 是协议 v1.44 **已有的只读字段**，v2.22 / M1（见下方 v2.22 段）才消费。

# ---- 断带 / 断轮双层播报 ----
# 设备名 = ``VEHICLE_DEVICE_TYPE_NAMES`` 里的 track / wheel（#5.1b 原文，小写）。
# 位掩码：criticalDevices = mask & 4095；destroyedDevices = (mask >> 12) & 4095。
TRACK_DEVICE_BITS: dict[str, int] = {"track": 1 << 4, "wheel": 1 << 9}
TRACK_DESTROYED_SHIFT = 12
TRACK_BREAK_WINDOW_S = 15.0
TRACK_BREAK_MAX_PER_WINDOW = 2
TRACK_BREAK_TIERS: tuple[str, ...] = (
    "track_critical",
    "track_destroyed",
    "wheel_critical",
    "wheel_destroyed",
)
TRACK_BREAK_TIER_SET = frozenset(TRACK_BREAK_TIERS)

# ---- 机制话术分档 ----
# 机制话术（开场 + 切换）单独计数：单局 ≤6 句。
MECH_MAX_LINES_PER_BATTLE = 6
# ``me.mech`` 的 25 个固定 key → 开场档位。unknown / [] 不在表里 = 不说。
#
# ⚠️ key 的权威清单**只有一个**：mod 仓 ``data/vehicles_mech.json`` 的 ``classes``
# （v2.21 时 36 类、XI 28 台全覆盖）。⛔ 不许按公告或车名里的叫法自造 key：
#   * BZ-79 那门"可充能火箭助推"在 mod 侧叫 ``nitro_charge``，**不叫** ``turbo_energy``
#     （后者在 mod 仓全库零命中）；
#   * Executor 的"高压涡轮助冲"在 mod 侧是 ``wheeled_dash``，别另起名字。
# 新 key 必须先在 mod 侧存在，再进这张表（``tests/test_companion_v221.py`` 逐键去核）。
#
# 表外的 key 一律**保持静默**（``limited_repair`` / ``accuracy_stacks`` /
# ``target_designator`` / ``stance_dance`` / ``extra_reload`` / ``reload_bonus`` /
# ``concentration`` / ``improved_ramming`` …）：话术越少越好，宁可不说。
MECH_OPENING_TIERS: dict[str, str] = {
    # ---- v2.21：XI 专属机制（16 类，键名与 vehicles_mech.json 逐字一致）----
    "eaf": "mech_eaf",                    # 外部供弹（BV-111）
    "mpcs": "mech_mpcs",                  # 多包充能击发（Gorilla）
    "jet_boost": "mech_jet_boost",        # 分级喷气助推（PTZ-78）
    "coax_rocket": "mech_coax_rocket",    # 同轴火箭（五式4型）
    "forced_load": "mech_forced_load",    # 强制装填（CAV mod.71）
    "propellant": "mech_propellant",      # 感应推进器（Fauteur）
    "burst_charge": "mech_burst_charge",  # 蓄能连发（黑岩 / 囊鼠）
    "charge_shot": "mech_charge_shot",    # 蓄力射击（432工程U）
    "nitro_charge": "mech_nitro_charge",  # 可充能火箭助推（BZ-79）
    "overheat": "mech_overheat",          # 过热冷却（鹿角虫）
    "pillbox": "mech_pillbox",            # 三态碉堡（Strv 107-12）
    "irst": "mech_irst",                  # 红外搜索跟踪（WZ-219）
    "auto_siege": "mech_auto_siege",      # 自动模式切换（STK-2 等）
    "shell_switch": "mech_shell_switch",  # 弹种参数切换（Pz.70-120）
    "power_mode": "mech_power_mode",      # 动力模式（AT-FV230）
    "wheeled_dash": "mech_wheeled_dash",  # 轮式冲刺（Executor）
    # ---- v2.20 / P3：九类通用机制（原样保留，一个字没动）----
    "twin_gun": "mech_twin_gun",
    "twin_gun_switch": "mech_twin_gun_switch",
    "rocket": "mech_rocket",
    "hydro": "mech_hydro",
    "susp_auto": "mech_susp_auto",
    "wheeled": "mech_wheeled",
    "drum": "mech_drum",
    "autoreload": "mech_autoreload",
    "auto_cannon": "mech_auto_cannon",
}
# 多机制车只出一句：按这个固定顺序挑第一个认识的 key（不猜、不拼接）。
# v2.21：XI 专属机制排最前 —— 一台车同时有 ``wheeled`` 和 ``wheeled_dash`` 时，
# 说"轮式冲刺"（新东西）而不是"轮式车跑得快"（旧泛化句）。
MECH_OPENING_ORDER: tuple[str, ...] = (
    "eaf",
    "mpcs",
    "jet_boost",
    "coax_rocket",
    "forced_load",
    "propellant",
    "burst_charge",
    "charge_shot",
    "nitro_charge",
    "overheat",
    "pillbox",
    "irst",
    "auto_siege",
    "shell_switch",
    "power_mode",
    "wheeled_dash",
    "twin_gun",
    "twin_gun_switch",
    "auto_cannon",
    "drum",
    "autoreload",
    "wheeled",
    "rocket",
    "hydro",
    "susp_auto",
)
# ``mode_switched.mech`` 的五个已知值 → (切入档, 切回档)。
# ⛔ twinGun / dualGun 说的是“切换模式”这件事，话术里不许出现“齐射”
# （协议没有 canMakeDualShot）。
MECH_SWITCH_TIERS: dict[str, tuple[str, str]] = {
    "twinGun": ("twin_gun_on", "twin_gun_off"),
    "dualGun": ("dual_gun_on", "dual_gun_off"),
    "siege": ("siege_on", "siege_off"),
    # v2.68：``siege_kind`` 的两种亚型（零硬编码：由 mod 的组件/音效声明给出）。
    # 键名就是协议取值；渲染层只在 `siege_kind` 命中时改选它们。
    "turbine": ("turbine_on", "turbine_off"),
    "pillbox": ("pillbox_on", "pillbox_off"),
    "autocannon": ("autocannon_on", "autocannon_off"),
    "rocket": ("rocket_on", "rocket_off"),
    # v2.68（#29.56）：可调引信只播**状态陈述**，⛔ 倒计时/催打（P14）。
    # 状态来源是 mod v1.70 归一后的 ``shellCalibration``（mode_switched.mech）。
    "shellCalibration": ("fuze_on", "fuze_off"),
}

# ============================================================ v2.60 / mech_boost
#
# mod 新事件 ``mech_boost``（payload 四键）::
#
#     {"mech": "rocket" | "nitro_charge", "state": "on" | "off", "source": ..., "uses_left": int|null}
#
# **两支车种语义完全不同，话术绝不许混**（用户口述 + 2026-11-22 真机实测）：
#
#   * ``rocket`` —— BZ-75「神威勇武」：**限次、不可关**。按一次扣 1（屏幕上那个数字
#     就是剩余次数），固定 ~11 s **自动结束**。所以 ``state=off`` 只能读成"助推结束了"，
#     ⛔ 一个字都不许说"关/收了/关掉"（这车关不掉，说了就是编事实）；
#   * ``nitro_charge`` —— BZ-79：**可充能（冷却）、可开关**。``on`` / ``off`` 都是
#     玩家自己按的，所以照实说"开了/收了"。
#
# ⚠️ 键名 ``rocket`` / ``nitro_charge`` 与 mod 仓 ``data/vehicles_mech.json`` 的
# ``classes`` 逐字一致（``me.mech`` 开场自述用的是同一套 key，见上面的
# ``MECH_OPENING_TIERS``）；⛔ 表外的 mech（``eaf`` / ``turret`` / 自造名…）本事件
# **一个字都不说**，只留一行 ``drop mech_boost reason=unknown_mech(...)`` 日志。
MECH_BOOST_EVENT_ID = "mech_boost"
MECH_BOOST_STATE_ON = "on"
MECH_BOOST_STATE_OFF = "off"
MECH_BOOST_STATES = frozenset({MECH_BOOST_STATE_ON, MECH_BOOST_STATE_OFF})
# 抖动窗（秒）：客户端会一次按下发出两条（4Hz 写 + 0.25s 采样，on/off 之间实测 < 1 s）。
# 两条 ``on`` 之间、或 ``on`` ↔ ``off`` 的间隔小于它 → 丢弃（留一行 reason）。
# v2.68：超过这条窗的**同向状态不再去重** —— 玩家每次按键都是独立意图（BZ-75 一局
# 6 次助推，旧 ``same_state`` 让第 2~6 次全哑）；密度只靠本窗 + 同文本去重 + min_gap。
MECH_BOOST_JITTER_S = 1.5
# mech → (开档, 带次数档 / None = 这一支不提次数, 结束档)。
# ⛔ 只有 ``rocket`` 有"还剩 N 次"这一档：限次才是它的核心语义；``nitro_charge``
# 是可充能（冷却），没有"次数"可数，多提一句就是编。
MECH_BOOST_TIERS: dict[str, tuple[str, str | None, str]] = {
    "rocket": ("rocket_on", "rocket_on_uses", "rocket_off"),
    "nitro_charge": ("nitro_on", None, "nitro_off"),
}
MECH_BOOST_MECHS = frozenset(MECH_BOOST_TIERS)
# "这一档说的是 state=on"的档位集合（``_commit`` 用它推进去重状态，⛔ 不靠后缀猜）。
MECH_BOOST_ON_TIERS = frozenset(
    tier for on_tier, uses_tier, _off in MECH_BOOST_TIERS.values() for tier in (on_tier, uses_tier) if tier
)

# ============================================================ v2.62 / 过热（me.heat）
#
# 数据源是 ``state.json`` 的 ``me.heat``（**数据一直在采、插件从来没消费过**）::
#
#     {"max": 100.0, "value": <float>, "overheated": <bool>}
#
# 真机实证（2026-11-22 17:49，Ares 90 C）：温度每 ~0.3 s **+11**，撞到 ``max`` 触发
# 过热；松手后 ``100 → 99.5 → 86.9 → 48.8 → 0``，约 **18 秒回零**。
#
# ⚠️ **只做 A（到顶）+ C（凉回来）两档，不做临界预警**（作者 2026-11-22 亲口）：
# 插件把文本推给猫娘 → 她真正用 TTS 说出来，链路实测**约 15 秒**；"80% 预警"这种
# 临界提示说出来时早就过了，纯废。所以话术一律写成**状态陈述**（"炮管烫了"／
# "凉下来了"），⛔ 不许写"立刻停止"这类时限指令（15 秒后说"快停"很可笑）。
HEAT_OVERHEATED_EVENT_ID = "mech_heat_overheated"
HEAT_COOLED_EVENT_ID = "mech_heat_cooled"
# 只有 ``overheated`` **缺键/脏值**时才用的回退判据（权威信号永远优先）。
HEAT_OVERHEAT_RATIO = 0.99
# "凉回来"的口径（v2.66 改）：**当前** ``value <= 1.0``（回到零附近，没在过热锁定里）。
# 一直就是 0 的车（冷车）不会被念成"凉下来了" —— 拦住它的是下面的峰值阀门。
HEAT_COOLED_VALUE = 1.0
# ---- v2.66（作者 2026-11-22 20:1x 口径）：C 档改成**本轮峰值**判据，不做 A/C 配对 ----
# 三条原话：① 配对（先说过「烫了」才准说「凉」）不行 —— A 被 gap/额度压掉时，
# 「凉下来了」= 又能开火了，却永远说不出来（该说的没说）；
# ② 卡在临界、没过热但接近过热后冷下来，也要能说一句；
# ③ 每次只打到 20% 就回零也报 = 噪声，不许。
# 唯一同时满足三条的判据 = **本轮峰值占比**：本轮 peak >= 50% × max 才值得提。
HEAT_COOLED_PEAK_RATIO = 0.5
# 诊断 trace 的 0.1 台阶（峰值占比跨过 0.1/0.2/…/1.0 时打一行，见 ``HEAT_TRACE_INTERVAL_S``）
HEAT_PEAK_STEP = 0.1
# heat trace 的限流行间隔（秒）：同一原因 5 秒内只打一行，⛔ 纯日志、不影响判据。
HEAT_TRACE_INTERVAL_S = 5.0
# A/C **共用**的一条间隔（秒）：两次之间不足这么久只算同一次，丢弃并留 reason。
# v2.67：取消每局 2 句额度 —— 过热是战斗中频繁状况，唯一密度闸就是这条间隔。
HEAT_LINE_GAP_S = 10.0
# v2.67：热管理 drop 日志限流窗口（秒）——**同一个 reason** 最多一行（照
# ``_reload_trace`` 的写法，钟用 ``observe()`` 的 ``now``）；4Hz 逐帧 drop 会刷爆日志。
HEAT_DROP_LOG_INTERVAL_S = 10.0
