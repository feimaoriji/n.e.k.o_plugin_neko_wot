"""阶段 2：mod 一键安装 / 更新 / 卸载 —— **全部离线**的判据测试。

这个文件里**一条真实网络请求都不发**：所有 ``fetch_latest`` / ``download`` 都收注入的
``fetcher``（:class:`_FakeNet`），时间显式传（``now=datetime(...)``），游戏进程闸显式传
``running=``。最后一条 ``test_whole_chain_never_touches_the_real_network`` 把
``default_fetcher`` 换成"一被调用就炸"，用整条链再跑一遍 —— 那就是"测试不联网"的证明。

覆盖任务书的 11 条：

| # | 判据 | 用例 |
|---|---|---|
| 1 | latest 解析 + 渠道优先级 | ``test_latest_parsing_and_channel_priority`` |
| 2 | 非白名单域名 / HTTP 拒绝 | ``test_non_whitelisted_hosts_and_plain_http_are_rejected`` |
| 3 | 重定向 >3 拒绝 | ``test_redirects_are_validated_and_capped`` |
| 4 | sha256 不符中止且不写盘 | ``test_sha256_mismatch_aborts_without_leaving_files`` |
| 5 | 大小超限拒绝 | ``test_size_limits_reject_before_touching_the_disk`` |
| 6 | zip 路径穿越拒绝 | ``test_zip_path_traversal_is_rejected`` |
| 7 | 正常安装（真实包 10 payload + manifest） | ``test_install_writes_release_files_plus_manifest`` |
| 8 | 写中途失败回滚 | ``test_install_rolls_back_when_a_write_fails`` |
| 9 | 游戏运行拒绝安装 | ``test_game_running_blocks_install_and_uninstall`` |
| 10 | 卸载只删 manifest 文件、目录保留 | ``test_uninstall_only_removes_manifest_files`` |
| 11 | ``mod_auto_check`` 默认 true / 关闭后不自动查 | ``test_auto_check_default_and_off_switch`` |

另外几条：动作层的确认框闸 / 检查更新与体检 / 安装→体检→卸载整链。

**2026-12-06 实测修正**（并入本单）：原来的 ``raw/master/latest.json`` 两个都 404，真实来源是

* GitHub：``releases/latest/download/latest.json``（稳定别名，**302 → CDN 200**）；
* Gitee：OpenAPI ``/releases/latest`` 取 ``tag_name`` → ``releases/download/<tag>/latest.json``（两步）。

对应用例：``test_gitee_two_step_and_github_alias_urls``、``test_github_alias_redirect_302_to_cdn``、
``test_gitee_404_falls_back_to_github``、``test_errors_keep_channel_and_url``。

**2026-12-07 审计修复（P1-1 / P1-2 / P1-3 / P2-1 / P2-2 / P2-3 / P2-4 / P2-5）** 新增：

| 判据 | 用例 |
|---|---|
| P1-1 manifest 多一个 `evil.pyc` → 拒绝、零写入 | ``test_manifest_with_an_extra_file_is_rejected_before_writing`` |
| P1-1 篡改本地 manifest 多一个 `victim.txt` → 跳过不删 | ``test_uninstall_never_deletes_names_outside_the_whitelist`` |
| P1-2 进程探测失败 → fail-closed（不留文件） | ``test_game_gate_refuses_when_the_process_probe_fails`` |
| P1-2 非 Windows → 明确报"不支持在此平台安装" | ``test_game_gate_refuses_on_unsupported_platform`` |
| P1-3 确认后版本/指纹/文件数变了 → `stale_confirm`、连下载都不开始 | ``test_install_action_refuses_a_stale_confirmation`` |
| P1-3 包内 manifest 与 latest 不符 → `version_mismatch` | ``test_install_rejects_a_package_that_does_not_match_latest`` |
| P2-1 总 deadline 触发 → `timeout`、`.part` 不残留 | ``test_download_deadline_aborts_without_leaving_a_part_file`` |
| P2-3 `IncompleteRead` 半包 → `network`、`.part` 不残留 | ``test_incomplete_read_leaves_no_part_file`` |
| P2-4 BOM manifest → install / uninstall / probe 三处都能读 | ``test_bom_manifest_*``（三条） |
| P2-5 回滚原子 + `details["backup_dir"]` | ``test_rollback_restores_backups_atomically_and_reports_them`` |

**2026-12-07 fix2（`dsh_stage2_fix2_20261207.md`）** —— 夹具改成**真实发布包形状**
（10 个 payload = 9 个 mod 文件 + `LICENSE.txt`，`latest.files=10`，写入 11）：

| 判据 | 用例 |
|---|---|
| N1 真实形状 install 写 11 / uninstall 删 11、`LICENSE.txt` 不进 `skipped` | ``test_release_shape_installs_and_uninstalls_eleven_files`` |
| N4 并发下载各用各的 `.part`（`mkstemp`） | ``test_concurrent_downloads_use_unique_part_files`` |
| N5 `GetLastError` 区分"枚举到头"与"API 出错" | ``test_game_running_tells_enumeration_end_apart_from_win32_errors`` |
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import http.client
import io
import json
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
mod_install = _pkg.mod_install
mod_probe = _pkg.mod_probe
settings_mod = _pkg.settings

#: mod 发布包里的 9 个期望文件（6 个 pyc + 3 个 json），和 ``mod_probe.EXPECTED_FILES`` 同一份。
MOD_FILES: tuple[str, ...] = (
    "mod_wot_copilot.pyc",
    "wot_copilot_collector.pyc",
    "wot_copilot_consts.pyc",
    "wot_copilot_emitter.pyc",
    "wot_copilot_events.pyc",
    "wot_copilot_probes.pyc",
    "vehicles_mech.json",
    "drum_kinds.json",
    "vstats_pool.json",
)
#: 真实发布包的 payload = 9 个期望文件 + ``LICENSE.txt``（fix2 N1）。manifest 列这 10 条、
#: ``latest.json.files = 10``，面板确认框 / 写入数是 **11**（10 + manifest 自己）。
RELEASE_FILES: tuple[str, ...] = (*MOD_FILES, *mod_probe.EXTRA_FILE_NAMES)
CLIENT_VERSION = "2.4.2.1"
#: Gitee 两步：OpenAPI（取 tag）→ 该 tag 的资产。
GITEE_API = mod_install.GITEE_RELEASE_API_URL
GITEE_TAG = "v2.05"
GITEE_ASSET = mod_install.GITEE_ASSET_URL_TEMPLATE.format(tag=GITEE_TAG)
#: GitHub 稳定别名，302 到 ``*.githubusercontent.com`` 上的真实资产。
GITHUB_LATEST = mod_install.GITHUB_LATEST_URL
GITHUB_CDN = "https://objects.githubusercontent.com/neko_wot/latest.json"
GITEE_ZIP = "https://gitee.com/fat-cat-diary/neko_wot_mod/releases/download/v2.06/neko_wot_mod_2.06.zip"
GITHUB_ZIP = "https://github.com/feimaoriji/wot-copilot-data-mod/releases/download/v2.06/neko_wot_mod_2.06.zip"


# ===================================================================== 假传输
class _FakeResponse:
    """``fetcher`` 返回值的替身：status / headers / read / close（见 ``mod_install`` 顶部契约）。"""

    def __init__(self, status: int = 200, body: bytes = b"", headers: dict | None = None) -> None:
        self.status = int(status)
        self.headers = dict(headers or {})
        self._stream = io.BytesIO(body)
        self.closed = False

    def read(self, amount: int = -1) -> bytes:
        return self._stream.read(amount)

    def close(self) -> None:
        self.closed = True


class _FakeNet:
    """URL → 响应工厂；``calls`` 记录每一次请求（用来证明"只请求了该请求的地址"）。"""

    def __init__(self, routes: dict | None = None) -> None:
        self.routes = dict(routes or {})
        self.calls: list[str] = []

    def __call__(self, url: str, timeout: float) -> _FakeResponse:
        self.calls.append(url)
        route = self.routes.get(url)
        if route is None:
            return _FakeResponse(404, b"not found")
        return route() if callable(route) else route


def _resp(status: int = 200, body: bytes = b"", headers: dict | None = None):
    return lambda: _FakeResponse(status, body, headers)


def _redirect(location: str):
    return lambda: _FakeResponse(302, b"", {"Location": location})


def _tag_doc(tag: str = GITEE_TAG) -> bytes:
    """Gitee OpenAPI ``/releases/latest`` 的最小响应（我们只读 ``tag_name``）。"""
    return json.dumps(
        {"tag_name": tag, "name": f"WoT Copilot mod {tag}", "prerelease": False},
        ensure_ascii=False,
    ).encode("utf-8")


def _gitee_net(body: bytes, *, version: str = "2.06", tag: str = GITEE_TAG) -> _FakeNet:
    """Gitee 两步：OpenAPI 200（给 tag）→ 该 tag 的 latest.json 200。"""
    asset = mod_install.GITEE_ASSET_URL_TEMPLATE.format(tag=tag)
    return _FakeNet({GITEE_API: _resp(200, _tag_doc(tag)), asset: _resp(200, _latest_bytes(body, version=version))})


def _github_net(body: bytes, *, version: str = "2.06") -> _FakeNet:
    """GitHub：稳定别名 302 → CDN 200。"""
    return _FakeNet({GITHUB_LATEST: _redirect(GITHUB_CDN), GITHUB_CDN: _resp(200, _latest_bytes(body, version=version))})


# ===================================================================== 造数据
def _zip_bytes(files: dict[str, bytes], *, version: str = "2.06", bom: bool = False) -> bytes:
    """按真实发布包的形状造 zip：payload（默认 10 个，含 LICENSE.txt）+ ``mod_manifest.json``。

    manifest 自己**不列**自己；``bom=True`` 时 manifest 前面带 UTF-8 BOM（P2-4：Windows 上
    写出来的 JSON 可能带 BOM）。
    """
    manifest = {
        "schema": "neko_wot_mod/1",
        "version": version,
        "built_at": "2026-12-06T14:28:24+08:00",
        "files": [
            {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
            for name, data in sorted(files.items())
        ],
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    if bom:
        manifest_bytes = b"\xef\xbb\xbf" + manifest_bytes
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("mod_manifest.json", manifest_bytes)
    return buffer.getvalue()


def _release_files(version: str = "2.06") -> dict[str, bytes]:
    """真实发布包形状的 payload：9 个期望文件 + ``LICENSE.txt``。"""
    return {name: f"{name}:{version}-payload".encode("utf-8") for name in RELEASE_FILES}


def _latest_doc(
    body: bytes, *, version: str = "2.06", files: int = len(RELEASE_FILES), urls: list[str] | None = None
) -> dict:
    """``latest.json`` 的最小形状。

    ``files`` 的口径 = **manifest 列出的文件数**（真实发布工具写的是 10：9 个 mod 文件
    + ``LICENSE.txt``，不含 manifest 自己）；面板确认框显示 / 回传的是 ``files + 1``
    （真正写进游戏目录的个数 = **11**）。
    """
    return {
        "schema": "neko_wot_mod/1",
        "version": version,
        "client": "any",
        "size": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "files": files,
        "urls": urls if urls is not None else [GITEE_ZIP, GITHUB_ZIP],
        "notes": f"WoT Copilot mod v{version}",
        "published_at": "2026-12-06T14:28:24+08:00",
    }


def _latest_bytes(body: bytes, **kwargs) -> bytes:
    return json.dumps(_latest_doc(body, **kwargs), ensure_ascii=False).encode("utf-8")


def _gitee_asset_with(raw: bytes, *, tag: str = GITEE_TAG) -> _FakeNet:
    """Gitee 第二步返回任意字节（用来造坏 latest.json），第一步仍给合法 tag。"""
    asset = mod_install.GITEE_ASSET_URL_TEMPLATE.format(tag=tag)
    return _FakeNet({GITEE_API: _resp(200, _tag_doc(tag)), asset: _resp(200, raw)})


def _make_game(root: Path, client_version: str = CLIENT_VERSION) -> Path:
    """假游戏根：有 ``version.xml`` 就够 ``probe()`` 认出客户端版本。"""
    root.mkdir(parents=True, exist_ok=True)
    major, minor, patch, build = client_version.split(".")
    (root / "version.xml").write_text(
        "<version>"
        f"<major>{major}</major><minor>{minor}</minor><patch>{patch}</patch><build>{build}</build>"
        "</version>",
        encoding="utf-8",
    )
    return root


def _target(root: Path, client_version: str = CLIENT_VERSION) -> Path:
    return root / "res_mods" / client_version / "scripts" / "client" / "gui" / "mods"


def _started(tmp_path: Path, section: dict | None = None):
    """起一个插件实例（走真 ``startup()``）；数据目录**改道**到 ``tmp_path``。

    ⚠️ 真 SDK 的 ``NekoPluginBase.data_path()`` 会解析到这台机器真实的 N.E.K.O 用户目录
    （宿主仓 ``tests/process_isolation.py`` 会拦下这种写入）；桩后端则用 ``host.data_root``。
    这里统一在实例上把 ``data_path`` 指向 ``tmp_path``，两种后端行为一致。
    """
    host = sdk_stub.FakeHostCtx(section)
    host.data_root = tmp_path / "plugin-data"
    plugin = _pkg.NekoWotPlugin(host)
    base = host.data_root / "plugins" / host.plugin_id / "data"
    plugin.data_path = lambda *parts: base.joinpath(*parts) if parts else base
    result = asyncio.run(plugin.startup())
    assert result.is_ok()
    return plugin, host


def _run(coroutine):
    return asyncio.run(coroutine)


# ===================================================================== ① latest
def test_latest_parsing_and_channel_priority():
    body = _zip_bytes(_release_files())

    # Gitee 是**两步**：先 OpenAPI 拿 tag，再取该 tag 的 latest.json
    net = _gitee_net(body, version="2.06")
    latest = mod_install.fetch_latest("auto", timeout=5.0, fetcher=net)
    assert latest["channel"] == "gitee", "auto 必须先试 Gitee"
    assert net.calls == [GITEE_API, GITEE_ASSET], "Gitee 走 OpenAPI → 资产两步；通了就不该再打 GitHub"
    assert latest["version"] == "2.06"
    assert latest["size"] == len(body)
    assert latest["sha256"] == hashlib.sha256(body).hexdigest()
    assert latest["url"] == GITEE_ZIP
    assert latest["files"] == len(RELEASE_FILES)
    for key in ("version", "sha256", "size", "url", "channel"):
        assert key in latest, f"fetch_latest 必须返回 {key}"

    # 显式 github：稳定别名 302 → CDN 200，只打 GitHub，且下载地址优先选 GitHub 自己的
    net_github = _github_net(body, version="2.05")
    latest = mod_install.fetch_latest("github", fetcher=net_github)
    assert net_github.calls == [GITHUB_LATEST, GITHUB_CDN]
    assert latest["channel"] == "github"
    assert latest["url"] == GITHUB_ZIP

    # auto + Gitee 404（OpenAPI 都不通）→ 回落 GitHub
    net_fallback = _github_net(body, version="2.05")
    latest = mod_install.fetch_latest("auto", fetcher=net_fallback)
    assert net_fallback.calls == [GITEE_API, GITHUB_LATEST, GITHUB_CDN], "Gitee 404 后必须落到 GitHub"
    assert latest["channel"] == "github"

    # 脏值 = auto（两个源都试）
    net_dirty = _github_net(body)
    assert mod_install.fetch_latest("nonsense", fetcher=net_dirty)["channel"] == "github"
    assert net_dirty.calls == [GITEE_API, GITHUB_LATEST, GITHUB_CDN]


def test_gitee_two_step_and_github_alias_urls():
    """2026-12-06 实测修正：URL 必须就是那两个（raw/master 两个都 404）。"""
    assert GITHUB_LATEST == "https://github.com/feimaoriji/wot-copilot-data-mod/releases/latest/download/latest.json"
    assert GITEE_API == "https://gitee.com/api/v5/repos/fat-cat-diary/neko_wot_mod/releases/latest"
    assert mod_install.GITEE_ASSET_URL_TEMPLATE.format(tag="v2.05") == (
        "https://gitee.com/fat-cat-diary/neko_wot_mod/releases/download/v2.05/latest.json"
    )
    assert mod_install.LATEST_URLS == {"gitee": GITEE_API, "github": GITHUB_LATEST}
    for url in (GITEE_API, GITHUB_LATEST, GITEE_ASSET):
        assert mod_install.check_url(url) == url, "三个地址都必须能过 HTTPS + 白名单"

    body = _zip_bytes(_release_files())
    # Gitee：OpenAPI 里的 tag_name 决定第二步地址
    net = _FakeNet(
        {
            GITEE_API: _resp(200, _tag_doc("v2.05")),
            "https://gitee.com/fat-cat-diary/neko_wot_mod/releases/download/v2.05/latest.json": _resp(
                200, _latest_bytes(body)
            ),
        }
    )
    assert mod_install.fetch_latest("gitee", fetcher=net)["version"] == "2.06"
    assert net.calls == [
        GITEE_API,
        "https://gitee.com/fat-cat-diary/neko_wot_mod/releases/download/v2.05/latest.json",
    ]

    # OpenAPI 没有 tag_name → 直接判坏（不许瞎猜一个 tag）
    no_tag = _FakeNet({GITEE_API: _resp(200, b'{"name": "no tag here"}')})
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.fetch_latest("gitee", fetcher=no_tag)
    assert caught.value.reason == "bad_latest"
    assert "tag_name" in caught.value.message


def test_github_alias_redirect_302_to_cdn():
    """GitHub 稳定别名 302 到 ``*.githubusercontent.com``：必须跟着走（仍算 1 次跳转）。"""
    body = _zip_bytes(_release_files())
    cdn = "https://github-releases.githubusercontent.com/neko_wot/latest.json"
    net = _FakeNet({GITHUB_LATEST: _redirect(cdn), cdn: _resp(200, _latest_bytes(body))})
    latest = mod_install.fetch_latest("github", fetcher=net)
    assert latest["version"] == "2.06"
    assert net.calls == [GITHUB_LATEST, cdn]


def test_gitee_404_falls_back_to_github():
    """Gitee OpenAPI 404 → auto 必须落到 GitHub（并把 Gitee 的失败原因留在原话里）。"""
    body = _zip_bytes(_release_files())
    net = _FakeNet(
        {
            GITEE_API: _resp(404, b"not found"),
            GITHUB_LATEST: _redirect(GITHUB_CDN),
            GITHUB_CDN: _resp(200, _latest_bytes(body, version="2.05")),
        }
    )
    latest = mod_install.fetch_latest("auto", fetcher=net)
    assert latest["channel"] == "github"
    assert latest["attempted"] == ["gitee", "github"]
    assert net.calls == [GITEE_API, GITHUB_LATEST, GITHUB_CDN]


def test_errors_keep_channel_and_url():
    """每个渠道的失败原话都必须能看出「哪个源 + 哪个地址」。"""
    with pytest.raises(mod_install.ModInstallError) as gitee_err:
        mod_install.fetch_latest("gitee", fetcher=_FakeNet({GITEE_API: _resp(500, b"boom")}))
    message = gitee_err.value.message
    assert "gitee" in message and GITEE_API in message
    assert gitee_err.value.details.get("channel") == "gitee"
    assert gitee_err.value.details.get("url") == GITEE_API

    with pytest.raises(mod_install.ModInstallError) as github_err:
        mod_install.fetch_latest("github", fetcher=_FakeNet({GITHUB_LATEST: _resp(404, b"")}))
    message = github_err.value.message
    assert "github" in message and GITHUB_LATEST in message


def test_latest_rejects_broken_documents():
    body = _zip_bytes(_release_files())
    good = _latest_doc(body)

    def net_with(document) -> _FakeNet:
        if isinstance(document, bytes):
            raw = document
        else:
            raw = json.dumps(document, ensure_ascii=False).encode("utf-8")
        return _gitee_asset_with(raw)

    with pytest.raises(mod_install.ModInstallError) as broken:
        mod_install.fetch_latest("gitee", fetcher=net_with(b"<html>502</html>"))
    assert broken.value.reason == "bad_latest"
    assert GITEE_ASSET in broken.value.message

    with pytest.raises(mod_install.ModInstallError) as schema:
        mod_install.fetch_latest("gitee", fetcher=net_with({**good, "schema": "other/1"}))
    assert schema.value.reason == "bad_latest"

    with pytest.raises(mod_install.ModInstallError) as no_urls:
        mod_install.fetch_latest("gitee", fetcher=net_with({**good, "urls": ["http://gitee.com/x.zip"]}))
    assert no_urls.value.reason == "url_blocked"

    with pytest.raises(mod_install.ModInstallError) as oversized:
        mod_install.fetch_latest(
            "gitee", fetcher=net_with({**good, "size": mod_install.MAX_DOWNLOAD_BYTES + 1})
        )
    assert oversized.value.reason == "size_limit"

    # 两个源都坏 → 原话里两个渠道各自的原因都在（含各自的 URL）
    with pytest.raises(mod_install.ModInstallError) as both:
        mod_install.fetch_latest("auto", fetcher=_FakeNet({}))
    message = both.value.message
    assert "Gitee" in message and "GitHub" in message
    assert GITEE_API in message and GITHUB_LATEST in message


# ===================================================================== ② 域名 / HTTP
def test_non_whitelisted_hosts_and_plain_http_are_rejected():
    ok = [
        GITEE_API,
        GITEE_ASSET,
        GITHUB_LATEST,
        GITHUB_CDN,
        "https://github-releases.githubusercontent.com/abc.zip",
        "https://release-assets.githubusercontent.com/token/abc.zip",
        # Gitee release 资产的下载 CDN（实测 302 的落点，见下方链路用例）
        "https://foruda.gitee.com/attach_file/1/latest.json?token=x&ts=1",
    ]
    for url in ok:
        assert mod_install.check_url(url) == url

    bad = [
        "http://gitee.com/x/latest.json",
        "https://evil.example/latest.json",
        "https://gitee.com.evil.example/latest.json",
        "https://evil-gitee.com/x/latest.json",
        "https://foruda.gitee.com.evil.example/x",
        "https://github.com@evil.example/latest.json",
        "https://user:pw@gitee.com/x/latest.json",
        "https://gitee.com:8080/x/latest.json",
        "ftp://gitee.com/x",
        "not a url",
        "",
        None,
        # A1：``*.githubusercontent.com`` 只认已知 CDN 前缀 —— 任意用户仓的 raw 文件不放行
        "https://raw.githubusercontent.com/o/r/master/latest.json",
        "https://evil.githubusercontent.com/x.zip",
    ]
    for url in bad:
        with pytest.raises(mod_install.ModInstallError) as caught:
            mod_install.check_url(url)
        assert caught.value.reason == "url_blocked", url

    # 重定向到白名单外 → 也拒绝（每一跳都要过闸）
    net = _FakeNet({GITHUB_LATEST: _redirect("https://evil.example/latest.json")})
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.fetch_latest("github", fetcher=net)
    assert caught.value.reason == "url_blocked"
    assert net.calls == [GITHUB_LATEST], "被拒的重定向地址不该被真的请求"

    # Gitee 第二步拼出来的地址也过同一道闸（tag 来自远端，不能让它跳出去）
    weird_tag = _FakeNet({GITEE_API: _resp(200, _tag_doc("../../evil"))})
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.fetch_latest("gitee", fetcher=weird_tag)
    assert caught.value.reason == "bad_latest", "带斜杠的 tag 必须在拼 URL 前就被拒"
    assert weird_tag.calls == [GITEE_API]


def test_gitee_asset_redirect_chain_through_its_cdn():
    """Gitee 真实跳转链（2026-12-06 实测）：资产 → attach_files → foruda.gitee.com（200）。

    ``foruda.gitee.com`` 是 gitee.com 的子域，白名单放行 ``*.gitee.com`` 才走得通；
    这里把整条链原样模拟一遍，防止以后有人"为了安全"把子域规则删掉、让 Gitee 源静默死掉。
    """
    assert mod_install.ALLOWED_GITEE_SUFFIX == ".gitee.com"
    body = _zip_bytes(_release_files())
    attach = "https://gitee.com/fat-cat-diary/neko_wot_mod/attach_files/4009755/download/latest.json"
    cdn = "https://foruda.gitee.com/attach_file/1796538541609722212/latest.json?token=x&ts=1"
    net = _FakeNet(
        {
            GITEE_API: _resp(200, _tag_doc(GITEE_TAG)),
            GITEE_ASSET: _redirect(attach),
            attach: _redirect(cdn),
            cdn: _resp(200, _latest_bytes(body)),
        }
    )
    latest = mod_install.fetch_latest("gitee", fetcher=net)
    assert latest["version"] == "2.06"
    assert net.calls == [GITEE_API, GITEE_ASSET, attach, cdn], "两次跳转都要跟着走（≤3）"
    assert latest["sha256"] == hashlib.sha256(body).hexdigest()


# ===================================================================== ③ 重定向上限
def test_redirects_are_validated_and_capped():
    body = _zip_bytes(_release_files())
    hop1 = "https://github.com/a/1"
    hop2 = "https://github.com/a/2"
    hop3 = "https://github.com/a/3"

    # 正好 3 次跳转 = 允许（第 4 次才拒绝）
    net = _FakeNet(
        {
            GITHUB_LATEST: _redirect(hop1),
            hop1: _redirect(hop2),
            hop2: _redirect(hop3),
            hop3: _resp(200, _latest_bytes(body)),
        }
    )
    latest = mod_install.fetch_latest("github", fetcher=net)
    assert latest["version"] == "2.06"
    assert net.calls == [GITHUB_LATEST, hop1, hop2, hop3]

    # 第 4 次跳转 → 拒绝；第 4 个 Location 只校验、不请求
    net4 = _FakeNet(
        {
            GITHUB_LATEST: _redirect(hop1),
            hop1: _redirect(hop2),
            hop2: _redirect(hop3),
            hop3: _redirect("https://github.com/a/4"),
        }
    )
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.fetch_latest("github", fetcher=net4)
    assert caught.value.reason == "redirect"
    assert "3" in caught.value.message
    assert net4.calls == [GITHUB_LATEST, hop1, hop2, hop3], net4.calls

    # 302 但没有 Location → 明确报错（不静默当成功）
    with pytest.raises(mod_install.ModInstallError) as missing:
        mod_install.fetch_latest("github", fetcher=_FakeNet({GITHUB_LATEST: _resp(302, b"")}))
    assert missing.value.reason == "redirect"


# ===================================================================== ④ sha256
def test_sha256_mismatch_aborts_without_leaving_files(tmp_path):
    body = _zip_bytes(_release_files())
    dest = tmp_path / "dl"
    net = _FakeNet({GITEE_ZIP: _resp(200, body)})
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.download(GITEE_ZIP, dest, "0" * 64, len(body), fetcher=net)
    assert caught.value.reason == "sha256_mismatch"
    assert list(dest.iterdir()) == [], "sha256 不符必须删掉临时文件（磁盘上不留半成品）"

    # 正确 sha256 → 下载成功、文件名来自 URL
    good = hashlib.sha256(body).hexdigest()
    path = mod_install.download(GITEE_ZIP, dest, good, len(body), fetcher=net)
    assert Path(path).name == "neko_wot_mod_2.06.zip"
    assert Path(path).read_bytes() == body
    assert net.calls == [GITEE_ZIP, GITEE_ZIP]


# ===================================================================== ⑤ 大小 / 条目数
def test_size_limits_reject_before_touching_the_disk(tmp_path):
    body = _zip_bytes(_release_files())
    dest = tmp_path / "dl"
    net = _FakeNet({GITEE_ZIP: _resp(200, body)})

    # 声明的大小超过 20MB → 连请求都不发
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.download(
            GITEE_ZIP, dest, hashlib.sha256(body).hexdigest(), mod_install.MAX_DOWNLOAD_BYTES + 1, fetcher=net
        )
    assert caught.value.reason == "size_limit"
    assert net.calls == []
    assert not dest.exists()

    # 实际给少了 / 给多了 → 中止，不留文件
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.download(GITEE_ZIP, dest, hashlib.sha256(body).hexdigest(), len(body) - 10, fetcher=net)
    assert caught.value.reason == "size_mismatch"
    assert list(dest.iterdir()) == []

    # 解压后总大小超限 → validate_zip 拒绝
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("big.bin", b"\0" * (mod_install.MAX_EXTRACT_BYTES + 1))
        archive.writestr("mod_manifest.json", b"{}")
    path = tmp_path / "huge.zip"
    path.write_bytes(buffer.getvalue())
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.validate_zip(path)
    assert caught.value.reason == "too_large"

    # 文件数超限 → 拒绝
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for index in range(mod_install.MAX_ZIP_FILES + 1):
            archive.writestr(f"f{index}.pyc", b"x")
        archive.writestr("mod_manifest.json", b"{}")
    path = tmp_path / "many.zip"
    path.write_bytes(buffer.getvalue())
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.validate_zip(path)
    assert caught.value.reason == "too_many_files"


# ===================================================================== ⑥ zip 穿越
@pytest.mark.parametrize(
    "name",
    [
        "../evil.pyc",
        "../../evil.pyc",
        "/abs/evil.pyc",
        "C:\\Windows\\evil.pyc",
        "C:/Windows/evil.pyc",
        "sub/../../evil.pyc",
        "./../evil.pyc",
    ],
)
def test_zip_path_traversal_is_rejected(tmp_path, name):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, b"evil")
        archive.writestr("mod_manifest.json", json.dumps({"version": "2.06", "files": []}).encode())
    path = tmp_path / "evil.zip"
    path.write_bytes(buffer.getvalue())
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.validate_zip(path)
    assert caught.value.reason == "unsafe_path", caught.value.message


def test_backslash_names_are_rejected_by_the_name_gate():
    """⚠️ ``zipfile.writestr`` 在 Windows 上会把 ``\\`` 归一成 ``/``，所以反斜杠穿越

    只能在名字闸这一层直接验（真机上别的平台打出来的 zip 名字是原样字节）。
    """
    for name in ("sub\\evil.pyc", "..\\..\\evil.pyc", "..\\evil.pyc"):
        with pytest.raises(mod_install.ModInstallError) as caught:
            mod_install._safe_zip_name(name)
        assert caught.value.reason == "unsafe_path"
    assert mod_install._safe_zip_name("wot_copilot_events.pyc") == "wot_copilot_events.pyc"


def test_zip_without_manifest_or_with_bad_hashes_is_rejected(tmp_path):
    # 没有 mod_manifest.json
    path = tmp_path / "no_manifest.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mod_wot_copilot.pyc", b"x")
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.validate_zip(path)
    assert caught.value.reason == "manifest_missing"

    # manifest 里的 sha256 对不上包里的文件
    path = tmp_path / "bad_hash.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mod_wot_copilot.pyc", b"x")
        archive.writestr(
            "mod_manifest.json",
            json.dumps({"version": "2.06", "files": [{"name": "mod_wot_copilot.pyc", "sha256": "a" * 64}]}).encode(),
        )
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.validate_zip(path)
    assert caught.value.reason == "sha256_mismatch"

    # manifest 列了包里没有的文件
    path = tmp_path / "missing_entry.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mod_wot_copilot.pyc", b"x")
        archive.writestr(
            "mod_manifest.json",
            json.dumps({"version": "2.06", "files": [{"name": "wot_copilot_events.pyc", "sha256": "a" * 64}]}).encode(),
        )
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.validate_zip(path)
    assert caught.value.reason == "zip_entry_missing"

    # 不是 zip
    path = tmp_path / "not_a_zip.zip"
    path.write_bytes(b"hello")
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.validate_zip(path)
    assert caught.value.reason == "bad_zip"


# ===================================================================== ⑦ 正常安装 / 更新
def test_install_writes_release_files_plus_manifest(tmp_path):
    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    backup = tmp_path / "backup"

    result = mod_install.install(
        zip_path, root, CLIENT_VERSION, backup, running=False, now=datetime(2026, 12, 6, 22, 30, 1)
    )
    target = _target(root)
    assert result["version"] == "2.06"
    assert result["written_n"] == 11, "10 个 payload（9 个 mod 文件 + LICENSE.txt）+ mod_manifest.json"
    assert result["target"] == str(target.resolve())
    assert result["backup_dir"] == "", "全新安装没有同名旧文件 → 不建备份目录"
    assert not backup.exists()
    for name, data in files.items():
        assert (target / name).read_bytes() == data, name
    assert (target / "mod_manifest.json").is_file()
    assert len([item for item in target.iterdir() if item.is_file()]) == 11
    assert not list(target.glob("*.neko_tmp")), "临时文件必须已经被 os.replace 掉"

    # 覆盖更新：旧文件先备份到 backup/<YYYYmmdd_HHMMSS>/
    newer = _release_files("2.07")
    zip_v2 = tmp_path / "mod_v207.zip"
    zip_v2.write_bytes(_zip_bytes(newer, version="2.07"))
    result = mod_install.install(
        zip_v2, root, CLIENT_VERSION, backup, running=False, now=datetime(2026, 12, 7, 9, 5, 0)
    )
    assert result["version"] == "2.07"
    assert result["backup_dir"] == str(backup / "20261207_090500")
    assert result["backed_up"] == sorted([*files, "mod_manifest.json"])
    for name in files:
        assert (backup / "20261207_090500" / name).read_bytes() == files[name]
        assert (target / name).read_bytes() == newer[name]


# ===================================================================== ⑧ 回滚
def test_install_rolls_back_when_a_write_fails(tmp_path, monkeypatch):
    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    target = _target(root)
    target.mkdir(parents=True)
    # 装前现场：有两个**旧版**文件，回滚必须把它们恢复回来
    (target / MOD_FILES[0]).write_bytes(b"old-mod-file")
    (target / MOD_FILES[1]).write_bytes(b"old-mod-file-2")

    real_write_one = mod_install._write_one
    calls = {"n": 0}

    def flaky_write_one(path, name, data):
        calls["n"] += 1
        if calls["n"] == 3:
            raise mod_install.ModInstallError("write_failed", "模拟磁盘写满")
        return real_write_one(path, name, data)

    monkeypatch.setattr(mod_install, "_write_one", flaky_write_one)
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(
            zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False, now=datetime(2026, 12, 6, 22, 30, 1)
        )
    error = caught.value
    assert error.reason == "write_failed"
    assert error.rolled_back is True
    assert "已回滚" in error.message

    # 旧文件回来了；本次新建的文件一个都不留；目录保留（不删）
    assert (target / MOD_FILES[0]).read_bytes() == b"old-mod-file"
    assert (target / MOD_FILES[1]).read_bytes() == b"old-mod-file-2"
    assert not (target / MOD_FILES[2]).exists()
    assert not (target / "mod_manifest.json").exists()
    assert target.is_dir()


# ===================================================================== ⑨ 游戏进程闸
def test_game_running_blocks_install_and_uninstall(tmp_path):
    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=True)
    assert caught.value.reason == "game_running"
    assert not _target(root).exists(), "游戏在跑时一个文件都不许写"

    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.uninstall(root, CLIENT_VERSION, running=True)
    assert caught.value.reason == "game_running"

    # 进程名判据（不依赖本机真的开着游戏）
    assert mod_install.is_game_process("WorldOfTanks.exe")
    assert mod_install.is_game_process("worldoftanks_cn.exe")
    assert not mod_install.is_game_process("notepad.exe")
    assert not mod_install.is_game_process("wot.exe")
    assert not mod_install.is_game_process(None)


# ===================================================================== ⑩ 卸载
def test_uninstall_only_removes_manifest_files(tmp_path):
    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    mod_install.install(
        zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False, now=datetime(2026, 12, 6, 22, 30, 1)
    )
    target = _target(root)
    # 玩家自己的东西：不在 manifest 里，卸载**一个字都不许动**
    (target / "my_own_mod.pyc").write_bytes(b"mine")
    (target / "notes.txt").write_text("hi", encoding="utf-8")

    result = mod_install.uninstall(root, CLIENT_VERSION, running=False)
    assert sorted(result["removed"]) == sorted([*files, "mod_manifest.json"])
    assert result["version"] == "2.06"
    assert result["missing"] == []
    assert (target / "my_own_mod.pyc").read_bytes() == b"mine"
    assert (target / "notes.txt").is_file()
    assert target.is_dir(), "⛔ 卸载不删目录"
    assert target.parent.parent.is_dir(), "res_mods 那几层目录也保留"

    # 再卸一次：manifest 已经没了 → 一个文件都不删，只报原因
    again = mod_install.uninstall(root, CLIENT_VERSION, running=False)
    assert again["removed"] == []
    assert any("一个都没删" in note for note in again["notes"])
    assert (target / "my_own_mod.pyc").is_file()


# ===================================================================== ⑪ 自动检查
def test_auto_check_default_and_off_switch(tmp_path, monkeypatch):
    assert settings_mod.parse_settings({}).mod_auto_check is True
    assert settings_mod.parse_settings({"mod_auto_check": "false"}).mod_auto_check is False
    assert settings_mod.parse_settings({"mod_auto_check": "maybe"}).mod_auto_check is True, "脏值回落 true"
    assert settings_mod.parse_settings({}).mod_channel == "auto"
    assert settings_mod.parse_settings({"mod_channel": "GitHub"}).mod_channel == "github"
    assert settings_mod.parse_settings({"mod_channel": "nope"}).mod_channel == "auto", "脏值回落 auto"

    root = _make_game(tmp_path / "game")
    plugin, _host = _started(tmp_path, {"mod_auto_check": False, "wot_game_dir": str(root)})
    calls: list[str] = []

    def counter(channel="auto", timeout=30, fetcher=None, deadline=None):
        calls.append(channel)
        raise mod_install.ModInstallError("network", "测试注入：不走网络")

    monkeypatch.setattr(mod_install, "fetch_latest", counter)
    skipped = _run(plugin.check_mod_update_entry(auto=True))
    assert skipped.is_ok()
    assert skipped.value["skipped"] == "auto_check_disabled"
    assert calls == [], "关掉自动检查 = 一个请求都不发"

    # 手动检查（auto=false）不受这条开关限制：仍然真的去查一次（这里被计数器拦下）
    result = _run(plugin.check_mod_update_entry(auto=False))
    assert result.is_err()
    assert calls == ["auto"]


# ===================================================================== 动作层
def test_check_update_action_reports_local_remote_and_target(tmp_path, monkeypatch):
    files = _release_files()
    body = _zip_bytes(files)
    root = _make_game(tmp_path / "game")
    # 本地先装一版 2.05
    old_zip = tmp_path / "old.zip"
    old_zip.write_bytes(_zip_bytes(files, version="2.05"))
    mod_install.install(old_zip, root, CLIENT_VERSION, tmp_path / "backup", running=False)

    plugin, _host = _started(tmp_path, {"wot_game_dir": str(root), "mod_channel": "auto"})
    net = _gitee_net(body, version="2.06")
    real_fetch = mod_install.fetch_latest
    monkeypatch.setattr(
        mod_install,
        "fetch_latest",
        lambda channel="auto", timeout=30, fetcher=None, deadline=None: real_fetch(
            channel, timeout=timeout, fetcher=net
        ),
    )
    result = _run(plugin.check_mod_update_entry(auto=True))
    assert result.is_ok(), result.error
    payload = result.value
    assert payload["local"] == "2.05"
    assert payload["remote"] == "2.06"
    assert payload["has_update"] is True
    assert payload["channel"] == "auto"
    assert payload["source"] == "gitee"
    assert net.calls == [GITEE_API, GITEE_ASSET], "auto 时真走的是 Gitee 两步"
    assert payload["target"] == str(_target(root).resolve())
    assert payload["files"] == len(RELEASE_FILES)
    assert payload["write_files"] == len(RELEASE_FILES) + 1, "确认框要显示真正写入的数（manifest 文件数 + manifest 自己）"

    # probe_mod 的返回体多了 latest / update_available，已有键一个不少
    probe = _run(plugin.probe_mod_entry())
    assert probe.is_ok()
    assert probe.value["latest"]["version"] == "2.06"
    assert probe.value["update_available"] is True
    for key in ("status", "game_root", "client_version", "mods_dir", "installed_version", "files", "manifest", "notes"):
        assert key in probe.value, key


def test_install_and_uninstall_actions_end_to_end(tmp_path, monkeypatch):
    files = _release_files()
    body = _zip_bytes(files)
    root = _make_game(tmp_path / "game")
    plugin, _host = _started(tmp_path, {"wot_game_dir": str(root)})

    net = _FakeNet(
        {
            GITEE_API: _resp(200, _tag_doc(GITEE_TAG)),
            GITEE_ASSET: _resp(200, _latest_bytes(body)),
            GITEE_ZIP: _resp(200, body),
        }
    )
    real_fetch = mod_install.fetch_latest
    real_download = mod_install.download
    monkeypatch.setattr(
        mod_install,
        "fetch_latest",
        lambda channel="auto", timeout=30, fetcher=None, deadline=None: real_fetch(
            channel, timeout=timeout, fetcher=net
        ),
    )
    monkeypatch.setattr(
        mod_install,
        "download",
        lambda url, dest, sha, size, timeout=30, fetcher=None, deadline=None: real_download(
            url, dest, sha, size, fetcher=net
        ),
    )
    monkeypatch.setattr(mod_install, "game_running", lambda: False)

    # 没有 confirm → 拒绝，一个文件都不写
    refused = _run(plugin.install_mod_entry())
    assert refused.is_err()
    assert "confirm" in str(refused.error)
    assert not _target(root).exists()

    # 确认后：下载 → 校验 → 写入 → 重新体检
    result = _run(plugin.install_mod_entry(confirm=True))
    assert result.is_ok(), result.error
    payload = result.value
    assert payload["installed"] is True
    assert payload["version"] == "2.06"
    assert payload["files_n"] == 11
    assert payload["probe"]["status"] == "ok", payload["probe"]["notes"]
    assert payload["probe"]["installed_version"] == "2.06"
    target = _target(root)
    for name in files:
        assert (target / name).is_file(), name
    # 下载包留在插件自己的数据目录（不写游戏目录）
    downloaded = tmp_path / "plugin-data" / "plugins" / "neko_wot" / "data" / "mod" / "tmp" / "neko_wot_mod_2.06.zip"
    assert downloaded.is_file(), "下载包应该留在插件数据目录，不该写进游戏目录"

    # 卸载：确认框 → 只删我们的文件
    assert _run(plugin.uninstall_mod_entry()).is_err()
    uninstalled = _run(plugin.uninstall_mod_entry(confirm=True))
    assert uninstalled.is_ok()
    assert len(uninstalled.value["removed"]) == 11
    assert uninstalled.value["probe"]["status"] == "missing"
    assert target.is_dir()
    for name in files:
        assert not (target / name).exists(), name
    assert not (target / "mod_manifest.json").exists()


def test_install_action_refuses_while_the_game_is_running(tmp_path, monkeypatch):
    root = _make_game(tmp_path / "game")
    plugin, _host = _started(tmp_path, {"wot_game_dir": str(root)})
    touched: list[str] = []

    def never(*args, **kwargs):
        touched.append("fetch")
        raise AssertionError("游戏在跑时不该开始下载")

    monkeypatch.setattr(mod_install, "game_running", lambda: True)
    monkeypatch.setattr(mod_install, "fetch_latest", never)
    result = _run(plugin.install_mod_entry(confirm=True))
    assert result.is_err()
    assert "正在运行" in str(result.error)
    assert touched == [], "游戏在跑时连 latest.json 都不该去读"
    assert not _target(root).exists()


# ---------------------------------------------------------------- 0.1.1 收尾：probe 带游戏进程三态
@pytest.mark.parametrize("running", [True, False, None])
def test_probe_reports_game_running_three_states(tmp_path, monkeypatch, running):
    """``probe_mod`` 返回 ``game_running`` 三态；只读探测，不影响体检结论。"""
    root = _make_game(tmp_path / "game")
    monkeypatch.setattr(mod_install, "game_running", lambda: running)

    payload = mod_probe.probe(root=str(root))
    assert payload["status"] == "missing", payload["notes"]
    assert payload["game_running"] is running

    plugin, _host = _started(tmp_path, {"wot_game_dir": str(root)})
    result = _run(plugin.probe_mod_entry())
    assert result.is_ok(), result.error
    assert result.value["game_running"] is running
    assert result.value["status"] == "missing"


def test_probe_still_reports_when_game_running_check_fails(tmp_path, monkeypatch):
    """查进程失败只能降级成 ``None``，体检照常返回（不报错、不丢已有键）。"""

    def boom():
        raise RuntimeError("process enumeration failed")

    root = _make_game(tmp_path / "game")
    monkeypatch.setattr(mod_install, "game_running", boom)
    payload = mod_probe.probe(root=str(root))
    assert payload["status"] == "missing", payload["notes"]
    assert payload["game_running"] is None


# ===================================================================== 不联网证明
def test_whole_chain_never_touches_the_real_network(tmp_path, monkeypatch):
    """把 ``default_fetcher`` 换成"一被调用就炸"，整条链（检查 → 下载 → 安装）还要能跑完。"""
    files = _release_files()
    body = _zip_bytes(files)
    net = _FakeNet(
        {
            GITEE_API: _resp(200, _tag_doc(GITEE_TAG)),
            GITEE_ASSET: _resp(200, _latest_bytes(body)),
            GITEE_ZIP: _resp(200, body),
        }
    )

    def boom(url, timeout):  # pragma: no cover - 真被调用就是测试失败
        raise AssertionError(f"测试里不许发真实网络请求：{url}")

    monkeypatch.setattr(mod_install, "default_fetcher", boom)
    fetched = mod_install.fetch_latest("gitee", fetcher=net)
    zip_path = mod_install.download(fetched["url"], tmp_path / "dl", fetched["sha256"], fetched["size"], fetcher=net)
    root = _make_game(tmp_path / "game")
    result = mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False)
    assert result["written_n"] == 11
    assert net.calls == [GITEE_API, GITEE_ASSET, GITEE_ZIP]


# ===================================================================== 审计修复（2026-12-07）
# 这一段对应 `dsh_stage2_fix_20261207.md` 的 P1-1 / P1-2 / P1-3 / P2-1 / P2-3 / P2-4 / P2-5。
# 全部离线：网络靠 ``_FakeNet`` 注入，游戏进程闸靠 ``running=`` / monkeypatch，时间用
# ``time.monotonic()`` 的**已过期/很短**的 deadline（不 sleep 长于 0.2 秒）。


class _SlowResponse(_FakeResponse):
    """每块都慢一拍的响应：用来证明总 deadline 真的会中止下载（P2-1）。"""

    def __init__(self, body: bytes, *, delay: float = 0.1, chunk: int = 1024) -> None:
        super().__init__(200, body)
        self._delay = delay
        self._chunk = chunk

    def read(self, amount: int = -1) -> bytes:
        time.sleep(self._delay)
        return self._stream.read(min(amount, self._chunk) if amount > 0 else self._chunk)


class _BrokenResponse(_FakeResponse):
    """读到第 N 块时抛 ``http.client.IncompleteRead``（HTTPException，**不是** OSError）。"""

    def __init__(self, body: bytes, *, fail_after: int = 1, chunk: int = 1024) -> None:
        super().__init__(200, body)
        self._fail_after = fail_after
        self._chunk = chunk
        self._calls = 0

    def read(self, amount: int = -1) -> bytes:
        self._calls += 1
        if self._calls > self._fail_after:
            raise http.client.IncompleteRead(b"", self._chunk * 8)
        return self._stream.read(min(amount, self._chunk) if amount > 0 else self._chunk)


# ---------------------------------------------------------------- P1-1 写集白名单
def test_release_shape_installs_and_uninstalls_eleven_files(tmp_path):
    """fix2 N1（真实形状）：10 个 payload（9 个 mod 文件 + LICENSE.txt）+ manifest。

    * install 写 **11** 个（10 + manifest），LICENSE.txt 一个字节都不改名；
    * probe 仍是 ``ok``、``checked_n=9``（LICENSE 不在 EXPECTED_FILES 里，不要求也照样校验）；
    * uninstall 删 **11** 个（含 LICENSE.txt），``skipped`` 为空、目录保留。
    """
    files = _release_files()
    assert len(files) == 10 and "LICENSE.txt" in files
    zip_path = tmp_path / "release.zip"
    zip_path.write_bytes(_zip_bytes(files, version="2.05"))
    root = _make_game(tmp_path / "game")
    target = _target(root)

    result = mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False)
    assert result["written_n"] == 11
    assert sorted(result["files"]) == sorted([*RELEASE_FILES, "mod_manifest.json"])
    assert (target / "LICENSE.txt").read_bytes() == files["LICENSE.txt"]

    probe = mod_probe.probe(root=str(root))
    assert probe["status"] == "ok", probe["notes"]
    assert probe["manifest"]["checked_n"] == len(MOD_FILES)
    assert probe["manifest"]["bad"] == []

    removed = mod_install.uninstall(root, CLIENT_VERSION, running=False)
    assert removed["skipped"] == [], "LICENSE.txt 在写集白名单内，卸载不许把它当越界名跳过"
    assert sorted(removed["removed"]) == sorted([*RELEASE_FILES, "mod_manifest.json"])
    assert len(removed["removed"]) == 11
    assert not (target / "LICENSE.txt").exists()
    assert target.is_dir(), "⛔ 卸载不删目录"


def test_manifest_with_an_extra_file_is_rejected_before_writing(tmp_path):
    """① 发布包的 manifest 多列一个 ``evil.pyc`` → 拒绝安装，目标目录**零写入**。

    白名单 = ``mod_probe.EXPECTED_FILES``（6 pyc + 3 json）+ ``EXTRA_FILE_NAMES``
    （LICENSE.txt）+ ``mod_manifest.json``；越界名必须在 ``_snapshot``（备份）**之前**就拒绝
    —— 连备份目录都不该建。
    """
    files = _release_files()
    files["evil.pyc"] = b"not ours"
    zip_path = tmp_path / "evil.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    backup = tmp_path / "backup"

    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.validate_zip(zip_path)
    assert caught.value.reason == "unexpected_file"
    assert "evil.pyc" in caught.value.message

    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(zip_path, root, CLIENT_VERSION, backup, running=False)
    assert caught.value.reason == "unexpected_file"
    assert caught.value.rolled_back is False
    assert not _target(root).exists(), "越界名必须在建目录/备份之前就拒绝（目标目录零写入）"
    assert not backup.exists(), "拒绝时一个字都不该写：备份目录也不该出现"
    assert list(tmp_path.rglob("*.neko_tmp")) == []


def test_uninstall_never_deletes_names_outside_the_whitelist(tmp_path):
    """② 篡改本地 manifest 多一个 ``victim.txt`` → 卸载**不删它**，其余照旧删干净。

    本地 manifest 用宽松模式解析（``strict_names=False``）：越界名进 ``skipped``，
    "读得出来"才能把该删的删掉；但越界名**绝不能**落到 ``unlink`` 上。
    """
    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False)
    target = _target(root)

    victim = target / "victim.txt"
    victim.write_text("player data", encoding="utf-8")
    manifest_path = target / "mod_manifest.json"
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    document["files"].append(
        {"name": "victim.txt", "sha256": hashlib.sha256(b"player data").hexdigest(), "size": len(b"player data")}
    )
    manifest_path.write_text(json.dumps(document), encoding="utf-8")

    result = mod_install.uninstall(root, CLIENT_VERSION, running=False)
    assert result["skipped"] == ["victim.txt"]
    assert victim.read_text(encoding="utf-8") == "player data", "白名单外的文件绝不能被删"
    assert sorted(result["removed"]) == sorted([*files, "mod_manifest.json"])
    for name in files:
        assert not (target / name).exists(), name
    assert target.is_dir(), "⛔ 卸载不删目录"
    assert any("已跳过、没删" in note for note in result["notes"])


# ---------------------------------------------------------------- P1-2 fail-closed
def test_game_gate_refuses_when_the_process_probe_fails(tmp_path, monkeypatch):
    """进程探测拿不到列表（``ctypes.WinDLL`` 抛）→ ``game_check_failed``，一个文件都不写。"""

    def broken_windll(*args, **kwargs):
        raise OSError("模拟：拿不到 kernel32 进程快照")

    monkeypatch.setattr(ctypes, "WinDLL", broken_windll)
    assert mod_install.game_running() is None, "查不出来必须是 None（不知道），绝不能是 False"

    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup")
    assert caught.value.reason == "game_check_failed"
    assert "无法确认" in caught.value.message
    assert not _target(root).exists(), "fail-closed：查不出来就不许写盘"

    # 卸载同一个闸：查不出来也不许删文件
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.uninstall(root, CLIENT_VERSION)
    assert caught.value.reason == "game_check_failed"


def test_game_gate_refuses_on_unsupported_platform(tmp_path, monkeypatch):
    """非 Windows → 明确报"不支持在此平台安装/卸载"（不是静默当成没在跑）。"""
    monkeypatch.setattr(mod_install, "game_gate_platform_supported", lambda: False)
    assert mod_install.game_running() is None

    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup")
    assert caught.value.reason == "unsupported_platform"
    assert "不支持在此平台安装" in caught.value.message
    assert not _target(root).exists()

    # 注入了 running=False（测试 / 调用方明确知道没在跑）时仍然可装 —— 不误伤注入路径。
    result = mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False)
    assert result["written_n"] == 11


# ---------------------------------------------------------------- fix2 N5：枚举错误 vs 到头
class _FakeKernel32:
    """只实现 ``game_running`` 用到的四个入口（返回 FALSE 时由 ``get_last_error`` 决定语义）。"""

    def __init__(self, *, first_ok: bool = True) -> None:
        self.CreateToolhelp32Snapshot = lambda *_args: 4242
        self.Process32FirstW = lambda *_args: 1 if first_ok else 0
        self.Process32NextW = lambda *_args: 0
        self.CloseHandle = lambda *_args: 1


def _patch_process_enum(monkeypatch, *, kernel32: _FakeKernel32, last_error: int) -> None:
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: kernel32)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: last_error)


def test_game_running_tells_enumeration_end_apart_from_win32_errors(tmp_path, monkeypatch):
    """fix2 N5：``Process32NextW`` / ``Process32FirstW`` 返回 FALSE 时按 ``GetLastError`` 分语义。

    ``ERROR_NO_MORE_FILES(18)`` = 枚举到头 → ``False``；其它错误（例如 5 = 拒绝访问）→ ``None``
    （fail-closed，绝不能把"只查到一半"当成"确认没在跑"）。
    """
    # 正常枚举到头 → 确认没在跑
    _patch_process_enum(monkeypatch, kernel32=_FakeKernel32(), last_error=18)
    assert mod_install.game_running() is False

    # 枚举中途 API 出错 → 不知道
    _patch_process_enum(monkeypatch, kernel32=_FakeKernel32(), last_error=5)
    assert mod_install.game_running() is None

    # Process32FirstW 失败：18 → False（空快照）；5 → None
    _patch_process_enum(monkeypatch, kernel32=_FakeKernel32(first_ok=False), last_error=18)
    assert mod_install.game_running() is False
    _patch_process_enum(monkeypatch, kernel32=_FakeKernel32(first_ok=False), last_error=5)
    assert mod_install.game_running() is None

    # 闸门：``None`` → install / uninstall 都拒绝，目标目录零写入
    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup")
    assert caught.value.reason == "game_check_failed"
    assert not _target(root).exists()
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.uninstall(root, CLIENT_VERSION)
    assert caught.value.reason == "game_check_failed"


# ---------------------------------------------------------------- P1-3 确认框绑定
def test_install_action_refuses_a_stale_confirmation(tmp_path, monkeypatch):
    """确认时看到 2.06 / sha(A) / 11 个文件；执行时 latest.json 已经变成 2.07 → 拒绝且不下载。"""
    old_body = _zip_bytes(_release_files("2.06"))
    new_body = _zip_bytes(_release_files("2.07"), version="2.07")
    root = _make_game(tmp_path / "game")
    plugin, _host = _started(tmp_path, {"wot_game_dir": str(root)})
    net = _FakeNet(
        {
            GITEE_API: _resp(200, _tag_doc(GITEE_TAG)),
            GITEE_ASSET: _resp(200, _latest_bytes(new_body, version="2.07")),
        }
    )
    real_fetch = mod_install.fetch_latest
    monkeypatch.setattr(
        mod_install,
        "fetch_latest",
        lambda channel="auto", timeout=30, fetcher=None, deadline=None: real_fetch(
            channel, timeout=timeout, fetcher=net
        ),
    )
    monkeypatch.setattr(mod_install, "game_running", lambda: False)
    started: list[str] = []

    def never_download(*args, **kwargs):
        started.append("download")
        raise AssertionError("确认已过期时不该开始下载")

    monkeypatch.setattr(mod_install, "download", never_download)

    result = _run(
        plugin.install_mod_entry(
            confirm=True,
            expected_version="2.06",
            expected_sha256=hashlib.sha256(old_body).hexdigest(),
            expected_files_n=len(RELEASE_FILES) + 1,
        )
    )
    assert result.is_err()
    assert "版本已变化" in str(result.error)
    assert "重新确认" in str(result.error)
    assert started == [], "确认已过期：连下载都不该开始"
    assert not _target(root).exists()

    # 只把文件数改错也会被拒（口径 = latest.files + 1，与面板确认框一致）
    result = _run(
        plugin.install_mod_entry(
            confirm=True,
            expected_version="2.07",
            expected_sha256=hashlib.sha256(new_body).hexdigest(),
            expected_files_n=len(RELEASE_FILES) + 2,
        )
    )
    assert result.is_err()
    assert "版本已变化" in str(result.error)
    assert started == [], "文件数对不上同样不该开始下载"


def test_install_rejects_a_package_that_does_not_match_latest(tmp_path):
    """发布包里的 manifest 版本 / 文件数与 latest.json 声明的不一致 → ``version_mismatch``。"""
    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files, version="2.07"))
    root = _make_game(tmp_path / "game")

    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(
            zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False, expected_version="2.06"
        )
    assert caught.value.reason == "version_mismatch"
    assert "2.07" in caught.value.message and "2.06" in caught.value.message
    assert not _target(root).exists()

    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(
            zip_path,
            root,
            CLIENT_VERSION,
            tmp_path / "backup",
            running=False,
            expected_files_n=len(RELEASE_FILES) + 2,
        )
    assert caught.value.reason == "version_mismatch"
    assert not _target(root).exists()


# ---------------------------------------------------------------- P2-1 总 deadline
def test_download_deadline_aborts_without_leaving_a_part_file(tmp_path):
    """慢速分块 → 总 deadline 到点中止，``.part`` 不许残留（P2-1）。"""
    body = b"x" * (mod_install.CHUNK_BYTES * 4)
    dest = tmp_path / "dl"
    net = _FakeNet({GITEE_ZIP: lambda: _SlowResponse(body, delay=0.1)})
    deadline = time.monotonic() + 0.15
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.download(
            GITEE_ZIP,
            dest,
            hashlib.sha256(body).hexdigest(),
            len(body),
            fetcher=net,
            deadline=deadline,
        )
    assert caught.value.reason == "timeout"
    assert "总时限" in caught.value.message
    assert list(dest.iterdir()) == [], "超时必须删掉 .part（磁盘上不留半成品）"

    # latest 拉取也吃同一个 deadline：已经过期的 deadline → 连请求都不发
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.fetch_latest("gitee", fetcher=_FakeNet({}), deadline=time.monotonic() - 1)
    assert caught.value.reason == "timeout"


# ---------------------------------------------------------------- P2-3 IncompleteRead
def test_incomplete_read_leaves_no_part_file(tmp_path):
    """``http.client.IncompleteRead``（HTTPException，不是 OSError）→ 统一错误 + 清 ``.part``。"""
    body = b"y" * (mod_install.CHUNK_BYTES * 2)
    dest = tmp_path / "dl"
    net = _FakeNet({GITEE_ZIP: lambda: _BrokenResponse(body, fail_after=1)})
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.download(GITEE_ZIP, dest, hashlib.sha256(body).hexdigest(), len(body), fetcher=net)
    assert caught.value.reason == "network"
    assert "IncompleteRead" in caught.value.message
    assert list(dest.iterdir()) == [], "半包必须删干净（不许留 .part）"


# ---------------------------------------------------------------- fix2 N4：并发 .part
def test_concurrent_downloads_use_unique_part_files(tmp_path):
    """fix2 N4：两个并发 ``download`` 各写各的 ``mkstemp`` 临时文件 → 都成功、都不留 ``.part``。

    固定名 ``<target>.part`` 时后一个会截断前一个 → 双方 sha256 都对不上；这里 4 个线程
    同时下同一个包，必须全部拿到正确内容，且目录里只剩正式文件。
    """
    body = b"q" * (mod_install.CHUNK_BYTES * 3)
    dest = tmp_path / "dl"
    net = _FakeNet({GITEE_ZIP: lambda: _FakeResponse(200, body)})
    digest = hashlib.sha256(body).hexdigest()
    results: list[str] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(mod_install.download(GITEE_ZIP, dest, digest, len(body), fetcher=net))
        except BaseException as exc:  # noqa: BLE001 - 测试里把异常收集起来统一断言
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == [], [repr(exc) for exc in errors]
    assert len(results) == 4
    assert all(Path(path).read_bytes() == body for path in results)
    assert [item.name for item in dest.iterdir()] == ["neko_wot_mod_2.06.zip"], "不许留下任何 .part"
    assert not list(dest.glob("*.part"))


# ---------------------------------------------------------------- P2-4 BOM manifest
def test_bom_manifest_installs_fine(tmp_path):
    """带 BOM 的 manifest：``validate_zip`` / 安装都能读（``utf-8-sig``）。"""
    files = _release_files()
    zip_path = tmp_path / "bom.zip"
    zip_path.write_bytes(_zip_bytes(files, bom=True))
    root = _make_game(tmp_path / "game")

    mod_install.validate_zip(zip_path)  # 不抛就是能读
    result = mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False)
    assert result["written_n"] == 11
    target = _target(root)
    assert (target / "mod_manifest.json").read_bytes().startswith(b"\xef\xbb\xbf"), (
        "装上去的就是 zip 里那份原样字节（BOM 保留），读的时候靠 utf-8-sig"
    )


def test_bom_manifest_uninstalls_fine(tmp_path):
    """带 BOM 的本地 manifest：``read_installed_manifest`` 读得出来 → 卸得掉。"""
    files = _release_files()
    zip_path = tmp_path / "bom.zip"
    zip_path.write_bytes(_zip_bytes(files, bom=True))
    root = _make_game(tmp_path / "game")
    mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False)

    parsed = mod_install.read_installed_manifest(root, CLIENT_VERSION)
    assert parsed is not None, "BOM 不该让 manifest 变成'读不出来'"
    assert parsed["version"] == "2.06"

    result = mod_install.uninstall(root, CLIENT_VERSION, running=False)
    assert sorted(result["removed"]) == sorted([*files, "mod_manifest.json"])
    assert result["skipped"] == []


def test_bom_manifest_passes_the_probe(tmp_path):
    """带 BOM 的 manifest：体检照样算哈希（不静默跳过）。"""
    files = _release_files()
    zip_path = tmp_path / "bom.zip"
    zip_path.write_bytes(_zip_bytes(files, bom=True))
    root = _make_game(tmp_path / "game")
    mod_install.install(zip_path, root, CLIENT_VERSION, tmp_path / "backup", running=False)

    payload = mod_probe.probe(root=str(root))
    assert payload["status"] == "ok", payload["notes"]
    assert payload["manifest"]["checked_n"] == len(MOD_FILES), "checked_n 只数 9 个期望文件；LICENSE.txt 不属于期望文件"
    assert payload["manifest"]["bad"] == []


# ---------------------------------------------------------------- P2-5 回滚原子
def test_rollback_restores_backups_atomically_and_reports_them(tmp_path, monkeypatch):
    """回滚走"同目录 tmp + os.replace"：目标内容与备份一致，``details`` 带回 ``backup_dir``。"""
    files = _release_files()
    zip_path = tmp_path / "mod.zip"
    zip_path.write_bytes(_zip_bytes(files))
    root = _make_game(tmp_path / "game")
    target = _target(root)
    target.mkdir(parents=True)
    (target / MOD_FILES[0]).write_bytes(b"old-mod-file-0")
    (target / MOD_FILES[1]).write_bytes(b"old-mod-file-1")

    real_write_one = mod_install._write_one
    calls = {"n": 0}

    def flaky_write_one(path, name, data):
        calls["n"] += 1
        if calls["n"] == 4:
            raise mod_install.ModInstallError("write_failed", "模拟磁盘写满")
        return real_write_one(path, name, data)

    monkeypatch.setattr(mod_install, "_write_one", flaky_write_one)
    backup_root = tmp_path / "backup"
    stamp = datetime(2026, 12, 7, 10, 11, 12)
    with pytest.raises(mod_install.ModInstallError) as caught:
        mod_install.install(zip_path, root, CLIENT_VERSION, backup_root, running=False, now=stamp)
    error = caught.value
    assert error.reason == "write_failed"
    assert error.rolled_back is True
    assert "已回滚" in error.message
    assert error.details["backup_dir"] == str(backup_root / "20261207_101112")
    assert error.details["failed"] == []

    # 目标文件内容与备份**逐字节一致**（回滚是 os.replace，不是 copy2 直接覆盖）
    backup_dir = Path(error.details["backup_dir"])
    assert (target / MOD_FILES[0]).read_bytes() == (backup_dir / MOD_FILES[0]).read_bytes()
    assert (target / MOD_FILES[1]).read_bytes() == (backup_dir / MOD_FILES[1]).read_bytes()
    assert not (target / MOD_FILES[2]).exists()
    assert list(target.glob("*.neko_tmp")) == [], "回滚用的 tmp 也必须清干净"
    assert list(target.glob(".*.neko_tmp")) == []


# ---------------------------------------------------------------- P2-2 备份戳不覆盖
def test_backups_in_the_same_second_do_not_overwrite_each_other(tmp_path):
    """同一秒内连装两次：第二次的备份目录必须换名（`-1`），上一次的备份一个字节都不许动。"""
    root = _make_game(tmp_path / "game")
    backup = tmp_path / "backup"
    first_files = _release_files("2.06")
    second_files = _release_files("2.07")
    zip_v1 = tmp_path / "v1.zip"
    zip_v1.write_bytes(_zip_bytes(first_files))
    zip_v2 = tmp_path / "v2.zip"
    zip_v2.write_bytes(_zip_bytes(second_files, version="2.07"))
    same_second = datetime(2026, 12, 7, 9, 5, 0)

    first = mod_install.install(zip_v1, root, CLIENT_VERSION, backup, running=False, now=same_second)
    assert first["backup_dir"] == "", "全新安装没有同名旧文件 → 不建备份目录"
    second = mod_install.install(zip_v2, root, CLIENT_VERSION, backup, running=False, now=same_second)
    assert second["backup_dir"] == str(backup / "20261207_090500")
    third = mod_install.install(zip_v1, root, CLIENT_VERSION, backup, running=False, now=same_second)
    assert third["backup_dir"] == str(backup / "20261207_090500-1"), "同一秒的第二次备份必须换目录名"

    # 第一次备份里躺着的是 v2.06 的文件，第二次（`-1`）是 v2.07 的 —— 谁都没被覆盖
    for name in MOD_FILES:
        assert (backup / "20261207_090500" / name).read_bytes() == first_files[name]
        assert (backup / "20261207_090500-1" / name).read_bytes() == second_files[name]
