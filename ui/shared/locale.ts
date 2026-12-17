/**
 * neko_wot —— 面板语言与 schema 标签的**唯一取值口**（v2.77 拆页时抽出）。
 *
 * 语言只看宿主传给面板的 ``props.locale``：
 *
 * * ``zh`` / ``zh-CN`` / ``zh-TW`` … → 中文；
 * * ``en`` / ``ja`` / ``ru`` / 空 → 英文（插件只维护两套文案，非中文一律走英文）。
 *
 * ⛔ 不要在某一份面板里写死 ``"zh"``：同一份 ``.tsx`` 要同时服务两种语言，
 * 靠的是这里一次取值（旧版靠 ``panel.tsx`` / ``panel.en.tsx`` 两份入口传 entryLocale，
 * 拆页后改由宿主的 ``props.locale`` 决定，少一份重复文件）。
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"

import type { PanelLocale, SchemaItem } from "./types"

/** 宿主语言标签 → 面板语言。 */
export function pickLocale(props: PluginSurfaceProps): PanelLocale {
  const tag = String((props && props.locale) || "").toLowerCase()
  if (!tag) return "zh"
  return tag.startsWith("zh") ? "zh" : "en"
}

/** schema 项的标签：中文取 ``label``，英文取 ``label_en``（缺了退回 ``label`` / key）。 */
export function pickLabel(item: SchemaItem, locale: PanelLocale): string {
  const primary = locale === "en" ? item.label_en : item.label
  return primary || item.label || item.key
}

/** schema 项的说明：中文取 ``help``，英文取 ``help_en``（缺了就是空串，不猜）。 */
export function pickHelp(item: SchemaItem, locale: PanelLocale): string {
  return (locale === "en" ? item.help_en : item.help) || ""
}

/** 枚举项的名字：中文取 ``label``，英文取 ``label_en``（缺了退回 value）。 */
export function pickOptionLabel(option: { value: string; label?: string; label_en?: string }, locale: PanelLocale): string {
  const primary = locale === "en" ? option.label_en : option.label
  return primary || option.label || option.value
}
