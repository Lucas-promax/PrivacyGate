import os
from pathlib import Path

# Expand an absolute cache path in pytest.ini; avoids pytest 9.2's '..' path issue.
os.environ["MINIAGENT_TEST_CACHE"] = str(Path(__file__).resolve().parent.parent / ".cache" / "pytest" / "miniagent")
