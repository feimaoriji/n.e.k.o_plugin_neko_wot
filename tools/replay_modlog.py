# -*- coding: utf-8 -*-
"""离线回放：把 mod.log 里的真实事件流灌进 Arbiter，看插件"会说什么"。

为什么要有它（2026-10-28）：
    游戏侧数据已经真机验过（三次重生零误报），但读端（neko_wot 插件）还只能靠
    "开局打一局看日志"来验 —— 慢、且一次性。这个工具把 mod.log 当成录像带，
    用真实时间戳驱动 ``Arbiter.observe(frame, now)``，**不用开游戏、不用启动 N.E.K.O**
    就能验证：去重、冷却、排队、话术、合规（禁词）。

用法：
    python tools/replay_modlog.py                     # 默认读 %LOCALAPPDATA%\\WoT_Copilot\\mod.log
    python tools/replay_modlog.py --log D:\\path\\mod.log --tail-events 200
    python tools/replay_modlog.py --dupe 3            # 每帧重复喂 3 次（模拟同帧被多次采到）

只读：不写任何文件，不改 mod.log。
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.abspath(os.path.join(_HERE, "..", "..", "..", ".."))  # -> repository root
_TESTS = os.path.join(_HERE, "..", "tests")


def _bootstrap_plugin_imports():
    """引导 sys.path + 装桩 + 按包全名导入，全部收进函数里。

    为什么不写在模块级：CI 用的 ``ruff check --ignore-noqa`` 会把 import 之后的
    模块级语句算成 E402，而 ``# noqa`` 在那个命令里**是失效的**（``tests/conftest.py``
    先踩过同一个坑，用的是同一套写法；2026-11-01 打包闸因此红过一次）。
    """
    if _REPO not in sys.path:
        sys.path.insert(0, _REPO)
    if _TESTS not in sys.path:
        sys.path.insert(0, _TESTS)

    # 插件包一 import 就会拉宿主 SDK（需要 msgpack/ormsgpack 等真依赖）。
    # 单元测试用的是 tests/sdk_stub.py 的极薄桩，这里沿用同一套做法：
    # 先在 sys.path 里放好 tests 目录并装载 sdk_stub，再按包全名导入。
    import sdk_stub

    # 必须显式调一次：sdk_stub 是"惰性"的，只有 sdk_backend() 被调用时才去探测/安装桩。
    sdk_stub.sdk_backend()

    # arbiter.py 用的是包内相对 import（`from .state_reader import ...`），
    # 所以只能按包全名导入，不能把插件目录直接塞进 sys.path。
    from plugin.plugins.neko_wot.arbiter import Arbiter
    from plugin.plugins.neko_wot.state_reader import Frame

    return Arbiter, Frame


Arbiter, Frame = _bootstrap_plugin_imports()

LINE_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] \[(\w+)\] event (\w+) (\{.*\})\s*$"
)

# 事件 -> 回放时这一帧的 mode（只影响排障打印，不参与判断）
_MODE_HINT = {
    "battle_start": "battle",
    "you_damaged": "battle",
    "you_killed": "battle",
    "on_fire": "battle",
    "fire_out": "battle",
    "module_damaged": "battle",
    "crew_dead": "battle",
    "ammo_low": "battle",
    "you_died": "dead",
    "you_respawned": "battle",
    "battle_end": "garage",
}


def default_log_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or ""
    return os.path.join(base, "WoT_Copilot", "mod.log")


def parse_events(path: str) -> list[tuple[float, str, dict]]:
    """-> [(epoch, event_id, payload)]，按日志顺序。坏行直接跳过。"""
    out: list[tuple[float, str, dict]] = []
    with open(path, "rb") as handle:
        raw = handle.read().decode("utf-8", "replace")
    for line in raw.splitlines():
        match = LINE_RE.match(line.strip())
        if not match:
            continue
        stamp, _level, event_id, payload_text = match.groups()
        try:
            payload = ast.literal_eval(payload_text)
        except (ValueError, SyntaxError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        try:
            epoch = time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        out.append((epoch, event_id, payload))
    return out


def build_frames(events: list[tuple[float, str, dict]], start_seq: int = 0):
    """一条事件 = 一帧（mod 每写一条事件就会刷新一次 state.json）。"""
    frames = []
    arena_no = 0
    for offset, (epoch, event_id, payload) in enumerate(events):
        if event_id == "battle_start":
            arena_no += 1
        frames.append(
            Frame(
                status="ok",
                schema=1,
                seq=start_seq + offset,
                ts=epoch,
                mode=_MODE_HINT.get(event_id, "battle"),
                arena_id=f"replay-{arena_no or 1}",
                game_version="replay",
                player_id=None,
                me={"vehicle": payload.get("vehicle")} if event_id == "battle_start" else None,
                team=None,
                result=payload if event_id == "battle_end" else None,
                events=(
                    {
                        "id": event_id,
                        "payload": payload,
                        "seq": start_seq + offset,
                        "ts": epoch,
                    },
                ),
            )
        )
    return frames


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 mod.log 当录像带回放进 Arbiter（只读）")
    parser.add_argument("--log", default=default_log_path(), help="mod.log 路径")
    parser.add_argument("--tail-events", type=int, default=0, help="只回放最后 N 条事件（0=全部）")
    parser.add_argument("--dupe", type=int, default=2, help="每帧重复喂几次（验证去重，默认 2）")
    parser.add_argument("--min-gap", type=float, default=8.0, help="覆盖全局最小间隔秒数")
    args = parser.parse_args(argv)

    if not os.path.isfile(args.log):
        print(f"[FAIL] 找不到日志：{args.log}")
        return 2

    events = parse_events(args.log)
    if not events:
        print(f"[FAIL] 日志里没有 event 行：{args.log}")
        return 2
    if args.tail_events > 0:
        events = events[-args.tail_events :]

    arbiter = Arbiter(min_gap_s=args.min_gap)
    frames = build_frames(events)

    said = 0
    print(f"{'时间':<8} {'事件':<14} {'delta/关键':<12} 说话/闭嘴")
    print("-" * 78)
    for frame in frames:
        text = None
        for extra in range(max(1, args.dupe)):
            now = float(frame.ts or 0.0) + extra * 0.001  # 同一帧重复读，时间来一点点
            got = arbiter.observe(frame, now)
            if got is not None and text is None:
                text = got
            elif got is not None and text is not None:
                print("  !! 同一帧说了两遍（去重失效）：", got)
        event = frame.events[0]
        key = ""
        payload = event.get("payload") or {}
        for name in ("delta", "ratio_after", "deaths", "respawns", "lives", "total"):
            if name in payload:
                key += f"{name}={payload[name]} "
        stamp = time.strftime("%H:%M:%S", time.localtime(frame.ts or 0))
        if text:
            said += 1
            print(f"{stamp:<8} {event['id']:<14} {key.strip():<12} 🗣  {text}")
        else:
            print(f"{stamp:<8} {event['id']:<14} {key.strip():<12} ·")

    counts: dict[str, int] = {}
    for _, event_id, _payload in events:
        counts[event_id] = counts.get(event_id, 0) + 1
    print("-" * 78)
    print("事件合计:", ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print(f"回放 {len(events)} 条事件 → 插件会开口 {said} 次（min_gap={args.min_gap}s, dupe={args.dupe}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
