"""v2.58：N.E.K.O 面板（Hosted UI）用的 **schema / 白名单 / 三档预设 / 取值收口**。

这个模块只放**纯数据 + 纯函数**：不 import 宿主、不读盘、不碰网络，单元测试可以直接
``parse(updates)``。插件壳 :mod:`__init__` 负责把它挂到 ``@ui.context`` / ``@ui.action`` 上。

口径（v2.58 面板规格：白名单与预设）：

* **可写键只有** :data:`PANEL_KEYS` 里这 18 个（未知键一律 :class:`PanelError`，
  绝不静默吞掉）；
* 数值**越界裁剪**到边界（沿用 ``settings.parse_settings`` 的容错风格），
  非法枚举值报错 —— 枚举写错是"用户点错了"，不是"配置写坏了"；
* 三档预设「安静 / 标准 / 话多」走**同一条** ``update_config`` 写路径（不另造一条）；
  「标准」逐值等于 ``settings.DEFAULTS``（有测试锁）；
* **v2.59 展示层**：:func:`display_text` / :func:`display_status` 只处理**面板展示副本**
  （``{MASTER_NAME}`` 消毒，播报原文不经过这里）；:func:`reason_text` 把决策原因翻成
  「中文短语（原始键）」，未收录的键原样显示。
* **阶段 1 / mod 安装体检**：:func:`probe_action_payload` 是 ``probe_mod`` 动作的返回值
  （判决全在 :mod:`neko_wot.mod_probe`）；:func:`normalize_game_dir` 是 ``set_game_dir``
  动作的取值收口（``wot_game_dir`` **不在** :data:`PANEL_KEYS`，见下面那段注释）。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .mod_probe import probe
from .settings import DEFAULTS, INTERRUPT_MODES

#: 「说话多少」那 14 个键 + 「插话与运行」的 3 个键（**顺序即面板顺序**）。
SPEECH_KEYS: tuple[str, ...] = (
    "min_gap_s",
    "idle_fill_s",
    "idle_deep_s",
    "speech_budget_per_battle",
    "speech_burst_max",
    "team_events_enabled",
    "m4_reload_detail",
    "countdown_enabled",
    "hit_reaction_enabled",
    "team_behind_tiers_enabled",
    "history_enabled",
    # v2.75：开场「均伤」两档的总闸（默认关；账本 dmg 样本太少、口径也与营地不同）。
    "battle_start_average_enabled",
    "recap_enabled",
    "debug_log",
)

INTERRUPT_KEYS: tuple[str, ...] = ("interrupt_mode", "dry_run", "replay_silent")

#: v2.80 追加：mod 安装页相关的可写开关（目前只有自动扫描）。
MOD_KEYS: tuple[str, ...] = ("auto_scan",)

PANEL_KEYS: tuple[str, ...] = SPEECH_KEYS + INTERRUPT_KEYS + MOD_KEYS

#: 数值键 → ``(下限, 上限, 是否整数)``。边界按面板规格（**不是** settings 里那套更宽的
#: 物理边界）：面板上滑块拖到底就是这里的最值。
NUMERIC_BOUNDS: dict[str, tuple[float, float, bool]] = {
    "min_gap_s": (0.5, 20.0, False),
    "idle_fill_s": (0.0, 120.0, False),
    "idle_deep_s": (0.0, 300.0, False),
    "speech_budget_per_battle": (0.0, 200.0, True),
    "speech_burst_max": (1.0, 20.0, True),
}

#: 布尔键（面板上是 Switch）。
BOOL_KEYS: frozenset[str] = frozenset(
    {
        "team_events_enabled",
        "m4_reload_detail",
        "countdown_enabled",
        "hit_reaction_enabled",
        "team_behind_tiers_enabled",
        "history_enabled",
        "battle_start_average_enabled",
        "recap_enabled",
        "debug_log",
        "dry_run",
        "replay_silent",
        # v2.80 追加：自动扫描开关（关掉 = 跳过固定盘扫描段）。
        "auto_scan",
    }
)

#: 枚举键 → 合法值（顺序即下拉/分段控件的顺序）。
ENUM_KEYS: dict[str, tuple[str, ...]] = {"interrupt_mode": INTERRUPT_MODES}

#: 三档预设（面板规格）。「标准」必须逐值等于 ``settings.DEFAULTS``（有测试锁）。
PRESETS: dict[str, dict[str, Any]] = {
    "quiet": {
        "min_gap_s": 8.0,
        "idle_fill_s": 45.0,
        "idle_deep_s": 0.0,
        "speech_budget_per_battle": 15,
        "speech_burst_max": 2,
        "team_events_enabled": False,
        "m4_reload_detail": False,
    },
    "normal": {
        "min_gap_s": 2.0,
        "idle_fill_s": 10.0,
        "idle_deep_s": 60.0,
        "speech_budget_per_battle": 40,
        "speech_burst_max": 3,
        "team_events_enabled": False,
        "m4_reload_detail": True,
    },
    "talkative": {
        "min_gap_s": 1.0,
        "idle_fill_s": 5.0,
        "idle_deep_s": 45.0,
        "speech_budget_per_battle": 0,
        "speech_burst_max": 6,
        "team_events_enabled": True,
        "m4_reload_detail": True,
    },
}

#: 面板 schema：前端**只按 kind 渲染**，不写死任何一份表单。
#: ``group`` 只决定放在哪张卡里（``speech`` = 说话多少 / ``interrupt`` = 插话与运行）。
SCHEMA: tuple[dict[str, Any], ...] = (
    {
        "key": "min_gap_s",
        "group": "speech",
        "kind": "slider",
        "min": 0.5,
        "max": 20.0,
        "step": 0.5,
        "label": "最短间隔（秒）",
        "label_en": "Minimum gap (s)",
        "help": "两句话之间至少隔多久。调大 = 更安静；调小 = 更爱接话。",
        "help_en": "Minimum seconds between two lines. Larger = quieter.",
    },
    {
        "key": "idle_fill_s",
        "group": "speech",
        "kind": "slider",
        "min": 0.0,
        "max": 120.0,
        "step": 5.0,
        "label": "空闲填空间隔（秒）",
        "label_en": "Idle fill interval (s)",
        "help": "这么久没说话之后，状态类提示（info 档）才允许补一句；0 = 不做这道闸。",
        "help_en": "After this many quiet seconds, info-level fillers may speak. 0 = no gate.",
    },
    {
        "key": "idle_deep_s",
        "group": "speech",
        "kind": "slider",
        "min": 0.0,
        "max": 300.0,
        "step": 5.0,
        "label": "静默陪伴间隔（秒）",
        "label_en": "Quiet companionship interval (s)",
        "help": "完全不依赖战况的「我在」那句，两局之间最多隔这么久说一次；0 = 关掉。",
        "help_en": "How often the battle-independent \"I'm here\" line may appear. 0 = off.",
    },
    {
        "key": "speech_budget_per_battle",
        "group": "speech",
        "kind": "number",
        "min": 0,
        "max": 200,
        "step": 1,
        "label": "单局句数上限",
        "label_en": "Lines per battle",
        "help": "一局最多说几句；0 = 不限。",
        "help_en": "Maximum lines per battle. 0 = unlimited.",
    },
    {
        "key": "speech_burst_max",
        "group": "speech",
        "kind": "number",
        "min": 1,
        "max": 20,
        "step": 1,
        "label": "30 秒内句数上限",
        "label_en": "Lines per 30 s",
        "help": "滑动窗口（30 秒）内最多几句；1–20。",
        "help_en": "Maximum lines inside the 30 s sliding window (1-20).",
    },
    {
        "key": "team_events_enabled",
        "group": "speech",
        "kind": "bool",
        "label": "播报队友战果",
        "label_en": "Announce teammate results",
        "help": "队友击杀 / 队友阵亡也念一句（info 档，不抢自己的话）。默认关。",
        "help_en": "Also announce teammate kills/deaths at info level. Off by default.",
    },
    {
        "key": "m4_reload_detail",
        "group": "speech",
        "kind": "bool",
        "label": "装填细节播报",
        "label_en": "Reload detail",
        "help": "「最后一发 / 弹鼓空了 / 装满了」这类弹鼓与自动装填机细节。",
        "help_en": "Drum / autoreloader details such as last round, drum empty, full.",
    },
    {
        "key": "countdown_enabled",
        "group": "speech",
        "kind": "bool",
        "label": "倒计时播报",
        "label_en": "Countdown announcements",
        "help": "最后 2 分钟 / 1 分钟 / 30 秒的提醒（每档每局一次）。",
        "help_en": "Reminders at 2 min / 1 min / 30 s left (once each per battle).",
    },
    {
        "key": "hit_reaction_enabled",
        "group": "speech",
        "kind": "bool",
        "label": "受击反应分档",
        "label_en": "Hit reaction tiers",
        "help": "被打得狠时换更重的说法；关掉退回纯血量播报。",
        "help_en": "Heavier wording for big hits. Off = plain health lines.",
    },
    {
        "key": "team_behind_tiers_enabled",
        "group": "speech",
        "kind": "bool",
        "label": "劣势细分",
        "label_en": "Disadvantage tiers",
        "help": "落后时按差距分档；关掉只保留一句「落后了」。",
        "help_en": "Split disadvantage wording by margin. Off = one plain line.",
    },
    {
        "key": "history_enabled",
        "group": "speech",
        "kind": "bool",
        "label": "战绩账本",
        "label_en": "Battle ledger",
        "help": "记本车均伤 / 局数，用于开场人格化与关怀；关掉 = 不读不写账本文件。",
        "help_en": "Keep per-vehicle averages for persona and care lines. Off = no ledger IO.",
    },
    {
        "key": "battle_start_average_enabled",
        "group": "speech",
        "kind": "bool",
        "label": "开场报本车均伤",
        "label_en": "Opening line: vehicle average",
        "help": "开场念本车历史均伤（数据未稳，默认关）。",
        "help_en": "Say this vehicle's historical average damage in the opening line "
        "(data not stable yet; off by default).",
    },
    {
        "key": "recap_enabled",
        "group": "speech",
        "kind": "bool",
        "label": "结算复盘",
        "label_en": "Battle recap",
        "help": "结算时按战果说不同的话；关掉回到默认结算句。",
        "help_en": "Vary the end-of-battle line by result. Off = default recap line.",
    },
    {
        "key": "debug_log",
        "group": "speech",
        "kind": "bool",
        "label": "决策日志",
        "label_en": "Decision log",
        "help": "把候选 / 丢弃原因 / 说出口写进插件日志（排障用，不影响播报）。",
        "help_en": "Write candidates, drop reasons and spoken lines to the plugin log.",
    },
    {
        "key": "interrupt_mode",
        "group": "interrupt",
        "kind": "enum",
        "options": [
            {
                "value": "off",
                "label": "不打断",
                "label_en": "Never interrupt",
            },
            {
                "value": "critical",
                "label": "仅危急可打断（默认）",
                "label_en": "Critical only (default)",
            },
            {
                "value": "all",
                "label": "允许打断（不推荐）",
                "label_en": "Allow interruptions (not recommended)",
            },
        ],
        "label": "插话策略",
        "label_en": "Interruption policy",
        "help": "「不打断」= 连阵亡句也排队；「仅危急」= 只有 critical 无视间隔；"
        "「允许打断」= warning 档也能无视间隔直接插话。",
        "help_en": "Never = even critical lines queue. Critical only = critical bypasses the gap. "
        "Allow = warning lines may also bypass the gap.",
    },
    {
        "key": "dry_run",
        "group": "interrupt",
        "kind": "bool",
        "label": "安全试跑（只记日志）",
        "label_en": "Dry run (log only)",
        "help": "打开后一句都不投给猫娘，只在插件日志里写「本应说出」。调参时先用它验证。",
        "help_en": "When on, nothing is delivered; the log records what would have been said.",
    },
    {
        "key": "replay_silent",
        "group": "interrupt",
        "kind": "bool",
        "label": "回放期间静音",
        "label_en": "Silence during replays",
        "help": "回放（录像）期间完全不播报、也不写战报账本。默认开；关掉 = 回到旧行为"
        "（回放里的结算结果仍可能播）。",
        "help_en": "While a replay is playing, say nothing at all and skip the battle ledger. "
        "On by default; off restores the old behaviour (the result line may still speak).",
    },
    {
        "key": "auto_scan",
        "group": "mod",
        "kind": "bool",
        "label": "允许自动扫描游戏目录",
        "label_en": "Auto-scan for the game folder",
        "help": "找不到游戏时是否扫描本地固定盘的常见目录（最多 0.8 秒、每个目录最多 2000 项）。"
        "关掉只查配置 / 启动器 / 注册表，面板不再为扫描多等。",
        "help_en": "When the game folder is unknown, scan common folders on local fixed drives "
        "(at most 0.8 s, 2000 entries per folder). Off = only config / launcher / registry.",
    },
)


class PanelError(ValueError):
    """面板动作的参数错误（``update_config`` 用 ``Err`` 回给前端）。"""


def schema_payload() -> list[dict[str, Any]]:
    """面板 schema 的**完整**形态（中英两套标签都给前端，前端按语言自取）。

    v2.77 起面板分成四页（``ui/overview.tsx`` / ``mod_panel.tsx`` / ``config_panel.tsx``
    / ``logs_panel.tsx``），这份 schema 只给「配置」页用；前端按 ``props.locale`` 自取
    ``label`` / ``help``（中文）或 ``label_en`` / ``help_en``（非中文）—— 四页拿到的
    结构完全一样，**只按 kind 渲染**，谁都不许自己再写一份表单。
    """
    result: list[dict[str, Any]] = []
    for item in SCHEMA:
        entry: dict[str, Any] = {
            "key": item["key"],
            "group": item["group"],
            "kind": item["kind"],
            "label": item["label"],
            "label_en": item["label_en"],
            "help": item["help"],
            "help_en": item["help_en"],
        }
        for key in ("min", "max", "step"):
            if key in item:
                entry[key] = item[key]
        if "options" in item:
            entry["options"] = [
                {
                    "value": option["value"],
                    "label": option["label"],
                    "label_en": option["label_en"],
                }
                for option in item["options"]
            ]
        result.append(entry)
    return result


def defaults_for_panel() -> dict[str, Any]:
    """白名单里每个键的**出厂默认值**（前端「恢复默认」与预设高亮用）。"""
    return {key: DEFAULTS[key] for key in PANEL_KEYS}


def settings_for_panel(settings: Any) -> dict[str, Any]:
    """白名单里每个键的**当前生效值**（从 ``settings.Settings`` 取）。"""
    return {key: getattr(settings, key) for key in PANEL_KEYS}


def _coerce_number(key: str, value: object) -> int | float:
    low, high, is_int = NUMERIC_BOUNDS[key]
    if isinstance(value, bool):
        raise PanelError(f"{key} 只接受数字：{value!r}")
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            raise PanelError(f"{key} 只接受数字：{value!r}") from None
    else:
        raise PanelError(f"{key} 只接受数字：{value!r}")
    # NaN / inf 也要收口（前端理论上不会发，但动作接口是公开的）。
    if number != number or number in (float("inf"), float("-inf")):
        raise PanelError(f"{key} 只接受有限数字：{value!r}")
    clamped = min(max(number, low), high)
    return int(round(clamped)) if is_int else float(clamped)


def normalize_updates(raw: object) -> dict[str, Any]:
    """把前端/预设给的 ``{key: value}`` 收口成**只含白名单键**的更新字典。

    * 未知键 → :class:`PanelError`（⛔ 不静默吞）；
    * 数值越界 → 裁剪到 :data:`NUMERIC_BOUNDS`；
    * 布尔只收 ``bool``；枚举只收 :data:`ENUM_KEYS` 里的值；
    * 空更新也报错（「什么都没改」不该回一个假的成功）。
    """
    if not isinstance(raw, Mapping):
        raise PanelError("updates 必须是对象")
    unknown = [str(key) for key in raw if key not in PANEL_KEYS]
    if unknown:
        raise PanelError(f"这些键不允许从面板修改：{', '.join(sorted(unknown))}")
    if not raw:
        raise PanelError("没有任何要更新的键")
    updates: dict[str, Any] = {}
    for key, value in raw.items():
        if key in BOOL_KEYS:
            if not isinstance(value, bool):
                raise PanelError(f"{key} 只接受 true/false：{value!r}")
            updates[key] = value
        elif key in NUMERIC_BOUNDS:
            updates[key] = _coerce_number(key, value)
        elif key in ENUM_KEYS:
            allowed = ENUM_KEYS[key]
            text = value.strip().lower() if isinstance(value, str) else None
            if text not in allowed:
                raise PanelError(f"{key} 只接受 {'/'.join(allowed)}：{value!r}")
            updates[key] = text
        else:  # pragma: no cover - PANEL_KEYS 里的每个键都该被上面三类覆盖
            raise PanelError(f"{key} 没有登记取值规则")
    return updates


# ===================================================================== v2.59：展示层
#
# 背景（2026-11-22 真机截图）：「最近一句 / 最近决策」把 ``{MASTER_NAME}，我在呢，
# 慢慢来。`` 原样印在面板上。语音链本身没问题 —— 宿主在**注入边界**把它展开成
# 「作者，…」；坏的是面板直接显示了插件内部那句带占位符的原文。
#
# 两条硬规矩（改这一段之前先读）：
#
# 1. 插件**绝不**替换占位符再送出去。``{MASTER_NAME}`` / ``{LANLAN_NAME}`` 归宿主展开
#    （``plugin/sdk/plugin/base.py`` 的 Role-aware text 契约；``phrases.py`` 顶部注释与
#    ``tests/test_phrases_table.py`` 都钉着这条）。本段函数**只允许**作用于面板展示副本。
# 2. 展示副本与播报原文是**两个东西**：``_push_voice`` / ``_record_decision`` / 决策环形
#    缓冲里的 ``text`` 必须仍是原文。⛔ 别为了"顺手统一"把 :func:`display_text` 塞进
#    ``_speak`` / ``_push_voice`` / ``phrases.render_line`` —— 那会让猫娘把
#    「{MASTER_NAME}」原样念给玩家听。

#: 宿主在注入边界展开的主人称呼占位符（**只许在展示副本上处理**）。
MASTER_NAME_PLACEHOLDER = "{MASTER_NAME}"
#: 宿主若把主人名字暴露成这些字段，就用它替换。⚠️ 见 :func:`resolve_master_name`。
MASTER_NAME_KEYS: tuple[str, ...] = ("master_name", "user_name", "nickname")

# 占位符两侧要一起收掉的"逗号 / 空格"（句子里紧随其后的那个）。
_COMMA_CHARS = "，,、"
_SEPARATOR_CHARS = _COMMA_CHARS + " \t\u3000"
# 句末 / 分句标点：收敛 ``，。`` 这类重复时保留它们。
_TERMINAL_CHARS = "。！？…；：!?;:"

_COMMA_RUN_RE = re.compile(r"[，,、]{2,}")
_COMMA_BEFORE_TERMINAL_RE = re.compile(r"[，,、]+([。！？…；：!?;:])")
_TERMINAL_BEFORE_COMMA_RE = re.compile(r"([。！？…；：!?;:])[，,、]+")
_SPACE_RUN_RE = re.compile(r"[ \t\u3000]{2,}")
_SECONDS_RE = re.compile(r"剩\s*([0-9]+(?:\.[0-9]+)?)\s*s")
_LAST_RE = re.compile(r"last=([^,)]+)")

#: 参数是"还剩几秒"的原因键（``剩49.2s`` → ``还差 49.2 秒``）。
_SECONDS_REASONS = frozenset(
    {
        "gap",
        "idle_fill",
        "type_cooldown",
        "death_quiet",
        "hit_merged",
        "hit_reaction_cooldown",
        "reload_detail_cooldown",
    }
)


def resolve_master_name(*sources: object) -> str | None:
    """从**显式**来源里找主人名字（``master_name`` / ``user_name`` / ``nickname``）。

    调查结论（2026-11-22）：N.E.K.O SDK **没有**把主人名字暴露给插件 ——
    ``push_message`` / ``finish`` 的 Role-aware text 文档写明"插件自己挑不对名字，
    展开必须在宿主侧"。所以真实运行里这里通常返回 ``None``，面板走"删掉占位符"那条路。

    保留这个函数，是为了明确支持**用户自己**在 ``[neko_wot]`` 段里写 ``master_name``
    这一种显式来源；⛔ 不去猜宿主内部字段（猜错名字比不显示更糟）。
    """
    for source in sources:
        if source is None:
            continue
        for key in MASTER_NAME_KEYS:
            try:
                value = source.get(key) if isinstance(source, Mapping) else getattr(source, key, None)
            except Exception:  # pragma: no cover - 坏掉的宿主对象不该把面板弄挂
                continue
            if isinstance(value, str):
                name = value.strip()
                if name:
                    return name
    return None


def _remove_one_placeholder(text: str) -> str:
    """删掉**一个**占位符 + 紧邻的**一个**逗号/空格（优先右边，其次左边）。"""
    start = text.find(MASTER_NAME_PLACEHOLDER)
    if start < 0:
        return text
    end = start + len(MASTER_NAME_PLACEHOLDER)
    if end < len(text) and text[end] in _SEPARATOR_CHARS:
        end += 1
    elif start > 0 and text[start - 1] in _SEPARATOR_CHARS:
        start -= 1
    elif (
        start > 0
        and end < len(text)
        and text[start - 1] in _TERMINAL_CHARS
        and text[end] in _TERMINAL_CHARS
    ):
        # 占位符夹在两个句末标点之间（``着火了！{MASTER_NAME}。``）：左边那个是原句的
        # 收尾，删掉它只留右边那个，免得面板上出现 ``！。``。
        start -= 1
    return text[:start] + text[end:]


def _collapse_stray_punctuation(text: str) -> str:
    """把删占位符留下的重复/悬空标点收干净（``，，`` / 句首逗号 / 空格重复）。"""
    text = text.lstrip(_SEPARATOR_CHARS)
    text = _COMMA_RUN_RE.sub("，", text)
    text = _COMMA_BEFORE_TERMINAL_RE.sub(r"\1", text)
    text = _TERMINAL_BEFORE_COMMA_RE.sub(r"\1", text)
    text = _SPACE_RUN_RE.sub(" ", text)
    shown = text.strip()
    # 整句只有占位符 + 标点（``{MASTER_NAME}。``）时，别给面板留一个孤零零的句号。
    if not shown.strip(_TERMINAL_CHARS + _SEPARATOR_CHARS):
        return ""
    return shown


def display_text(text: object, *, master_name: str | None = None) -> str:
    """把一句台词收成**面板展示副本**：``{MASTER_NAME}`` 不许原样出现在面板上。

    * 有 ``master_name`` → 直接替换成名字；
    * 没有 → 删掉占位符 + 紧邻的**一个**中文逗号/空格，再收敛重复标点：

      - ``{MASTER_NAME}，我在呢，慢慢来。`` → ``我在呢，慢慢来。``
      - ``血不多了，{MASTER_NAME}，小心点。`` → ``血不多了，小心点。``
      - ``炮弹上膛了，{MASTER_NAME}。`` → ``炮弹上膛了。``

    * 其它占位符（``{vehicle}`` / ``{kills}`` …）**一个字都不动** —— 它们由
      ``phrases.render_line`` 填，填不上的按"原样保留"口径显示，便于排障。

    ⛔ 返回值**只能**进面板。播报原文必须保持带占位符（宿主去展开），见本段顶部规矩 2。
    """
    if not isinstance(text, str) or not text:
        return ""
    name = master_name.strip() if isinstance(master_name, str) else ""
    if name:
        return text.replace(MASTER_NAME_PLACEHOLDER, name)
    shown = text
    while MASTER_NAME_PLACEHOLDER in shown:
        shown = _remove_one_placeholder(shown)
    return _collapse_stray_punctuation(shown)


#: 面板「最近决策」的原因键 → 中文短语（**键名**；参数由 :func:`reason_text` 翻成细节）。
#: 未收录的键原样显示 —— 不猜、不崩。新增 ``_log_drop`` 原因时**必须**在这里补一行
#: （``tests/test_panel_display_v259.py`` 会扫源码，漏了会红）。
REASON_LABELS: dict[str, str] = {
    # ---- 密度 / 节奏闸 ----
    "gap": "间隔闸",
    "idle_fill": "空闲闸",
    "queue_not_empty": "队列非空",
    "queue_full": "队列满了",
    "type_cooldown": "同类冷却",
    "numbers_flip_capped": "翻转额度用完",
    "repeated_text": "同一句刚说过",
    "speech_budget": "单局句数",
    "speech_burst": "30 秒窗",
    "interrupt_off": "打断已关，排队等补说",
    # ---- 自身状态 / 数据 ----
    "no_text": "没有可用台词",
    "bad_payload": "数据不完整",
    "bad_count_invariant": "整梭计数不合法",
    "forbidden_text": "台词含禁词",
    "own_state_gate": "自身状态不满足",
    "engine_switch": "换车换炮，整梭作废",
    "seen": "这条事件已经处理过",
    "no_fire_seq": "找不到对应的开火序列",
    "too_many_shots": "一梭发数超上限",
    # ---- 受击 ----
    "hit_merged": "受击合并窗",
    "hit_reaction_cap": "受击反应",
    "hit_reaction_cooldown": "受击反应冷却",
    "death_quiet": "阵亡后静默窗",
    "death_already_spoken": "阵亡只报一次",
    # ---- 整梭静默档（v2.43 / v2.53 / v2.55）----
    "single_miss": "打飞，静默",
    "single_hit_no_pen": "单发未穿，静默",
    "single_hit_no_pen_burst": "弹夹车单发未穿，静默",
    "autocannon_no_damage": "机关炮这梭没伤害，静默",
    "auto_all_ricochet_capped": "机关炮全跳额度用完",
    "clip_low_eff_capped": "低效整梭额度用完",
    "hit_in_report_off": "命中数不上报",
    # ---- 载具 / 装填 / 倒计时 / 队伍 ----
    "quota_used": "本局额度用完",
    # v2.70：``you_fuze`` 的两条静默原因（封顶 / 表外 kind）
    "fuze_cap": "引信换弹额度用完",
    "unknown_kind": "不认识的引信类型",
    # v2.71：``you_shell_params`` 的三条静默原因（封顶 / 表外 to / from == to）
    "shell_params_cap": "校炮播报额度用完",
    "unknown_subtype": "不认识的校炮类型",
    "same_subtype": "校炮类型没变",
    # v2.72：``you_sight_ready`` 的唯一静默原因（每局 6 句封顶）
    "sight_ready_cap": "红外搜索就绪额度用完",
    "drum_full_not_topped_up": "鼓满但没补到位",
    "reload_detail_cooldown": "装填细节冷却",
    "t_left_zero": "倒计时到点",
    "countdown_locked": "倒计时锁定",
    "countdown_quota_used": "倒计时额度用完",
    "team_events_off": "队友播报关着",
    "frontline_team_behind": "前线局不报落后",
    # ---- 插件层（面板自己的决策流）----
    "paused": "急停挡下",
    "dry_run": "安全试跑，只记日志",
    "test_say": "面板测试开口",
}

#: 动态原因键（键名里带目标事件 id）→ 中文短语模板。
_DYNAMIC_REASONS: tuple[tuple[str, str], ...] = (
    ("level_lost_to_", "档位让给 {target}"),
    ("same_tier_lost_to_", "同档让给 {target}"),
)


# ======================================================== 阶段 1：mod 安装体检（只读）
#
# 面板「mod 状态」卡的两个入口都收在这里，和 ``normalize_updates`` 同一条口径：
# 面板只负责**收口参数 / 给数据**，"怎么判"全在 :mod:`neko_wot.mod_probe`。
# ⚠️ ``wot_game_dir`` **不进** :data:`PANEL_KEYS`：它是自由文本路径，不适合那套
# 滑块/开关/枚举 schema，走专门的 ``set_game_dir`` 动作（面板上就是"填入游戏目录"）。
#: 面板能接受的最长游戏目录（Windows ``MAX_PATH`` 上下的量级，留点余量）。
GAME_DIR_MAX_CHARS = 260
#: 路径里不许出现的字符：换行/制表会把配置写成两行，NUL 会让 Windows API 直接报错。
_GAME_DIR_FORBIDDEN_CHARS = frozenset("\r\n\t\0")


def probe_action_payload(settings: object = None) -> dict[str, Any]:
    """``probe_mod`` 动作的返回值 —— 体检结果的**唯一**来源（薄到只剩一行，也不新造结构）。

    形状由 :func:`neko_wot.mod_probe.probe` 定死（``status`` / ``game_root`` /
    ``client_version`` / ``mods_dir`` / ``installed_version`` / ``files`` /
    ``manifest``（``checked_n`` / ``bad`` / ``missing``）/ ``config_game_dir`` /
    ``config_game_dir_valid`` / ``config_game_dir_error`` / ``config_source`` /
    ``candidates`` / ``scan_skipped`` / ``scan_timed_out`` / ``game_running`` / ``notes``）；
    前端只按这几个字段渲染，
    不自己算状态。``config_game_dir`` 是配置里手填的目录（``""`` = 没配），
    ``config_game_dir_valid`` / ``config_game_dir_error`` 说明它**像不像**游戏根
    （不像时前端顶部弹一条 warning），``config_source`` 说明这次找到的目录来自
    配置 / 配置无效已回退 / 启动器配置 / 注册表 / 盘符扫描 / 常见路径 —— 面板用它回显与报警。
    ``candidates`` 是本次发现到的全部有效目录（v2.80 追加），多于一个时面板让玩家选；
    选中后仍走 ``set_game_dir`` 落盘，不新增动作。
    ``game_running``（0.1.1 收尾）是《坦克世界》进程三态：``True`` 正在运行 / ``False``
    确认没在跑 / ``None`` 查不出来；只读，面板据此提示并禁用安装 / 卸载入口。
    """
    return probe(settings=settings)


def normalize_game_dir(value: object) -> str:
    """面板「填入游戏目录」的**字符串**收口（与 :func:`normalize_updates` 同一套口径）。

    * ``""``（或只有空白）→ 返回 ``""`` = **清掉这个键，回到自动发现**（合法操作）；
    * 成对引号会被剥掉（玩家常从资源管理器"复制文件地址"，带引号）；
    * 非字符串 / 含换行、制表、NUL / 超过 :data:`GAME_DIR_MAX_CHARS` → :class:`PanelError`；
    * **不判"像不像游戏目录"**：那是 ``set_game_dir`` 动作里
      :func:`neko_wot.mod_probe.validate_game_dir` 的事（v2.79 起保存前必校验）。
      "同一类判据只写一遍"这条规矩没变，只是搬到了真正做决定的地方；这里只管
      "这个字符串能不能当路径写进配置"。
    """
    if not isinstance(value, str):
        raise PanelError(f"游戏目录只接受字符串：{value!r}")
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    if not text:
        return ""
    if len(text) > GAME_DIR_MAX_CHARS:
        raise PanelError(f"游戏目录太长（{len(text)} > {GAME_DIR_MAX_CHARS}）：{text[:40]}…")
    bad = sorted({char for char in text if char in _GAME_DIR_FORBIDDEN_CHARS})
    if bad:
        raise PanelError(f"游戏目录里不能有换行 / 制表 / NUL：{bad!r}")
    return text


def _split_reason(reason: str) -> tuple[str, str]:
    """``idle_fill(剩49.2s)`` → ``("idle_fill", "剩49.2s")``（无参数就是空串）。"""
    if reason.endswith(")") and "(" in reason:
        key, _, rest = reason.partition("(")
        return key.strip(), rest[:-1].strip()
    return reason, ""


def _reason_detail(key: str, args: str) -> str:
    """把原因参数翻成中文细节；认不出形状就把原始参数原样带出来（不猜）。"""
    if not args:
        return ""
    if key in _SECONDS_REASONS:
        match = _SECONDS_RE.search(args)
        if match is None:
            return args
        detail = f"还差 {match.group(1)} 秒"
        if key == "reload_detail_cooldown":
            last = _LAST_RE.search(args)
            if last is not None:
                detail += f"，上一句是 {last.group(1).strip()}"
        return detail
    if key in {"speech_budget", "hit_reaction_cap"}:
        match = re.search(r"used=([0-9]+/[0-9]+)", args)
        return f"已用 {match.group(1)}" if match else args
    if key == "speech_burst":
        match = re.search(r"n=([0-9]+/[0-9]+)", args)
        return f"已满 {match.group(1)}" if match else args
    if key == "queue_not_empty":
        match = re.search(r"n=([0-9]+)", args)
        return f"前面还有 {match.group(1)} 句" if match else args
    if key == "death_already_spoken":
        match = re.search(r"deaths=([0-9]+)", args)
        return f"本局第 {match.group(1)} 次" if match else args
    if key == "too_many_shots":
        match = re.search(r"n=([0-9]+)", args)
        return f"{match.group(1)} 发" if match else args
    if key == "drum_full_not_topped_up":
        match = re.search(r"clip_eta=([0-9]+(?:\.[0-9]+)?)", args)
        if match is not None:
            return f"补弹还差 {match.group(1)} 秒"
        return "补弹时间未知" if "clip_eta=?" in args else args
    if key == "countdown_locked":
        return "加时局" if "overtime" in args else args
    # ``bad_payload(…)`` / ``bad_count_invariant(…)``：参数本身就是最有用的现场，
    # 原样跟在中文短语后面（不翻译字段名，排障时能直接对日志）。
    return args


def reason_text(reason: object) -> str:
    """决策原因 → 面板可读的「中文短语（原始键）」。

    * 例：``idle_fill(剩49.2s)`` → ``空闲闸·还差 49.2 秒（idle_fill）``；
    * 未收录的键**原样返回**（不做任何猜测，也不抛异常）；
    * 未知键带参数时同样原样（``mystery(剩1.0s)`` → ``mystery(剩1.0s)``）；
    * 空 / 非字符串 → 空串（``spoken`` 的 ``reason`` 本来就是空串）。
    """
    if not isinstance(reason, str):
        return ""
    raw = reason.strip()
    if not raw:
        return ""
    key, args = _split_reason(raw)
    label = REASON_LABELS.get(key)
    if label is None:
        for prefix, template in _DYNAMIC_REASONS:
            if key.startswith(prefix) and len(key) > len(prefix):
                return f"{template.format(target=key[len(prefix):])}（{key}）"
        return raw
    detail = _reason_detail(key, args)
    head = f"{label}·{detail}" if detail else label
    return f"{head}（{key}）"


def display_status(status: Mapping[str, Any], *, master_name: str | None = None) -> dict[str, Any]:
    """把 ``_ui_status`` 的原始状态收成**面板展示副本**（浅拷贝，不改入参）。

    * ``last_spoken.text`` / ``recent[].text`` → :func:`display_text`；
    * ``recent[].reason`` **保留原始键**，另给 ``reason_text`` 中文展示
      （前端优先取 ``reason_text``，排障时仍能对日志）。

    ⛔ 只用于 ``@ui.context`` 的返回值。决策环形缓冲、播报原文都不经过这里。
    """
    result: dict[str, Any] = dict(status)
    last = status.get("last_spoken")
    if isinstance(last, Mapping):
        last_copy = dict(last)
        last_copy["text"] = display_text(last_copy.get("text"), master_name=master_name)
        result["last_spoken"] = last_copy
    recent: list[Any] = []
    for entry in status.get("recent") or ():
        if not isinstance(entry, Mapping):
            recent.append(entry)
            continue
        entry_copy = dict(entry)
        if entry_copy.get("text"):
            entry_copy["text"] = display_text(entry_copy.get("text"), master_name=master_name)
        entry_copy["reason_text"] = reason_text(entry_copy.get("reason"))
        recent.append(entry_copy)
    result["recent"] = recent
    return result


__all__ = [
    "BOOL_KEYS",
    "ENUM_KEYS",
    "GAME_DIR_MAX_CHARS",
    "INTERRUPT_KEYS",
    "MASTER_NAME_KEYS",
    "MASTER_NAME_PLACEHOLDER",
    "MOD_KEYS",
    "NUMERIC_BOUNDS",
    "PANEL_KEYS",
    "PRESETS",
    "REASON_LABELS",
    "PanelError",
    "SCHEMA",
    "SPEECH_KEYS",
    "defaults_for_panel",
    "display_status",
    "display_text",
    "normalize_game_dir",
    "normalize_updates",
    "probe_action_payload",
    "reason_text",
    "resolve_master_name",
    "schema_payload",
    "settings_for_panel",
]
