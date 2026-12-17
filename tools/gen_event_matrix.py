# -*- coding: utf-8 -*-
"""生成 ``docs/EVENT_MATRIX.md`` —— 播报事件矩阵的单一事实源（v2.39）。

两半来源，**都只读**：

* **AUTO 半**：用 :mod:`ast` 静态解析 ``arbiter/config_speech.py`` /
  ``settings.py`` / ``data/phrases.json``，取档位、档内位次、通道 priority、
  同类冷却、排队/额度/锚点这些代码事实；
* **人工半**：``docs/EVENT_MATRIX_MANUAL.md`` 里 28 个事件的「触发条件 / 闸门」。

⛔ **绝不 import 插件模块**：插件有宿主依赖，命令行直接 import 会有副作用/直接炸。
本脚本只用标准库，``ast`` 只读源码。

用法（在插件目录下）::

    .venv\\Scripts\\python.exe tools\\gen_event_matrix.py            # 重新生成
    .venv\\Scripts\\python.exe tools\\gen_event_matrix.py --check    # 只比对，退出码 0/1

退出码：0 = 成功/一致；1 = ``--check`` 发现漂移；2 = 输入缺失/无法静态求值/人工列不一致。
AUTO 区块之外的人工内容（说明、历史）在重新生成时**原样保留**。
"""

from __future__ import annotations

import argparse
import ast
import datetime
import difflib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLUGIN_DIR = Path(__file__).resolve().parents[1]
CONFIG_SPEECH_PATH = Path("arbiter") / "config_speech.py"
CONFIG_ARENA_PATH = Path("arbiter") / "config_arena.py"
SETTINGS_PATH = Path("settings.py")
PHRASES_PATH = Path("data") / "phrases.json"
MANUAL_PATH = Path("docs") / "EVENT_MATRIX_MANUAL.md"
DEFAULT_OUT = Path("docs") / "EVENT_MATRIX.md"

AUTO_BEGIN = "<!-- AUTO:BEGIN 由 tools/gen_event_matrix.py 生成，勿手改 -->"
AUTO_END = "<!-- AUTO:END -->"
TITLE = "# 播报事件矩阵（单一事实源）"
HEADER_TEMPLATE = (
    "> 本文件由 tools/gen_event_matrix.py 生成，别手改 AUTO 区块。"
    "（{baseline} · 生成于 {generated_at}）"
)
HEADER_RE = re.compile(r"^> 本文件由 tools/gen_event_matrix\.py 生成.*$", re.MULTILINE)
GENERATED_AT_RE = re.compile(r"生成于 (\d{4}-\d{2}-\d{2} \d{2}:\d{2})")
BASELINE_RE = re.compile(r"基线[：:]\s*插件\s*(v?\d+(?:\.\d+)*)")
DEFAULT_BASELINE = "插件版本未知"

# 从 config_speech.py 静态抽取的常量（一个都不能少；搬走/改名 → 退出码 2）。
CODE_CONSTANTS = (
    "EVENT_LEVELS",
    "PRIORITY",
    "LEVEL_PRIORITY",
    "TYPE_COOLDOWN_S",
    "DERIVED_COOLDOWN_S",
    "DERIVED_EVENT_IDS",
    "DEFERRABLE",
    "GAP_BYPASS",
    "DEATH_QUIET_BYPASS",
    "LATEST_WINS",
    "QUOTA_EVENT_IDS",
    "SEEN_LOG_IDS",
    "FRONTLINE_TEAM_COOLDOWN_S",
    "DEFAULT_COOLDOWN_S",
    "LEVELS",
    "DEFAULT_LEVEL",
    "DEFAULT_PRIORITY",
    "PENDING_MAX",
    "PENDING_TTL_S",
)
# 全局闸表用到的配置默认值（settings.DEFAULTS 的键）。
DEFAULT_KEYS = ("min_gap_s", "idle_fill_s", "speech_burst_max", "death_quiet_s", "team_events_enabled")

# 表格列名（生成侧固定；人工列的列名由 MANUAL 表头决定）。
MATRIX_COLUMNS = (
    "档位",
    "事件 id",
    "档内值",
    "通道 priority",
    "同类冷却",
    "触发条件",
    "闸门",
    "特殊规则",
)
MAX_REPORT_LINES = 60


class MatrixInputError(Exception):
    """输入缺失 / 人工列与代码不一致 / AUTO 标记损坏。对应退出码 2。"""


@dataclass(frozen=True)
class ManualRow:
    level: str
    event_id: str
    trigger: str
    gate: str


@dataclass(frozen=True)
class ManualDoc:
    rows: tuple[ManualRow, ...]
    baseline: str

    @property
    def rows_by_id(self) -> dict[str, ManualRow]:
        return {row.event_id: row for row in self.rows}


@dataclass(frozen=True)
class Matrix:
    code: dict[str, Any]
    defaults: dict[str, Any]
    speech_burst_window_s: float
    phrase_ids: frozenset[str]
    manual: ManualDoc
    team_event_ids: frozenset[str]


# ---------------------------------------------------------------- AST 静态求值
def _eval_node(node: ast.AST, env: dict[str, Any]) -> Any:
    """把一个"纯字面量"表达式求值；只认模块级常量表里实际出现的写法。"""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        raise KeyError(node.id)
    if isinstance(node, ast.Dict):
        result = {}
        for key_node, value_node in zip(node.keys, node.values):
            if key_node is None:
                raise ValueError("不支持 ** 展开的字典")
            result[_eval_node(key_node, env)] = _eval_node(value_node, env)
        return result
    if isinstance(node, ast.Set):
        return {_eval_node(item, env) for item in node.elts}
    if isinstance(node, ast.Tuple):
        return tuple(_eval_node(item, env) for item in node.elts)
    if isinstance(node, ast.List):
        return [_eval_node(item, env) for item in node.elts]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _eval_node(node.operand, env)
        return -value if isinstance(node.op, ast.USub) else +value
    if isinstance(node, ast.BinOp):
        binary = {
            ast.Add: lambda left, right: left + right,
            ast.Sub: lambda left, right: left - right,
            ast.Mult: lambda left, right: left * right,
            ast.Div: lambda left, right: left / right,
            ast.Mod: lambda left, right: left % right,
        }.get(type(node.op))
        if binary is None:
            raise ValueError(f"不支持的二元运算 {type(node.op).__name__}")
        return binary(_eval_node(node.left, env), _eval_node(node.right, env))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords and len(node.args) == 1:
        constructor = {"frozenset": frozenset, "set": set, "tuple": tuple, "list": list}.get(node.func.id)
        if constructor is not None:
            return constructor(_eval_node(node.args[0], env))
    raise ValueError(f"不支持的表达式 {type(node).__name__}")


def _module_environment(tree: ast.Module) -> dict[str, Any]:
    """模块级 ``NAME = <纯字面量>`` / ``NAME: T = <纯字面量>`` → 字典。"""
    env: dict[str, Any] = {}
    for node in tree.body:
        name = ""
        value_node: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            value_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            name = node.target.id
            value_node = node.value
        if not name or value_node is None:
            continue
        try:
            env[name] = _eval_node(value_node, env)
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            # 非纯字面量（re.compile(...) 之类）跳过：真正需要的常量会在 required 检查里报出来。
            continue
    return env


def _read_module_env(path: Path, *, required: tuple[str, ...] = ()) -> dict[str, Any]:
    try:
        source = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise MatrixInputError(f"找不到 {_rel(path)}：{exc.strerror or exc}") from exc
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        raise MatrixInputError(f"找不到 {_rel(path)} 的模块级常量：语法错误（第 {exc.lineno} 行）") from exc
    env = _module_environment(tree)
    missing = [name for name in required if name not in env]
    if missing:
        raise MatrixInputError(
            f"找不到 {'、'.join(missing)}（{_rel(path)} 里没有可静态求值的模块级赋值；搬走/改名请同步本工具）"
        )
    return env


def load_code_constants(plugin_dir: Path) -> dict[str, Any]:
    env = _read_module_env(plugin_dir / CONFIG_SPEECH_PATH, required=CODE_CONSTANTS)
    return {name: env[name] for name in CODE_CONSTANTS}


def load_settings(plugin_dir: Path) -> tuple[dict[str, Any], float]:
    env = _read_module_env(
        plugin_dir / SETTINGS_PATH,
        required=("DEFAULTS", "SPEECH_BURST_WINDOW_S"),
    )
    defaults = env["DEFAULTS"]
    if not isinstance(defaults, dict):
        raise MatrixInputError(f"找不到 DEFAULTS（{SETTINGS_PATH.as_posix()} 里不是字典字面量）")
    for key in DEFAULT_KEYS:
        if key not in defaults:
            raise MatrixInputError(f"找不到 DEFAULTS[{key!r}]（{SETTINGS_PATH.as_posix()}）")
    window = env["SPEECH_BURST_WINDOW_S"]
    if isinstance(window, bool) or not isinstance(window, (int, float)):
        raise MatrixInputError(f"找不到 SPEECH_BURST_WINDOW_S（{SETTINGS_PATH.as_posix()} 里不是数字）")
    return defaults, float(window)


def load_phrase_ids(plugin_dir: Path) -> frozenset[str]:
    path = plugin_dir / PHRASES_PATH
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise MatrixInputError(f"找不到 {_rel(path)}：{exc.strerror or exc}") from exc
    except json.JSONDecodeError as exc:
        raise MatrixInputError(f"找不到 events（{_rel(path)} 不是合法 JSON：第 {exc.lineno} 行 {exc.msg}）") from exc
    events = document.get("events") if isinstance(document, dict) else None
    if not isinstance(events, dict):
        raise MatrixInputError(f"找不到 events（{_rel(path)} 里没有 events 对象）")
    return frozenset(str(key) for key in events)


def load_manual(plugin_dir: Path) -> ManualDoc:
    path = plugin_dir / MANUAL_PATH
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise MatrixInputError(f"找不到 {_rel(path)}：{exc.strerror or exc}") from exc
    lines = _normalize(text).splitlines()
    header_index = None
    for index, line in enumerate(lines):
        if line.strip().startswith("|") and "事件 id" in line and "触发条件" in line and "闸门" in line:
            header_index = index
            break
    if header_index is None:
        raise MatrixInputError(
            f"找不到事件表（{_rel(path)} 里没有「档位 / 事件 id / 触发条件 / 闸门」表头）"
        )
    headers, raw_rows = _parse_table(lines, header_index, label=_rel(path))
    level_column = _column(headers, "档位", path)
    id_column = _column(headers, "事件 id", path)
    trigger_column = _column(headers, "触发条件", path)
    gate_column = _column(headers, "闸门", path)

    rows: list[ManualRow] = []
    seen: set[str] = set()
    for cells in raw_rows:
        event_id = cells[id_column].strip().strip("`").strip()
        if not event_id:
            raise MatrixInputError(f"人工列表有一行事件 id 为空（{_rel(path)}）")
        if event_id in seen:
            raise MatrixInputError(f"人工列表事件 id 重复：{event_id}（{_rel(path)}）")
        seen.add(event_id)
        rows.append(
            ManualRow(
                level=cells[level_column].strip(),
                event_id=event_id,
                trigger=cells[trigger_column].strip(),
                gate=cells[gate_column].strip(),
            )
        )
    if not rows:
        raise MatrixInputError(f"事件表是空的（{_rel(path)}）")

    baseline_match = BASELINE_RE.search(text)
    baseline = f"插件 {baseline_match.group(1)} 基线" if baseline_match else DEFAULT_BASELINE
    return ManualDoc(rows=tuple(rows), baseline=baseline)


def _parse_table(lines: list[str], header_index: int, *, label: str) -> tuple[list[str], list[list[str]]]:
    headers = _split_table_row(lines[header_index])
    if headers is None:
        raise MatrixInputError(f"表头不是 Markdown 表格（{label}）")
    rows: list[list[str]] = []
    for line in lines[header_index + 1 :]:
        if not line.strip().startswith("|"):
            break
        cells = _split_table_row(line)
        if cells is None:
            raise MatrixInputError(f"有一行不是 Markdown 表格（{label}）")
        if all(re.fullmatch(r":?-{3,}:?", cell.strip()) for cell in cells):
            continue
        if len(cells) != len(headers):
            raise MatrixInputError(f"人工列表列数不一致：{len(cells)} != {len(headers)}（{label}）")
        rows.append(cells)
    if not rows:
        raise MatrixInputError(f"表里没有数据行（{label}）")
    return headers, rows


def _split_table_row(line: str) -> list[str] | None:
    text = line.strip()
    if not (text.startswith("|") and text.endswith("|")):
        return None
    return [cell.strip() for cell in text[1:-1].split("|")]


def _column(headers: list[str], prefix: str, path: Path) -> int:
    for index, header in enumerate(headers):
        if header.startswith(prefix):
            return index
    raise MatrixInputError(f"找不到人工列表列「{prefix}」（{_rel(path)}）")


def _optional_frozenset(path: Path, name: str) -> frozenset[str]:
    """只用于展示的可选常量：读不到就当空集，不影响生成。"""
    try:
        env = _read_module_env(path)
    except MatrixInputError:
        return frozenset()
    value = env.get(name)
    if isinstance(value, (set, frozenset, tuple, list)):
        return frozenset(str(item) for item in value)
    return frozenset()


def collect(plugin_dir: Path) -> Matrix:
    code = load_code_constants(plugin_dir)
    event_levels = code["EVENT_LEVELS"]
    if not isinstance(event_levels, dict) or not event_levels:
        raise MatrixInputError("找不到 EVENT_LEVELS（config_speech.py 里不是非空字典）")
    levels = code["LEVELS"]
    if not isinstance(levels, (tuple, list)) or not levels:
        raise MatrixInputError("找不到 LEVELS（config_speech.py 里不是非空序列）")
    levels = tuple(str(level) for level in levels)
    bad_levels = sorted({str(value) for value in event_levels.values() if value not in levels})
    if bad_levels:
        raise MatrixInputError(f"EVENT_LEVELS 出现未登记档位：{bad_levels}")

    defaults, window_s = load_settings(plugin_dir)
    phrase_ids = load_phrase_ids(plugin_dir)
    manual = load_manual(plugin_dir)
    team_event_ids = _optional_frozenset(plugin_dir / CONFIG_ARENA_PATH, "TEAM_EVENT_IDS")

    code_ids = frozenset(str(event_id) for event_id in event_levels)
    manual_ids = frozenset(row.event_id for row in manual.rows)
    problems: list[str] = []
    if code_ids - phrase_ids:
        problems.append(f"phrases.json 缺：{sorted(code_ids - phrase_ids)}")
    if phrase_ids - code_ids:
        problems.append(f"phrases.json 多：{sorted(phrase_ids - code_ids)}")
    if code_ids - manual_ids:
        problems.append(f"人工列缺：{sorted(code_ids - manual_ids)}")
    if manual_ids - code_ids:
        problems.append(f"人工列多：{sorted(manual_ids - code_ids)}")
    level_mismatch = [
        f"{row.event_id}（人工 {row.level} / 代码 {event_levels[row.event_id]}）"
        for row in manual.rows
        if row.event_id in event_levels and row.level != event_levels[row.event_id]
    ]
    if level_mismatch:
        problems.append("人工列档位与代码不一致：" + "、".join(level_mismatch))
    if problems:
        raise MatrixInputError("三方不一致：" + "；".join(problems))

    return Matrix(
        code=code,
        defaults=defaults,
        speech_burst_window_s=window_s,
        phrase_ids=phrase_ids,
        manual=manual,
        team_event_ids=team_event_ids,
    )


# ------------------------------------------------------------------ 文档渲染
def _render_auto_body(matrix: Matrix) -> str:
    code = matrix.code
    levels = tuple(code["LEVELS"])
    event_levels: dict[str, str] = code["EVENT_LEVELS"]
    priority: dict[str, int] = code["PRIORITY"]
    level_priority: dict[str, int] = code["LEVEL_PRIORITY"]
    type_cooldown: dict[str, float] = code["TYPE_COOLDOWN_S"]
    derived_cooldown: dict[str, float] = code["DERIVED_COOLDOWN_S"]
    rows_by_id = matrix.manual.rows_by_id

    counts = {level: sum(1 for value in event_levels.values() if value == level) for level in levels}
    lines = [
        "## 总览",
        "",
        f"{len(event_levels)} 个事件：" + " / ".join(f"{level} {counts[level]}" for level in levels) + "。",
        "",
        "## 三档分组表",
        "",
    ]
    for level in levels:
        ids = [event_id for event_id, value in event_levels.items() if value == level]
        lines.append(f"### {level}（{len(ids)} 个）")
        lines.append("")
        lines.append("| " + " | ".join(MATRIX_COLUMNS) + " |")
        lines.append("| " + " | ".join("---" for _ in MATRIX_COLUMNS) + " |")
        for event_id in ids:
            row = rows_by_id[event_id]
            cells = [
                level,
                f"`{event_id}`",
                _priority_text(priority.get(event_id), code["DEFAULT_PRIORITY"]),
                str(level_priority[level]),
                _cooldown_text(event_id, type_cooldown, derived_cooldown, code["DEFAULT_COOLDOWN_S"]),
                row.trigger,
                row.gate,
                _special_rules(matrix, event_id),
            ]
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    lines.extend(_render_global_gates(matrix))
    return "\n".join(lines).rstrip("\n") + "\n"


def _render_global_gates(matrix: Matrix) -> list[str]:
    code = matrix.code
    defaults = matrix.defaults
    deferrable_count = len(code["DEFERRABLE"])
    return [
        "## 全局闸表",
        "",
        "| 闸 | 口径 | 取值（代码） | 真相 |",
        "| --- | --- | --- | --- |",
        "| 单帧一句 | 一帧最多说一句，三档之间是「谁能抢到这一帧」 | 1 句 / 帧 | `_pick` / `observe` |",
        "| 全局最小间隔 | `warning` / `info` / 队列补说都要过；`critical` 直发不看它 "
        f"| `min_gap_s = {_num(defaults['min_gap_s'])}`（可配） | `DEFAULTS` / `_gap_ready` |",
        f"| 排队 | 被间隔拦下时只收 `DEFERRABLE` 的 {deferrable_count} 个 id "
        f"| 上限 {code['PENDING_MAX']} 条 / 时效 {_num(code['PENDING_TTL_S'])} s "
        "| `PENDING_MAX` / `PENDING_TTL_S` |",
        "| 全局话术预算（C8） | 滑动窗内最多几句；`critical` 免窗闸、不免单局总量 "
        f"| {_num(matrix.speech_burst_window_s)} s / {defaults['speech_burst_max']} 句 "
        "| `SPEECH_BURST_WINDOW_S` / `DEFAULTS['speech_burst_max']` |",
        "| 空闲填空 | `info` 档要等上一句说出口这么久 "
        f"| `idle_fill_s = {_num(defaults['idle_fill_s'])}` | `DEFAULTS` / `_idle_ready` |",
        "| 死后静默 | 阵亡句说出口后，窗内只放行 `battle_end` "
        f"| `death_quiet_s = {_num(defaults['death_quiet_s'])}` | `DEFAULTS` / `DEATH_QUIET_BYPASS` |",
        "| 队伍事件开关 | 默认关；打开后运行时把这两个 id 降到 `info` "
        f"| `team_events_enabled = {_bool_text(defaults['team_events_enabled'])}` | `DEFAULTS` / `_level_of` |",
        "| 未登记 id | 老 mod 发来新 id 不抛异常 "
        f"| `{code['DEFAULT_LEVEL']}` / 档内 {code['DEFAULT_PRIORITY']} "
        "| `DEFAULT_LEVEL` / `DEFAULT_PRIORITY` |",
    ]


def _priority_text(value: Any, default: Any) -> str:
    return f"{default}（默认）" if value is None else str(value)


def _cooldown_text(event_id: str, type_cooldown: dict[str, float], derived_cooldown: dict[str, float], default: Any) -> str:
    if event_id in type_cooldown:
        return f"{float(type_cooldown[event_id]):.1f}"
    if event_id in derived_cooldown:
        return f"{float(derived_cooldown[event_id]):.1f}"
    return f"{float(default):.1f}（默认）"


def _special_rules(matrix: Matrix, event_id: str) -> str:
    code = matrix.code
    rules: list[str] = []
    if event_id in code["DERIVED_EVENT_IDS"]:
        rules.append("派生层合成")
    if event_id in code["GAP_BYPASS"]:
        rules.append("GAP_BYPASS（无视 min_gap）")
    if event_id in code["DEATH_QUIET_BYPASS"]:
        rules.append("死后静默放行")
    if event_id in code["DEFERRABLE"]:
        rules.append("DEFERRABLE（可排队）")
    if event_id in code["LATEST_WINS"]:
        rules.append("LATEST_WINS（只留最新）")
    if event_id in code["QUOTA_EVENT_IDS"]:
        rules.append("每局一次额度")
    if event_id in code["SEEN_LOG_IDS"]:
        rules.append("SEEN_LOG_IDS（逐条打 seen）")
    if event_id in matrix.team_event_ids:
        rules.append(f"前线冷却 {float(code['FRONTLINE_TEAM_COOLDOWN_S']):.1f} s")
    if event_id not in code["PRIORITY"]:
        rules.append(f"无档内位次（默认 {code['DEFAULT_PRIORITY']}）")
    if event_id not in code["TYPE_COOLDOWN_S"] and event_id not in code["DERIVED_COOLDOWN_S"]:
        rules.append(f"冷却取默认 {float(code['DEFAULT_COOLDOWN_S']):.1f} s")
    return "、".join(rules) if rules else "—"


def _num(value: Any) -> str:
    if isinstance(value, bool):
        return _bool_text(value)
    if isinstance(value, float):
        return f"{value:.1f}" if value.is_integer() else f"{value:g}"
    return str(value)


def _bool_text(value: Any) -> str:
    return "true" if value else "false"


def render(matrix: Matrix, *, generated_at: str, existing: str | None = None) -> str:
    """渲染整份文档；``existing`` 存在时保留 AUTO 区块之外的人工内容。"""
    header = HEADER_TEMPLATE.format(baseline=matrix.manual.baseline, generated_at=generated_at)
    body = _render_auto_body(matrix)
    if existing is None or not existing.strip():
        prefix, suffix = f"{TITLE}\n\n{header}\n\n", ""
    else:
        prefix, suffix = _split_auto(_normalize(existing))
        if HEADER_RE.search(prefix):
            prefix = HEADER_RE.sub(lambda _match: header, prefix, count=1)
        else:
            if prefix and not prefix.endswith("\n\n"):
                prefix = prefix.rstrip("\n") + "\n\n"
            prefix = prefix + header + "\n\n"
    return _normalize(prefix + AUTO_BEGIN + "\n" + body + AUTO_END + suffix)


def _split_auto(text: str) -> tuple[str, str]:
    if text.count(AUTO_BEGIN) != 1 or text.count(AUTO_END) != 1:
        raise MatrixInputError("AUTO 标记不成对（BEGIN / END 必须各出现一次），拒绝覆盖；请手工检查目标文件")
    begin = text.index(AUTO_BEGIN)
    end = text.index(AUTO_END)
    if end < begin:
        raise MatrixInputError("AUTO:END 出现在 AUTO:BEGIN 之前，拒绝覆盖")
    return text[:begin], text[end + len(AUTO_END) :]


def _normalize(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.rstrip("\n") + "\n"


# ------------------------------------------------------------------ 漂移比对
def compare_documents(expected: str, actual: str) -> list[str]:
    """逐字节（规范化换行后）比对；一致返回 ``[]``，否则返回可读的漂移摘要。"""
    expected = _normalize(expected)
    actual = _normalize(actual)
    if expected == actual:
        return []
    old_lines = actual.splitlines()
    new_lines = expected.splitlines()
    report = [f"[DRIFT] 磁盘 {len(old_lines)} 行 / 重新生成 {len(new_lines)} 行"]
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    hidden = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            paired = min(i2 - i1, j2 - j1)
            for offset in range(paired):
                hidden += _append_report(
                    report,
                    _describe_change(
                        old_lines[i1 + offset],
                        new_lines[j1 + offset],
                        i1 + offset + 1,
                        j1 + offset + 1,
                    ),
                )
            for offset in range(paired, i2 - i1):
                hidden += _append_report(report, _describe_removed(old_lines[i1 + offset], i1 + offset + 1))
            for offset in range(paired, j2 - j1):
                hidden += _append_report(report, _describe_added(new_lines[j1 + offset], j1 + offset + 1))
        elif tag == "delete":
            for offset in range(i2 - i1):
                hidden += _append_report(report, _describe_removed(old_lines[i1 + offset], i1 + offset + 1))
        elif tag == "insert":
            for offset in range(j2 - j1):
                hidden += _append_report(report, _describe_added(new_lines[j1 + offset], j1 + offset + 1))
    if hidden:
        report.append(f"…（另有 {hidden} 行差异未展开）")
    return report


def _append_report(report: list[str], line: str) -> int:
    if len(report) >= MAX_REPORT_LINES:
        return 1
    report.append(line)
    return 0


def _describe_change(old: str, new: str, old_line: int, new_line: int) -> str:
    event_id = _line_event_id(new) or _line_event_id(old) or "?"
    old_cells = _table_cells(old)
    new_cells = _table_cells(new)
    if old_cells is not None and new_cells is not None and len(old_cells) == len(new_cells):
        changes = [
            f"列{index + 1}: {_preview(before)} → {_preview(after)}"
            for index, (before, after) in enumerate(zip(old_cells, new_cells))
            if before != after
        ]
        if changes:
            return f"  L{old_line}→L{new_line} [{event_id}] " + "；".join(changes[:4])
    return f"  L{old_line}→L{new_line} [{event_id}] 旧: {_preview(old)} → 新: {_preview(new)}"


def _describe_removed(line: str, line_no: int) -> str:
    return f"  L{line_no} [{_line_event_id(line) or '?'}] 旧: {_preview(line)}（新文件里没有这一行）"


def _describe_added(line: str, line_no: int) -> str:
    return f"  L{line_no} [{_line_event_id(line) or '?'}] 新: {_preview(line)}（磁盘里没有这一行）"


def _table_cells(line: str) -> list[str] | None:
    text = line.strip()
    if not (text.startswith("|") and text.endswith("|")):
        return None
    return [cell.strip() for cell in text[1:-1].split("|")]


def _line_event_id(line: str) -> str | None:
    match = re.search(r"`([a-z][a-z0-9_]+)`", line)
    return match.group(1) if match else None


def _preview(text: str, limit: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _generated_at_of(text: str) -> str | None:
    match = GENERATED_AT_RE.search(text)
    return match.group(1) if match else None


def check_file_encoding(raw: bytes) -> list[str]:
    """磁盘文件的编码形态：UTF-8 无 BOM、LF、结尾恰好一个换行。"""
    problems: list[str] = []
    if raw.startswith(b"\xef\xbb\xbf"):
        problems.append("UTF-8 BOM（应为无 BOM）")
    if b"\r" in raw:
        problems.append("CRLF/CR 换行（应为 LF）")
    if not raw.endswith(b"\n"):
        problems.append("结尾缺换行")
    elif raw.endswith(b"\n\n"):
        problems.append("结尾多余空行")
    return problems


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(PLUGIN_DIR))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 / 校验 docs/EVENT_MATRIX.md（只读源码）")
    parser.add_argument("--check", action="store_true", help="只比对，不写文件；漂移 → 退出码 1")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出路径（默认 docs/EVENT_MATRIX.md，相对插件根）")
    args = parser.parse_args(argv)

    out = Path(args.out)
    if not out.is_absolute():
        out = PLUGIN_DIR / out

    try:
        matrix = collect(PLUGIN_DIR)
        if args.check:
            if not out.exists():
                print(f"[DRIFT] 找不到 {_display(out)}；先运行 python tools/gen_event_matrix.py", file=sys.stderr)
                return 1
            raw = out.read_bytes()
            encoding_problems = check_file_encoding(raw)
            try:
                actual = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                print(f"[DRIFT] {_display(out)} 不是合法 UTF-8（第 {exc.start} 字节）")
                return 1
            generated_at = _generated_at_of(actual) or "0000-00-00 00:00"
            expected = render(matrix, generated_at=generated_at, existing=actual)
            report = compare_documents(expected, actual)
            if encoding_problems:
                report = [f"[DRIFT] 编码不规范：{'；'.join(encoding_problems)}", *report]
            if not report:
                print(f"OK {_display(out)}（{len(matrix.code['EVENT_LEVELS'])} 个事件）")
                return 0
            print("\n".join(report))
            print(f"[FIX] 重新生成：python tools/gen_event_matrix.py（先核对 {_rel(MANUAL_PATH)}）", file=sys.stderr)
            return 1

        generated_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        existing = out.read_text(encoding="utf-8") if out.exists() else None
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(render(matrix, generated_at=generated_at, existing=existing).encode("utf-8"))
        print(f"wrote {_display(out)}（{len(matrix.code['EVENT_LEVELS'])} 个事件，生成于 {generated_at}）")
        return 0
    except (MatrixInputError, OSError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 2


def _display(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(PLUGIN_DIR))
    except ValueError:
        return str(path)


if __name__ == "__main__":
    sys.exit(main())
