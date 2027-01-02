# -*- coding: utf-8 -*-
"""请求生命周期与推理路径的公共部件（从 proxy.py 抽出）。

- ``RequestTracker``：一条逻辑请求从进入网关到终态的单调计时。只保存指标所需的少量状态，
  不保存正文；重试/刷新 token 不重置起点，也不产生第二条记录。
- ``ChatStream``：流式响应。客户端断开（响应开始前取消、传输中途取消、工具输出阶段取消）
  时取消对应的上游读取并关闭上游连接，清理恰好一次；取消语义继续向上传播。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, Optional

import httpx
from starlette.responses import StreamingResponse


class RequestTracker:
    """单条逻辑请求的指标收集器（按 task/请求隔离，不跨请求共享可变状态）。"""

    __slots__ = ("protocol", "model", "stream", "estimated_input_tokens", "started_at", "first_token_at",
                 "last_token_at", "output_estimated_tokens", "finalized", "_monotonic", "usage", "_nonstream_output_text")

    def __init__(self, protocol: str, model: str, *, stream: bool, estimated_input_tokens: int = 0,
                 monotonic: Callable[[], float] = time.monotonic):
        self.protocol = protocol
        self.model = model
        self.stream = stream
        self.estimated_input_tokens = estimated_input_tokens
        self._monotonic = monotonic
        self.started_at = monotonic()
        self.first_token_at: Optional[float] = None
        self.last_token_at: Optional[float] = None
        self.output_estimated_tokens: Optional[int] = None
        self.finalized = False
        # 路由与网关内部在终态提交时读取：上游原始 usage（None=未上报）与非流式可见文本
        self.usage: dict[str, Any] | None = None
        self._nonstream_output_text = ""

    def mark_content(self, chars: int = 1) -> None:
        """收到一段非空内容增量（文本/思考/工具参数），role 帧、心跳、纯 usage 帧不调用。"""
        if chars <= 0:
            return
        now = self._monotonic()
        if self.first_token_at is None:
            self.first_token_at = now
        self.last_token_at = now

    def outcome(self, status: str, *, error_category: Optional[str] = None, usage: Any = None,
                finished_at: Optional[float] = None) -> dict[str, Any]:
        """生成终态事实；由路由交给监控（此处不落盘）。"""
        now = finished_at if finished_at is not None else self._monotonic()
        duration = max(0.0, now - self.started_at)
        ttft = None if self.first_token_at is None else max(0.0, self.first_token_at - self.started_at)
        generation = None
        if self.first_token_at is not None and self.last_token_at is not None and self.last_token_at >= self.first_token_at:
            generation = max(0.0, self.last_token_at - self.first_token_at)
        return {
            "protocol": self.protocol,
            "model": self.model,
            "status": status,
            "error_category": error_category,
            "usage": usage,
            "estimated_input_tokens": self.estimated_input_tokens,
            "ttft_seconds": ttft,
            "duration_seconds": duration,
            "generation_seconds": generation,
            "started_at": self.started_at,
            "finished_at": now,
            "first_token_at": self.first_token_at,
            "stream": self.stream,
            "streaming": self.stream,
            "output_estimated_tokens": self.output_estimated_tokens,
        }


class StreamFailure(Exception):
    """流已在协议内发出 error 事件并终止；``payload`` 是那条 SSE 事件，``cause`` 是原始异常。"""

    def __init__(self, payload: str, cause: BaseException):
        super().__init__(str(cause))
        self.payload = payload
        self.cause = cause


class GuardedEvents:
    """包装事件生成器：把 ``StreamFailure`` 转成最后一条协议内 error 事件并结束迭代。

    取消（CancelledError）与生成器关闭（GeneratorExit）不是 StreamFailure，会原样传播；
    任何非取消异常都不会被伪装成正常完成。
    """

    def __init__(self, events: AsyncIterator[str], failure: dict[str, BaseException] | None = None):
        self._events = events
        self.failure = failure if failure is not None else {}
        self._done = False
        self.finished_normally = False
        self.saw_error_payload = False

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if self._done:
            raise StopAsyncIteration
        try:
            return await self._events.__anext__()
        except StreamFailure as failure:
            self._done = True
            self.failure["exc"] = failure.cause
            self.saw_error_payload = True
            return failure.payload
        except StopAsyncIteration:
            self._done = True
            self.finished_normally = True
            raise
        except (asyncio.CancelledError, GeneratorExit):
            self._done = True
            raise
        except Exception as exc:
            # 未预料到的内部异常：同样按上游流错误收尾，不留下“看似成功”的半截流
            self._done = True
            self.failure["exc"] = exc
            self.saw_error_payload = True
            message = "上游流式响应中断或格式错误"
            payload = {"error": {"type": "api_error", "message": message}}
            return f"event: error\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    async def aclose(self) -> None:
        aclose = getattr(self._events, "aclose", None)
        if aclose is not None:
            await aclose()


class ChatStream(StreamingResponse):
    """真正的 StreamingResponse 子类（FastAPI 只认 Response 子类，包装器会被当 JSON 序列化）。

    取消/断开时的清理约定：
    - 客户端在响应头发出前（或第一帧到达前）断开：StreamingResponse 的任务组被取消 →
      取消上游读取并以 shield 关闭上游响应。
    - 传输中途断开：发送失败/取消 → 同上。
    - 工具输出阶段断开：同上，清理无条件执行。
    清理使用 shield，避免清理本身被取消作用域打断而漏关上游；只执行一次（``_cleanup_lock``）。
    """

    def __init__(self, upstream: httpx.Response, events: AsyncIterator[str], *,
                 on_closed: Optional[Callable[[], None]] = None):
        super().__init__(events, media_type="text/event-stream")
        self.upstream = upstream
        self.guard = events if isinstance(events, GuardedEvents) else None
        self.cancelled = False
        self.on_closed: Optional[Callable[[], None]] = on_closed
        self._cleanup_lock = asyncio.Lock()
        self.closed = False


    def set_header(self, key: str, value: str) -> None:
        self.headers[key] = value

    async def __call__(self, scope, receive, send):
        try:
            await StreamingResponse.__call__(self, scope, receive, send)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        finally:
            await self._cleanup()

    async def _cleanup(self) -> None:
        async def _close() -> None:
            async with self._cleanup_lock:
                if self.closed:
                    return
                self.closed = True
                try:
                    await self.upstream.aclose()
                except Exception:
                    # 关闭阶段的异常不应掩盖原始取消/中断
                    pass
                callback = self.on_closed
                if callback is not None:
                    try:
                        callback()
                    except Exception:
                        pass

        # shield：即便外层任务组处于取消状态，也要把上游连接真正关掉再返回。
        await asyncio.shield(_close())
