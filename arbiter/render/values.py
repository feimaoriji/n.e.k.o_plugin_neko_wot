"""渲染零件：中文数字 / 血量口语 / 低血俏皮话轮换 / 车名清洗 / 数值格式。

无状态纯函数，不持有任何计时器或账本。
"""

from ...phrases import DEFAULT_PHRASES, PhraseBook
from ...state_reader import Frame
from ..config_speech import _MAX_TEXT_FIELD


def _low_hp_line(book: PhraseBook, event_seq: int) -> str | None:
    """挑一句"血量见底"的俏皮话并按 ``low_hp_wrapped`` 包一层。

    俏皮话那一档被删空时退成 ``unknown``（"掉血了，注意点。"），
    绝不吐出"血量见底了，。"这种半截句子。
    """
    lines = book.lines("you_damaged", "low_hp")
    if not lines:
        return book.text("you_damaged", "unknown")
    return book.text("you_damaged", "low_hp_wrapped", low_hp=lines[int(event_seq) % len(lines)])


# 血量见底时的俏皮话（作者的口癖：剩个方向盘 / 螺丝钉）。轮着用，一局不重复。
# v2.8 起正文在 ``phrases.json`` 的 ``you_damaged.low_hp``；这里保留常量是为了
# **内置默认表与用例的对照**（``test_arbiter`` 拿它验轮换），运行期不读它。
LOW_HP_LINES = DEFAULT_PHRASES["you_damaged"]["low_hp"]

_CN_DIGITS = "零一二三四五六七八九"


def _cn_number(value: int) -> str:
    """0..9999 的中文念法（血条够用，不处理"万"）。"""
    if value <= 0:
        return "零"
    if value < 10:
        return _CN_DIGITS[value]
    if value < 20:
        return "十" + (_CN_DIGITS[value % 10] if value % 10 else "")
    if value < 100:
        tens, ones = divmod(value, 10)
        return _CN_DIGITS[tens] + "十" + (_CN_DIGITS[ones] if ones else "")
    if value < 1000:
        hundreds, rest = divmod(value, 100)
        head = _CN_DIGITS[hundreds] + "百"
        if rest == 0:
            return head
        if rest < 10:
            return head + "零" + _CN_DIGITS[rest]
        return head + _cn_number(rest)
    thousands, rest = divmod(value, 1000)
    head = _CN_DIGITS[thousands] + "千"
    if rest == 0:
        return head
    if rest < 100:
        return head + "零" + _cn_number(rest)
    return head + _cn_number(rest)


def _spoken_health(health: int) -> str | None:
    """血量 → 口语（1834 → 一千八百；841 → 八百四十；388 → 三百八十）。"""
    if health < 100:
        return None
    rounded = health // 100 * 100 if health >= 1000 else health // 10 * 10
    if rounded <= 0:
        return None
    return _cn_number(rounded)


def _fmt(value: float | int) -> str:
    """整数就按整数说，真有小数才带一位（结算伤害数用得上）。"""
    number = float(value)
    if number == int(number):
        return str(int(number))
    return "%.1f" % number


# 内部 ID 形如 ``china:Ch71_WZ_219``：国家前缀 + 编号前缀 + 型号。
# 客户端能给出本地化串（``WZ219``）时走 me.vehicle_name，这里只当兜底清洗。
def _display_vehicle(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw:
        return None
    name = raw.strip()
    if ":" in name:  # 去国家命名空间
        name = name.split(":", 1)[1]
    if "_" in name:
        head, tail = name.split("_", 1)
        # ``Ch71`` / ``R45`` / ``GB92`` 这种"字母+数字"是编号前缀，不是型号
        if tail and head[:1].isalpha() and any(ch.isdigit() for ch in head[:3]):
            name = tail
    name = name.replace("_", "-")
    return name[:_MAX_TEXT_FIELD] or None


def _own_vehicle(frame: Frame) -> str | None:
    me = frame.me if isinstance(frame.me, dict) else {}
    for key in ("vehicle_name", "vehicle"):
        value = me.get(key)
        if isinstance(value, str) and value:
            return _display_vehicle(value)
    return None
