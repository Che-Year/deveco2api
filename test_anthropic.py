#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线自测：验证 Anthropic Messages API (/v1/messages) 兼容层。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastapi.testclient import TestClient

from deveco2api.config import Config, DevEcoAuthConfig
from deveco2api.proxy import create_app

API_KEY = "sk-test-anthropic"
DEFAULT_MODEL = "deepseek-v3.2-1017"
LAST_REQ: dict = {}
MODE = {"kind": "text"}


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = ""
    for line in raw.splitlines():
        if line.startswith("event: "):
            cur_event = line[7:].strip()
        elif line.startswith("data: "):
            payload = line[6:].strip()
            if payload:
                events.append((cur_event, json.loads(payload)))
    return events


class MockAnthropicUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def _json(self, code: int, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _sse_lines(self, chunks: list[dict]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for c in chunks:
            self.wfile.write(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        LAST_REQ["path"] = self.path
        LAST_REQ["body"] = body
        LAST_REQ["session_id"] = self.headers.get("Session-Id", "")

        kind = MODE["kind"]
        if kind == "rate_limit":
            self._json(429, {"error": {"type": "UserSessionLimitExceeded", "message": "too many sessions", "code": "429"}})
            return

        if self.path.endswith("/no-stream/chat/completions"):
            if kind == "usage_cached":
                # 真实上游形态：prompt_tokens_details.cached_tokens 恒为 prompt_tokens - 1
                self._json(200, {
                    "id": "chatcmpl-3",
                    "model": body.get("model"),
                    "choices": [{
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "pong"},
                    }],
                    "usage": {
                        "prompt_tokens": 2022,
                        "completion_tokens": 32,
                        "total_tokens": 2054,
                        "prompt_tokens_details": {"cached_tokens": 2021},
                    },
                })
                return
            if kind == "tool_call":
                self._json(200, {
                    "id": "chatcmpl-1",
                    "model": body.get("model"),
                    "choices": [{
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "Let me read the file.",
                            "tool_calls": [{
                                "id": "call_123",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path": "a.py"}'},
                            }],
                        },
                    }],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 8},
                })
                return
            self._json(200, {
                "id": "chatcmpl-2",
                "model": body.get("model"),
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": "<think>先思考一下</think>\n你好，我是 DeepSeek 1017！",
                    },
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            })
            return

        if kind == "stream_usage_cached":
            self._sse_lines([
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "pong"}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 3,
                    "total_tokens": 15,
                    "prompt_tokens_details": {"cached_tokens": 11},
                }},
            ])
            return

        if kind == "stream_think":
            self._sse_lines([
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "<think>思考"}}]},
                {"choices": [{"index": 0, "delta": {"content": "过程</think>\n正式回复"}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 7, "completion_tokens": 9}},
            ])
            return

        if kind == "stream_tool":
            self._sse_lines([
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "准备调用工具"}}]},
                {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_abc", "type": "function", "function": {"name": "bash", "arguments": '{"cmd":'}}]}}]},
                {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"ls -la"}'}}]}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 15, "completion_tokens": 11}},
            ])
            return

        self._sse_lines([
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "Hello "}}]},
            {"choices": [{"index": 0, "delta": {"content": "Claude Code!"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 4}},
        ])


def run() -> None:
    with tempfile.TemporaryDirectory(prefix="de2a-anthropic-") as folder:
        _run(folder)


def _run(folder: str) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockAnthropicUpstream)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        cfg = Config()
        cfg.server.api_key = API_KEY
        cfg.deveco.base_url = f"http://127.0.0.1:{port}"
        cfg.deveco.model = DEFAULT_MODEL
        cfg.deveco.session_reuse = True
        cfg.deveco.auto_map_claude_models = True
        cfg.deveco.model_aliases = {"my-deepseek": DEFAULT_MODEL}
        cfg.deveco.auth = DevEcoAuthConfig(access_token="tok-123", user_name="测试用户", user_id="u1")

        client = TestClient(create_app(cfg, monitor_path=os.path.join(folder, "monitor-history.json")))

        # 1. Auth rejection
        r = client.post("/v1/messages", json={"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 401, r.text
        assert r.json()["type"] == "error"

        # 2. x-api-key + claude-* mapping + non-stream thinking extraction
        MODE["kind"] = "text"
        r = client.post(
            "/v1/messages",
            headers={"x-api-key": API_KEY, "anthropic-version": "2023-06-01"},
            json={
                "model": "claude-sonnet-4-5-20250929",
                "system": [{"type": "text", "text": "You are helpful."}],
                "messages": [{"role": "user", "content": "你好"}],
                "max_tokens": 256,
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["type"] == "message"
        assert data["model"] == DEFAULT_MODEL
        assert LAST_REQ["body"]["model"] == DEFAULT_MODEL
        assert LAST_REQ["body"]["messages"][0] == {"role": "system", "content": "You are helpful."}
        assert data["content"][0] == {"type": "thinking", "thinking": "先思考一下"}
        assert data["content"][1] == {"type": "text", "text": "你好，我是 DeepSeek 1017！"}
        assert data["stop_reason"] == "end_turn"
        assert data["usage"] == {
            "input_tokens": 10,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": 20,
        }
        sid1 = LAST_REQ["session_id"]

        # 3. Non-stream tool_use & tool_result conversion + session reuse
        MODE["kind"] = "tool_call"
        r = client.post(
            "/v1/messages",
            headers={"Authorization": f"Bearer {API_KEY}"},
            json={
                "model": "my-deepseek",
                "messages": [
                    {"role": "user", "content": "read a.py"},
                    {"role": "assistant", "content": [{"type": "tool_use", "id": "call_0", "name": "ls", "input": {"dir": "."}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_0", "content": "a.py"}]},
                ],
                "tools": [{"name": "read_file", "description": "Read", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}],
                "tool_choice": {"type": "auto"},
            },
        )
        assert r.status_code == 200, r.text
        assert LAST_REQ["session_id"] == sid1, "session_reuse should reuse Session-Id"
        sent_msgs = LAST_REQ["body"]["messages"]
        assert sent_msgs[2]["role"] == "tool" and sent_msgs[2]["tool_call_id"] == "call_0"
        d = r.json()
        assert d["stop_reason"] == "tool_use"
        assert any(b["type"] == "tool_use" and b["name"] == "read_file" and b["input"] == {"path": "a.py"} for b in d["content"])

        # 4. Streaming text SSE
        MODE["kind"] = "stream_text"
        r = client.post(
            "/v1/messages",
            headers={"x-api-key": API_KEY},
            json={"model": "claude-haiku-4-5", "messages": [{"role": "user", "content": "hi"}], "stream": True},
        )
        assert r.status_code == 200, r.text
        evts = _parse_sse(r.text)
        names = [e[0] for e in evts]
        assert names[0] == "message_start"
        assert "content_block_start" in names and "content_block_delta" in names and "content_block_stop" in names
        assert names[-2:] == ["message_delta", "message_stop"]
        text_out = "".join(p["delta"]["text"] for n, p in evts if n == "content_block_delta" and p["delta"]["type"] == "text_delta")
        assert text_out == "Hello Claude Code!", text_out
        msg_delta = [p for n, p in evts if n == "message_delta"][-1]
        assert msg_delta["usage"]["input_tokens"] == 5, msg_delta
        assert msg_delta["usage"]["output_tokens"] == 4, msg_delta
        assert "cache_read_input_tokens" in msg_delta["usage"], msg_delta

        # 5. Streaming thinking SSE
        MODE["kind"] = "stream_think"
        r = client.post(
            "/v1/messages",
            headers={"x-api-key": API_KEY},
            json={"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "think"}], "stream": True},
        )
        assert r.status_code == 200
        evts = _parse_sse(r.text)
        think_out = "".join(p["delta"]["thinking"] for n, p in evts if n == "content_block_delta" and p["delta"]["type"] == "thinking_delta")
        text_out = "".join(p["delta"]["text"] for n, p in evts if n == "content_block_delta" and p["delta"]["type"] == "text_delta")
        assert think_out == "思考过程", think_out
        assert text_out == "正式回复", text_out

        # 6. Streaming tool_use SSE
        MODE["kind"] = "stream_tool"
        r = client.post(
            "/v1/messages",
            headers={"x-api-key": API_KEY},
            json={"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "run ls"}], "stream": True},
        )
        assert r.status_code == 200
        evts = _parse_sse(r.text)
        partial = "".join(p["delta"]["partial_json"] for n, p in evts if n == "content_block_delta" and p["delta"]["type"] == "input_json_delta")
        assert json.loads(partial) == {"cmd": "ls -la"}, partial
        delta_evt = [p for n, p in evts if n == "message_delta"][-1]
        assert delta_evt["delta"]["stop_reason"] == "tool_use"

        # 7. count_tokens & /api/status
        r = client.post("/v1/messages/count_tokens", headers={"x-api-key": API_KEY}, json={"messages": [{"role": "user", "content": "hello world"}]})
        assert r.status_code == 200 and r.json()["input_tokens"] > 0

        r = client.get("/api/status")
        assert r.status_code == 200
        st = r.json()
        assert st["logged_in"] is True
        assert st["user_name"] == "测试用户"
        assert "access_token" not in st and "jwt_token" not in st

        # 8. Upstream 429 translation
        MODE["kind"] = "rate_limit"
        r = client.post("/v1/messages", headers={"x-api-key": API_KEY}, json={"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 429
        assert r.json()["error"]["type"] == "rate_limit_error"

        # 9. Image passthrough toggle (pass_through_images)
        MODE["kind"] = "text"
        img_req = {
            "model": "claude-sonnet-4-5",
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": "describe"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}},
                ],
            }],
        }
        cfg.deveco.pass_through_images = False
        r = client.post("/v1/messages", headers={"x-api-key": API_KEY}, json=img_req)
        assert r.status_code == 200
        assert LAST_REQ["body"]["messages"][0]["content"] == "describe\n[image]", LAST_REQ["body"]["messages"]

        cfg.deveco.pass_through_images = True
        r = client.post("/v1/messages", headers={"x-api-key": API_KEY}, json=img_req)
        assert r.status_code == 200
        sent_content = LAST_REQ["body"]["messages"][0]["content"]
        assert isinstance(sent_content, list) and sent_content[1]["type"] == "image_url", sent_content
        assert sent_content[1]["image_url"]["url"] == "data:image/png;base64,QUJD"

        # 10. Usage accuracy: upstream cached_tokens (always prompt_tokens-1) must not be
        #     subtracted from input_tokens nor reported as cache_read_input_tokens.
        MODE["kind"] = "usage_cached"
        r = client.post("/v1/messages", headers={"x-api-key": API_KEY},
                        json={"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 200, r.text
        u = r.json()["usage"]
        assert u == {
            "input_tokens": 2022,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": 32,
        }, u

        MODE["kind"] = "stream_usage_cached"
        r = client.post("/v1/messages", headers={"x-api-key": API_KEY}, json={
            "model": "claude-sonnet-4-5", "stream": True, "max_tokens": 32,
            "messages": [{"role": "user", "content": "Reply with exactly one word: pong"}],
        })
        assert r.status_code == 200, r.text
        evts = _parse_sse(r.text)
        delta = [p for (e, p) in evts if e == "message_delta"][0]
        assert delta["usage"]["input_tokens"] == 12, delta["usage"]
        assert delta["usage"]["cache_read_input_tokens"] == 0, delta["usage"]
        assert delta["usage"]["output_tokens"] == 3, delta["usage"]
        start = [p for (e, p) in evts if e == "message_start"][0]
        # message_start 的 input_tokens 是估算值（上游 usage 在流末尾才到），应与实际接近
        assert abs(start["message"]["usage"]["input_tokens"] - 12) <= 3, start["message"]["usage"]

        print("ALL ANTHROPIC TESTS PASSED (10/10)")
    finally:
        server.shutdown()


if __name__ == "__main__":
    run()
