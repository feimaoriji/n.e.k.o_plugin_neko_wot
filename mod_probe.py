"""阶段 1「mod 安装体检」：**只读**、零副作用、不联网。

这个模块回答玩家最常问的一句话——「我装了插件，为什么一句话都没有？」。
答案通常在游戏侧：没装 mod、装到了**旧客户端版本**的目录、或者只装了一半。
所以这里只做三件事：**找游戏目录 → 读客户端版本 → 数 mod 文件 / 核对 manifest**。

⛔ 硬约束（改这个文件之前先读一遍）：

* **不写任何文件**、不建目录、不改时间戳；
* **不 import 任何第三方 / 网络库**（只用 stdlib：``hashlib`` / ``json`` / ``os`` / ``re`` /
  ``time`` / ``xml``；``winreg`` / ``ctypes`` 都按需延迟导入，拿不到就降级）；
* 不调 ``os.startfile`` / ``subprocess`` / ``winreg`` 写操作（注册表**只读**）；
* **不递归全盘、不联网**：自动发现最多下钻两层，并且**总预算 1.5 秒**
  （:data:`DISCOVERY_BUDGET_SECONDS`；启动器段与扫描段各自再收紧，且都按 deadline 中途退出）；
* **任何失败都降级成"没找到"**，绝不让面板崩：注册表被策略禁、权限拒绝、文件是垃圾
  …… 全部收成 ``None`` / ``note``，这个模块对外**从不抛异常**（``probe`` 外面还兜了一层）。

## 找游戏目录的顺序（v2.80）

配置 ``wot_game_dir`` → 启动器 ``preferences.xml`` → 卸载信息 ``InstallLocation`` →
Wargaming 注册表键 → 固定盘剪枝扫描 → 写死的常见路径。每一段都只读、都可能返回空；
为了收齐候选，各段会按顺序各跑一次（共用一个 1.5 秒预算，扫描是最后一道、代价最高）。

启动器配置的查找是**可移植**的：先在 ``%ProgramFiles%`` / ``%ProgramFiles(x86)%`` /
``%ProgramData%`` / ``%LOCALAPPDATA%`` / ``%APPDATA%`` 这些**环境变量根**下找
``*GameCenter*\\preferences.xml``（只下钻两层），再按固定盘查
``X:\\*\\GameCenter\\preferences.xml`` / ``X:\\*\\*\\GameCenter\\preferences.xml``；
两段都走 :func:`_scan_dir_entries`（单目录 :data:`SCAN_MAX_ENTRIES` 项、查 deadline、
跳过 junction / 符号链接），结果与扫描段共用同一份 5 分钟缓存。

v2.80 追加：自动发现会**收齐**所有有效目录（最多 :data:`MAX_CANDIDATES` 个）放进
``probe()["candidates"]``，按「启动器 > 注册表 > 扫描 > 常见路径」取优先级最高的当
``game_root``，其余交给面板让玩家选（选完走 ``set_game_dir`` 落盘、重新体检）。
扫描只跑一遍，采用与候选展示复用同一批结果（⛔ 不重复扫盘）。

扫描段的硬约束（v2.80 追加）：只扫 ``GetDriveTypeW == 3`` 的**本地固定盘**；总预算
:data:`SCAN_BUDGET_SECONDS`（800ms），超时返回已找到的并在 notes 写「扫描超时（已扫 N 个目录）」；
单目录最多 :data:`SCAN_MAX_ENTRIES`（2000）项；同一批盘 5 分钟内复用进程内缓存（空结果也缓存，
**但超时 / 截断的结果不缓存** —— 面板点「重新检测」必须能重扫）。
配置 ``auto_scan=false`` 时整段跳过（``probe()["scan_skipped"] == True``）：只查配置 /
启动器（**只读固定的候选文件，不枚举目录**）/ 注册表，不扫任何盘。

## 判据（``status`` 五个值）

======== ===========================================================================
``ok``       9 个期望文件都在，且（有 manifest 时）9 个文件的 sha256 全部对得上
``partial``  找得到至少一个文件，但**缺**至少一个（最常见：只剩 .pyc 没有 json）
``outdated`` 两种「装了但装得不对」：① 当前客户端版本的 mods 目录里一个都没有，
             而**别的版本目录**里有（客户端更新后没重放 mod）；② 文件都在，但有
             manifest 里的 sha256 对不上（旧版覆盖不彻底 / 手改过文件）。
             ⚠️ 本阶段不联网、不知道"最新 mod 是第几版"，所以 **不按版本号大小**判过时。
``missing``  游戏找到了，但那个 mods 目录不存在 / 里面一个期望文件都没有
``no_game``  没找到游戏目录（配置空 + 注册表没有 + 常见路径都没有），或给定的目录不存在
======== ===========================================================================

## 期望文件

6 个 ``.pyc``（``mod_wot_copilot`` / ``wot_copilot_collector`` / ``wot_copilot_consts`` /
``wot_copilot_emitter`` / ``wot_copilot_events`` / ``wot_copilot_probes``）+ 3 个 json
（``vehicles_mech.json`` / ``drum_kinds.json`` / ``vstats_pool.json``）。
``mod_manifest.json`` **有就校验、没有只标 note**（它只随发布 zip 走，``tools\\deploy.py``
那种开发部署本来就不会有）。0 字节的文件按"**等于没装**"处理（``__pycache__`` 里的空壳
比缺文件更难查）。``LICENSE.txt`` 属于发布包（见 :data:`EXTRA_FILE_NAMES`），但体检**不要求**它：
旧的手动安装没有这个文件，同样算装好。
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import string
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- 状态（面板直接用这几个值）
STATUS_OK = "ok"
STATUS_OUTDATED = "outdated"
STATUS_PARTIAL = "partial"
STATUS_MISSING = "missing"
STATUS_NO_GAME = "no_game"
STATUSES: tuple[str, ...] = (
    STATUS_OK,
    STATUS_OUTDATED,
    STATUS_PARTIAL,
    STATUS_MISSING,
    STATUS_NO_GAME,
)

# ---------------------------------------------------------------- 游戏目录来源
#
# 面板要回显「这个目录是你自己填的，还是我自动找到的」。来源用**机器可读的码**
# （不要用中文标签当协议值：标签随时会改，码不会）。
#: 来源：配置里的 ``wot_game_dir``（**有效**且就是它被用上了）。
SOURCE_CONFIG = "config"
#: 来源：配置里的 ``wot_game_dir`` **不像**游戏根 —— 这次体检已经回退到自动查找。
#: v2.79 新增：以前这种回退是**静默**的（``config_source`` 只报 registry/common，
#: 面板看不出"你填的那个目录根本没被用"）。现在它自己占一个码。
SOURCE_CONFIG_INVALID = "config-invalid"
#: 来源：Windows 注册表（只读）。
SOURCE_REGISTRY = "registry"
#: 来源：启动器（Wargaming Game Center / 360 战游平台）的 ``preferences.xml``。
#: v2.80 新增：这是本机唯一写明 WoT 安装路径的地方（注册表 / 卸载项 / Steam 库都没有）。
SOURCE_LAUNCHER = "launcher"
#: 来源：固定盘剪枝扫描（深度 ≤2，只下钻常见目录）。
SOURCE_SCAN = "scan"
#: 来源：常见安装路径 / 通配。
SOURCE_COMMON = "common"
#: 没找到（``status=no_game``）或调用方直接给了 ``root``（不经过自动发现）。
SOURCE_UNKNOWN = ""
_SOURCE_LABELS: dict[str, str] = {
    SOURCE_CONFIG: "配置 wot_game_dir",
    SOURCE_CONFIG_INVALID: "配置 wot_game_dir（无效，已回退自动查找）",
    SOURCE_LAUNCHER: "启动器配置",
    SOURCE_REGISTRY: "注册表",
    SOURCE_SCAN: "盘符扫描",
    SOURCE_COMMON: "常见路径",
}

# ---------------------------------------------------------------- 目录 / 文件约定
VERSION_FILE = "version.xml"
RES_MODS_DIR = "res_mods"
#: 客户端脚本目录（mod 必须平铺在这里，⛔ 不许再套一层文件夹）。
MODS_RELATIVE: tuple[str, ...] = ("scripts", "client", "gui", "mods")
MOD_MANIFEST_NAME = "mod_manifest.json"

#: 6 个 ``.pyc``：缺任何一个游戏都加载不了（``mod_wot_copilot`` 是入口，其余是它 import 的）。
MOD_PYC_FILES: tuple[str, ...] = (
    "mod_wot_copilot.pyc",
    "wot_copilot_collector.pyc",
    "wot_copilot_consts.pyc",
    "wot_copilot_emitter.pyc",
    "wot_copilot_events.pyc",
    "wot_copilot_probes.pyc",
)
#: 3 个数据表（缺了 mod 仍会起，但车辆 / 弹鼓 / 均伤相关话术会退化成"读不到就不猜"）。
MOD_DATA_FILES: tuple[str, ...] = ("vehicles_mech.json", "drum_kinds.json", "vstats_pool.json")
#: 期望文件全集（``files.expected_n`` 就是它的长度；manifest 不算在内，它是可选的）。
EXPECTED_FILES: tuple[str, ...] = MOD_PYC_FILES + MOD_DATA_FILES
#: 发布包里**合法但不强制**的附加文件（fix2 N1，写集白名单的唯一来源）。
#:
#: 真实发布包（``dist/neko_wot_mod_2.05.zip``，``tools/publish_mod.py`` 每次打包都带）里
#: 除了 9 个期望文件还有 ``LICENSE.txt``：manifest 列 10 条、``latest.json.files = 10``。
#: 写集白名单必须认它（否则一键安装对真实包一律 ``unexpected_file``），但 **体检不要求它**：
#: 旧的手动安装（``tools/deploy.py`` 只放 mod 文件）没有 LICENSE.txt 也算装好。
EXTRA_FILE_NAMES: tuple[str, ...] = ("LICENSE.txt",)

# ---------------------------------------------------------------- 找游戏目录（六段兜底）
#: 自动发现的**总**预算（硬上限 1.5 秒）。每一段都查这个 deadline，
#: 超时立刻返回"已经找到的"，绝不把面板卡住。
DISCOVERY_BUDGET_SECONDS = 1.5
#: 启动器段的**自身**预算（秒）：它先跑，不能把后面的注册表 / 扫描饿死。
#: 实际使用 ``min(调用方 deadline, now + 本值)`` —— 只是收紧，不会突破总预算。
LAUNCHER_BUDGET_SECONDS = 0.6
#: 一次体检最多回传多少个候选（面板一次展示不了更多；按来源优先级取前 N）。
MAX_CANDIDATES = 10
#: 候选取用优先级（数字越小越优先）。配置由调用方单独短路（有效就直接用），
#: 这里只排自动发现的四段 —— 顺序与产品规格一致。
_SOURCE_PRIORITY: dict[str, int] = {
    SOURCE_CONFIG: 0,
    SOURCE_LAUNCHER: 1,
    SOURCE_REGISTRY: 2,
    SOURCE_SCAN: 3,
    SOURCE_COMMON: 4,
}
#: 启动器配置文件的名字（360 战游平台 / WGC 都用它）。
LAUNCHER_PREFERENCES_NAME = "preferences.xml"
#: 启动器安装目录里带这个关键字（小写比较）的才算候选：``GameCenter``。
LAUNCHER_GAMECENTER_HINT = "gamecenter"
#: 固定盘泛查里的启动器目录名（``X:\\*\\GameCenter`` 的最后一段）。
LAUNCHER_GAMECENTER_NAME = "GameCenter"
#: 启动器厂商目录名（相对每个环境变量根）：只**逐文件**探测这几个固定候选。
LAUNCHER_VENDOR_DIRS: tuple[str, ...] = ("Wargaming.net", "360 Wargaming")
#: 启动器配置的**额外**固定候选（环境变量 / ``~`` 会展开）；出厂为空。
#: 测试可以注入具体文件路径，产品代码不许写死本机盘符。
LAUNCHER_EXTRA_PREFERENCES: tuple[str, ...] = ()
#: 启动器配置可能所在的环境变量根；只在**存在**的目录下做有界查找（不做深递归）。
LAUNCHER_ENV_ROOTS: tuple[str, ...] = (
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramData",
    "LOCALAPPDATA",
    "APPDATA",
)
#: 固定盘泛查的深度（通配层数）：``1`` = ``X:\*\GameCenter``，``2`` = ``X:\*\*\GameCenter``。
#: 先跑浅层（便宜，360 / WGC 的常见布局都在这一层），再用剩下的预算跑深层。
LAUNCHER_DRIVE_DEPTHS: tuple[int, ...] = (1, 2)
#: 卸载信息的位置（64 位视图 + WOW6432Node；HKCU 下也有少量安装器会写）。
UNINSTALL_LOCATIONS: tuple[tuple[str, str], ...] = (
    ("HKLM", r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKLM", r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKCU", r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
)
#: 卸载项的两个值：``DisplayName`` 用来认 WoT，``InstallLocation`` 才是安装目录。
UNINSTALL_DISPLAY_NAME = "DisplayName"
UNINSTALL_LOCATION_VALUE = "InstallLocation"
#: ``DisplayName`` 里出现其中之一（小写比较）才算 WoT 的卸载项。
UNINSTALL_NAME_HINTS: tuple[str, ...] = ("world of tanks", "world_of_tanks")
#: 盘符扫描的深度上限：``<盘>:\<常见目录>\<目录名含 world_of_tanks>`` 正好两层。
SCAN_MAX_DEPTH = 2
#: 扫描段**自己**的总预算（v2.80 追加：800ms，比自动发现总预算 1.5s 更紧）。
SCAN_BUDGET_SECONDS = 0.8
#: 单目录条目上限（``os.scandir`` 计数；超出就截断，避免大盘/慢盘把面板拖住）。
SCAN_MAX_ENTRIES = 2000
#: 扫描结果进程内缓存时长（秒）：同一批盘/参数 5 分钟内复用；**空结果也缓存**。
#: ⚠️ 超时 / 截断的结果**不进缓存**：面板点「重新检测」时必须能真的重扫。
SCAN_CACHE_SECONDS = 300.0
#: 盘符扫描只下钻这一层（名字小写比较）；别的目录一概不进，避免变成全盘遍历。
SCAN_TOP_DIR_NAMES: frozenset[str] = frozenset(
    {
        "games",
        "wot",
        "steamlibrary",
        "program files",
        "program files (x86)",
    }
)
#: 注册表键：HKCU/HKLM 的 ``Software\Wargaming.net\WorldOfTanks``（64 位视图与 WOW6432Node 各一份）。
REGISTRY_LOCATIONS: tuple[tuple[str, str], ...] = (
    ("HKCU", r"Software\Wargaming.net\WorldOfTanks"),
    ("HKLM", r"Software\Wargaming.net\WorldOfTanks"),
    ("HKLM", r"Software\WOW6432Node\Wargaming.net\WorldOfTanks"),
)
#: 值名**逐个试、取存在的**（不同客户端 / 启动器写法不一样，官方没有保证）。
REGISTRY_VALUE_NAMES: tuple[str, ...] = (
    "InstallPath",
    "Path",
    "GamePath",
    "GameDir",
    "InstallDir",
    "ExePath",
)
#: 常见路径（产品规格里这几个；glob 覆盖 ``World_of_Tanks_CN`` / ``World_of_Tanks_CN_xxx``）。
COMMON_ROOTS: tuple[str, ...] = ("D:\\Games\\World_of_Tanks_CN",)
COMMON_GLOBS: tuple[str, ...] = (
    "C:\\Games\\World_of_Tanks*",
    "D:\\Games\\World_of_Tanks*",
    "E:\\Games\\World_of_Tanks*",
)

#: ``2.4.2.1`` 这种（2~4 段，每段纯数字）。**同时是路径安全闸**：版本号会拼进路径。
#:
#: ⚠️ 前后只挡**数字**、不挡点：真机 ``version.xml`` 里写的是 ``v.2.4.2.1 #1013``，
#: 前面紧跟一个点；挡了点就会把这段跳过，最后从 ``<branch> v2.4.2 </branch>`` 里
#: 读出一个**少了 build 段**的 "2.4.2"（2026-12-06 真机实测踩到过）。
_VERSION_RE = re.compile(r"(?<![\d])(\d+(?:\.\d+){1,3})(?![\d])")
_XML_DECL_RE = re.compile(r"<\?.*?\?>", re.S)
_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_XML_DECLARED_VERSION_RE = re.compile(r"""\bversion\s*=\s*["']\d+(?:\.\d+)+["']""")
#: ``version.xml`` 里四个数字字段（顺序即拼接顺序）。
_VERSION_XML_TAGS: tuple[str, ...] = ("major", "minor", "patch", "build")
#: 真机 ``version.xml`` 里真正的版本号挂在这个节点上（``<version> v.2.4.2.1 #1013 </version>``）。
_VERSION_XML_NODE = "version"


# ===================================================================== 配置 / 自动发现
def candidates_from_config(settings: object = None) -> list[str]:
    """配置里显式给的游戏目录（``wot_game_dir``）；脏值 / 空白 → ``[]``。

    ``settings`` 既可以是 :class:`neko_wot.settings.Settings`，也可以是**原始 dict**
    （面板/手工调用两条路都会走到这里，不要求一定是解析后的对象）。
    """
    raw: object = None
    try:
        if isinstance(settings, Mapping):
            raw = settings.get("wot_game_dir")
        elif settings is not None:
            raw = getattr(settings, "wot_game_dir", None)
    except Exception:  # pragma: no cover - 坏掉的配置对象不该把体检弄挂
        raw = None
    path = _clean_path(raw)
    return [path] if path else []


class _CandidateList(list):
    """候选路径列表 + 每条候选的**出处**（``provenance`` 与下标一一对齐）。

    公开的 ``candidates_from_*`` 全部返回它（**是** ``list[str]``，所以老调用方 / 测试里
    用普通 list 直接替换这些函数也不坏）：取不到出处时，note 退回来源标签
    （:data:`_SOURCE_LABELS`）。出处是给人看的原话，例如
    ``360 启动器配置：D:\\360 Wargaming\\GameCenter\\preferences.xml``。
    """

    def __init__(self, items: object = (), provenance: object = ()) -> None:
        super().__init__(str(item) for item in items)
        self.provenance: list[str] = [str(note) for note in provenance] if provenance is not None else []


def _provenance_at(candidates: object, index: int) -> str:
    """取第 ``index`` 条候选的出处；普通 list（测试注入）→ ``""``。"""
    notes = getattr(candidates, "provenance", None)
    if isinstance(notes, (list, tuple)) and 0 <= index < len(notes):
        return str(notes[index] or "")
    return ""


@dataclass
class _ScanStats:
    """一次扫描的运行统计（note 与 ``scan_timed_out`` 都从这里来）。"""

    scanned_dirs: int = 0
    timed_out: bool = False
    truncated: bool = False


class _ScanCandidates(_CandidateList):
    """扫描结果 + 统计（仍是 ``list[str]``；统计挂在属性上，不上改变返回值形状）。"""

    def __init__(
        self,
        items: object = (),
        provenance: object = (),
        *,
        scanned_dirs: int = 0,
        timed_out: bool = False,
        truncated: bool = False,
    ) -> None:
        super().__init__(items, provenance)
        self.scanned_dirs = int(scanned_dirs)
        self.timed_out = bool(timed_out)
        self.truncated = bool(truncated)


def _copy_scan_result(source: _ScanCandidates) -> _ScanCandidates:
    """缓存/返回用的浅拷贝（调用方拿到的是独立 list，改它不会污染缓存）。"""
    return _ScanCandidates(
        source,
        source.provenance,
        scanned_dirs=source.scanned_dirs,
        timed_out=source.timed_out,
        truncated=source.truncated,
    )


#: 进程内扫描缓存：``盘根集合(小写) -> (写入时刻, 结果)``。空结果同样缓存，避免反复扫空。
_SCAN_CACHE: dict[tuple[str, ...], tuple[float, _ScanCandidates]] = {}


@dataclass
class _DiscoveryResult:
    """一次自动发现的结果（``root=None`` 表示没找到）。"""

    root: str | None
    source: str
    provenance: str
    candidates: list[dict[str, Any]] = field(default_factory=list)
    scan_skipped: bool = False
    scan_timed_out: bool = False
    scan_notes: list[str] = field(default_factory=list)


def candidates_from_launcher(
    preferences: object = None, *, deadline: float | None = None, auto_scan: bool = True
) -> list[str]:
    """启动器 ``preferences.xml`` 里的游戏路径（只读；非 Windows / 坏文件 → ``[]``）。

    认**三种线索**（都只是字符串，校验统一交给 ``_candidate_root`` → ``_looks_like_game_root``）：

    * ``games/game/working_dir``；
    * ``games/selectedGames/WOT``；
    * ``games/current_game``。

    默认按「固定厂商候选文件 → 环境变量根下的 ``*GameCenter*\\preferences.xml``（≤2 层）→
    固定盘 ``X:\\*\\GameCenter`` / ``X:\\*\\*\\GameCenter``」发现配置；后两段只在
    ``auto_scan=True`` 时跑（``auto_scan=false`` 时**不枚举任何目录**）。
    ``deadline`` 是自动发现的总 deadline（由 :func:`_discovery_stages` 传入）：
    本段另有 :data:`LAUNCHER_BUDGET_SECONDS` 的自身预算，两者取小的那个。
    ``preferences`` 可注入一组候选配置文件（测试用 / 不传 = 走上面的发现流程）。
    """
    return _launcher_candidates(preferences=preferences, deadline=deadline, auto_scan=auto_scan)


def candidates_from_uninstall(entries: object = None) -> list[str]:
    """卸载信息里的 ``InstallLocation``（只读；非 Windows / 被策略禁 → ``[]``）。

    ``DisplayName`` 含 ``world of tanks`` 的项才算；``entries`` 可注入（每项是含
    ``DisplayName`` / ``InstallLocation`` 的 dict），不传就读 HKLM/HKCU 的 ``Uninstall``。
    """
    return _uninstall_candidates(entries=entries)


def candidates_from_registry() -> list[str]:
    """Windows 注册表里的安装路径（只读；非 Windows / 被策略禁 → ``[]``，不抛异常）。"""
    return _registry_candidates()


def candidates_from_scan(drives: object = None, *, deadline: float | None = None) -> list[str]:
    """本地固定盘**剪枝扫描**：只下钻 ``Games`` / ``WOT`` / ``SteamLibrary`` 等常见目录。

    深度上限 :data:`SCAN_MAX_DEPTH`（2 层）—— ``<盘>:\\<常见目录>\\<目录名含 world_of_tanks>``，
    目录名含 ``world_of_tanks`` 且通过 ``_looks_like_game_root`` 才算命中。

    盘符只接受 ``GetDriveTypeW == 3``（本地固定盘）；扫描段总预算
    :data:`SCAN_BUDGET_SECONDS`（800ms），单目录最多 :data:`SCAN_MAX_ENTRIES`（2000）项；
    同一批盘/参数在 :data:`SCAN_CACHE_SECONDS`（5 分钟）内复用上次结果（空结果也缓存）。
    ``drives`` 可注入假盘根（测试用）；``None`` = 本机固定盘。
    """
    return _scan_candidates(drives=drives, deadline=deadline)


def candidates_from_common_paths() -> list[str]:
    """常见安装路径（产品规格里那几个 + 通配）；不存在的也返回，由调用方过滤。"""
    found: list[str] = list(COMMON_ROOTS)
    for pattern in COMMON_GLOBS:
        try:
            found.extend(sorted(glob.glob(pattern)))
        except OSError:  # pragma: no cover - glob 本身几乎不抛
            continue
    return found


def find_game_root(settings: object = None) -> str | None:
    """按「配置 > 启动器 > 注册表 > 扫描 > 常见路径」找游戏根；全失败 → ``None``（**不抛异常**）。"""
    return _discover_game_roots(settings).root


def configured_game_dir(settings: object = None) -> str:
    """配置里**手填**的游戏目录（清洗过；没配 / 脏值 → ``""``）。

    面板用它回显输入框（``""`` = 走自动查找）；和 :func:`candidates_from_config`
    同一条取值口，只是把"候选列表"收成一个当前值。
    """
    candidates = candidates_from_config(settings)
    return candidates[0] if candidates else ""


def validate_game_dir(path: object) -> tuple[bool, str]:
    """这个目录能不能当游戏根用 → ``(像不像, 原因)``（v2.79，面板保存前的**唯一**判据）。

    四种结论（原因串是**协议值**，面板原样显示；``set_game_dir`` 拿它当 ``Err`` 文案）：

    ================================================== ============================
    空串 / 只有空白（清空配置、回到自动查找）             ``(True, "empty")``
    不存在 / 不是目录                                   ``(False, "路径不存在")``
    是目录，但既没有 ``version.xml`` 也没有 ``res_mods``  ``(False, "不像坦克世界安装目录：缺 version.xml / res_mods")``
    像游戏根                                            ``(True, "ok")``
    ================================================== ============================

    ⛔ **不写第二套判据**：这里直接复用体检那条路 —— :func:`_candidate_root`
    （它内部用 :func:`_looks_like_game_root`，并且宽容"上一级目录下面的
    ``*World_of_Tanks*`` 子目录"这一种写法）。所以"能保存"与"体检能认"永远同一口径。

    ⛔ 只读（只 stat / iterdir）、**不抛异常**（坏路径 / 权限拒绝都收成 ``False``）。
    """
    try:
        return _validate_game_dir(path)
    except Exception as error:  # noqa: BLE001 - 校验绝不许把面板弄挂
        return False, f"校验游戏目录失败（{type(error).__name__}）"


def _validate_game_dir(path: object) -> tuple[bool, str]:
    cleaned = _clean_path(path)
    if not cleaned:
        # 空串是**合法操作**（清掉这个键、回到自动查找），不是"目录无效"。
        return True, "empty"
    try:
        if not Path(cleaned).is_dir():
            return False, "路径不存在"
    except OSError:  # pragma: no cover - 权限拒绝 / 坏路径
        return False, "路径不存在"
    if _candidate_root(cleaned) is None:
        return False, "不像坦克世界安装目录：缺 version.xml / res_mods"
    return True, "ok"


def _config_state(settings: object) -> tuple[str, bool, str]:
    """→ ``(配置里的目录, 是否像游戏根, 无效原因)``；合法（含空串）时原因是空串。

    体检的**所有出口**（含 ``probe`` 的意外兜底层）都从这里取这三个值，保证
    ``config_game_dir`` / ``config_game_dir_valid`` / ``config_game_dir_error``
    三件套不会某个出口漏掉一个。⛔ 本身也不抛异常。

    读配置本身炸掉时返回 ``valid=False`` + 明确原因（以前返回 ``("", True, "")``，
    等于把"读不出来"静默伪装成"没配置"，面板会当没事发生）。
    """
    configured = ""
    try:
        configured = configured_game_dir(settings)
        valid, reason = validate_game_dir(configured)
    except Exception as error:  # noqa: BLE001 - 体检兜底层也会调它
        return configured, False, f"读取配置失败（{type(error).__name__}）"
    return configured, valid, "" if valid else reason


def _auto_scan_enabled(settings: object) -> bool:
    """配置里的 ``auto_scan``（默认 True）；脏值 / 读不到 → 保持开（不改变老行为）。"""
    try:
        if isinstance(settings, Mapping):
            raw = settings.get("auto_scan")
        elif settings is not None:
            raw = getattr(settings, "auto_scan", None)
        else:
            raw = None
    except Exception:  # pragma: no cover - 坏掉的配置对象不该把体检弄挂
        return True
    if raw is None:
        return True
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() not in {"false", "0", "off", "no"}
    return bool(raw)


def _discover_game_roots(
    settings: object = None,
    config_state: tuple[str, bool, str] | None = None,
) -> _DiscoveryResult:
    """跑**一遍**自动发现 → :class:`_DiscoveryResult`（采用的根、来源、候选、扫描标志/说明）。

    候选按 :data:`_SOURCE_PRIORITY` 排序、按 ``normcase(绝对路径)`` 去重、最多
    :data:`MAX_CANDIDATES` 个；**只收通过 ``_looks_like_game_root`` 的目录**。

    * 配置有效且非空 → 直接用它（来源 ``config``），**不跑扫描**；
    * 否则把启动器 / 卸载信息 / 注册表 / 扫描 / 常见路径都跑一遍，取优先级最高的那个当
      ``game_root``，其余列进候选；
    * ``auto_scan=false`` → 跳过扫描段**和**内置常见路径，只查配置 / 启动器 / 注册表；
    * 扫描只跑这一次（带 5 分钟进程内缓存），采用与候选展示复用同一批结果；
    * 扫描超时 / 单目录截断会写进 ``scan_notes``，并置 ``scan_timed_out``。

    ``config_state`` 可传入调用方已经算好的 :func:`_config_state` 结果，避免重复校验。
    """
    configured, config_valid, _config_error = config_state or _config_state(settings)
    if configured and config_valid:
        root = _candidate_root(configured)
        if root is not None and _looks_like_game_root(root):
            provenance = _SOURCE_LABELS.get(SOURCE_CONFIG, SOURCE_CONFIG)
            return _DiscoveryResult(root, SOURCE_CONFIG, provenance, [_candidate_item(root, SOURCE_CONFIG)])

    auto_scan = _auto_scan_enabled(settings)
    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    scan_result: _ScanCandidates | None = None
    scan_skipped = not auto_scan
    scan_notes: list[str] = []
    if scan_skipped:
        scan_notes.append(
            "自动扫描已关闭（auto_scan=false），本次只查了配置 / 启动器（只读固定的候选文件，没有扫盘）/ 注册表。"
        )
    deadline = time.monotonic() + DISCOVERY_BUDGET_SECONDS
    for source, candidates in _discovery_stages(settings, deadline, auto_scan):
        if source == SOURCE_CONFIG:
            # 配置无效（或为空）时**不许**再拿它 / 它的父目录当自动候选（v2.79 的硬约束）。
            continue
        if source == SOURCE_SCAN and isinstance(candidates, _ScanCandidates):
            scan_result = candidates
        if time.monotonic() > deadline:
            break
        for index, candidate in enumerate(candidates):
            if time.monotonic() > deadline:
                break
            root = _candidate_root(candidate)
            if root is None or not _looks_like_game_root(root):
                continue
            key = os.path.normcase(_absolute(root))
            if not key or key in seen:
                continue
            seen.add(key)
            provenance = _provenance_at(candidates, index) or _SOURCE_LABELS.get(source, source)
            found.append((root, source, provenance))
            if len(found) >= MAX_CANDIDATES:
                break
        if len(found) >= MAX_CANDIDATES:
            break

    if scan_result is not None:
        if scan_result.timed_out:
            scan_notes.append(f"扫描超时（已扫 {scan_result.scanned_dirs} 个目录），结果可能不全。")
        if scan_result.truncated:
            scan_notes.append("扫描时部分目录条目超过 2000 个，已截断，结果可能不全。")
    scan_timed_out = bool(scan_result is not None and scan_result.timed_out)

    # 惰性段已经按优先级产出，这里再显式排一次（稳定排序：同来源保持发现顺序）。
    found.sort(key=lambda item: _SOURCE_PRIORITY.get(item[1], len(_SOURCE_PRIORITY)))
    if not found:
        return _DiscoveryResult(None, SOURCE_UNKNOWN, "", [], scan_skipped, scan_timed_out, scan_notes)
    adopted_root, adopted_source, adopted_provenance = found[0]
    candidate_items = [_candidate_item(root, source) for root, source, _ in found]
    return _DiscoveryResult(
        adopted_root,
        adopted_source,
        adopted_provenance,
        candidate_items,
        scan_skipped,
        scan_timed_out,
        scan_notes,
    )


def _candidate_item(path: str, source: str) -> dict[str, Any]:
    """候选的对外形状（键集恒定：``path`` / ``source`` / ``client_version``）。"""
    return {"path": path, "source": source, "client_version": _candidate_version(path)}


def _candidate_version(root: str) -> str | None:
    """候选目录的客户端版本：``version.xml`` 优先，读不到按 ``res_mods`` 下最高版本推断。"""
    version = read_client_version(root)
    if version is not None:
        return version
    return _highest_res_mods_version(root)


def _discovery_stages(settings: object, deadline: float, auto_scan: bool = True) -> Iterator[tuple[str, object]]:
    """按优先级**惰性**产出 ``(来源码, 候选列表)``；``auto_scan=False`` 时连扫描/常见路径都不求值。

    启动器段拿到的是**同一个** ``deadline``（它内部再按 :data:`LAUNCHER_BUDGET_SECONDS` 收紧），
    ``auto_scan`` 也一并传下去 —— 关掉自动扫描时启动器段不枚举任何目录。
    """
    yield SOURCE_CONFIG, candidates_from_config(settings)
    yield SOURCE_LAUNCHER, candidates_from_launcher(deadline=deadline, auto_scan=auto_scan)
    # 卸载信息与 Wargaming 键都算 ``registry``；先后顺序照产品规格（卸载信息在前）。
    yield SOURCE_REGISTRY, candidates_from_uninstall()
    yield SOURCE_REGISTRY, candidates_from_registry()
    if auto_scan:
        yield SOURCE_SCAN, candidates_from_scan(deadline=deadline)
        yield SOURCE_COMMON, candidates_from_common_paths()


# ---------------------------------------------------------------- 内部：自动发现的小工具
def _registry_candidates() -> _CandidateList:
    """``Software\\Wargaming.net\\WorldOfTanks`` 下的安装路径（每个命中的值一条候选）。"""
    found = _CandidateList()
    try:
        import winreg  # noqa: PLC0415 - 只在 Windows 上有，且**必须**在函数内延迟导入
    except Exception:
        return found
    hives = {
        "HKCU": getattr(winreg, "HKEY_CURRENT_USER", None),
        "HKLM": getattr(winreg, "HKEY_LOCAL_MACHINE", None),
    }
    for hive_name, subkey in REGISTRY_LOCATIONS:
        hive = hives.get(hive_name)
        if hive is None:
            continue
        for value_name in REGISTRY_VALUE_NAMES:
            raw = _read_registry_value(winreg, hive, subkey, value_name)
            cleaned = _clean_path(raw)
            if cleaned:
                found.append(cleaned)
                found.provenance.append(f"注册表 {hive_name}\\{subkey}\\{value_name}")
    return found


def _uninstall_candidates(entries: object = None) -> _CandidateList:
    """卸载信息里的 ``InstallLocation``；``entries`` 可注入（dict 或 dict 列表）。"""
    found = _CandidateList()
    for entry in _uninstall_entries(entries):
        display = _entry_text(entry, UNINSTALL_DISPLAY_NAME)
        lowered = display.lower()
        if not any(hint in lowered for hint in UNINSTALL_NAME_HINTS):
            continue
        location = _clean_path(_entry_text(entry, UNINSTALL_LOCATION_VALUE))
        if not location:
            continue
        found.append(location)
        found.provenance.append(f"注册表卸载项（{display}）")
    return found


def _uninstall_entries(entries: object = None) -> list[dict[str, object]]:
    """把卸载项收成 ``[{DisplayName, InstallLocation}, ...]``；不传就读注册表（只读）。"""
    if entries is not None:
        if isinstance(entries, Mapping):
            return [dict(entries)]
        try:
            return [dict(item) for item in entries if isinstance(item, Mapping)]  # type: ignore[union-attr]
        except TypeError:
            return []
    try:
        import winreg  # noqa: PLC0415 - 只在 Windows 上有
    except Exception:
        return []
    hives = {
        "HKCU": getattr(winreg, "HKEY_CURRENT_USER", None),
        "HKLM": getattr(winreg, "HKEY_LOCAL_MACHINE", None),
    }
    found: list[dict[str, object]] = []
    for hive_name, subkey in UNINSTALL_LOCATIONS:
        hive = hives.get(hive_name)
        if hive is None:
            continue
        for child in _registry_subkeys(winreg, hive, subkey):
            path = f"{subkey}\\{child}"
            display = _read_registry_value(winreg, hive, path, UNINSTALL_DISPLAY_NAME)
            lowered = display.lower() if isinstance(display, str) else ""
            if not any(hint in lowered for hint in UNINSTALL_NAME_HINTS):
                # 先看 DisplayName：不匹配的项连 InstallLocation 都不读（几百项，别浪费）。
                continue
            location = _read_registry_value(winreg, hive, path, UNINSTALL_LOCATION_VALUE)
            found.append({UNINSTALL_DISPLAY_NAME: display, UNINSTALL_LOCATION_VALUE: location})
    return found


def _entry_text(entry: object, key: str) -> str:
    """从 dict / 对象上取一个字符串字段（去空白；取不到 → ``""``）。"""
    value = entry.get(key) if isinstance(entry, Mapping) else getattr(entry, key, None)
    return value.strip() if isinstance(value, str) else ""


def _launcher_candidates(
    preferences: object = None, *, deadline: float | None = None, auto_scan: bool = True
) -> _CandidateList:
    """解析启动器配置 → 候选游戏根（每条都带 ``<启动器名>：<preferences.xml>`` 出处）。"""
    if deadline is None:
        deadline = time.monotonic() + DISCOVERY_BUDGET_SECONDS
    found = _CandidateList()
    seen: set[str] = set()
    for preferences_path in _launcher_preference_files(preferences, deadline=deadline, auto_scan=auto_scan):
        if time.monotonic() > deadline:
            break
        for clue in _launcher_clues_from_file(preferences_path):
            root = _candidate_root(clue)
            if root is None:
                continue
            key = os.path.normcase(root)
            if key in seen:
                continue
            seen.add(key)
            found.append(root)
            found.provenance.append(f"{_launcher_label(preferences_path)}：{preferences_path}")
    return found


def _launcher_preference_files(
    preferences: object = None, *, deadline: float | None = None, auto_scan: bool = True
) -> list[str]:
    """候选 ``preferences.xml`` 里**真实存在**的那些（去重、保序）。

    ``preferences`` 给了就只用它（测试注入）；否则走 :func:`_discover_launcher_preferences`
    的可移植发现（固定厂商候选 → 环境变量根有界查找 → 固定盘两层泛查）。
    """
    if preferences is not None:
        return _existing_files(_injected_preferences(preferences), deadline=deadline)
    if deadline is None:
        deadline = time.monotonic() + DISCOVERY_BUDGET_SECONDS
    return list(_discover_launcher_preferences(deadline=deadline, auto_scan=auto_scan))


def _injected_preferences(preferences: object) -> list[str]:
    """把调用方注入的 ``preferences`` 收成路径字符串列表（单个也能吃）。"""
    if isinstance(preferences, (str, os.PathLike)):
        raw: list[object] = [preferences]
    else:
        try:
            raw = list(preferences)  # type: ignore[call-overload]
        except TypeError:
            raw = []
    return [_clean_path(item) for item in raw]


def _existing_files(candidates: list[str], *, deadline: float | None) -> list[str]:
    """按顺序收「真实存在的文件」（去重、绝对化；到 deadline 就停）。"""
    files: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if deadline is not None and time.monotonic() > deadline:
            break
        path = _absolute(candidate)
        if not path:
            continue
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        try:
            if not Path(path).is_file():
                continue
        except OSError:
            continue
        files.append(path)
    return files


def _discover_launcher_preferences(*, deadline: float, auto_scan: bool) -> _ScanCandidates:
    """可移植地发现 ``preferences.xml``（只读、有界、可缓存）。

    * **固定候选**：``LAUNCHER_EXTRA_PREFERENCES`` + 每个环境变量根下的
      ``<root>\\<厂商>\\GameCenter\\preferences.xml``（逐个 ``is_file``，不枚举目录）；
    * **环境变量根**（仅 ``auto_scan=True``）：下钻 ≤2 层找 ``*GameCenter*`` 目录；
    * **固定盘**（仅 ``auto_scan=True``）：``X:\\*\\GameCenter`` / ``X:\\*\\*\\GameCenter``；
      与扫描段共用 :func:`_scan_dir_entries`（2000 项上限 + deadline + 跳过 junction）。

    自身预算 :data:`LAUNCHER_BUDGET_SECONDS` 与调用方 deadline 取小；结果进同一份
    :data:`_SCAN_CACHE`（同一批环境变量根 + 同样开关才命中），**超时 / 截断不缓存**。
    """
    env_roots = _launcher_env_root_paths()
    cache_key = (
        "launcher-preferences",
        "auto" if auto_scan else "fixed",
        *sorted(os.path.normcase(str(path)) for path in env_roots),
        *sorted(os.path.normcase(_absolute(_clean_path(item)) or str(item)) for item in LAUNCHER_EXTRA_PREFERENCES),
    )
    now = time.monotonic()
    if now >= deadline:
        # 调用方已经超时：连缓存都不查（与扫描段同一口径）。
        return _ScanCandidates(timed_out=True)
    cached = _SCAN_CACHE.get(cache_key)
    if cached is not None and now - cached[0] <= SCAN_CACHE_SECONDS:
        cached_result = cached[1]
        if not (cached_result.timed_out or cached_result.truncated):
            return _copy_scan_result(cached_result)

    scan_deadline = min(deadline, now + LAUNCHER_BUDGET_SECONDS)
    stats = _ScanStats()
    found: _ScanCandidates = _ScanCandidates()
    seen_paths: set[str] = set()

    def remember(path: Path) -> None:
        key = os.path.normcase(str(path))
        if key in seen_paths:
            return
        seen_paths.add(key)
        found.append(str(path))
        found.provenance.append(str(path))

    # ① 固定候选文件：不枚举目录，只 stat 单个文件（auto_scan=false 也允许）。
    for path in _launcher_fixed_preference_files():
        if _scan_expired(scan_deadline):
            stats.timed_out = True
            break
        try:
            if path.is_file():
                remember(path)
        except OSError:
            continue

    # ② 环境变量根下的 `*GameCenter*\preferences.xml`：auto_scan=false 时整段不做。
    if auto_scan and not stats.timed_out:
        for root in env_roots:
            if _scan_expired(scan_deadline):
                stats.timed_out = True
                break
            _collect_launcher_preferences(root, stats, scan_deadline, remember)

    # ③ 固定盘泛查：与扫描段共用一条有界扫描。
    if auto_scan and not stats.timed_out:
        drives = [_drive_root(drive) for drive in _fixed_drives()]
        _collect_launcher_drives(drives, stats, scan_deadline, remember)

    result = _ScanCandidates(
        found,
        found.provenance,
        scanned_dirs=stats.scanned_dirs,
        timed_out=stats.timed_out,
        truncated=stats.truncated,
    )
    if not (result.timed_out or result.truncated):
        _SCAN_CACHE[cache_key] = (time.monotonic(), _copy_scan_result(result))
    return result


def _launcher_env_root_paths() -> list[Path]:
    """``%ProgramFiles%`` 等环境变量根里**真实存在**的目录（去重、保序）。"""
    roots: list[Path] = []
    seen: set[str] = set()
    for name in LAUNCHER_ENV_ROOTS:
        try:
            raw = os.environ.get(name, "")
        except Exception:  # pragma: no cover - 环境变量表坏掉才会走到
            continue
        cleaned = _clean_path(raw)
        if not cleaned:
            continue
        path = Path(cleaned)
        try:
            if not path.is_dir():
                continue
        except OSError:  # pragma: no cover - 权限拒绝 / 坏路径
            continue
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        roots.append(path)
    return roots


def _launcher_fixed_preference_files() -> list[Path]:
    """固定的小候选文件（不递归、不枚举目录）：额外候选 + 各根下的厂商路径。"""
    files: list[Path] = []
    for item in LAUNCHER_EXTRA_PREFERENCES:
        cleaned = _clean_path(item)
        absolute = _absolute(cleaned) if cleaned else ""
        if absolute:
            files.append(Path(absolute))
    for root in _launcher_env_root_paths():
        for vendor in LAUNCHER_VENDOR_DIRS:
            files.append(root / vendor / "GameCenter" / LAUNCHER_PREFERENCES_NAME)
    return files


def _remember_launcher_preferences(directory: Path, remember: Callable[[Path], None]) -> bool:
    """``directory`` 是 ``*GameCenter*`` 目录时，把里面的 preferences.xml 记下来。

    → 目录名是否命中（命中但文件不存在也返回 ``True``，调用方不必再往下钻）。
    """
    if LAUNCHER_GAMECENTER_HINT not in directory.name.lower():
        return False
    preferences = directory / LAUNCHER_PREFERENCES_NAME
    try:
        if not preferences.is_file():
            return True
    except OSError:
        return True
    remember(preferences)
    return True


def _collect_launcher_preferences(
    root: Path, stats: _ScanStats, deadline: float, remember: Callable[[Path], None]
) -> None:
    """环境变量根下找 ``*GameCenter*`` 目录（≤2 层），命中就看里面的 preferences.xml。"""
    for child in _scan_dir_entries(root, stats, deadline):
        if _scan_expired(deadline):
            stats.timed_out = True
            return
        if _remember_launcher_preferences(child, remember):
            continue
        if _scan_expired(deadline):
            stats.timed_out = True
            return
        for grandchild in _scan_dir_entries(child, stats, deadline):
            if _scan_expired(deadline):
                stats.timed_out = True
                return
            _remember_launcher_preferences(grandchild, remember)


def _collect_launcher_drives(
    drives: list[str], stats: _ScanStats, deadline: float, remember: Callable[[Path], None]
) -> None:
    """固定盘泛查：先 ``X:\\*\\GameCenter``（浅、便宜），再 ``X:\\*\\*\\GameCenter``。

    两遍都只列到通配那一层，``GameCenter`` 用一次 ``is_file`` 直接探测（与 ``glob``
    对固定末段的处理一致）—— 不把整个三级目录都列一遍。浅层先跑完所有盘：
    已知的 360 / WGC 布局都在浅层，先深后浅会让慢盘把浅层命中挤掉。
    """
    if 1 in LAUNCHER_DRIVE_DEPTHS:
        for drive in drives:
            if _scan_expired(deadline):
                stats.timed_out = True
                return
            for top in _scan_dir_entries(drive, stats, deadline):
                if _scan_expired(deadline):
                    stats.timed_out = True
                    return
                # ``X:\\GameCenter``（少一层通配）顺手也认。
                _remember_launcher_preferences(top, remember)
                _remember_launcher_preferences(top / LAUNCHER_GAMECENTER_NAME, remember)
    if 2 in LAUNCHER_DRIVE_DEPTHS:
        for drive in drives:
            if _scan_expired(deadline):
                stats.timed_out = True
                return
            for top in _scan_dir_entries(drive, stats, deadline):
                if _scan_expired(deadline):
                    stats.timed_out = True
                    return
                for child in _scan_dir_entries(top, stats, deadline):
                    if _scan_expired(deadline):
                        stats.timed_out = True
                        return
                    _remember_launcher_preferences(child / LAUNCHER_GAMECENTER_NAME, remember)


def _launcher_clues_from_file(path: str) -> list[str]:
    """读一个 ``preferences.xml`` → 三种线索的原始字符串（读不到 / 解析失败 → ``[]``）。"""
    text = _read_text(Path(path))
    if text is None:
        return []
    return _launcher_clues(text)


def _launcher_clues(text: str) -> list[str]:
    """从启动器配置文本里抽三种线索（只做抽取，**不判**路径像不像游戏根）。"""
    try:
        tree = ET.fromstring(text.strip())
    except (ET.ParseError, ValueError):
        return []
    except Exception:  # pragma: no cover - 防御性
        return []
    clues: list[str] = []
    for node in tree.iter():
        name = _xml_local_name(node)
        if name == "games":
            for game in node:
                if _xml_local_name(game) != "game":
                    continue
                for field in game:
                    if _xml_local_name(field) == "working_dir":
                        clues.append(field.text or "")
        elif name == "selectedgames":
            # ``<selectedGames><WOT>D:\...</WOT></selectedGames>``（key 就是游戏代号）。
            for child in node:
                if _xml_local_name(child) == "wot":
                    clues.append(child.text or "")
        elif name == "current_game":
            clues.append(node.text or "")
    cleaned = (_clean_path(clue) for clue in clues)
    return [clue for clue in cleaned if clue]


def _launcher_label(preferences_path: str) -> str:
    """配置文件的出品方标签（note 用）：360 战游平台 / WGC 直营服 / 泛称。"""
    lowered = preferences_path.lower()
    if "360" in lowered:
        return "360 启动器配置"
    if "wargaming.net" in lowered:
        return "WGC 启动器配置"
    return "启动器配置"


def _scan_candidates(drives: object = None, *, deadline: float | None = None) -> _ScanCandidates:
    """固定盘剪枝扫描主体（800ms 预算 / 单目录 2000 项 / 5 分钟缓存）。

    缓存键 = 本次盘根**排序去重后**的集合（``normcase``，对盘序不敏感）；空结果也缓存，
    避免反复扫空。**超时 / 截断的结果不写缓存、命中缓存时也跳过** —— 不完整的结果会让
    「重新检测」永远拿回同一份部分结果。
    """
    roots = _scan_roots(drives)
    cache_key = tuple(sorted({os.path.normcase(root) for root in roots}))
    now = time.monotonic()
    if deadline is not None and now >= deadline:
        # 调用方明确说"已经超时"：连缓存都不查，直接按超时返回（不写缓存）。
        return _ScanCandidates(timed_out=True)
    cached = _SCAN_CACHE.get(cache_key)
    if cached is not None and now - cached[0] <= SCAN_CACHE_SECONDS:
        cached_result = cached[1]
        if not (cached_result.timed_out or cached_result.truncated):
            return _copy_scan_result(cached_result)

    scan_deadline = now + SCAN_BUDGET_SECONDS
    if deadline is not None:
        scan_deadline = min(scan_deadline, deadline)
    stats = _ScanStats()
    found = _ScanCandidates()
    seen: set[str] = set()
    for drive in roots:
        if _scan_expired(scan_deadline):
            stats.timed_out = True
            break
        for top in _scan_top_dirs(drive, stats, scan_deadline):
            if stats.timed_out or _scan_expired(scan_deadline):
                stats.timed_out = True
                break
            for child in _scan_children(top, stats, scan_deadline):
                if stats.timed_out or _scan_expired(scan_deadline):
                    stats.timed_out = True
                    break
                name = child.name.lower()
                if "world_of_tanks" not in name and "world_of_tank" not in name:
                    continue
                path = str(child)
                path_key = os.path.normcase(path)
                if path_key in seen:
                    continue
                if not _looks_like_game_root(path):
                    continue
                seen.add(path_key)
                found.append(path)
                found.provenance.append("盘符扫描")
            if stats.timed_out:
                break

    result = _ScanCandidates(
        found,
        found.provenance,
        scanned_dirs=stats.scanned_dirs,
        timed_out=stats.timed_out,
        truncated=stats.truncated,
    )
    if not (result.timed_out or result.truncated):
        _SCAN_CACHE[cache_key] = (time.monotonic(), _copy_scan_result(result))
    return result


def _scan_expired(deadline: float) -> bool:
    return time.monotonic() >= deadline


def _scan_roots(drives: object = None) -> list[str]:
    """扫描的盘根：``None`` = 本机固定盘；否则用注入的（测试）。"""
    if drives is None:
        return [_drive_root(root) for root in _fixed_drives()]
    if isinstance(drives, (str, os.PathLike)):
        cleaned = _clean_path(drives)
        return [_drive_root(cleaned)] if cleaned else []
    try:
        return [_drive_root(cleaned) for cleaned in (_clean_path(item) for item in drives) if cleaned]  # type: ignore[union-attr]
    except TypeError:
        return []


def _drive_root(root: str) -> str:
    """``D:`` → ``D:\\``（``Path("D:")`` 是"D 盘当前目录"，不是盘根，会拼出相对路径）。"""
    text = root.strip()
    if len(text) == 2 and text[1] == ":" and text[0].isalpha():
        return text + os.sep
    return text


#: ``FILE_ATTRIBUTE_REPARSE_POINT``：junction / 符号链接 / 挂载点的重解析点标记。
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _is_reparse_point(entry: os.DirEntry) -> bool:
    """这个目录条目是不是重解析点（junction / 符号链接）→ 不跟进去。

    ⛔ 固定盘白名单挡不住 junction：一个指向网络盘 / 慢盘的 junction 能把扫描带出本地，
    绕过 ``GetDriveTypeW == 3`` 与 timeout / 条目上限。取不到属性时按"是"处理（宁可不进）。
    """
    try:
        stat = entry.stat(follow_symlinks=False)
    except OSError:  # pragma: no cover - 权限拒绝 / 坏条目
        return True
    return bool(int(getattr(stat, "st_file_attributes", 0)) & FILE_ATTRIBUTE_REPARSE_POINT)


def _scan_dir_entries(path: object, stats: _ScanStats, deadline: float) -> list[Path]:
    """``os.scandir`` 列目录：单目录最多 :data:`SCAN_MAX_ENTRIES` 项，超时/超限写进 ``stats``。

    ⛔ 不跟随符号链接 / junction（``is_dir(follow_symlinks=False)`` + 重解析点检查），
    扫描永远只在本地固定盘自己的目录树里走。
    """
    entries: list[Path] = []
    try:
        with os.scandir(path) as iterator:  # type: ignore[arg-type]
            stats.scanned_dirs += 1
            for index, entry in enumerate(iterator, start=1):
                if index > SCAN_MAX_ENTRIES:
                    stats.truncated = True
                    break
                if index % 256 == 0 and _scan_expired(deadline):
                    stats.timed_out = True
                    break
                try:
                    if entry.is_dir(follow_symlinks=False) and not _is_reparse_point(entry):
                        entries.append(Path(entry.path))
                except OSError:  # pragma: no cover - 权限拒绝 / 坏条目
                    continue
    except OSError:
        return []
    return sorted(entries, key=lambda item: item.name.lower())


def _scan_top_dirs(drive: str, stats: _ScanStats, deadline: float) -> list[Path]:
    """盘根下**白名单**里的第一层目录（排序保证结果稳定）。"""
    children = _scan_dir_entries(drive, stats, deadline)
    return [child for child in children if child.name.strip().lower() in SCAN_TOP_DIR_NAMES]


def _scan_children(parent: Path, stats: _ScanStats, deadline: float) -> list[Path]:
    """白名单目录下的第二层（:data:`SCAN_MAX_DEPTH` 到此为止，⛔ 不再往下）。"""
    return _scan_dir_entries(parent, stats, deadline)


def _fixed_drives() -> list[str]:
    """本机**本地固定盘**的盘符（``["C:", "D:"]``）；只接受 ``GetDriveTypeW == 3``。

    可移动（2）/ 网络（4）/ 光驱（5）/ 内存盘（6）一律不扫；``ctypes`` 拿不到时
    :func:`_drive_kind` 返回 ``unknown``，同样不扫（宁可不扫，也不扫到大盘/慢盘上）。
    """
    return [root for root in _logical_drive_roots() if _drive_kind(root) == "fixed"]


def _logical_drive_roots() -> list[str]:
    """所有存在的盘符根（``["C:", "D:", ...]``，不带反斜杠）。"""
    roots: list[str] = []
    for letter in string.ascii_uppercase:
        root = f"{letter}:"
        try:
            if os.path.isdir(root + os.sep):
                roots.append(root)
        except OSError:  # pragma: no cover - 防御性
            continue
    return roots


#: ``GetDriveTypeW`` 的返回值 → 人类可读的盘类型。
_DRIVE_KINDS: dict[int, str] = {
    2: "removable",
    3: "fixed",
    4: "network",
    5: "cdrom",
    6: "ramdisk",
}


def _drive_kind(root: str) -> str:
    """盘类型：``fixed`` / ``removable`` / ``network`` / ``cdrom`` / ``ramdisk`` / ``other``。

    ``ctypes`` 不可用（非 Windows）→ ``unknown``；调用方对 ``unknown`` 保持宽容。
    """
    path = _drive_root(root)
    if not path.endswith(os.sep):
        path += os.sep
    try:
        import ctypes  # noqa: PLC0415 - 只有 Windows 才有意义，按需导入

        get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
        get_drive_type.argtypes = [ctypes.c_wchar_p]
        get_drive_type.restype = ctypes.c_uint
        code = int(get_drive_type(path))
    except Exception:  # pragma: no cover - 非 Windows / 被禁
        return "unknown"
    return _DRIVE_KINDS.get(code, "other")


# ===================================================================== 版本 / 目录
def read_client_version(root: object) -> str | None:
    """读 ``<root>\\version.xml`` → ``"2.4.2.1"``；读不到 / 解析不出 → ``None``。

    兼容两种真实写法：① 官方 XML（``<major>2</major>`` 四个字段）；
    ② 纯文本（整份文件就一行版本号）。
    """
    text = _read_text(_path_of(root, VERSION_FILE))
    if text is None:
        return None
    version = _version_from_xml(text)
    if version is not None:
        return version
    return _version_from_text(text)


def mods_dir(root: object, version: object) -> str:
    """``<root>\\res_mods\\<version>\\scripts\\client\\gui\\mods``；版本 / 根目录不合法 → ``""``。"""
    cleaned = _clean_version(version)
    base = _absolute(_clean_path(root))
    if not cleaned or not base:
        return ""
    return str(Path(base).joinpath(RES_MODS_DIR, cleaned, *MODS_RELATIVE))


# ===================================================================== 体检主入口
def probe(root: object = None, version: object = None, *, settings: object = None) -> dict[str, Any]:
    """只读体检，返回结构化 dict（键集恒定：``status`` / ``game_root`` / ``client_version`` /
    ``mods_dir`` / ``installed_version`` / ``files`` / ``manifest`` / ``notes`` /
    ``config_game_dir`` / ``config_game_dir_valid`` / ``config_game_dir_error`` /
    ``config_source`` / ``candidates`` / ``scan_skipped`` / ``scan_timed_out`` /
    ``game_running``）。

    * ``root`` 给了就**只用它**找目录（不再自动发现；``settings`` 仍用于回显配置值）；
    * ``root`` 为 ``None`` 时按「配置 > 启动器配置 > 注册表 > 盘符扫描 > 常见路径」自动找，
      并把**所有**找到的有效目录列进 ``candidates``（v2.80 追加需求：多于一个时不静默取第一个）；
    * ``version`` 给了就**不读** ``version.xml``（测试与"手动指定版本"用）；
    * ``config_game_dir`` = 配置里手填的目录（``""`` = 没配 / 走自动查找）；
      ``config_game_dir_valid`` / ``config_game_dir_error`` = 这个目录**像不像**游戏根
      （判据见 :func:`validate_game_dir`；合法 / 空串时 ``error`` 是空串）；
    * ``config_source`` = 这次找到的目录来自哪儿：``config``（配置有效且用了它）/
      ``config-invalid``（配置无效、**已回退**自动查找）/ ``launcher``（启动器
      ``preferences.xml``）/ ``registry``（卸载信息或 Wargaming 键）/ ``scan``（盘符剪枝扫描）/
      ``common``（写死的常见路径）/ ``""``。``notes`` 里会写清具体是**哪个**配置文件 / 注册表值 /
      扫描命中，面板靠这几项回显「已保存的目录」，并**明确**提示"你填的那个目录没被用"
      （v2.79：以前这种回退是静默的，绿状态 + 自动找到的目录，玩家看不到任何异常）。
    * ``candidates`` = 本次发现到、通过 ``_looks_like_game_root`` 的目录，每项
      ``{"path", "source", "client_version"}``；按来源优先级（config > launcher > registry >
      scan > common）排序、``normcase`` 去重、最多 :data:`MAX_CANDIDATES` 个。
      ``game_root`` 是其中**实际采用**的那个；面板只在 ``len(candidates) > 1`` 时让玩家选。
    * ``game_running`` = 《坦克世界》进程三态：``True`` 正在运行 / ``False`` 确认没在跑 /
      ``None`` 查不出来（非 Windows / 进程查询失败）。只读探测；``None`` 只如实回给面板，
      绝不让体检本身报错。

    ⛔ 不写盘、不联网、不抛异常：外部再兜一层 ``try``，任何意外都降级成 ``no_game``。
    """
    try:
        return _probe(root=root, version=version, settings=settings)
    except Exception as error:  # noqa: BLE001 - 体检绝不许把面板弄挂
        config_game_dir, config_valid, config_error = _config_state(settings)
        return _payload(
            status=STATUS_NO_GAME,
            present_n=0,
            config_game_dir=config_game_dir,
            config_game_dir_valid=config_valid,
            config_game_dir_error=config_error,
            notes=[f"体检时发生意外错误（{type(error).__name__}: {error}），按「没找到游戏」处理。"],
        )


def _probe(root: object, version: object, settings: object) -> dict[str, Any]:
    notes: list[str] = []
    source = SOURCE_UNKNOWN
    candidate_items: list[dict[str, Any]] = []
    scan_fields: dict[str, Any] = {}
    config_game_dir, config_valid, config_error = _config_state(settings)
    # 面板回显的三件套：**每个出口都要带**（键集恒定，少一个面板就得写 ``?.``）。
    config_fields: dict[str, Any] = {
        "config_game_dir": config_game_dir,
        "config_game_dir_valid": config_valid,
        "config_game_dir_error": config_error,
    }
    if root is None:
        discovery = _discover_game_roots(settings, (config_game_dir, config_valid, config_error))
        root_path = discovery.root
        found_source = discovery.source
        found_provenance = discovery.provenance
        candidate_items = discovery.candidates
        notes.extend(discovery.scan_notes)
        scan_fields: dict[str, Any] = {
            "scan_skipped": discovery.scan_skipped,
            "scan_timed_out": discovery.scan_timed_out,
        }
        if root_path is None:
            # 「配置无效」≠「配置为空」：前者要**说出来**（v2.79）。否则玩家看到的只有
            # 「没找到游戏」，永远不知道是自己填的那个目录坏了。
            source = SOURCE_UNKNOWN if config_valid else SOURCE_CONFIG_INVALID
            # 文案必须与实际尝试一致：auto_scan=false 时启动器段只读固定候选文件、
            # 不枚举目录，扫描 / 常见路径整段没跑 —— 不许写成"盘符扫描也查过"。
            if discovery.scan_skipped:
                searched = "启动器配置、注册表"
            else:
                searched = "启动器配置、注册表、盘符扫描和常见路径"
            if config_valid:
                if config_game_dir:
                    # 理论上到不了（validate 通过了、find 就会用上它）；真到了也不许谎称"配置是空的"。
                    notes.append(
                        f"没找到游戏目录：配置里的 wot_game_dir（{config_game_dir}）这次没用上，"
                        f"{searched}也没有。"
                    )
                else:
                    notes.append(
                        f"没找到游戏目录：配置里的 wot_game_dir 是空的，{searched}也没有。"
                        "在下面把游戏目录填进来（例如 D:\\Games\\World_of_Tanks_CN），或者玩一局看游戏装在哪。"
                    )
            else:
                notes.append(
                    f"配置的游戏目录无效（{config_error}），已回退自动查找：{searched}也没找到游戏目录。"
                )
                notes.append(
                    "把下面那个目录改成一个真正的《坦克世界》安装目录"
                    "（例如 D:\\Games\\World_of_Tanks_CN），或者清空、回到自动查找。"
                )
            return _payload(
                status=STATUS_NO_GAME,
                present_n=0,
                config_source=source,
                candidates=candidate_items,
                notes=notes,
                **scan_fields,
                **config_fields,
            )
        if config_valid:
            source = found_source
        else:
            # 配置无效：**必须**标成 config-invalid（哪怕实际用的是注册表/常见路径），
            # 并且把"已回退到哪个目录"写进 note —— 这就是本次修复要的"不静默"。
            source = SOURCE_CONFIG_INVALID
            notes.append(f"配置的游戏目录无效（{config_error}），已回退自动查找：{root_path}")
        notes.append(f"自动找到游戏目录（来源：{found_provenance}）：{root_path}")
        if len(candidate_items) > 1:
            notes.append(
                f"一共找到 {len(candidate_items)} 个《坦克世界》目录，默认采用来源优先级最高的那个；"
                "在下面「检测到多个游戏目录」里可以换一个。"
            )
    else:
        root_path = _candidate_root(root)
        if root_path is None:
            return _payload(
                status=STATUS_NO_GAME,
                present_n=0,
                notes=[f"目录不存在或不像游戏目录：{root}（找不到 version.xml，也没有 res_mods）。"],
                candidates=candidate_items,
                **scan_fields,
                **config_fields,
            )
        candidate_items = [_candidate_item(root_path, SOURCE_UNKNOWN)]
        notes.append(f"按指定目录体检：{root_path}")

    client_version = _clean_version(version)
    if client_version is not None:
        notes.append(f"客户端版本按调用方传入：{client_version}")
    else:
        client_version = read_client_version(root_path)
        if client_version is not None:
            notes.append(f"客户端版本（version.xml）：{client_version}")
        else:
            fallback = _highest_res_mods_version(root_path)
            if fallback is not None:
                client_version = fallback
                notes.append(f"读不到 version.xml，按 res_mods 下最高的版本目录判定：{fallback}")

    if client_version is None:
        return _payload(
            status=STATUS_MISSING,
            game_root=root_path,
            present_n=0,
            config_source=source,
            candidates=candidate_items,
            notes=[
                *notes,
                "读不到客户端版本（version.xml 缺失或损坏），也无法从 res_mods 反推，"
                "没法定位 res_mods\\<版本>\\scripts\\client\\gui\\mods。",
            ],
            **scan_fields,
            **config_fields,
        )

    client_version, version_note = _effective_version(root_path, client_version)
    if version_note is not None:
        notes.append(version_note)

    mods_path = mods_dir(root_path, client_version)
    missing, empties = _split_expected_files(mods_path)
    present_n = len(EXPECTED_FILES) - len(missing)
    for name in empties:
        notes.append(f"{name} 是 0 字节（等于没装）。")

    installed_version, checked_n, bad, manifest_notes, manifest_missing = _check_manifest(mods_path)
    notes.extend(manifest_notes)

    other_versions = _other_versions_with_files(root_path, client_version)
    if present_n == 0 and other_versions:
        status = STATUS_OUTDATED
        others = "、".join(other_versions)
        notes.append(
            f"当前客户端版本 {client_version} 的 mods 目录里没有 mod 文件，但 {others} 里有 —— "
            "客户端更新后版本号变了，需要把 mod 重新放进新版本目录。"
        )
    elif present_n == 0:
        status = STATUS_MISSING
        notes.append(f"没找到任何 mod 文件：{mods_path} 不存在或为空。")
    elif missing:
        status = STATUS_PARTIAL
        notes.append(f"mod 文件不全：缺 {len(missing)} 个（缺 .pyc 游戏直接读不进来，缺 json 会让部分话术退化）。")
    elif bad:
        status = STATUS_OUTDATED
        notes.append(
            f"文件都在，但有 {len(bad)} 个文件的 sha256 与 mod_manifest.json 对不上："
            "多半是旧版覆盖不彻底或手动改过，建议整包重装。"
        )
    else:
        status = STATUS_OK
        if manifest_missing:
            # manifest 只覆盖了一部分期望文件（甚至一个都没列）：剩下的没做哈希校验，
            # **不许**说"全部对得上"，也不许说成"没有 manifest"。
            notes.append(
                f"mod 文件齐全；mod_manifest.json 只覆盖了 {checked_n}/{len(EXPECTED_FILES)} 个期望文件"
                f"（未收录：{'、'.join(manifest_missing)}），其余文件没有做哈希校验。"
            )
        elif checked_n:
            notes.append("mod 文件齐全，manifest 哈希全部对得上。")
        else:
            notes.append("mod 文件齐全（没有 mod_manifest.json，未做哈希校验）。")

    return _payload(
        status=status,
        game_root=root_path,
        client_version=client_version,
        mods_path=mods_path,
        installed_version=installed_version,
        missing=missing,
        checked_n=checked_n,
        bad=bad,
        manifest_missing=manifest_missing,
        config_source=source,
        candidates=candidate_items,
        notes=notes,
        **scan_fields,
        **config_fields,
    )


# ===================================================================== 内部：文件系统（全部只读、全部兜异常）
def _game_running() -> bool | None:
    """《坦克世界》进程三态（只读；任何异常都降级成 ``None``）。

    ``mod_install`` 在模块顶层反向导入本模块，所以这里**惰性导入**，避免循环导入。
    三态含义：``True`` 正在运行 / ``False`` 确认没在跑 / ``None`` 查不出来（非 Windows、
    进程快照或枚举失败）。``None`` 不是 ``False``：写盘闸（``check_game_gate``）仍旧拒绝，
    但体检只如实带出这个字段，不因此报错。
    """
    try:
        from . import mod_install

        running = mod_install.game_running()
    except Exception:  # noqa: BLE001 - 查不出来只代表"不知道"，不能让体检失败
        return None
    return running if isinstance(running, bool) else None


def _payload(
    *,
    status: str,
    game_root: str | None = None,
    client_version: str | None = None,
    mods_path: str | None = None,
    installed_version: str | None = None,
    missing: object = (),
    present_n: int | None = None,
    checked_n: int = 0,
    bad: object = (),
    manifest_missing: object = (),
    config_game_dir: object = "",
    config_game_dir_valid: object = True,
    config_game_dir_error: object = "",
    config_source: object = SOURCE_UNKNOWN,
    candidates: object = (),
    scan_skipped: object = False,
    scan_timed_out: object = False,
    notes: object = (),
) -> dict[str, Any]:
    """统一出口：**键集恒定**（少一个键，面板那边就得写一堆 ``?.``）。

    ``present_n`` 默认按"期望数 − 缺失数"算；只有"压根没开始看"（没找到游戏 /
    没有客户端版本）才显式传 ``0`` —— 那种情况说"缺 9 个"是假话（一个目录都没数过）。

    ``config_game_dir`` / ``config_game_dir_valid`` / ``config_game_dir_error`` /
    ``config_source`` 是给面板回显用的：配置里手填的目录、它像不像游戏根（不像时
    原因是什么），以及这次找到的目录来自哪儿（见 :data:`SOURCE_CONFIG` 那六个码）。
    ``candidates`` 是本次发现到的**全部**有效目录（最多 :data:`MAX_CANDIDATES` 个，
    按来源优先级排序；``game_root`` 是其中被采用的那个）—— 面板只在多于一个时渲染下拉。
    ``scan_skipped`` / ``scan_timed_out`` 说明扫描段这次是**关了**还是**超时**了；
    具体原因（含扫了多少个目录）在 ``notes`` 里。``game_running`` 是游戏进程三态
    （``True`` / ``False`` / ``None``，见 :func:`_game_running`），只读且不参与体检结论。

    ``manifest.checked_n`` 只数 :data:`EXPECTED_FILES` 里被 manifest 列出并核对过的文件
    （上限恒为 9）；``manifest.missing`` 是 manifest **没收录**的期望文件（它们没有哈希校验）。
    """
    missing_list = [str(name) for name in missing]
    manifest_missing_list = [str(name) for name in manifest_missing]
    candidate_items = [dict(item) for item in candidates]  # type: ignore[arg-type]
    if present_n is None:
        present_n = len(EXPECTED_FILES) - len(missing_list)
    return {
        "status": status,
        "game_root": game_root,
        "client_version": client_version,
        "mods_dir": mods_path,
        "installed_version": installed_version,
        "files": {
            "expected_n": len(EXPECTED_FILES),
            "present_n": max(0, int(present_n)),
            "missing": missing_list,
        },
        "manifest": {
            "checked_n": int(checked_n),
            "bad": list(bad),
            "missing": manifest_missing_list,
        },
        "config_game_dir": str(config_game_dir or ""),
        "config_game_dir_valid": bool(config_game_dir_valid),
        "config_game_dir_error": str(config_game_dir_error or ""),
        "config_source": str(config_source or SOURCE_UNKNOWN),
        "candidates": candidate_items,
        "scan_skipped": bool(scan_skipped),
        "scan_timed_out": bool(scan_timed_out),
        "game_running": _game_running(),
        "notes": [str(note) for note in notes],
    }


def _split_expected_files(mods_path: str) -> tuple[list[str], list[str]]:
    """→ ``(缺失的文件名, 0 字节的文件名)``；目录不存在时全是"缺失"。"""
    missing: list[str] = []
    empties: list[str] = []
    base = Path(mods_path) if mods_path else None
    for name in EXPECTED_FILES:
        state = _file_state(base, name)
        if state == "empty":
            empties.append(name)
            missing.append(name)
        elif state != "ok":
            missing.append(name)
    return missing, empties


def _file_state(base: Path | None, name: str) -> str:
    """``ok`` / ``empty`` / ``absent`` / ``error``（权限拒绝也归 ``error``，按缺失处理）。"""
    if base is None:
        return "absent"
    try:
        target = base / name
        if not target.is_file():
            return "absent"
        return "ok" if target.stat().st_size > 0 else "empty"
    except OSError:
        return "error"
    except Exception:  # pragma: no cover - 极端路径 / 坏文件名
        return "error"


def _check_manifest(mods_path: str) -> tuple[str | None, int, list[dict[str, str]], list[str], list[str]]:
    """读 ``mod_manifest.json`` 并逐项比对。

    → ``(mod 版本, 已核对的期望文件数, 坏项, notes, manifest 未收录的期望文件)``。

    ``checked_n`` 只数 :data:`EXPECTED_FILES` 里**被 manifest 列出并核对过**的文件
    （所以上限恒为 9；manifest 里的额外文件照样校验、照样进 ``bad``）。
    ``not_in_manifest`` 是 manifest **没收录**的期望文件 —— 它们没有做哈希校验，
    调用方不许把它们算进"全部对得上"。没有 manifest / manifest 读不出来时返回空列表
    （那种情况由 notes 明说"跳过哈希校验"，不是 manifest 漏项）。

    ``bad`` 每项形如 ``{"name": "wot_copilot_events.pyc", "reason": "sha256_mismatch"}``，
    ``reason`` 只有四个值：``missing``（本地没有）/ ``sha256_mismatch`` / ``bad_name``（路径不合法）/
    ``bad_entry``（manifest 里这条本身缺字段）。
    """
    notes: list[str] = []
    if not mods_path:
        return None, 0, [], notes, []
    manifest_path = Path(mods_path) / MOD_MANIFEST_NAME
    try:
        if not manifest_path.is_file():
            notes.append("没看到 mod_manifest.json：只能检查「文件在不在」，不校验哈希（发布 zip 里才有它）。")
            return None, 0, [], notes, []
    except OSError:
        return None, 0, [], notes, []
    try:
        # ⚠️ 必须 ``utf-8-sig``：Windows 上写出来的 manifest 可能带 BOM，用 ``utf-8`` 解码会
        # 直接 ValueError → 体检静默跳过哈希（"装得上、卸不掉、查不出"）。全仓三处读取器
        # （这里 / ``mod_install.read_installed_manifest`` / ``mod_install.validate_zip``）同一口径。
        document = json.loads(manifest_path.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, ValueError) as error:
        notes.append(f"mod_manifest.json 读不出来（{type(error).__name__}）：跳过哈希校验。")
        return None, 0, [], notes, []
    except Exception:  # pragma: no cover - 防御性
        notes.append("mod_manifest.json 读不出来：跳过哈希校验。")
        return None, 0, [], notes, []
    if not isinstance(document, Mapping):
        notes.append("mod_manifest.json 不是对象：跳过哈希校验。")
        return None, 0, [], notes, []

    raw_version = document.get("version")
    installed_version = raw_version.strip() if isinstance(raw_version, str) and raw_version.strip() else None
    entries = document.get("files")
    if not isinstance(entries, list):
        notes.append("mod_manifest.json 里没有 files 列表：跳过哈希校验。")
        return installed_version, 0, [], notes, []

    bad: list[dict[str, str]] = []
    listed: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            bad.append({"name": str(entry), "reason": "bad_entry"})
            continue
        name = entry.get("name")
        digest = entry.get("sha256")
        if not isinstance(name, str) or not name or not isinstance(digest, str) or not digest.strip():
            bad.append({"name": str(name or ""), "reason": "bad_entry"})
            continue
        # 只认"裸文件名"：manifest 的 name 是 zip 内的扁平名字，带路径的一律当坏项
        # （既能挡住坏 manifest，也挡住 `..\..\` 这种越界读）。
        if os.path.basename(name) != name or name in {".", ".."}:
            bad.append({"name": name, "reason": "bad_name"})
            continue
        actual = _sha256_file(Path(mods_path) / name)
        if name in EXPECTED_FILES:
            listed.add(name)
        if actual is None:
            bad.append({"name": name, "reason": "missing"})
        elif actual.lower() != digest.strip().lower():
            bad.append({"name": name, "reason": "sha256_mismatch"})
    not_in_manifest = [name for name in EXPECTED_FILES if name not in listed]
    return installed_version, len(listed), bad, notes, not_in_manifest


def _sha256_file(path: Path) -> str | None:
    """整文件 sha256（分块读，1MB 一块）；读不了 → ``None``（**不抛异常**）。"""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return None
    except Exception:  # pragma: no cover - 防御性
        return None
    return digest.hexdigest()


# ===================================================================== 内部：路径 / 版本小工具
def _clean_path(value: object) -> str:
    """路径收口：收 ``str`` / ``os.PathLike``，去空白 / 去成对引号 / 展开环境变量与 ``~``。"""
    if hasattr(value, "__fspath__"):
        # Path / PurePath 等：统一转成字符串再走下面那套（``str(Path)`` 在 Windows 上是反斜杠）。
        try:
            value = os.fspath(value)
        except Exception:  # pragma: no cover - 坏掉的 __fspath__ 不该把体检弄挂
            return ""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    if not text:
        return ""
    try:
        text = os.path.expandvars(os.path.expanduser(text))
    except (OSError, ValueError):  # pragma: no cover - 环境变量表坏掉才会走到
        return ""
    return text.strip()


def _absolute(path: str) -> str:
    if not path:
        return ""
    try:
        return os.path.abspath(path)
    except (OSError, ValueError):
        return ""


def _path_of(root: object, *parts: str) -> Path | None:
    base = _absolute(_clean_path(root))
    if not base:
        return None
    return Path(base).joinpath(*parts)


def _candidate_root(candidate: object) -> str | None:
    """把候选收成「**存在**且像个游戏目录」的绝对路径；收不出来 → ``None``。

    宽容两件事：① 给的是 ``WorldOfTanks.exe`` 之类的文件 → 用它的父目录；
    ② 给的是上一级（``D:\\Games``）而下面正好有个 ``*World_of_Tanks*`` 子目录 → 往里走一层。
    """
    path = _absolute(_clean_path(candidate))
    if not path:
        return None
    try:
        base = Path(path)
        if base.is_file():
            base = base.parent
        if not base.is_dir():
            return None
    except OSError:
        return None
    text = str(base)
    if _looks_like_game_root(text):
        return text
    return _descend_to_game_root(base)


def _looks_like_game_root(path: str) -> bool:
    """判据只有两条：有 ``version.xml``，或有 ``res_mods`` 目录（两者有其一就够）。"""
    try:
        base = Path(path)
        return base.is_dir() and ((base / VERSION_FILE).is_file() or (base / RES_MODS_DIR).is_dir())
    except OSError:
        return False


def _descend_to_game_root(parent: Path) -> str | None:
    try:
        children = sorted((child for child in parent.iterdir() if child.is_dir()), key=lambda p: p.name.lower())
    except OSError:
        return None
    for child in children:
        name = child.name.lower()
        if "world_of_tanks" in name or "world_of_tank" in name:
            if _looks_like_game_root(str(child)):
                return str(child)
    return None


def _clean_version(value: object) -> str | None:
    """只认 ``2.4.2.1`` 这种（2~4 段纯数字）；其它一律 ``None``。

    **这条同时是安全闸**：版本号会拼进路径，``..\\..`` / 盘符 / 通配符都不许过。
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 32:
        return None
    parts = text.split(".")
    if not 2 <= len(parts) <= 4:
        return None
    if any(not part.isdigit() or len(part) > 4 for part in parts):
        return None
    return text


def _version_sort_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split("."))


def _res_mods_versions(root: object) -> list[str]:
    """``<root>\\res_mods`` 下所有**合法版本号**目录名（降序）。"""
    base = _path_of(root, RES_MODS_DIR)
    if base is None:
        return []
    try:
        names = [child.name for child in base.iterdir() if child.is_dir()]
    except OSError:
        return []
    versions = [name for name in names if _clean_version(name) is not None]
    return sorted(versions, key=_version_sort_key, reverse=True)


def _highest_res_mods_version(root: object) -> str | None:
    versions = _res_mods_versions(root)
    return versions[0] if versions else None


def _effective_version(root: object, version: str) -> tuple[str, str | None]:
    """把 ``version.xml`` 的版本对齐到 ``res_mods`` 里真实存在的目录 → ``(版本, note)``。

    为什么要这一步：``version.xml`` 有时只写到 ``2.4.2``（``<branch>`` 那种），而
    ``res_mods`` 里是 ``2.4.2.0`` / ``2.4.2.1``（客户端真正加载的是后者，部署脚本
    也是"取最新"）。硬按 ``2.4.2`` 拼路径只会得出"没装 mod"的假结论，所以退一步：
    **同前缀里取最高的那个**，并把这条退让写进 note。

    ⛔ 只做"同前缀收紧"这一种放宽，而且**只对 ≥3 段的版本生效**：两段的 ``2.4`` 前缀
    ``2.4.`` 会同时命中 ``2.4.1.x`` / ``2.4.2.x``（跨 minor），那是真过时，不能对齐。
    """
    versions = _res_mods_versions(root)
    if version in versions:
        return version, None
    if len(version.split(".")) < 3:
        return version, None
    prefix = f"{version}."
    matches = [candidate for candidate in versions if candidate.startswith(prefix)]
    if not matches:
        return version, None
    resolved = matches[0]  # `_res_mods_versions` 已按版本号降序
    return resolved, (
        f"version.xml 给的是 {version}，res_mods 下没有这个目录；"
        f"按同前缀里最高的 {resolved} 判定（客户端实际加载的是它）。"
    )


def _other_versions_with_files(root: object, current: str) -> list[str]:
    """除 ``current`` 之外、mods 目录里**至少有一个非空期望文件**的版本号（"装到旧目录"的证据）。

    ⚠️ 0 字节文件按"等于没装"处理（与 :func:`_split_expected_files` 同一口径）：
    只剩空壳的旧目录不许把状态抬成 ``outdated``。
    """
    found: list[str] = []
    for version in _res_mods_versions(root):
        if version == current:
            continue
        candidate = mods_dir(root, version)
        if not candidate:
            continue
        base = Path(candidate)
        if any(_file_state(base, name) == "ok" for name in EXPECTED_FILES):
            found.append(version)
    return found


#: 单个文本文件的读取上限（1 MiB）：``version.xml`` / 启动器 ``preferences.xml``
#: 都只有几 KB，异常大的文件不该被整个读进内存。
TEXT_READ_LIMIT_BYTES = 1024 * 1024


def _read_text(path: Path | None) -> str | None:
    """读文本：UTF-8(BOM) / 带 BOM 的 UTF-16 / GB18030 三条路；读不了 → ``None``。

    最多读 :data:`TEXT_READ_LIMIT_BYTES`（1 MiB）：超出的部分直接截掉（只用于找版本号 /
    启动器路径，后面截断不影响判据）。⛔ 只读，不建缓存文件。
    """
    if path is None:
        return None
    try:
        with path.open("rb") as handle:
            data = handle.read(TEXT_READ_LIMIT_BYTES)
    except OSError:
        return None
    except Exception:  # pragma: no cover - 防御性
        return None
    encodings = ["utf-8-sig"]
    if data[:2] in {b"\xff\xfe", b"\xfe\xff"}:
        encodings.append("utf-16")
    encodings.append("gb18030")
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def _version_from_xml(text: str) -> str | None:
    """官方 ``version.xml``：先认四字段，再认 ``<version>`` 节点，最后扫全文。

    两种真机形状都要吃：

    * ``<major>2</major>`` …（协议文档描述的形状）；
    * ``<version> v.2.4.2.1 #1013 </version>`` + ``<branch> v2.4.2 </branch>``
      （2026-12-06 在 ``D:\\Games\\World_of_Tanks_CN\\version.xml`` 上实测到的**真实**形状 ——
      必须优先取 ``<version>``，否则 ``<branch>`` 那个少一段的 "2.4.2" 会先被扫到）。
    """
    try:
        root = ET.fromstring(text.strip())
    except (ET.ParseError, ValueError):
        return None
    except Exception:  # pragma: no cover - 防御性
        return None
    parts: list[str] = []
    for tag in _VERSION_XML_TAGS:
        value = _xml_tag_text(root, tag)
        if value is None or not value.isdigit():
            parts = []
            break
        parts.append(value)
    if len(parts) >= 2:
        return _clean_version(".".join(parts))
    # ② ``<version>`` 节点优先（真机 shape）
    for node in root.iter():
        if _xml_local_name(node) == _VERSION_XML_NODE:
            found = _version_in_text(node.text or "")
            if found is not None:
                return found
    # ③ 兜底：按文档顺序扫任意节点的文本
    for node in root.iter():
        found = _version_in_text(node.text or "")
        if found is not None:
            return found
    return None


def _xml_local_name(node: ET.Element) -> str:
    """节点本地名（去命名空间、小写）；不是元素就返回空串。"""
    return node.tag.rsplit("}", 1)[-1].lower() if isinstance(node.tag, str) else ""


def _xml_tag_text(root: ET.Element, tag: str) -> str | None:
    """按本地名找第一个同名节点（XML 可能带命名空间）。"""
    for node in root.iter():
        if _xml_local_name(node) == tag:
            return (node.text or "").strip()
    return None


def _version_from_text(text: str) -> str | None:
    """纯文本 / 半坏的 XML：先删 XML 声明与注释（否则 ``<?xml version="1.0"?>`` 会被误读成 1.0）。"""
    cleaned = _XML_COMMENT_RE.sub(" ", _XML_DECL_RE.sub(" ", text))
    cleaned = _XML_DECLARED_VERSION_RE.sub(" ", cleaned)
    return _version_in_text(cleaned[:4096])


def _version_in_text(text: str) -> str | None:
    """从一段文本里找第一个像版本号的片段（``v.2.4.2.1 #1013`` → ``2.4.2.1``）。"""
    for match in _VERSION_RE.finditer(text):
        cleaned = _clean_version(match.group(1))
        if cleaned is not None:
            return cleaned
    return None


def _read_registry_value(winreg_module: Any, hive: object, subkey: str, value_name: str) -> object:
    """读一个注册表值；键不存在 / 无权限 / 值类型怪 → ``None``（**不抛异常**）。"""
    key = None
    try:
        key = winreg_module.OpenKey(hive, subkey)
        value, _kind = winreg_module.QueryValueEx(key, value_name)
        return value
    except OSError:
        return None
    except Exception:  # pragma: no cover - 防御性
        return None
    finally:
        if key is not None:
            try:
                winreg_module.CloseKey(key)
            except Exception:  # pragma: no cover - 防御性
                pass


def _registry_subkeys(winreg_module: Any, hive: object, subkey: str) -> list[str]:
    """枚举一个注册表键下的子键名（``Uninstall`` 那么用）；键不存在 / 无权限 → ``[]``。"""
    key = None
    names: list[str] = []
    try:
        key = winreg_module.OpenKey(hive, subkey)
        index = 0
        while True:
            try:
                names.append(winreg_module.EnumKey(key, index))
            except OSError:  # 枚举到头（WindowsError 也是 OSError）
                break
            index += 1
    except OSError:
        return []
    except Exception:  # pragma: no cover - 防御性
        return []
    finally:
        if key is not None:
            try:
                winreg_module.CloseKey(key)
            except Exception:  # pragma: no cover - 防御性
                pass
    return names


__all__ = [
    "DISCOVERY_BUDGET_SECONDS",
    "EXPECTED_FILES",
    "EXTRA_FILE_NAMES",
    "FILE_ATTRIBUTE_REPARSE_POINT",
    "LAUNCHER_BUDGET_SECONDS",
    "MAX_CANDIDATES",
    "MOD_DATA_FILES",
    "MOD_MANIFEST_NAME",
    "MOD_PYC_FILES",
    "MODS_RELATIVE",
    "REGISTRY_VALUE_NAMES",
    "SCAN_BUDGET_SECONDS",
    "SCAN_CACHE_SECONDS",
    "SCAN_MAX_DEPTH",
    "SCAN_MAX_ENTRIES",
    "SOURCE_COMMON",
    "SOURCE_CONFIG",
    "SOURCE_CONFIG_INVALID",
    "SOURCE_LAUNCHER",
    "SOURCE_REGISTRY",
    "SOURCE_SCAN",
    "SOURCE_UNKNOWN",
    "STATUSES",
    "STATUS_MISSING",
    "STATUS_NO_GAME",
    "STATUS_OK",
    "STATUS_OUTDATED",
    "STATUS_PARTIAL",
    "candidates_from_common_paths",
    "candidates_from_config",
    "candidates_from_launcher",
    "candidates_from_registry",
    "candidates_from_scan",
    "candidates_from_uninstall",
    "configured_game_dir",
    "find_game_root",
    "mods_dir",
    "probe",
    "read_client_version",
    "validate_game_dir",
]
