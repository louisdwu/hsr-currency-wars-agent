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

## 阶段流转（目标导向即刻重开漏斗）

1. **`reroll_start`**：开局检查投资环境（默认要求 **彩虹时代**）、禁用伙伴/词条（默认 `绷带猫`、`成长的烦恼`、`融资危机`）。不满足且 `auto_restart: true` 时暂选卡片进备战再按 Esc 放弃并结算重开。
2. **`transition`**：前期极简过渡（默认 `那刻夏`），场上非核心不足 2 张且未满人口时才少量买过渡卡，优先攒钱吃利息、必买 `知更鸟•晴歌`，过滤同谐鸟 `知更鸟`；**首次 `strategy_choice` 未出采购专员** 时按 `restart_on_first_strategy_miss` 立刻重开（`restart_after_node_without_specialist` 默认 `2-2` 作兜底）。
3. **`find_water_bird_spotlight`**：拿到采购专员后进入本阶段。临近首领（1-6 起）仍缺水鸟时按 `enable_active_search` 主动搜牌（保留至少 2 金给光环刷新）；在主角光环界面：
   - 若水鸟在备战席，点击「返回备战界面」`(0.922, 0.060)` 自动上场（最多 `max_spotlight_deploy_retries` 次）；
   - 若完全缺少水鸟，或 1 位面刷新预算耗尽（或金币不足 / 已过 1 位面）仍未出 `社交达人 / 社交大师`，按 `restart_on_spotlight_miss` 标记重开并返回备战按 Esc 放弃。
4. **`survive_for_5_cost`**：双条件齐备，清理备战席杂卡并按 `enable_active_search` 主动升级到 `prefer_level_before_roll`、刷牌寻找首个 5 费锚点。
5. **`roll_jade_3star`**（核心）：保护并优先购入商店中的 `翡翠`（永不拉黑翡翠槽位，空间或金币不足时卖非核心备战席/场上杂卡凑钱腾格，绝不刷新丢翡翠）；将 5 费锚点移至 `bench[1]`（不覆盖固定/道具格），**拆分**水鸟撤放与刷新动作以保证 `RefreshSyncTracker` 计数真实可靠，直达 **3 星翡翠**。
6. **`money_loop`**：`MoneyLoopPlanner` 规划黑市买 `完美投影仪`、解锁 4/5/7 费 `星神★阿哈`、补齐 6 位 3 星 `千星商会` 进行低买高卖电表倒转（允许出售非核心 2 星及以上套利卡）。
7. **`sixteen_traits`**：凑齐 6 个 3 星千星商会或金币 ≥ 300 后切换。`SixteenTraitsPlanner` 追踪 `财富宝钻`（目标上限 13 人口）、红/蓝钻、冶金炉与星徽，继续支持购买阿哈、千星、欢愉及套利卡。

## 安全保护

- 永不误卖 `翡翠`；3 星翡翠前永不误卖 `知更鸟•晴歌`；保护 5 费锚点、阿哈、固定占位与道具格。
- 不对采购专员或社交光环做乐观写入，统一由整局已知事实确认。
- `abandon_confirm` 仅在 `want_restart` **且** `auto_restart` 同时为真时确认放弃。
- 撤下水鸟对齐周期时，严格避开 `bench[1]`，备战席已满时自动退化为自然重合周期（每 10/14 刷）；撤放水鸟与刷新分步执行。
- 遇到未适配界面立即 `pause` 保留现场，绝不盲点。
- 同一界面连续执行完全相同动作超过 `max_screen_streak` 次自动熔断暂停（签名忽略动态 `reason`；备战单次 `refresh` 时结合金币与商店内容防误熔断）。
- 自动重开通过 `auto_restart` 开关控制，并受 `max_restarts` 上限保护。

## 接入配置

在 `config.yaml` 中将模型 `format` 设为 `jade_farm`（或 `model` 填 `cw-jade-farm` / `builtin:jade_farm` / `jade_farm`），即可在 `cwagent serve` / 网页端直接零 token 选择运行。本策略运行时一律使用 **`A6-1`** 难度（调用 `/api/play/start` 时传入 `difficulty: "A6-1"`）。

策略参数可放在 `data/jade_farm.yaml` 覆盖默认值（参见 `config.py` 中 `JadeFarmConfig` 字段）：

```yaml
auto_restart: true
fast_start: true  # 拿到采购专员前跳过开局全局侦察（收集节点/读伙伴/认未知卡），拿到后自动补齐
default_difficulty: A6-1
require_preferred_portal: true
preferred_portals: [彩虹时代]
accept_gold_specialist: false
restart_on_first_strategy_miss: true
restart_on_spotlight_miss: true
max_spotlight_deploy_retries: 2
enable_active_search: true
sell_board_clutter_for_jade: true
prefer_level_before_roll: 6
enable_bench_toggle_sync: true
max_restarts: 999
```

## 当前验证状态

- **已验证（非 Windows 环境）**：数学保底校验、双 buff 刷新对轴模拟器、消息解析、全阶段状态机决策、防误卖保护、熔断与自动重开开关、进程内适配器契约均已通过单元测试。
- **待 Windows 实机验证与校准**：
  - 黑市商店商品卡详情/购买按钮、血量换钱循环、冶金炉改星徽的实时 OCR/坐标；
  - 实机确认将 `知更鸟•晴歌` 撤到备战席期间是否确实暂停「社交达人 / 社交大师」刷新计数（若版本改动，可将 `enable_bench_toggle_sync` 设为 `false`）；
  - 实机验收 `reroll_start → roll_jade_3star` 自动重开与 3 星翡翠达成率。
