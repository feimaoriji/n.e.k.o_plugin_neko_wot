# -*- coding: utf-8 -*-
"""生成插件根 ``data/vehicle_clip_params.json`` —— 每车「短装填 / 弹夹容量 / 瞄准时间」表。

数据源（**只读，绝不手抄**）：客户端 ``客户端资源包`` 里的
``scripts/item_defs/vehicles/<nation>/<Tag>.xml``：

* ``<gun><clip><count>N</count><rate>R</rate></clip></gun>``
* 短装填 = ``60 / R`` 秒（R = 弹夹内连发速率，发/分钟）
* 容量 = ``N``
* 瞄准时间 = **同一个 ``<gun>`` 下的** ``<aimingTime>`` 秒（v2.42；缺失记 ``null``）。
  ⚠️ 双管 / 多 gun 车必须**按 gun 配对**取 —— 取 tree 里第一个 ``<aimingTime>``
  会串到另一门炮上（2026-11-15 规格点名禁止）。
* 只要 XML 里出现 ``<autoreload>`` 就记 ``drum=True``（自动装填/连续供弹，
  短装填语义不同，读端不走累计窗口）。

BigWorld 二进制 XML 的解包器**不入库**：默认用公开 WoT 库 ``wotlib_public`` 的本机
副本（只读），也可用 ``--unpacker`` 或环境变量 ``WOT_BXML_UNPACKER`` 指定。
没有解包器时脚本会给出可执行的报错，**不会用文本正则硬啃二进制**。

用法（在插件目录下）::

    .venv\\Scripts\\python.exe tools\\gen_vehicle_clip_params.py
    .venv\\Scripts\\python.exe tools\\gen_vehicle_clip_params.py --game-dir D:\\Games\\World_of_Tanks_CN
"""

from __future__ import annotations

import argparse
import datetime
import importlib.util
import io
import json
import os
import re
import sys
import zipfile
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT, "data", "vehicle_clip_params.json")
GAME_DIR = os.environ.get("WOT_DIR") or r"D:\Games\World_of_Tanks_CN"
PKG_PATH = os.path.join(GAME_DIR, "res", "packages", "scripts" + ".pkg")
VERSION_XML = os.path.join(GAME_DIR, "version.xml")
UNPACKER_DEFAULT = (
    ""
)
UNPACKER_ENV = "WOT_BXML_UNPACKER"

SCHEMA = "vehicle_clip_params/1"
VEHICLE_PREFIX = "scripts/item_defs/vehicles/"
NON_VEHICLE_DIRS = ("common", "components")


def _read_version(path: str = VERSION_XML) -> str:
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except Exception:
        return "unknown"
    match = re.search(r"<version>\s*([^<]+?)\s*</version>", text)
    if not match:
        return "unknown"
    number = re.search(r"(\d+(?:\.\d+)+)", match.group(1))
    return number.group(1) if number else "unknown"


def _load_unpacker(path: str):
    if not os.path.isfile(path):
        raise SystemExit(
            "[FAIL] 找不到 bxml 解包器: %s\n"
            "       来源：公开 WoT 库 `wotlib_public` 的本机副本（只读使用，**不入库**）。\n"
            "       可用 --unpacker 或环境变量 %s 指定。" % (path, UNPACKER_ENV)
        )
    spec = importlib.util.spec_from_file_location("_wot_bxml_unpacker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "XmlUnpacker"):
        raise SystemExit("[FAIL] %s 里没有 XmlUnpacker 类（不是预期版本）" % path)
    return module.XmlUnpacker


def _vehicle_entries(zf: zipfile.ZipFile) -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    for name in zf.namelist():
        parts = name.split("/")
        if len(parts) != 5 or parts[0] != "scripts" or parts[1] != "item_defs":
            continue
        if parts[2] != "vehicles" or not parts[4].endswith(".xml"):
            continue
        if parts[3] in NON_VEHICLE_DIRS:
            continue
        entries.append((parts[3], parts[4][:-4], name))
    entries.sort()
    return entries


def _float_text(elem: Any, name: str) -> float | None:
    child = elem.find(name)
    if child is None or child.text is None:
        return None
    try:
        return float(child.text.strip())
    except (TypeError, ValueError):
        return None


def _int_text(elem: Any, name: str) -> int | None:
    value = _float_text(elem, name)
    if value is None:
        return None
    return int(value)


def _burst_fields(gun: Any) -> dict[str, Any]:
    """同一门炮的 ``<burst>`` → ``burst_count`` / ``burst_interval_s``（v2.68）。

    ``<burst><count>2</count><rate>120</rate></burst>`` = 一次扳机 2 发、间隔
    ``60 / 120 = 0.5s``（杜兰达尔 / MBT-B 真机同构）。count < 2、rate <= 0、缺节点
    一律返回空 dict（普通车不写这两个键，老读端逐字节不变）。
    """
    if gun is None or not hasattr(gun, "find"):
        return {}
    burst = gun.find("burst")
    if burst is None:
        return {}
    count = _int_text(burst, "count")
    rate = _float_text(burst, "rate")
    if count is None or count < 2 or rate is None or rate <= 0.0:
        return {}
    return {
        "burst_count": int(count),
        "burst_interval_s": round(60.0 / rate, 3),
    }


def _main_gun(tree: Any) -> Any:
    """无 ``<clip>`` 的车：``turrets*/guns`` 下第一门有装填/瞄准字段的主炮。

    ⛔ 只看 ``guns``，不看 ``secondaryGuns``（J53 的副火箭 60s / 1.0s 不能串成主炮）。
    """
    for guns in tree.iter("guns"):
        for gun in list(guns):
            if not hasattr(gun, "find"):
                continue
            if gun.find("reloadTime") is not None or gun.find("aimingTime") is not None:
                return gun
    return None


def _vehicle_level(tree: Any) -> int | None:
    """车辆等级（XML 里 chassis / turret 各有一份 ``<level>``，取第一个）。

    ⚠️ 只用于"无 clip 的新车要不要进表"这一道筛子：表原本只收有 ``<clip>`` 的车，
    v2.68 补的是 11-15 之后新增的 **XI 级单发车**（J53 / PTZ-78 / BZ-79 / Black Rock…）。
    """
    first = next(tree.iter("level"), None)
    if first is None:
        return None
    try:
        return int((first.text or "").strip())
    except (TypeError, ValueError):
        return None


def _entry_from_tree(tree: Any) -> dict[str, Any] | None:
    """从一棵车辆 XML 里取**同一门炮**的 ``<clip>`` / ``<burst>`` / ``<aimingTime>``。

    v2.42：按炮配对取瞄准时间。车辆 XML 的实际形状是::

        root/turrets0/<Turret_X>/guns/<炮名>/clip         ← 主炮
        root/turrets0/<Turret_X>/guns/<炮名>/burst
        root/turrets0/<Turret_X>/guns/<炮名>/aimingTime
        root/turrets0/<Turret_X>/secondaryGuns/<副炮名>/clip   ← 副炮（如 G187_Taschenratte）

    —— ``<clip>`` 的**直接父元素就是那门炮**，``aimingTime`` / ``<burst>`` 是同一父元素
    的兄弟节点。所以"被选中 clip 的父元素"就是判定口径：⛔ 不许取
    ``tree.iter("aimingTime")`` 的第一个（双管 / 多炮车会串到另一门炮的缩圈时间上）。

    v2.68 两种入口：
      * 有 ``<clip>``：保持 v2.34 选炮顺序，额外读同一门炮的 ``<burst>``；
      * 无 ``<clip>``（五式4型 / PTZ-78 / BZ-79 这类单发车）：**只收 XI 级**
        （11-15 之后新增的车），取 ``guns`` 下第一门主炮，容量 1、短装填保持 1.0s
        兜底值（**不改变**单发车原来的窗口口径），只补上 ``aim_time_s`` 与 ``<burst>``。
    """
    drums = any(True for _ in tree.iter("autoreload"))
    parents = {child: elem for elem in tree.iter() for child in elem}
    for clip in tree.iter("clip"):
        capacity = _int_text(clip, "count")
        rate = _float_text(clip, "rate")
        if capacity is None or capacity < 2 or rate is None or rate <= 0.0:
            continue
        short_reload = round(60.0 / rate, 3)
        if short_reload <= 0.0:
            continue
        gun = parents.get(clip)
        entry = {
            "clip_capacity": capacity,
            "short_reload_s": short_reload,
            "drum": bool(drums),
            "aim_time_s": _float_text(gun, "aimingTime") if gun is not None else None,
            "source": "scripts/item_defs/vehicles/*.xml:gun.clip.count/rate",
        }
        entry.update(_burst_fields(gun))
        return entry
    level = _vehicle_level(tree)
    if level is None or level < 11:
        # 老单发车不扩表：只补 11-15 之后新增的 XI 级（控制影响面）。
        return None
    gun = _main_gun(tree)
    if gun is None:
        return None
    aim = _float_text(gun, "aimingTime")
    if aim is None:
        return None
    entry = {
        "clip_capacity": 1,
        # ⚠️ 固定 1.0：这是 v2.37 起"表里没有这台车"的兜底短装填。单发车塞进表后
        # 只多一个 aim，窗口第一项仍是 `0×(容量−1)+余量`，行为不变。
        "short_reload_s": 1.0,
        "drum": bool(drums),
        "aim_time_s": aim,
        "source": "scripts/item_defs/vehicles/*.xml:gun.aimingTime",
    }
    entry.update(_burst_fields(gun))
    return entry


def _atomic_write(path: str, doc: dict[str, Any]) -> None:
    text = json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    out_dir = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 data/vehicle_clip_params.json（只读）")
    parser.add_argument("--game-dir", default=os.environ.get("WOT_DIR") or GAME_DIR)
    parser.add_argument("--pkg", default="")
    parser.add_argument("--unpacker", default=os.environ.get(UNPACKER_ENV) or UNPACKER_DEFAULT)
    parser.add_argument("--out", default=OUT_PATH)
    args = parser.parse_args(argv)

    pkg = args.pkg or os.path.join(args.game_dir, "res", "packages", "scripts" + ".pkg")
    version_xml = os.path.join(args.game_dir, "version.xml")
    if not os.path.isfile(pkg):
        raise SystemExit(
            "[FAIL] 找不到客户端包: %s\n"
            "       可用 --pkg / --game-dir 或环境变量 WOT_DIR 指定游戏目录。" % pkg
        )
    XmlUnpacker = _load_unpacker(args.unpacker)
    game_version = _read_version(version_xml)
    print("pkg        : %s" % pkg)
    print("unpacker   : %s" % args.unpacker)
    print("version    : %s" % game_version)

    zf = zipfile.ZipFile(pkg)
    entries = _vehicle_entries(zf)
    vehicles: dict[str, Any] = {}
    skipped_bad = 0
    no_clip = 0
    for nation, tag, name in entries:
        try:
            tree = XmlUnpacker().read(io.BytesIO(zf.read(name)))
        except Exception:
            skipped_bad += 1
            continue
        entry = _entry_from_tree(tree)
        if entry is None:
            no_clip += 1
            continue
        vehicles["%s:%s" % (nation, tag)] = entry

    drums = sum(1 for item in vehicles.values() if item["drum"])
    fast = sum(1 for item in vehicles.values() if item["short_reload_s"] < 1.0)
    print("车辆 XML   : %d（解码失败 %d；无 clip %d）" % (len(entries), skipped_bad, no_clip))
    print("写入车辆   : %d（drum=%d；短装填<1.0s=%d）" % (len(vehicles), drums, fast))
    if not vehicles:
        raise SystemExit("[FAIL] 一辆车都没解析出来，拒绝写空表（检查客户端版本/解包器）")

    doc = {
        "schema": SCHEMA,
        "generated": datetime.date.today().isoformat(),
        "game_version": game_version,
        "source": "客户端资源包 scripts/item_defs/vehicles/*.xml",
        "defaults": {
            "short_reload_s": 1.0,
            "clip_capacity": 1,
            "drum": False,
        },
        "vehicles": vehicles,
    }
    _atomic_write(args.out, doc)
    print("写出: %s（%d 台）" % (args.out, len(vehicles)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
