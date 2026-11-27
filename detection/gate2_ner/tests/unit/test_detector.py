import unittest

from detection.gate2_ner import Candidate, Finding, NERDetector


class FakeModel:
    def predict(self, texts):
        results = []
        for text in texts:
            start = text.find("张三")
            results.append([
                Candidate("姓名", start, start + 2, "张三", 0.9),
                Candidate("姓名", start, start + 2, "张三", 0.3),
            ] if start >= 0 else [])
        return results


class DetectorTest(unittest.TestCase):
    def test_batch_order_offsets_and_empty_input(self):
        detector = NERDetector(FakeModel())
        self.assertEqual(
            detector.detect_batch(["", "😀张三", "无姓名", " \t"]),
            [[], [Finding("person", 1, 3, 0.9)], [], []],
        )

    def test_entity_at_window_boundary_and_overlap_deduplication(self):
        detector = NERDetector(FakeModel())
        for start in (300, 383):
            with self.subTest(start=start):
                text = "甲" * start + "张三" + "乙" * (500 - start)
                self.assertEqual(detector.detect(text), [Finding("person", start, start + 2, 0.9)])

    def test_inconsistent_candidate_offsets_fail(self):
        class BadModel:
            def predict(self, texts):
                return [[Candidate("姓名", 0, 2, "李四", 0.9)]]

        with self.assertRaisesRegex(ValueError, "offsets"):
            NERDetector(BadModel()).detect("张三")

    def test_missing_model_result_fails(self):
        class BadModel:
            def predict(self, texts):
                return []

        with self.assertRaisesRegex(ValueError, "result count"):
            NERDetector(BadModel()).detect("张三")

    def test_custom_prompt_is_sent_to_model_and_yields_custom_type(self):
        class CustomModel:
            def predict(self, texts, *, prompts=None):
                return [[Candidate("项目代号", 0, 2, text[:2], 0.9)]
                        if prompts and "姓名" in prompts and "项目代号" in prompts else []
                        for text in texts]

        detector = NERDetector(CustomModel())
        self.assertEqual(
            detector.detect("晨星", extra_prompt_types={"项目代号": "project_codename"}),
            [Finding("project_codename", 0, 2, 0.9)],
        )
        self.assertEqual(detector.detect("晨星"), [])

    def test_rejects_empty_custom_prompt_or_type(self):
        detector = NERDetector(FakeModel())
        for mapping in ({" ": "custom"}, {"项目代号": ""}):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                detector.detect("晨星", extra_prompt_types=mapping)


if __name__ == "__main__":
    unittest.main()
