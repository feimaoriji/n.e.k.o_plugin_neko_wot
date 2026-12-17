# -*- coding: utf-8 -*-
"""Hosted TSX 语法闸：禁止 `export ... from` / `export *`。

为什么要有这条：N.E.K.O 的 Hosted TSX 编译器**不支持 re-export**，
一行 `export { x } from "./y"` 会让整个面板报
``Unsupported hosted TSX export: re-export (export ... from) is not supported``，
而 ruff / pytest / check --release / build 全绿都发现不了（2026-12-06 事故）。
"""
from __future__ import annotations

import re
from pathlib import Path

UI_ROOT = Path(__file__).resolve().parents[1] / "ui"
EXPORT_FROM = re.compile(r"^\s*export\s+(?:\{[^}]*\}|\*)\s*(?:as\s+\w+\s*)?from\s*['\"]", re.M)


def _iter_sources():
    for pattern in ("*.ts", "*.tsx"):
        yield from sorted(UI_ROOT.rglob(pattern))


def test_ui_has_no_export_from():
    offenders = []
    for path in _iter_sources():
        text = path.read_text(encoding="utf-8")
        for match in EXPORT_FROM.finditer(text):
            line = text[: match.start()].count("\n") + 1
            offenders.append("%s:%d: %s" % (path.relative_to(UI_ROOT.parent), line, match.group(0).strip()))
    assert not offenders, "Hosted TSX 不支持 export ... from / export *：\n" + "\n".join(offenders)


def test_ui_entrypoints_exist():
    for name in ("overview.tsx", "mod_panel.tsx", "config_panel.tsx", "logs_panel.tsx"):
        assert (UI_ROOT / name).is_file(), "缺少面板入口 %s" % name
