/**
 * neko_wot v2.58 —— N.E.K.O panel entry (en).
 *
 * All rendering lives in `./panelCore` and is driven **only** by the Python schema
 * (`panel.py`); this file just pins the English labels (`label_en` / `help_en`).
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"

import { PanelBase } from "./panelCore"

export default function NekoWotPanelEn(props: PluginSurfaceProps) {
  return <PanelBase {...props} entryLocale="en" />
}
