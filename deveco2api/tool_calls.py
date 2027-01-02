"""工具调用参数严格校验模块。

流式（``openai_sse_to_anthropic_sse``）与非流式（``openai_to_anthropic_response``）
共用同一套名称与参数校验，保证两种协议返回的可执行结果一致：

- 名称为空或仅空白 -> 拒绝（Trim 后为空即非法）
- 参数为空 / 仅空白 -> 沿用 Anthropic 无参数约定，解析为 ``{}``（空对象）
- 参数必须是合法 JSON 且顶层必须是对象；截断 JSON、数组、标量（字符串/数字/布尔/null）
  一律拒绝，原始解析逐字保留已合法对象（不重新序列化，避免改变精度或键序）
- 错误信息说明是哪类问题：名称缺失、参数截断（不完整）、参数不是 JSON 对象、参数不是合法 JSON

流式未完成调用绝不会被标记为可执行：一旦校验失败抛 ``IncompleteToolCallError``，
由上层在已开始响应时发协议内错误事件并终止，不补成功停止事件。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

EMPTY_OBJECT = "{}"


def _gen_tool_id() -> str:
    return f"toolu_{uuid.uuid4().hex[:24]}"


class ToolArgumentError(ValueError):
    """工具调用名称或参数不符合可执行约定。message 直接面向使用者，须可理解。"""

    def __init__(self, message: str, *, kind: str = "invalid"):
        super().__init__(message)
        self.kind = kind


class IncompleteToolCallError(ToolArgumentError):
    """上游工具调用未完成/不合法：名称缺失、参数截断或不是 JSON 对象。"""

    def __init__(self, message: str, *, kind: str = "incomplete"):
        super().__init__(message, kind=kind)


def validate_tool_name(raw: Any) -> str:
    """校验并返回去空白后的工具名。空名、仅空白、非字符串都是错误。"""
    if not isinstance(raw, str):
        raise IncompleteToolCallError("上游工具调用缺少有效的名称", kind="empty_name")
    name = raw.strip()
    if not name:
        raise IncompleteToolCallError("上游工具调用缺少名称（空名或空白名）", kind="empty_name")
    return name


def parse_tool_arguments(raw: Any) -> dict[str, Any]:
    """把完整的参数字符串解析为 dict；不完整或非对象抛 ``IncompleteToolCallError``。

    - ``None`` / ``""`` / 仅空白：按无参数约定返回新的空对象
    - 必须整体是一个 JSON 对象；容许对象前后的空白
    - 截断（JSON 在字符串/容器中途结束、括号未闭合等）单独归类为 ``truncated``，
      非对象（数组/标量）归类为 ``non_object``，便于上层区分原因
    """
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise IncompleteToolCallError("上游工具调用参数必须是 JSON 对象", kind="non_object")
    text = raw.strip()
    if not text:
        return {}
    if text == EMPTY_OBJECT:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        # json 模块对截断输入报 “Expecting ... / Unterminated string starting at ...”
        truncated = exc.msg.startswith("Expecting") or "Unterminated" in exc.msg or "more values" in exc.msg or exc.msg in ("Extra data",)
        if truncated:
            raise IncompleteToolCallError(
                f"上游工具调用参数不完整（截断的 JSON，{exc.msg}，位置 {exc.pos}）", kind="bad_json"
            ) from exc
        raise IncompleteToolCallError(
            f"上游工具调用参数不是合法 JSON：{exc.msg}", kind="bad_json"
        ) from exc
    if not isinstance(parsed, dict):
        kind = _kind_name(parsed)
        raise IncompleteToolCallError(
            f"上游工具调用参数必须是 JSON 对象，实际收到{kind}", kind="non_object"
        )
    return parsed


def decode_tool_arguments(raw: Any) -> dict[str, Any]:
    """打开上游给的 arguments（可能是已经解码的 dict 或原始字符串）。"""
    if isinstance(raw, dict):
        return raw
    return parse_tool_arguments(raw)


def encode_tool_arguments(value: Any) -> str:
    """Anthropic 请求 -> OpenAI 上游：把 tool_use.input 序列化成 arguments 字符串。

    input 必须是对象（Anthropic 协议要求）；若是历史对话里已经存好的 JSON 字符串则原样透传。
    """
    if isinstance(value, str):
        return value
    if value is None:
        return EMPTY_OBJECT
    if not isinstance(value, dict):
        raise IncompleteToolCallError("tool_use.input 必须是 JSON 对象", kind="non_object")
    return json.dumps(value, ensure_ascii=False) if value else EMPTY_OBJECT


def _kind_name(value: Any) -> str:
    if isinstance(value, list):
        return "数组"
    if isinstance(value, bool):
        return "布尔值"
    if isinstance(value, (int, float)):
        return "数字"
    if isinstance(value, str):
        return "字符串"
    return "null"
