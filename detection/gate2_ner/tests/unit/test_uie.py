"""Model selection must fail clearly for ambiguous or unavailable requests."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from detection.gate2_ner import UIEModel


class UIESelectionTest(unittest.TestCase):
    def test_unknown_model_name_fails(self):
        with self.assertRaisesRegex(ValueError, "choose base or finetuned"):
            UIEModel(model="wrong")

    def test_named_and_explicit_checkpoints_are_mutually_exclusive(self):
        with self.assertRaisesRegex(ValueError, "either a model name or a custom checkpoint"):
            UIEModel(model="base", checkpoint="custom")

    def test_missing_finetuned_weights_do_not_fall_back(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "missing"
            with patch.dict("detection.gate2_ner.uie.MODEL_CHECKPOINTS", finetuned=missing):
                with self.assertRaisesRegex(FileNotFoundError, "missing"):
                    UIEModel(model="finetuned")


if __name__ == "__main__":
    unittest.main()
