#!/usr/bin/env python3
"""Analyze RuleBot runtime logs, run archives, and temp_quests.json.

Pure-stdlib CLI supporting local files or read-only SSH collection.
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import pathlib
import re
import subprocess
import sys
from typing import Any

LATENCY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+(\d+(?:\.\d+)?)ms\s+(?:stream=|inproc\b)")
REPORT_LINE_RE = re.compile(r"模型\s+([^,，]+)[,，]\s*难度\s+([^,，]+).*?结果\s+([^,，\n]+)")
NODE_RE = re.compile(r"走到\s+([^,，\s]+)")
ERR_WARN_RE = re.compile(r"\b(?:ERROR|ERR_WARN|WARN|WARNING|Traceback|Exception)\b", re.IGNORECASE)
TAG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+([A-Z_]+)\b")

# Quests whose `done` count represents unique items stored in `seen`
SEEN_TRACKED_HINTS = ("distinct", "不同的", "partners")


def percentile(sorted_vals: list[int], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return float(sorted_vals[lo])
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (rank - lo)


def classify_outcome(raw: str) -> str:
    s = raw.strip()
    if "通关" in s:
        return "win"
    if "失败" in s:
        return "loss"
    if "max_steps" in s:
        return "max_steps"
    if "stopped" in s:
        return "stop"
    if "pause" in s:
        return "pause"
    return "other"


def analyze_log_text(text: str) -> dict[str, Any]:
    latencies: list[int] = []
    counts = {
        "TURN_GUARD_READY": 0,
        "RESTORE": 0,
        "RESTORE_PROTECT": 0,
        "STAR_FIX": 0,
        "DUP_BLOCK": 0,
        "TEMP_QUEST": 0,
        "ERR_WARN": 0,
        "START": 0,
        "LOADED": 0,
    }
    temp_quest_lines: list[str] = []
    err_warn_samples: list[str] = []

    for line in text.splitlines():
        m_lat = LATENCY_RE.match(line)
        if m_lat:
            latencies.append(round(float(m_lat.group(1))))
            if "达到单回合最大轮次保护" in line or "TURN_GUARD_READY" in line:
                counts["TURN_GUARD_READY"] += 1
            if ERR_WARN_RE.search(line):
                counts["ERR_WARN"] += 1
                if len(err_warn_samples) < 5:
                    err_warn_samples.append(line[:180])
            continue

        m_tag = TAG_RE.match(line)
        if m_tag:
            tag = m_tag.group(1)
            if tag in counts:
                counts[tag] += 1
            if tag == "TEMP_QUEST":
                temp_quest_lines.append(line)

        if "达到单回合最大轮次保护" in line and " -> act " not in line:
            counts["TURN_GUARD_READY"] += 1

        if ERR_WARN_RE.search(line):
            counts["ERR_WARN"] += 1
            if len(err_warn_samples) < 5:
                err_warn_samples.append(line[:180])

    latencies.sort()
    latency_stats = {
        "count": len(latencies),
        "min_ms": latencies[0] if latencies else 0,
        "p50_ms": round(percentile(latencies, 50), 1),
        "p90_ms": round(percentile(latencies, 90), 1),
        "p95_ms": round(percentile(latencies, 95), 1),
        "p99_ms": round(percentile(latencies, 99), 1),
        "max_ms": latencies[-1] if latencies else 0,
        "mean_ms": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
    }
    return {
        "counts": counts,
        "latency": latency_stats,
        "recent_temp_quest_logs": temp_quest_lines[-10:],
        "err_warn_samples": err_warn_samples,
    }


def analyze_temp_quests(data: dict[str, Any] | None) -> dict[str, Any]:
    if not data:
        return {"present": False, "enabled": False, "quests": [], "issues": []}
    quests = data.get("quests") or {}
    counted_keys = data.get("_counted_keys") or []
    rows = []
    issues = []
    for qid, q in quests.items():
        if not isinstance(q, dict):
            continue
        done = int(q.get("done", 0) or 0)
        target = int(q.get("target", 0) or 0)
        seen = q.get("seen") if isinstance(q.get("seen"), list) else []
        enabled = bool(q.get("enabled", False))
        label = str(q.get("label", ""))
        is_distinct = any(h in qid.lower() or h in label for h in SEEN_TRACKED_HINTS) or bool(seen)

        status = "ok"
        if is_distinct and done != len(seen):
            status = "mismatch_done_vs_seen"
            issues.append(f"{qid}: done={done} != len(seen)={len(seen)} (enabled={enabled})")
        elif target > 0 and done >= target and enabled:
            status = "done_ge_target_still_enabled"
            issues.append(f"{qid}: done={done} >= target={target} but enabled=True")

        rows.append({
            "id": qid,
            "enabled": enabled,
            "done": done,
            "target": target,
            "seen_len": len(seen),
            "is_distinct": is_distinct,
            "status": status,
        })
    return {
        "present": True,
        "enabled": bool(data.get("enabled", False)),
        "counted_keys": len(counted_keys),
        "quests": rows,
        "issues": issues,
    }


def find_loops_in_steps(steps: list[dict[str, Any]], run_name: str, min_loop: int) -> list[dict[str, Any]]:
    loops: list[dict[str, Any]] = []
    cur_key: tuple[str, str] | None = None
    cur_start = 0
    cur_end = 0
    cur_count = 0

    def flush() -> None:
        if cur_key is not None and cur_count >= min_loop:
            loops.append({
                "run": run_name,
                "screen": cur_key[0],
                "node": cur_key[1],
                "count": cur_count,
                "start_step": cur_start,
                "end_step": cur_end,
            })

    for s in steps:
        screen = str(s.get("screen") or "?")
        node = str(s.get("node") or "?")
        step_num = int(s.get("step", 0) or 0)
        key = (screen, node)
        if key == cur_key:
            cur_count += 1
            cur_end = step_num
        else:
            flush()
            cur_key = key
            cur_start = step_num
            cur_end = step_num
            cur_count = 1
    flush()
    return loops


def collect_local(log_path: pathlib.Path, runs_dir: pathlib.Path, tq_path: pathlib.Path | None,
                  min_loop: int) -> dict[str, Any]:
    log_text = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.exists() else ""
    tq_data = None
    if tq_path and tq_path.exists():
        tq_data = json.loads(tq_path.read_text(encoding="utf-8", errors="ignore"))

    runs_info = []
    loops: list[dict[str, Any]] = []
    if runs_dir.is_dir():
        for rd in sorted(runs_dir.iterdir()):
            if not rd.is_dir():
                continue
            rep_text = (rd / "report.md").read_text(encoding="utf-8", errors="ignore") if (rd / "report.md").exists() else ""
            cur_data = None
            if (rd / "current.json").exists():
                try:
                    cur_data = json.loads((rd / "current.json").read_text(encoding="utf-8", errors="ignore"))
                except Exception:
                    cur_data = None
            steps = []
            sp = rd / "steps.jsonl"
            if sp.exists():
                with sp.open(encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        try:
                            s = json.loads(line)
                            steps.append({"step": s.get("step"), "screen": s.get("screen"), "node": s.get("node")})
                        except Exception:
                            continue
                loops.extend(find_loops_in_steps(steps, rd.name, min_loop))
            runs_info.append({
                "name": rd.name,
                "steps": len(steps),
                "report_head": "\n".join(rep_text.splitlines()[:8]),
                "current": {
                    "screen": (cur_data or {}).get("screen"),
                    "node": (cur_data or {}).get("node"),
                    "reason": (cur_data or {}).get("reason"),
                },
            })

    return {
        "source": f"local:{runs_dir}",
        "log_analysis": analyze_log_text(log_text),
        "temp_quests": analyze_temp_quests(tq_data),
        "runs": runs_info,
        "loops": loops,
    }


def collect_remote(host: str, py_exe: str, log_path: str, runs_dir: str, tq_path: str,
                   min_loop: int) -> dict[str, Any]:
    remote_script = f"""
import json, pathlib

log_p = pathlib.Path({log_path!r})
runs_d = pathlib.Path({runs_dir!r})
tq_p = pathlib.Path({tq_path!r})
min_loop = {int(min_loop)}

runs_info = []
loops = []
if runs_d.is_dir():
    for rd in sorted(runs_d.iterdir()):
        if not rd.is_dir():
            continue
        rep_text = ""
        rp = rd / "report.md"
        if rp.exists():
            rep_text = "\\n".join(rp.read_text(encoding="utf-8", errors="ignore").splitlines()[:8])
        cur = {{}}
        cp = rd / "current.json"
        if cp.exists():
            try:
                cd = json.loads(cp.read_text(encoding="utf-8", errors="ignore"))
                cur = {{"screen": cd.get("screen"), "node": cd.get("node"), "reason": cd.get("reason")}}
            except Exception:
                pass
        n_steps = 0
        sp = rd / "steps.jsonl"
        if sp.exists():
            cur_key = None
            cur_start = 0
            cur_end = 0
            cur_cnt = 0
            with sp.open(encoding="utf-8", errors="ignore") as f:
                for line in f:
                    try:
                        s = json.loads(line)
                    except Exception:
                        continue
                    n_steps += 1
                    scr = str(s.get("screen") or "?")
                    nod = str(s.get("node") or "?")
                    st = int(s.get("step", 0) or 0)
                    k = (scr, nod)
                    if k == cur_key:
                        cur_cnt += 1
                        cur_end = st
                    else:
                        if cur_key is not None and cur_cnt >= min_loop:
                            loops.append({{"run": rd.name, "screen": cur_key[0], "node": cur_key[1], "count": cur_cnt, "start_step": cur_start, "end_step": cur_end}})
                        cur_key = k
                        cur_start = st
                        cur_end = st
                        cur_cnt = 1
            if cur_key is not None and cur_cnt >= min_loop:
                loops.append({{"run": rd.name, "screen": cur_key[0], "node": cur_key[1], "count": cur_cnt, "start_step": cur_start, "end_step": cur_end}})
        runs_info.append({{"name": rd.name, "steps": n_steps, "report_head": rep_text, "current": cur}})

tq = None
if tq_p.exists():
    try:
        tq = json.loads(tq_p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        tq = None

log_text = log_p.read_text(encoding="utf-8", errors="ignore") if log_p.exists() else ""
print(json.dumps({{"log_text": log_text, "runs": runs_info, "loops": loops, "temp_quests": tq}}, ensure_ascii=False))
"""
    cmd = ["ssh", host, f"{py_exe} -X utf8 -"]
    proc = subprocess.run(cmd, input=remote_script, text=True, capture_output=True, encoding="utf-8", check=True)
    payload = json.loads(proc.stdout)
    return {
        "source": f"ssh:{host}:{runs_dir}",
        "log_analysis": analyze_log_text(payload["log_text"]),
        "temp_quests": analyze_temp_quests(payload["temp_quests"]),
        "runs": payload["runs"],
        "loops": payload["loops"],
    }


def summarize_runs(runs: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    by_diff: dict[str, dict[str, int]] = collections.defaultdict(
        lambda: {"total": 0, "win": 0, "loss": 0, "stop": 0, "pause": 0, "max_steps": 0, "other": 0}
    )
    for r in runs:
        head = r.get("report_head") or ""
        m = REPORT_LINE_RE.search(head)
        if m:
            diff = m.group(2).strip()
            outcome = classify_outcome(m.group(3))
        else:
            diff = "(no_report)"
            outcome = "other"
        bucket = by_diff[diff]
        bucket["total"] += 1
        bucket[outcome] += 1
    return dict(sorted(by_diff.items(), key=lambda kv: (-kv[1]["total"], kv[0])))


def print_report(result: dict[str, Any], top_loops: int) -> None:
    by_diff = summarize_runs(result["runs"])
    loops = sorted(result["loops"], key=lambda x: (-x["count"], x["run"], x["start_step"]))
    log = result["log_analysis"]
    tq = result["temp_quests"]

    print(f"=== RuleBot Run Analysis ({result['source']}) ===")
    print(f"Total runs: {len(result['runs'])}")

    print("\n--- Outcome Breakdown by Difficulty ---")
    header = f"{'Difficulty':<14} {'Total':>5} {'Win':>4} {'Loss':>4} {'Stop':>4} {'Pause':>5} {'MaxSt':>5} {'Other':>5}"
    print(header)
    print("-" * len(header))
    for diff, b in by_diff.items():
        print(
            f"{diff:<14} {b['total']:>5} {b['win']:>4} {b['loss']:>4} "
            f"{b['stop']:>4} {b['pause']:>5} {b['max_steps']:>5} {b['other']:>5}"
        )

    print(f"\n--- Top {top_loops} Stuck / Repeated Screen Loops ---")
    if not loops:
        print("(none)")
    else:
        for lp in loops[:top_loops]:
            print(
                f"  {lp['count']:>4} steps  {lp['run']}  "
                f"{lp['node']}:{lp['screen']}  (steps {lp['start_step']}-{lp['end_step']})"
            )

    print("\n--- rulebot.log / rule_server.log Event Counts ---")
    for k, v in log["counts"].items():
        print(f"  {k:<18} {v}")
    if log["err_warn_samples"]:
        print("  Recent ERR/WARN samples:")
        for s in log["err_warn_samples"]:
            print(f"    {s}")

    lat = log["latency"]
    print("\n--- Decision Latency (ms) ---")
    print(
        f"  count={lat['count']}  min={lat['min_ms']}  p50={lat['p50_ms']}  "
        f"p90={lat['p90_ms']}  p95={lat['p95_ms']}  p99={lat['p99_ms']}  "
        f"max={lat['max_ms']}  mean={lat['mean_ms']}"
    )

    print("\n--- TEMP_QUEST State Consistency ---")
    if not tq["present"]:
        print("  (temp_quests.json not found)")
    else:
        print(f"  enabled={tq['enabled']}  _counted_keys={tq['counted_keys']}")
        for q in tq["quests"]:
            flag = "OK" if q["status"] == "ok" else f"ISSUE:{q['status']}"
            print(
                f"  {q['id']:<26} enabled={str(q['enabled']):<5} "
                f"done={q['done']}/{q['target']}  seen={q['seen_len']:<3}  [{flag}]"
            )
        if tq["issues"]:
            print("  Consistency Issues:")
            for iss in tq["issues"]:
                print(f"    ! {iss}")
        else:
            print("  No consistency issues detected.")
        if log["recent_temp_quest_logs"]:
            print("  Recent TEMP_QUEST log lines:")
            for l in log["recent_temp_quest_logs"][-5:]:
                print(f"    {l}")


def main() -> int:
    env_remote = os.environ.get("RULEBOT_REMOTE", "").strip()
    env_dir = os.environ.get("RULEBOT_REMOTE_DIR", "").strip().rstrip("\\/")
    parser = argparse.ArgumentParser(description="Analyze RuleBot logs and run archives.")
    parser.add_argument("--remote", default=env_remote or None, help="SSH host (e.g. user@host), or set RULEBOT_REMOTE.")
    parser.add_argument("--remote-dir", default=env_dir or None, help="Remote project root (e.g. C:\\path\\to\\hsr-currency-wars-agent), or set RULEBOT_REMOTE_DIR.")
    parser.add_argument("--remote-python", default=None)
    parser.add_argument("--remote-log", default=None)
    parser.add_argument("--remote-runs", default=None)
    parser.add_argument("--remote-tq", default=None)
    parser.add_argument("--log", type=pathlib.Path, help="Local rulebot.log / rule_server.log path")
    parser.add_argument("--runs-dir", type=pathlib.Path, help="Local runs/ directory path")
    parser.add_argument("--temp-quests", type=pathlib.Path, help="Local temp_quests.json path")
    parser.add_argument("--min-loop", type=int, default=3, help="Minimum consecutive steps to report as a loop")
    parser.add_argument("--top-loops", type=int, default=15, help="Number of top loops to display")
    parser.add_argument("--json", action="store_true", help="Output JSON instead of formatted text")
    args = parser.parse_args()

    if args.remote:
        base = args.remote_dir
        if not base and not all((args.remote_python, args.remote_log, args.remote_runs, args.remote_tq)):
            parser.error("--remote requires --remote-dir (or RULEBOT_REMOTE_DIR) or explicit --remote-* paths")
        remote_python = args.remote_python or f"{base}\\python\\python.exe"
        remote_log = args.remote_log or f"{base}\\data\\rulebot.log"
        remote_runs = args.remote_runs or f"{base}\\runs"
        remote_tq = args.remote_tq or f"{base}\\data\\temp_quests.json"
        result = collect_remote(
            args.remote, remote_python, remote_log, remote_runs, remote_tq, args.min_loop
        )
    else:
        log_path = args.log or (pathlib.Path("data/rulebot.log") if pathlib.Path("data/rulebot.log").exists() else pathlib.Path("rule_server.log"))
        runs_dir = args.runs_dir or pathlib.Path("runs")
        tq_path = args.temp_quests or (pathlib.Path("data/temp_quests.json") if pathlib.Path("data/temp_quests.json").exists() else pathlib.Path("temp_quests.json"))
        result = collect_local(log_path, runs_dir, tq_path, args.min_loop)

    if args.json:
        out = {
            **result,
            "by_difficulty": summarize_runs(result["runs"]),
            "top_loops": sorted(result["loops"], key=lambda x: (-x["count"], x["run"], x["start_step"]))[: args.top_loops],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print_report(result, args.top_loops)
    return 0


if __name__ == "__main__":
    sys.exit(main())
