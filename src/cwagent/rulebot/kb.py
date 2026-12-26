"""Direct SQLite knowledge loader backed by cwagent.paths.knowledge_db()."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .. import paths


def norm_role_name(name: str) -> str:
    return re.sub(r"[·•・]", "·", name.strip())


def find_knowledge_db() -> Path | None:
    db = paths.knowledge_db()
    if db.exists():
        return db
    return None


def load_role_positions(db_path: Path | None = None) -> dict[str, str]:
    target = db_path or find_knowledge_db()
    pos_map: dict[str, str] = {}
    if target is None or not target.exists():
        return pos_map
    conn = sqlite3.connect(str(target))
    try:
        for name, summary in conn.execute("SELECT name, summary FROM roles"):
            if not name or not summary:
                continue
            info = json.loads(summary)
            pos = str(info.get("position", "")).strip()
            if pos in ("前台", "后台", "前后台"):
                pos_map[norm_role_name(name)] = pos
                pos_map[name.strip()] = pos
    finally:
        conn.close()
    return pos_map


def load_table_summary(db_path: Path | None = None) -> dict[str, int]:
    """Return row counts for core knowledge tables (equipment/recipes/traits/affixes/guides)."""
    target = db_path or find_knowledge_db()
    if target is None or not target.exists():
        return {}
    counts: dict[str, int] = {}
    conn = sqlite3.connect(str(target))
    try:
        for (tbl,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            "('roles','equipment','recipes','traits','trait_layers','affixes','augments','spotlights','companions','guides')"
        ):
            counts[tbl] = int(conn.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0])
    finally:
        conn.close()
    return counts


def load_top_guides(limit: int = 10, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Load top community guides sorted by popularity/sort for future multi-lineup strategies."""
    target = db_path or find_knowledge_db()
    if target is None or not target.exists():
        return []
    out: list[dict[str, Any]] = []
    conn = sqlite3.connect(str(target))
    try:
        rows = conn.execute(
            "SELECT id, name, data FROM guides ORDER BY sort ASC LIMIT ?",
            (int(limit),),
        ).fetchall()
        for gid, name, raw_data in rows:
            try:
                data = json.loads(raw_data) if isinstance(raw_data, str) else {}
            except ValueError:
                data = {}
            out.append({"id": gid, "name": name, "data": data})
    finally:
        conn.close()
    return out
