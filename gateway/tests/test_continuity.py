"""Fault injection across the authenticated HTTP boundary, with no external calls."""
import json
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from gateway.api import create_app
from gateway.continuity import BUDGET
from gateway.privacy import Span, TOKEN


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.reply = lambda body: {"content": body["messages"][-1]["content"]}
        app = create_app(transport=httpx.MockTransport(self.upstream))
        self.client = self.enterContext(TestClient(app))
        self.gateway = app.state.gateway
        self.privacy = self.gateway.privacy
        self.privacy.ner.detect = lambda _: []
        user = {"username": "tester", "password": "test-fixture"}
        self.client.post("/auth/register", json=user).raise_for_status()
        login = self.client.post("/auth/login", json=user).raise_for_status().json()
        self.client.headers["Authorization"] = "Bearer " + login["token"]
        self.client.patch("/admin/profiles/" + login["profile_id"], json={"gate3_failure": "continue"}).raise_for_status()
        key = self.client.post("/account/tokens", json={"label": "MiniAgent"}).raise_for_status().json()
        self.auth = {"Authorization": "Bearer " + key["token"]}
        self.client.put("/account/debug", json={"enabled": True}).raise_for_status()
        self.route(2)

    def upstream(self, request):
        body = json.loads(request.content)
        self.sent.append(body)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", **self.reply(body)}}]})

    def route(self, level, mode="redact"):
        self.client.put("/account/routes/main", json={
            "base_url": "https://model.example/v1", "model": "real", "mode": mode,
            "level": level, "policies": ["hide plans"] if level == 3 else [],
        }).raise_for_status()

    def send(self, text="hello demo@example.com", **options):
        return self.client.post("/v1/chat/completions", headers=self.auth, json={
            "model": "default", "messages": [{"role": "user", "content": text}], **options})

    def check(self, response, status):
        response.raise_for_status()
        self.assertEqual(response.headers.get("X-PrivacyGate-Fallback"), status)
        self.assertEqual(self.sent[-1]["model"], "real")
        return response.json()["choices"][0]["message"]

    def test_invalid_rewrite_and_analysis_keep_l2_and_do_not_queue_review(self):
        self.route(3)
        self.privacy.ner.detect = lambda text: [Span(0, 2, True)] if text.startswith("王甲") else []
        self.privacy.redactor.rewrite = lambda text, _: text
        for analysis in ("- plan", "", None):
            self.privacy.redactor.analyze = lambda *_: analysis
            result = self.check(self.send("王甲出行"), "l2")
            self.assertEqual(result["content"], "王甲出行")
            self.assertNotIn("王甲", str(self.sent[-1]))
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.client.get("/account/reviews").json()["reviews"], [])

    def test_startup_bad_span_and_recovery(self):
        with patch.object(self.gateway, "detectors") as runtime:
            runtime.ensure.side_effect = OSError("failed startup")
            self.check(self.send(), "l1")
        self.privacy.ner.detect = lambda _: [Span(0, 9999, True)]
        self.assertIn("demo@example.com", self.check(self.send(), "l1")["content"])
        self.privacy.ner.detect = lambda _: []
        self.check(self.send(), None)
        for request in self.sent:
            self.assertNotIn("demo@example.com", str(request))

    def test_timeout_is_bounded_and_late_detector_cannot_send(self):
        entered, release, finished = Event(), Event(), Event()

        def stuck(text):
            entered.set()
            release.wait(5)
            finished.set()
            return []

        self.privacy.ner.detect = stuck
        try:
            with patch.dict(BUDGET, {2: .2}):
                start = monotonic()
                self.check(self.send(), "l1")
                self.assertTrue(entered.is_set())
                self.assertLess(monotonic() - start, 2)
                self.privacy.ner.detect = lambda _: []
                self.check(self.send("next"), None)
        finally:
            release.set()
        self.assertTrue(finished.wait(1))
        self.assertEqual(len(self.sent), 2)

    def test_raw_retry_uses_original_history_and_keeps_protocol_checks(self):
        self.route(1)
        detect = self.privacy.rules.detect

        def fail_last(doc):
            if doc.text == "last":
                raise RuntimeError("bad detector")
            return detect(doc)

        self.privacy.rules.detect = fail_last
        messages = [{"role": "user", "content": "demo@example.com"}, {"role": "assistant", "content": "ok"},
                    {"role": "user", "content": "last"}]
        response = self.send(messages=messages)
        self.check(response, "raw")
        self.assertEqual(self.sent[0]["messages"][1:], messages)
        record = self.client.get("/account/debug/" + response.headers["X-Request-ID"]).json()
        self.assertEqual(record["action"], "completed_fallback_raw")
        self.assertEqual(json.loads(record["stages"]["mappings"]), [])
        self.assertEqual(self.send(messages=[{"role": "invalid", "content": "last"}]).status_code, 400)
        self.assertEqual(len(self.sent), 1)
        self.check(self.send("next"), None)

    def test_partial_preserves_other_masks_and_block_is_not_bypassed(self):
        self.check(self.send(stop="other@example.com"), "partial")
        self.assertEqual(self.sent[0]["stop"], "other@example.com")
        self.assertRegex(self.sent[0]["messages"][-1]["content"], TOKEN)
        self.route(1, "block")
        self.assertEqual(self.send().status_code, 422)
        self.assertEqual(len(self.sent), 1)

    def test_failed_restore_keeps_upstream_reply_and_next_round(self):
        with patch("gateway.privacy.PrivacyContext.restore", side_effect=RuntimeError("restore failed")):
            message = self.check(self.send(), "unrestored")
            self.assertRegex(message["content"], TOKEN)
        self.assertIn("demo@example.com", self.check(self.send(), None)["content"])
        self.assertEqual(len(self.sent), 2)

    def test_inbound_detection_never_replays_tool_or_upstream(self):
        def tool(path):
            return {"content": None, "tool_calls": [{"id": "read", "type": "function", "function": {
                "name": "read_file", "arguments": json.dumps({"path": path})}}]}
        self.reply = lambda _: tool("valid.txt")

        def fail_arguments(text):
            if "valid.txt" in text:
                raise TimeoutError()
            return []

        self.privacy.ner.detect = fail_arguments
        self.assertIn("tool_calls", self.check(self.send(), "response_l1"))
        self.reply = lambda body: tool(TOKEN.search(body["messages"][-1]["content"])[0])
        self.assertNotIn("tool_calls", self.check(self.send(), "response_stopped"))
        self.reply = lambda _: {"content": "OK"}
        self.assertEqual(self.check(self.send("continue"), None)["content"], "OK")
        self.assertEqual(len(self.sent), 3)

    def adaptive(self):
        key = self.client.get("/admin/profiles").json()["default_profile_id"]
        self.client.patch("/admin/profiles/" + key, json={"gate3_failure": "adaptive"}).raise_for_status()

    def test_memory_pressure_and_long_input_respect_block(self):
        with patch("gateway.memory.headroom", return_value=0), patch.object(self.privacy.ner, "detect") as detect:
            self.check(self.send(), "l1")
            self.assertNotIn("demo@example.com", str(self.sent[-1]))
            self.route(2, "block")
            self.assertEqual(self.send().status_code, 503)
            detect.assert_not_called()
        self.assertEqual(self.send("长"*2000).status_code, 503)
        self.assertEqual(len(self.sent), 1)

    def test_adaptive_bounds_many_user_fields_even_with_cache(self):
        self.adaptive()
        messages = [{"role": "user", "content": f"message {i}"} for i in range(60)]
        with patch.object(self.privacy.ner, "detect", return_value=[]) as detect:
            for _ in range(2):
                self.check(self.send(messages=messages), "history_l1")
            self.assertEqual(detect.call_count, 48)
            self.assertEqual(detect.call_args_list[0].args, ("message 59",))
            self.assertEqual(self.sent[-1]["messages"][1:], messages)

    def test_adaptive_long_history_prioritizes_user_and_reuses_spans(self):
        self.adaptive()
        self.route(3)
        visited = []
        self.privacy.redactor.analyze = lambda text, *_: visited.append(("L3", text)) or "- None"

        def detect(text):
            visited.append(("L2", text))
            i = text.find("王甲")
            return [Span(i, i+2, True, "person")] if i >= 0 else []
        self.privacy.ner.detect = detect
        original = "请将负责人更正为王甲"
        messages = [{"role": "user", "content": "hello"}]
        for n in range(21):
            messages.append({"role": "assistant", "content": "OK"})
        for size in (5095, 5155):
            messages.append({"role": "tool", "tool_call_id": str(size),
                             "content": "<div>王甲 demo@example.com</div>".ljust(size, "x")})
        messages.append({"role": "user", "content": original})
        for _ in range(2):
            result = self.check(self.send(messages=messages), "history_l1")
            self.assertEqual(result["content"], original)
            self.assertNotIn("王甲", str(self.sent[-1]))
            self.assertNotIn("demo@example.com", str(self.sent[-1]))
            self.assertIn("x"*5000, self.sent[-1]["messages"][-2]["content"])
        self.assertEqual(visited, [("L2", original), ("L3", original), ("L2", "hello"), ("L3", "hello")])
        info = self.gateway.runtime.recent[0][1]["adaptive"]
        self.assertEqual((info["user"], info["reused"]), (3, 2))
        with patch("gateway.adaptive.headroom", return_value=0):
            self.check(self.send(messages=messages), "history_l1")
            self.assertNotIn("王甲", str(self.sent[-1]))

    def test_adaptive_skips_models_under_pressure_and_never_uses_raw(self):
        self.adaptive()
        with patch("gateway.adaptive.headroom", return_value=0), patch.object(self.privacy.ner, "detect") as detect:
            self.check(self.send(), "l1")
            detect.assert_not_called()
            self.assertNotIn("demo@example.com", str(self.sent[-1]))
            with patch.object(self.privacy.rules, "detect", side_effect=RuntimeError("fault")):
                self.assertEqual(self.send().status_code, 503)
            self.assertEqual(len(self.sent), 1)
        self.route(2, "block")
        self.assertEqual(self.send().status_code, 422)

    def test_adaptive_preserves_user_mask_after_tool_failure(self):
        self.adaptive()
        def detect(text):
            if text == "tool":
                raise TimeoutError()
            return [Span(0, 2, True)]
        self.privacy.ner.detect = detect
        self.check(self.send(messages=[{"role": "user", "content": "王甲"},
                                       {"role": "tool", "tool_call_id": "x", "content": "tool"}]), "history_l1")
        self.assertNotIn("王甲", str(self.sent[-1]))

    def test_adaptive_uses_l2_after_semantic_failure(self):
        self.adaptive()
        self.route(3)
        self.privacy.redactor.analyze = lambda *_: ""
        self.check(self.send(), "l2")
        self.assertNotIn("demo@example.com", str(self.sent[-1]))

    def test_adaptive_semantic_timeout_keeps_user_entities(self):
        self.adaptive()
        self.route(3)
        self.privacy.ner.detect = lambda _: [Span(0, 2, True, "person")]
        release = Event()
        self.privacy.redactor.analyze = lambda *_: release.wait(2) and "- None"
        try:
            with patch("gateway.adaptive.MODEL_SECONDS", .2):
                self.check(self.send("王甲来了"), "l2")
            self.assertNotIn("王甲", str(self.sent[-1]))
        finally:
            release.set()

    def test_adaptive_timeout_isolated_from_l1(self):
        self.adaptive()
        release = Event()
        def delayed(text):
            release.wait(2)
            return [Span(0, 1, True)]
        self.privacy.ner.detect = delayed
        try:
            with patch("gateway.adaptive.MODEL_SECONDS", .15):
                self.check(self.send(), "l1")
            self.assertEqual(len(self.sent), 1)
            self.assertNotIn("demo@example.com", str(self.sent))
        finally:
            release.set()
