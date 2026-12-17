"""N.E.K.O 插件：World of Tanks 陪伴（MVP-0）。

链路很短：mod 写 ``state.json`` → 本插件按 4Hz 读 → 仲裁器决定说不说 →
``dry_run`` 时只打日志，关掉才真 ``push_message`` 进对话通道。
台词本身不在代码里：v2.8 起全在 ``data/phrases.json``（每帧 ``reload_if_changed``，
改文件不用重启插件），代码只决定"挑哪一句、占位符填什么"。

合规上只做"翻译屏幕上已有的东西"：读自己车的状态、队伍计数、已发生事件、
结算数据；不碰任何敌方位置/装弹计时/自动操作，也不画任何标记。
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from plugin.sdk.plugin import (
    Err,
    NekoPluginBase,
    Ok,
    SdkError,
    lifecycle,
    neko_plugin,
    plugin_entry,
    timer_interval,
    ui,
)

from . import mod_install
from .arbiter import (
    DEFAULT_LEVEL,
    GAP_BYPASS,
    LEVEL_CRITICAL,
    LEVEL_INFO,
    LEVEL_PRIORITY,
    LEVEL_WARNING,
    PENDING_TTL_S,
    Arbiter,
)
from .history import History
from .mod_probe import validate_game_dir
from .panel import (
    PANEL_KEYS,
    PRESETS,
    PanelError,
    defaults_for_panel,
    display_status,
    normalize_game_dir,
    normalize_updates,
    probe_action_payload,
    resolve_master_name,
    schema_payload,
    settings_for_panel,
)
from .phrases import PHRASE_BOOK
from .settings import (
    INFO_CHANNEL_BUBBLE,
    OUTPUT_MODE_BUBBLE,
    OUTPUT_MODE_VERBATIM,
    OUTPUT_MODES,
    SECTION,
    SPEECH_BURST_WINDOW_S,
    Settings,
    load_settings,
    parse_settings,
)
from .state_reader import (
    STATUS_INVALID,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_STALE,
    STATUS_TRUNCATED,
    STATUS_UNSUPPORTED_SCHEMA,
    read_state_file,
    resolve_state_path,
)

# 定时器最小周期是 1 秒（SDK 只收 int>0），所以 4Hz 采样只能在 tick 内部做：
# 每个 tick 用 poll_interval_s 的节奏连读若干次，读完返回、状态归零。
TICK_SECONDS = 1.0
# ⚠️ 装饰器里那个 id 必须写**字面量**：``neko-plugin check --release`` 的校验器只认
# 字符串常量节点，传模块常量会报 ``@timer_interval ... must declare a non-empty id``
# （2026-11-01 实测，这条会直接把打包闸卡成 FAIL）。改名时两处一起改。
POLL_TIMER_ID = "wot_poll"
PUSH_SOURCE = "neko_wot"

# ---- v2.58：N.E.K.O 面板（Hosted UI）----
# 决策环形缓冲：``deque`` 留 20 条（面板展示规格：20 条），面板只取最近 12 条。
RECENT_MAX = 20
RECENT_FOR_PANEL = 12
# 「测试开口」的固定台词：≤14 字、零数字、过 ENEMY 禁词闸（真机排障用，不占配额）。
TEST_SAY_TEXT = "面板测试，猫娘在线。"
# 读盘**失败**（不是"陈旧"）才算 error：``STALE`` / ``DUPLICATE`` 是正常状态，
# 不该在面板上被当成故障吓人。
_READ_ERROR_STATUSES = frozenset(
    {STATUS_MISSING, STATUS_TRUNCATED, STATUS_INVALID, STATUS_UNSUPPORTED_SCHEMA}
)

# ---- 通道层契约（v2.12 / US-004，形状照抄战雷 adapters/neko_dispatcher.py）----
# 宿主用 ``coalesce_key`` 顶替"还没说出口的旧战况"，所以整局只用一个 key：
# 新的一句永远替换旧的，而不是排队念一串过时的战报。
BATTLE_EVENT_COALESCE_KEY = "neko_wot:battle_event"
#
# ⚠️ 但**锚点除外**（v2.14 / 2026-11-01 实机）：宿主的"顶替"是**无条件**的 ——
# ``main_logic/proactive_delivery.py::submit`` 的合并规则是
# 「同 key 新的一句直接把还没出口的旧句子丢掉」（``dropped = [c for c in self._queue
# if c.coalesce_key == key]``），**priority 根本不参与比较**。
# 整局共用一个 key 时，阵亡那句只要还没轮到出口，一条后来的战况/结算就能把它整条删掉：
# 实机 21:33:10 阵亡（priority=90）提交后 11 秒没出口，21:33:21 结算（priority=90，
# 同一个 key）一到就把它顶掉了 —— 玩家听到的只有结算，"最后的死亡没播报"。
# 所以 ``GAP_BYPASS`` 这两个"一局说完就再也不会出现"的锚点各用一把自己的 key：
# 既不会被别人的话顶掉，也不会把别人的话顶掉；其余战况继续共用一把 key（顶替照旧）。
ANCHOR_COALESCE_PREFIX = "neko_wot:battle_anchor"


def coalesce_key_for(event_id: str | None) -> str:
    """这句话该挂在哪个 coalesce key 上（**唯一实现**，通道层四个出口都从这里取）。

    只有 ``GAP_BYPASS``（``you_died`` / ``battle_end``）拿专属 key；其余（含
    ``event_id`` 为空的手工调用）一律用整局那把 —— 保证"新的一句替换旧战况"这条
    设计不被顺手改掉（见上一条注释）。
    """
    if isinstance(event_id, str) and event_id in GAP_BYPASS:
        return f"{ANCHOR_COALESCE_PREFIX}:{event_id}"
    return BATTLE_EVENT_COALESCE_KEY


# verbatim 的"不改写"全靠把 LLM 的活退化成"复述"：推荐句 + 字数 + 约束一起进 metadata。
# 真实台词基本都在 20 字以内（``data/phrases.json`` 实测），24 是留了一点余量的上限。
REPLY_MAX_CHARS = 24
# v2.46：契约补上**反面清单**。宿主 LLM 唯一能看到的纪律就是这段文本，所以除了
# "只复述"，还要把最常见的几类扩写**点名禁止** —— 建议、动作提示、「记得……」式
# 叮嘱、加油打气。实测这几类是最容易被 TTS 顺嘴带出来的（而且都带着"教练"味）。
REPLY_CONTRACT = (
    f"照这句说，别扩写：只复述推荐回复，不追加、不改语气、不超过 {REPLY_MAX_CHARS} 字；"
    "也不要追加任何建议、动作提示、战术提醒、「记得……」式的叮嘱或加油打气。"
)


def verbatim_violation(approved: str, reply: object) -> str | None:
    """``reply`` 违反了"只复述"的哪一条（``None`` = 逐字相等，没违反）。

    分类只用于**日志**（排障时能看出是"追加"还是"整句被改写"），处置只有一种：
    见 :func:`enforce_verbatim`。四类正好对应实测最常见的四种扩写：

    * ``empty_reply`` —— 宿主什么都没给（或给了非字符串）；
    * ``appended``    —— 原句后面又接了建议 / 动作提示 / "记得…" / 打气；
    * ``wrapped``     —— 原句被包在别的话中间；
    * ``rewritten``   —— 整句被改写成另一个说法（哪怕意思差不多）。
    """
    if not isinstance(reply, str) or not reply:
        return "empty_reply"
    if reply == approved:
        return None
    if reply.startswith(approved):
        return "appended"
    if approved in reply:
        return "wrapped"
    return "rewritten"


def enforce_verbatim(approved: str, reply: object) -> str:
    """v2.46：verbatim 的**最后一道路由闸** —— 只许 ``approved`` 那一句原样出去。

    发送路径（``_speak``）拿到的文本理论上就是台词表里的那一句，但通道层是插件唯一
    交给 TTS/播报的地方，所以这里再做一次硬收口（契约文本只是"请宿主照做"，拦不住
    已经扩写过的候选）：追加的尾巴**裁掉**、包裹的话**剥掉**、整句被改写的**拦下**，
    三种处置一律退回审过的 ``approved``。玩家听到的永远是那一句。

    ⛔ 这里**不做任何润色**（不去标点、不截字数、不补标点）：台词表的字一个都不许动。
    """
    if verbatim_violation(approved, reply) is not None:
        return approved
    return reply if isinstance(reply, str) else approved


# 阶段 2：动作参数的布尔收口。面板传的是真 boolean（``{confirm: true}``），但手工调用 /
# 别的插件可能传 ``"true"`` / ``1``。⚠️ 只认**明确为真**的那几种：``confirm`` 是"允许
# 写游戏目录"的同意书，把 ``"no"`` / ``0`` / ``None`` 当假、把 ``"yes"`` 当真就行，
# 但绝不许用 ``bool("false") is True`` 这种把否定当肯定。
_TRUE_TEXTS = frozenset({"true", "1", "yes", "on", "确认", "是"})


def _flag_is_true(value: object) -> bool:
    """``True`` / ``1`` / ``"true"`` / ``"yes"`` → ``True``；其余（含 ``"false"``）→ ``False``。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_TEXTS
    return False


# 阶段 2（P1-3）：确认框与执行绑定。面板在确认框里显示的是**某一次** ``check_mod_update``
# 的结果（version / sha256 / 写入文件数），点「确认」时把这三个值原样带回来；安装动作再拉
# 一次 latest.json，只要对不上就拒绝（``stale_confirm``）—— 结构上堵死"显示 A 装 B"。
def _expected_str(value: object) -> str | None:
    """只认非空字符串（其余一律当"没传"，老面板不带这些参数时行为不变）。"""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _expected_count(value: object) -> int | None:
    """写入文件数：``int`` / 数字字符串；其它（含 bool / 负数）当"没传"。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _require_confirm_matches(
    latest: Mapping[str, Any],
    *,
    expected_version: str | None,
    expected_sha256: str | None,
    expected_files_n: int | None,
) -> None:
    """确认框那份 latest.json 与**现在**这份不一致 → ``stale_confirm``（提示重新确认）。

    ``expected_*`` 全是 ``None``（老面板 / 手工调用）时**不做任何判断**，保持旧行为。
    ``expected_files_n`` 的口径与面板确认框一致：``latest.files + 1``（manifest 自己）。
    """
    version = latest.get("version")
    if expected_version is not None and version != expected_version:
        raise mod_install.ModInstallError(
            "stale_confirm",
            f"版本已变化（确认时是 {expected_version}，现在是 {version}），请重新确认后再安装。",
            details={"expected_version": expected_version, "current_version": version},
        )
    digest = latest.get("sha256")
    if expected_sha256 is not None and str(expected_sha256).strip().lower() != str(digest).strip().lower():
        raise mod_install.ModInstallError(
            "stale_confirm",
            f"下载包已变化（确认时 sha256 是 {expected_sha256}，现在是 {digest}），"
            "版本已变化，请重新确认后再安装。",
            details={"expected_sha256": expected_sha256, "current_sha256": digest},
        )
    listed = latest.get("files")
    current_n = (int(listed) + 1) if isinstance(listed, int) and not isinstance(listed, bool) else None
    if expected_files_n is not None and current_n is not None and current_n != expected_files_n:
        raise mod_install.ModInstallError(
            "stale_confirm",
            f"写入文件数已变化（确认时是 {expected_files_n} 个，现在是 {current_n} 个），"
            "版本已变化，请重新确认后再安装。",
            details={"expected_files_n": expected_files_n, "current_files_n": current_n},
        )


@neko_plugin
class NekoWotPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._settings: Settings | None = None
        self._arbiter: Arbiter | None = None
        self._prev_seq: int | None = None
        # 首帧只对齐基线（见 _poll_once）：state.json 里的 events 是"最近 N 条的
        # 滑动窗口"，不是增量。启动那一刻盘上躺着的多半是上一局的历史事件，
        # 一上来就播报等于复述昨天的事——2026-10-28 实机踩到过。
        self._primed = False
        # ---- v2.58：面板状态 ----
        # 急停**不落盘**（重启即恢复）：避免第二天莫名其妙哑着（面板急停规格）。
        self._paused = False
        # 决策环形缓冲（新→旧由面板负责排序，这里按发生顺序 append）。
        self._decisions: deque[dict[str, Any]] = deque(maxlen=RECENT_MAX)
        self._last_spoken: dict[str, Any] | None = None
        # 最近一次 ``[neko_wot]`` 段的原始配置（热更新时在它上面合并；不重新 dump，
        # 免得受宿主"写得进去但读不回来"的实现差异影响）。
        self._config_section: dict[str, Any] = {}
        # 最近一次读盘的现场（面板「状态与排障」用）。
        self._last_frame: Any = None
        self._last_read_at: float | None = None
        self._last_read_status: str | None = None
        self._last_read_detail: str = ""
        # ---- 阶段 2：最近一次「检查更新」的结果（**只放内存**，不落盘、不缓存到下次启动）----
        # ``probe_mod`` 的 ``latest`` / ``update_available`` 就从这里取；卸载成功会清掉
        # （本地版本变了，旧结论不再成立）。``None`` = 还没查过（不是"没有新版"）。
        self._mod_latest: dict[str, Any] | None = None
        self._mod_checked_at: float | None = None

    @lifecycle(id="startup")
    async def startup(self, **_):
        config = await self.config.dump()
        settings = load_settings(config)
        self._settings = settings
        # v2.58：把**原始** ``[neko_wot]`` 段留一份（面板热更新在它上面合并）。
        raw_section = config.get(SECTION) if isinstance(config, Mapping) else None
        self._config_section = dict(raw_section) if isinstance(raw_section, Mapping) else {}
        # 回落要吵（v2.12 / US-004）：``output_mode_invalid`` 只在"键写了但写错"时为真
        # （键缺失不算，那是"没配"），所以这条 WARNING 一出现就代表真有人配错了 ——
        # "我明明写了 llm 它却不出声"只能靠它定位。这里**不抛异常**：配置写错不该让
        # 插件起不来。原始值直接从 dump 出来的 section 里取（Settings 只留解析结果）。
        if settings.output_mode_invalid:
            raw_section = config.get(SECTION) if isinstance(config, Mapping) else None
            raw_mode = raw_section.get("output_mode") if isinstance(raw_section, Mapping) else None
            self.logger.warning(
                "neko_wot 配置 output_mode=%r 不认识，已回落 %s（合法值：%s）",
                raw_mode,
                settings.output_mode,
                "/".join(OUTPUT_MODES),
            )
        # 三个仲裁参数全部来自配置（v2.12）：间隔、打断开关、info 空闲填空闸。
        # 仲裁器本身的 idle_fill_s 默认是 0.0（"不传就不管闲"），生产默认的 10 秒
        # 由配置层 ``settings.DEFAULTS["idle_fill_s"]`` 提供，所以这里必须显式传。
        self._arbiter = Arbiter(
            min_gap_s=settings.min_gap_s,
            interrupt_enabled=settings.interrupt_enabled,
            # v2.58：打断策略三档（``interrupt_enabled`` 退化成它的派生值）。
            interrupt_mode=settings.interrupt_mode,
            # v2.58：决策回调（面板「最近 12 条」）。默认 None，这里给的是插件自己的
            # 环形缓冲；回调抛异常也不会影响播报（见 ``Arbiter._emit_decision``）。
            on_decision=self._record_decision,
            idle_fill_s=settings.idle_fill_s,
            # v1.30 / US-004：队伍事件（队友击杀/阵亡）默认静音，配置打开后只按 info 档说。
            team_events_enabled=settings.team_events_enabled,
            # v2.15 / P0：决策日志 + **插件自己的 logger**（只有它落进
            # N.E.K.O_Plugin_neko_wot_*.log；arbiter 的模块 logger 是另一棵树）。
            debug_log=settings.debug_log,
            logger=self.logger,
            # v2.18 / P1 陪伴四件套：账本 / 复盘分档 / 二阶静默 / 话术预算。
            # ``history_enabled=False`` 时**连 History 都不构造** —— 不读不写，一个字节不碰盘
            # （"关掉就是要它安静"，不是"关掉但仍然去 stat 一下"）。
            history=History(logger=self.logger) if settings.history_enabled else None,
            recap_enabled=settings.recap_enabled,
            idle_deep_s=settings.idle_deep_s,
            # v2.50：开局冷静期（只影响 idle_company，别的 info 档播报不看它）。
            idle_deep_hold_s=settings.idle_deep_hold_s,
            speech_budget_per_battle=settings.speech_budget_per_battle,
            speech_burst_max=settings.speech_burst_max,
            # v2.19 / P2：C5 受击分档 / C6 劣势细分 / C7 开场人格化。
            hit_reaction_enabled=settings.hit_reaction_enabled,
            hit_reaction_level=settings.hit_reaction_level,
            team_behind_tiers_enabled=settings.team_behind_tiers_enabled,
            battle_start_persona_enabled=settings.battle_start_persona_enabled,
            # v2.75：开场「均伤 / 本车局数」两档的总闸（默认关：账本 dmg 样本太少且口径不同）。
            battle_start_average_enabled=settings.battle_start_average_enabled,
            # v2.20 / P3：断带双层 + 机制分档。
            track_break_enabled=settings.track_break_enabled,
            mech_opening_enabled=settings.mech_opening_enabled,
            mech_switch_enabled=settings.mech_switch_enabled,
            # v2.22 / M1：受击方位（相对车体；默认前/侧/后三档，左右八格显式打开）。
            hit_direction_enabled=settings.hit_direction_enabled,
            hit_direction_lr_enabled=settings.hit_direction_lr_enabled,
            # v2.23 / M3：倒计时总开关（false = time_left 与 t_left 两个源都不说）。
            countdown_enabled=settings.countdown_enabled,
            # v2.25 / M4：装填细分（弹鼓 / 自动装填机）。false = 整块不报；老 mod
            # 没有 me.gun 时无论开关如何都静默（字段缺失不是"关闭"，也不是"没装弹"）。
            m4_reload_detail=settings.m4_reload_detail,
            # v2.28：阵亡说出口之后的静默窗（秒）。这一段不再提交任何一句（结算除外），
            # 因为宿主一句要 7~10 秒，排进去的"还有八百血"出口时已经过时。
            death_quiet_s=settings.death_quiet_s,
            # v2.34/v2.35：全部非弹鼓车的「整梭累计」窗口（收口余量 / 10s 软上限）+ 协助静默。
            clip_burst_margin_s=settings.clip_burst_margin_s,
            clip_burst_max_s=settings.clip_burst_max_s,
            # v2.44：整梭窗口上限「按弹夹容量放宽」的三个量（cap_eff = min(hard, max(base,
            # short × capacity × k))；车辆参数缺失时回落 base，绝不放宽）。
            clip_cap_k=settings.clip_cap_k,
            clip_cap_hard=settings.clip_cap_hard,
            clip_cap_base=settings.clip_cap_base,
            assist_quiet_s=settings.assist_quiet_s,
            # v2.37：整梭播报里要不要带「中」（false = 退回「X穿X」+ 一行 hit_in_report_off 日志）。
            shot_hit_in_report=settings.shot_hit_in_report,
            # v2.76：回放（录像）期间完全静音（帧内 replay=True → 不出声、也不写账本）；
            # false = 完全回到 v2.75 的行为（回放里的结算结果仍可播）。
            replay_silent=settings.replay_silent,
        )
        self._prev_seq = None
        self._primed = False
        history_status = "off" if self._arbiter.history is None else str(self._arbiter.history.path)
        self.logger.info(
            "neko_wot startup: dry_run=%s output_mode=%s team_events=%s debug_log=%s "
            "history=%s recap=%s idle_deep=%ss hold=%ss budget=%s/%ss burst=%s "
            "hit_reaction=%s/%s behind_tiers=%s start_persona=%s start_avg=%s "
            "track_break=%s mech_open=%s mech_switch=%s "
            "hit_direction=%s/lr=%s countdown=%s m4_reload_detail=%s shot_hit=%s replay_silent=%s "
            "poll=%ss gap=%ss stale=%ss "
            "ttl=%s/%s/%s end=%s start=%s death_quiet=%ss "
            "clip_margin=%ss clip_max=%ss clip_cap=k:%s/hard:%ss/base:%ss assist_quiet=%ss state=%s",
            settings.dry_run,
            settings.output_mode,
            # 队伍事件开关必须打出来（v2.14）：它会改变"这一局说不说别人的击杀"，
            # 而 2026-11-01 16:35 那局 15 条"干掉一个。"只能靠话术反推当时是开还是关 ——
            # 启动日志里却没有这一项。日志里能看见，才不用再事后猜。
            settings.team_events_enabled,
            settings.debug_log,
            # v2.18：账本路径 / 复盘开关 / 静默二阶 / 话术预算，一行全看见（排障口径同 v2.14）。
            history_status,
            settings.recap_enabled,
            settings.idle_deep_s,
            # v2.50：开局冷静期（排障口径同前：这一项决定"开局多久不许说 idle_company"）。
            settings.idle_deep_hold_s,
            settings.speech_budget_per_battle,
            int(SPEECH_BURST_WINDOW_S),
            settings.speech_burst_max,
            # v2.19：三组新开关同样必须打出来（同一个排障口径）。
            settings.hit_reaction_enabled,
            settings.hit_reaction_level,
            settings.team_behind_tiers_enabled,
            settings.battle_start_persona_enabled,
            # v2.75：开场「均伤」两档的开关（排障口径同前：这句话决定开场会不会念账本均伤）。
            settings.battle_start_average_enabled,
            # v2.20：断带 / 机制开场 / 机制切换三个开关。
            settings.track_break_enabled,
            settings.mech_opening_enabled,
            settings.mech_switch_enabled,
            # v2.22：受击方位 / 左右八格（左右默认关，日志里要能一眼看出开没开）。
            settings.hit_direction_enabled,
            settings.hit_direction_lr_enabled,
            # v2.23：倒计时总开关（关掉 = time_left 与 t_left 两个源都不说）。
            settings.countdown_enabled,
            # v2.25：装填细分开关（关掉 = me.gun 一个字段都不读）。
            settings.m4_reload_detail,
            # v2.37：整梭播报里带不带「中」（false = 退回「X穿X」）。
            settings.shot_hit_in_report,
            # v2.76：回放静音开关（true = 帧内 replay=True 时全程不出声、不写账本）。
            settings.replay_silent,
            settings.poll_interval_s,
            settings.min_gap_s,
            settings.stale_seconds,
            # v2.28：每句的时效（sec）与死后静默窗 —— "播报过时"那件事只能靠它们复盘。
            settings.speech_ttl_critical,
            settings.speech_ttl_warning,
            settings.speech_ttl_info,
            settings.speech_ttl_battle_end,
            settings.speech_ttl_battle_start,
            settings.death_quiet_s,
            settings.clip_burst_margin_s,
            settings.clip_burst_max_s,
            # v2.44：本梭上限的三个量（真局复盘时能一眼看出窗口是按什么放宽的）。
            settings.clip_cap_k,
            settings.clip_cap_hard,
            settings.clip_cap_base,
            settings.assist_quiet_s,
            resolve_state_path(settings.state_path),
        )
        # 话术表来源必须打出来：读不到/JSON 坏了时插件会静默退化成内置默认表，
        # 不报一句就等于"玩家觉得台词改不动、又不知道为什么"。
        phrase_status = PHRASE_BOOK.status()
        self.logger.info(
            "neko_wot 话术表：source=%s events=%s path=%s%s",
            phrase_status["source"],
            phrase_status["events"],
            phrase_status["path"],
            "" if phrase_status["error"] is None else f" error={phrase_status['error']}",
        )
        # v2.58：``interrupt_mode="all"`` 必须**一进插件就明确喊一声** —— 它是唯一会让
        # warning 档无视 ``min_gap_s`` 的档位（显式选择，不是默认）。``off``/``critical``
        # 不另打（它们是 v2.12 就有的两种观感，老日志口径不变）。
        if settings.interrupt_mode == "all":
            self.logger.info(
                "neko_wot interrupt_mode=all：warning 档也会无视 min_gap_s 直接插话（不推荐）"
            )
        return Ok({"status": "running", "dry_run": settings.dry_run})

    @timer_interval(id="wot_poll", seconds=1, auto_start=True)
    async def wot_poll(self, **_):
        settings = self._settings
        arbiter = self._arbiter
        if settings is None or arbiter is None:
            # 没走完 startup（配置读失败等）就什么都不做，不猜。
            return Ok({"status": "idle"})

        loop = asyncio.get_running_loop()
        deadline = loop.time() + TICK_SECONDS
        reads = 0
        while True:
            self._poll_once(settings, arbiter, time.time())
            reads += 1
            remaining = deadline - loop.time()
            if remaining <= 0.0:
                break
            await asyncio.sleep(min(settings.poll_interval_s, remaining))
        return Ok({"status": "ok", "reads": reads})

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        self._settings = None
        self._arbiter = None
        self._prev_seq = None
        self._primed = False
        self.logger.info("neko_wot shutdown")
        return Ok({"status": "stopped"})

    # ------------------------------------------------- v2.58：N.E.K.O 面板（Hosted UI）
    #
    # 面板只做三件事：**按 schema 渲染**（schema 在 ``panel.py``，前端不写死表单）、
    # **走同一条写路径改配置**（``update_config``：白名单 + 落盘 + 就地热应用）、
    # **看状态**（连接 / 战斗 / 急停 / 试跑 / 最近说了什么、被什么挡了）。
    # ⛔ 面板**不重建 Arbiter**：那会丢一局一次的配额、队列和账本（面板热更新约定）。
    #
    # v2.77：一页拆四页，**每页一个 context**（`plugin.toml` 的 `context = "..."` 必须
    # 与这里的 `id` 逐字相等）。四个 provider 都是纯读：不落盘、不改行为、不联网。
    # ⚠️ 别把 ``probe_mod`` 塞进 context：体检要读盘 + 核 manifest 哈希，而宿主在打开
    # 插件详情页时会把每一页的 context 都拉一遍；体检仍然是用户点「重新检测」时调的
    # 动作（``props.api.call("probe_mod", {})``）。
    @ui.context(id="dashboard", title="总览")
    async def get_dashboard_ui_context(self) -> dict[str, Any]:
        """「总览」页：status + 配置快照（配置页那份数据在这里也带着，便于一眼对照）。"""
        settings = self._current_settings()
        return {**self._config_payload(settings), "status": self._ui_status(settings)}

    @ui.context(id="mod_install", title="mod 安装")
    async def get_mod_install_ui_context(self) -> dict[str, Any]:
        """「mod 安装」页：只给**配置里手填**的游戏目录（空串 = 走自动查找）。

        体检结果不在这里：见本段顶部注释（读盘动作只由 ``probe_mod`` 触发）。
        """
        return {"game_dir": self._current_settings().wot_game_dir}

    @ui.context(id="config_form", title="配置")
    async def get_config_form_ui_context(self) -> dict[str, Any]:
        """「配置」页：settings / defaults / presets / schema（与 ``get_config`` 同一份）。"""
        return self._config_payload()

    @ui.context(id="decision_log", title="日志")
    async def get_decision_log_ui_context(self) -> dict[str, Any]:
        """「日志」页：最近 12 条决策（新 → 旧）+ 最近一句。

        两者都来自 :meth:`_ui_status` 的**展示副本**：``{MASTER_NAME}`` 已消毒、
        ``reason`` 另带中文 ``reason_text``（见 ``panel.display_status``）。
        ⛔ 播报原文仍留在编码环形缓冲里，不经过这条路径。
        """
        status = self._ui_status(self._current_settings())
        return {"recent": status["recent"], "last_spoken": status["last_spoken"]}

    def _config_payload(self, settings: Settings | None = None) -> dict[str, Any]:
        """配置页 / 总览页 / ``get_config`` 动作共用的 payload（同一份数据，三条路）。"""
        resolved = settings if settings is not None else self._current_settings()
        return {
            "settings": settings_for_panel(resolved),
            "defaults": defaults_for_panel(),
            "presets": {name: dict(values) for name, values in PRESETS.items()},
            "schema": schema_payload(),
        }

    @ui.action(label="读取配置", icon="⚙️", group="config", order=10, refresh_context=False)
    @plugin_entry(
        id="get_config",
        name="读取插件配置",
        description="返回面板可写键的当前值、出厂默认值与 schema（不落盘、不改行为）。",
    )
    async def get_config_entry(self, **_):
        return Ok(self._config_payload())

    @ui.action(
        label="保存设置",
        icon="💾",
        tone="success",
        group="config",
        order=20,
        refresh_context=True,
    )
    @plugin_entry(
        id="update_config",
        name="更新插件配置",
        description=(
            "面板改配置的唯一入口。只接受白名单键；数值越界裁剪、非法枚举报错；"
            "写盘后就地热应用到正在运行的仲裁器（不重建 Arbiter）。"
        ),
    )
    async def update_config_entry(self, **kwargs):
        updates, error = _panel_updates_from(kwargs)
        if error is not None:
            return Err(SdkError(error))
        try:
            await self.config.update({SECTION: updates})
        except Exception as exc:  # noqa: BLE001 - 宿主写盘失败要如实回给面板
            self.logger.warning("neko_wot 配置写入失败：%s", exc)
            return Err(SdkError(f"配置写入失败：{exc}"))
        applied = self._apply_updates(updates)
        # ``needs_restart`` 恒为空是**结论**不是占位：白名单里的键都能就地热生效
        # （账本开关也是"挂上/摘掉"，见 ``_apply_updates``）。真有必须重启的键时
        # 这里必须如实列出来，不许假装生效。
        return Ok({"applied": applied, "needs_restart": []})

    @ui.action(label="急停播报", icon="⏸", tone="danger", group="run", order=30, refresh_context=True)
    @plugin_entry(
        id="pause_speech",
        name="急停播报",
        description="立刻停止一切投递（含 critical 与结算），状态读取照常；不落盘，重启即恢复。",
    )
    async def pause_speech_entry(self, **_):
        self._paused = True
        if self._arbiter is not None:
            # 暂停期间攒下的积压**直接丢**（恢复后不回放，面板急停规格）。用仲裁器自己的
            # 清队列口，额度和日志口径与换局/生死翻篇保持同一套。
            self._arbiter._clear_queue(reason="pause")
        self.logger.info("neko_wot 播报已急停（面板）")
        return Ok({"paused": True})

    @ui.action(label="恢复播报", icon="▶️", tone="success", group="run", order=31, refresh_context=True)
    @plugin_entry(
        id="resume_speech",
        name="恢复播报",
        description="解除急停；暂停期间的积压不回放（直接丢弃）。",
    )
    async def resume_speech_entry(self, **_):
        self._paused = False
        if self._arbiter is not None:
            # 双保险：暂停期间若还有条目漏进队列（老版本/手工调用），恢复这一刻也一并丢掉，
            # 免得"恢复后第一句是十秒前的旧血线"。
            self._arbiter._clear_queue(reason="resume")
        self.logger.info("neko_wot 播报已恢复（面板）")
        return Ok({"paused": False})

    @ui.action(label="测试开口", icon="🔊", group="run", order=40, refresh_context=True)
    @plugin_entry(
        id="test_say",
        name="测试开口",
        description=f"用与正常播报同一条投递链说一句固定台词「{TEST_SAY_TEXT}」；不占配额、不写账本。",
    )
    async def test_say_entry(self, **_):
        settings = self._settings
        if settings is None:
            return Err(SdkError("插件还没完成启动，暂时不能测试开口"))
        if settings.dry_run:
            # 试跑模式下**不真出声**（安全试跑规格）：回一个明确的 skipped，让面板能提示。
            self.logger.info("[dry-run] 面板测试开口被跳过（dry_run=true）")
            return Ok({"skipped": "dry_run"})
        level = LEVEL_WARNING
        self._push_voice(
            settings,
            TEST_SAY_TEXT,
            level=level,
            event_id="test_say",
            priority=_resolve_priority(settings, level),
            coalesce_key=coalesce_key_for("test_say"),
            recommend=True,
        )
        # 暂停中也能测（这是排障按钮，用户主动点的）：所以 allow_when_paused=True。
        self._record_decision(
            {
                "ts": time.time(),
                "event_id": "test_say",
                "level": level,
                "decision": "spoken",
                "reason": "test_say",
                "text": TEST_SAY_TEXT,
            },
            allow_when_paused=True,
        )
        return Ok({"spoken": TEST_SAY_TEXT})

    # --------------------------------- 阶段 1：mod 安装体检（只读；不下载、不写游戏目录）
    #
    # 这两条动作只解决"装没装 / 装得对不对"，⚙️ 判据全在 ``mod_probe.py``（纯函数），
    # 这里只做两件事：把当前配置递进去、把面板填的目录写进配置。
    # ⛔ 不下载、不部署、不启动游戏、不开资源管理器（产品硬约束）。
    @ui.action(label="检测 mod", icon="🧩", group="config", order=50, refresh_context=False)
    @plugin_entry(
        id="probe_mod",
        name="检测游戏与 mod 安装状态",
        description=(
            "只读体检：按配置 > 启动器配置 > 注册表 > 盘符扫描 > 常见路径找游戏目录，读 version.xml、"
            "数 res_mods/<版本>/scripts/client/gui/mods 里的 mod 文件并核对 manifest 哈希。"
            "不写盘、不联网、不启动游戏；任何失败都降级成「没找到」。"
        ),
    )
    async def probe_mod_entry(self, **_):
        # refresh_context=False：体检不改变任何配置/状态，不必让宿主重拉整份 context。
        # 阶段 2：在**原有**体检结果上追加 ``latest`` / ``update_available`` 两个键
        # （只从内存里最近一次「检查更新」取，这条路上不联网）。
        return Ok(self._with_mod_update(probe_action_payload(self._current_settings())))

    @ui.action(label="填入游戏目录", icon="📁", group="config", order=51, refresh_context=True)
    @plugin_entry(
        id="set_game_dir",
        name="记录游戏目录",
        description=(
            "把面板上填的游戏目录写进 [neko_wot] 的 wot_game_dir（空串 = 清掉、回到自动查找）。"
            "保存前先转成绝对路径并校验它像不像《坦克世界》安装根（有 version.xml 或 res_mods）："
            "不像就直接报错、**不写配置**。只写配置，不碰游戏目录本身；写完面板会重新体检。"
        ),
    )
    async def set_game_dir_entry(self, **kwargs):
        try:
            game_dir = normalize_game_dir(kwargs.get("path"))
        except PanelError as error:
            return Err(SdkError(str(error)))
        # 保存的是**绝对路径**（v2.80 复查）：相对路径在下次体检时依赖进程 CWD，
        # 换个工作目录就变成"配置无效"。空串仍表示"清空、回到自动查找"。
        if game_dir:
            try:
                game_dir = os.path.abspath(game_dir)
            except (OSError, ValueError) as exc:  # 例如 CWD 已被删除，abspath 取不到基准
                return Err(SdkError(f"游戏目录无法转成绝对路径：{exc}"))
        # v2.79：**保存时就校验** —— 以前这里只 trim 不校验，``D:\W`` 这种明显不存在的
        # 路径会被静默写进配置；下次体检再静默回退到自动查找，玩家看到的仍是绿色「已就位」，
        # 一点异常提示都没有（2026-12-06 现场）。判据复用 ``mod_probe.validate_game_dir``，
        # ⛔ 无效一律 ``Err`` + **一个字节都不写盘**；空串（清空）仍是合法操作。
        valid, reason = validate_game_dir(game_dir)
        if not valid:
            self.logger.warning("neko_wot 拒绝保存游戏目录 %r：%s", game_dir, reason)
            return Err(SdkError(reason))
        try:
            await self.config.update({SECTION: {"wot_game_dir": game_dir}})
        except Exception as exc:  # noqa: BLE001 - 宿主写盘失败要如实回给面板
            self.logger.warning("neko_wot 游戏目录写入失败：%s", exc)
            return Err(SdkError(f"配置写入失败：{exc}"))
        # 和 ``_apply_updates`` 同一条路：先在内存原始段上合并 → parse_settings → 替换。
        # ⛔ 这里只影响"下次体检从哪找"，不影响正在跑的仲裁器（不需要重建）。
        merged = dict(self._config_section)
        merged["wot_game_dir"] = game_dir
        self._settings = parse_settings(merged)
        self._config_section = merged
        self.logger.info("neko_wot 面板填入游戏目录：%r", game_dir)
        return Ok({"wot_game_dir": game_dir, "valid": True})

    # --------------------------------- 阶段 2：mod 一键安装 / 更新 / 卸载（0.1.1）
    #
    # 三条动作共用 ``mod_install.py`` 的纯函数（下载 → 校验 → 写入 / 删除）。白名单、
    # 大小、sha256、路径闸、游戏进程闸、备份回滚全在那边；这里只做四件事：
    # 收 ``confirm``、把当前配置递进去、把 ``ModInstallError`` 翻成面板读得懂的 ``Err``、
    # 装/卸完**重新体检**并把结果一起回给面板（面板不用再猜状态）。
    #
    # ⛔ 安装 / 更新**每次都弹确认框**（面板侧），这里仍然强制 ``confirm=true``：
    # 面板之外（手工调用、别的插件）没有明确同意就不许动游戏目录。
    @ui.action(label="检查更新", icon="⬆️", group="config", order=52, refresh_context=False)
    @plugin_entry(
        id="check_mod_update",
        name="检查 mod 更新",
        description=(
            "只读检查：读 Gitee / GitHub 的 latest.json，跟本地 mod_manifest.json 里的版本比，"
            "返回 {local, remote, has_update, channel, target, files}。不下载、不写盘、不安装。"
            "auto=true（面板打开时）且 mod_auto_check=false 时一个请求都不发，返回 skipped。"
        ),
        # 两个渠道各 30 秒 + 一次体检：宿主默认 10 秒会把"慢但正常"的检查掐死。
        # 最坏路径见 ``mod_install.CHECK_BUDGET_S``（总 deadline 120 秒把两个渠道一起掐住），
        # 这里给 150 秒，留出"deadline 到点 → 把 timeout 原话回给面板"的余量。
        timeout=150.0,
    )
    async def check_mod_update_entry(self, **kwargs):
        settings = self._current_settings()
        auto = _flag_is_true(kwargs.get("auto"))
        if auto and not settings.mod_auto_check:
            # 「关掉自动检查」= **一个网络请求都不发**（不是"发了但不显示"）。
            return Ok(
                {
                    "skipped": "auto_check_disabled",
                    "auto_check": False,
                    "channel": settings.mod_channel,
                    "local": None,
                    "remote": None,
                    "has_update": False,
                }
            )
        try:
            # 网络 + 体检都是**同步阻塞**的：丢到线程里跑，别把宿主的事件循环按住
            # （按住的话本插件的 4Hz 轮询和别的插件一起卡住）。
            payload = await asyncio.to_thread(self._check_mod_update_work, settings)
        except mod_install.ModInstallError as exc:
            self.logger.warning("neko_wot 检查更新失败（channel=%s）：%s", settings.mod_channel, exc.message)
            return Err(SdkError(exc.message, code=exc.reason, details=exc.details))
        return Ok(payload)

    def _check_mod_update_work(self, settings: Settings) -> dict[str, Any]:
        """（**同步**，在线程里跑）体检 + 读 latest.json，返回面板要的那一份结论。"""
        deadline = time.monotonic() + mod_install.CHECK_BUDGET_S
        probe_payload = probe_action_payload(settings)
        latest = mod_install.fetch_latest(settings.mod_channel, deadline=deadline)
        self._mod_latest = dict(latest)
        self._mod_checked_at = time.time()
        local = probe_payload.get("installed_version")
        local = local if isinstance(local, str) and local.strip() else None
        # ``latest.json`` 的 ``files`` = manifest 列出的文件数（发布工具的口径，不含 manifest 自己）；
        # 真正写进游戏目录的是它 **+ mod_manifest.json**，确认框要显示后一个数。
        listed = latest.get("files")
        write_files = (int(listed) + 1) if isinstance(listed, int) and not isinstance(listed, bool) else None
        payload = {
            "local": local,
            "remote": latest["version"],
            "has_update": mod_install.is_newer(latest["version"], local),
            # ``channel`` = 配置里选的渠道码（auto/gitee/github）；
            # ``source`` = **这次实际用上的**那个源（auto 时面板要显示"来源：Gitee"）。
            "channel": settings.mod_channel,
            "source": latest["channel"],
            "target": probe_payload.get("mods_dir") or "",
            "files": latest.get("files"),
            "write_files": write_files,
            "size": latest.get("size"),
            "sha256": latest.get("sha256"),
            "url": latest.get("url"),
            "auto_check": settings.mod_auto_check,
            "checked_at": self._mod_checked_at,
        }
        self.logger.info(
            "neko_wot 检查更新：local=%s remote=%s has_update=%s channel=%s/%s",
            local,
            latest["version"],
            payload["has_update"],
            settings.mod_channel,
            latest["channel"],
        )
        return payload

    @ui.action(label="安装 mod", icon="⬇️", group="config", order=53, refresh_context=False)
    @plugin_entry(
        id="install_mod",
        name="下载并安装 mod",
        description=(
            "下载发布包 → 校验 sha256 → 只把 mod_manifest.json 列出的文件（9 个 mod 文件 + LICENSE.txt，"
            "白名单共 11 项）+ manifest 写进 <游戏根>/res_mods/<客户端版本>/scripts/client/gui/mods → 重新体检。"
            "必须传 confirm=true（面板确认框）；面板还会带 expected_version / expected_sha256 / "
            "expected_files_n，与执行时拿到的 latest.json 不一致就拒绝（stale_confirm）。"
            "游戏在跑或**查不出游戏是否在跑**都直接拒绝；写前备份、失败回滚。"
        ),
        # 下载（单跳 30 秒）+ latest 两步 + 校验 + 写盘：总预算见 INSTALL_BUDGET_S（240 秒），
        # 这里给 300 秒，保证 deadline 到点时还能把「超时」原话回给面板。
        timeout=300.0,
    )
    async def install_mod_entry(self, **kwargs):
        if not _flag_is_true(kwargs.get("confirm")):
            return Err(SdkError("安装 mod 需要先确认（confirm=true）：面板上点「确认安装」再调用。"))
        settings = self._current_settings()
        try:
            payload = await asyncio.to_thread(
                self._install_mod_work,
                settings,
                expected_version=_expected_str(kwargs.get("expected_version")),
                expected_sha256=_expected_str(kwargs.get("expected_sha256")),
                expected_files_n=_expected_count(kwargs.get("expected_files_n")),
            )
        except mod_install.ModInstallError as exc:
            self.logger.warning("neko_wot 安装 mod 失败：%s", exc.message)
            return Err(SdkError(exc.message, code=exc.reason, details=exc.details))
        except OSError as exc:  # 盘满 / 没权限 / 目录不可写
            self.logger.warning("neko_wot 安装 mod 落盘失败：%s", exc)
            return Err(SdkError(f"写文件失败（磁盘满 / 权限不足？）：{exc}", code="write_failed"))
        return Ok(payload)

    def _install_mod_work(
        self,
        settings: Settings,
        *,
        expected_version: str | None = None,
        expected_sha256: str | None = None,
        expected_files_n: int | None = None,
    ) -> dict[str, Any]:
        """（**同步**，在线程里跑）进程闸 → 体检 → 下载 → 校验 → 安装 → 重新体检。

        ``deadline`` 是**整条链**的总时限（``INSTALL_BUDGET_S``）：latest 拉取、下载、每块读取
        都查它；超时 → ``timeout``，``.part`` 会被清掉。
        """
        deadline = time.monotonic() + mod_install.INSTALL_BUDGET_S
        # 先查一次进程：游戏在跑就**连下载都不做**（省流量，也避免下完才发现不能写）。
        # ⚠️ fail-closed：查不出来（非 Windows / API 失败）同样拒绝，绝不写盘。
        mod_install.check_game_gate(action="安装")
        probe_payload = probe_action_payload(settings)
        game_root = probe_payload.get("game_root")
        client_version = probe_payload.get("client_version")
        if not game_root or not client_version:
            raise mod_install.ModInstallError(
                "no_game",
                "还没找到游戏目录或客户端版本，没法安装：先在「填入游戏目录」里把目录填对、"
                "再点「重新检测」。",
            )
        latest = mod_install.fetch_latest(settings.mod_channel, deadline=deadline)
        # 确认框那份 latest.json 已经过期（版本 / sha256 / 文件数变了）→ 拒绝，让玩家重看一遍。
        _require_confirm_matches(
            latest,
            expected_version=expected_version,
            expected_sha256=expected_sha256,
            expected_files_n=expected_files_n,
        )
        # ``latest.files`` = manifest 列出的文件数（不含 manifest 自己）；真正写入的是它 +1。
        listed = latest.get("files")
        write_files = (int(listed) + 1) if isinstance(listed, int) and not isinstance(listed, bool) else None
        zip_path = mod_install.download(
            latest["url"],
            self._mod_storage_dir("tmp"),
            latest["sha256"],
            latest["size"],
            deadline=deadline,
        )
        # 发布包里的 manifest 必须与 latest.json 声明的一致（版本 + 写入文件数）。
        result = mod_install.install(
            zip_path,
            game_root,
            client_version,
            self._mod_storage_dir("backup"),
            expected_version=latest["version"],
            expected_files_n=write_files,
        )
        self._mod_latest = dict(latest)
        self._mod_checked_at = time.time()
        fresh = self._with_mod_update(probe_action_payload(settings))
        self.logger.info(
            "neko_wot 已安装 mod v%s（channel=%s，写入 %d 个文件，备份 %s）",
            result["version"],
            latest["channel"],
            result["written_n"],
            result["backup_dir"] or "无（没有同名旧文件）",
        )
        return {
            "installed": True,
            "version": result["version"],
            "channel": latest["channel"],
            "source": latest["channel"],
            "target": result["target"],
            "files_n": result["written_n"],
            "backed_up": list(result["backed_up"]),
            "backup_dir": result["backup_dir"],
            "probe": fresh,
        }

    @ui.action(label="卸载 mod", icon="🗑", tone="danger", group="config", order=54, refresh_context=False)
    @plugin_entry(
        id="uninstall_mod",
        name="卸载 mod",
        description=(
            "只删 mod_manifest.json 列出的文件（且必须在 9 个 mod 文件 + LICENSE.txt 的白名单内）+ manifest 自己，"
            "**不删目录**、不碰 res_mods 里别的东西；越界的名字跳过、绝不删。"
            "必须传 confirm=true（面板确认框）；游戏在跑或**查不出游戏是否在跑**都直接拒绝；"
            "读不到 manifest 就一个文件都不删。"
        ),
        # 纯本地删 11 个文件，没有网络：90 秒只是给慢磁盘 / 杀毒软件留的余量。
        timeout=90.0,
    )
    async def uninstall_mod_entry(self, **kwargs):
        if not _flag_is_true(kwargs.get("confirm")):
            return Err(SdkError("卸载 mod 需要先确认（confirm=true）：面板上点「确认卸载」再调用。"))
        settings = self._current_settings()
        try:
            payload = await asyncio.to_thread(self._uninstall_mod_work, settings)
        except mod_install.ModInstallError as exc:
            self.logger.warning("neko_wot 卸载 mod 失败：%s", exc.message)
            return Err(SdkError(exc.message, code=exc.reason, details=exc.details))
        except OSError as exc:
            self.logger.warning("neko_wot 卸载 mod 落盘失败：%s", exc)
            return Err(SdkError(f"删文件失败（文件被占用 / 权限不足？）：{exc}", code="write_failed"))
        return Ok(payload)

    def _uninstall_mod_work(self, settings: Settings) -> dict[str, Any]:
        """（**同步**，在线程里跑）进程闸 → 体检 → 只删白名单内的文件。"""
        # 与安装同一套 fail-closed 语义：查不出游戏是否在跑 → 拒绝（不删任何文件）。
        mod_install.check_game_gate(action="卸载")
        probe_payload = probe_action_payload(settings)
        game_root = probe_payload.get("game_root")
        client_version = probe_payload.get("client_version")
        if not game_root or not client_version:
            raise mod_install.ModInstallError(
                "no_game",
                "还没找到游戏目录或客户端版本，没法卸载：先在「填入游戏目录」里把目录填对。",
            )
        result = mod_install.uninstall(game_root, client_version)
        # 本地版本变了：上一次「检查更新」的结论不再成立，清掉（下次打开面板会重新查）。
        self._mod_latest = None
        self._mod_checked_at = None
        fresh = self._with_mod_update(probe_action_payload(settings))
        self.logger.info("neko_wot 已卸载 mod：删了 %d 个文件（目录保留）", len(result["removed"]))
        return {
            "uninstalled": True,
            "target": result["target"],
            "version": result.get("version"),
            "removed": list(result["removed"]),
            "missing": list(result["missing"]),
            "notes": list(result["notes"]),
            "probe": fresh,
        }

    def _with_mod_update(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """``probe_mod`` 的返回体加两个**新**键：``latest`` 与 ``update_available``。

        * ``latest``：最近一次「检查更新」的结果（``None`` = 这次启动还没查过，
          **不是**"没有新版"）；只从内存里的 ``self._mod_latest`` 取，不在这条路上联网；
        * ``update_available``：远端版本是否比**本地 manifest 版本**新；没查过 → ``False``。

        ⛔ 已有键一个都不动（``status`` / ``files`` / ``manifest`` / ``notes`` … 语义不变），
        只是多两个键 —— 老面板不认识它们也不会坏。
        """
        result = dict(payload)
        latest = self._mod_latest
        result["latest"] = dict(latest) if isinstance(latest, Mapping) else None
        result["update_available"] = bool(
            isinstance(latest, Mapping)
            and mod_install.is_newer(latest.get("version"), result.get("installed_version"))
        )
        return result

    def _mod_storage_dir(self, *parts: str) -> Path:
        """插件数据目录下的 mod 工作区：``data/mod/tmp``（下载）/ ``data/mod/backup``（备份）。

        ⛔ **不写游戏目录**：下载包与备份都留在插件自己的数据目录里（``self.data_path``）；
        只有 ``mod_install.install()`` 会把 manifest 列出的文件写进 res_mods。
        """
        base = Path(self.data_path("mod"))
        return base.joinpath(*parts) if parts else base

    # ---------------------------------------------------------------- 面板内部
    def _current_settings(self) -> Settings:
        """当前生效配置（没走完 startup 时按内存里的原始段现算，面板照样能打开）。"""
        settings = self._settings
        if settings is not None:
            return settings
        return parse_settings(self._config_section)

    def _record_decision(self, entry: dict[str, Any], *, allow_when_paused: bool = False) -> None:
        """仲裁器的决策回调 + 测试开口共用：进环形缓冲、更新「最近一句」。

        急停期间仲裁器仍然会把候选判成 ``spoken``（它不知道面板的事），这里**改写成**
        ``dropped reason=paused`` —— 面板上就必须是"本来要说、被急停挡了"，不许显示成
        已经说过（玩家一个字都没听到）。
        """
        if self._paused and not allow_when_paused and entry.get("decision") == "spoken":
            entry = {**entry, "decision": "dropped", "reason": "paused", "text": ""}
        self._decisions.append(dict(entry))
        if entry.get("decision") == "spoken":
            self._last_spoken = {
                "ts": entry.get("ts"),
                "level": entry.get("level"),
                "event_id": entry.get("event_id"),
                "text": entry.get("text"),
            }

    def _apply_updates(self, updates: Mapping[str, Any]) -> dict[str, Any]:
        """落盘之后**就地**热应用到活着的 Arbiter，并把生效值回报给面板。

        顺序：先在**内存里的原始段**上合并 → ``parse_settings``（拿到收口过的真值）→
        逐键 setattr → 最后才替换 ``self._settings``。⛔ 不重建 Arbiter（会丢配额/队列/账本）。
        """
        merged = dict(self._config_section)
        merged.update(updates)
        settings = parse_settings(merged)
        arbiter = self._arbiter
        applied: dict[str, Any] = {}
        if arbiter is not None:
            for key in updates:
                value = getattr(settings, key)
                if key in {"dry_run", "auto_scan"}:
                    # 插件层自己读 ``self._settings``：``dry_run`` 给 ``_speak``，
                    # ``auto_scan`` 给下一次 ``probe_mod``；仲裁器上没有这两个属性。
                    continue
                if key == "history_enabled":
                    self._apply_history_flag(arbiter, bool(value))
                elif key == "interrupt_mode":
                    # 唯一的真相是 ``interrupt_mode``；``interrupt_enabled`` 是派生属性。
                    arbiter.interrupt_mode = settings.interrupt_mode
                    applied["interrupt_enabled"] = arbiter.interrupt_enabled
                else:
                    setattr(arbiter, key, value)
                applied[key] = value
            if "min_gap_s" in updates:
                # 排队时效原本是 ``max(PENDING_TTL_S, min_gap + TTL/2)``（见 Arbiter.__init__），
                # 热改间隔时跟着一起重算，否则"调大间隔"会让排队条目过早过期。
                arbiter.pending_ttl_s = max(
                    PENDING_TTL_S, arbiter.min_gap_s + PENDING_TTL_S / 2
                )
        if "dry_run" in updates:
            applied["dry_run"] = settings.dry_run
        if "auto_scan" in updates:
            applied["auto_scan"] = settings.auto_scan
        self._settings = settings
        self._config_section = merged
        self.logger.info("neko_wot 面板热更新：%s", applied)
        return applied

    @staticmethod
    def _apply_history_flag(arbiter: Arbiter, enabled: bool) -> None:
        """账本开关的**就地**挂/摘：false 只是 ``history = None``，**绝不删账本文件**。"""
        if not enabled:
            arbiter.history = None
            return
        if arbiter.history is None:
            arbiter.history = History(logger=arbiter.logger)

    def _ui_status(self, settings: Settings) -> dict[str, Any]:
        """面板「状态与排障」：连接 / 战斗 / 急停 / 试跑 / 最近一句 / 最近 12 条决策。"""
        now = time.time()
        frame = self._last_frame
        me = getattr(frame, "me", None)
        me = me if isinstance(me, dict) else {}
        last_read_age = None if self._last_read_at is None else max(0.0, now - self._last_read_at)
        data_age = None
        if frame is not None and isinstance(getattr(frame, "ts", None), (int, float)):
            data_age = max(0.0, now - float(frame.ts))
        status = self._last_read_status
        read_error = (
            self._last_read_detail or None if status in _READ_ERROR_STATUSES else None
        )
        recent = list(self._decisions)[-RECENT_FOR_PANEL:]
        recent.reverse()  # 面板约定：新 → 旧
        # v2.59：**只在这里**把状态收成面板展示副本（``{MASTER_NAME}`` 消毒 + 原因中文化）。
        # ⛔ ``self._decisions`` / ``self._last_spoken`` 里仍是原文：播报走 ``_push_voice``，
        # 占位符必须留给宿主在注入边界展开（见 ``panel.display_text`` 顶部规矩 2）。
        return display_status(
            {
                "mod": {
                    "state_path": resolve_state_path(settings.state_path),
                    "last_read_age_s": last_read_age,
                    "data_age_s": data_age,
                    "stale": status == STATUS_STALE,
                    "stale_after_s": settings.stale_seconds,
                    "error": read_error,
                },
                "battle": {
                    "in_battle": bool(frame is not None and getattr(frame, "ok", False) and frame.mode == "battle"),
                    "dead": me.get("alive") is False,
                    "vehicle": me.get("vehicle_name") or me.get("vehicle"),
                },
                "paused": self._paused,
                "dry_run": settings.dry_run,
                "last_spoken": dict(self._last_spoken) if self._last_spoken else None,
                "recent": recent,
            },
            # 主人名字只认**显式**来源（用户在 ``[neko_wot]`` 里写的 ``master_name``）；
            # 宿主 SDK 不暴露它，没有就由展示层删掉占位符。
            master_name=resolve_master_name(self._config_section, settings),
        )

    # ------------------------------------------------------------------ 内部
    def _poll_once(self, settings: Settings, arbiter: Arbiter, now: float) -> str | None:
        """采样一帧；有新话要说就发出去。返回说出的文本（测试用）。"""
        # 话术热更新（v2.8）：只 stat 一下 phrases.json 的 mtime+size，变了才重读。
        # 放在每帧的入口处，所以"改文件 → 下一帧生效"（≤ poll_interval_s），不用重启插件。
        PHRASE_BOOK.reload_if_changed()
        frame = read_state_file(
            resolve_state_path(settings.state_path),
            stale_seconds=settings.stale_seconds,
            prev_seq=self._prev_seq,
            now=now,
        )
        # v2.58：把这一帧的现场留给面板（连接 / 落后多久 / 读盘错误都在这里）。
        self._last_frame = frame
        self._last_read_at = now
        self._last_read_status = frame.status
        self._last_read_detail = frame.detail
        if frame.status == STATUS_OK and frame.seq is not None:
            if not self._primed:
                # 首帧只对齐基线：盘上那些事件是"我启动之前就发生的"，一句都不说。
                # （events 是滑动窗口，重启后 _seen 是空的 → 不设基线就把上一局
                #  的阵亡/结算重播一遍。2026-10-28 dry-run 实测确有此现象。）
                self._primed = True
                self._prev_seq = frame.seq
                arbiter.prime(frame)
                self.logger.info(
                    "neko_wot 首帧对齐基线：seq=%s arena=%s 忽略历史事件 %d 条",
                    frame.seq,
                    frame.arena_id,
                    len(frame.events),
                )
                return None
            self._prev_seq = frame.seq
        text = arbiter.observe(frame, now)
        if text and not self._paused:
            # v2.58：急停期间**一个字节都不投给猫娘**（含 critical / battle_end），但
            # ``observe`` 照跑、决策照记（``_record_decision`` 会把 spoken 改写成
            # ``dropped reason=paused``），所以面板上看得见"本来要说什么、被急停挡了"。
            # ``observe()`` 的返回值恒等于 ``last_cue.text``（直发 / 插队 / 队列补说
            # 三条出口都走 ``_announce``），所以 level / event_id 照抄它就行，通道层
            # 不自己猜事件。万一没有 cue（理论上到不了），``_speak`` 会退回
            # ``DEFAULT_LEVEL``。
            cue = arbiter.last_cue
            self._speak(
                settings,
                text,
                level=cue.level if cue is not None else None,
                event_id=cue.event_id if cue is not None else None,
                # v2.46：``observe()`` 返回的就是台词表里的那一句 = 审过的原句。
                # 显式传进来，verbatim 的发送闸才有"标准答案"可比。
                approved=text,
            )
        return text

    def _speak(
        self,
        settings: Settings,
        text: str,
        *,
        level: str | None = None,
        event_id: str | None = None,
        approved: str | None = None,
    ) -> None:
        """把仲裁器选出来的那一句送进宿主通道（v2.12 / US-004 三模式）。

        ``level`` / ``event_id`` 由 :meth:`_poll_once` 从 ``arbiter.last_cue`` 抄来；
        直接调用（既有用例、手工调试）不传时按 ``DEFAULT_LEVEL`` 处理、``event_id``
        留空串 —— 通道层只照抄，不猜"这句属于哪条事件"。

        v2.46：``approved`` = **审过的那一句**（台词表原文）。``text`` 与它不一致时
        （追加了建议/动作提示/"记得…"/打气，或被整句改写）一律按 :func:`enforce_verbatim`
        收口 —— 这条闸放在"交给 TTS/播报"的最后一层，是 verbatim 契约的兜底。
        不传 ``approved`` 时等于 ``approved = text``（既有调用路径逐字节不变）。

        * ``verbatim``（默认）→ :meth:`_push_voice` + 完整复述契约 metadata：**要出声**，
          让 LLM 只复述审过的台词；
        * ``bubble`` → :meth:`_push_bubble`：``blind`` + ``["chat"]``，0 token、不发声；
        * ``llm`` → :meth:`_push_voice` 但**不带**复述契约：v2.8 现状，放开让模型说；
        * ``info_channel="bubble"`` 且这一句是 info 档 → 无论 ``output_mode`` 是什么，
          这一句单独降成气泡（机制回执最容易被嫌吵）。
        """
        gate = text if approved is None else approved
        violation = verbatim_violation(gate, text)
        if violation is not None:
            # 兜底触发本身要留痕：说明上游（宿主/LLM/未来的调用点）给的不是审过的那句。
            self.logger.info("verbatim 收口：%s，只播审过的原句 %r", violation, gate)
            text = gate
        if settings.dry_run:
            self.logger.info("[dry-run] 本应说出：%s", text)
            return
        cue_level = _cue_level(level)
        priority = _resolve_priority(settings, cue_level)
        coalesce_key = coalesce_key_for(event_id)
        if cue_level == LEVEL_INFO and settings.info_channel == INFO_CHANNEL_BUBBLE:
            self._push_bubble(
                settings, text, level=cue_level, event_id=event_id, priority=priority, coalesce_key=coalesce_key
            )
            return
        if settings.output_mode == OUTPUT_MODE_BUBBLE:
            self._push_bubble(
                settings, text, level=cue_level, event_id=event_id, priority=priority, coalesce_key=coalesce_key
            )
            return
        self._push_voice(
            settings,
            text,
            level=cue_level,
            event_id=event_id,
            priority=priority,
            coalesce_key=coalesce_key,
            # 只有 verbatim 发"只复述别扩写"的契约；llm 模式的语义就是自由发挥
            # （能走到这里的只剩 verbatim / llm 两支，bubble 上面已经返回了；
            #  脏值 settings 层已经回落到 verbatim，不会落到别的字符串上）。
            recommend=settings.output_mode == OUTPUT_MODE_VERBATIM,
        )

    def _push_voice(
        self,
        settings: Settings,
        text: str,
        *,
        level: str,
        event_id: str | None,
        priority: int,
        coalesce_key: str,
        recommend: bool,
    ) -> None:
        """出声通道：``ai_behavior="respond"`` + ``visibility=[]``（verbatim / llm 共用）。

        为什么 verbatim 也走 ``respond``（v2.12 把 v2.9 的结论**反过来**了，理由在这）：
        v2.9 用 ``blind`` + ``["chat"]`` 只求"原文显示"，代价是**永远不出声**；G3 要求
        台词要出声，而插件侧**没有**"直接朗读固定文本"的入口（``direct_reply`` 只有宿主
        ``agent_server`` 能发，bridge 不转发），能出声的就只有 ``respond``。于是 verbatim
        的"不改写"不再靠绕过 LLM，而是靠 **把 LLM 的活退化成复述**：审过的原句
        （``plugin_recommended_reply``）+ 字数上限（``max_reply_chars``）+ 约束文本
        （``reply_contract``）一起进 metadata，宿主照做就逐字。

        ``visibility=[]``：``respond`` 已经会让宿主把这句话说出来，再叠 ``["chat"]``
        会把同一句再渲染成一条 system 气泡 = 玩家听一遍、屏幕再看一遍多余的块。
        ``["chat"]`` 只属于 :meth:`_push_bubble`。
        """
        metadata = self._build_metadata(
            settings,
            text,
            level=level,
            event_id=event_id,
            priority=priority,
            coalesce_key=coalesce_key,
            recommend=recommend,
        )
        # 口径成文版（v2.12 / US-005 复核，与上面这段理由一致）：README「输出模式」一节
        # 与 ``docs/OUTPUT_CHANNEL.md`` 的「v2.12 结论更新」。改通道语义时三处一起改。
        result = self.push_message(
            visibility=[],
            ai_behavior="respond",
            parts=[{"type": "text", "text": text}],
            source=PUSH_SOURCE,
            priority=priority,
            coalesce_key=coalesce_key,
            metadata=metadata,
        )
        self._log_push_result(result)

    def _push_bubble(
        self,
        settings: Settings,
        text: str,
        *,
        level: str,
        event_id: str | None,
        priority: int,
        coalesce_key: str,
    ) -> None:
        """气泡通道：``blind`` + ``visibility=["chat"]``（v2.9 verbatim 的原路）。

        bridge 把 ``blind`` 映射成 ``delivery_mode=silent``（宿主还有一道
        ``ai_behavior=="blind"`` 硬闸兜底）：不建 callback、不起 turn = 0 token；
        ``"chat"`` 让 parts 原文变成一条 ``role='system'`` 气泡。**不发声**。

        两个入口共用这一个落点：``output_mode="bubble"``（整档气泡）与
        ``info_channel="bubble"`` 且这一句是 info 档（只降 info）。
        ``priority`` / ``coalesce_key`` / ``metadata`` 一样不少 —— metadata 不花钱，
        少一条分支就少一个"为什么气泡不顶替旧气泡"的坑。
        """
        metadata = self._build_metadata(
            settings,
            text,
            level=level,
            event_id=event_id,
            priority=priority,
            coalesce_key=coalesce_key,
            recommend=True,
        )
        result = self.push_message(
            visibility=["chat"],
            ai_behavior="blind",
            parts=[{"type": "text", "text": text}],
            source=PUSH_SOURCE,
            priority=priority,
            coalesce_key=coalesce_key,
            metadata=metadata,
        )
        self._log_push_result(result)

    def _build_metadata(
        self,
        settings: Settings,
        text: str,
        *,
        level: str,
        event_id: str | None,
        priority: int,
        coalesce_key: str,
        recommend: bool,
    ) -> dict[str, object]:
        """metadata 通道（形状照抄战雷 ``neko_dispatcher.py`` 的 1100~1120 行）。

        公共键三档全带：宿主靠 ``coalesce_key`` 顶替没出口的旧战况、靠 ``priority``
        数值决定谁先出口 —— 少了它们，气泡和出声两条路就会各排各的队。
        ``coalesce_key`` **必须和 kwargs 那条通道同值**（锚点用专属 key，见
        :func:`coalesce_key_for`）：两条通道各带一把 key 时，宿主按哪个排队都说不清。
        ``event_id`` 逐句带真值：有 ``last_cue`` 就照抄，没有就**留空串**（"不知道是
        哪条事件"比瞎填一个 id 安全，宿主/日志按空串处理）。
        """
        metadata: dict[str, object] = {
            "plugin": PUSH_SOURCE,
            "event_id": event_id or "",
            "level": level,
            "priority": priority,
            "coalesce_key": coalesce_key,
            "replace_pending": True,
            # 兼容位：宿主当前**没有**消费点。真正生效的是 coalesce_key + priority；
            # 照抄战雷的形状只是为了让宿主将来接的时候两边字段对得上。
            "interrupt_pending": level == LEVEL_CRITICAL and settings.interrupt_enabled,
            # ---- v2.28：播报时效（**本版修"播报过时"的主手段**）----
            # 宿主已经把这条路打通了（只读、不改宿主）：``proactive_bridge`` 把 metadata
            # 里的 ``expires_in_s`` 转发给 ``character_runtime._resolve_callback_expiry``，
            # 换算成截止时间；``ProactiveDeliveryManager`` 默认 90 秒的回收时效之外，
            # ``_drop_stale`` 一到点就**不念**。插件这边只负责说"这句话还能成立多久"。
            # 值按 level / event_id 取（唯一来源 :func:`speech_ttl_for`），秒、float、> 0。
            "expires_in_s": speech_ttl_for(settings, level, event_id),
        }
        if recommend:
            metadata.update(
                {
                    "plugin_recommended_reply": text,
                    "max_reply_chars": REPLY_MAX_CHARS,
                    "reply_max_chars": REPLY_MAX_CHARS,
                    "reply_contract": REPLY_CONTRACT,
                    "battle_reply_contract": REPLY_CONTRACT,
                    "live_reply_contract": REPLY_CONTRACT,
                }
            )
        return metadata

    def _log_push_result(self, result: object) -> None:
        if isinstance(result, dict) and result.get("submitted") is False:
            self.logger.info("push_message rejected: %s", result.get("reason"))


def _panel_updates_from(kwargs: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    """面板动作的参数收口（``{"updates": {...}}`` 与扁平 ``{key: value}`` 两种形状都收）。

    返回 ``(updates, error)``：``error`` 非空就是 ``Err`` 的文案（**不静默吞**）。
    """
    raw: object = kwargs.get("updates")
    if raw is None:
        raw = {key: value for key, value in kwargs.items() if key in PANEL_KEYS}
    try:
        return normalize_updates(raw), None
    except PanelError as error:
        return {}, str(error)


def _cue_level(level: str | None) -> str:
    """把外部传进来的档位收口成三档之一（未登记 / ``None`` → ``DEFAULT_LEVEL``）。"""
    return level if isinstance(level, str) and level in LEVEL_PRIORITY else DEFAULT_LEVEL


def speech_ttl_for(settings: Settings, level: str, event_id: str | None) -> float:
    """这句话该带多长的时效（秒，``float`` 且 > 0）—— ``metadata.expires_in_s`` 的唯一来源。

    取值顺序（v2.28 产品口径定死）：

    1. ``battle_end`` → ``speech_ttl_battle_end``（结算复盘是长句，TTS 要念很久）；
    2. ``battle_start`` → ``speech_ttl_battle_start``（开场白晚了就不像开场）；
    3. 其余按**档位**：``critical`` 14 秒 / ``warning`` 8 秒 / ``info`` 6 秒。

    为什么 level 优先于"具体事件"：时效的本质是"这句话的**局面**还能成立多久"，
    而局面成立多久正是 ``EVENT_LEVELS`` 那张表的语义；两个例外（开场/结算）是"长句"，
    与急缓无关，所以单独按 event_id 拎出来。

    ``level`` 传进来一定是 :func:`_cue_level` 收口过的三档之一（调用点只有
    ``_push_voice`` / ``_push_bubble``），这里不做二次猜测：认不出来的档位按
    ``warning`` 处理（``DEFAULT_LEVEL`` 同一口径）。
    """
    if event_id == "battle_end":
        return settings.speech_ttl_battle_end
    if event_id == "battle_start":
        return settings.speech_ttl_battle_start
    if level == LEVEL_CRITICAL:
        return settings.speech_ttl_critical
    if level == LEVEL_INFO:
        return settings.speech_ttl_info
    return settings.speech_ttl_warning


def _resolve_priority(settings: Settings, level: str) -> int:
    """档位 → 通道层 priority（**只从** ``LEVEL_PRIORITY`` 取，不在这里写死 90/50/10）。

    ``interrupt_enabled=False`` 时 critical 降到 warning 的 50 —— 这是"关掉打断"的
    **唯一**实现方式：宿主只看这个数字，别指望 ``interrupt_pending``。
    """
    if level == LEVEL_CRITICAL and not settings.interrupt_enabled:
        return LEVEL_PRIORITY[LEVEL_WARNING]
    return LEVEL_PRIORITY[level]
