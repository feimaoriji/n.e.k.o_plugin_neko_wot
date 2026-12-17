"""阶段 1「mod 安装体检」：``mod_probe`` 的判据 / ``settings.wot_game_dir`` / 面板接线。

验收口径照体检规格的六条（每条一个用例，逐条可跑）：

1. 配置里给了正确目录 → ``status=ok``（假 ``version.xml`` + 全套文件 + 正确 manifest 哈希）；
2. 目录不存在 → ``no_game``，不抛异常；
3. ``res_mods`` 下有多个版本目录 → 优先与 ``version.xml`` 匹配的那个；
4. 少一个 pyc → ``partial`` 且 ``missing`` 列出它；
5. manifest 里 sha256 对不上 → ``manifest.bad`` 非空；
6. 垃圾 / 空文件 / 路径不存在 → 不抛异常。

另外补四条"这个模块的硬规矩"：**只读**（体检前后整个目录树的大小+mtime 完全一致）、
0 字节文件按"等于没装"算缺失、``version.xml`` 的 XML 与纯文本两种写法都认、
``wot_game_dir`` 不进面板白名单（``PANEL_KEYS`` 仍是 18 个，走专门的 ``set_game_dir``）。

v2.79（保存错目录不再静默）再加一组：``validate_game_dir`` 的四种结论、
``probe()`` 对**历史脏配置**显式标 ``config_game_dir_valid=False`` / ``config_source=config-invalid``
并在 notes 里写"已回退"，以及 ``set_game_dir`` 保存前拒收（**一个字节都不写盘**）。

v2.80（可移植的自动发现）最后加一组：启动器 ``preferences.xml`` 的三种线索、卸载信息
（注入 dict）、盘符剪枝扫描的深度 / 盘符类型 / deadline，以及 ``config_source`` 与
notes 里的来源原话。**全部用临时目录和注入的候选列表**，不会真的扫 C/D 盘。

v2.81（本次审计修复）补：启动器发现的**有界性**（预算 / 条目上限 / junction）、
manifest 覆盖口径（``n/9`` + ``manifest.missing``）、``auto_scan=false`` 的 no_game 文案、
超时 / 截断结果不进缓存、``set_game_dir`` 存绝对路径等。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import sdk_stub

_pkg = sdk_stub.load_plugin_module()
panel_mod = _pkg.panel
probe_mod = _pkg.mod_probe
settings_mod = _pkg.settings

#: 官方 ``version.xml`` 的形状（规格要求"XML 或纯文本都兼容"，两种各有一条用例）。
VERSION_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Version>
    <major>2</major>
    <minor>4</minor>
    <patch>2</patch>
    <build>1</build>
</Version>
"""
PYC_BYTES = b"\x03\xf3\r\npy2.7-magic-fake-pyc-payload"
JSON_BYTES = b'{"ok": true}'
#: 半坏的 XML：能解析，但 ``<major>`` 不是数字 → 只能当"读不到版本"。
BROKEN_VERSION_XML = '<?xml version="1.0"?><Version><major>x</major></Version>'
#: 真机 ``D:\\Games\\World_of_Tanks_CN\\version.xml`` 的形状（2026-12-06 实测）：
#: 版本号在 ``<version>`` 里，且带 ``v.`` 前缀与 ``#1013`` 尾巴；``<branch>`` 少一段。
REAL_VERSION_XML = """<version.xml>
	<appname>	#menu:login/version	</appname>
	<version> v.2.4.2.1 #1013 </version>
	<showLicense> 42 </showLicense>
	<ingameHelpVersion>	1	</ingameHelpVersion>
	<meta>
		<client> 2672068 </client>
		<branch> v2.4.2 </branch>
	</meta>
</version.xml>
"""


@pytest.fixture(autouse=True)
def _clear_scan_cache():
    """扫描缓存是**进程级**的：每条用例前后清空，免得上一条的假盘根串到这一条。"""
    probe_mod._SCAN_CACHE.clear()
    yield
    probe_mod._SCAN_CACHE.clear()


# --------------------------------------------------------------------- 造一棵假的安装树
def _write(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _mods_path(root: Path, version: str = "2.4.2.1") -> Path:
    return root / "res_mods" / version / "scripts" / "client" / "gui" / "mods"


def _build_install(
    root: Path,
    *,
    version: str = "2.4.2.1",
    version_xml: str | None = VERSION_XML,
    drop: str | None = None,
    corrupt: str | None = None,
    empty: str | None = None,
    manifest: bool = True,
) -> Path:
    """造一套「完整安装」：``version.xml`` + 9 个期望文件 +（默认）正确的 manifest。"""
    root.mkdir(parents=True, exist_ok=True)
    if version_xml is not None:
        _write(root / "version.xml", version_xml)
    mods = _mods_path(root, version)
    for name in probe_mod.EXPECTED_FILES:
        _write(mods / name, PYC_BYTES if name.endswith(".pyc") else JSON_BYTES)
    if drop is not None:
        (mods / drop).unlink()
    if manifest:
        entries = []
        for name in sorted(probe_mod.EXPECTED_FILES):
            target = mods / name
            if not target.is_file():  # 被 drop 掉的不写进 manifest（文件在不在另有一道判据）
                continue
            entries.append({"name": name, "sha256": _sha256(target), "size": target.stat().st_size})
        payload = {"schema": 1, "version": "1.99", "client_dir_example": version, "files": entries}
        _write(mods / "mod_manifest.json", json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    if corrupt is not None:
        # ⚠️ 必须在写 manifest **之后**改，才叫"哈希对不上"，而不是"manifest 也不对"。
        _write(mods / corrupt, b'{"tampered": true}')
    if empty is not None:
        _write(mods / empty, b"")
    return mods


def _section(root: Path, **overrides) -> dict:
    section = {"history_enabled": False, "dry_run": True, "wot_game_dir": str(root)}
    section.update(overrides)
    return section


def _tree_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """目录树指纹：``相对路径 → (大小, mtime_ns)``（目录记 ``(-1, -1)``）。"""
    snapshot: dict[str, tuple[int, int]] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            stat = path.stat()
            snapshot[str(path.relative_to(root))] = (stat.st_size, stat.st_mtime_ns)
        else:
            snapshot[str(path.relative_to(root))] = (-1, -1)
    return snapshot


@pytest.fixture
def no_auto_discovery(monkeypatch):
    """把「启动器 / 卸载信息 / 盘符扫描 / 注册表 / 常见路径」这几段自动发现清空。

    否则这些用例会在**开发机**上真的扫到本机装的坦克世界（`D:\\Games\\...`），
    断言就跟着机器变了。自动发现本身另有 ``candidates_*`` 的用例覆盖。
    """
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", lambda *args, **kwargs: [])
    monkeypatch.setattr(probe_mod, "candidates_from_uninstall", lambda: [])
    monkeypatch.setattr(probe_mod, "candidates_from_registry", lambda: [])
    monkeypatch.setattr(probe_mod, "candidates_from_scan", lambda *args, **kwargs: [])
    monkeypatch.setattr(probe_mod, "candidates_from_common_paths", lambda: [])


# ============================================================ ① 正确目录 → ok
def test_complete_install_from_config_is_ok(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    mods = _build_install(root)
    settings = settings_mod.parse_settings(_section(root))

    result = probe_mod.probe(settings=settings)

    assert result["status"] == "ok", result["notes"]
    assert Path(result["game_root"]) == root
    assert result["client_version"] == "2.4.2.1"
    assert Path(result["mods_dir"]) == mods
    assert result["installed_version"] == "1.99"
    assert result["files"] == {"expected_n": 9, "present_n": 9, "missing": []}
    assert result["manifest"]["checked_n"] == 9
    assert result["manifest"]["bad"] == []
    assert result["notes"], "ok 也要留下「凭什么说 ok」的痕迹"


def test_dict_section_also_feeds_the_probe(tmp_path):
    """``probe(settings=...)`` 也收**原始 dict**（面板/手工调用两条路都会走到）。"""
    root = tmp_path / "WoT"
    _build_install(root)

    result = probe_mod.probe(settings={"wot_game_dir": str(root)})

    assert result["status"] == "ok"


def test_probe_is_read_only(tmp_path):
    """⛔ 体检不许写任何东西：整棵树的大小 + mtime 前后必须逐项一致。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    before = _tree_snapshot(root)

    probe_mod.probe(settings=settings_mod.parse_settings(_section(root)))

    assert _tree_snapshot(root) == before


# ============================================================ ② 目录不存在 → no_game
def test_missing_directory_returns_no_game_without_raising(tmp_path):
    result = probe_mod.probe(root=str(tmp_path / "nope" / "World_of_Tanks_CN"))

    assert result["status"] == "no_game"
    assert result["game_root"] is None
    assert result["files"] == {"expected_n": 9, "present_n": 0, "missing": []}, (
        "一个目录都没数过 —— 不许谎报「缺 9 个」"
    )
    assert result["manifest"] == {"checked_n": 0, "bad": [], "missing": []}
    assert result["notes"], "没找到也要说清楚找过哪儿"


def test_settings_without_any_key_does_not_pretend_to_find_a_game(tmp_path):
    """配置为空时 ``wot_game_dir`` 必须是空串（不许被脏值填成某个盘符）。"""
    assert settings_mod.parse_settings({"wot_game_dir": "   "}).wot_game_dir == ""
    assert probe_mod.candidates_from_config(settings_mod.parse_settings({})) == []
    assert probe_mod.candidates_from_config(object()) == []


# ============================================================ ③ 多版本目录 → 跟 version.xml 走
def test_multiple_res_mods_versions_prefers_the_version_xml_one(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, version="2.4.1.1")  # 旧版本，文件齐但哈希按它自己算
    mods = _build_install(root, version="2.4.2.1")

    result = probe_mod.probe(root=str(root))

    assert result["status"] == "ok", result["notes"]
    assert result["client_version"] == "2.4.2.1"
    assert Path(result["mods_dir"]) == mods


def test_explicit_version_wins_over_version_xml(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, version="2.4.1.1", drop="wot_copilot_probes.pyc")
    _build_install(root, version="2.4.2.1")

    result = probe_mod.probe(root=str(root), version="2.4.1.1")

    assert result["client_version"] == "2.4.1.1"
    assert result["status"] == "partial"
    assert result["files"]["missing"] == ["wot_copilot_probes.pyc"]


def test_install_only_in_an_old_version_dir_is_outdated(tmp_path):
    """客户端更新后版本号变了 → 旧目录里那套 mod 等于没装，状态必须是 outdated 而不是 missing。"""
    root = tmp_path / "World_of_Tanks_CN"
    # version.xml 说 2.4.2.1（`_build_install` 会写），但文件全在 2.4.1.1 里。
    _build_install(root, version="2.4.1.1")

    result = probe_mod.probe(root=str(root))

    assert result["client_version"] == "2.4.2.1"
    assert result["status"] == "outdated", result["notes"]
    assert result["files"]["present_n"] == 0
    assert any("2.4.1.1" in note for note in result["notes"])


# ============================================================ ④ 少一个 pyc → partial
def test_missing_pyc_is_partial_and_listed(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, drop="wot_copilot_events.pyc")

    result = probe_mod.probe(root=str(root))

    assert result["status"] == "partial"
    assert result["files"]["missing"] == ["wot_copilot_events.pyc"]
    assert result["files"]["present_n"] == 8
    assert result["files"]["expected_n"] == 9
    assert result["manifest"]["bad"] == [], "文件缺失不该被算成哈希不一致"


def test_zero_byte_file_counts_as_missing(tmp_path):
    """0 字节 = 等于没装（空壳 .pyc 比缺文件更难查）。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, empty="wot_copilot_consts.pyc")

    result = probe_mod.probe(root=str(root))

    assert result["status"] == "partial"
    assert result["files"]["missing"] == ["wot_copilot_consts.pyc"]
    assert any("0 字节" in note for note in result["notes"])


# ============================================================ ⑤ manifest 哈希对不上
def test_manifest_hash_mismatch_lands_in_bad(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, corrupt="drum_kinds.json")

    result = probe_mod.probe(root=str(root))

    assert result["status"] == "outdated"
    assert result["files"]["missing"] == [], "文件都在 —— 这是「装得不对」而不是「文件不全」"
    bad = result["manifest"]["bad"]
    assert [entry["name"] for entry in bad] == ["drum_kinds.json"]
    assert bad[0]["reason"] == "sha256_mismatch"
    assert result["manifest"]["checked_n"] == 9


def test_manifest_entry_for_a_missing_file_is_bad_too(tmp_path):
    """manifest 里列了、盘上没了 → ``bad`` 记 ``missing``（逐项比对，不只比存在的那些）。"""
    root = tmp_path / "World_of_Tanks_CN"
    mods = _build_install(root)
    manifest_path = mods / "mod_manifest.json"
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    document["files"].append({"name": "LICENSE.txt", "sha256": "0" * 64, "size": 1})
    _write(manifest_path, json.dumps(document, ensure_ascii=False))

    result = probe_mod.probe(root=str(root))

    assert result["status"] == "outdated"
    assert {"name": "LICENSE.txt", "reason": "missing"} in result["manifest"]["bad"]


def test_install_without_manifest_is_ok_with_a_note(tmp_path):
    """``mod_manifest.json`` 是发布 zip 才有的东西：没有就只标 note，不改判决。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, manifest=False)

    result = probe_mod.probe(root=str(root))

    assert result["status"] == "ok"
    assert result["installed_version"] is None
    assert result["manifest"] == {"checked_n": 0, "bad": [], "missing": []}
    assert any("mod_manifest.json" in note for note in result["notes"])


# ============================================================ ⑥ 垃圾 / 脏值 → 不抛异常
def test_garbage_and_empty_inputs_never_raise(tmp_path, no_auto_discovery):
    """六种脏输入全走一遍：只要**不抛异常**且 status 合法就算过。"""
    root = tmp_path / "World_of_Tanks_CN"
    root.mkdir()

    # ① 目录不存在；② 给的是个文件；③ version.xml 是二进制垃圾
    _write(tmp_path / "plain.txt", b"not a game dir")
    _write(root / "version.xml", b"\x00\x01\x02 not xml at all \xff")
    # ④ res_mods 下有个不是版本号的目录
    _write(root / "res_mods" / "latest" / "scripts" / "client" / "gui" / "mods" / "x.pyc", PYC_BYTES)
    # ⑤ 版本目录存在但 mods 目录是个文件
    _write(root / "res_mods" / "2.4.2.1" / "scripts" / "client" / "gui" / "mods", b"i am not a dir")

    for bad_root in (None, "", str(tmp_path / "nope"), str(tmp_path / "plain.txt"), str(root), object()):
        result = probe_mod.probe(root=bad_root)
        assert result["status"] in probe_mod.STATUSES, (bad_root, result)

    # 版本目录里的 mods 是个文件 → 只能判"没装"（不是崩，也不是假装看过了）
    assert probe_mod.probe(root=str(root))["status"] == "missing"

    # ⑥ manifest 是半截 JSON：必须降级成 note，其余照常
    broken = tmp_path / "Broken"
    mods = _build_install(broken)
    _write(mods / "mod_manifest.json", '{"files": [{"name": "mod_wot_copilot.pyc"')

    result = probe_mod.probe(root=str(broken))

    assert result["status"] == "ok", result["notes"]
    assert result["manifest"] == {"checked_n": 0, "bad": [], "missing": []}
    assert any("mod_manifest.json 读不出来" in note for note in result["notes"])


def test_version_xml_plain_text_is_accepted(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, version_xml="2.4.2.1\n")

    assert probe_mod.read_client_version(root) == "2.4.2.1"
    assert probe_mod.probe(root=str(root))["status"] == "ok"


def test_real_world_version_xml_keeps_the_build_segment(tmp_path):
    """真机形状：``<version> v.2.4.2.1 #1013 </version>`` 必须读成 2.4.2.1。

    踩过的坑：把"前面是点"也挡掉的正则会把这段跳过，最后从 ``<branch> v2.4.2 </branch>``
    读出一个少一段的 2.4.2 —— 于是明明装对了也报"装到旧版本目录"。
    """
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, version_xml=REAL_VERSION_XML)

    assert probe_mod.read_client_version(root) == "2.4.2.1"
    result = probe_mod.probe(root=str(root))
    assert result["client_version"] == "2.4.2.1"
    assert result["status"] == "ok", result["notes"]


def test_three_part_version_falls_back_to_the_same_prefix_dir(tmp_path):
    """``version.xml`` 只写到 2.4.2、目录却是 2.4.2.1 → 按同前缀最高的那个判定（不是"没装"）。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, version="2.4.2.1", version_xml="<version.xml><version>v.2.4.2</version></version.xml>")

    result = probe_mod.probe(root=str(root))

    assert result["client_version"] == "2.4.2.1"
    assert result["status"] == "ok", result["notes"]
    assert any("同前缀" in note for note in result["notes"])


def test_version_xml_garbage_returns_none_and_falls_back_to_res_mods(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, version_xml=BROKEN_VERSION_XML)

    assert probe_mod.read_client_version(root) is None
    result = probe_mod.probe(root=str(root))
    assert result["client_version"] == "2.4.2.1", "读不到 version.xml 时按 res_mods 下最高的版本判定"
    assert result["status"] == "ok"


def test_mods_dir_never_accepts_a_traversal_version(tmp_path):
    """版本号会拼进路径：``..`` / 盘符 / 通配符一律不许过（这条是安全闸）。

    ⚠️ 断言用 ``Path.parts`` 而不是写死 ``\\``：CI 在 ubuntu 上跑，硬编码分隔符会假红
    （插件本身只在 Windows 上有意义，但测试必须跟平台无关）。
    """
    root = tmp_path / "World_of_Tanks_CN"

    assert probe_mod.mods_dir(root, "..\\..\\Windows") == ""
    assert probe_mod.mods_dir(root, "2.4.2.1/../2.4.1.1") == ""
    assert probe_mod.mods_dir("", "2.4.2.1") == ""
    parts = Path(probe_mod.mods_dir(root, "2.4.2.1")).parts
    assert parts[-6:] == ("res_mods", "2.4.2.1", "scripts", "client", "gui", "mods")
    assert Path(probe_mod.mods_dir(root, "2.4.2.1")).is_relative_to(root)


# ============================================================ 配置键：wot_game_dir
def test_wot_game_dir_defaults_to_empty_string():
    assert settings_mod.DEFAULTS["wot_game_dir"] == ""
    assert settings_mod.Settings().wot_game_dir == ""
    assert settings_mod.parse_settings({}).wot_game_dir == ""


def test_wot_game_dir_keeps_a_real_path_and_strips_padding():
    parsed = settings_mod.parse_settings({"wot_game_dir": "  D:\\Games\\World_of_Tanks_CN  "})

    assert parsed.wot_game_dir == "D:\\Games\\World_of_Tanks_CN"


@pytest.mark.parametrize("dirty", [None, 0, 1.5, True, ["D:\\Games"], {"a": 1}, "", "   "])
def test_wot_game_dir_dirty_values_become_empty(dirty):
    """配置层一贯口径：读不懂就当没配（空串 = 自动发现），绝不抛异常、也绝不猜盘符。"""
    assert settings_mod.parse_settings({"wot_game_dir": dirty}).wot_game_dir == ""


# ============================================================ v2.79：游戏目录校验
#
# 现场（2026-12-06）：面板填了不存在的 ``D:\W`` 并保存 —— 配置被写进去，状态却照样绿着
# 「已就位」、``游戏目录`` 仍是自动找到的那个，一句提示都没有。两条路一起堵：
# ① 保存前校验（``validate_game_dir`` / ``set_game_dir``）② 历史脏配置由 ``probe()`` 显式标出。
def test_validate_game_dir_rejects_a_missing_path(tmp_path):
    """① 不存在：现场那条 ``D:\\W`` 就是这一类（先判存在性，不猜盘符）。"""
    assert probe_mod.validate_game_dir(str(tmp_path / "W")) == (False, "路径不存在")
    # 真机现场原值：开发机上确实没有它；CI 是 ubuntu，也不会有这么一个相对路径目录。
    assert probe_mod.validate_game_dir("D:\\W")[0] is False


def test_validate_game_dir_rejects_an_existing_dir_that_is_not_a_game_root(tmp_path):
    """② 存在但是个空目录 → 缺 ``version.xml`` / ``res_mods``。"""
    empty = tmp_path / "not_a_game"
    empty.mkdir()

    valid, reason = probe_mod.validate_game_dir(empty)

    assert valid is False
    assert reason == "不像坦克世界安装目录：缺 version.xml / res_mods"


def test_validate_game_dir_accepts_a_real_game_root(tmp_path):
    """③ 有 ``version.xml`` 或 ``res_mods`` 就算游戏根（判据与体检同一套，不写第二份）。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    assert probe_mod.validate_game_dir(root) == (True, "ok")

    only_res_mods = tmp_path / "res_mods_only"
    (only_res_mods / "res_mods" / "2.4.2.1").mkdir(parents=True)
    assert probe_mod.validate_game_dir(only_res_mods) == (True, "ok")

    # ``_candidate_root`` 的宽容写法：给的是上一级目录，下面正好有个 ``World_of_Tanks*`` 子目录。
    parent = tmp_path / "WOT"
    (parent / "World_of_Tanks_CN").mkdir(parents=True)
    _build_install(parent / "World_of_Tanks_CN")
    assert probe_mod.validate_game_dir(parent) == (True, "ok")


@pytest.mark.parametrize("empty_value", ["", "   ", None, '""'])
def test_validate_game_dir_accepts_empty_as_clearing(empty_value):
    """④ 空串 = 清空配置、回到自动查找：**合法操作**，不是"路径不存在"。"""
    assert probe_mod.validate_game_dir(empty_value) == (True, "empty")


def test_probe_flags_an_invalid_configured_dir_and_says_it_fell_back(tmp_path, monkeypatch):
    """⑤ 历史脏配置：体检必须显式标「配置无效、已回退」，不许再静默。

    真机现场就是这条：配置被写成 ``D:\\W``，体检却照样绿着「已就位」、
    ``游戏目录`` 显示自动找到的那个 —— 玩家看不到任何「你填的目录没被用」的提示。
    """
    configured = tmp_path / "W"
    configured.mkdir()
    real_root = tmp_path / "World_of_Tanks_CN"
    _build_install(real_root)
    monkeypatch.setattr(probe_mod, "candidates_from_registry", lambda: [str(real_root)])
    monkeypatch.setattr(probe_mod, "candidates_from_common_paths", lambda: [])
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", lambda *args, **kwargs: [])
    monkeypatch.setattr(probe_mod, "candidates_from_uninstall", lambda: [])
    monkeypatch.setattr(probe_mod, "candidates_from_scan", lambda *args, **kwargs: [])

    result = probe_mod.probe(settings=settings_mod.parse_settings({"wot_game_dir": str(configured)}))

    assert result["config_game_dir"] == str(configured)
    assert result["config_game_dir_valid"] is False
    assert result["config_game_dir_error"] == "不像坦克世界安装目录：缺 version.xml / res_mods"
    assert result["config_source"] == probe_mod.SOURCE_CONFIG_INVALID
    assert result["config_source"] in ("config-invalid", "registry", "common")
    assert result["status"] == "ok", result["notes"]
    assert result["game_root"] == str(real_root), "回退之后仍然照常体检自动找到的目录"
    assert any("已回退" in note for note in result["notes"])
    assert any(str(real_root) in note for note in result["notes"])


def test_probe_with_an_invalid_config_and_nothing_found_still_says_so(tmp_path, no_auto_discovery):
    """配置无效 + 自动查找也没命中：来源照样是 ``config-invalid``（不是空串）。"""
    configured = tmp_path / "W"
    configured.mkdir()

    result = probe_mod.probe(settings=settings_mod.parse_settings({"wot_game_dir": str(configured)}))

    assert result["status"] == "no_game"
    assert result["config_source"] == probe_mod.SOURCE_CONFIG_INVALID
    assert result["config_game_dir_valid"] is False
    assert any("已回退" in note for note in result["notes"])


def test_probe_reports_a_valid_config_dir_without_the_invalid_flag(tmp_path):
    """有效配置：``config_source=config``，``valid=True`` 且 ``error`` 是空串（面板不报警）。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)

    result = probe_mod.probe(settings=settings_mod.parse_settings({"wot_game_dir": str(root)}))

    assert result["config_source"] == probe_mod.SOURCE_CONFIG
    assert result["config_game_dir_valid"] is True
    assert result["config_game_dir_error"] == ""
    assert not any("已回退" in note for note in result["notes"])


def test_probe_never_uses_an_invalid_configured_dir(tmp_path, no_auto_discovery):
    """配置目录不合法时，连"它的父目录"都不许被当成游戏根用（否则 payload 自相矛盾）。

    口径：保存时怎么判，体检就用同一道判据 —— 「给的是个文件」算不合法（``validate_game_dir``
    的四种结论之一），所以 ``_candidate_root`` 对文件的宽容**不能**把无效配置捞回来。
    """
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    exe = root / "WorldOfTanks.exe"
    _write(exe, b"MZ")

    result = probe_mod.probe(settings=settings_mod.parse_settings({"wot_game_dir": str(exe)}))

    assert result["config_game_dir_valid"] is False
    assert result["config_game_dir_error"] == "路径不存在"
    assert result["config_source"] == probe_mod.SOURCE_CONFIG_INVALID
    assert result["status"] == "no_game", "配置无效 + 自动查找为空 → 不许偷偷用配置目录的父目录"
    assert result["game_root"] is None


# ============================================================ 面板：动作 payload / 取值收口
def test_probe_action_payload_shape_is_exactly_the_probe_dict(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    payload = panel_mod.probe_action_payload(settings_mod.parse_settings(_section(root)))

    assert set(payload) == {
        "status",
        "game_root",
        "client_version",
        "mods_dir",
        "installed_version",
        "files",
        "manifest",
        "config_game_dir",
        "config_game_dir_valid",
        "config_game_dir_error",
        "config_source",
        "candidates",
        "scan_skipped",
        "scan_timed_out",
        "game_running",
        "notes",
    }
    assert set(payload["files"]) == {"expected_n", "present_n", "missing"}
    assert set(payload["manifest"]) == {"checked_n", "bad", "missing"}
    assert payload["status"] == "ok"
    # v2.78：面板靠这两个字段回显「已保存的目录」与「目录是哪儿来的」。
    assert payload["config_game_dir"] == str(root)
    assert payload["config_source"] == probe_mod.SOURCE_CONFIG
    # v2.79：配置目录的有效性与原因（有效 / 空串时 error 必须是空串）。
    assert payload["config_game_dir_valid"] is True
    assert payload["config_game_dir_error"] == ""
    # 0.1.1 收尾：游戏进程三态总是存在（真值随本机进程变，三态专项用 monkeypatch 测）。
    assert "game_running" in payload and payload["game_running"] in (True, False, None)
    # v2.80 追加：候选键集恒定为 path / source / client_version，配置有效时只有它自己。
    assert payload["candidates"] == [
        {"path": str(root), "source": probe_mod.SOURCE_CONFIG, "client_version": "2.4.2.1"}
    ]


def test_probe_reports_the_configured_dir_and_where_it_came_from(tmp_path, monkeypatch):
    """``config_game_dir`` 是配置值（没配 = 空串），``config_source`` 是这次找到的目录来源。

    真机缺陷（2026-12-06）就是这两项缺位：面板拿不到"已保存的路径"，输入框永远空着。
    """
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    # 新发现段先清空（本机真有一份 360 启动器配置 → 会盖过下面注入的候选）。
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", lambda *args, **kwargs: [])
    monkeypatch.setattr(probe_mod, "candidates_from_uninstall", lambda: [])
    monkeypatch.setattr(probe_mod, "candidates_from_scan", lambda *args, **kwargs: [])

    # ① 配置里手填 → config
    from_config = probe_mod.probe(settings=settings_mod.parse_settings({"wot_game_dir": str(root)}))
    assert from_config["status"] == "ok", from_config["notes"]
    assert from_config["config_game_dir"] == str(root)
    assert from_config["config_source"] == probe_mod.SOURCE_CONFIG

    # ② 没配、注册表里有 → registry（config_game_dir 仍必须是空串：它只表示"配置里的值"）
    monkeypatch.setattr(probe_mod, "candidates_from_registry", lambda: [str(root)])
    monkeypatch.setattr(probe_mod, "candidates_from_common_paths", lambda: [])
    from_registry = probe_mod.probe(settings=settings_mod.parse_settings({}))
    assert from_registry["status"] == "ok", from_registry["notes"]
    assert from_registry["game_root"] == str(root)
    assert from_registry["config_game_dir"] == ""
    assert from_registry["config_source"] == probe_mod.SOURCE_REGISTRY

    # ③ 没配、常见路径里有 → common
    monkeypatch.setattr(probe_mod, "candidates_from_registry", lambda: [])
    monkeypatch.setattr(probe_mod, "candidates_from_common_paths", lambda: [str(root)])
    from_common = probe_mod.probe(settings=settings_mod.parse_settings({}))
    assert from_common["config_source"] == probe_mod.SOURCE_COMMON

    # ④ 哪儿都没有 → 空串（面板显示「（自动查找）」）
    monkeypatch.setattr(probe_mod, "candidates_from_common_paths", lambda: [])
    nothing = probe_mod.probe(settings=settings_mod.parse_settings({}))
    assert nothing["status"] == "no_game"
    assert nothing["config_game_dir"] == ""
    assert nothing["config_source"] == ""


def test_config_source_codes_are_stable_strings():
    """来源码是**协议值**（面板按它查文案），别改成中文标签。"""
    assert probe_mod.SOURCE_CONFIG == "config"
    assert probe_mod.SOURCE_CONFIG_INVALID == "config-invalid"
    assert probe_mod.SOURCE_REGISTRY == "registry"
    assert probe_mod.SOURCE_COMMON == "common"
    assert probe_mod.SOURCE_UNKNOWN == ""
    assert set(probe_mod.__all__) >= {
        "SOURCE_CONFIG",
        "SOURCE_CONFIG_INVALID",
        "SOURCE_REGISTRY",
        "SOURCE_COMMON",
        "configured_game_dir",
        "validate_game_dir",
    }


def test_explicit_root_keeps_the_source_empty_but_still_echoes_the_config(tmp_path):
    """调用方直接给 ``root`` 时不经过自动发现 → 来源留空；配置值照实回传。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)

    result = probe_mod.probe(root=str(root), settings={"wot_game_dir": "D:\\elsewhere"})

    assert result["status"] == "ok", result["notes"]
    assert result["config_source"] == ""
    assert result["config_game_dir"] == "D:\\elsewhere"


@pytest.mark.parametrize("dirty", [None, object(), 3, ["D:\\Games"], {"path": "x"}, "   "])
def test_configured_game_dir_never_guesses(dirty):
    """配置值脏 / 空的统一口径：空串（= 自动查找），绝不抛异常、绝不猜盘符。"""
    assert probe_mod.configured_game_dir({"wot_game_dir": dirty}) == ""
    assert probe_mod.configured_game_dir(dirty) == ""


def test_wot_game_dir_stays_out_of_the_panel_whitelist():
    """面板白名单是"滑块/开关/枚举"那一套，自由文本路径走专门的 ``set_game_dir``。"""
    assert "wot_game_dir" not in panel_mod.PANEL_KEYS
    assert len(panel_mod.PANEL_KEYS) == 18
    assert "wot_game_dir" in settings_mod.DEFAULTS


def test_normalize_game_dir_accepts_clears_and_rejects():
    assert panel_mod.normalize_game_dir("  D:\\Games\\World_of_Tanks_CN ") == "D:\\Games\\World_of_Tanks_CN"
    assert panel_mod.normalize_game_dir('"D:\\Games\\World_of_Tanks_CN"') == "D:\\Games\\World_of_Tanks_CN"
    assert panel_mod.normalize_game_dir("   ") == "", "空 = 清掉这个键、回到自动发现"

    for bad in (None, 3, 1.5, True, ["D:\\Games"], {"path": "x"}):
        with pytest.raises(panel_mod.PanelError):
            panel_mod.normalize_game_dir(bad)
    with pytest.raises(panel_mod.PanelError):
        panel_mod.normalize_game_dir("C:\\WOT\nworld_of_tanks")
    with pytest.raises(panel_mod.PanelError):
        panel_mod.normalize_game_dir("C:\\" + "a" * panel_mod.GAME_DIR_MAX_CHARS)


# ============================================================ 插件接线：两条动作
def _started(section: dict) -> object:
    host = sdk_stub.FakeHostCtx(section)
    plugin = _pkg.NekoWotPlugin(host)
    assert asyncio.run(plugin.startup()).is_ok()
    return plugin


def _patch_config_update(monkeypatch, plugin, written: list | None = None) -> None:
    """把 ``config.update`` 换成记录器（证明"真的走了落盘那条路"），签名带 ``_self``。"""

    async def fake_update(_self, patch, *, timeout=5.0):
        if written is not None:
            written.append(dict(patch))
        return dict(patch)

    monkeypatch.setattr(type(plugin.config), "update", fake_update)


def test_probe_mod_entry_returns_the_probe_dict(tmp_path):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    plugin = _started(_section(root))

    result = asyncio.run(plugin.probe_mod_entry())

    assert result.is_ok()
    assert result.value["status"] == "ok"
    assert Path(result.value["mods_dir"]) == _mods_path(root)


def test_set_game_dir_writes_config_and_the_next_probe_uses_it(tmp_path, monkeypatch, no_auto_discovery):
    plugin = _started({"history_enabled": False, "dry_run": True})
    written: list[dict] = []
    _patch_config_update(monkeypatch, plugin, written)

    assert asyncio.run(plugin.probe_mod_entry()).value["status"] == "no_game"

    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    saved = asyncio.run(plugin.set_game_dir_entry(path=f"  {root}  "))

    assert saved.is_ok()
    assert saved.value == {"wot_game_dir": str(root), "valid": True}
    assert written and written[0]["neko_wot"]["wot_game_dir"] == str(root)
    assert plugin._settings.wot_game_dir == str(root)
    assert plugin._config_section["wot_game_dir"] == str(root)
    # 就地生效：下一次体检直接按新目录走（不重建插件、不重启）
    assert asyncio.run(plugin.probe_mod_entry()).value["status"] == "ok"


def test_set_game_dir_rejects_dirty_values(monkeypatch):
    plugin = _started({"history_enabled": False, "dry_run": True})
    written: list[dict] = []
    _patch_config_update(monkeypatch, plugin, written)

    missing = asyncio.run(plugin.set_game_dir_entry())
    assert missing.is_err(), "没给 path 不许当成「清空配置」静默吞掉"

    dirty = asyncio.run(plugin.set_game_dir_entry(path=["D:\\Games"]))
    assert dirty.is_err()
    assert written == [], "参数不合法时一个字节都不该写盘"


def test_set_game_dir_rejects_a_dir_that_is_not_a_game_root(tmp_path, monkeypatch):
    """v2.79 的主闸：不存在的目录 / 空目录一律 ``Err``，**一个字节都不写盘**。

    真机缺陷（2026-12-06）：只 trim 不校验，``D:\\W`` 被静默写进配置；下一次体检再静默
    回退自动查找，面板照样绿着 —— 玩家既不知道存错了，也不知道存的到底是什么。
    """
    plugin = _started({"history_enabled": False, "dry_run": True})
    written: list[dict] = []
    _patch_config_update(monkeypatch, plugin, written)

    missing = asyncio.run(plugin.set_game_dir_entry(path=str(tmp_path / "W")))
    assert missing.is_err()
    assert str(missing.error) == "路径不存在", "后端原话要原样回给面板（是 toast/Alert 的正文）"

    empty = tmp_path / "empty"
    empty.mkdir()
    not_game = asyncio.run(plugin.set_game_dir_entry(path=f"  {empty}  "))
    assert not_game.is_err()
    assert str(not_game.error) == "不像坦克世界安装目录：缺 version.xml / res_mods"

    assert written == [], "无效目录一个字节都不许写盘"
    assert plugin._settings.wot_game_dir == "", "内存里的生效配置也不许被改"
    assert "wot_game_dir" not in plugin._config_section


def test_set_game_dir_allows_clearing_with_an_empty_path(monkeypatch):
    """空串仍然是合法的「清空配置」：加了校验也不能把这条路堵死。"""
    plugin = _started(
        {"history_enabled": False, "dry_run": True, "wot_game_dir": "D:\\Games\\World_of_Tanks_CN"}
    )
    written: list[dict] = []
    _patch_config_update(monkeypatch, plugin, written)

    cleared = asyncio.run(plugin.set_game_dir_entry(path="   "))

    assert cleared.is_ok()
    assert cleared.value == {"wot_game_dir": "", "valid": True}
    assert written and written[0]["neko_wot"]["wot_game_dir"] == ""
    assert plugin._settings.wot_game_dir == ""


# ============================================================ v2.80 自动发现（启动器 / 卸载 / 扫描）
def _source_test_root(tmp_path: Path, *parts: str, name: str = "World_of_Tanks_CN") -> Path:
    """只造一个「像游戏根」的目录（有 ``version.xml``）—— 来源测试只关心找没找到。"""
    root = tmp_path.joinpath(*parts, name)
    _write(root / "version.xml", VERSION_XML)
    return root


def _launcher_xml(inner: str) -> str:
    """真机形状的最小启动器配置（``games_manager`` 在 ``application`` 里）。"""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<protocol><application><games_manager>\n"
        f"{inner}\n"
        "</games_manager></application></protocol>\n"
    )


def _silence_auto_discovery(monkeypatch, *, keep: tuple[str, ...] = ()) -> None:
    """除 ``keep`` 里的那一段，其余自动发现全清空（不让开发机上的真 WoT 干扰断言）。"""
    for name in (
        "candidates_from_config",
        "candidates_from_launcher",
        "candidates_from_uninstall",
        "candidates_from_registry",
        "candidates_from_scan",
        "candidates_from_common_paths",
    ):
        if name in keep:
            continue
        monkeypatch.setattr(probe_mod, name, lambda *args, **kwargs: [])


# ------------------------------------------------------------ ① 启动器的三种线索
def test_launcher_preferences_reads_all_three_clue_shapes(tmp_path):
    """``working_dir`` / ``selectedGames.WOT`` / ``current_game`` 各命中一次。"""
    working = _source_test_root(tmp_path / "working")
    selected = _source_test_root(tmp_path / "selected", name="World_of_Tanks_NA")
    current = _source_test_root(tmp_path / "current", name="World_of_Tanks_EU")
    base = tmp_path / "360 Wargaming" / "GameCenter"
    pref_working = _write(
        base / "working.xml",
        _launcher_xml(f"<games><game><working_dir>{working}</working_dir></game></games>"),
    )
    pref_selected = _write(
        base / "selected.xml",
        _launcher_xml(f"<selectedGames><WOT>{selected}</WOT></selectedGames>"),
    )
    pref_current = _write(
        base / "current.xml",
        _launcher_xml(f"<current_game>{current}</current_game>"),
    )

    found = probe_mod.candidates_from_launcher([pref_working, pref_selected, pref_current])

    assert list(found) == [str(working), str(selected), str(current)]
    assert all("360 启动器配置" in note for note in found.provenance)
    assert found.provenance[0].endswith(str(pref_working))


# ------------------------------------------------------------ ② preferences 里的路径无效 → 继续下一段
def test_launcher_with_an_invalid_path_falls_through_to_the_next_segment(tmp_path, monkeypatch):
    real_root = tmp_path / "real" / "World_of_Tanks_CN"
    _build_install(real_root)
    dead = tmp_path / "dead"
    dead.mkdir()  # 存在，但没有 version.xml / res_mods，也不是 World_of_Tanks 的上一级
    preferences = _write(
        tmp_path / "dead_launcher" / "GameCenter" / "preferences.xml",
        _launcher_xml(f"<games><game><working_dir>{dead}</working_dir></game></games>"),
    )
    monkeypatch.setattr(probe_mod, "LAUNCHER_EXTRA_PREFERENCES", (str(preferences),))
    monkeypatch.setattr(probe_mod, "LAUNCHER_ENV_ROOTS", ())  # 不碰本机真实安装
    monkeypatch.setattr(probe_mod, "_fixed_drives", lambda: [])
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_launcher", "candidates_from_registry"))
    monkeypatch.setattr(probe_mod, "candidates_from_registry", lambda: [str(real_root)])

    assert list(probe_mod.candidates_from_launcher()) == [], "无效线索必须被 _looks_like_game_root 挡掉"
    result = probe_mod.probe(settings={})

    assert result["status"] == "ok", result["notes"]
    assert result["config_source"] == probe_mod.SOURCE_REGISTRY
    assert result["game_root"] == str(real_root)
    assert not any("启动器配置" in note for note in result["notes"])


# ------------------------------------------------------------ ③ 卸载信息（注入 dict）
def test_uninstall_entries_use_install_location(tmp_path, monkeypatch):
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    entries = [
        {"DisplayName": "Steam", "InstallLocation": "C:\\Steam"},
        {"DisplayName": "World of Tanks", "InstallLocation": str(root)},
    ]

    assert list(probe_mod.candidates_from_uninstall(entries)) == [str(root)]
    assert list(probe_mod.candidates_from_uninstall(entries[1])) == [str(root)], "单个 dict 也认"

    parse_uninstall = probe_mod.candidates_from_uninstall  # 先抓住原函数，monkeypatch 之后不递归
    _silence_auto_discovery(monkeypatch)
    monkeypatch.setattr(probe_mod, "candidates_from_uninstall", lambda: parse_uninstall(entries))
    result = probe_mod.probe(settings={})

    assert result["config_source"] == probe_mod.SOURCE_REGISTRY
    assert result["game_root"] == str(root)
    assert any("注册表卸载项（World of Tanks）" in note for note in result["notes"])


# ------------------------------------------------------------ ④ 盘符扫描：深度 ≤2
def test_scan_hits_depth_two_and_ignores_depth_three(tmp_path):
    drive = tmp_path / "D"
    hit = _source_test_root(drive / "Games")
    deep = _source_test_root(drive / "Games" / "nested", name="World_of_Tanks_NA")

    found = probe_mod.candidates_from_scan([str(drive)])

    assert list(found) == [str(hit)], "深度 2（<盘>:\\Games\\World_of_Tanks_CN）必须命中"
    assert str(deep) not in found, "深度 3 不许命中（扫描不许变成全盘遍历）"
    assert "盘符扫描" in found.provenance[0]
    # deadline 已经过去 → 一条都不扫（扫描段自己计时，超时直接返回已找到的）。
    assert list(probe_mod.candidates_from_scan([str(drive)], deadline=time.monotonic() - 1)) == []


def test_scan_normalizes_a_bare_drive_letter_to_its_root():
    """``Path("D:")`` 是"D 盘当前目录"，不是盘根：不补反斜杠会拼出 ``D:WOT\\...``。"""
    assert probe_mod._scan_roots(["D:"]) == ["D:\\"]
    assert probe_mod._scan_roots("d:") == ["d:\\"]


# ------------------------------------------------------------ ⑤ 扫描跳过可移动 / 网络盘
def test_scan_skips_removable_and_network_drives(tmp_path, monkeypatch):
    fixed_drive = tmp_path / "D"
    removable = tmp_path / "E"
    network = tmp_path / "Z"
    fixed_root = _source_test_root(fixed_drive / "WOT")
    _source_test_root(removable / "WOT", name="World_of_Tanks_NA")
    _source_test_root(network / "WOT", name="World_of_Tanks_EU")
    monkeypatch.setattr(probe_mod, "_logical_drive_roots", lambda: [str(network), str(removable), str(fixed_drive)])
    kinds = {str(network): "network", str(removable): "removable", str(fixed_drive): "fixed"}
    monkeypatch.setattr(probe_mod, "_drive_kind", lambda root: kinds[root])

    found = probe_mod.candidates_from_scan()

    assert list(found) == [str(fixed_root)], "只扫固定盘"
    assert all(str(removable) not in path and str(network) not in path for path in found), "可移动/网络盘的命中不许出现"


# ------------------------------------------------------------ ⑥ 全部失败 → no_game 且不抛异常
def test_no_candidate_anywhere_is_no_game_and_never_raises(monkeypatch):
    _silence_auto_discovery(monkeypatch)

    result = probe_mod.probe(settings={})

    assert result["status"] == probe_mod.STATUS_NO_GAME
    assert result["game_root"] is None
    assert result["config_source"] == probe_mod.SOURCE_UNKNOWN
    assert any("启动器配置、注册表、盘符扫描和常见路径" in note for note in result["notes"])


# ------------------------------------------------------------ ⑦ 来源码与 notes 文案
def test_launcher_source_and_note_name_the_preferences_file(tmp_path, monkeypatch):
    root = tmp_path / "real" / "World_of_Tanks_CN"
    _build_install(root)
    other_root = tmp_path / "other" / "World_of_Tanks_NA"
    _build_install(other_root)
    preferences = _write(
        tmp_path / "360 Wargaming" / "GameCenter" / "preferences.xml",
        _launcher_xml(f"<current_game>{root}</current_game>"),
    )
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_launcher", "candidates_from_registry"))
    monkeypatch.setattr(probe_mod, "LAUNCHER_EXTRA_PREFERENCES", (str(preferences),))
    monkeypatch.setattr(probe_mod, "LAUNCHER_ENV_ROOTS", ())  # 不碰本机真实安装
    monkeypatch.setattr(probe_mod, "_fixed_drives", lambda: [])
    # 后面几段也各给一个有效候选：启动器必须**先**被采用（来源优先级）。
    monkeypatch.setattr(probe_mod, "candidates_from_registry", lambda: [str(other_root)])
    monkeypatch.setattr(probe_mod, "candidates_from_uninstall", lambda: [other_root])

    result = probe_mod.probe(settings={})

    assert result["config_source"] == probe_mod.SOURCE_LAUNCHER == "launcher"
    assert result["game_root"] == str(root), "启动器配置优先于注册表 / 卸载信息"
    note = next(note for note in result["notes"] if "自动找到游戏目录" in note)
    assert "来源：360 启动器配置：" in note
    assert str(preferences) in note
    assert note.endswith(str(root))


def test_scan_source_and_note_say_it_was_a_disk_scan(tmp_path, monkeypatch):
    drive = tmp_path / "D"
    root = _source_test_root(drive / "Games")
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_scan",))
    monkeypatch.setattr(probe_mod, "_fixed_drives", lambda: [str(drive)])

    result = probe_mod.probe(settings={})

    assert result["config_source"] == probe_mod.SOURCE_SCAN == "scan"
    assert result["game_root"] == str(root)
    assert any("来源：盘符扫描" in note for note in result["notes"])


# ============================================================ v2.80 追加：多候选 / 让用户选
def test_probe_returns_all_valid_candidates_and_adopts_the_highest_priority(tmp_path, monkeypatch):
    """多候选全列出来并按「launcher > registry > scan」采用第一个（不静默吞掉后面的）。"""
    launcher_root = _source_test_root(tmp_path / "launcher")
    registry_root = _source_test_root(tmp_path / "registry", name="World_of_Tanks_NA")
    scan_root = _source_test_root(tmp_path / "scan", name="World_of_Tanks_EU")
    _silence_auto_discovery(
        monkeypatch,
        keep=("candidates_from_launcher", "candidates_from_registry", "candidates_from_scan"),
    )
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", lambda *args, **kwargs: [str(launcher_root)])
    monkeypatch.setattr(probe_mod, "candidates_from_registry", lambda: [str(registry_root)])
    monkeypatch.setattr(probe_mod, "candidates_from_scan", lambda *args, **kwargs: [str(scan_root)])

    result = probe_mod.probe(settings={})

    assert result["game_root"] == str(launcher_root)
    assert result["config_source"] == probe_mod.SOURCE_LAUNCHER
    assert [item["path"] for item in result["candidates"]] == [
        str(launcher_root),
        str(registry_root),
        str(scan_root),
    ]
    assert [item["source"] for item in result["candidates"]] == ["launcher", "registry", "scan"]
    assert all(item["client_version"] == "2.4.2.1" for item in result["candidates"])
    assert all(set(item) == {"path", "source", "client_version"} for item in result["candidates"])
    assert any("一共找到 3 个" in note for note in result["notes"])


def test_candidates_are_deduped_by_normcase_and_absolute_path(tmp_path, monkeypatch):
    """同一个目录的大小写 / 斜杠写法只算一个候选。"""
    root = _source_test_root(tmp_path / "one")
    variants = [str(root), str(root).upper(), str(root).replace("\\", "/")]
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_launcher",))
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", lambda *args, **kwargs: variants)

    result = probe_mod.probe(settings={})

    assert [item["path"] for item in result["candidates"]] == [str(root)]


def test_candidates_are_capped_at_ten(tmp_path, monkeypatch):
    roots = [_source_test_root(tmp_path / f"r{index}") for index in range(12)]
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_launcher",))
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", lambda *args, **kwargs: [str(root) for root in roots])

    result = probe_mod.probe(settings={})

    assert len(result["candidates"]) == probe_mod.MAX_CANDIDATES == 10
    assert result["game_root"] == str(roots[0])


def test_a_single_invalid_candidate_does_not_turn_the_probe_into_no_game(tmp_path, monkeypatch):
    """一段里混了坏路径：只跳过坏的那条，有效候选照常体检（不整体 no_game）。"""
    dead = tmp_path / "dead"
    dead.mkdir()
    good = _source_test_root(tmp_path / "good")
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_launcher",))
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", lambda *args, **kwargs: [str(dead), str(good)])

    result = probe_mod.probe(settings={})

    assert result["status"] != probe_mod.STATUS_NO_GAME
    assert result["game_root"] == str(good)
    assert [item["path"] for item in result["candidates"]] == [str(good)]


def test_valid_config_wins_and_candidates_contain_it(tmp_path, monkeypatch):
    """配置有效 → 直接采用配置（source=config），不跑扫描，候选里只有它自己。"""
    configured = _source_test_root(tmp_path / "configured")
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_config",))

    result = probe_mod.probe(settings=settings_mod.parse_settings({"wot_game_dir": str(configured)}))

    assert result["config_source"] == probe_mod.SOURCE_CONFIG
    assert result["game_root"] == str(configured)
    assert result["candidates"] == [
        {"path": str(configured), "source": probe_mod.SOURCE_CONFIG, "client_version": "2.4.2.1"}
    ]


def test_selecting_a_candidate_via_set_game_dir_takes_effect(tmp_path, monkeypatch):
    """面板选中另一个候选 → 复用 set_game_dir 落盘 → 下一次体检按配置走。"""
    chosen = _source_test_root(tmp_path / "scan", name="World_of_Tanks_NA")
    adopted = _source_test_root(tmp_path / "launcher")
    _silence_auto_discovery(
        monkeypatch,
        keep=("candidates_from_config", "candidates_from_launcher", "candidates_from_scan"),
    )
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", lambda *args, **kwargs: [str(adopted)])
    monkeypatch.setattr(probe_mod, "candidates_from_scan", lambda *args, **kwargs: [str(chosen)])
    plugin = _started({"history_enabled": False, "dry_run": True})
    written: list[dict] = []
    _patch_config_update(monkeypatch, plugin, written)

    first = asyncio.run(plugin.probe_mod_entry()).value
    assert first["game_root"] == str(adopted)
    assert [item["path"] for item in first["candidates"]] == [str(adopted), str(chosen)]

    saved = asyncio.run(plugin.set_game_dir_entry(path=str(chosen)))
    assert saved.is_ok()
    assert written and written[-1]["neko_wot"]["wot_game_dir"] == str(chosen)

    second = asyncio.run(plugin.probe_mod_entry()).value
    assert second["config_game_dir"] == str(chosen)
    assert second["config_source"] == probe_mod.SOURCE_CONFIG
    assert second["game_root"] == str(chosen)
    assert [item["path"] for item in second["candidates"]] == [str(chosen)]


def test_scan_runs_only_once_per_probe(tmp_path, monkeypatch):
    """采用与候选展示复用同一批扫描结果（⛔ 不许为了列表再扫一遍盘）。"""
    root = _source_test_root(tmp_path / "scan")
    calls: list[int] = []

    def fake_scan(*args, **kwargs):
        calls.append(1)
        return [str(root)]

    _silence_auto_discovery(monkeypatch, keep=("candidates_from_scan",))
    monkeypatch.setattr(probe_mod, "candidates_from_scan", fake_scan)

    result = probe_mod.probe(settings={})

    assert result["game_root"] == str(root)
    assert len(calls) == 1


# ============================================================ v2.80 追加：扫描安全
def test_scan_only_accepts_local_fixed_drives(tmp_path, monkeypatch):
    """``_fixed_drives`` 只收 ``GetDriveTypeW == 3``（本地固定盘），其它一律跳过。"""
    fixed = tmp_path / "D"
    removable = tmp_path / "E"
    network = tmp_path / "Z"
    cdrom = tmp_path / "F"
    ramdisk = tmp_path / "R"
    fixed_root = _source_test_root(fixed / "WOT")
    for drive in (removable, network, cdrom, ramdisk):
        _source_test_root(drive / "WOT", name=f"World_of_Tanks_{drive.name}")
    monkeypatch.setattr(
        probe_mod,
        "_logical_drive_roots",
        lambda: [str(removable), str(network), str(cdrom), str(ramdisk), str(fixed)],
    )
    kinds = {
        str(removable): "removable",
        str(network): "network",
        str(cdrom): "cdrom",
        str(ramdisk): "ramdisk",
        str(fixed): "fixed",
    }
    monkeypatch.setattr(probe_mod, "_drive_kind", lambda root: kinds[root])

    found = probe_mod.candidates_from_scan()

    assert list(found) == [str(fixed_root)]
    assert getattr(found, "timed_out") is False


def test_scan_times_out_with_injected_clock(tmp_path, monkeypatch, patch_module_clock):
    """扫描段总预算 800ms：注入一个"每次调用都往前走"的时钟，必须置 ``timed_out``。"""
    drive = tmp_path / "D"
    for index in range(8):
        _source_test_root(drive / "Games" / f"group{index}", name="World_of_Tanks_CN")
    monkeypatch.setattr(probe_mod, "_fixed_drives", lambda: [str(drive)])
    clock = {"now": 0.0}

    def fake_monotonic():
        clock["now"] += 0.30
        return clock["now"]

    patch_module_clock(monkeypatch, probe_mod, monotonic=fake_monotonic)

    found = probe_mod.candidates_from_scan()

    assert getattr(found, "timed_out") is True
    assert getattr(found, "scanned_dirs") >= 1


def test_scan_truncates_a_directory_at_the_entry_cap(tmp_path, monkeypatch):
    """单目录条目上限：``os.scandir`` 数到上限就截断，并置 ``truncated``。"""
    drive = tmp_path / "D"
    games = drive / "Games"
    games.mkdir(parents=True)
    for index in range(6):
        (games / f"World_of_Tanks_{index}" / "version.xml").parent.mkdir(parents=True, exist_ok=True)
        _write(games / f"World_of_Tanks_{index}" / "version.xml", VERSION_XML)
    monkeypatch.setattr(probe_mod, "_fixed_drives", lambda: [str(drive)])
    monkeypatch.setattr(probe_mod, "SCAN_MAX_ENTRIES", 3)

    found = probe_mod.candidates_from_scan()

    assert getattr(found, "truncated") is True
    assert len(found) == 3
    assert probe_mod.SCAN_MAX_ENTRIES == 3


def test_scan_cache_hit_does_not_rescan(tmp_path, monkeypatch):
    """同一批盘/参数 5 分钟内复用缓存（空结果也缓存），不再调 ``os.scandir``。"""
    drive = tmp_path / "D"
    _source_test_root(drive / "Games")
    calls: list[int] = []
    real_scandir = probe_mod.os.scandir

    def counting_scandir(path):
        calls.append(1)
        return real_scandir(path)

    monkeypatch.setattr(probe_mod.os, "scandir", counting_scandir)

    first = probe_mod.candidates_from_scan([str(drive)])
    first_calls = len(calls)
    second = probe_mod.candidates_from_scan([str(drive)])

    assert list(first) == list(second)
    assert first_calls >= 1
    assert len(calls) == first_calls, "第二次必须走缓存"


def test_scan_cache_also_caches_empty_results(tmp_path, monkeypatch):
    drive = tmp_path / "D"
    drive.mkdir()
    calls: list[int] = []
    real_scandir = probe_mod.os.scandir

    def counting_scandir(path):
        calls.append(1)
        return real_scandir(path)

    monkeypatch.setattr(probe_mod.os, "scandir", counting_scandir)

    assert list(probe_mod.candidates_from_scan([str(drive)])) == []
    first_calls = len(calls)
    assert list(probe_mod.candidates_from_scan([str(drive)])) == []
    assert len(calls) == first_calls


def test_probe_notes_scan_timeout_and_truncation(tmp_path, monkeypatch):
    """扫描超时 / 截断要出现在 probe 的 flags 与 notes 里（面板靠它解释"结果可能不全"）。"""
    root = _source_test_root(tmp_path / "scan")
    timed = probe_mod._ScanCandidates([str(root)], ["盘符扫描"], scanned_dirs=7, timed_out=True)
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_scan",))
    monkeypatch.setattr(probe_mod, "candidates_from_scan", lambda *args, **kwargs: timed)

    result = probe_mod.probe(settings={})

    assert result["scan_timed_out"] is True
    assert result["scan_skipped"] is False
    assert any("扫描超时（已扫 7 个目录）" in note for note in result["notes"])

    truncated = probe_mod._ScanCandidates([str(root)], ["盘符扫描"], scanned_dirs=3, truncated=True)
    monkeypatch.setattr(probe_mod, "candidates_from_scan", lambda *args, **kwargs: truncated)
    result = probe_mod.probe(settings={})

    assert result["scan_timed_out"] is False
    assert any("超过 2000 个" in note for note in result["notes"])


def test_auto_scan_false_skips_the_scan_segment(tmp_path, monkeypatch):
    """``auto_scan=false`` → 扫描段一次都不调，只查配置 / 启动器 / 注册表。"""
    calls: list[int] = []
    _silence_auto_discovery(monkeypatch, keep=("candidates_from_scan", "candidates_from_config"))
    monkeypatch.setattr(probe_mod, "candidates_from_scan", lambda *args, **kwargs: calls.append(1) or [])

    result = probe_mod.probe(settings=settings_mod.parse_settings({"auto_scan": False}))

    assert calls == []
    assert result["scan_skipped"] is True
    assert result["scan_timed_out"] is False
    assert any("auto_scan=false" in note for note in result["notes"])
    assert settings_mod.parse_settings({"auto_scan": False}).auto_scan is False
    assert settings_mod.parse_settings({}).auto_scan is True


def test_auto_scan_is_a_real_panel_switch():
    """``auto_scan`` 不只是配置文件键：面板「配置 → mod 安装」要有同名 Switch。"""
    assert "auto_scan" in panel_mod.PANEL_KEYS
    assert "auto_scan" in panel_mod.BOOL_KEYS
    assert panel_mod.defaults_for_panel()["auto_scan"] is True
    assert panel_mod.normalize_updates({"auto_scan": False}) == {"auto_scan": False}
    entry = next(item for item in panel_mod.schema_payload() if item["key"] == "auto_scan")
    assert entry["kind"] == "bool"
    assert entry["group"] == "mod"
    assert entry["label"] and entry["label_en"] and entry["help"] and entry["help_en"]


def test_update_config_can_turn_auto_scan_off(monkeypatch):
    """面板开关走同一条热更新路：写盘 → ``self._settings.auto_scan=False`` → 下次体检跳过扫描。"""
    plugin = _started({"history_enabled": False, "dry_run": True})
    written: list[dict] = []
    _patch_config_update(monkeypatch, plugin, written)

    result = asyncio.run(plugin.update_config_entry(updates={"auto_scan": False}))

    assert result.is_ok(), result.error
    assert result.value["applied"]["auto_scan"] is False
    assert plugin._settings.auto_scan is False
    assert written and written[-1]["neko_wot"]["auto_scan"] is False


# ============================================================ v2.81：启动器发现的有界性
def _launcher_pref_file(root: Path, *, name: str = "preferences.xml") -> Path:
    return _write(root / name, _launcher_xml("<current_game></current_game>"))


def test_launcher_discovery_receives_the_shared_deadline_and_auto_scan_flag(monkeypatch):
    """``_discovery_stages`` 必须把共享 deadline 与 ``auto_scan`` 一起传给启动器段。"""
    seen: dict[str, object] = {}

    def fake_launcher(*, deadline=None, auto_scan=True, **kwargs):
        seen["deadline"] = deadline
        seen["auto_scan"] = auto_scan
        return []

    _silence_auto_discovery(monkeypatch, keep=("candidates_from_launcher",))
    monkeypatch.setattr(probe_mod, "candidates_from_launcher", fake_launcher)

    probe_mod.probe(settings=settings_mod.parse_settings({"auto_scan": False}))

    assert seen["auto_scan"] is False
    assert isinstance(seen["deadline"], float), "启动器段必须拿到同一个 deadline（不是自己的新预算）"


def test_launcher_discovery_stops_when_the_deadline_has_passed(monkeypatch):
    """deadline 已过 → 连盘都不列（``_fixed_drives`` 一次都不调）。"""

    def boom():
        raise AssertionError("deadline 已过还去枚举盘符")

    monkeypatch.setattr(probe_mod, "_fixed_drives", boom)

    assert list(probe_mod.candidates_from_launcher(deadline=time.monotonic() - 1)) == []
    assert probe_mod._launcher_preference_files(deadline=time.monotonic() - 1) == []


def test_launcher_env_root_finds_gamecenter_preferences(tmp_path, monkeypatch):
    """环境变量根下 ``<Vendor>\\GameCenter\\preferences.xml`` 只下钻两层就能找到。"""
    env_root = tmp_path / "ProgramData"
    preferences = env_root / "Vendor" / "GameCenter" / "preferences.xml"
    _write(preferences, _launcher_xml("<current_game></current_game>"))
    monkeypatch.setenv("NEKO_TEST_LAUNCHER_ROOT", str(env_root))
    monkeypatch.setattr(probe_mod, "LAUNCHER_ENV_ROOTS", ("NEKO_TEST_LAUNCHER_ROOT",))
    monkeypatch.setattr(probe_mod, "LAUNCHER_EXTRA_PREFERENCES", ())
    monkeypatch.setattr(probe_mod, "_fixed_drives", lambda: [])

    files = probe_mod._launcher_preference_files(deadline=time.monotonic() + 5)

    assert [Path(item) for item in files] == [preferences]


def test_launcher_drive_scan_hits_gamecenter_at_depth_two(tmp_path, monkeypatch):
    """固定盘泛查：``X:\\*\\GameCenter`` 与 ``X:\\*\\*\\GameCenter`` 两层都认。"""
    drive = tmp_path / "D"
    direct = drive / "Wargaming.net" / "GameCenter" / "preferences.xml"
    nested = drive / "Games" / "360" / "GameCenter" / "preferences.xml"
    _write(direct, _launcher_xml("<current_game></current_game>"))
    _write(nested, _launcher_xml("<current_game></current_game>"))
    monkeypatch.setattr(probe_mod, "LAUNCHER_ENV_ROOTS", ())
    monkeypatch.setattr(probe_mod, "LAUNCHER_EXTRA_PREFERENCES", ())
    monkeypatch.setattr(probe_mod, "_fixed_drives", lambda: [str(drive)])

    files = {Path(item) for item in probe_mod._launcher_preference_files(deadline=time.monotonic() + 5)}

    assert files == {direct, nested}


def test_launcher_drive_scan_respects_the_entry_cap(tmp_path, monkeypatch):
    """单目录条目上限与 scan 段一致：超了置 ``truncated``，且不缓存。"""
    drive = tmp_path / "D"
    _launcher_pref_file(drive / "GameCenter")
    (drive / "AAA").mkdir()
    monkeypatch.setattr(probe_mod, "LAUNCHER_ENV_ROOTS", ())
    monkeypatch.setattr(probe_mod, "LAUNCHER_EXTRA_PREFERENCES", ())
    monkeypatch.setattr(probe_mod, "_fixed_drives", lambda: [str(drive)])
    monkeypatch.setattr(probe_mod, "SCAN_MAX_ENTRIES", 1)

    result = probe_mod._discover_launcher_preferences(deadline=time.monotonic() + 5, auto_scan=True)

    assert result.truncated is True
    assert probe_mod._SCAN_CACHE == {}, "截断结果不许进缓存"


def test_auto_scan_false_never_enumerates_directories_for_the_launcher(tmp_path, monkeypatch):
    """``auto_scan=false``：启动器段只读固定候选文件，一次目录枚举都不做。"""
    fixed = tmp_path / "fixed" / "GameCenter" / "preferences.xml"
    _write(fixed, _launcher_xml("<current_game></current_game>"))

    def boom(*args, **kwargs):
        raise AssertionError("auto_scan=false 时不许枚举目录")

    monkeypatch.setattr(probe_mod, "LAUNCHER_EXTRA_PREFERENCES", (str(fixed),))
    monkeypatch.setattr(probe_mod, "LAUNCHER_ENV_ROOTS", ("NEKO_TEST_LAUNCHER_ROOT",))
    monkeypatch.setenv("NEKO_TEST_LAUNCHER_ROOT", str(tmp_path))
    monkeypatch.setattr(probe_mod, "_fixed_drives", boom)
    monkeypatch.setattr(probe_mod, "_scan_dir_entries", boom)

    result = probe_mod._discover_launcher_preferences(deadline=time.monotonic() + 5, auto_scan=False)

    assert [Path(item) for item in result] == [fixed]


def test_scan_dir_entries_skips_junctions_and_symlinks(tmp_path, monkeypatch):
    """扫描只收真实目录：``is_dir(follow_symlinks=False)`` + 跳过重解析点（junction）。"""
    normal = tmp_path / "normal"
    junction = tmp_path / "junction"
    normal.mkdir()
    junction.mkdir()
    calls: list[bool] = []

    class _FakeEntry:
        def __init__(self, path: Path, *, reparse: bool) -> None:
            self.path = str(path)
            self.name = path.name
            self._reparse = reparse

        def is_dir(self, *, follow_symlinks=True):
            calls.append(follow_symlinks)
            return True

        def stat(self, *, follow_symlinks=True):
            attributes = 0x400 if self._reparse else 0
            return SimpleNamespace(st_file_attributes=attributes)

    class _FakeScandir:
        def __enter__(self):
            return iter([_FakeEntry(normal, reparse=False), _FakeEntry(junction, reparse=True)])

        def __exit__(self, *exc_info):
            return False

    monkeypatch.setattr(probe_mod.os, "scandir", lambda path: _FakeScandir())

    entries = probe_mod._scan_dir_entries(tmp_path, probe_mod._ScanStats(), time.monotonic() + 5)

    assert entries == [normal]
    assert calls and all(value is False for value in calls), "必须 is_dir(follow_symlinks=False)"


# ============================================================ v2.81：不缓存不完整结果
def test_timed_out_scan_is_not_cached(tmp_path, monkeypatch):
    """超时结果不进 5 分钟缓存：面板点「重新检测」必须能重扫。"""
    drive = tmp_path / "D"
    root = _source_test_root(drive / "Games")
    monkeypatch.setattr(probe_mod, "SCAN_BUDGET_SECONDS", 0.0)

    timed_out = probe_mod.candidates_from_scan([str(drive)])

    assert timed_out.timed_out is True
    assert probe_mod._SCAN_CACHE == {}

    monkeypatch.setattr(probe_mod, "SCAN_BUDGET_SECONDS", 0.8)
    fresh = probe_mod.candidates_from_scan([str(drive)])

    assert list(fresh) == [str(root)]
    assert fresh.timed_out is False


def test_truncated_scan_is_not_cached(tmp_path, monkeypatch):
    """截断结果同样不进缓存。"""
    drive = tmp_path / "D"
    for index in range(4):
        _source_test_root(drive / "Games", name=f"World_of_Tanks_{index}")
    monkeypatch.setattr(probe_mod, "SCAN_MAX_ENTRIES", 1)

    truncated = probe_mod.candidates_from_scan([str(drive)])

    assert truncated.truncated is True
    assert probe_mod._SCAN_CACHE == {}

    monkeypatch.setattr(probe_mod, "SCAN_MAX_ENTRIES", 2000)
    fresh = probe_mod.candidates_from_scan([str(drive)])

    assert fresh.truncated is False


def test_scan_cache_key_ignores_drive_order(tmp_path, monkeypatch):
    """缓存键排序去重：``["D, C"]`` 与 ``["C, D"]`` 是同一批盘。"""
    first = tmp_path / "C"
    second = tmp_path / "D"
    _source_test_root(first / "Games")
    _source_test_root(second / "Games", name="World_of_Tanks_NA")
    calls: list[int] = []
    real_scandir = probe_mod.os.scandir

    def counting_scandir(path):
        calls.append(1)
        return real_scandir(path)

    monkeypatch.setattr(probe_mod.os, "scandir", counting_scandir)

    forward = probe_mod.candidates_from_scan([str(first), str(second)])
    scanned = len(calls)
    backward = probe_mod.candidates_from_scan([str(second), str(first)])

    assert list(forward) == list(backward)
    assert len(calls) == scanned, "盘序不同也必须命中同一份缓存"


# ============================================================ v2.81：manifest 覆盖口径
def test_manifest_missing_expected_files_are_reported_and_not_called_complete(tmp_path):
    """manifest 只列了 1 个期望文件：``checked_n=1``、``manifest.missing`` 8 个、note 不说"全部对得上"。"""
    root = tmp_path / "World_of_Tanks_CN"
    mods = _build_install(root)
    manifest_path = mods / "mod_manifest.json"
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    document["files"] = document["files"][:1]
    _write(manifest_path, json.dumps(document, ensure_ascii=False))

    result = probe_mod.probe(root=str(root))

    assert result["status"] == "ok", result["notes"]
    assert result["manifest"]["checked_n"] == 1
    assert len(result["manifest"]["missing"]) == 8
    listed_name = document["files"][0]["name"]
    assert result["manifest"]["missing"] == [name for name in probe_mod.EXPECTED_FILES if name != listed_name]
    joined = "\n".join(result["notes"])
    assert "只覆盖了 1/9" in joined
    assert "哈希全部对得上" not in joined


def test_full_manifest_still_says_every_hash_matches(tmp_path):
    """覆盖齐全（9/9）时 note 才允许说"全部对得上"。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)

    result = probe_mod.probe(root=str(root))

    assert result["manifest"] == {"checked_n": 9, "bad": [], "missing": []}
    assert any("manifest 哈希全部对得上" in note for note in result["notes"])


def test_manifest_with_no_expected_entries_is_not_reported_as_missing_manifest(tmp_path):
    """manifest 存在但一个期望文件都没列：note 说"只覆盖了 0/9"，不能说"没有 manifest"。"""
    root = tmp_path / "World_of_Tanks_CN"
    mods = _build_install(root)
    _write(mods / "mod_manifest.json", json.dumps({"schema": 1, "files": []}, ensure_ascii=False))

    result = probe_mod.probe(root=str(root))

    joined = "\n".join(result["notes"])
    assert result["manifest"]["checked_n"] == 0
    assert len(result["manifest"]["missing"]) == 9
    assert "只覆盖了 0/9" in joined
    assert "没有 mod_manifest.json" not in joined


# ============================================================ v2.81：auto_scan=false 的文案
def test_auto_scan_false_no_game_note_does_not_claim_a_disk_scan(monkeypatch):
    """``auto_scan=false`` 且无候选：no_game 文案只说自己真查过的段（不能写"盘符扫描也查过"）。"""
    _silence_auto_discovery(monkeypatch)

    result = probe_mod.probe(settings=settings_mod.parse_settings({"auto_scan": False}))

    assert result["status"] == probe_mod.STATUS_NO_GAME
    assert result["scan_skipped"] is True
    joined = "\n".join(result["notes"])
    assert "启动器配置、注册表" in joined
    assert "盘符扫描" not in joined
    assert "没有扫盘" in joined or "只查了" in joined


# ============================================================ v2.81：杂项加固
def test_config_state_reports_an_unreadable_config_instead_of_pretending_empty(monkeypatch):
    """读配置本身炸掉 → ``valid=False`` + 明确原因（以前静默退回"没配置"）。"""

    def boom(settings):
        raise RuntimeError("config boom")

    monkeypatch.setattr(probe_mod, "configured_game_dir", boom)

    configured, valid, reason = probe_mod._config_state(object())

    assert configured == ""
    assert valid is False
    assert "读取配置失败" in reason


def test_two_part_version_does_not_cross_minor_directories(tmp_path):
    """两段版本 ``2.4`` 不许对齐到 ``2.4.2.1``（否则会跨 minor 取错目录）。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root, version="2.4.2.1")

    assert probe_mod._effective_version(root, "2.4") == ("2.4", None)
    # ≥3 段仍保留"同前缀取最高"的退让。
    assert probe_mod._effective_version(root, "2.4.2")[0] == "2.4.2.1"


def test_zero_byte_files_in_an_old_version_do_not_count_as_installed(tmp_path):
    """旧版本目录只剩 0 字节空壳 → 不算"旧目录里有文件"，状态是 missing 不是 outdated。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)  # 当前版本 2.4.2.1 里没有文件（下面会清空）
    for name in probe_mod.EXPECTED_FILES:
        (root / "res_mods" / "2.4.2.1" / "scripts" / "client" / "gui" / "mods" / name).unlink()
    old_mods = _mods_path(root, "2.4.1.1")
    old_mods.mkdir(parents=True, exist_ok=True)
    for name in probe_mod.EXPECTED_FILES:
        _write(old_mods / name, b"")

    result = probe_mod.probe(root=str(root))

    assert probe_mod._other_versions_with_files(root, "2.4.2.1") == []
    assert result["status"] == probe_mod.STATUS_MISSING


def test_read_text_caps_the_read_size(tmp_path):
    """``_read_text`` 最多读 1 MiB：异常大的 preferences.xml 不许整个进内存。"""
    huge = tmp_path / "huge.xml"
    huge.write_bytes(b"A" * (probe_mod.TEXT_READ_LIMIT_BYTES + 4096))

    text = probe_mod._read_text(huge)

    assert text is not None
    assert len(text) == probe_mod.TEXT_READ_LIMIT_BYTES


def test_set_game_dir_saves_an_absolute_path(tmp_path, monkeypatch):
    """相对路径保存前转绝对路径：下次体检不依赖进程 CWD。"""
    root = tmp_path / "World_of_Tanks_CN"
    _build_install(root)
    monkeypatch.chdir(tmp_path)
    plugin = _started({"history_enabled": False, "dry_run": True})
    written: list[dict] = []
    _patch_config_update(monkeypatch, plugin, written)

    saved = asyncio.run(plugin.set_game_dir_entry(path="World_of_Tanks_CN"))

    assert saved.is_ok(), saved.error
    assert saved.value["wot_game_dir"] == str(root)
    assert written and written[0]["neko_wot"]["wot_game_dir"] == str(root)
    assert plugin._settings.wot_game_dir == str(root)
