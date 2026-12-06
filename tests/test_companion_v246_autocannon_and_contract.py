"""v2.46：机炮发数修正 + 「只报总伤害」+ 两项冷却 + verbatim 契约加固 + 残血中性台词。

背景（2026-11-15 实测，本文件据此逐条钉死）：

1. 机关炮一梭只回调**一次** ``onVehicleShot`` → ``you_fired`` 恒 1~2 条，而同窗口
   ``clip_now`` 从 64 掉到 3。出口 ``fired=1 / hit=25`` 违反 ``穿 ⊆ 中 ⊆ 发``，
   12 条 fire-sequence close **全部被 ``bad_count_invariant`` 丢掉**。
2. 机关炮整梭报三层计数没有意义 → 只报「一梭糊了 N。」（N = total damage）。
3. ``shell_swap`` 需要 20 秒专属冷却；``team_numbers`` 需要 15 秒同类冷却。
4. verbatim 契约补反面清单，发送路径再加一道硬收口。
5. ``hp_critical`` 改中性句；全表不许出现「回血 / 掩体」。

| 闸 | 用例 |
|---|---|
| a) ``you_fired=1`` + clip 掉 40 → ``fired=40``，整梭正常出口 | ``test_a_clip_drop_fixes_fired_and_the_burst_speaks`` |
| b) clip 回升（重装）→ 新段，重新计数不受上一段参照值影响 | ``test_b_clip_refill_starts_a_new_segment`` |
| c) 机炮车只出「一梭糊了 N。」；非机炮车原话术不变 | ``test_c_autocannon_reports_only_total_others_are_unchanged`` |
| d) ``shell_swap`` 20s / ``team_numbers`` 15s 内的第二次被压 | ``test_d_shell_swap_and_team_numbers_cooldowns`` |
| e) 全表无「回血 / 掩体」；``hp_critical`` 中性 | ``test_e_phrases_are_neutral_and_have_no_recovery_hints`` |
| f) verbatim：追加内容在发送路径被裁掉 | ``test_f_verbatim_contract_strips_appended_text`` |

⛔ 时钟一律由用例显式喂（仓库 ``tests/clock_guard.py`` 禁止替换 stdlib 时钟）。
"""

from __future__ import annotations

import json

import sdk_stub

_pkg = sdk_stub.load_plugin_module()
arbiter_mod = _pkg.arbiter
phrases_mod = _pkg.phrases
settings_mod = _pkg.settings
state_reader = _pkg.state_reader

ARENA = "arena-v246"
# 真表：Vz.71 Tesak = 64 发 / 0.05s（22 台机炮之一）；45t = 4 发弹鼓 / 4.0s（非机炮）
TESAK = "czech:Cz34_Vz_71_Tesak"
CAR45T = "italy:It20_Carro_Combattimento_45t"
# 自造车型：判据/冷却用例用可预测的窗口参数
AUTO = "test:Auto246"        # 64 发 / 0.05s → 机炮
MID = "test:Mid246"          # 19 发 / 0.5s  → 不是机炮（容量 <20 且短装填 >0.2）
TABLE = {
    AUTO: {"short_reload_s": 0.05, "clip_capacity": 64, "drum": False},
    MID: {"short_reload_s": 0.5, "clip_capacity": 19, "drum": False},
}
TEXT_SWAP = "换弹种，重新装。"


def _frame(seq, events=(), *, vehicle=None, alive=True, mode="battle", gun=None, team=None):
    me = {"health_ratio": 0.9, "alive": alive}
    if vehicle is not None:
        me["vehicle"] = vehicle
    if gun is not None:
        me["gun"] = gun
    return state_reader.Frame(
        status=state_reader.STATUS_OK,
        schema=1,
        seq=seq,
        ts=1000.0,
        mode=mode,
        arena_id=ARENA,
        me=me,
        team=team or {},
        arena=None,
        result=None,
        mode_kind="standard",
        events=tuple(events),
    )


def _gun(
    clip_now,
    *,
    clip_size=64,
    autoreloader=False,
    reloading=False,
    shell="AP",
    clip_eta=None,
):
    gun = {
        "shell_type": shell,
        "clip_now": clip_now,
        "clip_size": clip_size,
        "autoreloader": autoreloader,
        "reloading": reloading,
    }
    if clip_eta is not None:
        gun["clip_eta"] = clip_eta
    return gun


class _Drive:
    """帧 seq / 事件 seq 各自递增；事件 seq 必须全局单调（否则 arbiter 判数据端重启）。"""

    def __init__(self, vehicle=None, table=None, **kwargs) -> None:
        self.vehicle = vehicle
        self.log = sdk_stub.RecordingLogger("neko_wot.tests.v246")
        kwargs.setdefault("min_gap_s", 0.0)
        if table is not None:
            kwargs.setdefault("vehicle_clip_params", table)
        self.arb = arbiter_mod.Arbiter(logger=self.log, **kwargs)
        self.frame_seq = 0
        self.event_seq = 0
        self.fire_idx = 0
        self.said: list[str | None] = []

    def _next(self) -> int:
        self.event_seq += 1
        return self.event_seq

    def _event(self, event_id, payload=None):
        return {"seq": self._next(), "id": event_id, "ts": 1000.0, "payload": payload or {}}

    def fired(self):
        """一条 ``you_fired``（机关炮一梭只来一条，这里照写端原样）。"""
        self.fire_idx += 1
        return self._event("you_fired", {"fire_idx": self.fire_idx, "gun": 1})

    def shot(self, victim, dmg):
        """一条 ``you_shot``：``dmg == 0`` = 命中未穿，``dmg > 0`` = 穿。"""
        return self._event("you_shot", {"victim_id": victim, "dmg": dmg})

    def step(self, now, events=(), *, vehicle=None, gun=None, team=None):
        self.frame_seq += 1
        text = self.arb.observe(
            _frame(
                self.frame_seq,
                events,
                vehicle=vehicle or self.vehicle,
                gun=gun,
                team=team,
            ),
            now,
        )
        self.said.append(text)
        return text

    def speak(self) -> list[str]:
        return [text for text in self.said if text]

    def lines(self) -> list[str]:
        return [record.split(": ", 1)[1] if ": " in record else record for record in self.log.records]

    def closes(self) -> list[str]:
        return [line for line in self.lines() if line.startswith("fire seq close")]

    def drops(self, event_id: str, reason: str) -> list[str]:
        return [
            line
            for line in self.lines()
            if line.startswith(f"drop {event_id}") and reason in line
        ]


# ==================================================== a) clip 掉 40 发 → fired=40
def test_a_clip_drop_fixes_fired_and_the_burst_speaks():
    """``you_fired=1`` 但 ``clip 64→24``（掉 40 发）→ 出口 ``fired=40``，整梭照常播。

    这就是昨天 12 条 ``bad_count_invariant`` 的复现：旧口径出口 ``fired=1 / hit=2``，
    ``hit > fired`` 直接不播。现在发数由弹夹递减段补齐，闸保留、但只拦真正的乱序数据。
    """
    d = _Drive(AUTO, TABLE)
    assert d.step(0.0, gun=_gun(64)) is None                      # 基线：只对齐弹夹
    assert d.step(0.1, [d.fired()], gun=_gun(64)) is None          # 开梭（ref=64）
    assert d.step(0.2, gun=_gun(24)) is None                       # 掉 40 发 → fired=40
    assert d.step(0.3, [d.shot(901, 300)], gun=_gun(24)) is None
    assert d.step(0.4, [d.shot(901, 200)], gun=_gun(24)) is None
    # deadline = 0.1 + 0.05 + 0.6 = 0.75s（idle 那一项最短）；但 v2.54 闸 C：
    # 0.2s 那一帧真掉弹（64→24）→ 收口被 hold 到 0.2 + CLIP_DROP_HOLD_S(1.8) = 2.0s
    said = d.step(2.0, gun=_gun(24))

    assert said == "一梭糊了 500。", said
    assert d.speak() == [said]
    closes = d.closes()
    assert len(closes) == 1, closes
    assert "fired=40" in closes[0], closes[0]
    assert "hit=2" in closes[0] and "pen=2" in closes[0] and "total=500" in closes[0], closes[0]
    # 旧的 ``bad_count_invariant`` 一行都不许再出现
    assert d.drops("you_shot", "bad_count_invariant") == [], d.lines()

    # 反向锚点：同一组计数如果还按"fired=1"出口，不变量闸仍然会拦（闸没被删掉）
    legacy = {"fired": 1, "hit": 2, "pen": 2, "total": 500, "fire_burst": True, "autocannon": True}
    assert d.arb._render_fire_burst(dict(legacy)) is None
    assert d.arb._no_text_reason({"id": "you_shot", "payload": legacy}, "you_shot") == (
        "bad_count_invariant(fired=1 hit=2 pen=2 total=500)"
    )


def test_a2_autocannon_big_clip_is_not_capped_by_fire_max_shots():
    """Ares 350 发那种弹夹：``fired`` 超过 ``FIRE_MAX_SHOTS`` 也照播（机炮只报总伤害）。"""
    payload = {"fired": 160, "hit": 40, "pen": 10, "total": 9000, "fire_burst": True, "autocannon": True}
    d = _Drive(AUTO, TABLE)
    assert d.arb._render_fire_burst(dict(payload)) == "一梭糊了 9000。"
    # 非机炮的同样数字仍受 64 上限保护（防脏数据，口径不变）
    normal = dict(payload, autocannon=False)
    assert d.arb._render_fire_burst(normal) is None


# ==================================================== b) clip 回升 → 新段
def test_b_clip_refill_starts_a_new_segment():
    """``clip`` 回升（重装/补弹）= 新段：参照值抬回去，新段的差值**不含**上一段。

    没有这条重置的话，重装后 ``64→60`` 相对旧参照 24 会被判成"回升"，一发都不记 ——
    正是"重装之后发数永远少一截"的隐形坑。
    """
    params = arbiter_mod.VehicleClipParams(key=MID, short_reload_s=0.5, clip_capacity=19)
    sequence = arbiter_mod.FireSequence(params, 0.0, drum=False, margin_s=0.6, max_s=10.0)
    assert sequence.add_fired(0.0, margin_s=0.6, max_s=10.0) is True
    sequence.note_clip(19)                       # 建参照
    sequence.note_clip(9)                        # 第一段掉 10 发
    assert sequence.clip_fired == 10
    assert sequence.fired_effective == 10        # max(you_fired=1, 10) = 10
    sequence.note_clip(19)                       # 重装 → 新段，参照抬回 19
    assert sequence.clip_fired == 10, "回升不清零已打出去的发数"
    sequence.note_clip(15)                       # 新段自己掉 4 发
    assert sequence.clip_fired == 14, "新段的差值必须从新参照算（4），不能被旧参照吃掉"
    assert sequence.fired_effective == 14

    # 端到端：同一条链要真的落到出口日志上
    d = _Drive(MID, TABLE)
    assert d.step(0.0, gun=_gun(19, clip_size=19)) is None
    assert d.step(0.1, [d.fired()], gun=_gun(19, clip_size=19)) is None
    assert d.step(0.2, gun=_gun(9, clip_size=19)) is None
    assert d.step(0.3, gun=_gun(19, clip_size=19)) is None          # 重装
    assert d.step(0.4, gun=_gun(15, clip_size=19)) is None          # 新段掉 4
    assert d.step(0.5, [d.shot(902, 400)], gun=_gun(15, clip_size=19)) is None
    # deadline = 0.1 + 0.5 + 1.1 = 1.7s；v2.54 闸 C：0.4s 那一帧真掉弹（19→15）→
    # hold = 0.4 + max(0.5 + 1.1, 1.8) = 2.2s → 2.25s 才收口
    assert d.step(2.25, gun=_gun(15, clip_size=19)) is not None
    closes = d.closes()
    assert len(closes) == 1 and "fired=14" in closes[0], closes


# ==================================================== c) 机炮只报总伤害
def test_c_autocannon_reports_only_total_others_are_unchanged():
    """机炮车（真表 Vz.71 Tesak）→ 只有「一梭糊了 N。」；非机炮车（真表 45t）原话术。

    两辆车都走**出厂参数表**（不注入测试表），这条同时是"22 / 205 的判据真的接上了"的
    接线闸。机炮句里不许出现发数/中/穿/伤害以外的任何计数。
    """
    tesak = _Drive(TESAK)
    assert tesak.step(0.0, gun=_gun(64)) is None
    assert tesak.step(0.1, [tesak.fired()], gun=_gun(64)) is None
    assert tesak.step(0.2, gun=_gun(24)) is None
    assert tesak.step(0.3, [tesak.shot(911, 300)], gun=_gun(24)) is None
    assert tesak.step(0.4, [tesak.shot(911, 200)], gun=_gun(24)) is None
    # idle = 0.1 + max(0.05 + 0.6, 1.0×2.0(aim) + 0.6) = 2.7s
    text = tesak.step(2.8, gun=_gun(24))
    assert text == "一梭糊了 500。", text
    assert "发" not in text and "中" not in text and "穿" not in text, text

    # 非机炮：4 发弹鼓 / 4.0s → 原话术一个字都不动（二穿二，600。）
    car45 = _Drive(CAR45T)
    assert car45.step(0.0, [car45.fired()]) is None
    assert car45.step(0.1, [car45.shot(912, 300)]) is None
    assert car45.step(1.0, [car45.fired()]) is None
    assert car45.step(1.1, [car45.shot(912, 300)]) is None
    # idle = 1.0 + max(4.0 + 0.9, 1.0×3.0(aim) + 0.6) = 5.9s
    assert car45.step(6.0) == "二穿二，600。"
    assert not car45.drops("you_shot", "autocannon_no_damage"), car45.lines()

    # 表里查不到的车 → 保守走原话术（不许凭"看起来像"就换成机炮句）。
    # 参数缺失时容量按 me.gun.clip_size 兜底（4 发），短装填 1.0s → 仍不是机炮。
    unknown = _Drive("test:NoSuchCar246", TABLE)
    assert unknown.step(0.0, gun=_gun(4, clip_size=4)) is None
    assert unknown.step(0.1, [unknown.fired()], gun=_gun(4, clip_size=4)) is None
    assert unknown.step(0.2, [unknown.shot(913, 300)], gun=_gun(4, clip_size=4)) is None
    assert unknown.step(1.0, [unknown.fired()], gun=_gun(4, clip_size=4)) is None
    assert unknown.step(1.1, [unknown.shot(913, 300)], gun=_gun(4, clip_size=4)) is None
    # idle = 1.0 + 1.0 + 1.1 = 3.1s
    assert unknown.step(3.2, gun=_gun(4, clip_size=4)) == "二穿二，600。"

    # 判据本身：fallback 伪参数（表里查不到）**永远不是机炮**，哪怕运行时弹夹 64 发
    fallback = arbiter_mod.VehicleClipParams(
        key="test:NoSuchCar246", short_reload_s=0.05, clip_capacity=64, source="fallback"
    )
    assert arbiter_mod.is_autocannon(fallback) is False
    known = arbiter_mod.VehicleClipParams(key=TESAK, short_reload_s=0.05, clip_capacity=64)
    assert arbiter_mod.is_autocannon(known) is True
    assert arbiter_mod.is_autocannon(None) is False


# ==================================================== d) 两项冷却
def test_d_shell_swap_and_team_numbers_cooldowns():
    """``shell_swap`` 20 秒内第二次被压；``team_numbers`` 15 秒内第二次被压。"""
    assert arbiter_mod.SHELL_SWAP_COOLDOWN_S == 20.0
    assert arbiter_mod.DERIVED_COOLDOWN_S["team_numbers"] == 15.0

    # ---- shell_swap（rank 最高，共用 10 秒冷却拦不住它 → 必须有自己的 20 秒窗）----
    swap = _Drive()
    assert swap.step(0.0, gun=_gun(2, clip_size=3, shell="AP")) is None
    assert swap.step(1.0, gun=_gun(2, clip_size=3, shell="HEAT", reloading=True)) == TEXT_SWAP
    assert swap.step(12.0, gun=_gun(2, clip_size=3, shell="AP", reloading=True)) is None
    blocked = swap.drops("reload_detail", "reload_detail_cooldown")
    assert len(blocked) == 1 and "last=shell_swap" in blocked[0], swap.lines()
    # 20 秒窗之外照说（同局不设次数上限）
    assert swap.step(22.0, gun=_gun(2, clip_size=3, shell="HEAT", reloading=True)) == TEXT_SWAP

    # ---- team_numbers：15 秒内换档被同类冷却压掉，冷却过后照说 ----
    numbers = _Drive()
    team = {
        "ally_alive": 15,
        "ally_total": 15,
        "enemy_alive": 15,
        "enemy_total": 15,
        "enemy_total_known": True,
    }
    assert numbers.step(0.0, team=team) is None                       # 只建基线
    assert numbers.step(10.0, team=dict(team, enemy_alive=14)) == "多 1 个，压上去。"
    # 4 秒后换档：过了 3 秒防抖、候选真的产出了，但撞上 15 秒同类冷却 → 压掉
    assert numbers.step(14.0, team=dict(team, enemy_alive=12)) is None
    blocked = numbers.drops("team_numbers", "type_cooldown")
    assert len(blocked) == 1, numbers.lines()
    assert numbers.step(26.0, team=dict(team, enemy_alive=14)) == "多 1 个，压上去。"


# ==================================================== e) 话术中性
def test_e_phrases_are_neutral_and_have_no_recovery_hints():
    """``phrases.json`` 全表无「回血 / 掩体」；``hp_critical`` 是模式无关的中性句。"""
    shipped = json.loads((sdk_stub.PLUGIN_DIR / "data" / "phrases.json").read_text(encoding="utf-8"))
    sources = {"shipped": shipped["events"], "builtin": phrases_mod.DEFAULT_PHRASES}
    offenders = [
        (source, event_id, tier, line)
        for source, events in sources.items()
        for event_id, tiers in events.items()
        for tier, lines in tiers.items()
        for line in lines
        if "回血" in line or "掩体" in line
    ]
    assert offenders == [], f"话术表还有回血/掩体暗示：{offenders}"

    expected = "血不多了，{MASTER_NAME}，小心点。"
    assert phrases_mod.PHRASE_BOOK.lines("hp_critical") == (expected,)
    assert shipped["events"]["hp_critical"]["default"] == [expected]
    for banned in ("回血", "掩体", "躲", "收着", "顶住"):
        assert banned not in expected, banned


# ==================================================== f) verbatim 契约
def _section() -> dict:
    return {
        "dry_run": False,
        "state_path": "unused.json",
        "poll_interval_s": 0.05,
        "stale_seconds": 5.0,
        "min_gap_s": 0.0,
    }


def test_f_verbatim_contract_strips_appended_text(make_plugin):
    """契约带反面清单；发送路径把追加的建议/动作提示/"记得…"/打气**裁掉**。

    选的是"裁掉 + 拦下"里**最强且可行**的一种：宿主 LLM 的输出根本不回到插件进程，
    所以拦不到生成端；能做的两件事都做了 ——
      ① ``REPLY_CONTRACT`` 把反面清单写进 metadata（让宿主别扩写）；
      ② 发送路径按审过的原句收口（追加→裁掉、包裹→剥掉、改写→整句拦下）。
    """
    contract = _pkg.REPLY_CONTRACT
    for banned in ("建议", "动作提示", "记得", "加油打气"):
        assert banned in contract, (banned, contract)

    approved = "打了 420。"
    appended = approved + "记得绕侧翼，加油！"
    assert _pkg.verbatim_violation(approved, appended) == "appended"
    assert _pkg.enforce_verbatim(approved, appended) == approved
    assert _pkg.enforce_verbatim(approved, "建议先躲一下。" + approved) == approved
    assert _pkg.enforce_verbatim(approved, "这炮真漂亮！") == approved
    assert _pkg.enforce_verbatim(approved, None) == approved
    assert _pkg.enforce_verbatim(approved, approved) == approved

    plugin, host = make_plugin(_section())
    plugin._settings = settings_mod.parse_settings(_section())
    plugin._speak(plugin._settings, appended, level="warning", event_id="you_shot", approved=approved)

    assert len(host.pushed) == 1, host.pushed
    pushed = host.pushed[0]
    assert pushed["parts"] == [{"type": "text", "text": approved}], pushed["parts"]
    assert pushed["metadata"]["plugin_recommended_reply"] == approved
    assert pushed["metadata"]["reply_contract"] == contract
    assert any("verbatim 收口" in record for record in host.logger.records), host.logger.records
