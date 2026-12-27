"""Tests for cwagent.projector_farm（完美投影仪 + 阿哈电表倒转刷钱模式）。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

# 确保单元测试不会向运行机的 data/projector_farm 写入测试日志
os.environ.setdefault("CWAGENT_DISABLE_PROJECTOR_FARM_LOG", "1")

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cwagent.projector_farm import (  # noqa: E402
    ProjectorFarmConfig,
    ProjectorFarmStateMachine,
    adapter,
    engine,
    is_projector_farm_model,
)
from cwagent.projector_farm.state_machine import _projector_count, _view_gold  # noqa: E402
from cwagent.jade_farm.parser import parse_messages  # noqa: E402


AHA_FRONT = "1号 星神★阿哈 3星(5费、前台) (0.410,0.451);2号(空) (0.470,0.451)"
JADE_BACK = "1号 翡翠 3星(5费、后台) (0.322,0.638);2号(空) (0.382,0.638)"
BENCH_EMPTY = "1号(空) (0.229,0.845);2号(空) (0.293,0.845)"
ITEM_LINE = (
    "道具栏(右上角,从右往左;用法是把道具拖到角色或装备上,drag 从括号里的坐标拖;数量以截图为准):"
    "完美投影仪×{n}(0.961,0.152)、冶金炉×1(0.921,0.152)"
)


def prep_msg(gold: int = 20, items: int = 3, bench: str = BENCH_EMPTY, marks: str = "1=黑市商店;2=商店;3=刷新") -> str:
    item_line = (ITEM_LINE.format(n=items) + "\n") if items > 0 else ""
    return (
        "## 当前界面\n"
        "程序判断的界面类型:prepare\n"
        f"节点 3-4,小队生命 70,金币 {gold},等级 10,经验 0/80,上场 12/12\n"
        f"- 前台:{AHA_FRONT}\n"
        f"- 后台:{JADE_BACK}\n"
        f"- 备战席:{bench}\n"
        + item_line
        + f"## 截图标号\n{marks}\n"
    )


def market_msg(gold: int = 20, marks: str = "1=轮换商品;2=完美投影仪;3=9;4=刷新轮换商品;5=招牌商品") -> str:
    return (
        "## 当前界面\n"
        "程序判断的界面类型:black_market\n"
        f"节点 3-4,小队生命 70,金币 {gold},等级 10,经验 0/80,上场 12/12\n"
        f"## 截图标号\n{marks}\n"
    )


def view(content: str, tool: str | None = None):
    msgs = [{"role": "user", "content": content}]
    if tool is not None:
        msgs.append({"role": "tool", "content": tool})
    return parse_messages(msgs)


class ProjectorFarmParsingAndBasicTests(unittest.TestCase):
    def test_model_aliases(self) -> None:
        for name in ("cw-projector-farm", "builtin:projector_farm", "projector_farm", "projector-farm"):
            self.assertTrue(is_projector_farm_model(name))
        self.assertFalse(is_projector_farm_model("cw-jade-farm"))
        self.assertFalse(is_projector_farm_model(None))

    def test_parse_real_item_bar_format(self) -> None:
        v = view(prep_msg(items=3))
        self.assertEqual(len(v.items), 2)
        self.assertEqual(v.items[0].name, "完美投影仪")
        self.assertEqual(v.items[0].count, 3)
        self.assertAlmostEqual(v.items[0].x, 0.961)
        self.assertAlmostEqual(v.items[0].y, 0.152)
        self.assertEqual(v.items[1].name, "冶金炉")
        self.assertEqual(v.items[1].count, 1)
        self.assertEqual(_projector_count(v), 3)

    def test_legacy_item_bar_format_still_parsed(self) -> None:
        v = parse_messages([{"role": "user", "content": (
            "## 现在界面\n程序判断的界面类型:prepare\n"
            "节点 3-4,小队生命 70,金币 20,等级 10,经验 0/80,上场 12/12\n"
            "- 前台:1号 星神★阿哈 3星(5费、前台) (0.410,0.451)\n"
            "- 后台:1号 翡翠 3星(5费、后台) (0.322,0.638)\n"
            "- 备战席:1号(空) (0.229,0.845)\n"
            "道具栏:1号 完美投影仪×2;2号 冶金炉×1\n"
        )}])
        self.assertEqual(len(v.items), 2)
        self.assertEqual(v.items[0].name, "完美投影仪")
        self.assertEqual(v.items[0].count, 2)
        self.assertEqual(v.items[1].name, "冶金炉")

    def test_prepare_drag_never_sells_and_pauses_if_copy_remains(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        _, ta = sm.decide(view(prep_msg(gold=20, items=3)))
        act = ta["actions"][0]
        self.assertEqual(act["type"], "drag")
        self.assertAlmostEqual(act["x"], 0.961)
        self.assertAlmostEqual(act["y"], 0.152)
        self.assertAlmostEqual(act["x2"], 0.410)
        self.assertAlmostEqual(act["y2"], 0.451)

        # 拖完后备战席出现 1 星阿哈复制体：本模式禁止卖人，只会 wait 等游戏自动卖，绝不发 sell
        bench_copy = "1号 星神★阿哈 1星(5费、前台) (0.229,0.845);2号(空) (0.293,0.845)"
        _, ta2 = sm.decide(view(prep_msg(gold=20, items=2, bench=bench_copy)))
        self.assertEqual(ta2["actions"][0]["type"], "wait")
        self.assertTrue(all(a["type"] != "sell" for a in ta2["actions"]))
        # 等待后复制体还在（没有自动卖出）→ 暂停等人工，仍然不卖人
        _, ta3 = sm.decide(view(prep_msg(gold=20, items=2, bench=bench_copy)))
        self.assertEqual(ta3["actions"][0]["type"], "pause")
        self.assertIn("禁止卖人", ta3["actions"][0]["reason"])
        self.assertEqual(sm.ctx.copies_sold, 0)

    def test_sell_action_is_hard_blocked(self) -> None:
        from unittest import mock

        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        with mock.patch.object(
            sm, "_decide_prepare",
            return_value={"actions": [{"type": "sell", "zone": "bench", "index": 1, "reason": "测试"}]},
        ):
            _, ta = sm.decide(view(prep_msg(gold=20, items=0)))
        self.assertEqual(ta["actions"][0]["type"], "pause")
        self.assertIn("禁止卖人", ta["actions"][0]["reason"])

    def test_battle_entry_is_hard_blocked(self) -> None:
        from unittest import mock

        # ready 动作被拦截
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        with mock.patch.object(
            sm, "_decide_prepare",
            return_value={"actions": [{"type": "ready", "reason": "测试出战"}]},
        ):
            _, ta = sm.decide(view(prep_msg(gold=20, items=0)))
        self.assertEqual(ta["actions"][0]["type"], "pause")
        self.assertIn("禁止进入战斗", ta["actions"][0]["reason"])

        # 点击「出战」标号/文字的兜底动作也被拦截
        sm2 = ProjectorFarmStateMachine(ProjectorFarmConfig())
        with mock.patch.object(
            sm2, "_decide_prepare",
            return_value={"actions": [{"type": "click", "mark": 1, "reason": "测试"}]},
        ):
            _, ta2 = sm2.decide(view(prep_msg(gold=20, items=0, marks="1=出战;2=商店")))
        self.assertEqual(ta2["actions"][0]["type"], "pause")
        self.assertIn("禁止进入战斗", ta2["actions"][0]["reason"])

        sm3 = ProjectorFarmStateMachine(ProjectorFarmConfig())
        with mock.patch.object(
            sm3, "_decide_prepare",
            return_value={"actions": [{"type": "click_text", "text": "出战", "reason": "测试"}]},
        ):
            _, ta3 = sm3.decide(view(prep_msg(gold=20, items=0)))
        self.assertEqual(ta3["actions"][0]["type"], "pause")
        self.assertIn("禁止进入战斗", ta3["actions"][0]["reason"])

    def test_drag_auto_sold_copy_gives_gold_without_bench_change(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        _, ta = sm.decide(view(prep_msg(gold=20, items=3)))
        self.assertEqual(ta["actions"][0]["type"], "drag")
        # 备战席没变化、道具少 1 个、金币 +5（游戏自动把复制体卖掉）
        _, ta2 = sm.decide(view(prep_msg(gold=25, items=2)))
        self.assertEqual(ta2["actions"][0]["type"], "drag")
        self.assertEqual(sm.ctx.copies_sold, 1)
        self.assertEqual(sm.ctx.projectors_used, 1)

    def test_drag_failure_pauses_after_retry_limit(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig(max_drag_failures=2))
        sm.decide(view(prep_msg(gold=20, items=3)))
        fail_tool = "## 执行结果\n- 拖动道具「完美投影仪」:失败(备战席已满)\n"
        # 第 1 次失败后重试
        _, ta = sm.decide(view(prep_msg(gold=20, items=3), tool=fail_tool))
        self.assertEqual(ta["actions"][0]["type"], "drag")
        # 第 2 次失败达到上限 -> 暂停
        _, ta2 = sm.decide(view(prep_msg(gold=20, items=3), tool=fail_tool))
        self.assertEqual(ta2["actions"][0]["type"], "pause")

    def test_target_gold_and_insufficient_gold_pause(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig(target_gold=1000))
        _, ta = sm.decide(view(prep_msg(gold=1000, items=3)))
        self.assertEqual(ta["actions"][0]["type"], "pause")
        self.assertIn("已达目标金币", ta["actions"][0]["reason"])

        sm2 = ProjectorFarmStateMachine(ProjectorFarmConfig())
        _, ta2 = sm2.decide(view(prep_msg(gold=5, items=0)))
        self.assertEqual(ta2["actions"][0]["type"], "pause")
        self.assertIn("不足", ta2["actions"][0]["reason"])

    def test_open_market_by_mark_or_config_xy(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        _, ta = sm.decide(view(prep_msg(gold=20, items=0, marks="1=商店;2=黑市商店;3=刷新")))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 2)

        sm2 = ProjectorFarmStateMachine(ProjectorFarmConfig(open_market_xy=(0.31, 0.27)))
        _, ta2 = sm2.decide(view(prep_msg(gold=20, items=0, marks="1=商店;2=刷新")))
        self.assertEqual(ta2["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta2["actions"][0]["x"], 0.31)
        self.assertAlmostEqual(ta2["actions"][0]["y"], 0.27)

        # 默认坐标：黑市主理人羁绊右侧图标（无文字标号也能打开）
        sm3 = ProjectorFarmStateMachine(ProjectorFarmConfig())
        _, ta3 = sm3.decide(view(prep_msg(gold=20, items=0, marks="1=商店;2=刷新")))
        self.assertEqual(ta3["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta3["actions"][0]["x"], 0.127)
        self.assertAlmostEqual(ta3["actions"][0]["y"], 0.244)

    def test_unknown_screen_pauses(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        _, ta = sm.decide(view("## 当前界面\n程序判断的界面类型:totally_unknown_modal\n"))
        self.assertEqual(ta["actions"][0]["type"], "pause")

    def test_tea_break_picks_right_heal(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        msg = (
            "## 当前界面\n程序判断的界面类型:tea_break\n节点 3-4,小队生命 40,金币 20\n"
            "## 截图标号\n1=聊一聊;2=享用茶歇;3=返回\n"
        )
        _, ta = sm.decide(view(msg))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 2)


class ProjectorFarmBlackMarketLoopTests(unittest.TestCase):
    def test_black_market_keeps_refreshing_and_buying_until_broke_then_copies(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        # 1) 备战界面打开黑市
        _, ta = sm.decide(view(prep_msg(gold=20, items=0)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 1)
        # 2) 黑市里点击完美投影仪
        _, ta = sm.decide(view(market_msg(gold=20)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 2)
        # 3) 购买成功（金币 20→11），还在黑市：马上点「刷新轮换商品」继续买
        _, ta = sm.decide(view(market_msg(gold=11)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 4)
        self.assertIn("刷新轮换商品", ta["actions"][0]["reason"])
        self.assertEqual(sm.ctx.bought_bundles, 1)
        # 4) 刷新免费（11→11），再次出现完美投影仪 -> 继续买
        _, ta = sm.decide(view(market_msg(gold=11)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 2)
        # 5) 买到第 2 包后金币 11→2，不足 9 金：关闭黑市回备战复制阿哈
        _, ta = sm.decide(view(market_msg(gold=2)))
        self.assertEqual(sm.ctx.bought_bundles, 2)
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta["actions"][0]["x"], 0.006)
        self.assertIn("不足一包", ta["actions"][0]["reason"])
        # 6) 回备战用攒下的投影仪复制阿哈
        _, ta = sm.decide(view(prep_msg(gold=2, items=6)))
        self.assertEqual(ta["actions"][0]["type"], "drag")

    def test_refresh_cost_counts_against_profit_during_multi_buy(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        # 买完一包后刷新扣 1 金，继续买；周期刷新花费重置
        sm.decide(view(prep_msg(gold=20, items=0)))
        sm.decide(view(market_msg(gold=20)))                    # 买第 1 包
        _, ta = sm.decide(view(market_msg(gold=11)))            # 刷新
        self.assertEqual(ta["actions"][0]["mark"], 4)
        _, ta = sm.decide(view(market_msg(gold=10)))            # 刷新花 1 金
        self.assertEqual(sm.ctx.refresh_cost, 1)
        self.assertEqual(sm.ctx.cycle_refresh_spend, 1)
        self.assertEqual(ta["actions"][0]["mark"], 2)           # 再买

    def test_refresh_no_projector_until_gold_low_closes_to_copy(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        # 黑市没有完美投影仪：一直点「刷新轮换商品」，即使刷新花费超过单包利润也不暂停
        sm.ctx.refresh_cost = 4
        no_proj = "1=轮换商品;2=刷新轮换商品;3=冶金炉;4=9"
        _, ta = sm.decide(view(market_msg(gold=20, marks=no_proj)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 2)
        # 刷新花 4 金（20→16），继续刷新
        _, ta = sm.decide(view(market_msg(gold=16, marks=no_proj)))
        self.assertEqual(sm.ctx.cycle_refresh_spend, 4)
        self.assertEqual(ta["actions"][0]["mark"], 2)
        # 刷新花 4 金（16→12），继续刷新
        _, ta = sm.decide(view(market_msg(gold=12, marks=no_proj)))
        self.assertEqual(sm.ctx.cycle_refresh_spend, 8)
        self.assertEqual(ta["actions"][0]["mark"], 2)
        # 刷新后金币 8 < 9：不暂停，关闭黑市回备战复制阿哈换钱
        _, ta = sm.decide(view(market_msg(gold=8, marks=no_proj)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta["actions"][0]["x"], 0.006)
        self.assertIn("不足一包", ta["actions"][0]["reason"])
        self.assertNotEqual(ta["actions"][0]["type"], "pause")

    def test_configured_refresh_budget_closes_to_copy_not_pause(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig(max_refresh_spend_per_cycle=5))
        sm.ctx.refresh_cost = 2
        no_proj = "1=轮换商品;2=刷新轮换商品;3=冶金炉"
        _, ta = sm.decide(view(market_msg(gold=20, marks=no_proj)))
        self.assertEqual(ta["actions"][0]["mark"], 2)
        # 第一次刷新 -2，累计 2，仍可再刷
        _, ta = sm.decide(view(market_msg(gold=18, marks=no_proj)))
        self.assertEqual(ta["actions"][0]["mark"], 2)
        # 第二次刷新后累计 4，再刷到 6 会超过上限 5 → 关闭黑市回去复制，不暂停
        _, ta = sm.decide(view(market_msg(gold=16, marks=no_proj)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta["actions"][0]["x"], 0.006)
        self.assertIn("刷新上限", ta["actions"][0]["reason"])

    def test_black_market_without_gold_pauses(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        msg = (
            "## 当前界面\n程序判断的界面类型:black_market\n"
            "## 截图标号\n1=轮换商品;2=完美投影仪;3=刷新轮换商品\n"
        )
        _, ta = sm.decide(view(msg))
        self.assertEqual(ta["actions"][0]["type"], "pause")
        self.assertIn("金币", ta["actions"][0]["reason"])

    def test_buy_failure_pauses_with_reason(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        _, ta = sm.decide(view(market_msg(gold=20)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        _, ta = sm.decide(view(market_msg(gold=20), tool="## 执行结果\n- 点击「完美投影仪」:金币不足\n"))
        self.assertEqual(ta["actions"][0]["type"], "pause")
        self.assertIn("购买完美投影仪失败", ta["actions"][0]["reason"])

    def test_black_market_with_items_keeps_buying_until_gold_low(self) -> None:
        sm = ProjectorFarmStateMachine(ProjectorFarmConfig())
        msg = (
            "## 当前界面\n程序判断的界面类型:black_market\n"
            "节点 3-4,小队生命 70,金币 {gold},等级 10,经验 0/80,上场 12/12\n"
            "道具栏(从右往左):完美投影仪×2(0.961,0.152)\n"
            "## 截图标号\n1=完美投影仪;2=刷新轮换商品\n"
        )
        # 身上已有投影仪但金币还够：继续买完美投影仪，直到金币不足一包
        _, ta = sm.decide(view(msg.format(gold=20)))
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 1)
        # 金币不足 9 金：关闭黑市回备战复制阿哈
        _, ta2 = sm.decide(view(msg.format(gold=5)))
        self.assertEqual(ta2["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta2["actions"][0]["x"], 0.006)

    def test_config_loader_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "projector_farm.yaml"
            p.write_text("target_gold: 888\nprojector_bundle_cost: 9\nopen_market_xy: [0.3, 0.25]\n", encoding="utf-8")
            from cwagent.projector_farm.config import load_config

            cfg = load_config(p)
            self.assertEqual(cfg.target_gold, 888)
            self.assertEqual(cfg.open_market_xy, (0.3, 0.25))


class ProjectorFarmLoopGuardTests(unittest.TestCase):
    def test_loop_never_forces_ready_for_projector_farm(self) -> None:
        try:
            from types import SimpleNamespace
            from cwagent.orchestrator import loop as loop_mod
        except ModuleNotFoundError as exc:
            self.skipTest(f"loop dependencies not installed: {exc}")

        def make_runner(fmt: str, model: str, turns: int = 8):
            r = object.__new__(loop_mod.Runner)
            r.brain = SimpleNamespace(endpoint=lambda _role: SimpleNamespace(format=fmt, model=model))
            r.prepare_turns = turns
            return r

        pf = make_runner("openai", "cw-projector-farm", turns=8)
        self.assertTrue(pf._is_projector_farm())
        # 同一备战阶段可以无限轮买投影仪/复制阿哈，不会因 max_turns 触发「决策次数用完，直接出战」
        self.assertGreaterEqual(pf._prepare_max_turns(), 100000)

        normal = make_runner("openai", "gpt-4o", turns=8)
        self.assertFalse(normal._is_projector_farm())
        self.assertEqual(normal._prepare_max_turns(), 9)

    def test_black_market_gold_is_read_from_bottom_right_hud(self) -> None:
        try:
            from types import SimpleNamespace
            from unittest import mock
            from cwagent.orchestrator import loop as loop_mod
        except ModuleNotFoundError as exc:
            self.skipTest(f"loop dependencies not installed: {exc}")

        r = object.__new__(loop_mod.Runner)
        r.brain = SimpleNamespace(endpoint=lambda _role: SimpleNamespace(format="openai", model="cw-projector-farm"))
        r.ocr = object()
        frame = SimpleNamespace(image=object())
        with mock.patch.object(loop_mod, "read_gold", return_value=7) as m:
            hint = r._projector_black_market_gold_hint(frame)
        m.assert_called_once()
        self.assertEqual(hint.strip(), "金币 7")
        # 注入后 jade_farm parser 能读出 view.gold，黑市循环才会在 <9 时退出
        v = view("## 当前界面\n程序判断的界面类型:black_market\n" + hint.strip() + "\n## 截图标号\n1=刷新轮换商品\n")
        self.assertEqual(v.gold, 7)
        with mock.patch.object(loop_mod, "read_gold", return_value=None):
            self.assertEqual(r._projector_black_market_gold_hint(frame), "")

    def test_gold_from_boxes_skips_extra_ocr_and_fast_gap(self) -> None:
        try:
            from types import SimpleNamespace
            from unittest import mock
            from cwagent.orchestrator import loop as loop_mod
            from cwagent.vision.hud import gold_from_boxes
            from cwagent.vision.ocr import TextBox
        except ModuleNotFoundError as exc:
            self.skipTest(f"loop dependencies not installed: {exc}")

        boxes = [
            TextBox("5", 0.852, 0.801, 0.01, 0.02, 0.9),     # 金币图标上方的其他数字，不在金币区域
            TextBox("491", 0.859, 0.851, 0.03, 0.02, 0.9),   # 右下角金币
        ]
        self.assertEqual(gold_from_boxes(boxes), 491)
        self.assertIsNone(gold_from_boxes([boxes[0]]))

        r = object.__new__(loop_mod.Runner)
        r.brain = SimpleNamespace(endpoint=lambda _role: SimpleNamespace(format="openai", model="cw-projector-farm"))
        r.ocr = object()
        frame = SimpleNamespace(image=object())
        with mock.patch.object(loop_mod, "read_gold", side_effect=AssertionError("不应再单独识别金币")):
            hint = r._projector_black_market_gold_hint(frame, boxes)
        self.assertEqual(hint.strip(), "金币 491")
        self.assertAlmostEqual(r._action_gap(), loop_mod.PROJECTOR_ACTION_GAP)

        normal = object.__new__(loop_mod.Runner)
        normal.brain = SimpleNamespace(endpoint=lambda _role: SimpleNamespace(format="openai", model="gpt-4o"))
        self.assertAlmostEqual(normal._action_gap(), loop_mod.ACTION_GAP)


class ProjectorFarmAdapterTests(unittest.TestCase):
    def test_engine_decide_and_log_writes_log(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            os.environ.pop("CWAGENT_DISABLE_PROJECTOR_FARM_LOG", None)
            os.environ["CWAGENT_PROJECTOR_FARM_LOG_DIR"] = td
            try:
                engine.reset_machine(ProjectorFarmConfig())
                msgs = [{"role": "user", "content": prep_msg(gold=1000, items=3)}]
                tn, ta, _elapsed = engine.decide_and_log(msgs)
                self.assertEqual(tn, "act")
                self.assertEqual(ta["actions"][0]["type"], "pause")
                log_files = list(Path(td).rglob("decisions.jsonl"))
                self.assertTrue(log_files)
                self.assertIn("已达目标金币", log_files[0].read_text(encoding="utf-8"))
            finally:
                os.environ.pop("CWAGENT_PROJECTOR_FARM_LOG_DIR", None)
                os.environ["CWAGENT_DISABLE_PROJECTOR_FARM_LOG"] = "1"
                engine.reset_machine(ProjectorFarmConfig())

    def test_adapter_complete_if_pydantic_available(self) -> None:
        try:
            from cwagent.llm.base import Message
        except ModuleNotFoundError:
            self.skipTest("pydantic not installed in this Python environment")

        engine.reset_machine(ProjectorFarmConfig())
        deltas: list[tuple[str, str]] = []
        resp = adapter.complete_projector_farm(
            "cw-projector-farm",
            [Message(role="user", content=prep_msg(gold=20, items=3))],
            on_delta=lambda k, v: deltas.append((k, v)),
        )
        self.assertEqual(resp.tool_calls[0].name, "act")
        self.assertTrue(any(k == "tool" for k, _ in deltas))

    def test_llm_client_routes_projector_farm_if_pydantic_available(self) -> None:
        try:
            from cwagent.config import ModelEndpoint
            from cwagent.llm.client import complete
        except ModuleNotFoundError:
            self.skipTest("pydantic not installed in this Python environment")

        engine.reset_machine(ProjectorFarmConfig())
        ep = ModelEndpoint(name="cw-projector-farm", format="projector_farm", model="cw-projector-farm")
        resp = complete(ep, "sys", prep_msg(gold=20, items=3))
        self.assertTrue(resp.raw.get("in_process"))
        self.assertEqual(resp.tool_calls[0].name, "act")


if __name__ == "__main__":
    unittest.main()
