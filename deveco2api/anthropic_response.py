# -*- coding: utf-8 -*-
"""Anthropic Messages API 响应转换：非流式 OpenAI 响应 -> Anthropic Message JSON。

从 anthropic.py 抽出（anthropic.py 保留旧名字的 re-export）。工具调用名称/参数走统一校验器：
名称缺失、参数截断或非对象都抛 ``IncompleteToolCallError``（ValueError 子类），由网关转成 502。
"""

from __future__ import annotations

import uuid
from typing import Any

from .tool_calls import (
    _gen_tool_id,
    EMPTY_OBJECT,
    ToolArgumentError,
    decode_tool_arguments,
    parse_tool_arguments,
    validate_tool_name,
)
from .usage import _extract_anthropic_usage
from .anthropic_request import _flatten_content_blocks

THINK_OPEN = "<" + "think" + ">"
THINK_END = "</" + "think" + ">"


def _gen_msg_id() -> str:
    return f"msg_{uuid.uuid4().hex[:24]}"


def _map_finish_reason(reason: str | None) -> str:
    if reason == "tool_calls":
        return "tool_use"
    if reason == "length":
        return "max_tokens"
    if reason == "stop":
        return "end_turn"
    return "end_turn"


def _parse_tool_args(raw: str) -> dict[str, Any]:
    """兼容旧导入名；现统一走严格校验（空参数仍返回空对象）。"""
    return parse_tool_arguments(raw)


def _normalize_tool_call(call: Any) -> dict[str, Any]:
    """把一条非流式 OpenAI tool_call 转换为 Anthropic tool_use（严格校验）。"""
    if not isinstance(call, dict):
        raise ToolArgumentError("上游工具调用格式错误", kind="invalid")
    func = call.get("function")
    if not isinstance(func, dict):
        func = {}
    name = validate_tool_name(func.get("name"))
    arguments = parse_tool_arguments(func.get("arguments"))
    call_id = str(call.get("id") or "").strip() or _gen_tool_id()
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


def openai_to_anthropic_response(data: dict[str, Any], response_model: str) -> dict[str, Any]:
    """将非流式 OpenAI 响应转换为 Anthropic Message JSON。"""
    choices = data.get("choices") or []
    choice = choices[0] if choices else {}
    message = choice.get("message") or {}
    finish_reason = choice.get("finish_reason")

    content_blocks: list[dict[str, Any]] = []

    reasoning = message.get("reasoning_content")
    text = message.get("content") or ""
    if isinstance(text, list):

        text = _flatten_content_blocks(text)

    if isinstance(text, str) and THINK_END in text:
        think_part, _, answer_part = text.partition(THINK_END)
        think_part = think_part.replace(THINK_OPEN, "").strip()
        if think_part:
            reasoning = f"{reasoning}\n{think_part}" if reasoning else think_part
        text = answer_part.lstrip()

    if reasoning and str(reasoning).strip():
        content_blocks.append({"type": "thinking", "thinking": str(reasoning)})

    if text:
        content_blocks.append({"type": "text", "text": str(text)})

    tool_calls = message.get("tool_calls") or []
    if not isinstance(tool_calls, list):
        raise ToolArgumentError("上游 tool_calls 不是数组", kind="invalid")
    for tc in tool_calls:
        content_blocks.append(_normalize_tool_call(tc))

    if not content_blocks:
        content_blocks.append({"type": "text", "text": ""})

    stop_reason = "tool_use" if tool_calls else _map_finish_reason(finish_reason)
    anthropic_usage = _extract_anthropic_usage(data.get("usage"))

    return {
        "id": _gen_msg_id(),
        "type": "message",
        "role": "assistant",
        "model": response_model,
        "content": content_blocks,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": anthropic_usage,
    }


__all__ = [
    "THINK_OPEN",
    "THINK_END",
    "EMPTY_OBJECT",
    "decode_tool_arguments",
    "_gen_msg_id",
    "_gen_tool_id",
    "_map_finish_reason",
    "_parse_tool_args",
    "_normalize_tool_call",
    "openai_to_anthropic_response",
]
