"""三星翡翠速刷核心状态机。

8 阶段流转（G1 战力过渡 + 二位面首领前凹社交光环 + 千星滚动漏斗）：
1. REROLL_START：开局挑选光环/千星/高经济投资环境，检查禁用奇遇伙伴/词条；不满足且 auto_restart=True 时放弃重开。
2. TRANSITION：选定开局环境后立即开启侦察，极简过渡保经济，提前购入千星成员与知更鸟•晴歌，1-4 起主动刷水鸟。
3. G1_COMBAT：拿到好开局与水鸟后，交给内置 G1 规则引擎打战力与经济（幕后茶歇仍一律回血），稳血推进到第二位面首领前。
4. FIND_WATER_BIRD_SPOTLIGHT：到 2-9 首领前的主角光环界面才给知更鸟•晴歌（绝非同谐鸟知更鸟）重投入凹社交达人/社交大师光环。
5. SURVIVE_FOR_5_COST：拿到社交光环后（无论是否有采购专员）保持水鸟上场，囤千星成员、升 6/7 级、刷新滚雪球找翡翠与 5 费。
6. ROLL_JADE_3STAR：采购专员 + 社交光环 + 5 费锚点齐备！锚点放备战席 1 号位，锁保护水鸟与翡翠，对轴刷新直达 3 星翡翠。
7. MONEY_LOOP：3 星翡翠后接入 MoneyLoopPlanner（黑市投影仪 + 阿哈 + 6 千星倒转刷钱）。
8. SIXTEEN_TRAITS：资金充足后接入 SixteenTraitsPlanner（财富宝钻 + 星徽/熔炉凑 16 羁绊）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .config import JadeFarmConfig
from .knowledge import (
    ASTROPOLIS_ROLES,
    AVOID_KEYWORDS,
    ECONOMY_KEYWORDS,
    ELATION_ROLES,
    FIVE_COST_ROLES,
    ITEM_PERFECT_PROJECTOR,
    JADE,
    SURVIVE_KEYWORDS,
    SUSTAIN_ROLES,
    TRANSITION_PREFERRED,
    WATER_BIRD,
    is_aha,
    is_five_cost_role,
    is_harmony_bird,
    is_jade,
    is_social_spotlight,
    is_specialist_augment,
    is_water_bird,
    norm_name,
)
from .parser import ChoiceCard, GameView, UnitSlot
from .planners import MoneyLoopPlanner, SixteenTraitsPlanner, is_protected_unit_name
from .sync_tracker import RefreshSyncTracker

PREPARE_ONLY_ACTIONS = frozenset((
    "buy", "sell", "move", "refresh", "roll", "buy_exp",
    "ready", "compose", "equip", "open", "take", "open_crystals",
))

# 主角光环选择界面实测坐标（与 cwagent.orchestrator.screens.SPOTLIGHT_LAYOUT 保持一致）
SPOTLIGHT_CARD_LEFT = (0.21, 0.45)
SPOTLIGHT_CARD_RIGHT = (0.78, 0.45)
SPOTLIGHT_REFRESH_LEFT = (0.245, 0.714)
SPOTLIGHT_REFRESH_RIGHT = (0.806, 0.716)
SPOTLIGHT_CENTER_DROP = (0.500, 0.407)
SPOTLIGHT_CONFIRM = (0.504, 0.882)
SPOTLIGHT_RETURN_PREPARE = (0.922, 0.060)
SPOTLIGHT_FRONT_COORDS = (
    (0.417, 0.574), (0.474, 0.574), (0.528, 0.574), (0.583, 0.574),
)
SPOTLIGHT_BACK_COORDS = (
    (0.370, 0.700), (0.422, 0.700), (0.474, 0.700),
    (0.528, 0.700), (0.583, 0.700), (0.630, 0.700),
)
# 放弃并结算（与 cwagent.orchestrator.loop.ABANDON_* 保持一致）
ABANDON_POINT = (0.727, 0.889)
ABANDON_CONFIRM_POINT = (0.51, 0.687)
BLACK_MARKET_CLOSE = (0.006, 0.011)
SPOTLIGHT_INFO_CLOSE = (0.970, 0.060)

KNOWN_SCREENS = frozenset((
    "prepare",
    "environment_choice",
    "strategy_choice",
    "encounter_choice",
    "supply",
    "tea_break",
    "spotlight_choice",
    "spotlight_info",
    "spotlight_replace",
    "black_market",
    "rail_shop",
    "difficulty",
    "home",
    "mode_select",
    "mode_resume",
    "abandon_confirm",
    "quit_dialog",
    "tap_continue",
))

# G1 战力阶段交棒给内置 G1 规则引擎的界面；茶歇回血、重开等安全流程仍由 jade_farm 处理
G1_DELEGATE_SCREENS = frozenset(("prepare", "supply", "encounter_choice", "spotlight_choice"))


class JadePhase(str, Enum):
    REROLL_START = "reroll_start"
    TRANSITION = "transition"
    G1_COMBAT = "g1_combat"
    FIND_WATER_BIRD_SPOTLIGHT = "find_water_bird_spotlight"
    SURVIVE_FOR_5_COST = "survive_for_5_cost"
    ROLL_JADE_3STAR = "roll_jade_3star"
    MONEY_LOOP = "money_loop"
    SIXTEEN_TRAITS = "sixteen_traits"


def _node_key(node: str) -> tuple[int, int]:
    m = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", node or "")
    if not m:
        return (0, 0)
    return (int(m.group(1)), int(m.group(2)))


@dataclass
class MachineContext:
    """单局持久状态。"""

    phase: JadePhase = JadePhase.REROLL_START
    specialist_acquired: bool = False
    specialist_period: int = 0
    social_acquired: bool = False
    jade_3star_done: bool = False
    sync: RefreshSyncTracker = field(default_factory=lambda: RefreshSyncTracker(5, 2))
    pending_refresh_ctx: dict[str, bool] | None = None
    pending_strategy_pick: str = ""
    pending_social_pick: bool = False
    pending_portal_pick: str = ""
    pending_portal_confirm: bool = False
    spotlight_rerolls_used: int = 0
    spotlight_gold_spent: int = 0
    spotlight_deploy_retries: int = 0
    restarts_used: int = 0
    want_restart: bool = False
    restart_reason: str = ""
    last_node: str = ""
    last_screen: str = ""
    screen_streak: int = 0
    unknown_streak: int = 0
    last_action_sig: str = ""
    run_seq: int = 0
    last_reset_reason: str = ""

    def reset_run(self, *, keep_restarts: bool = True, reason: str = "") -> None:
        restarts = self.restarts_used if keep_restarts else 0
        self.phase = JadePhase.REROLL_START
        self.specialist_acquired = False
        self.specialist_period = 0
        self.social_acquired = False
        self.jade_3star_done = False
        self.sync = RefreshSyncTracker(5, 2)
        self.pending_refresh_ctx = None
        self.pending_strategy_pick = ""
        self.pending_social_pick = False
        self.pending_portal_pick = ""
        self.pending_portal_confirm = False
        self.spotlight_rerolls_used = 0
        self.spotlight_gold_spent = 0
        self.spotlight_deploy_retries = 0
        self.restarts_used = restarts
        self.want_restart = False
        self.restart_reason = ""
        self.last_node = ""
        self.last_screen = ""
        self.screen_streak = 0
        self.unknown_streak = 0
        self.last_action_sig = ""
        self.run_seq += 1
        self.last_reset_reason = reason


class JadeFarmStateMachine:
    """纯规则状态机：输入 GameView -> 输出 (tool_name, tool_args)。"""

    def __init__(self, cfg: JadeFarmConfig | None = None) -> None:
        self.cfg = cfg or JadeFarmConfig()
        self.ctx = MachineContext()
        self.money_planner = MoneyLoopPlanner()
        self.traits_planner = SixteenTraitsPlanner(self.cfg)

    def _pause(self, reason: str) -> dict[str, Any]:
        return {"actions": [{"type": "pause", "reason": reason}]}

    def _enter_choice_to_restart(self, view: GameView, reason: str) -> dict[str, Any]:
        """在不能直接按 Esc 退出的选择界面（如 environment_choice），先任意选一项进入备战后再按 Esc 放弃。"""
        if not self.cfg.auto_restart:
            return self._pause(f"未达成开局条件（{reason}），当前 auto_restart=False，已暂停待人工处理")
        if self.ctx.restarts_used >= self.cfg.max_restarts:
            return self._pause(f"已达最大自动重开次数 ({self.cfg.max_restarts})：{reason}")
        self.ctx.want_restart = True
        self.ctx.restart_reason = reason
        if not view.choices:
            return self._pause(f"需要进入备战后再退出重开（{reason}），但未识别到可选卡片")
        pick = next((c for c in view.choices if c.mark is not None), view.choices[0])
        if pick.mark is not None:
            return {
                "actions": [
                    {
                        "type": "click",
                        "mark": pick.mark,
                        "reason": f"暂选「{pick.title}」进入备战后再按 Esc 退出重开：{reason}",
                    },
                    {"type": "wait", "seconds": 0.65, "reason": "等待确认按钮激活"},
                    {
                        "type": "click_text",
                        "text": "确认",
                        "reason": "确认进入备战以便退出重开",
                    },
                ]
            }
        return {
            "actions": [
                {
                    "type": "click_text",
                    "text": pick.title,
                    "reason": f"暂选「{pick.title}」进入备战后再按 Esc 退出重开：{reason}",
                },
                {"type": "wait", "seconds": 0.65, "reason": "等待确认按钮激活"},
                {
                    "type": "click_text",
                    "text": "确认",
                    "reason": "确认进入备战以便退出重开",
                },
            ]
        }

    def _request_restart(self, view: GameView, reason: str) -> dict[str, Any]:
        if not self.cfg.auto_restart:
            return self._pause(f"未达成开局条件（{reason}），当前 auto_restart=False，已暂停待人工处理")
        if self.ctx.restarts_used >= self.cfg.max_restarts:
            return self._pause(f"已达最大自动重开次数 ({self.cfg.max_restarts})：{reason}")
        self.ctx.want_restart = True
        self.ctx.restart_reason = reason
        # 投资环境等开局界面按 Esc 无法退出，先随便选一项进备战
        if view.screen == "environment_choice":
            return self._enter_choice_to_restart(view, reason)
        # 若在备战/选择等局内界面且有「放弃/结束并结算」标号，直接点；否则按 Esc 弹「是否中断挑战」
        m_end = view.mark_of(r"(结束|放弃)并结算")
        if m_end is not None:
            return {"actions": [{"type": "click", "mark": m_end, "reason": f"触发重开：{reason}"}]}
        if view.screen == "abandon_confirm":
            return {"actions": [{"type": "click", "x": ABANDON_CONFIRM_POINT[0], "y": ABANDON_CONFIRM_POINT[1], "reason": f"确认重开：{reason}"}]}
        if view.screen == "quit_dialog":
            return {"actions": [{"type": "click_text", "text": "放弃并结算", "reason": f"确认放弃并结算重开：{reason}"}]}
        if view.screen == "mode_resume":
            return {"actions": [{"type": "click", "x": ABANDON_POINT[0], "y": ABANDON_POINT[1], "reason": f"放弃旧局重开：{reason}"}]}
        if view.screen == "prepare" and any(not s.empty for s in view.shop):
            return {
                "actions": [
                    {"type": "key", "key": "esc", "reason": "关闭商店"},
                    {"type": "wait", "seconds": 0.4, "reason": "等待商店关闭"},
                    {"type": "key", "key": "esc", "reason": f"打开中断菜单放弃并结算重开：{reason}"},
                ]
            }
        return {"actions": [{"type": "key", "key": "esc", "reason": f"打开中断菜单放弃并结算重开：{reason}"}]}

    def _return_spotlight_to_restart(self, reason: str) -> dict[str, Any]:
        """在主角光环界面标记重开并返回备战，由备战界面按 Esc 干净放弃。"""
        if not self.cfg.auto_restart:
            return self._pause(f"未达成光环条件（{reason}），当前 auto_restart=False，已暂停待人工处理")
        if self.ctx.restarts_used >= self.cfg.max_restarts:
            return self._pause(f"已达最大自动重开次数 ({self.cfg.max_restarts})：{reason}")
        self.ctx.want_restart = True
        self.ctx.restart_reason = reason
        return {
            "actions": [
                {
                    "type": "click",
                    "x": SPOTLIGHT_RETURN_PREPARE[0],
                    "y": SPOTLIGHT_RETURN_PREPARE[1],
                    "reason": f"返回备战后放弃重开：{reason}",
                }
            ]
        }

    def _sync_facts(self, view: GameView) -> None:
        # 新局检测：节点回到 1-1 或从结算/首页进入
        if view.node == "1-1" and self.ctx.last_node and self.ctx.last_node != "1-1":
            self.ctx.reset_run(keep_restarts=True, reason=f"node_back_to_1_1:{self.ctx.last_node}")
        if view.node:
            self.ctx.last_node = view.node

        # 消费上一次真实发出的 refresh 结果（仅匹配刷新失败语义，避免误伤无关文案）
        if self.ctx.pending_refresh_ctx is not None:
            p = self.ctx.pending_refresh_ctx
            self.ctx.pending_refresh_ctx = None
            lt = view.last_tool_text or ""
            failed = any(
                bad in lt
                for bad in (
                    "刷新失败",
                    "金币不足",
                    "没有刷新",
                    "没有生效",
                    "未生效",
                    "刷新按钮",
                    "按钮现在是灰色的",
                    "该状态下不可使用",
                )
            )
            if not failed:
                self.ctx.sync.record_refresh(
                    water_bird_on_board=p["water_bird_on_board"],
                    has_five_cost_anchor=p["has_five_cost_anchor"],
                )

        # 同步采购专员与水鸟社交光环状态（只采信真实感知到的整局事实）
        has_sp, period = view.has_specialist(allow_gold=self.cfg.accept_gold_specialist)
        if has_sp and not self.ctx.specialist_acquired:
            self.ctx.specialist_acquired = True
            self.ctx.specialist_period = period
            self.ctx.pending_strategy_pick = ""
            self.ctx.sync = RefreshSyncTracker(specialist_period=period, social_period=2)

        if view.has_social_on_water_bird():
            self.ctx.social_acquired = True
            self.ctx.pending_social_pick = False

        if view.max_stars_of(lambda u: is_jade(u.name)) >= self.cfg.target_jade_stars:
            self.ctx.jade_3star_done = True

    def _check_banned(self, view: GameView) -> str | None:
        if not self.cfg.auto_restart:
            return None
        for c in view.companions:
            for ban in self.cfg.banned_companions:
                if ban in c:
                    return f"遇到禁用奇遇伙伴：{c}"
        for a in view.affixes:
            for ban in self.cfg.banned_affixes:
                if ban in a:
                    return f"遇到禁用词条：{a}"
        return None

    def _find_five_cost_anchor(self, view: GameView) -> UnitSlot | None:
        """找可用于备战席最左（1 号位）的 5 费锚点角色；优先非翡翠角色以防误合成错位。"""
        idx = self.cfg.anchor_bench_index
        # 已在 1 号位
        for u in view.bench:
            if u.index == idx and not u.empty and not u.is_item and is_five_cost_role(u.name, u.cost):
                return u
        # 其他备战席 5 费（优先非翡翠）
        for exclude_jade in (True, False):
            for u in view.bench_units():
                if is_five_cost_role(u.name, u.cost, exclude_jade=exclude_jade):
                    return u
        # 场上 5 费（优先非翡翠、1 星）
        for exclude_jade in (True, False):
            cands = [
                u for u in view.board_units()
                if is_five_cost_role(u.name, u.cost, exclude_jade=exclude_jade)
            ]
            if cands:
                cands.sort(key=lambda u: (u.stars, 0 if u.zone == "bench" else 1))
                return cands[0]
        return None

    def _find_water_bird(self, view: GameView) -> UnitSlot | None:
        on_board = [u for u in view.board_units() if is_water_bird(u.name)]
        if on_board:
            return on_board[0]
        on_bench = [u for u in view.bench_units() if is_water_bird(u.name)]
        return on_bench[0] if on_bench else None

    def _update_phase(self, view: GameView) -> JadePhase:
        if self.ctx.jade_3star_done:
            astro_3_count = len([
                u for u in view.all_units()
                if norm_name(u.name) in {norm_name(n) for n in ASTROPOLIS_ROLES} and u.stars >= 3
            ])
            if self.cfg.enable_16_traits and (astro_3_count >= 6 or (view.gold is not None and view.gold >= 300)):
                self.ctx.phase = JadePhase.SIXTEEN_TRAITS
            else:
                self.ctx.phase = JadePhase.MONEY_LOOP
            return self.ctx.phase

        if self.ctx.social_acquired:
            # 社交光环已到手：直接进入千星收集/升级/刷新滚雪球循环（拿到采购专员+5费锚点后无缝升级为 ROLL_JADE_3STAR）
            if self.ctx.specialist_acquired and self._find_five_cost_anchor(view) is not None:
                self.ctx.phase = JadePhase.ROLL_JADE_3STAR
            else:
                self.ctx.phase = JadePhase.SURVIVE_FOR_5_COST
            return self.ctx.phase

        # 先拿好开局和水鸟，用 G1 攻略打到二位面首领前，再凹社交光环
        eff_node = view.node or self.ctx.last_node
        nk = _node_key(eff_node)
        start_nk = _node_key(self.cfg.social_spotlight_start_node)
        wb_owned = any(is_water_bird(u.name) for u in view.all_units())
        if start_nk != (0, 0) and nk >= start_nk and wb_owned:
            self.ctx.phase = JadePhase.FIND_WATER_BIRD_SPOTLIGHT
            return self.ctx.phase
        if (
            self.cfg.enable_g1_combat
            and wb_owned
            and nk != (0, 0)
            and start_nk != (0, 0)
            and nk < start_nk
            and view.portal
        ):
            self.ctx.phase = JadePhase.G1_COMBAT
            return self.ctx.phase

        if self.ctx.specialist_acquired and not self.ctx.social_acquired:
            self.ctx.phase = JadePhase.FIND_WATER_BIRD_SPOTLIGHT
            return self.ctx.phase

        # 还没选定开局环境且仍在 1-1 时留在 REROLL_START；选定环境后立即转入 TRANSITION 恢复侦察
        if not view.portal and eff_node in ("", "1-1"):
            self.ctx.phase = JadePhase.REROLL_START
        else:
            self.ctx.phase = JadePhase.TRANSITION
        return self.ctx.phase

    def _score_portal(self, card: ChoiceCard) -> int:
        text = norm_name(f"{card.title} {card.desc}")
        for idx, p in enumerate(self.cfg.preferred_portals):
            if norm_name(p) in text:
                return 1000 - idx * 10
        for idx, p in enumerate(self.cfg.acceptable_portals):
            if norm_name(p) in text:
                return 500 - idx * 10
        return 0

    def _score_strategy(self, card: ChoiceCard) -> int:
        text = f"{card.title} {card.desc}"
        ok_sp, period = is_specialist_augment(text, allow_gold=self.cfg.accept_gold_specialist)
        if ok_sp:
            return 10000 if period == 5 else 8000
        score = 0
        if any(k in text for k in AVOID_KEYWORDS):
            score -= 200
        # 主角光环 / 千星商会 / 刷新词条额外加权，无采购专员时也能选到最契合本策略的卡片
        if "主角光环" in text:
            score += 50
        elif "光环" in text:
            score += 30
        if "千星商会" in text:
            score += 40
        if "刷新" in text:
            score += 35
        if self.ctx.specialist_acquired:
            # 拿到采购专员后优先保命与战力
            for k in SURVIVE_KEYWORDS:
                if k in text:
                    score += 40
            for k in ECONOMY_KEYWORDS:
                if k in text:
                    score += 20
        else:
            for k in ECONOMY_KEYWORDS:
                if k in text:
                    score += 40
            for k in SURVIVE_KEYWORDS:
                if k in text:
                    score += 15
        return score

    def _handle_environment_choice(self, view: GameView) -> dict[str, Any]:
        if not view.choices:
            return self._pause("投资环境界面未识别到可选卡片，已暂停")
        # 若上一阶段（如禁用伙伴）已决定重开，直接选一张进备战后再按 Esc 退出
        if self.ctx.want_restart:
            return self._enter_choice_to_restart(view, self.ctx.restart_reason or "已标记重开")
        scored = sorted(view.choices, key=self._score_portal, reverse=True)
        best = scored[0]
        best_score = self._score_portal(best)
        need_refresh = (
            (self.cfg.require_preferred_portal and best_score < 900)
            or (not self.cfg.require_preferred_portal and best_score <= 0)
        )
        if need_refresh:
            if view.portal_refresh_left > 0:
                m_rf = view.mark_of(r"^剩余次数\s*[:：]\s*[1-9]\d*$|^刷新$")
                if m_rf is None:
                    # OCR 偶发漏掉冒号后的数字（如 `13=剩余次数：`）；仅在 portal_refresh_left > 0 时兜底
                    m_rf = view.mark_of(r"^剩余次数\s*[:：]?\s*$")
                if m_rf is not None:
                    return {
                        "actions": [
                            {
                                "type": "click",
                                "mark": m_rf,
                                "reason": f"未出现首选环境 {self.cfg.preferred_portals}，先使用免费刷新（剩余 {view.portal_refresh_left} 次）",
                            }
                        ]
                    }
            if self.cfg.require_preferred_portal:
                return self._request_restart(view, f"开局环境未出现首选环境 {self.cfg.preferred_portals}")
            return self._request_restart(view, "开局环境未出现经济类环境")
        # 同一界面内重复确认保护：已点过确认则等待，已点过卡则只补点确认，绝不重复点卡
        if self.ctx.pending_portal_confirm:
            self.ctx.pending_portal_confirm = False
            return {"actions": [{"type": "wait", "seconds": 1.0, "reason": "等待投资环境确认生效"}]}
        if self.ctx.pending_portal_pick == best.title:
            if view.confirm_grey:
                return {"actions": [{"type": "wait", "seconds": 1.0, "reason": "等待确认按钮激活"}]}
            self.ctx.pending_portal_pick = ""
            self.ctx.pending_portal_confirm = True
            m_ok = view.mark_of(r"^确认$")
            if m_ok is not None:
                return {"actions": [{"type": "click", "mark": m_ok, "reason": f"确认投资环境：{best.title}"}]}
            return {"actions": [{"type": "click_text", "text": "确认", "reason": f"确认投资环境：{best.title}"}]}
        self.ctx.pending_portal_pick = ""
        self.ctx.pending_portal_confirm = False
        lt = view.last_tool_text or ""
        already_clicked_card = bool(re.search(rf"点击「{re.escape(best.title)}」", lt))
        if already_clicked_card and not view.confirm_grey:
            m_ok = view.mark_of(r"^确认$")
            if m_ok is not None:
                return {"actions": [{"type": "click", "mark": m_ok, "reason": f"确认投资环境：{best.title}"}]}
            return {"actions": [{"type": "click_text", "text": "确认", "reason": f"确认投资环境：{best.title}"}]}
        # 选中首选环境卡，并一并点「确认」（不能在第二项用 mark，所以确认用 click_text）；等 1.2s 让确认按钮完成激活
        self.ctx.pending_portal_pick = best.title
        if best.mark is not None:
            return {
                "actions": [
                    {"type": "click", "mark": best.mark, "reason": f"选择投资环境：{best.title}"},
                    {"type": "wait", "seconds": 1.2, "reason": "等待确认按钮激活"},
                    {"type": "click_text", "text": "确认", "reason": "确认投资环境"},
                ]
            }
        return {
            "actions": [
                {"type": "click_text", "text": best.title, "reason": f"选择投资环境：{best.title}"},
                {"type": "wait", "seconds": 1.2, "reason": "等待确认按钮激活"},
                {"type": "click_text", "text": "确认", "reason": "确认投资环境"},
            ]
        }

    def _handle_strategy_choice(self, view: GameView) -> dict[str, Any]:
        if not view.choices:
            return self._pause("投资策略界面未识别到可选卡片，已暂停")
        if self.ctx.want_restart:
            return self._enter_choice_to_restart(view, self.ctx.restart_reason or "已标记重开")

        has_specialist = any(
            is_specialist_augment(f"{c.title} {c.desc}", allow_gold=self.cfg.accept_gold_specialist)[0]
            for c in view.choices
        )
        # 尚未拿到采购专员时，首次投资策略未出采购专员：先用完各卡免费刷新，耗尽后再决定是否立刻重开
        if not self.ctx.specialist_acquired and not has_specialist:
            if view.strategy_refresh_marks:
                rf_mark = view.strategy_refresh_marks[0]
                return {
                    "actions": [
                        {
                            "type": "click",
                            "mark": rf_mark,
                            "reason": f"首次投资策略未出采购专员，使用单卡免费刷新（当前 {len(view.strategy_refresh_marks)} 张可刷）",
                        }
                    ]
                }
            if self.cfg.restart_on_first_strategy_miss and self.cfg.auto_restart:
                return self._enter_choice_to_restart(view, "首次投资策略（含免费刷新）未出采购专员")

        scored = sorted(view.choices, key=self._score_strategy, reverse=True)
        best = scored[0]
        ok_sp, _period = is_specialist_augment(f"{best.title} {best.desc}", allow_gold=self.cfg.accept_gold_specialist)
        if ok_sp:
            # 不做乐观写入，等待 _sync_facts 从实际整局已知事实确认
            self.ctx.pending_strategy_pick = best.title
        if best.mark is not None:
            return {
                "actions": [
                    {"type": "click", "mark": best.mark, "reason": f"选择投资策略：{best.title}"},
                    {"type": "wait", "seconds": 0.35, "reason": "等待确认按钮激活"},
                    {"type": "click_text", "text": "确认", "reason": "确认投资策略"},
                ]
            }
        return {
            "actions": [
                {"type": "click_text", "text": best.title, "reason": f"选择投资策略：{best.title}"},
                {"type": "wait", "seconds": 0.35, "reason": "等待确认按钮激活"},
                {"type": "click_text", "text": "确认", "reason": "确认投资策略"},
            ]
        }

    def _handle_spotlight_choice(self, view: GameView) -> dict[str, Any]:
        if self.ctx.want_restart:
            return self._return_spotlight_to_restart(self.ctx.restart_reason or "已标记重开")

        wb = self._find_water_bird(view)
        if wb is None:
            if not view.board_units() and not view.bench_units():
                if self.ctx.spotlight_deploy_retries < self.cfg.max_spotlight_deploy_retries:
                    self.ctx.spotlight_deploy_retries += 1
                    return {
                        "actions": [
                            {
                                "type": "click",
                                "x": SPOTLIGHT_RETURN_PREPARE[0],
                                "y": SPOTLIGHT_RETURN_PREPARE[1],
                                "reason": "尚未读到阵容信息，先返回备战读取阵容后再选主角光环",
                            }
                        ]
                    }
            # 没有水鸟时不盲目把社交光环给同谐鸟知更鸟；按配置立刻重开或暂停
            if self.cfg.restart_on_spotlight_miss and self.cfg.auto_restart:
                return self._return_spotlight_to_restart("主角光环阶段缺少知更鸟•晴歌")
            return self._pause(f"主角光环界面未找到 {WATER_BIRD}（切勿误选同谐鸟「知更鸟」），请人工确认")

        if wb.zone == "bench":
            if self.ctx.spotlight_deploy_retries < self.cfg.max_spotlight_deploy_retries:
                self.ctx.spotlight_deploy_retries += 1
                return {
                    "actions": [
                        {
                            "type": "click",
                            "x": SPOTLIGHT_RETURN_PREPARE[0],
                            "y": SPOTLIGHT_RETURN_PREPARE[1],
                            "reason": (
                                f"{WATER_BIRD} 在备战席[{wb.index}]，返回备战界面上场"
                                f"（第 {self.ctx.spotlight_deploy_retries}/{self.cfg.max_spotlight_deploy_retries} 次）"
                            ),
                        }
                    ]
                }
            if self.cfg.restart_on_spotlight_miss and self.cfg.auto_restart:
                return self._return_spotlight_to_restart(f"{WATER_BIRD} 多次尝试上场失败")
            return self._pause(f"{WATER_BIRD} 仍在备战席[{wb.index}]，已达最大返回部署次数，已暂停")

        # 优先在左右光环卡里找社交达人 / 社交大师
        has_social_card = False
        chosen_mark: int | None = None
        chosen_xy = SPOTLIGHT_CARD_LEFT
        for i, c in enumerate(view.choices[:2]):
            if is_social_spotlight(f"{c.title} {c.desc}"):
                has_social_card = True
                chosen_mark = c.mark
                chosen_xy = SPOTLIGHT_CARD_LEFT if i == 0 else SPOTLIGHT_CARD_RIGHT
                break

        if not has_social_card:
            # 到 2-9 首领前（或已进入 2 位面）才重投入凹社交光环；此前由 G1 阶段选战力光环
            start_nk = _node_key(self.cfg.social_spotlight_start_node)
            cur_nk = _node_key(view.node or self.ctx.last_node)
            at_social_node = (start_nk != (0, 0) and cur_nk >= start_nk) or view.plane >= 2
            allow_reroll = at_social_node or view.plane == 1
            max_rerolls = (
                self.cfg.max_spotlight_rerolls_plane2
                if at_social_node
                else (
                    max(self.cfg.max_spotlight_rerolls_plane1, 50)
                    if "光环采购" in view.portal
                    else self.cfg.max_spotlight_rerolls_plane1
                )
            )
            has_refresh_left = view.spotlight_refresh_left is None or view.spotlight_refresh_left > 0
            rf_cost = view.spotlight_refresh_cost if view.spotlight_refresh_cost is not None else 1
            budget_left = (
                self.cfg.spotlight_gold_budget - self.ctx.spotlight_gold_spent
                if self.cfg.spotlight_gold_budget > 0
                else None
            )
            within_budget = budget_left is None or budget_left >= rf_cost
            if has_refresh_left and within_budget and allow_reroll and self.ctx.spotlight_rerolls_used < max_rerolls:
                if view.gold is None or view.gold >= rf_cost:
                    self.ctx.spotlight_rerolls_used += 1
                    self.ctx.spotlight_gold_spent += rf_cost
                    pick_left = self.ctx.spotlight_rerolls_used % 2 == 1
                    reason = (
                        f"刷新光环卡寻找社交达人/社交大师 "
                        f"({self.ctx.spotlight_rerolls_used}/{max_rerolls}，已花 {self.ctx.spotlight_gold_spent} 金)"
                    )
                    refresh_marks = [
                        idx for idx, lbl in sorted(view.marks.items()) if lbl.strip() == "刷新"
                    ]
                    if len(refresh_marks) >= 2:
                        rf_mark = refresh_marks[0] if pick_left else refresh_marks[1]
                        return {"actions": [{"type": "click", "mark": rf_mark, "reason": reason}]}
                    rf_xy = SPOTLIGHT_REFRESH_LEFT if pick_left else SPOTLIGHT_REFRESH_RIGHT
                    return {"actions": [{"type": "click", "x": rf_xy[0], "y": rf_xy[1], "reason": reason}]}
            if not has_refresh_left:
                exhausted_msg = "光环卡刷新次数已耗尽且未刷出社交达人/社交大师"
            elif not within_budget:
                exhausted_msg = f"光环刷新金币预算 {self.cfg.spotlight_gold_budget} 已用尽且未刷出社交达人/社交大师"
            elif view.gold is not None and view.gold < rf_cost:
                exhausted_msg = f"金币不足以刷新光环卡（需 {rf_cost} 金，当前 {view.gold} 金）且未刷出社交达人/社交大师"
            else:
                exhausted_msg = "光环卡未刷出社交达人/社交大师"
            if self.cfg.restart_on_spotlight_miss and self.cfg.auto_restart:
                return self._return_spotlight_to_restart(exhausted_msg)
            return self._pause(f"{exhausted_msg}（已刷 {self.ctx.spotlight_rerolls_used} 次），请人工选择或等二位面重选")

        # 确定水鸟在光环选择界面缩略图里的坐标
        wb_xy: tuple[float, float] | None = None
        if wb.zone == "front" and 1 <= wb.index <= len(SPOTLIGHT_FRONT_COORDS):
            wb_xy = SPOTLIGHT_FRONT_COORDS[wb.index - 1]
        elif wb.zone == "back" and 1 <= wb.index <= len(SPOTLIGHT_BACK_COORDS):
            wb_xy = SPOTLIGHT_BACK_COORDS[wb.index - 1]

        if wb_xy is None:
            if self.ctx.restart_on_spotlight_miss and self.cfg.auto_restart:
                return self._return_spotlight_to_restart(f"{WATER_BIRD} 位置异常（{wb.zone}[{wb.index}]）")
            return self._pause(f"{WATER_BIRD} 当前不在前/后台缩略图位置（{wb.zone}[{wb.index}]），请先上场再选主角光环")

        # 不做乐观写入，等待 _sync_facts 从 view.has_social_on_water_bird() 确认
        self.ctx.pending_social_pick = True
        pick_action = (
            {"type": "click", "mark": chosen_mark, "reason": "选中社交达人/社交大师光环卡"}
            if chosen_mark is not None
            else {"type": "click", "x": chosen_xy[0], "y": chosen_xy[1], "reason": "选中社交达人/社交大师光环卡"}
        )
        return {
            "actions": [
                pick_action,
                {"type": "drag", "x": wb_xy[0], "y": wb_xy[1], "x2": SPOTLIGHT_CENTER_DROP[0], "y2": SPOTLIGHT_CENTER_DROP[1], "reason": f"将 {WATER_BIRD} 拖入主角空位（严禁选同谐鸟）"},
                {"type": "wait", "seconds": 0.35, "reason": "等待确认按钮激活"},
                {"type": "click", "x": SPOTLIGHT_CONFIRM[0], "y": SPOTLIGHT_CONFIRM[1], "reason": "确认主角光环"},
            ]
        }

    def _estimate_shop_cost(self, slot_obj) -> int:
        if slot_obj.cost is not None:
            return slot_obj.cost
        n = norm_name(slot_obj.name)
        base = 1
        for tbl in (ASTROPOLIS_ROLES, ELATION_ROLES):
            for k, c in tbl.items():
                if norm_name(k) == n:
                    base = c
                    break
        if any(norm_name(k) == n for k in FIVE_COST_ROLES):
            base = 5
        return base * (3 if slot_obj.stars >= 2 else 1)

    def _buy_priority_for_phase(self, view: GameView, phase: JadePhase) -> list[int]:
        """返回按优先级排序的商店槽位编号。"""
        if view.gold is not None and view.gold <= 0:
            return []
        failed_slots: set[int] = set()
        if view.last_tool_text and "买不进" in view.last_tool_text:
            for m in re.finditer(r"买商店第\s*(\d+)\s*格[^\n]*买不进", view.last_tool_text):
                failed_slots.add(int(m.group(1)))

        scored: list[tuple[int, int]] = []
        wb_owned = self._find_water_bird(view) is not None
        anchor_owned = self._find_five_cost_anchor(view) is not None
        astro_names = {norm_name(r) for r in ASTROPOLIS_ROLES}
        board_full = (
            view.pop_cur is not None
            and view.pop_cap is not None
            and view.pop_cur >= view.pop_cap
        )
        all_units = view.all_units()
        carry_norm = norm_name(self.cfg.transition_carry)
        total_non_core = sum(
            1 for u in all_units
            if not u.fixed
            and not is_jade(u.name)
            and not is_water_bird(u.name)
            and not is_five_cost_role(u.name, u.cost)
            and norm_name(u.name) not in astro_names
            and norm_name(u.name) != carry_norm
        )
        need_filler_buy = (
            not board_full
            and total_non_core < 2
            and (view.pop_cap is None or len(all_units) < view.pop_cap)
        )

        for s in view.shop:
            if s.empty or not s.name:
                continue
            # 翡翠槽位永不加入 failed_slots 跳过
            if s.slot in failed_slots and not is_jade(s.name):
                continue
            eff_cost = self._estimate_shop_cost(s)
            if view.gold is not None and eff_cost > view.gold:
                continue
            score = 0
            n = norm_name(s.name)
            total_equiv = view.count_copies_equiv(lambda u: norm_name(u.name) == n)
            # 翡翠永远最高优先级（未 3 星前）
            if is_jade(s.name) and not self.ctx.jade_3star_done:
                score = 10000
            # 坚决避免买错同谐鸟
            elif is_harmony_bird(s.name) and phase in (
                JadePhase.REROLL_START,
                JadePhase.TRANSITION,
                JadePhase.FIND_WATER_BIRD_SPOTLIGHT,
                JadePhase.SURVIVE_FOR_5_COST,
                JadePhase.ROLL_JADE_3STAR,
            ):
                continue
            # 知更鸟•晴歌必拿（未拥有 5000；已拿到社交光环继续追 3 星 2500）
            elif is_water_bird(s.name):
                if not wb_owned:
                    score = 5000
                elif self.ctx.social_acquired:
                    score = 2500
                elif phase in (JadePhase.MONEY_LOOP, JadePhase.SIXTEEN_TRAITS):
                    score = 400
                else:
                    score = 0
            # 首个 5 费锚点角色（有采购专员时最高优先拿锚点）
            elif is_five_cost_role(s.name, s.cost) and not anchor_owned and self.ctx.specialist_acquired:
                score = 4500
            elif phase in (JadePhase.MONEY_LOOP, JadePhase.SIXTEEN_TRAITS):
                if is_aha(s.name):
                    score = 3500
                elif s.stars >= 2 and s.cost is not None and s.cost <= 2:
                    # 6 千星套利：1 星价买高星卡卖钱
                    score = 2500 + s.stars * 200
                elif n in astro_names:
                    score = 1200
                elif n in {norm_name(r) for r in ELATION_ROLES}:
                    score = 1000
            elif phase == JadePhase.REROLL_START:
                # 未选定开局环境前保持干净，不买过渡杂卡
                continue
            elif phase in (JadePhase.TRANSITION, JadePhase.FIND_WATER_BIRD_SPOTLIGHT, JadePhase.SURVIVE_FOR_5_COST):
                # 保护并购入千星商会成员：社交光环到手后高优囤卡追 3 星，之前在未满人口或凑对子时拿
                if n in astro_names:
                    if self.ctx.social_acquired:
                        score = 1500
                    elif not board_full or total_equiv % 3 == 2:
                        score = 900
                elif n == norm_name(self.cfg.transition_carry):
                    # 过渡主 C 升到 2 星即停买；满人口时仅在金币健康或能直接合 2 星时买
                    if view.max_stars_of(lambda u: norm_name(u.name) == n) < 2 and (
                        not board_full or view.gold is None or view.gold >= 10 or total_equiv % 3 == 2
                    ):
                        score = 850
                elif need_filler_buy and (total_equiv == 0 or total_equiv % 3 == 2):
                    # 场上+备战席已有足够人数或已有 >=2 个非核心时不买过渡/保命杂卡，避免刚买即卖亏经济；也不重复买散装 1 星卡
                    if any(n == norm_name(t) for t in TRANSITION_PREFERRED):
                        score = 450
                    elif s.name in SUSTAIN_ROLES:
                        score = 400
            if score > 0:
                scored.append((score, s.slot))
        scored.sort(key=lambda kv: (-kv[0], kv[1]))
        return [slot for _sc, slot in scored]

    def _safe_bench_empty_slot(self, view: GameView, *, reserve_anchor: bool) -> int | None:
        """找一个安全空的备战席格子（reserve_anchor=True 时绝不占用 1 号锚点位）。"""
        for u in view.bench:
            if reserve_anchor and u.index == self.cfg.anchor_bench_index:
                continue
            if u.empty:
                return u.index
        return None

    def _sell_cands_for_jade(self, view: GameView, *, prefer_high_cost: bool) -> list[UnitSlot]:
        """为购买/腾格给翡翠挑选可出售的非核心角色（绝不动翡翠/水鸟/锚点/5费/阿哈/固定/道具）。"""
        anchor = self._find_five_cost_anchor(view)
        anchor_name = norm_name(anchor.name) if anchor else ""
        anchor_idx = self.cfg.anchor_bench_index

        def _eligible(u: UnitSlot) -> bool:
            if u.fixed or u.is_item or u.empty:
                return False
            if u.name in ("", "认不出", "未知"):
                return False
            if u.zone == "bench" and u.index == anchor_idx and self.ctx.phase == JadePhase.ROLL_JADE_3STAR:
                return False
            if is_jade(u.name) or is_water_bird(u.name) or is_aha(u.name) or is_five_cost_role(u.name, u.cost):
                return False
            if anchor_name and norm_name(u.name) == anchor_name:
                return False
            return True

        bench_cands = [u for u in view.bench_units() if _eligible(u)]
        if bench_cands:
            if prefer_high_cost:
                bench_cands.sort(key=lambda u: (0 if is_harmony_bird(u.name) else 1, u.stars, -(u.cost or 1), -u.index))
            else:
                bench_cands.sort(key=lambda u: (0 if is_harmony_bird(u.name) else 1, u.stars, u.cost or 1, -u.index))
            return bench_cands

        if not self.cfg.sell_board_clutter_for_jade:
            return []

        board_cands = [u for u in view.board_units() if _eligible(u)]
        # 卖场上杂卡时一律优先低星、低费，尽量保战力
        board_cands.sort(key=lambda u: (0 if is_harmony_bird(u.name) else 1, u.stars, u.cost or 1, -u.index))
        return board_cands

    def _prepare_roll_jade(self, view: GameView) -> dict[str, Any]:
        """核心阶段：保护并必买翡翠，准备 5 费锚点到 bench[1]，拆分切换与刷新确保对轴追踪准确。"""
        # 1) 商店里已有翡翠 → 腾格/凑钱/立即买下（绝不刷掉翡翠！）
        jade_slots = [s for s in view.shop if not s.empty and s.name and is_jade(s.name)] if not self.ctx.jade_3star_done else []
        if jade_slots:
            lt = view.last_tool_text or ""
            jade_slots.sort(key=lambda s: (self._estimate_shop_cost(s), s.slot))
            first_jade = jade_slots[0]
            first_cost = self._estimate_shop_cost(first_jade)
            jade_blocked_by_tool = any(
                bool(re.search(rf"买商店第\s*{js.slot}\s*格[^\n]*买不进", lt))
                for js in jade_slots
            )
            bench_full = bool(view.bench) and len(view.empty_slots("bench")) == 0
            room_blocked = jade_blocked_by_tool or bench_full

            # 1a) 空间不足：优先卖非核心备战席角色，其次（若允许）卖场上非核心杂卡
            if room_blocked:
                cands = self._sell_cands_for_jade(view, prefer_high_cost=False)
                if cands:
                    victim = cands[0]
                    return {
                        "actions": [
                            {
                                "type": "sell",
                                "zone": victim.zone,
                                "index": victim.index,
                                "reason": f"商店有「翡翠」，腾出位置出售 {victim.zone}[{victim.index}] {victim.name}",
                            }
                        ]
                    }
                if jade_blocked_by_tool:
                    return {"actions": [{"type": "ready", "reason": "商店有「翡翠」但买不进且无非核心可卖，绝不刷新保留现场"}]}

            # 1b) 金币不足：绝不刷新！优先卖非核心备战席（及场上杂卡）凑钱买翡翠
            if view.gold is not None and first_cost > view.gold:
                cands = self._sell_cands_for_jade(view, prefer_high_cost=True)
                if cands:
                    shortfall = first_cost - view.gold
                    sells: list[dict[str, Any]] = []
                    gained = 0
                    for v in cands:
                        sells.append({
                            "type": "sell",
                            "zone": v.zone,
                            "index": v.index,
                            "reason": f"商店有「翡翠」（差 {shortfall} 金），出售 {v.zone}[{v.index}] {v.name} 凑钱",
                        })
                        gained += max(1, (v.cost or 1) * (3 if v.stars >= 2 else 1) - (1 if v.stars >= 2 and (v.cost or 1) > 1 else 0))
                        if gained >= shortfall:
                            break
                    return {"actions": sells}
                return {"actions": [{"type": "ready", "reason": f"商店有「翡翠」（需 {first_cost} 金，当前 {view.gold} 金）且无可卖角色，绝不刷新"}]}

            # 1c) 有钱有空位：立即购买所有可负担的翡翠槽位
            buy_actions: list[dict[str, Any]] = []
            rem_gold = view.gold
            for js in jade_slots:
                eff_cost = self._estimate_shop_cost(js)
                if rem_gold is not None:
                    if eff_cost > rem_gold:
                        continue
                    rem_gold -= eff_cost
                buy_actions.append({"type": "buy", "slot": js.slot, "reason": "商店刷出核心目标「翡翠」，立即购买"})
            if buy_actions:
                return {"actions": buy_actions}

        # 2) 确保 5 费锚点在备战席最左（1 号位），避免覆盖固定/道具格
        anchor = self._find_five_cost_anchor(view)
        if anchor is None:
            return {"actions": [{"type": "ready", "reason": "未找到 5 费锚点角色，先出战等待"}]}

        anchor_idx = self.cfg.anchor_bench_index
        if not (anchor.zone == "bench" and anchor.index == anchor_idx):
            target_anchor_slot = next((u for u in view.bench if u.index == anchor_idx), None)
            if target_anchor_slot is not None and target_anchor_slot.is_item:
                return self._pause(f"备战席 {anchor_idx} 号位被道具「{target_anchor_slot.name}」占用，请先开启或腾出锚点位")
            if target_anchor_slot is not None and target_anchor_slot.fixed:
                return {"actions": [{"type": "ready", "reason": f"备战席 {anchor_idx} 号位为固定占位「{target_anchor_slot.name}」，无法移动 5 费锚点"}]}
            return {
                "actions": [
                    {
                        "type": "move",
                        "zone": anchor.zone,
                        "index": anchor.index,
                        "to_zone": "bench",
                        "to_index": anchor_idx,
                        "reason": f"将 5 费锚点 {anchor.name} 移至备战席 {anchor_idx} 号位以激活采购专员",
                    }
                ]
            }

        # 3) 检查是否需要升到 prefer_level_before_roll（默认 6 级不强行升，若配置了 7 级则先买经验）
        if view.level is not None and view.level < self.cfg.prefer_level_before_roll:
            if view.gold is not None and view.gold >= 4 + self.cfg.min_gold_for_roll:
                return {"actions": [{"type": "buy_exp", "times": 1, "reason": f"升至 {self.cfg.prefer_level_before_roll} 级提高容错"}]}

        # 4) 卖掉备战席无用杂卡腾格子并补充刷新资金（严禁动 anchor/翡翠/水鸟/5费）
        sell_actions = self._plan_sell_useless_bench(view, JadePhase.ROLL_JADE_3STAR)
        if sell_actions:
            return {"actions": sell_actions}

        # 5) 检查金币是否够刷新
        can_refresh = view.free_refreshes > 0 or (
            view.gold is None or view.gold >= max(view.refresh_cost, self.cfg.min_gold_for_roll)
        )
        if not can_refresh:
            # 没钱刷了：确保知更鸟•晴歌在场吃战力再出战
            wb = self._find_water_bird(view)
            if wb is not None and wb.zone == "bench":
                empty_back = view.empty_slots("back")
                if empty_back:
                    return {"actions": [{"type": "move", "zone": "bench", "index": wb.index, "to_zone": "back", "to_index": empty_back[0].index, "reason": "本回合停刷，将知更鸟•晴歌放回场上"}]}
            return {"actions": [{"type": "ready", "reason": "金币不足以继续刷新，出战进入下一回合"}]}

        # 6) 计算双 buff 刷新对轴建议（拆分 move 与 refresh：先移水鸟，下一轮读真实位置再刷）
        wb = self._find_water_bird(view)
        wb_on_board = wb is not None and wb.zone in ("front", "back")
        safe_empty_bench = self._safe_bench_empty_slot(view, reserve_anchor=True)
        empty_board = view.empty_slots("back") or view.empty_slots("front")
        can_deploy = wb is not None and wb.zone == "bench" and (
            bool(empty_board) and (view.pop_cur is None or view.pop_cap is None or view.pop_cur < view.pop_cap)
        )

        advice = self.ctx.sync.advise(
            water_bird_on_board=wb_on_board,
            has_five_cost_anchor=True,
            allow_toggle=self.cfg.enable_bench_toggle_sync,
            can_bench_water_bird=(wb_on_board and safe_empty_bench is not None),
            can_deploy_water_bird=can_deploy,
        )

        if advice.action == "bench_water_bird_and_refresh" and wb is not None and safe_empty_bench is not None:
            self.ctx.sync.record_toggle()
            return {
                "actions": [
                    {
                        "type": "move",
                        "zone": wb.zone,
                        "index": wb.index,
                        "to_zone": "bench",
                        "to_index": safe_empty_bench,
                        "reason": f"对轴撤下 {WATER_BIRD}（避开 {anchor_idx} 号锚点位）",
                    }
                ]
            }

        if advice.action == "deploy_water_bird_and_refresh" and wb is not None and empty_board:
            self.ctx.sync.record_toggle()
            target_slot = empty_board[0]
            return {
                "actions": [
                    {
                        "type": "move",
                        "zone": "bench",
                        "index": wb.index,
                        "to_zone": target_slot.zone,
                        "to_index": target_slot.index,
                        "reason": f"周期已对齐，将 {WATER_BIRD} 放回场上吃双 buff",
                    }
                ]
            }

        self.ctx.pending_refresh_ctx = {"water_bird_on_board": wb_on_board, "has_five_cost_anchor": True}
        return {"actions": [{"type": "refresh", "reason": advice.reason}]}

    def _deploy_priority(self, unit: UnitSlot) -> tuple[int, int, int]:
        """过渡期自动上场排序（越高越先上场）：水鸟 > 过渡主 C > 推荐过渡/保命 > 费用与星级。"""
        n = norm_name(unit.name)
        if is_water_bird(unit.name):
            prio = 1000
        elif is_jade(unit.name):
            prio = 950
        elif n == norm_name(self.cfg.transition_carry):
            prio = 850
        elif unit.name in SUSTAIN_ROLES:
            prio = 700
        elif any(n == norm_name(t) for t in TRANSITION_PREFERRED):
            prio = 650
        else:
            prio = 400
        return (prio, unit.stars, unit.cost or 1)

    def _plan_auto_deploys(self, view: GameView, *, max_moves: int = 4) -> list[dict[str, Any]]:
        """把备战席角色自动拉上场：优先保证前台至少有 1 人，避免触发 empty_front 弹窗。"""
        if view.pop_cur is not None and view.pop_cap is not None:
            free_pop = max(0, view.pop_cap - view.pop_cur)
        else:
            free_pop = 0
        bench_cands = [u for u in view.bench_units() if not u.fixed]
        if not bench_cands:
            return []

        empty_front = list(view.empty_slots("front"))
        empty_back = list(view.empty_slots("back"))
        front_occupied = sum(1 for u in view.front if not u.empty and u.name)

        actions: list[dict[str, Any]] = []
        used_bench: set[int] = set()
        deployed_names: set[str] = {norm_name(u.name) for u in view.board_units() if u.name}

        def pick_best(prefer_front: bool) -> UnitSlot | None:
            pool = [
                u for u in bench_cands
                if u.index not in used_bench and norm_name(u.name) not in deployed_names
            ]
            if not pool:
                return None
            def key(u: UnitSlot) -> tuple[int, int, int, int]:
                pos_ok = 0
                if prefer_front:
                    if not is_water_bird(u.name) and u.position in ("前台", "前后台"):
                        pos_ok = 2
                    elif not is_water_bird(u.name) and not u.position:
                        pos_ok = 1
                    elif is_water_bird(u.name) and u.position in ("前台", "前后台"):
                        pos_ok = 0
                    else:
                        pos_ok = -1
                else:
                    pos_ok = 2 if u.position in ("后台", "前后台") else (1 if not u.position else 0)
                p, st, co = self._deploy_priority(u)
                return (pos_ok, p, st, co)
            pool.sort(key=key, reverse=True)
            return pool[0]

        # 1) 若前台完全为空：哪怕没有空余人口，也要把 1 个角色优先放进前台（防止 empty_front 死循环）
        if front_occupied == 0 and empty_front:
            chosen = pick_best(prefer_front=True)
            if chosen is not None:
                target = empty_front.pop(0)
                used_bench.add(chosen.index)
                if chosen.name:
                    deployed_names.add(norm_name(chosen.name))
                actions.append({
                    "type": "move",
                    "zone": "bench",
                    "index": chosen.index,
                    "to_zone": "front",
                    "to_index": target.index,
                    "reason": f"前台为空，将 {chosen.name} 上场前台防止出战拦截",
                })
                if free_pop > 0:
                    free_pop -= 1

        # 2) 按剩余空闲人口继续上场（水鸟与前排优先；跳过场上已有同名角色）
        while free_pop > 0 and len(actions) < max_moves:
            pool = [
                u for u in bench_cands
                if u.index not in used_bench and norm_name(u.name) not in deployed_names
            ]
            if not pool:
                break
            pool.sort(key=self._deploy_priority, reverse=True)
            chosen = pool[0]
            if is_water_bird(chosen.name) and empty_back:
                target = empty_back.pop(0)
            elif chosen.position == "后台" and empty_back:
                target = empty_back.pop(0)
            elif chosen.position == "前台" and empty_front:
                target = empty_front.pop(0)
            elif empty_front:
                target = empty_front.pop(0)
            elif empty_back:
                target = empty_back.pop(0)
            else:
                break
            used_bench.add(chosen.index)
            if chosen.name:
                deployed_names.add(norm_name(chosen.name))
            actions.append({
                "type": "move",
                "zone": "bench",
                "index": chosen.index,
                "to_zone": target.zone,
                "to_index": target.index,
                "reason": f"填补空余人口，将 {chosen.name} 上场 {target.zone}[{target.index}]",
            })
            free_pop -= 1

        return actions

    def _spotlight_reserve(self, view: GameView, nk: tuple[int, int]) -> int:
        """按 1-9 主角光环目标金币反推过渡期商店刷新保留金；光环采购费用低，预留减半。"""
        if view.plane != 1:
            return 10
        steps_left = max(0, 9 - nk[1])
        target = self.cfg.spotlight_target_gold // 2 if "光环采购" in view.portal else self.cfg.spotlight_target_gold
        return max(0, target - steps_left * 10)

    def _prepare_general(self, view: GameView, phase: JadePhase) -> dict[str, Any]:
        """过渡 / G1 战力 / 找水鸟 / 等 5 费 / 后半程通用备战决策。"""
        if phase == JadePhase.G1_COMBAT:
            return {"actions": [{"type": "ready", "reason": "[g1_combat] 由 G1 攻略引擎接管战力与经济"}]}

        # 超过指定节点还没有采购专员（且未达成 3 星翡翠）→ 按开关自动重开（兜底）
        if (
            not self.ctx.specialist_acquired
            and not self.ctx.jade_3star_done
            and self.cfg.auto_restart
            and self.cfg.restart_after_node_without_specialist
            and _node_key(view.node) >= _node_key(self.cfg.restart_after_node_without_specialist)
            and _node_key(view.node) != (0, 0)
        ):
            return self._request_restart(view, f"已到 {view.node} 仍未获得采购专员")

        actions: list[dict[str, Any]] = []

        # 1) 买高优先级角色（保护翡翠 & 水鸟，不买同谐鸟；避免与 move 同批触发合星导致下标偏移）
        buy_slots = self._buy_priority_for_phase(view, phase)
        rem_gold = view.gold
        for slot in buy_slots[:4]:
            s_obj = next((x for x in view.shop if x.slot == slot), None)
            if s_obj is None:
                continue
            eff_cost = self._estimate_shop_cost(s_obj)
            if rem_gold is not None:
                if eff_cost > rem_gold:
                    continue
                rem_gold -= eff_cost
            actions.append({"type": "buy", "slot": slot, "reason": f"[{phase.value}] 购入 {s_obj.name}"})
        if actions:
            return {"actions": actions}

        # 2) 自动把备战席角色拉上场（保证前台有人 + 填满空闲人口）
        deploy_actions = self._plan_auto_deploys(view, max_moves=4)
        if deploy_actions:
            return {"actions": deploy_actions}

        # 2b) 主角光环前（1-4+）或社交光环已到手时，确保水鸟上场（满人口则与最低优先级非核心换位）
        eff_node = view.node or self.ctx.last_node
        nk = _node_key(eff_node)
        want_wb_on_board = (
            phase in (JadePhase.FIND_WATER_BIRD_SPOTLIGHT, JadePhase.SURVIVE_FOR_5_COST)
            or (phase == JadePhase.TRANSITION and ((view.plane == 1 and nk >= (1, 4)) or view.plane >= 2))
        )
        if want_wb_on_board:
            wb = self._find_water_bird(view)
            board_has_wb = any(is_water_bird(u.name) for u in view.board_units())
            if wb is not None and wb.zone == "bench" and not board_has_wb:
                astro_names = {norm_name(r) for r in ASTROPOLIS_ROLES}
                swap_cands = [
                    u for u in view.board_units()
                    if not u.fixed
                    and not is_jade(u.name)
                    and not is_water_bird(u.name)
                    and not is_five_cost_role(u.name, u.cost)
                ]
                if swap_cands:
                    swap_cands.sort(key=lambda u: (1 if (self.ctx.social_acquired and norm_name(u.name) in astro_names) else 0, u.stars, u.cost or 1))
                    victim = swap_cands[0]
                    return {
                        "actions": [
                            {
                                "type": "move",
                                "zone": "bench",
                                "index": wb.index,
                                "to_zone": victim.zone,
                                "to_index": victim.index,
                                "reason": f"确保 {WATER_BIRD} 在场触发光环，与 {victim.name} 换位上场",
                            }
                        ]
                    }

        # 3) 及时卖掉备战席无用杂卡以获取利息 / 腾备战席 / 供主动搜牌
        sell_actions = self._plan_sell_useless_bench(view, phase)
        if sell_actions:
            return {"actions": sell_actions}

        # 4) 目标导向主动搜牌
        if self.cfg.enable_active_search:
            if (
                phase == JadePhase.TRANSITION
                and view.plane == 1
                and nk >= (1, 4)
                and view.level is not None
                and view.level < self.cfg.transition_target_level
                and view.gold is not None
                and view.gold >= 4 + self.cfg.min_gold_for_roll + 10
            ):
                return {
                    "actions": [
                        {
                            "type": "buy_exp",
                            "times": 1,
                            "reason": f"[transition] 升至 {self.cfg.transition_target_level} 级稳血线并提高 5 费概率",
                        }
                    ]
                }
            if phase in (JadePhase.TRANSITION, JadePhase.FIND_WATER_BIRD_SPOTLIGHT) and self._find_water_bird(view) is None:
                if phase == JadePhase.TRANSITION:
                    hunt_wb = (
                        view.plane >= 2
                        or (view.plane == 1 and nk >= _node_key(self.cfg.transition_hunt_start_node))
                    )
                    level_ok = view.level is None or view.level >= self.cfg.transition_target_level
                else:
                    hunt_wb = (view.plane == 1 and nk >= (1, 4)) or view.plane >= 2
                    level_ok = True
                if hunt_wb and level_ok:
                    reserve = (
                        self._spotlight_reserve(view, nk)
                        if phase == JadePhase.TRANSITION
                        else (6 if "光环采购" in view.portal else 10)
                    )
                    can_roll = view.free_refreshes > 0 or (
                        view.gold is None or view.gold >= max(view.refresh_cost, self.cfg.min_gold_for_roll) + reserve
                    )
                    if can_roll:
                        return {"actions": [{"type": "refresh", "reason": f"[{phase.value}] 临近主角光环，主动刷新寻找 {WATER_BIRD}（保留 {reserve} 金）"}]}
            elif phase == JadePhase.SURVIVE_FOR_5_COST:
                if view.level is not None and view.level < self.cfg.prefer_level_before_roll:
                    if view.gold is None or view.gold >= 4 + self.cfg.min_gold_for_roll:
                        reason = (
                            f"[survive_for_5_cost] 升至 {self.cfg.prefer_level_before_roll} 级搜翡翠与千星成员"
                            if not self.ctx.specialist_acquired
                            else f"[survive_for_5_cost] 主动升至 {self.cfg.prefer_level_before_roll} 级搜首个 5 费锚点"
                        )
                        return {"actions": [{"type": "buy_exp", "times": 1, "reason": reason}]}
                elif (
                    (view.level is not None and view.level >= self.cfg.prefer_level_before_roll)
                    or (view.gold is not None and view.gold >= 30)
                ):
                    can_roll = view.free_refreshes > 0 or (
                        view.gold is None or view.gold >= max(view.refresh_cost, self.cfg.min_gold_for_roll)
                    )
                    if can_roll:
                        reason = (
                            "[survive_for_5_cost] 靠社交光环每 2 刷保底千星成员与翡翠"
                            if not self.ctx.specialist_acquired
                            else "[survive_for_5_cost] 主动刷新寻找首个 5 费锚点"
                        )
                        return {"actions": [{"type": "refresh", "reason": reason}]}

        # 5) 若处于 3 星翡翠后的黑市/16羁绊阶段，输出当前规划提示
        if phase in (JadePhase.MONEY_LOOP, JadePhase.SIXTEEN_TRAITS):
            plan = self.money_planner.plan(view)
            hint = "；".join(plan.next_actions_hint)
            return {"actions": [{"type": "ready", "reason": f"[{phase.value}] {hint}"}]}

        return {"actions": [{"type": "ready", "reason": f"[{phase.value}] 过渡阶段保血攒钱吃利息"}]}

    def _plan_sell_useless_bench(self, view: GameView, phase: JadePhase, *, max_sells: int = 4) -> list[dict[str, Any]]:
        """及时卖掉备战席上的无用角色（后半程允许卖高星套利卡），严格保护核心卡。"""
        if not self.cfg.auto_sell_for_interest:
            return []
        bench_units = view.bench_units()
        if not bench_units:
            return []

        board_full = (
            view.pop_cur is not None
            and view.pop_cap is not None
            and view.pop_cur >= view.pop_cap
        )
        ignore_full_board = phase in (
            JadePhase.ROLL_JADE_3STAR,
            JadePhase.SURVIVE_FOR_5_COST,
            JadePhase.MONEY_LOOP,
            JadePhase.SIXTEEN_TRAITS,
        )
        # 未满人口且非主动搜牌/套利阶段时不卖（先留着上场），同谐鸟除外
        if not board_full and not ignore_full_board:
            if not any(is_harmony_bird(u.name) for u in bench_units):
                return []

        need_gold = (
            view.gold is None
            or view.gold < self.cfg.interest_gold_cap
            or ignore_full_board
            or len(bench_units) >= 6
        )

        # 避免对上一轮刚失败的格子重复发送 sell
        failed_bench: set[int] = set()
        if view.last_tool_text and ("不能出售" in view.last_tool_text or "是空的" in view.last_tool_text):
            for m in re.finditer(r"卖掉备战席\s*(\d+)\s*号", view.last_tool_text):
                failed_bench.add(int(m.group(1)))

        astro_names = {norm_name(r) for r in ASTROPOLIS_ROLES}
        elation_names = {norm_name(r) for r in ELATION_ROLES}
        carry_norm = norm_name(self.cfg.transition_carry)
        in_loop = phase in (JadePhase.MONEY_LOOP, JadePhase.SIXTEEN_TRAITS)

        cands: list[UnitSlot] = []
        for u in bench_units:
            if u.index in failed_bench or u.fixed or u.is_item:
                continue
            if u.name in ("", "认不出", "未知"):
                continue
            if not self._safe_to_sell(view, u):
                continue
            if phase == JadePhase.ROLL_JADE_3STAR and u.index == self.cfg.anchor_bench_index:
                continue
            # 核心与 5 费锚点绝不出售
            if is_jade(u.name) or is_water_bird(u.name) or is_aha(u.name) or is_five_cost_role(u.name, u.cost):
                continue

            # 同谐鸟永远无用，即便已满利息/未满人口也优先卖掉
            if is_harmony_bird(u.name):
                cands.append(u)
                continue

            if not board_full and not ignore_full_board:
                continue
            if not need_gold:
                continue

            n = norm_name(u.name)
            # 社交光环到手后保护全部千星商会成员；光环前在非 REROLL_START 且备战席未满（<7）时同样保护，避免刚买即卖损耗经济
            if n in astro_names and (
                self.ctx.social_acquired
                or (phase != JadePhase.REROLL_START and len(bench_units) < 7)
            ):
                continue
            if in_loop:
                # 后半程保留千星商会与欢愉卡用于凑 3 星；其他高星套利卡允许出售换钱
                if n in astro_names or n in elation_names:
                    continue
                cands.append(u)
                continue

            if u.stars >= 2:
                continue
            # 过渡期保留过渡主 C（那刻夏）直到 3 星翡翠达成
            if not self.ctx.jade_3star_done and n == carry_norm:
                continue
            # 若场上已有同名低星卡且凑够升 2 星的对子，暂留备战席
            if phase != JadePhase.ROLL_JADE_3STAR:
                board_same = [bu for bu in view.board_units() if norm_name(bu.name) == n and bu.stars < 2]
                if board_same and view.count_copies_equiv(lambda x: norm_name(x.name) == n) % 3 == 2:
                    continue

            cands.append(u)

        if not cands:
            return []
        # 永远优先卖同谐鸟；过渡期卖低费杂卡；D 翡翠/套利期优先卖高价值卡尽快变现
        if in_loop:
            cands.sort(key=lambda u: (0 if is_harmony_bird(u.name) else 1, -(u.stars * (u.cost or 1)), -(u.cost or 1), -u.index))
        elif phase == JadePhase.ROLL_JADE_3STAR:
            cands.sort(key=lambda u: (0 if is_harmony_bird(u.name) else 1, -(u.cost or 1), -u.index))
        else:
            cands.sort(key=lambda u: (0 if is_harmony_bird(u.name) else 1, u.cost or 1, -u.index))
        return [
            {
                "type": "sell",
                "zone": "bench",
                "index": u.index,
                "reason": f"出售备战席无用角色 {u.name}（{u.stars}星，约 +{u.cost or 1} 金）获取利息/资金",
            }
            for u in cands[:max_sells]
        ]

    def _safe_to_sell(self, view: GameView, unit: UnitSlot) -> bool:
        """供未来扩展卖出逻辑调用的硬安全约束。"""
        anchor = self._find_five_cost_anchor(view)
        return not is_protected_unit_name(
            unit.name,
            jade_3star_done=self.ctx.jade_3star_done,
            rolling_jade=(self.ctx.phase == JadePhase.ROLL_JADE_3STAR),
            anchor_name=(anchor.name if anchor else ""),
        )

    def _score_supply(self, view: GameView, card: ChoiceCard) -> int:
        title = card.title.strip()
        text = f"{title} {card.desc}"
        n = norm_name(title)
        score = 0

        # 绝对核心：知更鸟•晴歌（水鸟），绝不混淆同谐鸟「知更鸟」
        if is_water_bird(title):
            wb_owned = self._find_water_bird(view) is not None
            score += 10000 if not wb_owned else 2000
        elif is_harmony_bird(title):
            score -= 500
        elif is_jade(title):
            score += 5000
        elif is_five_cost_role(title):
            score += 3000 if self._find_five_cost_anchor(view) is None else 400

        # 关键装备/道具
        if ITEM_PERFECT_PROJECTOR in text:
            score += 4000
        if "财富宝钻" in text:
            score += 2000

        # 6 千星商会 / 欢愉 / 过渡主 C / 续航
        astro_names = {norm_name(r) for r in ASTROPOLIS_ROLES}
        elation_names = {norm_name(r) for r in ELATION_ROLES}
        trans_names = {norm_name(r) for r in TRANSITION_PREFERRED}
        sustain_names = {norm_name(r) for r in SUSTAIN_ROLES}

        if n in astro_names or "千星商会" in card.desc:
            score += 800
        if n in elation_names:
            score += 600 if self.ctx.jade_3star_done else 200
        if n == norm_name(self.cfg.transition_carry):
            score += 450
        elif n in trans_names:
            score += 250
        if n in sustain_names:
            score += 350 if (view.hp is not None and view.hp <= 70) else 180

        # 已有 2 张同名卡（可凑二星）或补齐未拥有核心卡
        equiv = view.count_copies_equiv(lambda u: norm_name(u.name) == n)
        if equiv % 3 == 2:
            score += 500
        elif equiv > 0:
            score += 100
        return score

    def _handle_supply(self, view: GameView) -> dict[str, Any]:
        if view.choices:
            scored = sorted(view.choices, key=lambda c: self._score_supply(view, c), reverse=True)
            best = scored[0]
            if best.x is not None and best.y is not None:
                return {
                    "actions": [
                        {"type": "click", "x": best.x, "y": best.y, "reason": f"选中补给组：{best.title}"},
                        {"type": "wait", "seconds": 0.35, "reason": "等待补给确认按钮激活"},
                        {"type": "click_text", "text": "确认", "reason": "确认补给选择"},
                    ]
                }
            if best.mark is not None:
                return {
                    "actions": [
                        {"type": "click", "mark": best.mark, "reason": f"选中补给组：{best.title}"},
                        {"type": "wait", "seconds": 0.35, "reason": "等待补给确认按钮激活"},
                        {"type": "click_text", "text": "确认", "reason": "确认补给选择"},
                    ]
                }
            return {
                "actions": [
                    {"type": "click_text", "text": best.title, "reason": f"选中补给组：{best.title}"},
                    {"type": "wait", "seconds": 0.35, "reason": "等待补给确认按钮激活"},
                    {"type": "click_text", "text": "确认", "reason": "确认补给选择"},
                ]
            }
        # 没有解析出补给组时，绝不反复空点灰色的「确认」按钮
        if view.confirm_grey:
            return self._pause("补给界面未解析出可选补给组，且确认按钮为灰色，已暂停防止空点")
        m_ok = view.mark_of(r"确认|确认选择")
        if m_ok is not None:
            return {"actions": [{"type": "click", "mark": m_ok, "reason": "确认补给选择"}]}
        return self._pause("补给界面未识别到可选补给组与确认按钮，已暂停")

    def _score_encounter(self, view: GameView, card: ChoiceCard) -> int:
        text = f"{card.title} {card.desc}"
        score = 0
        if ITEM_PERFECT_PROJECTOR in text:
            score += 5000
        elif "财富宝钻" in text:
            score += 2500
        elif "红钻" in text or "蓝钻" in text or "星徽" in text:
            score += 600
        if "金币" in text:
            # 早期过渡 / 未拿到 3 星翡翠 / 血量较低时优先选最左侧低难度的金币遭遇
            score += 400 if (not self.ctx.jade_3star_done or (view.hp is not None and view.hp <= 70)) else 120
        if "武装箱" in text or "秘典" in text or "投影仪" in text:
            score += 260
        for k in ECONOMY_KEYWORDS:
            if k in text:
                score += 40
        # 若两项都不匹配关键词，默认偏左侧（遭遇其一，难度更低更稳）
        if card.mark is not None:
            score -= card.mark
        return score

    def _handle_encounter_choice(self, view: GameView) -> dict[str, Any]:
        if view.choices:
            scored = sorted(view.choices, key=lambda c: self._score_encounter(view, c), reverse=True)
            best = scored[0]
            # 上一步已点过该卡且仍停在遭遇界面（例如截图里该卡已高亮选中）时，直接点「选择」避免反复空点卡片
            lt = view.last_tool_text or ""
            already_clicked_card = bool(re.search(rf"点击「{re.escape(best.title)}」", lt))
            if already_clicked_card and not view.confirm_grey:
                m_sel = view.mark_of(r"^选择$")
                if m_sel is not None:
                    return {"actions": [{"type": "click", "mark": m_sel, "reason": f"确认进入遭遇：{best.title}"}]}
                return {"actions": [{"type": "click_text", "text": "选择", "reason": f"确认进入遭遇：{best.title}"}]}
            if best.mark is not None:
                return {
                    "actions": [
                        {"type": "click", "mark": best.mark, "reason": f"选中遭遇奖励：{best.title}"},
                        {"type": "wait", "seconds": 0.35, "reason": "等待遭遇「选择」按钮激活"},
                        {"type": "click_text", "text": "选择", "reason": f"确认进入遭遇：{best.title}"},
                    ]
                }
            return {
                "actions": [
                    {"type": "click_text", "text": best.title, "reason": f"选中遭遇奖励：{best.title}"},
                    {"type": "wait", "seconds": 0.35, "reason": "等待遭遇「选择」按钮激活"},
                    {"type": "click_text", "text": "选择", "reason": f"确认进入遭遇：{best.title}"},
                ]
            }
        if view.confirm_grey:
            return self._pause("遭遇界面未识别到可选卡片，且「选择」按钮为灰色，已暂停防止空点")
        m_sel = view.mark_of(r"^选择$")
        if m_sel is not None:
            return {"actions": [{"type": "click", "mark": m_sel, "reason": "确认遭遇选择"}]}
        return self._pause("遭遇界面未识别到可选卡片与「选择」按钮，已暂停")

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
        """幕后茶歇：jade_farm 一律选右侧回血项，不暂停等人工处理。"""
        marks = {idx: lbl.strip() for idx, lbl in view.marks.items()}
        vals = list(marks.values())
        lt = view.last_tool_text or ""
        exec_part = lt.split("## 现在的界面")[0].split("## 当前界面")[0]
        m_click = re.search(r"点击「([^」]+)」", exec_part)
        last_clicked = m_click.group(1).strip() if m_click else ""
        if "确认" in vals and not view.confirm_grey and last_clicked != "确认":
            return self._tea_click("确认", "确认茶歇回血选项", view)
        if "开启" in vals and "领取茶歇奖励" in view.raw_text and last_clicked != "开启":
            return self._tea_click("开启", "领取茶歇奖励", view)
        for label in ("享用茶歇", "摇一摇", "美餐时间"):
            if label in vals and last_clicked != label:
                return self._tea_click(label, f"茶歇一律选右侧回血：{label}", view)
        for idx, lbl in sorted(marks.items()):
            if lbl != last_clicked and any(k in lbl for k in ("回复", "生命值", "来杯好茶", "回血")):
                return self._tea_click(lbl, f"茶歇一律选右侧回血：{lbl}", view, mark=idx)
        for back in ("返回备战界面", "返回"):
            if back in vals and last_clicked != back:
                return self._tea_click(back, "茶歇回血已完成，返回备战继续对局", view)
        return self._pause("幕后茶歇未识别到右侧回血选项，已暂停防止乱点")

    def _handle_black_market(self, view: GameView) -> dict[str, Any]:
        # 优先购买「完美投影仪」
        m_proj = view.mark_of(ITEM_PERFECT_PROJECTOR)
        if m_proj is not None:
            return {"actions": [{"type": "click", "mark": m_proj, "reason": "黑市优先购买「完美投影仪」"}]}
        if self.ctx.jade_3star_done:
            # 暂时没有完美投影仪或未校对黑市按钮坐标：先关闭回到备战，避免死循环
            return {"actions": [{"type": "click", "x": BLACK_MARKET_CLOSE[0], "y": BLACK_MARKET_CLOSE[1], "reason": "关闭黑市返回备战（未识别到完美投影仪按钮）"}]}
        return {"actions": [{"type": "click", "x": BLACK_MARKET_CLOSE[0], "y": BLACK_MARKET_CLOSE[1], "reason": "暂不需要黑市，返回备战"}]}

    def _handle_default_click(self, view: GameView) -> dict[str, Any]:
        if view.screen == "quit_dialog":
            if self.ctx.want_restart and self.cfg.auto_restart:
                m_quit = view.mark_of(r"(放弃|结束)并结算")
                self.ctx.restarts_used += 1
                reason = self.ctx.restart_reason or "主动重开"
                self.ctx.reset_run(keep_restarts=True, reason=f"abandoned:{reason}")
                if m_quit is not None:
                    return {"actions": [{"type": "click", "mark": m_quit, "reason": f"确认放弃并结算重开：{reason}"}]}
                return {"actions": [{"type": "click_text", "text": "放弃并结算", "reason": f"确认放弃并结算重开：{reason}"}]}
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
        if view.screen == "mode_resume":
            if self.ctx.want_restart and self.cfg.auto_restart:
                return self._request_restart(view, self.ctx.restart_reason or "重新开始凹开局")
            m = view.mark_of(r"继续")
            if m is not None:
                return {"actions": [{"type": "click", "mark": m, "reason": "继续当前对局"}]}
        if view.screen == "abandon_confirm":
            if self.ctx.want_restart and self.cfg.auto_restart:
                self.ctx.restarts_used += 1
                reason = self.ctx.restart_reason or "主动重开"
                self.ctx.reset_run(keep_restarts=True, reason=f"abandoned:{reason}")
                return {"actions": [{"type": "click", "x": ABANDON_CONFIRM_POINT[0], "y": ABANDON_CONFIRM_POINT[1], "reason": "确认放弃并结算以重新开局"}]}
            return self._pause("出现放弃并结算确认框，但未处于重开流程，已暂停")
        if view.screen == "spotlight_info":
            if view.spotlight_reselect_left > 0 and not self.ctx.social_acquired:
                m_rs = view.mark_of(r"重选主角")
                if m_rs is not None:
                    return {"actions": [{"type": "click", "mark": m_rs, "reason": "使用重选次数为知更鸟•晴歌再凹社交光环"}]}
            return {"actions": [{"type": "click", "x": SPOTLIGHT_INFO_CLOSE[0], "y": SPOTLIGHT_INFO_CLOSE[1], "reason": "关闭主角光环与奇遇详情"}]}
        if view.screen == "spotlight_replace":
            if self.ctx.social_acquired:
                m_cancel = view.mark_of(r"取消")
                if m_cancel is not None:
                    return {"actions": [{"type": "click", "mark": m_cancel, "reason": "已持有社交光环，取消替换"}]}
            return self._pause("出现替换主角光环弹窗，已暂停供人工确认")
        return self._pause(f"未识别或未适配界面 `{view.screen or 'unknown'}`，遵循安全原则暂停不乱点")

    def _wrap_decision(self, view: GameView, res: dict[str, Any]) -> dict[str, Any]:
        """补齐 cwagent Decision 必填的 analysis 字段，确保 act 校验通过。"""
        if "analysis" in res and isinstance(res["analysis"], str) and res["analysis"].strip():
            return res
        actions = res.get("actions") or []
        summary = "；".join(str(a.get("reason") or a.get("type") or "") for a in actions[:3] if isinstance(a, dict))
        analysis = f"[jade_farm:{self.ctx.phase.value}|{view.screen or 'unknown'}] {summary or '执行下一步操作'}"
        return {"analysis": analysis, **res}

    def observe(self, view: GameView) -> JadePhase:
        """只同步整局事实与阶段，不生成动作（供 G1 阶段交棒给规则引擎前使用）。"""
        self._sync_facts(view)
        return self._update_phase(view)

    def should_delegate_g1(self, view: GameView) -> bool:
        """G1 战力阶段是否交由内置 G1 规则引擎决策（禁用条件与重开流程仍由本状态机处理）。"""
        if not (
            self.cfg.enable_g1_combat
            and self.ctx.phase == JadePhase.G1_COMBAT
            and not self.ctx.want_restart
            and view.screen in G1_DELEGATE_SCREENS
        ):
            return False
        if (not self.ctx.specialist_acquired or view.plane == 1) and self._check_banned(view):
            return False
        return True

    def decide(self, view: GameView) -> tuple[str, dict[str, Any]]:
        self._sync_facts(view)

        # 未知界面熔断：
        # - `other` 可能是结算/重开淡入过场（如「放弃并结算」后的「挑战失败」帧），先等待最多 max_unknown_steps 步
        # - 其它未适配界面仍立即暂停不乱点
        if view.screen and view.screen not in KNOWN_SCREENS:
            self.ctx.unknown_streak += 1
            if view.screen == "other" and self.ctx.unknown_streak < self.cfg.max_unknown_steps:
                return "act", self._wrap_decision(
                    view,
                    {"actions": [{"type": "wait", "seconds": 1.5, "reason": f"等待过场动画结束 ({self.ctx.unknown_streak}/{self.cfg.max_unknown_steps})"}]},
                )
            return "act", self._wrap_decision(view, self._pause(f"遇到未适配界面 `{view.screen}`，暂停保留现场不乱点"))
        else:
            self.ctx.unknown_streak = 0

        # 禁用条件检查（仅开局前/早期）
        if not self.ctx.specialist_acquired or view.plane == 1:
            banned = self._check_banned(view)
            if banned:
                return "act", self._wrap_decision(view, self._request_restart(view, banned))

        # 已标记重开且已进入备战阶段 -> 直接按 Esc 唤出「是否中断挑战」对话框
        if self.ctx.want_restart and view.screen == "prepare":
            return "act", self._wrap_decision(view, self._request_restart(view, self.ctx.restart_reason or "主动重开"))

        # 回到首页/模式页/难度页时，或无重开标记重新进入开局投资环境页时，清理上一局残留状态
        dirty_run_state = (
            self.ctx.want_restart
            or bool(self.ctx.last_node)
            or self.ctx.specialist_acquired
            or self.ctx.social_acquired
            or self.ctx.jade_3star_done
            or self.ctx.phase != JadePhase.REROLL_START
            or bool(self.ctx.spotlight_rerolls_used)
            or bool(self.ctx.spotlight_deploy_retries)
        )
        if view.screen in ("home", "mode_select", "difficulty") and dirty_run_state:
            self.ctx.reset_run(keep_restarts=True, reason=f"new_run_screen:{view.screen}")
        elif (
            view.screen == "environment_choice"
            and not self.ctx.want_restart
            and (
                self.ctx.last_node not in ("", "1-1")
                or self.ctx.social_acquired
                or self.ctx.specialist_acquired
                or self.ctx.jade_3star_done
            )
        ):
            self.ctx.reset_run(keep_restarts=True, reason="new_run_environment_choice")

        phase = self._update_phase(view)

        if view.screen != "environment_choice":
            self.ctx.pending_portal_pick = ""
            self.ctx.pending_portal_confirm = False

        # 路由各界面
        if view.screen == "environment_choice":
            res = self._handle_environment_choice(view)
        elif view.screen == "strategy_choice":
            res = self._handle_strategy_choice(view)
        elif view.screen == "spotlight_choice":
            res = self._handle_spotlight_choice(view)
        elif view.screen == "supply":
            res = self._handle_supply(view)
        elif view.screen == "tea_break":
            res = self._handle_tea_break(view)
        elif view.screen == "encounter_choice":
            res = self._handle_encounter_choice(view)
        elif view.screen == "black_market":
            res = self._handle_black_market(view)
        elif view.screen == "rail_shop":
            res = {
                "actions": [
                    {
                        "type": "click",
                        "x": BLACK_MARKET_CLOSE[0],
                        "y": BLACK_MARKET_CLOSE[1],
                        "reason": "关闭开拓商店返回备战（jade_farm 不使用开拓银轨商店）",
                    }
                ]
            }
        elif view.screen == "prepare":
            if phase == JadePhase.ROLL_JADE_3STAR:
                res = self._prepare_roll_jade(view)
            else:
                res = self._prepare_general(view, phase)
        else:
            res = self._handle_default_click(view)

        # 连续同屏同操作熔断，防止无限循环
        # 忽略易波动的 node（跨 episode 首轮会回显旧节点）、mark 编号（OCR 抖动）和 reason（避免动态计数绕过熔断）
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
            )
            for a in actions
        ]
        if (
            view.screen == "prepare"
            and len(actions) == 1
            and actions[0].get("type") == "refresh"
        ):
            shop_sig = tuple(s.name for s in view.shop if not s.empty)
            sig = f"{view.screen}:{norm_actions}:{view.gold}:{shop_sig}"
        elif (
            view.screen == "strategy_choice"
            and view.strategy_refresh_marks
            and len(actions) == 1
            and actions[0].get("type") == "click"
        ):
            sig = f"{view.screen}:{norm_actions}:rf={tuple(view.strategy_refresh_marks)}"
        elif (
            view.screen == "spotlight_choice"
            and len(actions) == 1
            and actions[0].get("type") == "click"
            and not (
                actions[0].get("x") == SPOTLIGHT_RETURN_PREPARE[0]
                and actions[0].get("y") == SPOTLIGHT_RETURN_PREPARE[1]
            )
        ):
            sig = (
                f"{view.screen}:{norm_actions}"
                f"|sp={view.spotlight_refresh_left}|c={view.spotlight_refresh_cost}"
                f"|g={view.gold}|ch={tuple(c.title for c in view.choices)}"
            )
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
        out: dict[str, Any] = {
            "phase": self.ctx.phase.value,
            "specialist_acquired": self.ctx.specialist_acquired,
            "specialist_period": self.ctx.specialist_period,
            "social_acquired": self.ctx.social_acquired,
            "jade_3star_done": self.ctx.jade_3star_done,
            "restarts_used": self.ctx.restarts_used,
            "want_restart": self.ctx.want_restart,
            "restart_reason": self.ctx.restart_reason,
            "spotlight_deploy_retries": self.ctx.spotlight_deploy_retries,
            "pending_strategy_pick": self.ctx.pending_strategy_pick,
            "pending_social_pick": self.ctx.pending_social_pick,
            "sync": self.ctx.sync.snapshot(),
        }
        if view is not None:
            out["money_loop"] = self.money_planner.plan(view).__dict__
            out["sixteen_traits"] = self.traits_planner.as_dict(view)
        return out
