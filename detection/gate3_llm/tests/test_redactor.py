import io
import json
import re
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from detection.gate3_llm import AdversarialRedactor, OpenAIChatClient, RedactionError


def completion(text, *, finish_reason="stop"):
    response = {"choices": [{"message": {"content": text}, "finish_reason": finish_reason}]}
    return io.BytesIO(json.dumps(response).encode())


class TestAdversarialRedaction(unittest.TestCase):
    def setUp(self):
        self.client = OpenAIChatClient(base_url="http://localhost:8888/v1/", model="test-model", api_key="test-key")
        self.redactor = AdversarialRedactor(self.client)

    def test_second_round_uses_rewrite_and_fresh_findings(self):
        with patch.object(self.client._opener, "open", side_effect=[
            completion("- 张三 identifies the speaker"),
            completion('{"text":"员工在上海提交周报。"}'),
            completion("- 上海 discloses the location"),
            completion('{"text":"员工提交周报。"}'),
        ]) as send:
            result = self.redactor.redact("张三在上海提交周报。", ["Protect names", "Protect cities"], iterations=2)

        self.assertEqual(result, "员工提交周报。")
        requests = [call.args[0] for call in send.call_args_list]
        self.assertTrue(all(request.full_url == "http://localhost:8888/v1/chat/completions" for request in requests))
        self.assertTrue(all(request.get_header("Authorization") == "Bearer test-key" for request in requests))
        bodies = [json.loads(request.data) for request in requests]
        self.assertTrue(all(body["model"] == "test-model" and body["stream"] is False for body in bodies))
        self.assertEqual([body["max_tokens"] for body in bodies], [512, 2048, 512, 2048])
        self.assertEqual([json.loads(body["messages"][1]["content"]) for body in bodies], [
            {"text": "张三在上海提交周报。", "policies": ["Protect names", "Protect cities"]},
            {"text": "张三在上海提交周报。", "inferred_sensitive_information": "- 张三 identifies the speaker"},
            {"text": "员工在上海提交周报。", "policies": ["Protect names", "Protect cities"]},
            {"text": "员工在上海提交周报。", "inferred_sensitive_information": "- 上海 discloses the location"},
        ])

    def test_rewrite_keeps_repeated_adjacent_tokens_and_rejects_invalid_parts(self):
        redactor = AdversarialRedactor(self.client, placeholder_pattern=re.compile(r"\[ID\]"))
        with patch.object(self.client, "complete", return_value='{"keep":["p0"]}'):
            self.assertEqual(redactor.rewrite("请联系[ID][ID]计划", "- 计划"), "请联系[ID][ID]")
        for response in ('{"keep":["p3"]}', '{"keep":[null]}', '{"text":"edited"}'):
            with self.subTest(response=response), patch.object(self.client, "complete", return_value=response):
                with self.assertRaisesRegex(RedactionError, "invalid parts"):
                    redactor.rewrite("[ID]计划", "- 计划")

    def test_empty_rewrite_stops_iterations(self):
        with patch.object(self.client._opener, "open", side_effect=[
            completion("- Entire document is private"), completion('{"text":""}'),
        ]) as send:
            self.assertEqual(self.redactor.redact("private data", "Remove private data", iterations=2), "")
        self.assertEqual(send.call_count, 2)

    def test_skip_unchanged_returns_original_after_analysis(self):
        redactor = AdversarialRedactor(self.client, skip_unchanged=True)
        with patch.object(self.client._opener, "open", return_value=completion("- None")) as send:
            result = redactor.redact("unchanged text", "Remove private data")
        self.assertEqual(result, "unchanged text")
        self.assertEqual(send.call_count, 1)

    def test_truncated_analysis_does_not_start_rewrite(self):
        with patch.object(self.client._opener, "open", return_value=completion("sensitive", finish_reason="length")) as send:
            with self.assertRaisesRegex(RedactionError, "analysis failed.*token limit"):
                self.redactor.redact("sensitive", "Remove private data")
        self.assertEqual(send.call_count, 1)

    def test_invalid_rewrite_does_not_return_raw_model_output(self):
        with patch.object(self.client._opener, "open", side_effect=[
            completion("- The source is private"), completion("I found private data"),
        ]), self.assertRaisesRegex(RedactionError, "rewrite returned invalid JSON") as failure:
            self.redactor.redact("private data", "Remove private data")
        self.assertNotIn("private data", str(failure.exception))

    def test_http_error_does_not_expose_body(self):
        error = HTTPError("http://localhost:8888", 400, "bad request", None, io.BytesIO(b"original input"))
        with patch.object(self.client._opener, "open", side_effect=error):
            with self.assertRaisesRegex(RedactionError, "analysis failed.*HTTP 400") as failure:
                self.redactor.redact("original input", "Remove private data")
        self.assertNotIn("original input", str(failure.exception))
