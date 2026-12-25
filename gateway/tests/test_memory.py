from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gateway.detectors import DetectorRuntime
from gateway.errors import GatewayError
from gateway.memory import MIB, headroom


class MemoryTests(TestCase):
    def test_reserve_accounts_for_parent_cgroup_and_ignores_swap(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "self").mkdir()
        (root / "self/cgroup").write_text("0::/group/subgroup\n")
        (root / "meminfo").write_text("MemTotal: 16777216 kB\nMemAvailable: 8388608 kB\nSwapFree: 99999999 kB\n")
        group = root / "group"
        group.mkdir()
        self.assertEqual(headroom(root, root), 6144*MIB)
        (group / "memory.max").write_text(str(3072*MIB))
        (group / "memory.current").write_text(str(2800*MIB))
        self.assertLess(headroom(root, root), 0)

    def test_low_memory_prevents_start_and_retirement_cools_down(self):
        runtime = DetectorRuntime(Mock(), Mock())
        self.addCleanup(runtime.close)
        with patch.object(runtime, "_probe", return_value=None), patch("gateway.detectors.headroom", return_value=0), \
                patch("gateway.detectors.subprocess.Popen") as start:
            with self.assertRaises(GatewayError):
                runtime._ensure("gate2", "local", ["worker"])
            start.assert_not_called()
        worker = Mock()
        worker.poll.return_value = None
        runtime.processes["gate2"] = worker
        self.assertTrue(runtime.retire("gate2"))
        worker.terminate.assert_called_once()
        worker.poll.return_value = -15
        with patch.object(runtime, "_probe") as probe, self.assertRaises(GatewayError):
            runtime._ensure("gate2", "local", ["worker"])
        probe.assert_not_called()

    def test_uie_rejects_oversized_and_low_memory_work_before_inference(self):
        from fastapi.testclient import TestClient
        from gateway.uie_worker import create_worker

        worker = create_worker("cpu", "base")
        worker.state.detector = Mock()
        worker.state.detector.detect.return_value = []
        # Skip the Paddle lifespan. Exercise the real HTTP handler with a fake model.
        client = TestClient(worker)
        self.addCleanup(client.close)
        self.assertEqual(client.post("/detect", json={"text": "长"*1537}).status_code, 413)
        with patch("gateway.memory.headroom", return_value=0):
            self.assertEqual(client.post("/detect", json={"text": "short"}).status_code, 503)
        worker.state.detector.detect.assert_not_called()
        with patch("gateway.memory.headroom", return_value=1024*MIB):
            self.assertEqual(client.post("/detect", json={"text": "ok"}).status_code, 200)
        worker.state.detector.detect.assert_called_once_with("ok")
