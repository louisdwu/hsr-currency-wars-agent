"""Tests for cwagent.jade_farm (BV1pcsE6QEAn 三星翡翠速刷 / 电表倒转 / 16 羁绊引擎)."""

from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

# 确保单元测试不会向运行机的 data/jade_farm 写入测试日志
os.environ.setdefault("CWAGENT_DISABLE_JADE_FARM_LOG", "1")

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cwagent.jade_farm import (  # noqa: E402
    JadeFarmConfig,
    JadeFarmStateMachine,
    JadePhase,
    MoneyLoopPlanner,
    RefreshSyncTracker,
    SixteenTraitsPlanner,
    adapter,
    engine,
    is_jade_farm_model,
    parse_messages,
    verify_jade_guarantee,
)
from cwagent.jade_farm.knowledge import (  # noqa: E402
    is_harmony_bird,
    is_specialist_augment,
    is_water_bird,
)
from cwagent.jade_farm.planners import is_protected_unit_name  # noqa: E402


class JadeFarmKnowledgeAndSyncTests(unittest.TestCase):
    def test_is_jade_farm_model(self) -> None:
        self.assertTrue(is_jade_farm_model("cw-jade-farm"))
        self.assertTrue(is_jade_farm_model("builtin:jade_farm"))
        self.assertTrue(is_jade_farm_model("jade_farm"))
        self.assertTrue(is_jade_farm_model("jade-farm"))
        self.assertFalse(is_jade_farm_model("cw-rule-bot"))
        self.assertFalse(is_jade_farm_model(None))

    def test_bird_distinction_and_specialist_parsing(self) -> None:
        self.assertTrue(is_water_bird("知更鸟•晴歌"))
        self.assertTrue(is_water_bird("知更鸟·晴歌"))
        self.assertFalse(is_water_bird("知更鸟"))
        self.assertTrue(is_harmony_bird("知更鸟"))
        self.assertFalse(is_harmony_bird("知更鸟•晴歌"))

        self.assertEqual(is_specialist_augment("采购专员•彩", allow_gold=False), (True, 5))
        self.assertEqual(is_specialist_augment("采购专员•金", allow_gold=False), (False, 0))
        self.assertEqual(is_specialist_augment("采购专员•金", allow_gold=True), (True, 7))
        self.assertEqual(is_specialist_augment("利息上调", allow_gold=True), (False, 0))

    def test_unique_jade_guarantee(self) -> None:
        res = verify_jade_guarantee(db_path=Path("/nonexistent/knowledge.sqlite"))
        self.assertEqual(res["shared_trait_5_cost_roles"], ["翡翠"])
        self.assertTrue(res["unique_jade_guaranteed"])

    def test_sync_tracker_prismatic_toggle_hits_every_5(self) -> None:
        tracker = RefreshSyncTracker(specialist_period=5, social_period=2)
        wb_on_board = True
        hits: list[int] = []
        for step in range(1, 21):
            adv = tracker.advise(
                water_bird_on_board=wb_on_board,
                has_five_cost_anchor=True,
                allow_toggle=True,
            )
            if adv.action == "bench_water_bird_and_refresh":
                wb_on_board = False
                tracker.record_toggle()
            elif adv.action == "deploy_water_bird_and_refresh":
                wb_on_board = True
                tracker.record_toggle()
            res = tracker.record_refresh(
                water_bird_on_board=wb_on_board,
                has_five_cost_anchor=True,
            )
            if res["guaranteed_jade"]:
                hits.append(step)
        self.assertEqual(hits, [5, 10, 15, 20])
        self.assertEqual(tracker.guaranteed_hits, 4)

    def test_sync_tracker_gold_toggle_hits_every_7(self) -> None:
        tracker = RefreshSyncTracker(specialist_period=7, social_period=2)
        wb_on_board = True
        hits: list[int] = []
        for step in range(1, 22):
            adv = tracker.advise(
                water_bird_on_board=wb_on_board,
                has_five_cost_anchor=True,
                allow_toggle=True,
            )
            if adv.action == "bench_water_bird_and_refresh":
                wb_on_board = False
            elif adv.action == "deploy_water_bird_and_refresh":
                wb_on_board = True
            res = tracker.record_refresh(
                water_bird_on_board=wb_on_board,
                has_five_cost_anchor=True,
            )
            if res["guaranteed_jade"]:
                hits.append(step)
        self.assertEqual(hits, [7, 14, 21])

    def test_sync_tracker_no_toggle_falls_back_to_lcm(self) -> None:
        tracker = RefreshSyncTracker(specialist_period=5, social_period=2)
        hits: list[int] = []
        for step in range(1, 21):
            res = tracker.record_refresh(
                water_bird_on_board=True,
                has_five_cost_anchor=True,
            )
            if res["guaranteed_jade"]:
                hits.append(step)
        self.assertEqual(hits, [10, 20])


class JadeFarmStateMachineTests(unittest.TestCase):
    def test_environment_choice_selects_rainbow_or_restarts(self) -> None:
        msg_ok = (
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "## 条目说明\n- [投资环境] 经济过热:说明\n- [投资环境] 彩虹时代:棱彩\n- [投资环境] 长线利好:省钱\n"
            "## 截图标号\n1=图例;2=投资环境;3=攻略;4=经济过热;5=彩虹时代;6=长线利好;7=确认\n"
        )
        sm = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=True, require_preferred_portal=True, preferred_portals=("彩虹时代",))
        )
        tn, ta = sm.decide(parse_messages([{"role": "user", "content": msg_ok}]))
        self.assertEqual(tn, "act")
        self.assertIn("analysis", ta)
        self.assertTrue(ta["analysis"])
        self.assertEqual(ta["actions"][0]["mark"], 5)
        self.assertEqual(ta["actions"][1]["type"], "wait")
        self.assertAlmostEqual(ta["actions"][1]["seconds"], 1.2)
        self.assertEqual(ta["actions"][2]["type"], "click_text")
        self.assertEqual(ta["actions"][2]["text"], "确认")

        # 上一轮已点过「经济过热」且确认按钮已亮起时，仅补点「确认」不重复点卡
        msg_confirm_only = [
            {
                "role": "user",
                "content": (
                    "## 当前界面\n程序判断的界面类型:environment_choice\n"
                    "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
                    "## 截图标号\n4=欢愉邀请;5=经济过热;6=白银时代;9=确认\n"
                ),
            },
            {
                "role": "tool",
                "content": (
                    "## 执行结果\n- 点击「经济过热」\n- 等待 0.65s\n- 点击「确认」\n\n"
                    "## 现在的界面\n程序判断的界面类型:environment_choice\n"
                    "(相比上一轮已移除:刷新、「确认」按钮现在是灰色的)\n"
                    "(和上一轮相同,没再列出:截图标号)\n"
                ),
            },
        ]
        _, ta_confirm = JadeFarmStateMachine().decide(parse_messages(msg_confirm_only))
        self.assertEqual(len(ta_confirm["actions"]), 1)
        self.assertEqual(ta_confirm["actions"][0]["type"], "click")
        self.assertEqual(ta_confirm["actions"][0]["mark"], 9)

        # 真实格式：有 1 次免费刷新时先刷新，不直接放弃重开
        msg_real_refresh = (
            "## 整局已知事实\n- 难度 A6-4\n- 奇遇伙伴 周天鸽(开局界面,效果见之后读到的那条)\n"
            "## 条目说明(和当前局面相关的官方描述)\n"
            "- [投资环境] 提前登场:主角光环选择环节提前至1-6和2-4节点。\n"
            "- [投资环境] 长线利好:花费金币进行30次刷新后，获得20金币。\n"
            "- [投资环境] 三星佩佩:获得一个穿戴三个随机星徽的佩佩。\n"
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "刷新:还能刷新 1 次,不花金币。\n"
            "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
            "## 截图标号\n1=图例;2=投资环境;3=攻略;4=提前登场;5=长线利好;6=三星佩佩;7=新。;8=角色;9=剩余次数：1;10=确认\n"
        )
        sm_rf = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=True, require_preferred_portal=True, preferred_portals=("彩虹时代",))
        )
        view_rf = parse_messages([{"role": "user", "content": msg_real_refresh}])
        self.assertEqual(view_rf.companions, ["周天鸽"])
        self.assertEqual(view_rf.portal_refresh_left, 1)
        self.assertEqual([c.title for c in view_rf.choices], ["提前登场", "长线利好", "三星佩佩"])
        _, ta_rf = sm_rf.decide(view_rf)
        self.assertEqual(ta_rf["actions"][0]["type"], "click")
        self.assertEqual(ta_rf["actions"][0]["mark"], 9)
        self.assertFalse(sm_rf.ctx.want_restart)

        # 真实回归：提示写「还能刷新 1 次」但按钮实际写「剩余次数：0」，且卡片描述含「商店免费刷新。」
        msg_zero_left = (
            "## 条目说明(和当前局面相关的官方描述)\n"
            "- [投资环境] 人才储备:开局补给替换为3个随机3费角色。\n"
            "- [投资环境] 刷刷刷:第一/二/三位面开始时，分别获得2/3/4次商店免费刷新。\n"
            "- [投资环境] 劳务派遣合同:获得随机星徽。\n"
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "刷新:还能刷新 1 次,不花金币。\n"
            "## 截图标号\n1=图例;2=投资环境;3=攻略;4=人才储备;5=刷刷刷;6=劳务派遣合同;7=商店免费刷新。;8=对应羁绊的随机角色。;9=22%/66%伤害增幅。;10=剩余次数：0;11=确认\n"
        )
        view_zero = parse_messages([{"role": "user", "content": msg_zero_left}])
        self.assertEqual(view_zero.portal_refresh_left, 0)
        sm_zero = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=True, require_preferred_portal=True, preferred_portals=("彩虹时代",))
        )
        _, ta_zero = sm_zero.decide(view_zero)
        self.assertTrue(sm_zero.ctx.want_restart)
        # 在 environment_choice 不能直接按 Esc：先随便选一张卡片 + 等待 + 确认进备战
        self.assertEqual(ta_zero["actions"][0]["type"], "click")
        self.assertEqual(ta_zero["actions"][0]["mark"], 4)
        self.assertEqual(ta_zero["actions"][1]["type"], "wait")
        self.assertAlmostEqual(ta_zero["actions"][1]["seconds"], 0.65)
        self.assertEqual(ta_zero["actions"][2]["type"], "click_text")
        self.assertEqual(ta_zero["actions"][2]["text"], "确认")

        # 进到 prepare 后才按 Esc 弹 quit_dialog
        msg_prep = (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 10,等级 3,经验 0/4,上场 1/3\n"
        )
        _, ta_prep = sm_zero.decide(parse_messages([{"role": "user", "content": msg_prep}]))
        self.assertEqual(ta_prep["actions"][0]["type"], "key")
        self.assertEqual(ta_prep["actions"][0]["key"], "esc")

        # quit_dialog 点「放弃并结算」
        msg_qd = (
            "## 当前界面\n程序判断的界面类型:quit_dialog\n"
            "## 截图标号\n1=取消;2=放弃并结算\n"
        )
        _, ta_qd = sm_zero.decide(parse_messages([{"role": "user", "content": msg_qd}]))
        self.assertEqual(ta_qd["actions"][0]["type"], "click")
        self.assertEqual(ta_qd["actions"][0]["mark"], 2)
        self.assertFalse(sm_zero.ctx.want_restart)
        self.assertEqual(sm_zero.ctx.restarts_used, 1)

        msg_bad = (
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "## 截图标号\n1=经济过热;2=轮岗;3=长线利好\n"
        )
        sm_restart = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=True, require_preferred_portal=True, preferred_portals=("彩虹时代",))
        )
        _, ta_r = sm_restart.decide(parse_messages([{"role": "user", "content": msg_bad}]))
        self.assertEqual(ta_r["actions"][0]["type"], "click")
        self.assertEqual(ta_r["actions"][1]["type"], "wait")
        self.assertAlmostEqual(ta_r["actions"][1]["seconds"], 0.65)
        self.assertEqual(ta_r["actions"][2]["text"], "确认")
        self.assertTrue(sm_restart.ctx.want_restart)

        sm_pause = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=False, require_preferred_portal=True, preferred_portals=("彩虹时代",))
        )
        _, ta_p = sm_pause.decide(parse_messages([{"role": "user", "content": msg_bad}]))
        self.assertEqual(ta_p["actions"][0]["type"], "pause")

    def test_multiturn_tool_message_updates_marks_and_choices(self) -> None:
        # 真实 REQ 0002 回放：刷新后新标号和新条目在 role="tool" 消息里
        msgs = [
            {
                "role": "user",
                "content": (
                    "## 条目说明\n"
                    "- [投资环境] 英雄登场:获得5费卡。\n"
                    "- [投资环境] 欢愉概念股:欢愉。\n"
                    "- [投资环境] 银·金·彩:品质。\n"
                    "## 当前界面\n程序判断的界面类型:environment_choice\n"
                    "刷新:还能刷新 1 次,不花金币。\n"
                    "## 截图标号\n1=图例;5=英雄登场;6=欢愉概念股;7=银·金·彩;12=剩余次数：1;13=确认\n"
                ),
            },
            {"role": "assistant", "content": ""},
            {
                "role": "tool",
                "content": (
                    "## 执行结果\n- 点击「剩余次数：1」\n\n"
                    "## 现在的界面\n程序判断的界面类型:environment_choice\n"
                    "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
                    "## 截图标号\n1=图例;2=投资环境;3=攻略;4=光环采购;5=蓝海;6=二手市场;7=6金币。;8=装备;9=剩余次数：0;10=确认\n\n"
                    "## 新出现的条目\n"
                    "- [投资环境] 光环采购:光环1金币。\n"
                    "- [投资环境] 蓝海:随机环境+6金币。\n"
                    "- [投资环境] 二手市场:刷新20次获30金币。\n"
                ),
            },
        ]
        view = parse_messages(msgs)
        self.assertEqual(view.portal_refresh_left, 0)
        self.assertEqual([c.title for c in view.choices], ["光环采购", "蓝海", "二手市场"])
        self.assertEqual([c.mark for c in view.choices], [4, 5, 6])
        sm = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=True, require_preferred_portal=True, preferred_portals=("彩虹时代",))
        )
        _, ta = sm.decide(view)
        self.assertTrue(sm.ctx.want_restart)
        self.assertEqual(ta["actions"][0]["mark"], 4)
        self.assertEqual(ta["actions"][1]["type"], "wait")
        self.assertAlmostEqual(ta["actions"][1]["seconds"], 0.65)
        self.assertEqual(ta["actions"][2]["text"], "确认")

    def test_s19_trial_shop_and_empty_front_auto_deploy(self) -> None:
        # 真实 20261226-132904 S19 回放：彩虹时代 + 杨叔，商店含 [试用]，前台 0/4
        msg_buy = (
            "## 整局已知事实\n- 投资环境 彩虹时代:这局的投资策略均为棱彩品质。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1(奖励节点),下一节点 1-2(奖励节点),小队生命 80,金币 3,等级 3,经验 0/4,上场 1/4\n"
            "商店(从左到右):1号 那刻夏[试用](1 金币);2号 灵砂[试用](1 金币);3号 灵砂[试用](1 金币);4号 那刻夏[试用](1 金币);5号 托帕&账账[试用](1 金币)\n"
            "- 前台:1号(空) (0.410,0.451);2号(空) (0.470,0.451)\n"
            "- 后台:1号(空) (0.322,0.638);7号 杨叔(奇遇占位,固定,不能拖动或出售) (0.678,0.638)\n"
            "- 备战席:1号 飞霄 1星(3费、前台) (0.229,0.845);2号 三月七 1星(1费、后台) (0.293,0.845);3号 那刻夏 1星(1费、前台) (0.358,0.845);4号 真珠 1星(1费、后台) (0.424,0.845)\n"
        )
        v1 = parse_messages([{"role": "user", "content": msg_buy}])
        self.assertEqual(v1.shop[0].name, "那刻夏")
        self.assertEqual(v1.shop[4].name, "托帕&账账")
        self.assertTrue(v1.back[1].fixed)
        # 已选定开局环境「彩虹时代」后进入 TRANSITION：即使未拿到采购专员也优先买千星成员(托帕&账账)再买过渡主C(那刻夏)
        sm_pre = JadeFarmStateMachine(JadeFarmConfig(enable_g1_combat=False))
        _, ta_pre = sm_pre.decide(v1)
        self.assertEqual(sm_pre.ctx.phase, JadePhase.TRANSITION)
        self.assertEqual([a["slot"] for a in ta_pre["actions"]], [5, 1, 4])

        # 拿到采购专员后：同样优先购入千星成员与过渡主 C
        msg_buy_sp = "## 整局已知事实\n- 投资策略 采购专员•彩\n" + msg_buy
        v_sp = parse_messages([{"role": "user", "content": msg_buy_sp}])
        sm = JadeFarmStateMachine(JadeFarmConfig(enable_g1_combat=False))
        _, ta1 = sm.decide(v_sp)
        self.assertEqual([a["slot"] for a in ta1["actions"]], [5, 1, 4])

    def test_no_filler_buy_when_bench_already_covers_pop(self) -> None:
        # 真实 20261226-201648 1-1 回放：备战席已有 4 人（>= 上限 3），不应再购入第二张散装灵砂随后立刻卖掉
        prompt = (
            "## 整局已知事实\n- 投资环境 经济过热\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 80,金币 5,等级 3,经验 0/4,上场 0/3\n"
            "商店(从左到右):1号 刻律德菈[试用](1 金币);2号 托帕&账账[试用](1 金币);3号 灵砂[试用](1 金币);4号 长夜月[试用](1 金币);5号 那刻夏[试用](1 金币)\n"
            "- 前台:1号(空);2号(空);3号(空);4号(空)\n"
            "- 后台:1号(空);2号(空)\n"
            "- 备战席:1号 瓦尔特 1星(1费、前后台);2号 飞霄 1星(3费、前台);3号 灵砂 1星(1费、前后台);4号 三月七 1星(1费、后台)\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(enable_g1_combat=False))
        _, out = sm.decide(parse_messages([{"role": "user", "content": prompt}]))
        self.assertEqual([a["slot"] for a in out["actions"]], [2, 5])  # 只买 托帕&账账 与 那刻夏，不买灵砂

        # 买完后金币为 0 -> 下一轮自动把那刻夏拉上场填满前台，避免 empty_front 死循环
        msg_dep = prompt.replace("金币 5,", "金币 0,").replace(
            "1号 刻律德菈[试用](1 金币);2号 托帕&账账[试用](1 金币);3号 灵砂[试用](1 金币);4号 长夜月[试用](1 金币);5号 那刻夏[试用](1 金币)",
            "1号(空);2号(空);3号(空);4号(空);5号(空)",
        )
        _, ta2 = sm.decide(parse_messages([{"role": "user", "content": msg_dep}]))
        self.assertTrue(all(a["type"] == "move" for a in ta2["actions"]))
        self.assertEqual(ta2["actions"][0]["to_zone"], "front")
        self.assertEqual(ta2["actions"][0]["index"], 3)  # 那刻夏优先上场前台

    def test_strategy_choice_prioritizes_specialist_without_optimistic_write(self) -> None:
        msg = (
            "## 现在的界面\n程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n1=利息上调;2=采购专员•彩;3=伟大征服\n"
        )
        sm = JadeFarmStateMachine()
        _, ta = sm.decide(parse_messages([{"role": "user", "content": msg}]))
        self.assertEqual(ta["actions"][0]["mark"], 2)
        self.assertEqual(ta["actions"][1]["type"], "wait")
        self.assertAlmostEqual(ta["actions"][1]["seconds"], 0.35)
        self.assertEqual(ta["actions"][2]["text"], "确认")
        # 不做乐观写入：必须等整局已知事实确认
        self.assertFalse(sm.ctx.specialist_acquired)
        self.assertEqual(sm.ctx.pending_strategy_pick, "采购专员•彩")

        # 确认后才写入状态并初始化对应周期
        msg_confirm = (
            "## 整局已知事实\n- 投资策略 采购专员•彩(1-3 拿到)\n"
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 1-3,小队生命 90,金币 10,等级 4,经验 0/6,上场 2/4\n"
        )
        sm.decide(parse_messages([{"role": "user", "content": msg_confirm}]))
        self.assertTrue(sm.ctx.specialist_acquired)
        self.assertEqual(sm.ctx.specialist_period, 5)
        self.assertEqual(sm.ctx.pending_strategy_pick, "")

    def test_first_strategy_miss_triggers_immediate_restart(self) -> None:
        msg_miss = (
            "## 现在的界面\n程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n1=利息上调;2=伟大征服;3=本金充裕\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_first_strategy_miss=True))
        _, ta = sm.decide(parse_messages([{"role": "user", "content": msg_miss}]))
        self.assertTrue(sm.ctx.want_restart)
        self.assertIn("采购专员", sm.ctx.restart_reason)
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][1]["type"], "wait")
        self.assertAlmostEqual(ta["actions"][1]["seconds"], 0.65)
        self.assertEqual(ta["actions"][2]["text"], "确认")

        # 进入备战后立刻按 Esc 放弃
        msg_prep = (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-3,小队生命 90,金币 10,等级 4,经验 0/6,上场 2/4\n"
        )
        _, ta_prep = sm.decide(parse_messages([{"role": "user", "content": msg_prep}]))
        self.assertEqual(ta_prep["actions"][0]["type"], "key")
        self.assertEqual(ta_prep["actions"][0]["key"], "esc")

        # 达到 max_restarts 时暂停不继续重开
        sm_max = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, max_restarts=1, restart_on_first_strategy_miss=True))
        sm_max.ctx.restarts_used = 1
        _, ta_max = sm_max.decide(parse_messages([{"role": "user", "content": msg_miss}]))
        self.assertEqual(ta_max["actions"][0]["type"], "pause")

        # 关闭 restart_on_first_strategy_miss 时继续选经济卡
        sm_off = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_first_strategy_miss=False))
        _, ta_off = sm_off.decide(parse_messages([{"role": "user", "content": msg_miss}]))
        self.assertFalse(sm_off.ctx.want_restart)
        self.assertEqual(ta_off["actions"][0]["mark"], 1)

    def test_banned_companion_triggers_restart_only_when_enabled(self) -> None:
        msg = (
            "## 整局已知事实\n奇遇伙伴:绷带猫\n"
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 10,等级 3,经验 0/4,上场 1/3\n"
        )
        sm1 = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True))
        _, ta1 = sm1.decide(parse_messages([{"role": "user", "content": msg}]))
        self.assertTrue(sm1.ctx.want_restart)
        self.assertEqual(ta1["actions"][0]["type"], "key")

        sm2 = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, ta2 = sm2.decide(parse_messages([{"role": "user", "content": msg}]))
        self.assertFalse(sm2.ctx.want_restart)
        self.assertNotEqual(ta2["actions"][0]["type"], "pause")

    def test_spotlight_choice_restart_deploy_retry_and_no_optimistic_write(self) -> None:
        # 只有同谐鸟时：开启自动重开与 restart_on_spotlight_miss → 返回备战并标记重开
        msg_wrong_bird = (
            "## 现在的界面\n程序判断的界面类型:spotlight_choice\n"
            "节点 1-9,小队生命 90,金币 30,等级 5,经验 0/20,上场 2/5\n"
            "- 前台:1号 知更鸟 2星(2费、前台) (0.410,0.451)\n"
            "- 后台:1号(空) (0.352,0.638)\n"
            "1. 社交达人: 每刷新2次商店，必定出现1个与该角色任一羁绊相同的其他角色。\n"
        )
        sm_r = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_spotlight_miss=True))
        _, ta_r = sm_r.decide(parse_messages([{"role": "user", "content": msg_wrong_bird}]))
        self.assertEqual(ta_r["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta_r["actions"][0]["x"], 0.922)
        self.assertAlmostEqual(ta_r["actions"][0]["y"], 0.060)
        self.assertTrue(sm_r.ctx.want_restart)
        self.assertFalse(sm_r.ctx.social_acquired)

        # 关闭自动重开时仍暂停不误选同谐鸟
        sm_p = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, ta_p = sm_p.decide(parse_messages([{"role": "user", "content": msg_wrong_bird}]))
        self.assertEqual(ta_p["actions"][0]["type"], "pause")
        self.assertFalse(sm_p.ctx.social_acquired)

        # 水鸟在备战席时先返回备战界面部署（最多 max_spotlight_deploy_retries 次），不直接暂停
        msg_bench_wb = (
            "## 现在的界面\n程序判断的界面类型:spotlight_choice\n"
            "节点 1-9,小队生命 90,金币 30,等级 5,经验 0/20,上场 2/5\n"
            "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
            "- 备战席:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "1. 社交大师: 每刷新2次商店。\n"
        )
        sm_dep = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, max_spotlight_deploy_retries=2))
        _, ta_d1 = sm_dep.decide(parse_messages([{"role": "user", "content": msg_bench_wb}]))
        self.assertEqual(ta_d1["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta_d1["actions"][0]["x"], 0.922)
        self.assertFalse(sm_dep.ctx.want_restart)
        self.assertEqual(sm_dep.ctx.spotlight_deploy_retries, 1)
        _, ta_d2 = sm_dep.decide(parse_messages([{"role": "user", "content": msg_bench_wb}]))
        self.assertEqual(sm_dep.ctx.spotlight_deploy_retries, 2)
        self.assertFalse(sm_dep.ctx.want_restart)
        _, ta_d3 = sm_dep.decide(parse_messages([{"role": "user", "content": msg_bench_wb}]))
        self.assertTrue(sm_dep.ctx.want_restart)
        self.assertEqual(ta_d3["actions"][0]["type"], "click")

        # 刷新预算耗尽未出社交光环 → 标记重开并返回备战
        msg_no_social = (
            "## 现在的界面\n程序判断的界面类型:spotlight_choice\n"
            "节点 1-9,小队生命 90,金币 30,等级 5,经验 0/20,上场 2/5\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "1. 猛攻: 伤害提高。\n"
            "2. 坚韧: 护盾提高。\n"
        )
        sm_ex = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, max_spotlight_rerolls_plane1=1, restart_on_spotlight_miss=True))
        _, ta_rf = sm_ex.decide(parse_messages([{"role": "user", "content": msg_no_social}]))
        self.assertEqual(ta_rf["actions"][0]["type"], "click")
        self.assertFalse(sm_ex.ctx.want_restart)
        _, ta_giveup = sm_ex.decide(parse_messages([{"role": "user", "content": msg_no_social}]))
        self.assertTrue(sm_ex.ctx.want_restart)
        self.assertAlmostEqual(ta_giveup["actions"][0]["x"], 0.922)

        # 有水鸟知更鸟•晴歌 + 社交大师 -> 自动选中光环卡并拖入水鸟确认，但不做乐观写入
        msg_ok = (
            "## 现在的界面\n程序判断的界面类型:spotlight_choice\n"
            "节点 1-9,小队生命 90,金币 30,等级 5,经验 0/20,上场 2/5\n"
            "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台) (0.352,0.638)\n"
            "1. 社交大师: 每刷新2次商店，必定出现1个与该角色任一羁绊相同的其他角色。\n"
            "2. 猛攻: 伤害提高。\n"
        )
        sm_ok = JadeFarmStateMachine()
        _, ta_ok = sm_ok.decide(parse_messages([{"role": "user", "content": msg_ok}]))
        types = [a["type"] for a in ta_ok["actions"]]
        self.assertEqual(types, ["click", "drag", "wait", "click"])
        self.assertAlmostEqual(ta_ok["actions"][2]["seconds"], 0.35)
        self.assertFalse(sm_ok.ctx.social_acquired)
        self.assertTrue(sm_ok.ctx.pending_social_pick)

        msg_confirmed = (
            "## 整局已知事实\n- 主角光环 社交大师 → 知更鸟•晴歌(1-9 选择)\n"
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 1-9,小队生命 90,金币 30,等级 5,经验 0/20,上场 2/5\n"
        )
        sm_ok.decide(parse_messages([{"role": "user", "content": msg_confirmed}]))
        self.assertTrue(sm_ok.ctx.social_acquired)
        self.assertFalse(sm_ok.ctx.pending_social_pick)

    def test_abandon_confirm_requires_want_restart_and_auto_restart(self) -> None:
        msg = "## 现在的界面\n程序判断的界面类型:abandon_confirm\n"
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True))
        _, ta = sm.decide(parse_messages([{"role": "user", "content": msg}]))
        self.assertEqual(ta["actions"][0]["type"], "pause")

        sm.ctx.want_restart = True
        _, ta2 = sm.decide(parse_messages([{"role": "user", "content": msg}]))
        self.assertEqual(ta2["actions"][0]["type"], "click")
        self.assertEqual(sm.ctx.restarts_used, 1)

    def test_roll_jade_moves_anchor_toggles_water_bird_and_buys_jade(self) -> None:
        base_facts = (
            "## 整局已知事实\n"
            "投资环境: 彩虹时代\n"
            "投资策略: 采购专员•彩\n"
            "主角光环: 知更鸟•晴歌 → 社交达人\n"
        )
        # 1) 5 费卡在后台 -> 先移到备战席 1 号位
        msg_move = base_facts + (
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 3-2,小队生命 60,金币 80,等级 6,经验 0/30,上场 3/6\n"
            "- 前台:1号 白厄 1星(5费、前后台) (0.410,0.451)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台) (0.352,0.638)\n"
            "- 备战席:1号(空);2号(空);3号(空)\n"
            "商店(刷新2金币):1号 那刻夏(1金币);2号(空);3号(空);4号(空);5号(空)\n"
        )
        sm = JadeFarmStateMachine()
        _, ta1 = sm.decide(parse_messages([{"role": "user", "content": msg_move}]))
        self.assertEqual(sm.ctx.phase, JadePhase.ROLL_JADE_3STAR)
        self.assertEqual(ta1["actions"][0]["type"], "move")
        self.assertEqual(ta1["actions"][0]["to_zone"], "bench")
        self.assertEqual(ta1["actions"][0]["to_index"], 1)

        # 2) 5 费卡已在 bench[1]，周期未对齐 -> 仅撤水鸟到 bench[2]（避开 1 号位），不捆绑 refresh
        msg_aligned_step = base_facts + (
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 3-2,小队生命 60,金币 80,等级 6,经验 0/30,上场 2/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台) (0.352,0.638)\n"
            "- 备战席:1号 白厄 1星(5费、前后台);2号(空);3号(空)\n"
            "商店(刷新2金币):1号 那刻夏(1金币);2号(空);3号(空);4号(空);5号(空)\n"
        )
        _, ta2 = sm.decide(parse_messages([{"role": "user", "content": msg_aligned_step}]))
        self.assertEqual([a["type"] for a in ta2["actions"]], ["move"])
        self.assertEqual(ta2["actions"][0]["to_index"], 2)
        self.assertIsNone(sm.ctx.pending_refresh_ctx)

        # 2b) 下一轮读到水鸟确实在 bench[2] -> 这才发出 refresh 并记录 water_bird_on_board=False
        msg_after_bench = base_facts + (
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 3-2,小队生命 60,金币 80,等级 6,经验 0/30,上场 1/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
            "- 后台:1号(空) (0.352,0.638)\n"
            "- 备战席:1号 白厄 1星(5费、前后台);2号 知更鸟•晴歌 1星(2费、前后台);3号(空)\n"
            "商店(刷新2金币):1号 那刻夏(1金币);2号(空);3号(空);4号(空);5号(空)\n"
        )
        _, ta2b = sm.decide(parse_messages([{"role": "user", "content": msg_after_bench}]))
        self.assertEqual([a["type"] for a in ta2b["actions"]], ["refresh"])
        self.assertEqual(sm.ctx.pending_refresh_ctx, {"water_bird_on_board": False, "has_five_cost_anchor": True})

        # 3) 商店刷出翡翠 -> 立即买下！
        msg_jade_in_shop = base_facts + (
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 3-2,小队生命 60,金币 78,等级 6,经验 0/30,上场 2/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
            "- 后台:1号(空) (0.352,0.638)\n"
            "- 备战席:1号 白厄 1星(5费、前后台);2号 知更鸟•晴歌 1星(2费、前后台);3号(空)\n"
            "商店(刷新2金币):1号 帕姆王(5金币);2号 翡翠(5金币);3号 白厄(5金币);4号(空);5号(空)\n"
        )
        _, ta3 = sm.decide(parse_messages([{"role": "user", "content": msg_jade_in_shop}]))
        self.assertEqual(ta3["actions"][0]["type"], "buy")
        self.assertEqual(ta3["actions"][0]["slot"], 2)

    def test_buy_skips_harmony_bird_during_jade_setup(self) -> None:
        msg = (
            "## 整局已知事实\n投资策略: 采购专员•彩\n"
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 1-4,小队生命 90,金币 20,等级 4,经验 0/12,上场 2/4\n"
            "- 前台:1号 那刻夏 1星(1费、前台)\n- 后台:1号(空)\n- 备战席:1号(空)\n"
            "商店(刷新2金币):1号 知更鸟(2金币);2号 知更鸟•晴歌(2金币);3号(空);4号(空);5号(空)\n"
        )
        sm = JadeFarmStateMachine()
        _, ta = sm.decide(parse_messages([{"role": "user", "content": msg}]))
        bought_slots = [a["slot"] for a in ta["actions"] if a["type"] == "buy"]
        self.assertEqual(bought_slots, [2])

    def test_unknown_screen_and_protected_units(self) -> None:
        sm = JadeFarmStateMachine()
        msg = "## 现在的界面\n程序判断的界面类型:totally_unknown_modal\n"
        _, ta = sm.decide(parse_messages([{"role": "user", "content": msg}]))
        self.assertEqual(ta["actions"][0]["type"], "pause")

        self.assertTrue(is_protected_unit_name("翡翠", jade_3star_done=False, rolling_jade=True))
        self.assertTrue(is_protected_unit_name("知更鸟•晴歌", jade_3star_done=False, rolling_jade=True))
        self.assertTrue(is_protected_unit_name("白厄", jade_3star_done=False, rolling_jade=True, anchor_name="白厄"))
        self.assertFalse(is_protected_unit_name("知更鸟•晴歌", jade_3star_done=True, rolling_jade=False))
        self.assertFalse(is_protected_unit_name("那刻夏", jade_3star_done=False, rolling_jade=True, anchor_name="白厄"))

    def test_money_loop_and_sixteen_traits_planners(self) -> None:
        msg = (
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 3-4,小队生命 70,金币 180,等级 9,经验 0/80,上场 12/12\n"
            "- 前台:1号 托帕&账账 3星(1费、前后台);2号 真珠 3星(1费、后台);3号 星神★阿哈 1星(7费、前台)\n"
            "- 后台:1号 翡翠 3星(5费、后台);2号 知更鸟•晴歌 3星(2费、前后台);3号 爻光 3星(3费、后台);4号 砂金•戏浪 3星(4费、前台)\n"
            "- 备战席:1号 火花 3星(1费、前后台)\n"
            "装备栏:1号 财富宝钻(宝钻);2号 红钻(钻石);3号 蓝钻(钻石);4号 千星商会星徽(星徽)\n"
            "道具栏:1号 完美投影仪×2;2号 冶金炉×1\n"
        )
        view = parse_messages([{"role": "user", "content": msg}])
        lp = MoneyLoopPlanner().plan(view)
        self.assertTrue(lp.has_6_astropolis)
        self.assertEqual(lp.stage, "infinite_arbitrage")
        self.assertEqual(lp.aha_cost_hint, 7)

        tp = SixteenTraitsPlanner(JadeFarmConfig()).plan(view)
        self.assertTrue(tp.need_more_diamonds)
        self.assertEqual(tp.wealth_diamond_count, 1)
        self.assertEqual(tp.red_diamonds, 1)
        self.assertEqual(tp.blue_diamonds, 1)
        self.assertEqual(tp.furnaces, 1)
        self.assertIn("千星商会星徽", tp.emblems)

    def test_restart_on_node_deadline_without_specialist(self) -> None:
        msg = (
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 2-3,小队生命 80,金币 20,等级 5,经验 0/20,上场 3/5\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n- 后台:1号(空)\n- 备战席:1号(空)\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_after_node_without_specialist="2-2"))
        _, ta = sm.decide(parse_messages([{"role": "user", "content": msg}]))
        self.assertTrue(sm.ctx.want_restart)
        self.assertEqual(ta["actions"][0]["type"], "key")

    def test_streak_circuit_breaker(self) -> None:
        sm = JadeFarmStateMachine(JadeFarmConfig(max_screen_streak=3))
        msg = (
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 1-2,小队生命 100,金币 10,等级 3,经验 0/4,上场 1/3\n"
        )
        view = parse_messages([{"role": "user", "content": msg}])
        acts = [sm.decide(view)[1]["actions"][0]["type"] for _ in range(4)]
        self.assertEqual(acts[-1], "pause")

    def test_per_run_jsonl_logging_summary_and_retention(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old_day = (_dt.date.today() - _dt.timedelta(days=10)).isoformat()
            recent_day = (_dt.date.today() - _dt.timedelta(days=2)).isoformat()
            (root / old_day).mkdir(parents=True)
            (root / old_day / "run_000000_0001.jsonl").write_text("{}\n", encoding="utf-8")
            (root / recent_day).mkdir(parents=True)
            (root / recent_day / "run_000000_0002.jsonl").write_text("{}\n", encoding="utf-8")
            (root / "notes").mkdir(parents=True)
            (root / "summary.jsonl").write_text(
                "\n".join([
                    json.dumps({"ts": f"{old_day} 10:00:00", "run": 1}),
                    json.dumps({"ts": f"{recent_day} 10:00:00", "run": 2}),
                ]) + "\n",
                encoding="utf-8",
            )

            logger = engine.JadeRunLogger(log_dir=root, keep_days=7)
            cfg = JadeFarmConfig(log_keep_days=7)
            v1 = parse_messages([
                {"role": "tool", "content": "刷新没有生效：金币不足"},
                {"role": "user", "content": (
                    "## 现在的界面\n程序判断的界面类型:prepare\n"
                    "节点 1-2,小队生命 95,金币 18,等级 4,经验 0/8,上场 3/4\n"
                    "投资环境:提前登场\n"
                )},
            ])
            logger.record_decision(
                cfg=cfg,
                view=v1,
                tool_args={"actions": [{"type": "buy", "slot": 1, "reason": "[transition] 购入 真珠"}]},
                ctx_seq_before=0,
                ctx_seq_after=0,
                reset_reason="",
                phase_after="transition",
                sp_period=5,
                soc_acquired=True,
                jade_done=False,
                elapsed_s=0.012,
            )
            # 模拟下一局开始（run_seq 递增触发上一局写入 summary.jsonl 并切换新文件）
            v2 = parse_messages([{"role": "user", "content": (
                "## 现在的界面\n程序判断的界面类型:environment_choice\n"
                "## 选项\n1. 长线利好\n"
            )}])
            logger.record_decision(
                cfg=cfg,
                view=v2,
                tool_args={"actions": [{"type": "click", "mark": 1, "reason": "选择投资环境：长线利好"}]},
                ctx_seq_before=0,
                ctx_seq_after=1,
                reset_reason="new_run_environment_choice",
                phase_after="reroll_start",
                sp_period=0,
                soc_acquired=False,
                jade_done=False,
                elapsed_s=0.005,
            )

            # 7 天清理：删除 10 天前目录与 summary 旧行，保留 2 天前与非日期目录
            self.assertFalse((root / old_day).exists())
            self.assertTrue((root / recent_day).exists())
            self.assertTrue((root / "notes").exists())

            today_dir = root / _dt.date.today().isoformat()
            run_files = sorted(today_dir.glob("run_*.jsonl"))
            self.assertEqual(len(run_files), 2)

            run1_entries = [json.loads(line) for line in run_files[0].read_text(encoding="utf-8").splitlines()]
            self.assertEqual(run1_entries[0]["event"], "decision")
            self.assertEqual(run1_entries[0]["node"], "1-2")
            self.assertEqual(run1_entries[0]["lv"], 4)
            self.assertEqual(run1_entries[0]["pop"], "3/4")
            self.assertEqual(run1_entries[0]["gold"], 18)
            self.assertEqual(run1_entries[0]["hp"], 95)
            self.assertEqual(run1_entries[0]["sp"], 5)
            self.assertTrue(run1_entries[0]["soc"])
            self.assertEqual(run1_entries[0]["acts"], ["buy:真珠"])
            self.assertIn("金币不足", run1_entries[0]["note"])
            self.assertEqual(run1_entries[-1]["event"], "run_end")

            summary_entries = [json.loads(line) for line in (root / "summary.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(summary_entries), 2)  # recent_day + run1
            self.assertEqual(summary_entries[0]["run"], 2)
            self.assertEqual(summary_entries[1]["end_reason"], "new_run_environment_choice")
            self.assertEqual(summary_entries[1]["portal"], "提前登场")
            self.assertEqual(summary_entries[1]["buys"], 1)
            self.assertTrue(summary_entries[1]["soc"])
            self.assertEqual(summary_entries[1]["sp"], 5)

            # quit_dialog 触发 reset 时，放弃确认动作记在旧局文件末尾并立即落盘 summary
            vq = parse_messages([{"role": "user", "content": "## 现在的界面\n程序判断的界面类型:quit_dialog\n"}])
            logger.record_decision(
                cfg=cfg,
                view=vq,
                tool_args={"actions": [{"type": "click_text", "text": "放弃并结算", "reason": "确认放弃并结算重开：缺水鸟"}]},
                ctx_seq_before=1,
                ctx_seq_after=2,
                reset_reason="abandoned:缺水鸟",
                phase_after="reroll_start",
                sp_period=0,
                soc_acquired=False,
                jade_done=False,
            )
            run2_entries = [json.loads(line) for line in run_files[1].read_text(encoding="utf-8").splitlines()]
            self.assertEqual(run2_entries[-2]["event"], "restart")
            self.assertEqual(run2_entries[-1]["event"], "run_end")
            self.assertEqual(len(sorted(today_dir.glob("run_*.jsonl"))), 2)
            summary_entries = [json.loads(line) for line in (root / "summary.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(summary_entries), 3)
            self.assertEqual(summary_entries[2]["end_reason"], "abandoned:缺水鸟")

            # 禁用环境变量生效时不落盘
            with mock.patch.dict(os.environ, {engine._ENV_DISABLE_LOG: "1"}):
                disabled_root = root / "disabled"
                disabled_logger = engine.JadeRunLogger(keep_days=7)
                with mock.patch.dict(os.environ, {engine._ENV_LOG_DIR: str(disabled_root)}):
                    disabled_logger.record_decision(
                        cfg=cfg,
                        view=v1,
                        tool_args={"actions": [{"type": "ready", "reason": "test"}]},
                        ctx_seq_before=0,
                        ctx_seq_after=0,
                        reset_reason="",
                        phase_after="transition",
                        sp_period=0,
                        soc_acquired=False,
                        jade_done=False,
                    )
                self.assertFalse(disabled_root.exists())

        # 并发安全
        engine.reset_machine(JadeFarmConfig(auto_restart=False))
        msg = [{"role": "user", "content": "## 现在的界面\n程序判断的界面类型:difficulty\n## 截图标号\n1=开始对局\n"}]
        errs: list[Exception] = []

        def worker() -> None:
            try:
                for _ in range(10):
                    tn, ta = engine.decide(msg, [])
                    assert tn == "act" and ta["actions"]
            except Exception as exc:
                errs.append(exc)

        ts = [threading.Thread(target=worker) for _ in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])

    def test_adapter_complete_jade_farm_if_pydantic_available(self) -> None:
        try:
            from cwagent.llm.base import Message
        except ModuleNotFoundError:
            self.skipTest("pydantic not installed in this Python environment")

        engine.reset_machine(JadeFarmConfig(auto_restart=False))
        deltas: list[tuple[str, str]] = []
        resp = adapter.complete_jade_farm(
            "cw-jade-farm",
            [Message(role="user", content="## 现在的界面\n程序判断的界面类型:difficulty\n## 截图标号\n1=开始对局\n")],
            on_delta=lambda k, v: deltas.append((k, v)),
        )
        self.assertEqual(resp.tool_calls[0].name, "act")
        self.assertTrue(any(k == "tool" for k, _ in deltas))

    def test_llm_client_routes_jade_farm_if_pydantic_available(self) -> None:
        try:
            from cwagent.config import ModelEndpoint
            from cwagent.llm.client import complete
        except ModuleNotFoundError:
            self.skipTest("pydantic not installed in this Python environment")

        engine.reset_machine(JadeFarmConfig(auto_restart=False))
        ep = ModelEndpoint(name="cw-jade-farm", format="jade_farm", model="cw-jade-farm")
        resp = complete(
            ep,
            "sys",
            "## 现在的界面\n程序判断的界面类型:difficulty\n## 截图标号\n1=开始对局\n",
        )
        self.assertTrue(resp.raw.get("in_process"))
        self.assertEqual(resp.tool_calls[0].name, "act")

    def test_supply_parse_and_select_astropolis_pack(self) -> None:
        prompt = (
            "## 现在的界面\n"
            "程序判断的界面类型:supply\n"
            "## 补给包(程序按位置配好的;5 组,这次要选 1 组;每组一个角色 + 装备,点卡面选中再点「确认」)\n"
            "- 1 组 火花(欢愉、少女乐队、幻月游戏)[试用] + 以太钻头 (0.115,0.400)\n"
            "- 2 组 花火(欢愉、梦境交织、小小巨人)[试用] + 生命之花 (0.300,0.400)\n"
            "- 3 组 托帕&账账(追击、千星商会)[试用] + 和平手枪 (0.485,0.400)\n"
            "- 4 组 海瑟音(持续伤害、奇兽花园)[试用] + 量产型装甲 (0.670,0.400)\n"
            "- 5 组 大丽花(击破、梦境交织)[试用] + 幸运星 (0.855,0.400)\n"
            "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
            "## 截图标号\n"
            "25=火花;26=花火;27=托帕&账账;28=海瑟音;29=大丽花;38=确认\n"
        )
        # 同回合第 2 轮省略重复行时，仍应回填补给包与 confirm_grey
        messages = [
            {"role": "user", "content": prompt},
            {
                "role": "tool",
                "content": (
                    "## 现在的界面\n"
                    "程序判断的界面类型:supply\n"
                    "## 补给包(程序按位置配好的;5 组,这次要选 1 组;每组一个角色 + 装备,点卡面选中再点「确认」)\n"
                    "(和上一轮相同,没再列出:1 组 火花、3 组 托帕&账账、「确认」按钮现在是灰色的、截图标号)\n"
                ),
            },
        ]
        view = parse_messages(messages)
        self.assertEqual(len(view.choices), 5)
        self.assertTrue(view.confirm_grey)
        self.assertEqual(view.choices[2].title, "托帕&账账")
        self.assertAlmostEqual(view.choices[2].x or 0.0, 0.485)

        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, out = sm.decide(view)
        acts = out["actions"]
        self.assertEqual(acts[0]["type"], "click")
        self.assertAlmostEqual(acts[0]["x"], 0.485)
        self.assertAlmostEqual(acts[0]["y"], 0.400)
        self.assertEqual(acts[-1], {"type": "click_text", "text": "确认", "reason": "确认补给选择"})

    def test_supply_prefers_water_bird_over_harmony_bird(self) -> None:
        prompt = (
            "## 现在的界面\n"
            "程序判断的界面类型:supply\n"
            "## 补给包(程序按位置配好的;2 组,这次要选 1 组;每组一个角色 + 装备,点卡面选中再点「确认」)\n"
            "- 1 组 知更鸟(少女乐队、追击) + 和平手枪 (0.250,0.400)\n"
            "- 2 组 知更鸟•晴歌(千星商会、召唤、能量) + 幸运星 (0.750,0.400)\n"
            "「确认」按钮现在是灰色的\n"
        )
        view = parse_messages([{"role": "user", "content": prompt}])
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, out = sm.decide(view)
        self.assertAlmostEqual(out["actions"][0]["x"], 0.750)

    def test_supply_empty_choices_grey_confirm_pauses(self) -> None:
        prompt = (
            "## 现在的界面\n"
            "程序判断的界面类型:supply\n"
            "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
            "## 截图标号\n"
            "38=确认\n"
        )
        view = parse_messages([{"role": "user", "content": prompt}])
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, out = sm.decide(view)
        self.assertEqual(out["actions"][0]["type"], "pause")

    def test_screen_streak_breaker_ignores_node_and_mark_jitter(self) -> None:
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False, max_screen_streak=4))
        paused = False
        for i in range(6):
            node_line = "节点 1-4,金币 10\n" if i % 4 == 0 else ""
            mark_id = 38 if i % 2 == 0 else 39
            prompt = (
                "## 现在的界面\n"
                "程序判断的界面类型:supply\n"
                f"{node_line}"
                "## 截图标号\n"
                f"{mark_id}=确认\n"
            )
            view = parse_messages([{"role": "user", "content": prompt}])
            _, out = sm.decide(view)
            if out["actions"][0]["type"] == "pause":
                paused = True
                break
        self.assertTrue(paused)

    def test_encounter_choice_clicks_card_and_selects(self) -> None:
        prompt = (
            "## 当前界面\n"
            "程序判断的界面类型:encounter_choice\n"
            "## 最近确认的局面数字(非本界面实时读数)\n"
            "节点 1-6,小队生命 最后确认 57(1-6 结算页;当前未读到),金币 最后确认 20(1-6 备战;当前未读到),等级 4,经验 4/6,上场 5/5\n"
            "## 截图标号\n"
            "1=返回备战界面;2=遭遇节点;3=遭遇其一;4=遭遇其三;5=-难度-;6=·难度·;7=奖励预览;8=奖励预览;9=金币;10=和平手枪;11=剩余次数：1;12=选择\n"
        )
        view = parse_messages([{"role": "user", "content": prompt}])
        self.assertEqual([c.title for c in view.choices], ["金币", "和平手枪"])
        self.assertEqual(view.node, "1-6")
        self.assertEqual(view.hp, 57)
        self.assertEqual(view.gold, 20)

        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, out = sm.decide(view)
        acts = out["actions"]
        self.assertEqual(acts[0]["type"], "click")
        self.assertEqual(acts[0]["mark"], 9)
        self.assertEqual(acts[-1], {"type": "click_text", "text": "选择", "reason": "确认进入遭遇：金币"})
        self.assertEqual(sm.ctx.phase, JadePhase.TRANSITION)

        # 若上一轮已点过「金币」且仍停留在 encounter_choice，直接点「选择」并保持阶段不倒退
        messages_turn2 = [
            {"role": "user", "content": prompt},
            {
                "role": "tool",
                "content": (
                    "## 执行结果\n- 点击「金币」\n\n"
                    "## 现在的界面\n程序判断的界面类型:encounter_choice\n"
                    "## 截图标号\n"
                    "1=返回备战界面;2=遭遇节点;3=遭遇其一;4=遭遇其三;5=-难度-;6=·难度·;7=奖励预览;8=奖励预览;10=金币;11=和平手枪;12=剩余次数：1;13=选择\n"
                ),
            },
        ]
        view2 = parse_messages(messages_turn2)
        _, out2 = sm.decide(view2)
        self.assertEqual(out2["actions"], [{"type": "click", "mark": 13, "reason": "确认进入遭遇：金币"}])
        self.assertEqual(sm.ctx.phase, JadePhase.TRANSITION)

    def test_prepare_delta_preserves_board_and_skips_unaffordable_omitted_cost(self) -> None:
        messages = [
            {
                "role": "user",
                "content": (
                    "## 当前界面\n"
                    "程序判断的界面类型:prepare\n"
                    "## 程序识别的局面\n"
                    "节点 1-1(奖励节点),下一节点 1-2(奖励节点),小队生命 80,金币 3,等级 3,经验 0/4,上场 1/4\n"
                    "商店(从左到右):1号 那刻夏[试用](1 金币);2号 灵砂[试用](1 金币)\n"
                    "阵容:\n"
                    "- 前台:1号(空) (0.410,0.451);2号(空) (0.470,0.451)\n"
                    "- 后台:1号(空) (0.322,0.638)\n"
                    "- 备战席:1号 那刻夏 1星(1费、前台) (0.229,0.845)\n"
                    "## 截图标号\n1=出战\n"
                ),
            },
            {
                "role": "tool",
                "content": (
                    "## 执行结果\n- 买商店第 1 格(那刻夏)\n\n"
                    "## 现在的界面\n"
                    "程序判断的界面类型:prepare\n"
                    "## 程序识别的局面\n"
                    "节点 1-1(奖励节点),下一节点 1-2(奖励节点),小队生命 80,金币 0,等级 3,经验 0/4,上场 1/4\n"
                    "商店(从左到右):1号 (空);2号 灵砂[试用]\n"
                    "阵容:\n"
                    "- 备战席:1号 那刻夏 2星(1费、前台) (0.229,0.845)\n"
                    "(和上一轮相同,没再列出:前台、后台、截图标号)\n"
                ),
            },
        ]
        view = parse_messages(messages)
        self.assertEqual(view.gold, 0)
        self.assertEqual(len(view.front), 2)
        self.assertEqual(len(view.back), 1)
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, out = sm.decide(view)
        # 金币 0 时不应购买省略价格的灵砂，且保留的前台空位应触发自动上场那刻夏
        self.assertEqual(out["actions"][0]["type"], "move")
        self.assertEqual(out["actions"][0]["to_zone"], "front")

    def test_known_facts_parse_real_formats(self) -> None:
        text = (
            "## 整局已知事实\n"
            "- 投资环境 彩虹时代:这局的投资策略均为棱彩品质。\n"
            "- 投资策略 采购专员•彩(1-3 拿到):每5次刷新...\n"
            "- 主角光环 社交达人 → 知更鸟•晴歌(1-9 选择):每2次刷新...\n"
            "- 位面 1 的敌人词条:随从强化(普通和精英);成长的烦恼(开局重开)\n"
            "- 本局奇遇伙伴(详情页读到):绷带猫来了\n"
            "## 当前界面\n"
            "程序判断的界面类型:prepare\n"
            "节点 1-9,小队生命 80,金币 10,等级 6,经验 0/20,上场 5/6\n"
        )
        view = parse_messages([{"role": "user", "content": text}])
        self.assertIn("采购专员•彩", view.augments)
        self.assertTrue(view.has_social_on_water_bird())
        self.assertTrue(any("成长的烦恼" in a for a in view.affixes))
        self.assertTrue(any("绷带猫" in c for c in view.companions))

    def test_other_fade_in_waits_before_pause(self) -> None:
        prompt = (
            "## 现在的界面\n"
            "程序判断的界面类型:other\n"
            "## 截图标号\n1=挑战失败;2=小队生命值❤ 80\n"
        )
        view = parse_messages([{"role": "user", "content": prompt}])
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, max_unknown_steps=3))
        self.assertEqual(sm.decide(view)[1]["actions"][0]["type"], "wait")
        self.assertEqual(sm.decide(view)[1]["actions"][0]["type"], "wait")
        self.assertEqual(sm.decide(view)[1]["actions"][0]["type"], "pause")

    def test_sells_useless_bench_units_for_interest_and_protects_core(self) -> None:
        prompt = (
            "## 当前界面\n"
            "程序判断的界面类型:prepare\n"
            "## 程序识别的局面\n"
            "节点 1-3(战斗节点),下一节点 1-4(战斗节点),小队生命 80,金币 16,等级 4,经验 2/6,上场 4/4\n"
            "商店(从左到右):1号 火花[试用](1 金币);2号 灵砂[试用](1 金币)\n"
            "阵容:\n"
            "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451);2号(空);3号(空);4号(空)\n"
            "- 后台:1号 真珠 1星(1费、后台);2号 三月七 1星(1费、后台);3号 杨叔(奇遇占位,固定,不能拖动或出售)\n"
            "- 备战席:1号 飞霄 1星(3费、前台);2号 知更鸟•晴歌 1星(2费、前后台);3号 银狼LV.999 1星(3费、前台);4号 知更鸟 1星(2费、前后台);5号 认不出 1星(1费)\n"
            "## 截图标号\n1=出战\n"
        )
        view = parse_messages([{"role": "user", "content": prompt}])
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, out = sm.decide(view)
        acts = out["actions"]
        # 满人口时不应继续买商店里的过渡杂卡，而应先卖备战席无用卡（同谐鸟优先，再按低费/同费从右往左：知更鸟、银狼LV.999、飞霄）
        self.assertTrue(all(a["type"] == "sell" and a["zone"] == "bench" for a in acts))
        sold_indices = [a["index"] for a in acts]
        self.assertEqual(sold_indices, [4, 3, 1])
        # 严禁卖掉水鸟（2号）和认不出（5号）
        self.assertNotIn(2, sold_indices)
        self.assertNotIn(5, sold_indices)

    def test_does_not_buy_useless_transition_card_when_board_full_and_carry_2star(self) -> None:
        prompt = (
            "## 当前界面\n"
            "程序判断的界面类型:prepare\n"
            "## 程序识别的局面\n"
            "节点 1-4(战斗节点),下一节点 1-5(补给阶段),小队生命 75,金币 19,等级 4,经验 2/6,上场 4/4\n"
            "商店(从左到右):1号 那刻夏[试用](1 金币);2号 托帕&账账[试用](1 金币);3号 白露[试用](1 金币)\n"
            "阵容:\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n"
            "- 后台:1号 真珠 1星(1费、后台);2号 三月七 1星(1费、后台);3号 杨叔(奇遇占位,固定,不能拖动或出售)\n"
            "- 备战席:1号(空)\n"
            "## 截图标号\n1=出战\n"
        )
        view = parse_messages([{"role": "user", "content": prompt}])
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, out = sm.decide(view)
        # 不买满人口无用过渡卡；1-4 金币 19 先买经验升到 6 级，而不是花光商店刷新预算
        self.assertEqual(out["actions"][0]["type"], "buy_exp")

    def test_default_difficulty_and_new_config_flags(self) -> None:
        cfg = JadeFarmConfig()
        self.assertEqual(cfg.default_difficulty, "A6-1")
        self.assertEqual(cfg.max_restarts, 999)
        self.assertTrue(cfg.fast_start)
        self.assertFalse(cfg.require_preferred_portal)
        self.assertTrue(cfg.accept_gold_specialist)
        self.assertFalse(cfg.restart_on_first_strategy_miss)
        self.assertEqual(cfg.restart_after_node_without_specialist, "")
        self.assertEqual(cfg.max_spotlight_rerolls_plane1, 50)
        self.assertIn("光环采购", cfg.preferred_portals)
        self.assertIn("提前登场", cfg.preferred_portals)
        self.assertIn("千星商会概念股", cfg.preferred_portals)
        self.assertIn("彩虹时代", cfg.preferred_portals)
        self.assertTrue(cfg.restart_on_spotlight_miss)
        self.assertTrue(cfg.enable_active_search)
        self.assertTrue(cfg.sell_board_clutter_for_jade)
        self.assertEqual(cfg.max_spotlight_deploy_retries, 2)
        self.assertFalse(JadeFarmConfig.from_dict({"fast_start": False}).fast_start)
        self.assertTrue(JadeFarmConfig.from_dict({"fast_start": True}).fast_start)

    def test_fast_start_skip_scout_toggle(self) -> None:
        prev = engine._MACHINE
        try:
            engine._MACHINE = None
            with mock.patch.object(engine, "load_config", return_value=JadeFarmConfig(fast_start=True)):
                self.assertTrue(engine.fast_start_skip_scout())
                self.assertIsNotNone(engine._MACHINE)

            # 默认处于 REROLL_START：跳过侦察
            sm = engine.reset_machine(JadeFarmConfig(fast_start=True))
            self.assertEqual(sm.ctx.phase, JadePhase.REROLL_START)
            self.assertTrue(engine.fast_start_skip_scout())

            # 选定开局环境进入 TRANSITION 后：立即恢复侦察（即使尚未拿到采购专员）
            sm.ctx.phase = JadePhase.TRANSITION
            sm.ctx.specialist_acquired = False
            self.assertFalse(engine.fast_start_skip_scout())

            # 标记 want_restart 时：再次跳过侦察以尽快退出重开
            sm.ctx.want_restart = True
            self.assertTrue(engine.fast_start_skip_scout())

            sm_off = engine.reset_machine(JadeFarmConfig(fast_start=False))
            sm_off.ctx.phase = JadePhase.REROLL_START
            self.assertFalse(engine.fast_start_skip_scout())
        finally:
            engine._MACHINE = prev

    def test_loop_fast_start_guard_if_available(self) -> None:
        try:
            from types import SimpleNamespace
            from cwagent.orchestrator import loop as loop_mod
        except ModuleNotFoundError as exc:
            self.skipTest(f"loop dependencies not installed: {exc}")

        prev = engine._MACHINE
        try:
            sm = engine.reset_machine(JadeFarmConfig(fast_start=True, auto_restart=True))
            sm.ctx.specialist_acquired = False
            sm.ctx.want_restart = False

            def make_runner(fmt: str, model: str):
                r = object.__new__(loop_mod.Runner)
                r.brain = SimpleNamespace(endpoint=lambda _role: SimpleNamespace(format=fmt, model=model))
                r._surveyed = None
                r._companion_done = False
                r._crystal_full = None
                r._crystal_fails = {}
                r._spotlight_opened = set()
                r._survey_waits = {}
                r._details = {}
                r._node = "1-1"
                r.portraits = object()
                r.ledger = SimpleNamespace(node_kinds={})
                r.ready_prepare = mock.Mock(return_value=None)
                r._read_companions = mock.Mock()
                r._open_crystals = mock.Mock(return_value=None)
                return r

            # 1) 非 jade_farm 不受影响（即使全局 _MACHINE 存在且 fast_start=True）
            normal = make_runner("openai", "gpt-4o")
            self.assertFalse(normal._is_jade_farm())
            self.assertFalse(normal._jade_farm_skip_scout())
            self.assertFalse(normal._jade_farm_wants_abandon())

            # 2) jade_farm 且未拿到采购专员：跳过 survey_plane / SURVEY_WAITS / _read_companions / _identify_unknown，不置位标记
            jf = make_runner("jade_farm", "cw-jade-farm")
            self.assertTrue(jf._is_jade_farm())
            self.assertTrue(jf._jade_farm_skip_scout())
            with mock.patch.object(loop_mod, "read_panel", return_value=None), \
                 mock.patch.object(loop_mod, "find", return_value=None), \
                 mock.patch.object(loop_mod.time, "sleep") as m_sleep:
                res = jf.macros(None, [], "1-1")
                self.assertIsNone(res)
                m_sleep.assert_not_called()
                jf._read_companions.assert_not_called()
                self.assertIsNone(jf._surveyed)
                self.assertFalse(jf._companion_done)
                # _identify_unknown 立即返回 None，不调用 ready_prepare
                jf.ready_prepare.reset_mock()
                self.assertIsNone(jf._identify_unknown(1, SimpleNamespace(image=None), []))
                jf.ready_prepare.assert_not_called()

                # 3) want_restart 已置位时，连 _open_crystals 和 ready_prepare 也跳过
                sm.ctx.want_restart = True
                jf.ready_prepare.reset_mock()
                self.assertIsNone(jf.macros(None, [], "1-1"))
                jf.ready_prepare.assert_not_called()
                jf._open_crystals.assert_not_called()

                # 4) 选定开局环境进入 TRANSITION 后，自动恢复侦察（_surveyed 和 _companion_done 仍为空）
                sm.ctx.want_restart = False
                sm.ctx.phase = JadePhase.TRANSITION
                self.assertFalse(jf._jade_farm_skip_scout())
                res2 = jf.macros(None, [], "1-1")
                self.assertIsNotNone(res2)
                self.assertIn("等界面静下来再收集", res2)
                m_sleep.assert_called_once_with(1.5)
        finally:
            engine._MACHINE = prev

    def test_jade_in_shop_sells_clutter_instead_of_refresh_and_ignores_failed_slot(self) -> None:
        base_facts = (
            "## 整局已知事实\n"
            "投资策略: 采购专员•彩\n"
            "主角光环: 知更鸟•晴歌 → 社交达人\n"
        )
        # 1) 金币不足且备战席无非核心，卖场上非核心杂卡凑钱买翡翠，绝不刷新
        msg_short_gold = base_facts + (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 3-2,小队生命 60,金币 2,等级 6,经验 0/30,上场 3/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台);2号 飞霄 1星(3费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号 白厄 1星(5费、前后台);2号(空);3号(空)\n"
            "商店(刷新2金币):1号 翡翠(5金币);2号(空);3号(空)\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(sell_board_clutter_for_jade=True))
        _, out = sm.decide(parse_messages([{"role": "user", "content": msg_short_gold}]))
        self.assertEqual(out["actions"][0]["type"], "sell")
        self.assertEqual(out["actions"][0]["zone"], "front")
        self.assertEqual(out["actions"][0]["index"], 2)  # 优先卖低星非核心飞霄

        # 2) 备战席已满且上次买翡翠报「买不进」→ 先卖非核心备战席腾格，不拉黑翡翠槽位
        msgs_full = [
            {
                "role": "user",
                "content": base_facts + (
                    "## 当前界面\n程序判断的界面类型:prepare\n"
                    "节点 3-2,小队生命 60,金币 20,等级 6,经验 0/30,上场 2/6\n"
                    "- 前台:1号 那刻夏 2星(1费、前台)\n"
                    "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
                    "- 备战席:1号 白厄 1星(5费、前后台);2号 飞霄 1星(3费、前台)\n"
                    "商店(刷新2金币):1号 翡翠(5金币);2号(空)\n"
                ),
            },
            {
                "role": "tool",
                "content": "## 执行结果\n- 买商店第 1 格(翡翠):买不进:备战席满了\n",
            },
        ]
        sm2 = JadeFarmStateMachine()
        _, out2 = sm2.decide(parse_messages(msgs_full))
        self.assertEqual(out2["actions"][0]["type"], "sell")
        self.assertEqual(out2["actions"][0]["zone"], "bench")
        self.assertEqual(out2["actions"][0]["index"], 2)

        # 3) _buy_priority_for_phase 绝不跳过含翡翠的 failed_slot
        v_full = parse_messages(msgs_full)
        self.assertIn(1, sm2._buy_priority_for_phase(v_full, JadePhase.ROLL_JADE_3STAR))

        # 4) 备战席 1 号位为固定/道具时不能被 anchor 覆盖
        msg_fixed_anchor = base_facts + (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 3-2,小队生命 60,金币 20,等级 6,经验 0/30,上场 3/6\n"
            "- 前台:1号 白厄 1星(5费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号 杨叔(奇遇占位,固定,不能拖动或出售);2号(空)\n"
            "商店(刷新2金币):1号 那刻夏(1金币)\n"
        )
        sm3 = JadeFarmStateMachine()
        _, out3 = sm3.decide(parse_messages([{"role": "user", "content": msg_fixed_anchor}]))
        self.assertEqual(out3["actions"][0]["type"], "ready")

    def test_active_search_and_sync_failure_detection(self) -> None:
        # 1) FIND_WATER_BIRD_SPOTLIGHT 缺水鸟且节点 >= 1-4 时主动刷牌（保留光环预算：默认留 10 金，光环采购留 6 金）
        msg_find_wb = (
            "## 整局已知事实\n投资策略: 采购专员•彩\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-6,小队生命 80,金币 14,等级 4,经验 0/6,上场 4/4\n"
            "- 前台:1号 那刻夏 2星(1费、前台);2号 托帕&账账 1星(1费、前台)\n"
            "- 后台:1号 真珠 1星(1费、后台)\n"
            "- 备战席:1号(空)\n"
            "商店(刷新2金币):1号 白露(1金币);2号(空)\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(enable_active_search=True))
        _, out = sm.decide(parse_messages([{"role": "user", "content": msg_find_wb}]))
        self.assertEqual(sm.ctx.phase, JadePhase.FIND_WATER_BIRD_SPOTLIGHT)
        self.assertEqual(out["actions"][0]["type"], "refresh")

        # 金币不足以保留 10 金给光环刷新时不主动刷新
        msg_low_gold = msg_find_wb.replace("金币 14,", "金币 10,")
        _, out_low = sm.decide(parse_messages([{"role": "user", "content": msg_low_gold}]))
        self.assertEqual(out_low["actions"][0]["type"], "ready")

        # 2) SURVIVE_FOR_5_COST 主动买经验升级，达标后主动刷牌
        msg_survive_exp = (
            "## 整局已知事实\n投资策略: 采购专员•彩\n主角光环: 社交达人 → 知更鸟•晴歌\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 2-3,小队生命 70,金币 20,等级 5,经验 0/20,上场 5/5\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号(空)\n"
            "商店(刷新2金币):1号 白露(1金币)\n"
        )
        sm2 = JadeFarmStateMachine(JadeFarmConfig(enable_active_search=True, prefer_level_before_roll=6))
        _, out_exp = sm2.decide(parse_messages([{"role": "user", "content": msg_survive_exp}]))
        self.assertEqual(sm2.ctx.phase, JadePhase.SURVIVE_FOR_5_COST)
        self.assertEqual(out_exp["actions"][0]["type"], "buy_exp")

        msg_survive_roll = msg_survive_exp.replace("等级 5,", "等级 6,")
        _, out_roll = sm2.decide(parse_messages([{"role": "user", "content": msg_survive_roll}]))
        self.assertEqual(out_roll["actions"][0]["type"], "refresh")

        # 3) _sync_facts 不再被无关的「无法」误伤为刷新失败
        sm3 = JadeFarmStateMachine()
        sm3.ctx.specialist_acquired = True
        sm3.ctx.social_acquired = True
        sm3.ctx.pending_refresh_ctx = {"water_bird_on_board": True, "has_five_cost_anchor": True}
        msgs_ok = [
            {"role": "user", "content": msg_survive_roll},
            {"role": "tool", "content": "## 执行结果\n- 刷新商店成功（提示:某奇遇无法出售）\n"},
        ]
        sm3.decide(parse_messages(msgs_ok))
        self.assertEqual(sm3.ctx.sync.total_refreshes, 1)

        sm3.ctx.pending_refresh_ctx = {"water_bird_on_board": True, "has_five_cost_anchor": True}
        msgs_fail = [
            {"role": "user", "content": msg_survive_roll},
            {"role": "tool", "content": "## 执行结果\n- 刷新没有生效:金币不足\n"},
        ]
        sm3.decide(parse_messages(msgs_fail))
        self.assertEqual(sm3.ctx.sync.total_refreshes, 1)

    def test_screen_streak_fuse_ignores_reason_but_allows_real_rolling(self) -> None:
        # 1) reason 动态变化（例如 (1)/(2)/(3)）不能绕过熔断
        msg_bench_wb = (
            "## 现在的界面\n程序判断的界面类型:spotlight_choice\n"
            "节点 1-9,小队生命 90,金币 30,等级 5,经验 0/20,上场 2/5\n"
            "- 备战席:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "1. 社交达人: 每刷新2次商店。\n"
        )
        sm_reason = JadeFarmStateMachine(JadeFarmConfig(max_screen_streak=2, max_spotlight_deploy_retries=10))
        acts_r = [sm_reason.decide(parse_messages([{"role": "user", "content": msg_bench_wb}]))[1]["actions"][0]["type"] for _ in range(4)]
        self.assertIn("pause", acts_r)

        # 2) 真实刷新（金币和商店都在变化）不应误熔断；卡死刷新必须触发熔断
        sm_same = JadeFarmStateMachine(JadeFarmConfig(max_screen_streak=2, enable_bench_toggle_sync=False))
        base = (
            "## 整局已知事实\n投资策略: 采购专员•彩\n主角光环: 社交达人 → 知更鸟•晴歌\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 3-2,小队生命 60,金币 {gold},等级 6,经验 0/30,上场 2/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号 白厄 1星(5费、前后台);2号(空)\n"
            "商店(刷新2金币):1号 {card}(1金币)\n"
        )
        for gold, card in ((80, "白露"), (78, "火花"), (76, "真珠"), (74, "灵砂")):
            _, out = sm_same.decide(parse_messages([{"role": "user", "content": base.format(gold=gold, card=card)}]))
            self.assertEqual(out["actions"][0]["type"], "refresh")

        stuck = parse_messages([{"role": "user", "content": base.format(gold=74, card="灵砂")}])
        acts = [sm_same.decide(stuck)[1]["actions"][0]["type"] for _ in range(4)]
        self.assertIn("pause", acts)

    def test_money_loop_to_sixteen_traits_threshold_and_arbitrage(self) -> None:
        base_units = (
            "- 前台:1号 托帕&账账 3星(1费、前后台);2号 真珠 3星(1费、后台)\n"
            "- 后台:1号 翡翠 3星(5费、后台);2号 知更鸟•晴歌 3星(2费、前后台)\n"
            "- 备战席:1号 飞霄 2星(3费、前台);2号 爻光 1星(3费、后台)\n"
            "商店(刷新2金币):1号 星神★阿哈(7金币);2号 佩佩 2星(1金币);3号 托帕&账账(1金币);4号 火花(1金币)\n"
        )
        # 金币 180 且未凑齐 6 个 3 星千星商会时仍停留在 MONEY_LOOP（不再 150 就过早切换）
        msg_180 = (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 3-4,小队生命 70,金币 180,等级 9,经验 0/80,上场 4/12\n" + base_units
        )
        sm = JadeFarmStateMachine()
        sm.decide(parse_messages([{"role": "user", "content": msg_180}]))
        self.assertEqual(sm.ctx.phase, JadePhase.MONEY_LOOP)

        # 金币 >= 300 时切换至 SIXTEEN_TRAITS，且 _buy_priority_for_phase 仍买阿哈/千星/欢愉/套利卡
        msg_300 = msg_180.replace("金币 180,", "金币 320,")
        v_300 = parse_messages([{"role": "user", "content": msg_300}])
        sm.decide(v_300)
        self.assertEqual(sm.ctx.phase, JadePhase.SIXTEEN_TRAITS)
        buys = sm._buy_priority_for_phase(v_300, JadePhase.SIXTEEN_TRAITS)
        self.assertEqual(buys, [1, 2, 3, 4])

        # 在 MONEY_LOOP/SIXTEEN_TRAITS 允许卖掉非千星/非欢愉的 2 星套利卡（1号 飞霄），但绝不卖 2号 爻光
        sells = sm._plan_sell_useless_bench(v_300, JadePhase.SIXTEEN_TRAITS)
        self.assertEqual([a["index"] for a in sells], [1])

    def test_strategy_choice_uses_free_refreshes_then_restarts(self) -> None:
        # 真实 20261226-150343 step 18 格式回放
        base_header = (
            "## 当前界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "刷新:每张卡各自独立,第1张还剩 1 次、第2张还剩 1 次、第3张还剩 1 次;点击对应卡片下方的刷新按钮即可免费重随。\n"
            "## 条目说明\n"
            "- [投资策略] 利息上调:提高利息上限。\n"
            "- [投资策略] 伟大征服:击败精英后获得金币。\n"
            "- [投资策略] 本金充裕:立即获得金币。\n"
        )
        msg_3 = base_header + (
            "## 截图标号\n"
            "1=图例;2=利息上调;3=伟大征服;4=本金充裕;10=刷新次数1;11=刷新次数1;12=刷新次数1;13=确认\n"
        )
        v3 = parse_messages([{"role": "user", "content": msg_3}])
        self.assertEqual(v3.strategy_refreshes_left, [1, 1, 1])
        self.assertEqual(v3.strategy_refresh_marks, [10, 11, 12])

        # 即便 max_screen_streak=2，连续刷新不同卡片也不得误触发熔断
        sm = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=True, restart_on_first_strategy_miss=True, max_screen_streak=2)
        )
        _, out1 = sm.decide(v3)
        self.assertEqual(out1["actions"], [{"type": "click", "mark": 10, "reason": out1["actions"][0]["reason"]}])
        self.assertFalse(sm.ctx.want_restart)

        msg_2 = base_header + (
            "## 截图标号\n"
            "1=图例;2=快速部署;3=伟大征服;4=本金充裕;10=刷新次数0;11=刷新次数1;12=刷新次数1;13=确认\n"
        )
        v2 = parse_messages([{"role": "user", "content": msg_2}])
        self.assertEqual(v2.strategy_refresh_marks, [11, 12])
        _, out2 = sm.decide(v2)
        self.assertEqual(out2["actions"][0]["type"], "click")
        self.assertEqual(out2["actions"][0]["mark"], 11)
        self.assertFalse(sm.ctx.want_restart)

        msg_1 = base_header + (
            "## 截图标号\n"
            "1=图例;2=快速部署;3=稳步扩张;4=本金充裕;10=刷新次数0;11=刷新次数0;12=刷新次数1;13=确认\n"
        )
        v1 = parse_messages([{"role": "user", "content": msg_1}])
        self.assertEqual(v1.strategy_refresh_marks, [12])
        _, out3 = sm.decide(v1)
        self.assertEqual(out3["actions"][0]["type"], "click")
        self.assertEqual(out3["actions"][0]["mark"], 12)
        self.assertFalse(sm.ctx.want_restart)

        # 全部刷新次数变为 0（即使上方文字仍残留「还剩 1 次」），以实时标号为准，立即触发重开
        msg_0 = (
            "## 当前界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "刷新:每张卡各自独立,第1张还剩 1 次、第2张还剩 1 次、第3张还剩 1 次;点击对应卡片下方的刷新按钮即可免费重随。\n"
            "## 条目说明\n"
            "- [投资策略] 快速部署:回合开始获得经验。\n"
            "- [投资策略] 稳步扩张:每回合额外获得金币。\n"
            "- [投资策略] 强化武装:获得随机装备。\n"
            "## 截图标号\n"
            "1=图例;2=快速部署;3=稳步扩张;4=强化武装;10=刷新次数0;11=刷新次数0;12=刷新次数0;13=确认\n"
        )
        v0 = parse_messages([{"role": "user", "content": msg_0}])
        self.assertEqual(v0.strategy_refresh_marks, [])
        _, out4 = sm.decide(v0)
        self.assertTrue(sm.ctx.want_restart)
        self.assertIn("免费刷新", sm.ctx.restart_reason)
        self.assertEqual(out4["actions"][0]["type"], "click")
        self.assertEqual(out4["actions"][0]["mark"], 2)
        self.assertEqual(out4["actions"][1], {"type": "wait", "seconds": 0.65, "reason": "等待确认按钮激活"})
        self.assertEqual(out4["actions"][2]["text"], "确认")

        # 若刷新后命中采购专员•彩，停止刷新并立即选中 + 等待 + 确认
        msg_hit = (
            "## 当前界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1=图例;2=快速部署;3=采购专员•彩;4=本金充裕;10=刷新次数0;11=刷新次数1;12=刷新次数1;13=确认\n"
        )
        sm_hit = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_first_strategy_miss=True))
        _, out_hit = sm_hit.decide(parse_messages([{"role": "user", "content": msg_hit}]))
        self.assertFalse(sm_hit.ctx.want_restart)
        self.assertEqual(out_hit["actions"][0]["mark"], 3)
        self.assertEqual(out_hit["actions"][1], {"type": "wait", "seconds": 0.35, "reason": "等待确认按钮激活"})
        self.assertEqual(out_hit["actions"][2]["text"], "确认")

    def test_no_clutter_buys_before_specialist_and_water_bird_backline_deploy(self) -> None:
        # 1) 未拿到采购专员前：不买 那刻夏 / 托帕&账账 / 白露；仍买 知更鸟•晴歌 / 翡翠 / 5费锚点(白厄)
        msg_clutter = (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 10,等级 3,经验 0/4,上场 1/3\n"
            "- 前台:1号 瓦尔特 1星(1费、前后台)\n"
            "- 后台:1号(空)\n"
            "- 备战席:1号(空)\n"
            "商店(刷新2金币):1号 那刻夏(1金币);2号 托帕&账账(1金币);3号 白露(1金币);4号(空);5号(空)\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        v_clutter = parse_messages([{"role": "user", "content": msg_clutter}])
        self.assertEqual(sm._buy_priority_for_phase(v_clutter, JadePhase.REROLL_START), [])

        msg_core = (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 20,等级 3,经验 0/4,上场 1/3\n"
            "- 前台:1号 瓦尔特 1星(1费、前后台)\n"
            "- 后台:1号(空)\n"
            "- 备战席:1号(空)\n"
            "商店(刷新2金币):1号 那刻夏(1金币);2号 知更鸟•晴歌(2金币);3号 白厄(5金币);4号 翡翠(5金币);5号 托帕&账账(1金币)\n"
        )
        v_core = parse_messages([{"role": "user", "content": msg_core}])
        # 未拿到采购专员前在 REROLL_START 只买翡翠(4)与知更鸟•晴歌(2)，不提前花 5 金买白厄(3)
        self.assertEqual(sm._buy_priority_for_phase(v_core, JadePhase.REROLL_START), [4, 2])

        # 2) 前台为空时，优先把非水鸟角色（瓦尔特）放前台，把 知更鸟•晴歌 放后台
        msg_deploy = (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 5,等级 3,经验 0/4,上场 0/3\n"
            "- 前台:1号(空);2号(空)\n"
            "- 后台:1号(空);2号(空)\n"
            "- 备战席:1号 知更鸟•晴歌 1星(2费、前后台);2号 娜塔莎 1星(1费、后台);3号 瓦尔特 1星(1费、前后台)\n"
            "商店(刷新2金币):1号(空)\n"
        )
        _, out_dep = sm.decide(parse_messages([{"role": "user", "content": msg_deploy}]))
        moves = [(a["index"], a["to_zone"]) for a in out_dep["actions"] if a["type"] == "move"]
        self.assertEqual(moves[0], (3, "front"))  # 瓦尔特站前台
        self.assertIn((1, "back"), moves)         # 知更鸟•晴歌站后台
        self.assertIn((2, "back"), moves)         # 娜塔莎站后台

    def test_wait_before_confirm_text_fallback_paths(self) -> None:
        sm = JadeFarmStateMachine(
            JadeFarmConfig(
                auto_restart=True,
                require_preferred_portal=True,
                preferred_portals=("彩虹时代",),
                restart_on_first_strategy_miss=True,
            )
        )
        # environment_choice 无 mark 时也带 wait(1.2)
        msg_env_nomark = (
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "1. 彩虹时代:棱彩策略\n"
        )
        _, out_env = sm.decide(parse_messages([{"role": "user", "content": msg_env_nomark}]))
        self.assertEqual(out_env["actions"][0]["type"], "click_text")
        self.assertEqual(out_env["actions"][1], {"type": "wait", "seconds": 1.2, "reason": "等待确认按钮激活"})
        self.assertEqual(out_env["actions"][2]["text"], "确认")

        # _enter_choice_to_restart 无 mark 时也带 wait(0.65)
        msg_bad_nomark = (
            "## 当前界面\n程序判断的界面类型:strategy_choice\n"
            "1. 利息上调:提高利息上限\n"
        )
        _, out_rst = sm.decide(parse_messages([{"role": "user", "content": msg_bad_nomark}]))
        self.assertEqual(out_rst["actions"][0]["type"], "click_text")
        self.assertEqual(out_rst["actions"][1], {"type": "wait", "seconds": 0.65, "reason": "等待确认按钮激活"})
        self.assertEqual(out_rst["actions"][2]["text"], "确认")

    def test_abandon_from_prepare_double_esc_when_shop_open(self) -> None:
        msg_open = (
            "## 整局已知事实\n奇遇伙伴:绷带猫\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 10,等级 3,经验 0/4,上场 1/3\n"
            "商店(刷新2金币):1号 那刻夏(1金币);2号 灵砂(1金币);3号(空);4号(空);5号(空)\n"
        )
        sm_open = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True))
        _, out_open = sm_open.decide(parse_messages([{"role": "user", "content": msg_open}]))
        self.assertTrue(sm_open.ctx.want_restart)
        self.assertEqual(len(out_open["actions"]), 3)
        self.assertEqual(out_open["actions"][0], {"type": "key", "key": "esc", "reason": "关闭商店"})
        self.assertEqual(out_open["actions"][1], {"type": "wait", "seconds": 0.4, "reason": "等待商店关闭"})
        self.assertEqual(out_open["actions"][2]["type"], "key")
        self.assertEqual(out_open["actions"][2]["key"], "esc")
        self.assertIn("打开中断菜单放弃并结算重开：", out_open["actions"][2]["reason"])

        msg_empty = (
            "## 整局已知事实\n奇遇伙伴:绷带猫\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 10,等级 3,经验 0/4,上场 1/3\n"
            "商店(刷新2金币):1号(空);2号(空);3号(空);4号(空);5号(空)\n"
        )
        sm_closed = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True))
        _, out_closed = sm_closed.decide(parse_messages([{"role": "user", "content": msg_empty}]))
        self.assertTrue(sm_closed.ctx.want_restart)
        self.assertEqual(len(out_closed["actions"]), 1)
        self.assertEqual(out_closed["actions"][0]["type"], "key")
        self.assertEqual(out_closed["actions"][0]["key"], "esc")

    def test_strategy_choice_refresh_merges_entries_and_excludes_noise(self) -> None:
        turn1 = (
            "## 条目说明\n"
            "- [投资策略] 公司军火更新•金:获得随机装备。\n"
            "- [投资策略] 价值投资•金:获得额外利息。\n"
            "- [投资策略] 榜样的力量•金:强化最高费角色。\n"
            "## 当前界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1=攻略;2=返回备战界面;3=图例;4=请选择投资策略;5=公司军火更新•金;6=价值投资•金;7=榜样的力量•金;8=续至本局游戏结束。;9=强度提高10%。;10=刷新次数1;11=刷新次数1;12=刷新次数1;13=确认\n"
        )
        turn2_other = (
            "## 执行结果\n- 点击「刷新次数1」\n\n"
            "## 现在的界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1=攻略;2=返回备战界面;3=图例;4=请选择投资策略;5=快速部署•金;6=价值投资•金;7=榜样的力量•金;8=续至本局游戏结束。;9=强度提高10%。;10=刷新次数0;11=刷新次数1;12=刷新次数1;13=确认\n\n"
            "## 新出现的条目\n"
            "- [投资策略] 快速部署•金:回合开始获得经验。\n"
        )
        v_other = parse_messages([
            {"role": "user", "content": turn1},
            {"role": "assistant", "content": ""},
            {"role": "tool", "content": turn2_other},
        ])
        self.assertEqual([c.title for c in v_other.choices], ["快速部署•金", "价值投资•金", "榜样的力量•金"])
        self.assertEqual([c.mark for c in v_other.choices], [5, 6, 7])
        self.assertEqual(
            {c.title: c.desc for c in v_other.choices},
            {
                "快速部署•金": "回合开始获得经验。",
                "价值投资•金": "获得额外利息。",
                "榜样的力量•金": "强化最高费角色。",
            },
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_first_strategy_miss=True))
        _, out_other = sm.decide(v_other)
        self.assertEqual(out_other["actions"][0]["type"], "click")
        self.assertEqual(out_other["actions"][0]["mark"], 11)
        self.assertFalse(sm.ctx.want_restart)

        # 刷新出采购专员•彩时，保留另外 2 张卡并立刻选中采购专员•彩确认
        turn2_hit = (
            "## 执行结果\n- 点击「刷新次数1」\n\n"
            "## 现在的界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1=攻略;2=返回备战界面;3=图例;4=请选择投资策略;5=快速部署•金;6=采购专员•彩;7=榜样的力量•金;8=续至本局游戏结束。;9=强度提高10%。;10=刷新次数0;11=刷新次数0;12=刷新次数1;13=确认\n\n"
            "## 新出现的条目\n"
            "- [投资策略] 采购专员•彩:每5次刷新必定出现高费角色。\n"
        )
        v_hit = parse_messages([
            {"role": "user", "content": turn1},
            {"role": "assistant", "content": ""},
            {"role": "tool", "content": turn2_other},
            {"role": "assistant", "content": ""},
            {"role": "tool", "content": turn2_hit},
        ])
        self.assertEqual([c.title for c in v_hit.choices], ["快速部署•金", "采购专员•彩", "榜样的力量•金"])
        self.assertEqual([c.mark for c in v_hit.choices], [5, 6, 7])
        self.assertEqual(v_hit.choices[1].desc, "每5次刷新必定出现高费角色。")
        _, out_hit = sm.decide(v_hit)
        self.assertFalse(sm.ctx.want_restart)
        self.assertEqual(out_hit["actions"][0]["mark"], 6)
        self.assertEqual(out_hit["actions"][1], {"type": "wait", "seconds": 0.35, "reason": "等待确认按钮激活"})
        self.assertEqual(out_hit["actions"][2]["text"], "确认")

        # 无条目说明兜底时也排除 刷新次数N / 句号碎片 / 请选择提示
        no_desc = (
            "## 当前界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1=攻略;2=返回备战界面;3=图例;4=请选择投资策略;5=公司军火更新•金;6=价值投资•金;7=榜样的力量•金;8=续至本局游戏结束。;9=强度提高10%。;10=刷新次数1;11=刷新次数1;12=刷新次数1;13=确认\n"
        )
        v_nod = parse_messages([{"role": "user", "content": no_desc}])
        self.assertEqual([c.title for c in v_nod.choices], ["公司军火更新•金", "价值投资•金", "榜样的力量•金"])

        # spotlight_choice 若 marks 不包含光环标题，仍回退到 latest_text 的条目说明
        sp_msg = (
            "## 条目说明\n"
            "- [主角光环] 社交达人:每刷新2次必出同羁绊。\n"
            "## 当前界面\n"
            "程序判断的界面类型:spotlight_choice\n"
            "## 截图标号\n"
            "1=返回备战界面;2=确认\n"
        )
        v_sp = parse_messages([{"role": "user", "content": sp_msg}])
        self.assertEqual([c.title for c in v_sp.choices], ["社交达人"])
        self.assertEqual(v_sp.choices[0].desc, "每刷新2次必出同羁绊。")

    def test_loop_inspect_guards_skip_reads_during_fast_start_and_abandon(self) -> None:
        try:
            from types import SimpleNamespace
            from cwagent.orchestrator import loop as loop_mod
        except ModuleNotFoundError as exc:
            self.skipTest(f"loop dependencies not installed: {exc}")

        prev = engine._MACHINE
        try:
            sm = engine.reset_machine(JadeFarmConfig(fast_start=True, auto_restart=True))
            sm.ctx.specialist_acquired = False
            sm.ctx.want_restart = False

            def make_runner(fmt: str, model: str):
                r = object.__new__(loop_mod.Runner)
                r.brain = SimpleNamespace(endpoint=lambda _role: SimpleNamespace(format=fmt, model=model))
                r._node = "1-1"
                r._details = {}
                r._aha_failed = None
                r._script_tries = 0
                r.portraits = object()
                r.equipment_reader = SimpleNamespace(script_names=set())
                r.ready_prepare = mock.Mock(return_value=None)
                return r

            jf = make_runner("jade_farm", "cw-jade-farm")
            frame = SimpleNamespace(image=None)

            # fast_start 未拿到采购专员时全部跳过
            with mock.patch.object(loop_mod, "read_panel", return_value=None) as m_panel, \
                 mock.patch.object(loop_mod, "bond_icon", return_value=(0.1, 0.2)) as m_bond, \
                 mock.patch.object(loop_mod.chimeras, "detail_open", return_value=False) as m_chim:
                self.assertIsNone(jf._peek_items(1, []))
                self.assertIsNone(jf._read_scripts(1, []))
                self.assertIsNone(jf._read_aha(1, frame, []))
                self.assertIsNone(jf._read_chimeras(1, []))
                self.assertIsNone(jf._identify_unknown(1, frame, []))
                m_panel.assert_not_called()
                m_bond.assert_not_called()
                m_chim.assert_not_called()
                jf.ready_prepare.assert_not_called()

            # 处于 REROLL_START 时全部跳过
            sm.ctx.phase = JadePhase.REROLL_START
            sm.ctx.want_restart = True
            with mock.patch.object(loop_mod, "read_panel", return_value=None) as m_panel, \
                 mock.patch.object(loop_mod, "bond_icon", return_value=(0.1, 0.2)) as m_bond, \
                 mock.patch.object(loop_mod.chimeras, "detail_open", return_value=False) as m_chim:
                self.assertIsNone(jf._peek_items(2, []))
                self.assertIsNone(jf._read_scripts(2, []))
                self.assertIsNone(jf._read_aha(2, frame, []))
                self.assertIsNone(jf._read_chimeras(2, []))
                self.assertIsNone(jf._identify_unknown(2, frame, []))
                m_panel.assert_not_called()
                m_bond.assert_not_called()
                m_chim.assert_not_called()
                jf.ready_prepare.assert_not_called()

            # 正常对局（非 jade_farm）不受影响，正常进入 read_panel
            normal = make_runner("openai", "gpt-4o")
            with mock.patch.object(loop_mod, "read_panel", return_value="open") as m_panel:
                self.assertIsNone(normal._peek_items(3, []))
                m_panel.assert_called_once()
        finally:
            engine._MACHINE = prev

    def test_parse_range_merged_marks_step24_25_26(self) -> None:
        # 20261226-152518_cw-jade-farm steps 24 -> 25 -> 26 回放：
        # 标号合并如 9~10=刷新次数0~1 或 10~12=刷新次数1 必须正确展开，避免漏刷免费刷新提前放弃
        step24 = (
            "## 条目说明\n"
            "- [投资策略] 黄金投资:获得金币。\n"
            "- [投资策略] 公司严选:强化千星商会。\n"
            "- [投资策略] 彩虹补给:获得随机装备。\n"
            "## 当前界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1=攻略;2=返回备战界面;3=图例;4=请选择投资策略;5=黄金投资;6=公司严选;7=彩虹补给;10~12=刷新次数1;13=确认\n"
        )
        step25 = (
            "## 执行结果\n- 点击「刷新次数1」\n\n"
            "## 现在的界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1=攻略;2=返回备战界面;3=图例;4=请选择投资策略;5=黄金投资;6=公司严选;7=奋斗协议;8=复50点小队生命值。;9~10=刷新次数0~1;11=刷新次数1;12=确认\n\n"
            "## 新出现的条目\n"
            "- [投资策略] 奋斗协议:回复50点小队生命值。\n"
        )
        step26 = (
            "## 执行结果\n- 点击「刷新次数1」\n\n"
            "## 现在的界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1=攻略;2=返回备战界面;3=图例;4=请选择投资策略;5=黄金投资;6=公司严选;7=打通上下游·彩;8=成提高4%。;9~10=刷新次数0~1;11=刷新次数0;12=确认\n\n"
            "## 新出现的条目\n"
            "- [投资策略] 打通上下游·彩:加成提高4%。\n"
        )

        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_first_strategy_miss=True))

        msgs_24 = [{"role": "user", "content": step24}]
        v24 = parse_messages(msgs_24)
        self.assertEqual(v24.marks[10], "刷新次数1")
        self.assertEqual(v24.marks[11], "刷新次数1")
        self.assertEqual(v24.marks[12], "刷新次数1")
        self.assertEqual(v24.strategy_refresh_marks, [10, 11, 12])
        _, out24 = sm.decide(v24)
        self.assertEqual(out24["actions"][0]["type"], "click")
        self.assertEqual(out24["actions"][0]["mark"], 10)
        self.assertFalse(sm.ctx.want_restart)

        msgs_25 = msgs_24 + [{"role": "assistant", "content": ""}, {"role": "tool", "content": step25}]
        v25 = parse_messages(msgs_25)
        self.assertEqual(v25.marks[9], "刷新次数0")
        self.assertEqual(v25.marks[10], "刷新次数1")
        self.assertEqual(v25.marks[11], "刷新次数1")
        self.assertEqual(v25.strategy_refresh_marks, [10, 11])
        _, out25 = sm.decide(v25)
        self.assertEqual(out25["actions"][0]["type"], "click")
        self.assertIn(out25["actions"][0]["mark"], (10, 11))
        self.assertFalse(sm.ctx.want_restart)

        msgs_26 = msgs_25 + [{"role": "assistant", "content": ""}, {"role": "tool", "content": step26}]
        v26 = parse_messages(msgs_26)
        self.assertEqual(v26.marks[9], "刷新次数0")
        self.assertEqual(v26.marks[10], "刷新次数1")
        self.assertEqual(v26.marks[11], "刷新次数0")
        self.assertEqual(v26.strategy_refresh_marks, [10])
        _, out26 = sm.decide(v26)
        self.assertEqual(out26["actions"][0]["type"], "click")
        self.assertEqual(out26["actions"][0]["mark"], 10)
        self.assertFalse(sm.ctx.want_restart)

        # 边界情况：前缀带冒号/空格、逆序/跨度过大/不匹配范围均安全处理
        edge_msg = (
            "## 当前界面\n"
            "程序判断的界面类型:strategy_choice\n"
            "## 截图标号\n"
            "1~2=刷新次数:0~1;3~4=刷新次数 0~1;5~6=试用;7~6=逆序;8~9=刷新次数1~0;10~11=刷新次数0~5;12~40=超长;13~abc=非法\n"
        )
        v_edge = parse_messages([{"role": "user", "content": edge_msg}])
        self.assertEqual(v_edge.marks[1], "刷新次数:0")
        self.assertEqual(v_edge.marks[2], "刷新次数:1")
        self.assertEqual(v_edge.marks[3], "刷新次数 0")
        self.assertEqual(v_edge.marks[4], "刷新次数 1")
        self.assertEqual(v_edge.marks[5], "试用")
        self.assertEqual(v_edge.marks[6], "试用")
        self.assertNotIn(7, v_edge.marks)
        self.assertNotIn(8, v_edge.marks)
        self.assertNotIn(10, v_edge.marks)
        self.assertNotIn(12, v_edge.marks)
        self.assertNotIn(13, v_edge.marks)
        self.assertEqual(v_edge.strategy_refresh_marks, [2, 4])

    def test_environment_choice_digit_dropped_refresh_mark(self) -> None:
        # 20261226-160548 step 9 回放：顶部提示写「还能刷新 1 次」，但标号 OCR 漏掉数字变成 `13=剩余次数：`
        msg_dropped = (
            "## 条目说明(和当前局面相关的官方描述)\n"
            "- [投资环境] 提前登场:主角光环选择环节提前至1-6和2-4节点。\n"
            "- [投资环境] 长线利好:花费金币进行30次刷新后，获得20金币。\n"
            "- [投资环境] 三星佩佩:获得一个穿戴三个随机星徽的佩佩。\n"
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "刷新:还能刷新 1 次,不花金币。\n"
            "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
            "## 截图标号\n1=图例;2=投资环境;3=攻略;4=提前登场;5=长线利好;6=三星佩佩;13=剩余次数：;14=确认\n"
        )
        view_dropped = parse_messages([{"role": "user", "content": msg_dropped}])
        self.assertEqual(view_dropped.portal_refresh_left, 1)
        sm = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=True, require_preferred_portal=True, preferred_portals=("彩虹时代",))
        )
        _, ta = sm.decide(view_dropped)
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertEqual(ta["actions"][0]["mark"], 13)
        self.assertFalse(sm.ctx.want_restart)

        # 冒号后的数字为 0 时绝不能匹配为刷新按钮，必须走重开流程
        msg_zero = msg_dropped.replace("13=剩余次数：", "13=剩余次数：0")
        view_zero = parse_messages([{"role": "user", "content": msg_zero}])
        self.assertEqual(view_zero.portal_refresh_left, 0)
        sm_zero = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=True, require_preferred_portal=True, preferred_portals=("彩虹时代",))
        )
        _, ta_zero = sm_zero.decide(view_zero)
        self.assertTrue(sm_zero.ctx.want_restart)
        self.assertEqual(ta_zero["actions"][0]["mark"], 4)

    def test_loop_skips_shop_open_and_macros_when_jade_farm_wants_abandon(self) -> None:
        try:
            from types import SimpleNamespace
            from cwagent.orchestrator import loop as loop_mod
        except ModuleNotFoundError as exc:
            self.skipTest(f"loop dependencies not installed: {exc}")

        class _ReachedOpening(Exception):
            pass

        prev = engine._MACHINE
        try:
            sm = engine.reset_machine(JadeFarmConfig(fast_start=True, auto_restart=True))
            sm.ctx.specialist_acquired = True
            sm.ctx.want_restart = True

            r = object.__new__(loop_mod.Runner)
            r.brain = SimpleNamespace(
                endpoint=lambda _role: SimpleNamespace(format="jade_farm", model="cw-jade-farm"),
                opening=mock.Mock(side_effect=_ReachedOpening()),
            )
            r._node = "1-1"
            r._surveyed = None
            r._companion_done = False
            r._crystal_full = None
            r._crystal_fails = {}
            r._spotlight_opened = set()
            r._details = {}
            r._aha_failed = None
            r._script_tries = 0
            r._opens = {}
            r._prep_settled = None
            r._handoff = ""
            r._bounces = 0
            r._ids = iter(range(1, 10))
            r._paused = lambda: False
            r._flush_battle = lambda: None
            r._key = lambda screen, _sig: screen
            r.episode = None
            r.prepare_turns = 5
            r.ledger = SimpleNamespace(node_kinds={}, stable_len=lambda: 0, kinds_near=lambda _node: set())
            r.portraits = None
            r.equipment_reader = None
            r.ready_prepare = mock.Mock(return_value=None)
            r.prepare = SimpleNamespace(
                shop_now=mock.Mock(return_value=False),
                set_shop=mock.Mock(return_value=[]),
                frame=None,
                shop=False,
            )
            r._grab = mock.Mock(return_value=SimpleNamespace(image=None))
            r.ocr = mock.Mock(return_value=[])
            r.screen_of = mock.Mock(return_value="prepare")
            r._on_shop_closed = mock.Mock()
            r._shop_waits = {}
            r._await_camera = mock.Mock(return_value=None)
            r._set_vision = mock.Mock()
            r._role_tiers = mock.Mock(return_value=({}, {}))
            r._hints = mock.Mock(return_value=("", {}))
            r.log = mock.Mock()
            r.trace = SimpleNamespace(shot=mock.Mock(), write=mock.Mock())

            # macros 在 want_restart=True 时直接返回 None，不调用 ready_prepare
            self.assertIsNone(r.macros(None, [], "1-1"))
            r.ready_prepare.assert_not_called()

            # decide 在 want_restart=True 且商店未开时跳过 _grab / set_shop，直接交给模型按 Esc 放弃
            frame = SimpleNamespace(image=None)
            with mock.patch.object(loop_mod, "read_panel", return_value=None), \
                 mock.patch.object(loop_mod, "shop_state", return_value=False), \
                 mock.patch.object(loop_mod, "prep_banner", return_value=False), \
                 mock.patch.object(loop_mod, "role_of", return_value="prepare"):
                with self.assertRaises(_ReachedOpening):
                    r.decide(1, frame, [], "prepare", {}, set())
            r._grab.assert_not_called()
            r.prepare.set_shop.assert_not_called()
            r.brain.opening.assert_called_once()

            # want_restart=False 时仍照常尝试自动开商店
            sm.ctx.specialist_acquired = False
            sm.ctx.want_restart = False
            r.episode = None
            r._crystal_fails = {"1-1": loop_mod.CRYSTAL_TRIES}
            r.brain.opening.reset_mock()
            with mock.patch.object(loop_mod, "read_panel", return_value=None), \
                 mock.patch.object(loop_mod, "shop_state", return_value=False), \
                 mock.patch.object(loop_mod, "prep_banner", return_value=False), \
                 mock.patch.object(loop_mod, "role_of", return_value="prepare"):
                with self.assertRaises(_ReachedOpening):
                    r.decide(2, frame, [], "prepare", {}, set())
            r._grab.assert_called_once()
            r.prepare.set_shop.assert_called_once()
            r.brain.opening.assert_called_once()
        finally:
            engine._MACHINE = prev

    def test_auto_deploy_skips_duplicate_same_name_units(self) -> None:
        # 20261226-163039 step 14-15 回放：备战席有两张「忘归人」，不能重复上阵触发「无法上阵同名角色」
        # Case A (step 14): 场上空，备战席 [1: 椒丘(前台), 2: 忘归人(前后台), 3: 忘归人(前后台), 4: 黑天鹅(后台)]，上场 0/3
        msg_step14 = (
            "## 整局已知事实\n- 投资环境 彩虹时代:这局的投资策略均为棱彩品质。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 0,等级 3,经验 0/4,上场 0/3\n"
            "- 前台:1号(空);2号(空);3号(空);4号(空)\n"
            "- 后台:1号(空);2号(空);3号(空);4号(空)\n"
            "- 备战席:1号 椒丘 1星(1费、前台);2号 忘归人 1星(1费、前后台);3号 忘归人 1星(1费、前后台);4号 黑天鹅 1星(1费、后台)\n"
            "商店(刷新2金币):1号(空);2号(空);3号(空);4号(空);5号(空)\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False, enable_g1_combat=False))
        v14 = parse_messages([{"role": "user", "content": msg_step14}])
        _, out14 = sm.decide(v14)
        acts14 = out14["actions"]
        self.assertEqual(len(acts14), 3)
        self.assertTrue(all(a["type"] == "move" for a in acts14))
        by_idx = {u.index: u.name for u in v14.bench_units()}
        deployed_names = [by_idx[a["index"]] for a in acts14]
        self.assertEqual(len(deployed_names), len(set(deployed_names)))
        self.assertEqual(set(deployed_names), {"椒丘", "忘归人", "黑天鹅"})
        self.assertEqual(acts14[0]["to_zone"], "front")
        self.assertEqual(acts14[0]["index"], 1)  # 椒丘(前台)先上前台
        black_swan_act = next(a for a in acts14 if by_idx[a["index"]] == "黑天鹅")
        self.assertEqual(black_swan_act["to_zone"], "back")

        # Case B (step 15): 前台已有 [椒丘, 忘归人]，备战席 [3: 忘归人, 4: 黑天鹅]，上场 2/3 -> 必须上黑天鹅到 back[1]
        msg_step15 = (
            "## 整局已知事实\n- 投资环境 彩虹时代:这局的投资策略均为棱彩品质。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 0,等级 3,经验 0/4,上场 2/3\n"
            "- 前台:1号 椒丘 1星(1费、前台);2号 忘归人 1星(1费、前后台);3号(空);4号(空)\n"
            "- 后台:1号(空);2号(空);3号(空);4号(空)\n"
            "- 备战席:1号(空);2号(空);3号 忘归人 1星(1费、前后台);4号 黑天鹅 1星(1费、后台)\n"
            "商店(刷新2金币):1号(空);2号(空);3号(空);4号(空);5号(空)\n"
        )
        v15 = parse_messages([{"role": "user", "content": msg_step15}])
        _, out15 = sm.decide(v15)
        acts15 = out15["actions"]
        self.assertEqual(len(acts15), 1)
        self.assertEqual(acts15[0]["type"], "move")
        self.assertEqual(acts15[0]["index"], 4)  # 黑天鹅，绝不是 bench[3] 忘归人
        self.assertEqual(acts15[0]["to_zone"], "back")
        self.assertEqual(acts15[0]["to_index"], 1)

        # Case C: 场上已无空余不同名角色时，不再重复尝试上阵同名备战卡
        msg_dup_only = (
            "## 整局已知事实\n- 投资环境 彩虹时代:这局的投资策略均为棱彩品质。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-1,小队生命 100,金币 0,等级 3,经验 0/4,上场 2/3\n"
            "- 前台:1号 椒丘 1星(1费、前台);2号 忘归人 1星(1费、前后台);3号(空);4号(空)\n"
            "- 后台:1号(空);2号(空);3号(空);4号(空)\n"
            "- 备战席:3号 忘归人 1星(1费、前后台)\n"
            "商店(刷新2金币):1号(空);2号(空);3号(空);4号(空);5号(空)\n"
        )
        _, out_dup = sm.decide(parse_messages([{"role": "user", "content": msg_dup_only}]))
        self.assertEqual(out_dup["actions"][0]["type"], "ready")

    def test_default_portals_accept_spotlight_and_economy_and_prefer_spotlight_shop(self) -> None:
        sm = JadeFarmStateMachine()
        for portal in ("光环采购", "提前登场", "千星商会概念股", "长线利好"):
            msg = (
                "## 当前界面\n程序判断的界面类型:environment_choice\n"
                f"## 条目说明\n- [投资环境] {portal}:说明\n- [投资环境] 劳务派遣合同:星徽\n"
                f"## 截图标号\n1=图例;4={portal};5=劳务派遣合同;6=确认\n"
            )
            _, out = sm.decide(parse_messages([{"role": "user", "content": msg}]))
            self.assertFalse(sm.ctx.want_restart, f"{portal} should be accepted by default")
            self.assertEqual(out["actions"][0]["mark"], 4)

        # 同时出现「光环采购」与「长线利好」时优先选「光环采购」
        msg_cmp = (
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "## 条目说明\n- [投资环境] 长线利好:刷新30次得20金币\n- [投资环境] 光环采购:光环1金币\n"
            "## 截图标号\n1=图例;4=长线利好;5=光环采购;6=确认\n"
        )
        _, out_cmp = sm.decide(parse_messages([{"role": "user", "content": msg_cmp}]))
        self.assertEqual(out_cmp["actions"][0]["mark"], 5)

        # OCR 间隔符差异（银·金·彩 vs 银•金•彩）也正常识别接受
        msg_dot = (
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "## 条目说明\n- [投资环境] 银·金·彩:品质\n- [投资环境] 劳务派遣合同:星徽\n"
            "## 截图标号\n1=图例;4=银·金·彩;5=劳务派遣合同;6=确认\n"
        )
        _, out_dot = sm.decide(parse_messages([{"role": "user", "content": msg_dot}]))
        self.assertFalse(sm.ctx.want_restart)
        self.assertEqual(out_dot["actions"][0]["mark"], 4)

    def test_strategy_choice_default_uses_free_refreshes_then_picks_best_without_restart(self) -> None:
        sm = JadeFarmStateMachine()  # 默认 restart_on_first_strategy_miss=False
        base = (
            "## 当前界面\n程序判断的界面类型:strategy_choice\n"
            "## 条目说明\n"
            "- [投资策略] 伟大征服:击败精英后获得金币。\n"
            "- [投资策略] 焦点聚焦:主角光环刷新额外获得收益。\n"
            "- [投资策略] 普通战力:攻击力提高10%。\n"
        )
        # 仍有免费刷新时先刷掉卡片找采购专员
        msg_rf = base + "## 截图标号\n1=图例;4=伟大征服;5=焦点聚焦;6=普通战力;10=刷新次数1;11=刷新次数0;12=刷新次数0;13=确认\n"
        _, out_rf = sm.decide(parse_messages([{"role": "user", "content": msg_rf}]))
        self.assertEqual(out_rf["actions"], [{"type": "click", "mark": 10, "reason": out_rf["actions"][0]["reason"]}])
        self.assertFalse(sm.ctx.want_restart)

        # 免费刷新耗尽仍无采购专员：默认不重开，选中最高分（含「主角光环」+「刷新」加权的焦点聚焦）
        msg_done = base + "## 截图标号\n1=图例;4=伟大征服;5=焦点聚焦;6=普通战力;10=刷新次数0;11=刷新次数0;12=刷新次数0;13=确认\n"
        _, out_done = sm.decide(parse_messages([{"role": "user", "content": msg_done}]))
        self.assertFalse(sm.ctx.want_restart)
        self.assertEqual(out_done["actions"][0]["mark"], 5)
        self.assertEqual(out_done["actions"][1], {"type": "wait", "seconds": 0.35, "reason": "等待确认按钮激活"})
        self.assertEqual(out_done["actions"][2]["text"], "确认")

    def test_spotlight_choice_under_spotlight_shop_allows_more_than_16_rerolls(self) -> None:
        msg_sp = (
            "## 整局已知事实\n- 投资环境 光环采购:主角光环刷新只需1金币。\n"
            "## 当前界面\n程序判断的界面类型:spotlight_choice\n"
            "节点 1-9,小队生命 90,金币 10,等级 5,经验 0/20,上场 2/5\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "1. 猛攻: 伤害提高。\n"
            "2. 坚韧: 护盾提高。\n"
        )
        sm = JadeFarmStateMachine()
        self.assertEqual(sm.cfg.max_spotlight_rerolls_plane1, 50)
        view = parse_messages([{"role": "user", "content": msg_sp}])
        for i in range(1, 51):
            _, out = sm.decide(view)
            self.assertEqual(out["actions"][0]["type"], "click", f"reroll {i} should proceed")
            self.assertFalse(sm.ctx.want_restart)
        # 第 51 次才耗尽上限并触发重开
        _, out_over = sm.decide(view)
        self.assertTrue(sm.ctx.want_restart)
        self.assertAlmostEqual(out_over["actions"][0]["x"], 0.922)

        # 光环采购下即使显式配置更低上限，也自动提升至至少 50 次
        sm_low_cap = JadeFarmStateMachine(JadeFarmConfig(max_spotlight_rerolls_plane1=10))
        for i in range(1, 51):
            _, out = sm_low_cap.decide(view)
            self.assertEqual(out["actions"][0]["type"], "click", f"low-cap reroll {i} should proceed")
            self.assertFalse(sm_low_cap.ctx.want_restart)
        _, out_low_over = sm_low_cap.decide(view)
        self.assertTrue(sm_low_cap.ctx.want_restart)
        self.assertAlmostEqual(out_low_over["actions"][0]["x"], 0.922)

        # 金币不足以支付刷新费用时（gold < rf_cost）提前干净停止并触发重开
        view_no_gold = parse_messages([{"role": "user", "content": msg_sp.replace("金币 10,", "金币 0,")}])
        sm_no_gold = JadeFarmStateMachine()
        _, out_no_gold = sm_no_gold.decide(view_no_gold)
        self.assertTrue(sm_no_gold.ctx.want_restart)
        self.assertEqual(sm_no_gold.ctx.spotlight_rerolls_used, 0)
        self.assertAlmostEqual(out_no_gold["actions"][0]["x"], 0.922)

    def test_transition_active_refresh_at_1_4_with_portal_reserve(self) -> None:
        # 1-4 金币 19 先买经验，金币 14 留钱（不再 1-4 连刷商店）
        msg_norm = (
            "## 整局已知事实\n- 投资环境 长线利好:刷新30次得20金币。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-4,小队生命 85,金币 14,等级 4,经验 0/6,上场 4/4\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n- 备战席:1号(空)\n"
            "商店(刷新2金币):1号 白露(1金币);2号(空)\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(enable_g1_combat=False))
        _, out_norm = sm.decide(parse_messages([{"role": "user", "content": msg_norm}]))
        self.assertEqual(sm.ctx.phase, JadePhase.TRANSITION)
        self.assertEqual(out_norm["actions"][0]["type"], "ready")
        _, out_exp = sm.decide(parse_messages([{"role": "user", "content": msg_norm.replace("金币 14,", "金币 19,")}]))
        self.assertEqual(out_exp["actions"][0]["type"], "buy_exp")

        # 1-7 达 6 级后按 1-9 光环目标 60 金反推保留 40 金：金币 48 刷，金币 40 停
        msg_17 = msg_norm.replace("节点 1-4,", "节点 1-7,").replace("等级 4,", "等级 6,").replace("金币 14,", "金币 48,")
        _, out_17 = sm.decide(parse_messages([{"role": "user", "content": msg_17}]))
        self.assertEqual(out_17["actions"][0]["type"], "refresh")
        _, out_17_low = sm.decide(parse_messages([{"role": "user", "content": msg_17.replace("金币 48,", "金币 40,")}]))
        self.assertEqual(out_17_low["actions"][0]["type"], "ready")

        # 光环采购目标减半（1-7 保留 10 金）：金币 12 刷，金币 10 停
        msg_shop = msg_17.replace("长线利好:刷新30次得20金币。", "光环采购:刷新只需1金币。").replace("金币 48,", "金币 12,")
        _, out_shop = sm.decide(parse_messages([{"role": "user", "content": msg_shop}]))
        self.assertEqual(out_shop["actions"][0]["type"], "refresh")
        _, out_shop_low = sm.decide(parse_messages([{"role": "user", "content": msg_shop.replace("金币 12,", "金币 10,")}]))
        self.assertEqual(out_shop_low["actions"][0]["type"], "ready")

    def test_social_without_specialist_farms_and_protects_astropolis(self) -> None:
        base_facts = (
            "## 整局已知事实\n"
            "- 投资环境 光环采购:主角光环刷新只需1金币。\n"
            "- 主角光环 社交达人 → 知更鸟•晴歌(1-9 选择):每2次刷新必出同羁绊。\n"
        )
        # 1) 买千星成员（含已有水鸟追 3 星）且不买同谐鸟，不误买无采购专员的 5 费白厄
        msg_buy = base_facts + (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 2-1,小队生命 80,金币 30,等级 5,经验 0/20,上场 5/5\n"
            "- 前台:1号 那刻夏 2星(1费、前台);2号 托帕&账账 1星(1费、前后台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号 真珠 1星(1费、后台);2号 飞霄 1星(3费、前台)\n"
            "商店(刷新2金币):1号 爻光(3金币);2号 知更鸟•晴歌(2金币);3号 知更鸟(2金币);4号 白厄(5金币);5号 托帕&账账(1金币)\n"
        )
        sm = JadeFarmStateMachine()
        v_buy = parse_messages([{"role": "user", "content": msg_buy}])
        _, out_buy = sm.decide(v_buy)
        self.assertEqual(sm.ctx.phase, JadePhase.SURVIVE_FOR_5_COST)
        self.assertFalse(sm.ctx.specialist_acquired)
        self.assertTrue(sm.ctx.social_acquired)
        self.assertEqual([a["slot"] for a in out_buy["actions"]], [2, 1, 5])

        # 2) 备战席只卖非千星(2号 飞霄)，保护千星成员(1号 真珠)
        msg_sell = msg_buy.replace(
            "商店(刷新2金币):1号 爻光(3金币);2号 知更鸟•晴歌(2金币);3号 知更鸟(2金币);4号 白厄(5金币);5号 托帕&账账(1金币)",
            "商店(刷新2金币):1号 白露(1金币)",
        )
        _, out_sell = sm.decide(parse_messages([{"role": "user", "content": msg_sell}]))
        self.assertEqual([a["index"] for a in out_sell["actions"] if a["type"] == "sell"], [2])

        # 3) 清完杂卡后在 5 级先买经验升 6；到 6 级后主动刷新触发社交光环
        msg_exp = msg_sell.replace(";2号 飞霄 1星(3费、前台)", "")
        _, out_exp = sm.decide(parse_messages([{"role": "user", "content": msg_exp}]))
        self.assertEqual(out_exp["actions"][0]["type"], "buy_exp")

        msg_roll = msg_exp.replace("等级 5,", "等级 6,")
        _, out_roll = sm.decide(parse_messages([{"role": "user", "content": msg_roll}]))
        self.assertEqual(out_roll["actions"][0]["type"], "refresh")

        # 4) 水鸟掉到备战席时自动与场上非千星低星卡换位上场
        msg_wb_bench = base_facts + (
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 2-1,小队生命 80,金币 30,等级 6,经验 0/30,上场 2/2\n"
            "- 前台:1号 飞霄 1星(3费、前台)\n"
            "- 后台:1号 真珠 1星(1费、后台)\n"
            "- 备战席:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "商店(刷新2金币):1号 白露(1金币)\n"
        )
        _, out_swap = sm.decide(parse_messages([{"role": "user", "content": msg_wb_bench}]))
        self.assertEqual(out_swap["actions"][0]["type"], "move")
        self.assertEqual(out_swap["actions"][0]["index"], 1)
        self.assertEqual(out_swap["actions"][0]["to_zone"], "front")
        self.assertEqual(out_swap["actions"][0]["to_index"], 1)

        # 5) 一旦拿到采购专员 + 5 费锚点，无缝升级到 ROLL_JADE_3STAR
        msg_upgrade = (
            base_facts
            + "- 投资策略 采购专员•金(2-3 拿到):每7次刷新。\n"
            + "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 2-3,小队生命 80,金币 30,等级 6,经验 0/30,上场 2/6\n"
            "- 前台:1号 白厄 1星(5费、前后台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号(空);2号(空)\n"
            "商店(刷新2金币):1号 白露(1金币)\n"
        )
        sm.decide(parse_messages([{"role": "user", "content": msg_upgrade}]))
        self.assertTrue(sm.ctx.specialist_acquired)
        self.assertEqual(sm.ctx.specialist_period, 7)
        self.assertEqual(sm.ctx.phase, JadePhase.ROLL_JADE_3STAR)

    def test_plan_sell_protects_astropolis_bench_before_social_spotlight(self) -> None:
        # 20261226-164259 1-3 回放：刚买了真珠/托帕&账账，水鸟上场满人口后不能把它们当无用卡卖掉
        msg = (
            "## 整局已知事实\n"
            "- 投资环境 光环采购:主角光环刷新只需1金币。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-3,小队生命 90,金币 12,等级 4,经验 0/6,上场 4/4\n"
            "- 前台:1号 那刻夏 1星(1费、前台);2号 飞霄 1星(3费、前台);3号 丹恒 1星(1费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号 真珠 1星(1费、后台);2号 托帕&账账 1星(1费、前后台);3号 云璃 1星(1费、前台)\n"
            "商店(刷新2金币):1号 白露(1金币);2号(空)\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(enable_g1_combat=False))
        view = parse_messages([{"role": "user", "content": msg}])
        self.assertEqual(sm._update_phase(view), JadePhase.TRANSITION)
        self.assertFalse(sm.ctx.social_acquired)
        sells = sm._plan_sell_useless_bench(view, JadePhase.TRANSITION)
        self.assertEqual([a["index"] for a in sells], [3])
        self.assertIn("云璃", sells[0]["reason"])

        # 只剩真珠与托帕&账账且备战席 < 7 时：不出卖千星成员
        msg_astro_only = msg.replace(";3号 云璃 1星(1费、前台)", "")
        view_astro_only = parse_messages([{"role": "user", "content": msg_astro_only}])
        self.assertEqual(sm._plan_sell_useless_bench(view_astro_only, JadePhase.TRANSITION), [])

        # REROLL_START 阶段不额外保护千星成员（但正常流程里该阶段也不会买）
        sells_reroll = sm._plan_sell_useless_bench(view_astro_only, JadePhase.REROLL_START)
        self.assertEqual(len(sells_reroll), 2)

        # 备战席 >= 7 且尚未拿到社交光环时允许出售腾格
        msg_packed = msg.replace(
            "- 备战席:1号 真珠 1星(1费、后台);2号 托帕&账账 1星(1费、前后台);3号 云璃 1星(1费、前台)",
            "- 备战席:1号 真珠 1星(1费、后台);2号 托帕&账账 1星(1费、前后台);"
            "3号 那刻夏 1星(1费、前台);4号 那刻夏 1星(1费、前台);5号 那刻夏 1星(1费、前台);"
            "6号 那刻夏 1星(1费、前台);7号 那刻夏 1星(1费、前台)",
        )
        view_packed = parse_messages([{"role": "user", "content": msg_packed}])
        sells_packed = sm._plan_sell_useless_bench(view_packed, JadePhase.TRANSITION)
        self.assertEqual({a["index"] for a in sells_packed}, {1, 2})

    def test_spotlight_choice_step58_compact_lineup_marks_and_refresh_budget(self) -> None:
        # 20261226-164259 step 58 实机回放：90 金币 + 知更鸟•晴歌在 back[2] + 1刷新还剩8次
        step58_prompt = (
            "## 当前界面\n"
            "程序判断的界面类型:spotlight_choice\n"
            "## 最近确认的局面数字(非本界面实时读数)\n"
            "节点 1-9,小队生命 最后确认 7(1-9 备战;当前未读到),金币 最后确认 90(1-9 备战;当前未读到),等级 5,经验 4/20,上场 5/5\n"
            "阵容:前台 万敌、忘归人、那刻夏;后台 娜塔莎、知更鸟•晴歌\n"
            "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
            "\n"
            "## 截图标号\n"
            "1=返回备战界面;2=选择一个角色获得主角光环;3=1刷新还剩8次;4=连携追击;5=纳米改件;"
            "6=特殊羁绊追击;7=装备;8=行动后有15%概率使行动;9=提前100%。;10=适配角色;11=刷新;12=刷新;"
            "13=尚未选择主角角色和光环;14=角色详情;15=确认;16=持有;17=90;"
            "18~21=光环界面前台1~4;22~27=光环界面后台1~6;28=主角空位\n"
        )
        v58 = parse_messages([{"role": "user", "content": step58_prompt}])
        self.assertEqual(v58.gold, 90)
        self.assertEqual(v58.spotlight_refresh_left, 8)
        self.assertEqual(v58.spotlight_refresh_cost, 1)
        self.assertEqual([u.name for u in v58.front], ["万敌", "忘归人", "那刻夏"])
        self.assertEqual([u.name for u in v58.back], ["娜塔莎", "知更鸟•晴歌"])
        self.assertEqual(v58.back[1].index, 2)
        self.assertIn("知更鸟•晴歌", [u.name for u in v58.board_units()])
        self.assertEqual([c.title for c in v58.choices], ["连携追击", "纳米改件"])
        self.assertEqual([c.mark for c in v58.choices], [4, 5])

        # 首轮未出社交光环 → 使用刷新按钮标号 11，绝不误判缺少水鸟而重开
        sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_spotlight_miss=True))
        _, out1 = sm.decide(v58)
        self.assertFalse(sm.ctx.want_restart)
        self.assertEqual(out1["actions"][0]["type"], "click")
        self.assertEqual(out1["actions"][0]["mark"], 11)

        # 第二次刷新交替使用右侧刷新按钮标号 12
        _, out1b = sm.decide(v58)
        self.assertFalse(sm.ctx.want_restart)
        self.assertEqual(out1b["actions"][0]["type"], "click")
        self.assertEqual(out1b["actions"][0]["mark"], 12)

        # 右侧卡（mark 5）刷出社交达人 → 点 mark 5、拖 back[2] (0.422, 0.700) -> (0.500, 0.407)、wait 0.35、点确认
        social_prompt = step58_prompt.replace("5=纳米改件;", "5=社交达人;")
        v_social = parse_messages([{"role": "user", "content": social_prompt}])
        sm_pick = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_spotlight_miss=True))
        _, out_pick = sm_pick.decide(v_social)
        acts = out_pick["actions"]
        self.assertEqual([a["type"] for a in acts], ["click", "drag", "wait", "click"])
        self.assertEqual(acts[0]["mark"], 5)
        self.assertAlmostEqual(acts[1]["x"], 0.422)
        self.assertAlmostEqual(acts[1]["y"], 0.700)
        self.assertAlmostEqual(acts[1]["x2"], 0.500)
        self.assertAlmostEqual(acts[1]["y2"], 0.407)
        self.assertAlmostEqual(acts[2]["seconds"], 0.35)
        self.assertAlmostEqual(acts[3]["x"], 0.504)
        self.assertAlmostEqual(acts[3]["y"], 0.882)
        self.assertFalse(sm_pick.ctx.social_acquired)
        self.assertTrue(sm_pick.ctx.pending_social_pick)

        # 刷新次数为 0 且无社交光环 → 立即标记重开并返回备战界面
        exhausted_prompt = step58_prompt.replace("3=1刷新还剩8次;", "3=1刷新还剩0次;")
        v_ex = parse_messages([{"role": "user", "content": exhausted_prompt}])
        self.assertEqual(v_ex.spotlight_refresh_left, 0)
        sm_ex = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_spotlight_miss=True))
        _, out_ex = sm_ex.decide(v_ex)
        self.assertTrue(sm_ex.ctx.want_restart)
        self.assertEqual(out_ex["actions"][0]["type"], "click")
        self.assertAlmostEqual(out_ex["actions"][0]["x"], 0.922)
        self.assertAlmostEqual(out_ex["actions"][0]["y"], 0.060)

        # 同块内同时出现详细前台/后台与紧凑阵容行时，优先详细行（保留星级/费用/坐标）
        detailed_prompt = step58_prompt + (
            "- 前台:1号 万敌 2星(1费、前台) (0.410,0.451)\n"
            "- 后台:1号 娜塔莎 1星(1费、后台) (0.322,0.638);2号 知更鸟•晴歌 2星(2费、前后台) (0.380,0.638)\n"
        )
        v_det = parse_messages([{"role": "user", "content": detailed_prompt}])
        self.assertEqual(len(v_det.front), 1)
        self.assertEqual(v_det.front[0].stars, 2)
        self.assertEqual(v_det.back[1].stars, 2)

    def test_spotlight_choice_step83_live_gold_cost_and_screen_streak(self) -> None:
        # 20261226-171714 step 83 实机回放：旧 HUD 写 102，实时标号「持有/94」，后续刷新费用2，无刷新还剩计数
        step83_prompt = (
            "## 整局已知事实\n"
            "- 投资环境 光环采购:主角光环刷新只需1金币。\n"
            "## 当前界面\n"
            "程序判断的界面类型:spotlight_choice\n"
            "## 最近确认的局面数字(非本界面实时读数)\n"
            "节点 1-9,小队生命 最后确认 60(1-9 备战;当前未读到),金币 最后确认 102(1-9 备战;当前未读到),等级 5,经验 4/20,上场 5/5\n"
            "阵容:前台 万敌、忘归人、那刻夏;后台 知更鸟•晴歌、娜塔莎\n"
            "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
            "\n"
            "## 截图标号\n"
            "1=返回备战界面;2=选择一个角色获得主角光环;3=咖;4=后续刷新费用2;5=心灵激励师;6=涡轮增压;"
            "7=速度辅助;8=速度输出;9=台强度提高6%。;10=层。;11=敌人难度+3;12=适配角色;13=适配角色;"
            "14=刷新;15=×;16=2;17=刷新;18=尚未选择主角角色和光环;19=角色详情;20=确认;21=持有;22=94;"
            "23~26=光环界面前台1~4;27~32=光环界面后台1~6;33=主角空位\n"
        )
        v83 = parse_messages([{"role": "user", "content": step83_prompt}])
        self.assertEqual(v83.gold, 94)
        self.assertEqual(v83.spotlight_refresh_cost, 2)
        self.assertIsNone(v83.spotlight_refresh_left)
        self.assertEqual([c.title for c in v83.choices], ["心灵激励师", "涡轮增压"])

        # 无费用数字前缀的「刷新还剩N次」默认费用为 1
        prompt_default_cost = step83_prompt.replace("4=后续刷新费用2;", "4=刷新还剩5次;")
        v_def = parse_messages([{"role": "user", "content": prompt_default_cost}])
        self.assertEqual(v_def.spotlight_refresh_left, 5)
        self.assertEqual(v_def.spotlight_refresh_cost, 1)

        # 连续 10 次真实刷新（金币/卡牌/次数推进）绝不误触发 max_screen_streak=8 熔断
        sm_ok = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, max_screen_streak=8))
        for step in range(10):
            if step < 8:
                gold = 102 - step
                cost_lbl = f"1刷新还剩{8 - step}次"
            else:
                gold = 94 - (step - 8) * 2
                cost_lbl = "后续刷新费用2"
            p = (
                step83_prompt
                .replace("4=后续刷新费用2;", f"4={cost_lbl};")
                .replace("5=心灵激励师;6=涡轮增压;", f"5=测试光环A{step};6=测试光环B{step};")
                .replace("21=持有;22=94;", f"21=持有;22={gold};")
            )
            _, out = sm_ok.decide(parse_messages([{"role": "user", "content": p}]))
            self.assertEqual(out["actions"][0]["type"], "click", f"step {step} should click refresh")
            self.assertIn(out["actions"][0]["mark"], (14, 17))
            self.assertFalse(sm_ok.ctx.want_restart)

        # 连续 9 次画面完全卡住（同金币、同卡牌、同费用、同次数）仍正确触发熔断暂停
        sm_stuck = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, max_screen_streak=8))
        outs = [sm_stuck.decide(v83)[1]["actions"][0]["type"] for _ in range(9)]
        self.assertTrue(all(t == "click" for t in outs[:8]))
        self.assertEqual(outs[8], "pause")

        # 金币 < spotlight_refresh_cost（持有 1 金币，后续刷新费用 2）：视作耗尽，触发重开/暂停而非点击刷新
        v_poor = parse_messages([{"role": "user", "content": step83_prompt.replace("21=持有;22=94;", "21=持有;22=1;")}])
        self.assertEqual(v_poor.gold, 1)
        self.assertEqual(v_poor.spotlight_refresh_cost, 2)

        sm_poor_restart = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True, restart_on_spotlight_miss=True))
        _, out_pr = sm_poor_restart.decide(v_poor)
        self.assertTrue(sm_poor_restart.ctx.want_restart)
        self.assertEqual(out_pr["actions"][0]["type"], "click")
        self.assertAlmostEqual(out_pr["actions"][0]["x"], 0.922)

        sm_poor_pause = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
        _, out_pp = sm_poor_pause.decide(v_poor)
        self.assertEqual(out_pp["actions"][0]["type"], "pause")

    def test_spotlight_choice_resume_empty_lineup_returns_to_prepare_before_restart(self) -> None:
        # 20261226-174247 step 1 实机回放：直接恢复到 spotlight_choice 时未读到阵容（board/bench 均为空）
        prompt_empty_lineup = (
            "## 当前界面\n"
            "程序判断的界面类型:spotlight_choice\n"
            "## 最近确认的局面数字(非本界面实时读数)\n"
            "节点 1-9,小队生命 最后确认 60(1-9 备战;当前未读到),金币 最后确认 94(1-9 备战;当前未读到),等级 5,经验 4/20,上场 5/5\n"
            "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
            "\n"
            "## 截图标号\n"
            "1=返回备战界面;2=选择一个角色获得主角光环;3=后续刷新费用2;4=心灵激励师;5=涡轮增压;"
            "14=刷新;17=刷新;20=确认;21=持有;22=94;"
            "23~26=光环界面前台1~4;27~32=光环界面后台1~6;33=主角空位\n"
        )
        view = parse_messages([{"role": "user", "content": prompt_empty_lineup}])
        self.assertEqual(view.board_units(), [])
        self.assertEqual(view.bench_units(), [])

        sm = JadeFarmStateMachine(
            JadeFarmConfig(
                auto_restart=True,
                restart_on_spotlight_miss=True,
                max_spotlight_deploy_retries=2,
            )
        )
        for expected_retries in (1, 2):
            _, out = sm.decide(view)
            self.assertEqual(sm.ctx.spotlight_deploy_retries, expected_retries)
            self.assertFalse(sm.ctx.want_restart)
            self.assertEqual(out["actions"][0]["type"], "click")
            self.assertAlmostEqual(out["actions"][0]["x"], 0.922)
            self.assertAlmostEqual(out["actions"][0]["y"], 0.060)
            self.assertEqual(out["actions"][0]["reason"], "尚未读到阵容信息，先返回备战读取阵容后再选主角光环")

        # 重试次数耗尽且仍为空阵容 → 回退到重开逻辑
        _, out_exhausted = sm.decide(view)
        self.assertTrue(sm.ctx.want_restart)
        self.assertEqual(out_exhausted["actions"][0]["type"], "click")
        self.assertAlmostEqual(out_exhausted["actions"][0]["x"], 0.922)
        self.assertAlmostEqual(out_exhausted["actions"][0]["y"], 0.060)

        # auto_restart=False 且重试耗尽 → 回退到 pause
        sm_pause = JadeFarmStateMachine(
            JadeFarmConfig(auto_restart=False, max_spotlight_deploy_retries=1)
        )
        _, out_p1 = sm_pause.decide(view)
        self.assertEqual(out_p1["actions"][0]["type"], "click")
        self.assertFalse(sm_pause.ctx.want_restart)
        _, out_p2 = sm_pause.decide(view)
        self.assertEqual(out_p2["actions"][0]["type"], "pause")

    def test_situation_summary_bullets_do_not_wipe_shop_upgrades(self) -> None:
        # 20261226-181011 steps 111/114/116 实机回放：
        # 「## 局面要点(程序算的)」里的「- 商店 X 号 ...:买了就升 2 星」曾把 view.shop 整个清空，
        # 导致每次刷出可升星的托帕&账账 / 真珠 / 知更鸟•晴歌都被直接刷新跳过！
        base_header = (
            "## 整局已知事实\n"
            "- 投资环境 彩虹时代\n"
            "- 主角光环 社交大师 → 知更鸟•晴歌(1-9 选择)\n"
            "## 当前界面\n"
            "程序判断的界面类型:prepare\n"
            "节点 2-1,小队生命 75,金币 14,等级 5,经验 0/30,上场 5/5\n"
            "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台) (0.352,0.638);2号 托帕&账账 1星(1费、前后台) (0.410,0.638);3号 真珠 1星(1费、后台) (0.470,0.638)\n"
            "- 备战席:1号 托帕&账账 1星(1费、前后台) (0.229,0.845);2号 真珠 1星(1费、后台) (0.293,0.845);3号 知更鸟•晴歌 1星(2费、前后台) (0.358,0.845);4号(空) (0.424,0.845)\n"
            "装备栏:1号 幸运星(简易装备)\n"
            "道具栏:1号 拆装扳手×1\n"
        )
        cases = [
            (
                "step114_topaz",
                "商店(从左到右;「2星」是价格为费用 3 倍的二星卡;[试用] 是账号里没有、给的试用版):"
                "1号 长夜月[试用](1 金币);2号 赛飞儿[试用](3 金币);3号 托帕&账账[试用](1 金币);"
                "4号 风堇[试用](4 金币);5号 刻律德菈[试用](1 金币)\n",
                "- 商店 3 号 托帕&账账:买了就升 2 星\n",
                3,
                "托帕&账账",
            ),
            (
                "step116_pearl",
                "商店(从左到右;「2星」是价格为费用 3 倍的二星卡;[试用] 是账号里没有、给的试用版):"
                "1号 真珠[试用](1 金币);2号 赛飞儿[试用](3 金币);3号 长夜月[试用](1 金币);"
                "4号 风堇[试用](4 金币);5号 刻律德菈[试用](1 金币)\n",
                "- 商店 1 号 真珠:买了就升 2 星\n",
                1,
                "真珠",
            ),
            (
                "step111_water_bird",
                "商店(从左到右;「2星」是价格为费用 3 倍的二星卡;[试用] 是账号里没有、给的试用版):"
                "1号 知更鸟•晴歌[试用](2 金币);2号 赛飞儿[试用](3 金币);3号 长夜月[试用](1 金币);"
                "4号 风堇[试用](4 金币);5号 刻律德菈[试用](1 金币)\n",
                "- 商店 1 号 知更鸟•晴歌:买了就升 2 星\n",
                1,
                "知更鸟•晴歌",
            ),
        ]

        for label, shop_line, upgrade_bullet, expected_slot, expected_name in cases:
            with self.subTest(case=label):
                prompt = (
                    base_header
                    + shop_line
                    + "## 局面要点(程序算的)\n"
                    + "- 经济:金币 14:下个节点利息 1;再攒 6 金币利息 +1;升下一级还差 30 经验(买 8 次,32 金币)\n"
                    + upgrade_bullet
                    + "- 装备:已有简易装备的角色 托帕&账账(和平手枪) 再穿简易装备会合成进阶装备,件数不变\n"
                    + "- 前台:1号(不应覆盖)\n"
                    + "- 装备栏:不应覆盖\n"
                    + "- 道具栏:不应覆盖\n"
                )
                view = parse_messages([{"role": "user", "content": prompt}])
                self.assertEqual(len(view.shop), 5)
                self.assertEqual(view.shop[expected_slot - 1].name, expected_name)
                self.assertEqual(len(view.equipment), 1)
                self.assertEqual(len(view.items), 1)
                self.assertEqual(view.front[0].name, "那刻夏")

                sm = JadeFarmStateMachine(JadeFarmConfig(auto_restart=False))
                sm.ctx.social_acquired = True
                _, out = sm.decide(view)
                self.assertEqual(out["actions"][0]["type"], "buy")
                self.assertEqual(out["actions"][0]["slot"], expected_slot)

        # 即使没有「## 局面要点」标题，裸出现的「- 商店 3 号 ...:买了就升 2 星」也不能清空商店
        bare_prompt = (
            base_header
            + cases[0][1]
            + "- 商店 3 号 托帕&账账:买了就升 2 星\n"
        )
        v_bare = parse_messages([{"role": "user", "content": bare_prompt}])
        self.assertEqual(len(v_bare.shop), 5)
        self.assertEqual(v_bare.shop[2].name, "托帕&账账")

    def test_cross_run_state_reset_after_defeat_or_settlement(self) -> None:
        # 20261226-184203 实机回归：上一局 181011 战败结算退出未经过 quit_dialog/want_restart，
        # 新局从 difficulty -> environment_choice 开始时曾继承旧局 phase/social_acquired/specialist_acquired 等状态。
        env_msg = (
            "## 当前界面\n"
            "程序判断的界面类型:environment_choice\n"
            "## 条目说明\n"
            "- [投资环境] 银·金·彩:品质升级。\n"
            "- [投资环境] 经济过热:说明。\n"
            "## 截图标号\n"
            "1=银·金·彩;2=经济过热;3=确认\n"
        )
        diff_msg = (
            "## 当前界面\n"
            "程序判断的界面类型:difficulty\n"
            "## 截图标号\n"
            "1=开始对局\n"
        )

        def _dirty_sm() -> JadeFarmStateMachine:
            sm = JadeFarmStateMachine(
                JadeFarmConfig(auto_restart=True, require_preferred_portal=False)
            )
            sm.ctx.phase = JadePhase.SURVIVE_FOR_5_COST
            sm.ctx.social_acquired = True
            sm.ctx.specialist_acquired = True
            sm.ctx.specialist_period = 5
            sm.ctx.jade_3star_done = True
            sm.ctx.last_node = "2-1"
            sm.ctx.spotlight_rerolls_used = 7
            sm.ctx.spotlight_deploy_retries = 2
            sm.ctx.restarts_used = 3
            sm.ctx.want_restart = False
            return sm

        def _assert_clean(sm: JadeFarmStateMachine) -> None:
            self.assertEqual(sm.ctx.phase, JadePhase.REROLL_START)
            self.assertFalse(sm.ctx.social_acquired)
            self.assertFalse(sm.ctx.specialist_acquired)
            self.assertEqual(sm.ctx.specialist_period, 0)
            self.assertFalse(sm.ctx.jade_3star_done)
            self.assertEqual(sm.ctx.last_node, "")
            self.assertEqual(sm.ctx.spotlight_rerolls_used, 0)
            self.assertEqual(sm.ctx.spotlight_deploy_retries, 0)
            self.assertEqual(sm.ctx.restarts_used, 3)
            self.assertFalse(sm.ctx.want_restart)

        # 1) 经 difficulty 进入新局（want_restart=False）：全部单局状态清零且保留 restarts_used
        sm_diff = _dirty_sm()
        _, out_diff = sm_diff.decide(parse_messages([{"role": "user", "content": diff_msg}]))
        _assert_clean(sm_diff)
        self.assertIn("[jade_farm:reroll_start|difficulty]", out_diff["analysis"])
        self.assertEqual(out_diff["actions"][0]["type"], "click")

        # 2) 直接跳到 environment_choice（want_restart=False）：同样全部清零
        sm_env = _dirty_sm()
        _, out_env = sm_env.decide(parse_messages([{"role": "user", "content": env_msg}]))
        _assert_clean(sm_env)
        self.assertIn("[jade_farm:reroll_start|environment_choice]", out_env["analysis"])
        self.assertEqual(out_env["actions"][0]["type"], "click")

        # 3a) environment_choice 且 want_restart=True（例如禁用奇遇伙伴「绷带猫」已标记重开）：不得清掉 want_restart
        sm_keep = _dirty_sm()
        sm_keep.ctx.want_restart = True
        sm_keep.ctx.restart_reason = "遇到禁用奇遇伙伴：绷带猫"
        _, out_keep = sm_keep.decide(parse_messages([{"role": "user", "content": env_msg}]))
        self.assertTrue(sm_keep.ctx.want_restart)
        self.assertEqual(sm_keep.ctx.restart_reason, "遇到禁用奇遇伙伴：绷带猫")
        self.assertEqual(out_keep["actions"][0]["type"], "click")
        self.assertEqual(out_keep["actions"][2]["text"], "确认")

        # 3b) environment_choice 出现禁用奇遇伙伴「绷带猫」触发重开：同样保留 want_restart
        banned_env_msg = "## 整局已知事实\n- 奇遇伙伴 绷带猫\n" + env_msg
        sm_banned = JadeFarmStateMachine(JadeFarmConfig(auto_restart=True))
        _, out_banned = sm_banned.decide(parse_messages([{"role": "user", "content": banned_env_msg}]))
        self.assertTrue(sm_banned.ctx.want_restart)
        self.assertIn("绷带猫", sm_banned.ctx.restart_reason)
        self.assertEqual(out_banned["actions"][0]["type"], "click")
        self.assertEqual(out_banned["actions"][2]["text"], "确认")


    def test_environment_choice_no_duplicate_confirm(self) -> None:
        msg = (
            "## 当前界面\n程序判断的界面类型:environment_choice\n"
            "## 条目说明\n- [投资环境] 彩虹时代:棱彩\n- [投资环境] 经济过热:说明\n"
            "## 截图标号\n5=经济过热;6=彩虹时代;9=确认\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(require_preferred_portal=True, preferred_portals=("彩虹时代",)))
        view = parse_messages([{"role": "user", "content": msg}])
        _, out1 = sm.decide(view)
        self.assertEqual([a["type"] for a in out1["actions"]], ["click", "wait", "click_text"])
        self.assertEqual(sm.ctx.pending_portal_pick, "彩虹时代")
        # 下一帧只补点确认，不重复点卡
        _, out2 = sm.decide(view)
        self.assertEqual(len(out2["actions"]), 1)
        self.assertEqual(out2["actions"][0]["mark"], 9)
        self.assertTrue(sm.ctx.pending_portal_confirm)
        # 已点过确认仍停留在本界面时改为等待，避免反复确认
        _, out3 = sm.decide(view)
        self.assertEqual(len(out3["actions"]), 1)
        self.assertEqual(out3["actions"][0]["type"], "wait")

    def test_spotlight_gold_budget_and_spend(self) -> None:
        msg = (
            "## 整局已知事实\n"
            "- 投资环境 光环采购:主角光环刷新只需1金币。\n"
            "## 当前界面\n程序判断的界面类型:spotlight_choice\n"
            "节点 1-9,小队生命 90,金币 100,等级 6,上场 5/5\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "## 截图标号\n"
            "3=后续刷新费用2;4=心灵激励师;5=涡轮增压;14=刷新;17=刷新;21=持有;22=100;"
            "23~26=光环界面前台1~4;27~32=光环界面后台1~6;33=主角空位\n"
        )
        view = parse_messages([{"role": "user", "content": msg}])
        sm = JadeFarmStateMachine(JadeFarmConfig(spotlight_gold_budget=4, restart_on_spotlight_miss=True))
        for _ in range(2):
            _, out = sm.decide(view)
            self.assertEqual(out["actions"][0]["type"], "click")
            self.assertFalse(sm.ctx.want_restart)
        self.assertEqual(sm.ctx.spotlight_gold_spent, 4)
        _, out_stop = sm.decide(view)
        self.assertTrue(sm.ctx.want_restart)
        self.assertIn("预算", sm.ctx.restart_reason)
        self.assertAlmostEqual(out_stop["actions"][0]["x"], 0.922)
        self.assertEqual(sm.ctx.spotlight_gold_spent, 4)

    def test_run_logger_summary_observability_and_note_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logger = engine.JadeRunLogger(log_dir=root)
            cfg = JadeFarmConfig()
            v_prep = parse_messages([{"role": "user", "content": (
                "## 整局已知事实\n- 投资环境 经济过热\n"
                "## 当前界面\n程序判断的界面类型:prepare\n"
                "节点 1-4,小队生命 80,金币 30,等级 4,上场 4/4\n"
                "- 前台:1号 那刻夏 2星(1费、前台)\n"
                "商店(刷新2金币):1号 白露(1金币);2号(空)\n"
            )}])
            logger.record_decision(
                cfg=cfg,
                view=v_prep,
                tool_args={"actions": [
                    {"type": "buy_exp", "times": 1, "reason": "升至 6 级"},
                    {"type": "refresh", "reason": "刷新找水鸟"},
                ]},
                ctx_seq_before=0,
                ctx_seq_after=0,
                reset_reason="",
                phase_after="transition",
                sp_period=0,
                soc_acquired=False,
                jade_done=False,
            )
            v_spot = parse_messages([{"role": "user", "content": (
                "## 当前界面\n程序判断的界面类型:spotlight_choice\n"
                "节点 1-9,小队生命 60,金币 55,等级 6,上场 5/5\n"
                "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
                "## 截图标号\n3=后续刷新费用2;4=心灵激励师;5=涡轮增压;14=刷新;17=刷新\n"
            )}, {"role": "tool", "content": (
                "## 执行结果\n- 刷新光环卡(1/2，已花 2 金)\n\n"
                "(相比上一轮已移除:刷新、「确认」按钮现在是灰色的)\n"
                "- 角色技能:生命值不足时触发\n"
            )}])
            logger.record_decision(
                cfg=cfg,
                view=v_spot,
                tool_args={"actions": [{"type": "click", "reason": "刷新光环卡寻找社交达人/社交大师 (1/50，已花 2 金)"}]},
                ctx_seq_before=0,
                ctx_seq_after=0,
                reset_reason="",
                phase_after="find_water_bird_spotlight",
                sp_period=0,
                soc_acquired=False,
                jade_done=False,
                spotlight_gold_spent=6,
            )
            logger.finalize(end_reason="abandoned:测试", cfg=cfg)
            run_file = next((root / _dt.date.today().isoformat()).glob("run_*.jsonl"))
            entries = [json.loads(line) for line in run_file.read_text(encoding="utf-8").splitlines()]
            self.assertNotIn("err", entries[0])
            self.assertNotIn("note", entries[0])
            self.assertNotIn("note", entries[1])  # 卡牌文案与确认灰置 diff 不再当成错误
            summary = json.loads((root / "summary.jsonl").read_text(encoding="utf-8").strip())
            self.assertEqual(summary["portal_tier"], "acceptable")
            self.assertEqual(summary["min_hp"], 60)
            self.assertEqual(summary["gold_at_spotlight"], 55)
            self.assertEqual(summary["spotlight_gold_spent"], 6)
            self.assertEqual(summary["buy_exp_count"], 1)
            self.assertEqual(summary["refresh_by_node"], {"1-4": 1})
            self.assertEqual(summary["spotlight_rerolls"], 1)


    def test_rail_shop_closes_safely(self) -> None:
        msg = (
            "## 当前界面\n程序判断的界面类型:rail_shop\n"
            "## 截图标号\n1=备战阶段;2=44;3=1-3;12=全部刷新;33=出战\n"
        )
        sm = JadeFarmStateMachine()
        _, out = sm.decide(parse_messages([{"role": "user", "content": msg}]))
        self.assertEqual(out["actions"][0]["type"], "click")
        self.assertAlmostEqual(out["actions"][0]["x"], 0.006)
        self.assertAlmostEqual(out["actions"][0]["y"], 0.011)

    def test_tea_break_always_picks_right_heal(self) -> None:
        # 20261226-210029 1-8 实机回放：幕后茶歇左侧「狼的诱惑/聊一聊」，右侧「享用茶歇/摇一摇/回复20小队生命值」
        main = (
            "## 当前界面\n程序判断的界面类型:tea_break\n"
            "## 最近确认的局面数字(非本界面实时读数)\n"
            "节点 1-8,小队生命 最后确认 26(1-8 备战;当前未读到),金币 最后确认 34(1-8 备战;当前未读到),等级 6,上场 6/6\n"
            "## 截图标号\n"
            "1=W1-8;2=返回备战界面;3=26;4=34;5=幕后茶歇;6=1;7=狼的诱惑;8=享用茶歇;"
            "9=来杯好茶摇一摇~;10=回复20小队生命值;11=聊一聊;12=摇一摇\n"
        )
        sm = JadeFarmStateMachine()
        _, out1 = sm.decide(parse_messages([{"role": "user", "content": main}]))
        self.assertEqual(out1["actions"][0]["type"], "click")
        self.assertEqual(out1["actions"][0]["mark"], 8)  # 右侧「享用茶歇」，不选左侧「聊一聊」

        sub = (
            "## 当前界面\n程序判断的界面类型:tea_break\n"
            "(0.799,0.598) 享用茶歇\n(0.799,0.660) 来杯好茶摇一摇~\n"
            "(0.799,0.724) 回复20小队生命值\n(0.798,0.774) 摇一摇\n"
            "## 截图标号\n5=享用茶歇;6=摇一摇;7=回复20小队生命值;8=返回\n"
        )
        _, out2 = sm.decide(parse_messages([
            {"role": "user", "content": main},
            {"role": "tool", "content": "## 执行结果\n- 点击「享用茶歇」\n\n" + sub},
        ]))
        self.assertEqual(out2["actions"][0]["mark"], 6)  # 子页继续选右侧「摇一摇」

        confirm = (
            "## 当前界面\n程序判断的界面类型:tea_break\n"
            "## 截图标号\n5=享用茶歇;6=领取茶歇奖励;7=开启;8=确认\n"
        )
        _, out3 = sm.decide(parse_messages([
            {"role": "user", "content": main},
            {"role": "tool", "content": "## 执行结果\n- 点击「摇一摇」\n\n" + confirm},
        ]))
        self.assertEqual(out3["actions"][0]["mark"], 8)  # 确认
        _, out4 = sm.decide(parse_messages([
            {"role": "user", "content": main},
            {"role": "tool", "content": "## 执行结果\n- 点击「确认」\n\n" + confirm},
        ]))
        self.assertEqual(out4["actions"][0]["mark"], 7)  # 领取茶歇奖励
        _, out5 = sm.decide(parse_messages([
            {"role": "user", "content": main},
            {"role": "tool", "content": "## 执行结果\n- 点击「开启」\n\n"
             "## 当前界面\n程序判断的界面类型:tea_break\n## 截图标号\n2=返回备战界面;5=幕后茶歇\n"},
        ]))
        self.assertEqual(out5["actions"][0]["mark"], 2)  # 返回备战继续对局


class JadeFarmG1CombatTests(unittest.TestCase):
    """先好开局+水鸟，再用 G1 攻略打到 2-9 首领前才凹社交光环。"""

    def test_g1_combat_phase_until_second_boss_spotlight(self) -> None:
        cfg = JadeFarmConfig()
        self.assertTrue(cfg.enable_g1_combat)
        self.assertEqual(cfg.social_spotlight_start_node, "2-9")
        self.assertEqual(cfg.max_spotlight_rerolls_plane2, 50)

        base = (
            "## 整局已知事实\n- 投资环境 提前登场:开局免费刷新。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 {node},小队生命 80,金币 40,等级 6,上场 5/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号(空)\n商店(刷新2金币):1号 白露(1金币)\n"
        )
        sm = JadeFarmStateMachine()
        for node in ("1-4", "1-9", "2-1", "2-8"):
            view = parse_messages([{"role": "user", "content": base.format(node=node)}])
            self.assertEqual(sm._update_phase(view), JadePhase.G1_COMBAT, node)
        v_29 = parse_messages([{"role": "user", "content": base.format(node="2-9")}])
        self.assertEqual(sm._update_phase(v_29), JadePhase.FIND_WATER_BIRD_SPOTLIGHT)

        # 水鸟只需 2-9 前买到即可：还没水鸟时也先由 G1 阶段保战力/经济
        sm_no_wb = JadeFarmStateMachine()
        v_no_wb = parse_messages([{"role": "user", "content": base.format(node="1-8").replace("知更鸟•晴歌", "白露")}])
        self.assertEqual(sm_no_wb._update_phase(v_no_wb), JadePhase.G1_COMBAT)

        # 拿到社交光环后按既有逻辑进入滚雪球/刷翡翠阶段
        sm_soc = JadeFarmStateMachine()
        v_soc = parse_messages([{"role": "user", "content": (
            "## 整局已知事实\n- 投资环境 提前登场:开局免费刷新。\n"
            "- 主角光环: 社交达人 → 知更鸟•晴歌\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 2-9,小队生命 60,金币 40,等级 7,上场 6/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
        )}])
        sm_soc._sync_facts(v_soc)
        self.assertTrue(sm_soc.ctx.social_acquired)
        self.assertEqual(sm_soc._update_phase(v_soc), JadePhase.SURVIVE_FOR_5_COST)

    def test_plane2_spotlight_rerolls_for_social_aura(self) -> None:
        msg = (
            "## 整局已知事实\n- 投资环境 光环采购:主角光环刷新只需1金币。\n"
            "## 当前界面\n程序判断的界面类型:spotlight_choice\n"
            "节点 2-9,小队生命 60,金币 30,等级 7,上场 6/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "## 截图标号\n14=刷新;17=刷新\n"
            "1. 猛攻:伤害提高。\n2. 坚韧:护盾提高。\n"
        )
        sm = JadeFarmStateMachine(JadeFarmConfig(max_spotlight_rerolls_plane2=3))
        view = parse_messages([{"role": "user", "content": msg}])
        self.assertEqual(view.plane, 2)
        for _ in range(3):
            _, out = sm.decide(view)
            self.assertEqual(out["actions"][0]["type"], "click")
            self.assertIn("刷新光环卡", out["actions"][0]["reason"])
            self.assertFalse(sm.ctx.want_restart)
        _, out_over = sm.decide(view)
        self.assertTrue(sm.ctx.want_restart)
        self.assertAlmostEqual(out_over["actions"][0]["x"], 0.922)

    def test_g1_buys_water_bird_opportunistically_before_2_9(self) -> None:
        from cwagent.rulebot import engine as rulebot_engine

        msg_prepare = (
            "## 整局已知事实\n- 投资环境 提前登场:开局免费刷新。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-6,小队生命 80,金币 10,等级 6,上场 5/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n"
            "- 后台:1号 刻律德菈 1星(2费、后台)\n"
            "- 备战席:1号(空);2号(空)\n"
            "商店(刷新2金币):1号 知更鸟•晴歌(2金币);2号 白露(1金币)\n"
        )
        view = parse_messages([{"role": "user", "content": msg_prepare}])
        sm = JadeFarmStateMachine()
        self.assertEqual(sm.observe(view), JadePhase.G1_COMBAT)
        with mock.patch.object(rulebot_engine, "decide", return_value=("act", {
            "analysis": "G1 决策",
            "actions": [{"type": "buy", "slot": 2, "reason": "买白露"}],
        })):
            _, out = engine._decide_with_machine(sm, [{"role": "user", "content": msg_prepare}], [], view)
        self.assertEqual(out["actions"][0]["type"], "buy")
        self.assertEqual(out["actions"][0]["slot"], 1)
        self.assertIn("知更鸟•晴歌", out["actions"][0]["reason"])
        self.assertIn("2-9", out["actions"][0]["reason"])

        # 备战席已满：先卖掉一张非 G1 低星杂卡腾格再买水鸟
        sm_full = JadeFarmStateMachine(JadeFarmConfig(enable_g1_combat=False))
        msg_full = msg_prepare.replace(
            "- 备战席:1号(空);2号(空)",
            "- 备战席:1号 云璃 1星(1费、前台);2号 停云 1星(1费、后台)",
        )
        view_full = parse_messages([{"role": "user", "content": msg_full}])
        sm_full.ctx.phase = JadePhase.G1_COMBAT
        with mock.patch.object(rulebot_engine, "decide", return_value=("act", {
            "analysis": "G1 决策",
            "actions": [{"type": "ready", "reason": "出战"}],
        })):
            _, out_full = engine._g1_decide([{"role": "user", "content": msg_full}], [], view_full)
        types = [a["type"] for a in out_full["actions"]]
        self.assertEqual(types[:3], ["sell", "buy", "ready"])
        self.assertEqual(out_full["actions"][1]["slot"], 1)

        # 补给界面出现水鸟时优先选水鸟
        msg_supply = (
            "## 整局已知事实\n- 投资环境 提前登场:开局免费刷新。\n"
            "## 当前界面\n程序判断的界面类型:supply\n"
            "节点 1-5,小队生命 80,金币 10,等级 5,上场 4/5\n"
            "## 补给包\n"
            "- 1组 那刻夏(连击/小小巨人) + 量产型装甲 (0.400,0.300)\n"
            "- 2组 知更鸟•晴歌(千星商会/召唤/能量) + 光能电池 (0.500,0.300)\n"
        )
        v_supply = parse_messages([{"role": "user", "content": msg_supply}])
        with mock.patch.object(rulebot_engine, "decide", return_value=("act", {
            "analysis": "G1 决策",
            "actions": [{"type": "click", "mark": 1, "reason": "选那刻夏"}],
        })):
            _, out_supply = engine._g1_decide([{"role": "user", "content": msg_supply}], [], v_supply)
        self.assertEqual(out_supply["actions"][0]["type"], "click")
        self.assertIn("知更鸟•晴歌", out_supply["actions"][0]["reason"])
        self.assertEqual(out_supply["actions"][-1]["type"], "click_text")
        self.assertEqual(out_supply["actions"][-1]["text"], "确认")

    def test_g1_engine_delegation_and_protected_sells(self) -> None:
        from cwagent.rulebot import engine as rulebot_engine

        msg_prepare = (
            "## 整局已知事实\n- 投资环境 提前登场:开局免费刷新。\n"
            "## 当前界面\n程序判断的界面类型:prepare\n"
            "节点 1-8,小队生命 80,金币 40,等级 6,上场 6/6\n"
            "- 前台:1号 那刻夏 2星(1费、前台)\n"
            "- 后台:1号 知更鸟•晴歌 1星(2费、前后台)\n"
            "- 备战席:1号 云璃 1星(1费、前台);2号 翡翠 1星(5费、后台)\n"
            "商店(刷新2金币):1号 白露(1金币)\n"
        )
        view = parse_messages([{"role": "user", "content": msg_prepare}])
        sm = JadeFarmStateMachine()
        self.assertEqual(sm.observe(view), JadePhase.G1_COMBAT)
        self.assertTrue(engine._should_delegate_g1(sm, view))

        with mock.patch.object(rulebot_engine, "decide", return_value=("act", {
            "analysis": "G1 战力决策",
            "actions": [
                {"type": "sell", "zone": "bench", "index": 1, "reason": "出售杂卡"},
                {"type": "sell", "zone": "bench", "index": 2, "reason": "误卖翡翠"},
                {"type": "sell", "zone": "back", "index": 1, "reason": "误卖水鸟"},
                {"type": "buy", "slot": 1, "reason": "购入 G1 角色"},
            ],
        })) as rb:
            _, out = engine._decide_with_machine(sm, [{"role": "user", "content": msg_prepare}], [], view)
        self.assertEqual(rb.call_count, 1)
        self.assertEqual(out["analysis"], "G1 战力决策")
        self.assertIn("知更鸟·晴歌", rulebot_engine._EXTRA_PROTECTED)
        self.assertIn("翡翠", rulebot_engine._EXTRA_PROTECTED)
        sells = [a for a in out["actions"] if a["type"] == "sell"]
        self.assertEqual([(a["zone"], a["index"]) for a in sells], [("bench", 1)])
        self.assertIn("buy", [a["type"] for a in out["actions"]])

        # 幕后茶歇与 2-9 光环刷新仍由 jade_farm 自己处理，不交棒
        msg_tea = msg_prepare.replace("程序判断的界面类型:prepare", "程序判断的界面类型:tea_break")
        v_tea = parse_messages([{"role": "user", "content": msg_tea}])
        self.assertFalse(engine._should_delegate_g1(sm, v_tea))
        # 遇到禁用词条时仍由 jade_farm 触发重开，不交棒
        msg_banned = msg_prepare + "- 敌人词条: 融资危机\n"
        v_banned = parse_messages([{"role": "user", "content": msg_banned}])
        self.assertFalse(engine._should_delegate_g1(sm, v_banned))

        v_29 = parse_messages([{"role": "user", "content": msg_prepare.replace("节点 1-8", "节点 2-9")}])
        self.assertEqual(sm.observe(v_29), JadePhase.FIND_WATER_BIRD_SPOTLIGHT)
        self.assertFalse(engine._should_delegate_g1(sm, v_29))
        engine._decide_with_machine(sm, [{"role": "user", "content": msg_prepare.replace("节点 1-8", "节点 2-9")}], [], v_29)
        self.assertEqual(rulebot_engine._EXTRA_PROTECTED, set())


if __name__ == "__main__":
    unittest.main()
