#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线自测：用本地 mock 上游验证 deveco2api 核心链路（不需要华为账号）。

覆盖本次修复点：
1. access_token 探测兼容 modelConfig 的 success:true / code:200 两种响应形态
2. 工具调用字段（tool_calls / tool_call_id / tools）不再被截断
3. access_token 失效时自动用 jwtToken 刷新并重试（401 → refresh → retry）
4. 流式 / 非流式转发、请求头（lang、Chat-Id、x-deveco-*）、/v1/models 解析
5. 思维链剥离：GLM-5.3（含 </think> 跨 chunk）转入 reasoning_content；
   未思考/截断整段按正文兜底；非思考模型不受影响
6. 上游忙/报错统一转译（HTTP 4xx + error 对象、200 + 空 data: 帧 + error 帧、
   200 + error 对象）→ 规范 HTTP 429，空帧被跳过

用法：.venv/bin/python test_mock_upstream.py
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from deveco2api.auth import _test_access_token
from deveco2api.config import Config, DevEcoAuthConfig
from deveco2api.proxy import create_app

API_KEY = "test-key"
OLD_TOKEN = "old-token"
NEW_TOKEN = "new-token"

STATE = {
    "old_valid": True,      # OLD_TOKEN 初始有效；调用前置 False 触发 401 刷新路径
    "omit_success": False,  # modelConfig 响应是否省略 success 字段
    "s53_think": True,      # GLM-5.3 流式是否输出思维链（False 模拟未思考/截断）
    "rl_stream": False,     # 流式返回上游限流形态（空 data: 帧 + error 帧）
    "rl_nostream": None,    # 非流式限流形态：None / "soft"（200+error 对象）/ "hard"（HTTP 429+error）
    "usage_stream": "every",  # 流式每帧带 usage：every（实测上游 vLLM 行为）/ none（整条流无 usage）
    "usage_nostream": True,   # 非流式响应是否附带 usage
}
REQS: list[dict] = []

MODEL_CONFIG = {
    "code": 200,
    "body": {
        "version": 1,
        "inner_models": [
            {
                "protocol": "openai",
                "group_name": "GLM",
                "group_name_cn": "智谱",
                "model_configs": [
                    {
                        "id": 1,
                        "model_id": "GLM-5.1",
                        "context_window": 32768,
                        "output": 8192,
                        "thinking_mode": "on",
                        "tool_call_mode": "tool_calls",
                    },
                    {
                        "id": 2,
                        "model_id": "GLM-5.3",
                        "context_window": 32768,
                        "output": 8192,
                        "thinking_mode": "on",
                        "tool_call_mode": "tool_calls",
                    },
                ],
                "task_default_model_map": {"blacklist": ""},
            }
        ],
    },
}


class MockUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # SSE 用连接关闭定界

    RATE_LIMIT_ERROR = {
        "message": "New session request rate exceeded. Please retry later or set up a custom model.",
        "type": "UserSessionLimitExceeded",
        "code": "403",
    }

    def log_message(self, *args):  # 静默
        pass

    # ---- helpers ----
    def _json(self, code: int, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n).decode("utf-8", "ignore") if n else ""
        try:
            return json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}

    def _token_ok(self) -> bool:
        auth = self.headers.get("Authorization", "")
        token = auth[len("Bearer "):] if auth.startswith("Bearer ") else auth
        return token == "valid-tok" or token == NEW_TOKEN or (token == OLD_TOKEN and STATE["old_valid"])

    def _sse(self, model: str = "") -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b"data: \n\n")  # 上游偶发空帧：代理必须跳过
        if model == "GLM-5.3" and STATE["s53_think"]:
            # 思考模型形态：思维链裸写进正文，且 </think> 被拆到两个 chunk
            parts = ["Let me think", " about it", " carefully.</thi", "nk>", "42"]
        else:
            parts = ["po", "ng"]
        # 实测 DevEco 上游流式每帧都附带 usage，且 cached_tokens 恒等于 prompt_tokens - 1（伪缓存）
        frame_usage = {
            "prompt_tokens": 16,
            "completion_tokens": 9,
            "total_tokens": 25,
            "prompt_tokens_details": {"cached_tokens": 15},
        }
        for i, part in enumerate(parts):
            delta = {"role": "assistant", "content": part} if i == 0 else {"content": part}
            ch = {
                "id": "c1",
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": delta,
                        "finish_reason": "stop" if i == len(parts) - 1 else None,
                    }
                ],
            }
            if STATE["usage_stream"] == "every":
                ch["usage"] = dict(frame_usage)
            self.wfile.write(("data: %s\n\n" % json.dumps(ch)).encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")

    def _sse_rate_limit(self) -> None:
        """上游限流形态：HTTP 200 + 空 data: 帧 + error 帧，无 [DONE]。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b"data: \n\n")
        self.wfile.write(("data: %s\n\n" % json.dumps({"error": dict(self.RATE_LIMIT_ERROR)})).encode())

    # ---- routes ----
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/codeGenie/modelConfig"):
            REQS.append({"kind": "modelConfig", "auth": self.headers.get("Authorization", "")})
            if not self._token_ok():
                self._json(200, {"errorCode": 5002, "errorMsg": "Request parameter error. authorization is null."})
                return
            payload = dict(MODEL_CONFIG)
            if not STATE["omit_success"]:
                payload["success"] = True
            self._json(200, payload)
        elif self.path.startswith("/authrouter/auth/api/jwToken/check"):
            REQS.append({"kind": "refresh", "refresh": self.headers.get("refresh", "")})
            self._json(200, {
                "status": True,
                "userInfo": {
                    "accessToken": NEW_TOKEN,
                    "refreshToken": "refresh-2",
                    "userId": "u1",
                    "name": "tester",
                    "realName": True,
                    "nationalCode": "CN",
                },
            })
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        body = self._body()
        if self.path == "/sse/codeGenie/maas/v2/no-stream/chat/completions":
            REQS.append({"kind": "chat_no_stream", "auth": self.headers.get("Authorization", ""),
                         "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
            if not self._token_ok():
                self._json(401, {"error": "token expired"})
                return
            if STATE["rl_nostream"] == "soft":
                self._json(200, {"error": dict(self.RATE_LIMIT_ERROR)})
                return
            if STATE["rl_nostream"] == "hard":
                self._json(429, {"error": dict(self.RATE_LIMIT_ERROR)})
                return
            content = (
                "Let me think about it carefully.</think>42"
                if body.get("model") == "GLM-5.3"
                else "pong"
            )
            resp = {
                "id": "c1",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            }
            if STATE["usage_nostream"]:
                # 实测形态：真实输入 7，但 cached_tokens 恒等于 prompt_tokens - 1（不是真实缓存）
                resp["usage"] = {
                    "prompt_tokens": 7,
                    "completion_tokens": 2,
                    "total_tokens": 9,
                    "prompt_tokens_details": {"cached_tokens": 6},
                }
            self._json(200, resp)
        elif self.path == "/sse/codeGenie/maas/v2/chat/completions":
            REQS.append({"kind": "chat_stream", "auth": self.headers.get("Authorization", "")})
            if not self._token_ok():
                self._json(200, {"errorCode": 4016, "errorMsg": "invalid accessToken."})
                return
            if STATE["rl_stream"]:
                self._sse_rate_limit()
                return
            self._sse(body.get("model", ""))
        else:
            self._json(404, {"error": "not found"})


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockUpstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"[*] mock upstream: {base}")

    # ---- 1) access_token 探测的两种响应形态 ----
    STATE["omit_success"] = False
    assert _test_access_token(base, "valid-tok") is True, "success:true 形态应判定有效"
    STATE["omit_success"] = True
    assert _test_access_token(base, "valid-tok") is True, "仅 code:200 形态也应判定有效（本次修复点）"
    STATE["omit_success"] = False
    assert _test_access_token(base, "bad-tok") is False, "无效 token 应判定失效"
    print("[+] access_token 探测：success:true / code:200 均可，bad token 正确判负")

    # ---- 2) 端到端：/v1/models + 非流式 + 401 自动刷新 + 流式 ----
    config = Config()
    config.server.api_key = API_KEY
    config.deveco.base_url = base
    config.deveco.auth = DevEcoAuthConfig(
        jwt_token="jwt-1", access_token=OLD_TOKEN, refresh_token="r1", user_id="u1", user_name="tester"
    )
    tmpdir = Path(tempfile.mkdtemp(prefix="deveco2api-test-"))
    app = create_app(config, str(tmpdir / "config.toml"), monitor_path=tmpdir / "history.json")
    hdr = {"Authorization": f"Bearer {API_KEY}"}

    with TestClient(app) as client:
        # /v1/models
        r = client.get("/v1/models", headers=hdr)
        assert r.status_code == 200, r.text
        ids = [m["id"] for m in r.json()["data"]]
        assert "GLM-5.1" in ids and "GLM-5.3" in ids, ids
        print(f"[+] /v1/models -> {ids}")

        # 无 key 拒绝
        assert client.get("/v1/models").status_code == 401
        print("[+] 无 API key 正确返回 401")

        # 模拟 access_token 过期：下一次调用应先被 401 拒绝，再自动刷新重试
        STATE["old_valid"] = False

        # 非流式 + 工具调用历史（先 401 → 刷新 → 重试）
        payload = {
            "model": "GLM-5.1",
            "stream": False,
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "get_time", "arguments": "{}"}}
                ]},
                {"role": "tool", "tool_call_id": "call_1", "content": "12:00"},
            ],
            "tools": [{"type": "function", "function": {"name": "get_time", "parameters": {"type": "object"}}}],
        }
        r = client.post("/v1/chat/completions", headers=hdr, json=payload)
        assert r.status_code == 200, r.text
        assert r.json()["choices"][0]["message"]["content"] == "pong"
        chat_reqs = [q for q in REQS if q["kind"] == "chat_no_stream"]
        assert len(chat_reqs) == 2, f"应有一次 401 重试，实际 {len(chat_reqs)} 次"
        assert chat_reqs[0]["auth"] == f"Bearer {OLD_TOKEN}"
        assert chat_reqs[1]["auth"] == f"Bearer {NEW_TOKEN}", "重试应使用刷新后的 token"
        assert any(q["kind"] == "refresh" and q["refresh"] == "true" for q in REQS), "应发生 refresh=true 刷新"
        sent = chat_reqs[1]["body"]
        assert sent["messages"][1]["tool_calls"][0]["id"] == "call_1", "tool_calls 必须透传"
        assert sent["messages"][2]["tool_call_id"] == "call_1", "tool_call_id 必须透传"
        assert sent["tools"][0]["function"]["name"] == "get_time"
        h = chat_reqs[1]["headers"]
        assert h.get("lang") == "en"
        assert h.get("x-deveco-client") == "cli"
        assert h.get("session-id") and h.get("session-id") == h.get("x-deveco-session")
        assert (h.get("user-agent") or "").startswith("deveco/")
        assert h.get("chat-id"), "Chat-Id 必须存在"
        print("[+] 非流式：401→刷新→重试成功；tool_calls/tool_call_id 透传；头信息齐全")

        # 流式
        r = client.post("/v1/chat/completions", headers=hdr, json={**payload, "stream": True})
        assert r.status_code == 200, r.text
        text = r.text
        assert "data: [DONE]" in text, text[:300]
        assert "reasoning_content" not in text, "非思考模型不应有 reasoning_content"
        content = ""
        for line in text.splitlines():
            if line.startswith("data: ") and line[6:] != "[DONE]":
                content += json.loads(line[6:])["choices"][0]["delta"].get("content", "")
        assert content == "pong", content
        stream_reqs = [q for q in REQS if q["kind"] == "chat_stream"]
        assert len(stream_reqs) == 1 and stream_reqs[0]["auth"] == f"Bearer {NEW_TOKEN}"
        print("[+] 流式：SSE 透传 + [DONE]（上游空帧已剔除），内容拼装正确")

        # 真实上游会用普通 JSON 返回 4016，不能当成空 SSE 成功结束。
        for endpoint, marker in [("/v1/chat/completions", "[DONE]"), ("/v1/messages", "message_stop")]:
            config.deveco.auth.access_token = OLD_TOKEN
            request = {"model": "GLM-5.1", "messages": [{"role": "user", "content": "ping"}],
                       "stream": True, "max_tokens": 128}
            before = len(REQS)
            r = client.post(endpoint, headers=hdr, json=request)
            assert r.status_code == 200 and marker in r.text, r.text
            chunks = [json.loads(line[6:]) for line in r.text.splitlines()
                      if line.startswith("data: ") and line != "data: [DONE]"]
            if endpoint == "/v1/messages":
                answer = "".join(chunk.get("delta", {}).get("text", "") for chunk in chunks)
            else:
                answer = "".join(chunk["choices"][0]["delta"].get("content", "") for chunk in chunks)
                assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
            assert answer == "pong", r.text
            assert [q["kind"] for q in REQS[before:]] == ["chat_stream", "refresh", "chat_stream"]

            config.deveco.auth.access_token = OLD_TOKEN
            config.deveco.auth.jwt_token = ""
            r = client.post(endpoint, headers=hdr, json=request)
            assert r.status_code == 502 and "重新登录" in r.json()["error"]["message"], r.text
            config.deveco.auth.jwt_token = "jwt-1"
            config.deveco.auth.access_token = NEW_TOKEN

        # 运行期刷新后的 token 已写回配置文件
        cfg_text = (tmpdir / "config.toml").read_text(encoding="utf-8")
        assert NEW_TOKEN in cfg_text, "刷新后的 access_token 应写回 config.toml"
        print("[+] 刷新后的 access_token 已写回配置文件")

        # ---- 3) /v1/models 自动刷新（失效 token → 200+errorCode → 刷新 → 重试） ----
        config.deveco.auth.access_token = OLD_TOKEN  # 人为把内存 token 置回已失效值
        before = len([q for q in REQS if q["kind"] == "modelConfig"])
        r = client.get("/v1/models", headers=hdr)
        assert r.status_code == 200, r.text
        assert "GLM-5.1" in [m["id"] for m in r.json()["data"]]
        mc = [q for q in REQS if q["kind"] == "modelConfig"][before:]
        assert len(mc) == 2, f"应为 失败+重试 两次，实际 {len(mc)}"
        assert mc[0]["auth"] == f"Bearer {OLD_TOKEN}" and mc[1]["auth"] == f"Bearer {NEW_TOKEN}"
        print("[+] /v1/models：失效 token（200+errorCode）→ 自动刷新 → 重试成功")

        # ---- 4) 思维链剥离：GLM-5.3（流式 + 非流式） ----
        think = "Let me think about it carefully."

        r = client.post("/v1/chat/completions", headers=hdr,
                        json={"model": "GLM-5.3", "messages": [{"role": "user", "content": "1+1?"}]})
        assert r.status_code == 200, r.text
        msg = r.json()["choices"][0]["message"]
        assert msg["content"] == "42", msg
        assert msg["reasoning_content"] == think, msg
        print("[+] 非流式 GLM-5.3：思维链 → reasoning_content，正文 = '42'")

        def _stream_parts(model: str) -> tuple[str, str]:
            resp = client.post("/v1/chat/completions", headers=hdr,
                               json={"model": model, "stream": True,
                                     "messages": [{"role": "user", "content": "1+1?"}]})
            assert resp.status_code == 200, resp.text
            got_content, got_reasoning = "", ""
            for line in resp.text.splitlines():
                if line.startswith("data: ") and line[6:] != "[DONE]":
                    delta = json.loads(line[6:])["choices"][0]["delta"]
                    got_content += delta.get("content", "")
                    got_reasoning += delta.get("reasoning_content", "")
            return got_content, got_reasoning

        content, reasoning = _stream_parts("GLM-5.3")
        assert content == "42", content          # </think> 跨 chunk 也不泄漏
        assert reasoning == think, reasoning
        print("[+] 流式 GLM-5.3：</think> 跨 chunk，思维链转入 reasoning_content，正文 = '42'")

        STATE["s53_think"] = False  # 模拟模型未思考/被截断：整段按正文兜底
        content, reasoning = _stream_parts("GLM-5.3")
        assert content == "pong" and reasoning == "", (content, reasoning)
        STATE["s53_think"] = True
        print("[+] 流式 GLM-5.3 无 </think>：整段按正文兜底，不丢内容")

        content, reasoning = _stream_parts("GLM-5.1")
        assert content == "pong" and reasoning == "", (content, reasoning)
        print("[+] 流式 GLM-5.1：不受影响，无 reasoning_content")

        # ---- 5) 上游限流/错误 → 规范 429（三种姿势） ----
        STATE["rl_stream"] = True
        resp = client.post("/v1/chat/completions", headers=hdr,
                           json={"model": "GLM-5.1", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
        assert resp.status_code == 429, resp.text
        err = resp.json()["error"]
        assert err["type"] == "UserSessionLimitExceeded", err
        assert err["message"].startswith("New session request rate exceeded"), err
        STATE["rl_stream"] = False
        print("[+] 流式上游限流帧（200 + 空帧 + error 帧）→ HTTP 429 + 原始 error 信息")

        STATE["rl_nostream"] = "hard"  # 上游 HTTP 4xx + error 对象（实测形态）
        resp = client.post("/v1/chat/completions", headers=hdr,
                           json={"model": "GLM-5.1", "messages": [{"role": "user", "content": "hi"}]})
        assert resp.status_code == 429, resp.text
        assert resp.json()["error"]["type"] == "UserSessionLimitExceeded", resp.text
        STATE["rl_nostream"] = "soft"  # 上游 200 + error 对象（防御形态）
        resp = client.post("/v1/chat/completions", headers=hdr,
                           json={"model": "GLM-5.1", "messages": [{"role": "user", "content": "hi"}]})
        assert resp.status_code == 429, resp.text
        assert resp.json()["error"]["type"] == "UserSessionLimitExceeded", resp.text
        STATE["rl_nostream"] = None
        print("[+] 非流式上游错误（HTTP 4xx / 200+error 对象）→ HTTP 429")

        # ---- 7) 会话复用：session_reuse 开关（未带 session_id 时是否复用同一上游会话）----
        # 实测：上游拦的是「新建会话」（约 5 次/分 429 UserSessionLimitExceeded），
        # 同一会话内连发 64 次（8 并发/17s）全 200；官方 50 次/分是请求配额不是新会话配额。
        # 所以未带 session_id 时复用同一会话是可用性的关键，显式 session_id 仍优先。
        def _two_sids(with_explicit=None):
            REQS.clear()
            for sid in (with_explicit or [None, None]):
                body = {"model": "GLM-5.1", "messages": [{"role": "user", "content": "hi"}]}
                if sid:
                    body["session_id"] = sid
                r = client.post("/v1/chat/completions", headers=hdr, json=body)
                assert r.status_code == 200, r.text
            return [q["headers"].get("session-id") for q in REQS if q["kind"] == "chat_no_stream"]

        config.deveco.session_reuse = False
        sids = _two_sids()
        assert len(sids) == 2 and sids[0] != sids[1], f"关闭复用时两次会话应不同: {sids}"
        print("[+] session_reuse=false：每请求新会话（老行为，≈5 次/分就撞 429）")

        config.deveco.session_reuse = True
        sids = _two_sids()
        assert len(sids) == 2 and sids[0] == sids[1], f"开启复用时两次会话应相同: {sids}"
        print(f"[+] session_reuse=true：两次请求复用同一会话 {sids[0]}")

        sids = _two_sids(["cli-a", "cli-b"])
        assert sids == ["cli-a", "cli-b"], f"显式 session_id 应优先: {sids}"
        print("[+] 显式 session_id 优先，复用开关不干扰会话隔离")
        config.deveco.session_reuse = False

        # ---- 8) 图片入站：vision_models 命中时 content 数组透传，其余模型降级为文本 ----
        img_msg = [{"type": "text", "text": "这张图什么颜色"},
                   {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]

        def _sent_content(model):
            REQS.clear()
            r = client.post("/v1/chat/completions", headers=hdr,
                            json={"model": model, "messages": [{"role": "user", "content": img_msg}]})
            assert r.status_code == 200, r.text
            return [q for q in REQS if q["kind"] == "chat_no_stream"][-1]["body"]["messages"][0]["content"]

        c = _sent_content("Qwen3_VL_235B_A22B_Instruct")
        assert isinstance(c, list) and c[1]["type"] == "image_url", f"视觉模型应透传多模态数组: {c}"
        print("[+] vision_models 命中：多模态 content 数组透传（Qwen3_VL_235B_A22B_Instruct）")

        c = _sent_content("GLM-5.1")
        assert isinstance(c, str) and "[image: data:image/png;base64," in c, f"非视觉模型应降级为文本: {c}"
        print("[+] 非视觉模型：图片降级为 [image: url] 文本（GLM-5.1，实测带图上游 403）")

        # ---- 8b) pass_through_images 总开关：任意模型都保留 image_url 结构（DeepSeek Harness 等客户端）----
        config.deveco.pass_through_images = True
        c = _sent_content("GLM-5.1")
        assert isinstance(c, list) and c[1]["type"] == "image_url", f"开启总开关后应透传多模态数组: {c}"
        assert c[1]["image_url"]["url"] == "data:image/png;base64,iVBORw0KGgo="
        print("[+] pass_through_images=true：非白名单模型也原样透传 image_url 多模态数组")
        config.deveco.pass_through_images = False

    # ---- 6) token 保活：keepalive_hours 定时循环自动刷新 ----
    cfg2 = Config()
    cfg2.server.api_key = API_KEY
    cfg2.deveco.base_url = base
    cfg2.deveco.keepalive_hours = 0.0005  # ≈1.8s，便于实测
    cfg2.deveco.auth = DevEcoAuthConfig(jwt_token="jwt-1", access_token=NEW_TOKEN)
    tmpdir2 = Path(tempfile.mkdtemp(prefix="deveco2api-keepalive-"))
    app2 = create_app(cfg2, str(tmpdir2 / "config.toml"), monitor_path=tmpdir2 / "history.json")
    n0 = len([q for q in REQS if q["kind"] == "refresh"])
    with TestClient(app2) as client2:
        deadline = time.time() + 8
        while time.time() < deadline:
            if len([q for q in REQS if q["kind"] == "refresh"]) - n0 >= 2:
                break
            time.sleep(0.4)
            client2.get("/health")
    n1 = len([q for q in REQS if q["kind"] == "refresh"])
    assert n1 - n0 >= 2, f"保活应至少触发 2 次刷新（间隔 ≈1.8s），实际 {n1 - n0} 次"
    print(f"[+] token 保活：{n1 - n0} 次定时刷新（keepalive_hours=0.0005）")


    # ---- 9) 用量统计：/api/status 的 usage 累计（每次请求只计一次，流式多帧 usage 不重复计） ----
    cfg3 = Config()
    cfg3.server.api_key = API_KEY
    cfg3.deveco.base_url = base
    cfg3.deveco.auth = DevEcoAuthConfig(jwt_token="jwt-1", access_token=NEW_TOKEN, user_name="tester")
    tmpdir3 = Path(tempfile.mkdtemp(prefix="deveco2api-usage-"))
    app3 = create_app(cfg3, str(tmpdir3 / "config.toml"), monitor_path=tmpdir3 / "history.json")
    zeros = {
        "requests": 0, "unreported_requests": 0, "input_tokens": 0, "output_tokens": 0,
        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "total_tokens": 0,
    }
    with TestClient(app3) as c3:
        def usage_now():
            r = c3.get("/api/status", headers=hdr)
            assert r.status_code == 200, r.text
            return r.json()["usage"]

        assert usage_now() == zeros, f"起始应为全 0: {usage_now()}"
        print("[+] usage 初始全 0（含 unreported_requests=0）")

        # 9a) OpenAI 非流式：上游 7 输入 / 2 输出，伪缓存 cached_tokens=6 必须被忽略（不能变成 input=1、cache=6）
        STATE["usage_nostream"] = True
        r = c3.post("/v1/chat/completions", headers=hdr, json={"model": "GLM-5.1", "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 200, r.text
        assert r.json()["usage"] == {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}, r.json()["usage"]
        u = usage_now()
        assert u == {**zeros, "requests": 1, "input_tokens": 7, "output_tokens": 2, "total_tokens": 9}, u
        print("[+] OpenAI 非流式：requests=1, input=7（不是 1）, output=2, total=9, cache_read=0（伪缓存 6 被忽略）")

        # 9b) Anthropic 非流式：同样口径
        r = c3.post("/v1/messages", headers={**hdr, "x-api-key": API_KEY}, json={
            "model": "claude-sonnet-4-5", "max_tokens": 64, "messages": [{"role": "user", "content": "hi"}],
        })
        assert r.status_code == 200, r.text
        mu = r.json()["usage"]
        assert mu["input_tokens"] == 7 and mu["output_tokens"] == 2 and mu["cache_read_input_tokens"] == 0, mu
        u = usage_now()
        assert u == {**zeros, "requests": 2, "input_tokens": 14, "output_tokens": 4, "total_tokens": 18}, u
        print("[+] Anthropic 非流式：累计 requests=2, input=14, output=4, total=18")

        # 9c) OpenAI 流式：实测上游每个 chunk 都带 usage（5 帧），只能计 1 次（16 输入 / 9 输出）
        STATE["usage_stream"] = "every"
        r = c3.post("/v1/chat/completions", headers=hdr, json={"model": "GLM-5.1", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 200 and "data: [DONE]" in r.text
        frames = [ln for ln in r.text.splitlines() if ln.startswith("data: ") and '"usage"' in ln]
        assert len(frames) == 2, f"上游 5 帧均带 usage，代理 5 帧转发后剩 2 帧：{frames}"
        assert all("cached_tokens" not in f and "prompt_tokens_details" not in f for f in frames), frames
        u = usage_now()
        assert u == {**zeros, "requests": 3, "input_tokens": 30, "output_tokens": 13, "total_tokens": 43}, u
        print("[+] OpenAI 流式（每帧 usage ×5）：只计 1 次 → requests=3（不是 7/8）, input=30, output=13")

        # 9d) Anthropic 流式 + 思维链剥离：只计 1 次
        r = c3.post("/v1/messages", headers={**hdr, "x-api-key": API_KEY}, json={
            "model": "GLM-5.3", "max_tokens": 64, "stream": True, "messages": [{"role": "user", "content": "hi"}],
        })
        assert r.status_code == 200 and "message_stop" in r.text, r.text[:200]
        u = usage_now()
        assert u == {**zeros, "requests": 4, "input_tokens": 46, "output_tokens": 22, "total_tokens": 68}, u
        print("[+] Anthropic 流式：只计 1 次 → requests=4, input=46, output=22, total=68")

        # 9e) 上游流里完全没 usage：Anthropic 客户端看到估算值占位，但统计只记「未上报」，不能当 0 也不能当估算值
        STATE["usage_stream"] = "none"
        r = c3.post("/v1/messages", headers={**hdr, "x-api-key": API_KEY}, json={
            "model": "GLM-5.1", "max_tokens": 64, "stream": True, "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r.status_code == 200 and "message_stop" in r.text
        u = usage_now()
        assert u == {**zeros, "requests": 4, "unreported_requests": 1, "input_tokens": 46, "output_tokens": 22, "total_tokens": 68}, u
        print("[+] 流式无 usage：requests 仍为 4（不虚增）, unreported_requests=1, token 不累加估算值")

        # 9f) OpenAI 流式无 usage：同样只记未上报
        r = c3.post("/v1/chat/completions", headers=hdr, json={"model": "GLM-5.1", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 200
        u = usage_now()
        assert u == {**zeros, "requests": 4, "unreported_requests": 2, "input_tokens": 46, "output_tokens": 22, "total_tokens": 68}, u
        print("[+] OpenAI 流式无 usage：requests=4, unreported_requests=2")
        STATE["usage_stream"] = "every"

        # 9g) 非流式无 usage：记未上报
        STATE["usage_nostream"] = False
        r = c3.post("/v1/chat/completions", headers=hdr, json={"model": "GLM-5.1", "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 200 and "usage" not in r.json()
        u = usage_now()
        assert u == {**zeros, "requests": 4, "unreported_requests": 3, "input_tokens": 46, "output_tokens": 22, "total_tokens": 68}, u
        STATE["usage_nostream"] = True
        print("[+] 非流式无 usage：requests=4, unreported_requests=3")

        # 9h) 上游报错 / 限流的请求不该计入 usage（没有 token 也没转发成功）
        STATE["rl_nostream"] = "hard"
        r = c3.post("/v1/chat/completions", headers=hdr, json={"model": "GLM-5.1", "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 429, r.status_code
        STATE["rl_nostream"] = None
        STATE["rl_stream"] = True
        r = c3.post("/v1/chat/completions", headers=hdr, json={"model": "GLM-5.1", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
        STATE["rl_stream"] = False
        u = usage_now()
        assert u == {**zeros, "requests": 4, "unreported_requests": 3, "input_tokens": 46, "output_tokens": 22, "total_tokens": 68}, u
        print("[+] 上游 429 / 流式限流拒绝：usage 不变（只统计真正转发出去拿回结果的请求）")

    # ---- 10) 配置持久化：token 刷新只更新 auth，不把用户改过的 model 覆盖回旧值 ----
    from deveco2api.config import DEFAULT_MODEL, LEGACY_DEFAULT_MODEL, load_config, save_auth_to_config, save_config

    # 10a) 默认模型已切到 1214；旧配置里的 1017（上游已下线）加载时自动迁移
    assert Config().deveco.model == DEFAULT_MODEL == "DeepSeek-V4.1-Flash-1214", Config().deveco.model
    assert Config().deveco.thinking_models == [DEFAULT_MODEL, "GLM-5.3"], Config().deveco.thinking_models
    legacy = Config.from_dict({"deveco": {"model": LEGACY_DEFAULT_MODEL, "thinking_models": ["GLM-5.3", LEGACY_DEFAULT_MODEL]}})
    assert legacy.deveco.model == DEFAULT_MODEL, legacy.deveco.model
    assert legacy.deveco.thinking_models == ["GLM-5.3", DEFAULT_MODEL], legacy.deveco.thinking_models
    print("[+] 默认模型 = DeepSeek-V4.1-Flash-1214，thinking_models 同步；旧配置 1017 加载时迁移")

    # 10b) 内存里是旧快照（model=1017），磁盘上用户已改成 1214 并保存：token 刷新写回的 auth 不能覆盖 model
    tmpdir4 = Path(tempfile.mkdtemp(prefix="deveco2api-cfgsave-"))
    cfg_path = tmpdir4 / "config.toml"
    stale = Config()                                  # 旧快照：默认模型还是 1017 时代的旧对象
    stale.deveco.model = LEGACY_DEFAULT_MODEL
    stale.deveco.thinking_models = [LEGACY_DEFAULT_MODEL, "GLM-5.3"]
    save_config(stale, cfg_path)

    user_cfg = load_config(cfg_path)                  # 用户在桌面端选了 1214 并保存
    user_cfg.deveco.model = "DeepSeek-V4.1-Flash-1214"
    user_cfg.deveco.thinking_models = ["DeepSeek-V4.1-Flash-1214", "GLM-5.3"]
    user_cfg.server.port = 12345
    save_config(user_cfg, cfg_path)

    # 运行中的后端拿着旧快照：保活/401 刷新 token 后写回 auth
    stale.deveco.auth.access_token = "new-access-token"
    stale.deveco.auth.refresh_token = "new-refresh-token"
    stale.deveco.auth.user_name = "tester"
    save_auth_to_config(stale, cfg_path)

    after = load_config(cfg_path)
    assert after.deveco.model == "DeepSeek-V4.1-Flash-1214", f"auth 写回不应覆盖用户选的 model: {after.deveco.model}"
    assert after.deveco.thinking_models == ["DeepSeek-V4.1-Flash-1214", "GLM-5.3"], after.deveco.thinking_models
    assert after.server.port == 12345, after.server.port
    assert after.deveco.auth.access_token == "new-access-token" and after.deveco.auth.refresh_token == "new-refresh-token"
    assert after.deveco.auth.user_name == "tester"
    print("[+] save_auth_to_config：旧快照刷新 token 只写 auth，用户的 model=1214/端口不被覆盖回旧值")

    # 10c) 配置文件不存在时退回整份写（新环境初始化）
    fresh_path = tmpdir4 / "new" / "config.toml"
    seed = Config()
    seed.deveco.auth.access_token = "seed-token"
    save_auth_to_config(seed, fresh_path)
    assert load_config(fresh_path).deveco.auth.access_token == "seed-token"
    print("[+] save_auth_to_config：配置文件不存在时正常整份创建")

    print("\nALL PASS ✔")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        print("\nTEST FAILED ✘")
        raise SystemExit(1)
