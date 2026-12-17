# -*- coding: utf-8 -*-
"""S4：`tools/doc_check.py` 的自测（符号锚规则 + 三类红 + 豁免 + CLI）。

规则口径见工具本身的 docstring。这里每条用例都在 **tmp_path 造的合成树**上跑，
不依赖真仓当前内容；最后一条 `test_shipped_docs_pass_the_checker` 才是真仓闸
（`python tools/doc_check.py` 必须 exit 0）。

| 闸 | 用例 |
|---|---|
| a) 符号存在 → 过 | ``test_symbol_anchor_passes`` |
| b) 符号不存在 → 红（missing_symbol） | ``test_missing_symbol_is_red`` |
| c) 类成员方法 / 类属性 | ``test_class_member_anchors`` |
| d) 包内多文件：`arbiter.py::X` 认 `pkg/__init__.py` + `pkg/*.py` | ``test_package_alias_accepts_init_and_sibling_modules`` |
| e) `doc_check:ignore` 只豁免**本行** | ``test_ignore_marker_exempts_only_its_own_line`` |
| f) 老式 `path:123` → 红（old_anchor） | ``test_old_line_anchor_is_red`` |
| g) 路径本身不存在 → 红（missing_path） | ``test_missing_path_is_red`` |
| h) 插件外引用（宿主仓 / 客户端）不判红，只记 extern | ``test_extern_paths_are_not_red`` |
| i) `--json` 机器可读 + 退出码 | ``test_json_output_is_machine_readable`` |
| j) 常量 / 调用签名 / 围栏代码块 / 非反引号不算锚点 | ``test_constant_call_signature_and_fences`` |
| k) 真仓文档 → exit 0 | ``test_shipped_docs_pass_the_checker`` |
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import sdk_stub

TOOL_PATH = sdk_stub.PLUGIN_DIR / "tools" / "doc_check.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("doc_check_under_test", TOOL_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


DOC = _load_tool()


# ------------------------------------------------------------------ 合成树工具
def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        _write(tmp_path, rel, text)
    return tmp_path


def _run(root: Path, *args: str) -> int:
    return DOC.main(["--root", str(root), *args])


def _issues(root: Path) -> list:
    return DOC.check_docs(root.resolve()).issues


# ============================================================ a) 符号存在 → 过
def test_symbol_anchor_passes(tmp_path):
    root = _tree(
        tmp_path,
        {
            "settings.py": "DEFAULT_MODE = 'verbatim'\n\n\ndef resolve(value):\n    return DEFAULT_MODE\n",
            "README.md": "锚点：`settings.py::DEFAULT_MODE`、`settings.py::resolve`。\n",
        },
    )
    report = DOC.check_docs(root)
    assert report.issues == []
    assert report.checked == 2 and report.ok == 2, report.to_dict()
    assert _run(root) == 0


# ============================================================ b) 符号不存在 → 红
def test_missing_symbol_is_red(tmp_path):
    root = _tree(
        tmp_path,
        {
            "settings.py": "DEFAULT_MODE = 'verbatim'\n",
            "README.md": "改名前：`settings.py::DEFAULT_OUTPUT_MODE`。\n",
        },
    )
    report = DOC.check_docs(root)
    assert [issue.kind for issue in report.issues] == ["missing_symbol"], report.to_dict()
    issue = report.issues[0]
    assert issue.file == "README.md" and issue.line == 1 and issue.anchor == "settings.py::DEFAULT_OUTPUT_MODE"
    assert "没有" in issue.reason
    assert _run(root) == 1


# ============================================================ c) 类成员方法 / 类属性
def test_class_member_anchors(tmp_path):
    root = _tree(
        tmp_path,
        {
            "arbiter/__init__.py": (
                "class Arbiter:\n"
                "    LIMIT = 3\n"
                "\n"
                "    def _derive(self):\n"
                "        return self.LIMIT\n"
            ),
            "docs/a.md": (
                "成员：`arbiter/__init__.py::Arbiter._derive`、`arbiter/__init__.py::Arbiter.LIMIT`。\n"
                "类：`arbiter/__init__.py::Arbiter`。\n"
            ),
            "docs/b.md": "写错：`arbiter/__init__.py::Arbiter.nope`。\n",
        },
    )
    report = DOC.check_docs(root)
    assert [issue.anchor for issue in report.issues] == ["arbiter/__init__.py::Arbiter.nope"], report.to_dict()
    assert report.issues[0].kind == "missing_symbol"


# ============================================================ d) 包内多文件
def test_package_alias_accepts_init_and_sibling_modules(tmp_path):
    """`arbiter.py::X` 要在 `arbiter/__init__.py` 或 `arbiter/*.py` 里找到 X 都算过。"""
    root = _tree(
        tmp_path,
        {
            "arbiter/__init__.py": "class Arbiter:\n    def observe(self):\n        return None\n",
            "arbiter/config_speech.py": "def fire_margin_for(short_reload_s):\n    return short_reload_s\n",
            "arbiter/render/values.py": "def _render_shell(value):\n    return value\n",
            "docs/pkg.md": (
                "包别名：`arbiter.py::Arbiter.observe`、`arbiter.py::fire_margin_for`（同包兄弟模块）。\n"
                "显式路径：`arbiter/render/values.py::_render_shell`。\n"
                "包内嵌套模块：`arbiter.py::_render_shell` 不在 `arbiter/*.py` 顶层 → 应红。\n"
            ),
        },
    )
    report = DOC.check_docs(root)
    kinds = [(issue.anchor, issue.kind) for issue in report.issues]
    assert kinds == [("arbiter.py::_render_shell", "missing_symbol")], report.to_dict()
    # 三个过的：包别名 ×2（__init__ 里的类 / 兄弟模块里的函数）+ 显式子模块路径 ×1
    assert report.ok == 3


def test_explicit_submodule_path_is_checked(tmp_path):
    root = _tree(
        tmp_path,
        {
            "arbiter/render/values.py": "def _render_shell(value):\n    return value\n",
            "docs/a.md": "`arbiter/render/values.py::_render_shell`\n",
        },
    )
    assert DOC.check_docs(root).issues == []


# ============================================================ e) ignore 只豁免本行
def test_ignore_marker_exempts_only_its_own_line(tmp_path):
    anchor = "settings.py:31"
    root = _tree(
        tmp_path,
        {
            "settings.py": "DEFAULT_OUTPUT_MODE = 'verbatim'\n",
            "docs/notes.md": (
                f"- 历史记录（保留行号）：`{anchor}` <!-- doc_check:ignore -->\n"
                f"- 下一行没豁免：`{anchor}`\n"
            ),
        },
    )
    issues = _issues(root)
    assert len(issues) == 1, [issue.to_dict() for issue in issues]
    assert issues[0].line == 2 and issues[0].kind == "old_anchor"


# ============================================================ f) 老行号锚 → 红
def test_old_line_anchor_is_red(tmp_path):
    root = _tree(
        tmp_path,
        {
            "phrases.py": "class PhraseBook:\n    def lines(self):\n        return ()\n",
            "docs/a.md": "`phrases.py:123` 的 `lines()`\n",
        },
    )
    issues = _issues(root)
    assert [issue.kind for issue in issues] == ["old_anchor"], [issue.to_dict() for issue in issues]
    assert "::<符号>" in issues[0].reason


# ============================================================ g) 路径不存在 → 红
def test_missing_path_is_red(tmp_path):
    root = _tree(
        tmp_path,
        {
            "settings.py": "X = 1\n",
            # `arbiter/` 必须真实存在，才会被判定成"插件内路径"（否则算外部引用）
            "arbiter/other.py": "Y = 1\n",
            "docs/a.md": "`settings_gone.py::X`、`arbiter/nope.py::X`\n",
        },
    )
    issues = _issues(root)
    assert [issue.kind for issue in issues] == ["missing_path", "missing_path"], [i.to_dict() for i in issues]
    assert {issue.anchor for issue in issues} == {"settings_gone.py::X", "arbiter/nope.py::X"}


# ============================================================ h) 外部引用不判红
def test_extern_paths_are_not_red(tmp_path):
    """宿主仓 / 客户端的 `path::sym` 与 `path:123` 只记 extern（不是本仓能保证的符号）。"""
    root = _tree(
        tmp_path,
        {
            "settings.py": "X = 1\n",
            "docs/host.md": (
                "宿主：`plugin/server/messaging/proactive_bridge.py:37-54`、"
                "`app/main_server/character_runtime.py::send_lanlan_response`\n"
                "客户端：`AvatarInputHandler/cameras.py:535-542`、`OwnVehicleBase.py:411-419`\n"
            ),
        },
    )
    report = DOC.check_docs(root)
    assert report.issues == [], report.to_dict()
    assert len(report.extern) == 4, [item.to_dict() for item in report.extern]
    assert _run(root) == 0


# ============================================================ i) --json + 退出码
def test_json_output_is_machine_readable(tmp_path, capsys):
    root = _tree(
        tmp_path,
        {
            "settings.py": "X = 1\n",
            "docs/a.md": "`settings.py::Y`\n",
        },
    )
    code = _run(root, "--json")
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["passed"] is False
    assert payload["checked"] == 1 and payload["issues"] == 1
    assert payload["counts_by_kind"] == {"missing_symbol": 1}
    assert payload["issue_items"][0]["anchor"] == "settings.py::Y"
    assert payload["issue_items"][0]["kind"] == "missing_symbol"


# ============================================================ j) 常量 / 调用签名 / 围栏
def test_constant_call_signature_and_fences(tmp_path):
    root = _tree(
        tmp_path,
        {
            "arbiter/config_speech.py": (
                "CLIP_CAP_K = 1.15\n"
                "\n"
                "def fire_margin_for(short_reload_s, *, base=0.6):\n"
                "    return base\n"
            ),
            "docs/a.md": (
                "常量：`arbiter/config_speech.py::CLIP_CAP_K`；\n"
                "带签名：`arbiter/config_speech.py::fire_margin_for(short_reload_s)`\n"
                "\n"
                "```text\n"
                "围栏里的不算锚点：`arbiter/config_speech.py::NO_SUCH_SYMBOL`\n"
                "```\n"
                "\n"
                "非反引号散文里的 settings.py::NOPE 也不算锚点。\n"
            ),
        },
    )
    report = DOC.check_docs(root)
    assert report.issues == [], report.to_dict()
    assert report.checked == 2


# ============================================================ k) 真仓闸
def test_shipped_docs_pass_the_checker(capsys):
    """真仓当前文档必须 exit 0（与验收命令等价；不传 --root 走默认扫描根）。"""
    assert DOC.main([]) == 0
    out = capsys.readouterr().out
    assert "[PASS] 文档锚点" in out
    assert "issues=0" in out
