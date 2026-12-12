from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from detection.repository import scan_repository


class RepositoryTests(unittest.TestCase):
    def test_files_encodings_and_exclusions(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "src").mkdir()
        for name, encoding in [("src/main.py", "utf-8-sig"), (".env", "gb18030"), ("notes", "utf-16")]:
            (root / name).write_bytes("第一行\r\n  demo@example.com".encode(encoding))
        (root / "binary").write_bytes(b"x\0demo@example.com")
        (root / "link").symlink_to(root / ".env")
        (root / ".git").mkdir()
        (root / ".git/config").write_text("private@example.com")
        report = scan_repository(root)
        self.assertEqual((report.scanned, report.affected, report.skipped), (3, 3, 3))
        self.assertEqual({row[:3] for row in report.rows},
                         {("src/main.py", 2, 3), (".env", 2, 3), ("notes", 2, 3)})
        self.assertNotIn("@example", repr(report))
        self.assertEqual(scan_repository(root / "notes").affected, 1)
        self.assertTrue(scan_repository(root, cancelled=lambda: True).cancelled)
        with self.assertRaises(ValueError):
            scan_repository(root / "link")
