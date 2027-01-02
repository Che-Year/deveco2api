"""两种下游协议共用的 DevEco SSE 解码和结束检查。"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx


class UpstreamError(Exception):
    def __init__(self, message: str, code: int = 502, *, error: dict | None = None):
        super().__init__(message)
        self.error = error or {"message": message, "code": code}


def check_error(payload: dict) -> None:
    code = str(payload.get("errorCode") or 0)
    if code == "4016":
        raise UpstreamError("华为登录已失效", 401)
    if code not in ("0", "200"):
        raise UpstreamError(str(payload.get("errorMsg") or f"上游错误 {code}"))
    error = payload.get("error")
    if isinstance(error, dict):
        raise UpstreamError(str(error.get("message") or "上游返回错误"), error=error)
    if error:
        raise UpstreamError(str(error))


async def _frames(response: httpx.Response) -> AsyncIterator[str]:
    """按 SSE 空行分帧，允许注释、空心跳、无空格和多行 data。"""
    lines = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
        elif line.startswith("{") and not lines:
            # 某些网关在 event-stream 下直接写一行 JSON 错误。
            yield line
        elif not line and lines:
            raw = "\n".join(lines).strip()
            lines.clear()
            if raw:
                yield raw
    if lines:
        raw = "\n".join(lines).strip()
        if raw:
            yield raw


async def read_chunks(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """逐帧解码上游 SSE。

    首帧策略：上游（真实上游如此）会在 token 失效时以 200 + 普通 JSON ``{"errorCode":4016,...}``
    作答，而不是 event-stream。这里在产出任何 chunk 之前先做“首帧健康检查”：
    - 首个有效 JSON 若带非零 errorCode / error 对象 → 抛 ``UpstreamError``（4016 → 401，网关会刷新
      token 后重试一次；刷新失败则明确 502 提示重新登录，绝不当作空流成功结束）。
    - 首帧若是普通 JSON 且不带 ``choices``（也不是 [DONE]）→ 视为格式错误。
    """
    finished = False
    received = False
    first_frame = True
    async for raw in _frames(response):
        if raw == "[DONE]":
            break
        try:
            chunk = json.loads(raw)
        except ValueError as exc:
            raise UpstreamError("上游流式响应包含无效 JSON") from exc
        if not isinstance(chunk, dict):
            raise UpstreamError("上游流式响应格式错误")
        if first_frame:
            first_frame = False
            # 首帧：先检查错误码（4016/限流/error 对象），再要求 choices 字段存在
            check_error(chunk)
            if "choices" not in chunk:
                raise UpstreamError("上游流式响应缺少 choices")
        else:
            # 流中途的错误帧（如限流帧）同样抛出；正常纯 usage 帧（choices 缺失）兼容放行
            check_error(chunk)
            if "error" in chunk or str(chunk.get("errorCode") or "0") not in ("0", "200"):
                raise UpstreamError(str(chunk.get("errorMsg") or "上游返回错误"))
            if "choices" not in chunk:
                choices_probe = chunk.get("choices")
                if choices_probe is not None or ("usage" in chunk and len(chunk) <= 3):
                    pass
        choices = chunk.get("choices")
        if choices is None:
            # 兼容：流中尾帧可能只带 usage 指标
            if "usage" in chunk and received:
                yield chunk
                continue
            raise UpstreamError("上游流式响应缺少 choices")
        if not isinstance(choices, list):
            raise UpstreamError("上游流式响应缺少 choices")
        for choice in choices:
            if not isinstance(choice, dict) or not isinstance(choice.get("delta", {}), dict):
                raise UpstreamError("上游流式响应格式错误")
            delta = choice.get("delta", {})
            if any(delta.get(key) for key in ("content", "reasoning_content", "tool_calls", "function_call")):
                received = True
            if choice.get("finish_reason"):
                if not received and choice["finish_reason"] == "stop":
                    raise UpstreamError("上游回复为空")
                finished = True
        yield chunk
    if not finished:
        raise UpstreamError("上游回复中断，缺少 finish_reason" if received else "上游未返回有效回复")


async def normalize_chunks(first: dict, rest: AsyncIterator[dict], bare_thinking: bool) -> AsyncIterator[dict]:
    """只暂存可能的标签。旧模型会省略开标签，对首段做有限探测。"""
    opening, closing = "<think>", "</think>"
    mode = "prefix"
    pending = ""
    prefix_frames = 0
    chunk = first
    while chunk is not None:
        choices = chunk.get("choices")
        if choices:
            choice = choices[0]
            delta = choice.setdefault("delta", {})
            if delta.get("reasoning_content"):
                bare_thinking = False
            text = delta.get("content") or ""
            if mode != "text" and (text or choice.get("finish_reason") or delta.get("tool_calls")):
                pending += text
                flush = bool(choice.get("finish_reason") or delta.get("tool_calls"))
                if mode == "prefix":
                    prefix_frames += 1
                    stripped = pending.lstrip()
                    if stripped.startswith(opening):
                        pending = stripped[len(opening):]
                        mode = "thinking"
                    elif closing in pending:
                        mode = "thinking"
                    elif flush or len(pending) >= 128 or prefix_frames >= 4:
                        mode = "text"
                    elif not bare_thinking and not opening.startswith(stripped):
                        mode = "text"
                delta["content"] = ""
                if mode == "thinking":
                    thought, boundary, tail = pending.partition(closing)
                    if boundary:
                        mode = "text"
                        pending = tail.lstrip()
                    else:
                        # 只保留末尾可能跨帧的 </think> 片段。
                        keep = 0
                        if not flush:
                            for size in range(1, len(closing)):
                                if thought.endswith(closing[:size]):
                                    keep = size
                        pending = thought[len(thought) - keep:]
                        thought = thought[:len(thought) - keep]
                    if thought:
                        delta["reasoning_content"] = (delta.get("reasoning_content") or "") + thought
                if mode == "text":
                    delta["content"] = pending
                    pending = ""
        yield chunk
        try:
            chunk = await anext(rest, None)
        except (UpstreamError, httpx.HTTPError):
            if pending:
                # 断流时先交付已收到的片段，再发送错误事件。
                key = "reasoning_content" if mode == "thinking" else "content"
                yield {"choices": [{"index": 0, "delta": {key: pending}, "finish_reason": None}]}
            raise
