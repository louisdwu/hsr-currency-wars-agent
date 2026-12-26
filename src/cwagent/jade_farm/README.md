# `cwagent.jade_farm` — 三星翡翠速刷 & 16 羁绊专精引擎

参考 B 站视频 [`BV1pcsE6QEAn`](https://www.bilibili.com/video/BV1pcsE6QEAn/) 实现的进程内零 token 状态机模块，复用现有 `cwagent` 的感知（OCR/头像/装备/商店）、执行器（`prepare.py`）、`knowledge.sqlite` 和 `llm/client.py` 接入点。

## 机制原理（已与官方 `knowledge.sqlite` 核对）

| 组件 | 机制 |
|---|---|
| 投资环境 **彩虹时代** | 整局投资策略均为棱彩品质，提高出 **采购专员•彩** 的概率 |
| 投资策略 **采购专员•彩 / 金** | 每 **5**（彩）/ **7**（金）次刷新，商店出现 5 张同费角色，费用取自 **备战席最左侧（1 号位）** |
| 主角光环 **社交达人 / 社交大师** | 每 **2** 次刷新，必出 1 个与主角共享任一羁绊的其他角色 |
| 主角 **知更鸟•晴歌**（「水鸟」） | 2 费，羁绊 `千星商会 / 召唤 / 能量`（切勿误选同谐鸟 `知更鸟`） |
| **必出翡翠结论** | 5 费角色里没有 `召唤 / 能量`，唯一与水鸟共享羁绊（`千星商会`）的 5 费卡是 **翡翠** |
| **周期对轴** | 奇偶不一致时，将水鸟撤到备战席空位刷 1 次再放回，可将保底频率从每 10（或 14）刷缩短为每 **5（或 7）刷** |

可用内置命令直接验证数学结论与刷新模拟：

```bash
python3 -m cwagent.jade_farm verify
python3 -m cwagent.jade_farm simulate-sync --period 5 --steps 20
python3 -m cwagent.jade_farm codes
```

## 阶段流转（G1 战力过渡 + 二位面首领前凹社交光环 + 千星滚动漏斗）

核心思路：**先选好开局，之后到 2-9 首领前一直用 G1 攻略保战力与经济，不为了水鸟或光环牺牲战力；`知更鸟•晴歌`（水鸟）只需在 2-9 前买到即可（出现就顺手拿），到 2-9 首领前的主角光环才凹 `社交达人 / 社交大师`**，避免过早重投入导致第二面打不过；拿到社交光环后靠每 2 刷必出千星成员持续滚动凑出 3 星千星与 `翡翠`；**`采购专员•彩 / 金`** 作为强力加速器（不再在 1-2 没出时直接重开）。

1. **`reroll_start`**：开局挑选优质投资环境（`require_preferred_portal: false`，优先 `光环采购` / `提前登场` / `千星商会概念股` / `彩虹时代`，也接受官方 S2 经济/刷新/策略类环境），并检查禁用伙伴/词条（默认 `绷带猫`、`成长的烦恼`、`融资危机`）。均未出现且 `auto_restart: true` 时暂选卡片进备战再按 Esc 放弃并结算重开。
2. **`transition`**：选定开局环境后立即离开 `reroll_start` 并恢复侦察。极简过渡保经济、提前购入千星成员与 `知更鸟•晴歌`，过滤同谐鸟 `知更鸟`；1-4 起金币宽裕时主动买经验到 `transition_target_level`（6 级）稳血线并提高 5 费概率；`transition_hunt_start_node`（1-7）起且已达目标等级后才付费刷商店找水鸟，并按 `spotlight_target_gold`（60）反推保留金（此前只用免费刷新）；1-2 `strategy_choice` 仍优先拿 `采购专员•彩 / 金` 保经济。该阶段主要用于 `enable_g1_combat: false` 的旧流程。
3. **`g1_combat`**：选定好开局后进入，在 `social_spotlight_start_node`（默认 `2-9`）之前由内置 G1 规则引擎（`cwagent.rulebot.engine`）接管备战、补给、遭遇与 1-9 主角光环，按 G1 阵容（那刻夏/刻律德菈/花火等）与装备堆战力、攒经济；期间商店/补给出现 `知更鸟•晴歌` 且未持有时顺手买下（不为此额外刷牌/牺牲战力），已持有时保护不被误卖；幕后茶歇回血、禁用条件重开、水鸟/翡翠/5 费锚点防误卖仍由 `jade_farm` 兜底。
4. **`find_water_bird_spotlight`**：到 2-9 首领前主角光环界面才重投入凹 `社交达人 / 社交大师`：
   - 二位面默认最多刷 `max_spotlight_rerolls_plane2`（`50`）次；`spotlight_gold_budget` 可设金币上限（默认 0 不额外限制），实际刷新次数与花费记入 summary；
   - 若水鸟在备战席，点击「返回备战界面」`(0.922, 0.060)` 自动上场（最多 `max_spotlight_deploy_retries` 次）；
   - 若完全缺少水鸟，或刷新预算耗尽（或金币不足）仍未出 `社交达人 / 社交大师`，按 `restart_on_spotlight_miss` 标记重开并返回备战按 Esc 放弃。
5. **`survive_for_5_cost`**：拿到 `社交达人 / 社交大师` 后直接进入（无论是否已有 `采购专员`）：保持 `知更鸟•晴歌` 在场、高优购入并保护千星商会成员（追 3 星）、主动升至 `prefer_level_before_roll`（6 级）后刷新靠每 2 刷保底滚出千星成员与 `翡翠`；同时拿到 `采购专员` 与首个 5 费锚点后无缝升级为 `roll_jade_3star`。
6. **`roll_jade_3star`**（加速核心）：保护并优先购入商店中的 `翡翠`（永不拉黑翡翠槽位，空间或金币不足时卖非核心备战席/场上杂卡凑钱腾格，绝不刷新丢翡翠）；将 5 费锚点移至 `bench[1]`（不覆盖固定/道具格），**拆分**水鸟撤放与刷新动作以保证 `RefreshSyncTracker` 计数真实可靠，直达 **3 星翡翠**。
7. **`money_loop`**：`MoneyLoopPlanner` 规划黑市买 `完美投影仪`、解锁 4/5/7 费 `星神★阿哈`、补齐 6 位 3 星 `千星商会` 进行低买高卖电表倒转（允许出售非核心 2 星及以上套利卡）。
8. **`sixteen_traits`**：凑齐 6 个 3 星千星商会或金币 ≥ 300 后切换。`SixteenTraitsPlanner` 追踪 `财富宝钻`（目标上限 13 人口）、红/蓝钻、冶金炉与星徽，继续支持购买阿哈、千星、欢愉及套利卡。

## 安全保护

- 永不误卖 `翡翠`；3 星翡翠前永不误卖 `知更鸟•晴歌`；拿到社交光环后保护全部千星商会成员；保护 5 费锚点、阿哈、固定占位与道具格；G1 战力阶段同样过滤掉规则引擎对水鸟/翡翠/5 费角色的出售动作。
- 不对采购专员或社交光环做乐观写入，统一由整局已知事实确认。
- `abandon_confirm` 仅在 `want_restart` **且** `auto_restart` 同时为真时确认放弃。
- 撤下水鸟对齐周期时，严格避开 `bench[1]`，备战席已满时自动退化为自然重合周期（每 10/14 刷）；撤放水鸟与刷新分步执行。
- 幕后茶歇（`tea_break`）一律选择右侧回血选项（如「享用茶歇」→「摇一摇」→「确认」→「开启」→「返回备战界面」），不选左侧谈话/奇遇；其余未适配界面立即 `pause` 保留现场，绝不盲点。
- 同一界面连续执行完全相同动作超过 `max_screen_streak` 次自动熔断暂停（签名忽略动态 `reason`；备战单次 `refresh` 时结合金币与商店内容防误熔断）。
- 自动重开通过 `auto_restart` 开关控制，并受 `max_restarts` 上限保护。

## 接入配置

在 `config.yaml` 中将模型 `format` 设为 `jade_farm`（或 `model` 填 `cw-jade-farm` / `builtin:jade_farm` / `jade_farm`），即可在 `cwagent serve` / 网页端直接零 token 选择运行。本策略运行时一律使用 **`A6-1`** 难度（调用 `/api/play/start` 时传入 `difficulty: "A6-1"`）。

策略参数可放在 `data/jade_farm.yaml` 覆盖默认值（参见 `config.py` 中 `JadeFarmConfig` 字段）：

```yaml
auto_restart: true
fast_start: true  # 选定开局环境前或重开中跳过开局全局侦察，选定后立即恢复
default_difficulty: A6-1
require_preferred_portal: false
preferred_portals: [光环采购, 提前登场, 千星商会概念股, 彩虹时代]
accept_gold_specialist: true
restart_on_first_strategy_miss: false
restart_after_node_without_specialist: ""
max_spotlight_rerolls_plane1: 50
enable_g1_combat: true   # 拿到水鸟后先用 G1 攻略打战力/经济，稳过第二位面
social_spotlight_start_node: 2-9  # 从此节点首领前开始凹社交光环
max_spotlight_rerolls_plane2: 50
restart_on_spotlight_miss: true
max_spotlight_deploy_retries: 2
enable_active_search: true
sell_board_clutter_for_jade: true
prefer_level_before_roll: 6
enable_bench_toggle_sync: true
max_restarts: 999
log_keep_days: 7
```

## 日志结构

- 按局存放明细：`data/jade_farm/YYYY-MM-DD/run_<HHMMSS>_<id>.jsonl`（完整 JSONL 不截断，含 `node / phase / screen / lv / pop / gold / hp / sp / soc / jade / acts / err / dt_ms`）；
- 全局索引汇总：`data/jade_farm/summary.jsonl`（每局结束追加 1 行，含 `file` 指针、环境、策略、水鸟/社交/专员、最高等级、最远节点、刷新/买卖次数、翡翠结果、结束原因、耗时）；
- 自动清理：按 `log_keep_days`（默认 `7` 天）清理过期的日期目录和 `summary.jsonl` 旧记录；
- 环境变量：`CWAGENT_JADE_FARM_LOG_DIR` 可重定向日志目录，`CWAGENT_DISABLE_JADE_FARM_LOG=1` 可禁用落盘（单元测试默认禁用）。

## 当前验证状态

- **已验证（非 Windows 环境）**：数学保底校验、双 buff 刷新对轴模拟器、消息解析、全阶段状态机决策、防误卖保护、熔断与自动重开开关、进程内适配器契约均已通过单元测试。
- **待 Windows 实机验证与校准**：
  - 黑市商店商品卡详情/购买按钮、血量换钱循环、冶金炉改星徽的实时 OCR/坐标；
  - 实机确认将 `知更鸟•晴歌` 撤到备战席期间是否确实暂停「社交达人 / 社交大师」刷新计数（若版本改动，可将 `enable_bench_toggle_sync` 设为 `false`）；
  - 实机验收 `reroll_start → roll_jade_3star` 自动重开与 3 星翡翠达成率。
