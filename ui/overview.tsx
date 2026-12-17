/**
 * neko_wot —— 「总览」页（`main` / context `dashboard`）。
 *
 * 一眼看完：连接 / 数据陈旧 / 战斗 / 急停 / 试跑，加上「最近一句」与数据文件那几行；
 * 急停、恢复、测试开口三个动作也放在这一页（和 v2.58 的单页工具栏同一套动作 id）。
 *
 * 数据来自 ``@ui.context(id="dashboard")`` 的 ``state.status``（Python 侧
 * ``_ui_status`` 的展示副本：``{MASTER_NAME}`` 已消毒）。⛔ 这里不算状态、不拼台词，
 * 只把 Python 给的字段摆出来；动作一律走 ``props.api.call(...)``。
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"
import {
  Alert,
  Button,
  Card,
  Grid,
  KeyValue,
  Page,
  RefreshButton,
  Stack,
  StatCard,
  StatusBadge,
  Text,
  Toolbar,
  ToolbarGroup,
  useToast,
  useState,
} from "@neko/plugin-ui"

import { unwrapActionResult } from "./shared/action_result"
import { COPY } from "./shared/copy"
import { formatAge } from "./shared/format"
import { pickLocale } from "./shared/locale"
import type { OverviewState } from "./shared/types"

export default function NekoWotOverview(props: PluginSurfaceProps<OverviewState>) {
  const locale = pickLocale(props)
  const copy = COPY[locale].overview
  const toast = useToast()
  const state = props.state || {}
  const status = state.status
  const [busy, setBusy] = useState(false)

  if (!status) {
    return (
      <Page title={copy.title} subtitle={copy.subtitle}>
        <Alert tone="warning">{copy.notReady}</Alert>
      </Page>
    )
  }

  const mod = status.mod || {}
  const battle = status.battle || {}
  const lastSpoken = status.last_spoken || null
  const paused = !!status.paused
  const dryRun = !!status.dry_run
  const battleText = battle.in_battle ? copy.inBattle : copy.outBattle
  const battleValue = battle.dead ? `${battleText} / ${copy.dead}` : battleText

  async function togglePause() {
    setBusy(true)
    try {
      await props.api.call(paused ? "resume_speech" : "pause_speech", {})
      await props.api.refresh()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  async function testSay() {
    setBusy(true)
    try {
      // 宿主把 action 的返回值包在 {plugin_id, action_id, result} 里，先拆包再看 skipped。
      const result: any = unwrapActionResult(await props.api.call("test_say", {}))
      const skipped = result && typeof result === "object" ? result.skipped : null
      if (skipped === "dry_run") toast.warning(copy.testSkipped)
      else toast.success(copy.testSaw)
      await props.api.refresh()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Page title={copy.title} subtitle={copy.subtitle}>
      <Stack>
        <Toolbar>
          <ToolbarGroup>
            <StatusBadge
              tone={mod.stale ? "warning" : mod.error ? "danger" : "success"}
              label={mod.stale ? copy.modStale : mod.error ? copy.readError : copy.modOk}
            />
            <StatusBadge tone={battle.in_battle ? "info" : "default"} label={battleText} />
            <StatusBadge tone={paused ? "danger" : "success"} label={paused ? copy.pausedBadge : copy.liveBadge} />
            {dryRun ? <StatusBadge tone="warning" label="dry_run" /> : null}
          </ToolbarGroup>
          <ToolbarGroup>
            <Button tone="danger" disabled={busy || paused} onClick={togglePause}>
              {copy.pause}
            </Button>
            <Button tone="success" disabled={busy || !paused} onClick={togglePause}>
              {copy.resume}
            </Button>
            <Button disabled={busy} onClick={testSay}>
              {copy.test}
            </Button>
            <RefreshButton label={copy.refresh} />
          </ToolbarGroup>
        </Toolbar>

        {paused ? <Alert tone="danger">{copy.pausedTitle}</Alert> : null}
        {dryRun ? <Alert tone="warning">{copy.dryRunTitle}</Alert> : null}

        <Grid cols={4}>
          <StatCard label={copy.delta} value={formatAge(mod.data_age_s)} />
          <StatCard label={copy.battle} value={battleValue} />
          <StatCard label={copy.vehicle} value={battle.vehicle || "—"} />
          <StatCard label={copy.lastSpoken} value={lastSpoken && lastSpoken.text ? lastSpoken.text : "—"} />
        </Grid>

        <Card title={copy.statusCard}>
          <Stack>
            <KeyValue
              items={[
                { key: "state_path", label: copy.dataFile, value: mod.state_path || "—" },
                { key: "stale_after_s", label: copy.staleAfter, value: mod.stale_after_s ?? "—" },
                { key: "last_read_age_s", label: copy.lastRead, value: formatAge(mod.last_read_age_s) },
                { key: "error", label: copy.readError, value: mod.error || "—" },
              ]}
            />
            <Text>{copy.hint}</Text>
          </Stack>
        </Card>
      </Stack>
    </Page>
  )
}
