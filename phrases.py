"""话术表（v2.8 / US-006）：所有台词从 ``phrases.json`` 读，代码只留"挑哪一句"。

三层结构：

1. :data:`DEFAULT_PHRASES` —— **内置默认表**。它是"插件单独拷走/文件丢了/JSON 被
   改成半截"时的兜底，内容与仓库里的 ``data/phrases.json`` **逐字相同**（
   ``tests/test_phrases_table.py`` 用一条用例锁死这个相等关系）。
2. :class:`PhraseBook` —— 读盘、校验、热更新、按 ``event_id / tier`` 取句。
   读不到或结构不对时**退化为内置默认表并告警，绝不抛异常**（规矩同 ``settings.py``：
   配置是用户手写的，什么脏值都可能有）。
3. :func:`render_line` —— 只填**认识的**占位符，其余原样保留。

## 占位符为什么"未知就原样保留"

* ``{MASTER_NAME}`` 是**宿主**在注入边界展开的（见 ``arbiter`` 模块 docstring 与
  ``docs/OUTPUT_CHANNEL.md``），本插件一个字都不能替换它 —— 在渲染这一层，
  "宿主的占位符"和"用户打错的名字"是**分不开的**；
* 所以两种选择里只能选"原样保留"：``str.format`` 式的 ``KeyError`` 会让这一帧
  整句消失（甚至抛进 tick），而"原样保留"最坏只是把那串花括号显示出来，可读、
  可排障、不影响别的话术；
* 副作用是**不支持 format spec**（``{kills:>3}`` 不会被替换）—— 话术是给人听/
  看的短句，用不上对齐/补零；真要用就自己算好再塞进来。

## 分档（tier）

``events[event_id][tier] = [句子, 句子, ...]``。``tier`` 是**同一事件的不同情形**
（例如 ``you_hit`` 的 ``blocked`` / ``no_yaw`` / ``sector``）；同一个 tier 里放多句
就是**变体**，由 ``Arbiter`` 用"局内已说次数"或"event.seq"当种子取
``lines[seed % len(lines)]`` —— 同输入同输出，可测、不随机。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Mapping

LOGGER = logging.getLogger("neko_wot.phrases")

PHRASES_FILENAME = "phrases.json"
# 话术表放在插件包的 ``data/`` 子目录里（v2.8.1 起，发布包/市场包都带着它）：
# ``plugin/plugins/neko_wot/data/phrases.json``。
# 路径**一律由 ``__file__`` 推出来**，不读环境变量、不依赖进程 CWD —— 插件被宿主
# 从任意工作目录加载时，`os.getcwd()` 与插件目录通常毫无关系。
DATA_DIRNAME = "data"
PLUGIN_DIR = Path(__file__).resolve().parent
PHRASES_PATH = PLUGIN_DIR / DATA_DIRNAME / PHRASES_FILENAME
TABLE_VERSION = 1

# ----------------------------------------------------------------- 内置默认表
# ⚠️ 改这里的任何一句都等于**改话术**：必须同时改 ``phrases.json``，并重新生成
# ``tests/fixtures/phrases_render_v27.json`` 之外的"新快照"（话术变更是有意的产品
# 动作，要走版本号 + README 版本记录，不能顺手改）。
DEFAULT_PHRASES: dict[str, dict[str, tuple[str, ...]]] = {
    "battle_start": {
        "with_vehicle": ("开打了！{MASTER_NAME}，{vehicle} 上场，稳住。",),
        "default": ("开打了！{MASTER_NAME}，稳住。",),
        # ---- v2.19 / C7：开场人格化（有可信账本时**替换**上面那句，不额外加句）----
        # 都不许是问句（会打断操作），也不许出现“今天状态不错吧？”这类要回答的话。
        "day": ("今天第 {today} 局了。",),
        # v2.61：**今天这台车第几次** —— 原句「今天第 {today} 局，{vehicle} 又上了。」
        # 在真机 2026-11-22 17:32 说错了（今天头一回开犀牛却说"又"）："又"没有数据支撑。
        #   * `day_vehicle_first` —— 今天头一回开这台车（`today_vehicle == 0`）；
        #   * `day_vehicle`       —— 今天第 `{vehicle_times}` 次（含本局 = 已打完 + 1）。
        # ⚠️ 两个占位符都由 `_battle_start_context()` 算好；⛔ 账本不可用时两档都不许用
        # （调用方退回 `day`，一个字都不提次数）。
        "day_vehicle_first": ("今天第 {today} 局，头一回开 {vehicle}。",),
        "day_vehicle": ("今天第 {today} 局，{vehicle} 第 {vehicle_times} 次。",),
        "vehicle_average": ("这台车均伤 {avg}，今天第 {today} 局。",),
        "vehicle_battles": ("这台车 {battles} 局，今天第 {today} 局。",),
        # ---- v2.20 / P3：机制自述（me.mech 的固定 key；v2.21 起 25 类；C7 优先级更高）----
        "mech_twin_gun": ("双管车，记得能齐射。",),
        "mech_twin_gun_switch": ("双管车，两种打法都能切。",),
        "mech_rocket": ("火箭车，助推在。",),
        "mech_hydro": ("液气悬挂，车身能压。",),
        "mech_susp_auto": ("自动液压，车身自己压。",),
        "mech_wheeled": ("轮式车，跑得快。",),
        "mech_drum": ("弹鼓车，一梭子很猛。",),
        "mech_autoreload": ("弹会自己回来。",),
        "mech_auto_cannon": ("机关炮车，突突突。",),
        # ---- v2.21：XI 专属机制 16 类（key 与 mod ``vehicles_mech.json`` 逐字一致）----
        # 口径：一句中文口语、≤14 字、**零数字**（血量/穿深/系数一个都不许有）、
        # 不承诺效果（只提示怎么打）、不出现"必胜/无敌/稳了"这类绝对话、不说按键。
        # ⛔ 禁词同全局：``装填`` / ``位置`` 这些 ENEMY 组词一个都不能出现 ——
        # 所以「强制装填」「先找位置」改说"上弹""卡点"（``test_companion_v221`` 会扫）。
        "mech_eaf": ("外部供弹，一发一发来。",),
        "mech_mpcs": ("多包充能，压满再打。",),
        "mech_jet_boost": ("带助推，能抢一下先手。",),
        "mech_coax_rocket": ("副炮有火箭，补刀狠。",),
        "mech_forced_load": ("强制上弹，要等充能。",),
        "mech_propellant": ("推进器自己蓄，攒满再开。",),
        "mech_burst_charge": ("能蓄能连发，别急。",),
        "mech_charge_shot": ("能蓄力，憋满再打。",),
        # v2.69（#29.49）：这是 BZ-79 的「助推回充」，不是 CS-63 的涡轮 —— 原句把
        # 两套机制说串了。只改事实陈述，不夸张、不催打。
        "mech_nitro_charge": ("带助推，能自己回充。",),
        "mech_overheat": ("会过热，别一直扫。",),
        "mech_pillbox": ("三态碉堡，先卡好点。",),
        "mech_irst": ("能扫视野，别被先点亮。",),
        "mech_auto_siege": ("会自动切模式，注意车速。",),
        "mech_shell_switch": ("能换弹种，要盯。",),
        "mech_power_mode": ("有动力模式，别硬顶。",),
        "mech_wheeled_dash": ("轮式冲刺，追不上。",),
    },
    "you_killed": {
        # v1.30 / US-003：分级档（单杀 / 连杀 / 殉爆 / 烧穿）。
        # ``default`` 是"这一局第一个"，逐字未改（v2.7 起就是这句）。
        "default": ("击毁一台。{MASTER_NAME}，这一局第 {kills} 个。",),
        "streak": ("又干掉一台，第 {kills} 个！",),
        # 死因专属：只在 ``was_ammo`` / ``was_fire`` **确为 true** 时才说。
        # ⚠️ 本轮写端恒给 null（协议 #5.2），所以这两句暂时不会出现 —— 留着是为了
        # 等真机拿到来源时不用再动代码。
        "ammo": ("弹药架殉爆了，第 {kills} 个！",),
        "fire": ("烧穿了，第 {kills} 个！",),
    },
    "you_died": {
        "default": ("我被击毁了…{MASTER_NAME}，缓一下。",),
    },
    "you_respawned": {
        "default": ("又活了！{MASTER_NAME}，接着干。",),
    },
    "on_fire": {
        "default": ("着火了！{MASTER_NAME}，快处理。",),
    },
    "fire_out": {
        "default": ("火灭了，缓一口气。",),
    },
    "you_damaged": {
        # 低血俏皮话：**唯一**按 event.seq 轮换的话术（v2.0 起的行为），
        # 顺序就是轮换顺序 —— 调换顺序等于改台词。
        # ⚠️ 这四句是作者本人的主意（2026-11-07 当面确认）：**故意保留**，
        #    别当成 bug 去"修"成正经话、也别顺手删/换；要换台词先问他。
        "low_hp": (
            "就剩个方向盘了",
            "剩颗螺丝钉了",
            "只剩一副履带了",
            "剩个喇叭了",
        ),
        "low_hp_wrapped": ("血量见底了，{low_hp}。",),
        "big_hit": ("挨了一下狠的，还有{spoken}血。",),
        "plain_health": ("还有{spoken}血。",),
        "percent": ("掉血了，还剩 {percent}% 的血。",),
        "unknown": ("掉血了，注意点。",),
        # ---- v2.19 / C5：按 `delta / max_health` 分档（≥25% 重 / ≥50% critical）----
        # 两句都**不带任何数字**（短、不端着），也不评价战术；quiet 档只用 critical。
        "heavy": ("这一下不轻。",),
        "critical": ("这一下够呛。",),
        # 15 秒内 ≥3 下合并成这一句（不逐发喊）。它不计“重/轻”，只是一句陪。
        "swarm": ("连着挨了几下，稳住。",),
    },
    "you_assisted": {
        "big": ("这一波帮得狠，协助伤害攒到{spoken}了。",),
        "plain": ("协助伤害攒到{spoken}了。",),
    },
    # ---- v2.70：引信换弹（mod 新事件 ``you_fuze``：``{kind, value}``）----
    # 只有两个 kind，各一句（作者 2026-11-23 22:4x 定稿，**逐字照抄**）：
    #   * ``damage`` —— 换的是伤害引信，下一发更疼；
    #   * ``pen``    —— 换的是穿深引信，上一发没穿、这发加穿深。
    # ⛔ 表外 kind 一个字都不说（``arbiter._render_fuze`` 返回 None，只留一行 drop 日志）。
    # ⛔ 两句都**不带数字**（``value`` 原样整数、不解释单位，也不进任何一句台词）。
    # 密度 = 同类 15 秒冷却 + 每局 6 句封顶（见 ``arbiter/config_speech.py`` 的 ``FUZE_*``）。
    "you_fuze": {
        "damage": ("引信换了，下一发更疼。",),
        "pen": ("上一发没穿，这发加穿深。",),
    },
    # ---- v2.71：校炮系统（mod 新事件 ``you_shell_params``：``{from, to}``）----
    # 四个 subtype 各一句（作者 2026-11-28 02:1x 定稿，**逐字照抄**），按 ``to`` 分派：
    #   * ``straight_armor`` —— 打垂直装甲（常规弹）；
    #   * ``angled_armor``   —— 打倾斜装甲（校炮）；
    #   * ``screen``         —— 打带间隙装甲（校炮）；
    #   * ``noscreen``       —— 打不带间隙的（常规弹）。
    # ⛔ 表外 ``to`` 一个字都不说（``Arbiter._render_shell_params`` 返回 None）；
    # ⛔ ``from == to`` 也不说（状态没变，说了等于复读）。
    # ⛔ 两句都不带数字、不带 subtype 原文 —— 它们只决定说哪一句，不进台词。
    # 密度 = 同类 15 秒冷却 + 每局 6 句封顶（见 ``arbiter/config_speech.py`` 的 ``SHELL_PARAMS_*``）。
    "you_shell_params": {
        "straight_armor": ("切常规了，专打垂直装甲。",),
        "angled_armor": ("校炮了，专打倾斜装甲。",),
        "screen": ("校炮了，能啃间隙装甲。",),
        "noscreen": ("切常规了，打不带间隙的。",),
    },
    # ---- v2.72：红外搜索与跟踪系统就绪（mod 新事件 ``you_sight_ready``：空 payload ``{}``）----
    # 单句定稿（作者 2026-11-28 13:3x，**逐字照抄，不许改写**）：
    #   「红外搜索就绪，随时能开。」
    # ⛔ 与官方机制名对齐（官方名「红外搜索与跟踪系统」）—— 不许改写成"扫描"。
    # ⛔ **只播"就绪"**：不播开始扫描、不播结束/冷却（TTS 约 15 秒延迟，播"开始"时
    #    扫描可能已经结束 —— 作者拍板）。mod 只在这一系统进入可用态时发一条。
    # 密度 = 同类 5 秒冷却 + 每局 6 句封顶（见 ``arbiter/config_speech.py`` 的 ``SIGHT_READY_*``）。
    "you_sight_ready": {
        "default": ("红外搜索就绪，随时能开。",),
    },
    # ---- v2.33：我造成的伤害（mod v1.53 ``you_shot``，一梭子一句）----
    # 数据是写端每一发的**面值**（客户端 onVehicleHit arg1），由仲裁器按 victim 合并：
    #   * ``single`` —— 单发：``{dmg}`` = 这一发的伤害；
    #   * ``burst``  —— 一梭：``{n}`` = 这一梭**打中几发**（每发 ``you_shot`` 都是一次
    #     命中，含穿透；v2.45 起与整梭口径一致），``{total}`` = 合计伤害。
    # 口径（作者 2026-11-08 23:40）：**实时，不许累计** —— 所以没有"打到多少了"
    # 这种里程碑句；一梭一句，说完就清。零多余数字（只有伤害/发数）、不带敌方名字 /
    # 血量 / 弹种、不给建议；ENEMY / JARGON 两组禁词一个都没有。
    # v2.52：蓄力齐射 —— **独立事件 id**（不是 you_shot 的一个 tier）。
    # 判据：mod v1.62 的 you_fired.salvo=True（客户端 Vehicle.showShooting 的
    # currentGuns == -1；真机 2026-11-21 22:20:16 训练房 703工程 实证）。
    # 口径（作者 2026-11-21 拍板）：齐射命中 / 齐射空放**各一句**，空放也要播；
    # 短、口语、零数字、不喊口号。整梭三层计数（发/中/穿）对 salvo 不适用
    # （两管一起打只回一条 you_fired，中 > 发 天然成立）。
    # v2.57（作者 2026-11-22 拍板）：「打中没打穿」和「打穿」本来就是两种情况 →
    # 命中再拆两档，**齐射只穿一发**时另说一句「齐射2穿1。」，共四档：
    #   * ``pen_partial`` —— 只穿一发（**唯一带数字的一档**：与整梭 "5穿3" 同一种数字风格）；
    #   * ``pen``   —— 其余打穿情形；``hit`` —— 打中但零穿；``miss`` —— 空放。
    # 判据 = payload 的 fired / hit / pen（缺键按 0 处理，绝不因少字段而沉默）。
    # 蓄力型（mod v1.62）与模式切换型 twinGun（mod v1.64）都走同一条 you_salvo 路径，四档共用。
    "you_salvo": {
        "pen_partial": ("齐射{fired}穿{pen}。",),
        "pen": ("齐射，打穿了。",),
        "hit": ("齐射，打中了。",),
        "miss": ("齐射打空了。",),
    },
    "you_shot": {
        "single": ("打了 {dmg}。",),
        "burst": ("连中 {n} 发，打了 {total}。",),
        # ---- v2.36：开火序列（发 / 中 / 穿 三层，BURST_SPEECH.md #6）----
        # 三层语义（v2.43 起模板逐字写清；**v2.45 起「中」改成命中总数（含穿透）**）：
        #   ``{fired}`` = 这一梭**开了几发**；
        #   ``{hit}``   = **打中几发 —— 命中就算，打穿的也算中**
        #                 （= 命中未穿 ``dmg == 0`` + 击穿 ``dmg > 0``，由仲裁器求和后填进来）；
        #   ``{pen}``   = 命中的里面**打穿几发**；``total`` = 击穿伤害合计。
        # 三者是**层层包含**的：**发 ⊇ 中 ⊇ 穿**（``穿 <= 中 <= 发``）；"打飞" = 发 − 中。
        # ⛔ 别再把 ``{hit}`` 读成"只算没打穿的那几发"—— v2.44 及以前是那样，才会说出
        #    「五发二中三穿」这种自相矛盾的句子（作者 2026-11-15 21:3x：「计数口径必须改」）。
        # 模板里的数字一律由仲裁器转成**中文念法**再填，``{total}`` 是阿拉伯数字
        # （和 ``打了 1230。`` 同一口径）。
        # ⛔ 只陈述己方开火结果：不带敌方身份/血量/车型、不给建议、不用"你打空了"这种
        # 怪人的说法（P12：怪梭子，不怪人）。
        # ---- v2.40：我方命中未穿的独立键（主语不能串）----
        # 语义 = **我开炮打上去了、但没穿**（``you_shot`` 的 ``dmg == 0``）。v2.36 起这一档
        # 叫 ``single_hit``、文本「打上去没穿。」；v2.40 改名为 ``shot_blocked`` 并把主语
        # 摆明写成「他」，与受击侧 ``you_hit.blocked_plain``「没打穿你。」成对 —— 一个说
        # "没打穿他"（我方开火），一个说"没打穿你"（敌方打我）。⛔ 两边文本**互不借用**：
        # 我方路径取 ``blocked_plain`` 会立刻把主语说反（作者 2026-11-14 拍板）。
        # v2.43：单发命中未穿**不再播**（当时的决定），只在仲裁日志留
        # ``drop you_shot reason=single_hit_no_pen``。
        # v2.53：**重新启用**（作者 2026-11-22 拍板）—— 单管车 / 双管车的单发模式
        # 打一发没穿就说这句；只有**弹夹/弹鼓车在爆发期间**（本梭 ``clip_capacity >= 2``）
        # 静默，改留 ``reason=single_hit_no_pen_burst``（它们由整梭模板说话，逐发念是噪音）。
        # 文本一个字都没改，仍是「没打穿他。」。
        "shot_blocked": ("没打穿他。",),
        # ---- v2.69：副武器（`gun != 0`）没有 you_fired 时的降级句 ----
        # 五式4型副火箭是真机第一次抓到的结构缺口：主炮有开火序列，副武器没有，
        # `no_fire_seq` 会把整条 you_shot 静默丢掉。这里只做**单独一句**，带伤害数字；
        # ⛔ 不套整梭三层计数（副武器本来就不在主炮的梭里）。
        "coax_rocket": ("副炮打中 {dmg}。",),
        "coax_rocket_hit": ("副炮命中了。",),
        # 全穿（``pen == fired``）沿用社区说法「二穿二」「三穿三」—— 这两句是**冻结文本**，
        # 逐字节不许改（v2.43 任务硬约束）。
        "clip_pen": ("{fired}穿{pen}，{total}。",),
        # 有发没中（``pen < fired``，且没有任何"命中未穿"）→ 必须把"几发"写出来，
        # 否则「四穿三」会被听成"四发都穿了三发"还是"第四发不知道去哪了"。
        "clip_pen_missed": ("{fired}发{pen}穿，{total}。",),
        # 三层包含：``{fired}发{hit}中{pen}穿``（如「五发四中一穿，620。」= 开 5 发、
        # 4 发命中（其中 1 发击穿、3 发未穿）、1 发飞；``{hit}`` **已含穿透**）。
        # 旧模板「五中三穿一」的语序会把三层读混（v2.43 起改成现在这个写法）。
        "clip_hit_pen": ("{fired}发{hit}中{pen}穿，{total}。",),
        # 全中零穿：``{fired}发{hit}中零穿``（如「五发五中零穿」）—— 旧模板
        # 「二发中零穿」把"发数"念成了"命中数"（v2.43 实机 fired=2/hit=1 的口径 bug）。
        # v2.45：``{hit}`` 是命中总数；这一档穿数恒为 0，所以总数 == 未穿数，数值不变。
        "clip_hit_no_pen": ("{fired}发{hit}中零穿，全跳开了……",),
        # 空梭分级（P12）：第 1 次调侃、第 2 次换陪伴、第 3 次起闭嘴（`_empty_clip_count`）。
        "clip_empty_1": ("{fired}发全飞，这梭子白打了。",),
        "clip_empty_2": ("{fired}发又飞了，别急，下一梭还在。",),
        # ---- v2.46：小口径机关炮（一梭只回调一次 ``onVehicleShot``）整梭**只报总伤害** ----
        # 机关炮一梭 40~300 发，报「X发Y中Z穿」既没人听、又会和稀疏回调打架；玩家要的
        # 就是"这一梭糊了多少"。判据在 ``clip_params.is_autocannon``（静态表值），
        # ⛔ 表里查不到的车一律走上面的原话术（保守）。文案外置，改这句不用动代码。
        "clip_auto_total": ("一梭糊了 {total}。",),
        # ---- v2.55（作者 2026-11-22 01:5x）：**低效整梭**单独一档 ----
        # 现状：整梭话术是中性陈述，「五发四中一穿，320。」和「五发三中三穿，2250。」语气
        # 一模一样，听不出这梭打废了。判据在 ``_render_fire_burst``（纯整数）：
        #   击穿率低 ``hits >= 3 且 pens*3 <= hits`` ／ 兑现率低 ``fired >= 3 且 pens*4 <= fired``；
        #   命中算多（``hits*2 >= fired``）→ 跳弹型，否则 → 打飞型。
        # 每局共用 3 次额度（``CLIP_LOW_EFF_MAX_PER_BATTLE``），只在**说出口**时扣。
        "clip_low_pen": ("{fired}发{hit}中{pen}穿，{total}，全在跳。",),
        "clip_low_hit": ("{fired}发才中{hit}，{total}，这梭散了。",),
        # 机关炮整梭**全跳**（pens == 0 且 hits >= 3 且 fired >= 10）：现行实现一句都不说。
        "auto_all_ricochet": ("一梭全跳了。",),
    },
    "module_damaged": {
        "default": ("有模块被打坏了。",),
    },
    "crew_dead": {
        "default": ("车组有人阵亡了。",),
    },
    "ammo_low": {
        "with_total": ("弹药只剩 {total} 发了。",),
        "default": ("弹药不多了。",),
    },
    "battle_end": {
        "head": ("这一局结束了，{MASTER_NAME}。",),
        "draw": ("打平了。",),
        "win": ("赢了！",),
        "lose": ("输了，下次再来。",),
        # v1.30 / US-001：结算永远给不出胜负时（``result == "unknown"``）只说事实，
        # 一个字都不猜输赢（协议 #5.3"读端不许猜"）。
        # ⚠️ v2.18 / C1：这一档改写过一次 —— 原文是"打完了，胜负没看清。"，
        # 现在**连"胜/负"两个字都不许出现**（unknown 复盘的硬判据：输/赢/胜/败一个都不许有）。
        "unknown": ("打完了，结果没看清。",),
        "kills_with_damage": ("击毁 {kills} 台，打了 {damage} 伤害。",),
        "kills_only": ("击毁 {kills} 台。",),
        "counted": ("我数到击毁 {kills} 台。",),
        # 有协助伤害才带（面板上本人可见）。
        "assist": ("协助伤害 {assist}。",),
        # ---- v2.18 / P1（C1 复盘分档 + C3 连败/连胜关怀）----
        # 这一档的句子是**结算句的收尾**（head + 胜负 + 战报数字之后），一局最多两句：
        # 一句复盘分档、一句关怀。⛔ 不许出现"建议/应该/下次你"（那是教练不是陪伴），
        # ⛔ 不许出现敌方情报，⛔ 不许评价具体打法。
        "recap_win_carry": ("手感在线。",),
        "recap_win_death": ("搭进去一条命也值了。",),
        "recap_lose_above_avg": ("伤害比平时高，别往心里去。",),
        "recap_lose_short": ("这局太快了，不怪你。",),
        "care_lose": ("三局了，手是不是有点僵。",),
        "care_win": ("连着三局，这状态可以啊。",),
    },
    "you_hit": {
        # ⚠️ 受击视角（2026-11-10 作者实机两轮反馈后定稿）：``you_hit`` 的语义是**我被击中**，
        # 前两版的口径都不够 —— 「跳弹了。」像"我打的那发弹开了"，「打过来没打穿。」/「这发
        # 没打穿。」在开火语境里**仍然**会被听成"我方刚打出去那发没打穿"。
        # 所以主语彻底挪到"你"身上：**把"你"当宾语**，视角不可能再串（是"打到你身上"这件事，
        # 不是"谁打出去的那一发"）。
        # 口径：≤14 字、零数字、不带攻击者身份 / 距离 / 弹种、不给建议。
        "blocked": ("弹开了，没打穿你。",),
        "no_yaw": ("挨了一下。",),
        "sector": ("{sector}挨了一下。",),
        # ---- v2.22 / M1：默认三档（只看 |rel_deg|，与符号无关）----
        # 依据 HIT_DIRECTION.md #6 第 2 条："+90 就是右手边"这半个符号**还没做单边标定**，
        # 所以默认档位只给前/侧/后；八格左右要显式打开 ``hit_direction_lr_enabled``。
        # 口径：≤14 字、零数字、不带距离/弹种/攻击者、不承诺效果、不给战术建议。
        "sector_front": ("正前方挨了一下。",),
        "sector_side": ("侧面挨了一下。",),
        "sector_rear": ("后边挨了一下。",),
        # ---- v2.19 / C5 / v2.37 ----
        # 跳弹口径：只说“没打穿”，⛔ 一个数字都不带（you_hit.damage 是面值不是掉血）。
        # v2.37：主语定稿为**"你"当宾语**（「没打穿你。」）—— 详见上面 ``blocked`` 的注释，
        # 「打过来没打穿。」「这发没打穿。」两句已退役，不许回流。
        "blocked_plain": ("没打穿你。",),
        # 连续挨打合并（与 you_damaged.swarm 同一件事，按事件 id 各取一句）。
        "swarm": ("连着挨了几下，稳住。",),
        # ---- v2.20 / P3：断带 / 断轮双层（设备名 track/wheel，见 #5.1b）----
        "track_critical": ("履带伤了。",),
        "track_destroyed": ("履带断了。",),
        "wheel_critical": ("轮子伤了。",),
        "wheel_destroyed": ("轮子断了。",),
    },
    "mode_switched": {
        "on": ("战斗模式开了。",),
        "off": ("切回普通了。",),
        "unknown": ("模式切换了一下。",),
        # ---- v2.20 / P3：按 mode_switched.mech 分档（五个已知值 × 切入/切回）----
        # ⛔ twinGun / dualGun 只描述“切换模式”这件事，**不许说齐射**
        # （协议没有 canMakeDualShot，那是下一单 mod 的事）。
        "twin_gun_on": ("双管模式切过来了。",),
        "twin_gun_off": ("切回单发了。",),
        "dual_gun_on": ("双管模式切过来了。",),
        "dual_gun_off": ("切回单发了。",),
        "siege_on": ("攻城模式展开。",),
        "siege_off": ("攻城模式收起。",),
        # ---- v2.68：``siege_kind`` 分派（零硬编码；缺字段 → 回退上面两句）----
        # turbine = CS-63 系涡轮；pillbox = Strv 107-12 碉堡；siege / 缺失 = 攻城。
        "turbine_on": ("涡轮模式展开。",),
        "turbine_off": ("涡轮模式收起。",),
        "pillbox_on": ("碉堡模式展开。",),
        "pillbox_off": ("碉堡模式收起。",),
        # v2.68（#29.56）：可调引信只播**状态陈述** —— 已发生的事实，晚说也不假。
        # ⛔ P14 硬约束：不许倒计时、不许催打、不许"还有 X 秒"。
        "fuze_on": ("引信校准好了，下一发吃加成。",),
        "fuze_off": ("引信未校准。",),
        "autocannon_on": ("机关炮模式开了。",),
        "autocannon_off": ("机关炮模式收了。",),
        "rocket_on": ("火箭助推开了。",),
        # v2.60：``rocket`` 是**限次、不可关**的（BZ-75）：结束一律是"自动结束"口径。
        # ⛔ 原文「助推收了。」退役 —— 这车关不掉，说了就是编事实（同一句也不许出现在
        # ``mech_boost`` 的 rocket 支上）。
        "rocket_off": ("助推结束了。",),
    },
    # ---- v2.60：助推回执（mod 新事件 ``mech_boost``：``{mech, state, source, uses_left}``）----
    # 两支车种语义**完全不同**（权威注释在 ``arbiter/config_mech.py`` 的 v2.60 段）：
    #   * ``rocket``（BZ-75「神威勇武」）：**限次、不可关** —— 按一次扣 1（屏上数字 = 剩余），
    #     固定 ~11 s 自动结束。``on`` 若 ``uses_left`` 是合法非负整数就追加"还剩 N 次"
    #     （``None`` 就不提次数）；``off`` 只能读成"结束了"，⛔ "关/收了"一个字都不许有；
    #   * ``nitro_charge``（BZ-79）：**可充能（冷却）、可开关** —— on / off 都是玩家自己按的，
    #     照实说"开了 / 收了"，没有"次数"这一维（⛔ 不套 rocket 的次数档）。
    # ⛔ 表外车种（``eaf`` / 自造名…）整条静默，只留一行
    # ``drop mech_boost reason=unknown_mech(...)`` —— 不许拿车名猜、也不许套最近一句。
    "mech_boost": {
        "rocket_on": ("火箭助推开了。",),
        "rocket_on_uses": ("火箭助推开了，还剩 {uses} 次。",),
        "rocket_off": ("助推结束了。",),
        "nitro_on": ("助推开了。",),
        "nitro_off": ("助推收了。",),
    },
    # ---- v2.62：过热两档（派生事件，读 ``me.heat`` = {max, value, overheated}）----
    # ⛔ **没有 80%/90% 临界预警**（作者 2026-11-22 拍板）：插件 → 猫娘 → TTS 链路实测
    #    约 15 秒，"快过热了"说出来时温度早过了。所以只做两个**状态陈述**：
    #      * `mech_heat_overheated` —— 到顶那一刻（"炮管烫了，停一下。"）；
    #      * `mech_heat_cooled`     —— 真回到 0 那一刻（"凉下来了。"）。
    # ⛔ 两句都不许写"立刻/马上停止"这类时限指令 —— 十五秒后才听到"快停"很可笑。
    "mech_heat_overheated": {
        "default": ("炮管烫了，停一下。",),
    },
    "mech_heat_cooled": {
        "default": ("凉下来了。",),
    },
    "reload_done": {
        "default": ("炮弹上膛了，{MASTER_NAME}。",),
    },
    # ---- v2.25 / M4：装填细分（弹鼓 / 自动装填机，``me.gun`` 的边沿）----
    # 口径（v2.28 收紧）：**只说事实** —— 不报剩余秒数、不劝、不安慰、不评价
    # （旧句里的"稳住""慢慢来""可以再来"全部删掉：LLM/TTS 有 7~10 秒延迟，
    # 安慰话晚到十秒就变成莫名其妙的马后炮；而且它们本身是"建议"不是事实）。
    # ⛔ 台词里一个数字、一个"秒"字都不许有：播报通道有延迟，报秒必然不准。
    # ``last_round`` = 鼓里只剩最后一发；``drum_empty`` = 鼓空了（只给自动装填机）；
    # ``drum_full`` = 鼓补满（一次装填周期只说一次）。
    # ⚠️「换弹种，重新装」**不许**写成"装填"（ENEMY 组禁词，``test_phrases_table`` 会扫）。
    #
    # v2.28 新增三档「开火打断装填」（判据见 ``arbiter._reload_interrupt_tier_for``）：
    # 补弹过程中又开了一炮，装填被打断。三句都只陈述"被打断了 + 有没有补偿"，
    # 一个建议都没有。⚠️ 这里的「装填」是**允许**的：v2.28 起它属 ``JARGON`` 组
    # （机械黑话），**不属于 ENEMY**、不判红、运行时零拦截 —— 战斗实时机制回执允许用
    # 术语（人格化的话术，例如机制开场 25 类，仍然不许用；那条由测试扫 ``JARGON``）。
    "reload_detail": {
        "last_round": ("最后一发。",),
        "drum_empty": ("弹鼓空了。",),
        "drum_full": ("装满了。",),
        "shell_swap": ("换弹种，重新装。",),
        # ---- v2.50：**快装**换弹种（爆发装填 / 直觉）----
        # 判据：mod v1.60 的 ``me.gun.quick_shell_swap is True``（客户端
        # ``Vehicle.quickShellChangerIsActive``）。只陈述"这是快装"这一个事实：
        # 不带秒数（播报有 7~10 秒延迟，报秒必然不准）、不给建议。
        # ⚠️「爆发装填」是技能名，不是敌方情报 —— ENEMY 组一个字都不沾（``装填`` 属 JARGON，
        # 战斗实时回执允许出现，见 ``_pick`` 的禁词闸口径）。
        "shell_swap_quick": ("爆发装填，快！",),
        "interrupt_boost": ("装填中断，有补偿。",),
        "interrupt_revert": ("装填中断，这发白装，少一发。",),
        "interrupt_unknown": ("装填中断了。",),
    },
    "hp_critical": {
        # v2.46：改成**模式无关的中性句** —— 去掉"回血/掩体"这类只在特定模式成立的暗示
        # （重生局/攻城局里既不成立、也不该由插件替玩家决定怎么打）。只说事实 + 一句关心。
        "default": ("血不多了，{MASTER_NAME}，小心点。",),
    },
    "enemy_killed": {
        "one": ("干掉一个。",),
        "many": ("一口气干掉 {n} 个。",),
    },
    "ally_killed": {
        "one": ("我们这边少了一个。",),
        "many": ("我们少了 {n} 个。",),
    },
    "fire_cleared": {
        "default": ("火灭了，缓口气。",),
    },
    "suppressed": {
        "default": ("被盯上了，{MASTER_NAME}，先躲一下。",),
    },
    "enemy_low": {
        "default": ("我们这边快收尾了，别放跑，{MASTER_NAME}。",),
    },
    "time_low": {
        "default": ("时间不多了。",),
    },
    # ---- v2.23 / M3：倒计时三档（``arena.t_left`` 推导值驱动，只在 time_left 缺位时）----
    # 口径：≤14 字、**不带具体秒数**、不估算对手、不给战术建议。三句都是"还剩多久"的
    # 口语说法，不承诺"撑住/赢了"之类结果 —— 加时没有确定终点，所以加时后整条链静音。
    "countdown": {
        "countdown_2min": ("还有两分钟。",),
        "countdown_1min": ("还有一分钟。",),
        "countdown_30s": ("剩最后半分钟。",),
    },
    "team_behind": {
        "default": ("我们这边落后了，稳住。",),
        # ---- v2.19 / C6：劣势/残局细分（每档一局只一次）----
        # ⛔ 都不许劝“换线/绕后/该怎么办”；endgame 只陪、不评价战术。
        "mild": ("我们这边少一两个，还早。",),
        "big": ("人差得有点多，慢慢打。",),
        "endgame": ("就剩咱们几个了，我陪着。",),
    },
    # ---- v1.30 / US-005：人数差话术矩阵（6 档 + 波次/未知降级）----
    #
    # ⚠️ "敌我人数"是**唯一**允许直接说出敌方数字的地方（作者 2026-11-01：双方人数
    # 在记分板上直接可见）。仍然禁止：血量百分比、位置/方位/距离/车型。
    # 档位名与 ``arbiter.NUMBERS_*`` 常量一一对应，改名字等于改代码。
    "team_numbers": {
        # 大优势：敌方全清 / 差 ≥3。清场了就不说"还剩 0 个"（听着像没打完）。
        "big_advantage": ("收尾了，敌方还剩 {enemy} 个。",),
        "cleared": ("都清完了，收尾吧。",),
        "small_advantage": ("多 {diff} 个，压上去。",),
        "even": ("势均力敌，{ally} 对 {enemy}。",),
        "small_disadvantage": ("少 {diff} 个，稳一稳，等支援。",),
        "big_disadvantage": ("人差太多了，收缩防守。",),
        # 波次模式（巴比伦这类）：敌人无限补，只说我方存活 + 波次语境。
        "wave": ("这局一直补人，我方还剩 {ally} 个，别恋战。",),
        # 判不出这局敌人能不能数：连"波次"都不说，只说我自己这边。
        "unknown": ("人数看不到，我方还剩 {ally} 个，稳着打。",),
    },
    # ---- v2.18 / C4：二阶静默（战斗里长时间没说话时的一句"我在"）----
    # ⛔ 不依赖任何战况、不评价战局、不提敌方；一局最多一次（靠 `_deep_used` 锁）。
    #
    # v2.50：句首加 `{MASTER_NAME}` 呼语。理由：宿主把插件句当「来自插件的一条新消息」
    # 让她回应（`prompts_sys.py::SYSTEM_NOTIFICATION_EVENT_ACTIVE`），纯第一人称短句
    # 会被读成**玩家说的话**（2026-11-21 19:45:40 实机就这样被读串）；名字呼语让这个
    # 歧义自灭。`{MASTER_NAME}` 归宿主注入层展开
    # （`main_logic/core/callback_render.py::apply_role_placeholders`），插件侧
    # `render_line()` 认不出这个键 → **原样保留**，一个字都不许替换成空串或别的字。
    # ⛔ 也**不许**写死「本插件」「玩家」「本AI」这类角色自称：角色卡可自定义，不同猫娘的
    # 自我称呼不同，硬编码必然错位 —— 这里是"对玩家的称呼"，不是"她的自称"。
    "idle_company": {
        # v2.68（#29.62-C7 拍板）：先喊他、再用第三人称报角色名 —— 双呼语让"我在呢"
        # 的主语不会歧义。两个占位符都由宿主展开，空值保留原文（插件侧不认它们）。
        # ⚠️ 模板原文 34 字符 > REPLY_MAX_CHARS(24)，但实播是展开后的 ~13 字；
        # 长度断言必须按**展开后**算（见 tests/test_companion_v250_idle_hold.py）。
        "default": ("{MASTER_NAME}，{LANLAN_NAME}在呢，慢慢来。",),
    },
}

# 只认 ``{名字}`` 这种最朴素的占位符：``{0}`` / ``{kills:>3}`` 一律不动（见模块
# docstring"不支持 format spec"）。``MASTER_NAME`` 因此天然"认不出来"→ 原样保留。
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def render_line(line: str, fields: Mapping[str, Any] | None = None) -> str:
    """把 ``{key}`` 换成 ``fields[key]``；不认识的键、``None`` 值一律原样保留。"""
    values = fields or {}

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            return match.group(0)
        value = values[key]
        if value is None:
            return match.group(0)
        return str(value)

    return _PLACEHOLDER.sub(_replace, line)


class PhraseBook:
    """一层薄薄的"话术表"：读盘 + 校验 + 热更新 + 取句。永不抛异常。"""

    def __init__(self, path: str | Path | None = None, *, autoload: bool = True) -> None:
        self.path = Path(path) if path is not None else PHRASES_PATH
        self._table: dict[str, dict[str, tuple[str, ...]]] = DEFAULT_PHRASES
        self._source = "builtin"
        self.error: str | None = None
        # (mtime_ns, size)：热更新只看这两个数，比内容哈希便宜得多（4Hz 也不心疼）。
        self._stamp: tuple[int, int] | None = None
        if autoload:
            self.reload(force=True)

    # ------------------------------------------------------------ 加载/热更新
    def reload(self, *, force: bool = False) -> bool:
        """读盘 → 校验 → 换表。文件没变（同 mtime/size）且 ``force=False`` 时不动。

        返回 ``True`` 表示**这次真的换了表**（用例靠它判断热更新确实发生了）。
        """
        try:
            stat = self.path.stat()
        except OSError as error:
            self._stamp = None
            self._fall_back(f"读不到话术表 {self.path.name}：{error}")
            return False

        stamp = (stat.st_mtime_ns, stat.st_size)
        if not force and stamp == self._stamp:
            return False
        self._stamp = stamp

        try:
            raw = self.path.read_bytes()
        except OSError as error:
            self._fall_back(f"话术表读不进来 {self.path.name}：{error}")
            return False

        if raw.startswith(b"\xef\xbb\xbf"):
            # 带 BOM 也能读（``utf-8-sig``），但编辑器一多就容易长出 BOM —— 记一句。
            LOGGER.warning("neko_wot 话术表带 BOM（%s），已容忍；建议存成无 BOM 的 UTF-8", self.path.name)
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            self._fall_back(f"{self.path.name} 不是合法 UTF-8 JSON：{error}")
            return False

        table = _normalize_table(data)
        if table is None:
            self._fall_back(f'{self.path.name} 结构不对（需要 {{"events": {{事件: {{档: [句子]}}}}}}）')
            return False

        self._table = table
        self._source = "file"
        self.error = None
        return True

    def reload_if_changed(self) -> bool:
        """热更新入口：每帧/每 tick 调一次，只 stat 一下，变没变由 mtime+size 判。"""
        return self.reload(force=False)

    # ------------------------------------------------------------------ 取句
    def lines(self, event_id: str, tier: str = "default") -> tuple[str, ...]:
        """取某个事件某一档的全部句子；文件里没有就退回内置默认，再没有就空表。"""
        found = self._lookup(self._table, event_id, tier)
        if found:
            return found
        return self._lookup(DEFAULT_PHRASES, event_id, tier)

    def tiers(self, event_id: str) -> tuple[str, ...]:
        """某个事件有哪些档位（外部表优先，缺了补内置默认）。排障/用例用。"""
        found: list[str] = list(self._table.get(event_id, {}))
        for tier in DEFAULT_PHRASES.get(event_id, {}):
            if tier not in found:
                found.append(tier)
        return tuple(found)

    def text(
        self,
        event_id: str,
        tier: str = "default",
        *,
        seed: int = 0,
        **fields: Any,
    ) -> str | None:
        """取一句并填占位符；这一档没有句子 → ``None``（宁可不说，不许编）。"""
        lines = self.lines(event_id, tier)
        if not lines:
            return None
        return render_line(lines[int(seed) % len(lines)], fields)

    def status(self) -> dict[str, Any]:
        """给启动日志/排障用：现在用的是文件还是内置默认、有多少个事件。"""
        return {
            "source": self._source,
            "path": str(self.path),
            "events": len(self._table),
            "error": self.error,
        }

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _lookup(
        table: Mapping[str, Mapping[str, tuple[str, ...]]],
        event_id: str,
        tier: str,
    ) -> tuple[str, ...]:
        tiers = table.get(event_id)
        if not isinstance(tiers, Mapping):
            return ()
        lines = tiers.get(tier)
        return lines if isinstance(lines, tuple) else ()

    def _fall_back(self, message: str) -> None:
        """退化到内置默认表。**同一句错误只告警一次**（4Hz 下别刷屏）。"""
        if message != self.error:
            LOGGER.warning("neko_wot 话术表回退到内置默认：%s", message)
        self.error = message
        self._source = "builtin"
        self._table = DEFAULT_PHRASES


def _normalize_table(raw: object) -> dict[str, dict[str, tuple[str, ...]]] | None:
    """校验并规整外部表：``{"version": 1, "events": {事件: {档: [句子]}}}``。

    容错口径：结构骨架不对（不是 dict / 没有 ``events`` / 一句可用的话都没有）→
    ``None``（调用方回退内置默认）；单条坏句子（空串、非字符串）只丢那一句，
    不牵连整张表 —— 用户手改时"多打一个逗号"不该让插件变哑巴。
    """
    if not isinstance(raw, dict):
        return None
    events = raw.get("events")
    if not isinstance(events, dict):
        return None

    table: dict[str, dict[str, tuple[str, ...]]] = {}
    for event_id, tiers in events.items():
        if not isinstance(event_id, str) or not isinstance(tiers, dict):
            continue
        clean: dict[str, tuple[str, ...]] = {}
        for tier, lines in tiers.items():
            if not isinstance(tier, str) or not isinstance(lines, list):
                continue
            texts = tuple(line for line in lines if isinstance(line, str) and line.strip())
            if texts:
                clean[tier] = texts
        if clean:
            table[event_id] = clean
    return table or None


# 模块级单例：生产路径用它（``arbiter`` 默认取这张表，tick 每帧调
# ``reload_if_changed`` 就能热更新）；用例可以自己 ``PhraseBook(path=...)`` 造临时表。
PHRASE_BOOK = PhraseBook()
