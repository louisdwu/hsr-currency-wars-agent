"""按模型档案的 vision_mode 决定本轮是否向大模型发送截图（纯标准库，无视觉库依赖）。"""

from __future__ import annotations

import re

AUTO_TEXT_SCREENS = frozenset((
    "prepare", "strategy_choice", "environment_choice", "supply", "encounter_choice", "tea_break",
))
AUTO_IMG_TEXT_CUES = ("认不出", "没认出", "没有认出", "未识别", "没读出", "对不上", "星级待定", "无法识别", "读不出")
AUTO_IMG_RESULT_CUES = (
    "失败", "没有变化", "画面几乎没变", "不可", "没找到", "未找到",
    "错误", "异常", "没装上", "满了", "没有执行", "未执行", "没生效", "被拦", "超时",
)
# 剥除固定说明文案，避免表头解释「「认不出」表示有角色但没认出是谁」每回合误触发发图
_STATIC_CUE_PATTERNS = (
    re.compile(r"「认不出」表示有角色但没认出是谁"),
    re.compile(r"若出现「认不出」[^。\n]*"),
    re.compile(r"认不出[^。\n]*会先尝试[^。\n]*"),
    re.compile(r"认不出就[^。\n]*"),
)


def _strip_static_cues(text: str) -> str:
    out = text or ""
    for pat in _STATIC_CUE_PATTERNS:
        out = pat.sub("", out)
    return out


def should_send_image(
    vision_mode: str,
    *,
    screen: str,
    text: str,
    results: list[str],
    look_only: bool = False,
    has_zoom: bool = False,
) -> bool:
    """always=每轮带图；auto=常规固定界面仅发确定性识别文字，异常/主动看图才补图；off=仅主动看图发图。"""
    mode = (vision_mode or "always").lower()
    if mode == "always":
        return True
    if look_only or has_zoom:
        return True
    if mode == "off":
        return False
    if screen not in AUTO_TEXT_SCREENS:
        return True
    cleaned = _strip_static_cues(text)
    if any(cue in cleaned for cue in AUTO_IMG_TEXT_CUES):
        return True
    joined_res = "\n".join(results or ())
    if any(cue in joined_res for cue in AUTO_IMG_RESULT_CUES):
        return True
    return False
