"""完美投影仪 + 阿哈刷钱专用状态机。

假设：当前对局已经拿到 3 星翡翠并拥有星神★阿哈（4/5/7 费均可，优先高费）。
循环：
1. 备战阶段道具栏有「完美投影仪」→ 拖到星神★阿哈身上生成 1 星复制体（或游戏自动卖掉）；
2. 复制体出现在备战席 → 卖掉它换钱（1 星阿哈按费用全额返还：5 费=5 金，7 费=7 金）；
3. 道具用完后，点黑市入口（标号或配置坐标）打开黑市；
4. 黑市里买「完美投影仪」（9 金 3 个）；买完后关闭黑市回备战继续用；
5. 再进黑市时点「刷新轮换商品」补货，循环直到金币达到 target_gold（默认 1000）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..jade_farm.config import JadeFarmConfig
from ..jade_farm.knowledge import is_aha
from ..jade_farm.parser import GameView, ItemSlot, UnitSlot
from ..jade_farm.state_machine import JadeFarmStateMachine
from .config import ProjectorFarmConfig

PROJECTOR_NAME = "完美投影仪"
BLACK_MARKET_CLOSE = (0.006, 0.011)

_FAIL_HINTS = (
    "失败",
    "备战席已满",
    "买不进",
    "金币不足",
    "不可使用",
    "无法使用",
    "无法购买",
    "售罄",
    "已售完",
    "没拖",
    "没有空位",
    "不能拖动",
    "未生效",
    "没有生效",
)


def _mark_labels(view: GameView) -> list[tuple[int, str]]:
    return sorted((int(k), str(v).strip()) for k, v in view.marks.items())


def _is_projector_item(item: ItemSlot) -> bool:
    name = (item.name or "").strip()
    return PROJECTOR_NAME in name and "开拓" not in name and "阿哈" not in name


def _find_projector_item(view: GameView) -> ItemSlot | None:
    for it in view.items:
        if _is_projector_item(it):
            return it
    return None


def _projector_count(view: GameView) -> int:
    return sum(int(it.count or 1) for it in view.items if _is_projector_item(it))


def _bench_aha_indices(view: GameView) -> set[int]:
    return {u.index for u in view.bench_units() if is_aha(u.name)}


def _find_aha(view: GameView) -> UnitSlot | None:
    cands = [u for u in view.all_units() if is_aha(u.name)]
    if not cands:
        return None

    def key(u: UnitSlot) -> tuple[int, int, int, int]:
        on_board = 0 if u.zone in ("front", "back") else 1
        return (on_board, -(u.cost or 0), -(u.stars or 1), u.index)

    return min(cands, key=key)


def _find_projector_mark(view: GameView) -> int | None:
    for idx, label in _mark_labels(view):
        if "道具" in label:
            continue
        if PROJECTOR_NAME in label:
            return idx
    return None


def _find_refresh_mark(view: GameView) -> int | None:
    cands: list[tuple[int, int]] = []
    for idx, label in _mark_labels(view):
        s = label.replace(" ", "")
        if not s:
            continue
        if any(k in s for k in ("刷新轮换", "刷新商品", "重置商品", "重置")):
            cands.append((0, idx))
        elif "刷新" in s:
            cands.append((1, idx))
    if not cands:
        return None
    cands.sort()
    return cands[0][1]


def _find_open_market_mark(view: GameView) -> int | None:
    for idx, label in _mark_labels(view):
        s = label.strip()
        if "黑市主理人" in s:
            continue
        if s in ("黑市", "黑市商店") or "黑市商店" in s or re.match(r"^黑市(?!主理人)", s):
            return idx
    return None


def _last_tool_failed(view: GameView) -> bool:
    text = view.last_tool_text or ""
    if not text:
        return False
    # 只看执行结果部分，避免把界面说明里的“失败”字样当成本次失败
    head = text.split("## 现在的界面", 1)[0].split("## 当前界面", 1)[0]
    return any(k in head for k in _FAIL_HINTS)


def _view_gold(view: GameView) -> int | None:
    if view.gold is not None:
        return view.gold
    text = view.raw_text or ""
    for marker in ("## 当前界面", "## 现在的界面"):
        i = text.rfind(marker)
        if i >= 0:
            text = text[i:]
            break
    val: int | None = None
    for m in re.finditer(r"(?:^|\n)\s*(?:[-•*]\s*)?(?:经济[:：]\s*)?金币\s*(?:最后确认\s*)?(\d+)", text):
        val = int(m.group(1))
    return val


@dataclass
class ProjectorContext:
    pending_drag: dict[str, Any] | None = None
    pending_copy_watch: dict[str, Any] | None = None
    pending_buy: bool = False
    pending_buy_gold_before: int | None = None
    pending_refresh: bool = False
    pending_refresh_gold_before: int | None = None
    close_market_after_buy: bool = False
    market_needs_refresh: bool = False
    cycle_refresh_spend: int = 0
    refresh_cost: int | None = None
    drag_failures: int = 0
    bought_bundles: int = 0
    projectors_used: int = 0
    copies_sold: int = 0
    last_aha_cost: int | None = None
    gold_peak: int | None = None
    last_node: str = ""
    last_screen: str = ""
    last_action_sig: str = ""
    screen_streak: int = 0
    pause_reason: str = ""
    stopped: bool = False
    stop_reason: str = ""

    def reset(self) -> None:
        self.__dict__.update(ProjectorContext().__dict__)


class ProjectorFarmStateMachine:
    """纯规则状态机：输入 GameView -> 输出 (tool_name, tool_args)。"""

    def __init__(self, cfg: ProjectorFarmConfig | None = None) -> None:
        self.cfg = cfg or ProjectorFarmConfig()
        self.ctx = ProjectorContext()
        self._tea = JadeFarmStateMachine(JadeFarmConfig(
            auto_restart=False,
            enable_g1_combat=False,
            enable_bench_toggle_sync=False,
            restart_on_spotlight_miss=False,
        ))

    # ------------------------------------------------------------ 工具
    def _pause(self, reason: str) -> dict[str, Any]:
        return {"actions": [{"type": "pause", "reason": reason}]}

    def _wrap_decision(self, view: GameView, res: dict[str, Any]) -> dict[str, Any]:
        if isinstance(res.get("analysis"), str) and res["analysis"].strip():
            return res
        actions = res.get("actions") or []
        summary = "；".join(str(a.get("reason") or a.get("type") or "") for a in actions[:3] if isinstance(a, dict))
        analysis = f"[projector_farm|{view.screen or 'unknown'}] {summary or '执行下一步操作'}"
        return {"analysis": analysis, **res}

    def _bundle_profit(self, view: GameView) -> int:
        cost = self.ctx.last_aha_cost
        if cost is None:
            aha = _find_aha(view)
            if aha is not None and aha.cost:
                cost = int(aha.cost)
        if cost is None:
            cost = 5
        return max(0, int(self.cfg.projectors_per_bundle) * int(cost) - int(self.cfg.projector_bundle_cost))

    def _refresh_budget(self, view: GameView) -> int:
        if int(self.cfg.max_refresh_spend_per_cycle) > 0:
            return int(self.cfg.max_refresh_spend_per_cycle)
        return self._bundle_profit(view)

    # ------------------------------------------------------------ 上一步结果核对
    def _reconcile(self, view: GameView) -> None:
        ctx = self.ctx
        screen = view.screen or "unknown"
        gold = _view_gold(view)
        failed = _last_tool_failed(view)

        if ctx.pending_buy:
            ctx.pending_buy = False
            before = ctx.pending_buy_gold_before
            ctx.pending_buy_gold_before = None
            if failed:
                snippet = (view.last_tool_text or "").strip().splitlines()[-1][:120] if (view.last_tool_text or "").strip() else ""
                ctx.pause_reason = f"购买完美投影仪失败（{snippet or '可能有金币不足/已售罄'}）"
                ctx.market_blocked = True
            elif before is not None and gold is not None:
                if before - gold >= max(1, int(self.cfg.projector_bundle_cost) - 2):
                    ctx.bought_bundles += 1
                    ctx.close_market_after_buy = True
                    ctx.market_needs_refresh = False
                    ctx.market_blocked = False
                    ctx.cycle_refresh_spend = 0
                else:
                    ctx.pause_reason = (
                        f"点购完美投影仪后金币没有扣除（购买前 {before}，现在 {gold}），"
                        "可能没点中购买或金币不足，已暂停请人工确认"
                    )
                    ctx.market_blocked = True
            else:
                # 读不到金币时，没有失败提示就按购买成功处理
                ctx.bought_bundles += 1
                ctx.close_market_after_buy = True
                ctx.market_needs_refresh = False
                ctx.market_blocked = False
                ctx.cycle_refresh_spend = 0
            return

        if ctx.pending_refresh:
            ctx.pending_refresh = False
            before = ctx.pending_refresh_gold_before
            ctx.pending_refresh_gold_before = None
            ctx.market_needs_refresh = False
            if failed:
                snippet = (view.last_tool_text or "").strip().splitlines()[-1][:120] if (view.last_tool_text or "").strip() else ""
                ctx.pause_reason = f"刷新黑市轮换商品失败（{snippet or '没有找到刷新按钮或金币不足'}）"
                ctx.market_blocked = True
            else:
                if before is not None and gold is not None and gold < before:
                    cost = before - gold
                    ctx.refresh_cost = cost
                    ctx.cycle_refresh_spend += cost
                budget = self._refresh_budget(view)
                if budget > 0 and ctx.cycle_refresh_spend >= budget:
                    ctx.pause_reason = (
                        f"周期内刷新轮换商品已花 {ctx.cycle_refresh_spend} 金，达到单包利润 {budget} 金；"
                        "继续刷新会亏钱，已暂停（可手动补货或调大 max_refresh_spend_per_cycle）"
                    )
            return

        if ctx.pending_drag is not None:
            if screen != "prepare":
                return
            pd = ctx.pending_drag
            ctx.pending_drag = None
            cur_total = _projector_count(view)
            before_total = int(pd.get("item_total_before") or 0)
            bench_now = _bench_aha_indices(view)
            before_bench = set(pd.get("bench_before") or [])
            new_idx = sorted(bench_now - before_bench)
            gold_before = pd.get("gold_before")
            if failed:
                ctx.drag_failures += 1
                if ctx.drag_failures >= int(self.cfg.max_drag_failures):
                    snippet = (view.last_tool_text or "").strip().splitlines()[-1][:120] if (view.last_tool_text or "").strip() else ""
                    ctx.pause_reason = (
                        f"完美投影仪复制阿哈失败（{snippet or '道具未消耗/目标未变化'}）；"
                        "请确认备战席有至少 1 个空位、阿哈在场且道具还在"
                    )
                return
            if new_idx:
                # 本模式禁止卖人：复制体留给游戏自动卖出（只会等待一次，不产生任何 sell 动作）
                ctx.pending_copy_watch = {"indices": new_idx, "gold_before": gold_before}
                ctx.projectors_used += 1
                ctx.drag_failures = 0
                return
            gained = gold_before is not None and gold is not None and gold > gold_before
            if gained or cur_total < before_total:
                # 没有新备战席阿哈但金币增加/道具消耗：游戏自动卖出复制体
                ctx.projectors_used += 1
                ctx.copies_sold += 1
                ctx.drag_failures = 0
                return
            ctx.drag_failures += 1
            if ctx.drag_failures >= int(self.cfg.max_drag_failures):
                ctx.pause_reason = "使用完美投影仪后道具数量和备用席都没有变化，已暂停请人工确认"
            return

        if ctx.pending_copy_watch is not None:
            if screen != "prepare":
                return
            watch = ctx.pending_copy_watch
            bench_now = _bench_aha_indices(view)
            watched = set(watch.get("indices") or [])
            before = watch.get("gold_before")
            gained = before is not None and gold is not None and gold > before
            if gained or not (watched & bench_now):
                ctx.copies_sold += 1
                ctx.drag_failures = 0
                ctx.pending_copy_watch = None
                return
            ctx.pending_copy_watch = None
            ctx.pause_reason = (
                "复制后备战席仍留着阿哈复制体且没有自动卖出；本模式禁止卖人，"
                "已暂停等你手动处理（确认游戏自动卖出/腾出位置后再继续）"
            )
            return

    # ------------------------------------------------------------ 各界面决策
    def _decide_prepare(self, view: GameView, gold: int | None) -> dict[str, Any]:
        ctx = self.ctx
        if ctx.pending_copy_watch is not None:
            return {
                "actions": [
                    {
                        "type": "wait",
                        "seconds": 1.0,
                        "reason": "复制体出现在备战席，等游戏自动卖出（本模式禁止卖人，不会发 sell）",
                    }
                ]
            }
        item = _find_projector_item(view)
        if item is not None:
            if item.x is None or item.y is None:
                return self._pause("道具栏里的完美投影仪没有坐标，无法拖拽（请确认道具栏行带坐标）")
            if int(item.count or 1) <= 0:
                item = None
        if item is not None:
            aha = _find_aha(view)
            if aha is None:
                return self._pause("备战阶段没有找到星神★阿哈，无法用完美投影仪复制")
            if aha.x is None or aha.y is None:
                return self._pause(f"阿哈（{aha.zone}[{aha.index}]）没有坐标，无法作为拖拽目标")
            total = _projector_count(view)
            if aha.cost:
                ctx.last_aha_cost = int(aha.cost)
            ctx.pending_drag = {
                "item_total_before": total,
                "bench_before": sorted(_bench_aha_indices(view)),
                "gold_before": gold,
                "aha": f"{aha.zone}[{aha.index}]",
                "aha_cost": aha.cost,
            }
            return {
                "actions": [
                    {
                        "type": "drag",
                        "x": float(item.x),
                        "y": float(item.y),
                        "x2": float(aha.x),
                        "y2": float(aha.y),
                        "reason": (
                            f"完美投影仪复制星神★阿哈（{aha.zone}[{aha.index}]{aha.stars}星"
                            f"{aha.cost or '?'}费）卖钱：已复制 {ctx.copies_sold} 次，当前金币 {gold}"
                        ),
                    }
                ]
            }

        # 没有投影仪：去黑市补货
        if gold is None:
            return self._pause("备战界面读不到金币，无法判断能否购买完美投影仪，已暂停")
        if gold < int(self.cfg.projector_bundle_cost):
            return self._pause(
                f"没有完美投影仪，金币 {gold} 不足一包 {self.cfg.projector_bundle_cost} 金；"
                f"已刷 {ctx.bought_bundles} 包 / 复制 {ctx.copies_sold} 次，请手动补金币或关闭本模式"
            )
        mark = _find_open_market_mark(view)
        if mark is not None:
            return {
                "actions": [
                    {
                        "type": "click",
                        "mark": mark,
                        "reason": f"打开黑市商店补货完美投影仪（当前金币 {gold}，已买 {ctx.bought_bundles} 包）",
                    }
                ]
            }
        if self.cfg.open_market_xy is not None:
            x, y = self.cfg.open_market_xy
            return {
                "actions": [
                    {
                        "type": "click",
                        "x": float(x),
                        "y": float(y),
                        "reason": f"按配置坐标打开黑市商店补货完美投影仪（当前金币 {gold}）",
                    }
                ]
            }
        return self._pause(
            "备战界面找不到黑市入口标号（黑市/黑市商店），也没有配置 open_market_xy；"
            "请手动打开黑市后再让本模式接手，或在 data/projector_farm.yaml 配 open_market_xy"
        )

    def _decide_black_market(self, view: GameView, gold: int | None) -> dict[str, Any]:
        ctx = self.ctx
        if ctx.pause_reason:
            return self._pause(ctx.pause_reason)
        # 身上已有投影仪且不是刚买完：先关黑市去用
        if self.cfg.close_market_before_use and not ctx.close_market_after_buy and _projector_count(view) > 0:
            return {
                "actions": [
                    {
                        "type": "click",
                        "x": BLACK_MARKET_CLOSE[0],
                        "y": BLACK_MARKET_CLOSE[1],
                        "reason": "已有完美投影仪，先关闭黑市回备战复制阿哈",
                    }
                ]
            }
        if ctx.close_market_after_buy:
            ctx.close_market_after_buy = False
            ctx.market_needs_refresh = True
            return {
                "actions": [
                    {
                        "type": "click",
                        "x": BLACK_MARKET_CLOSE[0],
                        "y": BLACK_MARKET_CLOSE[1],
                        "reason": (
                            f"已经买到完美投影仪（第 {ctx.bought_bundles} 包），关闭黑市回备战复制阿哈换钱"
                            f"（当前金币 {gold}）"
                        ),
                    }
                ]
            }

        pmark = _find_projector_mark(view)
        rmark = _find_refresh_mark(view)
        budget = self._refresh_budget(view)
        cost = ctx.refresh_cost or 0

        def _refresh_action() -> dict[str, Any] | None:
            nonlocal cost
            if rmark is None:
                return None
            if cost > 0 and budget > 0 and ctx.cycle_refresh_spend + cost >= budget:
                return None
            ctx.market_needs_refresh = False
            ctx.pending_refresh = True
            ctx.pending_refresh_gold_before = gold
            return {
                "actions": [
                    {
                        "type": "click",
                        "mark": rmark,
                        "reason": (
                            f"刷新黑市轮换商品找完美投影仪"
                            f"（本周期刷新已花 {ctx.cycle_refresh_spend}/{budget or '∞'} 金，单次 {ctx.refresh_cost if ctx.refresh_cost is not None else '未知'} 金）"
                        ),
                    }
                ]
            }

        if ctx.market_needs_refresh:
            act = _refresh_action()
            if act is not None:
                return act
            if rmark is None:
                return self._pause("已买完并关闭过一包投影仪，但黑市界面找不到「刷新轮换商品」按钮/标号，无法补货")
            return self._pause(
                f"刷新黑市会超过单包利润（周期已花 {ctx.cycle_refresh_spend}，单次约 {cost}，利润上限 {budget}），已暂停避免亏钱"
            )

        if pmark is not None:
            if gold is not None and gold < int(self.cfg.projector_bundle_cost):
                return self._pause(
                    f"黑市有完美投影仪但金币 {gold} 不足 {self.cfg.projector_bundle_cost} 金，无法购买"
                )
            ctx.pending_buy = True
            ctx.pending_buy_gold_before = gold
            return {
                "actions": [
                    {
                        "type": "click",
                        "mark": pmark,
                        "reason": (
                            f"购买黑市轮换商品的完美投影仪（{self.cfg.projector_bundle_cost} 金 "
                            f"{self.cfg.projectors_per_bundle} 个，第 {ctx.bought_bundles + 1} 包；当前金币 {gold}）"
                        ),
                    }
                ]
            }

        # 没有完美投影仪：刷新轮换商品
        act = _refresh_action()
        if act is not None:
            return act
        if rmark is not None:
            return self._pause(
                f"黑市没有完美投影仪，且继续刷新会超过单包利润（周期已花 {ctx.cycle_refresh_spend}，单次约 {cost}，利润 {budget}），已暂停"
            )
        return self._pause("黑市界面既没有完美投影仪也没有刷新按钮，已暂停请人工确认黑市商品")

    # ------------------------------------------------------------ 对外入口
    def decide(self, view: GameView) -> tuple[str, dict[str, Any]]:
        self._reconcile(view)
        ctx = self.ctx
        gold = _view_gold(view)
        if gold is not None and (ctx.gold_peak is None or gold > ctx.gold_peak):
            ctx.gold_peak = gold
        if view.node:
            ctx.last_node = view.node

        if ctx.pause_reason:
            reason = ctx.pause_reason
            ctx.pause_reason = ""
            ctx.stopped = True
            ctx.stop_reason = reason
            return "act", self._wrap_decision(view, self._pause(reason))
        if gold is not None and gold >= int(self.cfg.target_gold):
            reason = f"已达目标金币 {gold}/{self.cfg.target_gold}，停止刷钱"
            ctx.stopped = True
            ctx.stop_reason = reason
            return "act", self._wrap_decision(view, self._pause(reason))

        screen = view.screen or "unknown"
        if screen == "black_market":
            res = self._decide_black_market(view, gold)
        elif screen == "prepare":
            res = self._decide_prepare(view, gold)
        elif screen == "tea_break":
            res = self._tea._handle_tea_break(view)
        elif screen == "rail_shop":
            res = {"actions": [{"type": "click", "x": BLACK_MARKET_CLOSE[0], "y": BLACK_MARKET_CLOSE[1], "reason": "关闭开拓商店返回备战"}]}
        elif screen == "tap_continue":
            res = {"actions": [{"type": "click_text", "text": "点击空白处继续", "reason": "继续过场"}]}
        elif screen in ("home", "mode_select", "mode_resume", "difficulty"):
            res = self._pause(f"当前在 `{screen}` 界面，请先进入已有对局并在备战或黑市界面启用本模式")
        else:
            res = self._pause(f"投影仪刷钱模式遇到未适配界面 `{screen}`，已暂停保留现场不乱点")

        actions = [a for a in (res.get("actions") or []) if isinstance(a, dict)]
        # 硬保护 1：本模式只靠游戏自动卖出阿哈复制体，任何情况下都不允许主动卖人
        if any(a.get("type") == "sell" for a in actions):
            reason = "安全保护：本模式禁止卖人，检测到出售动作已拦截并暂停"
            ctx.stopped = True
            ctx.stop_reason = reason
            return "act", self._wrap_decision(view, self._pause(reason))
        # 硬保护 2：禁止进入战斗（不发 ready，也不点「出战」按钮/标号）
        for a in actions:
            blocked_battle = False
            typ = a.get("type")
            if typ == "ready":
                blocked_battle = True
            elif typ == "click_text" and str(a.get("text") or "").strip() in ("出战", "开始战斗"):
                blocked_battle = True
            elif typ == "click" and a.get("mark") is not None:
                label = str(view.marks.get(int(a["mark"]), "") or "").strip()
                if label in ("出战", "开始战斗"):
                    blocked_battle = True
            if blocked_battle:
                reason = "安全保护：本模式禁止进入战斗，检测到出战/ready 动作已拦截并暂停"
                ctx.stopped = True
                ctx.stop_reason = reason
                return "act", self._wrap_decision(view, self._pause(reason))
        if any(a.get("type") == "pause" for a in actions):
            ctx.screen_streak = 0
            if not ctx.stop_reason:
                reason = str(actions[0].get("reason") or "")
                ctx.stop_reason = reason
                ctx.stopped = True
            return "act", self._wrap_decision(view, res)

        norm_actions = [
            (
                a.get("type"),
                a.get("text"),
                a.get("key"),
                a.get("x"),
                a.get("y"),
                a.get("x2"),
                a.get("y2"),
                a.get("mark"),
                a.get("slot"),
                a.get("zone"),
                a.get("index"),
                a.get("to_zone"),
                a.get("to_index"),
            )
            for a in actions
        ]
        marks_sig = tuple(sorted(view.marks.values()))
        items_sig = tuple((it.name, it.count) for it in view.items)
        sig = f"{screen}:{norm_actions}|g={gold}|i={items_sig}|m={marks_sig}"
        if sig == ctx.last_action_sig and screen == ctx.last_screen:
            ctx.screen_streak += 1
        else:
            ctx.last_action_sig = sig
            ctx.last_screen = screen
            ctx.screen_streak = 1
        if ctx.screen_streak > int(self.cfg.max_screen_streak):
            ctx.screen_streak = 0
            reason = f"在 `{screen}` 连续执行相同动作超过 {self.cfg.max_screen_streak} 次，熔断暂停"
            ctx.stopped = True
            ctx.stop_reason = reason
            return "act", self._wrap_decision(view, self._pause(reason))

        return "act", self._wrap_decision(view, res)

    def status(self) -> dict[str, Any]:
        c = self.ctx
        return {
            "mode": "projector_farm",
            "target_gold": self.cfg.target_gold,
            "bought_bundles": c.bought_bundles,
            "projectors_used": c.projectors_used,
            "copies_sold": c.copies_sold,
            "gold_peak": c.gold_peak,
            "refresh_cost": c.refresh_cost,
            "cycle_refresh_spend": c.cycle_refresh_spend,
            "last_aha_cost": c.last_aha_cost,
            "last_node": c.last_node,
            "stopped": c.stopped,
            "stop_reason": c.stop_reason,
        }
