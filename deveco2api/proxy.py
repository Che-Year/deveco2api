# -*- coding: utf-8 -*-
"""OpenAI 兼容 API 代理，转发至 DevEco MaaS。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from typing import Any, AsyncGenerator, Callable, Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .anthropic import (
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

logger = setup_logger("deveco2api.proxy")


bearer_scheme = HTTPBearer(auto_error=False)


def _session_chat_id_map() -> dict[str, str]:
    # 单进程内按 session_id 缓存 Chat-Id
    if not hasattr(_session_chat_id_map, "cache"):
        _session_chat_id_map.cache = {}
    return _session_chat_id_map.cache


def _get_chat_id(session_id_value: str) -> str:
    cache = _session_chat_id_map()
    if session_id_value not in cache:
        cache[session_id_value] = chat_id()
    return cache[session_id_value]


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


def _normalize_messages(messages: list[dict[str, Any]], keep_vision: bool = False) -> list[dict[str, Any]]:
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
        normalized.append(item)
    return normalized


THINK_END = "</think>"


def _sse_chunk(template: dict[str, Any], delta: dict[str, Any]) -> str:
    """基于上游最近一个 chunk 的信封，合成一帧 OpenAI 格式 SSE。"""
    chunk = {k: template[k] for k in ("id", "object", "created", "model") if k in template}
    chunk.setdefault("object", "chat.completion.chunk")
    chunk["choices"] = [{"index": 0, "delta": delta, "finish_reason": None}]
    return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"


def _strip_thinking_nonstream(payload: dict[str, Any]) -> dict[str, Any]:
    """非流式：content 中 </think> 之前是上游未剥离的思维链，拆到 reasoning_content。"""
    for choice in payload.get("choices") or []:
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, str) and THINK_END in content:
            think, _, answer = content.partition(THINK_END)
            message["content"] = answer.lstrip()
            if think.strip():
                message["reasoning_content"] = think
    return payload


def _strip_fake_cache(usage: Any) -> None:
    """剔除上游伪缓存字段 ``prompt_tokens_details.cached_tokens``（恒等于 prompt_tokens - 1）。

    上游给的并非真实缓存命中；若原样透传给 OpenAI 兼容客户端，客户端 SDK 会按它的口径
    算出「命中 ~99%、未命中 1」，与 Anthropic 路径（已报 0）自相矛盾。就地修改。
    """
    if isinstance(usage, dict) and isinstance(usage.get("prompt_tokens_details"), dict):
        usage["prompt_tokens_details"].pop("cached_tokens", None)
        if not usage["prompt_tokens_details"]:
            del usage["prompt_tokens_details"]


def _extract_sse_error(text: str) -> Optional[dict[str, Any]]:
    """上游偶尔用 HTTP 200 + SSE error 帧报错（如新会话限流）：摘出第一个 error 对象。"""
    for line in text.splitlines():
        if not line.startswith("data: "):
            continue
        try:
            obj = json.loads(line[6:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("error"), dict):
            return obj["error"]
    return None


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
    messages = _normalize_messages(request_body.get("messages", []), keep_vision)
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
    app = FastAPI(title="DevEco2API", version="0.1.0")

    # 复用异步 httpx 客户端，保持连接池
    client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
    # 串行化 token 刷新（保活定时器与请求 401 路径可能并发）
    refresh_lock = asyncio.Lock()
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

    @app.on_event("shutdown")
    async def _close_client():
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

    async def _try_refresh_token() -> bool:
        """使用 jwt_token 刷新 access_token，成功则更新内存与配置文件。"""
        jwt_token = config.deveco.auth.jwt_token
        if not jwt_token:
            return False
        base_url = config.deveco.base_url.rstrip("/")
        async with refresh_lock:
            try:
                data = await asyncio.to_thread(refresh_access_token_sync, base_url, jwt_token)
                user_info = data["userInfo"]
                config.deveco.auth.access_token = user_info.get("accessToken", "")
                config.deveco.auth.refresh_token = user_info.get("refreshToken", "")
                config.deveco.auth.user_id = user_info.get("userId", "")
                config.deveco.auth.user_name = user_info.get("name", "")
                save_auth_to_config(config, config_path)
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
        hours = float(config.deveco.keepalive_hours or 0)
        if hours > 0:
            asyncio.create_task(_token_keeper(hours * 3600))
            logger.info("token 保活已启用：每 %s 小时自动刷新一次", hours)
        else:
            logger.info("token 保活未启用（deveco.keepalive_hours = 0）")

    async def _call_upstream(stream: bool, url: str, headers: dict[str, str], body: dict[str, Any], session_id_value: str):
        # 思维链剥离：流式按配置的模型清单缓冲剥离；非流式自动检测（见 _strip_thinking_nonstream）
        strip_thinking = str(body.get("model", "")) in (config.deveco.thinking_models or [])
        # 上游报错姿势不一（HTTP 4xx/5xx + error 对象、200 + error 帧、200 + error 对象，如新会话限流）：
        # 统一摘出 error 并转成规范错误响应；401 保留刷新 token 后重试的路径
        upstream = await client.post(url, headers=headers, json=body)
        if upstream.status_code != 200:
            if upstream.status_code == 401:
                upstream.raise_for_status()
            err = _extract_http_error(upstream)
            status = _upstream_error_status(err)
            logger.warning("上游 HTTP %s: %s", status, err)
            return JSONResponse(status_code=status, content={"error": err})
        if stream:
            upstream_error = _extract_sse_error(upstream.text)
            if upstream_error is not None:
                status = _upstream_error_status(upstream_error)
                logger.warning("上游流式错误 HTTP %s: %s", status, upstream_error)
                return JSONResponse(status_code=status, content={"error": upstream_error})
            return StreamingResponse(
                _stream_response(upstream, session_id_value, strip_thinking, on_usage=_record_usage),
                media_type="text/event-stream",
            )
        data = upstream.json()
        if isinstance(data, dict) and "error" in data and "choices" not in data:
            err = data["error"] if isinstance(data.get("error"), dict) else {"message": str(data.get("error"))}
            status = _upstream_error_status(err)
            logger.warning("上游错误 HTTP %s: %s", status, err)
            return JSONResponse(status_code=status, content={"error": err})
        if isinstance(data.get("usage"), dict) and data["usage"]:
            _record_usage(_extract_anthropic_usage(data["usage"]))
        else:
            _record_usage(None)
        if isinstance(data, dict):
            _strip_fake_cache(data.get("usage"))
        return JSONResponse(content=_strip_thinking_nonstream(data))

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
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid JSON: {e}")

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
            return await _call_upstream(stream, url, deveco_headers, deveco_body, session_id_value)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 401 and await _try_refresh_token():
                deveco_headers = _build_deveco_headers(config, session_id_value, user_msg_id)
                try:
                    return await _call_upstream(stream, url, deveco_headers, deveco_body, session_id_value)
                except httpx.HTTPStatusError as e2:
                    text2 = e2.response.text
                    stats["last_error"] = f"HTTP {e2.response.status_code}: {text2[:200]}"
                    logger.error("刷新后上游请求失败 HTTP %s: %s", e2.response.status_code, text2[:500])
                    raise HTTPException(status_code=502, detail=f"Upstream HTTP error: {text2[:500]}")
            text = ""
            try:
                text = e.response.text
            except Exception:
                pass
            stats["last_error"] = f"HTTP {getattr(e.response, 'status_code', '?')}: {text[:200]}"
            logger.error("上游请求失败 HTTP %s: %s", getattr(e.response, "status_code", "?"), text[:500])
            raise HTTPException(status_code=502, detail=f"Upstream HTTP error: {text[:500]}")
        except httpx.HTTPError as e:
            stats["last_error"] = str(e)
            logger.error("上游请求异常: %s", e)
            raise HTTPException(status_code=502, detail=f"Upstream error: {e}")

    async def _call_upstream_anthropic(
        stream: bool,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        response_model: str,
        est_input_tokens: int = 0,
    ):
        strip_thinking = str(body.get("model", "")) in (config.deveco.thinking_models or [])
        upstream = await client.post(url, headers=headers, json=body)
        if upstream.status_code != 200:
            if upstream.status_code == 401:
                upstream.raise_for_status()
            err = _extract_http_error(upstream)
            status = _upstream_error_status(err)
            msg = str(err.get("message") or err)
            stats["last_error"] = f"Anthropic HTTP {status}: {msg[:200]}"
            logger.warning("Anthropic 上游 HTTP %s: %s", status, err)
            err_type = "rate_limit_error" if status == 429 else "api_error"
            return anthropic_error(status, msg, err_type)

        if stream:
            upstream_error = _extract_sse_error(upstream.text)
            if upstream_error is not None:
                status = _upstream_error_status(upstream_error)
                msg = str(upstream_error.get("message") or upstream_error)
                stats["last_error"] = f"Anthropic SSE HTTP {status}: {msg[:200]}"
                logger.warning("Anthropic 上游流式错误 HTTP %s: %s", status, upstream_error)
                err_type = "rate_limit_error" if status == 429 else "api_error"
                return anthropic_error(status, msg, err_type)
            return StreamingResponse(
                openai_sse_to_anthropic_sse(
                    upstream,
                    response_model,
                    strip_thinking=strip_thinking,
                    estimated_input_tokens=est_input_tokens,
                    on_usage=_record_usage,
                ),
                media_type="text/event-stream",
            )

        data = upstream.json()
        if isinstance(data, dict) and "error" in data and "choices" not in data:
            err = data["error"] if isinstance(data.get("error"), dict) else {"message": str(data.get("error"))}
            status = _upstream_error_status(err)
            msg = str(err.get("message") or err)
            stats["last_error"] = f"Anthropic HTTP {status}: {msg[:200]}"
            err_type = "rate_limit_error" if status == 429 else "api_error"
            return anthropic_error(status, msg, err_type)
        converted = openai_to_anthropic_response(data, response_model)
        if isinstance(data.get("usage"), dict) and data["usage"]:
            _record_usage(converted.get("usage") or {})
        else:
            _record_usage(None)
        return JSONResponse(content=converted)

    @app.post("/v1/messages")
    async def anthropic_messages(request: Request):
        auth_err = verify_anthropic_api_key(config, request)
        if auth_err is not None:
            return auth_err
        if not config.deveco.auth.access_token:
            return anthropic_error(401, "未登录华为账号，请先在 DevEco2API 应用中登录", "authentication_error")
        try:
            request_body = await request.json()
        except Exception as e:
            return anthropic_error(400, f"Invalid JSON: {e}", "invalid_request_error")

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
            return await _call_upstream_anthropic(stream, url, deveco_headers, deveco_body, resolved_model, est_in)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 401 and await _try_refresh_token():
                deveco_headers = _build_deveco_headers(config, session_id_value, user_msg_id)
                try:
                    return await _call_upstream_anthropic(stream, url, deveco_headers, deveco_body, resolved_model, est_in)
                except httpx.HTTPStatusError as e2:
                    text2 = e2.response.text
                    stats["last_error"] = f"HTTP {e2.response.status_code}: {text2[:200]}"
                    return anthropic_error(502, f"Upstream HTTP error: {text2[:500]}")
            text = ""
            try:
                text = e.response.text
            except Exception:
                pass
            stats["last_error"] = f"HTTP {getattr(e.response, 'status_code', '?')}: {text[:200]}"
            return anthropic_error(502, f"Upstream HTTP error: {text[:500]}")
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
        except Exception as e:
            return anthropic_error(400, f"Invalid JSON: {e}", "invalid_request_error")
        return {"input_tokens": estimate_input_tokens(request_body)}

    # 配额查询缓存：桌面端每 3 秒轮询 /api/status，不必每次都打上游
    quota_cache: dict[str, Any] = {"at": 0.0, "data": None}
    quota_lock = asyncio.Lock()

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
        try:
            resp = await client.post(url, headers=headers, json={})
        except httpx.HTTPError as e:
            logger.warning("查询用量配额失败: %s", e)
            return None
        if resp.status_code in (401, 403):
            if await _try_refresh_token():
                headers["Authorization"] = f"Bearer {config.deveco.auth.access_token}"
                try:
                    resp = await client.post(url, headers=headers, json={})
                except httpx.HTTPError as e:
                    logger.warning("刷新后查询用量配额失败: %s", e)
                    return None
        if resp.status_code != 200:
            logger.warning("查询用量配额 HTTP %s: %s", resp.status_code, resp.text[:200])
            return None
        try:
            payload = resp.json()
        except Exception:
            return None
        data = payload.get("data") if isinstance(payload, dict) else None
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

    async def _get_quota(max_age: float = 30.0) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        cached = quota_cache["data"]
        if cached is not None and now - quota_cache["at"] < max_age:
            return cached
        async with quota_lock:
            # 等锁期间可能已被其他请求刷新
            if quota_cache["data"] is not None and time.monotonic() - quota_cache["at"] < max_age:
                return quota_cache["data"]
            data = await _fetch_quota()
            if data is not None:
                quota_cache["data"] = data
                quota_cache["at"] = time.monotonic()
            return quota_cache["data"]

    @app.get("/api/status")
    async def api_status(refresh_quota: bool = False):
        quota = await _get_quota(max_age=0.0 if refresh_quota else 30.0)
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
            "last_error": stats["last_error"],
            "quota": quota,
            "usage": dict(usage_totals, total_tokens=usage_totals["input_tokens"] + usage_totals["output_tokens"]),
        }

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    return app


async def _stream_response(
    upstream: httpx.Response,
    session_id_value: str,
    strip_thinking: bool = False,
    on_usage: Optional[Callable[[Optional[dict[str, Any]]], None]] = None,
) -> AsyncGenerator[str, None]:
    """转发上游 SSE。

    strip_thinking=True 时（思考模型），首个 </think> 之前的内容是上游未剥离的
    思维链：先缓冲，边界出现后单帧下发 reasoning_content；流结束仍无边界
    （模型未思考/被截断）则整段按正文兜底，宁可不剥离也不丢内容。
    """
    holding = strip_thinking
    buf = ""
    template: dict[str, Any] = {}
    last_usage: Optional[dict[str, int]] = None
    try:
        async for line in upstream.aiter_lines():
            if not line:
                continue
            if not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if not payload:  # 上游偶发空 data: 帧（限流场景见过），直接跳过
                continue
            if payload == "[DONE]":
                if holding and buf:
                    yield _sse_chunk(template, {"content": buf})
                yield "data: [DONE]\n\n"
                continue
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                yield f"data: {payload}\n\n"
                continue
            template = chunk

            # 上游 vLLM 会在每一个 chunk 都附带上 usage（实测一条流里有 6 帧），
            # 所以这里只记录「最后一次」usage，等流结束再回调一次，不能每帧都计。
            chunk_usage = chunk.get("usage")
            if isinstance(chunk_usage, dict) and chunk_usage:
                # 先取出真实数值（_extract_anthropic_usage 只认 prompt_tokens 等可信字段），
                # 再把每帧里恒为 prompt_tokens-1 的伪缓存字段剔掉，避免转发给客户端造成误读
                last_usage = _extract_anthropic_usage(chunk_usage)
                _strip_fake_cache(chunk_usage)

            # 标准化为 OpenAI 格式
            if "choices" in chunk:
                for choice in chunk.get("choices", []):
                    delta = choice.get("delta", {})
                    if "role" not in delta:
                        delta.setdefault("role", "assistant")

            if holding and chunk.get("choices"):
                # ponytail: 上游恒为单 choice，思维链剥离只处理第一个 choice
                choice = chunk["choices"][0]
                delta = choice.get("delta") or {}
                content = delta.get("content") or ""
                if content:
                    buf += content
                    if THINK_END in buf:
                        think, _, rest = buf.partition(THINK_END)
                        holding, buf = False, ""
                        if think.strip():
                            yield _sse_chunk(template, {"role": "assistant", "reasoning_content": think})
                        delta["content"] = rest.lstrip()
                    else:
                        delta["content"] = ""  # 思维链阶段：内容暂存缓冲，仅透传结构帧保活
                if holding and buf and choice.get("finish_reason"):
                    yield _sse_chunk(template, {"content": buf})
                    holding, buf = False, ""
            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"

        # 流结束（[DONE] 或自然结束）后，只回调一次最终 usage。
        # 整条流都没拿到 usage（如客户端中途断开、上游出错结束）也要记一次「未上报」，
        # 否则这次请求连 requests 都不会计入，统计会漏。
        if on_usage is not None:
            try:
                on_usage(last_usage)
            except Exception:
                pass
    finally:
        await upstream.aclose()


def create_app(config: Config, config_path: str = "config.toml") -> FastAPI:
    return _create_app(config, config_path)
