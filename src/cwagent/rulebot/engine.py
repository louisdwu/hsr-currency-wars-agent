"""hsr-cw-agent 纯规则决策本地服务端原型 (OpenAI Chat Completions 兼容)."""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import re
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable

import os
from pathlib import Path

# 尝试加载 cwagent 自带的 RapidOCR, 用于通过连通性测试的 6 位数字读图校验
_OCR = None

# 角色定位缓存 (从 cwagent knowledge.sqlite roles 表懒加载: 角色名 -> 前台/后台/前后台)
_ROLE_POS_CACHE: dict[str, str] | None = None
_FIXED_UNITS = frozenset(("佩佩", "杨叔"))

# 同界面增量提示词会省略未变化的截图标号/条目说明, 缓存上一次同屏快照
_MARKS_CACHE: dict[str, dict[int, str]] = {}
_ENTRY_CACHE: dict[str, dict[str, str]] = {}
_BOARD_CACHE: dict[str, list[UnitSlot]] = {}
_BOARD_CACHE_NODE: str = ""
_FAILED_DEPLOY_NAMES: set[str] = set()
_BOX_CACHE: dict[int, tuple[str, list[str]]] = {}
_FAILED_COMPOSES: set[str] = set()
_RAIL_OPENED_NODES: set[str] = set()
_ROLL_COUNTS: dict[str, int] = {}
_ENCOUNTER_NODES: set[str] = set()
_DEFAULT_ENCOUNTER_NODES = frozenset(("1-7", "2-5", "3-5"))
_SUSTAIN_ROLES = frozenset(
    ("白露", "风堇", "符玄", "藿藿", "灵砂", "真珠", "娜塔莎", "罗刹", "砂金", "丹恒•腾荒")
)
_SUSTAIN_PRIO: dict[str, int] = {
    "白露": 100,
    "风堇": 95,
    "符玄": 85,
    "藿藿": 80,
    "罗刹": 65,
    "砂金": 60,
    "灵砂": 55,
    "娜塔莎": 50,
    "真珠": 45,
    "丹恒•腾荒": 40,
}
_FULL_EQUIP_SLOTS: dict[tuple[str, int], str] = {}
_FAILED_EQUIP_ITEMS: set[tuple[str, int, str]] = set()
_RAIL_CLICKED_LABELS: set[str] = set()
_CHOICE_SELECTED: dict[str, str] = {}
_GENERIC_TRIED_MARKS: dict[tuple[str, tuple[tuple[int, str], ...]], set[str]] = {}
_SUPPLY_GROUPS_CACHE: list[tuple[str, str, str, str]] = []
_SUPPLY_TRIED_LABELS: set[str] = set()
_SPOTLIGHT_REFRESH_USED: int = 0
_LAST_SCREEN: str = ""
_DECIDE_LOCK = threading.RLock()
# 外部引擎（如 jade_farm）在 G1 战力阶段声明的禁止出售角色（规范化角色名）
_EXTRA_PROTECTED: set[str] = set()
_ACTIVE_WIN_RATE_FIRST: bool = False
_BOUGHT_DOT_ROLES: set[str] = set()
_SOLD_RAIL_ROLES: set[str] = set()
_UNCONFIRMED_COMPOSES: set[str] = set()
_SCREEN_STREAK_KEY: str = ""
_SCREEN_STREAK_COUNT: int = 0
_SUPPLY_CONFIRM_STREAK: int = 0
_DOT_ROLE_BASE_MAP: dict[str, str] = {
    "千冶·刃": "刃",
    "知更鸟·晴歌": "知更鸟",
    "姬子·启行": "姬子",
    "丹恒·饮月": "丹恒",
}
_PREPARE_ONLY_ACTIONS = frozenset(
    ("buy", "sell", "move", "refresh", "roll", "buy_exp", "ready", "compose", "equip", "open", "take", "open_crystals")
)
_LOOK_ACTIONS = frozenset(("zoom", "inspect", "recheck"))
_MAX_LOG_BYTES = 5 * 1024 * 1024
_LOG_BACKUPS = 3
_ZONE_CN_TO_EN = {"前台": "front", "后台": "back", "备战席": "bench"}
_TRAIT_SIDEBAR_NAMES = frozenset(
    (
        "连击",
        "小小巨人",
        "少女乐队",
        "奇兽花园",
        "追击",
        "开拓银轨",
        "群攻",
        "梦境交织",
        "云上五骁",
        "治疗",
        "召唤",
        "欢愉",
        "幻月游戏",
    )
)

def _default_tq_path() -> Path:
    env = os.environ.get("RULEBOT_TEMP_QUESTS", "").strip()
    if env:
        return Path(env)
    try:
        from .. import paths

        p_data = paths.data_dir() / "temp_quests.json"
        if p_data.exists():
            return p_data
        p_root = paths.root() / "temp_quests.json"
        if p_root.exists():
            return p_root
        return p_data
    except Exception:
        return Path(__file__).resolve().parent / "temp_quests.json"


def _default_log_path() -> Path:
    env = os.environ.get("RULEBOT_LOG_PATH", "").strip()
    if env:
        return Path(env)
    try:
        from .. import paths

        log_dir = paths.data_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        return log_dir / "rulebot.log"
    except Exception:
        return Path(__file__).resolve().parent / "rulebot.log"


# >>> TEMP_QUESTS START
# 临时任务暂存区: 通过 temp_quests.json 配置与持久化进度 (热加载, 支持随时增删/重置)
_TQ_PATH = _default_tq_path()
_TQ_LOCK = threading.Lock()
_TQ_CACHE: dict[str, Any] = {}
_TQ_MTIME: tuple[int, int] | None = None
_TQ_PENDING_RESELECT: bool = False
_TQ_SP_CHECKED_NODES: set[str] = set()
_TQ_REFRESH_TOGGLE: int = 0
_TQ_LAST_RUN_ID: str = ""

_KNOWN_COMPANIONS = (
    "三月兔",
    "不死狼",
    "泡泡狼",
    "杨叔",
    "珠珠鱼",
    "姬奇猫",
    "汪汪丹",
    "周天鸽",
    "菇菇兔",
    "绯绯狐",
    "绷带猫",
)

# 临时任务对应的策略/环境/商店关键词加权 (仅在该任务 active 时生效)
_TQ_CHOICE_BOOSTS: dict[str, dict[str, int]] = {
    "privilege_card_2": {
        "优势火力论": 200,
        "特权赋予卡": 200,
        "许诺特权": 15,
        "特权阶级": 15,
        "特权武装箱": 10,
        "特权装备": 5,
    },
    "projector_4": {
        "临时工合约": 90,
        "小复制+": 75,
        "小复制": 70,
        "及时雨": 65,
        "人才激励+": 60,
        "人才激励": 55,
        "大扩招": 55,
        "星星相印": 50,
        "规模效应": 45,
        "二手市场": 45,
        "完美投影仪": 60,
        "员工投影仪": 55,
    },
    "spotlight_refresh_30": {
        "主角光环": 15,
    },
    "spotlight_replace_4": {
        "换角开演": 160,
        "片场解散": 160,
        "更换主角": 120,
        "重选主角光环": 100,
        "领猎人": 90,
        "双数跃迁": 70,
        "主角光环": 25,
    },
    "tea_break_partners_6": {
        "幕后茶歇": 35,
        "茶歇": 20,
    },
    "companion_event": {
        "幕后茶歇": 20,
        "奇遇": 15,
        "伙伴": 12,
    },
    "distinct_encounters_10": {
        "奇遇": 15,
        "幕后茶歇": 15,
    },
}


def _tq_load() -> dict[str, Any]:
    global _TQ_CACHE, _TQ_MTIME
    with _TQ_LOCK:
        if not _TQ_PATH.exists():
            _TQ_CACHE = {"enabled": False, "quests": {}, "_counted_keys": []}
            _TQ_MTIME = None
            return _TQ_CACHE
        st = _TQ_PATH.stat()
        sig = (st.st_mtime_ns, st.st_size)
        if _TQ_MTIME != sig or not _TQ_CACHE:
            try:
                _TQ_CACHE = json.loads(_TQ_PATH.read_text(encoding="utf-8"))
                _TQ_MTIME = sig
            except Exception as e:
                _log(f"WARN load temp_quests.json failed: {e}")
                if not _TQ_CACHE:
                    _TQ_CACHE = {"enabled": False, "quests": {}, "_counted_keys": []}
        return _TQ_CACHE


def _tq_save_unlocked(data: dict[str, Any]) -> None:
    global _TQ_CACHE, _TQ_MTIME
    tmp = _TQ_PATH.with_suffix(".json.tmp")
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(raw, encoding="utf-8")
    os.replace(tmp, _TQ_PATH)
    st = _TQ_PATH.stat()
    _TQ_CACHE = data
    _TQ_MTIME = (st.st_mtime_ns, st.st_size)


def _tq_get(qid: str) -> dict[str, Any] | None:
    data = _tq_load()
    if not data.get("enabled", True):
        return None
    quests = data.get("quests") or {}
    q = quests.get(qid)
    return q if isinstance(q, dict) else None


def _tq_active(qid: str) -> bool:
    q = _tq_get(qid)
    if not q or not q.get("enabled", True):
        return False
    target = int(q.get("target", 1))
    done = int(q.get("done", 0))
    return done < target


def _tq_score_boost(txt: str) -> int:
    # 优先保胜率: 高难(A5+)/最高职级/低血/位面3 自动抑制干扰正常构筑的临时任务加权
    if _ACTIVE_WIN_RATE_FIRST:
        return 0
    data = _tq_load()
    if not data.get("enabled", True):
        return 0
    quests = data.get("quests") or {}
    boost = 0
    for qid, kw_map in _TQ_CHOICE_BOOSTS.items():
        q = quests.get(qid)
        if not isinstance(q, dict) or not q.get("enabled", True):
            continue
        if int(q.get("done", 0)) >= int(q.get("target", 1)):
            continue
        for kw, w in kw_map.items():
            if kw in txt:
                boost += w
    return boost


def _tq_mark_counted(key: str, qid: str, delta: int = 1, seen_item: str | None = None, note: str = "") -> bool:
    """按唯一 key 去重并原子更新临时任务进度; 返回是否实际新增计数."""
    with _TQ_LOCK:
        data = json.loads(_TQ_PATH.read_text(encoding="utf-8")) if _TQ_PATH.exists() else None
        if not data or not data.get("enabled", True):
            return False
        quests = data.get("quests") or {}
        q = quests.get(qid)
        if not isinstance(q, dict) or not q.get("enabled", True):
            return False
        if int(q.get("done", 0)) >= int(q.get("target", 1)):
            return False
        counted = data.setdefault("_counted_keys", [])
        if key in counted:
            return False
        if seen_item is not None:
            seen = q.setdefault("seen", [])
            if seen_item in seen:
                counted.append(key)
                if len(counted) > 300:
                    data["_counted_keys"] = counted[-300:]
                _tq_save_unlocked(data)
                return False
            seen.append(seen_item)
            q["done"] = max(len(seen), int(q.get("done", 0)) + delta)
        else:
            q["done"] = int(q.get("done", 0)) + delta
        counted.append(key)
        if len(counted) > 300:
            data["_counted_keys"] = counted[-300:]
        _tq_save_unlocked(data)
        _log(f"TEMP_QUEST {qid}: {q['done']}/{q.get('target', 1)} {note or seen_item or ''}")
        return True


def _tq_record_encounter(run_id: str, companion: str, desc: str = "") -> None:
    if not companion or "?" in companion or "？" in companion:
        return
    if not _tq_active("distinct_encounters_10"):
        return
    norm_desc = re.sub(r"[\s，。！？、,.!?:：()（）【】\[\]]+", "", desc or "")
    # 若描述只是空或重复伙伴名, 仅记伙伴名; 否则带上短摘要以区分同一伙伴的不同奇遇
    if norm_desc and norm_desc != companion:
        seen_item = f"{companion}:{norm_desc[:16]}"
    else:
        seen_item = companion
    key = f"{run_id}:enc:{seen_item}"
    _tq_mark_counted(key, "distinct_encounters_10", seen_item=seen_item, note=f"奇遇={seen_item}")


def _tq_equip_slot_coord(index: int, tracking: bool = False) -> tuple[float, float]:
    """与 cwagent vision/equipment.py 一致的装备栏格子归一化中心坐标."""
    col, row = divmod(index - 1, 6)
    top = 271 if tracking else 248
    return round((1845 - col * 79.75) / 1920, 4), round((top + row * 76.5) / 1080, 4)


def _tq_parse_spotlight_refresh_left(state: GameState) -> int | None:
    """从光环界面的文本或标号读取剩余刷新次数."""
    texts = [state.last_text] + list(state.marks.values())
    found: list[int] = []
    for t in texts:
        for m in re.finditer(r"(?:刷新还剩|刷新次数|剩余刷新)[^\d]{0,4}(\d+)", t):
            found.append(int(m.group(1)))
    if not found:
        return None
    return max(found)


def _tq_track_progress(messages: list[dict[str, Any]], state: GameState, run_id: str) -> None:
    """从对话历史的 tool 执行结果中去重统计临时任务进度."""
    global _TQ_PENDING_RESELECT
    if state.companion and (state.companion_desc or state.companion in _KNOWN_COMPANIONS):
        _tq_record_encounter(run_id, state.companion, state.companion_desc)

    # 注意: 「提示：是否替换该角色原有光环？」(spotlight_replace) 为同角色覆盖旧光环，实测不计入「更换4次主角光环」，
    # 故不再从「## 本局经历」中的「替换主角光环」或 spotlight_replace 界面计数。

    prev_screen = ""
    prev_text = ""
    for idx, msg in enumerate(messages):
        role = msg.get("role")
        c = msg.get("content")
        text = (
            "\n".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            if isinstance(c, list)
            else str(c or "")
        )
        if role == "user":
            m_scr = re.search(r"程序判断的界面类型:([^\s\r\n]+)", text)
            if m_scr:
                prev_screen = m_scr.group(1).strip()
            prev_text = text
            continue
        if role != "tool":
            continue

        # 1) 特权赋予卡: 拖到装备栏直接强化成功, 或特权选择面板确认成功
        if _tq_active("privilege_card_2"):
            if "把道具「特权赋予卡」拖到" in text and "未见强化选择框" not in text and "失败" not in text and "没拖" not in text:
                if "已打开特权赋予卡的装备选择框" not in text:
                    _tq_mark_counted(f"{run_id}:{idx}:priv_drag", "privilege_card_2", note="特权赋予卡直接强化装备")
            elif prev_screen == "privilege_choice" and "点击「确认选择」" in text and not any(bad in text for bad in ("灰色的", "没找到", "画面几乎没变", "失败")):
                _tq_mark_counted(f"{run_id}:{idx}:priv_confirm", "privilege_card_2", note="特权赋予卡确认强化")

        # 2) 员工投影仪 / 完美投影仪复制角色 (仅精准匹配任务指定的两种名称)
        if _tq_active("projector_4"):
            for pname in ("员工投影仪", "完美投影仪"):
                if f"把道具「{pname}」拖到" in text and not any(bad in text for bad in ("失败", "备战席已满", "没拖", "灰色的", "无法")):
                    _tq_mark_counted(f"{run_id}:{idx}:proj:{pname}", "projector_4", note=f"使用{pname}")

        # 3) 刷新主角光环
        if _tq_active("spotlight_refresh_30") and prev_screen == "spotlight_choice":
            if (
                ("点击「刷新」" in text or re.search(r"点击\s*\(0\.(?:245|806),\s*0\.71[46]\)", text))
                and not any(bad in text for bad in ("画面几乎没变", "灰色的", "没找到", "失败", "没有剩余", "0次"))
            ):
                _tq_mark_counted(f"{run_id}:{idx}:sp_ref", "spotlight_refresh_30", note="刷新主角光环")

        # 4) 更换主角光环 (仅统计通过 spotlight_info「重选主角」发起的重选，不计入 spotlight_replace 覆盖旧光环弹窗)
        if _tq_active("spotlight_replace_4"):
            if prev_screen == "spotlight_info" and "点击「重选主角」" in text and not any(bad in text for bad in ("画面几乎没变", "灰色的", "没找到", "失败")):
                _TQ_PENDING_RESELECT = True
            elif _TQ_PENDING_RESELECT and prev_screen == "spotlight_choice" and "点击「确认」" in text and not any(bad in text for bad in ("画面几乎没变", "灰色的", "没找到", "失败")):
                _tq_mark_counted(f"{run_id}:{idx}:sp_resel", "spotlight_replace_4", note="重选更换主角光环")
                _TQ_PENDING_RESELECT = False

        # 5) 幕后茶歇与不同伙伴「聊一聊」
        if _tq_active("tea_break_partners_6") and prev_screen == "tea_break":
            if "点击「聊一聊」" in text and not any(bad in text for bad in ("画面几乎没变", "灰色的", "没找到", "失败")):
                comp = state.companion
                if not comp:
                    for c_name in _KNOWN_COMPANIONS:
                        if c_name in prev_text or c_name in text:
                            comp = c_name
                            break
                if comp:
                    _tq_mark_counted(f"{run_id}:{idx}:tea:{comp}", "tea_break_partners_6", seen_item=comp, note=f"茶歇聊一聊:{comp}")
                else:
                    _log(f"TEMP_QUEST tea_break_partners_6: 聊一聊成功但未识别当前伙伴")

        # 同步推进 prev_screen (有些 tool 回复内也带新界面类型)
        m_scr2 = re.search(r"程序判断的界面类型:([^\s\r\n]+)", text)
        if m_scr2:
            prev_screen = m_scr2.group(1).strip()
        prev_text = text


def _tq_prepare_item_action(state: GameState, board_slots: dict[str, list[UnitSlot]], free_bench: int) -> dict[str, Any] | None:
    """在备战阶段优先执行临时任务动作: 检查重选主角、使用特权赋予卡、员工/完美投影仪."""
    if _ACTIVE_WIN_RATE_FIRST or state.hp <= 40:
        return None
    if state.turns_in_episode > 2:
        return None

    # 0) 更换主角光环: 在 2-1 / 3-1 或本节点刚选完重选策略后，每节点最多打开一次「主角光环与奇遇详情」(0.039, 0.123)
    #    若无可用重选按钮，cwagent 会自动点击右上角 X 关闭，不会死循环。
    if (
        _tq_active("spotlight_replace_4")
        and state.turns_in_episode == 0
        and state.spotlight_owner
        and state.node
        and state.node not in _TQ_SP_CHECKED_NODES
        and (
            state.node in ("2-1", "3-1")
            or any(
                kw in ln
                for ln in state.last_text.splitlines()[-40:]
                for kw in ("换角开演", "片场解散", "更换主角的机会")
            )
        )
    ):
        _TQ_SP_CHECKED_NODES.add(state.node)
        return {
            "analysis": f"临时任务(spotlight_replace_4)：在节点 {state.node} 打开「主角光环与奇遇详情」检查是否有可用重选主角次数。",
            "actions": [
                {
                    "type": "click",
                    "x": 0.039,
                    "y": 0.123,
                    "reason": "临时任务：打开光环与奇遇详情检查重选主角",
                }
            ],
            "summary": f"临时任务：检查节点 {state.node} 是否可重选主角。",
        }

    if not state.items:
        return None
    tracking = "装备追踪中" in state.last_text

    # 1) 特权赋予卡 -> 优先拖到装备栏未特权的进阶装备, 其次拖到穿了进阶装备的场上角色
    if _tq_active("privilege_card_2"):
        priv = next((it for it in state.items if it.name == "特权赋予卡"), None)
        if priv is not None:
            adv_bag = [
                (idx, name, kind)
                for idx, name, kind in state.equipment
                if "简易" not in kind and "·特权" not in name and "特权" not in kind
            ]
            if adv_bag:
                def _eq_rank(item: tuple[int, str, str]) -> tuple[int, int]:
                    _, nm, _ = item
                    if nm in _G1_COMPOSE_PRIO:
                        return (0, _G1_COMPOSE_PRIO.index(nm))
                    return (1, item[0])

                eq_idx, eq_name, _ = min(adv_bag, key=_eq_rank)
                ex, ey = _tq_equip_slot_coord(eq_idx, tracking=tracking)
                return {
                    "analysis": f"临时任务(privilege_card_2)：将「特权赋予卡」拖到装备栏{eq_idx}号「{eq_name}」升级为特权装备。",
                    "actions": [
                        {
                            "type": "drag",
                            "x": priv.x,
                            "y": priv.y,
                            "x2": ex,
                            "y2": ey,
                            "reason": f"临时任务：使用特权赋予卡升级「{eq_name}」",
                        }
                    ],
                    "summary": f"临时任务：特权赋予卡升级「{eq_name}」。",
                }
            # 兜底: 拖到场上已穿戴非特权装备且有坐标的角色
            heroes = [
                s
                for s in (board_slots["front"] + board_slots["back"])
                if not s.empty and not s.is_item and s.coord is not None
                and any("·特权" not in eq for eq in state.equipped.get(s.name, []))
            ]
            if heroes:
                heroes.sort(key=lambda s: (-_g1_prio(s.name), -s.stars, s.index))
                h = heroes[0]
                hx, hy = h.coord  # type: ignore[misc]
                return {
                    "analysis": f"临时任务(privilege_card_2)：将「特权赋予卡」拖到「{h.name}」打开强化选择框。",
                    "actions": [
                        {
                            "type": "drag",
                            "x": priv.x,
                            "y": priv.y,
                            "x2": hx,
                            "y2": hy,
                            "reason": f"临时任务：特权赋予卡强化「{h.name}」已穿戴装备",
                        }
                    ],
                    "summary": f"临时任务：特权赋予卡拖给「{h.name}」。",
                }

    # 2) 员工投影仪 / 完美投影仪 -> 备战席有空位时立即复制合适角色
    if _tq_active("projector_4") and free_bench >= 1:
        proj_cands = [
            it
            for it in state.items
            if it.name in ("员工投影仪", "完美投影仪")
        ]
        # 优先消耗「员工投影仪」(低费限制更严, 且临时工合约可能下节点过期)
        proj_cands.sort(key=lambda it: (0 if it.name == "员工投影仪" else 1, it.x))
        for proj in proj_cands:
            max_cost = 3 if proj.name == "员工投影仪" else 99
            pool = [
                s
                for s in (board_slots["front"] + board_slots["back"] + board_slots["bench"])
                if not s.empty and not s.is_item and s.name and s.name != "认不出"
                and s.coord is not None and 1 <= s.cost <= max_cost
            ]
            if not pool:
                continue
            def _proj_rank(s: UnitSlot) -> tuple[int, int, int, int]:
                need_star = 1 if (s.name in _G1_TARGETS and not _g1_has_star(state, s.name, _g1_star_goal(s.name))) else 0
                on_board = 0 if s.zone in ("front", "back") else 1
                return (-need_star, -_g1_prio(s.name), on_board, -s.cost)

            target = min(pool, key=_proj_rank)
            tx, ty = target.coord  # type: ignore[misc]
            return {
                "analysis": f"临时任务(projector_4)：备战席有{free_bench}个空位，用「{proj.name}」复制{target.zone}{target.index}号「{target.name}」({target.cost}费)。",
                "actions": [
                    {
                        "type": "drag",
                        "x": proj.x,
                        "y": proj.y,
                        "x2": tx,
                        "y2": ty,
                        "reason": f"临时任务：使用{proj.name}复制「{target.name}」",
                    }
                ],
                "summary": f"临时任务：{proj.name}复制「{target.name}」。",
            }
    return None
# <<< TEMP_QUESTS END

# 开拓银轨前期过渡: 2 层每战 +20 开拓力, 可在开拓商店白嫖/买星期日、道具与装备
_RAIL_ALL_ROLES = frozenset(("瓦尔特", "三月七", "星期日", "开拓者", "姬子•启行", "丹恒•饮月", "帕姆王"))
_RAIL_TRANSITION_ROLES = frozenset(("瓦尔特", "三月七"))
_RAIL_TRANSITION_PRIO: dict[str, int] = {"瓦尔特": 30, "三月七": 25}

# 梦境交织共舞优先级: 原攻略(G1)核心是梦境转那刻夏+花火互拉永动; 那刻夏仅在佩戴「梦境交织星徽」时才会出现在共舞面板中
_DANCE_PRIO: dict[str, int] = {
    "那刻夏": 220,
    "花火": 200,
    "大丽花": 190,
    "黄泉": 120,
    "黑天鹅": 40,
    "长夜月": 30,
}
_DREAM_FILLER_ROLES = frozenset(("黑天鹅", "长夜月"))
_DRAGON_BOND_PRIO = ("连击", "治疗", "召唤", "反击")

# 主角光环界面固定归一化坐标 (与 cwagent screens.py / annotate.py 一致)
_SPOTLIGHT_FRONT_COORDS = ((0.417, 0.574), (0.474, 0.574), (0.528, 0.574), (0.583, 0.574))
_SPOTLIGHT_BACK_COORDS = (
    (0.370, 0.700),
    (0.422, 0.700),
    (0.474, 0.700),
    (0.528, 0.700),
    (0.583, 0.700),
    (0.630, 0.700),
)
_SPOTLIGHT_TARGET_COORD = (0.500, 0.407)
_SPOTLIGHT_CARD_COORDS = ((0.21, 0.45), (0.78, 0.45))

# 请求日志: 默认写入 data/rulebot.log (支持 RULEBOT_LOG_PATH 覆盖, 5 MB x 3 自动轮转)
_LOG_PATH = _default_log_path()
_LOG_LOCK = threading.Lock()


def _rotate_log_unlocked() -> None:
    try:
        if not _LOG_PATH.exists() or _LOG_PATH.stat().st_size < _MAX_LOG_BYTES:
            return
        for i in range(_LOG_BACKUPS, 0, -1):
            src = _LOG_PATH if i == 1 else _LOG_PATH.with_name(f"{_LOG_PATH.name}.{i - 1}")
            dst = _LOG_PATH.with_name(f"{_LOG_PATH.name}.{i}")
            if src.exists():
                os.replace(src, dst)
    except OSError:
        pass


def _log(line: str) -> None:
    try:
        with _LOG_LOCK:
            _rotate_log_unlocked()
            with open(_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except OSError:
        pass


def _find_cwagent_site() -> str | None:
    candidates: list[Path] = []
    env_dir = os.environ.get("CWAGENT_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    root = Path(__file__).resolve()
    if len(root.parents) >= 4:
        candidates.append(root.parents[3])
    for base in candidates:
        site = base / "python" / "Lib" / "site-packages"
        if (site / "cwagent").exists():
            return str(site)
    return None


def _norm_role_name(name: str) -> str:
    return re.sub(r"[·•・]", "·", name.strip())


def set_extra_protected(names: Iterable[str]) -> None:
    """设置/清空 G1 阶段额外保护角色，避免被规则引擎当杂卡卖掉。"""
    _EXTRA_PROTECTED.clear()
    _EXTRA_PROTECTED.update(_norm_role_name(n) for n in names)


def _is_fixed_unit(name: str) -> bool:
    return _norm_role_name(name) in _FIXED_UNITS


def _get_role_positions() -> dict[str, str]:
    """从 cwagent knowledge.sqlite roles 表加载全部角色的前后台定位 (仅加载一次)."""
    global _ROLE_POS_CACHE
    if _ROLE_POS_CACHE is not None:
        return _ROLE_POS_CACHE
    pos_map: dict[str, str] = {}
    try:
        from .kb import find_knowledge_db, load_role_positions

        db = find_knowledge_db()
        if db is not None:
            pos_map = load_role_positions(db)
            if pos_map:
                _log(f"LOADED role positions: {len(pos_map)} entries from {db}")
                _ROLE_POS_CACHE = pos_map
                return _ROLE_POS_CACHE
    except Exception as e:
        _log(f"WARN load role positions via cwagent.paths failed: {e}")
    cw_site = _find_cwagent_site()
    if cw_site:
        db_path = Path(cw_site).parents[2] / "data" / "knowledge.sqlite"
        if db_path.exists():
            try:
                conn = sqlite3.connect(str(db_path))
                try:
                    for name, summary in conn.execute("SELECT name, summary FROM roles"):
                        if not name or not summary:
                            continue
                        info = json.loads(summary)
                        pos = str(info.get("position", "")).strip()
                        if pos in ("前台", "后台", "前后台"):
                            pos_map[_norm_role_name(name)] = pos
                            pos_map[name.strip()] = pos
                finally:
                    conn.close()
                _log(f"LOADED role positions: {len(pos_map)} entries from {db_path}")
            except Exception as e:
                _log(f"WARN load role positions failed: {e}")
    _ROLE_POS_CACHE = pos_map
    return _ROLE_POS_CACHE


def _lookup_role_pos(name: str, hint: str = "") -> str:
    """识别角色自然定位: 优先使用界面明确标注, 其次查知识库 roles 表."""
    clean = name.strip()
    if hint in ("前台", "后台", "前后台"):
        return hint
    if clean:
        pos_map = _get_role_positions()
        pos = pos_map.get(_norm_role_name(clean)) or pos_map.get(clean)
        if pos in ("前台", "后台", "前后台"):
            return pos
    return "前后台"


def _get_ocr():
    global _OCR
    if _OCR is not None:
        return _OCR
    cw_site = _find_cwagent_site()
    if cw_site and cw_site not in sys.path:
        sys.path.insert(0, cw_site)
    try:
        from cwagent.vision.ocr import Ocr  # type: ignore

        _OCR = Ocr(device="cpu")
    except Exception:
        _OCR = False
    return _OCR


def _read_digits_from_data_url(url: str) -> str:
    ocr = _get_ocr()
    if not ocr or not url.startswith("data:"):
        return "000000"
    try:
        from PIL import Image

        b64 = url.split(",", 1)[1]
        img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        boxes = ocr(img)
        digits = "".join(re.findall(r"\d+", " ".join(b.text for b in boxes)))
        return digits[:6] or "000000"
    except Exception:
        return "000000"


@dataclass
class UnitSlot:
    zone: str
    index: int
    name: str = ""
    stars: int = 1
    stars_unknown: bool = False
    cost: int = 1
    role_pos: str = "前后台"  # 前台 / 后台 / 前后台
    wrong_pos: bool = False
    empty: bool = True
    is_item: bool = False
    coord: tuple[float, float] | None = None


@dataclass
class ShopSlot:
    slot: int
    name: str
    cost: int
    stars: int = 1
    trial: bool = False


@dataclass
class ItemSlot:
    name: str
    count: int | None
    x: float
    y: float


@dataclass
class GameState:
    screen: str = ""
    node: str = ""
    node_kind: str = ""
    hp: int = 100
    gold: int = 0
    level: int = 1
    deployed: int = 0
    cap: int = 1
    exp_cur: int = 0
    exp_max: int = 0
    shop: list[ShopSlot] = field(default_factory=list)
    board: dict[str, list[UnitSlot]] = field(
        default_factory=lambda: {"front": [], "back": [], "bench": []}
    )
    shop_upgrades: list[tuple[int, str, int]] = field(default_factory=list)
    craftable: list[tuple[int, int, str]] = field(default_factory=list)
    equipment: list[tuple[int, str, str]] = field(default_factory=list)
    equipped: dict[str, list[str]] = field(default_factory=dict)
    items: list[ItemSlot] = field(default_factory=list)
    marks: dict[int, str] = field(default_factory=dict)
    entry_descs: dict[str, str] = field(default_factory=dict)
    box_options: dict[int, tuple[str, list[str]]] = field(default_factory=dict)
    spotlight_descs: dict[str, str] = field(default_factory=dict)
    recent_front_names: list[str] = field(default_factory=list)
    recent_back_names: list[str] = field(default_factory=list)
    prev_board: dict[str, list[UnitSlot]] = field(
        default_factory=lambda: {"front": [], "back": []}
    )
    exec_errors: list[str] = field(default_factory=list)
    turns_in_episode: int = 0
    last_text: str = ""
    last_image_url: str = ""
    difficulty: str = ""
    rank_group: int | None = None
    has_infinite_wrench: bool = False
    wrench_coord: tuple[float, float] | None = None
    spotlight_owner: str = ""
    companion: str = ""
    companion_desc: str = ""
    free_refreshes: int = 0


def _parse_marks(line: str) -> dict[int, str]:
    marks: dict[int, str] = {}
    for part in line.split(";"):
        part = part.strip()
        m = re.match(r"^(\d+)=(.+)$", part)
        if m:
            marks[int(m.group(1))] = m.group(2).strip()
    return marks


def _parse_board_line(zone: str, body: str) -> list[UnitSlot]:
    out: list[UnitSlot] = []
    for seg in body.split(";"):
        seg = seg.strip()
        m_empty = re.match(r"^(\d+)号\(空\)", seg)
        if m_empty:
            out.append(UnitSlot(zone=zone, index=int(m_empty.group(1)), empty=True))
            continue
        m_char = re.match(
            r"^(\d+)号\s+([^\s(]+)(?:\s+(?:(\d+)星|星级待定\([^)]*\)))?(?:\(([^)]+)\))?",
            seg,
        )
        if m_char and m_char.group(2).strip() != "道具":
            name = m_char.group(2).strip()
            meta = m_char.group(4) or ""
            has_char_hint = (
                bool(m_char.group(3))
                or ("星级待定" in seg)
                or ("费" in meta)
                or any(rp in meta for rp in ("前后台", "前台", "后台"))
                or (name == "认不出")
            )
            if has_char_hint:
                m_cost = re.search(r"(\d+)费", meta)
                cost = int(m_cost.group(1)) if m_cost else 1
                explicit_pos = ""
                for rp in ("前后台", "前台", "后台"):
                    if rp in meta:
                        explicit_pos = rp
                        break
                role_pos = _lookup_role_pos(name, explicit_pos)
                wrong_pos = ("站错位置" in meta) or (zone == "back" and role_pos == "前台")
                m_coord = re.search(r"\(([0-9.]+),([0-9.]+)\)\s*$", seg)
                coord = (float(m_coord.group(1)), float(m_coord.group(2))) if m_coord else None
                star_val = int(m_char.group(3)) if m_char.group(3) else 1
                stars_unknown = m_char.group(3) is None
                out.append(
                    UnitSlot(
                        zone=zone,
                        index=int(m_char.group(1)),
                        name=name,
                        stars=star_val,
                        stars_unknown=stars_unknown,
                        cost=cost,
                        role_pos=role_pos,
                        wrong_pos=wrong_pos,
                        empty=False,
                        coord=coord,
                    )
                )
                continue
        m_other = re.match(r"^(\d+)号\s+([^\s(]+)", seg)
        if m_other:
            out.append(
                UnitSlot(
                    zone=zone,
                    index=int(m_other.group(1)),
                    name=m_other.group(2).strip(),
                    empty=False,
                    is_item=True,
                )
            )
    return out


def _parse_shop_line(body: str) -> list[ShopSlot]:
    out: list[ShopSlot] = []
    for seg in body.split(";"):
        seg = seg.strip()
        m = re.match(
            r"^(\d+)号\s+(.+?)(?:\[(\d+)星\])?(?:\[试用\])?\((\d+)\s*金币\)", seg
        )
        if not m:
            # 兼容 2星 在前的写法或无括号空格差异
            m = re.match(r"^(\d+)号\s+(.+?)\((\d+)\s*金币\)", seg)
            if not m:
                continue
            raw_name = m.group(2).strip()
            trial = "[试用]" in raw_name
            name = raw_name.replace("[试用]", "").strip()
            stars = 2 if "2星" in name else 1
            name = re.sub(r"^\d星\s*", "", name).strip()
            out.append(
                ShopSlot(
                    slot=int(m.group(1)),
                    name=name,
                    cost=int(m.group(3)),
                    stars=stars,
                    trial=trial,
                )
            )
            continue
        raw_name = m.group(2).strip()
        trial = "[试用]" in seg
        name = raw_name.replace("[试用]", "").strip()
        stars = int(m.group(3)) if m.group(3) else 1
        out.append(
            ShopSlot(
                slot=int(m.group(1)),
                name=name,
                cost=int(m.group(4)),
                stars=stars,
                trial=trial,
            )
        )
    return out


def parse_conversation(messages: list[dict[str, Any]]) -> GameState:
    state = GameState()
    for msg in messages:
        role = msg.get("role")
        if role not in ("user", "tool"):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            text_parts = []
            for p in content:
                if not isinstance(p, dict):
                    continue
                if p.get("type") == "text":
                    text_parts.append(p.get("text", ""))
                elif p.get("type") == "image_url":
                    url = (p.get("image_url") or {}).get("url", "")
                    if url:
                        state.last_image_url = url
            text = "\n".join(text_parts)
        elif isinstance(content, str):
            text = content
        else:
            continue
        if not text.strip():
            continue

        if text.strip() and text.strip() != "操作后的截图":
            state.last_text = text
        if role == "tool" or "## 现在的界面" in text or "## 当前界面" in text:
            state.turns_in_episode += 1

        m_scr = re.search(r"程序判断的界面类型:([^\s\r\n]+)", text)
        if m_scr:
            state.screen = m_scr.group(1).strip()

        m_diff = re.search(r"-\s*难度\s*(A(\d+)-\d+|最高职级)", text)
        if m_diff:
            state.difficulty = m_diff.group(1).strip()
            if m_diff.group(2):
                state.rank_group = int(m_diff.group(2))

        if "精密拆装扳手" in text:
            state.has_infinite_wrench = True
        m_free_ref = re.search(r"免费刷新\s*(\d+)\s*次", text)
        if m_free_ref:
            state.free_refreshes = int(m_free_ref.group(1))
        m_wrench = re.search(r"精密拆装扳手(?:×\d+)?\(([0-9.]+),([0-9.]+)\)", text)
        if m_wrench:
            state.has_infinite_wrench = True
            state.wrench_coord = (float(m_wrench.group(1)), float(m_wrench.group(2)))

        # 奇遇伙伴与本局奇遇描述 (供临时任务统计不同伙伴茶歇聊一聊 / 不同奇遇)
        for m_comp in re.finditer(r"本局奇遇(?:伙伴(?:\([^)]*\))?)?\s*[:：]\s*([^\r\n]+)", text):
            raw_comp = m_comp.group(1).strip()
            if not raw_comp or "?" in raw_comp or "？" in raw_comp:
                continue
            for c_name in _KNOWN_COMPANIONS:
                if c_name in raw_comp:
                    state.companion = c_name
                    rest = raw_comp.replace(c_name, "", 1).strip(" ：:、，。")
                    if rest:
                        state.companion_desc = rest
                    break
            if not state.companion:
                m_head = re.match(r"^([^\s:：，。]{2,6})", raw_comp)
                if m_head and m_head.group(1) not in ("无", "未知", "暂未"):
                    state.companion = m_head.group(1)
                    state.companion_desc = raw_comp[len(state.companion):].strip(" ：:、，。")

        m_hud = re.search(
            r"节点\s+(\S+?)\(([^)]+)\).*?小队生命\s+(\d+),金币\s+(\d+),等级\s+(\d+)(?:,经验\s+(\d+)/(\d+))?,上场\s+(\d+)/(\d+)",
            text,
        )
        if m_hud:
            state.node = m_hud.group(1)
            state.node_kind = m_hud.group(2)
            state.hp = int(m_hud.group(3))
            state.gold = int(m_hud.group(4))
            state.level = int(m_hud.group(5))
            if m_hud.group(6):
                state.exp_cur = int(m_hud.group(6))
                state.exp_max = int(m_hud.group(7))
            state.deployed = int(m_hud.group(8))
            state.cap = int(m_hud.group(9))

        for line in text.splitlines():
            s = line.strip()
            if s.startswith("商店(") and "):" in s:
                state.shop = _parse_shop_line(s.split("):", 1)[1])
                state.shop_upgrades = []
            elif s.startswith("- 前台:"):
                parsed_f = _parse_board_line("front", s.split(":", 1)[1])
                if state.board["front"]:
                    state.prev_board["front"] = list(state.board["front"])
                state.board["front"] = parsed_f
            elif s.startswith("- 后台:"):
                parsed_b = _parse_board_line("back", s.split(":", 1)[1])
                if state.board["back"]:
                    state.prev_board["back"] = list(state.board["back"])
                state.board["back"] = parsed_b
            elif s.startswith("- 备战席:"):
                state.board["bench"] = _parse_board_line("bench", s.split(":", 1)[1])
            elif s.startswith("- 备战席") and "号 " in s and ":" in s:
                m_box = re.match(r"^-\s*备战席(\d+)号\s+(.+?):(.+)$", s)
                if m_box:
                    state.box_options[int(m_box.group(1))] = (
                        m_box.group(2).strip(),
                        [x.strip() for x in m_box.group(3).split("、") if x.strip()],
                    )
            elif s.startswith("装备栏(") and "):" in s:
                eq_body = s.split("):", 1)[1]
                eq_list: list[tuple[int, str, str]] = []
                for m_eq in re.finditer(r"(\d+)号\s+([^\s(]+)((?:\([^)]+\))+)", eq_body):
                    kinds = re.findall(r"\(([^)]+)\)", m_eq.group(3))
                    eq_list.append(
                        (int(m_eq.group(1)), m_eq.group(2).strip(), kinds[-1].strip() if kinds else "")
                    )
                state.equipment = eq_list
            elif s.startswith("道具栏(") and "):" in s:
                it_body = s.split("):", 1)[1]
                it_list: list[ItemSlot] = []
                for m_it in re.finditer(r"([^\s、()×]+)(?:×(\d+))?\(([0-9.]+),([0-9.]+)\)", it_body):
                    it_list.append(
                        ItemSlot(
                            name=m_it.group(1).strip(),
                            count=int(m_it.group(2)) if m_it.group(2) else 1,
                            x=float(m_it.group(3)),
                            y=float(m_it.group(4)),
                        )
                    )
                state.items = it_list
            elif s.startswith("现在能合成:"):
                craft_list: list[tuple[int, int, str]] = []
                for m_c in re.finditer(r"(\d+)号\+(\d+)号\s*→\s*([^(;]+)", s):
                    craft_list.append((int(m_c.group(1)), int(m_c.group(2)), m_c.group(3).strip()))
                state.craftable = craft_list
            elif s.startswith("- 商店 ") and "买了就升" in s:
                m_up = re.match(r"-\s*商店\s*(\d+)\s*号\s*([^:]+):买了就升\s*(\d+)\s*星", s)
                if m_up:
                    state.shop_upgrades.append(
                        (int(m_up.group(1)), m_up.group(2).strip(), int(m_up.group(3)))
                    )
            elif s.startswith("- [") and "]:" in s or re.match(r"^-\s*\[[^\]]+\]\s*[^:]+:", s):
                m_desc = re.match(r"^-\s*\[([^\]]+)\]\s*([^:]+):(.+)$", s)
                if m_desc:
                    kind = m_desc.group(1).strip()
                    key = m_desc.group(2).strip()
                    val = m_desc.group(3).strip()
                    state.entry_descs[key] = val
                    if kind == "主角光环":
                        state.spotlight_descs[key] = val
            elif s.startswith("- 主角光环 "):
                m_sp = re.match(r"^-\s*主角光环\s+([^(:\s]+)(?:\([^)]*\))*:\s*(.+)$", s)
                if m_sp:
                    state.spotlight_descs[m_sp.group(1).strip()] = m_sp.group(2).strip()
                m_own = re.search(r"→\s*([^\s(（:：]+)", s)
                if m_own:
                    state.spotlight_owner = m_own.group(1).strip()

        for m_lineup in re.finditer(r"^\s*-\s*\[[^\]]*?备战\][^\r\n]*?阵容:前台\s*([^;\r\n]+?);\s*后台\s*([^\r\n|]+)", text, re.M):
            front_raw = m_lineup.group(1).strip()
            back_raw = m_lineup.group(2).strip()
            state.recent_front_names = [n.strip() for n in front_raw.split("、") if n.strip()]
            state.recent_back_names = [n.strip() for n in back_raw.split("、") if n.strip()]

        m_eq_sec = re.search(r"### 程序给角色穿上的装备[^\n]*\r?\n(.*?)(?=\r?\n## |\r?\n### |\Z)", text, re.S)
        if m_eq_sec:
            equipped_map: dict[str, list[str]] = {}
            for ln in m_eq_sec.group(1).splitlines():
                m_r = re.match(r"^-\s*([^:]+):(.+)$", ln.strip())
                if m_r:
                    items = [re.sub(r"\([^)]*\)", "", it).strip() for it in m_r.group(2).split("、") if it.strip()]
                    equipped_map[m_r.group(1).strip()] = items
            state.equipped = equipped_map

        m_marks = re.search(r"## 截图标号\s*\r?\n([^\r\n#]+)", text)
        if m_marks:
            state.marks = _parse_marks(m_marks.group(1))

        m_exec = re.search(r"## 执行结果\s*\r?\n(.*?)(?=\r?\n## |\Z)", text, re.S)
        if m_exec:
            state.exec_errors = [
                ln.strip("- ").strip() for ln in m_exec.group(1).splitlines() if ln.strip()
            ]
            for m_clr in re.finditer(r"拖到\s+(?:前台|后台|备战席)\d+号\s+([^\s;；]+);程序记的这名角色的装备已清掉", m_exec.group(1)):
                state.equipped.pop(m_clr.group(1).strip(), None)
        elif "## 当前界面" in text or "## 现在的界面" in text:
            state.exec_errors = []
        # 若本条执行结果已买过/失败买某格商店卡, 且没有在同一条消息里出现新商店列表, 先剔除该格防止重复购买
        if m_exec and "商店(" not in text and state.shop:
            bought_or_failed = {
                int(m_b.group(1))
                for m_b in re.finditer(r"买商店第\s*(\d+)\s*格", m_exec.group(1))
            }
            if bought_or_failed:
                state.shop = [s for s in state.shop if s.slot not in bought_or_failed]
                state.shop_upgrades = [u for u in state.shop_upgrades if u[0] not in bought_or_failed]
        # 若本条执行结果已消耗道具栏里的某件一次性道具且未给出新道具栏, 先扣减防重复拖动
        if m_exec and "道具栏(" not in text and state.items:
            for m_used in re.finditer(r"把道具「([^」]+)」拖到", m_exec.group(1)):
                used_name = m_used.group(1).strip()
                if used_name not in ("特权赋予卡", "员工投影仪", "完美投影仪"):
                    continue
                next_items: list[ItemSlot] = []
                decremented = False
                for it in state.items:
                    if not decremented and it.name == used_name:
                        decremented = True
                        if (it.count or 1) > 1:
                            next_items.append(ItemSlot(it.name, (it.count or 1) - 1, it.x, it.y))
                        continue
                    next_items.append(it)
                state.items = next_items

    return state


# G1 攻略【4连击2小小巨人】横向展开直角坐标系:目标阵容与阶段优先级
# 那刻夏 2 星即停, 不追 3 星; 2 星后全经济速升 9 级补齐 4/5 费卡
_G1_TARGETS: dict[str, dict[str, Any]] = {
    "那刻夏": {"zone": "front", "star": 2, "prio": 100},
    "刻律德菈": {"zone": "back", "star": 2, "prio": 95},
    "花火": {"zone": "front", "star": 2, "prio": 90},
    "知更鸟": {"zone": "front", "star": 2, "prio": 85},
    "星期日": {"zone": "back", "star": 2, "prio": 80},
    "昔涟": {"zone": "front", "star": 2, "prio": 75},
    "大丽花": {"zone": "back", "star": 2, "prio": 72},
    "寒鸦": {"zone": "back", "star": 2, "prio": 70},
    "风堇": {"zone": "back", "star": 2, "prio": 65},
    "千冶•刃": {"zone": "back", "star": 2, "prio": 60},
    "白露": {"zone": "back", "star": 1, "prio": 50},
}
_G1_CORE_COMPOSE = (
    "梦境交织星徽",
    "火力风暴潮",
    "反螺旋舞步",
    "永动机",
)
_G1_SECONDARY_COMPOSE = (
    "胜利之旗",
    "蓄能帆",
    "电磁弹射器",
    "痛觉阻断芯片",
    "高周波电锯",
    "冷笑话引擎",
)
_G1_COMPOSE_PRIO = _G1_CORE_COMPOSE + _G1_SECONDARY_COMPOSE
_G1_STACKABLE_EQUIPS = frozenset(("火力风暴潮", "胜利之旗"))
# 不可作为普通战斗进阶装备穿戴的类别/物品(如简易散件、红/蓝钻星徽合成材料、阿哈/银狼专属件、普通垃圾袋)
_NON_COMBAT_EQUIP_KINDS = ("简易", "钻石", "阿哈", "银狼")
_MATERIAL_EQUIP_NAMES = frozenset({"红钻", "蓝钻", "垃圾袋"})
_OVERFLOW_EXCLUDED_NAMES = frozenset({"永动机", "梦境交织星徽"}) | _MATERIAL_EQUIP_NAMES


def _is_adv_equip(name: str, kind: str) -> bool:
    """是否为可穿戴的进阶/特殊战斗装备(排除简易散件、红/蓝钻合成材料、阿哈/银狼专属件及普通垃圾袋)."""
    clean_name = name.strip()
    clean_kind = kind.strip()
    if clean_name in _MATERIAL_EQUIP_NAMES:
        return False
    if any(tok in clean_kind for tok in _NON_COMBAT_EQUIP_KINDS):
        return False
    return True
_G1_EQUIP_PREF: dict[str, tuple[str, ...]] = {
    "那刻夏": ("梦境交织星徽", "火力风暴潮", "反螺旋舞步", "高周波电锯", "冷笑话引擎"),
    "昔涟": ("永动机", "蓄能帆", "胜利之旗"),
    "知更鸟": ("永动机", "胜利之旗"),
    "花火": ("蓄能帆", "胜利之旗"),
    "刻律德菈": ("电磁弹射器", "胜利之旗"),
    "风堇": ("痛觉阻断芯片", "胜利之旗"),
    "白露": ("胜利之旗", "痛觉阻断芯片"),
    "大丽花": ("胜利之旗", "痛觉阻断芯片"),
    "星期日": ("胜利之旗", "痛觉阻断芯片"),
    "寒鸦": ("胜利之旗", "痛觉阻断芯片"),
    "千冶•刃": ("高周波电锯", "胜利之旗"),
}
_G1_CHOICE_KEYWORDS = {
    "梦境交织星徽套组": 22,
    "梦境交织星徽": 20,
    "公司军火更新•金": 18,
    "钻石恒永久": 16,
    "好运来": 15,
    "火力风暴潮": 14,
    "反螺旋舞步": 14,
    "永动机": 14,
    "梦境交织": 10,
    "连击": 9,
    "小小巨人": 8,
    "红钻贵族": 8,
    "蓝钻贵族": 8,
    "红钻": 7,
    "折叠小刀": 7,
    "轮滑鞋": 7,
    "生命之花": 6,
    "光能电池": 5,
    "暴击": 5,
    "火药味": 5,
    "追击星徽": -10,
    "追击": -3,
}
# 简易武装箱基础件按 G1 合成目标(梦境交织星徽/火力风暴潮/反螺旋舞步/永动机)排序
_G1_BOX_ITEM_PRIO = {
    "折叠小刀": 9,
    "轮滑鞋": 9,
    "红钻": 8,
    "光能电池": 8,
    "和平手枪": 8,
    "生命之花": 6,
    "量产型装甲": 6,
    "以太钻头": 6,
    "幸运星": 4,
}
_ECON_KEYWORDS = {
    "金币": 5,
    "晶矿": 4,
    "利息": 5,
    "经验": 4,
    "免费刷新": 3,
    "棱彩": 3,
    "装备": 3,
    "武装箱": 3,
    "升级": 3,
    "伤害": 2,
    "速度": 2,
    "治疗": 1,
}
_BAD_KEYWORDS = {
    "减少": -2,
    "降低": -2,
    "扣除": -2,
    "变废为宝": -35,
    "能量逃逸": -35,
    "忽快忽慢": -25,
    "融资危机": -30,
    "时间刺客": -25,
    "净化身心": -25,
    "笑面可惩": -25,
}
_SKIP_MARKS = {
    "图例",
    "攻略",
    "刷新",
    "确认",
    "确认选择",
    "确认更换",
    "确定",
    "返回",
    "取消",
    "跳过",
    "关闭",
    "收起",
    "展开",
    "详情",
    "查看详情",
    "奖励预览",
    "投资环境",
    "投资策略",
    "主角光环",
    "补给",
    "遭遇",
    "遭遇节点",
    "返回备战界面",
    "领取茶歇奖励",
    "备战阶段",
    "补给阶段",
    "前台区域",
    "后台区域",
    "出战",
    "购买经验",
    "商店",
    "开启",
    "已选择",
    "巡海游侠",
    "梦境交织",
    "奇兽花园",
    "双龙吟",
    "机心巧匠",
    "骇入效果",
    "选择装备",
    "开拓商店",
    "打开商店",
    "有商品可购买",
    "累计消耗解锁",
    "星穹列车",
    "选择一个",
    "两个都带走",
    "00",
    "血",
}


def _is_noise_mark(label: str) -> bool:
    lbl = label.strip()
    if not lbl or len(lbl) <= 1 or lbl.isdigit():
        return True
    if lbl in _SKIP_MARKS:
        return True
    if lbl.startswith(("请选择", "刷新次数", "刷新还剩", "剩余次数", "已选择", "累计消耗")):
        return True
    if re.fullmatch(r"\d+(?:/\d+)+", lbl):
        return True
    if re.fullmatch(r"Lv\.?\d*", lbl, re.I):
        return True
    if re.fullmatch(r"W?\d+-\d+", lbl, re.I):
        return True
    return False


def _g1_prio(name: str) -> int:
    return _G1_TARGETS.get(name, {}).get("prio", 0)


def _rail_names(units: list[UnitSlot]) -> set[str]:
    return {
        s.name
        for s in units
        if not s.empty and not s.is_item and s.name and _norm_role_name(s.name) in _RAIL_ALL_ROLES
    }


def _rail_transition_active(state: GameState) -> bool:
    """1~2 位面(<=6级)且阵容未全满 G1 目标卡时, 允许 瓦尔特/三月七 过渡凑 2 开拓银轨."""
    if state.level > 6:
        return False
    core_count = sum(
        1
        for s in (state.board["front"] + state.board["back"])
        if not s.empty and not s.is_item and s.name in _G1_TARGETS
    )
    return core_count < max(state.cap, 1)


def _rail_need_second(state: GameState, board_units: list[UnitSlot] | None = None, all_units: list[UnitSlot] | None = None) -> bool:
    """当前场上开拓银轨不足 2 人, 且手里/场上有 1 个开拓角色(或极早期<=4级)值得凑一对."""
    if not _rail_transition_active(state):
        return False
    m_nd = re.match(r"^(\d+)-(\d+)$", state.node or "")
    if m_nd and (int(m_nd.group(1)) >= 2 or (int(m_nd.group(1)) == 1 and int(m_nd.group(2)) >= 9)):
        return False
    if board_units is None:
        board_units = state.board["front"] + state.board["back"]
    g1_on_board = sum(
        1 for s in board_units if not s.empty and not s.is_item and s.name in _G1_TARGETS
    )
    if g1_on_board >= 4:
        return False
    if all_units is None:
        all_units = board_units + state.board["bench"]
    on_board = _rail_names(board_units)
    if len(on_board) >= 2:
        return False
    total = _rail_names(all_units) - _SOLD_RAIL_ROLES
    return len(total) >= 1 or state.level <= 4


def _cyrene_ready(state: GameState) -> bool:
    """昔涟是否已有/立即可合「永动机」(或可用拆装扳手从队友身上转过来)."""
    if "永动机" in state.equipped.get("昔涟", []):
        return True
    # 角色被特效遮成「认不出」时程序把装备记在「认不出的角色」下, 永动机只属昔涟核心装
    if "永动机" in state.equipped.get("认不出的角色", []):
        return True
    if any(name == "永动机" for _, name, kind in state.equipment if _is_adv_equip(name, kind)):
        return True
    if any("永动机" in prod for _, _, prod in state.craftable):
        return True
    if state.has_infinite_wrench and any(
        n != "昔涟" and "永动机" in eqs for n, eqs in state.equipped.items()
    ):
        return True
    return False


def _cyrene_slot_in_board(state: GameState) -> UnitSlot | None:
    """定位场上「昔涟」; 被特效遮成「认不出」的前台 4 费格按昔涟处理."""
    for s in state.board["front"] + state.board["back"]:
        if not s.empty and s.name == "昔涟":
            return s
    if any(not s.empty and s.name == "昔涟" for s in state.board["bench"]):
        return None
    return next(
        (
            s for s in state.board["front"]
            if not s.empty and s.name == "认不出" and s.cost == 4
        ),
        None,
    )


def _must_do_before_ready(state: GameState) -> list[dict[str, Any]]:
    """开战前必做: 补满上场空位、给场上昔涟穿「永动机」(轮次保护兜底, 杜绝空位/裸奔昔涟开战)."""
    acts: list[dict[str, Any]] = []
    board = {z: list(state.board[z]) for z in ("front", "back")}
    deployed = sum(1 for s in board["front"] + board["back"] if not s.empty and not s.is_item)
    cap = state.cap
    on_board_names = {s.name for s in board["front"] + board["back"] if not s.empty and s.name}
    obscured_cyrene = _cyrene_slot_in_board(state)
    if obscured_cyrene is not None:
        on_board_names.add("昔涟")
    herta_banned = _herta_banned(state.board["front"] + state.board["back"] + state.board["bench"])
    bench_chars = [
        s for s in state.board["bench"]
        if not s.empty and not s.is_item and s.name and s.name != "认不出"
    ]
    # 1) 补空位: 优先 G1 目标, 不重复上同名卡; 有花火或星期日时禁上大黑塔
    while deployed < cap and len(acts) < 3:
        cands = [
            c for c in bench_chars
            if c.name not in on_board_names
            and c.name not in _FAILED_DEPLOY_NAMES
            and not (herta_banned and c.name == "大黑塔")
        ]
        if not cands:
            break
        c = max(cands, key=lambda s: (_unit_prio(state, s.name), s.stars, s.cost, -s.index))
        prefer = _g1_zone(state, c.name, c.role_pos)
        empty_front = [s.index for s in board["front"] if s.empty]
        empty_back = [s.index for s in board["back"] if s.empty]
        if prefer == "front":
            target = "front" if empty_front else ("back" if empty_back else "")
        elif prefer == "back":
            target = "back" if empty_back else ("front" if empty_front else "")
        else:
            target = "front" if empty_front else ("back" if empty_back else "")
        if not target:
            break
        idx = empty_front[0] if target == "front" else empty_back[0]
        acts.append(
            {
                "type": "move",
                "zone": "bench",
                "index": c.index,
                "to_zone": target,
                "to_index": idx,
                "reason": f"开战前补空位: 将备战席{c.index}号「{c.name}」上场到{target}{idx}号",
            }
        )
        board[target] = [
            UnitSlot(
                zone=target,
                index=idx,
                name=c.name,
                stars=c.stars,
                cost=c.cost,
                role_pos=_lookup_role_pos(c.name, c.role_pos),
                empty=False,
                coord=c.coord,
            )
            if s.index == idx else s
            for s in board[target]
        ]
        deployed += 1
        on_board_names.add(c.name)
        bench_chars = [b for b in bench_chars if b.index != c.index]
    # 2) 装备栏里有「永动机」且场上昔涟未穿, 必给昔涟
    cyrene = next(
        (s for s in board["front"] + board["back"] if not s.empty and s.name == "昔涟"), None
    )
    if cyrene is None and obscured_cyrene is not None:
        cyrene = next(
            (s for s in board[obscured_cyrene.zone] if s.index == obscured_cyrene.index), None
        )
    if (
        cyrene is not None
        and any(name == "永动机" for _, name, kind in state.equipment if _is_adv_equip(name, kind))
        and "永动机" not in state.equipped.get("昔涟", [])
        and (cyrene.zone, cyrene.index) not in _FULL_EQUIP_SLOTS
        and (cyrene.zone, cyrene.index, "永动机") not in _FAILED_EQUIP_ITEMS
        and len(acts) < 5
    ):
        acts.append(
            {
                "type": "equip",
                "text": "永动机",
                "zone": cyrene.zone,
                "index": cyrene.index,
                "reason": f"开战前补核心装: 给{cyrene.zone}{cyrene.index}号「昔涟」穿「永动机」",
            }
        )
    # 3) 若那刻夏在场上但不在前台1号且前台1号空着(连击地格), 顺手挪回前台1号
    f1 = next((s for s in board["front"] if s.index == 1), None)
    anaxa_slot = next(
        (s for s in board["front"] + board["back"] if not s.empty and s.name == "那刻夏"),
        None,
    )
    if f1 is not None and f1.empty and anaxa_slot is not None and not (anaxa_slot.zone == "front" and anaxa_slot.index == 1) and len(acts) < 5:
        acts.append(
            {
                "type": "move",
                "zone": anaxa_slot.zone,
                "index": anaxa_slot.index,
                "to_zone": "front",
                "to_index": 1,
                "reason": f"开战前归位: 将「那刻夏」从{anaxa_slot.zone}{anaxa_slot.index}号移至前台1号【连击地格】",
            }
        )
    return acts


def _herta_banned(units: list[UnitSlot]) -> bool:
    """已有花火或星期日任一拉条角色时禁用大黑塔: 拉条会优先给大黑塔而非主C那刻夏."""
    names = {s.name for s in units if not s.empty and s.name}
    return "花火" in names or "星期日" in names


def _encounter_nodes_for_plane(plane: int) -> frozenset[str]:
    prefix = f"{plane}-"
    parsed = {n for n in _ENCOUNTER_NODES if n.startswith(prefix)}
    if parsed:
        return frozenset(parsed)
    return frozenset(n for n in _DEFAULT_ENCOUNTER_NODES if n.startswith(prefix))


def _is_encounter_node(state: GameState) -> bool:
    if "遭遇" in state.node_kind:
        return True
    m = re.match(r"^(\d+)-(\d+)$", state.node or "")
    if not m:
        return False
    return state.node in _encounter_nodes_for_plane(int(m.group(1)))


def _is_pre_encounter(state: GameState) -> bool:
    """处于遭遇节点本身(开打前)或紧邻遭遇节点的前一关."""
    if _is_encounter_node(state):
        return True
    m = re.match(r"^(\d+)-(\d+)$", state.node or "")
    if not m:
        return False
    plane, idx = int(m.group(1)), int(m.group(2))
    next_node = f"{plane}-{idx + 1}"
    return next_node in _encounter_nodes_for_plane(plane)


def _has_sustain(units: list[UnitSlot]) -> bool:
    return any(
        not s.empty and not s.is_item and s.name and _norm_role_name(s.name) in _SUSTAIN_ROLES
        for s in units
    )


def _unit_prio(state: GameState, name: str, board_units: list[UnitSlot] | None = None) -> int:
    """综合优先级: G1 核心(50~100) > 全局唯一生存位(88; 更优生存位替换89) > 开拓银轨过渡(瓦尔特30/三月七25) > 缺永动机的昔涟(1) > 其余打工(0)."""
    if name == "大黑塔" and _herta_banned(
        state.board["front"] + state.board["back"] + state.board["bench"]
    ):
        return -100
    base = 1 if (name == "昔涟" and not _cyrene_ready(state)) else _g1_prio(name)
    # 全局保底生存位: 场上无生存位时提升备战席生存位至88以便换上;
    # 场上仅1名生存位时保护其不被非生存位顶掉(88), 仅允许更优生存位替换(89), 且不顶掉那刻夏/刻律德菈/花火(>=90)
    norm_name = _norm_role_name(name)
    if norm_name in _SUSTAIN_ROLES:
        if board_units is None:
            board_units = state.board["front"] + state.board["back"]
        board_sustain = [
            s for s in board_units
            if not s.empty and not s.is_item and s.name and _norm_role_name(s.name) in _SUSTAIN_ROLES
        ]
        if not board_sustain:
            return max(base, 88)
        if len(board_sustain) == 1:
            sole_name = _norm_role_name(board_sustain[0].name)
            if sole_name == norm_name:
                return max(base, 88)
            if _SUSTAIN_PRIO.get(norm_name, 0) > _SUSTAIN_PRIO.get(sole_name, 0):
                return max(base, 89)
    if base > 0:
        return base
    if name in _RAIL_TRANSITION_ROLES and _rail_transition_active(state):
        if board_units is None:
            board_units = state.board["front"] + state.board["back"]
        on_board = _rail_names(board_units)
        if name in on_board and len(on_board) == 2:
            return _RAIL_TRANSITION_PRIO[name]
        if len(on_board) < 2:
            return _RAIL_TRANSITION_PRIO[name]
    return 0


def _g1_star_goal(name: str) -> int:
    return _G1_TARGETS.get(name, {}).get("star", 0)


def _g1_zone(state: GameState, name: str, role_pos: str = "") -> str:
    cfg = _G1_TARGETS.get(name)
    if cfg:
        zone = cfg["zone"]
        # 刻律德菈固定站后台; 仅在核心前排未齐且<=6级时允许星期日暂顶前台
        if name == "星期日" and state.level <= 6:
            core_front = {
                s.name
                for s in state.board["front"]
                if not s.empty and s.name in ("那刻夏", "花火", "知更鸟", "昔涟")
            }
            if len(core_front) < 3:
                return "front"
        return zone
    pos = _lookup_role_pos(name, role_pos)
    if pos == "前台":
        return "front"
    if pos == "后台":
        return "back"
    return "前后台"


def _all_units(state: GameState, bought_names: set[str] | None = None) -> list[UnitSlot]:
    units = [s for s in state.board["front"] + state.board["back"] + state.board["bench"] if not s.empty and not s.is_item and s.name]
    if bought_names:
        units.extend(UnitSlot(zone="bench", index=0, name=n, stars=1, cost=1, empty=False) for n in bought_names)
    return units


def _g1_copies(state: GameState, name: str, bought_names: set[str] | None = None) -> int:
    return sum(3 ** (max(s.stars, 1) - 1) for s in _all_units(state, bought_names) if s.name == name)


def _g1_has_star(state: GameState, name: str, star: int) -> bool:
    return any(s.name == name and s.stars >= star for s in _all_units(state))


def _score_text(txt: str) -> int:
    score = 0
    for kw, w in _ECON_KEYWORDS.items():
        if kw in txt:
            score += w
    for kw, w in _BAD_KEYWORDS.items():
        if kw in txt:
            score += w
    for kw, w in _G1_CHOICE_KEYWORDS.items():
        if kw in txt:
            score += w
    score += _tq_score_boost(txt)
    return score


_SPOTLIGHT_SKIP_EXACT = {
    "返回备战界面",
    "选择一个角色获得主角光环",
    "尚未选择角色作为主角",
    "尚未选择主角角色和光环",
    "尚未选择主角光环",
    "角色详情",
    "适配角色",
    "确认",
    "选择",
    "刷新",
    "持有",
    "主角空位",
    "失败保险",
    "输出",
    "辅助",
    "治疗",
    "防御",
    "1费",
    "2费",
    "3费",
    "4费",
    "5费",
    "1费输出",
    "2费输出",
    "3费输出",
    "后台专家",
    "前台专家",
    "后台输出",
    "前台输出",
    "生存精英奖励",
    "生存输出",
    "前排辅助",
    "后排辅助",
    "全能辅助",
    "控制辅助",
    "输出核心",
    "生存核心",
}
_SPOTLIGHT_SKIP_SUBSTR = (
    "刷新还剩",
    "敌人难度",
    "尚未选择",
    "光环界面",
    "主角光环",
    "提供",
    "加成",
    "出售",
    "失败时",
    "费用",
    "角色详情",
    "适配角色",
)


def _detect_spotlight_slots(url: str) -> tuple[list[bool], list[bool], bool] | None:
    """用截图缩略格下半区域亮度与方差判断前/后台格及主角空位是否已有角色."""
    if not url or not url.startswith("data:"):
        return None
    try:
        from PIL import Image, ImageStat

        b64 = url.split(",", 1)[1]
        img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        w, h = img.size

        def _is_occupied(nx: float, ny: float) -> bool:
            cx, cy = int(nx * w), int(ny * h)
            box = (max(0, cx - 15), max(0, cy + 5), min(w, cx + 15), min(h, cy + 22))
            if box[2] <= box[0] or box[3] <= box[1]:
                return False
            st = ImageStat.Stat(img.crop(box))
            mean = sum(st.mean) / 3.0
            std = sum(st.stddev) / 3.0
            return std > 18.0 and mean > 80.0

        front_occ = [_is_occupied(x, y) for x, y in _SPOTLIGHT_FRONT_COORDS]
        back_occ = [_is_occupied(x, y) for x, y in _SPOTLIGHT_BACK_COORDS]
        target_occ = _is_occupied(*_SPOTLIGHT_TARGET_COORD)
        return front_occ, back_occ, target_occ
    except Exception:
        return None


def _detect_unit_gear_counts(url: str, slots: list[UnitSlot]) -> dict[tuple[str, int], int]:
    """从备战截图检测每个角色槽位下方 3 个迷你装备格的占用数量(0..3)."""
    if not url or "base64," not in url or not slots:
        return {}
    try:
        from PIL import Image, ImageStat

        b64 = url.split(",", 1)[1]
        img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        w, h = img.size
        counts: dict[tuple[str, int], int] = {}
        for s in slots:
            if s.empty or s.is_item or not s.coord:
                continue
            cx, cy = s.coord
            if s.zone == "bench":
                sw, sh = 0.059, 0.120
            elif s.zone == "front":
                sw, sh = (0.050, 0.093) if cy > 0.40 else (0.062, 0.116)
            else:
                sw, sh = (0.054, 0.094) if cy > 0.625 else (0.066, 0.120)
            y1 = max(0, int((cy + sh / 2.0 + 0.002) * h))
            y2 = min(h, int((cy + sh / 2.0 + 0.025) * h))
            x1 = max(0, int((cx - sw / 2.0) * w))
            x2 = min(w, int((cx + sw / 2.0) * w))
            if y2 <= y1 or x2 <= x1 + 6:
                continue
            n_gear = 0
            for k in range(3):
                sx1 = x1 + int((x2 - x1) * k / 3) + 1
                sx2 = x1 + int((x2 - x1) * (k + 1) / 3) - 1
                if sx2 <= sx1:
                    continue
                st = ImageStat.Stat(img.crop((sx1, y1, sx2, y2)))
                avg_std = sum(st.stddev) / 3.0
                avg_mean = sum(st.mean) / 3.0
                if s.zone == "bench":
                    if avg_std >= 25.0 and avg_mean >= 50.0:
                        n_gear += 1
                else:
                    if avg_std >= 28.0:
                        n_gear += 1
            counts[(s.zone, s.index)] = n_gear
        return counts
    except Exception:
        return {}


_STAR_READER: Any = None


def _get_star_reader():
    """懒加载 cwagent 的 star_colors / 裁图工具, 用于补读文本缺失星级的槽位."""
    global _STAR_READER
    if _STAR_READER is not None:
        return _STAR_READER
    cw_site = _find_cwagent_site()
    if cw_site and cw_site not in sys.path:
        sys.path.insert(0, cw_site)
    try:
        from cwagent.vision.cards import star_colors  # type: ignore
        from cwagent.vision.board import _bgr, _crop, _size  # type: ignore

        _STAR_READER = (star_colors, _bgr, _crop, _size)
    except Exception:
        _STAR_READER = False
    return _STAR_READER


def _detect_unit_stars(url: str, slots: list[UnitSlot], shop_open: bool = True) -> dict[tuple[str, int], int]:
    """对文本未给出星级的非空角色槽位, 从当前截图补读真实星级(1..3)."""
    targets = [
        s
        for s in slots
        if not s.empty and not s.is_item and s.coord and s.stars_unknown
    ]
    if not targets or not url or "base64," not in url:
        return {}
    reader = _get_star_reader()
    if not reader:
        return {}
    star_colors, _bgr, _crop, _size = reader
    try:
        from PIL import Image

        b64 = url.split(",", 1)[1]
        img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        bgr = _bgr(img.resize((1920, 1080)) if img.size != (1920, 1080) else img)
        found: dict[tuple[str, int], int] = {}
        for s in targets:
            cx, cy = s.coord  # type: ignore[misc]
            w, h = _size(s.zone, shop_open)
            card = _crop(bgr, cx, cy, w, h)
            gold, blue = star_colors(card)
            val = blue if blue and not gold else gold
            if 1 <= val <= 3:
                found[(s.zone, s.index)] = val
        return found
    except Exception:
        return {}


def _is_valid_role_name(name: str) -> bool:
    clean = name.strip()
    if not clean:
        return False
    return not any(tok in clean for tok in ("认不出", "未知", "空位", "?", "？"))


def _touched_board_slots(exec_lines: list[str]) -> set[tuple[str, int]]:
    """从本轮执行结果里提取发生过移入/移出/替换/出售的场上格子, 避免把装备/拖拽误当换人."""
    touched: set[tuple[str, int]] = set()
    zone_map = {"前台": "front", "后台": "back", "备战席": "bench"}
    for line in exec_lines:
        if "没成功" in line or "失败" in line or "未移动" in line:
            continue
        if "装备" in line or "拆装扳手" in line:
            continue
        if not any(kw in line for kw in ("→", "移到", "换下", "换上", "卖掉", "出售", "替换")):
            continue
        for m in re.finditer(r"(前台|后台|备战席)(\d+)号", line):
            touched.add((zone_map[m.group(1)], int(m.group(2))))
    return touched


def _restore_unknown_board_slots(
    zone: str,
    slots: list[UnitSlot],
    other_slots: list[UnitSlot],
    cached_slots: list[UnitSlot],
    recent_names: list[str],
    touched: set[tuple[str, int]],
    allow_recent: bool,
    spotlight_owner: str = "",
) -> list[UnitSlot]:
    """当特效遮挡导致本轮某场上格子变成「认不出」时, 安全地从同节点缓存或上回合阵容还原真名."""
    known_names = {
        s.name
        for s in (slots + other_slots)
        if not s.empty and not s.is_item and _is_valid_role_name(s.name)
    }
    cached_by_idx = {
        s.index: s
        for s in cached_slots
        if not s.empty and not s.is_item and _is_valid_role_name(s.name)
    }
    out = list(slots)
    for i, s in enumerate(out):
        if s.empty or s.is_item or _is_valid_role_name(s.name):
            continue
        if (zone, s.index) in touched:
            continue
        restored_name = ""
        restored_stars = s.stars
        restored_stars_unknown = s.stars_unknown
        restored_cost = s.cost
        c_slot = cached_by_idx.get(s.index)
        if c_slot and c_slot.name not in known_names:
            restored_name = c_slot.name
            if restored_stars_unknown and not c_slot.stars_unknown and c_slot.stars >= 1:
                restored_stars = c_slot.stars
                restored_stars_unknown = False
            restored_cost = c_slot.cost or s.cost
        elif (
            zone == "front"
            and s.index == 1
            and spotlight_owner == "那刻夏"
            and "那刻夏" not in known_names
        ):
            restored_name = "那刻夏"
            restored_cost = 1
        elif allow_recent and 1 <= s.index <= len(recent_names):
            cand = recent_names[s.index - 1].strip()
            if _is_valid_role_name(cand) and cand not in known_names:
                restored_name = cand
        if not restored_name:
            continue
        nat = _lookup_role_pos(restored_name)
        out[i] = UnitSlot(
            zone=s.zone,
            index=s.index,
            name=restored_name,
            stars=restored_stars,
            stars_unknown=restored_stars_unknown,
            cost=restored_cost,
            role_pos=nat,
            wrong_pos=(zone == "back" and nat == "前台"),
            empty=False,
            is_item=False,
            coord=s.coord,
        )
        known_names.add(restored_name)
        _log(f"RESTORE {zone}{s.index}号 认不出 -> {restored_name}({restored_stars}星)")
    return out


def _detect_spotlight_difficulty_sides(url: str) -> tuple[bool, bool]:
    """检测左右两张主角光环卡是否带有红色「敌人难度 +N」横幅."""
    if not url or not url.startswith("data:"):
        return False, False
    try:
        from PIL import Image

        b64 = url.split(",", 1)[1]
        img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        w, h = img.size

        def _has_diff_ribbon(x0: float, x1: float) -> bool:
            rows_above = 0
            ix0, ix1 = int(x0 * w), int(x1 * w)
            total = max(1, ix1 - ix0)
            for y in range(int(0.50 * h), int(0.68 * h)):
                hits = 0
                for x in range(ix0, ix1):
                    r, g, b = img.getpixel((x, y))
                    if 85 <= r <= 210 and (r - g) >= 35 and (r - b) >= 20 and g <= 115 and b <= 115:
                        hits += 1
                if hits / total >= 0.45:
                    rows_above += 1
                    if rows_above >= 5:
                        return True
            return False

        return _has_diff_ribbon(0.14, 0.29), _has_diff_ribbon(0.71, 0.86)
    except Exception:
        return False, False


def _parse_spotlight_refresh_info(state: GameState) -> tuple[int | None, int | None]:
    """从光环界面标号/文本解析 (刷新单价金币, 剩余刷新次数); 未知返回 None."""
    texts = list(state.marks.values()) + [_current_screen_text(state.last_text), state.last_text]
    cost: int | None = None
    left: int | None = None
    for t in texts:
        m_free = re.search(r"免费刷新还剩\s*(\d+)\s*次", t)
        if m_free:
            cost = 0
            left_v = int(m_free.group(1))
            left = left_v if left is None else max(left, left_v)
            continue
        m_paid = re.search(r"(\d+)\s*刷新还剩\s*(\d+)\s*次", t)
        if m_paid:
            if cost is None:
                cost = int(m_paid.group(1))
            left_v = int(m_paid.group(2))
            left = left_v if left is None else max(left, left_v)
            continue
        if cost is None:
            m_btn = re.search(r"[×xX]\s*(\d+)\s*刷新", t)
            if m_btn:
                cost = int(m_btn.group(1))
        if left is None:
            m_left = re.search(r"(?:刷新还剩|刷新次数|剩余刷新)[^\d]{0,4}(\d+)", t)
            if m_left:
                left = int(m_left.group(1))
    return cost, left


def _pick_spotlight_card(
    state: GameState,
    diff_sides: tuple[bool, bool] = (False, False),
) -> tuple[str | None, int | None, int]:
    """从标号与条目说明里识别并评分选出最佳主角光环卡 (卡名, 0左/1右/None, 分数)."""
    raw_cands: list[tuple[int, str]] = []
    for mid, label in sorted(state.marks.items()):
        lbl = label.strip()
        if not lbl or len(lbl) <= 1 or lbl.isdigit():
            continue
        if lbl in _SKIP_MARKS or lbl in _SPOTLIGHT_SKIP_EXACT:
            continue
        if any(sub in lbl for sub in _SPOTLIGHT_SKIP_SUBSTR):
            continue
        if lbl.endswith("。") or "，" in lbl or "、" in lbl or "+" in lbl:
            continue
        raw_cands.append((mid, lbl))

    if not raw_cands:
        if diff_sides[0] != diff_sides[1]:
            safe_side = 0 if not diff_sides[0] else 1
            return None, safe_side, 0
        return None, None, -500 if (diff_sides[0] and diff_sides[1]) else 0

    # 优先从命中 spotlight_descs 的正式光环卡中按标号顺序(从左到右)分配左右侧, 避免 OCR 杂标号打乱配对
    sp_cands = [(mid, lbl) for mid, lbl in raw_cands if lbl in state.spotlight_descs]
    pair_list = sp_cands if len(sp_cands) == 2 else (raw_cands if len(raw_cands) == 2 else [])
    side_map: dict[int, int] = {mid: i for i, (mid, _) in enumerate(pair_list)}

    scored: list[tuple[int, int, str, int | None]] = []
    for mid, lbl in raw_cands:
        side: int | None = side_map.get(mid)
        desc = state.spotlight_descs.get(lbl) or state.entry_descs.get(lbl, "")
        sc = _score_text(lbl + " " + desc)
        if lbl in state.spotlight_descs:
            sc += 50
        elif lbl in state.entry_descs:
            sc += 20
        for kw in ("强度", "伤害", "加成", "速度", "攻击", "暴击", "击破", "护盾"):
            if kw in desc:
                sc += 3
        if side is not None and diff_sides[side]:
            # 卡面带红色「敌人难度 +N」横幅: 严格避开 (即使有换光环临时任务也不例外)
            sc -= 500
        elif (
            len(pair_list) == 0
            and len(raw_cands) == 1
            and any(
                "敌人难度" in v and 0 < m_id - mid <= 8
                for m_id, v in state.marks.items()
            )
        ):
            # 仅识别出 1 张光环卡且紧随其后出现「敌人难度+N」标号时, 视为高风险难度卡
            sc -= 500
        if "替罪羊" in (lbl + " " + desc) or "被出售" in (lbl + " " + desc) or "闭关" in lbl or "暂时离场" in desc:
            sc -= 200
        elif "敌人难度" in (lbl + " " + desc):
            sc -= 60
        elif "战斗失败" in (lbl + " " + desc) and (
            _ACTIVE_WIN_RATE_FIRST or not (_tq_active("spotlight_replace_4") and lbl == "领猎人")
        ):
            sc -= 60
        # 仅当主 C 不是前排(那刻夏)时才考虑后台专属光环; 否则惩罚纯后台光环避免拖到前排那刻夏身上
        if any(bk in (lbl + " " + desc) for bk in ("后台专家", "后台输出", "后台强度", "后排角色")):
            sc -= 40
        if lbl in ("逐日", "天选幸运儿", "战技精英", "毒药专家"):
            sc += 30
        if lbl == "从师":
            sc -= 8
        scored.append((sc, mid, lbl, side))

    scored.sort(key=lambda x: (-x[0], x[1]))
    best_sc, _, best_lbl, best_side = scored[0]
    return best_lbl, best_side, best_sc


def _pick_spotlight_char(state: GameState, occ: tuple[list[bool], list[bool], bool] | None) -> tuple[str, int, float, float, str]:
    """选择要拖到主角空位(0.500, 0.407)的场上角色格子."""
    cached_front = {s.index: s for s in _BOARD_CACHE.get("front", []) if not s.empty}
    cached_back = {s.index: s for s in _BOARD_CACHE.get("back", []) if not s.empty}

    candidates: list[tuple[int, int, int, int, str, float, float, str]] = []
    # zone_prio: front(0) < back(1)
    for idx, (x, y) in enumerate(_SPOTLIGHT_FRONT_COORDS):
        if occ is not None and not occ[0][idx]:
            continue
        slot = cached_front.get(idx + 1)
        if occ is None:
            if cached_front and slot is None:
                continue
            if not cached_front and idx >= max(1, len(state.recent_front_names)):
                continue
        stars = slot.stars if slot else 1
        cost = slot.cost if slot else 2
        name = (slot.name if slot else "") or (
            state.recent_front_names[idx] if idx < len(state.recent_front_names) else f"前台{idx + 1}号"
        )
        candidates.append((-_g1_prio(name), -stars, -cost, 0, idx, "front", x, y, name))

    for idx, (x, y) in enumerate(_SPOTLIGHT_BACK_COORDS):
        if occ is not None and not occ[1][idx]:
            continue
        slot = cached_back.get(idx + 1)
        if occ is None:
            if cached_back and slot is None:
                continue
            if not cached_back and idx >= len(state.recent_back_names):
                continue
        stars = slot.stars if slot else 1
        cost = slot.cost if slot else 1
        name = (slot.name if slot else "") or (
            state.recent_back_names[idx] if idx < len(state.recent_back_names) else f"后台{idx + 1}号"
        )
        candidates.append((-_g1_prio(name), -stars, -cost, 1, idx, "back", x, y, name))

    if not candidates:
        return "front", 1, _SPOTLIGHT_FRONT_COORDS[0][0], _SPOTLIGHT_FRONT_COORDS[0][1], "前台1号"

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    # 如果上一轮已经执行过拖拽但仍提示未选主角, 轮换到下一位有人的格子避免卡死
    exec_str = "\n".join(state.exec_errors)
    pick_idx = 0
    if "拖拽" in exec_str and state.turns_in_episode > 1:
        pick_idx = (state.turns_in_episode - 1) % len(candidates)
    _, _, _, _, idx, zone, x, y, name = candidates[pick_idx]
    return zone, idx + 1, x, y, name


def _decide_spotlight_choice(state: GameState) -> dict[str, Any]:
    global _TQ_REFRESH_TOGGLE, _SPOTLIGHT_REFRESH_USED
    diff_sides = _detect_spotlight_difficulty_sides(state.last_image_url)
    refresh_cost, refresh_left = _parse_spotlight_refresh_info(state)
    last_err = "\n".join(state.exec_errors)
    refresh_failed = any(k in last_err for k in ("画面几乎没变", "灰色的", "没有剩余", "无法刷新")) and (
        "刷新" in last_err or "0.714" in last_err or "0.716" in last_err
    )
    can_afford_refresh = (
        refresh_cost is not None
        and refresh_cost <= 1
        and refresh_left is not None
        and refresh_left > 0
        and not refresh_failed
        and not (state.node and state.gold < refresh_cost)
    )

    # 临时任务: 累计刷新主角光环30次 -> 仅在非保胜率模式、单价 <= 1 金币且有剩余次数时刷新
    if (not _ACTIVE_WIN_RATE_FIRST) and _tq_active("spotlight_refresh_30") and state.turns_in_episode <= 8 and can_afford_refresh and _SPOTLIGHT_REFRESH_USED < 2:
        side = _TQ_REFRESH_TOGGLE % 2
        _TQ_REFRESH_TOGGLE += 1
        _SPOTLIGHT_REFRESH_USED += 1
        rx, ry = (0.245, 0.714) if side == 0 else (0.806, 0.716)
        side_name = "左侧" if side == 0 else "右侧"
        return {
            "analysis": f"临时任务(spotlight_refresh_30)：刷新单价 {refresh_cost} 金、剩余 {refresh_left} 次，点击{side_name}光环「刷新」。",
            "actions": [
                {"type": "click", "x": rx, "y": ry, "reason": f"临时任务：点击{side_name}主角光环刷新"}
            ],
            "summary": f"临时任务：刷新{side_name}主角光环。",
        }

    occ = _detect_spotlight_slots(state.last_image_url)
    target_occupied = occ[2] if occ is not None else False
    need_char = (
        (not target_occupied)
        if occ is not None
        else (
            "尚未选择角色作为主角" in state.last_text
            or "尚未选择主角角色和光环" in state.last_text
            or "按钮现在是灰色的" in state.last_text
            or "画面几乎没变" in state.last_text
        )
    )
    need_card = (
        "尚未选择主角角色和光环" in state.last_text
        or "尚未选择主角光环" in state.last_text
        or need_char
    )

    best_card, best_side, best_score = _pick_spotlight_card(state, diff_sides)
    both_diff = diff_sides[0] and diff_sides[1]
    best_is_bad = (
        both_diff
        or (best_side is not None and diff_sides[best_side])
        or (
            best_card is not None
            and (
                "替罪羊" in best_card
                or "闭关" in best_card
                or "被出售" in state.spotlight_descs.get(best_card, "")
                or "暂时离场" in state.spotlight_descs.get(best_card, "")
            )
        )
        or (best_score <= -200)
    )
    # 两侧都是增加难度(或唯一候选是替罪羊/加难度)时, 仅在刷新单价 <= 1 金且本界面刷新未超 2 次时刷新
    if need_card and best_is_bad and can_afford_refresh and _SPOTLIGHT_REFRESH_USED < 2:
        if diff_sides[0] and not diff_sides[1]:
            side = 0
        elif diff_sides[1] and not diff_sides[0]:
            side = 1
        else:
            side = _SPOTLIGHT_REFRESH_USED % 2
        _SPOTLIGHT_REFRESH_USED += 1
        rx, ry = (0.245, 0.714) if side == 0 else (0.806, 0.716)
        side_name = "左侧" if side == 0 else "右侧"
        return {
            "analysis": f"规则模式处理 spotlight_choice：当前光环增加难度或不可选(左={diff_sides[0]}, 右={diff_sides[1]})，刷新单价 {refresh_cost} 金(<=1)、剩余 {refresh_left} 次，刷新{side_name}光环(第{_SPOTLIGHT_REFRESH_USED}/2次)。",
            "actions": [
                {"type": "click", "x": rx, "y": ry, "reason": f"避开增加难度光环，刷新{side_name}(单价{refresh_cost}金)"}
            ],
            "summary": f"spotlight_choice 刷新{side_name}光环({refresh_cost}金)。",
        }

    if not need_char and not need_card:
        return {
            "analysis": "规则模式处理 spotlight_choice：光环与主角均已选好，点击「确认」。",
            "actions": [{"type": "click_text", "text": "确认", "reason": "主角和光环已选好，点击确认"}],
            "summary": "spotlight_choice 点击确认。",
        }

    actions: list[dict[str, Any]] = []
    desc_parts: list[str] = []

    if need_card:
        if best_card:
            actions.append(
                {"type": "click_text", "text": best_card, "reason": f"选择主角光环「{best_card}」"}
            )
            desc_parts.append(f"选光环「{best_card}」")
        else:
            pick_side = best_side if best_side is not None else (1 if (diff_sides[0] and not diff_sides[1]) else 0)
            cx, cy = _SPOTLIGHT_CARD_COORDS[pick_side]
            side_name = "左侧" if pick_side == 0 else "右侧"
            actions.append(
                {"type": "click", "x": cx, "y": cy, "reason": f"未识别光环标题，点击{side_name}光环卡"}
            )
            desc_parts.append(f"点击{side_name}光环卡")

    if need_char:
        zone, slot_no, sx, sy, cname = _pick_spotlight_char(state, occ)
        tx, ty = _SPOTLIGHT_TARGET_COORD
        actions.append(
            {
                "type": "drag",
                "x": sx,
                "y": sy,
                "x2": tx,
                "y2": ty,
                "reason": f"将{zone}{slot_no}号「{cname}」拖到主角空位(0.500, 0.407)",
            }
        )
        desc_parts.append(f"拖动「{cname}」到主角空位")

    actions.append({"type": "click_text", "text": "确认", "reason": "选好光环和主角后点击确认"})
    summary_text = "，".join(desc_parts) if desc_parts else "确认主角光环"
    return {
        "analysis": f"规则模式处理 spotlight_choice：{summary_text}。",
        "actions": actions,
        "summary": f"spotlight_choice {summary_text}。",
    }


def _extract_role_marks(state: GameState) -> list[tuple[int, str]]:
    """从标号里精确提取知识库中已知的角色名."""
    role_map = _get_role_positions()
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for mid, raw_label in sorted(state.marks.items()):
        lbl = raw_label.strip()
        if _is_noise_mark(lbl):
            continue
        norm = _norm_role_name(lbl)
        if (norm in role_map or lbl in role_map) and norm not in seen:
            seen.add(norm)
            out.append((mid, lbl))
    return out


def _decide_dance(state: GameState) -> dict[str, Any]:
    """梦境交织共舞: 必须选中 2 个角色(出现 2 个「已选择」)再点「确认选择」, 优先花火与大丽花."""
    candidates: list[tuple[int, int, str]] = []
    selected_count = sum(1 for v in state.marks.values() if "已选择" in v)
    for mid, lbl in _extract_role_marks(state):
        prio = _DANCE_PRIO.get(lbl, _g1_prio(lbl))
        candidates.append((-prio, mid, lbl))

    confirm_btn = next(
        (lbl.strip() for lbl in state.marks.values() if "确认选择" in lbl),
        "确认选择",
    )

    if selected_count >= 2:
        return {
            "analysis": f"规则模式处理 dance：已选中 {selected_count} 名角色，点击「{confirm_btn}」。",
            "actions": [{"type": "click_text", "text": confirm_btn, "reason": "已选够2名共舞角色，确认选择"}],
            "summary": f"dance 点击「{confirm_btn}」。",
        }

    candidates.sort(key=lambda x: (x[0], x[1]))
    names = [c[2] for c in candidates]

    if len(names) < 2:
        card_coords = ((0.483, 0.331), (0.606, 0.331))
        actions: list[dict[str, Any]] = []
        if selected_count == 0:
            actions.extend(
                [
                    {"type": "click", "x": card_coords[0][0], "y": card_coords[0][1], "reason": "按坐标选择第1名共舞角色"},
                    {"type": "click", "x": card_coords[1][0], "y": card_coords[1][1], "reason": "按坐标选择第2名共舞角色"},
                ]
            )
        else:
            actions.append(
                {"type": "click", "x": card_coords[0][0], "y": card_coords[0][1], "reason": "补选另一名共舞角色"}
            )
        actions.append({"type": "click_text", "text": confirm_btn, "reason": "选满2名共舞角色后确认"})
        return {
            "analysis": f"规则模式处理 dance：已选{selected_count}人，识别角色不足2名，按坐标补选并点「{confirm_btn}」。",
            "actions": actions,
            "summary": "dance 补选共舞角色并确认。",
        }

    if selected_count == 0:
        pick = names[:2]
        return {
            "analysis": f"规则模式处理 dance：候选 {len(names)} 名角色，按优先级选中「{pick[0]}」和「{pick[1]}」并确认。",
            "actions": [
                {"type": "click_text", "text": pick[0], "reason": f"选择共舞角色「{pick[0]}」"},
                {"type": "click_text", "text": pick[1], "reason": f"选择共舞角色「{pick[1]}」"},
                {"type": "click_text", "text": confirm_btn, "reason": "已选2名共舞角色，点击确认选择"},
            ],
            "summary": f"dance 选中「{pick[0]}」「{pick[1]}」并确认。",
        }

    # selected_count == 1: 避免反复点击刚点过的同一张卡导致来回取消勾选
    last_clicked = ""
    for line in state.exec_errors:
        m = re.search(r"点击「([^」]+)」", line)
        if m:
            last_clicked = m.group(1).strip()
    if last_clicked and last_clicked in names:
        others = [n for n in names if n != last_clicked]
        pick_one = others[0]
    else:
        pick_one = names[0]
    return {
        "analysis": f"规则模式处理 dance：已选 1 人(上次点「{last_clicked or '无'}」)，补选「{pick_one}」并点「{confirm_btn}」。",
        "actions": [
            {"type": "click_text", "text": pick_one, "reason": f"补选第2名共舞角色「{pick_one}」"},
            {"type": "click_text", "text": confirm_btn, "reason": "已选2名共舞角色，点击确认选择"},
        ],
        "summary": f"dance 补选「{pick_one}」并确认。",
    }


def _decide_ranger(state: GameState) -> dict[str, Any]:
    """巡海游侠任命: 从候选角色里选 1 名(优先 G1 主力), 再点「确认选择」."""
    roles = _extract_role_marks(state)
    confirm_btn = next((lbl.strip() for lbl in state.marks.values() if "确认选择" in lbl), "确认选择")
    if roles:
        roles.sort(key=lambda r: (-_g1_prio(r[1]), r[0]))
        best = roles[0][1]
        return {
            "analysis": f"规则模式处理 ranger：任命「{best}」并点「{confirm_btn}」。",
            "actions": [
                {"type": "click_text", "text": best, "reason": f"任命巡海游侠「{best}」"},
                {"type": "click_text", "text": confirm_btn, "reason": "确认任命"},
            ],
            "summary": f"ranger 任命「{best}」。",
        }
    return {
        "analysis": "规则模式处理 ranger：未识别到角色名，按默认坐标选中并确认。",
        "actions": [
            {"type": "click", "x": 0.483, "y": 0.330, "reason": "选择第1名巡海游侠候选角色"},
            {"type": "click_text", "text": confirm_btn, "reason": "确认任命"},
        ],
        "summary": "ranger 默认任命第1名角色。",
    }


def _decide_dragon_bond(state: GameState) -> dict[str, Any]:
    """双龙吟: 从召唤/治疗/连击/反击四选一, G1 优先 连击 > 治疗 > 召唤 > 反击."""
    confirm_btn = next((lbl.strip() for lbl in state.marks.values() if "确认选择" in lbl), "确认选择")
    avail = [b for b in _DRAGON_BOND_PRIO if any(b == lbl.strip() for lbl in state.marks.values())]
    if avail:
        best = avail[0]
        return {
            "analysis": f"规则模式处理 dragon_bond：选择「{best}」羁绊并确认。",
            "actions": [
                {"type": "click_text", "text": best, "reason": f"双龙吟优先选「{best}」"},
                {"type": "click_text", "text": confirm_btn, "reason": "确认双龙吟羁绊"},
            ],
            "summary": f"dragon_bond 选择「{best}」。",
        }
    # 兜底点第 3 张或第 1 张卡片坐标 (0.36/0.49/0.61/0.74, 0.33)
    return {
        "analysis": "规则模式处理 dragon_bond：按默认坐标选择「连击」方向并确认。",
        "actions": [
            {"type": "click", "x": 0.610, "y": 0.330, "reason": "点击双龙吟卡片"},
            {"type": "click_text", "text": confirm_btn, "reason": "确认双龙吟羁绊"},
        ],
        "summary": "dragon_bond 坐标选择并确认。",
    }


def _decide_garden(state: GameState) -> dict[str, Any]:
    """奇兽花园: 优先解析「## 程序读到的奇美拉」里的卡名和精确坐标, 避开背景羁绊标号."""
    confirm_btn = next((lbl.strip() for lbl in state.marks.values() if "确认选择" in lbl), "确认选择")
    if "程序读到的奇美拉" in state.last_text:
        chimeras = re.findall(
            r"^\s*\d+\.\s*([^\s(]+)\s*\(([0-9.]+),([0-9.]+)\):(.+)$",
            state.last_text,
            re.M,
        )
        if chimeras:
            def _chimera_score(item: tuple[str, str, str, str]) -> tuple[int, float]:
                name, x_s, _, desc = item
                sc = _score_text(name + " " + desc)
                for kw, w in (("幸运一击", 8), ("暴击", 6), ("攻击", 5), ("伤害", 5), ("速度", 5), ("能量", 5), ("金币", 4), ("免费刷新", 3)):
                    if kw in desc:
                        sc += w
                return (sc, -float(x_s))

            best_name, bx, by, best_desc = max(chimeras, key=_chimera_score)
            return {
                "analysis": f"规则模式处理 garden：选择奇美拉「{best_name}」({bx},{by})并点「{confirm_btn}」。",
                "actions": [
                    {"type": "click", "x": float(bx), "y": float(by), "reason": f"选择奇美拉「{best_name}」"},
                    {"type": "click_text", "text": confirm_btn, "reason": "确认奇美拉"},
                ],
                "summary": f"garden 选择「{best_name}」。",
            }
    if "连携效果" in state.last_text and "第三张" in state.last_text and state.turns_in_episode <= 1:
        return {
            "analysis": "规则模式处理 garden：关闭右侧详情面板后重看三张奇美拉。",
            "actions": [{"type": "click", "x": 0.500, "y": 0.710, "reason": "关闭遮挡的奇美拉详情面板"}],
            "summary": "garden 关闭详情面板。",
        }
    bg_noise = {
        "连击", "召唤", "治疗", "追击", "持续伤害", "击破", "群攻", "欢愉", "反击",
        "小小巨", "小小巨人", "幻月游戏·愿力", "少女乐队", "奇兽花园", "梦境交织",
        "开拓银轨", "奇美拉", "选择奇美拉", "へ收起", "功",
    }
    cands: list[tuple[int, int, str]] = []
    for mid, raw_lbl in sorted(state.marks.items()):
        lbl = raw_lbl.strip()
        if _is_noise_mark(lbl) or lbl in bg_noise:
            continue
        desc = state.entry_descs.get(lbl, "")
        sc = _score_text(lbl + " " + desc) + (15 if lbl in state.entry_descs else 0)
        cands.append((sc, mid, lbl))
    if cands:
        cands.sort(key=lambda x: (-x[0], x[1]))
        best = cands[0][2]
        return {
            "analysis": f"规则模式处理 garden：选择奇美拉「{best}」并点「{confirm_btn}」。",
            "actions": [
                {"type": "click_text", "text": best, "reason": f"选择奇美拉「{best}」"},
                {"type": "click_text", "text": confirm_btn, "reason": "确认奇美拉"},
            ],
            "summary": f"garden 选择「{best}」。",
        }
    return {
        "analysis": "规则模式处理 garden：按左侧卡片坐标选择并确认。",
        "actions": [
            {"type": "click", "x": 0.330, "y": 0.372, "reason": "点击左侧奇美拉卡"},
            {"type": "click", "x": 0.777, "y": 0.555, "reason": "点击确认选择"},
        ],
        "summary": "garden 坐标选择并确认。",
    }


def _decide_simple_overlay(state: GameState, screen_label: str) -> dict[str, Any]:
    """通用叠加弹窗(clara_mod/equipment_reward/privilege_choice): 严格过滤背景 UI 词后再选并点确认."""
    confirm_btn = next(
        (lbl.strip() for lbl in state.marks.values() if lbl.strip() in ("确认选择", "确认更换", "确认", "确定")),
        "确认选择",
    )
    cands: list[tuple[int, int, str]] = []
    for mid, raw_lbl in sorted(state.marks.items()):
        lbl = raw_lbl.strip()
        if _is_noise_mark(lbl):
            continue
        desc = state.entry_descs.get(lbl, "")
        sc = _score_text(lbl + " " + desc) + (15 if lbl in state.entry_descs else 0)
        if state.screen == "equipment_reward":
            for i, eq in enumerate(_G1_COMPOSE_PRIO):
                if eq in lbl:
                    sc += 40 - i * 3
                    break
        if state.screen == "privilege_choice":
            base_lbl = lbl.replace("·特权", "").strip()
            if base_lbl in _G1_COMPOSE_PRIO:
                sc += 60 - _G1_COMPOSE_PRIO.index(base_lbl) * 3
            if "·特权" in lbl:
                sc += 10
        if state.screen == "clara_mod" and ("0" in lbl or "免费" in desc):
            sc += 8
        cands.append((sc, mid, lbl))
    if cands:
        cands.sort(key=lambda x: (-x[0], x[1]))
        best = cands[0][2]
        actions: list[dict[str, Any]] = [
            {"type": "click_text", "text": best, "reason": f"{screen_label} 选择「{best}」"}
        ]
        if any(k in state.last_text for k in ("确认选择", "确认更换", "确认")):
            actions.append({"type": "click_text", "text": confirm_btn, "reason": f"点击「{confirm_btn}」"})
        return {
            "analysis": f"规则模式处理 {state.screen}({screen_label})：选择「{best}」。",
            "actions": actions,
            "summary": f"{state.screen} 选择「{best}」。",
        }
    return {
        "analysis": f"规则模式处理 {state.screen}({screen_label})：未识别到候选项，点击「{confirm_btn}」兜底。",
        "actions": [{"type": "click_text", "text": confirm_btn, "reason": f"点击「{confirm_btn}」"}],
        "summary": f"{state.screen} 兜底确认。",
    }


def _decide_tea_break(state: GameState) -> dict[str, Any]:
    """幕后茶歇: 优先选谈话/奇遇(有成就与奖励, 如「聊一聊/巧兔留影/醒香猫语」), 避开回血项(享用茶歇/摇一摇/美餐时间)."""
    vals = [lbl.strip() for lbl in state.marks.values()]
    if "确认" in vals:
        return {
            "analysis": "规则模式处理 tea_break：点击「确认」。",
            "actions": [{"type": "click_text", "text": "确认", "reason": "确认茶歇选项"}],
            "summary": "tea_break 点击确认。",
        }
    if (
        "领取茶歇奖励" in state.last_text
        or any("领取茶歇奖励" in v for v in vals)
    ) and ("开启" in vals or "开启" in state.last_text):
        return {
            "analysis": "规则模式处理 tea_break：点击「开启」领取茶歇奖励。",
            "actions": [{"type": "click_text", "text": "开启", "reason": "领取茶歇奖励"}],
            "summary": "tea_break 领取茶歇奖励。",
        }

    is_subpage = ("返回" in vals) and ("幕后茶歇" not in vals)
    skip_titles = {"幕后茶歇", "返回", "返回备战界面", "开启", "详情", "确认"}
    heal_words = ("享用茶歇", "摇一摇", "美餐时间", "回复", "生命值", "来杯好茶")
    if is_subpage:
        skip_titles.update(("享用茶歇", "醒香猫语"))

    # 若刚才点过某个选项但画面没变, 本轮不再重复点同一个文字防止原地死循环
    last_clicked = ""
    for line in state.exec_errors:
        m = re.search(r"点击「([^」]+)」", line)
        if m:
            last_clicked = m.group(1).strip()

    if is_subpage:
        # 若误进了「享用茶歇」回血子页, 先点「返回」回主页改选谈话; 若刚点过返回没退出来才兜底美餐时间
        if "享用茶歇" in vals and "返回" in vals and last_clicked != "返回":
            return {
                "analysis": "规则模式处理 tea_break(回血子页)：优先退回上一级改选谈话/奇遇选项。",
                "actions": [{"type": "click_text", "text": "返回", "reason": "避免选回血，返回上一级选谈话"}],
                "summary": "tea_break 退出回血子页。",
            }
        for opt in ("聊一聊", "摸摸猫"):
            if opt in vals and opt != last_clicked:
                return {
                    "analysis": f"规则模式处理 tea_break(子页)：选择「{opt}」。",
                    "actions": [{"type": "click_text", "text": opt, "reason": f"选择茶歇谈话选项「{opt}」"}],
                    "summary": f"tea_break 选择「{opt}」。",
                }
        sub_cands: list[tuple[int, int, int, str]] = []
        for mid, raw_lbl in sorted(state.marks.items()):
            lbl = raw_lbl.strip()
            if _is_noise_mark(lbl) or lbl in skip_titles or lbl == last_clicked:
                continue
            if lbl.startswith(("回复", "获得", "使", "来杯", "三月兔")) or lbl.endswith(("~", "。", "，")):
                continue
            is_heal = 1 if any(hw in lbl for hw in heal_words) else 0
            sub_cands.append((is_heal, -_score_text(lbl), mid, lbl))
        if sub_cands:
            sub_cands.sort(key=lambda x: (x[0], x[1], x[2]))
            best = sub_cands[0][3]
            return {
                "analysis": f"规则模式处理 tea_break(子页)：选择「{best}」。",
                "actions": [{"type": "click_text", "text": best, "reason": f"选择茶歇子页选项「{best}」"}],
                "summary": f"tea_break 选择「{best}」。",
            }
        if "返回" in vals:
            return {
                "analysis": "规则模式处理 tea_break(子页)：无可点选项，点击「返回」。",
                "actions": [{"type": "click_text", "text": "返回", "reason": "茶歇子页无可选项，返回上一级"}],
                "summary": "tea_break 返回上一级。",
            }
    else:
        # 主页严格优先谈话/成就/奇遇选项, 把回血项(摇一摇/享用茶歇)放到最后兜底
        talk_pref = ("聊一聊", "巧兔留影", "醒香猫语")
        for opt in talk_pref:
            if opt in vals and opt != last_clicked:
                return {
                    "analysis": f"规则模式处理 tea_break：优先选择谈话/奇遇「{opt}」(有成就奖励)。",
                    "actions": [{"type": "click_text", "text": opt, "reason": f"优先选谈话/奇遇「{opt}」"}],
                    "summary": f"tea_break 选择谈话「{opt}」。",
                }
        non_heal_cands = [
            (mid, lbl.strip())
            for mid, lbl in sorted(state.marks.items())
            if not _is_noise_mark(lbl.strip())
            and lbl.strip() not in skip_titles
            and lbl.strip() != last_clicked
            and not any(hw in lbl for hw in heal_words)
            and not lbl.strip().endswith(("~", "。"))
            and len(lbl.strip()) <= 8
        ]
        if non_heal_cands:
            best = non_heal_cands[0][1]
            return {
                "analysis": f"规则模式处理 tea_break：选择非回血选项「{best}」。",
                "actions": [{"type": "click_text", "text": best, "reason": f"选择非回血茶歇选项「{best}」"}],
                "summary": f"tea_break 选择「{best}」。",
            }
        for opt in ("摇一摇", "享用茶歇"):
            if opt in vals and opt != last_clicked:
                return {
                    "analysis": f"规则模式处理 tea_break：无谈话选项，兜底选择「{opt}」。",
                    "actions": [{"type": "click_text", "text": opt, "reason": f"无谈话项，兜底选「{opt}」"}],
                    "summary": f"tea_break 兜底选择「{opt}」。",
                }

    return {
        "analysis": "规则模式处理 tea_break：点击「返回备战界面」。",
        "actions": [{"type": "click_text", "text": "返回备战界面", "reason": "无待选茶歇项，返回备战界面"}],
        "summary": "tea_break 返回备战界面。",
    }


def _parse_rail_shop_balance(state: GameState) -> int | None:
    """从开拓商店 marks 或文本提取当前开拓力余额."""
    m_txt = re.search(r"开拓力(?:余额)?[:：为]?\s*(\d+)", state.last_text)
    if m_txt:
        return int(m_txt.group(1))
    ordered = sorted(state.marks.items())
    # 典型格式: 1=备战阶段;2=1-6;3=0;4=区;5=开拓银轨;...
    saw_node = False
    for mid, raw in ordered:
        lbl = raw.strip()
        if re.fullmatch(r"\d+-\d+", lbl):
            saw_node = True
            continue
        if saw_node and re.fullmatch(r"\d+", lbl):
            return int(lbl)
        if "开拓银轨" in lbl or "累计消耗解锁" in lbl:
            break
    return None


def _parse_rail_shop_prices(state: GameState) -> dict[str, int]:
    """从开拓商店 marks 提取紧跟在商品名后的价格数字."""
    prices: dict[str, int] = {}
    ordered = [(mid, raw.strip()) for mid, raw in sorted(state.marks.items())]
    for i, (_, lbl) in enumerate(ordered):
        if lbl.isdigit() or _is_noise_mark(lbl):
            continue
        if i + 1 < len(ordered) and re.fullmatch(r"\d+", ordered[i + 1][1]):
            prices[lbl] = int(ordered[i + 1][1])
    return prices


def _rail_shop_locked_labels(state: GameState) -> set[str]:
    """识别开拓商店顶部「累计消耗解锁」对应的未解锁预览角色(如 0/500 时的帕姆王)."""
    locked: set[str] = set()
    ordered = [raw.strip() for _, raw in sorted(state.marks.items())]
    progress_locked = False
    for lbl in ordered:
        m_prog = re.fullmatch(r"(\d+)/(\d+)", lbl)
        if m_prog and int(m_prog.group(2)) >= 100 and int(m_prog.group(1)) < int(m_prog.group(2)):
            progress_locked = True
            break
    if re.search(r"累计消耗\s*\d+\s*开拓力以解锁", state.last_text):
        progress_locked = True
    if progress_locked and "累计消耗解锁" in ordered:
        unlock_pos = ordered.index("累计消耗解锁")
        for lbl in ordered[:unlock_pos]:
            if lbl in _SKIP_MARKS or lbl.isdigit() or re.fullmatch(r"\d+-\d+", lbl) or re.fullmatch(r"\d+/\d+", lbl):
                continue
            if lbl in _TRAIT_SIDEBAR_NAMES or "开拓银轨" in lbl or lbl.endswith("。") or "%" in lbl:
                continue
            if len(lbl) >= 2:
                locked.add(lbl)
    return locked


def _decide_rail_shop(state: GameState) -> dict[str, Any]:
    """开拓商店: 优先免费启动「星穹列车,跃迁!」, 仅购买余额足够且已解锁的高价值商品, 否则立即关闭."""
    close_action = {"type": "click", "x": 0.006, "y": 0.011, "reason": "关闭开拓商店回到备战界面"}
    if state.turns_in_episode >= 4:
        return {
            "analysis": "规则模式处理 rail_shop：达到轮次上限，关闭开拓商店。",
            "actions": [close_action],
            "summary": "rail_shop 关闭返回。",
        }

    # 若已点出角色详情弹窗(如帕姆王锁定详情), 立即点空白关闭
    marks_joined = " ".join(v.strip() for v in state.marks.values())
    if (
        re.search(r"累计消耗\s*\d+\s*开拓力以解锁", state.last_text + " " + marks_joined)
        or ("能量" in marks_joined and "速度" in marks_joined and "推荐" in marks_joined)
    ):
        return {
            "analysis": "规则模式处理 rail_shop：检测到商品详情弹窗，点击空白关闭。",
            "actions": [close_action],
            "summary": "rail_shop 关闭详情弹窗。",
        }

    for line in state.exec_errors:
        for m in re.finditer(r"点击「([^」]+)」", line):
            _RAIL_CLICKED_LABELS.add(m.group(1).strip())

    balance = _parse_rail_shop_balance(state)
    prices = _parse_rail_shop_prices(state)
    locked_labels = _rail_shop_locked_labels(state)

    # 1) 启动列车(如「星穹列车,跃迁!」), 仅在免费/余额足够且未点过时启动
    for mid, raw_lbl in sorted(state.marks.items()):
        lbl = raw_lbl.strip()
        if ("跃迁" in lbl or "星穹列车" in lbl) and lbl not in _RAIL_CLICKED_LABELS:
            warp_price = prices.get(lbl, 0)
            if balance is not None and warp_price > balance:
                continue
            _RAIL_CLICKED_LABELS.add(lbl)
            return {
                "analysis": f"规则模式处理 rail_shop：点击「{lbl}」启动列车刷新/开启目录(价格{warp_price}，余额{balance})。",
                "actions": [{"type": "click_text", "text": lbl, "reason": "启动星穹列车开拓商店"}],
                "summary": f"rail_shop 启动「{lbl}」。",
            }

    # 2) 从商品目录里选已解锁、买得起、未点过的高价值商品
    herta_banned = _herta_banned(state.board["front"] + state.board["back"] + state.board["bench"])
    cands: list[tuple[int, int, str]] = []
    for mid, raw_lbl in sorted(state.marks.items()):
        lbl = raw_lbl.strip()
        if _is_noise_mark(lbl) or lbl in _RAIL_CLICKED_LABELS or lbl in locked_labels:
            continue
        if lbl in _TRAIT_SIDEBAR_NAMES or lbl.startswith("幻月游戏"):
            continue
        if herta_banned and "大黑塔" in lbl:
            continue
        if any(bad in lbl for bad in ("全部刷新", "跃迁", "星穹列车", "开拓力", "累计消耗", "商店")):
            continue
        price = prices.get(lbl)
        if balance is not None and price is not None and balance < price:
            continue
        if balance == 0 and price is None:
            continue
        desc = state.entry_descs.get(lbl, "")
        sc = _score_text(lbl + " " + desc)
        if lbl in _G1_TARGETS:
            sc += _G1_TARGETS[lbl]["prio"]
        elif any(t in lbl for t in _G1_TARGETS):
            sc += 80
        for i, eq in enumerate(_G1_COMPOSE_PRIO):
            if eq in lbl:
                sc += 60 - i * 3
                break
        if any(k in (lbl + desc) for k in ("星期日", "武装箱", "金币", "经验", "晶矿", "属性", "星徽")):
            sc += 15
        if sc >= 10:
            cands.append((sc, mid, lbl))

    if cands:
        cands.sort(key=lambda x: (-x[0], x[1]))
        best = cands[0][2]
        _RAIL_CLICKED_LABELS.add(best)
        return {
            "analysis": f"规则模式处理 rail_shop：购买「{best}」(余额{balance})。",
            "actions": [{"type": "click_text", "text": best, "reason": f"开拓商店购买「{best}」"}],
            "summary": f"rail_shop 购买「{best}」。",
        }

    return {
        "analysis": f"规则模式处理 rail_shop：无已解锁且买得起的商品(余额{balance})，关闭面板返回备战界面。",
        "actions": [close_action],
        "summary": "rail_shop 关闭返回。",
    }


def _current_screen_text(last_text: str) -> str:
    """提取「## 当前界面」及之后的内容，避免把「## 本局经历」历史文案误当当前界面按钮."""
    m = re.search(r"## (?:当前界面|现在的界面)\b", last_text)
    return last_text[m.start():] if m else last_text


def _extract_stuck_clicked_labels(state: GameState) -> set[str]:
    """从执行结果及「程序观察:最近 N 步都在这个界面」末尾经历提取当前界面已点过但未生效的文字."""
    mark_vals = {v.strip() for v in state.marks.values()}
    clicked: set[str] = set()
    for line in state.exec_errors:
        for m in re.finditer(r"点击「([^」]+)」", line):
            lbl = m.group(1).strip()
            if lbl and (not mark_vals or lbl in mark_vals):
                clicked.add(lbl)
    if re.search(r"最近\s*\d+\s*步都在这个界面", state.last_text):
        m_hist = re.search(r"## 本局经历[^\n]*\r?\n(.*?)(?=\r?\n## |\Z)", state.last_text, re.S)
        if m_hist:
            hist_lines = [ln.strip() for ln in m_hist.group(1).splitlines() if ln.strip().startswith("- [")]
            for ln in hist_lines[-2:]:
                if state.screen == "other" and ("其他界面" not in ln and "幕后茶歇" not in ln):
                    continue
                for m in re.finditer(r"点击「([^」]+)」", ln):
                    lbl = m.group(1).strip()
                    if lbl and lbl in mark_vals:
                        clicked.add(lbl)
    return clicked


def _decide_choice(state: GameState) -> dict[str, Any]:
    if state.screen == "rail_shop":
        return _decide_rail_shop(state)
    if state.screen == "dance":
        return _decide_dance(state)
    if state.screen == "ranger":
        return _decide_ranger(state)
    if state.screen == "dragon_bond":
        return _decide_dragon_bond(state)
    if state.screen == "garden":
        return _decide_garden(state)
    if state.screen in ("clara_mod", "equipment_reward", "privilege_choice"):
        label_map = {"clara_mod": "机心巧匠", "equipment_reward": "选择装备", "privilege_choice": "特权赋予卡"}
        return _decide_simple_overlay(state, label_map[state.screen])
    if (
        state.screen == "tea_break"
        or "领取茶歇奖励" in state.last_text
        or any("领取茶歇奖励" in v for v in state.marks.values())
    ):
        return _decide_tea_break(state)
    if (
        state.screen == "other"
        and any(v.strip() == "返回备战界面" for v in state.marks.values())
        and any(v.strip() == "开启" for v in state.marks.values())
    ):
        return {
            "analysis": "规则模式处理 other：检测到茶歇/奖励领取页，点击「开启」。",
            "actions": [{"type": "click_text", "text": "开启", "reason": "领取奖励"}],
            "summary": "other 点击开启领取奖励。",
        }
    if state.screen == "spotlight_choice":
        return _decide_spotlight_choice(state)
    if state.screen == "spotlight_replace":
        return {
            "analysis": "规则模式处理 spotlight_replace：确认替换主角光环。",
            "actions": [{"type": "click_text", "text": "确认", "reason": "确认替换原主角光环"}],
            "summary": "spotlight_replace 确认替换。",
        }
    if state.screen == "spotlight_info":
        # 临时任务: 累计更换4次主角光环 -> 仅在非保胜率模式下主动重选
        if (not _ACTIVE_WIN_RATE_FIRST) and _tq_active("spotlight_replace_4"):
            vals = [v.strip() for v in state.marks.values()]
            last_clicked = ""
            for line in state.exec_errors:
                m = re.search(r"点击「([^」]+)」", line)
                if m:
                    last_clicked = m.group(1).strip()
            if "前往重选" in vals and last_clicked != "前往重选":
                return {
                    "analysis": "临时任务(spotlight_replace_4)：先收起「前往重选」引导提示。",
                    "actions": [{"type": "click_text", "text": "前往重选", "reason": "收起引导提示"}],
                    "summary": "spotlight_info 收起前往重选引导。",
                }
            reselect_lbl = next((v for v in vals if "重选主角" in v), "")
            if reselect_lbl and last_clicked != reselect_lbl and "画面几乎没变" not in "\n".join(state.exec_errors):
                return {
                    "analysis": f"临时任务(spotlight_replace_4)：点击「{reselect_lbl}」更换主角光环。",
                    "actions": [{"type": "click_text", "text": reselect_lbl, "reason": "临时任务：重选主角更换光环"}],
                    "summary": f"spotlight_info 点击「{reselect_lbl}」。",
                }
        return {
            "analysis": "规则模式处理 spotlight_info：关闭主角光环详情。",
            "actions": [{"type": "click", "x": 0.970, "y": 0.060, "reason": "点击右上角关闭主角光环详情"}],
            "summary": "spotlight_info 关闭详情。",
        }
    if state.screen == "hack":
        # 骇入效果弹窗盖在备战界面上, 标号会混入底层「购买经验」等按钮,
        # 只从效果卡里选并点确认, 避免误点底层按钮原地死循环。
        options = [
            (mid, label)
            for mid, label in sorted(state.marks.items())
            if "破解芯片" in label or "数据拷贝" in label
        ]
        if options:
            pref = next(
                ((mid, label) for mid, label in options if "数据拷贝" in label),
                options[0],
            )
            actions = [
                {"type": "click", "mark": pref[0], "reason": f"选择骇入效果「{pref[1]}」"},
                {"type": "click", "x": 0.777, "y": 0.555, "reason": "点击「确认选择/确认更换」"},
            ]
            label = pref[1]
        else:
            actions = [
                {"type": "click", "x": 0.68, "y": 0.375, "reason": "按固定坐标选择右侧骇入效果"},
                {"type": "click", "x": 0.777, "y": 0.555, "reason": "点击「确认选择/确认更换」"},
            ]
            label = "右侧骇入效果(坐标)"
        return {
            "analysis": f"规则模式处理 hack：选择「{label}」并确认。",
            "actions": actions,
            "summary": f"hack 选择了「{label}」。",
        }
    if state.screen == "mentor":
        return {
            "analysis": "规则模式处理 mentor：选择第一位师父角色并确认。",
            "actions": [
                {"type": "click", "x": 0.35, "y": 0.45, "reason": "点击左侧候选角色"},
                {"type": "click_text", "text": "确认选择", "reason": "点击确认选择"},
            ],
            "summary": "mentor 选择师父。",
        }
    # 难度/晋升赛选择界面: 晋升赛时 cwagent 读不出职级数字会交给模型,
    # 若已偏离最高职级(存在「返回最高职级」按钮)先点返回, 再点「开始对局」。
    if state.screen == "difficulty":
        mark_vals = {v.strip() for v in state.marks.values()}
        # 只看当前截图标号, 避免误匹配说明文字里的「返回最高职级」
        has_return_max = "返回最高职级" in mark_vals
        if has_return_max:
            return {
                "analysis": "规则模式处理 difficulty：当前不在最高职级，先点击「返回最高职级」再点击「开始对局」。",
                "actions": [
                    {"type": "click_text", "text": "返回最高职级", "reason": "回到已解锁的最高职级/晋升赛"},
                    {"type": "wait", "seconds": 0.4, "reason": "等待界面回到最高职级"},
                    {"type": "click_text", "text": "开始对局", "reason": "开始对局"},
                ],
                "summary": "difficulty 返回最高职级并开始对局。",
            }
        return {
            "analysis": "规则模式处理 difficulty：已在最高职级/晋升赛，直接点击「开始对局」。",
            "actions": [
                {"type": "click_text", "text": "开始对局", "reason": "直接开始当前最高职级/晋升赛"},
            ],
            "summary": "difficulty 直接开始对局。",
        }

    # 遭遇节点: 一律选最低难度(遭遇其一 < 其二 < 其三), 绝不选高难度或贪装备奖励。
    if state.screen == "encounter_choice":
        def _difficulty_rank(label: str) -> int | None:
            if "遭遇其" in label:
                return "一二三四五".find(label.split("遭遇其", 1)[1][:1])
            m_enc_num = re.search(r"遭遇\s*([1-5])", label)
            if m_enc_num:
                return int(m_enc_num.group(1)) - 1
            if "低难度" in label or "简单" in label or "最低" in label:
                return 0
            if "中等" in label or "普通" in label:
                return 1
            if "高难度" in label or "困难" in label:
                return 2
            return None

        options = []
        for mid, label in sorted(state.marks.items()):
            rank = _difficulty_rank(label)
            if rank is not None and rank >= 0:
                options.append((rank, mid, label))
        if options:
            options.sort(key=lambda x: (x[0], x[1]))
            best_label = options[0][2]
        else:
            # 增量提示词未带标号时, 直接按固定文字点击最低难度「遭遇其一」
            best_label = "遭遇其一"
        actions: list[dict[str, Any]] = [
            {"type": "click_text", "text": best_label, "reason": f"遭遇节点挂机选最低难度「{best_label}」"},
            {"type": "click_text", "text": "选择", "reason": "点击「选择」"},
        ]
        return {
            "analysis": f"规则模式处理 encounter_choice：选最低难度「{best_label}」并确认。",
            "actions": actions,
            "summary": f"encounter_choice 选择最低难度「{best_label}」。",
        }

    # 补给包: 按 G1 基础装备需求(折叠小刀/轮滑鞋/生命之花/光能电池)选组, 直接点组内坐标;
    # 过场横幅(尚无 - N 组 且无「确认」/「返回备战界面」)必须等待, 严禁落入通用分支误点左侧羁绊栏「连击」。
    if state.screen == "supply":
        global _SUPPLY_CONFIRM_STREAK
        groups = re.findall(r"^-\s*(\d+)\s*组\s*(.+?)\s*\(([0-9.]+),([0-9.]+)\)", state.last_text, re.M)
        if groups:
            _SUPPLY_GROUPS_CACHE.clear()
            _SUPPLY_GROUPS_CACHE.extend(groups)
        elif _SUPPLY_GROUPS_CACHE:
            groups = list(_SUPPLY_GROUPS_CACHE)
        cur_supply_txt = _current_screen_text(state.last_text)
        m_picked = re.search(r"已选择\s*(\d+)\s*/\s*(\d+)", cur_supply_txt)
        if not m_picked:
            for v in state.marks.values():
                m_picked = re.search(r"已选择\s*(\d+)\s*/\s*(\d+)", v)
                if m_picked:
                    break
        picked_not_enough = bool(m_picked and int(m_picked.group(1)) < int(m_picked.group(2)))
        confirm_grey = ("「确认」按钮现在是灰色的" in cur_supply_txt) or picked_not_enough
        has_confirm = (
            any(v.strip() in ("确认", "确认选择", "选择") for v in state.marks.values())
            or ("返回备战界面" in state.last_text)
            or ("「确认」" in cur_supply_txt)
        )
        all_supply_units = state.board["front"] + state.board["back"] + state.board["bench"]
        owned_supply_names = {
            _norm_role_name(u.name) for u in all_supply_units if not u.empty and not u.is_item and u.name
        }
        need_sustain = not _has_sustain(all_supply_units)
        # 硬断路器: 补给界面连续多轮未能推进时主动暂停告警, 杜绝 600 步 max_steps 死循环
        if _SUPPLY_CONFIRM_STREAK >= 10:
            _log(f"CIRCUIT_BREAK supply: streak={_SUPPLY_CONFIRM_STREAK} node={state.node}")
            return {
                "analysis": f"补给界面连续 {_SUPPLY_CONFIRM_STREAK} 轮未推进，触发防卡死断路器暂停等待人工介入。",
                "actions": [{"type": "pause", "reason": f"supply 界面连续 {_SUPPLY_CONFIRM_STREAK} 轮卡死"}],
                "summary": "supply 断路器暂停。",
            }
        if groups:
            if "supply" in _CHOICE_SELECTED and state.turns_in_episode >= 1 and has_confirm and not confirm_grey and _SUPPLY_CONFIRM_STREAK < 2:
                _SUPPLY_CONFIRM_STREAK += 1
                return {
                    "analysis": "规则模式处理 supply(G1)：上轮已选中补给组，直接点击确认。",
                    "actions": [{"type": "click_text", "text": "确认", "reason": "确认已选中的补给包"}],
                    "summary": "supply 直接确认。",
                }

            def _group_score(g: tuple[str, str, str, str]) -> int:
                _, body, _, _ = g
                sc = sum(w for kw, w in _G1_CHOICE_KEYWORDS.items() if kw in body and w > 0)
                for tgt_name, cfg in _G1_TARGETS.items():
                    if tgt_name in body:
                        sc += cfg["prio"] // 5
                        if tgt_name not in owned_supply_names or not _g1_has_star(state, tgt_name, cfg["star"]):
                            sc += 14
                if need_sustain and any(r in body for r in _SUSTAIN_ROLES):
                    sc += 18
                return sc

            pool = [g for g in groups if f"group:{g[0]}" not in _SUPPLY_TRIED_LABELS]
            if not pool:
                _SUPPLY_TRIED_LABELS.clear()
                pool = list(groups)
            best = max(pool, key=lambda g: (_group_score(g), -int(g[0])))
            _SUPPLY_TRIED_LABELS.add(f"group:{best[0]}")
            _CHOICE_SELECTED["supply"] = best[1]
            _SUPPLY_CONFIRM_STREAK += 1
            return {
                "analysis": f"规则模式处理 supply(G1)：按那刻夏攻略选第{best[0]}组「{best[1]}」。",
                "actions": [
                    {"type": "click", "x": float(best[2]), "y": float(best[3]), "reason": f"选中第{best[0]}组「{best[1]}」"},
                    {"type": "wait", "seconds": 0.35, "reason": "等待补给确认按钮激活"},
                    {"type": "click_text", "text": "确认", "reason": "确认补给包"},
                ],
                "summary": f"supply 选第{best[0]}组「{best[1]}」。",
            }
        # cwagent 未输出「## 补给包」(如 3 星 1 费 + 双装备等布局偏移)时, 直接从截图标号匹配角色卡兜底
        if has_confirm:
            if "supply" in _CHOICE_SELECTED and state.turns_in_episode >= 1 and not confirm_grey and _SUPPLY_CONFIRM_STREAK < 2:
                _SUPPLY_CONFIRM_STREAK += 1
                return {
                    "analysis": "规则模式处理 supply(标号兜底)：上轮已选中补给角色，直接点击确认。",
                    "actions": [{"type": "click_text", "text": "确认", "reason": "确认已选中的补给包"}],
                    "summary": "supply 直接确认。",
                }
            known_roles = set(_get_role_positions().keys()) | set(_G1_TARGETS.keys()) | set(_SUSTAIN_ROLES)
            role_cands: list[tuple[int, int, str]] = []
            seen_labels: set[str] = set()
            for mid, raw_lbl in sorted(state.marks.items()):
                lbl = raw_lbl.strip()
                if not lbl or lbl in seen_labels or lbl in _TRAIT_SIDEBAR_NAMES:
                    continue
                norm = _norm_role_name(lbl)
                if norm not in known_roles:
                    continue
                seen_labels.add(lbl)
                sc = _G1_TARGETS.get(norm, {}).get("prio", 0)
                if need_sustain and norm in _SUSTAIN_ROLES:
                    sc += 18 + _SUSTAIN_PRIO.get(norm, 0) // 10
                if norm in _G1_TARGETS and norm not in owned_supply_names:
                    sc += 14
                role_cands.append((sc, -mid, lbl))
            if role_cands:
                untried_cands = [c for c in role_cands if c[2] not in _SUPPLY_TRIED_LABELS]
                if not untried_cands:
                    _SUPPLY_TRIED_LABELS.clear()
                    untried_cands = role_cands
                untried_cands.sort(reverse=True)
                _, _, best_lbl = untried_cands[0]
                _SUPPLY_TRIED_LABELS.add(best_lbl)
                _CHOICE_SELECTED["supply"] = best_lbl
                _SUPPLY_CONFIRM_STREAK += 1
                return {
                    "analysis": f"规则模式处理 supply(标号兜底)：未解析出补给组列表，从标号中选择角色「{best_lbl}」并确认。",
                    "actions": [
                        {"type": "click_text", "text": best_lbl, "reason": f"选中补给角色「{best_lbl}」"},
                        {"type": "wait", "seconds": 0.35, "reason": "等待补给确认按钮激活"},
                        {"type": "click_text", "text": "确认", "reason": "确认补给包"},
                    ],
                    "summary": f"supply 标号兜底选「{best_lbl}」。",
                }
        if not has_confirm:
            _SUPPLY_CONFIRM_STREAK += 1
            return {
                "analysis": "规则模式处理 supply：检测到补给阶段过场动画，等待选项展开。",
                "actions": [{"type": "wait", "seconds": 1.5, "reason": "等待补给选项界面展开"}],
                "summary": "supply 等待展开。",
            }
        if state.turns_in_episode >= 2 and has_confirm:
            # 连续空点确认无效(即便 confirm_grey=False)也升级为轮询卡面坐标, 绝不无限点确认
            if not confirm_grey and _SUPPLY_CONFIRM_STREAK < 2:
                _SUPPLY_CONFIRM_STREAK += 1
                return {
                    "analysis": "规则模式处理 supply：多轮未解析出补给组，尝试点击确认。",
                    "actions": [{"type": "click_text", "text": "确认", "reason": "补给界面兜底确认"}],
                    "summary": "supply 兜底确认。",
                }
            card_xs = (0.115, 0.300, 0.485, 0.670, 0.855)
            idx = _SUPPLY_CONFIRM_STREAK % len(card_xs)
            cx = card_xs[idx]
            _SUPPLY_CONFIRM_STREAK += 1
            return {
                "analysis": f"规则模式处理 supply：未解析出补给组(confirm_grey={confirm_grey}, streak={_SUPPLY_CONFIRM_STREAK})，轮询点击第{idx + 1}张卡面后确认。",
                "actions": [
                    {"type": "click", "x": cx, "y": 0.400, "reason": f"兜底点击补给第{idx + 1}张卡面"},
                    {"type": "wait", "seconds": 0.35, "reason": "等待补给确认按钮激活"},
                    {"type": "click_text", "text": "确认", "reason": "确认补给包"},
                ],
                "summary": f"supply 坐标兜底选第{idx + 1}组。",
            }
        _SUPPLY_CONFIRM_STREAK += 1
        return {
            "analysis": "规则模式处理 supply：暂未解析出补给组列表，先等待刷新。",
            "actions": [{"type": "wait", "seconds": 1.0, "reason": "等待补给选项文本就绪"}],
            "summary": "supply 等待选项。",
        }

    # 在截图标号里寻找候选项 (排除导航/图例/确认/返回等按钮)
    cur_text = _current_screen_text(state.last_text)
    mark_vals = {v.strip() for v in state.marks.values()}
    has_back_to_prep = "返回备战界面" in mark_vals
    back_mid = next((mid for mid, lbl in sorted(state.marks.items()) if lbl.strip() == "返回"), None)
    is_dialogue_subpage = state.screen == "other" and has_back_to_prep and back_mid is not None
    sig_key = (state.screen, tuple(sorted((mid, lbl.strip()) for mid, lbl in state.marks.items())))
    track_tried = state.screen not in ("environment_choice", "strategy_choice")
    tried_labels: set[str] = set()
    if track_tried:
        tried_labels.update(_GENERIC_TRIED_MARKS.get(sig_key, set()))
        tried_labels.update(_extract_stuck_clicked_labels(state))

    herta_banned = _herta_banned(state.board["front"] + state.board["back"] + state.board["bench"])
    candidates: list[tuple[int, int, int, int, int, int, str]] = []
    confirm_mark: int | None = None
    confirm_label: str = ""
    for mid, raw_label in sorted(state.marks.items()):
        label = raw_label.strip()
        if label in ("确认", "确认选择", "确认更换", "选择", "确定"):
            if confirm_mark is None:
                confirm_mark = mid
                confirm_label = label
            continue
        if _is_noise_mark(label):
            continue
        if herta_banned and "大黑塔" in label:
            continue
        # 优先选在条目说明里有对应描述的选项
        desc = state.entry_descs.get(label, "")
        sc = _score_text(label + " " + desc)
        if label in state.entry_descs:
            sc += 10
        already_tried = 1 if (track_tried and label in tried_labels) else 0
        after_back = 1 if (is_dialogue_subpage and back_mid is not None and mid > back_mid) else 0
        is_companion = 1 if (is_dialogue_subpage and state.companion and label == state.companion) else 0
        is_likely_title = (
            0
            if (not is_dialogue_subpage or label.endswith(("。", "！", "？", "!", "?")) or len(label) >= 7)
            else 1
        )
        candidates.append((already_tried, after_back, is_companion, is_likely_title if is_dialogue_subpage else 0, -sc, mid, label))

    # 投资环境/投资策略: 上轮已选中卡片但确认未生效时, 直接点确认避免重复点击卡片
    if (
        state.screen in ("environment_choice", "strategy_choice")
        and state.screen in _CHOICE_SELECTED
        and state.turns_in_episode >= 1
    ):
        btn_lbl = confirm_label or (
            "确认选择" if "确认选择" in cur_text else ("确认" if "确认" in cur_text else "选择")
        )
        return {
            "analysis": f"规则模式处理 {state.screen}：上轮已选中「{_CHOICE_SELECTED[state.screen]}」，直接点击「{btn_lbl}」。",
            "actions": [{"type": "click_text", "text": btn_lbl, "reason": f"确认已选中的「{_CHOICE_SELECTED[state.screen]}」"}],
            "summary": f"{state.screen} 直接确认。",
        }

    # 若未知界面/对话子页的所有文字候选项都已试过仍未推进，先尝试右侧第一行选项坐标，超过断路器上限则暂停
    global _SCREEN_STREAK_KEY, _SCREEN_STREAK_COUNT
    streak_fp = f"{state.screen}|{state.node}|{hash(sig_key)}"
    if streak_fp == _SCREEN_STREAK_KEY:
        _SCREEN_STREAK_COUNT += 1
    else:
        _SCREEN_STREAK_KEY = streak_fp
        _SCREEN_STREAK_COUNT = 1
    if _SCREEN_STREAK_COUNT >= 10:
        _log(f"CIRCUIT_BREAK {state.screen}: streak={_SCREEN_STREAK_COUNT} node={state.node}")
        return {
            "analysis": f"界面 {state.screen} 连续 {_SCREEN_STREAK_COUNT} 轮无进展，触发防卡死断路器暂停等待人工介入。",
            "actions": [{"type": "pause", "reason": f"{state.screen} 界面连续 {_SCREEN_STREAK_COUNT} 轮卡死"}],
            "summary": f"{state.screen} 断路器暂停。",
        }
    all_tried = bool(candidates) and track_tried and all(c[0] == 1 for c in candidates)
    if is_dialogue_subpage and (not candidates or all_tried) and "__coord_first_row__" not in tried_labels:
        _GENERIC_TRIED_MARKS.setdefault(sig_key, set()).add("__coord_first_row__")
        return {
            "analysis": f"规则模式处理 {state.screen}：文字候选项{'已试遍' if all_tried else '为空'}，兜底点击右侧第一行选项坐标。",
            "actions": [{"type": "click", "x": 0.76, "y": 0.52, "reason": "兜底点击对话子页第一行第一项(避开返回)"}],
            "summary": f"{state.screen} 兜底点击第一行。",
        }
    if all_tried and _SCREEN_STREAK_COUNT >= 6:
        _log(f"CIRCUIT_BREAK {state.screen}: all_tried streak={_SCREEN_STREAK_COUNT} node={state.node}")
        return {
            "analysis": f"界面 {state.screen} 全部候选项已试遍且连续 {_SCREEN_STREAK_COUNT} 轮无进展，触发防卡死断路器暂停。",
            "actions": [{"type": "pause", "reason": f"{state.screen} 候选耗尽且无进展"}],
            "summary": f"{state.screen} 候选耗尽暂停。",
        }
    if all_tried:
        _GENERIC_TRIED_MARKS.pop(sig_key, None)
        candidates = [(0, c[1], c[2], c[3], c[4], c[5], c[6]) for c in candidates]

    if candidates:
        candidates.sort()
        _, _, _, _, _, best_mid, best_label = candidates[0]
        if track_tried:
            _GENERIC_TRIED_MARKS.setdefault(sig_key, set()).add(best_label)
        actions: list[dict[str, Any]] = [
            {"type": "click_text", "text": best_label, "reason": f"{'兜底顺位' if is_dialogue_subpage else '规则评分'}选择「{best_label}」"}
        ]
        if state.screen in ("environment_choice", "strategy_choice"):
            _CHOICE_SELECTED[state.screen] = best_label
            actions.append({"type": "wait", "seconds": 0.4, "reason": "等待确认按钮激活"})
        # 标号只能用于一组操作的第一项, 确认动作使用按文字点击; 只在当前界面确实存在确认按钮时点击
        if confirm_label:
            actions.append({"type": "click_text", "text": confirm_label, "reason": f"选中后点击{confirm_label}"})
        elif state.screen in ("environment_choice", "strategy_choice"):
            if "确认选择" in cur_text:
                actions.append({"type": "click_text", "text": "确认选择", "reason": "选中后点击确认选择"})
            elif "确认" in cur_text:
                actions.append({"type": "click_text", "text": "确认", "reason": "选中后点击确认"})
            elif "选择" in cur_text:
                actions.append({"type": "click_text", "text": "选择", "reason": "选中后点击选择"})
        return {
            "analysis": f"规则模式处理 {state.screen}：候选 {len(candidates)} 项，选择「{best_label}」。",
            "actions": actions,
            "summary": f"{state.screen} 选择了「{best_label}」。",
        }

    if state.screen == "black_market":
        return {
            "analysis": f"规则模式处理 {state.screen}：关闭特殊商店返回备战界面。",
            "actions": [{"type": "click", "x": 0.006, "y": 0.011, "reason": "点击左上角空白关闭面板"}],
            "summary": f"{state.screen} 关闭返回。",
        }

    # 兜底按钮 (只检查当前界面文本，避免误匹配本局经历; 跳过返回类按钮)
    for btn in ("确认", "继续", "收起"):
        if btn in cur_text:
            return {
                "analysis": f"规则模式兜底点击「{btn}」。",
                "actions": [{"type": "click_text", "text": btn, "reason": f"点击「{btn}」推进流程"}],
            }

    return {
        "analysis": f"未知或无可识别标号的界面 {state.screen}，暂停等待人工查看。",
        "actions": [{"type": "pause", "reason": f"纯规则引擎未覆盖界面 {state.screen}"}],
    }


def _node_plane(state: GameState) -> int:
    m = re.match(r"^(\d+)-", state.node or "")
    return int(m.group(1)) if m else 1


def _box_take_actions(state: GameState, max_takes: int = 4) -> list[dict[str, Any]]:
    """从备战席未开的装备箱里按已有散件动态配对拿 G1 核心组件(梦转/风暴潮/反螺旋/永动机)."""
    counts: dict[str, int] = {}
    for _, name, kind in state.equipment:
        if "简易" in kind:
            counts[name] = counts.get(name, 0) + 1
    owned_adv = {name for _, name, kind in state.equipment if _is_adv_equip(name, kind)}
    for eqs in state.equipped.values():
        owned_adv.update(eqs)

    def _item_score(name: str, idx_in_box: int) -> tuple[int, int]:
        sc = _G1_BOX_ITEM_PRIO.get(name, 0) + _score_text(name)
        # 优先凑齐核心成品的另一半散件
        if name == "生命之花" and counts.get("红钻", 0) > 0:
            sc += 40
        if name == "红钻":
            sc += 35
        if name == "光能电池" and "永动机" not in owned_adv and counts.get("光能电池", 0) % 2 == 1:
            sc += 35
        if name == "轮滑鞋" and counts.get("折叠小刀", 0) > counts.get("轮滑鞋", 0):
            sc += 30
        if name == "折叠小刀" and counts.get("轮滑鞋", 0) > counts.get("折叠小刀", 0):
            sc += 30
        if name == "轮滑鞋" and counts.get("生命之花", 0) > counts.get("轮滑鞋", 0):
            sc += 25
        return (sc, -idx_in_box)

    actions: list[dict[str, Any]] = []
    for idx, (box_name, names) in sorted(state.box_options.items(), key=lambda kv: kv[0]):
        if len(actions) >= max_takes or not names:
            break
        best = max(names, key=lambda n: _item_score(n, names.index(n)))
        counts[best] = counts.get(best, 0) + 1
        actions.append(
            {
                "type": "take",
                "zone": "bench",
                "index": idx,
                "text": best,
                "reason": f"开启备战席{idx}号「{box_name}」拿「{best}」,腾出备战席",
            }
        )
    return actions


def _pick_g1_compose(
    state: GameState,
    valid_craftable: list[tuple[int, int, str]],
    gear_counts: dict[tuple[str, int], int] | None = None,
) -> str | None:
    """只合成 G1 核心装(无条件)或不抢核心散件的白名单辅助装; 绝不乱合浪费那刻夏的关键散件."""
    if not valid_craftable:
        return None
    plane = _node_plane(state)
    base_counts: dict[str, int] = {}
    owned_adv: set[str] = set()
    for _, name, kind in state.equipment:
        if "简易" in kind:
            base_counts[name] = base_counts.get(name, 0) + 1
        else:
            owned_adv.add(name)
    for eqs in state.equipped.values():
        owned_adv.update(eqs)
    carry_slot = next(
        (s for s in state.board["front"] if not s.empty and s.name == "那刻夏"),
        None,
    )
    carry_visual = (gear_counts or {}).get((carry_slot.zone, carry_slot.index), 0) if carry_slot else 0
    carry_full = (
        len(state.equipped.get("那刻夏", [])) >= 3
        or carry_visual >= 3
        or (carry_slot is not None and (carry_slot.zone, carry_slot.index) in _FULL_EQUIP_SLOTS)
        or any(z == "front" and v in ("那刻夏", "*") for (z, _), v in _FULL_EQUIP_SLOTS.items())
    )
    # 高段位(A8+)或没有无限「精密拆装扳手」时, 更谨慎地留散件, 不轻率消耗共享组件
    strict_mode = (not state.has_infinite_wrench) or ((state.rank_group or 0) >= 8)

    def _allowed_secondary(prod: str) -> bool:
        if prod == "胜利之旗":
            # 以太钻头 + 幸运星: 完全不与那刻夏/永动机核心散件冲突
            return True
        if prod == "蓄能帆":
            # 光能电池 + 和平手枪: 不抢永动机的光能电池
            return ("永动机" in owned_adv) or base_counts.get("光能电池", 0) >= (4 if strict_mode else 3)
        if prod == "电磁弹射器":
            # 和平手枪 + 轮滑鞋: 前期/高段位绝不抢火力风暴潮/反螺旋舞步的轮滑鞋
            if strict_mode:
                return carry_full or (
                    plane >= 3
                    and base_counts.get("轮滑鞋", 0) >= 2
                    and "火力风暴潮" in owned_adv
                )
            return carry_full or (
                plane >= 2
                and base_counts.get("轮滑鞋", 0) >= 2
                and base_counts.get("折叠小刀", 0) == 0
            )
        if prod == "痛觉阻断芯片":
            # 量产型装甲 + 生命之花: 绝不抢梦境转/反螺旋舞步的生命之花
            if strict_mode:
                return base_counts.get("红钻", 0) == 0 and carry_full
            return base_counts.get("红钻", 0) == 0 and (
                carry_full or (plane >= 2 and base_counts.get("生命之花", 0) >= 2)
            )
        if prod == "高周波电锯":
            # 幸运星 + 折叠小刀: 绝不抢火力风暴潮的折叠小刀
            if strict_mode:
                return False
            return plane >= 2 and not carry_full and base_counts.get("轮滑鞋", 0) == 0 and "火力风暴潮" in owned_adv
        if prod == "冷笑话引擎":
            # 光能电池 + 幸运星: 绝不抢永动机的光能电池
            if strict_mode:
                return False
            return ("永动机" in owned_adv) and plane >= 2 and not carry_full
        return False

    cands: list[tuple[int, int, int, str]] = []
    for a_idx, _, raw_prod in valid_craftable:
        prod = re.sub(r"\s*\([^)]*\)\s*", "", raw_prod).strip()
        if prod in _G1_CORE_COMPOSE:
            cands.append((0, _G1_CORE_COMPOSE.index(prod), a_idx, prod))
        elif prod in _G1_SECONDARY_COMPOSE and _allowed_secondary(prod):
            cands.append((1, _G1_SECONDARY_COMPOSE.index(prod), a_idx, prod))
    if not cands:
        return None
    cands.sort(key=lambda t: (t[0], t[1], t[2]))
    return cands[0][3]


def _decide_prepare(state: GameState) -> dict[str, Any]:
    err_text = "\n".join(state.exec_errors)
    bench_full = "备战席已满" in err_text or "备战席已满" in state.last_text
    box_actions = _box_take_actions(state)

    # 备战席已满时多出来的角色挡在「出战」左边, ready 会被游戏拒绝;
    # 优先开装备箱拿组件腾格子(箱子消耗后格子就空出来), 比卖角色更划算,
    # 且必须在轮次保护之前处理, 否则 cwagent 决策次数耗尽后只能一直空点出战。
    if bench_full:
        if box_actions:
            return {
                "analysis": "备战席已满，先开启装备箱拿组件腾出格子。",
                "actions": box_actions,
                "summary": "开启装备箱腾备战席。",
            }
        unknown_boxes = [s.index for s in state.board["bench"] if s.is_item and s.index not in state.box_options]
        if unknown_boxes:
            return {
                "analysis": "备战席已满，先查看未开装备箱的选项。",
                "actions": [
                    {"type": "open", "zone": "bench", "index": unknown_boxes[0], "reason": "查看装备箱选项以便拿取"}
                ],
                "summary": "查看装备箱选项。",
            }
        bench_chars = [s for s in state.board["bench"] if not s.empty and not s.is_item and s.name]
        sellable = [c for c in bench_chars if c.name != "认不出" and _norm_role_name(c.name) not in _EXTRA_PROTECTED]
        if sellable:
            victim = min(sellable, key=lambda c: (_g1_prio(c.name), c.stars, c.cost, c.index))
            return {
                "analysis": f"备战席已满，出售备战席{victim.index}号「{victim.name}」腾出位置。",
                "actions": [
                    {
                        "type": "sell",
                        "zone": "bench",
                        "index": victim.index,
                        "reason": "备战席已满，出售低优先级角色腾位置",
                    }
                ],
                "summary": f"出售备战席{victim.index}号「{victim.name}」腾位置。",
            }
        if state.level < 9 and state.gold >= 4 and state.exp_max and (state.exp_max - state.exp_cur) <= 4:
            return {
                "analysis": "备战席已满且无可售角色，买1次经验升级扩容。",
                "actions": [
                    {"type": "buy_exp", "times": 1, "keep_gold": 0, "reason": "升级扩容备战席"}
                ],
                "summary": "买经验升级扩容备战席。",
            }

    # 防止在同一个备战阶段无限循环; 但手里还有充足 D 牌预算或免费刷新时放宽到 10 轮,
    # 避免买人/部署/被弹窗打断/D 牌遇到刹车卡后还没花到钱就被强制出战
    m_free_ref = re.search(r"免费刷新\s*(\d+)\s*次", state.last_text)
    free_ref_cnt = max(state.free_refreshes, int(m_free_ref.group(1)) if m_free_ref else 0)
    rolled_so_far = _ROLL_COUNTS.get(state.node, 0) if state.node else 0
    keep_roll_budget = (
        ("奖励" not in state.node_kind)
        and rolled_so_far < 5
        and (state.gold >= (6 if state.hp <= 35 else 26) or free_ref_cnt > 0)
    )
    max_turns_guard = 10 if keep_roll_budget else 4
    if state.turns_in_episode >= max_turns_guard:
        must_acts = _must_do_before_ready(state)
        if must_acts:
            labels = "、".join(a["reason"] for a in must_acts)
            return {
                "analysis": f"本回合规则已操作多轮，先完成开战前必做项: {labels}。",
                "actions": must_acts,
                "summary": f"开战前补位/装备: {labels}。",
            }
        return {
            "analysis": "本回合规则已操作多轮，直接出战避免卡死。",
            "actions": [{"type": "ready", "reason": "达到单回合最大轮次保护，直接出战"}],
            "summary": "备战完成，出战。",
        }

    # 如果上轮出现道具面板未关闭或上场/换位被游戏拒绝，直接兜底出战
    if "道具的选择面板开着" in err_text:
        return {
            "analysis": "检测到道具选择面板开着，点击棋盘空白处收起后出战。",
            "actions": [
                {"type": "click", "x": 0.5, "y": 0.2, "reason": "点空白处收起面板"},
                {"type": "ready", "reason": "收起后出战"},
            ],
        }
    if "上场已满" in err_text or "不可调整" in err_text:
        return {
            "analysis": f"上轮操作受限({err_text[:60]})，直接出战。",
            "actions": [{"type": "ready", "reason": "场上名额已满或不可调整，直接出战"}],
            "summary": "场上已满，直接出战。",
        }

    actions: list[dict[str, Any]] = []
    reasons: list[str] = []

    # 备战界面检测到开拓商店入口有可买商品/未启动时, 单独点开逛一次(每节点最多1次)
    rail_turn_limit = 4 if ((state.node and state.node.startswith("3-")) or state.hp <= 30) else 2
    if (
        state.turns_in_episode <= rail_turn_limit
        and state.node
        and state.node not in _RAIL_OPENED_NODES
        and ("开拓商店" in state.last_text or "有商品可购买" in state.last_text)
        and any(lbl.strip() == "打开商店" for lbl in state.marks.values())
    ):
        _RAIL_OPENED_NODES.add(state.node)
        return {
            "analysis": f"检测到开拓商店入口({state.node})，打开开拓商店消耗开拓力。",
            "actions": [{"type": "click_text", "text": "打开商店", "reason": "打开左上角开拓商店"}],
            "summary": f"{state.node} 打开开拓商店。",
        }

    # 备战前期顺手开装备箱拿 G1 组件, 避免箱子一直占着备战席导致后面卡死
    if state.turns_in_episode <= 2 and box_actions:
        actions.extend(box_actions[:3])
        reasons.append(f"开装备箱×{min(3, len(box_actions))}")

    gold = state.gold
    deployed = state.deployed
    cap = state.cap
    is_reward = "奖励" in state.node_kind

    front_slots = [s for s in state.board["front"]]
    back_slots = [s for s in state.board["back"]]
    bench_slots = [s for s in state.board["bench"]]

    # 仅在前台/后台槽位被特效闪成「认不出」时, 从同节点缓存/上回合阵容安全还原, 避免误当新角色往空位拖
    # (已把原来的单槽位「那刻夏」特判泛化为所有场上槽位, 还原逻辑已在 decide() 中同步更新到 _BOARD_CACHE)

    # 检测当前商店是否展开 (与 _detect_unit_gear_counts 一致: 前台 y > 0.40 或有「收起」标号)
    shop_open = any(lbl.strip() == "收起" for lbl in state.marks.values()) or any(
        s.coord is not None and s.coord[1] > 0.40 for s in front_slots if not s.empty
    )
    star_fixes = _detect_unit_stars(
        state.last_image_url, front_slots + back_slots + bench_slots, shop_open=shop_open
    )
    if star_fixes:
        for zone_list in (front_slots, back_slots, bench_slots):
            for s in zone_list:
                fixed_star = star_fixes.get((s.zone, s.index))
                if fixed_star is not None:
                    _log(f"STAR_FIX {s.zone}{s.index}号 {s.name}: unknown -> {fixed_star}星")
                    s.stars = fixed_star
                    s.stars_unknown = False

    # 记录本轮因「无法上阵同名角色」失败的备战席角色名, 防止同节点重复拖向空位
    for e in state.exec_errors:
        if "无法上阵同名角色" in e:
            m_dup = re.search(r"备战席(\d+)号\s*→", e)
            if m_dup:
                dup_idx = int(m_dup.group(1))
                dup_unit = next((b for b in bench_slots if b.index == dup_idx and not b.empty and not b.is_item), None)
                if dup_unit and dup_unit.name and dup_unit.name != "认不出":
                    _FAILED_DEPLOY_NAMES.add(dup_unit.name)
                    _log(f"DUP_BLOCK {state.node}: 记住「{dup_unit.name}」无法重复上阵到空位")

    gear_counts = _detect_unit_gear_counts(
        state.last_image_url, front_slots + back_slots + bench_slots
    )

    # 兜底保护: 中途接手/特效遮挡时, 前台1号【连击地格】若认不出或被 OCR 误读为非那刻夏(如娜塔莎 2星)且场上无其他那刻夏, 还原为主C「那刻夏」
    has_anaxa_on_field = any(
        not s.empty and not s.is_item and s.name == "那刻夏"
        for s in (front_slots + back_slots)
    )
    if not has_anaxa_on_field:
        for i, s in enumerate(front_slots):
            if s.empty or s.is_item or s.index != 1:
                continue
            f1_gear = gear_counts.get(("front", 1), 0)
            is_unknown = not _is_valid_role_name(s.name)
            is_likely_misread = (
                (not is_unknown)
                and s.name not in ("那刻夏", "花火", "知更鸟", "昔涟")
                and (
                    (state.spotlight_owner == "那刻夏" and s.stars >= 2)
                    or ("连击地格" in state.last_text and f1_gear > 0 and s.stars >= 2)
                    or (state.recent_front_names and state.recent_front_names[0] == "那刻夏" and s.stars >= 2)
                )
            )
            if is_unknown and (
                f1_gear > 0
                or "连击地格" in state.last_text
                or state.spotlight_owner == "那刻夏"
                or (state.recent_front_names and state.recent_front_names[0] == "那刻夏")
            ) or is_likely_misread:
                old_name = s.name
                restored_f1 = UnitSlot(
                    zone=s.zone,
                    index=s.index,
                    name="那刻夏",
                    stars=s.stars,
                    stars_unknown=s.stars_unknown,
                    cost=1,
                    role_pos="前台",
                    wrong_pos=False,
                    empty=False,
                    is_item=False,
                    coord=s.coord,
                )
                front_slots[i] = restored_f1
                state.board["front"] = list(front_slots)
                tag = "RESTORE_MISREAD" if is_likely_misread else "RESTORE_PROTECT"
                _log(f"{tag} front1号 {old_name} -> 那刻夏(stars={s.stars}, gear={f1_gear})")
                break

    just_used_wrench = any(
        ("精密拆装扳手" in e or "拆装扳手" in e) for e in state.exec_errors
    )

    # 临时任务道具(特权赋予卡 / 员工投影仪 / 完美投影仪)优先单独执行, 避免同轮编号错位
    if not actions and state.turns_in_episode <= 2:
        tq_act = _tq_prepare_item_action(
            state,
            {"front": front_slots, "back": back_slots, "bench": bench_slots},
            sum(1 for s in bench_slots if s.empty),
        )
        if tq_act is not None:
            return tq_act

    deployed_names = {
        s.name for s in (front_slots + back_slots) if not s.empty and s.name
    }
    empty_front = [s.index for s in front_slots if s.empty]
    empty_back = [s.index for s in back_slots if s.empty]
    free_bench = sum(1 for s in bench_slots if s.empty) + len(actions)
    bench_chars = [s for s in bench_slots if not s.empty and not s.is_item and s.name]
    bought_slots: set[int] = set()
    bought_names: set[str] = set()
    sold_bench_idxs: set[int] = set()
    moved_bench_idxs: set[int] = set()

    def _herta_is_banned() -> bool:
        return _herta_banned(
            front_slots + back_slots + bench_slots
            + [UnitSlot(zone="bench", index=0, name=n, empty=False) for n in bought_names]
        )

    def _sell_redundant_bench(max_sells: int, cur_deployed: int, cur_deployed_names: set[str]) -> int:
        """出售备战席上多余的非攻略角色(及已满星级目标后的多余同名卡), 避免占满备战席."""
        if max_sells <= 0:
            return 0
        remain_bench = [
            c for c in bench_chars
            if c.index not in sold_bench_idxs
            and c.index not in moved_bench_idxs
            and c.name != "认不出"
            and not _is_fixed_unit(c.name)
        ]
        if not remain_bench:
            return 0
        # 若上场人数尚未达标, 保留足够的备战席不同名非G1角色用于凑人口
        un_deployed_g1 = {
            c.name for c in remain_bench
            if c.name in _G1_TARGETS and c.name not in cur_deployed_names
        }
        need_protect = max(0, (cap - cur_deployed) - len(un_deployed_g1))
        herta_banned = _herta_is_banned()
        non_g1 = [
            c for c in remain_bench
            if c.name not in _G1_TARGETS and not (herta_banned and c.name == "大黑塔")
        ]
        protected_idxs: set[int] = set()
        if need_protect > 0 and non_g1:
            non_g1_keep = sorted(
                non_g1,
                key=lambda c: (-c.stars, -c.cost, 1 if c.name in _DREAM_FILLER_ROLES else 0, c.index),
            )
            protected_idxs = {c.index for c in non_g1_keep[:need_protect]}

        # 开拓银轨前期过渡: 场上不足2个开拓角色时, 保留1个 瓦尔特(优先)或三月七 凑 2 开拓吃开拓力
        rail_protect_idx: int | None = None
        if _rail_need_second(state, front_slots + back_slots, front_slots + back_slots + remain_bench):
            board_rail = _rail_names(front_slots + back_slots)
            rail_bench = sorted(
                [
                    c for c in remain_bench
                    if c.name in _RAIL_TRANSITION_ROLES and c.name not in board_rail
                ],
                key=lambda c: (-_RAIL_TRANSITION_PRIO.get(c.name, 0), c.stars, c.index),
            )
            if rail_bench:
                rail_protect_idx = rail_bench[0].index

        # 全局生存位保护: 场上还没有生存位时, 保留备战席优先级最高的那名生存位角色, 避免被卖掉
        sustain_protect_idx: int | None = None
        if not _has_sustain(front_slots + back_slots):
            sustain_bench = sorted(
                [c for c in remain_bench if _norm_role_name(c.name) in _SUSTAIN_ROLES],
                key=lambda c: (-_SUSTAIN_PRIO.get(_norm_role_name(c.name), 0), -c.stars, c.index),
            )
            if sustain_bench:
                sustain_protect_idx = sustain_bench[0].index

        # 保护被 OCR 截断前半段的带点号核心卡(如刚买到的「千冶•刃」被识别成 4 费「刃」)
        protected_dot_bases = {
            _DOT_ROLE_BASE_MAP[dn]
            for dn in _BOUGHT_DOT_ROLES
            if dn in _DOT_ROLE_BASE_MAP
        }

        sell_cands: list[UnitSlot] = []
        for c in remain_bench:
            if _norm_role_name(c.name) in _EXTRA_PROTECTED:
                continue
            if c.index in protected_idxs or c.index == rail_protect_idx or c.index == sustain_protect_idx:
                continue
            if c.name == "刃" and c.cost == 4 and "刃" in protected_dot_bases:
                continue
            if c.name in protected_dot_bases and c.cost >= 4:
                continue
            if c.name not in _G1_TARGETS:
                sell_cands.append(c)
                continue
            # 攻略目标角色(如花火)一律留着合成升星, 仅在已合出3星后才出售多余低星卡
            if c.stars < 3 and _g1_has_star(state, c.name, 3):
                sell_cands.append(c)

        sell_cands.sort(
            key=lambda c: (
                -1 if (herta_banned and c.name == "大黑塔") else (0 if c.name not in _G1_TARGETS else 1),
                c.stars,
                c.cost,
                c.index,
            )
        )
        sold = 0
        for c in sell_cands[:max_sells]:
            if len(actions) >= 11:
                break
            tag = "禁用角色(花火/星期日拉条冲突)" if (herta_banned and c.name == "大黑塔") else (
                "非攻略多余角色" if c.name not in _G1_TARGETS else "已达星级目标的多余同名卡"
            )
            actions.append(
                {
                    "type": "sell",
                    "zone": "bench",
                    "index": c.index,
                    "reason": f"出售备战席{c.index}号「{c.name}」({tag}), 腾出备战席并换金币",
                }
            )
            sold_bench_idxs.add(c.index)
            if _norm_role_name(c.name) in _RAIL_TRANSITION_ROLES:
                _SOLD_RAIL_ROLES.add(_norm_role_name(c.name))
            reasons.append(f"卖{c.name}")
            sold += 1
        return sold

    # 0.5 备战席偏满时先卖掉多余的非攻略角色, 腾出位置给买卡与合成
    if free_bench <= 3 and len(actions) <= 8:
        sold_pre = _sell_redundant_bench(min(3, 4 - free_bench), deployed, deployed_names)
        if sold_pre:
            free_bench += sold_pre
            bench_chars = [c for c in bench_chars if c.index not in sold_bench_idxs]

    # 1. G1 目标卡能直接升星就买 (那刻夏 2 星即停, 不追 3 星)
    # 那刻夏未 2 星且血量不宽裕(<=60)时, 不把钱花在辅助升星上, 优先保主C战力
    carry_2_now = _g1_has_star(state, "那刻夏", 2)
    protect_carry = (not carry_2_now) and state.hp <= 60
    for slot_id, name, target_star in state.shop_upgrades:
        goal = _g1_star_goal(name)
        if goal == 0 or target_star > goal:
            continue
        if protect_carry and name != "那刻夏":
            continue
        shop_item = next((x for x in state.shop if x.slot == slot_id), None)
        if not shop_item or slot_id in bought_slots:
            continue
        if gold >= shop_item.cost and free_bench >= 1:
            actions.append(
                {
                    "type": "buy",
                    "slot": slot_id,
                    "reason": f"G1 商店第{slot_id}格「{name}」买了直接升{target_star}星",
                }
            )
            gold -= shop_item.cost
            free_bench -= 1
            bought_slots.add(slot_id)
            bought_names.add(name)
            reasons.append(f"买{name}升{target_star}星")

    # 2. 按 G1 目标阵容优先级买卡, 不买阵容外英雄
    distinct_bench = [c for c in bench_chars if c.name not in deployed_names]
    need_bodies = max(0, (cap - deployed) - len(distinct_bench))
    reserve = 0 if need_bodies > 0 else 10
    g1_shop = [
        x
        for x in state.shop
        if x.slot not in bought_slots
        and x.name in _G1_TARGETS
        and x.cost <= gold - reserve
        and _g1_copies(state, x.name, bought_names) < 3 ** (_g1_star_goal(x.name) - 1)
    ]
    g1_shop.sort(key=lambda x: (-_g1_prio(x.name), -x.stars, x.cost, x.slot))
    bought_for_body = False
    for item in g1_shop[:4]:
        if free_bench <= 0 or gold < item.cost + reserve:
            continue
        actions.append(
            {
                "type": "buy",
                "slot": item.slot,
                "reason": f"G1 购买{item.cost}费「{item.name}」",
            }
        )
        gold -= item.cost
        free_bench -= 1
        bought_slots.add(item.slot)
        bought_names.add(item.name)
        reasons.append(f"买{item.name}")
        if need_bodies > 0:
            need_bodies -= 1
            bought_for_body = True

    # 2.3 全局必保生存位: 平时任意节点只要场上/备战席无生存位, 优先购买商店生存位(不受利息保底限制)
    bought_sustain = False
    enc_now = _is_encounter_node(state)
    boss_now = "首领" in state.node_kind or state.node in ("1-9", "2-7", "3-7")
    if (
        free_bench > 0
        and not _has_sustain(front_slots + back_slots + bench_chars)
        and not any(_norm_role_name(n) in _SUSTAIN_ROLES for n in bought_names)
    ):
        sustain_shop_cands = sorted(
            [
                x for x in state.shop
                if x.slot not in bought_slots
                and _norm_role_name(x.name) in _SUSTAIN_ROLES
                and x.cost <= gold
            ],
            key=lambda x: (-_SUSTAIN_PRIO.get(_norm_role_name(x.name), 0), x.cost, x.slot),
        )
        if sustain_shop_cands:
            item = sustain_shop_cands[0]
            actions.append(
                {
                    "type": "buy",
                    "slot": item.slot,
                    "reason": f"全局必保生存位: 购买{item.cost}费「{item.name}」",
                }
            )
            gold -= item.cost
            free_bench -= 1
            bought_slots.add(item.slot)
            bought_names.add(item.name)
            bought_sustain = True
            reasons.append(f"买{item.name}(生存位)")
            if need_bodies > 0:
                need_bodies -= 1
                bought_for_body = True

    # 2.5 开拓银轨前期过渡: 场上不足2个开拓角色时, 最多买1张 瓦尔特(优先)或三月七 凑 2 开拓银轨
    if (
        free_bench > 0
        and _rail_need_second(state, front_slots + back_slots, front_slots + back_slots + bench_chars)
    ):
        have_rail = _rail_names(front_slots + back_slots + bench_chars) | {
            n for n in bought_names if n in _RAIL_ALL_ROLES
        }
        if len(have_rail) < 2:
            rail_shop_cands = sorted(
                [
                    x for x in state.shop
                    if x.slot not in bought_slots
                    and x.name in _RAIL_TRANSITION_ROLES
                    and x.name not in have_rail
                    and x.stars == 1
                    and x.cost <= gold - reserve
                ],
                key=lambda x: (-_RAIL_TRANSITION_PRIO.get(x.name, 0), x.cost, x.slot),
            )
            if rail_shop_cands:
                item = rail_shop_cands[0]
                actions.append(
                    {
                        "type": "buy",
                        "slot": item.slot,
                        "reason": f"开拓银轨过渡: 购买{item.cost}费「{item.name}」凑2开拓吃开拓力",
                    }
                )
                gold -= item.cost
                free_bench -= 1
                bought_slots.add(item.slot)
                bought_names.add(item.name)
                reasons.append(f"买{item.name}(开拓)")
                if need_bodies > 0:
                    need_bodies -= 1
                    bought_for_body = True

    # 场上缺人且买不到 G1 卡时, 兜底买便宜卡填满上场名额; 已有梦境打工卡时尽量避开长夜月/黑天鹅免得提前触发共舞
    if need_bodies > 0 and free_bench > 0:
        bench_names = {c.name for c in bench_chars if c.name}
        has_dream_filler = any(
            s.name in _DREAM_FILLER_ROLES
            for s in (front_slots + back_slots + bench_chars)
            if not s.empty and s.name
        ) or any(n in _DREAM_FILLER_ROLES for n in bought_names)
        affordable = sorted(
            [x for x in state.shop if x.slot not in bought_slots and x.cost <= gold],
            key=lambda x: (
                x.cost,
                1 if (has_dream_filler and x.name in _DREAM_FILLER_ROLES) else 0,
                -x.stars,
                x.slot,
            ),
        )
        herta_banned = _herta_is_banned()
        for item in affordable:
            if need_bodies <= 0 or free_bench <= 0 or gold < item.cost:
                break
            if item.name in deployed_names or item.name in bench_names or item.name in bought_names:
                continue
            if herta_banned and item.name == "大黑塔":
                continue
            actions.append(
                {
                    "type": "buy",
                    "slot": item.slot,
                    "reason": f"补足上场名额，购买{item.cost}费「{item.name}」",
                }
            )
            gold -= item.cost
            free_bench -= 1
            need_bodies -= 1
            bought_slots.add(item.slot)
            bought_names.add(item.name)
            bought_for_body = True
            reasons.append(f"买{item.name}补人数")

    # 3. 按 G1 阵容与角色前后台定位上场/换人: 先填匹配空格(必要时腾出对应排), 再替换低优先级场上单位
    board_slots = {"front": list(front_slots), "back": list(back_slots)}
    moved_this_turn: set[tuple[str, int]] = set()

    def _set_slot(zone: str, idx: int, unit: UnitSlot | None) -> None:
        if unit is None:
            new_slot = UnitSlot(zone=zone, index=idx, empty=True)
        else:
            nat = _lookup_role_pos(unit.name, unit.role_pos)
            new_slot = UnitSlot(
                zone=zone,
                index=idx,
                name=unit.name,
                stars=unit.stars,
                stars_unknown=unit.stars_unknown,
                cost=unit.cost,
                role_pos=nat,
                wrong_pos=(zone == "back" and nat == "前台"),
                empty=False,
                is_item=unit.is_item,
            )
        board_slots[zone] = [new_slot if s.index == idx else s for s in board_slots[zone]]

    def _sync_empty_lists() -> None:
        nonlocal empty_front, empty_back
        empty_front = sorted(s.index for s in board_slots["front"] if s.empty)
        empty_back = sorted(s.index for s in board_slots["back"] if s.empty)

    def _emit_board_move(src: UnitSlot, to_zone: str, to_idx: int, reason: str, label: str) -> None:
        dst = next((s for s in board_slots[to_zone] if s.index == to_idx), None)
        actions.append(
            {
                "type": "move",
                "zone": src.zone,
                "index": src.index,
                "to_zone": to_zone,
                "to_index": to_idx,
                "reason": reason,
            }
        )
        if dst and not dst.empty:
            _set_slot(src.zone, src.index, dst)
        else:
            _set_slot(src.zone, src.index, None)
        _set_slot(to_zone, to_idx, src)
        moved_this_turn.add((to_zone, to_idx))
        if dst and not dst.empty:
            moved_this_turn.add((src.zone, src.index))
        _sync_empty_lists()
        reasons.append(label)

    def _free_slot_in_zone(target_zone: str) -> int | None:
        """当目标排已满而另一排有空位时, 把不该站目标排的角色挪去另一排腾出格子."""
        if len(actions) >= 9:
            return None
        other_zone = "back" if target_zone == "front" else "front"
        other_empty = empty_back if other_zone == "back" else empty_front
        if not other_empty:
            return None
        cands: list[tuple[tuple[int, int, int, int, int], UnitSlot]] = []
        for s in board_slots[target_zone]:
            if s.empty or s.is_item or not s.name or s.name == "认不出" or _is_fixed_unit(s.name):
                continue
            nat = _lookup_role_pos(s.name, s.role_pos)
            pref_z = _g1_zone(state, s.name, nat)
            # 绝不把纯前台角色赶去后台, 也不挪走 G1 明确要求站本排的核心角色
            if target_zone == "front" and nat == "前台":
                continue
            if target_zone == "front" and pref_z == "front":
                continue
            if target_zone == "back" and nat == "后台":
                continue
            if target_zone == "back" and pref_z == "back":
                continue
            if target_zone == "front":
                key = (0 if nat == "后台" else 1, 0 if pref_z == "back" else 1, _g1_prio(s.name), s.stars, s.index)
            else:
                key = (0 if nat == "前台" else 1, 0 if pref_z == "front" else 1, -_g1_prio(s.name), -s.stars, s.index)
            cands.append((key, s))
        if not cands:
            return None
        cands.sort(key=lambda item: item[0])
        victim = cands[0][1]
        dst_idx = other_empty[0]
        nat = _lookup_role_pos(victim.name, victim.role_pos)
        _emit_board_move(
            victim,
            other_zone,
            dst_idx,
            f"为匹配站位将{victim.zone}{victim.index}号「{victim.name}」({nat})挪到{other_zone}{dst_idx}号",
            f"挪位{victim.name}→{other_zone}{dst_idx}",
        )
        return victim.index

    def _sort_bench(c: UnitSlot) -> tuple[int, int, int, int]:
        return (-_unit_prio(state, c.name, board_slots["front"] + board_slots["back"]), -c.stars, -c.cost, c.index)

    def _deploy(c: UnitSlot, prefer: str, allow_swap: bool) -> bool:
        nonlocal deployed
        if c.name in deployed_names or c.name in _FAILED_DEPLOY_NAMES:
            return False
        if _herta_is_banned() and c.name == "大黑塔":
            return False
        nat = _lookup_role_pos(c.name, c.role_pos)
        # 仅当上场人数未满时才移入空位; 已满员必须走下面的换人分支(替换场上低优先级角色)
        if deployed < cap:
            target = prefer
            freed_idx: int | None = None
            if target == "front" and not empty_front:
                freed_idx = _free_slot_in_zone("front")
                if freed_idx is None:
                    target = "back" if empty_back else ""
            elif target == "back" and not empty_back:
                freed_idx = _free_slot_in_zone("back")
                if freed_idx is None:
                    target = "front" if empty_front else ""
            elif target == "前后台":
                target = "front" if empty_front else ("back" if empty_back else "")
            if target:
                idx = freed_idx if freed_idx is not None else (empty_front[0] if target == "front" else empty_back[0])
                actions.append(
                    {
                        "type": "move",
                        "zone": "bench",
                        "index": c.index,
                        "to_zone": target,
                        "to_index": idx,
                        "reason": f"G1 将备战席{c.index}号「{c.name}」({nat})移到{target}{idx}号",
                    }
                )
                _set_slot(target, idx, c)
                _sync_empty_lists()
                moved_bench_idxs.add(c.index)
                deployed += 1
                deployed_names.add(c.name)
                reasons.append(f"上场{c.name}({target})")
                return True
        if allow_swap and deployed >= cap:
            cur_board_units = board_slots["front"] + board_slots["back"]
            c_prio = _unit_prio(state, c.name, cur_board_units)
            on_board = [
                s for s in cur_board_units
                if not s.empty and not s.is_item and s.name and not _is_fixed_unit(s.name)
            ]
            board_sustain_now = [
                s for s in cur_board_units
                if not s.empty and not s.is_item and s.name and _norm_role_name(s.name) in _SUSTAIN_ROLES
            ]
            sole_sustain_name = (
                board_sustain_now[0].name
                if len(board_sustain_now) == 1
                and _norm_role_name(c.name) in _SUSTAIN_ROLES
                and _SUSTAIN_PRIO.get(_norm_role_name(c.name), 0)
                > _SUSTAIN_PRIO.get(_norm_role_name(board_sustain_now[0].name), 0)
                else ""
            )
            on_board.sort(
                key=lambda s: (
                    0 if (sole_sustain_name and s.name == sole_sustain_name) else 1,
                    0 if _unit_prio(state, s.name, cur_board_units) == 0 else 1,
                    _unit_prio(state, s.name, cur_board_units),
                    0 if (prefer == "前后台" or s.zone == prefer) else 1,
                    s.stars,
                    s.index,
                )
            )
            for victim in on_board:
                v_gear = gear_counts.get((victim.zone, victim.index), 0)
                c_gear = gear_counts.get((c.zone, c.index), 0)
                if victim.name == "认不出":
                    # 严禁用无装备/低装备卡换下穿有装备或站在连击地格(前台1号)的「认不出」主力
                    if v_gear > 0 and c_gear <= v_gear:
                        continue
                    if victim.zone == "front" and victim.index == 1 and "连击地格" in state.last_text:
                        continue
                if victim.name == "认不出" or _unit_prio(state, victim.name, cur_board_units) < c_prio:
                    actions.append(
                        {
                            "type": "move",
                            "zone": "bench",
                            "index": c.index,
                            "to_zone": victim.zone,
                            "to_index": victim.index,
                            "reason": f"G1 用「{c.name}」({nat})换下{victim.zone}{victim.index}号「{victim.name}」",
                        }
                    )
                    _set_slot(victim.zone, victim.index, c)
                    moved_bench_idxs.add(c.index)
                    deployed_names.discard(victim.name)
                    deployed_names.add(c.name)
                    reasons.append(f"换上{c.name}")
                    return True
        return False

    # 3.0 同名高星替换低星: 备战席出现比场上同名卡更高星的角色时, 直接拖到场上同名卡身上替换 (优先于挪人腾空位)
    if bench_chars and len(actions) <= 9:
        upgrade_cands = sorted(
            [
                b
                for b in bench_chars
                if b.index not in sold_bench_idxs
                and b.index not in moved_bench_idxs
                and b.name
                and b.name != "认不出"
                and not _is_fixed_unit(b.name)
            ],
            key=lambda b: (-b.stars, -_unit_prio(state, b.name, board_slots["front"] + board_slots["back"]), b.index),
        )
        upgraded_names: set[str] = set()
        for b in upgrade_cands:
            if len(actions) >= 10 or b.name in upgraded_names:
                continue
            same_on_board = [
                f
                for f in (board_slots["front"] + board_slots["back"])
                if not f.empty
                and not f.is_item
                and f.name == b.name
                and not _is_fixed_unit(f.name)
                and f.stars < b.stars
            ]
            if not same_on_board:
                continue
            same_on_board.sort(key=lambda f: (f.stars, f.index))
            target = same_on_board[0]
            actions.append(
                {
                    "type": "move",
                    "zone": "bench",
                    "index": b.index,
                    "to_zone": target.zone,
                    "to_index": target.index,
                    "reason": f"G1 用备战席{b.stars}星「{b.name}」替换{target.zone}{target.index}号{target.stars}星「{target.name}」",
                }
            )
            _set_slot(target.zone, target.index, b)
            moved_bench_idxs.add(b.index)
            moved_this_turn.add((target.zone, target.index))
            upgraded_names.add(b.name)
            reasons.append(f"升星换上{b.stars}星{b.name}")

    if deployed < cap and bench_chars:
        for c in sorted(bench_chars, key=_sort_bench):
            if deployed >= cap or len(actions) >= 10:
                break
            _deploy(c, _g1_zone(state, c.name, c.role_pos), allow_swap=False)
    swaps = 0
    if deployed >= cap and bench_chars and len(actions) <= 8:
        for c in sorted(bench_chars, key=_sort_bench):
            cur_board_units = board_slots["front"] + board_slots["back"]
            # 无永动机的昔涟优先级为 1: 缺人时可上场, 但满员不主动顶掉其他单位
            if _unit_prio(state, c.name, cur_board_units) < 25 or swaps >= 3 or len(actions) >= 10:
                break
            if _deploy(c, _g1_zone(state, c.name, c.role_pos), allow_swap=True):
                swaps += 1

    # 3.5 修正场上站错位置的角色: 优先救回站在后台的前台角色(避免不行动/技能失效), 再把后台角色挪回后台
    reposition_moves = 0
    max_reposition = 3
    if reposition_moves < max_reposition and len(actions) <= 9:
        misplaced_front = [
            s
            for s in board_slots["back"]
            if not s.empty
            and not s.is_item
            and s.name
            and s.name != "认不出"
            and not _is_fixed_unit(s.name)
            and (s.wrong_pos or _lookup_role_pos(s.name, s.role_pos) == "前台")
        ]
        misplaced_front.sort(key=lambda s: (-_g1_prio(s.name), -s.stars, -s.cost, s.index))
        for s in misplaced_front:
            if reposition_moves >= max_reposition or len(actions) >= 10:
                break
            if (s.zone, s.index) in moved_this_turn:
                continue
            # 1) 优先与前台的后台角色直接对调, 一步修好两个人
            swap_back_units = [
                f
                for f in board_slots["front"]
                if not f.empty
                and not f.is_item
                and f.name
                and f.name != "认不出"
                and not _is_fixed_unit(f.name)
                and (f.zone, f.index) not in moved_this_turn
                and _lookup_role_pos(f.name, f.role_pos) == "后台"
                and _g1_zone(state, f.name, f.role_pos) != "front"
            ]
            if swap_back_units:
                swap_back_units.sort(key=lambda f: (_g1_prio(f.name), f.stars, f.index))
                f = swap_back_units[0]
                _emit_board_move(
                    s,
                    "front",
                    f.index,
                    f"修正站错位置:将后台{s.index}号「{s.name}」(前台)与前台{f.index}号「{f.name}」(后台)对调",
                    f"换位{s.name}⇄{f.name}",
                )
                reposition_moves += 1
                continue
            # 2) 前台有空格就直接移过去
            if empty_front:
                dst_idx = empty_front[0]
                _emit_board_move(
                    s,
                    "front",
                    dst_idx,
                    f"修正站错位置:将后台{s.index}号「{s.name}」(前台)移到前台{dst_idx}号",
                    f"挪位{s.name}→front{dst_idx}",
                )
                reposition_moves += 1
                continue
            # 3) 前台满了就与前后台通用角色对调
            swap_flex_units = [
                f
                for f in board_slots["front"]
                if not f.empty
                and not f.is_item
                and f.name
                and f.name != "认不出"
                and not _is_fixed_unit(f.name)
                and (f.zone, f.index) not in moved_this_turn
                and _lookup_role_pos(f.name, f.role_pos) != "前台"
                and _g1_zone(state, f.name, f.role_pos) != "front"
            ]
            if swap_flex_units:
                swap_flex_units.sort(key=lambda f: (_g1_prio(f.name), f.stars, f.index))
                f = swap_flex_units[0]
                _emit_board_move(
                    s,
                    "front",
                    f.index,
                    f"修正站错位置:将后台{s.index}号「{s.name}」(前台)与前台{f.index}号「{f.name}」(前后台)对调",
                    f"换位{s.name}⇄{f.name}",
                )
                reposition_moves += 1

    if reposition_moves < max_reposition and empty_back and len(actions) <= 9:
        misplaced_back = [
            s
            for s in board_slots["front"]
            if not s.empty
            and not s.is_item
            and s.name
            and s.name != "认不出"
            and not _is_fixed_unit(s.name)
            and (s.zone, s.index) not in moved_this_turn
            and _lookup_role_pos(s.name, s.role_pos) == "后台"
            and _g1_zone(state, s.name, s.role_pos) == "back"
        ]
        misplaced_back.sort(key=lambda s: (_g1_prio(s.name), s.stars, s.index))
        for s in misplaced_back:
            if reposition_moves >= max_reposition or not empty_back or len(actions) >= 10:
                break
            dst_idx = empty_back[0]
            _emit_board_move(
                s,
                "back",
                dst_idx,
                f"优化站位:将前台{s.index}号「{s.name}」(后台)移到后台{dst_idx}号",
                f"挪位{s.name}→back{dst_idx}",
            )
            reposition_moves += 1

    # 3.6 主 C 那刻夏固定站前台 1 号位 (最左, 吃【连击地格】/优先吃拐与光环); 刻律德菈固定站后台 1 号位
    carry = next(
        (
            s
            for s in board_slots["front"]
            if not s.empty and not s.is_item and s.name == "那刻夏"
        ),
        None,
    )
    if carry and carry.index != 1 and len(actions) <= 10:
        slot1 = next((s for s in board_slots["front"] if s.index == 1), None)
        if slot1 is None or slot1.empty or not _is_fixed_unit(slot1.name):
            if slot1 and not slot1.empty:
                desc = f"主C归位:将前台{carry.index}号「那刻夏」与前台1号「{slot1.name}」对调"
                lbl = f"那刻夏⇄{slot1.name}"
            else:
                desc = f"主C归位:将前台{carry.index}号「那刻夏」移到前台1号"
                lbl = "那刻夏→front1"
            _emit_board_move(carry, "front", 1, desc, lbl)

    cerydra = next(
        (
            s
            for s in board_slots["back"] + board_slots["front"]
            if not s.empty and not s.is_item and s.name == "刻律德菈"
        ),
        None,
    )
    if cerydra and (cerydra.zone != "back" or cerydra.index != 1) and len(actions) <= 10:
        back1 = next((s for s in board_slots["back"] if s.index == 1), None)
        back1_safe_from_front = bool(
            back1
            and not back1.empty
            and back1.name != "认不出"
            and _lookup_role_pos(back1.name, back1.role_pos) != "后台"
        )
        can_swap_back1 = (
            back1 is None
            or back1.empty
            or (
                back1.name != "刻律德菈"
                and not _is_fixed_unit(back1.name)
                and (cerydra.zone == "back" or back1_safe_from_front)
            )
        )
        if can_swap_back1:
            if back1 and not back1.empty:
                desc = f"刻律德菈归位:将{cerydra.zone}{cerydra.index}号「刻律德菈」与后台1号「{back1.name}」对调"
                lbl = f"刻律德菈⇄{back1.name}"
            else:
                desc = f"刻律德菈归位:将{cerydra.zone}{cerydra.index}号「刻律德菈」移到后台1号"
                lbl = "刻律德菈→back1"
            _emit_board_move(cerydra, "back", 1, desc, lbl)

    # 3.7 清理备战席剩余的多余非攻略角色与已达星级目标的多余同名卡 (保持备战席空余并回收金币)
    if len(actions) <= 10:
        _sell_redundant_bench(3, deployed, deployed_names)

    # 3.8 精密拆装扳手拆装:
    # (a) 优先拆下备战席角色(尤其是备战席同名那刻夏)身上的装备, 集中到场上那刻夏
    # (b) 无扳手时若备战席那刻夏装备多于场上那刻夏, 对调让高装备那刻夏上场
    # (c) 备战席无装备时, 若场上那刻夏误穿了非专属装, 拆回装备栏等下一轮重新分配
    used_wrench = False
    # (0) 若场上已有「昔涟」且未穿「永动机」、背包里也没有「永动机」、但知更鸟等队友穿着「永动机」,
    # 则用无限拆装扳手拆下队友的「永动机」, 下一轮 4.4 自动装给昔涟 (同时 _cyrene_ready 已拉高昔涟优先级使其上场)
    cyrene_on_board = next(
        (s for s in (board_slots["front"] + board_slots["back"]) if not s.empty and s.name == "昔涟"),
        None,
    )
    bag_has_pm = any(name == "永动机" for _, name, kind in state.equipment if _is_adv_equip(name, kind))
    pm_holder: UnitSlot | None = None
    if (
        cyrene_on_board is not None
        and "永动机" not in state.equipped.get("昔涟", [])
        and not bag_has_pm
        and state.has_infinite_wrench
        and state.wrench_coord is not None
        and state.turns_in_episode <= 3
        and len(actions) <= 8
    ):
        pm_holders = [
            s
            for s in (board_slots["front"] + board_slots["back"])
            if not s.empty
            and not s.is_item
            and s.name
            and s.name != "昔涟"
            and s.coord is not None
            and "永动机" in state.equipped.get(s.name, [])
        ]
        if pm_holders:
            pm_holders.sort(key=lambda s: (0 if s.name == "知更鸟" else 1, s.index))
            pm_holder = pm_holders[0]
            wx, wy = state.wrench_coord
            hx, hy = pm_holder.coord  # type: ignore[misc]
            actions.append(
                {
                    "type": "drag",
                    "x": wx,
                    "y": wy,
                    "x2": hx,
                    "y2": hy,
                    "reason": f"将{pm_holder.zone}{pm_holder.index}号「{pm_holder.name}」身上的「永动机」拆下转给「昔涟」",
                }
            )
            state.equipped[pm_holder.name] = []
            used_wrench = True
            reasons.append(f"拆{pm_holder.name}的永动机给昔涟")

    bench_geared = [
        b
        for b in bench_chars
        if b.index not in sold_bench_idxs
        and b.index not in moved_bench_idxs
        and not b.is_item
        and b.coord is not None
        and b.name != "昔涟"  # 昔涟身上的「永动机」是核心装, 绝不拆给主C
        and gear_counts.get(("bench", b.index), 0) > 0
    ]
    bench_geared.sort(
        key=lambda b: (
            0 if b.name == "那刻夏" else 1,
            -gear_counts.get(("bench", b.index), 0),
            b.index,
        )
    )
    carry_on_board = next(
        (s for s in board_slots["front"] if not s.empty and s.name == "那刻夏"),
        None,
    )
    if (
        not used_wrench
        and state.has_infinite_wrench
        and state.wrench_coord is not None
        and bench_geared
        and state.turns_in_episode <= 3
        and len(actions) <= 8
    ):
        target_b = bench_geared[0]
        b_cnt = gear_counts.get(("bench", target_b.index), 0)
        wx, wy = state.wrench_coord
        bx, by = target_b.coord  # type: ignore[misc]
        actions.append(
            {
                "type": "drag",
                "x": wx,
                "y": wy,
                "x2": bx,
                "y2": by,
                "reason": f"检测到无限「精密拆装扳手」，拆下备战席{target_b.index}号「{target_b.name}」身上的 {b_cnt} 件装备集中给场上主C",
            }
        )
        if target_b.name == "那刻夏":
            state.equipped["那刻夏"] = []
        used_wrench = True
        reasons.append(f"拆备战席{target_b.name}装备")
    elif (
        not used_wrench
        and not state.has_infinite_wrench
        and carry_on_board is not None
        and bench_geared
        and len(actions) <= 9
    ):
        anaxa_bench = next((b for b in bench_geared if b.name == "那刻夏"), None)
        if anaxa_bench is not None:
            b_cnt = gear_counts.get(("bench", anaxa_bench.index), 0)
            f_cnt = gear_counts.get(("front", carry_on_board.index), 0)
            if b_cnt > f_cnt:
                actions.append(
                    {
                        "type": "move",
                        "zone": "bench",
                        "index": anaxa_bench.index,
                        "to_zone": carry_on_board.zone,
                        "to_index": carry_on_board.index,
                        "reason": f"无拆装扳手，备战席{anaxa_bench.index}号「那刻夏」装备({b_cnt})多于场上({f_cnt})，对调上场",
                    }
                )
                moved_bench_idxs.add(anaxa_bench.index)
                reasons.append("换上高装那刻夏")
    elif (
        not used_wrench
        and state.has_infinite_wrench
        and state.wrench_coord is not None
        and carry_on_board is not None
        and carry_on_board.coord is not None
        and (state.turns_in_episode == 1 or just_used_wrench)
        and len(actions) <= 8
    ):
        carry_eqs = state.equipped.get("那刻夏", [])
        allowed_carry = set(_G1_EQUIP_PREF["那刻夏"])
        if any(eq not in allowed_carry for eq in carry_eqs):
            wx, wy = state.wrench_coord
            cx, cy = carry_on_board.coord  # type: ignore[misc]
            actions.append(
                {
                    "type": "drag",
                    "x": wx,
                    "y": wy,
                    "x2": cx,
                    "y2": cy,
                    "reason": f"检测到无限「精密拆装扳手」，拆下「那刻夏」误穿的非专属装({carry_eqs})",
                }
            )
            state.equipped["那刻夏"] = []
            used_wrench = True
            reasons.append("扳手拆装")

    # 4. G1 装备合成: 只合核心装(梦境交织星徽/火力风暴潮/反螺旋舞步/永动机)或不抢散件的白名单装 (拆装当轮跳过合成/穿戴防编号重排)
    composed_prod: str | None = None
    has_idle_adv_gear = any(_is_adv_equip(name, kind) for _, name, kind in state.equipment)
    allow_gear_turn = state.turns_in_episode == 1 or just_used_wrench or (has_idle_adv_gear and state.turns_in_episode <= 4)
    valid_craftable = [t for t in state.craftable if t[2] not in _FAILED_COMPOSES]
    if not used_wrench and valid_craftable and allow_gear_turn and len(actions) <= 8:
        prod = _pick_g1_compose(state, valid_craftable, gear_counts)
        if prod:
            actions.append(
                {"type": "compose", "text": prod, "reason": f"G1 按配方规划合成「{prod}」(保护主C核心散件)"}
            )
            composed_prod = prod
            reasons.append(f"合成{prod}")

    # 4.5 专装专用: 禁止把辅助装(如电磁弹射器/胜利之旗)乱塞给那刻夏占槽; 火力风暴潮可叠加穿第 2 件
    # 若上轮 compose 提示「图标没认出」未确认成功, 本轮不盲目尝试穿戴该未确认产物
    adv_equips = [name for _, name, kind in state.equipment if _is_adv_equip(name, kind)]
    if composed_prod and composed_prod not in _UNCONFIRMED_COMPOSES:
        adv_equips.append(composed_prod)

    # 4.4 昔涟核心装「永动机」必给: 不受 allow_gear_turn 限制, 避免装备栏躺着永动机却裸奔上场
    cyrene_slot = next(
        (s for s in (board_slots["front"] + board_slots["back"]) if not s.empty and s.name == "昔涟"),
        None,
    )
    if cyrene_slot is None:
        obscured = _cyrene_slot_in_board(state)
        if obscured is not None:
            cyrene_slot = next((s for s in board_slots[obscured.zone] if s.index == obscured.index), None)
    if (
        cyrene_slot is not None
        and "永动机" in adv_equips
        and "永动机" not in state.equipped.get("昔涟", [])
        and gear_counts.get((cyrene_slot.zone, cyrene_slot.index), 0) < 3
        and (cyrene_slot.zone, cyrene_slot.index) not in _FULL_EQUIP_SLOTS
        and (cyrene_slot.zone, cyrene_slot.index, "永动机") not in _FAILED_EQUIP_ITEMS
        and len(actions) <= 10
    ):
        actions.append(
            {
                "type": "equip",
                "text": "永动机",
                "zone": cyrene_slot.zone,
                "index": cyrene_slot.index,
                "reason": f"G1 核心装必给: 给{cyrene_slot.zone}{cyrene_slot.index}号「昔涟」穿「永动机」",
            }
        )
        state.equipped.setdefault("昔涟", []).append("永动机")
        adv_equips.remove("永动机")
        reasons.append("昔涟穿永动机")

    def _slot_gear_count(hero: UnitSlot) -> int:
        have = state.equipped.get(hero.name, [])
        return max(len(have), gear_counts.get((hero.zone, hero.index), 0))

    if not used_wrench and adv_equips and allow_gear_turn and len(actions) <= 9:
        heroes = [
            s
            for s in (board_slots["front"] + board_slots["back"])
            if not s.empty and not s.is_item and s.name and s.name != "认不出"
        ]
        heroes.sort(
            key=lambda s: (
                -(_g1_prio(s.name) + (15 if s.name == "昔涟" and "永动机" in adv_equips else 0)),
                0 if s.zone == "front" else 1,
                -s.stars,
                s.index,
            )
        )
        equip_count = 0
        for hero in heroes:
            if equip_count >= 3 or len(actions) >= 11 or not adv_equips:
                break
            slot_key = (hero.zone, hero.index)
            have = list(state.equipped.get(hero.name, []))
            cur_cnt = _slot_gear_count(hero)
            if cur_cnt >= 3 or slot_key in _FULL_EQUIP_SLOTS:
                continue
            pref = _G1_EQUIP_PREF.get(hero.name, ())
            for p in pref:
                if (hero.zone, hero.index, p) in _FAILED_EQUIP_ITEMS:
                    continue
                while (
                    p in adv_equips
                    and equip_count < 3
                    and len(actions) < 11
                    and cur_cnt < 3
                    and (hero.zone, hero.index, p) not in _FAILED_EQUIP_ITEMS
                ):
                    if p in have and (
                        p not in _G1_STACKABLE_EQUIPS
                        or (p == "火力风暴潮" and hero.name != "那刻夏")
                    ):
                        break
                    actions.append(
                        {
                            "type": "equip",
                            "text": p,
                            "zone": hero.zone,
                            "index": hero.index,
                            "reason": f"G1 专装穿戴: 给{hero.zone}{hero.index}号「{hero.name}」穿「{p}」",
                        }
                    )
                    state.equipped.setdefault(hero.name, []).append(p)
                    have.append(p)
                    cur_cnt += 1
                    adv_equips.remove(p)
                    equip_count += 1
                    reasons.append(f"穿{p}")
                    if p not in _G1_STACKABLE_EQUIPS or hero.name != "那刻夏":
                        break
                if hero.name != "那刻夏" and any(a["type"] == "equip" and a["zone"] == hero.zone and a["index"] == hero.index for a in actions):
                    break

        # 4.6 溢出进阶装备兜底分配: 主C已满装或位面3/终局时, 把背包里任何闲置进阶装(含斩首行动/武器大师·特权等)分给非满装角色, 绝不烂在背包
        carry_is_full = any(
            (s.zone, s.index) in _FULL_EQUIP_SLOTS or _slot_gear_count(s) >= 3
            for s in board_slots["front"]
            if not s.empty and s.name == "那刻夏"
        )
        urgent_gear_dump = bool(state.node and (state.node.startswith("3-") or state.node == "3-7")) or ("本局最后一个节点" in state.last_text)
        if (carry_is_full or urgent_gear_dump) and adv_equips and equip_count < 3 and len(actions) < 11:
            overflow_pref = ("火力风暴潮", "反螺旋舞步", "高周波电锯", "冷笑话引擎")
            overflow_equips = list(overflow_pref) + [
                eq for eq in adv_equips
                if eq not in overflow_pref and eq not in _OVERFLOW_EXCLUDED_NAMES and _is_adv_equip(eq, "")
            ]
            secondary_heroes = [
                h for h in heroes
                if h.name != "那刻夏"
                and (h.zone, h.index) not in _FULL_EQUIP_SLOTS
                and _slot_gear_count(h) < 3
            ]
            secondary_heroes.sort(
                key=lambda s: (
                    0 if s.name in ("千冶•刃", "知更鸟", "昔涟") else 1,
                    0 if s.zone == "front" else 1,
                    -_g1_prio(s.name),
                    -s.stars,
                    s.index,
                )
            )
            seen_overflow: set[str] = set()
            for p in overflow_equips:
                if p in seen_overflow or p not in adv_equips or equip_count >= 3 or len(actions) >= 11:
                    continue
                seen_overflow.add(p)
                for h in secondary_heroes:
                    if (h.zone, h.index) in _FULL_EQUIP_SLOTS or (h.zone, h.index, p) in _FAILED_EQUIP_ITEMS:
                        continue
                    if p == "火力风暴潮" and h.name == "花火":
                        continue
                    have = state.equipped.get(h.name, [])
                    if _slot_gear_count(h) >= 3:
                        continue
                    if p in have:
                        continue
                    actions.append(
                        {
                            "type": "equip",
                            "text": p,
                            "zone": h.zone,
                            "index": h.index,
                            "reason": f"G1 溢出装复用: 主C已满装或终局阶段，给{h.zone}{h.index}号「{h.name}」穿「{p}」",
                        }
                    )
                    state.equipped.setdefault(h.name, []).append(p)
                    adv_equips.remove(p)
                    equip_count += 1
                    reasons.append(f"{h.name}穿{p}(溢出)")
                    break

    # 5. 经济策略:
    # - 场上有空位(deployed < cap)或刚买人补人口时, 禁止继续买经验扩空位
    # - 还没有主 C「那刻夏」时, 最多慢拉到 5 级(保留 1 费高概率), 绝不低血猛冲 6/7/8 级
    # - 主C未 2 星且血量<=60, 或 HP<=30 且核心未齐时, 冻结买经验、把金币留给 D 牌稳血
    # - 有主 C 且血量健康(>40)时卡 50 金币吃满利息, 溢出金币拉人口到 9 级
    all_cur_units = board_slots["front"] + board_slots["back"] + [
        b for b in bench_chars if b.index not in sold_bench_idxs
    ]
    has_carry = any(not s.empty and s.name == "那刻夏" for s in all_cur_units) or ("那刻夏" in bought_names)
    has_carry_2 = any(not s.empty and s.name == "那刻夏" and s.stars >= 2 for s in all_cur_units)
    carry_2_ready = has_carry_2 or _g1_copies(state, "那刻夏", bought_names) >= 3
    core_2_ready = all(_g1_has_star(state, n, 2) for n in ("那刻夏", "刻律德菈", "花火"))
    is_final_node = ("本局最后一个节点" in state.last_text) or (state.node == "3-7")
    in_plane3 = bool(state.node and state.node.startswith("3-"))
    can_buy_exp = (not is_reward) and (not is_final_node) and state.level < 9 and deployed >= cap and (not bought_for_body) and len(actions) <= 9
    if not has_carry and (state.level >= 5 or state.hp <= 40):
        can_buy_exp = False
    if (not carry_2_ready and state.hp <= 60) or (state.hp <= 30 and not core_2_ready):
        can_buy_exp = False
    # 第三位面还有 G1 核心未升 2 星时, 优先 D 牌补星, 不再花钱买经验
    if in_plane3 and any(
        not _g1_has_star(state, n, 2) for n in ("那刻夏", "刻律德菈", "花火", "知更鸟", "星期日", "大丽花")
    ):
        can_buy_exp = False
    did_buy_exp = False
    leveled_up_now = False
    if can_buy_exp:
        exp_need = (state.exp_max - state.exp_cur) if (state.exp_max > state.exp_cur) else 0
        press_need = (exp_need + 3) // 4 if exp_need > 0 else 20
        exp_keep = 50
        exp_times = 0
        exp_tag = "留50"
        if state.hp <= 40 and carry_2_ready and gold >= 14:
            if exp_need > 0 and (gold - 50) // 4 >= press_need:
                exp_keep = 50
                exp_times = min(20, press_need)
                exp_tag = "留50"
            elif exp_need > 0 and (gold - (10 if state.hp <= 25 else 20)) >= press_need * 4:
                # 低血仅在当前金币能直接升级时才买经验, 绝不把保命钱砸成半截经验
                exp_keep = 10 if state.hp <= 25 else 20
                exp_times = min(20, press_need)
                exp_tag = "低血直升"
        elif gold >= 54:
            exp_keep = 50
            exp_times = min(20, press_need, (gold - 50) // 4)
            exp_tag = "留50"

        if exp_times >= 1:
            actions.append(
                {
                    "type": "buy_exp",
                    "times": exp_times,
                    "keep_gold": exp_keep,
                    "reason": f"拉人口({exp_tag})，保底 {exp_keep} 金币买 {exp_times} 次经验",
                }
            )
            gold -= exp_times * 4
            did_buy_exp = True
            if exp_need > 0 and exp_times * 4 >= exp_need:
                leveled_up_now = True
            reasons.append(f"买经验×{exp_times}({exp_tag})")

    # 5.5 D 牌补主 C / 遭遇关生存位 / 目标阵容:
    # (s) 已在遭遇节点且场上+备战席均无生存位时, 优先 D 牌找一名生存位
    # (a) 还没有「那刻夏」时, 不等 9 级, 立即在当前等级(保 1 费高概率)D 牌找那刻夏
    # (b) 有 1 星那刻夏但未 2 星且血量<=60 时, 留在低等级 D 牌升 2 星稳血
    # (c) HP<=30 且核心未齐时, 全部金币 D 牌补 2 星, 不再攒利息/拉级
    # (d) 9 级后 D 牌补齐 G1 高优先级目标阵容 (全员 2 星且富余金币时追核心 3 星)
    did_roll = False
    has_sustain_anywhere = _has_sustain(all_cur_units) or any(
        _norm_role_name(n) in _SUSTAIN_ROLES for n in bought_names
    )
    rolled_times = _ROLL_COUNTS.get(state.node, 0) if state.node else 0
    want_roll_sustain = (
        (enc_now or boss_now or state.hp <= 50)
        and (not has_sustain_anywhere)
        and (not bought_sustain)
        and (not is_reward)
    )
    want_roll_carry = (not has_carry) and state.level >= 3 and (not is_reward)
    want_roll_carry_2 = (
        has_carry and (not carry_2_ready) and state.hp <= 60 and state.level <= 6 and (not is_reward)
    )
    want_roll_stabilize = (
        (not is_reward)
        and state.level >= 4
        and (
            (has_carry and (not has_carry_2) and state.hp <= 40)
            or (state.hp <= 30 and not core_2_ready)
        )
    )
    want_roll_late = (state.level >= 9 or (in_plane3 and state.level >= 8)) and (not is_reward)
    if want_roll_sustain:
        roll_keep = 0 if state.hp <= 30 else (20 if state.hp <= 55 else 30)
    elif want_roll_carry or want_roll_carry_2 or want_roll_stabilize:
        roll_keep = 0 if state.hp <= 35 else (20 if state.hp <= 60 else 50)
    else:
        roll_keep = 0 if (state.hp <= 60 or is_final_node) else 20 if in_plane3 else 50
    # cwagent 的 _roll_brakes 常在第一刷后就交还控制权, 允许同一节点多次续刷直至补星或耗尽预算
    is_urgent_roll = want_roll_carry or want_roll_carry_2 or want_roll_stabilize or want_roll_late
    max_roll_turns = 5 if is_urgent_roll else 1
    if (
        (want_roll_sustain or is_urgent_roll)
        and rolled_times < max_roll_turns
        and not did_buy_exp
        and not used_wrench
        and not bought_for_body
        and not bought_sustain
        and state.turns_in_episode <= (9 if is_urgent_roll else 3)
        and gold >= roll_keep + 6
        and len(actions) <= 10
    ):
        if want_roll_sustain:
            sustain_pool = (
                ("白露", "符玄", "灵砂", "娜塔莎", "真珠", "罗刹")
                if state.level <= 5
                else ("白露", "风堇", "符玄", "藿藿", "罗刹", "砂金")
            )
            missing = [{"name": n, "stars": 1} for n in sustain_pool]
            roll_label = "遭遇关D牌补生存位"
        elif want_roll_carry:
            missing = [{"name": "那刻夏", "stars": 1}]
            roll_label = "找主C那刻夏"
        elif want_roll_carry_2:
            missing = [{"name": "那刻夏", "stars": 2}]
            roll_label = "主C升2星稳血"
        elif want_roll_stabilize:
            missing = [
                {"name": n, "stars": cfg["star"]}
                for n, cfg in _G1_TARGETS.items()
                if cfg["prio"] >= 85 and not _g1_has_star(state, n, cfg["star"])
            ]
            roll_label = "低血D牌补核心"
        else:
            missing = [
                {"name": n, "stars": cfg["star"]}
                for n, cfg in _G1_TARGETS.items()
                if cfg["prio"] >= 60 and not _g1_has_star(state, n, cfg["star"])
            ]
            # 全员 2 星且终局/低血/手握富余金币时, 追核心 3 星以免 60+ 金币烂在手里出局
            if not missing and (is_final_node or state.hp <= 40 or gold >= roll_keep + 20):
                missing = [
                    {"name": n, "stars": 3}
                    for n in ("那刻夏", "刻律德菈", "花火", "知更鸟", "星期日", "昔涟")
                    if not _g1_has_star(state, n, 3)
                ]
            roll_label = "位面3D牌" if (in_plane3 and state.level < 9) else "9级D牌"
        if missing:
            max_ref = min(10 if want_roll_sustain else 25, max(4, (gold - roll_keep) // 2))
            if state.node:
                _ROLL_COUNTS[state.node] = rolled_times + 1
            until = "all" if (want_roll_late or want_roll_stabilize or want_roll_carry_2) else "any"
            roll_act = {
                "type": "roll",
                "targets": missing[:6],
                "keep_gold": roll_keep,
                "max_refresh": max_ref,
                "until": until,
                "stop_min_cost": 0,
                "reason": f"G1 {roll_label}(保底{roll_keep}金，最多刷{max_ref}次)",
            }
            if not actions:
                return {
                    "analysis": f"G1 {roll_label}(留{roll_keep}金，最多刷{max_ref}次)，目标 {'、'.join(m['name'] for m in missing[:5])}。",
                    "actions": [roll_act],
                    "summary": f"G1 {roll_label}。",
                }
            actions.append(roll_act)
            did_roll = True
            reasons.append(f"{roll_label}(留{roll_keep})")

    # 6. 若仍有空位可上人/刚买卡补人口/刚买生存位待上场/刚升到9级/刚D完牌/刚拆装, 先不出战等下一轮部署或重穿装备; 否则出战
    bench_left = [c for c in bench_chars if c.index not in sold_bench_idxs and c.index not in moved_bench_idxs]
    has_deployable = deployed < cap and any(c.name not in deployed_names for c in bench_left)
    if (
        (not bought_for_body or deployed >= cap)
        and not bought_sustain
        and not has_deployable
        and not leveled_up_now
        and not did_roll
        and not used_wrench
    ):
        actions.append({"type": "ready", "reason": "G1 备战调整完毕，出战"})

    reason_str = "、".join(reasons) if reasons else "无需额外调整，直接出战"
    return {
        "analysis": f"G1 规则模式备战 ({state.node} {state.node_kind})：金币{state.gold}、等级{state.level}、上场{state.deployed}/{state.cap}。{reason_str}。",
        "actions": actions[:12],
        "summary": f"{state.node} G1 规则决策：{reason_str}。",
    }


def _validate_act(state: GameState, args: dict[str, Any]) -> dict[str, Any]:
    """严格对齐 cwagent act 协议校验: mark 仅首项、坐标限 [0,1]、非 prepare 禁发 prepare-only 动作、summary 限长 200."""
    actions = list(args.get("actions") or [])
    if not actions:
        fallback = {"type": "ready", "reason": "空动作兜底出战"} if state.screen == "prepare" else {"type": "wait", "seconds": 0.5, "reason": "空动作兜底等待"}
        actions = [fallback]
    cleaned: list[dict[str, Any]] = []
    for idx, raw_a in enumerate(actions[:12]):
        if not isinstance(raw_a, dict):
            continue
        a = dict(raw_a)
        atype = str(a.get("type") or "")
        if state.screen != "prepare" and atype in _PREPARE_ONLY_ACTIONS:
            _log(f"WARN validate_act dropped prepare-only action {atype} on screen={state.screen}")
            continue
        if atype in _LOOK_ACTIONS and len(actions) > 1:
            cleaned = [a]
            break
        if idx > 0 and "mark" in a:
            _log(f"WARN validate_act stripped trailing mark on action[{idx}]={atype}")
            a.pop("mark", None)
            if atype in ("click", "inspect") and ("x" not in a or "y" not in a):
                continue
        for coord_key in ("x", "y", "x2", "y2"):
            if coord_key in a and isinstance(a[coord_key], (int, float)):
                a[coord_key] = round(max(0.0, min(1.0, float(a[coord_key]))), 4)
        cleaned.append(a)
    if not cleaned:
        cleaned = [{"type": "pause", "reason": f"协议校验后无可用动作(screen={state.screen})"}]
    out = dict(args)
    out["actions"] = cleaned
    if isinstance(out.get("summary"), str) and len(out["summary"]) > 200:
        out["summary"] = out["summary"][:200]
    return out


def decide(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> tuple[str, dict[str, Any]]:
    # 1. 连通性测试 (report_status)
    tool_names = {
        (t.get("function") or {}).get("name") or t.get("name")
        for t in (tools or [])
    }
    if "report_status" in tool_names:
        digits = "000000"
        for m in messages:
            c = m.get("content")
            if isinstance(c, list):
                for part in c:
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        digits = _read_digits_from_data_url((part.get("image_url") or {}).get("url", ""))
        return "report_status", {"status": "ok", "digits": digits, "note": "纯规则引擎 Mock Server"}

    # 2. 正常对局决策 (act) — 全局决策锁确保 ThreadingHTTPServer 并发安全
    with _DECIDE_LOCK:
        return _decide_locked(messages)


def _decide_locked(messages: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    global _TQ_PENDING_RESELECT, _TQ_LAST_RUN_ID, _BOARD_CACHE_NODE, _LAST_SCREEN, _SPOTLIGHT_REFRESH_USED
    global _ACTIVE_WIN_RATE_FIRST, _SCREEN_STREAK_KEY, _SCREEN_STREAK_COUNT, _SUPPLY_CONFIRM_STREAK
    first_msg = messages[0].get("content") if messages else ""
    run_id = ""
    if isinstance(first_msg, str):
        m_rid = re.search(r"-\s*\[开局\s*([^\]]+)\]", first_msg)
        if m_rid:
            run_id = m_rid.group(1).strip()
    if isinstance(first_msg, str) and "- [开局 " in first_msg:
        if run_id != _TQ_LAST_RUN_ID:
            _MARKS_CACHE.clear()
            _ENTRY_CACHE.clear()
            _BOX_CACHE.clear()
            _BOARD_CACHE.clear()
            _BOARD_CACHE_NODE = ""
            _FAILED_DEPLOY_NAMES.clear()
            _FAILED_COMPOSES.clear()
            _UNCONFIRMED_COMPOSES.clear()
            _RAIL_OPENED_NODES.clear()
            _ROLL_COUNTS.clear()
            _ENCOUNTER_NODES.clear()
            _FULL_EQUIP_SLOTS.clear()
            _FAILED_EQUIP_ITEMS.clear()
            _RAIL_CLICKED_LABELS.clear()
            _CHOICE_SELECTED.clear()
            _GENERIC_TRIED_MARKS.clear()
            _SUPPLY_GROUPS_CACHE.clear()
            _SUPPLY_TRIED_LABELS.clear()
            _BOUGHT_DOT_ROLES.clear()
            _SOLD_RAIL_ROLES.clear()
            _SPOTLIGHT_REFRESH_USED = 0
            _SCREEN_STREAK_KEY = ""
            _SCREEN_STREAK_COUNT = 0
            _SUPPLY_CONFIRM_STREAK = 0
            _LAST_SCREEN = ""
            _TQ_PENDING_RESELECT = False
            _TQ_SP_CHECKED_NODES.clear()
            _TQ_LAST_RUN_ID = run_id
    state = parse_conversation(messages)
    # 优先保胜率开关: 最高职级 / A5+ / 低血 / 位面 3 时自动抑制非收益型临时任务干预
    _ACTIVE_WIN_RATE_FIRST = bool(
        (state.rank_group is not None and state.rank_group >= 5)
        or state.difficulty == "最高职级"
        or state.hp <= 45
        or (state.node and state.node.startswith("3-"))
    )
    # 解析当前位面节点序列中的遭遇节点(如「2-5 遭遇节点」)
    for m in messages:
        if m.get("role") != "user":
            continue
        mc = m.get("content")
        m_txt = (
            "\n".join(p.get("text", "") for p in mc if isinstance(p, dict) and p.get("type") == "text")
            if isinstance(mc, list)
            else str(mc or "")
        )
        for m_enc in re.finditer(r"(\d+-\d+)\s*遭遇节点", m_txt):
            _ENCOUNTER_NODES.add(m_enc.group(1))
    if state.screen != _LAST_SCREEN:
        if _LAST_SCREEN == "rail_shop":
            _RAIL_CLICKED_LABELS.clear()
        if _LAST_SCREEN == "supply":
            _SUPPLY_GROUPS_CACHE.clear()
            _SUPPLY_TRIED_LABELS.clear()
            _CHOICE_SELECTED.pop("supply", None)
            _SUPPLY_CONFIRM_STREAK = 0
        if _LAST_SCREEN in ("environment_choice", "strategy_choice"):
            _CHOICE_SELECTED.pop(_LAST_SCREEN, None)
        if _LAST_SCREEN == "spotlight_choice":
            _SPOTLIGHT_REFRESH_USED = 0
        if _LAST_SCREEN == "other":
            _GENERIC_TRIED_MARKS.clear()
        _SCREEN_STREAK_KEY = ""
        _SCREEN_STREAK_COUNT = 0
        _LAST_SCREEN = state.screen
    if not run_id:
        run_id = _TQ_LAST_RUN_ID or "cur"
    try:
        _tq_track_progress(messages, state, run_id)
    except Exception as e:
        _log(f"WARN temp_quest track failed: {e}")
    if state.box_options:
        _BOX_CACHE.clear()
        _BOX_CACHE.update(state.box_options)
    # 从执行结果里精准失效已消耗/无效的装备箱、失败合成配方与满装/失败穿戴槽位
    for m in messages:
        if m.get("role") != "tool":
            continue
        c = m.get("content")
        t_txt = (
            "\n".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            if isinstance(c, list)
            else str(c or "")
        )
        for m_take in re.finditer(r"从备战席(\d+)号的道具里拿.+?:(?:拿到 |.*?(?:不是可开启的道具|是空的))", t_txt):
            _BOX_CACHE.pop(int(m_take.group(1)), None)
        for m_dot in re.finditer(r"买到\s+([^×\s,;；、]+)×\d+", t_txt):
            dn = _norm_role_name(m_dot.group(1).strip())
            if dn in _DOT_ROLE_BASE_MAP:
                _BOUGHT_DOT_ROLES.add(dn)
        for m_fail in re.finditer(r"合成「([^」]+)」.*?没有出现合成确认", t_txt):
            _FAILED_COMPOSES.add(m_fail.group(1).strip())
        _UNCONFIRMED_COMPOSES.clear()
        for m_unc in re.finditer(r"合成「([^」]+)」.*?图标没认出", t_txt):
            _UNCONFIRMED_COMPOSES.add(m_unc.group(1).strip())
        for m_clr in re.finditer(r"拖到\s+(前台|后台|备战席)(\d+)号\s+([^\s;；]+);程序记的这名角色的装备已清掉", t_txt):
            cz = _ZONE_CN_TO_EN.get(m_clr.group(1), "")
            ci = int(m_clr.group(2))
            if cz:
                _FULL_EQUIP_SLOTS.pop((cz, ci), None)
                _FAILED_EQUIP_ITEMS.difference_update({k for k in _FAILED_EQUIP_ITEMS if k[0] == cz and k[1] == ci})
        for m_eqf in re.finditer(
            r"装备「([^」]+)」→\s*(前台|后台|备战席)(\d+)号(?:\([^)]*\))?:\s*装备栏没有变化,可能没装上([^\n]*)",
            t_txt,
        ):
            eq_item = m_eqf.group(1).strip()
            ez = _ZONE_CN_TO_EN.get(m_eqf.group(2), "")
            ei = int(m_eqf.group(3))
            tail = m_eqf.group(4) or ""
            if ez:
                _FAILED_EQUIP_ITEMS.add((ez, ei, eq_item))
                if "满了" in tail:
                    _FULL_EQUIP_SLOTS[(ez, ei)] = "*"
    if state.screen == "prepare":
        if state.node and state.node != _BOARD_CACHE_NODE:
            _BOARD_CACHE.clear()
            _FAILED_DEPLOY_NAMES.clear()
            _BOARD_CACHE_NODE = state.node
        touched_slots = _touched_board_slots(state.exec_errors)
        allow_recent = state.turns_in_episode <= 2
        if state.board["front"] or state.board["back"]:
            raw_front = list(state.board["front"])
            raw_back = list(state.board["back"])
            fallback_front = _BOARD_CACHE.get("front") or state.prev_board.get("front", [])
            fallback_back = _BOARD_CACHE.get("back") or state.prev_board.get("back", [])
            restored_front = _restore_unknown_board_slots(
                "front",
                raw_front,
                raw_back,
                fallback_front,
                state.recent_front_names,
                touched_slots,
                allow_recent=allow_recent,
                spotlight_owner=state.spotlight_owner,
            )
            restored_back = _restore_unknown_board_slots(
                "back",
                raw_back,
                restored_front,
                fallback_back,
                state.recent_back_names,
                touched_slots,
                allow_recent=allow_recent,
            )
            state.board["front"] = restored_front
            state.board["back"] = restored_back
            # 绑定满装槽位对应的角色名; 若已换成其他已知角色, 自动解除满装标记
            for u in restored_front + restored_back:
                sk = (u.zone, u.index)
                if sk not in _FULL_EQUIP_SLOTS:
                    continue
                if u.empty:
                    _FULL_EQUIP_SLOTS.pop(sk, None)
                    _FAILED_EQUIP_ITEMS.difference_update({k for k in _FAILED_EQUIP_ITEMS if k[0] == u.zone and k[1] == u.index})
                elif u.name and u.name != "认不出":
                    prev_owner = _FULL_EQUIP_SLOTS[sk]
                    if prev_owner == "*":
                        _FULL_EQUIP_SLOTS[sk] = u.name
                    elif prev_owner != u.name:
                        _FULL_EQUIP_SLOTS.pop(sk, None)
                        _FAILED_EQUIP_ITEMS.difference_update({k for k in _FAILED_EQUIP_ITEMS if k[0] == u.zone and k[1] == u.index})
            if restored_front:
                _BOARD_CACHE["front"] = list(restored_front)
            if restored_back:
                _BOARD_CACHE["back"] = list(restored_back)
    if state.screen == "prepare" and state.board["bench"]:
        _BOARD_CACHE["bench"] = list(state.board["bench"])
        # 同步清理已经变成空位或角色的缓存箱子编号
        item_idxs = {s.index for s in state.board["bench"] if not s.empty and s.is_item}
        for cached_idx in list(_BOX_CACHE.keys()):
            if cached_idx not in item_idxs:
                _BOX_CACHE.pop(cached_idx, None)
    elif state.screen == "prepare" and not state.board["bench"] and "bench" in _BOARD_CACHE:
        state.board["bench"] = list(_BOARD_CACHE["bench"])
    if state.screen == "prepare":
        state.box_options = dict(_BOX_CACHE)
    if state.marks:
        _MARKS_CACHE[state.screen] = dict(state.marks)
    elif state.screen in _MARKS_CACHE:
        state.marks = dict(_MARKS_CACHE[state.screen])
    if state.entry_descs:
        _ENTRY_CACHE[state.screen] = dict(state.entry_descs)
    elif state.screen in _ENTRY_CACHE:
        state.entry_descs = dict(_ENTRY_CACHE[state.screen])
    if state.screen == "prepare":
        args = _decide_prepare(state)
    else:
        args = _decide_choice(state)
    return "act", _validate_act(state, args)


class RuleHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path.rstrip("/") in ("/health", "/v1/health"):
            self._send_json(200, {"status": "ok"})
            return
        if self.path.rstrip("/") in ("/temp_quests", "/v1/temp_quests"):
            self._send_json(200, _tq_load())
            return
        if self.path.rstrip("/") in ("/v1/models", "/models"):
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": "cw-rule-bot",
                            "object": "model",
                            "created": int(time.time()),
                            "owned_by": "local-rule",
                        }
                    ],
                },
            )
            return
        self._send_json(404, {"error": {"message": f"Unknown GET {self.path}"}})

    def do_POST(self) -> None:
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._send_json(404, {"error": {"message": f"Unknown POST {self.path}"}})
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        messages = body.get("messages") or []
        tools = body.get("tools") or []
        model = body.get("model") or "cw-rule-bot"
        stream = bool(body.get("stream", False))

        t0 = time.perf_counter()
        try:
            tool_name, tool_args = decide(messages, tools)
        except Exception as e:
            _log(f"ERROR decide {type(e).__name__}: {e}")
            raise
        elapsed_ms = (time.perf_counter() - t0) * 1000
        args_str = json.dumps(tool_args, ensure_ascii=False)
        if tool_name != "report_status":
            _log(f"{elapsed_ms:.0f}ms stream={int(stream)} -> {tool_name} {args_str[:400]}")
        call_id = f"call_{uuid.uuid4().hex[:12]}"
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        now = int(time.time())

        if not stream:
            self._send_json(
                200,
                {
                    "id": cid,
                    "object": "chat.completion",
                    "created": now,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": call_id,
                                        "type": "function",
                                        "function": {"name": tool_name, "arguments": args_str},
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
                },
            )
            return

        # OpenAI SSE 流式响应 (hsr-cw-agent 对局中默认走流式)
        chunks = [
            {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": now,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": call_id,
                                    "type": "function",
                                    "function": {"name": tool_name, "arguments": args_str},
                                }
                            ],
                        },
                        "finish_reason": None,
                    }
                ],
            },
            {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": now,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
            },
        ]
        sse_bytes = (
            "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks)
            + "data: [DONE]\n\n"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(sse_bytes)))
        self.end_headers()
        self.wfile.write(sse_bytes)


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18202
    srv = ThreadingHTTPServer(("0.0.0.0", port), RuleHandler)
    print(f"hsr-cw-agent pure-rule server listening on http://0.0.0.0:{port}/v1 (model: cw-rule-bot)", flush=True)
    _log(f"START listening on http://0.0.0.0:{port}/v1")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
