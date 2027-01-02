# -*- coding: utf-8 -*-
"""Anthropic Messages API 请求转换：/v1/messages 请求体 -> OpenAI/DevEco 请求体。

从 anthropic.py 抽出（anthropic.py 保留旧名字的 re-export）。包含模型解析、system 提取、
内容块降级与工具/工具结果互转，以及 ``estimate_input_tokens`` 估算。
"""

from __future__ import annotations

import json
from typing import Any

from .config import Config, resolve_model_id
from .tool_calls import _gen_tool_id, encode_tool_arguments
from .usage import _estimate_text_tokens


def resolve_anthropic_model(requested_model: str, config: Config) -> str:
    """将客户端请求的模型名解析为上游 DevEco 模型 ID。

    别名（``deveco.model_aliases``）优先于 ``claude-*`` 默认自动映射；目标为空时回落到默认模型。
    """
    return resolve_model_id(requested_model, config)[0]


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


def _convert_image_block(block: dict[str, Any]) -> dict[str, Any] | None:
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
    """将 Anthropic /v1/messages 请求转为 OpenAI 格式请求体。返回 (openai_body, resolved_model)。"""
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
                    args = encode_tool_arguments(block.get("input", {}))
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
            elif tct in ("any", "tool"):
                oai["tool_choice"] = "required"
            elif tct == "none":
                oai["tool_choice"] = "none"
        elif tc in ("auto", "none", "required"):
            oai["tool_choice"] = tc

    return oai, resolved_model


def estimate_input_tokens(body: dict[str, Any]) -> int:
    """估算一次 /v1/messages 请求的 input_tokens（用于 message_start 占位与 count_tokens）。"""
    total = 0

    system = body.get("system")
    if isinstance(system, str):
        total += _estimate_text_tokens(system)
    elif isinstance(system, list):
        for block in system:
            if isinstance(block, dict) and block.get("type") == "text":
                total += _estimate_text_tokens(str(block.get("text", "")))

    messages = body.get("messages") or []
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            total += 4  # role / 消息框架开销
            content = msg.get("content")
            if isinstance(content, str):
                total += _estimate_text_tokens(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        total += _estimate_text_tokens(str(block))
                        continue
                    btype = block.get("type")
                    if btype in ("text", "thinking"):
                        total += _estimate_text_tokens(str(block.get("text") or block.get("thinking") or ""))
                    elif btype == "tool_use":
                        total += _estimate_text_tokens(str(block.get("name", "")))
                        total += _estimate_text_tokens(json.dumps(block.get("input", {}), ensure_ascii=False))
                    elif btype == "tool_result":
                        inner = block.get("content")
                        total += _estimate_text_tokens(_flatten_content_blocks(inner))
                    elif btype == "image":
                        total += 1000  # 图像 token 无法从字符数推算，取 Anthropic 常见档位的中值

    tools = body.get("tools")
    if tools:
        for tool in tools if isinstance(tools, list) else []:
            if not isinstance(tool, dict):
                continue
            total += _estimate_text_tokens(str(tool.get("name", "")))
            total += _estimate_text_tokens(str(tool.get("description", "")))
            total += _estimate_text_tokens(json.dumps(tool.get("input_schema") or {}, ensure_ascii=False))

    return max(1, total)
