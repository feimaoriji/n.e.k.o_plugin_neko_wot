/**
 * neko_wot —— 「配置」页（`config` / context `config_form`）。
 *
 * 表单在 ``./shared/config_form``（v2.77 从旧的 ``ui/panelCore.tsx`` 搬来）：
 * 三档预设、「说话多少」、「插话与急停」，**完全按 Python 的 schema 渲染**，
 * 写回只走 ``update_config`` 动作（白名单 + 落盘 + 就地热应用）。
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"
import { Page } from "@neko/plugin-ui"

import { COPY } from "./shared/copy"
import { ConfigForm } from "./shared/config_form"
import { pickLocale } from "./shared/locale"
import type { ConfigState } from "./shared/types"

export default function NekoWotConfigPanel(props: PluginSurfaceProps<ConfigState>) {
  const locale = pickLocale(props)
  const copy = COPY[locale].config
  return (
    <Page title={copy.title} subtitle={copy.subtitle}>
      <ConfigForm {...props} />
    </Page>
  )
}
