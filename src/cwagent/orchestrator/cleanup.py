"""对局截图与大体积中间产物的每日自动清理。

只清理超过保留天数的旧对局目录里的 `shots/`、`vision/`、`debug/`、`requests/` 子目录，
保留 `meta.json`、`report.md`、`steps.jsonl`、`system.md` 等文本记录以便回溯。
通过环境变量 `CWAGENT_SHOTS_KEEP_DAYS` 控制保留天数（默认 2；设为 0 或负数关闭自动清理）。
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Callable

DEFAULT_KEEP_DAYS = 2
HEAVY_SUBDIRS = ("shots", "vision", "debug", "requests")
_RUN_TS_RE = re.compile(r"^(\d{8})-(\d{6})_")

_lock = threading.Lock()
_last_cleanup_day = ""


def _resolve_keep_days(keep_days: int | None) -> int:
    if keep_days is not None:
        return int(keep_days)
    raw = os.environ.get("CWAGENT_SHOTS_KEEP_DAYS", "").strip()
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return DEFAULT_KEEP_DAYS


def _run_time(run_dir: Path) -> dt.datetime:
    m = _RUN_TS_RE.match(run_dir.name)
    if m:
        try:
            return dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        except ValueError:
            pass
    return dt.datetime.fromtimestamp(run_dir.stat().st_mtime)


def cleanup_old_run_assets(
    runs_dir: Path,
    *,
    keep_days: int | None = None,
    exclude: Path | None = None,
    now: dt.datetime | None = None,
) -> tuple[int, int]:
    """清理旧对局的截图/中间产物子目录。返回 (清理的目录数, 释放的字节数)。"""
    days = _resolve_keep_days(keep_days)
    if days <= 0 or not runs_dir.is_dir():
        return 0, 0
    cur_now = now or dt.datetime.now()
    cutoff = cur_now - dt.timedelta(days=days)
    excluded = exclude.resolve() if exclude is not None else None
    removed_dirs = 0
    freed_bytes = 0

    for entry in runs_dir.iterdir():
        if not entry.is_dir():
            continue
        if excluded is not None and entry.resolve() == excluded:
            continue
        try:
            ts = _run_time(entry)
        except OSError:
            continue
        if ts >= cutoff:
            continue
        for sub_name in HEAVY_SUBDIRS:
            sub = entry / sub_name
            if not sub.is_dir():
                continue
            try:
                size = sum(f.stat().st_size for f in sub.rglob("*") if f.is_file())
                shutil.rmtree(sub)
                removed_dirs += 1
                freed_bytes += size
            except OSError:
                continue
    return removed_dirs, freed_bytes


def maybe_cleanup_daily(
    runs_dir: Path,
    *,
    keep_days: int | None = None,
    exclude: Path | None = None,
    log: Callable[[str], None] | None = None,
    now: dt.datetime | None = None,
) -> tuple[int, int] | None:
    """每个自然日最多执行一次清理；若今天已执行过则返回 None。"""
    global _last_cleanup_day
    cur_now = now or dt.datetime.now()
    day_key = cur_now.strftime("%Y-%m-%d")
    with _lock:
        if _last_cleanup_day == day_key:
            return None
        _last_cleanup_day = day_key
    removed, freed = cleanup_old_run_assets(runs_dir, keep_days=keep_days, exclude=exclude, now=cur_now)
    if log and removed:
        log(f"每日清理: 已移除 {removed} 个旧对局截图/中间目录, 释放 {freed / (1024 * 1024):.1f} MB")
    return removed, freed
