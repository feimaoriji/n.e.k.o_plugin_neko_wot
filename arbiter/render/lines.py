"""事件台词渲染：受击 / 掉血 / 协助 / 战况 / 人数 / 模式切换 / 伤害播报。

无状态纯函数：输入 payload（或帧字段）+ 话术本，输出一句文本或 ``None``。
不写日志、不取时钟、不改任何 ``Arbiter`` 字段。
"""

from typing import Any

from ...phrases import PHRASE_BOOK, PhraseBook
from .._values import _as_count, _as_number
from ..config_arena import (
    NUMBERS_BIG_ADV,
    NUMBERS_EVEN,
    NUMBERS_SMALL_ADV,
    NUMBERS_SMALL_DIS,
    NUMBERS_TIERS,
    NUMBERS_UNKNOWN,
    NUMBERS_WAVE,
)
from ..config_speech import YOU_SHOT_EVENT_ID, YOU_SHOT_MAX_DMG, YOU_SHOT_MAX_SHOTS
from ..hitdir import _hit_band_text, _hit_direction_band_for
from .values import _cn_number, _low_hp_line, _spoken_health


def _render_team_loss(
    payload: dict[str, Any],
    *,
    enemy: bool,
    book: PhraseBook = PHRASE_BOOK,
) -> str | None:
    """战况计数话术（派生层）：只说 ``n`` 掉几个，**一句都不提还剩几个**。

    为什么砍掉"还剩 N 个"（2026-11-01 04:00 实机 dry-run）：
    那一局报出"干掉一个，还剩 1 个"，可这局实际是 15v15 —— ``team.enemy_alive``
    只有 1~2，因为 mod 侧的车队计数只覆盖 AoI 内可见车，敌人总数根本不可知；
    雾战下连"我方/敌方总编队数"都不可靠。数字不确定就一个字都别说，这是
    2026-10-28 定下的规矩。

    ``left`` 仍然从 payload 里解析（合成事件必须带全，缺了说明这帧数据不对），
    但**故意不进文案**。将来 mod 侧真能给出可靠的编队总数，再把 left 接回话术，
    例如 ``干掉一个，还剩 {left} 个。``。

    ``n`` 必须是正整数才说得出口 —— 不合法就返回 None（宁可不说，不许编数字）。
    """
    left = _as_count(payload.get("left"))
    n = _as_count(payload.get("n"))
    if left is None or n is None or n <= 0:
        return None
    event_id = "enemy_killed" if enemy else "ally_killed"
    if n == 1:
        return book.text(event_id, "one")
    return book.text(event_id, "many", n=n)


# 单次伤害到这个量级才配一句"挨了一下狠的"（作者 2026-10-28 定的阈值：
# 300 太吵，被两门车轮流磨也够 300；500 才真是"一炮闷在脸上"）。
BIG_HIT_DELTA = 500


def _render_you_hit(
    payload: dict[str, Any],
    *,
    book: PhraseBook = PHRASE_BOOK,
    direction_enabled: bool = True,
    lr_enabled: bool = False,
) -> str | None:
    """受击话术：**只说方位档**，一句一档。

    合规上这是最敏感的一句 —— 距离、来袭角度、攻击者、弹种一个都不能出现，
    所以这里只读 ``yaw`` / ``yaw_deg`` / ``hull_yaw`` / ``blocked`` 四个白名单键。

    方位算法照抄 mod 仓 ``docs/HIT_DIRECTION.md #5``（v2.22 修掉旧版的参考系错误：
    旧版把**世界系敌→我**的 ``yaw_deg`` 当成"相对车体"，方位词是错的）。

    **硬闸**：``hull_yaw`` 或 ``yaw``（含 ``yaw_deg`` 兜底）任一缺失 / 非数字 / 为
    ``null`` → 退回 ``no_yaw``（"挨了一下"），一个方位词都不说。
    ``direction_enabled=False``（配置关掉、或同档 8 秒内已经说过）走同一条退路。
    """
    # 跳弹/未击穿（有受击、没掉血）单独一句：这时候说方向没意义，说"跳弹"才有用。
    if payload.get("blocked") is True:
        return book.text("you_hit", "blocked")
    band = _hit_direction_band_for(payload, direction_enabled=direction_enabled, lr_enabled=lr_enabled)
    if band is None:
        # 缺字段 / 开关关掉：只说"挨了一下"，方向不猜（⛔ 不拿 0 或上一帧顶替）。
        return book.text("you_hit", "no_yaw")
    return _hit_band_text(band, lr_enabled=lr_enabled, book=book)


def _render_mode_switched(payload: dict[str, Any], *, book: PhraseBook = PHRASE_BOOK) -> str | None:
    """战斗模式切换（液压悬挂）：开/关各一句。

    ``activated`` 不是真布尔（老版本 mod 没这个键）时不猜方向，只说"切了一下"。
    """
    activated = payload.get("activated")
    if activated is True:
        return book.text("mode_switched", "on")
    if activated is False:
        return book.text("mode_switched", "off")
    return book.text("mode_switched", "unknown")


def _render_team_numbers(payload: dict[str, Any], *, book: PhraseBook = PHRASE_BOOK) -> str | None:
    """人数差话术：按档位取句，**缺数字就一个字都不说**（宁可没有，不许编）。

    这里只读 ``tier`` / ``ally`` / ``enemy`` 三个白名单键；敌方位置、血量、车型
    一个都不在 payload 里（合成事件时就没带）。
    数字档必须两个人数都在，否则退成"看不见"那一档也不对（那是换了个说法编事实）→
    直接返回 ``None``。
    """
    tier = payload.get("tier")
    if not isinstance(tier, str) or tier not in NUMBERS_TIERS:
        return None
    ally = _as_count(payload.get("ally"))
    enemy = _as_count(payload.get("enemy"))
    if tier in (NUMBERS_WAVE, NUMBERS_UNKNOWN):
        if ally is None:
            return None
        return book.text("team_numbers", tier, ally=ally)
    if ally is None or enemy is None:
        return None
    if tier == NUMBERS_BIG_ADV:
        # 敌方清零时不说"还剩 0 个"（听着像没打完）—— 换一句收尾的。
        if enemy == 0:
            return book.text("team_numbers", "cleared")
        return book.text("team_numbers", tier, enemy=enemy)
    if tier == NUMBERS_SMALL_ADV:
        return book.text("team_numbers", tier, diff=ally - enemy)
    if tier == NUMBERS_EVEN:
        return book.text("team_numbers", tier, ally=ally, enemy=enemy)
    if tier == NUMBERS_SMALL_DIS:
        return book.text("team_numbers", tier, diff=enemy - ally)
    return book.text("team_numbers", tier)


def _render_damage(payload: dict[str, Any], event_seq: int = 0, *, book: PhraseBook = PHRASE_BOOK) -> str | None:
    """掉血话术：血量说中文口语（一千八百 / 三百八十），见底了说句俏皮话。

    数值来源优先用写端给的绝对血量（v1.9 起 payload.health），拿不到才退回百分比。
    精度：千位以上只到百位、百位段只到十位 —— 血条一直在抖，念"一千八百三十四"
    既拗口也没用（作者 2026-10-28 的口语习惯：多于一百说 X千X百，低于一百说剩个
    方向盘）。
    """
    health = _as_number(payload.get("health"))
    delta = _as_number(payload.get("delta"))

    if health is not None and health <= 0:
        # 归零那一下不说：紧接着的 you_died 才是该说的话。
        return None
    if health is not None:
        if health < 100:
            # 低血俏皮话是**唯一**按 ``event.seq`` 轮换的话术（v2.0 起的行为）：
            # 换成"局内次数"会改变轮换顺序，等于改了台词。
            return _low_hp_line(book, event_seq)
        spoken = _spoken_health(int(health))
        if spoken:
            if delta is not None and delta >= BIG_HIT_DELTA:
                return book.text("you_damaged", "big_hit", spoken=spoken)
            return book.text("you_damaged", "plain_health", spoken=spoken)
    ratio = payload.get("ratio_after")
    if isinstance(ratio, (int, float)) and not isinstance(ratio, bool):
        # 用 floor 不用 round：96.5% 和 95.7% 四舍五入都会说成 "96%"，
        # 听着像卡了重复（2026-10-28 实机就是这么连说两次 96%）。
        percent = max(0, min(100, int(float(ratio) * 100)))
        return book.text("you_damaged", "percent", percent=percent)
    return book.text("you_damaged", "unknown")


# 协助伤害（v2.2）：轻坦主要靠它，所以也该念。写端只在"累计涨了 ≥50"或
# "安静 ≥10s 且确有增长"时才发一条，payload = {total, delta}。
# v2.34：**取消按 delta 分档**（"这一波帮得狠"前缀不再使用）—— 车辆等级跨度太大，
# 固定 200 的台阶对低级车/高级车不是一回事；现在统一只说累计值，静默期另由
# ``assist_quiet_s``（默认 3.0s）平铺控制。常量保留只为历史口径。
BIG_ASSIST_DELTA = 200


def _render_assisted(payload: dict[str, Any], *, book: PhraseBook = PHRASE_BOOK) -> str | None:
    """协助伤害话术：``协助伤害攒到{spoken}了。``（v2.34 起不再按 delta 分档）。

    ``total`` 不是非负整数就**一个字都不说**（写端读不到字段本来就不发事件，
    这里再兜一层：宁可没有，不许编数字）。
    取整口径与 ``_spoken_health`` 完全一致（≥1000 到百位、否则到十位），
    不足一百的极小值退回个位数说法（正常不会出现：写端最小上报步进是 50）。
    """
    total = payload.get("total")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        return None
    spoken = _spoken_health(int(total))
    if spoken is None:
        if total <= 0:
            return None
        spoken = _cn_number(int(total))
    return book.text("you_assisted", "plain", spoken=spoken)


def _render_you_shot(payload: dict[str, Any], *, book: PhraseBook = PHRASE_BOOK) -> str | None:
    """伤害播报：一梭子一句（v2.33）。

    只认 burst 合并后的形状 ``{n, total}``（原始 ``{victim_id, dmg}`` 在
    ``_absorb_shots`` 就已被摘掉，永远走不到这里）：

    * ``n <= 1`` → 单发档 ``打了 {dmg}。``（``total`` 就是这一发）；
    * ``n >= 2`` → 一梭档 ``连中 {n} 发，打了 {total}。``

    字段缺失 / 非整数 / 非正数 → ``None``（宁可不说，不许编）。``n`` 和 ``total``
    分别按 ``YOU_SHOT_MAX_SHOTS`` / ``YOU_SHOT_MAX_DMG`` 兜一层，脏 payload 里的
    天文数字不会进话术。
    """
    shots = _as_count(payload.get("n"))
    total = _as_count(payload.get("total"))
    if shots is None or total is None or not 1 <= shots <= YOU_SHOT_MAX_SHOTS:
        return None
    if not 1 <= total <= YOU_SHOT_MAX_DMG:
        return None
    if shots <= 1:
        return book.text(YOU_SHOT_EVENT_ID, "single", dmg=total)
    return book.text(YOU_SHOT_EVENT_ID, "burst", n=shots, total=total)
