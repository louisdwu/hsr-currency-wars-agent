"""Tests for cwagent.trait_quest（羁绊链路任务专精模式）。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("CWAGENT_DISABLE_TRAIT_QUEST_LOG", "1")

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cwagent.jade_farm.parser import parse_messages  # noqa: E402
from cwagent.trait_quest import (  # noqa: E402
    DEFAULT_TARGETS,
    QuestProgressStore,
    QuestTarget,
    TraitQuestConfig,
    TraitQuestStateMachine,
    engine,
    get_trait_spec,
    is_member_of,
    is_trait_quest_model,
)
from cwagent.trait_quest.progress import rank_satisfies  # noqa: E402


def _msg(content: str, tool: str | None = None):
    msgs = [{"role": "user", "content": content}]
    if tool is not None:
        msgs.append({"role": "tool", "content": tool})
    return parse_messages(msgs)


class TraitQuestCatalogAndProgressTests(unittest.TestCase):
    def test_model_aliases(self) -> None:
        for name in ("cw-trait-quest", "builtin:trait_quest", "trait_quest", "trait-quest"):
            self.assertTrue(is_trait_quest_model(name))
        self.assertFalse(is_trait_quest_model("cw-jade-farm"))
        self.assertFalse(is_trait_quest_model(None))

    def test_all_default_targets_valid_and_reachable(self) -> None:
        enabled = [t for t in DEFAULT_TARGETS if t.enabled]
        self.assertEqual(len(enabled), 9)
        for t in enabled:
            spec = get_trait_spec(t.trait)
            self.assertIsNotNone(spec, t.trait)
            assert spec is not None
            self.assertGreaterEqual(len(spec.members), t.count, f"{t.trait} members < {t.count}")

    def test_harmony_bird_vs_water_bird(self) -> None:
        self.assertTrue(is_member_of("知更鸟", "少女乐队"))
        self.assertFalse(is_member_of("知更鸟•晴歌", "少女乐队"))
        self.assertTrue(is_member_of("灵砂", "治疗"))
        self.assertTrue(is_member_of("灵砂", "群攻"))
        self.assertTrue(is_member_of("灵砂", "仙舟舰队"))

    def test_rank_satisfies(self) -> None:
        self.assertTrue(rank_satisfies("A6-1", "A6"))
        self.assertTrue(rank_satisfies("A8-20", "A6"))
        self.assertTrue(rank_satisfies("最高职级", "A6"))
        self.assertFalse(rank_satisfies("A5-3", "A6"))
        self.assertTrue(rank_satisfies("A3-1", ""))

    def test_progress_marks_done_only_on_clear_with_count_and_rank(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            cfg = TraitQuestConfig(
                targets=(QuestTarget("治疗", 6), QuestTarget("少女乐队", 4)),
                state_path=str(state_path),
            )
            store = QuestProgressStore(path=state_path, cfg=cfg)
            self.assertFalse(store.all_done(cfg))

            # 失败即使凑齐也不算完成
            newly = store.record_run_result(
                cfg=cfg,
                outcome="失败",
                final_traits={"治疗": 6, "少女乐队": 4},
                difficulty="A6-1",
                run_id="r1",
            )
            self.assertEqual(newly, [])
            self.assertFalse(store.all_done(cfg))

            # 职级不足 A6 也不算完成
            newly = store.record_run_result(
                cfg=cfg,
                outcome="通关",
                final_traits={"治疗": 6},
                difficulty="A5-1",
                run_id="r2",
            )
            self.assertEqual(newly, [])

            # 通关 + 达标人数 + 达标职级 -> 标记完成（同时完成的多个任务一起记）
            newly = store.record_run_result(
                cfg=cfg,
                outcome="通关",
                final_traits={"治疗": 6, "少女乐队": 4},
                difficulty="A6-1",
                run_id="r3",
            )
            self.assertEqual(set(newly), {"治疗:6", "少女乐队:4"})
            self.assertTrue(store.all_done(cfg))

            # 持久化重载仍保持已完成
            reloaded = QuestProgressStore(path=state_path, cfg=cfg)
            self.assertTrue(reloaded.all_done(cfg))


class TraitQuestStateMachineTests(unittest.TestCase):
    def _make_sm(self, tmp: str, targets: tuple[QuestTarget, ...] | None = None, lock_target: str = "") -> TraitQuestStateMachine:
        cfg = TraitQuestConfig(
            targets=targets or (
                QuestTarget("仙舟舰队", 6),
                QuestTarget("少女乐队", 4),
                QuestTarget("治疗", 6),
            ),
            lock_target=lock_target,
            state_path=str(Path(tmp) / "state.json"),
        )
        prog = QuestProgressStore(path=Path(tmp) / "state.json", cfg=cfg)
        return TraitQuestStateMachine(cfg=cfg, progress=prog)

    def test_environment_choice_picks_unfinished_trait_portal_and_locks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp)
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:environment_choice\n"
                "节点 1-1\n"
                "## 条目说明\n"
                "- [投资环境] 蓝海:进入随机环境\n"
                "- [投资环境] 仙舟舰队邀请:获得一个【仙舟舰队星徽】。\n"
                "- [投资环境] 增发货币:获得晶矿\n"
                "## 截图标号\n"
                "1=蓝海;2=仙舟舰队邀请;3=增发货币;4=确认\n"
            )
            tool, args = sm.decide(v)
            self.assertEqual(tool, "act")
            self.assertEqual(args["actions"][0]["mark"], 2)
            self.assertEqual(sm.ctx.target_trait, "仙舟舰队")

    def test_strategy_choice_prefers_emblem_and_no_mark_on_second_action(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp)
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:strategy_choice\n"
                "节点 1-3\n"
                "## 条目说明\n"
                "- [投资策略] 利息增幅:获得一点利息\n"
                "- [投资策略] 治疗星徽套组:获得1个【治疗星徽】，和1个【灵砂】，以及1个【生命之环】。\n"
                "## 截图标号\n"
                "1=利息增幅;2=治疗星徽套组;3=确认\n"
            )
            _, args = sm.decide(v)
            acts = args["actions"]
            self.assertEqual(acts[0]["mark"], 2)
            self.assertEqual(sm.ctx.target_trait, "治疗")
            # 确保第二项动作不带 mark（符合 ActInput 校验规则）
            for a in acts[1:]:
                self.assertNotIn("mark", a)

    def test_prepare_buys_missing_member_and_protects_target_units(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, lock_target="少女乐队")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 1-4,小队生命 90,金币 12,等级 4,经验 0/8,上场 2/4\n"
                "- 前台:1号 火花 1星(1费、前后台) (0.410,0.451);2号(空) (0.470,0.451)\n"
                "- 后台:1号(空) (0.322,0.638)\n"
                "- 备战席:1号(空) (0.229,0.845);2号(空) (0.293,0.845)\n"
                "商店(刷新 2 金币):1号 知更鸟 2金币;2号 桂乃芬 1金币;3号 波提欧 1金币\n"
            )
            _, args = sm.decide(v)
            self.assertEqual(args["actions"][0]["type"], "buy")
            self.assertEqual(args["actions"][0]["slot"], 1)

    def test_prepare_composes_target_emblem(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-2,小队生命 80,金币 30,等级 6,经验 0/24,上场 5/6\n"
                "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
                "- 后台:1号 刻律德菈 1星(1费、后台) (0.322,0.638)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "装备栏(右上角):1号 蓝钻(特殊) (0.810,0.200);2号 折叠小刀(简易) (0.850,0.200)\n"
            )
            _, args = sm.decide(v)
            self.assertEqual(args["actions"][0]["type"], "compose")
            self.assertEqual(args["actions"][0]["item"], 1)
            self.assertEqual(args["actions"][0]["onto"], 2)

    def test_prepare_equips_target_emblem_on_non_member(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("群攻", 6),), lock_target="群攻")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-3,小队生命 80,金币 30,等级 6,经验 0/24,上场 2/6\n"
                "- 前台:1号 灵砂 2星(1费、前后台) (0.410,0.451);2号 桂乃芬 2星(1费、前后台) (0.470,0.451)\n"
                "- 后台:1号(空) (0.322,0.638)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "装备栏(右上角):1号 群攻星徽(星徽) (0.810,0.200)\n"
            )
            _, args = sm.decide(v)
            self.assertEqual(args["actions"][0]["type"], "equip")
            self.assertEqual(args["actions"][0]["item"], 1)
            # 必须穿给非群攻成员桂乃芬，而不是已有群攻的灵砂
            self.assertEqual(args["actions"][0]["zone"], "front")
            self.assertEqual(args["actions"][0]["index"], 2)

    def test_prepare_deploys_bench_target_member_over_filler(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("少女乐队", 4),), lock_target="少女乐队")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-1,小队生命 80,金币 20,等级 4,经验 0/8,上场 4/4\n"
                "- 前台:1号 火花 1星(1费、前后台) (0.410,0.451);2号 知更鸟 1星(2费、前台) (0.470,0.451);3号(空) (0.530,0.451)\n"
                "- 后台:1号 乱破 1星(3费、后台) (0.322,0.638);2号 桂乃芬 1星(1费、前后台) (0.382,0.638)\n"
                "- 备战席:1号 希露瓦 1星(4费、前台) (0.229,0.845);2号(空) (0.293,0.845)\n"
            )
            _, args = sm.decide(v)
            acts = args["actions"]
            self.assertEqual(len(acts), 2)
            self.assertEqual((acts[0]["type"], acts[0]["zone"], acts[0]["index"], acts[0]["to_zone"], acts[0]["to_index"]), ("move", "back", 2, "bench", 2))
            self.assertEqual((acts[1]["type"], acts[1]["zone"], acts[1]["index"], acts[1]["to_zone"], acts[1]["to_index"]), ("move", "bench", 1, "front", 3))

    def test_prepare_skips_basic_simple_equipment_categories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-2,小队生命 80,金币 10,等级 3,经验 0/4,上场 3/3\n"
                "- 前台:1号 星期日 1星(2费、前后台) (0.410,0.451);2号 那刻夏 1星(1费、前台) (0.470,0.451)\n"
                "- 后台:1号 刻律德菈 1星(1费、后台) (0.322,0.638)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "装备栏(右上角):1号 量产型装甲(简易装备) (0.961,0.230);2号 和平手枪(简易装备) (0.961,0.300)\n"
            )
            _, args = sm.decide(v)
            self.assertNotEqual(args["actions"][0]["type"], "equip")

    def test_environment_choice_confirm_grey_delta_and_wait(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),))
            msgs = [
                {
                    "role": "user",
                    "content": (
                        "## 当前界面\n"
                        "程序判断的界面类型:environment_choice\n"
                        "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
                        "## 条目说明\n"
                        "- [投资环境] 连击概念股:开局获得连击角色\n"
                        "## 截图标号\n"
                        "1=连击概念股;2=确认\n"
                    ),
                },
                {
                    "role": "tool",
                    "content": (
                        "## 现在的界面\n"
                        "程序判断的界面类型:environment_choice\n"
                        "(相比上一轮已移除:「确认」按钮现在是灰色的)\n"
                        "(和上一轮相同,没再列出:截图标号)\n"
                    ),
                },
            ]
            # 第一次先选卡片
            sm.decide(parse_messages(msgs[:1]))
            # 移除灰色提示后应点确认
            v2 = parse_messages(msgs)
            self.assertFalse(v2.confirm_grey)
            _, args2 = sm.decide(v2)
            self.assertEqual(args2["actions"][0]["mark"], 2)
            # 再次收到不含「已移除」的同界面增量时，不应误判为灰置重选卡片
            msgs.append(
                {
                    "role": "tool",
                    "content": (
                        "## 现在的界面\n"
                        "程序判断的界面类型:environment_choice\n"
                        "(和上一轮相同,没再列出:截图标号)\n"
                    ),
                }
            )
            v3 = parse_messages(msgs)
            self.assertFalse(v3.confirm_grey)
            _, args3 = sm.decide(v3)
            self.assertEqual(args3["actions"][0]["type"], "wait")

    def test_residual_screens_do_not_pause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp)
            for screen, extra, expect_type in (
                ("mode_select", "## 截图标号\n1=标准博弈\n", "click"),
                ("mode_resume", "## 截图标号\n1=继续进度\n", "click"),
                ("spotlight_replace", "## 截图标号\n1=确认;2=取消\n", "click"),
            ):
                v = _msg(f"## 当前界面\n程序判断的界面类型:{screen}\n{extra}")
                _, args = sm.decide(v)
                self.assertEqual(args["actions"][0]["type"], expect_type, screen)

    def test_playbook_compose_and_equip_by_trait(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 少女乐队：希露瓦应避免高周波电锯，双小刀优先合碎星斩舰刀并穿给希露瓦
            sm = self._make_sm(tmp, targets=(QuestTarget("少女乐队", 4),), lock_target="少女乐队")
            v_compose = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-2,小队生命 80,金币 30,等级 6,经验 0/24,上场 2/6\n"
                "- 前台:1号 希露瓦 1星(4费、前台) (0.410,0.451);2号 火花 1星(1费、前后台) (0.470,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "装备栏(右上角):1号 折叠小刀(简易装备) (0.961,0.230);2号 折叠小刀(简易装备) (0.961,0.300)\n"
            )
            _, args = sm.decide(v_compose)
            self.assertEqual(args["actions"][0]["type"], "compose")
            self.assertIn("碎星斩舰刀", args["actions"][0]["reason"])

            v_avoid = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-2,小队生命 80,金币 30,等级 6,经验 0/24,上场 2/6\n"
                "- 前台:1号 希露瓦 1星(4费、前台) (0.410,0.451);2号 火花 1星(1费、前后台) (0.470,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "装备栏(右上角):1号 高周波电锯(进阶装备) (0.961,0.230)\n"
            )
            _, args_avoid = sm.decide(v_avoid)
            self.assertNotEqual(args_avoid["actions"][0]["type"], "equip")

        with tempfile.TemporaryDirectory() as tmp:
            # 连击：蓄能帆应精准给花火，而不是给主 C 那刻夏；2位面无蓝钻时应允许合火力风暴潮
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v_eq = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-3,小队生命 80,金币 30,等级 6,经验 0/24,上场 2/6\n"
                "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451);2号 花火 1星(1费、前后台) (0.470,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "装备栏(右上角):1号 蓄能帆(进阶装备) (0.961,0.230)\n"
            )
            _, args_eq = sm.decide(v_eq)
            self.assertEqual(args_eq["actions"][0]["type"], "equip")
            self.assertEqual(args_eq["actions"][0]["index"], 2)

            v_comp2 = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-3,小队生命 80,金币 30,等级 6,经验 0/24,上场 2/6\n"
                "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "装备栏(右上角):1号 轮滑鞋(简易装备) (0.961,0.230);2号 折叠小刀(简易装备) (0.961,0.300)\n"
            )
            _, args_comp2 = sm.decide(v_comp2)
            self.assertEqual(args_comp2["actions"][0]["type"], "compose")
            self.assertIn("火力风暴潮", args_comp2["actions"][0]["reason"])

    def test_deploy_back_only_unit_replaces_front_via_bench(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 1-6,小队生命 73,金币 40,等级 4,经验 0/8,上场 4/4\n"
                "- 前台:1号 星期日 1星(2费、前后台) (0.410,0.451);2号 那刻夏 1星(1费、前台) (0.470,0.451);3号 灵砂 1星(1费、前后台) (0.530,0.451);4号 镜流 1星(3费、前后台) (0.590,0.451)\n"
                "- 后台:1号(空) (0.322,0.638)\n"
                "- 备战席:1号(空) (0.229,0.845);2号 白露 1星(2费、后台) (0.293,0.845)\n"
            )
            _, args = sm.decide(v)
            acts = args["actions"]
            # 不能把后台专属的白露直接拖到前台灵砂头上；应先下场灵砂，再上白露到后台
            self.assertEqual(len(acts), 2)
            self.assertEqual((acts[0]["type"], acts[0]["zone"], acts[0]["index"], acts[0]["to_zone"]), ("move", "front", 3, "bench"))
            self.assertEqual((acts[1]["type"], acts[1]["zone"], acts[1]["index"], acts[1]["to_zone"]), ("move", "bench", 2, "back"))

    def test_resume_boardless_screen_switches_back_to_board_trait(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(
                tmp,
                targets=(QuestTarget("少女乐队", 4), QuestTarget("连击", 6)),
            )
            # 重启先落到无棋盘的遭遇界面（暂选默认 少女乐队，但未 committed）
            v_enc = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:encounter_choice\n"
                "## 条目说明\n"
                "- [遭遇] 金币:获得金币\n"
                "## 截图标号\n"
                "1=金币;2=选择\n"
            )
            sm.decide(v_enc)
            self.assertFalse(sm.ctx.target_committed)
            # 进入 1-7 备战看到真实棋盘（3 个连击 vs 1 个少女乐队），即使分差 < 30 也应立即切回连击
            v_prep = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 1-7,小队生命 61,金币 30,等级 4,经验 0/8,上场 4/4\n"
                "- 前台:1号 星期日 1星(2费、前后台) (0.410,0.451);2号 那刻夏 1星(1费、前台) (0.470,0.451);3号 镜流 1星(3费、前后台) (0.530,0.451);4号 知更鸟 1星(2费、前台) (0.590,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
            )
            sm.decide(v_prep)
            self.assertEqual(sm.ctx.target_trait, "连击")
            self.assertTrue(sm.ctx.target_committed)

    def test_buy_exp_batches_and_skips_other_trait_when_committed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6), QuestTarget("持续伤害", 7)), lock_target="连击")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 1-8,小队生命 50,金币 62,等级 5,经验 0/20,上场 5/5\n"
                "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451);2号 镜流 1星(3费、前后台) (0.470,0.451);3号 星期日 1星(2费、前后台) (0.530,0.451)\n"
                "- 后台:1号 白露 1星(2费、后台) (0.322,0.638);2号 刻律德菈 1星(1费、后台) (0.382,0.638)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "商店(刷新 2 金币):1号 桂乃芬 1金币\n"
            )
            _, args = sm.decide(v)
            act = args["actions"][0]
            # 已成型 5/6 连击时不再买无关的桂乃芬，且一次合批买多次经验
            self.assertEqual(act["type"], "buy_exp")
            self.assertGreaterEqual(act["times"], 3)

    def test_spotlight_choice_picks_card_drags_carry_and_no_status_label_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:spotlight_choice\n"
                "## 最近确认的局面数字(非本界面实时读数)\n"
                "节点 1-9,小队生命 最后确认 35,金币 最后确认 42,等级 6,经验 16/40,上场 6/6\n"
                "阵容:前台 星期日、那刻夏、镜流、知更鸟;后台 白露、刻律德菈\n"
                "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
                "## 截图标号\n"
                "1=返回备战界面;2=选择一个角色获得主角光环;3=1刷新还剩8次;4=终结精英;5=弒君王储;6=确认\n"
            )
            _, args = sm.decide(v)
            acts = args["actions"]
            # 不能点标号 3（「1刷新还剩8次」状态文字），应选卡 + 拖主 C 那刻夏(front 2) 到主角空位 + wait + 点确认
            self.assertEqual([a["type"] for a in acts], ["click", "drag", "wait", "click"])
            self.assertNotEqual(acts[0].get("mark"), 3)
            self.assertAlmostEqual(acts[1]["x"], 0.474, places=3)
            self.assertAlmostEqual(acts[1]["x2"], 0.500, places=3)
            self.assertAlmostEqual(acts[1]["y2"], 0.407, places=3)

    def test_deploy_filler_skips_same_name_unit_already_on_board(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 1-9,小队生命 35,金币 55,等级 6,经验 4/40,上场 5/6\n"
                "- 前台:1号 星期日 1星(2费、前后台) (0.410,0.451);2号 那刻夏 1星(1费、前台) (0.470,0.451);3号 镜流 1星(3费、前后台) (0.530,0.451);4号(空) (0.590,0.451)\n"
                "- 后台:1号 白露 1星(后台) (0.352,0.638);2号 刻律德菈 1星(1费、后台) (0.411,0.638);3号(空) (0.470,0.638)\n"
                "- 备战席:1号 知更鸟 1星(2费、前台) (0.229,0.845);2号 星期日 1星(2费、前后台) (0.293,0.845);3号 白露 1星(2费、后台) (0.358,0.845)\n"
            )
            _, args = sm.decide(v)
            act = args["actions"][0]
            self.assertEqual(act["type"], "move")
            # 跳过备战席上已上场的星期日/白露，选知更鸟
            self.assertEqual(act["index"], 1)

    def test_prepare_clears_bench_overflow_before_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "- 界面提示「备战席已满」:多出来的角色暂放在「出战」按钮左边,这时点出战不会开始战斗。\n"
                "节点 1-9,小队生命 35,金币 0,等级 7,经验 16/52,上场 7/7\n"
                "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451)\n"
                "- 备战席:1号 波提欧 1星(1费、前台) (0.229,0.845);2号 桂乃芬 1星(1费、前后台) (0.293,0.845);3号 白露 1星(2费、后台) (0.358,0.845);4号 星期日 1星(2费、前后台) (0.424,0.845);5号 镜流 1星(3费、前后台) (0.489,0.845);6号 刻律德菈 1星(1费、后台) (0.553,0.845);7号 长夜月 1星(1费、前后台) (0.619,0.845);8号 赛飞儿 1星(1费、后台) (0.684,0.845);9号 瓦尔特 1星(1费、前后台) (0.749,0.845)\n",
                tool=(
                    "## 执行结果\n"
                    "- 出战:没有出战:游戏提示「备战席已满」,多出来的角色暂放在「出战」按钮左边\n"
                    "## 现在的界面\n"
                    "程序判断的界面类型:prepare\n"
                ),
            )
            _, args = sm.decide(v)
            act = args["actions"][0]
            self.assertEqual(act["type"], "sell")
            self.assertEqual(act["zone"], "bench")
            self.assertIn(act["index"], (1, 2, 7, 8, 9))

    def test_take_from_seen_box_and_low_hp_upgrade_roll(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v_box = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "### 备战席里还没开的道具(程序看过的选项)\n"
                "- 备战席2号 简易武装箱:幸运星、生命之花、量产型装甲、轮滑鞋\n"
                "节点 2-4,小队生命 24,金币 10,等级 7,经验 0/52,上场 7/7\n"
                "- 前台:1号 那刻夏 1星(1费、前台) (0.410,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845);2号 道具(可开启) (0.293,0.845)\n"
                "装备栏(右上角):1号 生命之花(简易装备) (0.961,0.230)\n"
            )
            _, args = sm.decide(v_box)
            act = args["actions"][0]
            self.assertEqual(act["type"], "take")
            self.assertEqual((act["index"], act["text"]), (2, "轮滑鞋"))

            # 领取成功后增量文本仍残留 messages[0] 的旧清单时，不应重复 take 同一空箱
            v_after = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "### 备战席里还没开的道具(程序看过的选项)\n"
                "- 备战席4号 简易武装箱:量产型装甲、生命之花、以太钻头、轮滑鞋\n"
                "节点 2-1,小队生命 14,金币 17,等级 7,经验 0/52,上场 8/8\n"
                "- 前台:1号 那刻夏 1星(1费、前台) (0.410,0.451)\n"
                "- 备战席:4号(空) (0.424,0.845)\n",
                tool=(
                    "## 执行结果\n"
                    "- 从备战席4号的道具里拿「轮滑鞋」:拿到 轮滑鞋(来自简易武装箱)\n"
                    "## 现在的界面\n"
                    "程序判断的界面类型:prepare\n"
                ),
            )
            _, args_after = sm.decide(v_after)
            self.assertNotEqual(args_after["actions"][0]["type"], "take")

            # 人数已满 6/6 且 2 位面低血量有金币时，继续刷新追升星
            v_roll = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-7,小队生命 3,金币 22,等级 8,经验 0/68,上场 6/8\n"
                "- 前台:1号 那刻夏 1星(1费、前台) (0.410,0.451);2号 星期日 1星(2费、前后台) (0.470,0.451);3号 镜流 1星(3费、前后台) (0.530,0.451);4号 知更鸟 1星(2费、前台) (0.590,0.451)\n"
                "- 后台:1号 白露 1星(2费、后台) (0.322,0.638);2号 刻律德菈 1星(1费、后台) (0.382,0.638);3号 寒鸦 1星(4费、后台) (0.442,0.638)\n"
                "商店(刷新 2 金币):1号 桂乃芬 1金币\n"
            )
            _, args_roll = sm.decide(v_roll)
            self.assertEqual(args_roll["actions"][0]["type"], "refresh")

    def test_unreadable_gold_does_not_loop_buy_exp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("少女乐队", 4),), lock_target="少女乐队")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 1-9,小队生命 26,金币 9,等级 7,经验 8/52,上场 8/8\n"
                "- 前台:1号 乱破 1星(3费、后台) (0.410,0.451);2号 火花 1星(1费、前后台) (0.470,0.451)\n",
                tool=(
                    "## 执行结果\n"
                    "- 买经验 ×2:现在 7 级\n"
                    "## 现在的界面\n"
                    "程序判断的界面类型:prepare\n"
                    "节点 1-9,小队生命 26,金币 认不出,等级 7,经验 16/52,上场 8/8\n"
                ),
            )
            _, args = sm.decide(v)
            self.assertNotIn(args["actions"][0]["type"], ("buy_exp", "refresh"))

    def test_emblem_equip_receipt_parses_gave_to_unit_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("星间旅人", 6),), lock_target="星间旅人")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 1-2,小队生命 82,金币 10,等级 3,经验 0/4,上场 3/3\n"
                "- 前台:1号 波提欧 1星(1费、前台) (0.410,0.451);2号 那刻夏 1星(1费、前台) (0.470,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845)\n",
                tool=(
                    "## 执行结果\n"
                    "- 装备 2号 → 前台2号:星间旅人星徽 给了 那刻夏\n"
                    "## 现在的界面\n"
                    "程序判断的界面类型:prepare\n"
                ),
            )
            sm.decide(v)
            self.assertIn("那刻夏", sm.ctx.equipped_emblems.get("星间旅人", set()))
            self.assertEqual(sm._board_trait_count(v, "星间旅人"), 2)

    def test_full_equip_host_skipped_after_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("星间旅人", 6),), lock_target="星间旅人")
            board_txt = (
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 2-6,小队生命 11,金币 10,等级 7,经验 0/52,上场 2/7\n"
                "- 前台:1号 大黑塔 2星(2费、前台) (0.410,0.451);2号 波提欧 1星(1费、前台) (0.470,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
                "装备栏(右上角):1号 热血沸腾拳(进阶装备) (0.961,0.230)\n"
            )
            # 第一次给大黑塔穿
            _, a1 = sm.decide(_msg(board_txt))
            self.assertEqual(a1["actions"][0]["index"], 1)
            # 回执提示装备栏没有变化/已满后，下次自动改穿给波提欧
            _, a2 = sm.decide(
                _msg(
                    board_txt,
                    tool=(
                        "## 执行结果\n"
                        "- 装备 1号 → 前台1号(热血沸腾拳):装备栏没有变化,可能没装上(角色的装备可能已经满了)\n"
                        "## 现在的界面\n"
                        "程序判断的界面类型:prepare\n"
                    ),
                )
            )
            self.assertEqual(a2["actions"][0]["type"], "equip")
            self.assertEqual(a2["actions"][0]["index"], 2)

    def test_tea_break_submenu_clicks_confirm_even_when_grey_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp)
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:tea_break\n"
                "「确认」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
                "## 截图标号\n"
                "1=W2-6;2=返回备战界面;3=10;4=享用茶歇;5=1;6=美餐时间;7=回复20小队生命值;8=确认;9=返回\n",
                tool=(
                    "## 执行结果\n"
                    "- 点击「美餐时间」\n"
                    "## 现在的界面\n"
                    "程序判断的界面类型:tea_break\n"
                ),
            )
            _, args = sm.decide(v)
            act = args["actions"][0]
            self.assertEqual(act["type"], "click")
            self.assertEqual(act["mark"], 8)

            # 领取茶歇奖励页点击「开启」
            v_claim = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:tea_break\n"
                "## 截图标号\n"
                "1=W2-6;2=返回备战界面;3=领取茶歇奖励;4=开启\n"
            )
            _, args_claim = sm.decide(v_claim)
            self.assertEqual(args_claim["actions"][0]["type"], "click")
            self.assertEqual(args_claim["actions"][0]["mark"], 4)

    def test_rail_shop_and_spotlight_info_close_coords_match_verified(self) -> None:
        from cwagent.trait_quest import state_machine as tq_sm

        self.assertEqual(tq_sm.BLACK_MARKET_CLOSE, (0.006, 0.011))
        self.assertEqual(tq_sm.SPOTLIGHT_INFO_CLOSE, (0.970, 0.060))
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp)
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:rail_shop\n"
                "## 截图标号\n"
                "1=星穹列车，跃迁！\n"
            )
            _, args = sm.decide(v)
            act = args["actions"][0]
            self.assertEqual(act["type"], "click")
            self.assertEqual((act["x"], act["y"]), (0.006, 0.011))

    def test_overlay_popups_dance_ranger_dragon_bond_garden_hack(self) -> None:
        def _assert_no_mark_after_first(acts: list[dict]) -> None:
            for a in acts[1:]:
                self.assertNotIn("mark", a, f"非首项禁止使用 mark: {acts}")

        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp)
            # 1) dance: 实机混入「备战阶段」「后台区域」且官方条目含花火/大丽花 -> 逐个单点角色 mark，最后确认
            v_dance = _msg(
                "## 条目说明\n"
                "- [角色] 花火:2费\n"
                "- [角色] 大丽花:3费\n"
                "## 当前界面\n"
                "程序判断的界面类型:dance\n"
                "请选择2名共舞的角色\n"
                "「确认选择」按钮现在是灰色的(还没选够,点了没用):先选中选项再确认。\n"
                "## 截图标号\n"
                "1=备战阶段;2=梦境交织;8=花火;9=大丽花;18=后台区域;19=确认选择\n"
            )
            _, a1 = sm.decide(v_dance)
            self.assertEqual(len(a1["actions"]), 1)
            self.assertIn(a1["actions"][0]["mark"], {8, 9})

            _, a2 = sm.decide(v_dance)
            self.assertEqual(len(a2["actions"]), 1)
            self.assertIn(a2["actions"][0]["mark"], {8, 9})
            self.assertNotEqual(a2["actions"][0]["mark"], a1["actions"][0]["mark"])

            v_dance_ready = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:dance\n"
                "## 截图标号\n"
                "8=花火;9=大丽花;19=确认选择\n"
            )
            _, a3 = sm.decide(v_dance_ready)
            self.assertEqual(a3["actions"][0]["mark"], 19)

            # 2) ranger: 选中候选并确认（第 2 项不得使用 mark）
            v_ranger = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:ranger\n"
                "## 截图标号\n"
                "1=波提欧;2=知更鸟;3=确认选择\n"
            )
            _, args_r = sm.decide(v_ranger)
            _assert_no_mark_after_first(args_r["actions"])
            self.assertEqual(args_r["actions"][0]["type"], "click")
            self.assertEqual(args_r["actions"][-1]["type"], "click_text")
            self.assertEqual(args_r["actions"][-1]["text"], "确认选择")

            # 3) dragon_bond: 优先目标羁绊（第 2 项不得使用 mark）
            v_db = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:dragon_bond\n"
                "## 截图标号\n"
                "1=召唤;2=治疗;3=连击;4=反击;5=确认选择\n"
            )
            _, args_db = sm.decide(v_db)
            _assert_no_mark_after_first(args_db["actions"])
            self.assertEqual(args_db["actions"][0]["mark"], 3)
            self.assertEqual(args_db["actions"][1]["text"], "确认选择")

            # 4) garden: 按奇美拉坐标选择输出词条更高的一张
            v_garden = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:garden\n"
                "## 程序读到的奇美拉\n"
                "1. 奇美拉甲 (0.330,0.372):生命值提高\n"
                "2. 奇美拉乙 (0.540,0.372):幸运一击与暴击伤害提高\n"
                "## 截图标号\n"
                "1=确认选择\n"
            )
            _, args_g = sm.decide(v_garden)
            _assert_no_mark_after_first(args_g["actions"])
            self.assertEqual(args_g["actions"][0]["x"], 0.54)
            self.assertEqual(args_g["actions"][1]["text"], "确认选择")

            # 5) hack: 优先数据拷贝
            v_hack = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:hack\n"
                "## 截图标号\n"
                "1=破解芯片;2=数据拷贝;3=确认选择\n"
            )
            _, args_h = sm.decide(v_hack)
            _assert_no_mark_after_first(args_h["actions"])
            self.assertEqual(args_h["actions"][0]["mark"], 2)
            self.assertEqual(args_h["actions"][1]["text"], "确认选择")

            # 6) clara_mod / privilege_choice / mentor / equipment_reward 不再暂停且后续项不用 mark
            for scr in ("clara_mod", "privilege_choice", "mentor", "equipment_reward"):
                v_s = _msg(
                    f"## 当前界面\n程序判断的界面类型:{scr}\n## 截图标号\n1=选项A;2=确认选择\n"
                )
                _, args_s = sm.decide(v_s)
                _assert_no_mark_after_first(args_s["actions"])
                self.assertNotEqual(args_s["actions"][0]["type"], "pause", scr)

    def test_engine_record_result_and_all_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = TraitQuestConfig(
                targets=(QuestTarget("少女乐队", 4),),
                state_path=str(Path(tmp) / "state.json"),
                stop_when_all_done=True,
            )
            engine.reset_machine(cfg=cfg, progress=QuestProgressStore(path=Path(tmp) / "state.json", cfg=cfg))
            self.assertFalse(engine.all_quests_done())
            res = engine.record_run_result(
                outcome="通关",
                summary={"lineup": {"traits": [{"name": "少女乐队", "count": 4, "tier": 4}]}},
                difficulty="A6-1",
                run_id="run_test",
            )
            self.assertEqual(res["newly_done"], ["少女乐队:4"])
            self.assertTrue(engine.all_quests_done())
            self.assertEqual(engine.build_llm_quest_prompt(), "")

    def test_build_llm_quest_prompt_lists_unfinished_and_skips_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = TraitQuestConfig(
                targets=(QuestTarget("少女乐队", 4), QuestTarget("小小巨人", 5)),
                state_path=str(Path(tmp) / "state.json"),
                stop_when_all_done=True,
            )
            store = QuestProgressStore(path=Path(tmp) / "state.json", cfg=cfg)
            store.record_run_result(
                cfg=cfg,
                outcome="通关",
                final_traits={"少女乐队": 4},
                observed_max_traits={"少女乐队": 4},
                active_trait="少女乐队",
                difficulty="A6-1",
                run_id="r1",
            )
            engine.reset_machine(cfg=cfg, progress=store)
            prompt = engine.build_llm_quest_prompt()
            self.assertIn("小小巨人 5档", prompt)
            self.assertIn("成员:[", prompt)
            self.assertIn("2/3 位面或残局接管", prompt)
            self.assertNotIn("少女乐队 4档", prompt)
            self.assertIn("进度 1/2", prompt)

            raw_sys = (
                "你在自主游玩。目标是通关,并尽量少掉血。\n\n"
                "## 你看到的内容\n\n"
                "经 MCP 接入的外部 agent 保留整局对话。\n\n"
                "## 查资料\n"
                "- guides:查攻略\n"
                "- guide:全文\n"
                "- memory:查经验\n"
                "- trait:查羁绊\n\n"
                "攻略是玩家实战分享的完整阵容。...\n\n"
                "## 攻略目录\n\n同一主 C 的排在一起。\n\n(攻略没有开启)\n\n"
                "## 规则卡\n规则正文"
            )
            opt = engine.optimize_system_for_trait_quest(raw_sys, prompt, use_guides=False, use_memories=False)
            self.assertLess(opt.index("本局核心目标"), opt.index("## 你看到的内容"))
            self.assertNotIn("经 MCP 接入的外部 agent", opt)
            self.assertNotIn("(攻略没有开启)", opt)
            self.assertNotIn("- guides:", opt)
            self.assertNotIn("- memory:", opt)
            self.assertIn("- trait:查羁绊", opt)

            # trait_quest 按需挂载攻略时：列出目标对应攻略编号，保留 lookup guides/guide，但裁掉全量攻略目录
            from types import SimpleNamespace

            fake_guides = SimpleNamespace(
                guides=[
                    SimpleNamespace(code="G10", title="【5小小巨人】测试攻略", traits=["小小巨人"]),
                    SimpleNamespace(code="G22", title="【7持续伤害】测试攻略", traits=["持续伤害"]),
                ]
            )
            pg = engine.build_llm_quest_prompt(compact=True, vision_mode="auto", guides=fake_guides)
            self.assertIn("G10:【5小小巨人】测试攻略", pg)
            self.assertNotIn("G22:", pg)
            self.assertIn("选定目标后必须选攻略并挂上", pg)
            self.assertIn("guide", pg)
            opt_g = engine.optimize_system_for_trait_quest(
                raw_sys, pg, use_guides=False, has_guides=True, use_memories=False, compact=True
            )
            self.assertIn("- guides:查攻略", opt_g)
            self.assertIn("- guide:全文", opt_g)
            self.assertNotIn("## 攻略目录", opt_g)
            self.assertNotIn("(攻略没有开启)", opt_g)
            self.assertIn("2 个生存位", pg)
            self.assertIn("昔涟", pg)
            self.assertIn("永动机", pg)
            self.assertIn("主角光环优先按已挂攻略决定", pg)
            self.assertIn("spotlight_replace", pg)
            self.assertIn("绝不能以「现在没利息档」为由花光钱", pg)
            self.assertIn("非攻略/非目标羁绊卡原则上不买", pg)
            self.assertIn("初始发到手的角色 + 开局第一页商店（不要刷新！）", pg)
            self.assertIn("不要盲目锁死攻略", pg)
            self.assertIn("红点/红框即表示站位摆错", pg)
            self.assertIn("刻律德菈", pg)
            self.assertIn("备战席上用不到的无关角色趁早卖掉换金币吃利息", pg)
            self.assertIn("星徽不能装给原本已有该羁绊的角色", pg)

            # trait_quest 按需挂载记忆时：compact 下保留 lookup memory，裁掉整段通用经验以省显存
            mem_sys = raw_sys.replace("## 规则卡", "## 通用经验\n一大段通用经验内容\n\n## 规则卡")
            opt_m = engine.optimize_system_for_trait_quest(
                mem_sys, pg, use_guides=False, has_guides=True, use_memories=False, has_memories=True, compact=True
            )
            self.assertIn("- memory:查经验", opt_m)
            self.assertNotIn("## 通用经验", opt_m)

            # compact=True 时替换长规则卡并包含精简上下文与 3 件装备上限提醒
            long_sys = raw_sys + "\n超长规则段落" * 800
            opt_c = engine.optimize_system_for_trait_quest(
                long_sys,
                engine.build_llm_quest_prompt(compact=True),
                use_guides=False,
                use_memories=False,
                compact=True,
            )
            self.assertIn("最多装3件装备", opt_c)
            self.assertIn("精简上下文已开启", opt_c)
            self.assertNotIn("超长规则段落", opt_c)
            self.assertLess(len(opt_c), len(long_sys))

            # vision_mode="auto" 提示与 should_send_image 规则校验
            p_auto = engine.build_llm_quest_prompt(compact=True, vision_mode="auto")
            self.assertIn("以客户端结构化识别为准", p_auto)
            from cwagent.orchestrator.vision_policy import should_send_image

            self.assertTrue(should_send_image("always", screen="prepare", text="正常", results=[]))
            self.assertFalse(should_send_image("auto", screen="prepare", text="正常局面", results=["买商店第 1 格"]))
            self.assertFalse(
                should_send_image(
                    "auto",
                    screen="prepare",
                    text="阵容(格子编号从左到右、从 1 开始;「认不出」表示有角色但没认出是谁):\n前台:1号 黑天鹅",
                    results=["买商店第 1 格"],
                )
            )
            self.assertTrue(should_send_image("auto", screen="prepare", text="前台1号 认不出", results=[]))
            self.assertTrue(should_send_image("auto", screen="prepare", text="正常", results=["装备失败:已满"]))
            self.assertTrue(should_send_image("auto", screen="other", text="未知弹窗", results=[]))
            self.assertTrue(should_send_image("auto", screen="prepare", text="正常", results=[], look_only=True))
            self.assertFalse(should_send_image("off", screen="prepare", text="认不出", results=[]))
            self.assertTrue(should_send_image("off", screen="prepare", text="正常", results=[], has_zoom=True))

            import importlib.util

            if importlib.util.find_spec("pydantic") is not None:
                from cwagent.config import ModelEndpoint

                ep = ModelEndpoint(name="t", format="openai")
                self.assertIsInstance(ep.session_id, str)

    def test_build_llm_quest_prompt_ranks_and_filters_guides_by_final_trait_count(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        from cwagent.trait_quest import engine

        with tempfile.TemporaryDirectory() as tmp:
            machine = self._make_sm(tmp, targets=(QuestTarget("治疗", 6), QuestTarget("群攻", 6)))
            fake_guides = SimpleNamespace(
                guides=[
                    SimpleNamespace(
                        code="G6",
                        title="【1巡海游侠3小小巨人】特别的爱",
                        traits=["群攻", "小小巨人"],
                        stage_traits={"final": [{"name": "群攻", "count": 2}, {"name": "小小巨人", "count": 3}]},
                    ),
                    SimpleNamespace(
                        code="G9",
                        title="【1巡海游侠4群攻】核爆大黑塔",
                        traits=["群攻", "巡海游侠"],
                        stage_traits={"final": [{"name": "群攻", "count": 4}, {"name": "巡海游侠", "count": 1}]},
                    ),
                    SimpleNamespace(
                        code="G22",
                        title="【7持续伤害3奇兽花园】海瑟音dot",
                        traits=["持续伤害", "治疗"],
                        stage_traits={"final": [{"name": "持续伤害", "count": 7}, {"name": "治疗", "count": 2}]},
                    ),
                ]
            )
            with patch.object(engine, "get_machine", return_value=machine):
                prompt = engine.build_llm_quest_prompt(guides=fake_guides)
            self.assertNotIn("G22", prompt)
            self.assertIn("无≥4治疗专属攻略", prompt)
            self.assertIn("G9(4群攻):【1巡海游侠4群攻】核爆大黑塔", prompt)
            self.assertNotIn("G6(2群攻)", prompt)
            self.assertIn("3-7 最终首领未达标直接重开", prompt)

    def test_final_boss_3_7_without_quest_met_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_sm(tmp, targets=(QuestTarget("连击", 6),), lock_target="连击")
            v = _msg(
                "## 当前界面\n"
                "程序判断的界面类型:prepare\n"
                "节点 3-7,小队生命 60,金币 0,等级 8,经验 0/40,上场 2/8\n"
                "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451);2号 灵砂 1星(1费、前后台) (0.470,0.451)\n"
                "- 备战席:1号(空) (0.229,0.845)\n"
            )
            _, args = sm.decide(v)
            self.assertTrue(sm.ctx.want_restart)
            self.assertEqual(args["actions"][0]["type"], "key")
            self.assertEqual(args["actions"][0]["key"], "escape")

    def test_llm_quest_prompt_thinking_budget_by_compact_mode(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            machine = self._make_sm(tmp, targets=(QuestTarget("连击", 6),))
            with patch.object(engine, "get_machine", return_value=machine):
                prompt_full = engine.build_llm_quest_prompt(compact=False, vision_mode="always")
                prompt_compact = engine.build_llm_quest_prompt(compact=True, vision_mode="auto")
            self.assertNotIn("≤120 字", prompt_full)
            self.assertNotIn("≤120 字", prompt_compact)
            self.assertIn("关键节点", prompt_full)
            self.assertIn("先简短核算经济/利息", prompt_compact)

    def test_vision_policy_auto_cues(self) -> None:
        from cwagent.orchestrator.vision_policy import should_send_image

        # 常规备战且无异常 -> auto 不发图，always 必发图
        self.assertFalse(
            should_send_image("auto", screen="prepare", text="前台: 1号 那刻夏 2星", results=["买到 刻律德菈"])
        )
        self.assertTrue(
            should_send_image("always", screen="prepare", text="前台: 1号 那刻夏 2星", results=["买到 刻律德菈"])
        )
        # OCR 异常文案或动作没生效 -> auto 自动补图
        self.assertTrue(
            should_send_image("auto", screen="prepare", text="备战席: 1号 没读出", results=[])
        )
        self.assertTrue(
            should_send_image("auto", screen="prepare", text="商店: 1号 佩拉", results=["refresh 没生效"])
        )


if __name__ == "__main__":
    unittest.main()
