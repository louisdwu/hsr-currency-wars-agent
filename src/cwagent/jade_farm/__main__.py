"""独立命令行辅助工具：验证翡翠保底数学、模拟双 buff 对轴刷新、查看 16 羁绊规划。

用法:
    python -m cwagent.jade_farm verify
    python -m cwagent.jade_farm simulate-sync --period 5 --steps 20
    python -m cwagent.jade_farm codes
"""

from __future__ import annotations

import argparse
import json

from .config import VIDEO_16_TRAITS_CODE, VIDEO_REMAINING_8_TRAITS_CODE
from .knowledge import verify_jade_guarantee
from .sync_tracker import RefreshSyncTracker


def _cmd_verify(_args: argparse.Namespace) -> None:
    res = verify_jade_guarantee()
    print(json.dumps(res, ensure_ascii=False, indent=2))


def _cmd_simulate(args: argparse.Namespace) -> None:
    tracker = RefreshSyncTracker(specialist_period=args.period, social_period=2)
    wb_on_board = True
    print(f"模拟采购专员周期={args.period}，社交周期=2，切换对齐={not args.no_toggle}")
    for step in range(1, args.steps + 1):
        advice = tracker.advise(
            water_bird_on_board=wb_on_board,
            has_five_cost_anchor=True,
            allow_toggle=not args.no_toggle,
        )
        if advice.action == "bench_water_bird_and_refresh":
            wb_on_board = False
            tracker.record_toggle()
        elif advice.action == "deploy_water_bird_and_refresh":
            wb_on_board = True
            tracker.record_toggle()
        hit = tracker.record_refresh(water_bird_on_board=wb_on_board, has_five_cost_anchor=True)
        flag = " ★必出翡翠!" if hit["guaranteed_jade"] else ""
        print(
            f"刷新 #{step:02d} | 水鸟在场={str(wb_on_board):5s} | "
            f"动作={advice.action:30s} | spec={tracker.spec_count}/{args.period} "
            f"soc={tracker.soc_count}/2{flag}"
        )
    print(f"总刷新={tracker.total_refreshes}, 必出翡翠次数={tracker.guaranteed_hits}, 切换次数={tracker.toggles_done}")


def _cmd_codes(_args: argparse.Namespace) -> None:
    print("16 羁绊阵容码:")
    print(VIDEO_16_TRAITS_CODE)
    print("\n剩下的八个羁绊:")
    print(VIDEO_REMAINING_8_TRAITS_CODE)


def main() -> None:
    ap = argparse.ArgumentParser(prog="cwagent.jade_farm", description="三星翡翠速刷引擎辅助 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_verify = sub.add_parser("verify", help="验证 5 费中与知更鸟•晴歌共享羁绊的唯一角色是否为翡翠")
    p_verify.set_defaults(func=_cmd_verify)

    p_sim = sub.add_parser("simulate-sync", help="模拟双 buff 刷新对轴周期")
    p_sim.add_argument("--period", type=int, default=5, choices=(5, 7), help="采购专员周期（彩=5，金=7）")
    p_sim.add_argument("--steps", type=int, default=20, help="模拟刷新次数")
    p_sim.add_argument("--no-toggle", action="store_true", help="关闭撤/放水鸟对齐")
    p_sim.set_defaults(func=_cmd_simulate)

    p_codes = sub.add_parser("codes", help="输出视频 BV1pcsE6QEAn 提供的阵容码")
    p_codes.set_defaults(func=_cmd_codes)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
