import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gateway.resources import check_resources
from gui.files import read_data, write_data


class FileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "中文 备份.json"
        self.data = {"format": "privacygate-export-v1", "text": "测试"}

    def test_round_trip_and_atomic_failure(self):
        write_data(self.path, self.data)
        self.assertEqual(read_data(self.path), self.data)
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        with patch("os.fsync", side_effect=OSError("full")), self.assertRaises(OSError):
            write_data(self.path, {"text": "new"})
        self.assertEqual(read_data(self.path), self.data)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_bad_files_and_links(self):
        with self.assertRaises(OSError):
            write_data(self.root / "missing" / "test.json", self.data)
        for data in (b"not JSON", b'{"a":1,"a":2}', b"\xff", b'{"format": "other"}'):
            self.path.write_bytes(data)
            with self.assertRaises(ValueError):
                read_data(self.path)
        link = self.root / "link"
        link.symlink_to(self.path)
        for target in (link, self.root):
            with self.assertRaises(ValueError):
                write_data(target, self.data)

    def test_missing_resources_and_empty_files(self):
        file = self.root / "models/uie-m-base/model_state.pdparams"
        file.parent.mkdir(parents=True)
        file.touch()
        with patch.dict(os.environ, {"LLAMA_SERVER": ""}):
            report = "\n".join(check_resources(self.root))
            self.assertIn("空文件", report)
            self.assertIn("llama-server", report)
            self.assertIn("RedacBench", report)
            self.assertNotIn("L2", "\n".join(check_resources(self.root, local_models=False)))
