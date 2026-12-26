"""完美投影仪 + 阿哈刷钱模式：线程安全入口与按日 JSONL 日志（接口与 jade_farm.engine 对齐）。"""

from __future__ import annotations

import atexit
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
from .config import ProjectorFarmConfig, load_config
from .state_machine import ProjectorFarmStateMachine

_LOCK = threading.RLock()
_MACHINE: ProjectorFarmStateMachine | None = None

_ENV_LOG_DIR = "CWAGENT_PROJECTOR_FARM_LOG_DIR"
_ENV_DISABLE_LOG = "CWAGENT_DISABLE_PROJECTOR_FARM_LOG"
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STARTED_MONO = time.monotonic()
_STARTED_AT = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
_STEPS = 0


def _logging_disabled() -> bool:
    val = os.environ.get(_ENV_DISABLE_LOG, "").strip().lower()
    return val in ("1", "true", "yes", "on")


def _log_dir(cfg: ProjectorFarmConfig | None = None) -> Path:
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

        return paths.data_dir() / "projector_farm"
    except Exception:
        return Path("data") / "projector_farm"


def _cleanup_old(root: Path, keep_days: int) -> None:
    if not root.exists():
        return
    cutoff = _dt.date.today() - _dt.timedelta(days=max(1, int(keep_days)) - 1)
    for child in root.iterdir():
        if not child.is_dir() or not _DATE_DIR_RE.match(child.name):
            continue
        try:
            if _dt.date.fromisoformat(child.name) < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except ValueError:
            continue


def _summarize_action(action: dict[str, Any]) -> str:
    typ = str(action.get("type") or "")
    reason = str(action.get("reason") or "")
    if typ == "click":
        if "完美投影仪" in reason:
            return "click:买完美投影仪"
        if "刷新" in reason and "轮换" in reason:
            return "click:刷新轮换商品"
        if "黑市" in reason:
            return "click:打开黑市"
        if "关闭" in reason:
            return "click:关闭黑市"
        if "mark" in action:
            return f"click:m{action.get('mark')}"
        return f"click:({action.get('x')},{action.get('y')})"
    if typ == "drag":
        return "drag:投影仪->阿哈"
    if typ == "sell":
        return f"sell:bench[{action.get('index', '?')}]"
    if typ == "pause":
        return f"pause:{reason[:60]}"
    return typ or "unknown"


class _ProjectorLogger:
    def __init__(self) -> None:
        self._last_cleanup_day = ""
        self._root_day: Path | None = None

    def record(self, *, cfg: ProjectorFarmConfig, machine: ProjectorFarmStateMachine, view, tool_args: dict[str, Any],
               elapsed_s: float) -> None:
        global _STEPS
        if _logging_disabled():
            _STEPS += 1
            return
        root = _log_dir(cfg)
        now = _dt.datetime.now()
        day = now.strftime("%Y-%m-%d")
        if self._last_cleanup_day != day:
            self._last_cleanup_day = day
            _cleanup_old(root, cfg.log_keep_days)
        path = root / day / "decisions.jsonl"
        actions = [a for a in (tool_args.get("actions") or []) if isinstance(a, dict)]
        entry: dict[str, Any] = {
            "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
            "screen": view.screen or "unknown",
            "node": view.node,
            "gold": view.gold,
            "acts": [_summarize_action(a) for a in actions],
            "dt_ms": round(elapsed_s * 1000, 1),
            **{k: v for k, v in machine.status().items() if k in (
                "bought_bundles", "projectors_used", "copies_sold", "gold_peak",
                "refresh_cost", "cycle_refresh_spend", "last_aha_cost", "stopped", "stop_reason",
            )},
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass
        _STEPS += 1

    def finalize(self, *, cfg: ProjectorFarmConfig, machine: ProjectorFarmStateMachine, reason: str) -> None:
        if _logging_disabled() or _STEPS <= 0:
            return
        root = _log_dir(cfg)
        now = _dt.datetime.now()
        status = machine.status()
        status.update(
            ts=now.strftime("%Y-%m-%d %H:%M:%S"),
            started_at=_STARTED_AT,
            end_reason=reason,
            steps=_STEPS,
            dur_s=round(max(0.0, time.monotonic() - _STARTED_MONO), 1),
        )
        try:
            root.mkdir(parents=True, exist_ok=True)
            with (root / "summary.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(status, ensure_ascii=False) + "\n")
        except OSError:
            pass


_LOGGER = _ProjectorLogger()


def _finalize_on_exit() -> None:
    with _LOCK:
        if _MACHINE is not None:
            _LOGGER.finalize(cfg=_MACHINE.cfg, machine=_MACHINE, reason=_MACHINE.ctx.stop_reason or "process_exit")


atexit.register(_finalize_on_exit)


def get_machine(cfg: ProjectorFarmConfig | None = None) -> ProjectorFarmStateMachine:
    global _MACHINE
    with _LOCK:
        if _MACHINE is None or cfg is not None:
            if _MACHINE is not None:
                _LOGGER.finalize(cfg=_MACHINE.cfg, machine=_MACHINE, reason="machine_reset")
            _MACHINE = ProjectorFarmStateMachine(cfg or load_config())
        return _MACHINE


def reset_machine(cfg: ProjectorFarmConfig | None = None) -> ProjectorFarmStateMachine:
    global _MACHINE, _STEPS
    with _LOCK:
        if _MACHINE is not None:
            _LOGGER.finalize(cfg=_MACHINE.cfg, machine=_MACHINE, reason="machine_reset")
        _STEPS = 0
        _MACHINE = ProjectorFarmStateMachine(cfg or load_config())
        return _MACHINE


def decide(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> tuple[str, dict[str, Any]]:
    with _LOCK:
        machine = get_machine()
        view = parse_messages(messages)
        return machine.decide(view)


def decide_and_log(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any], float]:
    with _LOCK:
        started = time.monotonic()
        machine = get_machine()
        view = parse_messages(messages)
        tool_name, tool_args = machine.decide(view)
        elapsed_s = round(time.monotonic() - started, 4)
        _LOGGER.record(cfg=machine.cfg, machine=machine, view=view, tool_args=tool_args, elapsed_s=elapsed_s)
        return tool_name, tool_args, elapsed_s


def wants_abandon() -> bool:
    return False
