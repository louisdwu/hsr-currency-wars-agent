"""Tests for built-in cwagent.rulebot package and in-process LLM adapter."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

# Allow running via `python3 -m unittest` without installing editable wheel
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cwagent.rulebot import adapter, engine, is_rulebot_model  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _reset_state(run_id: str = "test_run") -> None:
    engine._MARKS_CACHE.clear()
    engine._ENTRY_CACHE.clear()
    engine._BOX_CACHE.clear()
    engine._BOARD_CACHE.clear()
    engine._BOARD_CACHE_NODE = ""
    engine._FAILED_DEPLOY_NAMES.clear()
    engine._FAILED_COMPOSES.clear()
    engine._UNCONFIRMED_COMPOSES.clear()
    engine._RAIL_OPENED_NODES.clear()
    engine._ROLL_COUNTS.clear()
    engine._ENCOUNTER_NODES.clear()
    engine._FULL_EQUIP_SLOTS.clear()
    engine._FAILED_EQUIP_ITEMS.clear()
    engine._RAIL_CLICKED_LABELS.clear()
    engine._CHOICE_SELECTED.clear()
    engine._GENERIC_TRIED_MARKS.clear()
    engine._SUPPLY_GROUPS_CACHE.clear()
    engine._SUPPLY_TRIED_LABELS.clear()
    engine._BOUGHT_DOT_ROLES.clear()
    engine._SOLD_RAIL_ROLES.clear()
    engine._SPOTLIGHT_REFRESH_USED = 0
    engine._SCREEN_STREAK_KEY = ""
    engine._SCREEN_STREAK_COUNT = 0
    engine._SUPPLY_CONFIRM_STREAK = 0
    engine._LAST_SCREEN = ""
    engine._ACTIVE_WIN_RATE_FIRST = False
    engine._TQ_PENDING_RESELECT = False
    engine._TQ_SP_CHECKED_NODES.clear()
    engine._TQ_LAST_RUN_ID = run_id


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class RulebotAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        _reset_state()

    def test_is_rulebot_model(self) -> None:
        self.assertTrue(is_rulebot_model("cw-rule-bot"))
        self.assertTrue(is_rulebot_model("builtin:rulebot"))
        self.assertTrue(is_rulebot_model("rulebot"))
        self.assertFalse(is_rulebot_model("gpt-4o"))
        self.assertFalse(is_rulebot_model(None))

    def test_all_fixtures_protocol_valid(self) -> None:
        cases = [
            ("supply_stuck.json", "supply"),
            ("other_stuck.json", "other"),
            ("other_dialogue.json", "other"),
            ("prepare_a59_late.json", "prepare"),
            ("prepare_a59_early.json", "prepare"),
            ("prepare_turn_guard.json", "prepare"),
            ("spotlight_choice.json", "spotlight_choice"),
            ("difficulty_screen.json", "difficulty"),
        ]
        for fn, scr in cases:
            with self.subTest(fixture=fn):
                _reset_state(fn)
                d = _load_fixture(fn)
                tn, ta = engine.decide(d["messages"], d.get("tools") or [])
                self.assertEqual(tn, "act")
                actions = ta.get("actions") or []
                self.assertGreaterEqual(len(actions), 1)
                self.assertLessEqual(len(actions), 12)
                for i, a in enumerate(actions):
                    if i > 0:
                        self.assertNotIn("mark", a)
                    if scr != "prepare":
                        self.assertNotIn(a.get("type"), engine._PREPARE_ONLY_ACTIONS)

    def test_prepare_a59_late_crafts_equips_and_rolls(self) -> None:
        d = _load_fixture("prepare_a59_late.json")
        _, ta = engine.decide(d["messages"], d.get("tools") or [])
        types = [a["type"] for a in ta["actions"]]
        self.assertIn("compose", types)
        self.assertIn("equip", types)
        rolls = [a for a in ta["actions"] if a["type"] == "roll"]
        self.assertEqual(len(rolls), 1)
        self.assertEqual(rolls[0].get("stop_min_cost"), 0)

    def test_spotlight_choice_avoids_enemy_difficulty(self) -> None:
        d = _load_fixture("spotlight_choice.json")
        _, ta = engine.decide(d["messages"], d.get("tools") or [])
        self.assertEqual(ta["actions"][0]["type"], "click")
        self.assertAlmostEqual(ta["actions"][0]["y"], 0.714, delta=0.01)

    def test_other_stuck_avoids_title(self) -> None:
        d = _load_fixture("other_stuck.json")
        _, ta = engine.decide(d["messages"], d.get("tools") or [])
        self.assertEqual(ta["actions"][0]["text"], "我需要鸽鸽的帮助。")

    def test_win_rate_first_suppresses_temp_quest_boosts(self) -> None:
        engine._ACTIVE_WIN_RATE_FIRST = True
        with mock.patch.object(
            engine,
            "_tq_load",
            return_value={
                "enabled": True,
                "quests": {"privilege_card_2": {"enabled": True, "done": 0, "target": 2}},
            },
        ):
            self.assertEqual(engine._tq_score_boost("优势火力论 特权赋予卡"), 0)

    def test_restore_rejects_placeholder_names(self) -> None:
        slot = engine.UnitSlot(zone="front", index=1, name="认不出", stars=2, cost=1, empty=False)
        out = engine._restore_unknown_board_slots(
            "front", [slot], [], [], ["认不出的角色"], set(), allow_recent=True, spotlight_owner=""
        )
        self.assertEqual(out[0].name, "认不出")

    def test_supply_and_other_circuit_breakers(self) -> None:
        msg = "## 现在的界面\n程序判断的界面类型:supply\n## 截图标号\n1=返回备战界面;2=确认\n"
        msgs = [
            {"role": "user", "content": msg},
            {"role": "tool", "content": "点击「确认」"},
            {"role": "tool", "content": "点击「确认」"},
        ]
        seen = []
        for _ in range(12):
            _, ta = engine.decide(msgs, [])
            seen.append(ta["actions"][0]["type"])
            if seen[-1] == "pause":
                break
        self.assertIn("click", seen)
        self.assertEqual(seen[-1], "pause")

    def test_is_adv_equip_excludes_diamonds_and_materials(self) -> None:
        self.assertFalse(engine._is_adv_equip("红钻", "钻石"))
        self.assertFalse(engine._is_adv_equip("蓝钻", "钻石"))
        self.assertFalse(engine._is_adv_equip("红钻", ""))
        self.assertFalse(engine._is_adv_equip("蓝钻", ""))
        self.assertFalse(engine._is_adv_equip("折叠小刀", "简易装备"))
        self.assertFalse(engine._is_adv_equip("轮滑鞋", "阿哈装备"))
        self.assertFalse(engine._is_adv_equip("破解芯片", "拖给银狼LV.999才生效"))
        self.assertFalse(engine._is_adv_equip("垃圾袋", "其他"))
        self.assertTrue(engine._is_adv_equip("火力风暴潮", "进阶装备"))
        self.assertTrue(engine._is_adv_equip("武器大师·特权", "进阶装备"))
        self.assertTrue(engine._is_adv_equip("物质分解液", "进阶装备"))
        self.assertTrue(engine._is_adv_equip("财富宝钻", "宝钻"))
        self.assertTrue(engine._is_adv_equip("金垃圾袋", "其他"))
        self.assertTrue(engine._is_adv_equip("梦境交织星徽", "星徽"))

    def test_equipment_parser_handles_privileged_double_parens(self) -> None:
        msg = (
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 3-1,小队生命 60,金币 55,等级 8,经验 0/60,上场 8/8\n"
            "装备栏(右上角,编号从 1 开始,括号里是坐标):"
            "1号 武器大师·特权(效果翻倍)(进阶装备) (0.961,0.230);"
            "2号 红钻(钻石) (0.961,0.300);"
            "3号 蓝钻(钻石) (0.961,0.371)\n"
        )
        st = engine.parse_conversation([{"role": "user", "content": msg}])
        self.assertEqual(
            st.equipment,
            [
                (1, "武器大师·特权", "进阶装备"),
                (2, "红钻", "钻石"),
                (3, "蓝钻", "钻石"),
            ],
        )

    def test_overflow_equips_skips_diamonds_and_materials(self) -> None:
        msg = (
            "## 当前状态\n### 程序给角色穿上的装备\n- 那刻夏:火力风暴潮、反螺旋舞步、梦境交织星徽\n"
            "## 现在的界面\n程序判断的界面类型:prepare\n"
            "节点 3-2,小队生命 60,金币 40,等级 8,经验 0/60,上场 2/8\n"
            "- 前台:1号 那刻夏 2星(1费、前台) (0.410,0.451);2号 昔涟 2星(4费、前台) (0.470,0.451)\n"
            "- 后台:1号(空) (0.352,0.638)\n"
            "- 备战席:1号(空) (0.229,0.845)\n"
            "装备栏(右上角,编号从 1 开始,括号里是坐标):"
            "1号 红钻(钻石) (0.961,0.230);"
            "2号 蓝钻(钻石) (0.961,0.300);"
            "3号 轮滑鞋(阿哈装备) (0.961,0.371);"
            "4号 垃圾袋(其他) (0.961,0.442);"
            "5号 物质分解液(进阶装备) (0.961,0.513)\n"
            "商店(刷新2金币):1号(空);2号(空);3号(空);4号(空);5号(空)\n"
        )
        _, ta = engine.decide([{"role": "user", "content": msg}], [])
        equipped = [a["text"] for a in ta["actions"] if a["type"] == "equip"]
        self.assertNotIn("红钻", equipped)
        self.assertNotIn("蓝钻", equipped)
        self.assertNotIn("轮滑鞋", equipped)
        self.assertNotIn("垃圾袋", equipped)
        self.assertIn("物质分解液", equipped)

    def test_prepare_a59_early_does_not_equip_blue_diamond(self) -> None:
        d = _load_fixture("prepare_a59_early.json")
        _, ta = engine.decide(d["messages"], d.get("tools") or [])
        equipped = [a["text"] for a in ta["actions"] if a["type"] == "equip"]
        self.assertNotIn("蓝钻", equipped)
        self.assertNotIn("红钻", equipped)

    def test_log_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_p = Path(td) / "rulebot.log"
            log_p.write_bytes(b"a" * 128)
            with (
                mock.patch.object(engine, "_LOG_PATH", log_p),
                mock.patch.object(engine, "_MAX_LOG_BYTES", 64),
            ):
                engine._log("rotated")
            self.assertTrue((Path(td) / "rulebot.log.1").exists())

    def test_concurrent_decide(self) -> None:
        d1 = _load_fixture("prepare_a59_late.json")
        d2 = _load_fixture("other_stuck.json")
        errs: list[Exception] = []

        def worker(payload: dict) -> None:
            try:
                for _ in range(8):
                    tn, ta = engine.decide(payload["messages"], payload.get("tools") or [])
                    assert tn == "act" and ta["actions"]
            except Exception as exc:
                errs.append(exc)

        ts = [threading.Thread(target=worker, args=(d1 if i % 2 == 0 else d2,)) for i in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])

    def test_in_process_complete_rulebot_emits_deltas(self) -> None:
        try:
            from cwagent.llm.base import Message
        except ModuleNotFoundError:
            self.skipTest("pydantic not installed in this Python environment")

        deltas: list[tuple[str, str]] = []
        resp = adapter.complete_rulebot(
            "cw-rule-bot",
            [Message(role="user", content="## 现在的界面\n程序判断的界面类型:difficulty\n## 截图标号\n1=开始对局\n")],
            on_delta=lambda k, v: deltas.append((k, v)),
        )
        self.assertEqual(resp.tool_calls[0].name, "act")
        self.assertEqual(resp.tool_calls[0].arguments["actions"][0]["text"], "开始对局")
        self.assertTrue(any(k == "tool" for k, _ in deltas))

    def test_llm_client_routes_rulebot_in_process(self) -> None:
        try:
            from cwagent.config import ModelEndpoint
            from cwagent.llm.client import complete
        except ModuleNotFoundError:
            self.skipTest("pydantic not installed in this Python environment")

        ep = ModelEndpoint(name="cw-rule-bot", format="rulebot", model="cw-rule-bot")
        resp = complete(
            ep,
            "sys",
            "## 现在的界面\n程序判断的界面类型:difficulty\n## 截图标号\n1=开始对局\n",
        )
        self.assertTrue(resp.raw.get("in_process"))
        self.assertEqual(resp.tool_calls[0].name, "act")
        self.assertEqual(resp.tool_calls[0].arguments["actions"][0]["text"], "开始对局")


if __name__ == "__main__":
    unittest.main()
