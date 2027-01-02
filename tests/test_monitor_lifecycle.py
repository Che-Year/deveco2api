"""Offline regressions for monitoring, configuration writes and stream lifetimes."""
import asyncio
import json
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx

from deveco2api import proxy
from deveco2api.config import (
    AliasError, Config, edit_config, load_config, resolve_model_id, save_auth_to_config, validate_model_aliases,
)
from deveco2api.monitor import MonitorStore, RequestOutcome
from deveco2api.stream_lifecycle import RequestTracker
from tests.test_gateway import BODY, frame


class MonitorTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "history.json"
        self.now = datetime(2027, 1, 31, 23, 59, 58)
        self.store = MonitorStore(self.path, wall_clock=lambda: self.now)

    def test_midnight_restart_retention_and_filters(self):
        self.store.record(RequestOutcome("openai", "old", "completed"))
        self.now += timedelta(seconds=3)
        self.store.record(RequestOutcome("anthropic", "new", "interrupted", started_at=5, finished_at=8))
        self.store.record(RequestOutcome("openai", "new", "error", error_category="rate_limited"))
        restored = MonitorStore(self.path, wall_clock=lambda: self.now)
        snapshot = restored.snapshot(days=30)
        self.assertEqual(len(snapshot["trend"]), 30)
        self.assertEqual(snapshot["trend"][-2]["completed"], 1)
        self.assertEqual(snapshot["today"]["requests"], 2)
        self.assertEqual(snapshot["today"]["errors"], 1)
        self.assertEqual(snapshot["today"]["interrupted"], 1)
        page = restored.snapshot(model="new", offset=1, limit=1)
        self.assertEqual(page["total_records"], 2)
        self.assertEqual(page["records"][0]["started_at"], "2027-01-31T23:59:58")
        self.assertEqual(page["records"][0]["finished_at"], "2027-02-01T00:00:01")
        self.assertEqual(restored.snapshot(status="error")["records"][0]["error_category"], "rate_limited")
        self.now += timedelta(days=29)
        restored.record(RequestOutcome("openai", "latest", "completed"))
        self.assertEqual(restored.snapshot(days=30)["trend"][0]["requests"], 2)
        self.assertNotIn("2027-01-31", json.loads(self.path.read_text())["daily"])

    def test_weighted_cache_hit_and_estimates(self):
        openai = {"prompt_tokens": 80, "prompt_cache_hit_tokens": 40, "completion_tokens": 5}
        anthropic = {"input_tokens": 12, "cache_creation_input_tokens": 8,
                     "cache_read_input_tokens": 0, "output_tokens": 0}
        self.store.record(RequestOutcome("openai", "a", "completed", usage=openai))
        self.store.record(RequestOutcome("anthropic", "b", "completed", usage=anthropic))
        self.store.record(RequestOutcome("openai", "c", "completed", estimated_input_tokens=20,
                                         output_estimated_tokens=8))
        snapshot = self.store.snapshot()
        today = snapshot["today"]
        self.assertEqual(today["input_tokens"], 52)
        self.assertEqual(today["cache_hit_rate"], 0.4)
        self.assertEqual(today["output_tokens"], 5)
        self.assertEqual(today["estimated_requests"], 1)
        estimate, measured, _ = snapshot["records"]
        self.assertTrue(estimate["usage_estimated"])
        self.assertIsNone(estimate["tokens_per_second"])
        self.assertFalse(measured["output_estimated"])
        self.assertEqual(measured["usage"]["output_tokens"], 0)

    def test_first_content_and_generation_time_exclude_idle_periods(self):
        clock = iter([10, 11, 13, 16])
        tracker = RequestTracker("openai", "demo", stream=True, monotonic=lambda: next(clock))
        tracker.mark_content(0)
        tracker.mark_content(1)
        tracker.mark_content(1)
        result = tracker.outcome("completed", usage={"completion_tokens": 10})
        record = self.store.record(RequestOutcome(**result))
        self.assertEqual(record["ttft_ms"], 1000)
        self.assertEqual(record["duration_ms"], 6000)
        self.assertEqual(record["tokens_per_second"], 5)

    def test_clear_is_atomic_and_retryable(self):
        self.store.record(RequestOutcome("openai", "demo", "completed"))
        before = self.path.read_bytes()
        with patch("deveco2api.monitor.os.replace", side_effect=OSError("disk full")):
            self.assertFalse(self.store.clear())
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.snapshot()["total_records"], 1)
        self.assertTrue(self.store.clear())
        self.assertIsNone(self.store.snapshot()["storage_error"])
        self.assertEqual(MonitorStore(self.path).snapshot()["records"], [])


class AliasTests(unittest.TestCase):
    def test_explicit_alias_beats_automatic_mapping(self):
        config = Config()
        config.deveco.model_aliases = validate_model_aliases({"claude-alias": "chosen"})
        self.assertEqual(resolve_model_id("claude-alias", config)[0], "chosen")
        self.assertEqual(resolve_model_id("claude-other", config)[0], config.deveco.model)
        config.deveco.auto_map_claude_models = False
        self.assertEqual(resolve_model_id("claude-other", config)[0], "claude-other")
        for invalid in ({"x": " "}, {"x": "y", "y": "x"}, {"x": "a", " x ": "b"}):
            with self.subTest(invalid=invalid), self.assertRaises(AliasError):
                validate_model_aliases(invalid)

    def test_auth_refresh_does_not_revert_user_edits(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config.toml"
        path.write_text('[server]\ncustom=9\n[deveco.auth]\nunknown=true\n[deveco.model_aliases]\nold="a"\n')
        backend = load_config(path)
        with edit_config(path) as editor:
            editor.deveco.model_aliases = {"new": "b"}
            editor.deveco.auto_map_claude_models = False
        backend.deveco.auth.access_token = "refreshed"
        save_auth_to_config(backend, path)
        saved = tomllib.loads(path.read_text())
        self.assertEqual(saved["server"]["custom"], 9)
        self.assertTrue(saved["deveco"]["auth"]["unknown"])
        self.assertEqual(saved["deveco"]["auth"]["access_token"], "refreshed")
        self.assertEqual(saved["deveco"]["model_aliases"], {"new": "b"})
        self.assertFalse(saved["deveco"]["auto_map_claude_models"])


class GatewayLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "history.json"
        self.enterContext(patch.dict("os.environ", {"DEVECO2API_MONITOR_PATH": str(self.path)}))
        config = Config()
        config.deveco.auth.access_token = "offline"
        config.deveco.keepalive_hours = 0
        config.server.api_key = "local-test"
        self.responses = {}

        def respond(request):
            return self.responses[json.loads(request.content)["model"]]

        upstream = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.object(proxy.httpx, "AsyncClient", return_value=upstream):
            app = proxy.create_app(config)
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
            headers={"Authorization": "Bearer local-test"},
        ))

    async def snapshot(self):
        response = await self.client.get("/api/monitor")
        response.raise_for_status()
        return response.json()

    async def test_monitor_auth_redaction_and_clear(self):
        self.responses["sample"] = httpx.Response(200, json={
            "choices": [{"message": {"content": "private-output"}, "finish_reason": "stop"}],
        })
        response = await self.client.post("/v1/messages", json=dict(BODY, model="sample", stream=False))
        self.assertEqual(response.status_code, 200)
        for method in ("GET", "DELETE"):
            denied = await self.client.request(method, "/api/monitor", headers={"Authorization": "Bearer wrong"})
            self.assertEqual(denied.status_code, 401)
        record, = (await self.snapshot())["records"]
        self.assertEqual(record["protocol"], "anthropic")
        self.assertEqual(record["status"], "completed")
        self.assertIsNone(record["ttft_ms"])
        self.assertIsNone(record["tokens_per_second"])
        self.assertTrue(record["output_estimated"])
        for private in ("private-output", "local-test", "ping"):
            self.assertNotIn(private, self.path.read_text())
        cleared = await self.client.delete("/api/monitor")
        self.assertTrue(cleared.json()["cleared"])
        self.assertEqual((await self.snapshot())["total_records"], 0)

    async def test_failed_storage_does_not_interrupt_inference(self):
        self.responses["demo"] = httpx.Response(200, content=frame({"content": "answer"}, "stop") + b"data: [DONE]\n\n")
        with patch("deveco2api.monitor.os.replace", side_effect=OSError("disk full")):
            response = await self.client.post("/v1/chat/completions", json=dict(BODY, model="demo"))
        self.assertIn("answer", response.text)
        self.assertIn("[DONE]", response.text)
        self.assertTrue((await self.snapshot())["storage_error"])

    async def test_cancel_one_midstream_without_disrupting_the_other(self):
        class GatedStream(httpx.AsyncByteStream):
            def __init__(self):
                self.waiting = asyncio.Event()
                self.release = asyncio.Event()
                self.closes = 0

            async def __aiter__(self):
                yield frame({"content": "first"})
                self.waiting.set()
                await self.release.wait()
                yield frame({"content": "last"}, "stop")
                yield b"data: [DONE]\n\n"

            async def aclose(self):
                self.closes += 1

        cancelled, survivor = GatedStream(), GatedStream()
        self.responses = {"a": httpx.Response(200, stream=cancelled), "b": httpx.Response(200, stream=survivor)}
        async with asyncio.timeout(4), asyncio.TaskGroup() as tasks:
            first = tasks.create_task(self.client.post("/v1/messages", json=dict(BODY, model="a")))
            second = tasks.create_task(self.client.post("/v1/chat/completions", json=dict(BODY, model="b")))
            await asyncio.gather(cancelled.waiting.wait(), survivor.waiting.wait())
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            self.assertEqual((cancelled.closes, survivor.closes), (1, 0))
            survivor.release.set()
        self.assertIn("last", second.result().text)
        self.assertIn("[DONE]", second.result().text)
        self.assertEqual((cancelled.closes, survivor.closes), (1, 1))
        snapshot = await self.snapshot()
        self.assertEqual(snapshot["today"]["requests"], 2)
        self.assertCountEqual([(r["model"], r["status"]) for r in snapshot["records"]],
                              [("a", "interrupted"), ("b", "completed")])
