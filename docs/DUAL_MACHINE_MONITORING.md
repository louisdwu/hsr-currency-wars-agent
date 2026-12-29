# 双机通宵监控与远程 OCR 配置方案

本文档用于让新的开发/运维会话直接接手 `hsr-currency-wars-agent` 的双机通宵无人值守运行、异常自愈与性能优化（含主力机 CPU 远程 OCR）。

## 1. 双机拓扑与关键路径

| 角色 | 主机 / SSH | 关键路径与端口 |
|---|---|---|
| **控制机 / 本机** | Linux（当前工作区） | `/home/louis/hsr-currency-wars-agent`（分支 `custom/rulebot`） |
| **游戏机（5500U 核显）** | `admin@192.168.1.2` | 仓库：`C:\Games\hsr-currency-wars-agent`<br>API：`http://192.168.1.2:8770`<br>启动脚本：`run-server-bg.cmd`<br>任务进度：`data\trait_quest_state.json`<br>定时关游戏任务：`close_starrail.ps1`（默认每日 `03:30`） |
| **主力机（AMD 显卡 + LLM）** | `louis@192.168.124.38` | EasyTier LLM：`http://192.168.27.3:18200`<br>LLM 启动：`D:\Documents\LLM\LLM.bat`<br>LLM 日志：`D:\Documents\LLM\kvmem-v0.20.poly2-tuned\build\tuned-service.log`<br>远程 OCR（可选）：EasyTier `http://192.168.27.3:8771`（控制机可用 `http://192.168.124.38:8771`） |

> **重要**：Windows 上需要接触游戏窗口或重启桌面进程（`cwagent serve`、`LLM.bat`、`dwm.exe`）的操作，不能在 SSH 会话里直接拉起，必须通过 **Session 1 计划任务**（`schtasks /Create ... /RL HIGHEST /IT /F` + `schtasks /Run`）启动。

## 2. 远程 OCR 配置（将 5500U CPU OCR 卸载到主力机）

实测数据显示，5500U 游戏机一晚 482.9 分钟的对局中 **CPU OCR 单项耗时 140.5 分钟（29.1%）**。通过将裁剪后的 JPEG 图像发送到主力机桌面 CPU 执行 RapidOCR，可将单次 OCR 从 `1.3~1.8s` 降至约 `50~150ms`。

### 2.1 主力机启动 OCR 服务端
脚本位置：`scripts/ocr_server.py`（依赖：`numpy`、`Pillow`、`rapidocr` 或 `rapidocr_onnxruntime`）。

```powershell
# 主力机（同步 scripts/ocr_server.py 后）
python scripts\ocr_server.py --host 0.0.0.0 --port 8771
```

验证：
```bash
curl -sS http://192.168.124.38:8771/health
# 返回 {"ok": true, "backend": "rapidocr-cpu-v5", "calls": 0, "avg_ms": 0.0}
```

### 2.2 游戏机启用远程 OCR
> 实测游戏机（`192.168.1.2`）无法直接路由到主力机局域网 IP `192.168.124.38`，需使用主力机的 EasyTier IP **`192.168.27.3`**。

在 `run-server-bg.cmd`（或启动 `cwagent serve` 的环境变量）中添加：

```bat
set CWAGENT_OCR_REMOTE_URL=http://192.168.27.3:8771
```

- **自动兜底**：`src/cwagent/vision/ocr.py` 内置熔断机制。请求超时默认 `5.0s`（全屏 `det=1` 约 1.3~2.0s，留足余量避免偶发超时回退），连续失败 3 次临时熔断 `60s` 并自动无缝回退本机 CPU OCR，不影响对局连续性。
- **验证生效**：开局后查看 `runs/<run_id>/meta.json` 中的 `"ocr"` 字段应显示 `"远程:http://192.168.27.3:8771"`。

## 3. 监控指标与阈值

### 3.1 主力机（LLM 节点）

| 指标 | 采集方式 | 告警阈值 | 自动处置 |
|---|---|---|---|
| **服务存活 & 健康** | `GET /health` + `Get-Process strata-poly` | 进程消失或 `loaded != true` | 计划任务重启 `D:\Documents\LLM\LLM.bat` |
| **decode 速度** | `tuned-service.log` 新增行（`gen >= 60`） | 连续 2 条 `< 35 tok/s` | 查显存；重启 LLM（若 `dwm` 泄漏则同时重启 `dwm.exe`） |
| **显存与 `dwm` 泄漏** | `Get-Counter '\GPU Process Memory(*)\Dedicated Usage'` | `dwm.exe > 1.5 GB` 或 `expert_slots < 2200` 或剩余 VRAM `< 200 MiB` | 停 `strata-poly/strata-vision/python(polystrata)` → 必要时重启 `dwm.exe` → 计划任务重启 `LLM.bat` |
| **GPU 温度/热点/功耗/风扇** | 安装 **LibreHardwareMonitor** 开启本地 HTTP/WMI（AMD 显卡 Windows 默认无温度计数器） | 核心 `> 85°C` 或热点 `> 95°C` 持续 3 分钟 | 暂停挂机降温并强告警 |
| **系统事件与驱动** | Event Log（`Display` / `amdkmdag` / `WHEA` / `Tcpip 4227`） | 出现驱动重置或 WHEA 硬件错 | 停挂机并保留日志告警 |
| **KVMEM 存储/取消** | `tuned-service.log` 查 `errors=[1-9]` 与 `KVMEM_CANCEL_RECOVER` | `errors > 0` 或 10 分钟内取消 `>= 5` | 排查网络抖动或请求超时 |

> **硬件提示**：通宵前请确保主力机电源计划设为「从不睡眠」，并暂停 Windows 自动更新重启。

### 3.2 游戏机（5500U 执行节点）

| 指标 | 采集方式 | 告警阈值 | 自动处置 |
|---|---|---|---|
| **对局与任务进度** | `GET /api/status` + `GET /api/trait-quest` | `all_done == true` / `error != null` / `paused == true` / 连续 2 次 `not_running` | `all_done` 收尾；异常排查后重启 `cwagent serve` 并 `POST /api/play/start`（`resume: true`） |
| **卡死 / 死循环** | 日志尾部时间戳 + 动作指纹 | `> 480s` 无新日志，或连续 5 条相同非搜牌动作 | 唤醒排查 UI 遮挡、弹窗或断网 |
| **游戏存活 & 断网** | `Get-Process StarRail` + `steps.jsonl` 最新 `screen` | 进程退出、连续 `reconnect`、掉回大世界 | 若无人值守期间游戏机关键进程停止（如 `StarRail` 被 `close_starrail.ps1` 或手动关闭），连续 2 次确认后**将主力机挂起睡眠**并退出守护告警；其余断网/大世界异常留图告警 |
| **CPU / 内存 / 温度** | `Get-Counter` CPU 与可用内存 + LHM（可选） | 可用内存 `< 1.5 GB` 或单步 OCR `> 15s` | 局间重启 `cwagent serve` 或确认远程 OCR 已启用 |
| **定时任务冲突** | `schtasks /Query` 检查 `close_starrail.ps1` | 通宵挂机时段与 `03:30` 任务冲突 | 通宵前按需临时禁用，白天恢复 |

## 4. 守护进程与每小时巡检规范

1. **零 token 异常守护（唯一实例）**：
   - 运行 `watch_dual.py`（每 `45s` 只读巡检双端，启动时记录 `tuned-service.log` 基线行数以跳过重启前旧日志）。
   - 启动前先 `ps aux | grep watch_dual` 确认**不要重复开多个实例**。
   - 若曾观测到 `StarRail` 正在运行，后续连续 2 次巡检发现 `StarRail` 已退出（如 `03:30` 定时关闭或人工关闭游戏），自动将主力机睡眠（`Suspend`）并退出守护。
   - 仅在异常或 `all_done == true` 时退出唤醒 agent。
2. **每小时主动巡检（cron `0 * * * *`）**：
   - 读取游戏机 `/api/status`、`/api/trait-quest` 和最新 `report.md`，核对：开局是否保经济、是否按已挂攻略走、站位红点纠错、双生存位、昔涟/永动机、主角光环攻略优先、星徽穿戴失败、`3-7` 梭哈。
   - 读取主力机 `strata-poly` 速度、`expert_slots`、`dwm.exe` 显存。
   - 发现系统性问题时：改代码 → 单测 → `git commit && git push` → `scp` 同步到游戏机（安全局间或授权时机重启生效）。

## 5. 新会话一键接手清单

1. 检查两端连通与服务状态：
   ```bash
   curl -sS http://192.168.1.2:8770/api/status
   curl -sS http://192.168.1.2:8770/api/trait-quest
   curl -sS http://192.168.27.3:18200/health
   # 若启用了远程 OCR：
   curl -sS http://192.168.124.38:8771/health
   ```
2. 若主力机刚唤醒，检查 `dwm.exe` 显存和是否有 LibreHardwareMonitor 温度接口；按需启动 `scripts/ocr_server.py`。
3. 如游戏机未跑对局，调用接口启动（保持 `trait_quest: true`）：
   ```bash
   curl -sS -X POST http://192.168.1.2:8770/api/play/start \
     -H "Content-Type: application/json" \
     -d '{"model":"kvmem-polystrata-qwen4","effort":"medium","difficulty":"A6-1","rounds":999,"trait_quest":true,"resume":true}'
   ```
   - 模型档案推荐参数：
     - **`qwen4 35B A3B UD-IQ4_XS`（本地 16K 显存预算）**：`compact_context: true`、`vision_mode: "auto"`、`effort: "medium"`（`low` 仅用于快速冒烟测试，常规对局不要压到 `low`）。
     - **`Gemini Helium`（云端多模态大上下文）**：`compact_context: false`、`vision_mode: "always"`、`effort: "medium"` 或 `"high"`（直接看原图与完整技能/攻略统计，降低 OCR 误读影响）。
4. 确认无重复 `watch_dual.py` 后启动唯一守护进程，并按需设置每小时巡检计划。

## 6. 禁止操作（安全边界）

- 不要修改 `config.yaml` 中的 API 密钥、模型地址。
- 未经用户明确确认，不要手动篡改 `data/trait_quest_state.json`。
- 不要修改 `D:\Documents\LLM\START-TUNED.bat`。
- 不要在未授权时随意终止用户无关的桌面程序。
