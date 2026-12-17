/**
 * neko_wot —— 面板的时间/决策行格式化（v2.77 拆页时从 ``panelCore.tsx`` 抽出）。
 *
 * 只做字符串：不读 state、不碰 ``props.api``。
 */

import type { Decision } from "./types"

/** 秒数 → 好读的年龄（``3.2s`` / ``48s`` / ``5m``；没数据给 ``—``）。 */
export function formatAge(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—"
  if (value < 10) return `${value.toFixed(1)}s`
  if (value < 120) return `${Math.round(value)}s`
  return `${Math.round(value / 60)}m`
}

/** 秒级时间戳 → 本地时刻（没数据给 ``--:--:--``）。 */
export function formatClock(ts: number | null | undefined): string {
  if (!ts) return "--:--:--"
  try {
    return new Date(ts * 1000).toLocaleTimeString()
  } catch {
    return "--:--:--"
  }
}

/**
 * 字节数 → 好读的大小（阶段 2：确认框里显示发布包有多大；没数据给 ``—``）。
 *
 * 只做展示，不判断"大不大"（上限是后端 20 MB 的事）。
 */
export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value) || value < 0) return "—"
  if (value < 1024) return `${Math.round(value)} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / (1024 * 1024)).toFixed(1)} MB`
}

/**
 * 决策行。``reason_text`` 是 Python 侧（``panel.display_status``）给的
 * 「中文短语（原始键）」，未收录的键 Python 原样回传；这里直接显示，不猜。
 */
export function formatDecision(item: Decision): string {
  const reason = item.reason_text || item.reason || ""
  return (
    `${formatClock(item.ts)} · ${item.event_id || "-"} · ${item.level || "-"} · ${item.decision || "-"}` +
    `${reason ? " · " + reason : ""}${item.text ? " · " + item.text : ""}`
  )
}

/** ``{name}`` 模板填空（只给安装步骤这类展示文本用，不碰播报原文）。 */
export function fillTemplate(template: string, values: Record<string, string>): string {
  let text = template
  for (const key of Object.keys(values)) {
    text = text.split(`{${key}}`).join(values[key])
  }
  return text
}
