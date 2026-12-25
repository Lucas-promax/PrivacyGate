from unittest import TestCase

from gui.comparison import changed_sentences, sentence_pairs


class ComparisonTests(TestCase):
    def test_only_changed_sentences_are_kept(self):
        old = "不变。邮箱是 a@example.com。保持不变！\n收购项目。明天讨论。"
        new = "不变。邮箱是 [PG_abcdef012345_1]。保持不变！\n明天讨论。"
        self.assertEqual(list(sentence_pairs(old, new)), [
            ("邮箱是 a@example.com。", "邮箱是 [PG_abcdef012345_1]。"), ("收购项目。", "")])

    def test_ignore_json_formatting_and_unchanged_values(self):
        edit = dict(kind="tool_arguments", before='{"path":"file","content":"[PG_abcdef012345_1]"}',
                    after='{"content": "张三", "path": "file"}')
        self.assertEqual(list(changed_sentences(edit)), [("[PG_abcdef012345_1]", "张三")])
        edit["before"] = '{"path":"file","content":"张三"}'
        self.assertEqual(list(changed_sentences(edit)), [])
