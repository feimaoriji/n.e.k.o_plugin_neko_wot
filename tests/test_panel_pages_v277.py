"""v2.77：面板拆成四页（``main`` / ``mod`` / ``config`` / ``logs``）—— 清单与接线的不变量。

面板拆页规格钉死的四件事，这里逐条对账：

1. ``plugin.toml`` 里**四个** ``[[plugin.ui.panel]]``，id 唯一、顺序就是宿主渲染顺序
   （第一项是默认页）；
2. 每个 ``entry`` 文件真实存在、是 ``.tsx``、且 ``export default`` 一个组件
   （宿主只认默认导出的函数组件）；
3. 每个 ``context`` 在 Python 侧都有一个 ``@ui.context(id=...)``（对不上时宿主只会在该页
   记一条 ``ui_context_failed`` 告警、给空 state —— 这种漂移必须在 CI 就红）；
4. action id **一个都不许改名**：``probe_mod`` / ``set_game_dir`` / ``get_config`` /
   ``update_config`` / ``pause_speech`` / ``resume_speech`` / ``test_say`` /
   ``check_mod_update`` / ``install_mod`` / ``uninstall_mod``（后三个是 0.1.1 阶段 2 新增）。

额外两条：四个 context 必须是**纯读**（不写配置、不在面板打开时去做读盘体检），
并且返回的 payload 必须能过 ``json.dumps(..., allow_nan=False)``（宿主会序列化它）。

旧单页（``ui/panel.tsx`` / ``ui/panel.en.tsx`` / ``ui/panelCore.tsx``）必须已经删掉：
拆页是"搬家"，不是"加一层壳"。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
panel_mod = _pkg.panel

PLUGIN_DIR = Path(_pkg.__file__).resolve().parent

#: 面板清单：``(panel id, 标题, entry, context)``，顺序 = ``plugin.toml`` 声明顺序。
EXPECTED_PANELS: tuple[tuple[str, str, str, str], ...] = (
    ("main", "总览", "ui/overview.tsx", "dashboard"),
    ("mod", "mod 安装", "ui/mod_panel.tsx", "mod_install"),
    ("config", "配置", "ui/config_panel.tsx", "config_form"),
    ("logs", "日志", "ui/logs_panel.tsx", "decision_log"),
)

#: v2.58 起面板就声明这一份权限（面板权限沿用，不新增也不删减）。
EXPECTED_PERMISSIONS = ("state:read", "config:read", "config:write", "action:call")

#: 宿主认识的 surface 权限全集（``plugin/core/ui_manifest.py::PERMISSIONS``）。
ALLOWED_PERMISSIONS = frozenset(
    {"state:read", "config:read", "config:write", "action:call", "document:parse", "logs:read", "runs:read"}
)

#: 面板规格：十个 action id，一个都不许改名（后三个 = 0.1.1 阶段 2 的一键安装/更新/卸载）。
EXPECTED_ACTION_IDS = frozenset(
    {
        "probe_mod",
        "set_game_dir",
        "get_config",
        "update_config",
        "pause_speech",
        "resume_speech",
        "test_say",
        "check_mod_update",
        "install_mod",
        "uninstall_mod",
    }
)

#: 拆页后不该再留下的旧入口（它们的功能全部搬进四个新页）。
REMOVED_UI_ENTRIES = ("ui/panel.tsx", "ui/panel.en.tsx", "ui/panelCore.tsx")


# --------------------------------------------------------------------- 工具
def _manifest() -> dict:
    return tomllib.loads((PLUGIN_DIR / "plugin.toml").read_text(encoding="utf-8"))


def _panels() -> list[dict]:
    return list(_manifest()["plugin"]["ui"]["panel"])


def _started(section: dict | None = None):
    """起一个插件实例（走真 ``startup()``；context 里读的是它的生效配置）。"""
    host = sdk_stub.FakeHostCtx(section)
    plugin = _pkg.NekoWotPlugin(host)
    result = asyncio.run(plugin.startup())
    assert result.is_ok()
    return plugin


def _context_providers() -> dict[str, str]:
    """``@ui.context`` 的 ``id`` → 方法名（宿主的 ``ui_context_map`` 就是这张表）。"""
    found: dict[str, str] = {}
    for name, member in inspect.getmembers(_pkg.NekoWotPlugin):
        meta = getattr(member, sdk_stub.UI_CONTEXT_META_ATTR, None)
        if isinstance(meta, dict):
            found[str(meta.get("id") or "main")] = name
    return found


def _call_context(plugin, method_name: str) -> dict:
    return asyncio.run(getattr(plugin, method_name)())


# ------------------------------------------------------------ ① 四页清单
def test_plugin_toml_declares_the_four_panels_in_order():
    panels = _panels()
    ids = [panel["id"] for panel in panels]
    assert ids == [expected[0] for expected in EXPECTED_PANELS], "四页的顺序就是宿主标签页的顺序（main 在最前）"
    assert len(ids) == len(set(ids)), f"panel id 必须唯一：{ids}"

    for panel, (panel_id, title, entry, context) in zip(panels, EXPECTED_PANELS):
        assert panel["title"] == title, panel_id
        assert panel["entry"] == entry, panel_id
        assert panel["context"] == context, panel_id

    # [plugin.ui] 仍然是开着的（关掉的话宿主一个 panel 都不认）
    assert _manifest()["plugin"]["ui"]["enabled"] is True


def test_panel_permissions_are_known_to_the_host_and_unchanged():
    for panel in _panels():
        permissions = panel["permissions"]
        assert tuple(permissions) == EXPECTED_PERMISSIONS, f"panel {panel['id']} 的权限必须沿用 v2.58 那一份"
        assert set(permissions) <= ALLOWED_PERMISSIONS, f"panel {panel['id']} 有宿主不认识的权限：{permissions}"
        # 每页都要读 state、都能调动作：这两条不给就没法渲染/没法点按钮。
        assert {"state:read", "action:call"} <= set(permissions), panel["id"]


def test_panel_entries_exist_and_default_export_a_component():
    for panel in _panels():
        entry = PLUGIN_DIR / panel["entry"]
        assert entry.is_file(), f"{panel['entry']} 不存在（宿主会判 available=false）"
        assert entry.suffix == ".tsx", f"{panel['entry']} 必须走 hosted-tsx 模式"
        source = entry.read_text(encoding="utf-8")
        assert "export default function" in source, f"{panel['entry']} 必须默认导出一个函数组件（宿主只认这个）"
        assert "from \"@neko/plugin-ui\"" in source, f"{panel['entry']} 只许从 @neko/plugin-ui 拿组件"


def test_old_single_page_entries_are_gone():
    for legacy in REMOVED_UI_ENTRIES:
        assert not (PLUGIN_DIR / legacy).exists(), f"{legacy} 应该已经并进四页（拆页不是加壳）"


def test_shared_ui_components_live_under_ui_shared():
    """公共组件在 ``ui/shared/``：拆页后不允许某一页把共享件再复制一份。"""
    shared_dir = PLUGIN_DIR / "ui" / "shared"
    assert shared_dir.is_dir()
    names = {path.name for path in shared_dir.glob("*.ts*")}
    for expected in {
        "types.ts",
        "copy.ts",
        "locale.ts",
        "format.ts",
        "action_result.ts",
        "mod_card.tsx",
        "config_form.tsx",
    }:
        assert expected in names, f"ui/shared/{expected} 不见了：{sorted(names)}"


# ------------------------------------------------ ①' 宿主 action 信封的拆包（v2.78）
NODE = shutil.which("node")

#: 在 Node 里直接跑 ``ui/shared/action_result.ts``（纯 JS 语法，可以当 ESM 导入）。
_UNWRAP_HARNESS = """
import assert from "node:assert/strict"
import { unwrapActionResult, unwrapProbe } from "./action_result.mjs"

const ok = { status: "ok", game_root: "D:/Games/World_of_Tanks_CN", files: { expected_n: 9, present_n: 9, missing: [] } }

// ① 裸对象（老形状 / 手搓数据）
assert.equal(unwrapProbe(ok).status, "ok")
// ② { value }（早期中间层）
assert.equal(unwrapProbe({ value: ok }).status, "ok")
// ③ 宿主现在的形状：{ plugin_id, action_id, result }（真机缺陷就是漏了这个）
const envelope = { plugin_id: "neko_wot", action_id: "probe_mod", result: ok }
assert.equal(unwrapProbe(envelope).status, "ok")
assert.equal(unwrapProbe(envelope).game_root, ok.game_root)
// ④ 双层包装也认（{ result: { value } }）
assert.equal(unwrapProbe({ result: { value: ok } }).status, "ok")
// ⑤ 认不出的形状 → null（不猜、不造状态）
assert.equal(unwrapProbe({ result: { nope: true } }), null)
assert.equal(unwrapProbe(null), null)
assert.equal(unwrapProbe("nope"), null)
assert.equal(unwrapProbe({ result: null }), null)
// ⑥ test_say 走同一个信封：dry_run 判据必须能从 result 里取到
const skipped = unwrapActionResult({ plugin_id: "neko_wot", action_id: "test_say", result: { skipped: "dry_run" } })
assert.equal(skipped.skipped, "dry_run")
console.log("unwrap ok")
"""


@pytest.mark.skipif(NODE is None, reason="需要 Node：ui/shared/action_result.ts 用 Node 直接跑（纯 JS 语法）")
def test_probe_result_unwrap_accepts_all_host_shapes(tmp_path):
    """真机缺陷（2026-12-06）：面板只认 raw.status / raw.value，宿主的 {result} 解不出来。

    这条测试把 ``ui/shared/action_result.ts`` 原样当 ESM 模块跑，钉住三种形状都能取到。
    """
    source = (PLUGIN_DIR / "ui" / "shared" / "action_result.ts").read_text(encoding="utf-8")
    assert "export function unwrapProbe" in source, "拆包函数改名了？测试要跟着改"
    (tmp_path / "action_result.mjs").write_text(source, encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(_UNWRAP_HARNESS, encoding="utf-8")

    completed = subprocess.run(
        [NODE, str(tmp_path / "harness.mjs")],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert completed.returncode == 0, completed.stderr
    assert "unwrap ok" in completed.stdout


def test_panels_unwrap_the_host_action_envelope():
    """接线守卫：体检卡必须走 shared 拆包，⛔ 不许再写回只认 raw.status 的老实现。"""
    mod_card = (PLUGIN_DIR / "ui" / "shared" / "mod_card.tsx").read_text(encoding="utf-8")
    assert 'from "./action_result"' in mod_card
    assert "unwrapProbe(raw)" in mod_card, "probe_mod 的返回值必须先拆信封"
    assert "typeof raw.status" not in mod_card, "老的内联实现（只认裸对象）不许回来"

    overview = (PLUGIN_DIR / "ui" / "overview.tsx").read_text(encoding="utf-8")
    assert "unwrapActionResult(" in overview, "test_say 的 skipped 也在信封里"


# ------------------------------------------------------- ② context ↔ Python
def test_every_panel_context_has_a_python_provider():
    providers = _context_providers()
    declared = {panel["context"] for panel in _panels()}
    missing = declared - set(providers)
    assert not missing, f"这些 context 在 Python 侧没有 @ui.context：{sorted(missing)}"
    extra = set(providers) - declared
    assert not extra, f"这些 @ui.context 没有任何 page 在用（拆页时漏接？）：{sorted(extra)}"


def test_context_payloads_have_the_shapes_the_panels_render():
    plugin = _started({"dry_run": False})
    providers = _context_providers()

    dashboard = _call_context(plugin, providers["dashboard"])
    assert set(dashboard) == {"settings", "defaults", "presets", "schema", "status"}
    assert set(dashboard["status"]) == {"mod", "battle", "paused", "dry_run", "last_spoken", "recent"}

    mod_page = _call_context(plugin, providers["mod_install"])
    assert set(mod_page) == {"game_dir"}
    assert isinstance(mod_page["game_dir"], str)

    config_page = _call_context(plugin, providers["config_form"])
    assert set(config_page) == {"settings", "defaults", "presets", "schema"}
    assert set(config_page["settings"]) == set(panel_mod.PANEL_KEYS)
    assert [item["key"] for item in config_page["schema"]] == list(panel_mod.PANEL_KEYS)

    logs_page = _call_context(plugin, providers["decision_log"])
    assert set(logs_page) == {"recent", "last_spoken"}
    assert logs_page["recent"] == [] and logs_page["last_spoken"] is None

    # 宿主会把这四份 payload 走 JSON：NaN / inf / 不可序列化对象都会让整页白屏。
    for name, payload in (
        ("dashboard", dashboard),
        ("mod_install", mod_page),
        ("config_form", config_page),
        ("decision_log", logs_page),
    ):
        json.dumps(payload, ensure_ascii=False, allow_nan=False)


def test_mod_install_context_reports_the_configured_game_dir():
    plugin = _started({"wot_game_dir": "D:\\Games\\World_of_Tanks_CN"})
    providers = _context_providers()
    assert _call_context(plugin, providers["mod_install"])["game_dir"] == "D:\\Games\\World_of_Tanks_CN"


def test_decision_log_context_is_sanitized_like_the_old_panel():
    plugin = _started({"dry_run": False})
    plugin._record_decision(
        {
            "ts": 1.0,
            "event_id": "hp_critical",
            "level": "warning",
            "decision": "dropped",
            "reason": "gap(剩1.5s)",
            "text": "{MASTER_NAME}，我在呢，慢慢来。",
        }
    )
    providers = _context_providers()
    page = _call_context(plugin, providers["decision_log"])
    assert "{MASTER_NAME}" not in repr(page), "日志页只许看到展示副本"
    assert page["recent"][0]["reason"] == "gap(剩1.5s)", "原始键要留着，排障时对日志"
    assert page["recent"][0]["reason_text"] == "间隔闸·还差 1.5 秒（gap）"
    # context 只给这两样，别顺手把整份 status 塞过来（日志页不需要）
    assert set(page) == {"recent", "last_spoken"}


@pytest.mark.parametrize("context_id", [panel[3] for panel in EXPECTED_PANELS])
def test_contexts_are_read_only(context_id, monkeypatch):
    """面板打开时宿主会把每一页的 context 都拉一遍：它们**只能读**。

    * 不许写配置（否则开一次插件详情页就改一次盘）；
    * ``mod_install`` 不许在现场做体检（读盘 + 核哈希只该发生在 ``probe_mod`` 动作里）。
    """
    plugin = _started()
    providers = _context_providers()
    writes: list[dict] = []

    async def fake_update(_self, patch, *, timeout=5.0):
        writes.append(dict(patch))
        return dict(patch)

    def boom_probe(**kwargs):
        raise AssertionError("context 不许调用 probe：读盘体检只该由 probe_mod 动作触发")

    monkeypatch.setattr(type(plugin.config), "update", fake_update)
    monkeypatch.setattr(panel_mod, "probe", boom_probe)

    payload = _call_context(plugin, providers[context_id])

    assert writes == [], f"{context_id} 的 context 写了配置：{writes}"
    assert isinstance(payload, dict)


# ------------------------------------------------------------ ③ action id
def test_action_ids_are_unchanged():
    """十个 action id 一个都不许改名（前端 props.api.call 用的就是它们）。"""
    actions: dict[str, str] = {}
    for name, member in inspect.getmembers(_pkg.NekoWotPlugin):
        event_meta = getattr(member, sdk_stub.EVENT_META_ATTR, None)
        ui_meta = getattr(member, sdk_stub.UI_ACTION_META_ATTR, None)
        if event_meta is None or not isinstance(ui_meta, dict):
            continue
        if getattr(event_meta, "event_type", "") != "plugin_entry":
            continue
        exposed = str(ui_meta.get("id") or event_meta.id)
        actions[exposed] = name

    assert set(actions) == EXPECTED_ACTION_IDS, f"面板暴露的 action 变了：{sorted(actions)}"
    # 每个 action 都挂在某个真实入口方法上（方法名非空 → 宿主点按钮时调得到）
    assert all(actions.values())


def test_action_metadata_still_carries_labels_and_groups():
    """按钮的 label / group / order 没丢（宿主按 group+order 排序、label 当按钮文案）。"""
    seen: set[str] = set()
    for _name, member in inspect.getmembers(_pkg.NekoWotPlugin):
        event_meta = getattr(member, sdk_stub.EVENT_META_ATTR, None)
        ui_meta = getattr(member, sdk_stub.UI_ACTION_META_ATTR, None)
        if event_meta is None or not isinstance(ui_meta, dict):
            continue
        if getattr(event_meta, "event_type", "") != "plugin_entry":
            continue
        action_id = str(ui_meta.get("id") or event_meta.id)
        seen.add(action_id)
        assert ui_meta.get("label"), action_id
        assert ui_meta.get("group") in {"config", "run"}, action_id
        assert isinstance(ui_meta.get("order"), int), action_id
    assert seen == EXPECTED_ACTION_IDS
