"""v2.59：面板展示层小修 —— ``{MASTER_NAME}`` 消毒 + 决策原因中文化。

背景（2026-11-22 15:3x 真机截图）：「最近一句 / 最近决策」直接显示了
``{MASTER_NAME}，我在呢，慢慢来。``；语音链没问题（宿主在注入边界展开成
「用户，…」），坏的是面板显示了插件内部那句带占位符的原文。

所以本单**只在面板展示副本上处理**：播报原文一个字节都不许动。本文件钉住：

1. 占位符在句首 / 句中 / 句尾都能删干净，且不破坏句子；
2. 连续出现、带其它占位符（``{vehicle}`` / ``{kills}``）时不误伤；
3. 宿主给了 ``master_name`` 就替换，没给就删（当前 SDK 不暴露主人名字）；
4. 原因键映射成「中文短语（原始键）」，未收录的键**原样**；
5. **展示消毒不影响播报原文**：同一条进 ``_push_voice`` 的仍是带占位符的原文；
6. ``_log_drop`` 里新增的字面原因键必须进中文表（漏了会红，防下次又显示内部键名）。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
panel_mod = _pkg.panel
phrases_mod = _pkg.phrases


# --------------------------------------------------------------------- 工具
def _started(section: dict | None = None):
    """启动一个插件实例（走真 ``startup()``，Arbiter 真接线）。"""
    host = sdk_stub.FakeHostCtx(section)
    plugin = _pkg.NekoWotPlugin(host)
    result = asyncio.run(plugin.startup())
    assert result.is_ok()
    return plugin


def _decision(*, ts: float, event_id: str, reason: str, text: str = "", decision: str = "dropped") -> dict:
    return {
        "ts": ts,
        "event_id": event_id,
        "level": "warning",
        "decision": decision,
        "reason": reason,
        "text": text,
    }


# ------------------------------------------------------- ① 占位符三种位置
def test_master_name_is_stripped_at_start_middle_and_end():
    # 句首（idle_company）
    assert panel_mod.display_text("{MASTER_NAME}，我在呢，慢慢来。") == "我在呢，慢慢来。"
    # 句中（hp_critical）
    assert panel_mod.display_text("血不多了，{MASTER_NAME}，小心点。") == "血不多了，小心点。"
    # 句尾（reload_done）
    assert panel_mod.display_text("炮弹上膛了，{MASTER_NAME}。") == "炮弹上膛了。"


def test_master_name_after_other_punctuation():
    """感叹号 / 省略号后面也不能留下悬空逗号。"""
    assert panel_mod.display_text("又活了！{MASTER_NAME}，接着干。") == "又活了！接着干。"
    assert panel_mod.display_text("我被击毁了…{MASTER_NAME}，缓一下。") == "我被击毁了…缓一下。"
    assert panel_mod.display_text("击毁一台。{MASTER_NAME}，这一局第 {kills} 个。") == "击毁一台。这一局第 {kills} 个。"
    # 占位符夹在两个句末标点之间：只留右边那个，别出 ``！。``
    assert panel_mod.display_text("着火了！{MASTER_NAME}。") == "着火了。"


def test_repeated_master_name_is_stripped_completely():
    assert panel_mod.display_text("{MASTER_NAME}{MASTER_NAME}，我在呢，慢慢来。") == "我在呢，慢慢来。"
    assert panel_mod.display_text("{MASTER_NAME}，{MASTER_NAME}，我在呢。") == "我在呢。"
    assert panel_mod.display_text("血不多了，{MASTER_NAME}，{MASTER_NAME}，小心点。") == "血不多了，小心点。"
    assert panel_mod.display_text("{MASTER_NAME}{MASTER_NAME}。") == ""


def test_other_placeholders_are_untouched_and_display_is_idempotent():
    line = "开打了！{MASTER_NAME}，{vehicle} 上场，稳住。"
    shown = panel_mod.display_text(line)
    assert shown == "开打了！{vehicle} 上场，稳住。"
    assert "{vehicle}" in shown, "别的占位符归 phrases.render_line，展示层不许动"
    assert panel_mod.display_text(shown) == shown, "展示消毒必须幂等"


def test_every_builtin_line_survives_the_display_sanitizer():
    """全表扫一遍：不许有占位符残留、重复逗号，也不许把句子删空。"""
    checked = 0
    for tiers in phrases_mod.DEFAULT_PHRASES.values():
        for lines in tiers.values():
            for line in lines:
                rendered = phrases_mod.render_line(line, {"vehicle": "测试车", "kills": 2})
                shown = panel_mod.display_text(rendered)
                assert "{MASTER_NAME}" not in shown, rendered
                assert "，，" not in shown, rendered
                assert not shown.startswith(("，", ",", "、")), rendered
                assert shown, f"消毒后不许变成空串：{rendered!r}"
                assert panel_mod.display_text(shown) == shown, rendered
                checked += 1
    assert checked >= 60, f"内置话术表只有 {checked} 句，扫描口径可能坏了"


# ------------------------------------------------- ② master_name（有就用它）
def test_master_name_resolver_only_reads_explicit_sources():
    assert panel_mod.resolve_master_name({"master_name": "\u80a5\u732b"}) == "\u80a5\u732b"
    assert panel_mod.resolve_master_name({"user_name": "  "}, {"nickname": "\u6bdb\u7ebf\u56e2"}) == "\u6bdb\u7ebf\u56e2"
    assert panel_mod.resolve_master_name({"user_name": 42}) is None
    assert panel_mod.resolve_master_name(None, {}, object()) is None


def test_master_name_is_used_when_available():
    assert panel_mod.display_text("{MASTER_NAME}，我在呢。", master_name="\u80a5\u732b") == "\u80a5\u732b，我在呢。"
    assert (
        panel_mod.display_text("开打了！{MASTER_NAME}，{vehicle} 上场。", master_name="\u80a5\u732b")
        == "开打了！\u80a5\u732b，{vehicle} 上场。"
    )
    # 空白名字 = 没配（别把空格替换进句子）
    assert panel_mod.display_text("{MASTER_NAME}，我在呢。", master_name="   ") == "我在呢。"


# ---------------------------------------------------- ③ 原因 → 中文（带原始键）
def test_known_reason_gates_are_readable_and_keep_the_raw_key():
    assert panel_mod.reason_text("idle_fill(剩49.2s)") == "空闲闸·还差 49.2 秒（idle_fill）"
    assert panel_mod.reason_text("gap(剩1.5s)") == "间隔闸·还差 1.5 秒（gap）"
    assert panel_mod.reason_text("type_cooldown(剩7.2s)") == "同类冷却·还差 7.2 秒（type_cooldown）"
    assert panel_mod.reason_text("death_quiet(剩5.0s)") == "阵亡后静默窗·还差 5.0 秒（death_quiet）"
    assert panel_mod.reason_text("hit_merged(剩2.0s)") == "受击合并窗·还差 2.0 秒（hit_merged）"
    assert panel_mod.reason_text("speech_budget(used=40/40)") == "单局句数·已用 40/40（speech_budget）"
    assert panel_mod.reason_text("speech_burst(n=3/3,窗30s)") == "30 秒窗·已满 3/3（speech_burst）"
    assert panel_mod.reason_text("hit_reaction_cap(used=3/8)") == "受击反应·已用 3/8（hit_reaction_cap）"
    assert (
        panel_mod.reason_text("reload_detail_cooldown(剩7.5s, last=shell_swap)")
        == "装填细节冷却·还差 7.5 秒，上一句是 shell_swap（reload_detail_cooldown）"
    )
    assert panel_mod.reason_text("drum_full_not_topped_up(clip_eta=6.0)") == "鼓满但没补到位·补弹还差 6.0 秒（drum_full_not_topped_up）"


def test_plugin_level_and_dynamic_reason_keys():
    assert panel_mod.reason_text("paused") == "急停挡下（paused）"
    assert panel_mod.reason_text("dry_run") == "安全试跑，只记日志（dry_run）"
    assert panel_mod.reason_text("test_say") == "面板测试开口（test_say）"
    assert panel_mod.reason_text("interrupt_off") == "打断已关，排队等补说（interrupt_off）"
    assert panel_mod.reason_text("level_lost_to_you_died") == "档位让给 you_died（level_lost_to_you_died）"
    assert panel_mod.reason_text("same_tier_lost_to_crew_dead") == "同档让给 crew_dead（same_tier_lost_to_crew_dead）"


def test_unknown_reason_keys_are_shown_verbatim():
    assert panel_mod.reason_text("mystery_key") == "mystery_key"
    assert panel_mod.reason_text("mystery(剩1.0s)") == "mystery(剩1.0s)"
    assert panel_mod.reason_text("") == ""
    assert panel_mod.reason_text(None) == ""
    assert panel_mod.reason_text(42) == ""
    assert panel_mod.reason_text("level_lost_to_") == "level_lost_to_", "空目标的动态键也不许猜"


def test_every_registered_reason_renders_with_its_own_raw_key():
    assert panel_mod.REASON_LABELS, "原因映射表不能为空"
    for key, label in panel_mod.REASON_LABELS.items():
        assert panel_mod.reason_text(key) == f"{label}（{key}）", key


_DROP_LITERAL_RE = re.compile(r'_log_drop\(\s*[^,]+,\s*"([a-z_]+)"')


def test_every_literal_drop_reason_in_the_arbiter_has_a_chinese_label():
    """新增 ``_log_drop(..., "some_reason")`` 时，中文表必须同步（漏了面板又显示内部键）。"""
    root = Path(panel_mod.__file__).resolve().parent
    sources = [root / "__init__.py", *sorted((root / "arbiter").glob("*.py"))]
    found: set[str] = set()
    for path in sources:
        found.update(_DROP_LITERAL_RE.findall(path.read_text(encoding="utf-8")))
    assert found, "一条字面 drop 原因都没扫到 —— 正则或目录结构变了"
    missing = sorted(found - set(panel_mod.REASON_LABELS))
    assert not missing, f"这些 drop 原因还没进面板中文表：{missing}"


# --------------------------- ④ 展示副本：消毒 / 中文化，且不碰播报原文
def test_display_status_never_mutates_the_input_status():
    raw = {
        "last_spoken": {"text": "{MASTER_NAME}，我在呢。"},
        "recent": [{"reason": "gap(剩1.0s)", "text": "{MASTER_NAME}，我在呢。"}],
    }
    shown = panel_mod.display_status(raw)
    assert raw["last_spoken"]["text"] == "{MASTER_NAME}，我在呢。"
    assert raw["recent"][0]["text"] == "{MASTER_NAME}，我在呢。"
    assert "reason_text" not in raw["recent"][0]
    assert shown["last_spoken"]["text"] == "我在呢。"
    assert shown["recent"][0]["text"] == "我在呢。"
    assert shown["recent"][0]["reason_text"] == "间隔闸·还差 1.0 秒（gap）"
    # None / 空列表保持形状
    assert panel_mod.display_status({"last_spoken": None, "recent": []}) == {
        "last_spoken": None,
        "recent": [],
    }


def test_display_copy_is_sanitized_but_the_pushed_line_stays_raw(monkeypatch):
    """核心红线：面板看到的是消毒副本，``_push_voice`` 收到的仍是带占位符的原文。"""
    plugin = _started({"dry_run": False})
    pushes: list[str] = []
    monkeypatch.setattr(plugin, "_push_voice", lambda *args, **kwargs: pushes.append(args[1]))

    raw = "{MASTER_NAME}，我在呢，慢慢来。"
    plugin._speak(plugin._settings, raw, level="info", event_id="idle_company", approved=raw)
    assert pushes == [raw], "播报原文必须带占位符，宿主在注入边界展开"

    plugin._record_decision(_decision(ts=1.0, event_id="idle_company", reason="", text=raw, decision="spoken"))
    status = plugin._ui_status(plugin._settings)
    assert status["last_spoken"]["text"] == "我在呢，慢慢来。"
    assert list(plugin._decisions)[-1]["text"] == raw, "决策环形缓冲必须保留原文"
    assert pushes == [raw], "展示副本不得回写给播报通道"


def test_display_copy_prefers_the_explicit_master_name(monkeypatch):
    plugin = _started({"dry_run": False, "master_name": "\u80a5\u732b"})
    pushes: list[str] = []
    monkeypatch.setattr(plugin, "_push_voice", lambda *args, **kwargs: pushes.append(args[1]))

    raw = "血不多了，{MASTER_NAME}，小心点。"
    plugin._speak(plugin._settings, raw, level="warning", event_id="hp_critical", approved=raw)
    plugin._record_decision(_decision(ts=1.0, event_id="hp_critical", reason="", text=raw, decision="spoken"))

    status = plugin._ui_status(plugin._settings)
    assert status["last_spoken"]["text"] == "血不多了，\u80a5\u732b，小心点。"
    assert pushes == [raw], "配置了名字也不许改播报原文（宿主仍要自己展开）"


def test_recent_reasons_get_chinese_text_but_keep_the_raw_key():
    plugin = _started({"dry_run": False})
    plugin._record_decision(_decision(ts=1.0, event_id="on_fire", reason="idle_fill(剩49.2s)"))
    plugin._record_decision(_decision(ts=2.0, event_id="on_fire", reason="weird_new_gate(剩1.0s)"))

    status = plugin._ui_status(plugin._settings)
    newest, older = status["recent"]
    assert newest["reason"] == "weird_new_gate(剩1.0s)"
    assert newest["reason_text"] == "weird_new_gate(剩1.0s)", "未收录的键必须原样"
    assert older["reason"] == "idle_fill(剩49.2s)"
    assert older["reason_text"] == "空闲闸·还差 49.2 秒（idle_fill）"
    # 展示层只改副本：环形缓冲里不许长出新字段
    assert all("reason_text" not in entry for entry in plugin._decisions)


def test_paused_reason_reads_as_paused_on_the_panel():
    plugin = _started({"dry_run": False})
    plugin._paused = True
    plugin._record_decision(
        _decision(ts=1.0, event_id="on_fire", reason="", text="着火了！{MASTER_NAME}，快处理。", decision="spoken")
    )
    entry = plugin._ui_status(plugin._settings)["recent"][0]
    assert entry["decision"] == "dropped"
    assert entry["reason"] == "paused"
    assert entry["reason_text"] == "急停挡下（paused）"
    assert entry["text"] == ""


def test_dashboard_context_contains_no_master_name_placeholder(monkeypatch):
    plugin = _started({"dry_run": False})
    plugin._record_decision(
        _decision(ts=1.0, event_id="hp_critical", reason="gap(剩1.5s)", text="{MASTER_NAME}，我在呢，慢慢来。")
    )
    context = asyncio.run(plugin.get_dashboard_ui_context())
    assert context["status"]["last_spoken"] is None or (
        "{MASTER_NAME}" not in str(context["status"]["last_spoken"])
    )
    assert "{MASTER_NAME}" not in repr(context["status"]), "面板 context 里一个占位符都不许剩"
    assert context["status"]["recent"][0]["reason_text"] == "间隔闸·还差 1.5 秒（gap）"
