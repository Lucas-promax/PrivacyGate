"""Regression coverage for structured PII and exact source offsets."""

import unittest

from detection.gate1_rules import RuleDetector, TextDocument


class PIIRulesTests(unittest.TestCase):
    def setUp(self):
        self.detector = RuleDetector()

    def spans(self, text, entity_type):
        return {
            text[finding.start:finding.end]
            for finding in self.detector.detect(TextDocument('example.txt', text))
            if finding.category == 'pii' and finding.entity_type == entity_type
        }

    def test_named_contact_edits(self):
        self.assertEqual(self.spans("请把项目负责人改为张三，其他不变", "PERSON"), {"张三"})
        self.assertEqual(self.spans("把负责人的姓名更正为“王小明”", "PERSON"), {"王小明"})
        self.assertFalse(self.spans("负责人姓名字段是必填的", "PERSON"))

    def test_phone_international_and_local_formats(self):
        examples = (
            ('我的电话号码是12200009999.帮我显示在界面上', '12200009999'),
            ('电话为：12200009999', '12200009999'),
            ('+1 (202) 555-0123', '+1 (202) 555-0123'),
            ('电话：+44 7700 900123', '+44 7700 900123'),
            ('+33 6 12 34 56 78', '+33 6 12 34 56 78'),
            ('+81 (90) 1234-5678', '+81 (90) 1234-5678'),
            ('+55 11 91234-5678', '+55 11 91234-5678'),
            ('+91-98765-43210', '+91-98765-43210'),
            ('tel: 0049 151 23456789 x42', '0049 151 23456789 x42'),
            ('phone=0412 345 678', '0412 345 678'),
            ('电话（010）55551234 转 123', '（010）55551234 转 123'),
            ('联系人138-0000-0000', '138-0000-0000'),
            ('客户(202) 555-0123', '(202) 555-0123'),
        )
        for text, expected in examples:
            with self.subTest(text=text):
                self.assertIn(expected, self.spans(text, 'PHONE'))

    def test_phone_avoids_unlabelled_generic_numbers_and_partials(self):
        for text in ('order_id=5551234567', 'build 123456789012345',
                     '电话 2026-11-27', '电话 192.168.100.20',
                     '电话 +1234567890123456', '+123456789012345 6', '138000000001'):
            with self.subTest(text=text):
                self.assertFalse(self.spans(text, 'PHONE'))

    def test_resident_id_checks_date_and_checksum(self):
        value = '11010519491231002x'
        self.assertEqual(self.spans('身份证：' + value + '。', 'ID_NUMBER'), {value})
        for invalid in ('110105194912310020', '11010519490231002X', '011010519491231002X'):
            with self.subTest(value=invalid):
                self.assertFalse(self.spans(invalid, 'ID_NUMBER'))

    def test_bank_card_context_and_bare_luhn(self):
        self.assertEqual(self.spans('付款 4111-1111-1111-1111', 'BANK_CARD'), {'4111-1111-1111-1111'})
        self.assertFalse(self.spans('订单 4111111111111112', 'BANK_CARD'))
        text = '还款卡号：4111111111111112'
        findings = [f for f in self.detector.detect(TextDocument('example', text)) if f.entity_type == 'BANK_CARD']
        self.assertEqual([(text[f.start:f.end], f.status) for f in findings], [('4111111111111112', 'suspected')])
        self.assertFalse(self.spans('4111111111111112', 'PHONE'))

    def test_email_raw_boundaries(self):
        self.assertEqual(self.spans('邮箱：demo.user+tag@example.co.uk. 备用：x@xn--bcher-kva.de', 'EMAIL'),
                         {'demo.user+tag@example.co.uk', 'x@xn--bcher-kva.de'})
        for invalid in ('a..b@example.com', 'a@example.com_bad', 'a@-example.com', 'a@example.com@other.net'):
            with self.subTest(value=invalid):
                self.assertFalse(self.spans(invalid, 'EMAIL'))

    def test_mainland_vehicle_plates(self):
        for plate in ('京A12345', '粤B·D12345', '浙A12345F', '沪A F12345'):
            with self.subTest(plate=plate):
                self.assertEqual(self.spans('车辆' + plate + '。', 'LICENSE_PLATE'), {plate})
        self.assertFalse(self.spans('粤BIO123', 'LICENSE_PLATE'))
        self.assertEqual(self.spans('车牌号：粤BIO123', 'LICENSE_PLATE'), {'粤BIO123'})
        self.assertFalse(self.spans('京A12345XYZ', 'LICENSE_PLATE'))


if __name__ == '__main__':
    unittest.main()
