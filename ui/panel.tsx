/**
 * neko_wot v2.58 —— N.E.K.O 面板入口（zh-CN）。
 *
 * 渲染逻辑全在 `./panelCore`：**只按 Python 给的 schema 渲染**（`panel.py`），
 * 这里不写死任何一个配置键；本文件只负责钉住中文标签（`label` / `help`）。
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"

import { PanelBase } from "./panelCore"

export default function NekoWotPanel(props: PluginSurfaceProps) {
  return <PanelBase {...props} entryLocale="zh" />
}
