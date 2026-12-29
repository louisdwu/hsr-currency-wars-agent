#!/usr/bin/env python3
"""只读对比 runs/ 下不同模型（本地 UD-IQ4_XS、云端 MCP Gemini Helium 等）的对局表现。

用法:
  python3 scripts/compare_models.py --runs-dir runs
  python3 scripts/compare_models.py --remote admin@192.168.1.2 --remote-dir C:\\Games\\hsr-currency-wars-agent\\runs
  python3 scripts/compare_models.py --remote admin@192.168.1.2 --difficulty A6 --include-bots
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import pathlib
import subprocess
import sys
from collections import defaultdict
from typing import Any

BOT_PROFILES = {"cw-rule-bot", "cw-jade-farm", "cw-projector-farm", "cw-trait-quest"}
FAIL_CUES = ("失败", "没有变化", "画面几乎没变", "没找到", "未找到", "错误", "异常", "没装上", "没生效", "未执行", "超时")


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    idx = (len(xs) - 1) * pct / 100.0
    lo, hi = math.floor(idx), math.ceil(idx)
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (idx - lo)


def node_rank(node: str | None) -> float:
    if not node or "-" not in node:
        return 0.0
    try:
        a, b = node.split("-", 1)
        return int(a) * 10 + int(b)
    except ValueError:
        return 0.0


def classify_outcome(raw: str | None) -> str:
    s = (raw or "").strip()
    if any(k in s for k in ("通关", "胜利", "clear", "win")):
        return "通关"
    if any(k in s for k in ("失败", "放弃", "lose", "fail")):
        return "失败"
    return "未完成"


def summarize_run(meta: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    profile = str(meta.get("profile") or meta.get("agent") or "unknown")
    model = str(meta.get("model") or profile)
    effort = str(meta.get("effort") or "-")
    difficulty = str(meta.get("difficulty") or "-")

    decisions = 0
    vision_skipped = 0
    fail_steps = 0
    unknown_hits = 0
    latencies: list[float] = []
    max_node = ""
    max_node_val = 0.0
    outcome = classify_outcome(meta.get("outcome"))

    for st in steps:
        node = st.get("node")
        if isinstance(node, str):
            val = node_rank(node)
            if val >= max_node_val:
                max_node_val = val
                max_node = node
        if outcome == "未完成" and isinstance(st.get("outcome"), dict):
            pass  # 单场战斗结果不代表整局结算
        dec = st.get("decision")
        if dec is not None:
            decisions += 1
            if st.get("vision_skipped"):
                vision_skipped += 1
            if isinstance(dec, dict):
                ms = dec.get("model_s") or dec.get("latency_s")
                if isinstance(ms, (int, float)) and ms > 0:
                    latencies.append(float(ms))
                issues = dec.get("perception_issues")
                if issues:
                    unknown_hits += 1
        results = st.get("results") or []
        if isinstance(results, list) and any(
            isinstance(r, str) and any(c in r for c in FAIL_CUES) for r in results
        ):
            fail_steps += 1
        elif isinstance(st.get("error"), str) and st.get("error"):
            fail_steps += 1

    return {
        "profile": profile,
        "model": model,
        "effort": effort,
        "difficulty": difficulty,
        "outcome": outcome,
        "max_node": max_node or "-",
        "max_node_val": max_node_val,
        "steps": len(steps),
        "decisions": decisions,
        "vision_skipped": vision_skipped,
        "fail_steps": fail_steps,
        "unknown_hits": unknown_hits,
        "latencies": latencies,
    }


def collect_local(runs_dir: pathlib.Path, *, include_bots: bool, diff_filter: str | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not runs_dir.exists():
        return rows
    for d in sorted(runs_dir.iterdir()):
        if not d.is_dir():
            continue
        meta_p = d / "meta.json"
        if not meta_p.exists():
            continue
        try:
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception:
            continue
        profile = str(meta.get("profile") or "")
        if not include_bots and profile in BOT_PROFILES:
            continue
        if diff_filter and diff_filter not in str(meta.get("difficulty") or ""):
            continue
        steps: list[dict[str, Any]] = []
        steps_p = d / "steps.jsonl"
        if steps_p.exists():
            for line in steps_p.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    steps.append(json.loads(line))
                except Exception:
                    continue
        row = summarize_run(meta, steps)
        row["run_id"] = d.name
        rows.append(row)
    return rows


_REMOTE_CODE = r"""
import json, pathlib, sys
runs_dir = pathlib.Path(sys.argv[1])
include_bots = sys.argv[2] == "1"
diff_filter = sys.argv[3] or None
BOT_PROFILES = {"cw-rule-bot", "cw-jade-farm", "cw-projector-farm", "cw-trait-quest"}
FAIL_CUES = ("失败", "没有变化", "画面几乎没变", "没找到", "未找到", "错误", "异常", "没装上", "没生效", "未执行", "超时")

def node_rank(node):
    if not node or "-" not in node:
        return 0.0
    try:
        a, b = node.split("-", 1)
        return int(a) * 10 + int(b)
    except ValueError:
        return 0.0

def classify_outcome(raw):
    s = (raw or "").strip()
    if any(k in s for k in ("通关", "胜利", "clear", "win")):
        return "通关"
    if any(k in s for k in ("失败", "放弃", "lose", "fail")):
        return "失败"
    return "未完成"

out = []
if runs_dir.exists():
    for d in sorted(runs_dir.iterdir()):
        if not d.is_dir():
            continue
        mp = d / "meta.json"
        if not mp.exists():
            continue
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        profile = str(meta.get("profile") or "")
        if not include_bots and profile in BOT_PROFILES:
            continue
        if diff_filter and diff_filter not in str(meta.get("difficulty") or ""):
            continue
        decisions = vision_skipped = fail_steps = unknown_hits = steps_cnt = 0
        latencies = []
        max_node = ""
        max_node_val = 0.0
        sp = d / "steps.jsonl"
        if sp.exists():
            for line in sp.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    st = json.loads(line)
                except Exception:
                    continue
                steps_cnt += 1
                node = st.get("node")
                if isinstance(node, str):
                    val = node_rank(node)
                    if val >= max_node_val:
                        max_node_val = val
                        max_node = node
                dec = st.get("decision")
                if dec is not None:
                    decisions += 1
                    if st.get("vision_skipped"):
                        vision_skipped += 1
                    if isinstance(dec, dict):
                        ms = dec.get("model_s") or dec.get("latency_s")
                        if isinstance(ms, (int, float)) and ms > 0:
                            latencies.append(float(ms))
                        if dec.get("perception_issues"):
                            unknown_hits += 1
                results = st.get("results") or []
                if isinstance(results, list) and any(
                    isinstance(r, str) and any(c in r for c in FAIL_CUES) for r in results
                ):
                    fail_steps += 1
                elif isinstance(st.get("error"), str) and st.get("error"):
                    fail_steps += 1
        out.append({
            "run_id": d.name,
            "profile": profile or str(meta.get("agent") or "unknown"),
            "model": str(meta.get("model") or profile or "unknown"),
            "effort": str(meta.get("effort") or "-"),
            "difficulty": str(meta.get("difficulty") or "-"),
            "outcome": classify_outcome(meta.get("outcome")),
            "max_node": max_node or "-",
            "max_node_val": max_node_val,
            "steps": steps_cnt,
            "decisions": decisions,
            "vision_skipped": vision_skipped,
            "fail_steps": fail_steps,
            "unknown_hits": unknown_hits,
            "latencies": latencies,
        })
print(json.dumps(out, ensure_ascii=True))
"""


def collect_remote(
    host: str, py_exe: str, remote_dir: str, *, include_bots: bool, diff_filter: str | None
) -> list[dict[str, Any]]:
    payload = base64.b64encode(_REMOTE_CODE.encode("utf-8")).decode("ascii")
    flag = "1" if include_bots else "0"
    df = diff_filter or ""
    cmd = f'{py_exe} -c "import base64; exec(base64.b64decode(\'{payload}\').decode())" "{remote_dir}" {flag} "{df}"'
    res = subprocess.run(
        ["ssh", "-o", "ConnectTimeout=10", host, cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return json.loads(res.stdout.strip() or "[]")


def print_table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("未找到符合条件的 LLM 对局记录。")
        return
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[(r["model"], r["effort"])].append(r)

    print("| 模型 | effort | 局数 | 通关 | 通关率 | 均到节点 | 跳过图% | 失败步/局 | 感知问题/局 | 决策耗时 P50/P90 |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for (model, effort), items in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        n = len(items)
        wins = sum(1 for x in items if x["outcome"] == "通关")
        win_rate = f"{wins / n * 100:.0f}%"
        avg_n = int(round(sum(x["max_node_val"] for x in items) / n))
        avg_node = f"{avg_n // 10}-{avg_n % 10}" if avg_n >= 10 else "-"
        tot_dec = sum(x["decisions"] for x in items)
        tot_skip = sum(x["vision_skipped"] for x in items)
        skip_pct = f"{tot_skip / tot_dec * 100:.0f}%" if tot_dec else "-"
        fail_avg = f"{sum(x['fail_steps'] for x in items) / n:.1f}"
        unk_avg = f"{sum(x['unknown_hits'] for x in items) / n:.1f}"
        all_lat = [v for x in items for v in x["latencies"]]
        lat_str = f"{percentile(all_lat, 50):.1f}s/{percentile(all_lat, 90):.1f}s" if all_lat else "-"
        print(
            f"| {model} | {effort} | {n} | {wins} | {win_rate} | {avg_node} | {skip_pct} | {fail_avg} | {unk_avg} | {lat_str} |"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="对比 runs/ 下各模型对局表现")
    parser.add_argument("--runs-dir", default="runs", help="本地 runs 目录")
    parser.add_argument("--remote", default="", help="远端 SSH 主机，如 admin@192.168.1.2")
    parser.add_argument("--remote-py", default=r"C:\Games\hsr-currency-wars-agent\python\python.exe")
    parser.add_argument("--remote-dir", default=r"C:\Games\hsr-currency-wars-agent\runs")
    parser.add_argument("--difficulty", default="", help="按难度子串过滤，如 A6 或 最高")
    parser.add_argument("--include-bots", action="store_true", help="包含纯规则脚本对局")
    args = parser.parse_args()

    if args.remote:
        rows = collect_remote(
            args.remote, args.remote_py, args.remote_dir,
            include_bots=args.include_bots, diff_filter=args.difficulty or None,
        )
    else:
        rows = collect_local(
            pathlib.Path(args.runs_dir),
            include_bots=args.include_bots, diff_filter=args.difficulty or None,
        )
    print_table(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
