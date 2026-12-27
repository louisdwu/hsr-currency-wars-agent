# `cwagent.trait_quest` — 羁绊链路任务专精模式

零 token 进程内状态机，按指定（或自动择优的未完成）羁绊与档位反复开局，凑齐目标羁绊并通关结算后自动重开，直到全部启用的目标完成。

## 默认目标（S2「入画奇航」）

| 羁绊 | 类别 | 目标档位 | 官方成员数 | 星徽配方 |
|---|---|---|---|---|
| 少女乐队 | 阵营 | 4 | 4 | 无 |
| 小小巨人 | 阵营 | 5 | 5 | 红钻 + 幸运星 |
| 治疗 | 流派 | 6 | 6 | 治疗星徽（不可合成） |
| 群攻 | 流派 | 6 | 7 | 蓝钻 + 幸运星 |
| 连击 | 流派 | 6 | 7 | 蓝钻 + 折叠小刀 |
| 仙舟舰队 | 阵营 | 6 | 7 | 红钻 + 折叠小刀 |
| 星间旅人 | 阵营 | 6 | 7 | 红钻 + 以太钻头 |
| 幻月游戏 | 阵营 | 7 | 7 | 红钻 + 和平手枪 |
| 持续伤害 | 流派 | 7 | 7 | 蓝钻 + 量产型装甲 |
| 欢愉（默认关闭） | 流派 | 6 | 6 | 红/蓝钻 + 垃圾袋 |

> 所有目标默认 `min_rank: A6`（投资大师及以上职级）；可通过 `data/trait_quest.yaml` 增删或修改目标、或设置 `lock_target` 只刷单个羁绊。

## 启用方式

- 模型别名：`cw-trait-quest` / `builtin:trait_quest` / `trait_quest` / `trait-quest`（或 `ModelEndpoint.format = "trait_quest"`）。
- 启动难度：在「对局」页或 `/api/play/start` 传入 `difficulty: "A6-1"` 或 `"最高职级"`，配合 `rounds: 999` 自动连打。
- 查看进度：`GET /api/trait-quest`（或直接查看 `data/trait_quest_state.json`）。

## 可选覆盖配置（`data/trait_quest.yaml`）

```yaml
default_difficulty: A6-1    # 支持「A6-1」或「最高职级」
lock_target: ""             # 留空自动择优；填 "治疗" 则只刷治疗
auto_restart: true
stop_when_all_done: true    # 全部启用目标通关完成后自动停止连打
allow_dynamic_switch_plane1: true
banned_companions: []
banned_affixes: []
targets:
  - {trait: 少女乐队, count: 4, min_rank: A6, enabled: true}
  - {trait: 小小巨人, count: 5, min_rank: A6, enabled: true}
  - {trait: 治疗, count: 6, min_rank: A6, enabled: true}
  - {trait: 群攻, count: 6, min_rank: A6, enabled: true}
  - {trait: 连击, count: 6, min_rank: A6, enabled: true}
  - {trait: 仙舟舰队, count: 6, min_rank: A6, enabled: true}
  - {trait: 星间旅人, count: 6, min_rank: A6, enabled: true}
  - {trait: 幻月游戏, count: 7, min_rank: A6, enabled: true}
  - {trait: 持续伤害, count: 7, min_rank: A6, enabled: true}
  - {trait: 欢愉, count: 6, min_rank: A6, enabled: false}
```

## 决策要点

- **开局动态锁目标**：优先选择提供未完成目标「邀请」「概念股」的投资环境，或在 1 位面拿到对应「星徽 / 套组 / 幻月集结 / 舰装焕新」时自动切换锁住该羁绊；无专属环境时优先选经济/宝钻/免费刷新环境。
- **成员保护与合成**：永远不卖目标羁绊成员和佩戴目标星徽的角色；拥有星徽配方（红/蓝钻 + 基础装）时自动合成，并把星徽穿给已上场的非目标成员；把战斗成品装穿给主力成员提高 A6-1 通关率。
- **人口与等级曲线**：缺 4/5 费或需求 6~7 人口时优先买经验升至 7/8/9 级后再积极刷新搜牌，同时兼顾利息与低血量保命。
- **结算与自动推进**：仅在整局结算 `outcome == "通关"` 且满足目标人数与职级要求时记录完成（同局顺带凑齐的其它未完成目标一并记完成）；全部完成后自动停止 `rounds_loop`。
- **日志**：`data/trait_quest/YYYY-MM-DD/decisions.jsonl` 与 `data/trait_quest/summary.jsonl`（可通过 `CWAGENT_TRAIT_QUEST_LOG_DIR` / `CWAGENT_DISABLE_TRAIT_QUEST_LOG` 控制）。
