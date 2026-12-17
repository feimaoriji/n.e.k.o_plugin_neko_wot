"""端到端冒烟：跑真 mod 的替身 ``fake_mod.py``，用真插件类读它写出来的 state.json。

用法（在本插件目录下）::

    uv run python tests/manual_smoke_fake_mod.py --seconds 20

它会：
1. 起 ``<data-mod>/fake/fake_mod.py --kills 1``，写 ``--root`` 下的 state.json（4Hz）；
2. 用同一套 SDK 桩（或真 SDK）加载本插件类，``dry_run=true``，连着跑约 20 秒 tick；
3. 打印每一句"本应说出"的日志，并核对 battle_start / you_killed / battle_end 都覆盖到。

注意：这里是**连续**跑 tick（占空比 100%）。生产里宿主在 tick 之间还会
``stop_event.wait(seconds)``，占空比只有约 50%——那 50% 的空档由数据端的
"events 滑动窗口"补上，不靠这个插件。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
DEFAULT_FAKE_MOD = Path("fake_mod.py")

MARKERS = {
    "battle_start": "开打了",
    "you_killed": "击毁一台",
    "battle_end": "这一局结束了",
}


def _load_sdk_stub():
    """函数内导入，避免模块级 E402（``ruff check --ignore-noqa`` 不认 noqa）。"""
    if str(_TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(_TESTS_DIR))
    import sdk_stub

    return sdk_stub


async def _drive(plugin, seconds: float) -> tuple[int, int]:
    """连着调 tick 直到时间到；返回 (tick 数, 采样帧数)。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    ticks = 0
    reads = 0
    while loop.time() < deadline:
        result = await plugin.wot_poll()
        ticks += 1
        reads += int(result.value.get("reads", 0))
    return ticks, reads


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover - 非交互环境
            pass

    parser = argparse.ArgumentParser(description="neko_wot x fake_mod 冒烟")
    parser.add_argument("--fake-mod", default=str(DEFAULT_FAKE_MOD))
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--kills", type=int, default=1)
    args = parser.parse_args(argv)

    fake_mod = Path(args.fake_mod)
    if not fake_mod.is_file():
        print(f"[smoke] 找不到 fake_mod: {fake_mod}", file=sys.stderr)
        return 2

    sdk_stub = _load_sdk_stub()
    print(f"[smoke] SDK 后端: {sdk_stub.sdk_backend()}")
    module = sdk_stub.load_plugin_module()

    root = Path(tempfile.mkdtemp(prefix="neko_wot_smoke_"))
    state_path = root / "state.json"
    fake = subprocess.Popen(
        [sys.executable, str(fake_mod), "--root", str(root), "--kills", str(args.kills)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
    )

    host = sdk_stub.FakeHostCtx(
        {
            "dry_run": True,
            "state_path": str(state_path),
            "poll_interval_s": 0.25,
            "stale_seconds": 5.0,
            "min_gap_s": 0.5,
        }
    )
    plugin = module.NekoWotPlugin(host)

    try:
        time.sleep(0.5)  # 让 fake_mod 先落下第一帧
        asyncio.run(plugin.startup())
        ticks, reads = asyncio.run(_drive(plugin, args.seconds))
    finally:
        try:
            output = fake.communicate(timeout=20)[0] or ""
        except subprocess.TimeoutExpired:
            fake.kill()
            output = fake.communicate()[0] or ""
        asyncio.run(plugin.shutdown())

    spoken = [record for record in host.logger.records if "本应说出" in record]
    emitted = output.count("[event]")

    print("\n===== fake_mod 侧 =====")
    print(output.rstrip())
    print("\n===== 插件侧（dry-run 日志）=====")
    for line in spoken:
        print(line)
    print("\n===== 汇总 =====")
    print(f"ticks={ticks} reads={reads} 事件={emitted} 说出来={len(spoken)} 真推送={len(host.pushed)}")
    covered = {name for name, marker in MARKERS.items() if any(marker in line for line in spoken)}
    print(f"覆盖: {sorted(covered)}")

    problems: list[str] = []
    if len(spoken) < 3:
        problems.append(f"日志只有 {len(spoken)} 行（要求 >= 3）")
    missing = sorted(set(MARKERS) - covered)
    if missing:
        problems.append(f"缺少事件类型: {missing}")
    if host.pushed:
        problems.append(f"dry_run 下居然真推送了 {len(host.pushed)} 次")

    if problems:
        print("FAIL: " + "; ".join(problems))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
