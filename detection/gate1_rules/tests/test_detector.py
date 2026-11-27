import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from detection.gate1_rules import Rule, RuleDetector, TextDocument, TextExtractor


class DetectorTests(unittest.TestCase):
    def setUp(self):
        self.detector = RuleDetector()

    def scan(self, text):
        return self.detector.detect(TextDocument("sample.yaml", text))

    def test_assignments_and_positions(self):
        text = '说明\r\n密码："虚构测试口令"\r\napi_key: abc123\npassword=x'
        findings = self.scan(text)
        self.assertEqual([text[f.start:f.end] for f in findings], ["虚构测试口令", "abc123", "x"])
        self.assertEqual([(f.line, f.column) for f in findings], [(2, 5), (3, 10), (4, 10)])
        self.assertTrue(all(f.status == "suspected" for f in findings))

    def test_formats_and_repeated_occurrences(self):
        key = "AKIA" + "A" * 16
        findings = self.scan(f"中文{key}，另一个{key}")
        self.assertEqual(len(findings), 2)
        self.assertTrue(all(f.rule_id == "aws_access_key" for f in findings))

    def test_specific_rules(self):
        cases = {
            "github_pat": "ghp_" + "b" * 36,
            "google_api_key": "AIza" + "c" * 35,
            "openai_key": "sk-proj-" + "d" * 30,
            "slack_token": "xoxb-" + "e" * 20,
            "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl",
            "authorization": "Bearer abcdef123456",
            "connection_password": "postgres://user:sample-pass@localhost/db",
        }
        for rule_id, value in cases.items():
            with self.subTest(rule=rule_id):
                self.assertIn(rule_id, [f.rule_id for f in self.scan(value)])

    def test_multiline_key_and_truncated_header(self):
        text = "前言\n-----BEGIN RSA PRIVATE KEY-----\nsynthetic\n-----END RSA PRIVATE KEY-----"
        findings = self.scan(text)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].rule_id, "private_key")
        self.assertEqual((findings[0].line, findings[0].end_line), (2, 4))
        self.assertEqual(self.scan("-----BEGIN RSA PRIVATE KEY-----")[0].status, "suspected")

    def test_placeholders_and_negative_text(self):
        for value in ("${API_KEY}", "$TOKEN", "<password>", "REDACTED", "***"):
            self.assertEqual(self.scan(f'password="{value}"'), [])
        self.assertEqual(self.scan("普通文本，打印 hello world。AKIA123，ghp_short，passwordless=true"), [])

    def test_custom_rule_and_empty_rules(self):
        detector = RuleDetector((Rule("internal", "INTERNAL", r"PROJECT-\d+"),))
        self.assertEqual(detector.detect(TextDocument("x", "PROJECT-123"))[0].rule_id, "internal")
        self.assertEqual(RuleDetector(()).detect(TextDocument("x", "password=x")), [])
        with self.assertRaises(ValueError):
            RuleDetector((Rule("x", "X", "x"), Rule("x", "X", "x")))

    def test_file_encoding_offsets_and_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.yaml"
            path.write_bytes(b'\xef\xbb\xbfpassword="abc"\r\ntoken=def')
            findings = self.detector.scan_file(path)
            self.assertEqual(findings[0].file, str(path.resolve()))
            self.assertEqual(findings[1].line, 2)
            self.assertEqual(findings[0].start, 10)
            path.write_bytes('密码="样例"'.encode("gb18030"))
            self.assertEqual(len(self.detector.scan_file(path, TextExtractor("gb18030"))), 1)
            with self.assertRaises(UnicodeError):
                self.detector.scan_file(path)
            with self.assertRaises(ValueError):
                self.detector.scan_file(path, TextExtractor(max_bytes=1))
            path.write_bytes(b"a\x00b")
            with self.assertRaises(ValueError):
                self.detector.scan_file(path)
            with self.assertRaises(ValueError):
                self.detector.scan_file(Path(directory) / "x.pdf")

    def test_cli_partial_failure_does_not_leak_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secret.txt"
            path.write_text("password=synthetic-example-value", encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "detection.gate1_rules", str(path),
                                     str(path.parent / "missing.txt")], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            report = json.loads(result.stdout)
            self.assertEqual(len(report["findings"]), 1)
            self.assertEqual(len(report["errors"]), 1)
            self.assertNotIn("synthetic-example-value", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
