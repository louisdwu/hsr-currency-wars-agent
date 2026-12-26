"""三星翡翠速刷策略相关的官方游戏常量与知识库校验。

所有角色名、羁绊、光环、投资策略文案均与官方 knowledge.sqlite 核对。
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

# 核心角色
WATER_BIRD = "知更鸟•晴歌"   # 2 费，千星商会 / 召唤 / 能量（不是同谐鸟「知更鸟」）
HARMONY_BIRD = "知更鸟"     # 2 费，少女乐队 / 追击（严禁混淆）
JADE = "翡翠"               # 5 费，千星商会 / 群攻 / 黑市主理人
AHA = "星神★阿哈"           # 4 / 5 / 7 费，欢愉 / 幻乐之主

# 核心投资策略（采购专员）
SPECIALIST_PRISMATIC = "采购专员•彩"  # 每 5 次刷新，5 张卡同费（备战席最左费用）
SPECIALIST_GOLD = "采购专员•金"       # 每 7 次刷新，5 张卡同费（备战席最左费用）

# 核心主角光环（水鸟）
SOCIAL_SPOTLIGHTS = ("社交达人", "社交大师")  # 每 2 次刷新必出 1 个与该角色任一羁绊相同的其他角色

# 过渡与保命推荐（官方名）
TRANSITION_PREFERRED = (
    "那刻夏",
    "托帕&账账",
    "真珠",
    "火花",
    "姬子",
    "瓦尔特",
    "三月七",
    "丹恒",
)
SUSTAIN_ROLES = frozenset((
    "白露",
    "风堇",
    "符玄",
    "藿藿",
    "灵砂",
    "真珠",
    "娜塔莎",
    "罗刹",
    "砂金",
    "丹恒•腾荒",
))

# 6 千星商会成员（凑 3 星激活千星等级；1 级 1 次刷 1 经验，6 级商店随机 2/3/4 星 1 星价）
ASTROPOLIS_ROLES: dict[str, int] = {
    "托帕&账账": 1,
    "真珠": 1,
    "知更鸟•晴歌": 2,
    "爻光": 3,
    "砂金•戏浪": 4,
    "翡翠": 5,
}

# 欢愉羁绊成员（凑 3 个三星欢愉角色助阿哈升格 7 费）
ELATION_ROLES: dict[str, int] = {
    "火花": 1,
    "花火": 2,
    "爻光": 3,
    "银狼LV.999": 3,
    "砂金•戏浪": 4,
}
ELATION_UPGRADE_PRIORITY = ("火花", "花火", "银狼LV.999", "爻光", "砂金•戏浪")

# 5 费角色表（用于识别备战席最左锚点；含隐藏「丹恒•腾荒」）
FIVE_COST_ROLES: dict[str, tuple[str, ...]] = {
    "翡翠": ("千星商会", "群攻", "黑市主理人"),
    "帕姆王": ("开拓银轨",),
    "星神★阿哈": ("欢愉", "幻乐之主"),
    "不死途": ("幻月游戏", "追击", "巡海游侠"),
    "丹恒•腾荒": ("双龙吟",),
    "白厄": ("黄金大饭店", "盗火行者"),
    "阿格莱雅": ("奇兽花园", "连击"),
    "雪衣": ("仙舟舰队", "击破"),
    "丹恒•饮月": ("开拓银轨", "云上五骁", "双龙吟"),
    "克拉拉": ("星间旅人", "反击", "机心巧匠"),
    "卡芙卡": ("星核猎手", "持续伤害"),
}

WATER_BIRD_TRAITS = frozenset(("千星商会", "召唤", "能量"))

# 经济 / 保命 / 战力类投资策略关键词（按阶段打分）
ECONOMY_KEYWORDS = (
    "采购专员",
    "利息上调",
    "本金充裕",
    "本金收益",
    "长线利好",
    "伟大征服",
    "返利",
    "被动收入",
    "金币大使",
    "环保大使",
    "叽米",
    "藏一手",
    "刷刷刷",
    "经济",
    "金币",
    "免费刷新",
    "完美投影仪",
    "星徽",
    "财富宝钻",
)
SURVIVE_KEYWORDS = (
    "小队生命",
    "回复",
    "恢复",
    "治疗",
    "护盾",
    "伤害减免",
    "减伤",
    "防御",
    "保险",
    "生命值",
    "战力",
    "伤害提高",
    "攻击力",
    "速度",
    "暴击",
)
AVOID_KEYWORDS = (
    "无法合成",
    "只有3个备战",
    "节省工位",
    "献祭",
    "自伤",
    "长线空头",
    "钻石商人",
    "奋斗协议",
)

# 关键道具 / 装备名
ITEM_PERFECT_PROJECTOR = "完美投影仪"
ITEM_FURNACE = "冶金炉"
ITEM_PRIVILEGE_CARD = "特权赋予卡"
EQUIP_WEALTH_DIAMOND = "财富宝钻"
EQUIP_RED_DIAMOND = "红钻"
EQUIP_BLUE_DIAMOND = "蓝钻"


def norm_name(name: str) -> str:
    """统一间隔符并去空白，兼容 OCR 的中点差异。"""
    s = name.strip()
    s = re.sub(r"[·•・●]", "•", s)
    s = re.sub(r"\s+", "", s)
    return s


def is_water_bird(name: str) -> bool:
    n = norm_name(name)
    return n == norm_name(WATER_BIRD) or ("知更鸟" in n and "晴歌" in n)


def is_harmony_bird(name: str) -> bool:
    n = norm_name(name)
    return n == norm_name(HARMONY_BIRD)


def is_jade(name: str) -> bool:
    return norm_name(name) == norm_name(JADE)


def is_aha(name: str) -> bool:
    n = norm_name(name)
    return "阿哈" in n and "装备" not in n and "道具" not in n


def is_specialist_augment(text: str, *, allow_gold: bool = False) -> tuple[bool, int]:
    """返回 (是否匹配采购专员, 周期刷新数 5 或 7；不匹配返回 0)。"""
    n = norm_name(text)
    if "采购专员" not in n:
        return False, 0
    if "金" in n and "彩" not in n and "棱彩" not in n:
        return (True, 7) if allow_gold else (False, 0)
    # 「采购专员•彩」或未标注品质时按棱彩 5 刷处理
    if "彩" in n or "棱彩" in n or "每5次" in n:
        return True, 5
    if "每7次" in n:
        return (True, 7) if allow_gold else (False, 0)
    return True, 5


def is_social_spotlight(text: str) -> bool:
    return any(k in text for k in SOCIAL_SPOTLIGHTS)


def is_five_cost_role(name: str, cost: int | None = None, *, exclude_jade: bool = False) -> bool:
    if cost == 5:
        if exclude_jade and is_jade(name):
            return False
        return True
    n = norm_name(name)
    matched = any(n == norm_name(r) for r in FIVE_COST_ROLES)
    if not matched:
        return False
    if exclude_jade and is_jade(name):
        return False
    return True


def verify_jade_guarantee(db_path: Path | None = None) -> dict[str, Any]:
    """数学验证：5 费角色中与知更鸟•晴歌共享羁绊的集合是否唯一为「翡翠」。

    若传入或存在 knowledge.sqlite，优先以官方数据库为准。
    """
    five_cost_map: dict[str, tuple[str, ...]] = dict(FIVE_COST_ROLES)
    wb_traits: set[str] = set(WATER_BIRD_TRAITS)
    source = "builtin"

    target = db_path
    if target is None:
        try:
            from .. import paths

            cand = paths.knowledge_db()
            if cand.exists():
                target = cand
        except Exception:
            target = None

    if target is not None and target.exists():
        conn = sqlite3.connect(str(target))
        try:
            loaded_5: dict[str, tuple[str, ...]] = {}
            for name, raw_summary in conn.execute("SELECT name, summary FROM roles"):
                if not name or not raw_summary:
                    continue
                info = json.loads(raw_summary)
                traits = tuple(info.get("traits") or ())
                if is_water_bird(name):
                    wb_traits = set(traits)
                if info.get("cost") == 5:
                    loaded_5[name] = traits
            if loaded_5:
                five_cost_map = loaded_5
                source = str(target)
        finally:
            conn.close()

    matches = sorted(
        role
        for role, traits in five_cost_map.items()
        if wb_traits.intersection(traits)
    )
    return {
        "source": source,
        "water_bird": WATER_BIRD,
        "water_bird_traits": sorted(wb_traits),
        "five_cost_count": len(five_cost_map),
        "shared_trait_5_cost_roles": matches,
        "unique_jade_guaranteed": matches == [JADE],
    }


def load_role_costs(db_path: Path | None = None) -> dict[str, int]:
    """懒加载角色最低费用映射（同名多费取非 7 费默认或最新）。"""
    out: dict[str, int] = {}
    for k, v in ASTROPOLIS_ROLES.items():
        out[norm_name(k)] = v
    for k, v in ELATION_ROLES.items():
        out[norm_name(k)] = v
    for k in FIVE_COST_ROLES:
        out.setdefault(norm_name(k), 5)

    target = db_path
    if target is None:
        try:
            from .. import paths

            cand = paths.knowledge_db()
            if cand.exists():
                target = cand
        except Exception:
            return out
    if target is None or not target.exists():
        return out
    conn = sqlite3.connect(str(target))
    try:
        for name, raw_summary in conn.execute("SELECT name, summary FROM roles"):
            if not name or not raw_summary:
                continue
            info = json.loads(raw_summary)
            cost = info.get("cost")
            if isinstance(cost, int):
                key = norm_name(name)
                if key not in out or cost < out[key]:
                    out[key] = cost
    finally:
        conn.close()
    return out
