"""羁绊链路任务进度持久化（data/trait_quest_state.json）。

仅在整局结算 `outcome == "通关"` 且满足目标羁绊人数与职级要求时标记 `done = True`。
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import threading
from pathlib import Path
from typing import Any

from .config import QuestTarget, TraitQuestConfig


def _default_state_path(cfg: TraitQuestConfig | None = None) -> Path:
    if cfg and cfg.state_path:
        return Path(cfg.state_path)
    try:
        from .. import paths

        return paths.data_dir() / "trait_quest_state.json"
    except Exception:
        return Path("data") / "trait_quest_state.json"


def _parse_rank_group(rank_str: str) -> int | None:
    """将 'A6-1' / 'A6' 转为职级组编号 6；'最高职级' 返回 None（视为满足最高职级要求）。"""
    t = (rank_str or "").strip()
    if not t or t in ("最高职级", "highest"):
        return None
    m = re.match(r"^[Aa]([0-8])", t)
    return int(m.group(1)) if m else None


def rank_satisfies(actual_difficulty: str, min_rank: str) -> bool:
    """检查实际难度是否达到任务要求的最低职级。"""
    need = _parse_rank_group(min_rank)
    if need is None:
        return True
    actual = _parse_rank_group(actual_difficulty)
    if actual is None:
        # 使用「最高职级」开局时默认认为符合账号最高职级要求
        return True
    return actual >= need


class QuestProgressStore:
    """线程安全的任务进度读写。"""

    def __init__(self, path: Path | None = None, cfg: TraitQuestConfig | None = None) -> None:
        self._lock = threading.RLock()
        self.path = path or _default_state_path(cfg)
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "quests": {}, "history": []}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("version", 1)
                raw.setdefault("quests", {})
                raw.setdefault("history", [])
                return raw
        except Exception:
            pass
        return {"version": 1, "quests": {}, "history": []}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def _entry(self, target: QuestTarget) -> dict[str, Any]:
        quests = self._data.setdefault("quests", {})
        entry = quests.get(target.key)
        if not isinstance(entry, dict):
            entry = {
                "trait": target.trait,
                "count": target.count,
                "min_rank": target.min_rank,
                "done": False,
                "attempts": 0,
                "best_count": 0,
                "completed_at": "",
                "completed_rank": "",
                "last_run_id": "",
                "last_outcome": "",
            }
            quests[target.key] = entry
        return entry

    def is_done(self, target: QuestTarget) -> bool:
        with self._lock:
            entry = self._data.get("quests", {}).get(target.key)
            return bool(isinstance(entry, dict) and entry.get("done"))

    def unfinished(self, cfg: TraitQuestConfig) -> list[QuestTarget]:
        with self._lock:
            return [t for t in cfg.active_targets() if not self.is_done(t)]

    def all_done(self, cfg: TraitQuestConfig) -> bool:
        active = cfg.active_targets()
        if not active:
            return True
        return not self.unfinished(cfg)

    def record_run_result(
        self,
        *,
        cfg: TraitQuestConfig,
        outcome: str | None,
        final_traits: dict[str, int],
        observed_max_traits: dict[str, int] | None = None,
        active_trait: str = "",
        difficulty: str = "",
        run_id: str = "",
    ) -> list[str]:
        """记录一局结算结果；返回本局新完成的任务 key 列表。"""
        with self._lock:
            now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cleared = outcome == "通关"
            newly_done: list[str] = []
            # 结算优先使用官方 final_traits（来自 situation.active_traits）；
            # 若最终阵容为空且没认出阵容，才兜底用本局曾观察到的最高人数。
            effective_traits = dict(final_traits) if final_traits else dict(observed_max_traits or {})
            for target in cfg.active_targets():
                entry = self._entry(target)
                seen_max = max(
                    int(effective_traits.get(target.trait, 0)),
                    int((observed_max_traits or {}).get(target.trait, 0)),
                )
                final_cnt = int(effective_traits.get(target.trait, 0))
                if target.trait == active_trait or final_cnt >= target.count or seen_max >= max(2, target.count - 1):
                    entry["attempts"] = int(entry.get("attempts") or 0) + 1
                    entry["last_run_id"] = run_id
                    entry["last_outcome"] = outcome or ""
                if seen_max > int(entry.get("best_count") or 0):
                    entry["best_count"] = seen_max
                if (
                    not entry.get("done")
                    and cleared
                    and final_cnt >= target.count
                    and rank_satisfies(difficulty, target.min_rank)
                ):
                    entry["done"] = True
                    entry["completed_at"] = now
                    entry["completed_rank"] = difficulty
                    newly_done.append(target.key)

            history = self._data.setdefault("history", [])
            history.append(
                {
                    "at": now,
                    "run_id": run_id,
                    "difficulty": difficulty,
                    "outcome": outcome or "",
                    "active_trait": active_trait,
                    "final_traits": final_traits,
                    "newly_done": newly_done,
                }
            )
            if len(history) > 200:
                del history[:-200]
            self._save()
            return newly_done

    def mark_done_manual(self, trait: str, count: int, *, done: bool = True, note: str = "manual") -> None:
        with self._lock:
            target = QuestTarget(trait=trait, count=count)
            entry = self._entry(target)
            entry["done"] = done
            if done:
                entry["completed_at"] = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                entry["completed_rank"] = note
            self._save()

    def snapshot(self, cfg: TraitQuestConfig) -> dict[str, Any]:
        with self._lock:
            active = cfg.active_targets()
            items = []
            done_cnt = 0
            for t in active:
                e = dict(self._entry(t))
                if e.get("done"):
                    done_cnt += 1
                items.append(e)
            return {
                "done": done_cnt,
                "total": len(active),
                "all_done": done_cnt >= len(active),
                "quests": items,
                "path": str(self.path),
            }
