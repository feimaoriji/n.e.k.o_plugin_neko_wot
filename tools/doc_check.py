# -*- coding: utf-8 -*-
"""插件侧文档锚点校验器（S4 / 2026-11-09 用户拍板：锚点一律写「符号锚」）。

**它解决什么问题**：文档里写 `arbiter.py:1234` / `__init__.py:363` 这种**行号锚**，
代码一拆、一挪行就全部失效，而且失效得悄无声息（没人会去点文档里的行号）。
本脚本把 md 里的锚点抽出来，回到源码的 **AST 符号索引**里查；查不到就判红，
退出码 1。

## 锚点格式（永久，双冒号）

    <相对路径>::<符号>            arbiter.py::ClipBurstWindow
                                 arbiter.py::Arbiter._derive
                                 arbiter.py::CLIP_BURST_MARGIN_S
                                 arbiter/render/values.py::_render_shell
                                 tests/test_doc_check.py::test_symbol_anchor_passes

* **文件键的三种写法都认**（S1 之后 `arbiter` 是包，老文档仍写 `arbiter.py`）：
  1. `arbiter/__init__.py` —— 精确相对路径；
  2. `arbiter.py` —— 去掉 `.py` 后若是个**目录**（包），按「包内顶层模块」解析：
     `arbiter/__init__.py` + `arbiter/*.py`（与规格一致，**不**递归到
     `arbiter/render/*.py`；引用子模块请显式写 `arbiter/render/values.py`）；
  3. 裸文件名（`settings.py` / `test_companion_v223.py` / `values.py`）—— 在扫描根下
     按 basename 找；**同名多处时取并集**（"能找到就算过"，宁可放过不误杀）。
* 符号 = 模块级 `def` / `async def` / `class` / 赋值常量 / `import` 绑定的名字，
  以及类体内的方法与类属性（写成 `类名.成员名`，如 `Arbiter._derive`）。
  允许带调用签名（`fire_margin_for(short_reload_s)` 会先剥掉 `(...)` 再查）。

## 判红三类（退出码 1）

1. **`path::Symbol` 符号不存在** —— 文件认得出、符号在索引里没有（含改名、拼错）。
2. **老式 `path:123` 行号锚** —— 只要这个路径能落到插件源码上就判红（见下「外部引用」），
   连正确行号也判红：行号锚本身就是要淘汰的写法。
3. **路径本身不存在** —— `path::Symbol` 的路径解析不到任何插件模块，且形态是插件内路径
   （裸文件名，或首段是扫描根的顶层条目，如 `arbiter/`、`tests/`）。

## 外部引用（不判红，只计数）

文档会引用**插件之外**的代码：宿主仓（`plugin/server/...`、`app/...`、`main_logic/...`）
与游戏客户端（`AvatarInputHandler/...`、`OwnVehicleBase.py`）。这些不是本仓能保证的符号，
强行判红只能逼出一堆 `doc_check:ignore`。口径：

* `path::Symbol`：路径解析不到、且**不是**插件内形态（有目录但首段不在扫描根顶层）→ 记
  `extern`，不判红；
* `path:123`：路径解析不到（裸客户端文件名、宿主路径）→ 同样记 `extern`，不判红 ——
  只有"能落到插件源码上的行号锚"才是要改的那一类。

## 豁免

* 围栏代码块（``` / ~~~）里的内容**不看**：那是示例代码，不是锚点。
* 锚点必须写在 Markdown **行内代码**（反引号）里；散文里的 `foo.py` 不算锚点。
* 整行带 `<!-- doc_check:ignore -->` → 整行跳过（历史记录确实要提行号时用；
  **同行写明为什么**，尽量少用）。

## 用法

    python tools\\doc_check.py                 # 默认扫插件根：根 *.md + docs/**/*.md
    python tools\\doc_check.py --root <dir>    # 换扫描根（测试/复盘用）
    python tools\\doc_check.py --files a.md b.md
    python tools\\doc_check.py --json          # 机器可读

退出码：0 = 全过；1 = 有红项；2 = 扫描根不可用。
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

# 扫描根默认就是插件目录（tools/ 的上一级）。
DEFAULT_ROOT = Path(__file__).resolve().parents[1]

IGNORE_MARKER = "<!-- doc_check:ignore -->"

#: 这些目录不扫（缓存 / 依赖 / 版本库），既不看文档也不建索引。
SKIP_DIRS = frozenset(
    {
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".git",
        ".idea",
        ".vscode",
        "node_modules",
        "vendor",
    }
)

#: Markdown 行内代码：`x` 或 ``x``（内容里可以再出现单个反引号）。
INLINE_CODE = re.compile(r"(?<!`)(`{1,2})(?!`)(.+?)(?<!`)\1(?!`)")

#: `path.py::Symbol`（符号允许 `类.成员` 与 `调用签名(…)`）。
SYMBOL_ANCHOR = re.compile(
    r"(?<![\w./\\-])([A-Za-z0-9_][A-Za-z0-9_./\\-]*\.py)::([A-Za-z_][A-Za-z0-9_.]*(?:\([^()]*\))?)"
)

#: 老式行号锚：`path.py:123` / `path.py:123-456`。
OLD_ANCHOR = re.compile(r"(?<![\w./\\-])([A-Za-z0-9_][A-Za-z0-9_./\\-]*\.py):(\d+(?:-\d+)?)")

#: 符号锚里允许的尾巴（句读不算符号的一部分）。
_SYMBOL_TAIL = ".,;:，。；：)）"


@dataclass
class Issue:
    """一条红项。"""

    file: str
    line: int
    anchor: str
    kind: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "anchor": self.anchor,
            "kind": self.kind,
            "reason": self.reason,
        }


@dataclass
class Extern:
    """一条外部引用（不判红，只统计/展示）。"""

    file: str
    line: int
    anchor: str
    path: str
    kind: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "anchor": self.anchor,
            "path": self.path,
            "kind": self.kind,
        }


@dataclass
class Report:
    root: str
    docs: list[str] = field(default_factory=list)
    checked: int = 0
    ok: int = 0
    issues: list[Issue] = field(default_factory=list)
    extern: list[Extern] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.issues

    def counts_by_kind(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for issue in self.issues:
            out[issue.kind] = out.get(issue.kind, 0) + 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "docs": self.docs,
            "docs_scanned": len(self.docs),
            "checked": self.checked,
            "ok": self.ok,
            "issues": len(self.issues),
            "counts_by_kind": self.counts_by_kind(),
            "issue_items": [issue.to_dict() for issue in self.issues],
            "extern": len(self.extern),
            "extern_items": [item.to_dict() for item in self.extern],
            "passed": self.passed,
        }


# ------------------------------------------------------------------ 源码符号索引
def _iter_source_files(root: Path) -> Iterator[Path]:
    """扫描根下所有 .py（剪掉缓存/依赖目录）。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        for name in sorted(filenames):
            if name.endswith(".py"):
                yield Path(dirpath) / name


def _target_names(node: ast.Assign | ast.AnnAssign) -> list[str]:
    """赋值语句左侧的简单名字（`NAME = ...` / `NAME: int = ...` / 解包里的名字）。"""
    targets: Iterable[ast.expr] = node.targets if isinstance(node, ast.Assign) else [node.target]
    names: list[str] = []

    def walk(expr: ast.expr) -> None:
        if isinstance(expr, ast.Name):
            names.append(expr.id)
        elif isinstance(expr, ast.Tuple | ast.List):
            for item in expr.elts:
                walk(item)
        # 其它形态（属性 / 下标 / 星号）不是模块级常量名，跳过。

    for target in targets:
        walk(target)
    return names


def module_symbols(tree: ast.Module) -> set[str]:
    """一个模块里"能写成 `模块::名字`"的全部符号（含类成员）。"""
    out: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            out.add(node.name)
        elif isinstance(node, ast.ClassDef):
            out.add(node.name)
            for member in node.body:
                if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef):
                    out.add(f"{node.name}.{member.name}")
                elif isinstance(member, ast.Assign | ast.AnnAssign):
                    out.update(f"{node.name}.{name}" for name in _target_names(member))
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            out.update(_target_names(node))
        elif isinstance(node, ast.Import | ast.ImportFrom):
            # 模块级 import 也会在模块命名空间里留下名字（`module.NAME` 可访问）。
            for alias in node.names:
                if alias.name == "*":
                    continue
                out.add(alias.asname or alias.name.split(".")[0])
    return out


class SymbolIndex:
    """`相对路径 → 符号集合` 的只读索引，外加三种文件键的解析。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.by_path: dict[str, set[str]] = {}
        self.by_name: dict[str, list[str]] = {}
        self.root_entries: set[str] = {entry.name for entry in root.iterdir()} if root.is_dir() else set()
        for path in _iter_source_files(root):
            rel = path.relative_to(root).as_posix()
            try:
                source = path.read_text(encoding="utf-8", errors="replace")
                tree = ast.parse(source, filename=str(path))
            except (OSError, SyntaxError, ValueError):
                # 语法坏的模块不进索引：它本来也不该被文档引用。
                continue
            self.by_path[rel] = module_symbols(tree)
            self.by_name.setdefault(path.name, []).append(rel)

    @staticmethod
    def _clean(path_key: str) -> str:
        key = path_key.strip().replace("\\", "/")
        while key.startswith("./"):
            key = key[2:]
        return key

    def resolve(self, path_key: str) -> list[str] | None:
        """路径键 → 候选模块（相对路径列表）；解析不到返回 ``None``。

        顺序：精确路径 → `xxx.py` 且 `xxx/` 是包 → 裸文件名按 basename。
        """
        key = self._clean(path_key)
        if not key.lower().endswith(".py"):
            return None
        if key in self.by_path:
            return [key]
        stem = key[:-3]
        if stem and (self.root / stem).is_dir():
            # `arbiter.py` → `arbiter/__init__.py` + `arbiter/*.py`（只取顶层）。
            depth = stem.count("/") + 1
            files = [rel for rel in self.by_path if rel.startswith(stem + "/") and rel.count("/") == depth]
            if files:
                return sorted(files)
        if "/" not in key:
            found = self.by_name.get(key)
            if found:
                return sorted(set(found))
        return None

    def is_plugin_shaped(self, path_key: str) -> bool:
        """解析不到时，判断这个路径键是不是"插件内"形态（否则算外部引用）。

        插件内 = 裸文件名（`settings.py` / `values.py`，一定是本仓模块）；
        或有目录但首段落在扫描根顶层（`arbiter/...`、`tests/...`、`tools/...`）。
        宿主仓（`app/...`、`plugin/server/...`）与客户端（`AvatarInputHandler/...`）都不满足。
        """
        key = self._clean(path_key)
        if "/" not in key:
            return True
        first = key.split("/", 1)[0]
        stem = first[:-3] if first.endswith(".py") else first
        return first in self.root_entries or stem in self.root_entries

    def has_symbol(self, path_key: str, symbol: str) -> tuple[bool, str | None]:
        """→ (是否存在, 解析到的候选路径或 ``None``)。"""
        files = self.resolve(path_key)
        if files is None:
            return False, None
        # 先剥调用签名（`fire_margin_for(short_reload_s)`），再剥句读 —— 顺序反了会把
        # 右括号当标点吃掉，`...(...)` 就再也匹配不上。
        name = re.sub(r"\(.*\)$", "", symbol.strip()).strip().rstrip(_SYMBOL_TAIL)
        for rel in files:
            if name in self.by_path.get(rel, set()):
                return True, rel
        return False, ",".join(files)


# ------------------------------------------------------------------ 文档扫描
def iter_docs(root: Path) -> list[Path]:
    """默认文档集合：根 `*.md` + `docs/**/*.md`（跳过缓存目录）。"""
    docs: list[Path] = []
    for entry in sorted(root.glob("*.md")):
        if entry.is_file():
            docs.append(entry)
    docs_dir = root / "docs"
    if docs_dir.is_dir():
        for path in sorted(docs_dir.rglob("*.md")):
            if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
                continue
            if path.is_file():
                docs.append(path)
    return docs


def iter_lines(text: str) -> Iterator[tuple[int, str]]:
    """逐行产出，跳过围栏代码块与带 ``doc_check:ignore`` 的整行。"""
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if IGNORE_MARKER in line:
            continue
        yield lineno, line


def extract_anchors(text: str) -> Iterator[tuple[int, str, str]]:
    """→ (行号, 锚点原文, 种类)；种类 = ``symbol`` / ``old``。只认行内代码里的锚点。"""
    for lineno, line in iter_lines(text):
        for match in INLINE_CODE.finditer(line):
            span = match.group(2)
            for anchor in SYMBOL_ANCHOR.finditer(span):
                yield lineno, anchor.group(0), "symbol"
            for anchor in OLD_ANCHOR.finditer(span):
                yield lineno, anchor.group(0), "old"


def check_docs(root: Path, files: list[Path] | None = None, report: Report | None = None) -> Report:
    """校验一批 md；返回汇总（红项在 ``report.issues``）。"""
    root = root.resolve()
    report = Report(root=str(root)) if report is None else report
    docs = iter_docs(root) if files is None else list(files)
    report.docs = [_display(root, path) for path in docs]
    index = SymbolIndex(root)

    for path in docs:
        display = _display(root, path)
        if not path.is_file():
            report.issues.append(Issue(display, 0, "<文件不存在>", "missing_doc", "文档文件不存在"))
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, anchor, kind in extract_anchors(text):
            if kind == "symbol":
                _check_symbol(index, report, display, lineno, anchor)
            else:
                _check_old(index, report, display, lineno, anchor)
    return report


def _check_symbol(index: SymbolIndex, report: Report, display: str, lineno: int, anchor: str) -> None:
    match = SYMBOL_ANCHOR.search(anchor)
    if match is None:  # pragma: no cover - 正则抽出来的必然能再匹配
        return
    path_key, symbol = match.group(1), match.group(2)
    report.checked += 1
    exists, resolved = index.has_symbol(path_key, symbol)
    if exists:
        report.ok += 1
        return
    if resolved is None:
        if index.is_plugin_shaped(path_key):
            report.issues.append(
                Issue(display, lineno, anchor, "missing_path", f"路径不存在：{path_key} 解析不到任何插件模块")
            )
        else:
            report.extern.append(Extern(display, lineno, anchor, path_key, "symbol"))
        return
    report.issues.append(
        Issue(display, lineno, anchor, "missing_symbol", f"符号不存在：{path_key} 里没有 {symbol}（候选：{resolved}）")
    )


def _check_old(index: SymbolIndex, report: Report, display: str, lineno: int, anchor: str) -> None:
    match = OLD_ANCHOR.search(anchor)
    if match is None:  # pragma: no cover
        return
    path_key, line_no = match.group(1), match.group(2)
    report.checked += 1
    if index.resolve(path_key) is not None:
        report.issues.append(
            Issue(
                display,
                lineno,
                anchor,
                "old_anchor",
                f"老式行号锚（:{line_no}）→ 改成 {path_key}::<符号>",
            )
        )
    else:
        # 落到插件源码之外（宿主仓 / 客户端）→ 不是本仓能改的行号锚，只记 extern。
        report.extern.append(Extern(display, lineno, anchor, path_key, "old"))


def _display(root: Path, path: Path) -> str:
    """尽量打印相对扫描根的路径；根外的文件原样打印。"""
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(path)


# ------------------------------------------------------------------ CLI
def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="插件侧文档锚点校验器（只读）")
    parser.add_argument("--root", default=None, help=f"扫描根（默认：{DEFAULT_ROOT}）")
    parser.add_argument("--files", nargs="+", default=None, help="只校验这些 md（默认：根 *.md + docs/**/*.md）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    root = Path(args.root).resolve() if args.root else DEFAULT_ROOT
    if not root.is_dir():
        print(f"[FAIL] 扫描根不存在：{root}", file=sys.stderr)
        return 2

    files = None
    if args.files:
        files = [Path(item) if Path(item).is_absolute() else (root / item) for item in args.files]

    report = check_docs(root, files)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0 if report.passed else 1

    counts = report.counts_by_kind()
    print(
        "checked=%d ok=%d issues=%d (missing_symbol=%d / old_anchor=%d / missing_path=%d) extern=%d docs=%d"
        % (
            report.checked,
            report.ok,
            len(report.issues),
            counts.get("missing_symbol", 0),
            counts.get("old_anchor", 0),
            counts.get("missing_path", 0),
            len(report.extern),
            len(report.docs),
        )
    )
    for issue in report.issues:
        print(f"{issue.file}:{issue.line}  `{issue.anchor}`  →  {issue.reason}")
    if report.extern:
        # 外部引用只列路径（不逐条刷屏），方便确认"没有把插件内的锚点漏进 extern"。
        paths = sorted({item.path for item in report.extern})
        print("extern（插件外引用，不判红）：" + ", ".join(paths))
    print("[%s] 文档锚点" % ("PASS" if report.passed else "FAIL"))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
