# -*- coding: utf-8 -*-
"""Anthropic Messages API (/v1/messages) 与 OpenAI/DevEco 协议双向转换。

支持 ccswitch -> Claude Code 所需核心能力：
- x-api-key 与 Authorization: Bearer 双鉴权
- claude-* 模型名自动映射到 config.deveco.model（以及显式 model_aliases）
- system、多轮文本、thinking、tool_use / tool_result 互转
- 流式 SSE 事件严格遵循 Anthropic 规范（message_start / content_block_* / message_delta / message_stop）
- 非流式响应与 </think> 思维链转 Anthropic thinking block
- /v1/messages/count_tokens 近似估算
"""

from __future__ import annotations

import json
import uuid
from typing import Any, AsyncGenerator, Optional

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from .config import Config

THINK_OPEN = "<think>"
THINK_END = "</think>"


def _gen_msg_id() -> str:
    return f"msg_{uuid.uuid4().hex[:24]}"


def _gen_tool_id() -> str:
    return f"toolu_{uuid.uuid4().hex[:24]}"


def anthropic_error(status_code: int, message: str, error_type: str = "api_error") -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "type": "error",
            "error": {
                "type": error_type,
                "message": message,
            },
        },
    )


def verify_anthropic_api_key(config: Config, request: Request) -> Optional[JSONResponse]:
    """校验 x-api-key 或 Authorization: Bearer。未配置 api_key 时直接放行。"""
    expected = config.server.api_key
    if not expected:
        return None
    x_api_key = request.headers.get("x-api-key", "").strip()
    auth = request.headers.get("authorization", "").strip()
    bearer = ""
    if auth.lower().startswith("bearer "):
        bearer = auth[7:].strip()
    token = x_api_key or bearer
    if not token or token != expected:
        return anthropic_error(401, "Invalid API key", "authentication_error")
    return None


def resolve_anthropic_model(requested_model: str, config: Config) -> str:
    """将客户端请求的模型名解析为上游 DevEco 模型 ID。"""
    req = (requested_model or "").strip()
    if req and req in config.deveco.model_aliases:
        return config.deveco.model_aliases[req]
    if not req:
        return config.deveco.model
    if config.deveco.auto_map_claude_models and req.lower().startswith("claude-"):
        return config.deveco.model
    return req


def _extract_system_text(system: Any) -> str:
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        parts: list[str] = []
        for item in system:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(p for p in parts if p)
    return ""


def _flatten_content_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                btype = block.get("type")
                if btype == "text":
                    parts.append(str(block.get("text", "")))
                elif btype == "image":
                    parts.append("[image]")
                elif btype == "document":
                    parts.append("[document]")
        return "\n".join(parts)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def _convert_image_block(block: dict[str, Any]) -> Optional[dict[str, Any]]:
    source = block.get("source")
    if not isinstance(source, dict):
        return None
    stype = source.get("type")
    if stype == "base64":
        media_type = source.get("media_type", "image/png")
        data = source.get("data", "")
        if data:
            return {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}}
    elif stype == "url":
        url = source.get("url", "")
        if url:
            return {"type": "image_url", "image_url": {"url": url}}
    return None


def anthropic_to_openai_request(body: dict[str, Any], config: Config) -> tuple[dict[str, Any], str]:
    """将 Anthropic /v1/messages 请求转为 OpenAI 格式请求体。

    返回 (openai_body, resolved_model)。
    """
    requested_model = str(body.get("model") or "")
    resolved_model = resolve_anthropic_model(requested_model, config)
    keep_vision = bool(config.deveco.pass_through_images) or (resolved_model in (config.deveco.vision_models or []))

    messages: list[dict[str, Any]] = []
    system_text = _extract_system_text(body.get("system"))
    if system_text:
        messages.append({"role": "system", "content": system_text})

    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "user")
        content = msg.get("content", "")

        if isinstance(content, str):
            messages.append({"role": role, "content": content})
            continue

        if not isinstance(content, list):
            messages.append({"role": role, "content": str(content)})
            continue

        if role == "user":
            tool_messages: list[dict[str, Any]] = []
            user_parts: list[dict[str, Any]] = []
            has_image = False

            for block in content:
                if not isinstance(block, dict):
                    user_parts.append({"type": "text", "text": str(block)})
                    continue
                btype = block.get("type")
                if btype == "tool_result":
                    tool_use_id = str(block.get("tool_use_id") or "")
                    result_text = _flatten_content_blocks(block.get("content"))
                    if block.get("is_error") and not result_text.startswith("[Error]"):
                        result_text = f"[Error] {result_text}" if result_text else "[Error]"
                    tool_messages.append({
                        "role": "tool",
                        "tool_call_id": tool_use_id,
                        "content": result_text,
                    })
                elif btype == "text":
                    user_parts.append({"type": "text", "text": str(block.get("text", ""))})
                elif btype == "image":
                    if keep_vision:
                        img = _convert_image_block(block)
                        if img:
                            user_parts.append(img)
                            has_image = True
                        else:
                            user_parts.append({"type": "text", "text": "[image]"})
                    else:
                        user_parts.append({"type": "text", "text": "[image]"})

            # OpenAI 协议要求 tool 消息紧跟在对应的 assistant.tool_calls 之后
            messages.extend(tool_messages)
            if user_parts:
                if has_image and keep_vision:
                    messages.append({"role": "user", "content": user_parts})
                else:
                    text = "\n".join(p["text"] for p in user_parts if p.get("type") == "text")
                    if text or not tool_messages:
                        messages.append({"role": "user", "content": text})

        elif role == "assistant":
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []

            for block in content:
                if not isinstance(block, dict):
                    text_parts.append(str(block))
                    continue
                btype = block.get("type")
                if btype == "text":
                    text_parts.append(str(block.get("text", "")))
                elif btype == "tool_use":
                    tc_id = str(block.get("id") or _gen_tool_id())
                    name = str(block.get("name") or "")
                    tc_input = block.get("input", {})
                    args = tc_input if isinstance(tc_input, str) else json.dumps(tc_input, ensure_ascii=False)
                    tool_calls.append({
                        "id": tc_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": args,
                        },
                    })
                # thinking / redacted_thinking 块默认不回传给非 Anthropic 上游

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": "\n".join(text_parts) if text_parts else ("" if not tool_calls else None),
            }
            if tool_calls:
                assistant_msg["tool_calls"] = tool_calls
                if assistant_msg["content"] is None:
                    assistant_msg["content"] = ""
            messages.append(assistant_msg)

        else:
            messages.append({"role": role, "content": _flatten_content_blocks(content)})

    oai: dict[str, Any] = {
        "model": resolved_model,
        "messages": messages,
        "stream": bool(body.get("stream", False)),
        "max_tokens": int(body.get("max_tokens", 8192)),
    }

    if "temperature" in body and body["temperature"] is not None:
        oai["temperature"] = body["temperature"]
    if "top_p" in body and body["top_p"] is not None:
        oai["top_p"] = body["top_p"]
    if "stop_sequences" in body and body["stop_sequences"]:
        oai["stop"] = body["stop_sequences"]

    if "tools" in body and isinstance(body["tools"], list) and body["tools"]:
        oai_tools: list[dict[str, Any]] = []
        for tool in body["tools"]:
            if not isinstance(tool, dict):
                continue
            name = tool.get("name")
            if not name:
                continue
            func: dict[str, Any] = {
                "name": name,
                "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
            }
            if tool.get("description"):
                func["description"] = tool["description"]
            oai_tools.append({"type": "function", "function": func})
        if oai_tools:
            oai["tools"] = oai_tools

    if "tool_choice" in body and body["tool_choice"] is not None:
        tc = body["tool_choice"]
        if isinstance(tc, dict):
            tct = tc.get("type")
            if tct == "auto":
                oai["tool_choice"] = "auto"
            elif tct == "any":
                oai["tool_choice"] = "required"
            elif tct == "tool":
                oai["tool_choice"] = "required"
            elif tct == "none":
                oai["tool_choice"] = "none"
        elif tc in ("auto", "none", "required"):
            oai["tool_choice"] = tc

    return oai, resolved_model


def _map_finish_reason(reason: Optional[str]) -> str:
    if reason == "tool_calls":
        return "tool_use"
    if reason == "length":
        return "max_tokens"
    if reason == "stop":
        return "end_turn"
    return "end_turn"


def _parse_tool_args(raw: str) -> dict[str, Any]:
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        return {"value": parsed}
    except json.JSONDecodeError:
        return {"raw": raw}


def _extract_anthropic_usage(usage: Any) -> dict[str, int]:
    """从 OpenAI/DeepSeek usage 对象中提取 Anthropic 规范的 token 统计。"""
    if not isinstance(usage, dict):
        return {
            "input_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": 0,
        }
    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cache_read = int(
        (details.get("cached_tokens") if isinstance(details, dict) else 0)
        or usage.get("prompt_cache_hit_tokens")
        or usage.get("cache_read_input_tokens")
        or 0
    )
    cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
    # Anthropic 规范中 input_tokens 为未命中缓存的输入 token
    if "prompt_tokens" in usage and cache_read > 0:
        non_cached_input = max(0, prompt_tokens - cache_read)
    else:
        non_cached_input = max(0, prompt_tokens)
    return {
        "input_tokens": non_cached_input,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_creation,
        "output_tokens": output_tokens,
    }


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
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        func = tc.get("function") or {}
        content_blocks.append({
            "type": "tool_use",
            "id": str(tc.get("id") or _gen_tool_id()),
            "name": str(func.get("name") or ""),
            "input": _parse_tool_args(str(func.get("arguments") or "{}")),
        })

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


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def openai_sse_to_anthropic_sse(
    upstream: httpx.Response,
    response_model: str,
    strip_thinking: bool = False,
    estimated_input_tokens: int = 0,
) -> AsyncGenerator[str, None]:
    """将上游 OpenAI SSE 实时翻译为标准 Anthropic Messages SSE 事件流。"""
    msg_id = _gen_msg_id()
    next_index = 0
    open_block_type: Optional[str] = None  # "thinking" | "text" | "tool_use"
    open_block_index: Optional[int] = None
    open_tool_oai_index: Optional[int] = None
    tool_state: dict[int, dict[str, Any]] = {}  # oai_idx -> {id, name, block_idx, args_sent}
    saw_tool_calls = False
    finish_reason: Optional[str] = None
    input_tokens = max(0, int(estimated_input_tokens or 0))
    cache_read_input_tokens = 0
    cache_creation_input_tokens = 0
    output_tokens = 0
    emitted_chars = 0
    saw_upstream_usage = False

    holding_think = strip_thinking
    think_buf = ""

    def _start_block(btype: str, block_obj: dict[str, Any]) -> str:
        nonlocal next_index, open_block_type, open_block_index
        idx = next_index
        next_index += 1
        open_block_type = btype
        open_block_index = idx
        return _sse_event("content_block_start", {
            "type": "content_block_start",
            "index": idx,
            "content_block": block_obj,
        })

    def _close_open_block() -> Optional[str]:
        nonlocal open_block_type, open_block_index, open_tool_oai_index
        if open_block_index is None:
            return None
        idx = open_block_index
        open_block_type = None
        open_block_index = None
        open_tool_oai_index = None
        return _sse_event("content_block_stop", {
            "type": "content_block_stop",
            "index": idx,
        })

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
            "type": "content_block_delta",
            "index": open_block_index,
            "delta": {"type": "thinking_delta", "thinking": text},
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
            "type": "content_block_delta",
            "index": open_block_index,
            "delta": {"type": "text_delta", "text": text},
        }))
        return events

    def _emit_tool_delta(tc: dict[str, Any]) -> list[str]:
        nonlocal saw_tool_calls, open_tool_oai_index
        events: list[str] = []
        saw_tool_calls = True
        oai_idx = int(tc.get("index", 0))
        func = tc.get("function") or {}
        st = tool_state.get(oai_idx)

        if st is None:
            closed = _close_open_block()
            if closed:
                events.append(closed)
            tc_id = str(tc.get("id") or _gen_tool_id())
            tc_name = str(func.get("name") or "")
            start_evt = _start_block("tool_use", {
                "type": "tool_use",
                "id": tc_id,
                "name": tc_name,
                "input": {},
            })
            open_tool_oai_index = oai_idx
            st = {"id": tc_id, "name": tc_name, "block_idx": open_block_index}
            tool_state[oai_idx] = st
            events.append(start_evt)
        elif open_tool_oai_index != oai_idx:
            closed = _close_open_block()
            if closed:
                events.append(closed)
            # Re-open would violate Anthropic index ordering; only append if still current
            open_tool_oai_index = oai_idx

        args_piece = func.get("arguments")
        if args_piece:
            events.append(_sse_event("content_block_delta", {
                "type": "content_block_delta",
                "index": st["block_idx"],
                "delta": {"type": "input_json_delta", "partial_json": str(args_piece)},
            }))
        return events

    yield _sse_event("message_start", {
        "type": "message_start",
        "message": {
            "id": msg_id,
            "type": "message",
            "role": "assistant",
            "model": response_model,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "output_tokens": 0,
            },
        },
    })

    try:
        async for line in upstream.aiter_lines():
            if not line or not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if not payload:
                continue
            if payload == "[DONE]":
                break
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                continue

            if isinstance(chunk.get("error"), dict):
                err = chunk["error"]
                yield _sse_event("error", {
                    "type": "error",
                    "error": {
                        "type": err.get("type", "api_error"),
                        "message": err.get("message", "Upstream stream error"),
                    },
                })
                return

            usage = chunk.get("usage")
            if isinstance(usage, dict):
                parsed_usage = _extract_anthropic_usage(usage)
                if parsed_usage["input_tokens"] > 0 or parsed_usage["cache_read_input_tokens"] > 0:
                    input_tokens = parsed_usage["input_tokens"]
                    cache_read_input_tokens = parsed_usage["cache_read_input_tokens"]
                    cache_creation_input_tokens = parsed_usage["cache_creation_input_tokens"]
                if parsed_usage["output_tokens"] > 0:
                    output_tokens = parsed_usage["output_tokens"]
                    saw_upstream_usage = True

            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            delta = choice.get("delta") or {}

            if choice.get("finish_reason"):
                finish_reason = choice.get("finish_reason")

            reasoning = delta.get("reasoning_content")
            if reasoning:
                emitted_chars += len(str(reasoning))
                for evt in _emit_thinking(str(reasoning)):
                    yield evt

            content = delta.get("content")
            if content:
                content_str = str(content)
                emitted_chars += len(content_str)
                if holding_think:
                    think_buf += content_str
                    if THINK_END in think_buf:
                        think_part, _, rest = think_buf.partition(THINK_END)
                        holding_think = False
                        think_buf = ""
                        think_part = think_part.replace(THINK_OPEN, "").strip()
                        if think_part:
                            for evt in _emit_thinking(think_part):
                                yield evt
                        rest = rest.lstrip()
                        if rest:
                            for evt in _emit_text(rest):
                                yield evt
                else:
                    # 即使不在 strip_thinking 模式，如果模型首帧自带 <think> 也尽量识别
                    if not open_block_type and think_buf == "" and content_str.lstrip().startswith(THINK_OPEN):
                        holding_think = True
                        think_buf = content_str
                        if THINK_END in think_buf:
                            think_part, _, rest = think_buf.partition(THINK_END)
                            holding_think = False
                            think_buf = ""
                            think_part = think_part.replace(THINK_OPEN, "").strip()
                            if think_part:
                                for evt in _emit_thinking(think_part):
                                    yield evt
                            rest = rest.lstrip()
                            if rest:
                                for evt in _emit_text(rest):
                                    yield evt
                    else:
                        for evt in _emit_text(content_str):
                            yield evt

            tool_calls = delta.get("tool_calls") or []
            for tc in tool_calls:
                if isinstance(tc, dict):
                    if holding_think and think_buf:
                        # 工具调用开始了但没看到 </think>，兜底 flush
                        for evt in _emit_text(think_buf):
                            yield evt
                        holding_think = False
                        think_buf = ""
                    for evt in _emit_tool_delta(tc):
                        yield evt

        # 流结束兜底 flush 未闭合的 think_buf
        if holding_think and think_buf:
            for evt in _emit_text(think_buf):
                yield evt

        closed = _close_open_block()
        if closed:
            yield closed

        # 若上游完全未输出任何内容块，补一个空 text 块保证 Anthropic 客户端兼容
        if next_index == 0:
            yield _start_block("text", {"type": "text", "text": ""})
            closed = _close_open_block()
            if closed:
                yield closed

        stop_reason = "tool_use" if saw_tool_calls else _map_finish_reason(finish_reason)
        if not saw_upstream_usage and emitted_chars > 0:
            output_tokens = max(1, emitted_chars // 3)
        yield _sse_event("message_delta", {
            "type": "message_delta",
            "delta": {
                "stop_reason": stop_reason,
                "stop_sequence": None,
            },
            "usage": {
                "input_tokens": input_tokens,
                "cache_read_input_tokens": cache_read_input_tokens,
                "cache_creation_input_tokens": cache_creation_input_tokens,
                "output_tokens": output_tokens,
            },
        })
        yield _sse_event("message_stop", {"type": "message_stop"})
    finally:
        await upstream.aclose()


def estimate_input_tokens(body: dict[str, Any]) -> int:
    """对 /v1/messages/count_tokens 做简单近似估算（避免 Claude Code 报错）。"""
    chars = len(json.dumps(body.get("system", ""), ensure_ascii=False))
    chars += len(json.dumps(body.get("messages", []), ensure_ascii=False))
    chars += len(json.dumps(body.get("tools", []), ensure_ascii=False))
    return max(1, chars // 3)
