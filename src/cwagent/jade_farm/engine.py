"""线程安全的 jade_farm 引擎入口与按局 JSONL 日志（接口与 cwagent.rulebot.engine 对齐）。"""

from __future__ import annotations

import atexit
import datetime as _dt
import json
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import JadeFarmConfig, load_config
from .knowledge import JADE, WATER_BIRD, is_five_cost_role, is_jade, is_water_bird
from .parser import GameView, UnitSlot, parse_messages
from .state_machine import JadeFarmStateMachine, JadePhase

_LOCK = threading.RLock()
_MACHINE: JadeFarmStateMachine | None = None

_ENV_LOG_DIR = "CWAGENT_JADE_FARM_LOG_DIR"
_ENV_DISABLE_LOG = "CWAGENT_DISABLE_JADE_FARM_LOG"
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ERR_KEYWORDS = (
    "刷新失败", "金币不足", "买不进", "不能出售", "不能刷新",
    "无法购买", "无法刷新", "不可使用", "是空的", "已耗尽",
)
_NOISE_KEYWORDS = ("相比上一轮已移除", "确认按钮现在是灰色的", "「确认」按钮现在是灰色的")


def _logging_disabled() -> bool:
    val = os.environ.get(_ENV_DISABLE_LOG, "").strip().lower()
    return val in ("1", "true", "yes", "on")


def _default_log_dir(cfg: JadeFarmConfig | None = None) -> Path:
    env_dir = os.environ.get(_ENV_LOG_DIR, "").strip()
    if env_dir:
        return Path(env_dir)
    if cfg and cfg.log_path:
        p = Path(cfg.log_path)
        if p.suffix.lower() in (".log", ".jsonl"):
            return p.parent / p.stem
        return p
    try:
        from .. import paths

        return paths.data_dir() / "jade_farm"
    except Exception:
        return Path("data") / "jade_farm"


def _node_tuple(node: str) -> tuple[int, int]:
    m = re.match(r"^\s*(\d+)\s*-\s*(\d+)", node or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _portal_tier(cfg: JadeFarmConfig, portal: str) -> str:
    if not portal:
        return ""
    if any(p in portal for p in cfg.preferred_portals):
        return "preferred"
    if any(p in portal for p in cfg.acceptable_portals):
        return "acceptable"
    return ""


def _extract_error(text: str) -> str:
    """只取工具执行反馈中的明确失败短语，避免把卡牌描述与界面 diff 当错误。"""
    if not text:
        return ""
    hits: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("(") or any(k in s for k in _NOISE_KEYWORDS):
            continue
        if any(k in s for k in _ERR_KEYWORDS):
            hits.append(s)
    if not hits:
        return ""
    return " | ".join(hits[:2])[:160]


def _summarize_action(action: dict[str, Any]) -> str:
    typ = str(action.get("type") or "")
    reason = str(action.get("reason") or "")
    if typ == "buy":
        m = re.search(r"购入\s*([^\s；;]+)", reason)
        return f"buy:{m.group(1)}" if m else f"buy:slot{action.get('slot', '?')}"
    if typ == "sell":
        m = re.search(r"出售备战席无用角色\s*([^\s（(]+)", reason)
        if m:
            return f"sell:{m.group(1)}"
        return f"sell:{action.get('zone', '?')}[{action.get('index', '?')}]"
    if typ == "move":
        return f"move:{action.get('zone', '?')}[{action.get('index', '?')}]->{action.get('to_zone', '?')}[{action.get('to_index', '?')}]"
    if typ == "buy_exp":
        times = int(action.get("times") or 1)
        return f"buy_exp*{times}" if times > 1 else "buy_exp"
    if typ == "wait":
        return f"wait:{action.get('seconds', '?')}s"
    if typ == "key":
        return f"key:{action.get('key', '?')}"
    if typ == "click_text":
        return f"click:{action.get('text', '?')}"
    if typ == "click":
        if "刷新光环卡" in reason:
            m = re.search(r"\((\d+/\d+)\)", reason)
            return f"click:刷新光环({m.group(1)})" if m else "click:刷新光环"
        if "单卡免费刷新" in reason:
            m = re.search(r"当前\s*(\d+)\s*张", reason)
            return f"click:刷策略({m.group(1)})" if m else "click:刷策略"
        for pat in (r"选择投资环境：([^；;]+)", r"选择投资策略：([^；;]+)", r"暂选「([^」]+)」", r"选中补给组：([^；;]+)", r"选中遭遇奖励：([^；;]+)"):
            m = re.search(pat, reason)
            if m:
                return f"click:{m.group(1)}"
        if "社交达人" in reason or "社交大师" in reason:
            return "click:社交光环"
        if "mark" in action:
            return f"click:m{action['mark']}"
        return f"click:({action.get('x')},{action.get('y')})"
    if typ == "drag":
        return "drag:水鸟->主角" if "知更鸟" in reason else "drag"
    if typ == "pause":
        return f"pause:{reason[:80]}"
    return typ or "unknown"


@dataclass
class _ActiveRun:
    run_id: int
    ctx_seq: int
    path: Path
    rel_path: str
    started_at: str
    started_mono: float
    steps: int = 0
    portal: str = ""
    strategies: list[str] = field(default_factory=list)
    wb: bool = False
    soc: bool = False
    sp: int = 0
    portal_tier: str = ""
    max_lv: int | None = None
    max_node: str = ""
    min_hp: int | None = None
    jade_max_stars: int = 0
    jade_3star: bool = False
    gold_at_spotlight: int | None = None
    spotlight_gold_spent: int = 0
    refresh: int = 0
    spotlight_rerolls: int = 0
    buy_exp_count: int = 0
    refresh_by_node: dict[str, int] = field(default_factory=dict)
    buys: int = 0
    sells: int = 0
    pauses: int = 0
    last_phase: str = ""
    last_screen: str = ""
    last_ts: str = ""
    last_action_reason: str = ""


class JadeRunLogger:
    """按局写入 JSONL 明细 + summary.jsonl 单行索引，并按天清理过期日志。"""

    def __init__(self, *, log_dir: Path | None = None, keep_days: int = 7) -> None:
        self._explicit_dir = log_dir
        self._keep_days = max(1, int(keep_days))
        self._active: _ActiveRun | None = None
        self._next_run_id = 1
        self._last_cleanup_day = ""

    def _root(self, cfg: JadeFarmConfig | None = None) -> Path:
        return self._explicit_dir if self._explicit_dir is not None else _default_log_dir(cfg)

    def _keep(self, cfg: JadeFarmConfig | None = None) -> int:
        if cfg is not None:
            return max(1, int(cfg.log_keep_days))
        return self._keep_days

    def _maybe_cleanup(self, root: Path, today: _dt.date, keep_days: int) -> None:
        day_str = today.isoformat()
        if self._last_cleanup_day == day_str:
            return
        self._last_cleanup_day = day_str
        cutoff = today - _dt.timedelta(days=keep_days - 1)
        if not root.exists():
            return
        for child in root.iterdir():
            if not child.is_dir() or not _DATE_DIR_RE.match(child.name):
                continue
            try:
                child_date = _dt.date.fromisoformat(child.name)
            except ValueError:
                continue
            if child_date < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        summary_path = root / "summary.jsonl"
        if summary_path.exists():
            try:
                kept: list[str] = []
                changed = False
                for line in summary_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        ts_day = str(obj.get("ts") or "")[:10]
                        if _DATE_DIR_RE.match(ts_day) and _dt.date.fromisoformat(ts_day) < cutoff:
                            changed = True
                            continue
                    except Exception:
                        pass
                    kept.append(line)
                if changed:
                    tmp = summary_path.with_suffix(".jsonl.tmp")
                    tmp.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8")
                    tmp.replace(summary_path)
            except OSError:
                pass

    def _append_json(self, path: Path, payload: dict[str, Any]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _open_run(self, root: Path, ctx_seq: int, now: _dt.datetime, keep_days: int) -> _ActiveRun:
        self._maybe_cleanup(root, now.date(), keep_days)
        run_id = self._next_run_id
        self._next_run_id += 1
        day_dir = now.strftime("%Y-%m-%d")
        hhmmss = now.strftime("%H%M%S")
        candidate = root / day_dir / f"run_{hhmmss}_{run_id:04d}.jsonl"
        suffix = 2
        while candidate.exists():
            candidate = root / day_dir / f"run_{hhmmss}_{run_id:04d}_{suffix}.jsonl"
            suffix += 1
        rel = candidate.relative_to(root).as_posix()
        return _ActiveRun(
            run_id=run_id,
            ctx_seq=ctx_seq,
            path=candidate,
            rel_path=rel,
            started_at=now.strftime("%Y-%m-%d %H:%M:%S"),
            started_mono=time.monotonic(),
            last_ts=now.strftime("%Y-%m-%d %H:%M:%S"),
        )

    def _ensure_run(self, root: Path, ctx_seq: int, now: _dt.datetime, keep_days: int) -> _ActiveRun:
        if self._active is None:
            self._active = self._open_run(root, ctx_seq, now, keep_days)
        return self._active

    def finalize(self, *, end_reason: str, cfg: JadeFarmConfig | None = None, now: _dt.datetime | None = None) -> None:
        active = self._active
        if active is None:
            return
        self._active = None
        if active.steps <= 0:
            return
        root = self._root(cfg)
        dt_now = now or _dt.datetime.now()
        ts = dt_now.strftime("%Y-%m-%d %H:%M:%S")
        dur_s = round(max(0.0, time.monotonic() - active.started_mono), 1)
        reason = end_reason or active.last_action_reason or "ended"
        self._append_json(
            active.path,
            {
                "ts": ts,
                "event": "run_end",
                "run": active.run_id,
                "reason": reason,
                "steps": active.steps,
                "dur_s": dur_s,
            },
        )
        self._append_json(
            root / "summary.jsonl",
            {
                "ts": ts,
                "started_at": active.started_at,
                "dur_s": dur_s,
                "run": active.run_id,
                "file": active.rel_path,
                "end_reason": reason,
                "steps": active.steps,
                "portal": active.portal,
                "portal_tier": active.portal_tier,
                "strategies": active.strategies,
                "wb": active.wb,
                "soc": active.soc,
                "sp": active.sp,
                "max_lv": active.max_lv,
                "max_node": active.max_node,
                "min_hp": active.min_hp,
                "gold_at_spotlight": active.gold_at_spotlight,
                "spotlight_gold_spent": active.spotlight_gold_spent,
                "jade_max_stars": active.jade_max_stars,
                "jade_3star": active.jade_3star,
                "refresh": active.refresh,
                "spotlight_rerolls": active.spotlight_rerolls,
                "buy_exp_count": active.buy_exp_count,
                "refresh_by_node": active.refresh_by_node,
                "buys": active.buys,
                "sells": active.sells,
                "pauses": active.pauses,
                "last_phase": active.last_phase,
                "last_screen": active.last_screen,
            },
        )

    def record_decision(
        self,
        *,
        cfg: JadeFarmConfig,
        view: GameView,
        tool_args: dict[str, Any],
        ctx_seq_before: int,
        ctx_seq_after: int,
        reset_reason: str,
        phase_after: str,
        sp_period: int,
        soc_acquired: bool,
        jade_done: bool,
        spotlight_gold_spent: int = 0,
        elapsed_s: float = 0.0,
        now: _dt.datetime | None = None,
    ) -> None:
        if self._explicit_dir is None and _logging_disabled():
            return
        root = self._root(cfg)
        keep_days = self._keep(cfg)
        dt_now = now or _dt.datetime.now()
        ts = dt_now.strftime("%Y-%m-%d %H:%M:%S")

        reset_happened = ctx_seq_after != ctx_seq_before
        end_after_write = reset_happened and view.screen in ("quit_dialog", "abandon_confirm")
        if reset_happened and not end_after_write:
            self.finalize(end_reason=reset_reason or "run_reset", cfg=cfg, now=dt_now)

        active = self._ensure_run(root, ctx_seq_after if not end_after_write else ctx_seq_before, dt_now, keep_days)

        actions = [a for a in (tool_args.get("actions") or []) if isinstance(a, dict)]
        act_strs = [_summarize_action(a) for a in actions]
        act_types = {str(a.get("type") or "") for a in actions}
        is_pause = "pause" in act_types
        is_restart = any(
            "放弃并结算重开" in str(a.get("reason") or "")
            or "返回备战后放弃重开" in str(a.get("reason") or "")
            for a in actions
        )
        phase_changed = bool(active.last_phase and active.last_phase != phase_after and not end_after_write)

        if is_pause:
            event = "pause"
        elif is_restart:
            event = "restart"
        elif phase_changed:
            event = "phase"
        else:
            event = "decision"

        jade_stars = view.max_stars_of(lambda u: is_jade(u.name))
        has_wb = any(is_water_bird(u.name) for u in view.all_units())
        note = _extract_error(view.last_tool_text)

        entry: dict[str, Any] = {
            "ts": ts,
            "event": event,
            "run": active.run_id,
            "node": view.node,
            "phase": phase_after,
            "screen": view.screen or "unknown",
            "acts": act_strs,
        }
        if view.level is not None:
            entry["lv"] = view.level
        if view.pop_cur is not None and view.pop_cap is not None:
            entry["pop"] = f"{view.pop_cur}/{view.pop_cap}"
        if view.gold is not None:
            entry["gold"] = view.gold
        if view.hp is not None:
            entry["hp"] = view.hp
        if sp_period:
            entry["sp"] = sp_period
        if soc_acquired:
            entry["soc"] = True
        if jade_stars > 0 or jade_done:
            entry["jade"] = "3*" if jade_done else f"{jade_stars}*"
        if elapsed_s > 0:
            entry["dt_ms"] = round(elapsed_s * 1000, 1)
        if note:
            entry["note"] = note
        if event in ("pause", "restart"):
            entry["reason"] = str((actions[0].get("reason") if actions else "") or tool_args.get("analysis") or "")[:200]
        elif event == "phase":
            entry["prev_phase"] = active.last_phase

        self._append_json(active.path, entry)

        # 更新本局统计
        active.steps += 1
        active.last_ts = ts
        active.last_screen = view.screen or "unknown"
        if not end_after_write:
            active.last_phase = phase_after
        if view.portal and not active.portal:
            active.portal = view.portal
            active.portal_tier = _portal_tier(cfg, view.portal)
        for a in actions:
            r = str(a.get("reason") or "")
            if not active.portal:
                m = re.search(r"选择投资环境：([^；;]+)", r)
                if m:
                    active.portal = m.group(1)
                    active.portal_tier = _portal_tier(cfg, active.portal)
            m_st = re.search(r"选择投资策略：([^；;]+)", r)
            if m_st:
                name = m_st.group(1)
                if name not in active.strategies and len(active.strategies) < 6:
                    active.strategies.append(name)
            t = str(a.get("type") or "")
            if "刷新光环卡" in r and t == "click":
                active.spotlight_rerolls += 1
            if t == "refresh":
                active.refresh += 1
                if view.node:
                    active.refresh_by_node[view.node] = active.refresh_by_node.get(view.node, 0) + 1
            elif t == "buy_exp":
                active.buy_exp_count += int(a.get("times") or 1)
            elif t == "buy":
                active.buys += 1
            elif t == "sell":
                active.sells += 1
            elif t == "pause":
                active.pauses += 1
                active.last_action_reason = f"paused:{r[:120]}"
        if view.screen == "spotlight_choice" and active.gold_at_spotlight is None and view.gold is not None:
            active.gold_at_spotlight = view.gold
        active.spotlight_gold_spent = max(active.spotlight_gold_spent, spotlight_gold_spent)
        if view.hp is not None and (active.min_hp is None or view.hp < active.min_hp):
            active.min_hp = view.hp
        if has_wb:
            active.wb = True
        if soc_acquired:
            active.soc = True
        if sp_period:
            active.sp = sp_period
        if view.level is not None and (active.max_lv is None or view.level > active.max_lv):
            active.max_lv = view.level
        if view.node and _node_tuple(view.node) >= _node_tuple(active.max_node):
            active.max_node = view.node
        if jade_stars > active.jade_max_stars:
            active.jade_max_stars = jade_stars
        if jade_done:
            active.jade_3star = True

        if end_after_write:
            self.finalize(end_reason=reset_reason or "abandoned", cfg=cfg, now=dt_now)


_LOGGER = JadeRunLogger()


def _finalize_on_exit() -> None:
    """进程被正常关闭时兜底写入 summary，避免中断导致本局无记录。"""
    with _LOCK:
        if _MACHINE is not None:
            _LOGGER.finalize(end_reason="process_exit", cfg=_MACHINE.cfg)


atexit.register(_finalize_on_exit)


def get_machine(cfg: JadeFarmConfig | None = None) -> JadeFarmStateMachine:
    global _MACHINE
    with _LOCK:
        if _MACHINE is None or cfg is not None:
            if _MACHINE is not None:
                _LOGGER.finalize(end_reason="machine_reset", cfg=_MACHINE.cfg)
            _MACHINE = JadeFarmStateMachine(cfg or load_config())
        return _MACHINE


def reset_machine(cfg: JadeFarmConfig | None = None) -> JadeFarmStateMachine:
    global _MACHINE
    with _LOCK:
        if _MACHINE is not None:
            _LOGGER.finalize(end_reason="machine_reset", cfg=_MACHINE.cfg)
        _MACHINE = JadeFarmStateMachine(cfg or load_config())
        return _MACHINE


def _should_delegate_g1(machine: JadeFarmStateMachine, view: GameView) -> bool:
    return machine.should_delegate_g1(view)


def _water_bird_owned(view: GameView) -> bool:
    return any(is_water_bird(u.name) for u in view.all_units())


def _pick_water_bird_supply_actions(view: GameView) -> list[dict[str, Any]] | None:
    """补给界面出现知更鸟•晴歌且尚未拥有时优先拿（2-9 前买到即可）。"""
    if _water_bird_owned(view):
        return None
    card = next(
        (
            c for c in view.choices
            if is_water_bird(c.title) or ("知更鸟" in f"{c.title} {c.desc}" and "晴歌" in f"{c.title} {c.desc}")
        ),
        None,
    )
    if card is None:
        return None
    if card.x is not None and card.y is not None:
        pick = {"type": "click", "x": card.x, "y": card.y, "reason": f"选中补给组：{card.title}"}
    elif card.mark is not None:
        pick = {"type": "click", "mark": card.mark, "reason": f"选中补给组：{card.title}"}
    else:
        pick = {"type": "click_text", "text": card.title, "reason": f"选中补给组：{card.title}"}
    return [
        pick,
        {"type": "wait", "seconds": 0.35, "reason": "等待补给确认按钮激活"},
        {"type": "click_text", "text": "确认", "reason": "确认补给选择"},
    ]


def _sellable_bench_for_water_bird(view: GameView, g1_targets: set[str]) -> UnitSlot | None:
    cands = []
    for u in view.bench_units():
        if u.fixed or u.is_item or not u.name or u.name in ("认不出", "未知"):
            continue
        if is_water_bird(u.name) or is_jade(u.name) or is_five_cost_role(u.name, u.cost):
            continue
        if u.name in g1_targets:
            continue
        cands.append(u)
    if not cands:
        return None
    cands.sort(key=lambda u: (u.stars, u.cost or 1, -u.index))
    return cands[0]


def _inject_water_bird_buy(
    actions: list[dict[str, Any]],
    view: GameView,
    g1_targets: set[str],
) -> list[dict[str, Any]]:
    """G1 阶段商店出现知更鸟•晴歌时顺手买下，不为此牺牲战力/经济。"""
    if _water_bird_owned(view):
        return actions
    shop_wb = [s for s in view.shop if not s.empty and s.name and is_water_bird(s.name)]
    if not shop_wb:
        return actions
    already = {a.get("slot") for a in actions if a.get("type") == "buy"}
    wb_slot = next((s for s in shop_wb if s.slot not in already), None)
    if wb_slot is None:
        return actions
    cost = wb_slot.cost if wb_slot.cost is not None else 2
    if view.gold is not None and view.gold < cost:
        return actions
    buy_action = {
        "type": "buy",
        "slot": wb_slot.slot,
        "reason": f"G1 阶段顺手购入 {WATER_BIRD}（2-9 前买到即可）",
    }
    if view.empty_slots("bench"):
        return [buy_action, *actions]
    victim = _sellable_bench_for_water_bird(view, g1_targets)
    if victim is None:
        return actions
    sell_action = {
        "type": "sell",
        "zone": victim.zone,
        "index": victim.index,
        "reason": f"为购入 {WATER_BIRD} 腾格，出售 {victim.zone}[{victim.index}] {victim.name}",
    }
    return [sell_action, buy_action, *actions]


def _g1_decide(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    view: GameView,
) -> tuple[str, dict[str, Any]]:
    """调用内置 G1 攻略引擎打战力/经济；顺手买水鸟，并兜底保护水鸟、翡翠与 5 费锚点不被误卖。"""
    from ..rulebot import engine as rulebot_engine

    rulebot_engine.set_extra_protected((WATER_BIRD, JADE))
    tool_name, tool_args = rulebot_engine.decide(messages, tools)
    protected = {
        (u.zone, u.index)
        for u in view.all_units()
        if is_water_bird(u.name) or is_jade(u.name) or is_five_cost_role(u.name, u.cost)
    }
    actions = [
        a for a in (tool_args.get("actions") or [])
        if isinstance(a, dict)
        and not (a.get("type") == "sell" and (a.get("zone"), a.get("index")) in protected)
    ]
    if view.screen == "supply":
        wb_actions = _pick_water_bird_supply_actions(view)
        if wb_actions is not None:
            return tool_name, {
                **tool_args,
                "analysis": f"G1 阶段补给优先拿 {WATER_BIRD}（2-9 前买到即可）",
                "actions": wb_actions,
            }
    elif view.screen == "prepare" and not any(a.get("type") == "pause" for a in actions):
        g1_targets = set(getattr(rulebot_engine, "_G1_TARGETS", {}) or {})
        actions = _inject_water_bird_buy(actions, view, g1_targets)
    if not actions:
        actions = [{"type": "ready", "reason": "G1 阶段保护核心卡，跳过出售动作"}]
    return tool_name, {**tool_args, "actions": actions}


def _decide_with_machine(
    machine: JadeFarmStateMachine,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    view: GameView,
) -> tuple[str, dict[str, Any]]:
    machine.observe(view)
    if _should_delegate_g1(machine, view):
        try:
            return _g1_decide(messages, tools, view)
        except Exception:
            pass
    else:
        from ..rulebot import engine as rulebot_engine

        if rulebot_engine._EXTRA_PROTECTED:
            rulebot_engine.set_extra_protected(())
    return machine.decide(view)


def decide(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> tuple[str, dict[str, Any]]:
    """与 cwagent.rulebot.engine.decide 签名一致：返回 (tool_name, tool_args)。"""
    with _LOCK:
        machine = get_machine()
        view = parse_messages(messages)
        return _decide_with_machine(machine, messages, tools, view)


def decide_and_log(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any], float]:
    """执行一次决策并写入按局 JSONL 日志，返回 (tool_name, tool_args, elapsed_s)。"""
    with _LOCK:
        started = time.monotonic()
        machine = get_machine()
        seq_before = machine.ctx.run_seq
        view = parse_messages(messages)
        tool_name, tool_args = _decide_with_machine(machine, messages, tools, view)
        elapsed_s = round(time.monotonic() - started, 4)
        _LOGGER.record_decision(
            cfg=machine.cfg,
            view=view,
            tool_args=tool_args,
            ctx_seq_before=seq_before,
            ctx_seq_after=machine.ctx.run_seq,
            reset_reason=machine.ctx.last_reset_reason,
            phase_after=machine.ctx.phase.value,
            sp_period=machine.ctx.specialist_period if machine.ctx.specialist_acquired else 0,
            soc_acquired=machine.ctx.social_acquired,
            jade_done=machine.ctx.jade_3star_done,
            spotlight_gold_spent=machine.ctx.spotlight_gold_spent,
            elapsed_s=elapsed_s,
        )
        return tool_name, tool_args, elapsed_s


def wants_abandon() -> bool:
    """供 orchestrator/loop.py 在 quit_dialog 时查询：当前是否是 jade_farm 主动发起的重开。"""
    with _LOCK:
        if _MACHINE is None:
            return False
        return bool(_MACHINE.ctx.want_restart and _MACHINE.cfg.auto_restart)


def fast_start_skip_scout() -> bool:
    """供 orchestrator/loop.py 查询：选定开局环境前或重开中跳过开局全局侦察。"""
    with _LOCK:
        machine = get_machine()
        return bool(
            machine.cfg.fast_start
            and (machine.ctx.want_restart or machine.ctx.phase == JadePhase.REROLL_START)
        )


def mark_abandoned() -> None:
    """loop.py 在 quit_dialog 点击「放弃并结算」后调用，递增重开计数并清空本局状态。"""
    with _LOCK:
        if _MACHINE is None:
            return
        reason = _MACHINE.ctx.restart_reason or "主动重开"
        end_reason = f"abandoned:{reason}"
        _LOGGER.finalize(end_reason=end_reason, cfg=_MACHINE.cfg)
        _MACHINE.ctx.restarts_used += 1
        _MACHINE.ctx.reset_run(keep_restarts=True, reason=end_reason)
