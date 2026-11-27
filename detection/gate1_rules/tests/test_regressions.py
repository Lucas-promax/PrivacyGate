import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from detection.gate1_rules import ALL_RULES, RuleDetector, TextDocument


class RegressionTests(unittest.TestCase):
    def test_generic_entity_classification(self):
        for key, expected in [('password', 'PASSWORD'), ('api_key', 'API_KEY'),
                              ('auth_token', 'TOKEN'), ('client_secret', 'SECRET'),
                              ('private_key', 'PRIVATE_KEY_CANDIDATE')]:
            found = RuleDetector(include_entropy=False).detect(TextDocument('x', key + '=synthetic'))
            self.assertEqual(found[0].entity_type, expected)

    def test_aws_historical_prefixes_and_lengths(self):
        detector = RuleDetector(include_entropy=False)
        for prefix in ('AKIA', 'ASIA', 'ABIA', 'ACCA', 'A3TA'):
            for n, expected in ((15, False), (16, True), (17, False)):
                found = detector.detect(TextDocument('x', prefix + 'A' * n))
                self.assertEqual(any(f.rule_id == 'aws_access_key' for f in found), expected)

    def test_camel_case_fields(self):
        for key in ('myPassword', 'clientSecret', 'myApiKey', 'authToken', 'password_secure'):
            text = f'{key}="sample-value"'
            self.assertTrue(RuleDetector().detect(TextDocument('x', text)), key)

    def test_yaml_block_ranges_and_empty_block(self):
        text = 'config:\r\n  password: |\r\n    first\r\n    second\r\n  public: value\r\n'
        found = [f for f in RuleDetector().detect(TextDocument('x', text)) if f.rule_id == 'yaml_secret_block']
        self.assertEqual(len(found), 1)
        f = found[0]
        self.assertEqual(text[f.start:f.end], 'first\r\n    second')
        self.assertEqual((f.line, f.column, f.end_line, f.end_column), (3, 5, 4, 11))
        self.assertFalse(RuleDetector().detect(TextDocument('x', 'password: |\npublic: value')))

    def test_two_segment_jwt_is_suspected(self):
        text = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0'
        found = [f for f in RuleDetector().detect(TextDocument('x', text)) if f.rule_id == 'jwt']
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].status, 'suspected')
        self.assertEqual(found[0].end, len(text))

    def test_weak_literal_url_password_not_silently_filtered(self):
        found = RuleDetector().detect(TextDocument('x', 'https://user:password@example.invalid'))
        self.assertEqual(found[0].rule_id, 'connection_password')

    def test_bounded_npmrc_and_provider_context(self):
        for text, id in [('//registry.npmjs.org/:_authToken=npm_sampleunknown', 'npmrc_auth_candidate'),
                         ('sl_pass="' + 'a' * 64 + '"', 'softlayer_key'),
                         ('?sig=' + 'ab' * 20 + '&sv=1', 'azure_sas_signature')]:
            self.assertTrue(any(f.rule_id == id for f in RuleDetector().detect(TextDocument('x', text))))
        self.assertFalse(any(f.rule_id == 'azure_sas_signature' for f in RuleDetector().detect(TextDocument('x', 'sig=' + 'ab' * 20))))

    def test_private_key_empty_and_large_number_of_headers(self):
        text = '-----BEGIN PRIVATE KEY-----\n-----END PRIVATE KEY-----'
        self.assertEqual(RuleDetector().detect(TextDocument('x', text))[0].status, 'suspected')
        text = '-----BEGIN RSA PRIVATE KEY-----\n' * 500
        found = RuleDetector().detect(TextDocument('x', text))
        self.assertEqual(len(found), 500)
        self.assertTrue(all(f.status == 'suspected' for f in found))

    def test_cli_inventory_selection_and_unknown_rule(self):
        command = [sys.executable, '-m', 'detection.gate1_rules']
        result = subprocess.run(command + ['--list-rules'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        inventory = json.loads(result.stdout)
        self.assertEqual({r['rule_id'] for r in inventory}, {r.id for r in ALL_RULES})
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'test.env'
            path.write_text('password=synthetic\n8.8.8.8', encoding='utf-8')
            result = subprocess.run(command + ['--rule', 'public_ipv4', str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0)
            self.assertEqual([r['rule_id'] for r in json.loads(result.stdout)['findings']], ['public_ipv4'])
            result = subprocess.run(command + ['--rule', 'missing_rule', str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)


if __name__ == '__main__':
    unittest.main()
