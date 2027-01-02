# -*- coding: utf-8 -*-
"""OpenAI SSE -> Anthropic Messages SSE 状态机（从 anthropic.py 抽出，保留旧 import）。

首个工具开始增量传输后，保持该块打开，其他调用按到达顺序缓冲。
所有工具均校验通过后才发工具停止事件，避免重复或执行截断的调用。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, Callable, Optional

from .anthropic_response import THINK_END, THINK_OPEN, _gen_msg_id, _gen_tool_id, _map_finish_reason
from .tool_calls import IncompleteToolCallError, parse_tool_arguments, validate_tool_name
from .usage import _extract_anthropic_usage


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


class _ToolStreamState:
    """单次请求的工具聚合状态；每个 index 一份。"""

    def __init__(self):
        self.id = ""
        self.name = ""
        self.parts: list[str] = []


async def openai_sse_to_anthropic_sse(
    chunks: AsyncIterator[dict],
    response_model: str,
    estimated_input_tokens: int = 0,
    initial_usage: dict | None = None,
    on_usage: Optional[Callable[[Optional[dict[str, int]]], None]] = None,
) -> AsyncIterator[str]:
    """将上游 OpenAI SSE 实时翻译为标准 Anthropic Messages SSE 事件流。"""
    msg_id = _gen_msg_id()
    next_index = 0
    open_block_type: Optional[str] = None  # "thinking" | "text" | "tool_use"
    open_block_index: Optional[int] = None
    tools: dict[int, _ToolStreamState] = {}
    live_tool: _ToolStreamState | None = None
    deferred: list[tuple[str, str]] = []
    finish_reason: Optional[str] = None
    input_tokens = max(0, int(estimated_input_tokens or 0))
    cache_read_input_tokens = 0
    cache_creation_input_tokens = 0
    output_tokens = 0
    emitted_chars = 0
    saw_upstream_usage = False

    def _start_block(btype: str, block_obj: dict[str, Any]) -> str:
        nonlocal next_index, open_block_type, open_block_index
        idx = next_index
        next_index += 1
        open_block_type = btype
        open_block_index = idx
        return _sse_event("content_block_start", {"type": "content_block_start", "index": idx, "content_block": block_obj})

    def _close_open_block() -> Optional[str]:
        nonlocal open_block_type, open_block_index
        if open_block_index is None:
            return None
        idx = open_block_index
        open_block_type = None
        open_block_index = None
        return _sse_event("content_block_stop", {"type": "content_block_stop", "index": idx})

    def _emit_thinking(text: str) -> list[str]:
        events: list[str] = []
        if not text:
            return events
        if open_block_type != "thinking":
            closed = _close_open_block()
            if closed:
                events.append(closed)
            events.append(_start_block("thinking", {"type": "thinking", "thinking": ""}))
        events.append(_sse_event("content_block_delta", {
            "type": "content_block_delta", "index": open_block_index, "delta": {"type": "thinking_delta", "thinking": text},
        }))
        return events

    def _emit_text(text: str) -> list[str]:
        events: list[str] = []
        if not text:
            return events
        if open_block_type != "text":
            closed = _close_open_block()
            if closed:
                events.append(closed)
            events.append(_start_block("text", {"type": "text", "text": ""}))
        events.append(_sse_event("content_block_delta", {
            "type": "content_block_delta", "index": open_block_index, "delta": {"type": "text_delta", "text": text},
        }))
        return events

    def tool_delta(part: str) -> str:
        return _sse_event("content_block_delta", {
            "type": "content_block_delta", "index": open_block_index,
            "delta": {"type": "input_json_delta", "partial_json": part},
        })

    def tool_start(tool: _ToolStreamState) -> str:
        return _start_block("tool_use", {
            "type": "tool_use", "id": tool.id or _gen_tool_id(),
            "name": validate_tool_name(tool.name), "input": {},
        })

    # CC Switch 会在 message_start 锁定输入量，不能用本地估算覆盖上游首帧。
    if initial_usage and ("prompt_tokens" in initial_usage or "input_tokens" in initial_usage):
        first_usage = _extract_anthropic_usage(initial_usage)
        input_tokens = first_usage["input_tokens"]
        cache_read_input_tokens = first_usage["cache_read_input_tokens"]
        cache_creation_input_tokens = first_usage["cache_creation_input_tokens"]

    yield _sse_event("message_start", {
        "type": "message_start",
        "message": {
            "id": msg_id, "type": "message", "role": "assistant", "model": response_model,
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "cache_read_input_tokens": cache_read_input_tokens,
                "cache_creation_input_tokens": cache_creation_input_tokens,
                "output_tokens": 0,
            },
        },
    })

    cumulative_usage: dict[str, Any] = {}

    def _consume_usage(chunk: dict[str, Any]) -> None:
        nonlocal finish_reason, output_tokens, saw_upstream_usage
        nonlocal input_tokens, cache_read_input_tokens, cache_creation_input_tokens
        usage = chunk.get("usage")
        if isinstance(usage, dict) and usage:
            cumulative_usage.update(usage)
            parsed_usage = _extract_anthropic_usage(cumulative_usage)
            if "prompt_tokens" in cumulative_usage or "input_tokens" in cumulative_usage:
                input_tokens = parsed_usage["input_tokens"]
                cache_read_input_tokens = parsed_usage["cache_read_input_tokens"]
                cache_creation_input_tokens = parsed_usage["cache_creation_input_tokens"]
            if "completion_tokens" in cumulative_usage or "output_tokens" in cumulative_usage or parsed_usage["output_tokens"] > 0:
                output_tokens = parsed_usage["output_tokens"]
            # 只要收到上游的 usage 帧就认为上游给出了统计（即便 completion_tokens 为 0），
            # 避免极短响应被当成「上游没给 usage」而退回字符数估算。
            saw_upstream_usage = True

    async for chunk in chunks:
        _consume_usage(chunk)
        choices = chunk.get("choices") or []
        if not choices:
            continue
        choice = choices[0]
        delta = choice.get("delta") or {}
        if choice.get("finish_reason"):
            finish_reason = choice.get("finish_reason")

        for field, emit in (("reasoning_content", _emit_thinking), ("content", _emit_text)):
            value = delta.get(field)
            if isinstance(value, list):
                value = "".join(str(part.get("text") or "") for part in value if isinstance(part, dict))
            if not value:
                continue
            text = str(value)
            emitted_chars += len(text)
            if live_tool is not None:
                deferred.append((field, text))
            else:
                for event in emit(text):
                    yield event

        for call in delta.get("tool_calls") or []:
            if not isinstance(call, dict):
                raise IncompleteToolCallError("上游工具调用格式无效")
            index = int(call.get("index", 0))
            if index not in tools:
                tools[index] = _ToolStreamState()
            state = tools[index]
            function = call.get("function") or {}
            name = function.get("name") or ""
            call_id = call.get("id")
            if state is live_tool and (name or (call_id and call_id != state.id)):
                raise IncompleteToolCallError("上游在参数传输中更改工具名称或标识")
            if call_id:
                state.id = str(call_id)
            if not isinstance(name, str):
                raise IncompleteToolCallError("上游工具名称格式无效")
            state.name += name
            part = function.get("arguments")
            if part is None or part == "":
                continue
            if isinstance(part, dict):
                part = json.dumps(part, ensure_ascii=False)
            if not isinstance(part, str):
                raise IncompleteToolCallError("上游工具参数必须是 JSON 字符串")
            state.parts.append(part)
            if state is live_tool:
                yield tool_delta(part)
            elif live_tool is None and len(tools) == 1 and state.name.strip() and not name and state.id:
                # 参数专用帧确认名称分片已结束；同帧带名称的首段暂存。
                closed = _close_open_block()
                if closed:
                    yield closed
                live_tool = state
                yield tool_start(state)
                for pending in state.parts:
                    yield tool_delta(pending)

    validated = {}
    for state in tools.values():
        validate_tool_name(state.name)
        raw = "".join(state.parts)
        parse_tool_arguments(raw)
        validated[state] = raw if raw.strip() else "{}"

    if live_tool is not None and not "".join(live_tool.parts).strip():
        yield tool_delta("{}")
    closed = _close_open_block()
    if closed:
        yield closed
    for state, raw in validated.items():
        if state is live_tool:
            continue
        yield tool_start(state)
        yield tool_delta(raw)
        yield _close_open_block()

    for field, text in deferred:
        emit = _emit_text if field == "content" else _emit_thinking
        for event in emit(text):
            yield event
    if deferred:
        yield _close_open_block()

    saw_tool_calls = bool(tools)
    stop_reason = "tool_use" if saw_tool_calls else _map_finish_reason(finish_reason)
    if not saw_upstream_usage and emitted_chars > 0:
        output_tokens = max(1, emitted_chars // 3)
    usage_callback_payload = ({
        "input_tokens": input_tokens,
        "cache_read_input_tokens": cache_read_input_tokens,
        "cache_creation_input_tokens": cache_creation_input_tokens,
        "output_tokens": output_tokens,
    } if saw_upstream_usage else None)
    if on_usage is not None:
        try:
            on_usage(usage_callback_payload)
        except Exception:
            pass
    yield _sse_event("message_delta", {
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": None},
        "usage": {
            "input_tokens": input_tokens,
            "cache_read_input_tokens": cache_read_input_tokens,
            "cache_creation_input_tokens": cache_creation_input_tokens,
            "output_tokens": output_tokens,
        },
    })
    yield _sse_event("message_stop", {"type": "message_stop"})


__all__ = ["THINK_OPEN", "THINK_END", "IncompleteToolCallError", "openai_sse_to_anthropic_sse", "_sse_event"]
