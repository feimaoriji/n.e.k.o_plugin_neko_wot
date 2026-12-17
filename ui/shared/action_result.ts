/**
 * neko_wot —— 宿主 action 返回值的**拆包**（v2.78：真机缺陷修复）。
 *
 * 宿主 `POST /plugin/<id>/hosted-ui/action/<action_id>`（`ui_query_service` 的
 * `call_surface_action`）和面板桥（`HostedSurfaceFrame.vue` 的 `api.call`）都是
 * **原样透传**这层信封：
 *
 *     { plugin_id: "neko_wot", action_id: "probe_mod", result: { ...体检结果... } }
 *
 * 所以 `props.api.call("probe_mod", {})` 拿到的**不是**体检结果本身。v2.77 的面板只认
 * `raw.status` / `raw.value`，真机上永远解不出来 → 状态卡一直「未检测」、保存的路径不回显
 * （后端 200、`result.status=ok` 都是对的，坏在拆包）。这里统一拆一层，同时保留
 * 裸对象与 `{ value }` 两种历史形状（老宿主 / 测试 / 手搓数据）。
 *
 * ⚠️ 本文件是**纯 JS 语法**（只带 JSDoc）：`tests/test_panel_pages_v277.py` 会用 Node
 * 把它当 ESM 模块直接跑，钉住「三种形状都能取到」。⛔ 别在这里加 TS 类型注解 / 枚举，
 * 否则那条测试就得换一套实现。
 */

/** 拆一层信封：`{result}` → result，`{value}` → value，其它原样返回（null / 非对象同样原样）。 */
export function unwrapActionResult(raw) {
  if (!raw || typeof raw !== "object") return raw
  if (raw.result && typeof raw.result === "object") return raw.result
  if (raw.value && typeof raw.value === "object") return raw.value
  return raw
}

/** 是不是一份体检结果：唯一判据是 `status` 是字符串（不猜别的键）。 */
function looksLikeProbe(value) {
  return !!value && typeof value === "object" && typeof value.status === "string"
}

/**
 * `probe_mod` 的返回值 → 体检结果；认不出形状就返回 `null`（面板按「没数据」处理，不造状态）。
 *
 * 认三种：裸 `{status}`、`{value:{status}}`、`{plugin_id, action_id, result:{status}}`；
 * 另外顺带认 `{result:{value:{status}}}`（双层包装，幂等再拆一次，不递归）。
 */
export function unwrapProbe(raw) {
  const first = unwrapActionResult(raw)
  if (looksLikeProbe(first)) return first
  const second = unwrapActionResult(first)
  if (second !== first && looksLikeProbe(second)) return second
  return null
}
