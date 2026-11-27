"""逐规则合成样本、边界和结构校验回归。"""
import base64
import json
import re
import unittest

from detection.gate1_rules import RuleDetector, TextDocument, Rule
from detection.gate1_rules.catalog import ALL_RULES
from detection.gate1_rules.validators import entropy


class CatalogTests(unittest.TestCase):
    def test_every_rule_has_positive_example_with_exact_offsets(self):
        for rule in ALL_RULES:
            with self.subTest(rule=rule.id):
                self.assertTrue(rule.example)
                scanner = RuleDetector((rule,))
                text = '说明\r\n' + rule.example + '\r\n结束'
                findings = scanner.detect(TextDocument('config.txt', text))
                self.assertEqual(len(findings), 1)
                if findings:
                    f = findings[0]
                    self.assertEqual(text[f.start:f.end], rule.expected)
                    self.assertEqual(f.line, 3 if rule.id == 'yaml_secret_block' else 2)
                    self.assertEqual(f.category, rule.category)

    def test_vendor_token_boundaries(self):
        for rule in ALL_RULES:
            if rule.pattern.startswith('(?<![A-Za-z0-9_./+'):
                with self.subTest(rule=rule.id):
                    scanner = RuleDetector((rule,))
                    for text in ('X' + rule.example, rule.example + 'a' * 4096, rule.example + '='):
                        self.assertEqual(scanner.detect(TextDocument('x', text)), [])
                    self.assertEqual(len(scanner.detect(TextDocument('x', '中文' + rule.example + '，'))), 1)

    def test_code_config_syntax(self):
        values = [
            ('const password = "p@ss\\"word";', 'p@ss\\"word'),
            ("{'api_key': 'synth-key'}", 'synth-key'),
            ('db_password := `synth-key`', 'synth-key'),
            ('password => "synth-key"', 'synth-key'),
            ('password !== "synth-key"', 'synth-key'),
            ('char password[25] = "synth-key";', 'synth-key'),
            ('password = @"synth-key";', 'synth-key'),
            ('"synth-key" == my_password', 'synth-key'),
            ('password.assign("synth-key")', 'synth-key'),
            ('private_key "synth-key";', 'synth-key'),
            ('tool --password "synth-key"', 'synth-key'),
            ('<password>synth-key</password>', 'synth-key'),
            ('密码："中文测试值"', '中文测试值'),
            ('DATABASE_PASSWORD=synth-key', 'synth-key'),
            ('settings["password"] = "synth-key"', 'synth-key'),
        ]
        detector = RuleDetector(include_entropy=False)
        for text, expected in values:
            with self.subTest(text=text):
                found = detector.detect(TextDocument('config', text))
                self.assertTrue(any(text[f.start:f.end] == expected for f in found))

    def test_indirect_values_and_placeholders(self):
        detector = RuleDetector(include_entropy=False)
        for text in ('password = os.getenv("PASSWORD")', 'password = get_secret()',
                     'password = settings["key"]', 'password=${PASSWORD}',
                     'password: |', 'password = null', 'token=false', 'passwordless=true'):
            with self.subTest(text=text):
                self.assertEqual(detector.detect(TextDocument('x', text)), [])
        # 引用外形在字符串中可能是真实密码，不过滤。
        self.assertTrue(detector.detect(TextDocument('x', 'password="os.getenv(test)"')))
        self.assertTrue(RuleDetector(filter_placeholders=False).detect(TextDocument('x', 'password="REDACTED"')))

    def test_jwt_structure_and_unsigned_tokens(self):
        def enc(value):
            return base64.urlsafe_b64encode(json.dumps(value, separators=(',', ':')).encode()).decode().rstrip('=')
        for header, signature, status in [({'alg': 'HS256'}, 'c2ln', 'match'),
                                          ({'alg': 'none'}, '', 'match'),
                                          ({'alg': 'HS256'}, '', 'suspected'),
                                          ({'typ': 'JWT'}, 'c2ln', 'suspected')]:
            text = enc(header) + '.' + enc({'sub': 'sample'}) + '.' + signature
            found = [f for f in RuleDetector().detect(TextDocument('x', text)) if f.rule_id == 'jwt']
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].status, status)
            self.assertEqual(found[0].end, len(text))
        text = 'eyJbroken.broken.broken'
        self.assertEqual([f for f in RuleDetector().detect(TextDocument('x', text)) if f.rule_id == 'jwt'][0].status, 'suspected')

    def test_basic_local_structure(self):
        detector = RuleDetector()
        for value, status in [('dXNlcjpwYXNz', 'match'), ('YWJjZA==', 'suspected')]:
            found = [f for f in detector.detect(TextDocument('x', 'Basic ' + value)) if f.rule_id == 'basic_authorization']
            self.assertEqual(found[0].status, status)

    def test_all_private_key_labels_and_mismatched_end(self):
        for label in ('RSA PRIVATE KEY', 'EC PRIVATE KEY', 'DSA PRIVATE KEY', 'OPENSSH PRIVATE KEY',
                      'PRIVATE KEY', 'ENCRYPTED PRIVATE KEY', 'PGP PRIVATE KEY BLOCK', 'SSH2 ENCRYPTED PRIVATE KEY'):
            with self.subTest(label=label):
                text = f'-----BEGIN {label}-----\nYWJj\n-----END {label}-----'
                found = RuleDetector().detect(TextDocument('x', text))
                keys = [f for f in found if f.rule_id == 'private_key']
                self.assertEqual(len(keys), 1)
                self.assertEqual(keys[0].status, 'match')
                self.assertEqual(keys[0].end, len(text))
        text = '-----BEGIN RSA PRIVATE KEY-----\n-----END EC PRIVATE KEY-----'
        self.assertEqual(RuleDetector().detect(TextDocument('x', text))[0].status, 'suspected')

    def test_nested_and_multiple_private_key_headers(self):
        text = '-----BEGIN RSA PRIVATE KEY-----\n-----BEGIN EC PRIVATE KEY-----\nYWJj\n-----END EC PRIVATE KEY-----'
        keys = [f for f in RuleDetector().detect(TextDocument('x', text)) if f.rule_id == 'private_key']
        self.assertEqual([f.status for f in keys], ['suspected', 'match'])
        text = 'PuTTY-User-Key-File-3: ssh-ed25519\nPrivate-Lines: 1\nYWJj\nPrivate-MAC: abcdef'
        key = [f for f in RuleDetector().detect(TextDocument('x', text)) if f.rule_id == 'putty_private_key'][0]
        self.assertEqual(key.end, len(text))

    def test_entropy_and_network_options(self):
        self.assertEqual(entropy('aaaa'), 0)
        detector = RuleDetector(include_network=True)
        for value in ('10.1.2.3', '127.0.0.1', '192.168.1.1', '172.16.0.1', '169.254.1.2', '999.1.2.3', '01.2.3.4', '224.0.0.1'):
            self.assertFalse(any(f.rule_id == 'public_ipv4' for f in detector.detect(TextDocument('x', value))))
        self.assertFalse(RuleDetector().detect(TextDocument('x', '8.8.8.8')))
        self.assertTrue(detector.detect(TextDocument('x', '8.8.8.8')))
        for rule in ALL_RULES:
            if rule.id.endswith('_entropy'):
                self.assertFalse(RuleDetector(include_entropy=False).detect(TextDocument('x', rule.example)))
        self.assertFalse(RuleDetector().detect(TextDocument('x', '"' + 'a' * 64 + '"')))

    def test_invalid_rules_fail_at_construction(self):
        for rule in (Rule('x', 'X', 'x', group='missing'), Rule('x', 'X', 'x', confidence=2),
                     Rule('x', 'X', 'x', validator='unknown'), Rule('x', 'X', 'x', status='valid')):
            with self.assertRaises(ValueError):
                RuleDetector((rule,))


if __name__ == '__main__':
    unittest.main()
