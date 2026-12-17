/**
 * neko_wot —— 面板文案（中 / 英两套，**按页分区**；v2.77 拆页时从 ``panelCore.tsx``
 * 与旧 ``panel.tsx`` 的 mod 卡抽出，一句都没丢）。
 *
 * 用法：``const copy = COPY[pickLocale(props)].overview``。
 * ⛔ 面板里的**可见文案**都从这里取；Python 侧下发的文案（schema 的 label/help、
 * status 里的 ``reason_text``）不在这里重复一份。
 * ⛔ 播报台词不在这里：那是 ``data/phrases.json`` + ``phrases.py`` 的事。
 */

/** 「总览」页。 */
export type OverviewCopy = {
  title: string
  subtitle: string
  notReady: string
  modOk: string
  modStale: string
  readError: string
  inBattle: string
  outBattle: string
  dead: string
  pausedBadge: string
  liveBadge: string
  pause: string
  resume: string
  test: string
  pausedTitle: string
  dryRunTitle: string
  delta: string
  battle: string
  vehicle: string
  lastSpoken: string
  dataFile: string
  staleAfter: string
  lastRead: string
  testSaw: string
  testSkipped: string
  statusCard: string
  refresh: string
  hint: string
}

/** 「mod 安装」页。 */
export type ModCopy = {
  title: string
  subtitle: string
  cardTitle: string
  badgeHint: string
  statusOk: string
  statusPartial: string
  statusOutdated: string
  statusMissing: string
  statusNoGame: string
  statusUnknown: string
  noGameGuide: string
  copyFailed: string
  errorPrefix: string
  gameRoot: string
  clientVersion: string
  modsDir: string
  installedVersion: string
  missingFiles: string
  manifestCheck: string
  configuredDir: string
  autoDiscovery: string
  autoFoundFrom: string
  sourceConfig: string
  sourceConfigInvalid: string
  sourceLauncher: string
  sourceRegistry: string
  sourceScan: string
  sourceCommon: string
  candidatesLabel: string
  candidatesHelp: string
  useCandidate: string
  versionUnknown: string
  scanningHint: string
  manualCopyTitle: string
  manualCopyHint: string
  manualCopyClose: string
  invalidConfiguredDir: string
  invalidConfiguredDirUnknownReason: string
  invalidConfiguredDirNotFound: string
  saveFailedPrefix: string
  copyModsPath: string
  copySteps: string
  copiedModsPath: string
  copiedSteps: string
  nothingToCopy: string
  dirLabel: string
  dirHelp: string
  dirPlaceholder: string
  saveDir: string
  reprobe: string
  savedDir: string
  stepsTitle: string
  stepOpen: string
  stepDir: string
  stepCopy: string
  stepRestart: string
  stepVerify: string
  missingSummary: string
  manifestSummary: string
  manifestMissing: string
  placeholderRoot: string
  placeholderVersion: string
  // ---- 阶段 2：一键安装 / 更新 / 卸载 ----
  checkNow: string
  checking: string
  checkFailedPrefix: string
  autoCheckOff: string
  updateAvailable: string
  updateAvailableNoLocal: string
  updateNow: string
  installLabel: string
  reinstallLabel: string
  updateTo: string
  gameRunningWarning: string
  gameRunningUnknownWarning: string
  gameDisableHintRunning: string
  gameDisableHintUnknown: string
  installNeedGame: string
  uninstallLabel: string
  sourceLabel: string
  latestVersion: string
  sourceGitee: string
  sourceGithub: string
  sourceUnknown: string
  confirmInstallTitle: string
  confirmInstallHint: string
  confirmUninstallTitle: string
  confirmUninstallHint: string
  confirmVersion: string
  confirmFiles: string
  confirmSize: string
  confirmSource: string
  confirmTarget: string
  confirmOk: string
  cancel: string
  installing: string
  installingHint: string
  installDone: string
  installDoneBackup: string
  installFailedPrefix: string
  uninstallDone: string
  uninstallFailedPrefix: string
  uninstallNothing: string
}

/** 「配置」页。 */
export type ConfigCopy = {
  title: string
  subtitle: string
  hint: string
  notReady: string
  speech: string
  speechHint: string
  interrupt: string
  interruptHint: string
  mod: string
  modHint: string
  presets: string
  save: string
  saving: string
  unsaved: string
  revert: string
  nothing: string
  saved: string
  presetQuiet: string
  presetNormal: string
  presetTalkative: string
}

/** 「日志」页。 */
export type LogsCopy = {
  title: string
  subtitle: string
  notReady: string
  lastSpoken: string
  recent: string
  recentEmpty: string
  debugLogHint: string
  refresh: string
}

/** 四页文案的合集。 */
export type PageCopy = {
  overview: OverviewCopy
  mod: ModCopy
  config: ConfigCopy
  logs: LogsCopy
}

/** ``COPY[locale]`` 的类型（写在本文件里，``export const`` 才能不带泛型逗号）。 */
export type CopyTable = {
  zh: PageCopy
  en: PageCopy
}

export const COPY: CopyTable = {
  zh: {
    overview: {
      title: "总览",
      subtitle: "连接、战斗、播报开关一眼看完；细调在「配置」，最近事件在「日志」。",
      notReady: "面板数据还没就绪：先确认插件已启动，然后点刷新。",
      modOk: "数据已连接",
      modStale: "数据陈旧",
      readError: "读取错误",
      inBattle: "战斗中",
      outBattle: "不在战斗",
      dead: "已阵亡",
      pausedBadge: "已急停",
      liveBadge: "播报中",
      pause: "急停",
      resume: "恢复播报",
      test: "测试开口",
      pausedTitle: "播报已急停：状态照常读取，但一句都不会投给猫娘（重启插件即恢复）。",
      dryRunTitle: "安全试跑已打开：只写日志，不出声。调参阶段建议先开着。",
      delta: "数据延迟",
      battle: "战斗",
      vehicle: "载具",
      lastSpoken: "最近一句",
      dataFile: "数据文件",
      staleAfter: "陈旧阈值（秒）",
      lastRead: "上次读盘",
      testSaw: "已开口：面板测试，猫娘在线。",
      testSkipped: "试跑模式（dry_run）下不会真出声。",
      statusCard: "状态与排障",
      refresh: "刷新",
      hint: "数据文件由游戏侧的 mod 写，这里只读；排障时先看「上次读盘」与「读取错误」。",
    },
    mod: {
      title: "mod 安装",
      subtitle: "游戏在哪、mod 装没装、装得对不对；安装 / 更新 / 卸载只碰插件自己的文件。",
      cardTitle: "mod 状态",
      badgeHint:
        "装好后这里会变绿；缺文件 / 装到旧版本目录是黄色，没装是红色，没找到游戏是灰色的引导。",
      statusOk: "已就位",
      statusPartial: "文件不全",
      statusOutdated: "装得不对",
      statusMissing: "没装 mod",
      statusNoGame: "没找到游戏",
      statusUnknown: "未检测",
      noGameGuide:
        "没找到游戏目录。下面把《坦克世界》的安装目录填进来（例如 D:\\Games\\World_of_Tanks_CN），" +
        "点「保存目录」会写进配置 [neko_wot] 的 wot_game_dir；再点「重新检测」。" +
        "不确定装在哪：右键桌面快捷方式 →「打开文件所在的位置」。",
      copyFailed: "复制失败：浏览器不让写剪贴板，手动选中路径复制也行。",
      errorPrefix: "检测接口不可用：",
      gameRoot: "游戏目录",
      clientVersion: "客户端版本",
      modsDir: "mods 目录",
      installedVersion: "已装 mod 版本",
      missingFiles: "缺失文件数",
      manifestCheck: "manifest 校验",
      configuredDir: "配置的游戏目录",
      autoDiscovery: "（自动查找）",
      autoFoundFrom: "（自动找到，来源：{source}）",
      sourceConfig: "配置",
      sourceConfigInvalid: "配置（无效，已回退）",
      sourceLauncher: "启动器配置",
      sourceRegistry: "注册表",
      sourceScan: "盘符扫描",
      sourceCommon: "常见路径",
      candidatesLabel: "检测到多个游戏目录",
      candidatesHelp:
        "默认采用来源优先级最高的那个；选好后点「使用这个目录」，会把路径写进配置并重新体检。",
      useCandidate: "使用这个目录",
      versionUnknown: "版本未知",
      scanningHint: "正在扫描游戏目录（最久约 1 秒）…",
      manualCopyTitle: "浏览器不让自动复制",
      manualCopyHint:
        "浏览器限制，不是插件坏了：请点下面的文本框，全选（Ctrl+A）后按 Ctrl+C 手动复制。",
      manualCopyClose: "知道了",
      invalidConfiguredDir:
        "配置的游戏目录无效：{reason}。当前已回退自动查找（{root}）；请修正或清空。",
      invalidConfiguredDirUnknownReason: "未通过校验",
      invalidConfiguredDirNotFound: "没找到游戏目录",
      saveFailedPrefix: "保存失败：",
      copyModsPath: "复制 mods 路径",
      copySteps: "复制安装步骤",
      copiedModsPath: "已复制 mods 路径。",
      copiedSteps: "已复制安装步骤。",
      nothingToCopy: "没有可复制的内容，先点「重新检测」。",
      dirLabel: "填入游戏目录",
      dirHelp:
        "例如 D:\\Games\\World_of_Tanks_CN（目录里得有 version.xml 或 res_mods，否则保存会直接报错）。" +
        "点「保存目录」写进配置；留空保存 = 清掉、回到自动查找。",
      dirPlaceholder: "D:\\Games\\World_of_Tanks_CN",
      saveDir: "保存目录",
      reprobe: "重新检测",
      savedDir: "已记录游戏目录，正在重新检测。",
      stepsTitle: "坦克世界 mod 安装步骤（装完不用重启插件，回面板点「重新检测」）",
      stepOpen: "1) 打开游戏目录：{root}",
      stepDir: "2) 进入 res_mods\\{version}\\scripts\\client\\gui\\mods\\（没有就新建这几层）",
      stepCopy: "3) 把 mod 包里的 6 个 .pyc 和 3 个 json 平铺解压进去（不要再套一层文件夹）",
      stepRestart: "4) 完全退出游戏再重开（mod 是游戏进程内的脚本，不能热重载）",
      stepVerify: "5) 进一局后回到本面板点「重新检测」，状态变成「已就位」就好了",
      missingSummary: "{missing} 个（共 {expected} 个期望文件，已在位 {present} 个）",
      manifestSummary: "已校验 {checked} 个文件，{bad} 个不一致",
      manifestMissing: "没有 mod_manifest.json（只查文件在不在）",
      placeholderRoot: "<游戏目录>",
      placeholderVersion: "<客户端版本>",
      checkNow: "检查更新",
      checking: "正在检查更新…",
      checkFailedPrefix: "检查更新失败：",
      autoCheckOff:
        "打开面板自动检查更新已关闭（配置 mod_auto_check = false）；要查新版请手动点「检查更新」。",
      updateAvailable: "发现新版 v{remote}（当前 v{local}）",
      updateAvailableNoLocal: "发现新版 v{remote}（还没装）",
      updateNow: "更新",
      installLabel: "安装 mod",
      reinstallLabel: "重新安装",
      updateTo: "更新到 v{version}",
      gameRunningWarning: "《坦克世界》正在运行：请先完全退出游戏再安装 / 卸载。",
      gameRunningUnknownWarning:
        "无法确认《坦克世界》是否在运行：为避免写坏正在运行的游戏目录，安装 / 卸载已禁用。",
      gameDisableHintRunning: "「安装 / 更新」「卸载」按钮已禁用：请先完全退出《坦克世界》，再点「重新检测」。",
      gameDisableHintUnknown:
        "「安装 / 更新」「卸载」按钮已禁用：无法确认游戏是否在运行；请检查系统权限或安全软件后点「重新检测」。",
      installNeedGame: "先在上面把游戏目录填对、点「重新检测」，才能安装。",
      uninstallLabel: "卸载 mod",
      sourceLabel: "来源",
      latestVersion: "最新版",
      sourceGitee: "Gitee",
      sourceGithub: "GitHub",
      sourceUnknown: "未知",
      confirmInstallTitle: "确认安装 mod",
      confirmInstallHint:
        "只写 mod_manifest.json 列出的文件 + manifest 本身（不碰 res_mods 里别的东西）；" +
        "写入前会把同名旧文件备份到插件数据目录，任何一步失败自动回滚。安装前请先完全退出游戏。",
      confirmUninstallTitle: "确认卸载 mod",
      confirmUninstallHint:
        "只删插件自己的文件（mod_manifest.json 列出的文件 + manifest 本身），" +
        "**不删目录**，也不碰 res_mods 里别的 mod。",
      confirmVersion: "版本",
      confirmFiles: "将写入文件数",
      confirmSize: "下载大小",
      confirmSource: "来源",
      confirmTarget: "目标目录",
      confirmOk: "确认",
      cancel: "取消",
      installing: "正在下载 / 校验 / 写入…",
      installingHint: "三步在后台一次做完：下载发布包 → 校验 sha256 → 逐文件写入游戏目录；完成后自动重新体检。",
      installDone: "已安装 mod v{version}（写入 {n} 个文件）。",
      installDoneBackup: "已安装 mod v{version}（写入 {n} 个文件；旧文件备份在 {dir}）。",
      installFailedPrefix: "安装失败：",
      uninstallDone: "已卸载 mod：删了 {n} 个文件（目录保留）。",
      uninstallFailedPrefix: "卸载失败：",
      uninstallNothing: "没有可删的文件（manifest 列出的文件都已经不在了）。",
    },
    config: {
      title: "配置",
      subtitle: "播报设置与排障；改完点「保存并立即生效」，不用重启插件。",
      hint: "所有改动都就地热生效：白名单外的键改不了，数值越界会被裁到边界。",
      notReady: "面板 schema 还没就绪：先确认插件已启动，然后点刷新。",
      speech: "说话多少",
      speechHint: "细调猫娘说话的密度。改完点「保存并立即生效」。",
      interrupt: "插话与急停",
      interruptHint: "谁能打断谁，以及出问题时一键闭嘴。",
      mod: "mod 安装",
      modHint: "找游戏目录时的扫描开关；关掉只查配置 / 启动器 / 注册表。",
      presets: "一键预设",
      save: "保存并立即生效",
      saving: "保存中…",
      unsaved: "项待保存",
      revert: "撤销未保存的改动",
      nothing: "没有需要保存的改动。",
      saved: "已保存并立即生效。",
      presetQuiet: "安静",
      presetNormal: "标准",
      presetTalkative: "话多",
    },
    logs: {
      title: "日志",
      subtitle: "最近事件与决策记录（新 → 旧），只显示展示副本，不含内部占位符。",
      notReady: "面板数据还没就绪：先确认插件已启动，然后点刷新。",
      lastSpoken: "最近一句",
      recent: "最近决策（新 → 旧）",
      recentEmpty: "还没有决策记录。开一局，或到「总览」点一下「测试开口」。",
      debugLogHint: "想看逐帧细节？到「配置」页打开「决策日志」（只写插件日志，不影响播报）。",
      refresh: "刷新",
    },
  },
  en: {
    overview: {
      title: "Overview",
      subtitle: "Connection, battle and the speech switch at a glance; tuning lives on Settings, recent events on Log.",
      notReady: "Panel data is not ready yet: make sure the plugin is running, then refresh.",
      modOk: "Data connected",
      modStale: "Data stale",
      readError: "Read error",
      inBattle: "In battle",
      outBattle: "Not in battle",
      dead: "Destroyed",
      pausedBadge: "Paused",
      liveBadge: "Speaking",
      pause: "Pause speech",
      resume: "Resume speech",
      test: "Test speech",
      pausedTitle:
        "Speech is paused: state keeps polling, but nothing reaches the character (restart restores it).",
      dryRunTitle: "Dry run is on: log only, no audio. Keep it on while tuning.",
      delta: "Data age",
      battle: "Battle",
      vehicle: "Vehicle",
      lastSpoken: "Last line",
      dataFile: "Data file",
      staleAfter: "Stale after (s)",
      lastRead: "Last read",
      testSaw: "Spoken: panel test, online.",
      testSkipped: "Dry run is on, so nothing was spoken.",
      statusCard: "Status and diagnostics",
      refresh: "Refresh",
      hint: "The data file is written by the in-game mod; this panel only reads it. When debugging, check Last read and Read error first.",
    },
    mod: {
      title: "Mod setup",
      subtitle: "Where the game is, whether the mod is installed and correct — install, update and uninstall only touch this plugin's own files.",
      cardTitle: "Mod status",
      badgeHint:
        "Green once installed; yellow for missing files or a stale version folder; red when the mod is missing; grey means the game was not found.",
      statusOk: "Ready",
      statusPartial: "Files missing",
      statusOutdated: "Wrong install",
      statusMissing: "Mod not installed",
      statusNoGame: "Game not found",
      statusUnknown: "Not checked",
      noGameGuide:
        "The game folder was not found. Fill in the World of Tanks install folder below " +
        "(for example D:\\Games\\World_of_Tanks_CN); Save writes it to wot_game_dir in [neko_wot], " +
        "then press Re-check. Not sure where it is? Right-click the desktop shortcut and choose " +
        "\"Open file location\".",
      copyFailed: "Copy failed: the browser blocked the clipboard; select the path and copy it manually.",
      errorPrefix: "Probe unavailable: ",
      gameRoot: "Game folder",
      clientVersion: "Client version",
      modsDir: "Mods folder",
      installedVersion: "Installed mod version",
      missingFiles: "Missing files",
      manifestCheck: "Manifest check",
      configuredDir: "Configured game folder",
      autoDiscovery: "(auto-detect)",
      autoFoundFrom: "(auto-found, source: {source})",
      sourceConfig: "config",
      sourceConfigInvalid: "config (invalid, fell back)",
      sourceLauncher: "launcher config",
      sourceRegistry: "registry",
      sourceScan: "disk scan",
      sourceCommon: "common paths",
      candidatesLabel: "Multiple game folders found",
      candidatesHelp:
        "The highest-priority source is used by default. Pick one and press “Use this folder” to save it to the config and re-check.",
      useCandidate: "Use this folder",
      versionUnknown: "version unknown",
      scanningHint: "Scanning for the game folder (at most ~1 second)…",
      manualCopyTitle: "The browser blocked automatic copying",
      manualCopyHint:
        "This is a browser restriction, not a broken plugin: click the box below, select all (Ctrl+A), then press Ctrl+C to copy.",
      manualCopyClose: "Got it",
      invalidConfiguredDir:
        "The configured game folder is invalid: {reason}. Auto-detect is being used instead ({root}); fix it or clear the field.",
      invalidConfiguredDirUnknownReason: "failed validation",
      invalidConfiguredDirNotFound: "no game folder found",
      saveFailedPrefix: "Save failed: ",
      copyModsPath: "Copy mods path",
      copySteps: "Copy install steps",
      copiedModsPath: "Mods path copied.",
      copiedSteps: "Install steps copied.",
      nothingToCopy: "Nothing to copy yet; press Re-check first.",
      dirLabel: "Game folder",
      dirHelp:
        "For example D:\\Games\\World_of_Tanks_CN (it must contain version.xml or res_mods, " +
        "otherwise saving fails with an error). Save writes it to the config; saving an empty value clears it and goes back to auto-detect.",
      dirPlaceholder: "D:\\Games\\World_of_Tanks_CN",
      saveDir: "Save folder",
      reprobe: "Re-check",
      savedDir: "Game folder saved; re-checking.",
      stepsTitle: "World of Tanks mod install steps (no plugin restart needed; press Re-check afterwards)",
      stepOpen: "1) Open the game folder: {root}",
      stepDir: "2) Go to res_mods\\{version}\\scripts\\client\\gui\\mods\\ (create the folders if missing)",
      stepCopy: "3) Extract the 6 .pyc files and 3 json files from the mod package flat into it (no extra folder level)",
      stepRestart: "4) Fully quit and restart the game (the mod is an in-process script; it cannot hot-reload)",
      stepVerify: "5) Play a battle, come back and press Re-check; the status turns Ready",
      missingSummary: "{missing} (of {expected} expected files, {present} present)",
      manifestSummary: "Checked {checked} files, {bad} mismatched",
      manifestMissing: "No mod_manifest.json (existence check only)",
      placeholderRoot: "<game folder>",
      placeholderVersion: "<client version>",
      checkNow: "Check for updates",
      checking: "Checking for updates…",
      checkFailedPrefix: "Update check failed: ",
      autoCheckOff:
        "Automatic update check on panel open is off (mod_auto_check = false); press Check for updates to look manually.",
      updateAvailable: "New version v{remote} available (installed: v{local})",
      updateAvailableNoLocal: "New version v{remote} available (not installed yet)",
      updateNow: "Update",
      installLabel: "Install mod",
      reinstallLabel: "Reinstall",
      updateTo: "Update to v{version}",
      gameRunningWarning: "World of Tanks is running: quit the game completely before installing / uninstalling.",
      gameRunningUnknownWarning:
        "Cannot confirm whether World of Tanks is running: to avoid modifying a game folder in use, install / uninstall is disabled.",
      gameDisableHintRunning:
        "Install / Update and Uninstall are disabled: quit World of Tanks completely, then press Re-check.",
      gameDisableHintUnknown:
        "Install / Update and Uninstall are disabled: the game process could not be checked; check system permissions or security software, then press Re-check.",
      installNeedGame: "Set the correct game folder above and press Re-check before installing.",
      uninstallLabel: "Uninstall mod",
      sourceLabel: "Source",
      latestVersion: "Latest version",
      sourceGitee: "Gitee",
      sourceGithub: "GitHub",
      sourceUnknown: "unknown",
      confirmInstallTitle: "Install mod?",
      confirmInstallHint:
        "Only the files listed in mod_manifest.json plus the manifest itself are written (nothing else in res_mods is touched). " +
        "Existing files with the same names are backed up to this plugin's data folder first, and any failure rolls back. Quit the game before installing.",
      confirmUninstallTitle: "Uninstall mod?",
      confirmUninstallHint:
        "Only this plugin's own files are deleted (the ones listed in mod_manifest.json plus the manifest itself). " +
        "Folders are kept, and other mods in res_mods are not touched.",
      confirmVersion: "Version",
      confirmFiles: "Files to write",
      confirmSize: "Download size",
      confirmSource: "Source",
      confirmTarget: "Target folder",
      confirmOk: "Confirm",
      cancel: "Cancel",
      installing: "Downloading / verifying / writing…",
      installingHint:
        "Three steps run in the background: download the release package → verify sha256 → write file by file; the status is re-checked afterwards.",
      installDone: "Installed mod v{version} ({n} files written).",
      installDoneBackup: "Installed mod v{version} ({n} files written; old files backed up to {dir}).",
      installFailedPrefix: "Install failed: ",
      uninstallDone: "Mod uninstalled: {n} files removed (folders kept).",
      uninstallFailedPrefix: "Uninstall failed: ",
      uninstallNothing: "Nothing to delete (every file listed in the manifest is already gone).",
    },
    config: {
      title: "Settings",
      subtitle: "Speech settings and diagnostics; press Save and it applies immediately — no restart.",
      hint: "Every change applies in place: keys outside the whitelist are rejected and numbers are clamped to their bounds.",
      notReady: "The panel schema is not ready yet: make sure the plugin is running, then refresh.",
      speech: "How much to talk",
      speechHint: "Fine-tune how talkative the copilot is, then press Save.",
      interrupt: "Interruption and emergency stop",
      interruptHint: "Who may cut in, and the one-click silence switch.",
      mod: "Mod installation",
      modHint: "Scan switch for finding the game folder; off = config / launcher / registry only.",
      presets: "Presets",
      save: "Save and apply now",
      saving: "Saving…",
      unsaved: "pending",
      revert: "Discard unsaved changes",
      nothing: "Nothing to save.",
      saved: "Saved and applied immediately.",
      presetQuiet: "Quiet",
      presetNormal: "Normal",
      presetTalkative: "Talkative",
    },
    logs: {
      title: "Log",
      subtitle: "Recent events and decisions (newest first); display copies only, with no internal placeholders.",
      notReady: "Panel data is not ready yet: make sure the plugin is running, then refresh.",
      lastSpoken: "Last line",
      recent: "Recent decisions (newest first)",
      recentEmpty: "No decisions yet. Play a battle, or press Test speech on the Overview tab.",
      debugLogHint: "Need frame-level detail? Turn on Decision log on the Settings tab (writes the plugin log only).",
      refresh: "Refresh",
    },
  },
}

// v2.80：复制工具的唯一入口（实现见 ./clipboard；那里是纯 JS，可被 Node 单测直接跑）。
// 面板只从这里拿，别在组件里再写一套 navigator.clipboard / execCommand。
