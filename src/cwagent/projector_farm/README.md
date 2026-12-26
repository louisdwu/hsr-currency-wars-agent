# `cwagent.projector_farm` — 完美投影仪 + 阿哈电表倒转刷钱模式

给**已经拿到 3 星翡翠和星神★阿哈**的对局用的专用进程内模式，零 token。它只做一件事：一直刷「完美投影仪」复制阿哈卖钱，金币到达 `target_gold`（默认 1000，游戏金币上限）后暂停。

## 循环

1. 备战界面道具栏有 `完美投影仪` → 拖到 `星神★阿哈` 身上生成 1 星复制体；复制体由**游戏自动卖出**换钱（5 费阿哈 = 5 金，7 费阿哈 = 7 金）；
2. **本模式禁止卖人**：不发任何 `sell` 动作，代码里有硬拦截（检测到出售动作直接暂停）；若复制体留在备战席没自动卖，等 1 秒后暂停等人工处理；
   **同时禁止进入战斗**：不发 `ready`、也不点「出战」，有硬拦截；钱不够/没货/任何异常都只暂停，留在当前节点一直刷；
3. 道具用完后，点「黑市主理人」羁绊右边的黑市入口图标（默认坐标 `(0.127, 0.244)`，可在配置 `open_market_xy` 覆盖；有 OCR 标号 `黑市商店`/`黑市` 时优先点标号）打开黑市；
4. 黑市里买 `完美投影仪`（9 金 3 个）；买完关闭黑市回备战使用；
5. 再次打开黑市时点 `刷新轮换商品` 补货，循环到目标金币或触发安全暂停。

## 启用

- 模型名：`cw-projector-farm` / `builtin:projector_farm` / `projector_farm` / `projector-farm`（或 `ModelEndpoint.format = "projector_farm"`）。
- 参数文件：`data/projector_farm.yaml`（可选）：
  ```yaml
  target_gold: 1000
  projector_bundle_cost: 9
  projectors_per_bundle: 3
  close_market_before_use: true
  # 黑市入口没有 OCR 标号时用这个归一化坐标：
  open_market_xy: [0.127, 0.244]   # 黑市主理人羁绊右侧图标中心（默认）
  # 刷新轮换商品每个周期最多花多少金币（0=按单包利润自动算）
  max_refresh_spend_per_cycle: 0
  ```

## 安全与暂停

- 金币达到 `target_gold` → 暂停（`pause`）。
- 黑市买投影仪后金币没减少/有失败提示、拖投影仪连续失败、卖复制体失败、没有投影仪且金币不足 9、找不到黑市入口/刷新按钮、刷新累计成本达到单包利润 → 暂停并写明原因，不乱点。
- 遇到未适配界面（spotlight_choice、结算等）→ 暂停保留现场；茶歇仍选右侧回血；开拓商店直接关闭。
- 日志：`data/projector_farm/<日期>/decisions.jsonl` 与 `summary.jsonl`（可用 `CWAGENT_PROJECTOR_FARM_LOG_DIR` 改目录、`CWAGENT_DISABLE_PROJECTOR_FARM_LOG=1` 关闭）。

## 实机待校准

- 黑市轮换商品里 `完美投影仪` 的标号文字（假定包含「完美投影仪」）、刷新按钮标号文字（假定包含「刷新轮换/刷新商品/重置/刷新」）；
- 备战界面黑市入口的文字/坐标（若 OCR 认不到需配 `open_market_xy`）；
- 刷新轮换商品的实际扣费（免费 / 1 金 / 10 金）：模式会自动测出一次并累计，超过单包利润就暂停。
