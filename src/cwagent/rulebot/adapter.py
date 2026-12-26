"""In-process adapter between cwagent.llm types and the pure-rule RuleBot engine."""

from __future__ import annotations

import json
import time
import uuid
from typing import TYPE_CHECKING, Any, Callable

from . import engine

if TYPE_CHECKING:
    from ..llm.base import LLMResponse, Message, ToolSpec

RULEBOT_MODEL_NAMES = frozenset(("cw-rule-bot", "builtin:rulebot", "rulebot"))


def is_rulebot_model(model: str | None) -> bool:
    return bool(model and model.strip().lower() in RULEBOT_MODEL_NAMES)


def _to_openai_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """Convert cwagent Message objects into OpenAI-style dict messages expected by engine.decide()."""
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


def complete_rulebot(
    model_name: str,
    messages: list[Message],
    tools: list[ToolSpec] | None = None,
    *,
    on_delta: Callable[[str, str], None] | None = None,
) -> LLMResponse:
    """Run the pure-rule decision engine in-process without HTTP/SSE overhead."""
    from ..llm.base import LLMResponse, ToolCall, Usage

    started = time.monotonic()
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
    tool_name, tool_args = engine.decide(oa_messages, oa_tools)
    args_str = json.dumps(tool_args, ensure_ascii=False)
    elapsed_s = round(time.monotonic() - started, 4)
    if on_delta is not None:
        on_delta("reset", "")
        on_delta("tool", args_str)
    call_id = f"call_{uuid.uuid4().hex[:12]}"
    if tool_name != "report_status":
        engine._log(f"{elapsed_s * 1000:.1f}ms inproc -> {tool_name} {args_str[:400]}")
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
        model=model_name or "cw-rule-bot",
        latency_s=elapsed_s,
        attempts=1,
        raw={"in_process": True, "engine": "cwagent.rulebot"},
    )
