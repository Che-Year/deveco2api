# -*- coding: utf-8 -*-
"""Anthropic Messages API (/v1/messages) 与 OpenAI/DevEco 协议双向转换（兼容门面）。

历史实现全部集中在本文件，现按职责拆分为独立模块；这里只重新导出原有名字，
保证 ``from deveco2api.anthropic import ...`` 等既有导入路径（proxy、测试、脚本）不变：

- ``tool_calls``           共享的工具名与参数校验（流式/非流式同一套规则）
- ``usage``                用量归一化、缓存命中拆分、token 估算
- ``anthropic_request``    请求方向转换、模型解析、输入估算
- ``anthropic_response``   非流式响应转换
- ``anthropic_sse``        流式 SSE 状态机
"""

from __future__ import annotations

from typing import Optional

from fastapi import Request
from fastapi.responses import JSONResponse

from .anthropic_request import (
    _convert_image_block,
    _extract_system_text,
    _flatten_content_blocks,
    anthropic_to_openai_request,
    estimate_input_tokens,
    resolve_anthropic_model,
)
from .anthropic_request import _gen_tool_id
from .anthropic_response import (
    _normalize_tool_call,
    _parse_tool_args,
    openai_to_anthropic_response,
)
from .anthropic_response import _gen_msg_id
from .anthropic_sse import THINK_END, THINK_OPEN, _map_finish_reason, _sse_event, openai_sse_to_anthropic_sse
from .config import Config
from .streaming import UpstreamError
from .tool_calls import (
    EMPTY_OBJECT,
    IncompleteToolCallError,
    ToolArgumentError,
    decode_tool_arguments,
    encode_tool_arguments,
    parse_tool_arguments,
    validate_tool_name,
)
from .usage import (
    _cache_hits,
    _estimate_text_tokens,
    _extract_anthropic_usage,
    normalize_openai_cache,
)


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


__all__ = [
    "THINK_OPEN", "THINK_END", "EMPTY_OBJECT",
    "IncompleteToolCallError", "ToolArgumentError",
    "anthropic_error", "verify_anthropic_api_key", "resolve_anthropic_model",
    "anthropic_to_openai_request", "openai_to_anthropic_response", "openai_sse_to_anthropic_sse",
    "estimate_input_tokens", "validate_tool_name", "parse_tool_arguments",
    "decode_tool_arguments", "encode_tool_arguments", "normalize_openai_cache",
]
