/**
 * neko_wot —— N.E.K.O 面板（Hosted UI）的**共用类型**（v2.77 拆页时抽出）。
 *
 * 这里的形状全部来自 Python 侧：``panel.py`` 给 schema / presets，
 * ``__init__.py::_ui_status`` 给 status，``@ui.context`` 给每页的 state。
 * ⛔ 前端只按这些字段渲染，不自己算状态、不自己拼播报原文。
 *
 * 拆页之后一页一个 context（见 ``plugin.toml`` 的 ``context = "..."``）：
 * ``main`` → ``dashboard`` / ``mod`` → ``mod_install`` /
 * ``config`` → ``config_form`` / ``logs`` → ``decision_log``。
 */

/** 面板语言：插件只维护 zh / en 两套文案（``zh-*`` 走中文，其余走英文）。 */
export type PanelLocale = "zh" | "en"

/** ``panel.py::schema_payload()`` 里一个选项的形状。 */
export type SchemaOption = {
  value: string
  label?: string
  label_en?: string
}

/** ``panel.py::SCHEMA`` 里一项的形状（前端只按 kind 渲染，不写死任何配置键）。 */
export type SchemaItem = {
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

/** 「最近决策」一行：``reason`` 是原始键，``reason_text`` 是 Python 给的中文展示副本。 */
export type Decision = {
  ts?: number
  event_id?: string
  level?: string
  decision?: string
  reason?: string
  reason_text?: string
  text?: string
}

/** 「最近一句」：``text`` 由 Python 消毒（``{MASTER_NAME}`` 不会出现在这里）。 */
export type SpokenLine = {
  ts?: number
  level?: string
  event_id?: string
  text?: string
}

/** ``_ui_status()["mod"]``：数据文件那一侧的状态。 */
export type ModStatus = {
  state_path?: string
  last_read_age_s?: number | null
  data_age_s?: number | null
  stale?: boolean
  stale_after_s?: number
  error?: string | null
}

/** ``_ui_status()["battle"]``：战斗那一侧的状态。 */
export type BattleStatus = {
  in_battle?: boolean
  dead?: boolean
  vehicle?: string | null
}

/** ``_ui_status()`` 的完整形状（总览页读它）。 */
export type PanelStatus = {
  mod?: ModStatus
  battle?: BattleStatus
  paused?: boolean
  dry_run?: boolean
  last_spoken?: SpokenLine | null
  recent?: Decision[]
}

/** 配置页 / ``get_config`` 的 payload（``settings`` 只含 ``PANEL_KEYS`` 白名单键）。 */
export type ConfigState = {
  settings?: Record<string, any>
  defaults?: Record<string, any>
  presets?: Record<string, Record<string, any>>
  schema?: SchemaItem[]
}

/** 总览页的 state：dashboard context = 配置快照 + status。 */
export type OverviewState = ConfigState & {
  status?: PanelStatus
}

/** 日志页的 state：decision_log context 只给这两样。 */
export type LogsState = {
  recent?: Decision[]
  last_spoken?: SpokenLine | null
}

/** mod 页的 state：``game_dir`` 是配置里手填的目录（空串 = 自动查找）。 */
export type ModPageState = {
  game_dir?: string
}

/** ``mod_probe`` 里 ``manifest.bad[]`` 的一项。 */
export type ProbeBadEntry = {
  name?: string
  reason?: string
}

/** ``mod_probe`` 里 ``candidates[]`` 的一项（v2.80 追加：多候选让玩家选）。 */
export type ProbeCandidate = {
  path: string
  /** 来源码：``config`` / ``launcher`` / ``registry`` / ``scan`` / ``common`` / ``""``。 */
  source: string
  /** 这个候选目录的客户端版本（读不到就是 ``null``）。 */
  client_version?: string | null
}

/**
 * ``check_mod_update`` / ``probe_mod.latest`` 里的「最新版」信息（阶段 2）。
 *
 * ``version`` / ``sha256`` / ``size`` / ``url`` 来自发布源的 ``latest.json``；
 * ``files`` 是 manifest 会写多少个文件（``latest.json`` 的 ``files``，可能没有）。
 */
export type ModLatest = {
  version?: string
  sha256?: string
  size?: number
  url?: string
  /** 这次实际用上的源：``gitee`` / ``github``。 */
  channel?: string
  /** 将写入的文件数（发布包 ``files``;没有就是 ``null``）。 */
  files?: number | null
  notes?: string
  published_at?: string
}

/**
 * ``check_mod_update`` 的返回体（面板确认框显示的就是这五个字段）。
 *
 * ``channel`` = 配置里选的渠道码（``auto`` / ``gitee`` / ``github``）；
 * ``source`` = **这次实际用上**的源（``auto`` 时显示"来源：Gitee"）。
 */
export type UpdateInfo = {
  local?: string | null
  remote?: string | null
  has_update?: boolean
  channel?: string
  source?: string
  target?: string
  files?: number | null
  /** 真正写进游戏目录的文件数（manifest 列出的 + manifest 自己；不知道就是 ``null``）。 */
  write_files?: number | null
  size?: number | null
  sha256?: string
  url?: string
  auto_check?: boolean
  checked_at?: number
  /** ``auto_check_disabled`` = 打开面板自动检查关着，一个请求都没发。 */
  skipped?: string
}

/** ``install_mod`` 的返回体（阶段 2；``probe`` 是装完重新体检的结果）。 */
export type InstallPayload = {
  installed?: boolean
  version?: string
  channel?: string
  target?: string
  files_n?: number
  backed_up?: string[]
  backup_dir?: string
  probe?: ProbeResult
}

/** ``uninstall_mod`` 的返回体。 */
export type UninstallPayload = {
  uninstalled?: boolean
  target?: string
  version?: string | null
  removed?: string[]
  missing?: string[]
  notes?: string[]
  probe?: ProbeResult
}

/**
 * ``probe_mod`` 动作的返回体（形状由 ``mod_probe._payload`` 定死，键集恒定）。
 *
 * ⚠️ 面板拿到的**不是**它本身：宿主把它包在 ``{plugin_id, action_id, result}`` 里，
 * 要先过 ``shared/action_result.ts::unwrapProbe``（v2.78 真机缺陷）。
 */
export type ProbeResult = {
  status?: string
  game_root?: string | null
  client_version?: string | null
  mods_dir?: string | null
  installed_version?: string | null
  files?: { expected_n?: number; present_n?: number; missing?: string[] }
  manifest?: { checked_n?: number; bad?: ProbeBadEntry[]; missing?: string[] }
  /** 配置里手填的游戏目录（``""`` = 没配 / 走自动查找）。 */
  config_game_dir?: string
  /**
   * 这个配置目录**像不像**游戏根（v2.79）。空串也算 ``true``（清空是合法操作）；
   * 只有"非空且明确不像"才是 ``false``，那时顶部要弹 warning。
   */
  config_game_dir_valid?: boolean
  /** ``config_game_dir_valid === false`` 时的原因；合法 / 空串时是空串。 */
  config_game_dir_error?: string
  /** 这次找到的目录来自哪儿：``config`` / ``config-invalid`` / ``launcher`` / ``registry`` / ``scan`` / ``common`` / ``""``。 */
  config_source?: string
  /**
   * 本次发现到的全部有效目录（v2.80 追加）。按来源优先级排序、最多 10 个；
   * ``game_root`` 是其中**实际采用**的那个。多于一个时面板要渲染下拉让玩家选。
   */
  candidates?: ProbeCandidate[]
  /** 扫描段这次是不是被 ``auto_scan=false`` 关掉了（原因在 notes 里）。 */
  scan_skipped?: boolean
  /** 扫描段这次是不是超时了（notes 里会写已扫多少个目录）。 */
  scan_timed_out?: boolean
  /**
   * 阶段 2：最近一次「检查更新」的结果（``null`` = 这次启动还没查过，
   * **不是**"没有新版"）。只从插件内存里取，体检这条路上不联网。
   */
  latest?: ModLatest | null
  /** 阶段 2：远端版本是否比本地 manifest 版本新（没查过 = ``false``）。 */
  update_available?: boolean
  /**
   * 《坦克世界》进程三态：``true`` 正在运行 / ``false`` 确认没在跑 /
   * ``null`` 查不出来（非 Windows / 进程查询失败）。老后端没有这个键（``undefined``）。
   */
  game_running?: boolean | null
  notes?: string[]
}
