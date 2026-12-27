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


def get_status() -> dict[str, Any]:
    with _LOCK:
        machine = get_machine()
        return machine.status()
