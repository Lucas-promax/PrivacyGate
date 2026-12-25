import json
import os
import unittest
from dataclasses import replace
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from gateway.api import create_app
from gateway.chat import PRIVACY_INSTRUCTION
from gateway.config import Route, Settings
from gateway.privacy import PrivacyContext, Span, TOKEN


def completion(content="A reply", *, tool_arguments=None):
    message = {"role": "assistant", "content": content}
    if tool_arguments is not None:
        message["tool_calls"] = [{
            "id": "call_read",
            "type": "function",
            "function": {"name": "read_file", "arguments": tool_arguments},
        }]
    return {"id": "test_completion", "model": "provider-model", "choices": [{
        "index": 0, "finish_reason": "tool_calls" if tool_arguments is not None else "stop", "message": message,
    }]}


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.captured = []
        self.drop_placeholder = False
        self.invent_placeholder = False
        self.gate2_down = False
        self.detect_masked_label = False
        self.detector_calls = 0
        self.steps = []
        self.reply = lambda _: completion()
        route = Route(
            "https://provider.example/v1", "provider-model", api_key_env="PG_TEST_UPSTREAM",
            gate3_policies=("Remove private business plans.",), restore_pii=True,
        )
        self.patch = patch.dict(os.environ, {"PG_TEST_UPSTREAM": "upstream-token"})
        self.patch.start()
        self.addCleanup(self.patch.stop)
        routes = {
            "protected": route,
            "rules-only": replace(route, gate2=False, gate3_policies=()),
            "rules-and-ner": replace(route, gate3_policies=()),
        }
        app = create_app(Settings(routes), transport=httpx.MockTransport(self.transport), authenticated=False)
        self.client = self.enterContext(TestClient(app))

    def transport(self, request):
        body = json.loads(request.content)
        if request.url.path == "/detect":
            self.detector_calls += 1
            self.assertNotIn("authorization", request.headers)
            if self.gate2_down:
                return httpx.Response(503)
            text = body["text"]
            self.steps.append(("gate2", text))
            start = text.find("张三")
            findings = [] if start < 0 else [{"start": start, "end": start + 2}]
            label = text.find("邮箱")
            if self.detect_masked_label and label >= 0 and "@" not in text:
                findings.append({"start": label, "end": label + 2})
            return httpx.Response(200, json={"findings": findings})
        self.assertEqual(request.url.host, "provider.example")
        self.assertEqual(request.headers["authorization"], "Bearer upstream-token")
        self.captured.append(body)
        return httpx.Response(200, json=self.reply(body))

    def analyze(self, text, policies):
        self.assertIn("Exclude them from findings", policies[-1])
        self.steps.append(("analyze", text))
        if self.drop_placeholder or "cancel the unannounced contract" in text:
            return "- Remove the unannounced contract."
        return "- None"

    def rewrite(self, text, findings):
        self.steps.append(("rewrite", text))
        text = text.replace("cancel the unannounced contract", "review the current plan")
        if self.invent_placeholder:
            return text + " [PG_ORCHID]"
        return TOKEN.sub("", text) if self.drop_placeholder else text

    def post(self, messages, **options):
        redactor = self.client.app.state.gateway.privacy.redactor
        redactor.analyze = self.analyze
        redactor.rewrite = self.rewrite
        return self.client.post("/v1/chat/completions", json={
            "model": "protected", "messages": messages, **options,
        })

    def test_reasoning_is_passed_through_then_scanned_as_history(self):
        reasoning = "张三 demo@example.com"

        def reply(_):
            result = completion()
            result["choices"][0]["message"]["reasoning_content"] = reasoning
            return result

        self.reply = reply
        user = {"role": "user", "content": "hello"}
        message = self.post([user]).json()["choices"][0]["message"]
        self.assertEqual(message["reasoning_content"], reasoning)
        self.assertNotIn(("gate2", reasoning), self.steps)
        self.post([user, message, user]).raise_for_status()
        self.assertIn(("gate2", reasoning), self.steps)
        self.assertNotIn(("analyze", reasoning), self.steps)
        sent = self.captured[-1]["messages"][-2]["reasoning_content"]
        self.assertEqual(len(TOKEN.findall(sent)), 2)

    def test_long_input_skips_models_before_startup_and_keeps_l1(self):
        gateway = self.client.app.state.gateway
        with patch.object(gateway, "detectors") as runtime:
            for messages in (
                [{"role": "user", "content": "demo@example.com " + "长"*2000}],
                [{"role": "user", "content": "demo@example.com"}]*50,
                [{"role": "user", "content": "demo@example.com " + "长"*1000}]*9,
            ):
                response = self.post(messages)
                response.raise_for_status()
                self.assertEqual(response.headers["X-PrivacyGate-Fallback"], "l1")
                self.assertNotIn("demo@example.com", str(self.captured[-1]))
            runtime.ensure_gate2.assert_not_called()
            runtime.ensure_gate3.assert_not_called()
            self.assertEqual(self.steps, [])
        self.post([{"role": "user", "content": "hello"}]).raise_for_status()
        self.assertIn(("analyze", "hello"), self.steps)

    def test_privacy_instruction_is_always_added_after_detection(self):
        for first in (None, {"role": "system", "content": "Respond briefly."},
                      {"role": "developer", "content": [{"type": "text", "text": "Keep it simple."}]}):
            messages = [first] if first else []
            messages.append({"role": "user", "content": "hello"})
            self.post(messages).raise_for_status()
            sent = self.captured[-1]["messages"]
            self.assertEqual(sent[-1], messages[-1])
            self.assertEqual(len(sent), 2)
            self.assertIn(PRIVACY_INSTRUCTION, str(sent[0]["content"]))
            self.assertNotIn(PRIVACY_INSTRUCTION, str(self.steps))

    def test_file_text_restored_then_masked_again_in_history(self):
        phone = "12200009999"
        user = {"role": "user", "content": "我的电话号码是" + phone + ".帮我显示在界面上"}
        headers = {"X-PrivacyGate-File-Edits": "1"}

        def reply(body):
            token = TOKEN.search(body["messages"][-1]["content"])[0]
            args = {"path": "demo.html", "old": "contact", "new": "<p>" + token + "</p>"}
            response = completion(None, tool_arguments=json.dumps(args).replace("[", r"\u005b"))
            response["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = "replace_text"
            return response

        self.reply = reply
        def send(messages):
            return self.client.post("/v1/chat/completions", headers=headers,
                                    json={"model": "rules-only", "messages": messages})
        result = send([user]).raise_for_status()
        message = result.json()["choices"][0]["message"]
        self.assertIn(phone, message["tool_calls"][0]["function"]["arguments"])
        self.reply = lambda _: completion()
        send([user, message, {"role": "tool", "tool_call_id": "call_read", "content": "ok"}]).raise_for_status()
        self.assertNotIn(phone, str(self.captured))
        self.assertRegex(self.captured[-1]["messages"][-2]["tool_calls"][0]["function"]["arguments"], TOKEN)

    def test_file_substitution_rejects_unknown_markers_paths_and_commands(self):
        for name, args in (("write_file", {"path": "x", "content": "[PG_deadbeef0000_1]"}),
                           ("write_file", {"path": "{token}", "content": "x"}),
                           ("shell", {"command": "echo {token}"})):
            def reply(body):
                token = TOKEN.search(body["messages"][-1]["content"])[0]
                response = completion(None, tool_arguments=json.dumps(args).replace("{token}", token))
                response["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = name
                return response
            self.reply = reply
            result = self.client.post("/v1/chat/completions", headers={"X-PrivacyGate-File-Edits": "1"},
                                      json={"model": "rules-only", "messages": [
                                          {"role": "user", "content": "demo@example.com"}]})
            self.assertEqual(result.json()["error"]["code"], "unsafe_content")

    def test_tool_result_and_response_round_trip(self):
        def reply(body):
            token = TOKEN.search(body["messages"][-1]["content"])[0]
            return completion(f"Contact {token}. Additional email inbound@example.com.")

        self.reply = reply
        result = self.post([
            {"role": "user", "content": "Please load the contact record."},
            {"role": "assistant", **completion(None, tool_arguments='{"path":"contact.txt"}')["choices"][0]["message"]},
            {"role": "tool", "tool_call_id": "call_read", "content": json.dumps({
                "contact": "张三, fixture@example.com", "plan": "cancel the unannounced contract", "count": 2,
            }, ensure_ascii=False)},
        ], tool_choice="auto", thinking={"type": "disabled"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["model"], "protected")
        sent = self.captured[0]
        self.assertEqual(sent["model"], "provider-model")
        last = sent["messages"][-1]
        self.assertEqual(last["tool_call_id"], "call_read")
        content = json.loads(last["content"])
        self.assertNotIn("fixture@example.com", content["contact"])
        self.assertNotIn("张三", content["contact"])
        self.assertEqual(content["plan"], "review the current plan")
        self.assertEqual(content["count"], 2)
        reply_text = result.json()["choices"][0]["message"]["content"]
        self.assertIn("张三", reply_text)
        self.assertIn("inbound@example.com", reply_text)
        event = self.client.get("/admin/audit").json()["events"][0]
        self.assertEqual(event["request_id"], result.headers["x-request-id"])
        self.assertTrue(all(event["hits"].values()))
        self.assertNotIn("张三", json.dumps(event, ensure_ascii=False))
        first_semantic = self.steps.index(("analyze", "张三, fixture@example.com"))
        first_ner = next(index for index, (stage, value) in enumerate(self.steps)
                         if stage == "gate2" and "张三" in value)
        self.assertLess(first_semantic, first_ner)

    def test_llama_timings_are_discarded_without_dropping_tools(self):
        self.reply = lambda _: {**completion("", tool_arguments='{"path":"test.txt"}'),
                                "timings": {"prompt_n": 123}}
        response = self.post([{"role": "user", "content": "read test.txt"}]).raise_for_status().json()
        self.assertNotIn("timings", response)
        self.assertIn("tool_calls", response["choices"][0]["message"])

    def test_failed_detector_stops_before_upstream(self):
        self.gate2_down = True
        result = self.post([{"role": "user", "content": "张三"}])
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()["error"]["code"], "detector_unavailable")
        self.assertEqual(self.captured, [])

    def test_semantic_rewrite_preserves_masked_people_and_place(self):
        engine = self.client.app.state.gateway.privacy
        route = Route("http://127.0.0.1", "local", gate2=True, restore_pii=True,
                      gate3_policies=("公司未来的发展计划是隐私",))
        context = PrivacyContext(engine, route)
        text = "公司月底将派王甲和赵乙前往江苏开展内部调研，经费两千元。同时准备发布新品。"
        spans = [Span(text.index(name), text.index(name) + len(name), True)
                 for name in ("王甲", "赵乙", "江苏")]
        engine.ner.detect = lambda value: spans if value == text else []
        with patch.object(engine.redactor._client, "complete", side_effect=[
            "- 王甲和赵乙前往江苏内部调研、经费和新品发布计划",
            '{"keep":["p1"]}',
        ]) as complete:
            result = context.transform(text, "user", outgoing=True)
        request = json.loads(complete.call_args.kwargs["user"])
        self.assertEqual(request["parts"], {
            "p0": "公司月底将派", "p1": "和", "p2": "前往", "p3": "开展内部调研",
            "p4": "，经费两千元", "p5": "。同时准备发布新品。",
        })
        self.assertNotIn("[PG_", request["inferred_sensitive_information"])
        self.assertEqual(TOKEN.findall(result), list(context.tokens.values()))
        self.assertEqual(context.restore(result), "王甲和赵乙 江苏")

    def test_keep_anonymous_labels_and_leave_request_without_interview_clues(self):
        engine = self.client.app.state.gateway.privacy
        route = Route("http://127.0.0.1", "local", gate2=True, restore_pii=True,
                      gate3_policies=("隐藏我正在求职、参加面试或计划离职的信息，包括能够间接推断出这些情况的线索。",))
        context = PrivacyContext(engine, route)
        text = ("我叫张明，手机号是13800138000，目前在腾讯工作。最近偷偷投了几份简历，"
                "下周三下午收到了字节跳动的终面邀请，帮我给领导写一段请假消息。")
        engine.ner.detect = lambda value: [Span(2, 4, True, "person")] if value == text else []
        for keep in ([], ["p0", "p1"], ["p0", "p1", "p5"], ["p2", "p4"]):
            with self.subTest(keep=keep), patch.object(engine.redactor._client, "complete", side_effect=[
                "- 当前任职单位、投递简历和下周三终面邀请",
                json.dumps({"keep": keep}),
            ]) as complete:
                result = context.transform(text, "user", outgoing=True)
                request = json.loads(complete.call_args.kwargs["user"])
                self.assertEqual(request["placeholder_after"], ["p0", "p1"])
                self.assertEqual(request["parts"]["p5"], "，帮我给领导写一段请假消息。")
                self.assertNotIn("[PG_", str(request))
                self.assertEqual(TOKEN.sub("占位符", result), "我叫占位符，手机号是占位符，帮我给领导写一段请假消息。")
                self.assertEqual(context.restore(result), "我叫张明，手机号是13800138000，帮我给领导写一段请假消息。")

        for source, policies in (
            (text, route.gate3_policies + ("隐藏请假",)),
            (text.replace("请假消息", "面试请假消息"), route.gate3_policies),
        ):
            other = Route("http://127.0.0.1", "local", gate2=True, gate3_policies=policies)
            engine.ner.detect = lambda value: [Span(2, 4, True, "person")] if value == source else []
            with patch.object(engine.redactor._client, "complete", side_effect=[
                "- 面试和请假", '{"keep":["p0","p1"]}',
            ]):
                result = PrivacyContext(engine, other).transform(source, "user", outgoing=True)
                self.assertEqual(TOKEN.sub("占位符", result), "我叫占位符，手机号是占位符")

    def test_invalid_rewrite_stops_before_upstream(self):
        self.drop_placeholder = True
        result = self.post([{"role": "user", "content": "Contact 张三."}])
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()["error"]["code"], "invalid_rewrite")
        self.assertEqual(self.captured, [])

    def test_invented_placeholder_in_rewrite_stops_before_upstream(self):
        self.invent_placeholder = True
        result = self.post([{"role": "user", "content": "We will cancel the unannounced contract."}])
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()["error"]["code"], "invalid_rewrite")
        self.assertEqual(self.captured, [])

    def test_recheck_ignores_uie_label_next_to_masked_value(self):
        self.detect_masked_label = True
        result = self.post([{"role": "user", "content": "邮箱 fixture@example.com。"}])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertRegex(self.captured[0]["messages"][-1]["content"], TOKEN)

    def test_tool_call_response_preserves_arguments_or_blocks(self):
        messages = [{"role": "user", "content": "Read the record."}]
        self.reply = lambda _: completion(None, tool_arguments='{"path":"contact.txt"}')
        result = self.post(messages)
        self.assertEqual(result.status_code, 200)
        call = result.json()["choices"][0]["message"]["tool_calls"][0]
        self.assertEqual(call["id"], "call_read")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"path": "contact.txt"})
        self.reply = lambda _: completion(None, tool_arguments='{"path":"fixture@example.com"}')
        result = self.post(messages)
        self.assertEqual(result.status_code, 422)
        self.assertNotIn("fixture@example.com", result.text)

    def test_tool_cannot_write_a_damaged_placeholder(self):
        for marker in ("PG_0123456789ab_2", "[PG_UNKNOWN]"):
            self.reply = lambda _: completion(None, tool_arguments=json.dumps({"content": marker}))
            result = self.post([{"role": "user", "content": "save output"}])
            self.assertEqual(result.json()["error"]["code"], "unsafe_content")

    def test_escaped_tool_arguments_are_checked(self):
        self.reply = lambda _: completion(None, tool_arguments=json.dumps({"path": "张三.txt"}))
        result = self.post([{"role": "user", "content": "Read the record."}])
        self.assertEqual(result.status_code, 422)

    def test_placeholder_is_never_restored_inside_tool_arguments(self):
        def reply(body):
            token = TOKEN.search(body["messages"][-1]["content"])[0]
            arguments = json.dumps({"path": token}).replace("[", r"\u005b")
            return completion(None, tool_arguments=arguments)

        self.reply = reply
        result = self.post([{"role": "user", "content": "fixture@example.com"}])
        self.assertEqual(result.status_code, 422)
        self.assertNotIn("fixture@example.com", result.text)

    def test_known_value_is_masked_again_when_repeated_without_label(self):
        value = "ExampleSecret4376"
        result = self.post([
            {"role": "user", "content": f'password = "{value}"'},
            {"role": "assistant", "content": f"Stored value {value}."},
        ], model="rules-only")
        self.assertEqual(result.status_code, 200, result.text)
        history = self.captured[-1]["messages"]
        self.assertNotIn(value, history[-1]["content"])
        self.assertEqual(TOKEN.search(history[-2]["content"])[0], TOKEN.search(history[-1]["content"])[0])

    def test_credential_placeholder_is_not_restored(self):
        credential = "ExampleSecret4376"
        self.reply = lambda body: completion(TOKEN.search(body["messages"][-1]["content"])[0])
        result = self.post([{"role": "user", "content": f'password = "{credential}"'}])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotIn(credential, self.captured[0]["messages"][-1]["content"])
        self.assertNotIn(credential, result.text)

    def test_api_rejects_unsupported_payloads_before_upstream(self):
        self.assertEqual(self.client.get("/v1/models").json()["data"][0]["id"], "protected")
        result = self.post([{"role": "user", "content": "hello"}], stream=True, n=2)
        self.assertEqual(result.status_code, 400)
        result = self.post([{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}])
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.captured, [])

    def test_lower_modes_use_only_the_selected_detectors(self):
        self.gate2_down = True
        message = [{"role": "user", "content": "张三，邮箱 fixture@example.com。"}]
        result = self.post(message, model="rules-only")
        self.assertEqual(result.status_code, 200, result.text)
        sent = self.captured[-1]["messages"][-1]["content"]
        self.assertIn("张三", sent)
        self.assertNotIn("fixture@example.com", sent)
        self.assertEqual(self.detector_calls, 0)
        self.assertEqual(self.post(message, model="rules-and-ner").status_code, 503)

        self.gate2_down = False
        self.drop_placeholder = True  # If Gate 3 ran, the request would now fail.
        result = self.post(message, model="rules-and-ner")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotIn("张三", self.captured[-1]["messages"][-1]["content"])

    def test_gate3_requires_gate2(self):
        with self.assertRaisesRegex(ValueError, "Gate 3 requires Gate 2"):
            Route("https://provider.example/v1", "provider-model", gate2=False,
                  gate3_policies=("Protect internal plans.",))
