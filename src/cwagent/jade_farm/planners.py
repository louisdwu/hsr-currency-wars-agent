"""后半程规划器：电表倒转（6 千星商会 + 星神★阿哈）与 16 羁绊组装规划。

说明：黑市商店商品布局、血量换钱循环、冶金炉改星徽等 UI 坐标需在 Windows 实机进一步校准；
此处先把状态评估、优先级排序与安全约束完整实现，供状态机、CLI 与未来前端/LLM 混合模式共用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import JadeFarmConfig
from .knowledge import (
    ASTROPOLIS_ROLES,
    ELATION_ROLES,
    ELATION_UPGRADE_PRIORITY,
    EQUIP_BLUE_DIAMOND,
    EQUIP_RED_DIAMOND,
    EQUIP_WEALTH_DIAMOND,
    ITEM_FURNACE,
    ITEM_PERFECT_PROJECTOR,
    is_aha,
    is_jade,
    is_water_bird,
    norm_name,
)
from .parser import GameView


@dataclass
class LoopPlan:
    stage: str
    aha_cost_hint: int
    elation_3star_count: int
    elation_3star_names: list[str]
    elation_targets: list[str]
    astropolis_3star_count: int
    astropolis_3star_names: list[str]
    astropolis_targets: list[str]
    has_projector: bool
    has_6_astropolis: bool
    next_actions_hint: list[str] = field(default_factory=list)
    emergency_hp_cycle: bool = False


class MoneyLoopPlanner:
    """3 星翡翠后的「黑市电表倒转 + 6 千星商会」规划器。"""

    def plan(self, view: GameView) -> LoopPlan:
        elation_3: list[str] = []
        astropolis_3: list[str] = []
        aha_cost = 0
        has_projector = any(ITEM_PERFECT_PROJECTOR in it.name for it in view.items)

        for u in view.all_units():
            n = norm_name(u.name)
            if is_aha(u.name):
                aha_cost = max(aha_cost, u.cost or 4)
            for name in ELATION_ROLES:
                if n == norm_name(name) and u.stars >= 3 and name not in elation_3:
                    elation_3.append(name)
            for name in ASTROPOLIS_ROLES:
                if n == norm_name(name) and u.stars >= 3 and name not in astropolis_3:
                    astropolis_3.append(name)

        elation_targets = [n for n in ELATION_UPGRADE_PRIORITY if n not in elation_3][:3]
        astropolis_targets = [
            n
            for n, _cost in sorted(ASTROPOLIS_ROLES.items(), key=lambda kv: kv[1])
            if n not in astropolis_3
        ]

        has_6_astro = len(astropolis_3) >= 6
        emergency = (view.gold is not None and view.gold < 6) and (view.hp is not None and view.hp <= 25)
        hints: list[str] = []

        if emergency:
            stage = "emergency_recover"
            hints.append("金币与血量双低：优先卖多余低价值卡或在黑市执行「买血 ↔ 卖血换钱」急救")
        elif has_6_astro:
            stage = "infinite_arbitrage"
            hints.append("6 千星商会已激活：商店购买 1 星价格的 2/3/4 星高阶卡并卖出赚取差价")
            hints.append("保留翡翠、知更鸟•晴歌与凑齐的 3 星千星商会角色，切勿误卖")
        elif aha_cost >= 5:
            stage = "push_astropolis_6"
            hints.append(f"星神★阿哈已达 {aha_cost} 费：优先追三星欢愉解锁 7 费阿哈，并补齐 6 位 3 星千星商会角色")
            if elation_targets:
                hints.append(f"欢愉三星优先：{'、'.join(elation_targets)}")
            if astropolis_targets:
                hints.append(f"千星商会三星待补：{'、'.join(astropolis_targets)}")
        else:
            stage = "bootstrap_black_market"
            if not has_projector:
                hints.append("打开黑市商店购买「完美投影仪」，复制翡翠或 4/5 费阿哈启动资金循环")
            else:
                hints.append("对翡翠或星神★阿哈使用「完美投影仪」扩充高费卡与资金")
            hints.append("备战席最左可放 4/5 费阿哈，利用采购专员提升阿哈费用或凑 3 个三星欢愉")

        return LoopPlan(
            stage=stage,
            aha_cost_hint=aha_cost,
            elation_3star_count=len(elation_3),
            elation_3star_names=elation_3,
            elation_targets=elation_targets,
            astropolis_3star_count=len(astropolis_3),
            astropolis_3star_names=astropolis_3,
            astropolis_targets=astropolis_targets,
            has_projector=has_projector,
            has_6_astropolis=has_6_astro,
            next_actions_hint=hints,
            emergency_hp_cycle=emergency,
        )


@dataclass
class TraitsPlan:
    wealth_diamond_count: int
    pop_cap: int | None
    target_max_pop: int
    need_more_diamonds: bool
    red_diamonds: int
    blue_diamonds: int
    emblems: list[str]
    furnaces: int
    lineup_code_16: str
    lineup_code_extra_8: str
    warnings: list[str] = field(default_factory=list)
    checklist: list[str] = field(default_factory=list)


class SixteenTraitsPlanner:
    """16 羁绊组装与星琼收菜规划器。"""

    def __init__(self, cfg: JadeFarmConfig) -> None:
        self.cfg = cfg

    def plan(self, view: GameView) -> TraitsPlan:
        wealth_diamonds = sum(1 for e in view.equipment if EQUIP_WEALTH_DIAMOND in e.name)
        red_diamonds = sum(1 for e in view.equipment if EQUIP_RED_DIAMOND in e.name)
        blue_diamonds = sum(1 for e in view.equipment if EQUIP_BLUE_DIAMOND in e.name)
        emblems = [e.name for e in view.equipment if "星徽" in e.name]
        furnaces = sum(it.count for it in view.items if ITEM_FURNACE in it.name)

        pop_cap = view.pop_cap
        need_more_diamonds = pop_cap is not None and pop_cap < self.cfg.target_max_pop

        warnings: list[str] = [
            "带「千星商会星徽」的角色必须升到 3 星，否则不激活千星商会等级",
            "星徽不要过度刷出（过多钻石/道具图标会遮挡屏幕操作）",
            "云上五骁和少女乐队羁绊没有星徽，需要角色本体凑齐",
        ]
        checklist: list[str] = []
        if need_more_diamonds:
            checklist.append(f"继续获取「财富宝钻」将团队规模扩充至 {self.cfg.target_max_pop}（当前 {pop_cap}）")
        else:
            checklist.append("团队规模已达标，停止多余购买财富宝钻")
        checklist.append(f"当前持有：红钻 {red_diamonds} / 蓝钻 {blue_diamonds} / 冶金炉 {furnaces} / 星徽 {len(emblems)} 件")
        if red_diamonds or blue_diamonds:
            checklist.append("使用简易装备 + 红钻/蓝钻合成所需星徽；多余星徽可用冶金炉重掷")
        checklist.append("下场「丹恒•饮月」可同时腾出后台召唤位「丹恒•腾荒」以换入转职角色")
        checklist.append("准备就绪前再次确认未误卖翡翠与核心 3 星卡")

        return TraitsPlan(
            wealth_diamond_count=wealth_diamonds,
            pop_cap=pop_cap,
            target_max_pop=self.cfg.target_max_pop,
            need_more_diamonds=need_more_diamonds,
            red_diamonds=red_diamonds,
            blue_diamonds=blue_diamonds,
            emblems=emblems,
            furnaces=furnaces,
            lineup_code_16=self.cfg.lineup_code_16,
            lineup_code_extra_8=self.cfg.lineup_code_extra_8,
            warnings=warnings,
            checklist=checklist,
        )

    def as_dict(self, view: GameView) -> dict[str, Any]:
        p = self.plan(view)
        return {
            "wealth_diamond_count": p.wealth_diamond_count,
            "pop_cap": p.pop_cap,
            "target_max_pop": p.target_max_pop,
            "need_more_diamonds": p.need_more_diamonds,
            "red_diamonds": p.red_diamonds,
            "blue_diamonds": p.blue_diamonds,
            "emblems": p.emblems,
            "furnaces": p.furnaces,
            "lineup_code_16": p.lineup_code_16,
            "lineup_code_extra_8": p.lineup_code_extra_8,
            "warnings": p.warnings,
            "checklist": p.checklist,
        }


def is_protected_unit_name(name: str, *, jade_3star_done: bool, rolling_jade: bool, anchor_name: str = "") -> bool:
    """关键单位防误卖保护。"""
    if is_jade(name):
        return True
    if not jade_3star_done and is_water_bird(name):
        return True
    if rolling_jade and anchor_name and norm_name(name) == norm_name(anchor_name):
        return True
    return False
