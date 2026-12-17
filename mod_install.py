"""阶段 2：mod 一键安装 / 更新 / 卸载（**纯函数 + 可注入网络与时间**）。

这个模块只做一件事：把「下载 → 校验 → 解压 → 写入游戏目录」这条链做对，并且每一步
都能离线测。它**不** import 宿主 SDK、**不**读插件配置、**不**碰面板；``__init__.py``
负责把配置（``mod_channel`` / ``mod_auto_check``）递进来、把结果递给面板。

## 硬约束（改这个文件之前先读一遍）

* **只写** ``<游戏根>\\res_mods\\<客户端版本>\\scripts\\client\\gui\\mods``，且 resolve 后
  必须仍在这棵 ``res_mods`` 之下（路径闸见 :func:`_target_dir`）；
* **只写** :data:`WRITABLE_FILE_NAMES` 里的名字 —— 9 个固定名（:data:`mod_probe.EXPECTED_FILES`，
  6 pyc + 3 json）+ :data:`mod_probe.EXTRA_FILE_NAMES`（``LICENSE.txt``，真实发布包每次都有）
  **加** ``mod_manifest.json``（共 11 项）。manifest 里出现别的名字 → 安装直接拒绝
  （``unexpected_file``，且在备份之前就拒）；卸载遇到越界名**跳过不删**；
* 写盘前**先备份**同名文件到 ``backup/<YYYYmmdd_HHMMSS>/``（同一秒第二次安装追加 ``-1``/``-2``，
  绝不复用目录），任何一步失败 → **回滚**（同目录 tmp + ``os.replace``）；
* 卸载**只删**白名单内的文件 + manifest，**绝不删目录**；
* 网络只允许 **HTTPS + 白名单域名**，重定向 ≤ :data:`MAX_REDIRECTS` 次；整条链受**总 deadline**
  约束（:data:`CHECK_BUDGET_S` / :data:`INSTALL_BUDGET_S`），超时主动中止并清掉 ``.part``；
* 同进程的 install / uninstall 由模块级 :data:`_INSTALL_LOCK` **串行化**，临时文件名由
  ``tempfile.mkstemp`` 生成（同进程多线程也不会撞名）；
* **不用** ``subprocess`` / ``os.startfile`` / ``shell``：查游戏进程走 ``ctypes``
  Toolhelp32，且**绝不杀进程**。**游戏进程闸 fail-closed**：非 Windows / 查不到进程列表 →
  ``game_check_failed``（“无法确认游戏是否在运行”）→ **拒绝写盘**，绝不把“不知道”当“没在跑”。

## 为什么每个函数都收 ``fetcher`` / ``now``

网络与时钟是测试里唯一不确定的两样东西。这里把它们收成参数（默认值才是真的 urllib /
``datetime.now()``），于是 ``tests/test_mod_install.py`` 可以只用假响应跑完整条链，
**一条真实网络请求都不发**。

## 传输协议（``fetcher`` 的契约）

``fetcher(url, timeout) -> Response``：返回对象要有 ``status`` / ``headers``（大小写不敏感
的 ``Mapping``，至少有 ``Location``）以及 ``read(amount)`` / ``close()``。**它自己不跟随
重定向** —— 重定向策略（次数上限 + 每一跳都过白名单）由 :func:`_open` 统一执行，所以
离线假响应也能测到"重定向超过 3 次就拒绝"。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from . import mod_probe
from .mod_probe import MOD_MANIFEST_NAME

# ---------------------------------------------------------------- 发布源 / 渠道
#: ``mod_channel`` 的合法值（与 ``settings.MOD_CHANNELS`` 同一张表；脏值回落 ``auto``）。
CHANNEL_AUTO = "auto"
CHANNELS: tuple[str, ...] = ("gitee", "github")
CONFIGURED_CHANNELS: tuple[str, ...] = (CHANNEL_AUTO, *CHANNELS)

#: ---- 发布源（2026-12-06 实测修正：raw/master 那份**不存在**，两个都 404）----
#:
#: * **GitHub**：``releases/latest/download/latest.json`` 是 GitHub 的**稳定别名** ——
#:   先 302 到当前最新 release 的资产（``*.githubusercontent.com``），直接 200（实测 487 B）。
#: * **Gitee**：没有等价的 latest 别名，要两步：
#:   ① 匿名 GET OpenAPI ``/api/v5/repos/<owner>/<repo>/releases/latest``（200，JSON）取
#:     ``tag_name``（当前 ``v2.05``）；
#:   ② GET ``releases/download/<tag>/latest.json``（200，487 B）。
#:
#: 两步都允许 302（仍 ≤ :data:`MAX_REDIRECTS` 次、仍只走 HTTPS + 白名单）；
#: ⛔ 一个字节都不许写到盘上，tag 只用来拼 URL（见 :func:`_gitee_asset_url`）。
GITHUB_LATEST_URL = "https://github.com/feimaoriji/wot-copilot-data-mod/releases/latest/download/latest.json"
#: Gitee OpenAPI：匿名可读，返回该仓库最新 release 的 JSON（我们只用 ``tag_name``）。
GITEE_RELEASE_API_URL = "https://gitee.com/api/v5/repos/fat-cat-diary/neko_wot_mod/releases/latest"
#: Gitee 资产地址模板（``{tag}`` 会被 :func:`urllib.parse.quote` 转义后再拼）。
GITEE_ASSET_URL_TEMPLATE = (
    "https://gitee.com/fat-cat-diary/neko_wot_mod/releases/download/{tag}/latest.json"
)
#: 渠道 → 该渠道**第一个**请求的地址（Gitee 是 OpenAPI，GitHub 是直接资产）。
#: 只作"入口"用途；Gitee 真正的资产地址是第一步跑完才拼出来的。
LATEST_URLS: dict[str, str] = {
    "gitee": GITEE_RELEASE_API_URL,
    "github": GITHUB_LATEST_URL,
}
#: 渠道码 → 报错里给人看的名字。
CHANNEL_LABELS: dict[str, str] = {"gitee": "Gitee", "github": "GitHub"}
#: ``tag_name`` 的长度上限（只是防呆：真实 tag 形如 ``v2.05``）。
MAX_TAG_CHARS = 100

#: 允许访问的域名（**唯一**的实现；重定向的每一跳也要过这里）。
#:
#: ⚠️ 2026-12-06 实测：Gitee 的 release 资产不是 `gitee.com` 直出 —— 实测跳转链是
#: ``gitee.com/.../releases/download/<tag>/latest.json`` →302→
#: ``gitee.com/.../attach_files/<id>/download/latest.json`` →302→
#: ``foruda.gitee.com/attach_file/.../latest.json``（Gitee 自己的下载 CDN，200）。
#: 不放行 ``*.gitee.com`` 子域的话，Gitee 源**每次**都会在第二跳被自己的白名单挡掉，
#: "auto 先 Gitee" 就是一句空话。这里只放宽到 **gitee.com 的子域**（不是任意域名），
#: 跳转次数仍受 :data:`MAX_REDIRECTS` 约束、仍只走 HTTPS。
ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "gitee.com",
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)
#: Gitee 的子域（release 资产 CDN：``foruda.gitee.com`` 等）。
ALLOWED_GITEE_SUFFIX = ".gitee.com"
#: GitHub 下载 CDN 的后缀（只在配合 :data:`ALLOWED_GITHUB_CDN_PREFIXES` 时成立）。
ALLOWED_HOST_SUFFIX = ".githubusercontent.com"
#: GitHub 下载 CDN 的**已知主机前缀**（审计 P3-A1）：以前这里放行任意
#: ``*.githubusercontent.com``，等于顺带放行 ``raw.githubusercontent.com/<任意用户>/<任意仓库>``
#: 的任意文件。现在只认 GitHub release 资产真正会落到的那几个主机。
ALLOWED_GITHUB_CDN_PREFIXES: tuple[str, ...] = (
    "objects.",
    "release-assets.",
    "github-releases.",
)

#: latest.json 的 schema 前缀（mod 仓发布的是 ``neko_wot_mod/1``）。
LATEST_SCHEMA_PREFIX = "neko_wot_mod/"

# ---------------------------------------------------------------- 写集白名单（唯一来源）
#: 允许写进 mods 目录的**文件名全集**。唯一来源是 :data:`mod_probe.EXPECTED_FILES`
#: （6 个 ``.pyc`` + 3 个 ``.json``）∪ :data:`mod_probe.EXTRA_FILE_NAMES`
#: （``LICENSE.txt``，真实发布包每次打包都带）—— 不在这个集合里的名字，安装拒绝、卸载跳过。
MOD_FILE_NAMES: frozenset[str] = frozenset(mod_probe.EXPECTED_FILES)
#: 真正会落到 mods 目录的名字：9 个固定名 + LICENSE.txt + ``mod_manifest.json``
#: 自己（清单不是 mod 文件）= **11 项**（真实发布包：10 个 payload + manifest）。
WRITABLE_FILE_NAMES: frozenset[str] = (
    MOD_FILE_NAMES | frozenset(mod_probe.EXTRA_FILE_NAMES) | {MOD_MANIFEST_NAME}
)

# ---------------------------------------------------------------- 总预算（秒）
#: 一次「检查更新」的**总**预算（``time.monotonic()`` 起算）。
#:
#: 最坏路径：``auto`` = Gitee（OpenAPI 1 跳 + 资产最多 4 跳）+ GitHub（最多 4 跳）≈ 9 次请求；
#: 每次都给 30 秒的话要 270 秒。靠这个 deadline 把整条链掐在 120 秒内，动作超时 150 秒
#: 才有余量把「超时」原话回给面板（而不是宿主先把动作掐死、后台线程还在跑）。
CHECK_BUDGET_S = 120.0
#: 一次「安装 / 更新」的**总**预算：latest 拉取（≤ :data:`CHECK_BUDGET_S`）+ 下载 20 MB
#: + 逐文件校验 + 写盘 + 体检。动作超时 300 秒覆盖它。
INSTALL_BUDGET_S = 240.0

#: 模块级互斥：install / uninstall **共用**一把锁，同进程（多线程 / 多个面板窗口）串行。
_INSTALL_LOCK = threading.Lock()
#: 下载收尾的极小临界区（fix2 N4）：两个并发下载各写各的 ``mkstemp`` 临时文件，但最终都要
#: ``os.replace`` 到**同一个**正式文件名 —— Windows 上同时改名会撞 ``WinError 5``。
#: 慢的下载 / 读流本身仍不占锁，只把这一次原子改名串起来。
_DOWNLOAD_FINALIZE_LOCK = threading.Lock()

# ---------------------------------------------------------------- 安全闸（数量级）
#: 发布包下载上限：20 MB（0.3 MB 的真实包有 60 倍余量；再大就是打错了源）。
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
#: 解压后总大小上限：50 MB（zip 炸弹在这里断）。
MAX_EXTRACT_BYTES = 50 * 1024 * 1024
#: zip 条目数上限：50（真实发布包 11 个）。
MAX_ZIP_FILES = 50
#: ``latest.json`` 自身的大小上限（防止读进来一个巨大的 HTML 错误页）。
MAX_LATEST_BYTES = 256 * 1024
#: 重定向次数上限（"最多 3 次跳转"，第 4 次直接拒绝）。
MAX_REDIRECTS = 3
#: 每次网络请求的超时（秒）。
DEFAULT_TIMEOUT = 30.0
#: 分块读写的大小（下载边下边算 sha256 的块大小）。
CHUNK_BYTES = 64 * 1024
#: 备份目录的时间戳格式（``backup/<YYYYmmdd_HHMMSS>/``）。
BACKUP_STAMP_FORMAT = "%Y%m%d_%H%M%S"
#: 游戏进程名判据（小写前缀 + ``.exe``）：``WorldOfTanks.exe`` / ``WorldOfTanks_CN.exe`` 都算。
GAME_PROCESS_PREFIX = "worldoftanks"
GAME_PROCESS_SUFFIX = ".exe"

#: 错误原因码（给面板做稳定协议用；**文案**在 :class:`ModInstallError` 的 message 里）。
ERROR_REASONS: tuple[str, ...] = (
    "url_blocked",
    "redirect",
    "network",
    "timeout",
    "bad_latest",
    "size_limit",
    "size_mismatch",
    "sha256_mismatch",
    "bad_zip",
    "unsafe_path",
    "too_many_files",
    "too_large",
    "manifest_missing",
    "manifest_invalid",
    "unexpected_file",
    "zip_entry_missing",
    "version_mismatch",
    "stale_confirm",
    "game_running",
    "game_check_failed",
    "unsupported_platform",
    "no_game",
    "no_version",
    "unsafe_target",
    "write_failed",
    "bad_request",
    "unknown",
)

_VERSION_TEXT_RE = re.compile(r"\d+(?:\.\d+){0,3}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


# ===================================================================== 错误
class ModInstallError(RuntimeError):
    """安装链路上**唯一**的异常类型：``reason`` 是稳定码，``message`` 是给人看的原话。

    调用方（``__init__.py`` 的动作）把 ``str(exc)`` 原样回给面板 —— 面板不解析这句话，
    只显示；要分支判断就认 ``reason``。
    """

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        rolled_back: bool = False,
    ) -> None:
        super().__init__(str(message))
        self.reason = reason if reason in ERROR_REASONS else "unknown"
        self.message = str(message)
        self.details: dict[str, Any] = dict(details or {})
        #: 写盘失败时**是否已经回滚**（其余错误恒为 False）。
        self.rolled_back = bool(rolled_back)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "reason": self.reason,
            "message": self.message,
            "details": dict(self.details),
            "rolled_back": self.rolled_back,
        }


class Response(Protocol):
    """``fetcher`` 返回值的**最小**契约（见模块顶部「传输协议」）。"""

    status: int
    headers: Mapping[str, str]

    def read(self, amount: int = -1) -> bytes:  # pragma: no cover - 仅类型契约
        ...

    def close(self) -> None:  # pragma: no cover - 仅类型契约
        ...


Fetcher = Callable[[str, float], Response]


# ===================================================================== 渠道 / 版本
def resolve_channels(channel: object = CHANNEL_AUTO) -> tuple[str, ...]:
    """``auto`` → ``("gitee", "github")``；单个渠道 → 它自己；脏值 → 同 ``auto``。"""
    text = channel.strip().lower() if isinstance(channel, str) else ""
    if text in CHANNELS:
        return (text,)
    return CHANNELS


def version_key(value: object) -> tuple[int, ...] | None:
    """``"2.05"`` → ``(2, 5)``；读不出数字 → ``None``（不猜版本）。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    match = _VERSION_TEXT_RE.search(value.strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.group(0).split("."))


def is_newer(remote: object, local: object) -> bool:
    """远端是否比本地新；本地读不出来（``None`` / 空串 / 没装）→ ``True``。

    ⛔ 不做"字符串大小比较"：``"2.10"`` 必须大于 ``"2.9"``（真实发布会跨这条线）。
    两边都能解析时按点分数字逐段比；只有一边能解析时，能解析的那边算"知道版本"，
    它比另一边新（不能解析的多半是脏值，绝不允许脏值把更新挡掉）。
    """
    remote_key = version_key(remote)
    local_key = version_key(local)
    if remote_key is None:
        return False
    if local_key is None:
        return True
    width = max(len(remote_key), len(local_key))
    padded_remote = remote_key + (0,) * (width - len(remote_key))
    padded_local = local_key + (0,) * (width - len(local_key))
    return padded_remote > padded_local


# ===================================================================== URL 闸
def _host_allowed(host: str) -> bool:
    """主机白名单：精确主机 / ``*.gitee.com`` / **已知**的 GitHub 下载 CDN 前缀。

    ⛔ 不再放行任意 ``*.githubusercontent.com``（``raw.githubusercontent.com`` 是用户可自行
    创建的仓库内容，不该算发布源）。
    """
    if host in ALLOWED_HOSTS:
        return True
    if host.endswith(ALLOWED_GITEE_SUFFIX):
        return True
    if host.endswith(ALLOWED_HOST_SUFFIX):
        return host.startswith(ALLOWED_GITHUB_CDN_PREFIXES)
    return False


def check_url(url: object) -> str:
    """只放行 **HTTPS + 白名单域名**的绝对地址（判据见 :func:`_host_allowed`）。

    拒绝：非字符串 / 空串 / 非 https / 带用户名密码 / 非 443 端口 / 域名不在白名单
    / 解析不出主机。**重定向的每一跳**也要过这一关（见 :func:`_open`）。
    """
    if not isinstance(url, str) or not url.strip():
        raise ModInstallError("url_blocked", f"发布源地址不合法：{url!r}")
    text = url.strip()
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise ModInstallError("url_blocked", f"发布源地址解析失败（{exc}）：{text}") from exc
    if parts.scheme.lower() != "https":
        raise ModInstallError("url_blocked", f"只允许 HTTPS：{text}")
    if parts.username or parts.password:
        raise ModInstallError("url_blocked", f"发布源地址里不许带账号密码：{text}")
    if port not in (None, 443):
        raise ModInstallError("url_blocked", f"发布源只允许 443 端口：{text}")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise ModInstallError("url_blocked", f"发布源地址没有主机名：{text}")
    if not _host_allowed(host):
        allowed = "、".join(
            sorted(ALLOWED_HOSTS) + ["*.gitee.com", "objects./release-assets./github-releases.*.githubusercontent.com"]
        )
        raise ModInstallError("url_blocked", f"不允许访问这个域名（只允许 {allowed}）：{host}")
    return text


def _header(response: Response, name: str) -> str:
    """取响应头（大小写不敏感；假响应用普通 dict 时两种写法都试）。"""
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return ""
    for key in (name, name.lower(), name.title()):
        value = getter(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _close(response: object) -> None:
    closer = getattr(response, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:  # noqa: BLE001 - 关响应失败不该盖掉真正的错误
            pass


# ---------------------------------------------------------------- 总 deadline
def _deadline_left(deadline: float | None) -> float | None:
    """离总 deadline 还剩多少秒；``None`` = 没设 deadline（不限总时长）。"""
    if deadline is None:
        return None
    return float(deadline) - time.monotonic()


def _check_deadline(deadline: float | None, what: str) -> None:
    """超时 → ``ModInstallError("timeout")``（每跳 / 每块都查一次）。"""
    left = _deadline_left(deadline)
    if left is not None and left <= 0:
        raise ModInstallError(
            "timeout",
            f"{what}超过了这次动作的总时限（{what}被主动中止，不会留半成品；请检查网络后重试）。",
            details={"deadline_exceeded": True},
        )


def _hop_timeout(timeout: float, deadline: float | None) -> float:
    """单次请求的超时：``min(配置值, 离 deadline 的剩余时间)``（至少 0.05 秒）。"""
    left = _deadline_left(deadline)
    if left is None:
        return float(timeout)
    return max(0.05, min(float(timeout), left))


def _no_redirect_opener() -> urllib.request.OpenerDirector:
    """urllib 的 opener：**把 3xx 原样返回**，重定向由 :func:`_open` 自己数。"""

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def http_error_301(self, req, fp, code, msg, headers):
            return fp

        http_error_302 = http_error_301
        http_error_303 = http_error_301
        http_error_307 = http_error_301
        http_error_308 = http_error_301

    return urllib.request.build_opener(_NoRedirect)


def default_fetcher(url: str, timeout: float) -> Response:
    """真的发一次 HTTPS 请求（**不跟随重定向**，由调用方数跳转）。

    只在这里出现 ``urllib.request``（``build_opener`` + ``opener.open``）—— 这是整个插件的
    **唯一**网络出口，也正是 ``plugin.toml`` 里 ``system.network:connect`` 的用途。
    """
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "neko_wot-plugin/0.1 (+https://github.com/Project-N-E-K-O/N.E.K.O)"},
        method="GET",
    )
    opener = _no_redirect_opener()
    return opener.open(request, timeout=timeout)


def _open(
    url: object,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    fetcher: Fetcher | None = None,
    max_redirects: int = MAX_REDIRECTS,
    deadline: float | None = None,
    what: str = "下载",
) -> Response:
    """打开发布源，**最多跳 ``max_redirects`` 次**，每一跳都过 :func:`check_url`。

    重定向到白名单外 / 非 https 的地址 → ``url_blocked``；跳第 4 次 → ``redirect``。
    非 200 的最终响应 → ``network``（把状态码写进原话）。

    每跳开始前查一次 ``deadline``（``time.monotonic()`` 给的总时限），并把**这一跳**的
    超时收紧到"剩余预算"之内 —— 慢网 / 被墙时不会出现"面板已报失败、线程还在跑"。
    ``what`` 由调用方传（拉 ``latest.json`` 时不能报成"下载超过总时限"，那是检查更新的原话）。
    """
    current = check_url(url)
    fetch = fetcher or default_fetcher
    hops = 0
    while True:
        _check_deadline(deadline, what)
        try:
            response = fetch(current, _hop_timeout(timeout, deadline))
        except ModInstallError:
            raise
        except Exception as exc:  # noqa: BLE001 - 网络异常统一成可读原因
            # 这一跳的超时可能被 deadline 收紧过：真的超时了要报 timeout，不是 network。
            _check_deadline(deadline, what)
            raise ModInstallError(
                "network", f"连不上下载源（{type(exc).__name__}: {exc}）：{current}"
            ) from exc
        status = getattr(response, "status", 0)
        try:
            code = int(status)
        except (TypeError, ValueError):
            code = 0
        if code in (301, 302, 303, 307, 308):
            location = _header(response, "Location")
            _close(response)
            if not location:
                raise ModInstallError("redirect", f"下载源返回了 {code} 重定向，但没有 Location：{current}")
            hops += 1
            if hops > max_redirects:
                raise ModInstallError(
                    "redirect",
                    f"重定向超过 {max_redirects} 次，已中止（最后一跳：{current}）",
                    details={"max_redirects": max_redirects},
                )
            current = check_url(urllib.parse.urljoin(current, location))
            continue
        if code != 200:
            _close(response)
            raise ModInstallError("network", f"下载源返回 HTTP {code}：{current}")
        return response


def _read_limited(response: Response, limit: int, *, what: str, deadline: float | None = None) -> bytes:
    """把响应体读进内存，超过 ``limit`` 立即中止（不无限读）；每块查一次 ``deadline``。"""
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            _check_deadline(deadline, f"读取{what}")
            chunk = response.read(CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ModInstallError(
                    "size_limit", f"{what}超过上限（>{limit} 字节），已中止", details={"limit": limit}
                )
            chunks.append(chunk)
    except ModInstallError:
        raise
    except Exception as exc:  # noqa: BLE001 - 读流失败也是网络问题
        raise ModInstallError("network", f"读取{what}时连接中断（{type(exc).__name__}: {exc}）") from exc
    finally:
        _close(response)
    return b"".join(chunks)


def _clean_sha256(value: object) -> str:
    if not isinstance(value, str):
        raise ModInstallError("bad_latest", f"sha256 不是字符串：{value!r}")
    digest = value.strip().lower()
    if _SHA256_RE.fullmatch(digest) is None:
        raise ModInstallError("bad_latest", f"sha256 格式不对（要 64 位十六进制）：{value!r}")
    return digest


def _clean_size(value: object, *, limit: int = MAX_DOWNLOAD_BYTES) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ModInstallError("bad_latest", f"size 不是整数：{value!r}")
    if value <= 0:
        raise ModInstallError("bad_latest", f"size 必须 > 0：{value}")
    if value > limit:
        raise ModInstallError(
            "size_limit",
            f"发布包大小 {value} 字节超过上限 {limit} 字节，拒绝下载",
            details={"size": value, "limit": limit},
        )
    return value


# ===================================================================== latest.json
def _parse_latest(document: object, channel: str) -> dict[str, Any]:
    """校验并收口 ``latest.json``（形状见 mod 仓 ``docs/RELEASE_MOD.md``）。

    必需：``version`` / ``sha256`` / ``size`` / ``urls``；``schema`` 若写了必须是
    ``neko_wot_mod/*``。``urls`` 里**只保留**能过白名单的那几个，一个都不剩 → 拒绝。

    报错原话里不带 URL —— 由 :func:`_with_channel_url` 统一补「渠道 + 具体地址」，
    这样每条失败信息都能回答"哪个源、哪个地址"。
    """
    if not isinstance(document, Mapping):
        raise ModInstallError("bad_latest", "latest.json 不是 JSON 对象")
    schema = document.get("schema")
    if schema is not None:
        if not isinstance(schema, str) or not schema.strip():
            raise ModInstallError("bad_latest", f"latest.json 的 schema 不是字符串：{schema!r}")
        if not schema.strip().startswith(LATEST_SCHEMA_PREFIX):
            raise ModInstallError(
                "bad_latest",
                f"不认识的 latest.json schema：{schema!r}（期望 {LATEST_SCHEMA_PREFIX}*）",
            )
    version = document.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ModInstallError("bad_latest", f"latest.json 没有 version：{version!r}")
    version = version.strip()
    if len(version) > 40:
        raise ModInstallError("bad_latest", f"latest.json 的 version 太长：{version[:20]}…")
    digest = _clean_sha256(document.get("sha256"))
    size = _clean_size(document.get("size"))
    raw_urls = document.get("urls")
    if not isinstance(raw_urls, Sequence) or isinstance(raw_urls, (str, bytes)):
        raise ModInstallError("bad_latest", "latest.json 的 urls 不是列表")
    urls: list[str] = []
    blocked: list[str] = []
    for item in raw_urls:
        try:
            urls.append(check_url(item))
        except ModInstallError:
            blocked.append(repr(item))
    if not urls:
        raise ModInstallError(
            "url_blocked",
            "latest.json 里没有一个能用的下载地址（全部不在 HTTPS 白名单内）",
            details={"urls": blocked},
        )
    files = document.get("files")
    files_n = files if isinstance(files, int) and not isinstance(files, bool) and files >= 0 else None
    notes = document.get("notes")
    published_at = document.get("published_at")
    return {
        "version": version,
        "sha256": digest,
        "size": size,
        "url": _pick_url(urls, channel),
        "urls": urls,
        "channel": channel,
        "files": files_n,
        "notes": notes.strip() if isinstance(notes, str) and notes.strip() else "",
        "published_at": published_at.strip() if isinstance(published_at, str) and published_at.strip() else "",
    }


def _is_github_host(host: str) -> bool:
    """GitHub 渠道自己那边的地址（``github.com`` 或**已知前缀**的下载 CDN）。"""
    return host == "github.com" or (
        host.endswith(ALLOWED_HOST_SUFFIX) and host.startswith(ALLOWED_GITHUB_CDN_PREFIXES)
    )


def _pick_url(urls: Sequence[str], channel: str) -> str:
    """优先选**与渠道同源**的地址（GitHub 渠道别绕回 Gitee），否则列表第一个。"""
    if channel == "github":
        for url in urls:
            host = (urllib.parse.urlsplit(url).hostname or "").lower()
            if _is_github_host(host):
                return url
    return urls[0]


def _with_channel_url(exc: ModInstallError, channel: str, url: str) -> ModInstallError:
    """给错误原话补上「渠道 + 具体 URL」（要求：报错能看出是哪个源、哪个地址）。

    内层消息（``_open`` / ``_read_json``）通常已经把 URL 写在原话里了，这时只补一个
    ``[gitee]`` 渠道标记、不重复贴地址；地址确实缺失时才把两者一起补上。
    已经带了这个标记的不重复加（重定向链上可能被包两层）。
    """
    marker = f"[{channel} {url}]" if url not in exc.message else f"[{channel}]"
    message = exc.message if marker in exc.message else f"{exc.message} {marker}"
    details = dict(exc.details)
    details.setdefault("channel", channel)
    details.setdefault("url", url)
    return ModInstallError(exc.reason, message, details=details, rolled_back=exc.rolled_back)


def _read_json(response: Response, *, what: str, url: str, deadline: float | None = None) -> Any:
    """把响应体读成 JSON（大小受限、UTF-8；失败原话带 ``what`` 与 URL）。"""
    body = _read_limited(response, MAX_LATEST_BYTES, what=what, deadline=deadline)
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ModInstallError("bad_latest", f"{what}不是 UTF-8（{exc}）：{url}") from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        preview = text.strip().replace("\n", " ")[:120]
        raise ModInstallError("bad_latest", f"{what}解析失败（{exc}）：{preview}（{url}）") from exc


def _open_json(
    url: str,
    *,
    timeout: float,
    fetcher: Fetcher | None,
    what: str,
    deadline: float | None = None,
) -> Any:
    """GET 一个 JSON（允许 302，重定向仍由 :func:`_open` 限 3 次并逐跳查白名单）。"""
    response = _open(url, timeout=timeout, fetcher=fetcher, deadline=deadline, what=what)
    return _read_json(response, what=what, url=url, deadline=deadline)


def _gitee_asset_url(timeout: float, fetcher: Fetcher | None, deadline: float | None = None) -> str:
    """Gitee 没有 ``releases/latest`` 资产别名：先查 OpenAPI 的 ``tag_name``，再拼资产地址。

    * 第一步失败（404 / 被墙 / 不是 JSON / 没有 ``tag_name``）→ 原话里带**第一步的 URL**，
      ``auto`` 会据此回落到 GitHub；
    * ``tag_name`` 只当**一段要被转义的路径**用（:func:`urllib.parse.quote`），
      不允许带 ``/ \\ ? # NUL``，长度 ≤ :data:`MAX_TAG_CHARS` —— tag 是远端给的字符串，
      绝不许它决定请求路径之外的东西。
    """
    document = _open_json(
        GITEE_RELEASE_API_URL,
        timeout=timeout,
        fetcher=fetcher,
        what="Gitee 发布信息",
        deadline=deadline,
    )
    tag = document.get("tag_name") if isinstance(document, Mapping) else None
    if not isinstance(tag, str) or not tag.strip():
        raise ModInstallError(
            "bad_latest",
            f"Gitee 发布信息里没有 tag_name（无法定位 latest.json 资产）：{tag!r}",
        )
    tag = tag.strip()
    if len(tag) > MAX_TAG_CHARS or any(char in tag for char in "/\\?#\x00"):
        raise ModInstallError("bad_latest", f"Gitee 的 tag_name 不合法：{tag!r}")
    asset = GITEE_ASSET_URL_TEMPLATE.format(tag=urllib.parse.quote(tag, safe=""))
    return check_url(asset)


def _fetch_latest_one(
    channel: str,
    timeout: float,
    fetcher: Fetcher | None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """取某个渠道的 ``latest.json``；**每条失败原话都带渠道 + 具体 URL**。

    ``url`` 先指向该渠道的入口地址（Gitee = OpenAPI，GitHub = 资产别名）；Gitee 第二步
    成功拼出资产地址后才改写 —— 所以报错里的 URL 永远是**真正失败的那一步**。
    """
    url = LATEST_URLS[channel]
    try:
        if channel == "gitee":
            url = _gitee_asset_url(timeout, fetcher, deadline)
        document = _open_json(url, timeout=timeout, fetcher=fetcher, what="latest.json", deadline=deadline)
        return _parse_latest(document, channel)
    except ModInstallError as exc:
        raise _with_channel_url(exc, channel, url) from exc


def fetch_latest(
    channel: object = CHANNEL_AUTO,
    timeout: float = DEFAULT_TIMEOUT,
    fetcher: Fetcher | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """读 ``latest.json``，返回 ``{version, sha256, size, url, channel, urls, files, ...}``。

    ``channel``：``auto``（先 Gitee 再 GitHub，任一成功即返回）/ ``gitee`` / ``github``。
    ``auto`` 两个都失败时抛 :class:`ModInstallError`，原话里**两个渠道各自的原因**都带上。
    ``deadline``：``time.monotonic()`` 给的总时限（两个渠道共用）；超时 → ``timeout``。

    两个源（2026-12-06 实测）：

    * Gitee = **两步**：OpenAPI 取 ``tag_name`` → ``releases/download/<tag>/latest.json``；
    * GitHub = ``releases/latest/download/latest.json``（稳定别名，302 到资产）。

    ⛔ 只读：不写盘、不改本地版本、不触发安装。
    """
    channels = resolve_channels(channel)
    errors: list[tuple[str, ModInstallError]] = []
    for name in channels:
        try:
            latest = _fetch_latest_one(name, float(timeout), fetcher, deadline)
        except ModInstallError as exc:
            errors.append((name, exc))
            continue
        latest["attempted"] = [item for item, _ in errors] + [name]
        return latest
    parts = [f"{CHANNEL_LABELS.get(name, name)}：{exc.message}" for name, exc in errors]
    last = errors[-1][1] if errors else ModInstallError("unknown", "没有可用的下载渠道")
    details: dict[str, Any] = {
        "channels": [name for name, _ in errors],
        # 每个渠道各自的 reason / 原话 / 失败地址都留着：面板只显示 message，
        # 排障（和"到底卡在哪一步"）靠这一份结构化数据。
        "errors": [
            {
                "channel": name,
                "reason": exc.reason,
                "message": exc.message,
                **({"url": exc.details["url"]} if "url" in exc.details else {}),
            }
            for name, exc in errors
        ],
    }
    if len(errors) == 1:
        # 只试了一个渠道（显式 gitee / github）：把它抬到顶层，调用方不用再挖一层。
        details["channel"] = errors[0][0]
        if "url" in errors[0][1].details:
            details["url"] = errors[0][1].details["url"]
    raise ModInstallError(
        last.reason,
        "检查更新失败（" + "；".join(parts) + "）",
        details=details,
    )


# ===================================================================== 下载
def _download_name(url: str) -> str:
    """从 URL 取一个安全的文件名（``neko_wot_mod_2.05.zip``；取不到就固定名字）。"""
    path = urllib.parse.urlsplit(url).path
    name = PurePosixPath(path).name
    cleaned = _UNSAFE_FILENAME_RE.sub("_", name).strip("._")
    if not cleaned:
        return "neko_wot_mod.zip"
    if "." not in cleaned:
        cleaned += ".zip"
    return cleaned


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def download(
    url: object,
    dest_dir: object,
    sha256: object,
    size: object,
    timeout: float = DEFAULT_TIMEOUT,
    fetcher: Fetcher | None = None,
    deadline: float | None = None,
) -> str:
    """下载发布包到 ``dest_dir``：**边下边算 sha256**，完成后再比一次，不符就删掉临时文件。

    * 地址先过 :func:`check_url`（HTTPS + 白名单 + 重定向 ≤3）；
    * 大小必须 **≤ 20 MB**（:data:`MAX_DOWNLOAD_BYTES`），且与 ``size`` 一致；
    * 先写 ``<name>.<随机后缀>.part``（``tempfile.mkstemp``，**在锁外也唯一**），全部校验通过才
      ``os.replace`` 成正式文件：sha256 / 大小不符时**磁盘上不会留下半成品**；
      ``.part`` 不再用固定名 —— 两个并发 ``install_mod``（面板重复点 / 两个入口）各写各的临时文件，
      不会互相截断；最终仍是同一份内容 ``os.replace`` 到同一个目标名；
    * ``deadline``（``time.monotonic()``）：每读一块查一次，超时 → **删掉 ``.part``** +
      ``ModInstallError("timeout")``；``http.client.IncompleteRead`` 之类的半包也一样清干净。

    返回下载好的**绝对路径**。
    """
    target_url = check_url(url)
    expected_digest = _clean_sha256(sha256)
    expected_size = _clean_size(size)
    directory = Path(str(dest_dir))
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ModInstallError("write_failed", f"建不了下载目录（权限不足 / 磁盘满？）：{directory}（{exc}）") from exc
    target = directory / _download_name(target_url)
    response = _open(target_url, timeout=timeout, fetcher=fetcher, deadline=deadline)
    digest = hashlib.sha256()
    total = 0
    try:
        try:
            # P2-2 / fix2 N4：临时名必须唯一。``download`` 跑在 ``_INSTALL_LOCK`` **之外**
            # （下载慢，不该占着锁），固定名 ``<target>.part`` 会让两个并发安装互相截断 →
            # 双方 sha256 都对不上。``mkstemp`` 自带随机后缀，同目录改名仍是原子的。
            handle_fd, part_name = tempfile.mkstemp(
                dir=str(directory), prefix=f"{target.name}.", suffix=".part"
            )
        except OSError as exc:
            raise ModInstallError(
                "write_failed", f"建下载临时文件失败（磁盘满 / 权限不足？）：{directory}（{exc}）"
            ) from exc
        part = Path(part_name)
        try:
            with os.fdopen(handle_fd, "wb") as handle:
                while True:
                    _check_deadline(deadline, "下载")
                    chunk = response.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > expected_size:
                        raise ModInstallError(
                            "size_mismatch",
                            f"下载到的字节数超过了 latest.json 声明的大小（{expected_size} 字节），已中止",
                            details={"expected": expected_size, "received": total},
                        )
                    digest.update(chunk)
                    handle.write(chunk)
        except ModInstallError:
            _unlink(part)
            raise
        except http.client.HTTPException as exc:
            # IncompleteRead（半包）是 HTTPException、**不是** OSError：漏捕会留下 `.part`
            # 并把原始异常扔到统一错误契约之外。
            _unlink(part)
            raise ModInstallError(
                "network", f"下载中断（{type(exc).__name__}: {exc}），已删除不完整的文件", details={"received": total}
            ) from exc
        except OSError as exc:
            _unlink(part)
            raise ModInstallError("write_failed", f"写下载临时文件失败（磁盘满 / 权限不足？）：{exc}") from exc
        except Exception as exc:  # noqa: BLE001 - 兜底：任何异常都不许留 `.part`
            _unlink(part)
            raise ModInstallError(
                "network", f"下载失败（{type(exc).__name__}: {exc}），已删除不完整的文件", details={"received": total}
            ) from exc
    finally:
        _close(response)
    if total != expected_size:
        _unlink(part)
        raise ModInstallError(
            "size_mismatch",
            f"下载包大小不符：期望 {expected_size} 字节，实际 {total} 字节（文件不完整？）",
            details={"expected": expected_size, "received": total},
        )
    actual = digest.hexdigest()
    if actual != expected_digest:
        _unlink(part)
        raise ModInstallError(
            "sha256_mismatch",
            f"sha256 不符，已删除下载的文件：期望 {expected_digest}，实际 {actual}",
            details={"expected": expected_digest, "actual": actual},
        )
    try:
        with _DOWNLOAD_FINALIZE_LOCK:
            os.replace(part, target)
    except OSError as exc:
        _unlink(part)
        raise ModInstallError("write_failed", f"下载的文件改名失败：{exc}") from exc
    return str(target)


# ===================================================================== zip / manifest
def _safe_zip_name(name: object) -> str:
    """只接受 **zipsafe 相对路径**：拒绝 ``..``、绝对路径、盘符、反斜杠、NUL。"""
    if not isinstance(name, str) or not name:
        raise ModInstallError("unsafe_path", f"zip 里有不合法的条目名：{name!r}")
    text = name
    if "\x00" in text:
        raise ModInstallError("unsafe_path", f"zip 条目名里有 NUL：{text!r}")
    if "\\" in text:
        raise ModInstallError("unsafe_path", f"zip 条目名里带反斜杠（可能是 Windows 穿越）：{text}")
    if text.startswith("/"):
        raise ModInstallError("unsafe_path", f"zip 条目是绝对路径：{text}")
    if _DRIVE_RE.match(text):
        raise ModInstallError("unsafe_path", f"zip 条目带盘符：{text}")
    if text.endswith("/"):
        raise ModInstallError("unsafe_path", f"zip 条目是目录（只接受文件）：{text}")
    pure = PurePosixPath(text)
    if pure.is_absolute() or any(part in {"..", ""} for part in pure.parts):
        raise ModInstallError("unsafe_path", f"zip 条目里有穿越路径：{text}")
    return text


def _bare_file_name(name: object) -> str:
    """manifest 的 ``files[].name`` 只认**裸文件名**（同 ``mod_probe`` 的口径）。"""
    if not isinstance(name, str) or not name.strip():
        raise ModInstallError("manifest_invalid", f"manifest 里有个文件名不合法：{name!r}")
    text = name.strip()
    if "/" in text or "\\" in text or ":" in text or text in {".", ".."} or "\x00" in text:
        raise ModInstallError("manifest_invalid", f"manifest 里的文件名必须是不带路径的裸名字：{text}")
    return text


def _allowed_names_text() -> str:
    """给报错原话用的白名单清单（9 个固定名 + LICENSE.txt + manifest）。"""
    return "、".join([*mod_probe.EXPECTED_FILES, *mod_probe.EXTRA_FILE_NAMES, MOD_MANIFEST_NAME])


def _parse_manifest(document: object, *, strict_names: bool = True) -> dict[str, Any]:
    """校验 ``mod_manifest.json``：``version`` + ``files[].{name, sha256, size?}``。

    ``strict_names``（**安装 / 校验发布包**用）：``files[].name`` 必须是
    :data:`WRITABLE_FILE_NAMES` 里的名字（9 个固定名 + ``LICENSE.txt`` + manifest）。差一个 →
    ``unexpected_file``，一个字节都不写（错发 / 被投毒的 release 不许顺手覆盖同目录别的 mod 的文件）。
    ``strict_names=False``（**读本地已装 manifest / 卸载**用）：保留越界名字，交给卸载侧
    跳过并计入 ``skipped`` —— 那时候"读得出来"比"读得干净"更重要，但**绝不删**越界名。
    """
    if not isinstance(document, Mapping):
        raise ModInstallError("manifest_invalid", "mod_manifest.json 不是 JSON 对象")
    version = document.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ModInstallError("manifest_invalid", f"mod_manifest.json 没有 version：{version!r}")
    entries = document.get("files")
    if not isinstance(entries, list) or not entries:
        raise ModInstallError("manifest_invalid", "mod_manifest.json 里没有 files 列表")
    parsed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ModInstallError("manifest_invalid", f"mod_manifest.json 的 files 里有一项不是对象：{entry!r}")
        name = _bare_file_name(entry.get("name"))
        digest = entry.get("sha256")
        if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest.strip().lower()) is None:
            raise ModInstallError("manifest_invalid", f"{name} 的 sha256 格式不对：{digest!r}")
        size = entry.get("size")
        if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
            raise ModInstallError("manifest_invalid", f"{name} 的 size 不是非负整数：{size!r}")
        if name in seen:
            raise ModInstallError("manifest_invalid", f"mod_manifest.json 里 {name} 出现了两次")
        seen.add(name)
        if strict_names and name not in WRITABLE_FILE_NAMES:
            raise ModInstallError(
                "unexpected_file",
                f"mod_manifest.json 里出现了发布包之外的文件名：{name}"
                f"（只允许 {len(MOD_FILE_NAMES)} 个固定 mod 文件 + "
                f"{'、'.join(mod_probe.EXTRA_FILE_NAMES)} + {MOD_MANIFEST_NAME}：{_allowed_names_text()}），"
                "已拒绝安装，一个文件都没写。",
                details={"name": name, "allowed": sorted(WRITABLE_FILE_NAMES)},
            )
        parsed.append({"name": name, "sha256": digest.strip().lower(), "size": size})
    return {"version": version.strip(), "files": parsed}


def validate_zip(
    zip_path: object,
    *,
    expected_version: str | None = None,
    expected_files_n: int | None = None,
) -> dict[str, Any]:
    """打开发布包并**逐项校验**，返回 ``{"files": [...], "manifest": {...}, "version", ...}``。

    * 必须是合法 zip；条目数 ≤ :data:`MAX_ZIP_FILES`；解压总大小 ≤ :data:`MAX_EXTRACT_BYTES`；
    * 每个条目都过 :func:`_safe_zip_name`（路径穿越 / 绝对路径 / 盘符 / 反斜杠全部拒绝）；
    * 必须含 ``mod_manifest.json``，且 manifest 自己被 ``_parse_manifest`` 认可；
    * manifest 里出现的名字必须都在白名单内（见 :func:`_parse_manifest`）；
    * ``expected_version`` / ``expected_files_n``（调用方从 ``latest.json`` 递进来）：
      ``manifest.version`` 必须等于它，且 ``len(manifest.files) + 1``（+ manifest 自己）必须等于
      它 —— 这就是"确认框里显示的版本 / 文件数"和"真正要写入的东西"的绑定；
    * manifest 列出的每个文件都**必须在 zip 里**，且 sha256（写了 size 就再比 size）一致。

    ⛔ 只读：不解压到磁盘（``archive.read`` 全在内存里比哈希），不写任何文件。
    """
    path = Path(str(zip_path))
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ModInstallError("bad_zip", f"打不开发布包（不是 zip / 文件损坏）：{path}（{exc}）") from exc
    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if not infos:
            raise ModInstallError("bad_zip", f"发布包里一个文件都没有：{path}")
        if len(infos) > MAX_ZIP_FILES:
            raise ModInstallError(
                "too_many_files",
                f"发布包里文件太多（{len(infos)} > {MAX_ZIP_FILES}），拒绝解压",
                details={"files": len(infos), "limit": MAX_ZIP_FILES},
            )
        total_bytes = 0
        by_name: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            name = _safe_zip_name(info.filename)
            if name in by_name:
                raise ModInstallError("bad_zip", f"发布包里 {name} 出现了两次")
            by_name[name] = info
            total_bytes += int(info.file_size)
            if total_bytes > MAX_EXTRACT_BYTES:
                raise ModInstallError(
                    "too_large",
                    f"发布包解压后超过 {MAX_EXTRACT_BYTES} 字节，拒绝解压",
                    details={"bytes": total_bytes, "limit": MAX_EXTRACT_BYTES},
                )
        manifest_info = by_name.get(MOD_MANIFEST_NAME)
        if manifest_info is None:
            raise ModInstallError("manifest_missing", f"发布包里没有 {MOD_MANIFEST_NAME}：{path}")
        try:
            document = json.loads(archive.read(manifest_info).decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ModInstallError("manifest_invalid", f"{MOD_MANIFEST_NAME} 读不出来：{exc}") from exc
        manifest = _parse_manifest(document)
        _check_expected_binding(manifest, expected_version=expected_version, expected_files_n=expected_files_n)
        verified: list[dict[str, Any]] = []
        for entry in manifest["files"]:
            name = entry["name"]
            info = by_name.get(name)
            if info is None:
                raise ModInstallError("zip_entry_missing", f"manifest 列了 {name}，但发布包里没有它")
            data = archive.read(info)
            actual = hashlib.sha256(data).hexdigest()
            if actual != entry["sha256"]:
                raise ModInstallError(
                    "sha256_mismatch",
                    f"{name} 的 sha256 与 manifest 不符：manifest={entry['sha256']}，实际={actual}",
                    details={"name": name},
                )
            if entry["size"] is not None and len(data) != entry["size"]:
                raise ModInstallError(
                    "size_mismatch",
                    f"{name} 的大小与 manifest 不符：manifest={entry['size']}，实际={len(data)}",
                    details={"name": name},
                )
            verified.append({"name": name, "sha256": actual, "size": len(data)})
    return {
        "files": verified,
        "manifest": dict(document),  # type: ignore[arg-type]
        "version": manifest["version"],
        "total_bytes": total_bytes,
        "zip_path": str(path),
    }


def _check_expected_binding(
    manifest: Mapping[str, Any],
    *,
    expected_version: str | None = None,
    expected_files_n: int | None = None,
) -> None:
    """核对"发布包里的 manifest"与"latest.json 声明的版本 / 写入文件数"（P1-3 的绑定）。

    ``expected_files_n`` 的口径与面板确认框一致：``len(manifest.files) + 1``（manifest 自己）。
    不符 → ``version_mismatch``（不是让玩家自己发现"装了个别的版本"）。
    """
    version = str(manifest.get("version") or "")
    entries = manifest.get("files")
    files_n = len(entries) if isinstance(entries, list) else 0
    written_n = files_n + 1
    if expected_version is not None and version != expected_version:
        raise ModInstallError(
            "version_mismatch",
            f"发布包里的 mod 版本是 {version}，与版本信息里的 {expected_version} 不一致"
            "（发布包可能放错了），已拒绝安装，一个文件都没写。",
            details={"expected_version": expected_version, "manifest_version": version},
        )
    if expected_files_n is not None and written_n != expected_files_n:
        raise ModInstallError(
            "version_mismatch",
            f"发布包将写入 {written_n} 个文件，与版本信息里的 {expected_files_n} 个不一致"
            "（发布包可能放错了），已拒绝安装，一个文件都没写。",
            details={"expected_files_n": expected_files_n, "manifest_files_n": written_n},
        )



# ===================================================================== 目标目录 / 备份
def _target_dir(game_root: object, client_version: object) -> Path:
    """``<游戏根>/res_mods/<版本>/scripts/client/gui/mods``，resolve 后必须仍在 ``res_mods`` 下。"""
    root_text = str(game_root) if isinstance(game_root, (str, os.PathLike)) else ""
    if not root_text.strip():
        raise ModInstallError("no_game", "还没有找到游戏目录，没法定位 mod 安装位置")
    root = Path(root_text).expanduser()
    version = client_version if isinstance(client_version, str) else ""
    if not version.strip():
        raise ModInstallError("no_version", "读不到客户端版本（version.xml），没法定位 res_mods 下的安装位置")
    target_text = mod_probe.mods_dir(root, version)
    if not target_text:
        raise ModInstallError("no_version", f"客户端版本不合法，没法拼 mods 目录：{client_version!r}")
    res_root = (root / mod_probe.RES_MODS_DIR).resolve()
    target = Path(target_text).resolve()
    if not _within(target, res_root):
        raise ModInstallError(
            "unsafe_target",
            f"安装目录解析后不在 res_mods 之下，已拒绝：{target}（res_mods={res_root}）",
            details={"target": str(target), "res_mods": str(res_root)},
        )
    return target


def _within(path: Path, parent: Path) -> bool:
    """大小写不敏感的"在目录之下"判断（Windows 路径）；同一目录也算。"""
    left = os.path.normcase(os.path.abspath(str(path)))
    right = os.path.normcase(os.path.abspath(str(parent)))
    return left == right or left.startswith(right + os.sep)


def _unique_backup_dir(backup_root: Path, stamp: str) -> Path:
    """同一秒内的第二次安装**不许复用**备份目录（会覆盖上一次的备份）→ 追加 ``-1``/``-2``…"""
    candidate = backup_root / stamp
    if not candidate.exists():
        return candidate
    for index in range(1, 100):
        candidate = backup_root / f"{stamp}-{index}"
        if not candidate.exists():
            return candidate
    return backup_root / f"{stamp}-{os.getpid()}"


def _snapshot(
    target: Path,
    names: Sequence[str],
    backup_root: Path,
    stamp: str,
) -> tuple[Path | None, dict[str, Path]]:
    """写盘前把**已存在的同名文件**复制到 ``backup_root/<stamp>/``；返回 (目录, 名字→备份)。"""
    present = [name for name in names if (target / name).is_file()]
    if not present:
        return None, {}
    backup_dir = _unique_backup_dir(backup_root, stamp)
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        saved: dict[str, Path] = {}
        for name in present:
            destination = backup_dir / name
            shutil.copy2(target / name, destination)
            saved[name] = destination
    except OSError as exc:
        raise ModInstallError("write_failed", f"备份现有 mod 文件失败（磁盘满 / 权限不足？）：{exc}") from exc
    return backup_dir, saved


def _rollback(target: Path, written: Sequence[str], backups: Mapping[str, Path]) -> list[str]:
    """回滚：备份过的**还原**，本次新建的**删掉**。返回没救回来的文件（空 = 全部复原）。

    还原也走 ``_write_one``（同目录 tmp + ``os.replace``）：⛔ 不用 ``shutil.copy2`` 直接往
    目标文件里写 —— 磁盘满时那会把"已备份的原文件"截断成半个，回滚比不回滚更糟。
    """
    failed: list[str] = []
    for name in written:
        destination = target / name
        try:
            source = backups.get(name)
            if source is not None:
                _write_one(target, name, source.read_bytes())
            elif destination.exists():
                destination.unlink()
        except (OSError, ModInstallError):
            failed.append(name)
    return failed


def _write_one(target: Path, name: str, data: bytes) -> None:
    """单文件：同目录 ``mkstemp`` 临时文件 → 写透 → ``os.replace`` 原子替换。

    ⛔ 临时文件名**不能**只带 pid（``.{name}.{pid}.neko_tmp``）：同进程两个线程会拿到同一个
    路径、互相截断。``tempfile.mkstemp`` 自带随机后缀，同目录改名仍是原子的。
    """
    destination = target / name
    try:
        handle_fd, tmp_name = tempfile.mkstemp(dir=str(target), prefix=f".{name}.", suffix=".neko_tmp")
    except OSError as exc:
        raise ModInstallError(
            "write_failed", f"在 {target} 建临时文件失败（磁盘满 / 权限不足？）：{exc}"
        ) from exc
    tmp = Path(tmp_name)
    try:
        with os.fdopen(handle_fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, destination)
    except OSError as exc:
        _unlink(tmp)
        raise ModInstallError("write_failed", f"写入 {name} 失败（磁盘满 / 权限不足 / 文件被占用？）：{exc}") from exc


# ===================================================================== 安装
def install(
    zip_path: object,
    game_root: object,
    client_version: object,
    backup_root: object,
    *,
    running: bool | None = None,
    now: datetime | None = None,
    expected_version: str | None = None,
    expected_files_n: int | None = None,
) -> dict[str, Any]:
    """把发布包装进 ``<游戏根>/res_mods/<版本>/scripts/client/gui/mods``。

    步骤：游戏进程闸（fail-closed）→ 校验 zip（含白名单 + 版本绑定）→ 定位目标
    （resolve 复核对）→ 备份同名文件 → 逐文件 tmp + ``os.replace`` → 写 ``mod_manifest.json``。

    ``running=None`` 时**真去查**一次游戏进程（:func:`game_running`）：查到在跑 → ``game_running``；
    **查不出来**（非 Windows / API 失败）→ ``game_check_failed``，**同样拒绝写盘**。测试传
    ``running=False/True`` 注入，避免受本机是否开着游戏影响。

    ``expected_version`` / ``expected_files_n``：确认框里显示的那份 ``latest.json`` 的版本与
    写入文件数（``files + 1``）。传了就与包内 manifest 核对，不符 → ``version_mismatch``。

    任何一步失败都**回滚**（还原备份 + 删掉本次新建的文件），抛 :class:`ModInstallError`
    （``rolled_back=True``；``details`` 带 ``backup_dir`` 与 ``failed``）。返回::

        {"target", "version", "files": [...], "written_n", "backup_dir",
         "backed_up": [...], "manifest_path"}
    """
    check_game_gate(running=running, action="安装")
    with _INSTALL_LOCK:
        return _install_locked(
            zip_path,
            game_root,
            client_version,
            backup_root,
            now=now,
            expected_version=expected_version,
            expected_files_n=expected_files_n,
        )


def _install_locked(
    zip_path: object,
    game_root: object,
    client_version: object,
    backup_root: object,
    *,
    now: datetime | None = None,
    expected_version: str | None = None,
    expected_files_n: int | None = None,
) -> dict[str, Any]:
    """:func:`install` 的锁内部分（游戏进程闸已在锁外查过）。"""
    validated = validate_zip(
        zip_path, expected_version=expected_version, expected_files_n=expected_files_n
    )
    target = _target_dir(game_root, client_version)
    stamp = (now or datetime.now()).strftime(BACKUP_STAMP_FORMAT)
    backup_base = Path(str(backup_root))
    write_names = [entry["name"] for entry in validated["files"]] + [MOD_MANIFEST_NAME]
    backup_dir, backups = _snapshot(target, write_names, backup_base, stamp)

    written: list[str] = []
    try:
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(Path(str(zip_path))) as archive:
            for entry in validated["files"]:
                data = archive.read(entry["name"])
                actual = hashlib.sha256(data).hexdigest()
                if actual != entry["sha256"]:
                    raise ModInstallError(
                        "sha256_mismatch",
                        f"{entry['name']} 在解压时 sha256 变了（发布包被改过？），已中止",
                        details={"name": entry["name"]},
                    )
                _write_one(target, entry["name"], data)
                written.append(entry["name"])
            manifest_data = archive.read(MOD_MANIFEST_NAME)
            _write_one(target, MOD_MANIFEST_NAME, manifest_data)
            written.append(MOD_MANIFEST_NAME)
    except BaseException as exc:
        failed = _rollback(target, written, backups)
        rolled_back = not failed
        detail = "" if rolled_back else f"；这些文件没能复原：{'、'.join(failed)}"
        if not rolled_back and backup_dir is not None:
            detail += f"；备份保留在 {backup_dir}"
        details = dict(exc.details) if isinstance(exc, ModInstallError) else {}
        if backup_dir is not None:
            details["backup_dir"] = str(backup_dir)
        details["failed"] = list(failed)
        if isinstance(exc, ModInstallError):
            raise ModInstallError(
                exc.reason,
                f"{exc.message}（已回滚到安装前的状态{detail}）",
                details=details,
                rolled_back=rolled_back,
            ) from exc
        raise ModInstallError(
            "write_failed",
            f"安装到一半失败（{type(exc).__name__}: {exc}），已回滚{detail}",
            details=details,
            rolled_back=rolled_back,
        ) from exc
    return {
        "target": str(target),
        "version": validated["version"],
        "files": list(written),
        "written_n": len(written),
        "backup_dir": str(backup_dir) if backup_dir is not None else "",
        "backed_up": sorted(backups),
        "manifest_path": str(target / MOD_MANIFEST_NAME),
    }


# ===================================================================== 卸载
def read_installed_manifest(game_root: object, client_version: object) -> dict[str, Any] | None:
    """读目标目录里的 ``mod_manifest.json``；没有 / 读不出来 / 不合法 → ``None``（不猜）。

    ⚠️ 编码统一 ``utf-8-sig``（P2-4）：发布工具在 Windows 上写出来的 manifest 可能带 BOM，
    用 ``utf-8`` 读会直接 ``ValueError`` → "装得上、卸不掉"。``validate_zip`` 与
    ``mod_probe._check_manifest`` 用的也是 ``utf-8-sig``，三处口径必须一致。

    ``strict_names=False``：本地 manifest 里越界的名字**保留**下来，由 :func:`uninstall`
    跳过并计入 ``skipped``（不因为多了一个名字就连能删的都不删）。
    """
    try:
        target = _target_dir(game_root, client_version)
    except ModInstallError:
        return None
    path = target / MOD_MANIFEST_NAME
    try:
        if not path.is_file():
            return None
        document = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        return _parse_manifest(document, strict_names=False)
    except (OSError, ValueError, ModInstallError):
        return None


def uninstall(
    game_root: object,
    client_version: object,
    manifest: Mapping[str, Any] | None = None,
    *,
    running: bool | None = None,
) -> dict[str, Any]:
    """卸载：**只删**白名单内的文件 + ``mod_manifest.json`` 自己，**不删目录**。

    ``manifest`` 不传就读目标目录里现有的 ``mod_manifest.json``；读不到就**一个文件都不删**
    （返回 ``notes`` 说明原因）—— 宁可不卸，也不瞎删玩家的文件。

    写集白名单（P1-1 / C5）：本地 manifest 里出现 :data:`WRITABLE_FILE_NAMES` 之外的名字
    （被篡改 / 别的版本写的）→ **跳过、不删**，名字进 ``skipped`` 并在 ``notes`` 里说清楚。

    游戏进程闸与 :func:`install` 同一套 fail-closed 语义（``running=None`` 时查不到 → 拒绝）。

    返回 ``{"target", "removed": [...], "missing": [...], "skipped": [...], "notes": [...]}``。
    """
    check_game_gate(running=running, action="卸载")
    with _INSTALL_LOCK:
        return _uninstall_locked(game_root, client_version, manifest)


def _uninstall_locked(
    game_root: object,
    client_version: object,
    manifest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """:func:`uninstall` 的锁内部分（游戏进程闸已在锁外查过）。"""
    target = _target_dir(game_root, client_version)
    notes: list[str] = []
    if manifest is None:
        parsed = read_installed_manifest(game_root, client_version)
        if parsed is None:
            return {
                "target": str(target),
                "version": None,
                "removed": [],
                "missing": [],
                "skipped": [],
                "notes": [
                    f"没找到可读的 {MOD_MANIFEST_NAME}：不知道哪些文件是插件自己的，一个都没删"
                    f"（目录保留：{target}）。"
                ],
            }
        names = [entry["name"] for entry in parsed["files"]]
        version = parsed["version"]
    else:
        parsed = _parse_manifest(manifest, strict_names=False)
        names = [entry["name"] for entry in parsed["files"]]
        version = parsed["version"]
    removed: list[str] = []
    missing: list[str] = []
    skipped: list[str] = []
    for name in [*names, MOD_MANIFEST_NAME]:
        try:
            bare = _bare_file_name(name)
        except ModInstallError:
            skipped.append(str(name))
            continue
        if bare not in WRITABLE_FILE_NAMES:
            # 白名单外的名字**绝不能删**（manifest 被篡改 / 别的 mod 的文件）：跳过并记账。
            skipped.append(bare)
            continue
        destination = target / bare
        if os.path.normcase(os.path.abspath(str(destination.parent))) != os.path.normcase(
            os.path.abspath(str(target))
        ):
            skipped.append(bare)
            continue
        try:
            if destination.is_file():
                destination.unlink()
                removed.append(bare)
            else:
                missing.append(bare)
        except OSError as exc:
            raise ModInstallError("write_failed", f"删除 {bare} 失败（文件被占用 / 权限不足？）：{exc}") from exc
    notes.append(f"已卸载 mod v{version}：删了 {len(removed)} 个文件，目录保留（{target}）。")
    if skipped:
        notes.append(
            f"manifest 里这些名字不在发布包白名单内（带路径 / 不是本插件的文件），已跳过、没删："
            f"{'、'.join(skipped)}"
        )
    return {
        "target": str(target),
        "version": version,
        "removed": removed,
        "missing": missing,
        "skipped": skipped,
        "notes": notes,
    }


# ===================================================================== 游戏进程闸
def is_game_process(name: object) -> bool:
    """``WorldOfTanks.exe`` / ``worldoftanks_cn.exe`` 这种 → ``True``（大小写不敏感）。"""
    if not isinstance(name, str):
        return False
    text = name.strip().lower()
    if not text.endswith(GAME_PROCESS_SUFFIX):
        return False
    stem = text[: -len(GAME_PROCESS_SUFFIX)]
    return stem.startswith(GAME_PROCESS_PREFIX)


def game_gate_platform_supported() -> bool:
    """这个平台能不能查游戏进程（只有 Windows 有 Toolhelp32 进程快照）。"""
    return os.name == "nt"


def check_game_gate(running: bool | None = None, *, action: str = "安装") -> None:
    """**fail-closed** 的游戏进程闸：只有"确认没在跑"才放行。

    * ``running`` 显式给了 ``True`` / ``False``（测试 / 调用方注入）→ 直接判；
    * ``running is None`` → 去查（:func:`game_running`）；**非 Windows** → ``unsupported_platform``；
    * 查出来是 ``None``（拿不到进程列表 / API 失败）→ ``game_check_failed``：
      **“无法确认游戏是否在运行” = 拒绝写盘**，绝不把"不知道"当"没在跑"。
    """
    if running is None:
        if not game_gate_platform_supported():
            raise ModInstallError(
                "unsupported_platform",
                f"不支持在此平台{action} mod：查游戏进程只支持 Windows（当前平台 {os.name}）。",
                details={"platform": os.name},
            )
        running = game_running()
    if running is None:
        raise ModInstallError(
            "game_check_failed",
            f"无法确认《坦克世界》是否在运行（进程查询失败），为了不写坏正在运行的游戏目录，"
            f"本次{action}已取消，一个文件都没动。请完全退出游戏后重试；"
            "如果一直这样，检查系统权限或安全软件是否拦了进程查询。",
        )
    if running:
        raise ModInstallError(
            "game_running",
            f"《坦克世界》正在运行：请先完全退出游戏再{action}（插件不会替你结束进程）。",
        )


def game_running() -> bool | None:
    """用 ``ctypes`` Toolhelp32 枚举进程，看有没有 ``WorldOfTanks*.exe``。

    **三态**：``True`` 在跑 / ``False`` 确认没在跑（枚举跑到了尽头且没命中）/ ``None`` **没法确认**
    （非 Windows、``CreateToolhelp32Snapshot`` 失败、``Process32FirstW`` / ``Process32NextW``
    以 ``ERROR_NO_MORE_FILES`` 之外的错误失败、任何异常）。

    ⛔ ``None`` 不是 ``False``：调用方（:func:`check_game_gate`）必须把它当"拒绝写盘"。
    **不用 subprocess、不杀进程、不读游戏内存**。
    """
    if not game_gate_platform_supported():
        return None
    try:
        import ctypes
        from ctypes import wintypes

        th32cs_snapprocess = 0x00000002
        invalid_handle = ctypes.c_void_p(-1).value
        max_path = 260
        #: Toolhelp32 枚举正常结束时 ``GetLastError()`` 就是这个（不是失败）。
        error_no_more_files = 18

        def _last_error() -> int:
            try:
                return int(ctypes.get_last_error())
            except Exception:  # pragma: no cover - 非 Windows / 假 ctypes
                return 0

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * max_path),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        snapshot = kernel32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
        if snapshot is None or snapshot == invalid_handle:
            # 拿不到进程快照 ≠ 没有游戏在跑 —— 明确返回"不知道"。
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                # fix2 N5：FALSE 只表示"没拿到第一条"。只有 ERROR_NO_MORE_FILES 才是
                # "快照是空的、确认没有进程"；其它 Win32 错误一律 fail-closed（None）。
                return False if _last_error() == error_no_more_files else None
            while True:
                if is_game_process(entry.szExeFile):
                    return True
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    # fix2 N5：同样要区分"枚举走到了尽头"（确认没在跑）和"API 出错"
                    # （只查到一半，不能断言没有 WorldOfTanks*.exe）。
                    return False if _last_error() == error_no_more_files else None
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:  # noqa: BLE001 - 拿不到进程列表时是"不知道"，绝不当"没在跑"
        return None



__all__ = [
    "ALLOWED_GITEE_SUFFIX",
    "ALLOWED_GITHUB_CDN_PREFIXES",
    "ALLOWED_HOSTS",
    "ALLOWED_HOST_SUFFIX",
    "BACKUP_STAMP_FORMAT",
    "CHANNELS",
    "CHANNEL_AUTO",
    "CHANNEL_LABELS",
    "CHECK_BUDGET_S",
    "CONFIGURED_CHANNELS",
    "DEFAULT_TIMEOUT",
    "ERROR_REASONS",
    "GAME_PROCESS_PREFIX",
    "GAME_PROCESS_SUFFIX",
    "GITHUB_LATEST_URL",
    "GITEE_ASSET_URL_TEMPLATE",
    "GITEE_RELEASE_API_URL",
    "INSTALL_BUDGET_S",
    "LATEST_SCHEMA_PREFIX",
    "LATEST_URLS",
    "MAX_DOWNLOAD_BYTES",
    "MAX_EXTRACT_BYTES",
    "MAX_LATEST_BYTES",
    "MAX_REDIRECTS",
    "MAX_TAG_CHARS",
    "MAX_ZIP_FILES",
    "MOD_FILE_NAMES",
    "ModInstallError",
    "WRITABLE_FILE_NAMES",
    "check_game_gate",
    "check_url",
    "default_fetcher",
    "download",
    "fetch_latest",
    "game_gate_platform_supported",
    "game_running",
    "install",
    "is_game_process",
    "is_newer",
    "read_installed_manifest",
    "resolve_channels",
    "uninstall",
    "validate_zip",
    "version_key",
]
