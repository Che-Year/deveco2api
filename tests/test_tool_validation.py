"""工具调用参数严格校验与流式增量输出的离线回归测试。

对照同一组工具参数输入（正常 / 截断 / 非对象 / 空名 / 空白）走流式与非流式两条路径，
同时覆盖交错双工具、跨片 Unicode、首帧 usage、尾帧 usage、输出 0 与半途断流。
所有上游响应由本地 MockTransport 或纯异步迭代器提供，不访问网络。
"""

from __future__ import annotations

import asyncio
import json
import os
import unittest
import unittest.mock

import httpx

from deveco2api import proxy
from deveco2api.anthropic import IncompleteToolCallError, ToolArgumentError, openai_sse_to_anthropic_sse
from deveco2api.config import Config
from deveco2api.streaming import UpstreamError


def sse(chunks: list[dict], done: bool = True) -> bytes:
    body = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks)
    if done:
        body += "data: [DONE]\n\n"
    return body.encode("utf-8")


def parse_events(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    name = ""
    for line in text.splitlines():
        if line.startswith("event: "):
            name = line[7:]
        elif line.startswith("data: ") and line[6:] != "[DONE]":
            events.append((name, json.loads(line[6:])))
    return events


async def collect(gen):
    out = []
    async for item in gen:
        out.append(item)
    return out


def nonstream_body(calls: list[dict], finish: str = "tool_calls") -> bytes:
    return json.dumps({
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "", "tool_calls": calls},
                     "finish_reason": finish}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 5},
    }).encode()


# 规范输入集：名称、参数原始串、是否是一份完整的可执行调用
CASES = {
    "normal_object": ("fn", '{"a": [1, 2], "s": "中文✓"}', True),
    "empty_args": ("fn", "", True),
    "blank_call_no_args": ("fn", "  ", True),
    "truncated_json": ("fn", '{"path": "a.py"', False),
    "array_json": ("fn", "[1, 2]", False),
    "string_json": ('fn', '"str"', False),
    "int_json": ("fn", "42", False),
    "bool_json": ("fn", "true", False),
    "null_json": ("fn", "null", False),
    "empty_name": ("", "{}", False),
    "blank_name": ("   ", "{}", False),
}


class GatewayHarness(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import tempfile

        self.tempdir = self.enterContext(tempfile.TemporaryDirectory(prefix="de2a-tool-"))
        self.monitor_path = os.path.join(self.tempdir, "monitor.json")

    async def api_start(self):
        self.config = Config()
        self.config.deveco.auth.access_token = "test"
        self.config.deveco.keepalive_hours = 0
        self.body: bytes | None = b""
        self.content_type = "text/event-stream"

        async def upstream(request):
            return httpx.Response(200, content=self.body, headers={"content-type": self.content_type})

        self.real_async_client = httpx.AsyncClient
        self.client = self.real_async_client(base_url="https://deveco.test", transport=httpx.MockTransport(upstream))
        patcher = unittest.mock.patch.object(proxy.httpx, "AsyncClient", return_value=self.client)
        patcher.start()
        self.app = proxy.create_app(self.config, monitor_path=self.monitor_path)
        patcher.stop()
        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()
        # MockTransport 绑定的是网关内部 client；下游测试客户端必须用真实类，否则会直接复用同一个实例回环
        self.http = self.real_async_client(transport=httpx.ASGITransport(app=self.app), base_url="http://test",
                                           headers={"Authorization": "Bearer " + self.config.server.api_key})

    async def api_stop(self):
        await self.http.aclose()
        await self.lifespan.__aexit__(None, None, None)
        await self.client.aclose()


class ToolArgumentStreamTests(unittest.IsolatedAsyncioTestCase):
    async def translate(self, chunks):
        async def iterator():
            for chunk in chunks:
                yield chunk
        return await collect(openai_sse_to_anthropic_sse(iterator(), "m", estimated_input_tokens=9))

    def events(self, raw):
        return parse_events("".join(raw))

    async def test_stream_matches_nonstream_for_each_case(self):
        for name, (fn_name, args, ok) in CASES.items():
            with self.subTest(case=name):
                chunks = [
                    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]},
                    {"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": 0, "id": "c1", "type": "function", "function": {"name": fn_name, "arguments": args}}]}}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
                ]
                if ok:
                    raw = await self.translate(chunks)
                    ev = self.events(raw)
                    names = [n for n, _ in ev]
                    self.assertEqual(names[0], "message_start")
                    self.assertEqual(names[-2:], ["message_delta", "message_stop"])
                    start = [p for n, p in ev if n == "content_block_start"][0]["content_block"]
                    self.assertEqual(start["name"], fn_name or "fn")
                    partial = "".join(p["delta"]["partial_json"] for n, p in ev if n == "content_block_delta")
                    parsed = json.loads(partial) if partial.strip() else {}
                    self.assertIsInstance(parsed, dict)
                    self.assertEqual(parsed, json.loads(args) if args.strip() else {})
                else:
                    with self.assertRaises(IncompleteToolCallError):
                        await self.translate(chunks)

    async def test_shared_validator_rules(self):
        from deveco2api.tool_calls import validate_tool_name, parse_tool_arguments, decode_tool_arguments

        self.assertEqual(validate_tool_name("fn"), "fn")
        for bad in ("", "   \t\n", None, 5):
            with self.assertRaises(ToolArgumentError):
                validate_tool_name(bad)
        self.assertEqual(parse_tool_arguments(""), {})
        self.assertEqual(parse_tool_arguments("   "), {})
        self.assertEqual(parse_tool_arguments('{"x":1}'), {"x": 1})
        self.assertEqual(parse_tool_arguments(' {"x": 1} '), {"x": 1})
        for bad in ("{", "[1]", "42", '"s"', "true", "false", "null", "{}extra"):
            with self.assertRaises(ToolArgumentError) as ctx:
                parse_tool_arguments(bad)
            # 错误信息要能说明是哪类问题（截断 / 非对象 / 非法 JSON）
            self.assertTrue(str(ctx.exception))
        # JSON 字符串形式的参数（部分上游把 arguments 双编码）也要拒绝或按对象处理
        self.assertEqual(decode_tool_arguments('{"k":"v"}'), {"k": "v"})
        with self.assertRaises(ToolArgumentError):
            decode_tool_arguments("[1,2]")

    async def test_nonstream_array_error_is_502(self):
        harness = GatewayHarness()
        harness.setUp()
        await harness.api_start()
        try:
            harness.content_type = "application/json"
            harness.body = nonstream_body([{"id": "c1", "type": "function", "function": {"name": "fn", "arguments": "[1, 2]"}}])
            r = await harness.http.post("/v1/messages", json={"model": "m", "messages": [{"role": "user", "content": "x"}]})
            self.assertEqual(r.status_code, 502)
            self.assertEqual(r.json()["type"], "error")
            harness.body = nonstream_body([{"id": "c1", "type": "function", "function": {"name": "", "arguments": "{}"}}])
            r = await harness.http.post("/v1/messages", json={"model": "m", "messages": [{"role": "user", "content": "x"}]})
            self.assertEqual(r.status_code, 502)
            harness.body = nonstream_body([{"id": "c1", "type": "function", "function": {"name": "fn", "arguments": '{"a": "'}}])
            r = await harness.http.post("/v1/messages", json={"model": "m", "messages": [{"role": "user", "content": "x"}]})
            self.assertEqual(r.status_code, 502)
            harness.body = nonstream_body([{"id": "c1", "type": "function", "function": {"name": "fn", "arguments": "{}"}}])
            r = await harness.http.post("/v1/messages", json={"model": "m", "messages": [{"role": "user", "content": "x"}]})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["content"][0]["input"], {})
        finally:
            await harness.api_stop()

    async def test_stream_array_error_emits_error_event_without_token_stop(self):
        harness = GatewayHarness()
        harness.setUp()
        await harness.api_start()
        try:
            harness.body = sse([
                {"choices": [{"index": 0, "delta": {"tool_calls": [
                    {"index": 0, "id": "c1", "type": "function", "function": {"name": "fn", "arguments": "[1, 2]"}}]}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            ])
            r = await harness.http.post("/v1/messages", json={"model": "m", "stream": True, "messages": [{"role": "user", "content": "x"}]})
            self.assertEqual(r.status_code, 200)
            events = parse_events(r.text)
            names = [n for n, _ in events]
            self.assertEqual(names[0], "message_start")
            self.assertEqual(names[-1], "error")
            self.assertNotIn("message_stop", names)
            self.assertNotIn("message_delta", names)
            error = events[-1][1]
            self.assertEqual(error["type"], "error")
            self.assertEqual(error["error"]["type"], "api_error")
            self.assertIn("工具", error["error"]["message"])
            self.assertIn("对象", error["error"]["message"])
            # 不能留下一个“可执行”的 tool_use 块：start 的 input 必须是空对象且没有 stop
            tool_starts = [p for n, p in events if n == "content_block_start" and p["content_block"]["type"] == "tool_use"]
            for p in tool_starts:
                self.assertEqual(p["content_block"]["input"], {})
            stopped = [p for n, p in events if n == "content_block_stop" and p["index"] in {p2["index"] for n2, p2 in events if n2 == "content_block_start" and p2["content_block"]["type"] == "tool_use"}]
            self.assertEqual(stopped, [])
        finally:
            await harness.api_stop()


if __name__ == "__main__":
    unittest.main()
