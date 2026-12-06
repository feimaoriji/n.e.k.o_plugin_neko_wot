/**
 * neko_wot v2.58 —— N.E.K.O 面板（Hosted UI）的**共用渲染器**。
 *
 * 两份入口 `panel.tsx`（zh-CN）/ `panel.en.tsx`（en）只做一件事：把 locale 传进来。
 * 表单**完全按 Python 给的 schema 渲染**（schema 由 `panel.py` 生成，中英标签都在里面），
 * 这里不写死任何一个配置键 —— 想加一个可调项，只改 `panel.py`。
 *
 * 约束（frontend/plugin-manager/scripts/check-hosted-tsx.mjs）：
 * 只用 `@neko/plugin-ui` 的组件、只走 `props.api.call(...)`、禁止动态 import 与裸 `api.`。
 */
import {
  Alert,
  Button,
  Card,
  Field,
  Grid,
  KeyValue,
  NumberInput,
  Page,
  RefreshButton,
  SegmentedControl,
  Slider,
  Stack,
  StatCard,
  StatusBadge,
  Switch,
  Text,
  Toolbar,
  ToolbarGroup,
  useToast,
  useState,
} from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

export type PanelLocale = "zh" | "en"

type SchemaOption = { value: string; label?: string; label_en?: string }

type SchemaItem = {
  key: string
  group?: string
  kind: string
  label?: string
  label_en?: string
  help?: string
  help_en?: string
  min?: number
  max?: number
  step?: number
  options?: SchemaOption[]
}

type Decision = {
  ts?: number
  event_id?: string
  level?: string
  decision?: string
  reason?: string
  // v2.59：Python 侧（`panel.display_status`）给的可读原因（「中文短语（原始键）」）。
  // `reason` 仍是原始键，排障时对日志用。
  reason_text?: string
  text?: string
}

type SpokenLine = { ts?: number; level?: string; event_id?: string; text?: string }

type ModStatus = {
  state_path?: string
  last_read_age_s?: number | null
  data_age_s?: number | null
  stale?: boolean
  stale_after_s?: number
  error?: string | null
}

type Status = {
  mod?: ModStatus
  battle?: { in_battle?: boolean; dead?: boolean; vehicle?: string | null }
  paused?: boolean
  dry_run?: boolean
  last_spoken?: SpokenLine | null
  recent?: Decision[]
}

export type PanelState = {
  settings?: Record<string, any>
  defaults?: Record<string, any>
  presets?: Record<string, Record<string, any>>
  schema?: SchemaItem[]
  status?: Status
}

type Copy = {
  subtitle: string
  speech: string
  speechHint: string
  interrupt: string
  interruptHint: string
  status: string
  presets: string
  save: string
  saving: string
  unsaved: string
  revert: string
  nothing: string
  saved: string
  pausedTitle: string
  dryRunTitle: string
  pause: string
  resume: string
  test: string
  testSaw: string
  testSkipped: string
  delta: string
  battle: string
  vehicle: string
  lastSpoken: string
  dataFile: string
  staleAfter: string
  lastRead: string
  readError: string
  recent: string
  recentEmpty: string
  notReady: string
  modOk: string
  modStale: string
  inBattle: string
  outBattle: string
  dead: string
  pausedBadge: string
  liveBadge: string
  refresh: string
  presetQuiet: string
  presetNormal: string
  presetTalkative: string
}

const COPY: Record<PanelLocale, Copy> = {
  zh: {
    subtitle: "播报设置与排障",
    speech: "说话多少",
    speechHint: "细调猫娘说话的密度。改完点「保存并立即生效」。",
    interrupt: "插话与急停",
    interruptHint: "谁能打断谁，以及出问题时一键闭嘴。",
    status: "状态与排障",
    presets: "一键预设",
    save: "保存并立即生效",
    saving: "保存中…",
    unsaved: "项待保存",
    revert: "撤销未保存的改动",
    nothing: "没有需要保存的改动。",
    saved: "已保存并立即生效。",
    pausedTitle: "播报已急停：状态照常读取，但一句都不会投给猫娘（重启插件即恢复）。",
    dryRunTitle: "安全试跑已打开：只写日志，不出声。调参阶段建议先开着。",
    pause: "急停",
    resume: "恢复播报",
    test: "测试开口",
    testSaw: "已开口：面板测试，猫娘在线。",
    testSkipped: "试跑模式（dry_run）下不会真出声。",
    delta: "数据延迟",
    battle: "战斗",
    vehicle: "载具",
    lastSpoken: "最近一句",
    dataFile: "数据文件",
    staleAfter: "陈旧阈值（秒）",
    lastRead: "上次读盘",
    readError: "读取错误",
    recent: "最近决策（新 → 旧）",
    recentEmpty: "还没有决策记录。开一局、或点一下「测试开口」。",
    notReady: "面板数据还没就绪：先确认插件已启动，然后点刷新。",
    modOk: "数据已连接",
    modStale: "数据陈旧",
    inBattle: "战斗中",
    outBattle: "不在战斗",
    dead: "已阵亡",
    pausedBadge: "已急停",
    liveBadge: "播报中",
    refresh: "刷新",
    presetQuiet: "安静",
    presetNormal: "标准",
    presetTalkative: "话多",
  },
  en: {
    subtitle: "Speech settings and diagnostics",
    speech: "How much to talk",
    speechHint: "Fine-tune how talkative the copilot is, then press Save.",
    interrupt: "Interruption and emergency stop",
    interruptHint: "Who may cut in, and the one-click silence switch.",
    status: "Status and diagnostics",
    presets: "Presets",
    save: "Save and apply now",
    saving: "Saving…",
    unsaved: "pending",
    revert: "Discard unsaved changes",
    nothing: "Nothing to save.",
    saved: "Saved and applied immediately.",
    pausedTitle: "Speech is paused: state keeps polling, but nothing reaches the character (restart restores it).",
    dryRunTitle: "Dry run is on: log only, no audio. Keep it on while tuning.",
    pause: "Pause speech",
    resume: "Resume speech",
    test: "Test speech",
    testSaw: "Spoken: panel test, online.",
    testSkipped: "Dry run is on, so nothing was spoken.",
    delta: "Data age",
    battle: "Battle",
    vehicle: "Vehicle",
    lastSpoken: "Last line",
    dataFile: "Data file",
    staleAfter: "Stale after (s)",
    lastRead: "Last read",
    readError: "Read error",
    recent: "Recent decisions (newest first)",
    recentEmpty: "No decisions yet. Play a battle, or press Test speech.",
    notReady: "Panel data is not ready yet: make sure the plugin is running, then refresh.",
    modOk: "Data connected",
    modStale: "Data stale",
    inBattle: "In battle",
    outBattle: "Not in battle",
    dead: "Destroyed",
    pausedBadge: "Paused",
    liveBadge: "Speaking",
    refresh: "Refresh",
    presetQuiet: "Quiet",
    presetNormal: "Normal",
    presetTalkative: "Talkative",
  },
}

function pickLabel(item: SchemaItem, locale: PanelLocale): string {
  const primary = locale === "en" ? item.label_en : item.label
  return primary || item.label || item.key
}

function pickHelp(item: SchemaItem, locale: PanelLocale): string {
  return (locale === "en" ? item.help_en : item.help) || ""
}

function formatAge(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—"
  if (value < 10) return `${value.toFixed(1)}s`
  if (value < 120) return `${Math.round(value)}s`
  return `${Math.round(value / 60)}m`
}

function formatClock(ts: number | null | undefined): string {
  if (!ts) return "--:--:--"
  try {
    return new Date(ts * 1000).toLocaleTimeString()
  } catch {
    return "--:--:--"
  }
}

/**
 * v2.59：决策行。`reason_text` 是 Python 侧给的「中文短语（原始键）」，
 * 未收录的键 Python 会原样回传，所以这里直接显示即可，前端不猜。
 */
function formatDecision(item: Decision): string {
  const reason = item.reason_text || item.reason || ""
  return (
    `${formatClock(item.ts)} · ${item.event_id || "-"} · ${item.level || "-"} · ${item.decision || "-"}` +
    `${reason ? " · " + reason : ""}${item.text ? " · " + item.text : ""}`
  )
}

export type PanelProps = PluginSurfaceProps & { entryLocale?: PanelLocale }

export function PanelBase(props: PanelProps) {
  const hostLocale = (props.locale || "").toLowerCase()
  const locale: PanelLocale = props.entryLocale || (hostLocale.startsWith("en") ? "en" : "zh")
  const copy = COPY[locale]
  const toast = useToast()
  const state = (props.state || {}) as PanelState
  const schema = state.schema || []
  const settings = state.settings || {}
  const status = state.status || {}
  const presets = state.presets || {}
  const [pending, setPending] = useState<Record<string, any>>({})
  const [busy, setBusy] = useState(false)

  const dirtyKeys = Object.keys(pending)
  const paused = !!status.paused
  const dryRun = !!status.dry_run
  const mod = status.mod || {}
  const battle = status.battle || {}
  const lastSpoken = status.last_spoken || null
  const recent = status.recent || []
  // v2.59：`last_spoken.text` / `recent[].text` 是 Python 侧（`panel.display_text`）消毒过的
  // **展示副本**，`{MASTER_NAME}` 不会出现在这里；前端也不许自己拼回去 —— 播报原文另有通道。

  function valueOf(key: string): any {
    return key in pending ? pending[key] : settings[key]
  }

  function setValue(key: string, value: any) {
    setPending({ ...pending, [key]: value })
  }

  async function callAction(actionId: string, args: Record<string, any>) {
    return props.api.call(actionId, args || {})
  }

  async function save() {
    if (!dirtyKeys.length) {
      toast.info(copy.nothing)
      return
    }
    setBusy(true)
    try {
      await callAction("update_config", { updates: { ...pending } })
      setPending({})
      await props.api.refresh()
      toast.success(copy.saved)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  async function applyPreset(name: string) {
    const values = presets[name]
    if (!values) return
    setBusy(true)
    try {
      await callAction("update_config", { updates: { ...values } })
      setPending({})
      await props.api.refresh()
      toast.success(copy.saved)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  async function togglePause() {
    setBusy(true)
    try {
      await callAction(paused ? "resume_speech" : "pause_speech", {})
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
      const result: any = await callAction("test_say", {})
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

  function renderControl(item: SchemaItem) {
    const value = valueOf(item.key)
    if (item.kind === "bool") {
      return (
        <Switch
          checked={!!value}
          label={pickLabel(item, locale)}
          disabled={busy}
          onChange={(next: boolean) => setValue(item.key, next)}
        />
      )
    }
    if (item.kind === "enum") {
      const options = (item.options || []).map((option) => ({
        value: option.value,
        label: (locale === "en" ? option.label_en : option.label) || option.value,
      }))
      return (
        <SegmentedControl
          value={value}
          options={options}
          disabled={busy}
          onChange={(next: any) => setValue(item.key, next)}
        />
      )
    }
    if (item.kind === "slider") {
      return (
        <Slider
          value={Number(value)}
          min={item.min}
          max={item.max}
          step={item.step}
          showValue
          disabled={busy}
          onChange={(next: number) => setValue(item.key, next)}
        />
      )
    }
    return (
      <NumberInput
        value={Number(value)}
        min={item.min}
        max={item.max}
        step={item.step}
        disabled={busy}
        onChange={(next: any) => setValue(item.key, next === "" ? 0 : Number(next))}
      />
    )
  }

  function renderGroup(group: string, title: string, hint: string) {
    const items = schema.filter((item) => (item.group || "speech") === group)
    if (!items.length) return null
    return (
      <Card title={title}>
        <Stack>
          <Text>{hint}</Text>
          {items.map((item) =>
            item.kind === "bool" ? (
              <Field key={item.key} help={pickHelp(item, locale)}>
                {renderControl(item)}
              </Field>
            ) : (
              <Field key={item.key} label={pickLabel(item, locale)} help={pickHelp(item, locale)}>
                {renderControl(item)}
              </Field>
            ),
          )}
        </Stack>
      </Card>
    )
  }

  if (!schema.length) {
    return (
      <Page title="World of Tanks Copilot">
        <Alert tone="warning">{copy.notReady}</Alert>
      </Page>
    )
  }

  const battleText = battle.in_battle ? copy.inBattle : copy.outBattle
  const battleValue = battle.dead ? `${battleText} / ${copy.dead}` : battleText

  return (
    <Page title="World of Tanks Copilot" subtitle={copy.subtitle}>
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

        <Card title={copy.presets}>
          <Stack>
            <Grid cols={3}>
              <Button disabled={busy} onClick={() => applyPreset("quiet")}>
                {copy.presetQuiet}
              </Button>
              <Button disabled={busy} onClick={() => applyPreset("normal")}>
                {copy.presetNormal}
              </Button>
              <Button disabled={busy} onClick={() => applyPreset("talkative")}>
                {copy.presetTalkative}
              </Button>
            </Grid>
            {dirtyKeys.length ? (
              <Text>{`${dirtyKeys.length} ${copy.unsaved}`}</Text>
            ) : null}
            <Grid cols={2}>
              <Button tone="success" disabled={busy || !dirtyKeys.length} onClick={save}>
                {busy ? copy.saving : copy.save}
              </Button>
              <Button disabled={busy || !dirtyKeys.length} onClick={() => { setPending({}) }}>
                {copy.revert}
              </Button>
            </Grid>
          </Stack>
        </Card>

        {renderGroup("speech", copy.speech, copy.speechHint)}

        {renderGroup("interrupt", copy.interrupt, copy.interruptHint)}

        <Card title={copy.status}>
          <Stack>
            <Grid cols={4}>
              <StatCard label={copy.delta} value={formatAge(mod.data_age_s)} />
              <StatCard label={copy.battle} value={battleValue} />
              <StatCard label={copy.vehicle} value={battle.vehicle || "—"} />
              <StatCard label={copy.lastSpoken} value={lastSpoken && lastSpoken.text ? lastSpoken.text : "—"} />
            </Grid>
            <KeyValue
              items={[
                { key: "state_path", label: copy.dataFile, value: mod.state_path || "—" },
                { key: "stale_after_s", label: copy.staleAfter, value: mod.stale_after_s ?? "—" },
                { key: "last_read_age_s", label: copy.lastRead, value: formatAge(mod.last_read_age_s) },
                { key: "error", label: copy.readError, value: mod.error || "—" },
              ]}
            />
          </Stack>
        </Card>

        <Card title={copy.recent}>
          <Stack>
            {recent.length ? (
              recent.map((item: Decision, index: number) => (
                <Text key={index}>{formatDecision(item)}</Text>
              ))
            ) : (
              <Text>{copy.recentEmpty}</Text>
            )}
          </Stack>
        </Card>
      </Stack>
    </Page>
  )
}
