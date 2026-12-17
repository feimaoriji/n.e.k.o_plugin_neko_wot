/**
 * neko_wot —— 「配置」页的 schema 驱动表单（v2.77 从 ``ui/panelCore.tsx`` 搬来）。
 *
 * 仍然**只按 Python 给的 schema 渲染**（``panel.py::schema_payload()``）：这里不写死
 * 任何一个配置键，想加一个可调项只改 ``panel.py``。写回也只有一条路——
 * ``update_config`` 动作（白名单 + 落盘 + 就地热应用，⛔ 不重建 Arbiter）。
 *
 * 权限上没有变化：面板仍然声明 ``config:write`` / ``action:call``；
 * ``props.config`` 那份只读快照不用（数据以 context 的 ``settings`` 为准）。
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"
import {
  Alert,
  Button,
  Card,
  Field,
  Grid,
  NumberInput,
  SegmentedControl,
  Slider,
  Stack,
  Switch,
  Text,
  useToast,
  useState,
} from "@neko/plugin-ui"

import { COPY } from "./copy"
import { pickHelp, pickLabel, pickLocale, pickOptionLabel } from "./locale"
import type { ConfigState, SchemaItem } from "./types"

export function ConfigForm(props: PluginSurfaceProps<ConfigState>) {
  const locale = pickLocale(props)
  const copy = COPY[locale].config
  const toast = useToast()
  const state = props.state || {}
  const schema = state.schema || []
  const settings = state.settings || {}
  const presets = state.presets || {}
  const [pending, setPending] = useState<Record<string, any>>({})
  const [busy, setBusy] = useState(false)

  const dirtyKeys = Object.keys(pending)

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
        label: pickOptionLabel(option, locale),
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
    return <Alert tone="warning">{copy.notReady}</Alert>
  }

  return (
    <Stack>
      <Text>{copy.hint}</Text>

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
          {dirtyKeys.length ? <Text>{`${dirtyKeys.length} ${copy.unsaved}`}</Text> : null}
          <Grid cols={2}>
            <Button tone="success" disabled={busy || !dirtyKeys.length} onClick={save}>
              {busy ? copy.saving : copy.save}
            </Button>
            <Button
              disabled={busy || !dirtyKeys.length}
              onClick={() => {
                setPending({})
              }}
            >
              {copy.revert}
            </Button>
          </Grid>
        </Stack>
      </Card>

      {renderGroup("speech", copy.speech, copy.speechHint)}

      {renderGroup("interrupt", copy.interrupt, copy.interruptHint)}

      {renderGroup("mod", copy.mod, copy.modHint)}
    </Stack>
  )
}
