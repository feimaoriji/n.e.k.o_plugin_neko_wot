/**
 * neko_wot —— 「日志」页（`logs` / context `decision_log`）。
 *
 * 只显示 Python 给的两样东西：``recent``（最近 12 条决策，新 → 旧）与 ``last_spoken``。
 * 两者都是 ``panel.display_status`` 的**展示副本**：``{MASTER_NAME}`` 已消毒、
 * 每条决策另有中文 ``reason_text``（未收录的原因键 Python 原样回传，前端不猜）。
 * ⛔ 播报原文不经过这里；本页也不写任何配置。
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"
import { Alert, Card, Inline, Page, RefreshButton, Stack, Text } from "@neko/plugin-ui"

import { COPY } from "./shared/copy"
import { formatClock, formatDecision } from "./shared/format"
import { pickLocale } from "./shared/locale"
import type { LogsState } from "./shared/types"

export default function NekoWotLogs(props: PluginSurfaceProps<LogsState>) {
  const locale = pickLocale(props)
  const copy = COPY[locale].logs
  const state = props.state || {}
  const recent = state.recent || []
  const lastSpoken = state.last_spoken || null
  const hasData = state.recent !== undefined || state.last_spoken !== undefined

  return (
    <Page title={copy.title} subtitle={copy.subtitle}>
      <Stack>
        {hasData ? null : <Alert tone="warning">{copy.notReady}</Alert>}

        <Inline gap={8} align="center" justify="end">
          <RefreshButton label={copy.refresh} />
        </Inline>

        <Card title={copy.lastSpoken}>
          <Text>
            {lastSpoken && lastSpoken.text
              ? `${formatClock(lastSpoken.ts)} · ${lastSpoken.event_id || "-"} · ${lastSpoken.text}`
              : "—"}
          </Text>
        </Card>

        <Card title={copy.recent}>
          <Stack>
            {recent.length ? (
              recent.map((item, index: number) => <Text key={index}>{formatDecision(item)}</Text>)
            ) : (
              <Text>{copy.recentEmpty}</Text>
            )}
            <Text>{copy.debugLogHint}</Text>
          </Stack>
        </Card>
      </Stack>
    </Page>
  )
}
