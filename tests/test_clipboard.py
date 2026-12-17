# -*- coding: utf-8 -*-
"""复制工具的回归（v2.80 真机缺陷：iframe 里 navigator.clipboard 被权限策略拒）。

两条闸：

1. ``ui/shared/clipboard.ts`` 用 Node 当 ESM 直跑：宿主 ``write()`` 返回 true 时不再走
   兜底；返回 false / 抛错时走 ``document.execCommand('copy')``；再失败时给出
   ``manual: true``（调用方据此弹手动复制 Modal）。文件保持**纯 JS 语法**才能这么测。
2. ``ui/shared/mod_card.tsx`` 的静态接线：必须用 ``useClipboard()`` + 共享复制工具，
   ⛔ 不许再直接调 ``navigator.clipboard``，失败时有 Modal + Textarea 兜底。
"""

from __future__ import annotations

import shutil
import subprocess

import pytest
import sdk_stub

PLUGIN_DIR = sdk_stub.PLUGIN_DIR
NODE = shutil.which("node")

#: 在 Node 里直接跑 ``ui/shared/clipboard.ts``（纯 JS 语法，可以当 ESM 导入）。
_HARNESS = """
import assert from "node:assert/strict"
import { copyTextToClipboard, execCommandCopy } from "./clipboard.mjs"

function fakeDoc(execResult) {
  const calls = { exec: 0, appended: 0, removed: 0, selected: false, focused: false }
  const body = {
    appendChild(node) { calls.appended += 1; node.parentNode = body },
    removeChild(node) { calls.removed += 1; node.parentNode = null },
  }
  const area = {
    value: "",
    style: {},
    parentNode: null,
    setAttribute() {},
    focus() { calls.focused = true },
    select() { calls.selected = true },
  }
  const doc = {
    body,
    createElement(tag) { assert.equal(tag, "textarea"); return area },
    execCommand(command) { assert.equal(command, "copy"); calls.exec += 1; return execResult },
  }
  return { doc, calls, area }
}

// ① 宿主剪贴板成功 → 不碰 execCommand
{
  const { doc, calls } = fakeDoc(true)
  const result = await copyTextToClipboard("hello", { write: async () => true }, doc)
  assert.deepEqual(result, { ok: true, fallback: false, manual: false })
  assert.equal(calls.exec, 0)
}

// ② write=false → execCommand 兜底成功
{
  const { doc, calls, area } = fakeDoc(true)
  const result = await copyTextToClipboard("hello", { write: async () => false }, doc)
  assert.deepEqual(result, { ok: true, fallback: true, manual: false })
  assert.equal(area.value, "hello")
  assert.equal(calls.exec, 1)
  assert.equal(calls.selected, true)
  assert.equal(calls.removed, 1, "临时 textarea 用完必须移除")
}

// ③ write 抛错 → 同样走兜底
{
  const { doc, calls } = fakeDoc(true)
  const result = await copyTextToClipboard("hello", { write: async () => { throw new Error("denied") } }, doc)
  assert.deepEqual(result, { ok: true, fallback: true, manual: false })
  assert.equal(calls.exec, 1)
}

// ④ 两条都失败 → manual 标记（调用方弹 Modal）
{
  const { doc, calls } = fakeDoc(false)
  const result = await copyTextToClipboard("hello", { write: async () => false }, doc)
  assert.deepEqual(result, { ok: false, fallback: true, manual: true })
  assert.equal(calls.exec, 1)
}

// ⑤ 没有 execCommand 的 document → 直接 manual
{
  const result = await copyTextToClipboard("hello", { write: async () => false }, { body: {} })
  assert.deepEqual(result, { ok: false, fallback: true, manual: true })
}

// ⑥ 空文本 → 什么都不做
{
  const result = await copyTextToClipboard("", { write: async () => true }, fakeDoc(true).doc)
  assert.deepEqual(result, { ok: false, fallback: false, manual: false })
}

// ⑦ 直接调用 execCommandCopy：失败时返回 false、且 textarea 仍被移除
{
  const { doc, calls } = fakeDoc(false)
  assert.equal(execCommandCopy("hello", doc), false)
  assert.equal(calls.removed, 1)
}

console.log("clipboard ok")
"""


@pytest.mark.skipif(NODE is None, reason="需要 Node：ui/shared/clipboard.ts 用 Node 直接跑（纯 JS 语法）")
def test_clipboard_helper_falls_back_and_reports_manual(tmp_path):
    source = (PLUGIN_DIR / "ui" / "shared" / "clipboard.ts").read_text(encoding="utf-8")
    assert "export function execCommandCopy" in source
    assert "export async function copyTextToClipboard" in source
    (tmp_path / "clipboard.mjs").write_text(source, encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(_HARNESS, encoding="utf-8")

    completed = subprocess.run(
        [NODE, str(tmp_path / "harness.mjs")],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert completed.returncode == 0, completed.stderr
    assert "clipboard ok" in completed.stdout


def test_mod_card_uses_the_shared_clipboard_helper():
    """所有复制入口统一走 shared/clipboard.ts：useClipboard 优先 + execCommand + Modal。"""
    source = (PLUGIN_DIR / "ui" / "shared" / "mod_card.tsx").read_text(encoding="utf-8")

    assert "useClipboard()" in source
    assert "copyTextToClipboard(" in source
    assert "navigator.clipboard" not in source, "iframe 里直接写 navigator.clipboard 会被权限策略拒"
    assert "<Modal" in source and "<Textarea" in source
    assert source.count("copyText(") >= 3, "定义 + 两个复制按钮都要走同一个入口"
