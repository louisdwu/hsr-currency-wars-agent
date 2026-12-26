"""线程安全的 jade_farm 引擎入口与日志轮转（接口与 cwagent.rulebot.engine 对齐）。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from .config import JadeFarmConfig, load_config
from .parser import parse_messages
from .state_machine import JadeFarmStateMachine, JadePhase

_LOCK = threading.RLock()
_MACHINE: JadeFarmStateMachine | None = None
_MAX_LOG_BYTES = 5 * 1024 * 1024
_LOG_BACKUPS = 3


def _default_log_path(cfg: JadeFarmConfig | None = None) -> Path:
    if cfg and cfg.log_path:
        return Path(cfg.log_path)
    try:
        from .. import paths

        return paths.data_dir() / "jade_farm.log"
    except Exception:
        return Path("data") / "jade_farm.log"


def _log(line: str, *, log_path: Path | None = None) -> None:
    target = log_path or _default_log_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.stat().st_size >= _MAX_LOG_BYTES:
            for i in range(_LOG_BACKUPS - 1, 0, -1):
                src = target.with_name(f"{target.name}.{i}")
                dst = target.with_name(f"{target.name}.{i + 1}")
                if src.exists():
                    src.replace(dst)
            target.replace(target.with_name(f"{target.name}.1"))
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with target.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {line}\n")
    except OSError:
        pass


def get_machine(cfg: JadeFarmConfig | None = None) -> JadeFarmStateMachine:
    global _MACHINE
    with _LOCK:
        if _MACHINE is None or cfg is not None:
            _MACHINE = JadeFarmStateMachine(cfg or load_config())
        return _MACHINE


def reset_machine(cfg: JadeFarmConfig | None = None) -> JadeFarmStateMachine:
    global _MACHINE
    with _LOCK:
        _MACHINE = JadeFarmStateMachine(cfg or load_config())
        return _MACHINE


def decide(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> tuple[str, dict[str, Any]]:
    """与 cwagent.rulebot.engine.decide 签名一致：返回 (tool_name, tool_args)。"""
    _ = tools
    with _LOCK:
        machine = get_machine()
        view = parse_messages(messages)
        tool_name, tool_args = machine.decide(view)
        return tool_name, tool_args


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
        _MACHINE.ctx.restarts_used += 1
        _MACHINE.ctx.reset_run(keep_restarts=True)
