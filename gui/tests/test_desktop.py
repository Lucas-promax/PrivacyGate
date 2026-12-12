"""Headless desktop smoke test with actual loopback HTTP and deterministic model responses."""
from argparse import Namespace
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import httpx
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
import uvicorn

from gateway.api import create_app
from gui.app import MainWindow
from gui.dialogs import AuthDialog


class DesktopTest(unittest.TestCase):
    def wait(self, condition, seconds=10):
        until = monotonic() + seconds
        while not condition():
            self.qt.processEvents()
            if monotonic() >= until:
                self.fail("desktop event timed out")
            sleep(.01)

    def test_console(self):
        self.qt = QApplication.instance() or QApplication([])
        self.qt.setQuitOnLastWindowClosed(False)
        root = Path(self.enterContext(TemporaryDirectory()))
        sent = []

        def upstream(request):
            import json
            sent.append(json.loads(request.content)["messages"][-1]["content"])
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": sent[-1]}}]})

        app = create_app(data_dir=root / "data", transport=httpx.MockTransport(upstream))
        listener = self.enterContext(socket.socket())
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 4)
        self.addCleanup(setattr, server, "should_exit", True)
        self.wait(lambda: server.started)
        console = MainWindow(Namespace(port=port, connect_only=True))
        console.show()
        self.addCleanup(console.close)
        self.wait(lambda: console.gateway.state == "attached")
        self.assertTrue(console.nav["admin"].isHidden())
        auth = AuthDialog(console)
        auth.show()
        auth.username.setText("admin")
        auth.password.setText("admin")
        auth.submit.click()
        self.wait(lambda: auth.initial is not None)
        auth.password.setText("test-new-password")
        auth.confirm.setText("test-new-password")
        auth.submit.click()
        self.wait(lambda: console.can_manage)
        self.assertFalse(console.nav["admin"].isHidden())
        client = self.enterContext(httpx.Client(base_url=console.gateway.origin, trust_env=False))
        user = {"username": "member", "password": "fixture-test"}
        client.post("/auth/register", json=user).raise_for_status()
        console.nav["admin"].click()
        self.wait(lambda: len(console.admin.members) == 2)
        console.admin.grid.selectRow(1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            console.admin.toggle.click()
            self.wait(lambda: console.admin.members[1]["disabled"])
            console.admin.grid.selectRow(1)
            console.admin.toggle.click()
            self.wait(lambda: not console.admin.members[1]["disabled"])
        console.sign_out()
        self.wait(lambda: console.identity is None)
        console.authenticate("member", "fixture-test", False, lambda error: None)
        self.wait(lambda: console.can_manage)
        self.assertTrue(console.nav["admin"].isHidden())
        self.assertFalse(console.admin.members)
        console.nav["scan"].click()
        (root / "notes.txt").write_text("hello\ndemo@example.com")
        console.scanner.path.setText(str(root / "notes.txt"))
        console.scanner.action.click()
        self.wait(lambda: console.scanner.job is None)
        self.assertEqual(console.scanner.hits.item(0, 1).text(), "2")

        client.headers["Authorization"] = "Bearer " + console.identity["token"]
        client.put("/account/routes/local", json={"base_url": "http://127.0.0.1:9000/v1", "model": "test",
                                                  "level": 3, "policies": ["Hide plans"]}).raise_for_status()
        token = client.post("/account/tokens", json={"label": "test"}).raise_for_status().json()["token"]
        engine = app.state.gateway.privacy
        engine.ner.detect = lambda _: []
        engine.redactor.analyze = lambda *_: "- plan"
        engine.redactor.rewrite = lambda text, _: text
        console.review_timer.setInterval(150)
        responses = []

        def complete():
            responses.append(client.post("/v1/chat/completions", headers={"Authorization": "Bearer " + token},
                                         json={"model": "default", "messages": [
                                             {"role": "user", "content": "plan demo@example.com"}]}, timeout=15))

        for index in range(2):
            worker = Thread(target=complete, daemon=True)
            worker.start()
            self.wait(lambda: console.review_dialog is not None)
            dialog = console.review_dialog
            self.assertFalse(sent)
            if not index:
                dialog.close()
            else:
                send = next(b for b in dialog.findChildren(QPushButton) if "跳过" in b.text())
                with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                    send.click()
                self.assertTrue(dialog.isEnabled())
                self.assertFalse(sent)
                with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                    send.click()
            self.wait(lambda: not worker.is_alive() and console.review_dialog is None)
        self.assertEqual(responses[0].json()["error"]["code"], "review_edit_requested")
        self.assertIn("demo@example.com", responses[1].text)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("demo@example.com", sent[0])
        console.close()
        self.wait(lambda: console.close_ready)
