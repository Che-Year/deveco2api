"""网关端到端回归测试，所有上游响应均由本地 MockTransport 提供。"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from deveco2api import proxy
from deveco2api.config import Config, load_config, save_auth_to_config, save_config


ROUTES = ("/v1/messages", "/v1/chat/completions")
BODY = {"messages": [{"role": "user", "content": "ping"}], "stream": True}


def frame(delta, finish=None):
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    return ("data:" + json.dumps({"choices": [choice]}) + "\r\n\r\n").encode()


def events(response):
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data: {")]


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(patch.dict("os.environ", {"DEVECO2API_MONITOR_PATH": str(Path(temporary.name) / "history.json")}))
        self.config = Config()
        self.config.deveco.auth.access_token = "test"
        self.config.deveco.keepalive_hours = 0
        self.calls = []
        self.body = b""

        async def upstream(request):
            self.calls.append(json.loads(request.content))
            if callable(self.body):
                return await self.body(request)
            return httpx.Response(200, content=self.body, headers={"content-type": "text/event-stream"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        with patch.object(proxy.httpx, "AsyncClient", return_value=client):
            self.app = proxy.create_app(self.config)
        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
            headers={"Authorization": "Bearer " + self.config.server.api_key},
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.lifespan.__aexit__(None, None, None)

    async def test_disconnect_while_waiting_for_first_frame(self):
        for route in ROUTES:
            started = asyncio.Event()
            closed = []

            class SlowStream(httpx.AsyncByteStream):
                async def __aiter__(self):
                    started.set()
                    await asyncio.Event().wait()
                    yield frame({"content": "late"})

                async def aclose(self):
                    closed.append(True)

            async def serve(request):
                return httpx.Response(200, stream=SlowStream())

            async def disconnect(scope, receive, send):
                first = await receive()

                async def client_receive():
                    nonlocal first
                    if first is not None:
                        event, first = first, None
                        return dict(event, more_body=False)
                    await started.wait()
                    return {"type": "http.disconnect"}

                await self.app(scope, client_receive, send)

            self.body = serve
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=disconnect),
                                         base_url="http://test", headers=self.client.headers) as client:
                response = await asyncio.wait_for(client.post(route, json=BODY), timeout=2)
            self.assertEqual(response.status_code, 499)
            self.assertEqual(closed, [True])

    async def test_first_text_reaches_client_before_second_chunk(self):
        for route in ROUTES:
            seen = asyncio.Event()
            closed = asyncio.Event()

            class GatedStream(httpx.AsyncByteStream):
                async def __aiter__(self):
                    yield frame({"content": "first"})
                    await asyncio.wait_for(seen.wait(), 1)
                    yield frame({"content": "second"}, "stop")
                    yield b"data:[DONE]\n\n"

                async def aclose(self):
                    closed.set()

            async def serve(request):
                return httpx.Response(200, stream=GatedStream())

            async def observe(scope, receive, send):
                async def forward(event):
                    if b"first" in event.get("body", b""):
                        seen.set()
                    await send(event)
                await self.app(scope, receive, forward)

            self.body = serve
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=observe),
                                         base_url="http://test", headers=self.client.headers) as client:
                response = await client.post(route, json=BODY)
            self.assertTrue(seen.is_set() and closed.is_set())
            self.assertIn("second", response.text)

    async def test_empty_truncated_and_error_streams(self):
        for route in ROUTES:
            for payload in (b"", b"data:[DONE]\n\n", b"data:bad\n\n", frame({}, "stop")):
                self.body = payload
                self.assertEqual((await self.client.post(route, json=BODY)).status_code, 502)
            for suffix in (b"", b"data:[DONE]\n\n", b'data:{"error":{"message":"broken"}}\n\n'):
                self.body = frame({"content": "partial"}) + suffix
                response = await self.client.post(route, json=BODY)
                self.assertIn("partial", response.text)
                self.assertIn("error", events(response)[-1])
                self.assertNotIn("message_stop", response.text)
                self.assertNotIn("[DONE]", response.text)

    async def test_nonstream_preserves_native_and_tagged_reasoning(self):
        message = {"reasoning_content": "first ", "content": "<think>second</think>answer"}
        self.body = json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode()
        response = await self.client.post("/v1/chat/completions", json=dict(BODY, stream=False))
        result = response.json()["choices"][0]["message"]
        self.assertEqual(result["reasoning_content"], "first second")
        self.assertEqual(result["content"], "answer")

    async def test_dsh_thinking_switch(self):
        self.body = frame({"content": "ok"}, "stop")
        for params, expected, effort in [
            ({}, None, None),
            ({"reasoning_effort": "medium"}, "enabled", None),
            ({"reasoning_effort": "high"}, "enabled", "high"),
            ({"reasoning_effort": "none"}, "disabled", None),
            ({"thinking": {"type": "disabled"}, "reasoning_effort": "high"}, "disabled", None),
            ({"model": "GLM-5.1", "reasoning_effort": "high"}, None, None),
        ]:
            with self.subTest(params=params):
                response = await self.client.post("/v1/chat/completions", json=BODY | params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.calls[-1].get("thinking"), {"type": expected} if expected else None)
                self.assertEqual(self.calls[-1].get("reasoning_effort"), effort)

    async def test_dsh_thinking_and_tool_round_trip(self):
        route = "/v1/chat/completions"
        call = {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
        self.body = (frame({"reasoning_content": "plan"})
                     + frame({"tool_calls": [dict(call, index=0)]}, "tool_calls"))
        request = dict(BODY, thinking={"type": "enabled"})
        response = await self.client.post(route, json=request)
        deltas = [event["choices"][0]["delta"] for event in events(response)]
        self.assertEqual(deltas[0]["reasoning_content"], "plan")
        self.assertEqual(deltas[1]["tool_calls"][0]["id"], "c1")
        request["messages"] = BODY["messages"] + [
            {"role": "assistant", "content": None, "reasoning_content": "plan", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "c1", "content": "blue"},
        ]
        self.body = frame({"content": "check"}) + frame({"content": "</thi"}) + frame({"content": "nk>blue"}, "stop")
        response = await self.client.post(route, json=request)
        self.assertEqual(self.calls[-1]["messages"][1]["reasoning_content"], "plan")
        delta = events(response)[-1]["choices"][0]["delta"]
        self.assertEqual(delta["reasoning_content"], "check")
        self.assertEqual(delta["content"], "blue")

    async def test_multiline_thinking_and_usage(self):
        self.body = (b": ping\n\ndata:\n\ndata:{\ndata:\"choices\":[{\"delta\":{\"content\":\"<thi\"}}]}\n\n"
                     + frame({"content": "nk>thought</thi"}) + frame({"content": "nk>answer"}, "stop")
                     + b'data:{"choices":[],"usage":{"prompt_tokens":8,"completion_tokens":4}}\n\n'
                     + b"data:[DONE]\n\n")
        for route in ROUTES:
            response = await self.client.post(route, json=BODY)
            self.assertIn("thought", response.text)
            self.assertIn("answer", response.text)
            self.assertNotIn("<thi", response.text)
        usage = (await self.client.get("/api/status")).json()["usage"]
        self.assertEqual(usage["total_tokens"], 24)

    async def test_first_frame_usage_beats_estimate(self):
        for read, written in [(0, 0), (3200, 1100)]:
            usage = {"prompt_tokens": 246621, "prompt_cache_hit_tokens": read,
                     "cache_creation_input_tokens": written, "completion_tokens": 0}
            first = {"choices": [{"delta": {"role": "assistant"}}], "usage": usage}
            last = {"choices": [], "usage": {"completion_tokens": 73}}
            self.body = (f"data:{json.dumps(first)}\n\n".encode() + frame({"content": "ok"}, "stop")
                         + f"data:{json.dumps(last)}\n\ndata:[DONE]\n\n".encode())
            result = events(await self.client.post(ROUTES[0], json=BODY))
            start = result[0]["message"]["usage"]
            self.assertEqual(start["input_tokens"], 246621 - read - written)
            self.assertEqual(start["cache_read_input_tokens"], read)
            self.assertEqual(start["cache_creation_input_tokens"], written)
            self.assertEqual(result[-2]["usage"], dict(start, output_tokens=73))

    async def test_local_hit_is_scoped_and_does_not_change_usage(self):
        key = "x-deveco-estimated-hit-percent"
        for route in ROUTES:
            body = dict(BODY, session_id="test", messages=[{"role": "user", "content": "a" * 600}])
            self.body = frame({"content": "ok"}, "stop")
            first = await self.client.post(route, json=body)
            self.assertNotIn(key, first.headers)
            extended = dict(body, messages=body["messages"] + [{"role": "user", "content": "more"}])
            self.body = frame({"content": "cut"})
            await self.client.post(route, json=extended)
            self.body = frame({"content": "ok"}, "stop")
            next_reply = await self.client.post(route, json=extended)
            estimate = float(next_reply.headers[key])
            self.assertTrue(80 < estimate < 100)
            status = (await self.client.get("/api/status")).json()
            self.assertEqual(status["estimated_hit_percent"], estimate)
            self.assertEqual(status["usage"]["cache_read_input_tokens"], 0)
            repeat = await self.client.post(route, json=extended)
            self.assertEqual(float(repeat.headers[key]), 100)
            other = await self.client.post(route, json=dict(extended, session_id="different"))
            self.assertNotIn(key, other.headers)

    async def test_nonstream_estimate(self):
        async def serve(request):
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}],
                                             "usage": {"prompt_tokens": 100, "completion_tokens": 10}})
        self.body = serve
        for route in ROUTES:
            body = dict(BODY, stream=False)
            await self.client.post(route, json=body)
            result = await self.client.post(route, json=body)
            self.assertEqual(result.headers["x-deveco-estimated-hit-percent"], "100.0")
            self.assertEqual(result.json()["usage"].get("cache_read_input_tokens", 0), 0)

    async def test_cache_usage_across_protocols(self):
        for hits, explicit, expected in [(300, None, 300), (499, None, None),
                                         (501, None, None), (499, 250, 250), (300, 0, 0)]:
            first = {"choices": [{"delta": {"content": "ok"}}], "usage": {"prompt_tokens": 500}}
            usage = {"completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": hits}}
            if explicit is not None:
                usage["prompt_cache_hit_tokens"] = explicit
            last = {"choices": [], "usage": usage}
            self.body = (f"data:{json.dumps(first)}\n\n".encode() + frame({}, "stop")
                         + f"data:{json.dumps(last)}\n\ndata:[DONE]\n\n".encode())
            anthropic = events(await self.client.post(ROUTES[0], json=BODY))[-2]["usage"]
            self.assertEqual(anthropic["cache_read_input_tokens"], expected or 0)
            self.assertEqual(anthropic["input_tokens"], 500 - (expected or 0))
            openai = events(await self.client.post(ROUTES[1], json=BODY))[-1]["usage"]
            self.assertEqual(openai.get("prompt_tokens_details", {}).get("cached_tokens"), expected)

    async def test_second_tool_arrives_after_first_delta(self):
        from deveco2api.anthropic_sse import openai_sse_to_anthropic_sse

        async def chunks():
            for index, name, args in [
                (0, "look", ""), (0, "up", ""), (0, "", '{"q":"'),
                (1, "save", "{}"), (0, "", '中文"}'),
            ]:
                call = {"index": index, "id": str(index),
                        "function": {"name": name, "arguments": args}}
                yield {"choices": [{"delta": {"tool_calls": [call]}}]}
                if index == 0 and args == '{"q":"':
                    self.assertEqual(parts, [args], "first delta must precede the next upstream frame")

        starts, stops, parts = [], [], []
        async for event in openai_sse_to_anthropic_sse(chunks(), "mock"):
            data = json.loads(event.split("data: ", 1)[1])
            if data["type"] == "content_block_start":
                self.assertEqual(len(starts), len(stops))
                starts.append(data["content_block"]["name"])
            elif data["type"] == "content_block_delta":
                parts.append(data["delta"]["partial_json"])
            elif data["type"] == "content_block_stop":
                stops.append(data["index"])
        self.assertEqual(starts, ["lookup", "save"])
        self.assertEqual(stops, [0, 1])
        self.assertEqual(parts, ['{"q":"', '中文"}', '{}'])

    async def test_interleaved_tools(self):
        for index, part in [(0, '{"a":'), (1, '{"b":'), (0, "1}"), (1, "2}")]:
            call = {"index": index, "function": {"arguments": part}}
            if part.startswith("{"):
                call["id"] = str(index)
                call["function"]["name"] = f"fn{index}"
            self.body += frame({"tool_calls": [call]})
        self.body += frame({}, "tool_calls") + b"data:[DONE]\n\n"
        result = events(await self.client.post(ROUTES[0], json=BODY))
        blocks = [event for event in result if "index" in event]
        self.assertEqual([block["index"] for block in blocks], [0, 0, 0, 1, 1, 1])
        for index in (0, 1):
            start, delta, stop = blocks[index * 3:index * 3 + 3]
            self.assertEqual(start["content_block"]["name"], f"fn{index}")
            self.assertEqual(json.loads(delta["delta"]["partial_json"]), [{"a": 1}, {"b": 2}][index])
            self.assertEqual(stop["type"], "content_block_stop")

    async def test_validation_and_named_tool(self):
        self.body = frame({"content": "ok"}, "stop")
        for route in ROUTES:
            for invalid in ([], {}, {"messages": [1]}, dict(BODY, stream="false"), dict(BODY, max_tokens=-1)):
                self.assertEqual((await self.client.post(route, json=invalid)).status_code, 400)
            tools = [{"name": name, "input_schema": {}} for name in ("one", "two")]
            choice = {"type": "tool", "name": "two"}
            if route == ROUTES[1]:
                tools = [{"type": "function", "function": tool} for tool in tools]
                choice = {"type": "function", "function": {"name": "two"}}
            response = await self.client.post(route, json=dict(BODY, tools=tools, tool_choice=choice))
            self.assertEqual(response.status_code, 200)
            self.assertEqual([tool["function"]["name"] for tool in self.calls[-1]["tools"]], ["two"])
            self.assertEqual(self.calls[-1]["tool_choice"], "required")
            invalid = dict(BODY, tools=tools[:1], tool_choice=choice)
            self.assertEqual((await self.client.post(route, json=invalid)).status_code, 400)
        self.assertEqual(len(self.calls), 2)

    async def test_quota_stale_cache_and_backoff(self):
        async def quota(request):
            if len(self.calls) > 1:
                raise httpx.ConnectError("offline")
            period = {"enabled": True, "usage": {"model": {"total": 10, "remaining": 7}}}
            return httpx.Response(200, json={"data": {"userHourly": period}})

        self.body = quota
        refresh = "/api/status?refresh_quota=true"
        self.assertFalse((await self.client.get(refresh)).json()["quota"]["stale"])
        self.assertTrue((await self.client.get(refresh)).json()["quota"]["stale"])
        for _ in range(3):
            data = (await self.client.get("/api/status")).json()
            self.assertEqual(data["quota"]["periods"]["hourly"]["remaining"], 7)
        await asyncio.sleep(0)
        self.assertEqual(len(self.calls), 2)

    def test_config_write_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            save_config(self.config, path)
            self.config.server.port = 1234
            with patch("deveco2api.config.os.replace", side_effect=OSError), self.assertRaises(OSError):
                save_config(self.config, path)
            self.assertNotEqual(load_config(path).server.port, 1234)
            path.write_text("[invalid")
            with self.assertRaises(ValueError):
                save_auth_to_config(self.config, path)
            self.assertEqual(path.read_text(), "[invalid")

    def test_bounded_chat_cache(self):
        for i in range(1500):
            proxy._get_chat_id(str(i))
        self.assertLessEqual(proxy._get_chat_id.cache_info().currsize, 1024)
