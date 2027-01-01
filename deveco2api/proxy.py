# -*- coding: utf-8 -*-
"""OpenAI 兼容 API 代理，转发至 DevEco MaaS。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from datetime import datetime
from functools import lru_cache
from typing import Any, Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import __version__
from .anthropic import (
    _cache_hits,
    _extract_anthropic_usage,
    anthropic_error,
    anthropic_to_openai_request,
    estimate_input_tokens,
    openai_sse_to_anthropic_sse,
    openai_to_anthropic_response,
    verify_anthropic_api_key,
)
from .auth import refresh_access_token_sync
from .config import Config, save_auth_to_config
from .id import chat_id, message_id, session_id
from .logger import setup_logger
from .prefix_usage import PrefixMeter, PrefixSample
from .streaming import UpstreamError, check_error, normalize_chunks, read_chunks

logger = setup_logger("deveco2api.proxy")


bearer_scheme = HTTPBearer(auto_error=False)


class _ChatStream(StreamingResponse):
    """客户端取消请求或发送失败时也要释放上游连接。"""

    def __init__(self, upstream: httpx.Response, events: AsyncIterator[str]):
        super().__init__(events, media_type="text/event-stream")
        self.upstream = upstream

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.upstream.aclose()


@lru_cache(maxsize=1024)
def _get_chat_id(session_id_value: str) -> str:
    return chat_id()


def _sticky_session() -> dict[str, Any]:
    # 复用中的上游会话（session_reuse 时用）：进程内单例，asyncio 单线程无需锁
    if not hasattr(_sticky_session, "state"):
        _sticky_session.state = {"id": "", "at": 0.0}
    return _sticky_session.state


def resolve_session_id(request_body: dict[str, Any], config: Config) -> str:
    """决定本次请求用的上游会话。

    客户端显式给了 session_id 就用它的；否则按 deveco.session_reuse 决定：
    复用同一个会话（实测：上游真正会拦的是「新建会话」——约 5 次/分就 429
    UserSessionLimitExceeded，而同一会话内连发 64 次全 200），还是每请求新开一个
    （老行为，实际可用速率约 5 次/分）。
    """
    explicit = str(request_body.get("session_id") or "").strip()
    if explicit:
        return explicit
    if not config.deveco.session_reuse:
        return session_id()

    ttl = float(config.deveco.session_ttl_minutes or 30) * 60.0
    state = _sticky_session()
    now = time.monotonic()
    if not state["id"] or now - state["at"] >= ttl:
        old = state["id"]
        state["id"], state["at"] = session_id(), now
        if old:
            logger.info("复用会话轮换: %s → %s", old, state["id"])
    return state["id"]


def _verify_api_key(
    config: Config,
    credentials: Optional[HTTPAuthorizationCredentials],
    request: Optional[Request] = None,
) -> None:
    expected = config.server.api_key
    if not expected:
        return
    token = credentials.credentials if credentials is not None else ""
    if not token and request is not None:
        token = request.headers.get("x-api-key", "").strip()
    if token != expected:
        raise HTTPException(status_code=401, detail="Invalid API key")


def _build_deveco_headers(config: Config, session_id_value: str, user_msg_id: str) -> dict[str, str]:
    access_token = config.deveco.auth.access_token
    chat_id_value = _get_chat_id(session_id_value)
    headers: dict[str, str] = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "Chat-Id": chat_id_value,
        "Session-Id": session_id_value,
        "x-deveco-client": config.deveco.client,
        "x-deveco-project": config.deveco.project,
        "x-deveco-request": user_msg_id,
        "x-deveco-session": session_id_value,
        "User-Agent": config.deveco.user_agent,
        "lang": "en",
        "Accept": "*/*",
    }
    return headers


def _validate_and_select_tool(body: Any, *, anthropic: bool) -> None:
    if not isinstance(body, dict):
        raise ValueError("请求体必须是 JSON 对象")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages 必须是非空数组")
    for msg in messages:
        if not isinstance(msg, dict) or not isinstance(msg.get("role"), str):
            raise ValueError("每条消息都需要 role")
        content = msg.get("content")
        if content is None and (msg.get("tool_calls") or msg.get("function_call")):
            continue
        if not isinstance(content, (str, list)):
            raise ValueError("content 必须是字符串或内容块数组")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict) or not isinstance(block.get("type"), str):
                    raise ValueError("内容块需要 type")
                if block["type"] == "text" and not isinstance(block.get("text"), str):
                    raise ValueError("text 必须是字符串")
                if block["type"] == "image_url" and not isinstance(block.get("image_url"), dict):
                    raise ValueError("image_url 必须是对象")
    if not isinstance(body.get("stream", False), bool):
        raise ValueError("stream 必须是布尔值")
    if "model" in body and (not isinstance(body["model"], str) or not body["model"].strip()):
        raise ValueError("model 必须是非空字符串")
    limit = body.get("max_tokens", 1)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("max_tokens 必须是正整数")
    tools = body.get("tools", [])
    if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
        raise ValueError("tools 必须是对象数组")
    choice = body.get("tool_choice")
    if not isinstance(choice, dict):
        if choice not in (None, "auto", "none", "required"):
            raise ValueError("tool_choice 不受支持")
        return
    if anthropic and choice.get("type") in ("auto", "any", "none"):
        return
    if choice.get("type") != ("tool" if anthropic else "function"):
        raise ValueError("tool_choice 类型无效")
    # 上游只接受字符串枚举，通过限制候选工具精确保留指定函数。
    target = choice if anthropic else choice.get("function")
    name = target.get("name") if isinstance(target, dict) else None
    if not isinstance(name, str) or not name:
        raise ValueError("tool_choice 缺少工具名")
    for tool in tools:
        function = tool if anthropic else tool.get("function")
        if isinstance(function, dict) and function.get("name") == name:
            body["tools"] = [tool]
            return
    raise ValueError("tool_choice 指定的工具未在 tools 中声明")


def _normalize_messages(
    messages: list[dict[str, Any]], keep_vision: bool = False, *, replay_reasoning: bool = False
) -> list[dict[str, Any]]:
    """保留原始 messages；keep_vision=True 时多模态 content 数组原样透传。

    实测：只有 Qwen3_VL_235B_A22B_Instruct 收图（OpenAI 的 image_url + data URL 形状），
    GLM-5.1/5.3 带图直接 403 ModelServiceError。所以默认仍把图片降级为 "[image: url]" 文本，
    只对 config.deveco.vision_models 命中的模型保留结构化 content。
    """
    normalized: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content", "")
        if isinstance(content, list) and not keep_vision:
            # 简单将多模态内容拼接为文本；实际可按需扩展
            parts = []
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "text":
                        parts.append(part.get("text", ""))
                    elif part.get("type") == "image_url":
                        parts.append(f"[image: {part.get('image_url', {}).get('url', '')}]")
            content = "\n".join(parts)
        item: dict[str, Any] = {"role": role, "content": content}
        # 保留工具/函数调用字段，否则多轮工具对话会被截断
        for key in ("name", "tool_calls", "tool_call_id", "function_call"):
            if key in m:
                item[key] = m[key]
        if replay_reasoning and role == "assistant" and m.get("tool_calls") and isinstance(m.get("reasoning_content"), str):
            item["reasoning_content"] = m["reasoning_content"]
        normalized.append(item)
    return normalized


THINK_END = "</think>"


def _strip_thinking_nonstream(payload: dict[str, Any]) -> dict[str, Any]:
    """非流式：content 中 </think> 之前是上游未剥离的思维链，拆到 reasoning_content。"""
    for choice in payload.get("choices") or []:
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, str) and THINK_END in content:
            think, _, answer = content.partition(THINK_END)
            message["content"] = answer.lstrip()
            think = think.lstrip().removeprefix("<think>")
            if think.strip():
                existing = message.get("reasoning_content") or ""
                message["reasoning_content"] = existing + think
    return payload


def _normalize_openai_cache(usage: Any, cumulative: dict | None = None) -> None:
    """两种协议采用相同的命中数，保留其他 token 明细。"""
    if not isinstance(usage, dict):
        return
    hits = _cache_hits(cumulative if cumulative is not None else usage)
    details = usage.get("prompt_tokens_details")
    if hits is not None:
        if not isinstance(details, dict):
            details = usage["prompt_tokens_details"] = {}
        details["cached_tokens"] = hits
    elif isinstance(details, dict):
        details.pop("cached_tokens", None)
        if not details:
            del usage["prompt_tokens_details"]


def _upstream_error_status(err: dict[str, Any]) -> int:
    """把上游 error 对象映射为 HTTP 状态码（限流→429，其余按 code，兜底 502）。"""
    if err.get("type") == "UserSessionLimitExceeded":
        return 429
    try:
        code = int(err.get("code", 0))
    except (TypeError, ValueError):
        code = 0
    return code if 400 <= code <= 599 else 502


def _extract_http_error(resp: httpx.Response) -> dict[str, Any]:
    """从上游 HTTP 错误响应中取出 error 对象（取不到则兜底为 message）。"""
    try:
        payload = resp.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            return err
        msg = payload.get("errorMsg") or payload.get("message") or payload.get("detail")
        if msg:
            return {"message": str(msg), "code": str(resp.status_code)}
    return {"message": f"Upstream HTTP {resp.status_code}: {resp.text[:300]}", "code": str(resp.status_code)}


def _build_deveco_body(config: Config, request_body: dict[str, Any]) -> dict[str, Any]:
    model = request_body.get("model", config.deveco.model)
    keep_vision = bool(config.deveco.pass_through_images) or (model in (config.deveco.vision_models or []))
    is_deepseek = model.lower().startswith("deepseek")
    messages = _normalize_messages(request_body.get("messages", []), keep_vision, replay_reasoning=is_deepseek)
    stream = request_body.get("stream", False)
    max_tokens = request_body.get("max_tokens", 32000)

    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if stream:
        body["stream_options"] = {"include_usage": True}

    if is_deepseek:
        # DSH 自定义 OpenAI 路由可能只发 effort，DevEco 需要显式开关。
        thinking = request_body.get("thinking")
        mode = thinking.get("type") if isinstance(thinking, dict) else None
        effort = request_body.get("reasoning_effort")
        if mode is None:
            if effort in ("off", "none"):
                mode = "disabled"
            elif effort in ("minimal", "low", "medium", "high", "xhigh", "max"):
                mode = "enabled"
        if mode in ("enabled", "disabled"):
            body["thinking"] = {"type": mode}
            if mode == "enabled" and effort in ("high", "max"):
                body["reasoning_effort"] = effort

    # 透传工具调用相关参数
    if "tools" in request_body:
        body["tools"] = request_body["tools"]
    if "tool_choice" in request_body:
        tc = request_body["tool_choice"]
        # DevEco 后端只接受字符串枚举，OpenAI 对象形式统一映射为 required
        if isinstance(tc, dict) and tc.get("type") == "function":
            body["tool_choice"] = "required"
        elif tc in ("none", "auto", "required"):
            body["tool_choice"] = tc
        else:
            body["tool_choice"] = "auto"

    # 透传其他常见参数
    for key in ("temperature", "top_p", "frequency_penalty", "presence_penalty", "stop", "seed"):
        if key in request_body:
            body[key] = request_body[key]
    return body


def _format_reset_time(raw: Any) -> Optional[str]:
    """规范化上游的重置时间串（精确到分钟）。

    上游返回形如 "2026-12-27 00:00:00"，**已经是本地时区（CST）的墙上时间**，不是 UTC：
    实测 2026-12-26 00:09 CST 查询返回 "2026-12-27 00:00:00"，且用量恰在零点归零。
    因此这里不做任何时区换算，只统一格式，避免多减/多加 8 小时。
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed.strftime("%Y-%m-%d %H:%M")
    return text


def _create_app(config: Config, config_path: str = "config.toml") -> FastAPI:
    app = FastAPI(title="DevEco2API", version=__version__)

    # 复用异步 httpx 客户端，保持连接池
    client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
    # 串行化 token 刷新（保活定时器与请求 401 路径可能并发）
    refresh_lock = asyncio.Lock()
    prefix_meter = PrefixMeter()
    stats: dict[str, Any] = {"request_count": 0, "last_error": "", "last_model": ""}
    # 本次运行内的 token 用量累计（来自上游 usage，不是估算）。
    # requests：累加了 token 的请求数；unreported_requests：上游没给 usage 的请求
    # （如流中断/报错，或上游不再附带 usage 帧），这部分 token 未计入、不能当成 0。
    usage_totals: dict[str, int] = {
        "requests": 0,
        "unreported_requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }

    def _record_usage(usage: Optional[dict[str, Any]]) -> None:
        """把一次请求的 usage 累加进 usage_totals；usage 为 None 表示上游没给统计。"""
        if usage is None:
            usage_totals["unreported_requests"] += 1
            return
        if not isinstance(usage, dict):
            return
        usage_totals["requests"] += 1
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            try:
                usage_totals[key] += max(0, int(usage.get(key) or 0))
            except (TypeError, ValueError):
                pass

    keeper_task = None

    @app.on_event("shutdown")
    async def _close_client():
        tasks = [task for task in (quota_task, keeper_task) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.aclose()

    @app.get("/v1/models")
    async def list_models(
        request: Request,
        credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        _verify_api_key(config, credentials, request)
        if not config.deveco.auth.access_token:
            raise HTTPException(status_code=401, detail="未登录华为账号，请先完成登录")
        url = f"{config.deveco.base_url.rstrip('/')}/codeGenie/modelConfig"
        params = {"localVersion": "0", "pluginVersion": "CLI.0.2.0"}
        headers = {
            "Authorization": f"Bearer {config.deveco.auth.access_token}",
            "Content-Type": "application/json",
            "User-Agent": config.deveco.user_agent,
            "Accept": "*/*",
        }
        async def _fetch_model_config() -> dict:
            resp = await client.get(url, params=params, headers=headers)
            resp.raise_for_status()
            return resp.json()

        try:
            data = await _fetch_model_config()
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (401, 403) or not await _try_refresh_token():
                logger.error("获取模型列表失败: %s", e)
                raise HTTPException(status_code=502, detail=f"Upstream error: {e}")
            headers["Authorization"] = f"Bearer {config.deveco.auth.access_token}"
            try:
                data = await _fetch_model_config()
            except httpx.HTTPError as e2:
                logger.error("刷新后获取模型列表失败: %s", e2)
                raise HTTPException(status_code=502, detail=f"Upstream error: {e2}")
        except httpx.HTTPError as e:
            logger.error("获取模型列表失败: %s", e)
            raise HTTPException(status_code=502, detail=f"Upstream error: {e}")

        # token 失效时上游可能返回 200 + errorCode（不抛 HTTP 错误）：刷新后重试一次
        if not (data.get("success") is True or data.get("code") == 200):
            if await _try_refresh_token():
                headers["Authorization"] = f"Bearer {config.deveco.auth.access_token}"
                try:
                    data = await _fetch_model_config()
                except httpx.HTTPError as e2:
                    logger.error("刷新后获取模型列表失败: %s", e2)
                    raise HTTPException(status_code=502, detail=f"Upstream error: {e2}")

        models: list[dict[str, Any]] = []
        body = data.get("body", {})
        for group in body.get("inner_models", []):
            for cfg in group.get("model_configs", []):
                model_id = cfg.get("model_id")
                if model_id:
                    item: dict[str, Any] = {
                        "id": model_id,
                        "object": "model",
                        "created": int(time.time()),
                        "owned_by": group.get("group_name", "deveco"),
                    }
                    if cfg.get("context_window") is not None:
                        item["context_window"] = cfg["context_window"]
                    if cfg.get("output") is not None:
                        item["max_output_tokens"] = cfg["output"]
                    if cfg.get("thinking_mode") is not None:
                        item["thinking_mode"] = cfg["thinking_mode"]
                    if cfg.get("tool_call_mode") is not None:
                        item["tool_call_mode"] = cfg["tool_call_mode"]
                    models.append(item)
        return {"object": "list", "data": models}

    async def _try_refresh_token(failed_auth: Optional[str] = None) -> bool:
        """使用 jwt_token 刷新 access_token，成功则更新内存与配置文件。"""
        jwt_token = config.deveco.auth.jwt_token
        if not jwt_token:
            return False
        base_url = config.deveco.base_url.rstrip("/")
        async with refresh_lock:
            # 等锁期间其他请求可能已经刷新成功。
            if failed_auth and failed_auth != f"Bearer {config.deveco.auth.access_token}":
                return True
            try:
                data = await asyncio.to_thread(refresh_access_token_sync, base_url, jwt_token)
                user_info = data["userInfo"]
                if not user_info.get("accessToken"):
                    raise ValueError("刷新结果缺少 accessToken")
                config.deveco.auth.access_token = user_info["accessToken"]
                config.deveco.auth.refresh_token = user_info.get("refreshToken", "")
                config.deveco.auth.user_id = user_info.get("userId", "")
                config.deveco.auth.user_name = user_info.get("name", "")
                await asyncio.to_thread(save_auth_to_config, config, config_path)
                logger.info("access_token 刷新成功")
                return True
            except Exception as e:
                logger.error("刷新 access_token 失败: %s", e)
                return False

    async def _token_keeper(interval_s: float) -> None:
        """定时保活刷新（参考 workbuddy2api-panel 的 token keepalive）：
        让 access_token 常新、会话保持活跃；失败时旧 token 仍然有效，下一轮自动重试。"""
        fails = 0
        while True:
            await asyncio.sleep(interval_s)
            if await _try_refresh_token():
                fails = 0
                logger.info("token 保活刷新成功")
            else:
                fails += 1
                if fails >= 3:
                    logger.error(
                        "token 保活连续 %d 次失败，如持续失败请重新登录: python main.py --login", fails
                    )
                else:
                    logger.warning("token 保活刷新失败（连续 %d 次）", fails)

    @app.on_event("startup")
    async def _start_token_keeper() -> None:
        nonlocal keeper_task
        hours = float(config.deveco.keepalive_hours or 0)
        if hours > 0:
            keeper_task = asyncio.create_task(_token_keeper(hours * 3600))
            logger.info("token 保活已启用：每 %s 小时自动刷新一次", hours)
        else:
            logger.info("token 保活未启用（deveco.keepalive_hours = 0）")

    async def _stream_events(chunks: AsyncIterator[dict], model: str | None, est_in: int,
                             initial_usage: dict | None, sample: PrefixSample):
        def record_completed(usage):
            prefix_meter.complete(sample)
            _record_usage(usage)

        try:
            if model is not None:
                async for event in openai_sse_to_anthropic_sse(
                    chunks, model, estimated_input_tokens=est_in, initial_usage=initial_usage, on_usage=record_completed
                ):
                    yield event
            else:
                cumulative_usage = {}
                async for chunk in chunks:
                    usage = chunk.get("usage")
                    if usage:
                        cumulative_usage.update(usage)
                        _normalize_openai_cache(usage, cumulative_usage)
                    for choice in chunk["choices"]:
                        choice.setdefault("delta", {}).setdefault("role", "assistant")
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                record_completed(_extract_anthropic_usage(cumulative_usage) if cumulative_usage else None)
                yield "data: [DONE]\n\n"
        except (UpstreamError, httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            message = str(exc) if isinstance(exc, UpstreamError) else "上游流式响应中断或格式错误"
            stats["last_error"] = message
            logger.warning("流式请求失败: %s", exc)
            _record_usage(None)
            payload = {"error": {"type": "api_error", "message": message}}
            prefix = ""
            if model is not None:
                payload["type"] = "error"
                prefix = "event: error\n"
            yield f"{prefix}data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    async def _post_chat(url: str, headers: dict, body: dict, sample: PrefixSample, model: str | None, est_in: int):
        request = client.build_request("POST", url, headers=headers, json=body)
        response = await client.send(request, stream=True)
        streaming = False
        try:
            if response.status_code == 401:
                raise UpstreamError("华为登录已失效", 401)
            if response.status_code != 200:
                await response.aread()
                error = _extract_http_error(response)
                raise UpstreamError(str(error.get("message") or error), error=error)

            if body["stream"] and "application/json" not in response.headers.get("content-type", "").lower():
                # 先检查第一个有效帧，确保 4016、限流等仍能转成 HTTP 错误。
                chunks = read_chunks(response)
                first = await anext(chunks)
                # 显式思考请求也可能只带结束标签，普通 DeepSeek 回复仍立即下发。
                bare = body.get("thinking", {}).get("type") == "enabled" or (
                    body["model"] in (config.deveco.thinking_models or [])
                    and not body["model"].lower().startswith("deepseek")
                )
                normalized = normalize_chunks(first, chunks, bare)
                result = _ChatStream(response, _stream_events(normalized, model, est_in, first.get("usage"), sample))
                streaming = True
                return result

            await response.aread()
            try:
                data = response.json()
            except ValueError as exc:
                raise UpstreamError("上游未返回有效 JSON") from exc
            if not isinstance(data, dict):
                raise UpstreamError("上游响应格式错误")
            check_error(data)
            if body["stream"]:
                raise UpstreamError("上游未返回流式响应")
            choices = data.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise UpstreamError("上游未返回有效回复")
            msg = choices[0].get("message")
            if not isinstance(msg, dict) or not any(msg.get(key) for key in (
                "content", "tool_calls", "function_call", "reasoning_content", "refusal"
            )):
                raise UpstreamError("上游回复为空")
            if model is not None:
                reported = bool(data.get("usage"))
                data = openai_to_anthropic_response(data, model)
                _record_usage(data["usage"] if reported else None)
            else:
                usage = data.get("usage")
                _record_usage(_extract_anthropic_usage(usage) if usage else None)
                _normalize_openai_cache(usage)
                data = _strip_thinking_nonstream(data)
            return JSONResponse(content=data)
        finally:
            if not streaming:
                await response.aclose()

    async def _call_upstream(url: str, headers: dict, body: dict, sample: PrefixSample,
                             model: str | None = None, est_in: int = 0):
        for attempt in range(2):
            try:
                response = await _post_chat(url, headers, body, sample, model, est_in)
                if not body["stream"]:
                    prefix_meter.complete(sample)
                if sample.percent is not None:
                    response.headers["X-DevEco-Estimated-Hit-Percent"] = str(sample.percent)
                return response
            except UpstreamError as exc:
                error = exc.error
                status = _upstream_error_status(error)
                if status == 401:
                    if attempt == 0 and await _try_refresh_token(headers["Authorization"]):
                        headers["Authorization"] = f"Bearer {config.deveco.auth.access_token}"
                        continue
                    status = 502
                    error = {"message": "华为登录已失效，自动刷新未能恢复，请在 DevEco2API 中重新登录",
                             "code": "upstream_auth_failed"}
                message = str(error.get("message") or error)
                stats["last_error"] = message
                logger.warning("上游 HTTP %s: %s", status, message)
                if model is not None:
                    return anthropic_error(status, message, "rate_limit_error" if status == 429 else "api_error")
                return JSONResponse(status_code=status, content={"error": error})

    @app.post("/v1/chat/completions")
    async def chat_completions(
        request: Request,
        credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        _verify_api_key(config, credentials, request)
        if not config.deveco.auth.access_token:
            raise HTTPException(status_code=401, detail="未登录华为账号，请先完成登录")
        try:
            request_body = await request.json()
            _validate_and_select_tool(request_body, anthropic=False)
        except ValueError as e:
            return JSONResponse(status_code=400, content={"error": {"type": "invalid_request_error", "message": str(e)}})

        stream = request_body.get("stream", False)
        session_id_value = resolve_session_id(request_body, config)
        user_msg_id = message_id()

        deveco_body = _build_deveco_body(config, request_body)
        stats["request_count"] += 1
        stats["last_model"] = str(deveco_body.get("model", ""))
        base_url = config.deveco.base_url.rstrip("/")
        path = "/sse/codeGenie/maas/v2"
        if stream:
            url = f"{base_url}{path}/chat/completions"
        else:
            url = f"{base_url}{path}/no-stream/chat/completions"

        logger.info("POST %s model=%s stream=%s", url, deveco_body.get("model"), stream)

        deveco_headers = _build_deveco_headers(config, session_id_value, user_msg_id)
        logger.debug(
            "headers=%s",
            {
                k: (v[:20] + "..." if k.lower() in ("authorization", "jwttoken") else v)
                for k, v in deveco_headers.items()
            },
        )

        try:
            sample = prefix_meter.sample(request, request_body, deveco_body)
            return await _call_upstream(url, deveco_headers, deveco_body, sample)
        except httpx.HTTPError as e:
            stats["last_error"] = str(e)
            logger.error("上游请求异常: %s", e)
            raise HTTPException(status_code=502, detail=f"Upstream error: {e}")

    @app.post("/v1/messages")
    async def anthropic_messages(request: Request):
        auth_err = verify_anthropic_api_key(config, request)
        if auth_err is not None:
            return auth_err
        if not config.deveco.auth.access_token:
            return anthropic_error(401, "未登录华为账号，请先在 DevEco2API 应用中登录", "authentication_error")
        try:
            request_body = await request.json()
            _validate_and_select_tool(request_body, anthropic=True)
        except ValueError as e:
            return anthropic_error(400, str(e), "invalid_request_error")

        stream = bool(request_body.get("stream", False))
        requested_model = str(request_body.get("model") or config.deveco.model)
        deveco_body, resolved_model = anthropic_to_openai_request(request_body, config)
        deveco_body["stream"] = stream
        if stream:
            deveco_body["stream_options"] = {"include_usage": True}

        session_id_value = resolve_session_id(request_body, config)
        user_msg_id = message_id()
        stats["request_count"] += 1
        stats["last_model"] = resolved_model

        base_url = config.deveco.base_url.rstrip("/")
        path = "/sse/codeGenie/maas/v2"
        url = f"{base_url}{path}/chat/completions" if stream else f"{base_url}{path}/no-stream/chat/completions"

        logger.info(
            "POST /v1/messages -> %s (req_model=%s -> %s, stream=%s)",
            url, requested_model, resolved_model, stream,
        )

        est_in = estimate_input_tokens(request_body)
        deveco_headers = _build_deveco_headers(config, session_id_value, user_msg_id)
        try:
            sample = prefix_meter.sample(request, request_body, deveco_body)
            return await _call_upstream(url, deveco_headers, deveco_body, sample, resolved_model, est_in)
        except httpx.HTTPError as e:
            stats["last_error"] = str(e)
            return anthropic_error(502, f"Upstream error: {e}")

    @app.post("/v1/messages/count_tokens")
    async def anthropic_count_tokens(request: Request):
        auth_err = verify_anthropic_api_key(config, request)
        if auth_err is not None:
            return auth_err
        try:
            request_body = await request.json()
            _validate_and_select_tool(request_body, anthropic=True)
        except ValueError as e:
            return anthropic_error(400, str(e), "invalid_request_error")
        return {"input_tokens": estimate_input_tokens(request_body)}

    # 配额查询缓存：桌面端每 3 秒轮询 /api/status，不必每次都打上游
    quota_data = None
    quota_next = 0.0
    quota_failures = 0
    quota_task = None

    async def _fetch_quota() -> Optional[dict[str, Any]]:
        """查询上游用量配额（POST /sse/codeGenie/queryUsageQuota）。

        客户端实测返回：data.userHourly / userWeekly / userMonthly，
        每个周期为 {enabled, periodHours, nextResetTime, usage: {模型名: {total, used, remaining}}}。
        多个模型的数值相同（同一额度池），因此统一取第一个作为整体用量。
        """
        if not config.deveco.auth.access_token:
            return None
        url = f"{config.deveco.base_url.rstrip('/')}/sse/codeGenie/queryUsageQuota"
        headers = {
            "Authorization": f"Bearer {config.deveco.auth.access_token}",
            "Content-Type": "application/json",
            # 客户端每次都用新的随机 Chat-Id，不复用会话的 Chat-Id
            "Chat-Id": chat_id(),
            "lang": "en",
        }
        for attempt in range(2):
            resp = await client.post(url, headers=headers, json={}, timeout=8.0)
            expired = resp.status_code in (401, 403)
            if not expired:
                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, dict):
                    return None
                expired = str(payload.get("errorCode")) == "4016"
            if not expired:
                break
            if attempt or not await _try_refresh_token(headers["Authorization"]):
                return None
            headers["Authorization"] = f"Bearer {config.deveco.auth.access_token}"
        data = payload.get("data")
        if not isinstance(data, dict):
            return None

        periods: dict[str, Any] = {}
        for key, name in (("userHourly", "hourly"), ("userWeekly", "weekly"), ("userMonthly", "monthly")):
            block = data.get(key)
            if not isinstance(block, dict) or not block.get("enabled"):
                continue
            usage = block.get("usage")
            entry = usage.get(next(iter(usage), "")) if isinstance(usage, dict) and usage else None
            if not isinstance(entry, dict):
                continue
            total = int(entry.get("total") or 0)
            used = int(entry.get("used") or 0)
            remaining = int(entry.get("remaining") or max(0, total - used))
            periods[name] = {
                "enabled": True,
                "period_hours": block.get("periodHours"),
                "reset_time": _format_reset_time(block.get("nextResetTime")),
                "total": total,
                "used": used,
                "remaining": remaining,
                "percent_left": round(remaining / total * 100, 1) if total > 0 else 0.0,
            }
        if not periods:
            return None
        # 优先展示日/小时级额度（客户端默认显示的就是它）
        primary = "hourly" if "hourly" in periods else next(iter(periods))
        return {"primary": primary, "periods": periods}

    async def _refresh_quota() -> None:
        nonlocal quota_data, quota_next, quota_failures
        try:
            data = await _fetch_quota()
            if data is None:
                raise ValueError("上游未返回有效配额")
        except (httpx.HTTPError, ValueError, TypeError, OverflowError) as exc:
            delays = (5, 15, 30, 60)
            delay = delays[min(quota_failures, len(delays) - 1)]
            if quota_failures == 0:
                logger.warning("查询用量配额失败，开始退避重试: %s", exc)
            quota_failures += 1
            quota_next = time.monotonic() + delay
            if quota_data:
                quota_data["stale"] = True
            return
        quota_data = dict(data, updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), stale=False)
        quota_failures = 0
        quota_next = time.monotonic() + 30

    @app.get("/api/status")
    async def api_status(refresh_quota: bool = False):
        nonlocal quota_task
        if config.deveco.auth.access_token and (refresh_quota or time.monotonic() >= quota_next):
            if quota_task is None or quota_task.done():
                quota_task = asyncio.create_task(_refresh_quota())
            if refresh_quota:
                await asyncio.shield(quota_task)
        return {
            "status": "ok",
            "logged_in": bool(config.deveco.auth.access_token),
            "user_name": config.deveco.auth.user_name,
            "user_id": config.deveco.auth.user_id,
            "model": config.deveco.model,
            "host": config.server.host,
            "port": config.server.port,
            "session_reuse": config.deveco.session_reuse,
            "auto_map_claude_models": config.deveco.auto_map_claude_models,
            "pass_through_images": config.deveco.pass_through_images,
            "request_count": stats["request_count"],
            "last_model": stats["last_model"],
            "estimated_hit_percent": prefix_meter.latest,
            "last_error": stats["last_error"],
            "quota": quota_data,
            "usage": dict(usage_totals, total_tokens=usage_totals["input_tokens"] + usage_totals["output_tokens"]),
        }

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    return app


def create_app(config: Config, config_path: str = "config.toml") -> FastAPI:
    return _create_app(config, config_path)
