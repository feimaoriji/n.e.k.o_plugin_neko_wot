/**
 * neko_wot —— 复制文本的**唯一**入口（v2.80 真机缺陷修复）。
 *
 * 现场（2026-12-06）：面板在宿主的 **iframe** 里，直接 `navigator.clipboard.writeText`
 * 会被权限策略拒绝（真机弹「复制失败：浏览器不让写剪贴板」）。宿主 UI Kit 已经提供了
 * `useClipboard()`（`plugin/sdk/hosted-ui/index.d.ts::useClipboard`），它的 `write()`
 * 走宿主通道并返回 `Promise<boolean>` —— 这里**优先**用它。
 *
 * 降级顺序（需求单要求）：
 *
 * 1. `clipboard.write(text) === true` → 成功；
 * 2. 失败 / 抛错 → `document.execCommand("copy")`（临时 textarea + select，用完移除）；
 * 3. 再失败 → 返回 `manual: true`，调用方弹 Modal 让玩家手动 Ctrl+C。
 *
 * ⚠️ 本文件是**纯 JS 语法**（只带 JSDoc）：`tests/test_clipboard.py` 会用 Node 把它当
 * ESM 模块直接跑，钉住「write=false 时走降级 / 降级失败给 manual 标记」。⛔ 别在这里加
 * TS 类型注解，否则那条测试就得换一套实现。
 */

/**
 * @typedef {{ write: (value: any) => Promise<boolean> }} ClipboardLike
 * @typedef {{ ok: boolean, fallback: boolean, manual: boolean }} CopyResult
 */

/** 取一个可用的 document（测试可以显式注入；SSR / 非浏览器返回 null）。 */
function resolveDocument(doc) {
  if (doc) return doc
  return typeof document !== "undefined" ? document : null
}

/**
 * `document.execCommand("copy")` 兜底：临时 textarea + select，**finally 一定移除**。
 *
 * @param {string} text
 * @param {any} [doc]
 * @returns {boolean}
 */
export function execCommandCopy(text, doc) {
  const target = resolveDocument(doc)
  if (!target || typeof target.execCommand !== "function") return false
  let area = null
  try {
    area = target.createElement("textarea")
    area.value = text
    area.setAttribute("readonly", "")
    area.style.position = "fixed"
    area.style.top = "-1000px"
    area.style.left = "-1000px"
    area.style.opacity = "0"
    target.body.appendChild(area)
    area.focus()
    area.select()
    return target.execCommand("copy") === true
  } catch (error) {
    return false
  } finally {
    if (area && area.parentNode) {
      try {
        area.parentNode.removeChild(area)
      } catch (error) {
        // 移除失败也不许把复制流程弄挂：面板最多留下一个不可见的 textarea。
      }
    }
  }
}

/**
 * 统一复制：宿主剪贴板优先 → execCommand 兜底 → 交给调用方弹手动复制 Modal。
 *
 * @param {string} text
 * @param {ClipboardLike | null | undefined} clipboard
 * @param {any} [doc]
 * @returns {Promise<CopyResult>}
 */
export async function copyTextToClipboard(text, clipboard, doc) {
  if (!text) return { ok: false, fallback: false, manual: false }

  let wrote = false
  try {
    wrote = !!(clipboard && typeof clipboard.write === "function" && (await clipboard.write(text)))
  } catch (error) {
    wrote = false
  }
  if (wrote) return { ok: true, fallback: false, manual: false }

  if (execCommandCopy(text, doc)) return { ok: true, fallback: true, manual: false }
  return { ok: false, fallback: true, manual: true }
}
