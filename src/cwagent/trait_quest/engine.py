"""线程安全的 trait_quest 引擎入口、任务进度回调与按局 JSONL 日志。"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from ..jade_farm.parser import parse_messages
from .config import TraitQuestConfig, load_config
from .progress import QuestProgressStore
from .state_machine import TraitQuestStateMachine

_LOCK = threading.RLock()
_MACHINE: TraitQuestStateMachine | None = None

_ENV_LOG_DIR = "CWAGENT_TRAIT_QUEST_LOG_DIR"
_ENV_DISABLE_LOG = "CWAGENT_DISABLE_TRAIT_QUEST_LOG"
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _logging_disabled() -> bool:
    return os.environ.get(_ENV_DISABLE_LOG, "").strip().lower() in ("1", "true", "yes", "on")


def _default_log_dir(cfg: TraitQuestConfig | None = None) -> Path:
    env_dir = os.environ.get(_ENV_LOG_DIR, "").strip()
    if env_dir:
        return Path(env_dir)
    if cfg and cfg.log_path:
        return Path(cfg.log_path)
    try:
        from .. import paths

        return paths.data_dir() / "trait_quest"
    except Exception:
        return Path("data") / "trait_quest"


def _prune_old_logs(base: Path, keep_days: int) -> None:
    if keep_days <= 0 or not base.exists():
        return
    cutoff = _dt.date.today() - _dt.timedelta(days=keep_days)
    for child in list(base.iterdir()):
        if child.is_dir() and _DATE_DIR_RE.match(child.name):
            try:
                day = _dt.date.fromisoformat(child.name)
            except ValueError:
                continue
            if day < cutoff:
                shutil.rmtree(child, ignore_errors=True)


def _write_decision_log(
    cfg: TraitQuestConfig,
    *,
    view_screen: str,
    node: str,
    target_trait: str,
    target_count: int,
    gold: int | None,
    hp: int | None,
    level: int | None,
    pop_cur: int | None,
    pop_cap: int | None,
    board_count: int,
    actions: list[dict[str, Any]],
    elapsed_s: float,
) -> None:
    if _logging_disabled():
        return
    try:
        base = _default_log_dir(cfg)
        today = _dt.date.today().isoformat()
        day_dir = base / today
        day_dir.mkdir(parents=True, exist_ok=True)
        path = day_dir / "decisions.jsonl"
        row = {
            "ts": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "node": node,
            "screen": view_screen,
            "target": f"{target_trait}:{target_count}" if target_trait else "",
            "cur": board_count,
            "lv": level,
            "pop": f"{pop_cur}/{pop_cap}" if (pop_cur is not None and pop_cap is not None) else "",
            "gold": gold,
            "hp": hp,
            "acts": [
                {
                    "type": a.get("type"),
                    "reason": str(a.get("reason") or "")[:120],
                }
                for a in actions[:4]
                if isinstance(a, dict)
            ],
            "dt_ms": int(elapsed_s * 1000),
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        _prune_old_logs(base, cfg.log_keep_days)
    except Exception:
        pass


def _write_summary_log(cfg: TraitQuestConfig, payload: dict[str, Any]) -> None:
    if _logging_disabled():
        return
    try:
        base = _default_log_dir(cfg)
        base.mkdir(parents=True, exist_ok=True)
        path = base / "summary.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        pass


def get_machine() -> TraitQuestStateMachine:
    global _MACHINE
    with _LOCK:
        if _MACHINE is None:
            cfg = load_config()
            progress = QuestProgressStore(cfg=cfg)
            _MACHINE = TraitQuestStateMachine(cfg=cfg, progress=progress)
        return _MACHINE


def reset_machine(
    cfg: TraitQuestConfig | None = None,
    progress: QuestProgressStore | None = None,
) -> TraitQuestStateMachine:
    global _MACHINE
    with _LOCK:
        new_cfg = cfg or load_config()
        new_prog = progress or QuestProgressStore(cfg=new_cfg)
        _MACHINE = TraitQuestStateMachine(cfg=new_cfg, progress=new_prog)
        return _MACHINE


def decide(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> tuple[str, dict[str, Any]]:
    del tools
    with _LOCK:
        machine = get_machine()
        view = parse_messages(messages)
        return machine.decide(view)


def decide_and_log(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any], float]:
    del tools
    with _LOCK:
        started = time.monotonic()
        machine = get_machine()
        view = parse_messages(messages)
        tool_name, tool_args = machine.decide(view)
        elapsed_s = round(time.monotonic() - started, 4)
        cur_cnt = (
            machine._board_trait_count(view, machine.ctx.target_trait)
            if machine.ctx.target_trait
            else 0
        )
        _write_decision_log(
            machine.cfg,
            view_screen=view.screen,
            node=view.node,
            target_trait=machine.ctx.target_trait,
            target_count=machine.ctx.target_count,
            gold=view.gold,
            hp=view.hp,
            level=view.level,
            pop_cur=view.pop_cur,
            pop_cap=view.pop_cap,
            board_count=cur_cnt,
            actions=[a for a in (tool_args.get("actions") or []) if isinstance(a, dict)],
            elapsed_s=elapsed_s,
        )
        return tool_name, tool_args, elapsed_s


def record_run_result(
    *,
    outcome: str | None,
    summary: dict[str, Any] | None,
    difficulty: str = "",
    run_id: str = "",
) -> dict[str, Any]:
    """整局结算后由 server/runs.py 或测试调用，更新任务完成状态并重置本局上下文。"""
    with _LOCK:
        machine = get_machine()
        final_traits: dict[str, int] = {}
        lineup = (summary or {}).get("lineup") or {}
        for row in lineup.get("traits") or []:
            if isinstance(row, dict) and row.get("name"):
                name = str(row["name"])
                cnt = int(row.get("count") or row.get("tier") or 0)
                if cnt > final_traits.get(name, 0):
                    final_traits[name] = cnt

        observed: dict[str, int] = dict(machine.ctx.best_board_counts)
        for k, v in machine.ctx.last_ready_counts.items():
            if v > observed.get(k, 0):
                observed[k] = v

        active_trait = machine.ctx.target_trait
        newly_done = machine.progress.record_run_result(
            cfg=machine.cfg,
            outcome=outcome,
            final_traits=final_traits,
            observed_max_traits=observed,
            active_trait=active_trait,
            difficulty=difficulty,
            run_id=run_id,
        )
        snap = machine.progress.snapshot(machine.cfg)
        payload = {
            "ts": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "run_id": run_id,
            "difficulty": difficulty,
            "outcome": outcome or "",
            "active_trait": active_trait,
            "final_traits": final_traits,
            "observed_max": observed,
            "newly_done": newly_done,
            "done": snap["done"],
            "total": snap["total"],
            "all_done": snap["all_done"],
        }
        _write_summary_log(machine.cfg, payload)
        machine.ctx.reset_run(keep_restarts=True, reason=f"settlement:{outcome or 'unknown'}")
        return payload


def all_quests_done() -> bool:
    with _LOCK:
        machine = get_machine()
        return bool(machine.cfg.stop_when_all_done and machine.progress.all_done(machine.cfg))


def wants_abandon() -> bool:
    with _LOCK:
        if _MACHINE is None:
            return False
        return bool(_MACHINE.ctx.want_restart and _MACHINE.cfg.auto_restart)


def mark_abandoned() -> None:
    with _LOCK:
        if _MACHINE is None:
            return
        reason = _MACHINE.ctx.restart_reason or "主动重开"
        _MACHINE.ctx.restarts_used += 1
        _MACHINE.ctx.reset_run(keep_restarts=True, reason=f"abandoned:{reason}")


def load_compact_rules() -> str:
    """加载面向 16K 显存预算本地模型的高密度精简规则卡（与通用 LLM 模式共用）。"""
    p = Path(__file__).resolve().parent.parent / "brain" / "prompts" / "compact_rules.md"
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def build_llm_quest_prompt(*, compact: bool = False, vision_mode: str = "always", guides=None) -> str:
    """为 LLM 模型生成当前未完成羁绊任务的目标说明（配合 session.py 置顶注入系统提示词）。"""
    from .catalog import get_trait_playbook, get_trait_spec

    with _LOCK:
        machine = get_machine()
        unfinished = machine.progress.unfinished(machine.cfg)
        snap = machine.progress.snapshot(machine.cfg)
    if not unfinished:
        return ""

    has_guides = guides is not None and bool(getattr(guides, "guides", None))
    lines = [
        f"## 本局核心目标：羁绊链路任务（进度 {snap['done']}/{snap['total']}）",
        "本局必须在 **A6 及以上职级通关整局**，并尽量在结算时激活以下 **未完成羁绊任务中的至少一项**（达成任一项且通关即计为完成）：",
    ]
    for t in unfinished:
        spec = get_trait_spec(t.trait)
        pb = get_trait_playbook(t.trait)
        parts: list[str] = [f"- **{t.trait} {t.count}档**"]
        if spec and spec.emblem:
            rec = "/".join(f"{a}+{b}" for a, b in spec.emblem_recipes[:2])
            parts.append(f"星徽:{spec.emblem}" + (f"({rec})" if rec else ""))
        if pb.carries:
            parts.append(f"主C:{'、'.join(pb.carries[:2])}")
        if pb.equip_recipes:
            eqs = "、".join(r[0] for r in pb.equip_recipes[:3])
            parts.append(f"核心装:{eqs}")
        if pb.roll_level_override is not None:
            parts.append(f"搜牌:{pb.roll_level_override}级")
        if pb.preferred_fillers:
            parts.append(f"挂件:{'、'.join(pb.preferred_fillers[:3])}")
        if spec and spec.members:
            pos_map = {"前台": "前", "后台": "后", "前后台": "双"}
            mem_txt = "、".join(f"{m.name}({m.cost}{pos_map.get(m.position, '')})" for m in spec.members)
            parts.append(f"成员:[{mem_txt}]")
        if has_guides:
            min_match = max(3, t.count - 2)
            ranked: list[tuple[int, int, int, int, Any]] = []
            for idx, g in enumerate(guides.guides):
                final_traits = (getattr(g, "stage_traits", None) or {}).get("final") or []
                if final_traits:
                    cnt = 0
                    for item in final_traits:
                        if isinstance(item, dict) and item.get("name") == t.trait:
                            cnt = max(cnt, int(item.get("count") or 0))
                    if cnt >= min_match:
                        in_title = 1 if t.trait in (getattr(g, "title", "") or "") else 0
                        ranked.append((1 if cnt >= t.count else 0, cnt, in_title, -idx, g))
                elif t.trait in (getattr(g, "traits", None) or []):
                    in_title = 1 if t.trait in (getattr(g, "title", "") or "") else 0
                    ranked.append((0, 0, in_title, -idx, g))
            if ranked:
                ranked.sort(reverse=True)
                preview = "、".join(
                    f"{g.code}({cnt}{t.trait}):{g.title}" if cnt > 0 else f"{g.code}:{g.title}"
                    for _, cnt, _, _, g in ranked[:3]
                )
                more = f" 等共{len(ranked)}篇" if len(ranked) > 3 else ""
                parts.append(f"攻略:[{preview}{more}]")
            else:
                parts.append(f"攻略:[无≥{min_match}{t.trait}专属攻略，勿硬套只顺带2人的攻略]")
        if t.trait == "治疗":
            parts.append(
                "专精套路:6治疗+2连击(8人口)=那刻夏(前台主C,带3个火力风暴潮[轮滑鞋+折叠小刀])"
                "+刻律德菈(后台)+灵砂/娜塔莎/白露/罗刹/藿藿/风堇;勿强上6奶配孤立单核(如单银狼)"
            )
        elif t.trait == "幻月游戏":
            parts.append(
                "专精套路:优先靠环境/幻月星徽(红钻+和平手枪)起步;绯英/火花主C+风堇/白露双生存位+"
                "昔涟(装永动机)+银狼LV.999/星期日/千冶•刃/不死途凑7档;无星徽且位面2未成型则果断止损重开"
            )
        lines.append(" | ".join(parts))

    lines.extend(
        [
            "### 开局与残局接管原则",
            "1. **1 位面开局与保经济**：投资环境（`environment_choice`）阶段先选通用强力或契合未完成目标的环境，**此时不要盲目锁死攻略**。进入 `1-1` 看到**初始发到手的角色 + 开局第一页商店（不要刷新！）**后，再根据实际牌面决定本局要完成的 1 个未完成目标羁绊。**第一位面敌人弱，1-1/1-2 等奖励节点不扣血不断连胜，严禁乱买非攻略无关卡、乱升星或买经验把金币花光**；就算当前不到 10 金也要忍住攒到 10 金起吃利息（绝不能以「现在没利息档」为由花光钱）。",
            "2. **2/3 位面或残局接管**：优先补场上**距离目标人数最近（差 1~2 人）且血量撑得住**的未完成羁绊；不在 2-5 后推倒重来，不留无关低费打工卡占格/卡人口。",
            "3. **通关优先、双核光环错开与双生存位保命**：A6 及以上高难节点（尤其 2/3 位面与首领战），队伍必须尽量凑齐 **2 个生存位**（如风堇、藿藿、符玄、砂金、罗刹、白露、娜塔莎、灵砂、真珠等），避免单奶/单盾暴毙断局；**拿到强力攻略骨架后善用「星徽 + 交叉羁绊」凑满目标 6/7 档**（比硬搜单体系 6 张卡稳得多）；**拿到第二个强力输出光环时优先给副 C，勿因怕覆盖主 C 而浪费**；血量<35 或连败时先合团队生存装、升星稳血，再凑最后 1~2 人。",
            "4. **站位、通拐、光环、武装箱与装备纠错**：`前` 站前台、`后` 站后台；**角色右上角亮起红点/红框即表示站位摆错，出战前必须修正**（例如刻律德菈等后台角色不要放前台）；**备战席「武装箱/道具」里预览的可选装备在开箱前不算已拥有，不能直接用于合成**；**有目标/攻略卡在备战席时，优先换下前台无关卡或打工卡**，不要因格子满就把核心卡晾在备战席；**昔涟等高价值通拐勿乱卖，昔涟优先装「永动机」上场**（试用昔涟不戴永动机放不出终结技）；**主角光环优先按已挂攻略决定**（除非攻略指定给辅助，否则勿误给辅助），拿不准时基于攻略思路判断该不该刷新光环、不刷新时当前光环给谁最优，且勿重复覆盖已带光环（蓝星）的角色（弹 `spotlight_replace` 时先取消改选）；每个角色**最多装 3 件装备**，穿戴前先确认目标未满格；星徽材料（红/蓝钻）优先留给目标星徽，**星徽不能装给原本已有该羁绊的角色**（失败立刻换人，勿反复重试）。",
            "5. **3-7 最终首领未达标直接重开**：到达 `3-7`（最终首领战）备战结束时，如果把能花的钱花完、能上的目标卡和星徽都上完后，**仍未激活任何一个未完成羁绊任务的目标档位**（也无法再凑齐），**不要浪费时间出战打首领**，直接调用 `{\"type\":\"key\",\"key\":\"escape\",\"reason\":\"3-7 未达成任务目标，直接重开\"}` 唤出中断确认框放弃并结算重开。",
            "6. **战前配队复核**：每节点首次准备出战前，程序会暂缓出战 1 次提醒你复核当前配队——请重点检查前台/后台是否混入非目标羁绊的无关卡（如非本阵容的桂乃芬等打工卡浪费宝贵格子）、备战席有无更合适的目标/攻略卡可替换、站位红点及双生存位是否齐全，调整妥当或确认最优后再出战。",
        ]
    )
    banned_aff = tuple(getattr(machine.cfg, "banned_affixes", ()) or ())
    banned_comp = tuple(getattr(machine.cfg, "banned_companions", ()) or ())
    if banned_aff or banned_comp:
        ban_parts: list[str] = []
        if banned_aff:
            ban_parts.append(f"敌人词条含 [{'、'.join(banned_aff)}]")
        if banned_comp:
            ban_parts.append(f"奇遇伙伴含 [{'、'.join(banned_comp)}]")
        lines.append(
            f"7. **开局恶劣 debuff 直接重开**：进入位面 1（尤其 `1-1`~`1-3`）时，若读到{'或'.join(ban_parts)}，"
            "直接调用 `{\"type\":\"key\",\"key\":\"escape\",\"reason\":\"开局恶劣 debuff，直接重开\"}` 放弃并结算重开，不要硬撑。"
        )
    lines.append(
        "8. **位面 2 无望止损重开**：进入位面 2 后（尤其 `2-3`~`2-7`），若判断本局明显无希望通关或凑齐任一未完成任务"
        "（例如：血量过低 `< 30` 且战力崩盘/连败、或距所有未完成任务仍差 `≥ 3` 人且经济见底无成形主 C），"
        "不要硬耗时间，直接调用 `{\"type\":\"key\",\"key\":\"escape\",\"reason\":\"位面 2 无望，止损重开\"}` 放弃并结算重开。"
    )
    if has_guides:
        lines.extend(
            [
                "### 选定目标后必须选攻略并挂上",
                "1. **先看开局发牌与首店（不刷新）定目标，再选攻略**：看到初始手牌和第一页商店（不刷新）选定目标羁绊后，立刻用该羁绊调用 `lookup(what=\"guides\", query=\"<目标羁绊>\")` 挑候选（若清单里只有 1 篇，直接 `lookup(what=\"guide\", query=\"Gxx\")` 看全文）。**所挂攻略的最终阵容该羁绊人数必须接近目标档位，不要硬套只顺带 2 人的无关攻略**（如无合适专属攻略，则直接按上方目标成员与挂件自行配队，不要为了挂攻略而跑偏）。",
                "2. **挂上攻略照着走**：选定最契合当前发牌/环境/星徽的一篇后，**在本次 `act` 的 `guide` 字段填入攻略编号（如 `\"Gxx\"`）**。挂上后每回合「当前状态」都会常驻显示该攻略的最终阵容、前中期过渡、站位和装备顺序，且 `roll` 会自动停在攻略缺卡上。",
                "3. **严格按已挂攻略配队**：优先凑齐攻略最终阵容里的核心卡与挂件，**商店里非攻略/非目标羁绊卡原则上不买**；**备战席上用不到的无关角色趁早卖掉换金币吃利息，不要等格子满了才被迫卖**；站位和装备尽量按攻略走；中途因发牌/血量需要切换目标时，先查新攻略再更新 `guide` 字段。",
            ]
        )
    lines.extend(
        [
            "### 调用与输出节奏",
            "- 尽量把独立的 `buy` / `sell` / `move` / `compose` / `equip` 合并到一次 `act`（用名字操作不受装备栏重排影响）。",
            "- **同组 `actions` 里 `mark` 只能写在第一项**；后续要点击按钮（如「确认」）一律用 `{\"type\":\"click_text\",\"text\":\"确认\"}`。",
        ]
    )
    if compact:
        lines.append("- **思考与输出节奏**：先简短核算经济/利息、血量、核心卡与站位再决策；`analysis` 保持精炼直给结论与依据，`reason` 写短句，不复述已知面板数字。")
    else:
        lines.append("- **思考与输出节奏**：关键节点（升人口、D 牌、转阵、止损、光环/星徽分配）先权衡经济、血量与阵容上限再给操作；`analysis` 写清判断依据与取舍，`reason` 简明。")
    lines.append("- 上表已给出目标成员、星徽配方与核心装，勿重复 `lookup trait`；锁死目标后把当前目标、所挂攻略编号和差谁记进 `run_notes`。")
    if compact:
        lines.append("- **精简上下文已开启**：`条目说明` 默认仅列费用/站位/定位/羁绊以控制显存预算；确需看某张关键卡技能数值时再按需调用 `lookup role`。")
    if vision_mode in ("auto", "off"):
        lines.append("- **以客户端结构化识别为准**：常规回合仅发送客户端固定识别后的文字（避免视觉误认与传图延迟）；遇异常或确需核对画面时才补图或由你调用 `recheck`/`zoom`。")
    return "\n".join(lines)


def optimize_system_for_trait_quest(
    system: str,
    quest_prompt: str,
    *,
    use_guides: bool = False,
    has_guides: bool = False,
    use_memories: bool = False,
    has_memories: bool = False,
    compact: bool = False,
    vision_mode: str = "always",
) -> str:
    """将羁绊任务目标置顶，并裁掉对当前内置 LLM trait_quest 运行无效的提示词噪音。"""
    if not quest_prompt.strip():
        return system
    out = system
    # 1) 统一开头一句话目标，避免与末尾附加目标打架
    out = out.replace(
        "目标是通关,并尽量少掉血。",
        "目标是:**在 A6 及以上职级通关整局,并激活至少一项下方未完成的羁绊任务。**",
        1,
    )
    # 2) 移除仅针对外部 MCP agent 的段落
    out = re.sub(r"\n经 MCP 接入的外部 agent[^\n]*\n", "\n", out)
    # 3) 完全没有攻略库时去掉攻略 lookup 说明；compact 且未开全局 use_guides 时裁掉全量攻略目录以省显存（目标清单已按羁绊列出匹配编号）
    if not (use_guides or has_guides):
        out = re.sub(r"- guides:[^\n]*\n", "", out)
        out = re.sub(r"- guide:[^\n]*\n", "", out)
        out = re.sub(r"- equipment:[^\n]*\n", "", out)
        out = re.sub(r"攻略是玩家实战分享的完整阵容。[\s\S]*?(?=\n## )", "", out)
        out = re.sub(r"## 攻略目录\s*\n+同一主 C 的排在一起。\s*\n+\(攻略没有开启\)\s*\n*", "", out)
    elif not use_guides:
        # 仅 trait_quest 按需挂载攻略：保留 lookup guides/guide/equipment 说明，但裁掉全量攻略目录防止显存暴涨
        out = re.sub(r"## 攻略目录\s*\n+同一主 C 的排在一起。[\s\S]*?(?=\n## )", "", out)
    # 4) 完全没有记忆库时去掉 memory lookup 说明；compact 且未开全局 use_memories 时裁掉整段通用经验以省显存（仍保留条件召回与 lookup memory）
    if not (use_memories or has_memories):
        out = re.sub(r"- memory:[^\n]*\n", "", out)
    elif compact and not use_memories:
        out = re.sub(r"## 通用经验\s*\n[\s\S]*?(?=\n## )", "", out)
    # 5) compact 模式（面向 16K 显存预算的本地引擎）：用高密度精简规则卡替代 30KB 完整 rules.md
    if compact and "## 规则卡" in out:
        compact_rules = load_compact_rules()
        if compact_rules:
            head, _ = out.split("## 规则卡", 1)
            out = f"{head.rstrip()}\n\n## 规则卡\n\n{compact_rules}"
    # 5.5) auto/off 视觉模式：避免系统提示词声称「每轮附当前截图」误导模型以为漏图
    if vision_mode in ("auto", "off"):
        out = out.replace("每轮附当前截图。", "常规回合仅发客户端识别后的结构化文字，异常或主动 `recheck`/`zoom` 时才附截图。")
        out = out.replace("截图是一手事实,程序识别只是帮你少看几眼。", "客户端对固定 UI 的识别结果为准；若出现「认不出」会先尝试点开重识别。")
    # 6) 把核心任务说明置顶（紧跟角色定位首段，在「## 你看到的内容」之前）
    marker = "## 你看到的内容"
    if marker in out:
        head, tail = out.split(marker, 1)
        out = f"{head.rstrip()}\n\n{quest_prompt.strip()}\n\n{marker}{tail}"
    else:
        out = f"{quest_prompt.strip()}\n\n{out}"
    return re.sub(r"\n{3,}", "\n\n", out)


def get_status() -> dict[str, Any]:
    with _LOCK:
        machine = get_machine()
        return machine.status()
