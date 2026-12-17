/**
 * neko_wot —— 「mod 安装」页的整块体检卡（v2.77 从 ``ui/panel.tsx`` 原样搬来）。
 *
 * 数据来自 ``probe_mod`` 动作（判据全在 ``mod_probe.py``，本文件不自己算状态）；
 * 「填入游戏目录」走 ``set_game_dir`` 动作（只写配置，不碰游戏目录本身）。
 * 复制统一走 ``./clipboard``（v2.80：宿主 iframe 里直接调浏览器的剪贴板 API 会被
 * 权限策略拒）：⛔ 不调任何系统 API、不打开资源管理器、不写游戏目录。
 *
 * v2.78（真机缺陷修复）：
 *
 * * 宿主 action 返回的是 ``{plugin_id, action_id, result}`` 信封，体检结果在 ``result`` 里
 *   —— 统一用 ``./action_result::unwrapProbe`` 拆包（裸对象 / ``{value}`` 也认）；
 * * ``probe`` 现在带 ``config_game_dir``（配置里手填的目录）与 ``config_source``
 *   （``config`` / ``config-invalid`` / ``registry`` / ``common`` / 空），输入框按它回显已保存的路径；
 *   没配过但自动找到了时，用 placeholder 显示找到的目录。
 *
 * v2.79（保存错目录不再静默）：
 *
 * * 后端在保存前就校验目录（``set_game_dir`` 无效时回 ``Err``）——这里只负责把**原文**
 *   显示出来（常驻 danger Alert + toast），不做二次判断；
 * * 历史脏配置由后端标成 ``config_game_dir_valid === false``：顶部弹一条 warning，
 *   明说"配置无效、已回退自动查找（实际用的目录）"。
 *
 * v2.80（可移植的自动发现）：``config_source`` 多了 ``launcher``（启动器 preferences.xml）
 * 与 ``scan``（盘符剪枝扫描）两个码，这里只多查两条文案；**具体是哪个配置文件 / 扫描命中
 * 了哪里**由后端写进 ``notes``，本文件不解析、不猜。
 *
 * v2.80 追加（多候选让玩家选）：``probe.candidates.length > 1`` 时显示下拉（每项 =
 * 路径 + 来源 + 客户端版本），默认选中后端采用的 ``game_root``；点「使用这个目录」走
 * 现有 ``set_game_dir`` 动作落盘，成功后再 ``probe_mod`` 重新体检。⛔ 不新增 action、
 * 不自己猜哪个目录对（默认值完全由后端按来源优先级给出）。
 *
 * v2.80 复制修复：宿主是 iframe，浏览器剪贴板 API 会被权限策略拒绝。复制统一走
 * ``./clipboard``：宿主 ``useClipboard().write()`` 优先 → ``document.execCommand('copy')``
 * 兜底 → 再失败弹 Modal 展示可选中文本，让玩家手动 Ctrl+C（说明是浏览器限制，不是插件坏了）。
 *
 * 阶段 2（0.1.1）一键安装 / 更新 / 卸载：
 *
 * * 打开本页时**自动查一次**最新版（``check_mod_update {auto:true}``；``mod_auto_check=false``
 *   时后端一个请求都不发，返回 ``skipped`` —— 本文件只显示一行说明，**不自己判断配置**）；
 * * 有新版 → 顶部「发现新版 vX」+「更新」；没装过 → 「安装 mod」；已装且最新 → 「重新安装」；
 * * 安装 / 更新**每次都弹确认框**：来源、版本、目标目录、将写入的文件数、下载大小 ——
 *   确认后才发 ``install_mod {confirm:true}``（后端还会再查一次 ``confirm``）；
 * * 进度：``Progress`` 不确定态 + 一句"下载 → 校验 → 写入"的说明（三步在同一个动作里做完，
 *   面板拿不到中间百分比 —— ⛔ 不编造进度条数值）；
 * * 卸载：确认框写明"只删插件自己的文件、不删目录"，成功后按后端回来的 ``probe`` 重画卡片；
 * * 失败一律显示**后端原话**（网络 / sha256 / 游戏在运行 / 权限 / 磁盘满），不自己翻译。
 */
import type { PluginSurfaceProps } from "@neko/plugin-ui"
import {
  Alert,
  Button,
  Card,
  Field,
  Grid,
  Inline,
  Input,
  KeyValue,
  Modal,
  Progress,
  Select,
  Stack,
  StatusBadge,
  Text,
  Textarea,
  useEffect,
  useClipboard,
  useToast,
  useState,
} from "@neko/plugin-ui"

import { unwrapActionResult, unwrapProbe } from "./action_result"
import { COPY } from "./copy"
import { copyTextToClipboard } from "./clipboard"
import { fillTemplate, formatBytes } from "./format"
import { pickLocale } from "./locale"
import type {
  InstallPayload,
  ModPageState,
  ProbeBadEntry,
  ProbeCandidate,
  ProbeResult,
  UninstallPayload,
  UpdateInfo,
} from "./types"

type ToneName = "primary" | "success" | "warning" | "danger" | "info" | "default"

/** 状态 → 语义色（hosted TSX 只许用 kit 的语义档，不写十六进制颜色）。 */
const STATUS_TONES: Record<string, ToneName> = {
  ok: "success",
  partial: "warning",
  outdated: "warning",
  missing: "danger",
  no_game: "default",
}

/** 三种确认框（空串 = 不显示）。 */
type DialogKind = "" | "install" | "uninstall"

/** 确认框里的一项：小标签一行 + 值一行；长路径在任意位置换行，避免横向溢出。 */
function ConfirmField(props: { label: string; value: string; breakAll?: boolean }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "2px", minWidth: 0, maxWidth: "100%" }}>
      <span style={{ fontSize: "12px", opacity: 0.72 }}>{props.label}</span>
      <span style={{ wordBreak: props.breakAll ? "break-all" : "normal", overflowWrap: "anywhere" }}>
        {props.value}
      </span>
    </div>
  )
}

/** 「复制安装步骤」的正文：路径与版本用**这次体检的真实值**，玩家直接照着做。 */
function installSteps(probe: ProbeResult | null, copy: (typeof COPY)["zh"]["mod"]): string {
  const root = probe && probe.game_root ? probe.game_root : copy.placeholderRoot
  const version = probe && probe.client_version ? probe.client_version : copy.placeholderVersion
  return [
    copy.stepsTitle,
    fillTemplate(copy.stepOpen, { root }),
    fillTemplate(copy.stepDir, { version }),
    copy.stepCopy,
    copy.stepRestart,
    copy.stepVerify,
  ].join("\n")
}

export function ModCard(props: PluginSurfaceProps<ModPageState>) {
  const locale = pickLocale(props)
  const copy = COPY[locale].mod
  const toast = useToast()
  const clipboard = useClipboard()
  const state = props.state || {}
  const contextDir = state.game_dir || ""
  const [probe, setProbe] = useState<ProbeResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [saveError, setSaveError] = useState("")
  const [dirDraft, setDirDraft] = useState("")
  const [dirDirty, setDirDirty] = useState(false)
  // 多候选下拉里当前选中的路径（默认 = 后端采用的 game_root；只有一个候选时不显示下拉）。
  const [choice, setChoice] = useState("")
  // 两种复制都失败时，把文本摆进 Modal 让玩家手动 Ctrl+C（空串 = 不显示）。
  const [manualCopy, setManualCopy] = useState("")
  // ---- 阶段 2：更新检查 / 安装 / 卸载 ----
  //: 最近一次「检查更新」的结论（``null`` = 还没查到；``skipped`` = 自动检查关着）。
  const [latest, setLatest] = useState<UpdateInfo | null>(null)
  //: 检查失败的原因（后端原话；自动检查失败只低调显示一行，不弹黄条）。
  const [checkError, setCheckError] = useState("")
  const [checking, setChecking] = useState(false)
  const [dialog, setDialog] = useState<DialogKind>("")
  const [installing, setInstalling] = useState(false)
  //: 安装 / 卸载失败的后端原话（常驻 Alert，和 toast 双保险）。
  const [opError, setOpError] = useState("")
  //: 安装 / 卸载成功的结论（含备份目录、删了几个文件）。
  const [notice, setNotice] = useState("")

  /**
   * 体检结果落地：顺手把「配置里手填的目录」回显到输入框。
   *
   * ``forceEcho`` 只在"刚保存完"用：那时输入框里的草稿就是刚写进配置的值，
   * 必须无条件回显（否则用户会以为没存上）。平时重检不覆盖用户正在编辑的草稿；
   * 体检失败（``next === null``）什么都不改 —— 不许凭"没数据"把输入框清空。
   */
  function applyProbe(next: ProbeResult | null, forceEcho: boolean) {
    setProbe(next)
    if (!next) return
    syncLatest(next)
    const list = next.candidates || []
    if (list.length > 1) {
      // 默认选中后端实际采用的那个；它一定在候选里。找不到就退第一个，绝不空着。
      const adopted = next.game_root || ""
      setChoice(list.some((item) => item.path === adopted) ? adopted : list[0].path)
    } else {
      setChoice("")
    }
    if (!forceEcho && dirDirty) return
    setDirDraft(next.config_game_dir ? next.config_game_dir : "")
  }

  /**
   * 把 ``probe`` 里的 ``latest`` / ``update_available`` 合进更新卡。
   *
   * 只在体检**带了** ``latest`` 时才动更新卡：``probe_mod`` 与自动检查是并行发的，
   * 先回来的那份体检可能早于检查结果（``latest === null``），那时**不许**把刚查到的
   * "有新版"抹掉。装完 mod 后后端会把刚用的那份 latest 带回来（带 ``has_update=false``），
   * 卸载后后端清空 latest —— 那条路在 ``runUninstall`` 里显式清掉更新卡。
   */
  function syncLatest(next: ProbeResult | null) {
    if (!next) return
    const meta = next.latest || null
    if (!meta) return
    setLatest({
      local: next.installed_version ?? null,
      remote: meta.version || null,
      has_update: !!next.update_available,
      channel: meta.channel,
      source: meta.channel,
      target: next.mods_dir || "",
      files: typeof meta.files === "number" ? meta.files : null,
      size: typeof meta.size === "number" ? meta.size : null,
      sha256: meta.sha256,
      url: meta.url,
    })
  }

  async function loadProbe(options?: { forceEcho?: boolean }) {
    setBusy(true)
    setError("")
    try {
      const raw = await props.api.call("probe_mod", {})
      // 宿主包了一层 {plugin_id, action_id, result}：不拆包的话状态永远「未检测」。
      applyProbe(unwrapProbe(raw), options?.forceEcho === true)
    } catch (failure) {
      // 老版本插件没有这个动作 / 面板没拿到 action:call 权限 → 只报一行，不让整页崩。
      applyProbe(null, options?.forceEcho === true)
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally {
      setBusy(false)
    }
  }

  /**
   * 查一次最新版：``auto=true`` 是"打开面板时自动查"（后端受 ``mod_auto_check`` 管），
   * ``auto=false`` 是用户主动点。返回收口后的结论；失败 / 被跳过返回 ``null``。
   */
  async function fetchUpdate(auto: boolean): Promise<UpdateInfo | null> {
    setChecking(true)
    setCheckError("")
    try {
      const raw = await props.api.call("check_mod_update", { auto })
      const result: any = unwrapActionResult(raw)
      if (!result || typeof result !== "object") throw new Error(copy.checkFailedPrefix)
      if (result.skipped === "auto_check_disabled") {
        // 自动检查关着 = 一个请求都没发；只在卡片上写一行，不算错误。
        setLatest({
          local: result.local ?? null,
          remote: null,
          has_update: false,
          channel: result.channel || "",
          auto_check: false,
          skipped: "auto_check_disabled",
        })
        return null
      }
      const info: UpdateInfo = {
        local: result.local ?? null,
        remote: result.remote ?? null,
        has_update: !!result.has_update,
        channel: result.channel || "",
        source: result.source || "",
        target: result.target || "",
        files: typeof result.files === "number" ? result.files : null,
        write_files: typeof result.write_files === "number" ? result.write_files : null,
        size: typeof result.size === "number" ? result.size : null,
        sha256: result.sha256 || "",
        url: result.url || "",
        auto_check: !!result.auto_check,
        checked_at: typeof result.checked_at === "number" ? result.checked_at : undefined,
      }
      setLatest(info)
      return info
    } catch (failure) {
      const message = failure instanceof Error ? failure.message : String(failure)
      // 自动检查失败**只低调写一行**（离线是常态，一打开面板就弹黄条太吵）；
      // 用户主动点的那次才 toast（他刚点完，需要反馈）。
      setCheckError(message)
      if (!auto) toast.error(`${copy.checkFailedPrefix}${message}`)
      return null
    } finally {
      setChecking(false)
    }
  }

  /**
   * 打开安装 / 更新确认框：**先重新查一次** —— 确认框里显示的版本、来源、目标目录、
   * 文件数必须和接下来 ``install_mod`` 真正要装的那一份一致（不拿旧结论蒙人）。
   */
  async function openInstallConfirm() {
    setOpError("")
    setNotice("")
    setBusy(true)
    try {
      const info = await fetchUpdate(false)
      if (info) setDialog("install")
    } finally {
      setBusy(false)
    }
  }

  function openUninstallConfirm() {
    setOpError("")
    setNotice("")
    setDialog("uninstall")
  }

  /** 确认框点「确认」：真正发 ``install_mod {confirm:true}``，用后端回来的 probe 重画卡片。 */
  async function runInstall() {
    setDialog("")
    setInstalling(true)
    setOpError("")
    setNotice("")
    setCheckError("")
    try {
      // P1-3：把确认框里**这一份** latest 的版本 / sha256 / 写入文件数一起带上。
      // 后端执行时会再查一次 latest.json，三个值任何一个变了就回 stale_confirm
      // （提示"版本已变化，请重新确认"）—— 结构上堵死"显示 A 装 B"。
      const raw = await props.api.call("install_mod", {
        confirm: true,
        expected_version: remoteVersion || "",
        expected_sha256: (latest && latest.sha256) || "",
        // 只回传**后端算好的** write_files（= manifest 文件数 + 1）；老后端没这个键就传 null，
        // 后端跳过文件数核对（不拿 latest.files 这种"少 1"的口径去撞车）。
        expected_files_n: latest && typeof latest.write_files === "number" ? latest.write_files : null,
      })
      const payload: any = unwrapActionResult(raw) as InstallPayload
      if (!payload || payload.installed !== true) {
        throw new Error(copy.installFailedPrefix)
      }
      applyProbe(payload.probe || null, false)
      const version = String(payload.version || "")
      const written = String(payload.files_n || 0)
      const backupDir = String(payload.backup_dir || "")
      setNotice(
        fillTemplate(backupDir ? copy.installDoneBackup : copy.installDone, {
          version,
          n: written,
          dir: backupDir,
        })
      )
      toast.success(fillTemplate(copy.installDone, { version, n: written }))
    } catch (failure) {
      // 后端 Err 里的原话就是可读原因（网络 / sha256 / 游戏在运行 / 权限 / 磁盘满 /
      // 版本已变化 / 备份目录）。确认框已经关掉了：让玩家看到原话再决定要不要重来。
      const message = failure instanceof Error ? failure.message : String(failure)
      setOpError(`${copy.installFailedPrefix}${message}`)
      toast.error(message)
    } finally {
      setInstalling(false)
    }
  }

  /** 确认框点「确认」：``uninstall_mod {confirm:true}`` —— 只删插件自己的文件。 */
  async function runUninstall() {
    setDialog("")
    setInstalling(true)
    setOpError("")
    setNotice("")
    setCheckError("")
    try {
      const raw = await props.api.call("uninstall_mod", { confirm: true })
      const payload: any = unwrapActionResult(raw) as UninstallPayload
      if (!payload || payload.uninstalled !== true) {
        throw new Error(copy.uninstallFailedPrefix)
      }
      applyProbe(payload.probe || null, false)
      // 卸载后本地没有 mod 了：更新卡必须清掉（后端也不再保存"最新版"结论）。
      setLatest(null)
      const removed = payload.removed || []
      const message = removed.length ? fillTemplate(copy.uninstallDone, { n: String(removed.length) }) : copy.uninstallNothing
      setNotice(message)
      toast.success(message)
    } catch (failure) {
      const message = failure instanceof Error ? failure.message : String(failure)
      setOpError(`${copy.uninstallFailedPrefix}${message}`)
      toast.error(message)
    } finally {
      setInstalling(false)
    }
  }

  async function copyText(text: string, done: string) {
    if (!text) {
      toast.warning(copy.nothingToCopy)
      return
    }
    // 宿主 iframe 里直接调浏览器剪贴板 API 会被权限策略拒：useClipboard 优先，
    // 再 execCommand 兜底；都失败才弹手动复制 Modal（见 ./clipboard）。
    const result = await copyTextToClipboard(text, clipboard, undefined)
    if (result.ok) {
      toast.success(done)
      return
    }
    if (result.manual) {
      setManualCopy(text)
      return
    }
    toast.error(copy.copyFailed)
  }

  /** 保存一个目录到配置（输入框「保存」与多候选「使用这个目录」共用这一条路）。 */
  async function saveGameDirPath(path: string) {
    setBusy(true)
    setSaveError("")
    try {
      await props.api.call("set_game_dir", { path })
      setDirDirty(false)
      toast.success(copy.savedDir)
      await loadProbe({ forceEcho: true })
    } catch (failure) {
      // v2.79：目录无效时后端回的是 ``Err``，这里必须让玩家看到**原文**
      // （「路径不存在」/「不像坦克世界安装目录：缺 version.xml / res_mods」）。
      // toast 会被后面的提示盖掉，所以再留一条常驻 Alert。
      const message = failure instanceof Error ? failure.message : String(failure)
      setSaveError(message)
      toast.error(message)
    } finally {
      setBusy(false)
    }
  }

  async function saveGameDir() {
    await saveGameDirPath(dirDraft)
  }

  /** 多候选下拉「使用这个目录」：复用 set_game_dir → 落盘 → 重新体检。 */
  async function useSelectedCandidate() {
    if (!choice) return
    await saveGameDirPath(choice)
  }

  function editDraft(next: string) {
    setDirDraft(next)
    setDirDirty(true)
    // 改了草稿就把上一次「保存失败」收掉：那句话说的是旧值，留着只会误导。
    setSaveError("")
  }

  useEffect(() => {
    void loadProbe()
    // 阶段 2：打开面板自动查一次最新版（只查不装）。后端读 mod_auto_check，
    // 关着就直接回 skipped —— 这里不自己判断配置，免得"面板以为开着、后端以为关着"。
    void fetchUpdate(true)
  }, [])

  const statusKey = (probe && probe.status) || ""
  const tone = STATUS_TONES[statusKey] || "default"
  const badgeLabel =
    statusKey === "ok"
      ? copy.statusOk
      : statusKey === "partial"
        ? copy.statusPartial
        : statusKey === "outdated"
          ? copy.statusOutdated
          : statusKey === "missing"
            ? copy.statusMissing
            : statusKey === "no_game"
              ? copy.statusNoGame
              : copy.statusUnknown
  const files = (probe && probe.files) || {}
  const manifest = (probe && probe.manifest) || {}
  const missing = files.missing || []
  const badEntries: ProbeBadEntry[] = manifest.bad || []
  const missingText =
    probe && probe.mods_dir
      ? fillTemplate(copy.missingSummary, {
          missing: String(missing.length),
          expected: String(files.expected_n || 0),
          present: String(files.present_n || 0),
        })
      : "—"
  const manifestText =
    probe && probe.mods_dir
      ? manifest.checked_n
        ? fillTemplate(copy.manifestSummary, {
            checked: `${manifest.checked_n}/${files.expected_n || 9}`,
            bad: String(badEntries.length),
          })
        : copy.manifestMissing
      : "—"
  const notes = (probe && probe.notes) || []

  // 「已保存的目录」：优先用这次体检的 config_game_dir（最新），context 那份只做首屏兜底。
  const savedDir = (probe && probe.config_game_dir) || contextDir
  // 来源码 → 面板文案（码是协议值，标签只在这里；后端 notes 里还有更细的出处）。
  const sourceLabels: Record<string, string> = {
    config: copy.sourceConfig,
    "config-invalid": copy.sourceConfigInvalid,
    launcher: copy.sourceLauncher,
    registry: copy.sourceRegistry,
    scan: copy.sourceScan,
    common: copy.sourceCommon,
  }
  const sourceKey = (probe && probe.config_source) || ""
  const sourceLabel = sourceLabels[sourceKey] || ""
  // v2.80 追加：多候选时让玩家选（每项显示 路径 + 来源 + 客户端版本；默认 = 后端采用的那个）。
  const candidates: ProbeCandidate[] = (probe && probe.candidates) || []
  const showCandidatePicker = candidates.length > 1
  const adoptedPath = (probe && probe.game_root) || ""
  const candidateOptions = candidates.map((item) => {
    const source = sourceLabels[item.source] || item.source || "—"
    const version = item.client_version || copy.versionUnknown
    return { value: item.path, label: `${item.path} · ${source} · ${version}` }
  })
  const configuredText = savedDir || (sourceLabel ? fillTemplate(copy.autoFoundFrom, { source: sourceLabel }) : copy.autoDiscovery)
  // 没配过但自动找到了 → 用找到的路径当占位提示，玩家一眼知道"它看的是哪"。
  const dirPlaceholder =
    probe && !probe.config_game_dir && probe.game_root ? probe.game_root : copy.dirPlaceholder
  // v2.79：配置目录**非空且明确无效** → 「已回退自动查找」的 warning（历史脏配置也逃不掉）。
  // 空串是合法的「自动查找」；老版本后端没有这个键（undefined），同样不报警。
  const invalidConfiguredDir =
    !!probe && probe.config_game_dir_valid === false && !!probe.config_game_dir

  // ---- 阶段 2：更新 / 安装 / 卸载的展示态 ----
  //: 配置里选的渠道码 → 显示名；``source`` 是这次实际用上的源。
  function updateSourceLabel(code?: string): string {
    if (code === "gitee") return copy.sourceGitee
    if (code === "github") return copy.sourceGithub
    return copy.sourceUnknown
  }
  const installedVersion = (probe && probe.installed_version) || ""
  const remoteVersion = (latest && latest.remote) || ""
  const hasUpdate = !!(latest && latest.has_update && remoteVersion)
  const autoCheckOff = !!(latest && latest.skipped === "auto_check_disabled")
  const modsDir = (latest && latest.target) || (probe && probe.mods_dir) || ""
  // 游戏进程三态（后端 probe_mod 带回）：true 在跑 / false 确认没跑 / null 查不出来。
  // 老后端没有这个键（undefined）按"不知道 = 不拦"处理；true / null 都禁用写盘入口。
  const gameRunning = probe ? probe.game_running : undefined
  const gameBlocked = gameRunning === true || gameRunning === null
  const gameBlockedHint =
    gameRunning === true ? copy.gameDisableHintRunning : gameRunning === null ? copy.gameDisableHintUnknown : ""
  const canInstall = !!(probe && probe.mods_dir) && !busy && !checking && !installing && !gameBlocked
  const installLabel =
    hasUpdate && remoteVersion
      ? fillTemplate(copy.updateTo, { version: remoteVersion })
      : installedVersion
        ? copy.reinstallLabel
        : copy.installLabel
  // 确认框里的"将写入文件数"用后端算好的 write_files（manifest 列出的 + manifest 自己）；
  // 老后端没有这个键时退回 latest.files（至少不是空）。
  const confirmFilesValue =
    latest && typeof latest.write_files === "number"
      ? latest.write_files
      : latest && typeof latest.files === "number"
        ? latest.files
        : null
  const confirmFilesText = confirmFilesValue === null ? "—" : String(confirmFilesValue)
  const confirmSizeText = formatBytes(latest && latest.size ? latest.size : null)

  return (
    <Card title={copy.cardTitle}>
      <Stack>
        <Inline gap={8} align="center">
          <StatusBadge tone={tone} label={badgeLabel} />
          <Button disabled={busy || installing} onClick={() => loadProbe()}>
            {copy.reprobe}
          </Button>
        </Inline>
        <Text>{copy.badgeHint}</Text>
        {busy ? <Text>{copy.scanningHint}</Text> : null}
        {checking ? <Text>{copy.checking}</Text> : null}
        {gameRunning === true ? <Alert tone="warning">{copy.gameRunningWarning}</Alert> : null}
        {gameRunning === null ? <Alert tone="warning">{copy.gameRunningUnknownWarning}</Alert> : null}

        {hasUpdate ? (
          <Alert tone="info">
            <Inline gap={8} align="center">
              <Text>
                {latest && latest.local
                  ? fillTemplate(copy.updateAvailable, { remote: remoteVersion, local: latest.local })
                  : fillTemplate(copy.updateAvailableNoLocal, { remote: remoteVersion })}
              </Text>
              <Button tone="success" disabled={!canInstall} onClick={openInstallConfirm}>
                {copy.updateNow}
              </Button>
            </Inline>
          </Alert>
        ) : null}
        {autoCheckOff ? <Text>{copy.autoCheckOff}</Text> : null}
        {checkError && !checking ? (
          <Text>{`${copy.checkFailedPrefix}${checkError}`}</Text>
        ) : null}

        {installing ? (
          <Stack>
            <Progress indeterminate label={copy.installing} />
            <Text>{copy.installingHint}</Text>
          </Stack>
        ) : null}
        {opError ? <Alert tone="danger">{opError}</Alert> : null}
        {notice ? <Alert tone="success">{notice}</Alert> : null}

        {invalidConfiguredDir ? (
          <Alert tone="warning">
            {fillTemplate(copy.invalidConfiguredDir, {
              reason: (probe && probe.config_game_dir_error) || copy.invalidConfiguredDirUnknownReason,
              root: (probe && probe.game_root) || copy.invalidConfiguredDirNotFound,
            })}
          </Alert>
        ) : null}
        {saveError ? <Alert tone="danger">{`${copy.saveFailedPrefix}${saveError}`}</Alert> : null}
        {error ? <Alert tone="danger">{`${copy.errorPrefix}${error}`}</Alert> : null}
        {probe && probe.status === "no_game" ? <Alert tone="warning">{copy.noGameGuide}</Alert> : null}

        <KeyValue
          items={[
            { key: "game_root", label: copy.gameRoot, value: (probe && probe.game_root) || "—" },
            { key: "configured_dir", label: copy.configuredDir, value: configuredText },
            {
              key: "client_version",
              label: copy.clientVersion,
              value: (probe && probe.client_version) || "—",
            },
            { key: "mods_dir", label: copy.modsDir, value: (probe && probe.mods_dir) || "—" },
            {
              key: "installed_version",
              label: copy.installedVersion,
              value: (probe && probe.installed_version) || "—",
            },
            {
              key: "remote_version",
              label: copy.latestVersion,
              value: remoteVersion ? `v${remoteVersion}` : "—",
            },
            {
              key: "update_source",
              label: copy.sourceLabel,
              value: latest && (latest.source || latest.channel) ? updateSourceLabel(latest.source || latest.channel) : "—",
            },
            { key: "missing_files", label: copy.missingFiles, value: missingText },
            { key: "manifest", label: copy.manifestCheck, value: manifestText },
          ]}
        />

        <Grid cols={3}>
          <Button disabled={!canInstall} onClick={openInstallConfirm}>
            {installLabel}
          </Button>
          <Button
            tone="danger"
            disabled={!installedVersion || busy || checking || installing || gameBlocked}
            onClick={openUninstallConfirm}
          >
            {copy.uninstallLabel}
          </Button>
          <Button
            disabled={busy || checking || installing}
            onClick={() => {
              void fetchUpdate(false)
            }}
          >
            {copy.checkNow}
          </Button>
        </Grid>
        {gameBlocked ? <Text>{gameBlockedHint}</Text> : null}
        {probe && !probe.mods_dir ? <Text>{copy.installNeedGame}</Text> : null}

        {showCandidatePicker ? (
          <Stack>
            <Field label={copy.candidatesLabel} help={copy.candidatesHelp}>
              <Select
                value={choice}
                options={candidateOptions}
                disabled={busy}
                onChange={(next: any) => setChoice(String(next))}
              />
            </Field>
            <Button
              tone="success"
              disabled={busy || !choice || choice === adoptedPath}
              onClick={useSelectedCandidate}
            >
              {copy.useCandidate}
            </Button>
          </Stack>
        ) : null}

        {notes.map((note: string, index: number) => (
          <Text key={index}>{note}</Text>
        ))}

        <Grid cols={2}>
          <Button
            disabled={busy || !(probe && probe.mods_dir)}
            onClick={() => copyText((probe && probe.mods_dir) || "", copy.copiedModsPath)}
          >
            {copy.copyModsPath}
          </Button>
          <Button disabled={busy} onClick={() => copyText(installSteps(probe, copy), copy.copiedSteps)}>
            {copy.copySteps}
          </Button>
        </Grid>

        <Field label={copy.dirLabel} help={copy.dirHelp}>
          <Input
            value={dirDraft}
            placeholder={dirPlaceholder}
            disabled={busy}
            onChange={(next: string) => editDraft(next)}
          />
        </Field>
        <Button disabled={busy} onClick={saveGameDir}>
          {copy.saveDir}
        </Button>
      </Stack>

      {/* 安装 / 更新确认框：来源、版本、目标目录、文件数、大小 —— 玩家点「确认」才动手。 */}
      <Modal
        open={dialog === "install"}
        title={copy.confirmInstallTitle}
        size="lg"
        lockScroll={false}
        onClose={() => setDialog("")}
        footer={
          <Inline gap={8}>
            <Button disabled={installing} onClick={() => { setDialog("") }}>
              {copy.cancel}
            </Button>
            <Button tone="success" disabled={installing} onClick={runInstall}>
              {copy.confirmOk}
            </Button>
          </Inline>
        }
      >
        <Stack>
          <Alert tone="warning">{copy.confirmInstallHint}</Alert>
          <Stack gap={10}>
            <ConfirmField
              label={copy.confirmSource}
              value={updateSourceLabel((latest && (latest.source || latest.channel)) || "")}
            />
            <ConfirmField label={copy.confirmVersion} value={remoteVersion ? `v${remoteVersion}` : "—"} />
            <ConfirmField label={copy.confirmTarget} value={modsDir || "—"} breakAll />
            <ConfirmField label={copy.confirmFiles} value={confirmFilesText} />
            <ConfirmField label={copy.confirmSize} value={confirmSizeText} />
          </Stack>
        </Stack>
      </Modal>

      {/* 卸载确认框：说清"只删插件自己的文件、不删目录"。 */}
      <Modal
        open={dialog === "uninstall"}
        title={copy.confirmUninstallTitle}
        size="lg"
        lockScroll={false}
        onClose={() => setDialog("")}
        footer={
          <Inline gap={8}>
            <Button disabled={installing} onClick={() => { setDialog("") }}>
              {copy.cancel}
            </Button>
            <Button tone="danger" disabled={installing} onClick={runUninstall}>
              {copy.confirmOk}
            </Button>
          </Inline>
        }
      >
        <Stack>
          <Alert tone="danger">{copy.confirmUninstallHint}</Alert>
          <Stack gap={10}>
            <ConfirmField label={copy.confirmVersion} value={installedVersion ? `v${installedVersion}` : "—"} />
            <ConfirmField label={copy.confirmTarget} value={(probe && probe.mods_dir) || "—"} breakAll />
          </Stack>
        </Stack>
      </Modal>

      <Modal
        open={!!manualCopy}
        title={copy.manualCopyTitle}
        onClose={() => setManualCopy("")}
        footer={<Button onClick={() => { setManualCopy("") }}>{copy.manualCopyClose}</Button>}
      >
        <Stack>
          <Alert tone="warning">{copy.manualCopyHint}</Alert>
          <Textarea value={manualCopy} onChange={() => {}} />
        </Stack>
      </Modal>
    </Card>
  )
}
