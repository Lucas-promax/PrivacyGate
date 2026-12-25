from unittest import TestCase
from unittest.mock import patch

from gateway.debug import CAPTURE_SECONDS, MAX_TRACES, DebugTraces, Trace
from gateway.errors import GatewayError


class CaptureTests(TestCase):
    def test_rolling_retention_and_clear_during_capture(self):
        debug = DebugTraces()

        def save(key, generation):
            debug.save("alice", key, generation, Trace(), action="completed", hits={},
                       mapping_mode=None, session_id=None)

        with patch("gateway.debug.monotonic") as clock:
            clock.return_value = 0
            generation = debug.begin("alice")
            save("first", generation)
            clock.return_value = CAPTURE_SECONDS - 1
            save("second", generation)
            clock.return_value = CAPTURE_SECONDS + 1
            with self.assertRaises(GatewayError):
                debug.get("alice", "first")
            self.assertEqual(debug.get("alice", "second")["action"], "completed")
            self.assertTrue(debug.settings("alice", False)["enabled"])
            save("late", generation)
            with self.assertRaises(GatewayError):
                debug.get("alice", "late")
            for key in range(MAX_TRACES + 1):
                save(key, debug.begin("alice"))
            with self.assertRaises(GatewayError):
                debug.get("alice", 0)
            self.assertEqual(debug.get("alice", MAX_TRACES)["action"], "completed")

    def test_long_outbound_does_not_hide_inbound_restore(self):
        trace = Trace()
        trace.change("a"*30000 + "张三", "a"*30000 + "[PG_abcdef123456_1]", "user", True)
        trace.change("[PG_abcdef123456_1]", "张三", "assistant", False)
        self.assertTrue(trace.incomplete)
        self.assertIn("张三", trace.changes[0]["before"])
        self.assertEqual(trace.changes[1]["after"], "张三")
