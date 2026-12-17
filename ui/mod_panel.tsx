/**
 * neko_wot —— 「mod 安装」页（`mod` / context `mod_install`）。
 *
 * 整块卡在 ``./shared/mod_card``（v2.77 从旧的单页 ``ui/panel.tsx`` 原样搬来）：
 * 状态卡、路径、缺失文件、manifest 校验、复制路径 / 复制步骤、填入游戏目录，一个都没少。
 * 阶段 2（0.1.1）又加了「检查更新 / 安装 / 更新 / 卸载」：自动检查、确认框、进度、结果都
 * 在 ``mod_card.tsx`` 里（判据在 ``mod_install.py``；本文件只负责挂页面外壳）。
 *
 * 这一页的 context 只给「配置里的游戏目录」（``state.game_dir``）；体检结果仍然由
 * 用户点「重新检测」触发 ``probe_mod`` 动作（判据全在 ``mod_probe.py``）。
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"
import { Page } from "@neko/plugin-ui"

import { COPY } from "./shared/copy"
import { pickLocale } from "./shared/locale"
import { ModCard } from "./shared/mod_card"
import type { ModPageState } from "./shared/types"

export default function NekoWotModPanel(props: PluginSurfaceProps<ModPageState>) {
  const locale = pickLocale(props)
  const copy = COPY[locale].mod
  return (
    <Page title={copy.title} subtitle={copy.subtitle}>
      <ModCard {...props} />
    </Page>
  )
}
