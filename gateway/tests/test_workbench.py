from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

import httpx
from fastapi.testclient import TestClient

from gateway.api import create_app
from gateway.errors import GatewayError
from gateway.runtime import Runtime


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.app = create_app(data_dir=self.root, transport=httpx.MockTransport(self.stream))
        self.client = self.enterContext(TestClient(self.app))
        self.headers = self.login("alice")
        r = self.client.put("/account/routes/local", headers=self.headers, json={
            "base_url": "https://test.example/v1", "model": "sample", "api_key": ""})
        self.assertEqual(r.status_code, 200, r.text)
        grant = self.client.post("/account/tokens", headers=self.headers, json={"label":"GUI"}).json()
        self.harness = {"Authorization": "Bearer "+grant["token"]}
        self.calls = False
        self.broken = False
        self.long = False

    def login(self, username):
        data = dict(username=username, password="example-password")
        self.client.post("/auth/register", json=data)
        return {"Authorization": "Bearer " + self.client.post("/auth/login", json=data).json()["token"]}

    def stream(self, request):
        body = json.loads(request.content)
        self.assertTrue(body["stream"])
        masked = body["messages"][-1]["content"]
        self.assertNotIn("alice@", masked)
        parts = [dict(content=c) for c in masked]
        if getattr(self, "reasoning", False):
            parts[:0] = [{"reasoning_content": "think@"}, {"reasoning_content": "example.com"}]
        if self.long:
            parts.append({"content": "Z"*26000+"end-of-message"})
        if self.calls:
            parts.extend([{"tool_calls": [{"index": 0, "id": "one", "type": "function", "function": {
                "name": "read_file", "arguments": '{"path":'}}]},
                {"tool_calls": [{"index": 0, "function": {"arguments": '"demo"}'}}]}])
        parts.append({})
        chunks = [dict(choices=[dict(index=0, delta=d, finish_reason=None if d else
                                    "tool_calls" if self.calls else "stop")]) for d in parts]
        chunks.append(dict(choices=[], usage=dict(completion_tokens=12)))
        data = "".join("data: "+json.dumps(c)+"\n\n" for c in chunks)+"data: [DONE]\n\n"
        if self.broken:
            data = data.split("data: [DONE]")[0]
        return httpx.Response(200, text=data)

    def send(self):
        result = self.client.post("/v1/chat/completions", headers=self.harness, json={
            "model": "default", "stream": True, "stream_options": {"include_usage": True}, "messages": [{"role": "user", "content": "你好 alice@example.com!"}]})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.text.endswith("data: [DONE]\n\n"), result.text)
        return result

    def test_stream_reasoning_passes_through(self):
        self.reasoning = True
        self.assertIn("think@example.com", self.send().text)

    def test_stream_and_history(self):
        path = "/account/history"
        for mode in ("off", "basic", "masked", "full"):
            self.client.put(path, headers=self.headers, json=dict(mode=mode, days=7))
            response = self.send()
            self.assertIn("alice@example.com", response.text)
            self.assertNotIn("[PG_", response.text)
            url = path+"/task/"+response.headers["x-request-id"]
            row = self.client.get(url, headers=self.headers)
            if mode == "off":
                self.assertEqual(row.status_code, 404)
                continue
            self.assertEqual(row.json()["mode"], mode)
            self.assertEqual("alice@example.com" in row.text, mode == "full")
            self.assertEqual("[PG_" in row.text, mode in ("masked", "full"))
        other = self.login("bob")
        self.assertEqual(self.client.get(url, headers=other).status_code, 404)
        self.assertEqual(self.client.put("/account/runtime", headers=other, json={}).status_code, 403)
        for file in self.root.rglob("privacy.sqlite3"):
            self.assertNotIn(b"alice@example.com", file.read_bytes())
        self.client.delete(url, headers=self.headers)
        self.assertEqual(self.client.get(url, headers=self.headers).status_code, 404)

    def test_tool_arguments_are_buffered(self):
        self.calls = True
        result = self.send()
        self.assertEqual(result.text.count('"arguments"'), 1)
        self.assertIn("read_file", result.text)

    def test_default_limits_queue_clients_per_stage(self):
        pool = self.app.state.gateway.runtime
        for stage in ("detect", "upstream"):
            with self.subTest(stage=stage), ThreadPoolExecutor(2) as executor:
                order = []

                def run(key):
                    with pool.job("other", key, "second client", admit=False) as job:
                        job.enter(stage)
                        order.append(key)

                with pool.job("alice", "first", "first client", admit=False) as job:
                    job.enter(stage)
                    pending = []
                    for key in ("second", "third"):
                        pending.append(executor.submit(run, key))
                        with pool.cv:
                            self.assertTrue(pool.cv.wait_for(lambda: len(pool.waiting) == len(pending), 2))
                    self.assertEqual(pool.busy[stage], 1)
                    self.assertEqual(order, [])
                for future in pending:
                    future.result(2)
                self.assertEqual(order, ["second", "third"])

    def test_fifo_and_cancel(self):
        pool = Runtime(self.root)
        self.addCleanup(pool.file.close)
        entered = Event()

        def run():
            with pool.job("a", "2", "test"):
                entered.set()
        with ThreadPoolExecutor(1) as executor:
            with pool.job("a", "1", "test") as job:
                result = executor.submit(run)
                with pool.cv:
                    self.assertTrue(pool.cv.wait_for(lambda: pool.waiting, timeout=1))
                self.assertFalse(entered.is_set())
                self.assertFalse(pool.snapshot("b")["jobs"])
                pool.cancel("a", "2")
                with self.assertRaises(GatewayError):
                    result.result(2)
                job.enter("upstream")
                executor.submit(run).result(2)
                self.assertTrue(entered.is_set())
        self.assertFalse(sum(pool.busy.values()))

    def test_long_reply_survives_restart_and_retention(self):
        self.long = True
        self.client.put("/account/history", headers=self.headers, json=dict(mode="full", days=1))
        response = self.send()
        self.assertIn('"completion_tokens": 12', response.text)
        key = response.headers["x-request-id"]
        with TestClient(create_app(data_dir=self.root)) as new:
            row = new.get("/account/history/task/"+key, headers=self.headers)
            self.assertIn("end-of-message", row.json()["detail"]["stages"]["returned"])
            from unittest.mock import patch
            from time import time
            with patch("gateway.storage.history.time", return_value=time()+86500):
                self.assertEqual(new.get("/account/history/task/"+key, headers=self.headers).status_code, 404)

    def test_truncated_stream_never_releases_tools(self):
        self.calls = self.broken = True
        result = self.client.post("/v1/chat/completions", headers=self.harness, json={
            "model": "default", "stream": True, "messages": [{"role": "user", "content": "hello"}]})
        self.assertIn("upstream_error", result.text)
        self.assertNotIn("read_file", result.text)
        self.assertNotIn("[DONE]", result.text)
        self.assertFalse(sum(self.app.state.gateway.runtime.busy.values()))

    def test_session_fifo_and_overload(self):
        pool = self.app.state.gateway.runtime
        pool.configure(dict(detect=1, upstream=1, queue=2, timeout=5))
        order = []

        def run(key):
            with pool.job("a", key, "sample", session="s"):
                order.append(key)
        with ThreadPoolExecutor(2) as executor:
            with pool.job("a", "first", "sample", session="s") as first:
                first.enter("upstream")
                for n in range(2):
                    executor.submit(run, str(n))
                    with pool.cv:
                        self.assertTrue(pool.cv.wait_for(lambda: len(pool.waiting) == n+1, 2))
                with self.assertRaises(GatewayError) as e:
                    run("extra")
                self.assertEqual(e.exception.status, 429)
                self.assertFalse(order)
        self.assertEqual(order, ["0", "1"])

    def test_late_detector_keeps_its_slot(self):
        pool = self.app.state.gateway.runtime
        with pool.job("a", "req", "test") as job:
            release = job.reserve_worker()
            self.assertIsNone(job.reserve_worker())
            job.enter("upstream")
            self.assertEqual(pool.busy["detect"], 1)
        self.assertEqual(pool.busy["detect"], 1)
        release()
        self.assertEqual(pool.busy["detect"], 0)

    def test_harness_stream_and_bulk_delete(self):
        token = self.client.post("/account/tokens", headers=self.headers, json={"label": "other"}).json()["token"]
        harness = {"Authorization": "Bearer "+token}
        keys = []
        for _ in range(2):
            response = self.client.post("/v1/chat/completions", headers=harness, json={
                "model": "default", "stream": True, "messages": [{"role": "user", "content": "alice@example.com"}]})
            self.assertIn("alice@example.com", response.text)
            self.assertIn("[DONE]", response.text)
            keys.append(response.headers["x-request-id"])
        self.assertEqual(self.client.get("/account/runtime", headers=harness).status_code, 401)
        path = "/account/history/task"
        self.assertEqual(len(self.client.get(path, headers=self.headers).json()["items"]), 2)
        self.client.post("/account/history/remove", headers=self.headers, json=keys).raise_for_status()
        self.assertFalse(self.client.get(path, headers=self.headers).json()["items"])
        logs = (self.root/"runtime.log").read_text()
        self.assertNotIn(token, logs)
        self.assertNotIn("alice@", logs)
