"""羁绊链路任务零 token 决策状态机。

目标：按指定（或自动择优的未完成）羁绊与档位反复开局，凑齐目标羁绊并通关结算。
复用 cwagent.jade_farm.parser.GameView 与现有执行器动作格式。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..jade_farm.knowledge import is_social_spotlight, norm_name
from ..jade_farm.parser import ChoiceCard, GameView, UnitSlot
from .catalog import (
    STRONG_FILLERS,
    UNIVERSAL_AUGMENT_SCORES,
    UNIVERSAL_PORTALS,
    TraitSpec,
    get_trait_playbook,
    get_trait_spec,
    is_member_of,
)
from .config import QuestTarget, TraitQuestConfig
from .progress import QuestProgressStore

BLACK_MARKET_CLOSE = (0.006, 0.011)
SPOTLIGHT_INFO_CLOSE = (0.970, 0.060)
ABANDON_CONFIRM_POINT = (0.51, 0.687)

# 主角光环选择界面实测坐标（与 jade_farm.state_machine / orchestrator.screens 一致）
SPOTLIGHT_CARD_LEFT = (0.21, 0.45)
SPOTLIGHT_CARD_RIGHT = (0.78, 0.45)
SPOTLIGHT_REFRESH_LEFT = (0.245, 0.714)
SPOTLIGHT_REFRESH_RIGHT = (0.806, 0.716)
SPOTLIGHT_CENTER_DROP = (0.500, 0.407)
SPOTLIGHT_CONFIRM = (0.504, 0.882)
SPOTLIGHT_FRONT_COORDS = (
    (0.417, 0.574), (0.474, 0.574), (0.528, 0.574), (0.583, 0.574),
)
SPOTLIGHT_BACK_COORDS = (
    (0.370, 0.700), (0.422, 0.700), (0.474, 0.700), (0.528, 0.700), (0.583, 0.700), (0.630, 0.700),
)

KNOWN_SCREENS = frozenset(
    (
        "home",
        "mode_select",
        "mode_resume",
        "difficulty",
        "environment_choice",
        "strategy_choice",
        "spotlight_choice",
        "spotlight_info",
        "spotlight_replace",
        "supply",
        "encounter_choice",
        "tea_break",
        "prepare",
        "black_market",
        "rail_shop",
        "dance",
        "ranger",
        "garden",
        "hack",
        "dragon_bond",
        "clara_mod",
        "mentor",
        "equipment_reward",
        "privilege_choice",
        "tap_continue",
        "quit_dialog",
        "abandon_confirm",
    )
)

OPENABLE_BOX_RE = re.compile(r"(?:武装箱|秘典|聘用书|自选箱|装备箱|星徽箱|补给箱)")
DIAMOND_NAMES = ("红钻", "蓝钻")
NON_COMBAT_ITEMS = frozenset(("红钻", "蓝钻", "垃圾袋", "财富宝钻"))


def _node_key(node: str) -> tuple[int, int]:
    m = re.match(r"^\s*(\d+)\s*-\s*(\d+)", node or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _norm_eq(name: str) -> str:
    return re.sub(r"[\s•·・\[\]【】()（）]", "", name or "")


def _is_emblem_name(name: str) -> bool:
    return "星徽" in (name or "")


def _is_target_emblem(name: str, trait: str) -> bool:
    spec = get_trait_spec(trait)
    if not spec or not spec.emblem:
        return False
    return _norm_eq(spec.emblem) in _norm_eq(name)


def _emblem_components_for(trait: str) -> set[str]:
    spec = get_trait_spec(trait)
    if not spec:
        return set()
    out: set[str] = set()
    for a, b in spec.emblem_recipes:
        out.add(_norm_eq(a))
        out.add(_norm_eq(b))
    return out


def _estimate_shop_cost(cost: int | None) -> int:
    return int(cost) if (cost is not None and cost > 0) else 3


def _zone_matches(want_pos: str, zone: str) -> bool:
    if want_pos == "前台":
        return zone == "front"
    if want_pos == "后台":
        return zone == "back"
    return zone in ("front", "back")


@dataclass
class QuestContext:
    run_seq: int = 0
    target_trait: str = ""
    target_count: int = 0
    target_locked: bool = False
    target_committed: bool = False
    last_node: str = ""
    plane: int = 1
    best_board_counts: dict[str, int] = field(default_factory=dict)
    equipped_emblems: dict[str, set[str]] = field(default_factory=dict)  # trait -> {norm unit name}
    want_restart: bool = False
    restart_reason: str = ""
    restarts_used: int = 0
    pending_portal_pick: str = ""
    pending_portal_confirm: bool = False
    spotlight_refreshes_done: int = 0
    last_screen: str = ""
    last_action_sig: str = ""
    screen_streak: int = 0
    unknown_streak: int = 0
    last_reset_reason: str = ""
    last_ready_counts: dict[str, int] = field(default_factory=dict)
    failed_moves: set[tuple[str, int, str, int, str]] = field(default_factory=set)
    failed_moves_node: str = ""
    last_sent_move: tuple[str, int, str, int, str] | None = None
    last_board_snapshot: tuple[tuple[str, int, str], ...] = ()
    taken_boxes: set[tuple[str, int]] = field(default_factory=set)
    full_equip_hosts: set[str] = field(default_factory=set)
    last_equip_host: str = ""
    dance_clicked: set[str] = field(default_factory=set)

    def reset_run(self, *, keep_restarts: bool = True, reason: str = "") -> None:
        self.run_seq += 1
        restarts = self.restarts_used if keep_restarts else 0
        self.target_trait = ""
        self.target_count = 0
        self.target_locked = False
        self.target_committed = False
        self.last_node = ""
        self.plane = 1
        self.best_board_counts.clear()
        self.equipped_emblems.clear()
        self.want_restart = False
        self.restart_reason = ""
        self.restarts_used = restarts
        self.pending_portal_pick = ""
        self.pending_portal_confirm = False
        self.spotlight_refreshes_done = 0
        self.last_screen = ""
        self.last_action_sig = ""
        self.screen_streak = 0
        self.unknown_streak = 0
        self.last_reset_reason = reason
        self.last_ready_counts.clear()
        self.failed_moves.clear()
        self.failed_moves_node = ""
        self.last_sent_move = None
        self.last_board_snapshot = ()
        self.taken_boxes.clear()
        self.full_equip_hosts.clear()
        self.last_equip_host = ""
        self.dance_clicked.clear()


class TraitQuestStateMachine:
    """面向多羁绊链路任务的零 token 状态机。"""

    def __init__(self, cfg: TraitQuestConfig | None = None, progress: QuestProgressStore | None = None) -> None:
        self.cfg = cfg or TraitQuestConfig()
        self.progress = progress or QuestProgressStore(cfg=self.cfg)
        self.ctx = QuestContext()

    # ── 基础辅助 ────────────────────────────────────────────────────────────

    def _pause(self, reason: str) -> dict[str, Any]:
        return {"actions": [{"type": "pause", "reason": reason}]}

    def _unfinished(self) -> list[QuestTarget]:
        return self.progress.unfinished(self.cfg)

    def _active_target(self) -> QuestTarget:
        unfinished = self._unfinished()
        pool = unfinished or self.cfg.active_targets()
        if not pool:
            return QuestTarget(trait="少女乐队", count=4)
        if self.ctx.target_trait:
            for t in pool:
                if t.trait == self.ctx.target_trait:
                    return t
        return pool[0]

    def _score_target_fit(self, target: QuestTarget, view: GameView) -> int:
        """评估本局资源与某个未完成任务的契合度，用于开局动态选最优目标。"""
        spec = get_trait_spec(target.trait)
        if spec is None:
            return 0
        score = 0
        portal = view.portal or ""
        if portal:
            if any(p in portal for p in spec.portals):
                score += 80
            elif target.trait in portal:
                score += 70
        for aug in view.augments:
            if any(a in aug for a in spec.augments):
                score += 90
            elif spec.emblem and spec.emblem in aug:
                score += 90
            elif target.trait in aug:
                score += 55
        if spec.emblem and any(_is_target_emblem(eq.name, target.trait) for eq in view.equipment):
            score += 75
        if self.ctx.equipped_emblems.get(target.trait):
            score += 75 * len(self.ctx.equipped_emblems[target.trait])
        distinct = self._distinct_members_owned(view, target.trait)
        score += len(distinct) * 18
        if target.count <= 5:
            score += 8  # 小阵容更容易速通，平分优先
        # 已有高费核心成员加分
        for name in distinct:
            m = spec.member(name)
            if m and m.cost >= 4:
                score += 10
        return score

    def _update_target(self, view: GameView) -> QuestTarget:
        unfinished = self._unfinished()
        if not unfinished:
            target = self._active_target()
            self.ctx.target_trait = target.trait
            self.ctx.target_count = target.count
            return target
        if self.cfg.lock_target:
            target = unfinished[0]
            self.ctx.target_trait = target.trait
            self.ctx.target_count = target.count
            self.ctx.target_locked = True
            return target

        current = next((t for t in unfinished if t.trait == self.ctx.target_trait), None)
        scored = sorted(
            ((self._score_target_fit(t, view), -t.count, t) for t in unfinished),
            key=lambda x: (x[0], x[1]),
            reverse=True,
        )
        best_score, _, best = scored[0]
        if current is None:
            self.ctx.target_trait = best.trait
            self.ctx.target_count = best.count
            if best_score > 8 or (view.screen == "prepare" and view.board_units()):
                self.ctx.target_committed = best_score >= 18
            return best
        cur_score = self._score_target_fit(current, view)
        # 若此前是在无棋盘界面（如重启落到遭遇/补给）暂选的默认目标，一旦看到真实棋盘或更高分匹配立即切换
        if not self.ctx.target_committed and best.trait != current.trait and best_score > cur_score:
            self.ctx.target_trait = best.trait
            self.ctx.target_count = best.count
            self.ctx.target_committed = best_score >= 18
            return best
        if (
            self.cfg.allow_dynamic_switch_plane1
            and view.plane <= 1
            and best.trait != current.trait
            and best_score >= cur_score + 30
        ):
            self.ctx.target_trait = best.trait
            self.ctx.target_count = best.count
            self.ctx.target_committed = True
            return best
        if not self.ctx.target_committed and (view.board_units() or cur_score >= 18):
            self.ctx.target_committed = True
        return current

    def _distinct_members_owned(self, view: GameView, trait: str) -> set[str]:
        return {norm_name(u.name) for u in view.all_units() if u.name and is_member_of(u.name, trait)}

    def _distinct_members_on_board(self, view: GameView, trait: str) -> set[str]:
        return {norm_name(u.name) for u in view.board_units() if u.name and is_member_of(u.name, trait)}

    def _emblem_bonus_on_board(self, view: GameView, trait: str) -> int:
        owners = self.ctx.equipped_emblems.get(trait) or set()
        if not owners:
            return 0
        board_norms = {norm_name(u.name) for u in view.board_units() if u.name}
        # 只计算不在本羁绊成员内的佩戴者（重复佩戴到本羁绊成员不额外+1）
        return sum(1 for owner in owners if owner in board_norms and not is_member_of(owner, trait))

    def _board_trait_count(self, view: GameView, trait: str) -> int:
        return len(self._distinct_members_on_board(view, trait)) + self._emblem_bonus_on_board(view, trait)

    def _emblems_in_bag(self, view: GameView, trait: str) -> list[Any]:
        return [eq for eq in view.equipment if _is_target_emblem(eq.name, trait)]

    def _sync_facts(self, view: GameView) -> None:
        if view.node and view.node != self.ctx.failed_moves_node:
            self.ctx.failed_moves.clear()
            self.ctx.failed_moves_node = view.node
            self.ctx.last_sent_move = None
        if view.node:
            self.ctx.last_node = view.node
        if view.plane:
            self.ctx.plane = view.plane
        # 检测上一步 move 是否因站位限制等原因完全没有生效（棋盘+备战席快照不变）
        if view.screen == "prepare" and view.board_units():
            snap = tuple(
                sorted(
                    (u.zone, u.index, norm_name(u.name))
                    for u in view.all_units()
                    if u.name
                )
            )
            if self.ctx.last_sent_move is not None and snap == self.ctx.last_board_snapshot:
                self.ctx.failed_moves.add(self.ctx.last_sent_move)
            elif self.ctx.last_board_snapshot and snap != self.ctx.last_board_snapshot:
                # 棋盘实际发生变化，允许后续重试新的布局
                self.ctx.last_sent_move = None
            self.ctx.last_board_snapshot = snap
        else:
            self.ctx.last_sent_move = None
        # 追踪所有未完成任务的场上最高人数（辅助核对）
        for t in self._unfinished():
            cnt = self._board_trait_count(view, t.trait)
            if cnt > self.ctx.best_board_counts.get(t.trait, 0):
                self.ctx.best_board_counts[t.trait] = cnt
        # 记录已完成领取或已空的备战席道具箱（避免增量文本沿用 messages[0] 旧清单导致重复 take）
        lt = view.last_tool_text or ""
        for m_bx in re.finditer(r"从备战席\s*(\d+)\s*号的道具里拿[^\n]*(?:拿到|是空的)", lt):
            self.ctx.taken_boxes.add((view.node, int(m_bx.group(1))))
        # 检测上一次穿戴是否因目标角色装备槽已满（3件）失败，避免后续反复给满装主 C 塞装备
        if "装备栏没有变化" in lt or "装备可能已经满了" in lt:
            if self.ctx.last_equip_host:
                self.ctx.full_equip_hosts.add(self.ctx.last_equip_host)
                self.ctx.last_equip_host = ""
        elif "给了" in lt and "装备" in lt:
            self.ctx.last_equip_host = ""
        # 从工具执行结果里确认刚完成的星徽穿戴（回执格式：「装备 2号 → 前台2号:星间旅人星徽 给了 那刻夏」）
        if "装备" in lt and "星徽" in lt:
            for t in self.cfg.active_targets():
                spec = get_trait_spec(t.trait)
                if spec and spec.emblem and spec.emblem in lt:
                    m = re.search(r"给了?\s*([^\s(（]+)", lt)
                    if m:
                        self.ctx.equipped_emblems.setdefault(t.trait, set()).add(norm_name(m.group(1)))

    def _check_banned(self, view: GameView) -> str | None:
        if not self.cfg.auto_restart:
            return None
        for comp in self.cfg.banned_companions:
            if any(comp in c for c in view.companions):
                return f"遇到禁用奇遇伙伴：{comp}"
        for aff in self.cfg.banned_affixes:
            if any(aff in a for a in view.affixes):
                return f"遇到禁用词条：{aff}"
        return None

    def _request_restart(self, view: GameView, reason: str) -> dict[str, Any]:
        if not self.cfg.auto_restart:
            return self._pause(f"需要重开但 auto_restart=False：{reason}")
        if self.ctx.restarts_used >= self.cfg.max_restarts:
            return self._pause(f"已达最大重开次数 {self.cfg.max_restarts}：{reason}")
        self.ctx.want_restart = True
        self.ctx.restart_reason = reason
        if view.screen == "prepare":
            return {"actions": [{"type": "key", "key": "escape", "reason": f"触发重开（{reason}），唤出中断弹窗"}]}
        return self._pause(f"标记重开等待回到备战：{reason}")

    # ── 投资环境选择 ────────────────────────────────────────────────────────

    def _score_portal(self, card: ChoiceCard) -> tuple[int, str]:
        text = f"{card.title} {card.desc}"
        unfinished = self._unfinished()
        best_score = UNIVERSAL_PORTALS.get(card.title.strip(), 0)
        matched_trait = ""
        if best_score == 0:
            for k, v in UNIVERSAL_PORTALS.items():
                if k in text:
                    best_score = max(best_score, v)
        for t in unfinished:
            spec = get_trait_spec(t.trait)
            if not spec:
                continue
            if any(p in text for p in spec.portals if "邀请" in p):
                score = 160 + (10 if t.trait == self.ctx.target_trait else 0)
                if score > best_score:
                    best_score, matched_trait = score, t.trait
            elif any(p in text for p in spec.portals if "概念股" in p):
                score = 140 + (10 if t.trait == self.ctx.target_trait else 0)
                if score > best_score:
                    best_score, matched_trait = score, t.trait
            elif f"【{t.trait}】" in text:
                score = 110 + (10 if t.trait == self.ctx.target_trait else 0)
                if score > best_score:
                    best_score, matched_trait = score, t.trait
        # 通用加分关键词
        for kw, pts in (("财富宝钻", 40), ("星徽", 24), ("免费刷新", 20), ("金币", 16), ("经验", 14)):
            if kw in card.desc:
                best_score += pts
        return best_score, matched_trait

    def _handle_environment_choice(self, view: GameView) -> dict[str, Any]:
        confirm_mark = view.mark_of(r"^确认$|^确认选择$")
        if self.ctx.pending_portal_confirm:
            self.ctx.pending_portal_confirm = False
            return {"actions": [{"type": "wait", "seconds": 1.0, "reason": f"等待投资环境确认切换：{self.ctx.pending_portal_pick}"}]}
        if self.ctx.pending_portal_pick and not view.confirm_grey:
            self.ctx.pending_portal_confirm = True
            if confirm_mark is not None:
                return {"actions": [{"type": "click", "mark": confirm_mark, "reason": f"确认投资环境：{self.ctx.pending_portal_pick}"}]}
            return {"actions": [{"type": "click_text", "text": "确认", "reason": f"确认投资环境：{self.ctx.pending_portal_pick}"}]}
        if not view.choices:
            if confirm_mark is not None and not view.confirm_grey:
                return {"actions": [{"type": "click", "mark": confirm_mark, "reason": "确认当前选中的投资环境"}]}
            return self._pause("投资环境界面未识别到可选卡片，已暂停")
        ranked = sorted(
            ((*self._score_portal(c), i, c) for i, c in enumerate(view.choices)),
            key=lambda x: (x[0], -x[2]),
            reverse=True,
        )
        score, matched_trait, _, best = ranked[0]
        if matched_trait:
            t = next((x for x in self._unfinished() if x.trait == matched_trait), None)
            if t:
                self.ctx.target_trait = t.trait
                self.ctx.target_count = t.count
        # 若最佳环境太弱且还有免费刷新次数，先刷一次投资环境
        if score < 38 and view.portal_refresh_left > 0:
            rf = view.mark_of(r"刷新")
            if rf is not None:
                return {"actions": [{"type": "click", "mark": rf, "reason": f"当前环境偏弱({best.title}={score})，使用免费刷新"}]}
        self.ctx.pending_portal_pick = best.title
        if best.mark is not None:
            return {"actions": [{"type": "click", "mark": best.mark, "reason": f"选择投资环境：{best.title} (评分 {score})"}]}
        return {"actions": [{"type": "click_text", "text": best.title, "reason": f"选择投资环境：{best.title} (评分 {score})"}]}

    # ── 投资策略选择 ────────────────────────────────────────────────────────

    def _score_strategy(self, card: ChoiceCard, target: QuestTarget) -> tuple[int, str]:
        text = f"{card.title} {card.desc}"
        score = 0
        matched = ""
        for t in self._unfinished():
            spec = get_trait_spec(t.trait)
            if not spec:
                continue
            is_cur = t.trait == target.trait
            cur_bonus = 45 if is_cur else 0
            if spec.emblem and f"{spec.emblem}套组" in text:
                cand = 210 + cur_bonus
                if cand > score:
                    score, matched = cand, t.trait
            elif spec.emblem and spec.emblem in text:
                cand = 185 + cur_bonus
                if cand > score:
                    score, matched = cand, t.trait
            elif any(a in card.title for a in spec.augments):
                cand = 190 + cur_bonus
                if cand > score:
                    score, matched = cand, t.trait
            elif f"【{t.trait}】" in text:
                cand = 120 + cur_bonus
                if cand > score:
                    score, matched = cand, t.trait
        # 叠加通用高价值策略（财富宝钻 / 随机星徽 / 经济 / 经验）
        best_univ = 0
        for kw, pts in UNIVERSAL_AUGMENT_SCORES:
            if kw in text:
                best_univ = max(best_univ, pts)
        score += best_univ
        pb = get_trait_playbook(target.trait)
        if any(a in card.title for a in pb.preferred_augments):
            score += 28
        if any(comp in text for comp in pb.core_components(limit=2)):
            score += 15
        return score, matched

    def _handle_strategy_choice(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        confirm_mark = view.mark_of(r"^确认$|^确认选择$")
        if not view.choices:
            if confirm_mark is not None and not view.confirm_grey:
                return {"actions": [{"type": "click", "mark": confirm_mark, "reason": "确认投资策略"}]}
            return self._pause("投资策略界面未识别到可选卡片，已暂停")
        ranked = sorted(
            ((*self._score_strategy(c, target), i, c) for i, c in enumerate(view.choices)),
            key=lambda x: (x[0], -x[2]),
            reverse=True,
        )
        score, matched, _, best = ranked[0]
        # 如果最好的卡片仍然没有命中目标羁绊也没有星徽/宝钻，优先用单卡免费刷新
        if score < 35 and view.strategy_refresh_marks:
            rf_mark = view.strategy_refresh_marks[0]
            return {"actions": [{"type": "click", "mark": rf_mark, "reason": f"投资策略未命中目标/星徽(最高分 {score})，免费刷新"}]}
        if matched and view.plane <= 1 and self.cfg.allow_dynamic_switch_plane1 and not self.cfg.lock_target:
            t = next((x for x in self._unfinished() if x.trait == matched), None)
            if t and matched != target.trait:
                self.ctx.target_trait = t.trait
                self.ctx.target_count = t.count
        actions: list[dict[str, Any]] = []
        if best.mark is not None:
            actions.append({"type": "click", "mark": best.mark, "reason": f"选择投资策略：{best.title} (评分 {score})"})
        else:
            actions.append({"type": "click_text", "text": best.title, "reason": f"选择投资策略：{best.title} (评分 {score})"})
        if confirm_mark is not None:
            actions.append({"type": "click_text", "text": "确认", "reason": "确认投资策略"})
        return {"actions": actions}

    # ── 主角光环选择 ────────────────────────────────────────────────────────

    def _score_spotlight(self, card: ChoiceCard, target: QuestTarget) -> int:
        text = f"{card.title} {card.desc}"
        score = 0
        if is_social_spotlight(card.title) or "社交达人" in text or "社交大师" in text:
            score += 120
        if target.trait in text:
            score += 90
        for kw, pts in (
            ("星徽", 80),
            ("宝钻", 80),
            ("人口", 75),
            ("上阵", 65),
            ("刷新", 45),
            ("金币", 40),
            ("经济", 38),
            ("经验", 35),
            ("伤害", 25),
            ("护盾", 20),
            ("回复", 20),
            ("生命", 18),
        ):
            if kw in text:
                score += pts
        return score

    def _spotlight_host_coord(self, view: GameView, target: QuestTarget) -> tuple[tuple[float, float], str]:
        """解析主角光环界面中间缩略图的最佳载体坐标（优先模板主 C -> 目标成员 -> 首个已上场角色）。"""
        pb = get_trait_playbook(target.trait)
        spec = get_trait_spec(target.trait)
        cands: list[tuple[tuple[int, int, int, int], tuple[float, float], str]] = []

        def _score_host(name: str, stars: int = 1, cost: int = 1) -> tuple[int, int, int, int]:
            mi = spec.member(name) if spec else None
            c = mi.cost if mi else cost
            return (
                pb.carry_rank(name),
                1 if is_member_of(name, target.trait) else 0,
                stars,
                c,
            )

        for u in view.front:
            if not u.empty and u.name and 1 <= u.index <= len(SPOTLIGHT_FRONT_COORDS):
                cands.append((_score_host(u.name, u.stars, u.cost or 1), SPOTLIGHT_FRONT_COORDS[u.index - 1], u.name))
        for u in view.back:
            if not u.empty and u.name and 1 <= u.index <= len(SPOTLIGHT_BACK_COORDS):
                cands.append((_score_host(u.name, u.stars, u.cost or 1), SPOTLIGHT_BACK_COORDS[u.index - 1], u.name))

        # 兜底解析「阵容:前台 星期日、那刻夏…;后台 白露、刻律德菈」
        if not cands:
            m_line = re.search(r"阵容\s*[:：]\s*([^\n]+)", view.raw_text)
            if m_line:
                body = m_line.group(1)
                m_f = re.search(r"前台\s+([^;；\n]+)", body)
                if m_f:
                    for i, name in enumerate(x.strip() for x in re.split(r"[、,，]", m_f.group(1)) if x.strip()):
                        if i < len(SPOTLIGHT_FRONT_COORDS) and name not in ("空", "(空)", "无"):
                            cands.append((_score_host(name), SPOTLIGHT_FRONT_COORDS[i], name))
                m_b = re.search(r"后台\s+([^;；\n]+)", body)
                if m_b:
                    for i, name in enumerate(x.strip() for x in re.split(r"[、,，]", m_b.group(1)) if x.strip()):
                        if i < len(SPOTLIGHT_BACK_COORDS) and name not in ("空", "(空)", "无"):
                            cands.append((_score_host(name), SPOTLIGHT_BACK_COORDS[i], name))

        if cands:
            cands.sort(key=lambda x: x[0], reverse=True)
            return cands[0][1], cands[0][2]
        return SPOTLIGHT_FRONT_COORDS[0], "前台1号"

    def _handle_spotlight_choice(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        # 若光环与主角都已选好，直接点确认
        if "尚未选择主角角色和光环" not in view.raw_text and not view.confirm_grey and view.raw_text:
            return {"actions": [{"type": "click", "x": SPOTLIGHT_CONFIRM[0], "y": SPOTLIGHT_CONFIRM[1], "reason": "确认主角光环"}]}
        host_xy, host_name = self._spotlight_host_coord(view, target)
        if not view.choices:
            return {
                "actions": [
                    {"type": "click", "x": SPOTLIGHT_CARD_LEFT[0], "y": SPOTLIGHT_CARD_LEFT[1], "reason": "默认选中左侧主角光环卡"},
                    {"type": "drag", "x": host_xy[0], "y": host_xy[1], "x2": SPOTLIGHT_CENTER_DROP[0], "y2": SPOTLIGHT_CENTER_DROP[1], "reason": f"将 {host_name} 拖入主角空位"},
                    {"type": "wait", "seconds": 0.35, "reason": "等待确认按钮激活"},
                    {"type": "click", "x": SPOTLIGHT_CONFIRM[0], "y": SPOTLIGHT_CONFIRM[1], "reason": "确认主角光环"},
                ]
            }
        ranked = sorted(
            ((self._score_spotlight(c, target), -i, i, c) for i, c in enumerate(view.choices)),
            key=lambda x: (x[0], x[1]),
            reverse=True,
        )
        score, _, best_idx, best = ranked[0]
        # 仅在有免费刷新且本界面刷新次数 < 2 时点真实左刷新按钮（严禁点顶部「1刷新还剩X次」状态文字）
        if (
            score < 35
            and self.ctx.spotlight_refreshes_done < 2
            and (view.spotlight_refresh_left or 0) > 0
            and (view.spotlight_refresh_cost or 0) == 0
        ):
            self.ctx.spotlight_refreshes_done += 1
            return {
                "actions": [
                    {"type": "click", "x": SPOTLIGHT_REFRESH_LEFT[0], "y": SPOTLIGHT_REFRESH_LEFT[1], "reason": f"光环选项偏弱({score})，使用免费刷新({self.ctx.spotlight_refreshes_done}/2)"},
                ]
            }
        card_xy = SPOTLIGHT_CARD_LEFT if best_idx == 0 else SPOTLIGHT_CARD_RIGHT
        pick_act: dict[str, Any] = (
            {"type": "click", "mark": best.mark, "reason": f"选择主角光环：{best.title} (评分 {score})"}
            if best.mark is not None
            else {"type": "click", "x": card_xy[0], "y": card_xy[1], "reason": f"选择主角光环：{best.title} (评分 {score})"}
        )
        return {
            "actions": [
                pick_act,
                {"type": "drag", "x": host_xy[0], "y": host_xy[1], "x2": SPOTLIGHT_CENTER_DROP[0], "y2": SPOTLIGHT_CENTER_DROP[1], "reason": f"将 {host_name} 拖入主角空位"},
                {"type": "wait", "seconds": 0.35, "reason": "等待确认按钮激活"},
                {"type": "click", "x": SPOTLIGHT_CONFIRM[0], "y": SPOTLIGHT_CONFIRM[1], "reason": "确认主角光环"},
            ]
        }

    # ── 补给与遭遇 ──────────────────────────────────────────────────────────

    def _score_supply(self, card: ChoiceCard, view: GameView, target: QuestTarget) -> int:
        score = 0
        owned = self._distinct_members_owned(view, target.trait)
        spec = get_trait_spec(target.trait)
        pb = get_trait_playbook(target.trait)
        if is_member_of(card.title, target.trait):
            mi = spec.member(card.title) if spec else None
            cost = mi.cost if mi else 2
            carry_bonus = pb.carry_rank(card.title) * 10
            if norm_name(card.title) not in owned:
                score += 140 + cost * 8 + carry_bonus
            else:
                score += 55 + cost * 5 + carry_bonus
        else:
            # 顺便兼顾其他未完成任务的缺卡（平面 1 特别有用）
            for t in self._unfinished():
                if t.trait != target.trait and is_member_of(card.title, t.trait):
                    score += 35 if view.plane <= 1 else 10
                    break
            if pb.filler_rank(card.title) > 0:
                score += 25 + pb.filler_rank(card.title) * 3
            score += STRONG_FILLERS.get(card.title, 0)
        desc = card.desc or ""
        if spec and spec.emblem and spec.emblem in desc:
            score += 180
        elif "财富宝钻" in desc:
            score += 140
        elif "星徽" in desc:
            score += 80
        elif "红钻" in desc and any("红钻" == _norm_eq(a) for a, _ in (spec.emblem_recipes if spec else ())):
            score += 95
        elif "蓝钻" in desc and any("蓝钻" == _norm_eq(a) for a, _ in (spec.emblem_recipes if spec else ())):
            score += 95
        elif "红钻" in desc or "蓝钻" in desc:
            score += 45
        elif any(comp in desc for comp in pb.core_components(limit=2)):
            score += 48
        elif "武装箱" in desc or "秘典" in desc:
            score += 40
        return score

    def _handle_supply(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        confirm_mark = view.mark_of(r"^确认$|^确认选择$|^选择$")
        if not view.choices:
            if confirm_mark is not None and not view.confirm_grey:
                return {"actions": [{"type": "click", "mark": confirm_mark, "reason": "确认补给"}]}
            return self._pause("补给界面未识别到可选组，已暂停")
        ranked = sorted(
            ((self._score_supply(c, view, target), -i, c) for i, c in enumerate(view.choices)),
            key=lambda x: (x[0], x[1]),
            reverse=True,
        )
        score, _, best = ranked[0]
        actions: list[dict[str, Any]] = []
        if best.mark is not None:
            actions.append({"type": "click", "mark": best.mark, "reason": f"选中补给组：{best.title} (评分 {score})"})
        elif best.x is not None and best.y is not None:
            actions.append({"type": "click", "x": best.x, "y": best.y, "reason": f"选中补给组：{best.title} (评分 {score})"})
        else:
            actions.append({"type": "click_text", "text": best.title, "reason": f"选中补给组：{best.title} (评分 {score})"})
        if confirm_mark is not None:
            confirm_txt = view.marks.get(confirm_mark, "确认").strip() or "确认"
            actions.append({"type": "click_text", "text": confirm_txt, "reason": "确认补给选择"})
        return {"actions": actions}

    def _score_encounter(self, card: ChoiceCard, view: GameView, target: QuestTarget) -> int:
        text = f"{card.title} {card.desc}"
        score = 0
        if target.trait in text:
            score += 80
        for kw, pts in (
            ("财富宝钻", 100),
            ("星徽", 70),
            ("秘典", 65),
            ("武装箱", 45),
            ("红钻", 45),
            ("蓝钻", 45),
            ("金币", 30),
            ("经验", 28),
            ("免费", 25),
        ):
            if kw in text:
                score += pts
        if (view.hp or 100) <= self.cfg.low_hp_panic and ("失去" in text or "扣除" in text or "难度" in text):
            score -= 60
        return score

    def _handle_encounter_choice(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        m_sel = view.mark_of(r"^选择$|^确认$|^确认选择$")
        if not view.choices:
            if m_sel is not None:
                return {"actions": [{"type": "click", "mark": m_sel, "reason": "确认遭遇选择"}]}
            return self._pause("遭遇界面未识别到可选卡片，已暂停")
        ranked = sorted(
            ((self._score_encounter(c, view, target), -i, c) for i, c in enumerate(view.choices)),
            key=lambda x: (x[0], x[1]),
            reverse=True,
        )
        score, _, best = ranked[0]
        actions: list[dict[str, Any]] = []
        if best.mark is not None:
            actions.append({"type": "click", "mark": best.mark, "reason": f"选中遭遇奖励：{best.title} (评分 {score})"})
        else:
            actions.append({"type": "click_text", "text": best.title, "reason": f"选中遭遇奖励：{best.title} (评分 {score})"})
        if m_sel is not None:
            sel_txt = view.marks.get(m_sel, "选择").strip() or "选择"
            actions.append({"type": "click_text", "text": sel_txt, "reason": "确认遭遇选择"})
        return {"actions": actions}

    # ── 幕后茶歇 / 黑市 / 开拓商店 ──────────────────────────────────────────

    def _tea_click(self, label: str, reason: str, view: GameView, mark: int | None = None) -> dict[str, Any]:
        if mark is None:
            for idx, lbl in sorted(view.marks.items()):
                if lbl.strip() == label:
                    mark = idx
                    break
        if mark is not None:
            return {"actions": [{"type": "click", "mark": mark, "reason": reason}]}
        for m in re.finditer(r"\((\d+\.\d+),(\d+\.\d+)\)\s*([^\n]+)", view.raw_text):
            if label in m.group(3):
                return {"actions": [{"type": "click", "x": float(m.group(1)), "y": float(m.group(2)), "reason": reason}]}
        return {"actions": [{"type": "click_text", "text": label, "reason": reason}]}

    def _handle_tea_break(self, view: GameView) -> dict[str, Any]:
        """幕后茶歇一律选右侧回血选项。"""
        marks = {idx: lbl.strip() for idx, lbl in view.marks.items()}
        vals = list(marks.values())
        lt = view.last_tool_text or ""
        exec_part = lt.split("## 现在的界面")[0].split("## 当前界面")[0]
        m_click = re.search(r"点击「([^」]+)」", exec_part)
        last_clicked = m_click.group(1).strip() if m_click else ""
        in_submenu = "美餐时间" in vals or "返回" in vals
        # 茶歇「确认」在部分分辨率/亮色皮肤下会被误判为灰置；选中美餐时间后直接点确认
        if "确认" in vals and last_clicked != "确认" and (not view.confirm_grey or last_clicked == "美餐时间" or in_submenu):
            return self._tea_click("确认", "确认茶歇回血选项", view)
        if "开启" in vals and "领取茶歇奖励" in view.raw_text and last_clicked != "开启":
            return self._tea_click("开启", "领取茶歇奖励", view)
        if in_submenu:
            if "美餐时间" in vals and last_clicked != "美餐时间":
                return self._tea_click("美餐时间", "茶歇选右侧回血：美餐时间", view)
        else:
            for label in ("享用茶歇", "摇一摇", "美餐时间"):
                if label in vals and last_clicked != label:
                    return self._tea_click(label, f"茶歇选右侧回血：{label}", view)
        for idx, lbl in sorted(marks.items()):
            if lbl != last_clicked and any(k in lbl for k in ("回复", "生命值", "来杯好茶", "回血")):
                return self._tea_click(lbl, f"茶歇选右侧回血：{lbl}", view, mark=idx)
        for back in ("返回备战界面", "返回"):
            if back in vals and last_clicked != back:
                return self._tea_click(back, "茶歇已完成，返回备战", view)
        return self._pause("幕后茶歇未识别到右侧回血选项，已暂停")

    def _handle_black_market(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        spec = get_trait_spec(target.trait)
        priorities = [spec.emblem] if (spec and spec.emblem) else []
        priorities.extend(["财富宝钻", "星徽秘典", "红钻", "蓝钻"])
        for kw in priorities:
            if not kw:
                continue
            m = view.mark_of(re.escape(kw))
            if m is not None:
                return {"actions": [{"type": "click", "mark": m, "reason": f"黑市购买：{kw}"}]}
        return {"actions": [{"type": "click", "x": BLACK_MARKET_CLOSE[0], "y": BLACK_MARKET_CLOSE[1], "reason": "关闭黑市返回备战"}]}

    # ── 盖在备战上的羁绊与奖励弹窗 ──────────────────────────────────────────

    _OVERLAY_NOISE = frozenset((
        "详情", "查看详情", "确认", "确定", "确认选择", "确认更换", "取消", "返回", "返回备战界面",
        "收起", "展开", "出战", "商店", "刷新", "购买经验", "开启", "梦境交织", "奇兽花园",
        "巡海游侠", "双龙吟", "机心巧匠", "骇入效果", "从师", "选择装备", "特权赋予卡",
        "备战阶段", "后台区域", "前台区域", "备战席",
        "连击", "召唤", "治疗", "追击", "持续伤害", "击破", "群攻", "欢愉", "反击", "能量",
        "小小巨人", "小小巨", "幻月游戏·愿力", "少女乐队", "开拓银轨", "星间旅人", "仙舟舰队",
        "云上五骁", "奇美拉", "选择奇美拉",
    ))

    def _popup_confirm_action(
        self,
        view: GameView,
        *,
        allow_mark: bool = False,
        fallback_xy: tuple[float, float] = (0.777, 0.555),
        reason: str = "确认选择",
    ) -> dict[str, Any]:
        """构造弹窗确认动作。框架限制一组操作中只有第 1 项可用 mark，后续项一律用 click_text / 坐标。"""
        if allow_mark:
            for pat in (r"^确认选择$", r"^确认更换$", r"^确认$", r"^确定$"):
                m = view.mark_of(pat)
                if m is not None:
                    return {"type": "click", "mark": m, "reason": reason}
        for raw in (view.marks or {}).values():
            lbl = (raw or "").strip()
            if lbl in ("确认选择", "确认更换", "确认", "确定"):
                return {"type": "click_text", "text": lbl, "reason": reason}
        if any(k in view.raw_text for k in ("确认选择", "确认更换")):
            text = "确认更换" if "确认更换" in view.raw_text else "确认选择"
            return {"type": "click_text", "text": text, "reason": reason}
        return {"type": "click", "x": fallback_xy[0], "y": fallback_xy[1], "reason": reason}

    def _popup_role_score(self, name: str, target: QuestTarget) -> int:
        norm = norm_name(name)
        pb = get_trait_playbook(target.trait)
        sc = 0
        if is_member_of(name, target.trait):
            sc += 50
        if any(norm_name(c) == norm for c in pb.carries):
            sc += 30
        if any(norm_name(f) == norm for f in pb.preferred_fillers):
            sc += 15
        if norm in STRONG_FILLERS:
            sc += 8
        return sc

    def _overlay_candidates(self, view: GameView) -> list[tuple[int, str]]:
        cands: list[tuple[int, str]] = []
        for mid, raw in sorted((view.marks or {}).items()):
            lbl = (raw or "").strip()
            if not lbl or lbl in self._OVERLAY_NOISE:
                continue
            if re.fullmatch(r"[\d./:+\-\s%xX×]+", lbl):
                continue
            if any(lbl.startswith(p) for p in ("请选择", "累计消耗", "点击", "已选择", "返回", "收起", "Lv.", "UID:", "W1-", "W2-", "W3-")):
                continue
            cands.append((mid, lbl))
        return cands

    def _role_overlay_candidates(self, view: GameView) -> list[tuple[int, str]]:
        """针对选角色的叠加弹窗（dance/ranger/mentor），优先只保留官方条目或已知角色名，避免误点背景文字。"""
        cands = self._overlay_candidates(view)
        role_entries = {
            norm_name(m.group(1))
            for m in re.finditer(r"-\s*\[角色\]\s*([^:：\n]+)", view.raw_text or "")
        }
        if role_entries:
            matched = [(mid, lbl) for mid, lbl in cands if norm_name(lbl) in role_entries]
            if matched:
                return matched
        return cands

    def _handle_dance(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        need_pick = ("请选择2名" in view.raw_text) or view.confirm_grey
        if not need_pick:
            return {"actions": [self._popup_confirm_action(view, allow_mark=True, fallback_xy=(0.776, 0.532), reason="确认梦境交织共舞")]}
        cands = self._role_overlay_candidates(view)
        cands.sort(key=lambda item: (-self._popup_role_score(item[1], target), item[0]))
        if len(cands) >= 2:
            # 每次只点 1 个 mark（避免同组操作第 2 项使用 mark 报错，也避免 click_text 点到棋盘同名角色）
            remaining = [(mid, lbl) for mid, lbl in cands if lbl not in self.ctx.dance_clicked]
            if remaining:
                pick = remaining[0]
                self.ctx.dance_clicked.add(pick[1])
                return {"actions": [{"type": "click", "mark": pick[0], "reason": f"梦境交织选择「{pick[1]}」"}]}
            # 两人都点过但仍灰着，尝试重新按确认或重选
            self.ctx.dance_clicked.clear()
            return {"actions": [self._popup_confirm_action(view, allow_mark=True, fallback_xy=(0.776, 0.532), reason="确认梦境交织共舞")]}
        # 未识别够 2 名标号时，直接使用实测双卡坐标（不混用 mark）
        return {
            "actions": [
                {"type": "click", "x": 0.483, "y": 0.331, "reason": "梦境交织选择第1名共舞角色"},
                {"type": "click", "x": 0.607, "y": 0.331, "reason": "梦境交织选择第2名共舞角色"},
                self._popup_confirm_action(view, allow_mark=False, fallback_xy=(0.776, 0.532), reason="确认梦境交织共舞"),
            ]
        }

    def _handle_ranger(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        confirm_act = self._popup_confirm_action(view, allow_mark=False, fallback_xy=(0.780, 0.530), reason="确认巡海游侠任命")
        cands = self._role_overlay_candidates(view)
        if cands:
            cands.sort(key=lambda item: (-self._popup_role_score(item[1], target), item[0]))
            best = cands[0]
            return {"actions": [{"type": "click", "mark": best[0], "reason": f"巡海游侠任命「{best[1]}」"}, confirm_act]}
        return {"actions": [{"type": "click", "x": 0.483, "y": 0.330, "reason": "巡海游侠任命第1名候选"}, confirm_act]}

    def _handle_garden(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        confirm_act = self._popup_confirm_action(view, allow_mark=False, fallback_xy=(0.777, 0.555), reason="确认奇兽花园奇美拉")
        if "程序读到的奇美拉" in view.raw_text:
            chimeras = re.findall(
                r"^\s*\d+\.\s*([^\s(]+)\s*\(([0-9.]+),([0-9.]+)\):(.+)$",
                view.raw_text,
                re.M,
            )
            if chimeras:
                def _score_chimera(item: tuple[str, str, str, str]) -> tuple[int, float]:
                    name, x_s, _, desc = item
                    sc = 0
                    if target.trait and target.trait in desc:
                        sc += 25
                    for kw, w in (("幸运一击", 8), ("暴击", 6), ("攻击", 5), ("伤害", 5), ("速度", 5), ("能量", 5), ("金币", 4), ("免费刷新", 3)):
                        if kw in desc:
                            sc += w
                    return (sc, -float(x_s))

                best_name, bx, by, _ = max(chimeras, key=_score_chimera)
                return {
                    "actions": [
                        {"type": "click", "x": float(bx), "y": float(by), "reason": f"选择奇美拉「{best_name}」"},
                        confirm_act,
                    ]
                }
        if "连携效果" in view.raw_text and "第三张" in view.raw_text:
            return {"actions": [{"type": "click", "x": 0.500, "y": 0.710, "reason": "关闭遮挡的奇美拉详情面板"}]}
        cands = self._overlay_candidates(view)
        if cands:
            best = cands[0]
            return {"actions": [{"type": "click", "mark": best[0], "reason": f"选择奇美拉「{best[1]}」"}, confirm_act]}
        return {"actions": [{"type": "click", "x": 0.330, "y": 0.372, "reason": "选择左侧奇美拉卡"}, confirm_act]}

    def _handle_hack(self, view: GameView) -> dict[str, Any]:
        confirm_act = self._popup_confirm_action(view, allow_mark=False, fallback_xy=(0.777, 0.555), reason="确认骇入效果")
        options = [
            (mid, (raw or "").strip())
            for mid, raw in sorted((view.marks or {}).items())
            if "破解芯片" in (raw or "") or "数据拷贝" in (raw or "")
        ]
        if options:
            pref = next((o for o in options if "数据拷贝" in o[1]), options[0])
            return {"actions": [{"type": "click", "mark": pref[0], "reason": f"选择骇入效果「{pref[1]}」"}, confirm_act]}
        return {"actions": [{"type": "click", "x": 0.680, "y": 0.375, "reason": "选择右侧骇入效果"}, confirm_act]}

    def _handle_dragon_bond(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        confirm_act = self._popup_confirm_action(view, allow_mark=False, fallback_xy=(0.780, 0.550), reason="确认双龙吟羁绊")
        base_order = ["连击", "治疗", "召唤", "反击"]
        order = ([target.trait] + [x for x in base_order if x != target.trait]) if target.trait in base_order else base_order
        for b in order:
            m = view.mark_of(rf"^{re.escape(b)}$")
            if m is not None:
                return {"actions": [{"type": "click", "mark": m, "reason": f"双龙吟选择「{b}」"}, confirm_act]}
        return {"actions": [{"type": "click", "x": 0.610, "y": 0.330, "reason": "双龙吟选择羁绊卡"}, confirm_act]}

    def _handle_mentor(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        confirm_act = self._popup_confirm_action(view, allow_mark=False, fallback_xy=(0.780, 0.550), reason="确认从师角色")
        cands = self._role_overlay_candidates(view)
        if cands:
            cands.sort(key=lambda item: (-self._popup_role_score(item[1], target), item[0]))
            best = cands[0]
            return {"actions": [{"type": "click", "mark": best[0], "reason": f"从师选择「{best[1]}」"}, confirm_act]}
        return {"actions": [{"type": "click", "x": 0.350, "y": 0.450, "reason": "从师选择左侧角色"}, confirm_act]}

    def _handle_simple_overlay(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        pb = get_trait_playbook(target.trait)
        spec = get_trait_spec(target.trait)
        confirm_act = self._popup_confirm_action(view, allow_mark=False, fallback_xy=(0.777, 0.555), reason=f"确认{view.screen}")
        cands = self._overlay_candidates(view)
        if cands:
            def _score_item(item: tuple[int, str]) -> tuple[int, int]:
                mid, lbl = item
                base_lbl = lbl.replace("·特权", "").strip()
                sc = 0
                if spec and spec.emblem and spec.emblem in lbl:
                    sc += 100
                if target.trait and target.trait in lbl:
                    sc += 40
                if view.screen == "clara_mod" and ("0" in lbl or "免费" in lbl):
                    sc += 25
                if "财富宝钻" in lbl:
                    sc += 30
                for idx, rec in enumerate(pb.equip_recipes):
                    if rec[0] in base_lbl:
                        sc += max(10, 60 - idx * 4)
                        break
                if "·特权" in lbl:
                    sc += 12
                return (sc, -mid)

            best = max(cands, key=_score_item)
            actions: list[dict[str, Any]] = [{"type": "click", "mark": best[0], "reason": f"{view.screen} 选择「{best[1]}」"}]
            if any(k in view.raw_text for k in ("确认选择", "确认更换", "确认")):
                actions.append(confirm_act)
            return {"actions": actions}
        return {"actions": [self._popup_confirm_action(view, allow_mark=True, fallback_xy=(0.777, 0.555), reason=f"确认{view.screen}")]}

    # ── 备战阶段核心规划 ────────────────────────────────────────────────────

    def _desired_level(self, view: GameView, target: QuestTarget) -> tuple[int, int]:
        """返回 (希望升到的等级, 刷牌前至少需要的等级)。"""
        spec = get_trait_spec(target.trait)
        pb = get_trait_playbook(target.trait)
        emblems = self._emblem_bonus_on_board(view, target.trait) + len(self._emblems_in_bag(view, target.trait))
        needed_units = max(1, target.count - emblems)
        owned = self._distinct_members_owned(view, target.trait)
        missing_costs = [m.cost for m in (spec.members if spec else ()) if norm_name(m.name) not in owned]
        max_missing_cost = max(missing_costs) if missing_costs else 1
        if pb.roll_level_override is not None:
            roll_lv = max(needed_units, pb.roll_level_override)
        elif max_missing_cost >= 5 or needed_units >= 7:
            roll_lv = max(needed_units, self.cfg.min_level_to_roll_high)
        elif max_missing_cost >= 4 or needed_units >= 5:
            roll_lv = max(needed_units, self.cfg.min_level_to_roll_mid)
        else:
            roll_lv = max(needed_units, self.cfg.min_level_to_roll_low)
        want_lv = min(self.cfg.max_target_level, max(needed_units, roll_lv))
        return want_lv, min(self.cfg.max_target_level, roll_lv)

    def _reserve_gold(self, view: GameView, target: QuestTarget) -> int:
        hp = view.hp if view.hp is not None else 100
        if hp <= self.cfg.low_hp_panic:
            return 0
        if view.plane >= 3:
            emblems = self._emblem_bonus_on_board(view, target.trait)
            if self._board_trait_count(view, target.trait) < target.count and (view.pop_cap or 0) < max(1, target.count - emblems):
                return 0
            return 10 if self._board_trait_count(view, target.trait) < target.count else 20
        if view.plane == 2:
            if (view.pop_cap or 0) < target.count and (view.gold or 0) >= 30:
                return 20
            return 30 if hp <= 60 else min(self.cfg.interest_gold_cap, 40)
        return self.cfg.interest_gold_cap

    def _plan_open_box(self, view: GameView, target: QuestTarget) -> dict[str, Any] | None:
        # 1) 程序已看过的道具箱（如「- 备战席2号 简易武装箱:幸运星、生命之花、量产型装甲、轮滑鞋」），按攻略直接 take 最优件
        spec = get_trait_spec(target.trait)
        pb = get_trait_playbook(target.trait)
        eq_norms = {_norm_eq(e.name) for e in view.equipment if e.name}
        sec_m = re.search(r"###\s*备战席里还没开的道具[^\n]*\n(.*?)(?:\n###|\n##|$)", view.raw_text or "", re.S)
        if sec_m:
            for line in sec_m.group(1).splitlines():
                m = re.match(r"^\s*-\s*备战席\s*(\d+)\s*号\s*([^:：\n]+)[:：]\s*(.+?)\s*$", line)
                if not m:
                    continue
                b_idx = int(m.group(1))
                if (view.node, b_idx) in self.ctx.taken_boxes:
                    continue
                b_slot = next((u for u in view.bench if u.index == b_idx), None)
                if b_slot is not None and (b_slot.empty or not b_slot.is_item):
                    continue
                box_name = m.group(2).strip()
                opts = [x.strip() for x in re.split(r"[、,，/]", m.group(3)) if x.strip()]
                if not opts:
                    continue
                best_opt = ""
                best_score = -1
                for opt in opts:
                    on = _norm_eq(opt)
                    sc = 10
                    if spec and spec.emblem and _is_target_emblem(opt, target.trait):
                        sc = 500
                    elif spec and spec.emblem_recipes and any(
                        (on == _norm_eq(a) and _norm_eq(b) in eq_norms) or (on == _norm_eq(b) and _norm_eq(a) in eq_norms)
                        for a, b in spec.emblem_recipes
                    ):
                        sc = 400
                    elif "财富宝钻" in opt:
                        sc = 350
                    elif any(d in opt for d in DIAMOND_NAMES) and on in _emblem_components_for(target.trait):
                        sc = 300
                    elif (
                        match_idx := next(
                            (
                                r_i for r_i, (_, a, b) in enumerate(pb.equip_recipes)
                                if (on == _norm_eq(a) and _norm_eq(b) in eq_norms)
                                or (on == _norm_eq(b) and _norm_eq(a) in eq_norms)
                            ),
                            None,
                        )
                    ) is not None:
                        sc = 220 + max(0, len(pb.equip_recipes) - match_idx) * 10
                    elif on in pb.core_components(limit=3):
                        sc = 160
                    elif "星徽" in opt:
                        sc = 120
                    if sc > best_score:
                        best_score, best_opt = sc, opt
                if best_opt:
                    return {
                        "type": "take",
                        "zone": "bench",
                        "index": b_idx,
                        "text": best_opt,
                        "reason": f"从备战席{b_idx}号 {box_name} 领取 {best_opt}（评分 {best_score}）",
                    }
        # 2) 尚未查看内容的道具箱，先 open 看看
        for u in view.bench:
            if not u.empty and u.is_item and u.name and OPENABLE_BOX_RE.search(u.name):
                return {"type": "open", "zone": "bench", "index": u.index, "reason": f"开启备战席道具：{u.name}"}
        return None

    def _plan_compose_emblem(self, view: GameView, target: QuestTarget) -> dict[str, Any] | None:
        spec = get_trait_spec(target.trait)
        eqs = view.equipment
        if len(eqs) < 2:
            return None
        # 1) 永远优先合成目标星徽
        if spec and spec.emblem_recipes:
            for a_name, b_name in spec.emblem_recipes:
                na, nb = _norm_eq(a_name), _norm_eq(b_name)
                idx_a = next((e.index for e in eqs if _norm_eq(e.name) == na), None)
                idx_b = next((e.index for e in eqs if _norm_eq(e.name) == nb and e.index != idx_a), None)
                if idx_a is not None and idx_b is not None:
                    return {
                        "type": "compose",
                        "item": idx_a,
                        "onto": idx_b,
                        "reason": f"合成目标星徽 {spec.emblem}（{a_name}+{b_name}）",
                    }
        # 2) 按本任务专属战术模板合成核心战斗成品装（若持有对应钻石或一位面，保留一份星徽组件）
        pb = get_trait_playbook(target.trait)
        if not pb.equip_recipes or not view.board_units():
            return None
        has_diamond = any(any(d in e.name for d in DIAMOND_NAMES) for e in eqs)
        reserved = _emblem_components_for(target.trait) if (has_diamond or view.plane <= 1) else set()
        avoid = {_norm_eq(x) for x in pb.avoid_equips}
        counts: dict[str, int] = {}
        for e in eqs:
            ne = _norm_eq(e.name)
            counts[ne] = counts.get(ne, 0) + 1
        for prod_name, a_name, b_name in pb.equip_recipes:
            if _norm_eq(prod_name) in avoid:
                continue
            na, nb = _norm_eq(a_name), _norm_eq(b_name)
            # 校验若消耗材料会否动用受保护的最后一份星徽组件
            need_a = 2 if na == nb else 1
            if na in reserved and counts.get(na, 0) - need_a < 1:
                continue
            if na != nb and nb in reserved and counts.get(nb, 0) - 1 < 1:
                continue
            idx_a = next((e.index for e in eqs if _norm_eq(e.name) == na), None)
            idx_b = next((e.index for e in eqs if _norm_eq(e.name) == nb and e.index != idx_a), None)
            if idx_a is not None and idx_b is not None:
                return {
                    "type": "compose",
                    "item": idx_a,
                    "onto": idx_b,
                    "reason": f"按 {target.trait} 攻略合成 {prod_name}（{a_name}+{b_name}）",
                }
        return None

    def _plan_equip_emblem_or_gear(self, view: GameView, target: QuestTarget) -> dict[str, Any] | None:
        board = view.board_units()
        if not board or not view.equipment:
            return None
        avail_board = [u for u in board if u.name and norm_name(u.name) not in self.ctx.full_equip_hosts]
        if not avail_board:
            return None
        # 1) 优先穿戴目标星徽给非本羁绊的已上场角色
        emblems = self._emblems_in_bag(view, target.trait)
        if emblems:
            owners = self.ctx.equipped_emblems.get(target.trait) or set()
            cands = [
                u for u in avail_board
                if u.name and not is_member_of(u.name, target.trait) and norm_name(u.name) not in owners
            ]
            if cands:
                cands.sort(key=lambda u: (u.stars, u.cost or 1), reverse=True)
                host = cands[0]
                self.ctx.last_equip_host = norm_name(host.name)
                return {
                    "type": "equip",
                    "item": emblems[0].index,
                    "zone": host.zone,
                    "index": host.index,
                    "reason": f"给非目标角色 {host.name} 穿戴 {emblems[0].name} 以计入 {target.trait}",
                }
        # 2) 按本任务攻略分配战斗成品装（排除钻石/简易基础装/受保护星徽组件）
        reserved = _emblem_components_for(target.trait)
        pb = get_trait_playbook(target.trait)
        avoid = {_norm_eq(x) for x in pb.avoid_equips}
        combat_items = [
            e for e in view.equipment
            if _norm_eq(e.name) not in {_norm_eq(x) for x in NON_COMBAT_ITEMS}
            and _norm_eq(e.name) not in reserved
            and not _is_emblem_name(e.name)
            and not any(k in (e.category or "") for k in ("简易", "基础"))
        ]
        if combat_items:
            # 优先分配攻略里明确指定了穿戴者的成品装（即使只有 1 件也立即穿戴）
            for eq in combat_items:
                pref_hosts = pb.target_hosts_for(eq.name)
                if pref_hosts:
                    for pname in pref_hosts:
                        pn = norm_name(pname)
                        host = next((u for u in avail_board if u.name and norm_name(u.name) == pn), None)
                        if host is not None:
                            self.ctx.last_equip_host = norm_name(host.name)
                            return {
                                "type": "equip",
                                "item": eq.index,
                                "zone": host.zone,
                                "index": host.index,
                                "reason": f"按 {target.trait} 攻略将 {eq.name} 穿给 {host.name}",
                            }
            if len(combat_items) >= 2 or view.plane >= 2 or any(pb.carry_rank(u.name) > 0 for u in avail_board if u.name):
                eq = next((e for e in combat_items if _norm_eq(e.name) not in avoid), None)
                if eq is not None:
                    carry_board = [u for u in avail_board if u.name and pb.carry_rank(u.name) > 0]
                    if carry_board:
                        carry_board.sort(key=lambda u: (pb.carry_rank(u.name), u.stars, u.cost or 1), reverse=True)
                        host = carry_board[0]
                    else:
                        target_board = [u for u in avail_board if u.name and is_member_of(u.name, target.trait)]
                        pool = target_board or avail_board
                        pool.sort(key=lambda u: (u.stars, u.cost or 1), reverse=True)
                        host = pool[0]
                    self.ctx.last_equip_host = norm_name(host.name)
                    return {
                        "type": "equip",
                        "item": eq.index,
                        "zone": host.zone,
                        "index": host.index,
                        "reason": f"给主力 {host.name} 穿戴装备 {eq.name} 提升通关战力",
                    }
        # 3) 二位面起若装备栏有多余非目标星徽（如能量星徽），给非主 C 角色穿上补属性与副羁绊
        if view.plane >= 2:
            spare_emblems = [e for e in view.equipment if _is_emblem_name(e.name) and not _is_target_emblem(e.name, target.trait)]
            if spare_emblems:
                non_carry = [u for u in avail_board if u.name and pb.carry_rank(u.name) == 0]
                pool = non_carry or avail_board
                pool.sort(key=lambda u: (u.stars, u.cost or 1), reverse=True)
                host = pool[0]
                self.ctx.last_equip_host = norm_name(host.name)
                return {
                    "type": "equip",
                    "item": spare_emblems[0].index,
                    "zone": host.zone,
                    "index": host.index,
                    "reason": f"给 {host.name} 穿戴闲置 {spare_emblems[0].name} 补充战力与副羁绊",
                }
        return None

    def _safe_to_sell(self, unit: UnitSlot, target: QuestTarget) -> bool:
        if unit.empty or unit.is_item or unit.fixed or not unit.name:
            return False
        if is_member_of(unit.name, target.trait):
            return False
        if unit.name in ("认不出", "未知"):
            return False
        owners = self.ctx.equipped_emblems.get(target.trait) or set()
        if norm_name(unit.name) in owners:
            return False
        return True

    def _sell_victim(self, view: GameView, target: QuestTarget, *, allow_board: bool = False) -> UnitSlot | None:
        pb = get_trait_playbook(target.trait)
        bench_cands = [u for u in view.bench_units() if self._safe_to_sell(u, target)]
        if bench_cands:
            bench_cands.sort(key=lambda u: (1 if pb.filler_rank(u.name) > 0 else 0, u.stars, STRONG_FILLERS.get(u.name, 0), u.cost or 1))
            return bench_cands[0]
        if allow_board:
            board_cands = [u for u in view.board_units() if self._safe_to_sell(u, target) and u.stars <= 1]
            if board_cands:
                board_cands.sort(key=lambda u: (1 if pb.filler_rank(u.name) > 0 else 0, STRONG_FILLERS.get(u.name, 0), u.cost or 1))
                return board_cands[0]
        return None

    def _plan_buy(self, view: GameView, target: QuestTarget) -> list[dict[str, Any]]:
        if not view.shop:
            return []
        gold = view.gold if view.gold is not None else 0
        free_bench = len(view.empty_slots("bench"))
        owned_distinct = self._distinct_members_owned(view, target.trait)
        spec = get_trait_spec(target.trait)
        pb = get_trait_playbook(target.trait)
        pop_cur = view.pop_cur if view.pop_cur is not None else len(view.board_units())
        pop_cap = view.pop_cap if view.pop_cap is not None else 4
        reserve = self._reserve_gold(view, target)

        scored: list[tuple[int, int, Any, bool]] = []
        for s in view.shop:
            if s.empty or s.is_equip or s.is_item or not s.name:
                continue
            cost = _estimate_shop_cost(s.cost)
            nn = norm_name(s.name)
            carry_bonus = pb.carry_rank(s.name) * 8
            if is_member_of(s.name, target.trait):
                if nn not in owned_distinct:
                    scored.append((200 + cost * 5 + carry_bonus, s.slot, s, True))
                else:
                    copies = view.count_copies_equiv(lambda u, k=nn: norm_name(u.name) == k)
                    if copies < 9 and gold >= max(cost, reserve if (view.plane <= 1 and carry_bonus == 0) else 0):
                        scored.append((110 + cost * 3 + carry_bonus, s.slot, s, False))
            elif pb.filler_rank(s.name) > 0 and gold >= cost:
                if (view.plane <= 2 and pop_cur < pop_cap) or gold >= reserve + cost or pb.carry_rank(s.name) > 0:
                    scored.append((72 + pb.filler_rank(s.name) * 2 + carry_bonus, s.slot, s, False))
            elif view.plane <= 1 and pop_cur < pop_cap and STRONG_FILLERS.get(s.name, 0) >= 14 and gold >= cost:
                scored.append((55 + STRONG_FILLERS.get(s.name, 0), s.slot, s, False))
            elif view.plane <= 1 and self._board_trait_count(view, target.trait) < 3 and any(is_member_of(s.name, t.trait) for t in self._unfinished() if t.trait != target.trait):
                if gold >= max(cost, reserve + cost):
                    scored.append((45, s.slot, s, False))
            elif spec and self._board_trait_count(view, target.trait) < target.count and pop_cur < pop_cap and gold >= cost:
                # 人口没填满且缺战力，买张便宜卡撑场
                if cost <= 2:
                    scored.append((30, s.slot, s, False))

        if not scored:
            return []
        scored.sort(key=lambda x: (x[0], -x[1]), reverse=True)
        prio, _, best, is_missing_target = scored[0]
        cost = _estimate_shop_cost(best.cost)

        # 缺核心新成员时允许卖非目标备战席凑钱或腾格
        if is_missing_target:
            actions: list[dict[str, Any]] = []
            if free_bench <= 0:
                if not self.cfg.allow_sell_filler_for_target:
                    return []
                victim = self._sell_victim(view, target, allow_board=False)
                if victim is None:
                    return []
                actions.append({"type": "sell", "zone": victim.zone, "index": victim.index, "reason": f"为购入目标成员 {best.name} 腾格"})
            if gold < cost and not actions:
                if not self.cfg.allow_sell_filler_for_target:
                    return []
                victim = self._sell_victim(view, target, allow_board=(view.plane >= 2))
                if victim is None:
                    return []
                actions.append({"type": "sell", "zone": victim.zone, "index": victim.index, "reason": f"为购入目标成员 {best.name} 凑钱"})
            if gold >= cost or actions:
                actions.append({"type": "buy", "slot": best.slot, "reason": f"购入缺失目标成员 {best.name} ({target.trait})"})
            return actions

        if free_bench <= 1 or gold < cost:
            return []
        if prio < 55 and gold < reserve + cost:
            return []
        return [{"type": "buy", "slot": best.slot, "reason": f"购入 {best.name}"}]

    def _plan_deploy(self, view: GameView, target: QuestTarget) -> list[dict[str, Any]]:
        spec = get_trait_spec(target.trait)
        board = view.board_units()
        bench = view.bench_units()
        if not bench:
            return []
        board_norms = {norm_name(u.name) for u in board if u.name}
        pop_cur = view.pop_cur if view.pop_cur is not None else len(board)
        pop_cap = view.pop_cap if view.pop_cap is not None else 4
        empty_front = view.empty_slots("front")
        empty_back = view.empty_slots("back")
        empty_bench = view.empty_slots("bench")

        def want_slot(pref_pos: str, legal_pos: str) -> tuple[str, int] | None:
            can_front = legal_pos in ("前台", "前后台", "")
            can_back = legal_pos in ("后台", "前后台", "")
            if pref_pos == "前台" and can_front and empty_front:
                return "front", empty_front[0].index
            if pref_pos == "后台" and can_back and empty_back:
                return "back", empty_back[0].index
            if can_front and empty_front:
                return "front", empty_front[0].index
            if can_back and empty_back:
                return "back", empty_back[0].index
            return None

        # 1) 优先上阵尚未上场的「不同名」目标成员
        pb = get_trait_playbook(target.trait)
        missing_on_board = [
            u for u in bench
            if u.name and is_member_of(u.name, target.trait) and norm_name(u.name) not in board_norms and not u.fixed
        ]
        missing_on_board.sort(key=lambda u: (pb.carry_rank(u.name), u.stars, u.cost or 1), reverse=True)
        for cand in missing_on_board:
            mi = spec.member(cand.name) if spec else None
            legal_pos = mi.position if mi else (cand.position or "前后台")
            pref_pos = pb.position_for(cand.name) or legal_pos
            if pop_cur < pop_cap:
                slot = want_slot(pref_pos, legal_pos)
                if slot is not None:
                    sig = ("bench", cand.index, slot[0], slot[1], norm_name(cand.name))
                    if sig in self.ctx.failed_moves:
                        continue
                    self.ctx.last_sent_move = sig
                    return [{
                        "type": "move",
                        "zone": "bench",
                        "index": cand.index,
                        "to_zone": slot[0],
                        "to_index": slot[1],
                        "reason": f"部署目标成员 {cand.name} ({target.trait})",
                    }]
            # 人口已满：换下场上一个非目标低价值角色（严格遵守前后排合法性）
            owners = self.ctx.equipped_emblems.get(target.trait) or set()
            swappable = [
                u for u in board
                if u.name and not u.fixed and not is_member_of(u.name, target.trait)
            ]
            if swappable:
                def _swap_sort_key(u: UnitSlot) -> tuple[int, int, int, int, int, int]:
                    return (
                        0 if _zone_matches(legal_pos, u.zone) else 1,
                        1 if norm_name(u.name) in owners else 0,
                        1 if pb.carry_rank(u.name) > 0 else 0,
                        1 if pb.filler_rank(u.name) > 0 else 0,
                        u.stars,
                        u.cost or 1,
                    )
                swappable.sort(key=_swap_sort_key)
                # 1a) 同区域直接替换
                for out in swappable:
                    if not _zone_matches(legal_pos, out.zone):
                        continue
                    sig = ("bench", cand.index, out.zone, out.index, norm_name(cand.name))
                    if sig in self.ctx.failed_moves:
                        continue
                    self.ctx.last_sent_move = sig
                    return [{
                        "type": "move",
                        "zone": "bench",
                        "index": cand.index,
                        "to_zone": out.zone,
                        "to_index": out.index,
                        "reason": f"用目标成员 {cand.name} 替换 {out.name} 以推进 {target.trait}",
                    }]
                # 1b) 跨区域（如后台专属白露替换前台灵砂）：先下场至空备战席，再把目标上到合法空位
                legal_slot = want_slot(pref_pos, legal_pos)
                if legal_slot is not None and empty_bench:
                    out = swappable[0]
                    bench_slot = empty_bench[0].index
                    sig = (out.zone, out.index, "bench", bench_slot, norm_name(out.name))
                    if sig not in self.ctx.failed_moves:
                        self.ctx.last_sent_move = sig
                        return [
                            {
                                "type": "move",
                                "zone": out.zone,
                                "index": out.index,
                                "to_zone": "bench",
                                "to_index": bench_slot,
                                "reason": f"下场 {out.name} 腾出人口给 {cand.name}",
                            },
                            {
                                "type": "move",
                                "zone": "bench",
                                "index": cand.index,
                                "to_zone": legal_slot[0],
                                "to_index": legal_slot[1],
                                "reason": f"部署目标成员 {cand.name} ({target.trait}) 至合法{legal_pos}",
                            },
                        ]

        # 2) 人口还有空位：上阵最强非固定备战席角色稳战力（严格遵守前后排合法性）
        if pop_cur < pop_cap and (empty_front or empty_back):
            fillers = [
                u for u in bench
                if u.name and not u.fixed and not u.is_item and norm_name(u.name) not in board_norms
            ]
            fillers.sort(
                key=lambda u: (
                    1 if is_member_of(u.name, target.trait) else 0,
                    pb.carry_rank(u.name),
                    pb.filler_rank(u.name),
                    u.stars,
                    STRONG_FILLERS.get(u.name, 0),
                    u.cost or 1,
                ),
                reverse=True,
            )
            for cand in fillers:
                mi = spec.member(cand.name) if spec else None
                legal_pos = mi.position if mi else (cand.position or "前后台")
                pref_pos = pb.position_for(cand.name) or legal_pos
                slot = want_slot(pref_pos, legal_pos)
                if slot is not None:
                    sig = ("bench", cand.index, slot[0], slot[1], norm_name(cand.name))
                    if sig in self.ctx.failed_moves:
                        continue
                    self.ctx.last_sent_move = sig
                    return [{
                        "type": "move",
                        "zone": "bench",
                        "index": cand.index,
                        "to_zone": slot[0],
                        "to_index": slot[1],
                        "reason": f"填满人口：部署 {cand.name}",
                    }]
        return []

    def _plan_sell_for_interest(self, view: GameView, target: QuestTarget) -> dict[str, Any] | None:
        gold = view.gold
        if gold is None or gold >= self.cfg.interest_gold_cap:
            return None
        need = 10 - (gold % 10)
        if need > 3:
            return None
        victim = self._sell_victim(view, target, allow_board=False)
        if victim is None or victim.stars > 1:
            return None
        # 只卖 1 星非目标打工卡去卡 10 金利息整点
        est = victim.cost or 1
        if est >= need:
            return {"type": "sell", "zone": victim.zone, "index": victim.index, "reason": f"出售 {victim.name} 凑整吃利息"}
        return None

    def _plan_clear_bench_overflow(self, view: GameView, target: QuestTarget) -> dict[str, Any] | None:
        """备战席已满且存在暂放角色时，点「出战」会被游戏永久拦截；优先出售非目标备战席角色腾格。"""
        lt = view.last_tool_text or ""
        rt = view.raw_text or ""
        removed_m = re.search(r"\(相比上一轮已移除:([^)]*)\)", lt)
        removed_overflow = bool(removed_m and "备战席已满" in removed_m.group(1))
        overflow = (
            ("备战席已满" in lt and not removed_overflow)
            or ("界面提示「备战席已满」" in rt and not removed_overflow and len(view.bench_units()) >= 9)
        )
        if not overflow:
            return None
        victim = self._sell_victim(view, target, allow_board=False)
        if victim is not None:
            return {
                "type": "sell",
                "zone": victim.zone,
                "index": victim.index,
                "reason": f"备战席已满阻塞出战，出售 {victim.name} 腾出空位",
            }
        # 备战席全是目标成员时，出售一个场上已有同名拷贝的最低星/最低费重复卡
        board_norms = {norm_name(u.name) for u in view.board_units() if u.name}
        dups = [
            u for u in view.bench_units()
            if u.name and not u.is_item and not u.fixed and norm_name(u.name) in board_norms
        ]
        if dups:
            dups.sort(key=lambda u: (u.stars, u.cost or 1))
            v = dups[0]
            return {
                "type": "sell",
                "zone": v.zone,
                "index": v.index,
                "reason": f"备战席已满阻塞出战，出售重复卡 {v.name} 腾出空位",
            }
        return None

    def _prepare(self, view: GameView, target: QuestTarget) -> dict[str, Any]:
        # 0) 备战席已满阻塞出战时，第一时间卖一张非目标备战席角色腾格（防止 ready 无限失败）
        clr = self._plan_clear_bench_overflow(view, target)
        if clr is not None:
            return {"actions": [clr]}

        # 1) 开启/领取备战席道具箱（如简易武装箱、星徽秘典）
        box = self._plan_open_box(view, target)
        if box is not None:
            return {"actions": [box]}

        # 2) 合成目标星徽
        comp = self._plan_compose_emblem(view, target)
        if comp is not None:
            return {"actions": [comp]}

        # 3) 穿戴目标星徽或战斗装备
        eq = self._plan_equip_emblem_or_gear(view, target)
        if eq is not None:
            return {"actions": [eq]}

        # 4) 购买缺失的目标成员 / 升星 / 稳战力打工卡
        buys = self._plan_buy(view, target)
        if buys:
            return {"actions": buys}

        # 5) 部署目标成员并填满人口
        deps = self._plan_deploy(view, target)
        if deps:
            return {"actions": deps}

        # 6) 升级买经验（凑够目标人口与 4/5 费刷新概率；按可用预算一次合批，避免耗尽 prepare 决策轮次）
        gold_unreadable = "金币 认不出" in (view.last_tool_text or "")
        gold = 0 if gold_unreadable else (view.gold if view.gold is not None else 0)
        lv = view.level if view.level is not None else 1
        want_lv, roll_lv = self._desired_level(view, target)
        reserve = self._reserve_gold(view, target)
        cur_trait_cnt = self._board_trait_count(view, target.trait)
        if lv < want_lv and gold >= 4:
            urgent_pop = (view.pop_cap or 0) < max(1, target.count - self._emblem_bonus_on_board(view, target.trait)) and view.plane >= 2
            force_lv = view.plane >= 3 and cur_trait_cnt < target.count
            spendable = gold if (force_lv or (view.hp or 100) <= self.cfg.low_hp_panic) else max(0, gold - reserve)
            if gold >= reserve + 4 or (urgent_pop and gold >= 24) or force_lv:
                if urgent_pop and spendable < 4:
                    spendable = max(0, gold - 20)
                max_afford = max(1, spendable // 4)
                if view.exp_cur is not None and view.exp_need is not None and view.exp_need > view.exp_cur:
                    need_clicks = (view.exp_need - view.exp_cur + 3) // 4
                    times = max(1, min(max_afford, need_clicks, 5))
                else:
                    times = max(1, min(max_afford, 3))
                return {"actions": [{"type": "buy_exp", "times": times, "reason": f"升经验×{times}至目标等级 {want_lv}（当前 {lv}，{target.trait} {cur_trait_cnt}/{target.count}）"}]}

        # 7) 刷新搜牌找缺失的目标成员（若人数已达标但二位面起低血量/经济富余，也刷新追升星稳通关）
        spec = get_trait_spec(target.trait)
        total_possible = len(spec.members) if spec else target.count
        owned_distinct = len(self._distinct_members_owned(view, target.trait))
        missing_needed = max(0, target.count - self._emblem_bonus_on_board(view, target.trait) - owned_distinct)
        rc = view.refresh_cost or 2
        if missing_needed > 0 and owned_distinct < total_possible:
            if view.free_refreshes > 0:
                return {"actions": [{"type": "refresh", "reason": f"免费刷新寻找缺失的 {target.trait} 成员（已拥有 {owned_distinct}/{target.count}）"}]}
            if not gold_unreadable and lv >= roll_lv and gold >= reserve + rc:
                return {"actions": [{"type": "refresh", "reason": f"等级 {lv} 主动刷新寻找 {target.trait} 缺失成员（{cur_trait_cnt}/{target.count}）"}]}
            if not gold_unreadable and (view.hp or 100) <= self.cfg.low_hp_panic and gold >= rc:
                return {"actions": [{"type": "refresh", "reason": f"低血量搜牌补强 {target.trait}"}]}
        elif view.plane >= 2 and cur_trait_cnt >= target.count:
            if view.free_refreshes > 0:
                return {"actions": [{"type": "refresh", "reason": f"免费刷新追升星补强 {target.trait}"}]}
            if not gold_unreadable and (view.hp or 100) <= self.cfg.low_hp_panic and gold >= rc:
                return {"actions": [{"type": "refresh", "reason": f"低血量搜牌追升星稳通关（{target.trait} {cur_trait_cnt}/{target.count}）"}]}
            if not gold_unreadable and lv >= roll_lv and gold >= reserve + rc + 4:
                return {"actions": [{"type": "refresh", "reason": f"富余经济刷新追升星补强 {target.trait}"}]}

        # 8) 顺手凑整吃利息
        sell_int = self._plan_sell_for_interest(view, target)
        if sell_int is not None:
            return {"actions": [sell_int]}

        # 9) 记录出战前各任务实时人数（兜底校验）；最终首领未达成任何未完成任务时直接重开
        unfinished = self._unfinished()
        for t in unfinished:
            self.ctx.last_ready_counts[t.trait] = self._board_trait_count(view, t.trait)
        if view.node == "3-7" and unfinished and not any(
            self.ctx.last_ready_counts.get(t.trait, 0) >= t.count for t in unfinished
        ):
            return self._request_restart(view, "3-7 最终首领未达成任何未完成任务目标")
        return {"actions": [{"type": "ready", "reason": f"出战（目标 {target.trait} {cur_trait_cnt}/{target.count}）"}]}

    # ── 通用弹窗与默认界面 ──────────────────────────────────────────────────

    def _handle_default_click(self, view: GameView) -> dict[str, Any]:
        if view.screen == "quit_dialog":
            if self.ctx.want_restart and self.cfg.auto_restart:
                m_quit = view.mark_of(r"(放弃|结束)并结算")
                self.ctx.restarts_used += 1
                reason = self.ctx.restart_reason or "主动重开"
                self.ctx.reset_run(keep_restarts=True, reason=f"abandoned:{reason}")
                if m_quit is not None:
                    return {"actions": [{"type": "click", "mark": m_quit, "reason": f"确认放弃并结算：{reason}"}]}
                return {"actions": [{"type": "click_text", "text": "放弃并结算", "reason": f"确认放弃并结算：{reason}"}]}
            return {"actions": [{"type": "key", "key": "escape", "reason": "关掉中断确认框"}]}
        if view.screen == "tap_continue":
            return {"actions": [{"type": "click_text", "text": "点击空白处继续", "reason": "继续过场"}]}
        if view.screen == "difficulty":
            m_start = view.mark_of(r"开始对局")
            if m_start is not None:
                return {"actions": [{"type": "click", "mark": m_start, "reason": "开始对局"}]}
            return {"actions": [{"type": "click_text", "text": "开始对局", "reason": "开始对局"}]}
        if view.screen == "home":
            m = view.mark_of(r"开始|进入|标准博弈|货币战争")
            if m is not None:
                return {"actions": [{"type": "click", "mark": m, "reason": "从主页进入货币战争"}]}
        if view.screen == "mode_select":
            m_std = view.mark_of(r"^标准博弈$")
            actions: list[dict[str, Any]] = []
            if m_std is not None:
                actions.append({"type": "click", "mark": m_std, "reason": "选择标准博弈模式"})
            else:
                actions.append({"type": "click_text", "text": "标准博弈", "reason": "选择标准博弈模式"})
            actions.append({"type": "click_text", "text": "进入标准博弈", "reason": "进入标准博弈"})
            return {"actions": actions}
        if view.screen == "mode_resume":
            if self.ctx.want_restart and self.cfg.auto_restart:
                return self._request_restart(view, self.ctx.restart_reason or "重新开局")
            m = view.mark_of(r"继续进度|继续")
            if m is not None:
                return {"actions": [{"type": "click", "mark": m, "reason": "继续当前对局"}]}
            return {"actions": [{"type": "click_text", "text": "继续进度", "reason": "继续当前对局"}]}
        if view.screen == "abandon_confirm":
            if self.ctx.want_restart and self.cfg.auto_restart:
                self.ctx.restarts_used += 1
                reason = self.ctx.restart_reason or "主动重开"
                self.ctx.reset_run(keep_restarts=True, reason=f"abandoned:{reason}")
                return {"actions": [{"type": "click", "x": ABANDON_CONFIRM_POINT[0], "y": ABANDON_CONFIRM_POINT[1], "reason": "确认放弃并结算以重新开局"}]}
            return self._pause("出现放弃并结算确认框，但未处于重开流程，已暂停")
        if view.screen == "spotlight_info":
            return {"actions": [{"type": "click", "x": SPOTLIGHT_INFO_CLOSE[0], "y": SPOTLIGHT_INFO_CLOSE[1], "reason": "关闭主角光环与奇遇详情"}]}
        if view.screen == "spotlight_replace":
            m_cancel = view.mark_of(r"取消|保留")
            if m_cancel is not None:
                return {"actions": [{"type": "click", "mark": m_cancel, "reason": "保留当前主角光环"}]}
            return {"actions": [{"type": "click_text", "text": "取消", "reason": "保留当前主角光环"}]}
        return self._pause(f"未识别或未适配界面 `{view.screen or 'unknown'}`，暂停保留现场")

    def _wrap_decision(self, view: GameView, res: dict[str, Any]) -> dict[str, Any]:
        if "analysis" in res and isinstance(res["analysis"], str) and res["analysis"].strip():
            return res
        actions = res.get("actions") or []
        summary = "；".join(str(a.get("reason") or a.get("type") or "") for a in actions[:3] if isinstance(a, dict))
        snap = self.progress.snapshot(self.cfg)
        analysis = (
            f"[trait_quest:{self.ctx.target_trait}({self.ctx.target_count}) "
            f"{snap['done']}/{snap['total']}|{view.screen or 'unknown'}] {summary or '执行下一步操作'}"
        )
        return {"analysis": analysis, **res}

    # ── 对外入口 ────────────────────────────────────────────────────────────

    def decide(self, view: GameView) -> tuple[str, dict[str, Any]]:
        self._sync_facts(view)

        if view.screen and view.screen not in KNOWN_SCREENS:
            self.ctx.unknown_streak += 1
            if view.screen == "other" and self.ctx.unknown_streak < self.cfg.max_unknown_steps:
                return "act", self._wrap_decision(
                    view,
                    {"actions": [{"type": "wait", "seconds": 1.5, "reason": f"等待过场结束 ({self.ctx.unknown_streak}/{self.cfg.max_unknown_steps})"}]},
                )
            return "act", self._wrap_decision(view, self._pause(f"遇到未适配界面 `{view.screen}`，暂停保留现场"))
        self.ctx.unknown_streak = 0

        if view.plane == 1:
            banned = self._check_banned(view)
            if banned:
                return "act", self._wrap_decision(view, self._request_restart(view, banned))

        if self.ctx.want_restart and view.screen == "prepare":
            return "act", self._wrap_decision(view, self._request_restart(view, self.ctx.restart_reason or "主动重开"))

        # 新对局清理上局上下文
        if view.screen in ("home", "mode_select", "difficulty") and (self.ctx.last_node or self.ctx.want_restart):
            self.ctx.reset_run(keep_restarts=True, reason=f"new_run_screen:{view.screen}")
        elif view.screen == "environment_choice" and not self.ctx.want_restart and self.ctx.last_node not in ("", "1-1"):
            self.ctx.reset_run(keep_restarts=True, reason="new_run_environment_choice")

        if view.screen != "environment_choice":
            self.ctx.pending_portal_pick = ""
            self.ctx.pending_portal_confirm = False
        if view.screen != "spotlight_choice":
            self.ctx.spotlight_refreshes_done = 0
        if view.screen != "dance":
            self.ctx.dance_clicked.clear()

        target = self._update_target(view)

        if view.screen == "environment_choice":
            res = self._handle_environment_choice(view)
        elif view.screen == "strategy_choice":
            res = self._handle_strategy_choice(view, target)
        elif view.screen == "spotlight_choice":
            res = self._handle_spotlight_choice(view, target)
        elif view.screen == "supply":
            res = self._handle_supply(view, target)
        elif view.screen == "encounter_choice":
            res = self._handle_encounter_choice(view, target)
        elif view.screen == "tea_break":
            res = self._handle_tea_break(view)
        elif view.screen == "black_market":
            res = self._handle_black_market(view, target)
        elif view.screen == "rail_shop":
            res = {"actions": [{"type": "click", "x": BLACK_MARKET_CLOSE[0], "y": BLACK_MARKET_CLOSE[1], "reason": "关闭开拓商店返回备战"}]}
        elif view.screen == "dance":
            res = self._handle_dance(view, target)
        elif view.screen == "ranger":
            res = self._handle_ranger(view, target)
        elif view.screen == "garden":
            res = self._handle_garden(view, target)
        elif view.screen == "hack":
            res = self._handle_hack(view)
        elif view.screen == "dragon_bond":
            res = self._handle_dragon_bond(view, target)
        elif view.screen == "mentor":
            res = self._handle_mentor(view, target)
        elif view.screen in ("clara_mod", "equipment_reward", "privilege_choice"):
            res = self._handle_simple_overlay(view, target)
        elif view.screen == "prepare":
            res = self._prepare(view, target)
        else:
            res = self._handle_default_click(view)

        actions = [a for a in (res.get("actions") or []) if isinstance(a, dict)]
        norm_actions = [
            (
                a.get("type"),
                a.get("text"),
                a.get("key"),
                a.get("x"),
                a.get("y"),
                a.get("slot"),
                a.get("zone"),
                a.get("index"),
                a.get("to_zone"),
                a.get("to_index"),
                a.get("item"),
                a.get("onto"),
            )
            for a in actions
        ]
        if view.screen == "prepare" and len(actions) == 1 and actions[0].get("type") == "refresh":
            shop_sig = tuple(s.name for s in view.shop if not s.empty)
            sig = f"{view.screen}:{norm_actions}:{view.gold}:{shop_sig}"
        else:
            sig = f"{view.screen}:{norm_actions}"
        if sig == self.ctx.last_action_sig and view.screen == self.ctx.last_screen:
            self.ctx.screen_streak += 1
        else:
            self.ctx.last_action_sig = sig
            self.ctx.last_screen = view.screen
            self.ctx.screen_streak = 1

        if self.ctx.screen_streak > self.cfg.max_screen_streak:
            self.ctx.screen_streak = 0
            return "act", self._wrap_decision(view, self._pause(f"在 `{view.screen}` 连续执行相同动作超过 {self.cfg.max_screen_streak} 次，熔断暂停"))

        return "act", self._wrap_decision(view, res)

    def status(self, view: GameView | None = None) -> dict[str, Any]:
        snap = self.progress.snapshot(self.cfg)
        out: dict[str, Any] = {
            "mode": "trait_quest",
            "target_trait": self.ctx.target_trait,
            "target_count": self.ctx.target_count,
            "last_node": self.ctx.last_node,
            "best_board_counts": dict(self.ctx.best_board_counts),
            "want_restart": self.ctx.want_restart,
            "restarts_used": self.ctx.restarts_used,
            "progress": snap,
        }
        if view is not None and self.ctx.target_trait:
            out["current_board_count"] = self._board_trait_count(view, self.ctx.target_trait)
        return out
