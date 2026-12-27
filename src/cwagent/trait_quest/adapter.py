"""cwagent.llm 类型与内置 trait_quest 状态机引擎的进程内适配器。"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any, Callable

from . import engine

if TYPE_CHECKING:
    from ..llm.base import LLMResponse, Message, ToolSpec

TRAIT_QUEST_MODEL_NAMES = frozenset(("cw-trait-quest", "builtin:trait_quest", "trait_quest", "trait-quest"))


def is_trait_quest_model(model: str | None) -> bool:
    return bool(model and model.strip().lower() in TRAIT_QUEST_MODEL_NAMES)


def _to_openai_messages(messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.images:
            parts: list[dict[str, Any]] = []
            if m.content:
                parts.append({"type": "text", "text": m.content})
            for img in m.images:
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.media_type};base64,{img.data}"},
                    }
                )
            item: dict[str, Any] = {"role": m.role, "content": parts}
        else:
            item = {"role": m.role, "content": m.content}
        if m.tool_calls:
            item["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": tc.raw_arguments
                        if tc.raw_arguments is not None
                        else json.dumps(tc.arguments, ensure_ascii=False),
                    },
                }
                for tc in m.tool_calls
            ]
        if m.tool_call_id:
            item["tool_call_id"] = m.tool_call_id
        out.append(item)
    return out


def complete_trait_quest(
    model_name: str,
    messages: list[Message],
    tools: list[ToolSpec] | None = None,
    *,
    on_delta: Callable[[str, str], None] | None = None,
) -> LLMResponse:
    """进程内运行羁绊链路任务引擎，零 token、无额外端口开销。"""
    from ..llm.base import LLMResponse, ToolCall, Usage

    oa_messages = _to_openai_messages(messages)
    oa_tools = [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            },
        }
        for t in (tools or [])
    ]
    tool_name, tool_args, elapsed_s = engine.decide_and_log(oa_messages, oa_tools)
    args_str = json.dumps(tool_args, ensure_ascii=False)
    if on_delta is not None:
        on_delta("reset", "")
        on_delta("tool", args_str)
    call_id = f"call_{uuid.uuid4().hex[:12]}"
    return LLMResponse(
        text="",
        reasoning="",
        tool_calls=[
            ToolCall(
                id=call_id,
                name=tool_name,
                arguments=tool_args,
                raw_arguments=args_str,
            )
        ],
        usage=Usage(),
        stop_reason="tool_calls",
        model=model_name or "cw-trait-quest",
        latency_s=elapsed_s,
        attempts=1,
        raw={"in_process": True, "engine": "cwagent.trait_quest"},
    )
