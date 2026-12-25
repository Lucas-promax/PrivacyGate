"""Headless desktop smoke test with actual loopback HTTP and deterministic model responses."""
from argparse import Namespace
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import httpx
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt, QPoint
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton
import uvicorn

from gateway.api import create_app
from gui.app import MainWindow
from gui.dialogs import AuthDialog, PasswordDialog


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
        stream_requests = []

        def upstream(request):
            body = json.loads(request.content)
            if body.get("stream"):
                stream_requests.append(body)
                if body["messages"][-1]["role"] == "tool":
                    delta = {"content": "已创建 **demo.txt**"}
                    reason = "stop"
                else:
                    delta = {"tool_calls": [{"id": "call1", "index": 0, "type": "function",
                        "function": {"name": "write_file", "arguments": json.dumps({"path": "demo.txt", "content": "ok"})}}]}
                    reason = "tool_calls"
                data = {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
                return httpx.Response(200, text="data: "+json.dumps(data)+"\n\ndata: [DONE]\n\n")
            sent.append(body["messages"][-1]["content"])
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
        from MiniAgent.miniagent import config, sessions, gui
        for module in (config, sessions, gui):
            self.enterContext(patch.object(module, "DATA_ROOT", root/"miniagent"))
        console = MainWindow(Namespace(port=port, connect_only=True))
        console.show()
        self.addCleanup(console.close)
        self.wait(lambda: console.gateway.state == "attached")
        self.assertTrue(console.nav["admin"].isHidden())
        console.overview.recheck.click()
        self.assertFalse(console.overview.recheck.isEnabled())
        self.wait(console.overview.recheck.isEnabled)
        self.assertIn("资源检查完成", console.banner.text())
        console.navigate("agent")
        self.assertTrue(console.side_scroll.isHidden())
        self.assertTrue(console.workbench.agent.panel.isVisible())
        combo = console.workbench.agent.panel.model
        combo.showPopup()
        self.assertIs(combo.view().window(), console)
        console.workbench.agent.back()
        console.stack.finish_motion()
        self.assertFalse(combo.view().isVisible())
        self.assertFalse(console.side_scroll.isHidden())
        auth = AuthDialog(console)
        auth.show()
        for row in (1, 0):
            QTest.mouseClick(auth.mode, Qt.LeftButton, pos=QPoint(6, auth.mode.height()//2))
            view = auth.mode.view()
            self.assertTrue(view.isVisible())
            self.assertIs(view.window(), auth)
            QTest.mouseClick(view.viewport(), Qt.LeftButton,
                             pos=view.visualRect(view.model().index(row, 0)).center())
            self.assertFalse(view.isVisible())
            self.assertEqual(auth.mode.currentIndex(), row)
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
        client.put("/account/routes/demo", json={"base_url": "https://ckffai.com/v1", "model": "gpt-6.2-sol",
                                                 "api_key": "fixture"}).raise_for_status()
        console.nav["account"].click()
        account = console.account
        self.wait(account.save_gate3.isEnabled)
        profile_path = "/admin/profiles/" + console.identity["profile_id"]
        for choice in account.detector_boxes.values():
            self.assertEqual(choice.currentIndex(), 0)
            self.assertFalse(choice.model().item(1).isEnabled())
            self.assertTrue(choice.model().item(2).isEnabled())
            choice.setCurrentIndex(2)
        account.save_gate3.click()
        self.wait(account.save_gate3.isEnabled)
        self.assertEqual(client.get(profile_path).json()["detector_models"],
                         {"gate2": "gpt-6.2-sol", "gate3": "gpt-6.2-sol"})
        for choice in account.detector_boxes.values():
            choice.setCurrentIndex(0)
        account.save_gate3.click()
        self.wait(account.save_gate3.isEnabled)
        self.assertEqual(client.get(profile_path).json()["detector_models"], {})
        client.delete("/account/routes/demo").raise_for_status()
        account.gate3_failure.setCurrentIndex(account.gate3_failure.findData("continue"))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            account.save_gate3.click()
        self.assertEqual(account.gate3_failure.currentData(), "manual")
        dialog = PasswordDialog(console)
        dialog.show()
        dialog.current.setText(user["password"])
        dialog.new.setText("new-password")
        dialog.confirm.setText("new-password")
        dialog.save.click()
        self.wait(lambda: not dialog.isVisible())
        self.assertEqual(client.post("/auth/login", json=user).status_code, 401)

        def click_account(title):
            next(b for b in console.account.view.findChildren(QPushButton) if b.text() == title).click()

        for title in ("导出数据", "加密备份"):
            path = root / f"{title}.json"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                click_account(title)
                self.wait(path.exists)
                self.assertIn("format", json.loads(path.read_text()))
        client.delete("/account/routes/local").raise_for_status()
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            click_account("导入 / 恢复")
            self.wait(lambda: "已导入" in console.banner.text())
        self.assertEqual(client.get("/account/routes").json()["active_route"], "local")

        console.nav["preview"].click()
        preview = console.preview
        preview.source.setPlainText("demo@example.com")
        preview.run_send.click()
        self.wait(preview.export_button.isEnabled)
        path = root / "preview.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            preview.export_button.click()
        self.assertIn("[PG_", json.loads(path.read_text())["forwarded"])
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
                dialog.skip.click()
                self.assertTrue(dialog.send.isVisible())
                self.assertTrue(dialog.cancel.isDefault())
                dialog.cancel.click()
                self.assertFalse(sent)
                self.assertTrue(dialog.edit.isDefault())
                dialog.skip.click()
                dialog.send.click()
            self.wait(lambda: not worker.is_alive() and console.review_dialog is None)
        self.assertEqual(responses[0].json()["error"]["code"], "review_edit_requested")
        self.assertIn("demo@example.com", responses[1].text)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("demo@example.com", sent[0])
        console.nav["debug"].click()
        debug = console.debug_page
        self.wait(lambda: len(debug.events) == 2)
        key = responses[1].headers["x-request-id"]
        debug.audit.selectRow(next(i for i, row in enumerate(debug.events) if row["request_id"] == key))
        self.wait(debug.export_button.isEnabled)
        self.assertIs(debug.trace_tabs.currentWidget(), debug.comparison)
        summary = debug.comparison.toPlainText()
        self.assertIn("出站脱敏", summary)
        self.assertIn("回复回填", summary)
        self.assertEqual(summary.count("demo@example.com"), 2)
        self.assertNotIn("model", summary)
        path = root / "result.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            debug.export_button.click()
            self.wait(path.exists)
        self.assertEqual(json.loads(path.read_text())["result"], responses[1].json())
        client.put("/account/routes/local", json={"level": 1}).raise_for_status()
        console.navigate("agent")
        host = console.workbench.agent
        agent = host.panel
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(root)):
            agent.new()
        from PySide6.QtWidgets import QInputDialog
        with patch.object(QInputDialog, "exec", return_value=1):
            host.connect()
            self.wait(lambda: "PrivacyGate · local" in agent.settings["models"])
        entry = config.load_settings()["models"]["PrivacyGate · local"]
        self.assertTrue(entry["api_key"].startswith("pgh_"))
        self.assertEqual(entry["base_url"], console.gateway.endpoint)
        host.detach()
        self.assertTrue(host.popup.isVisible())
        QTest.mouseClick(agent.model, Qt.LeftButton)
        self.assertIs(agent.model.view().window(), host.popup)
        host.popup.close()
        self.assertFalse(agent.model.view().isVisible())
        console.navigate("agent")
        agent.text.setPlainText("/model PrivacyGate · local")
        agent.start()
        self.assertIsNone(agent.process)
        self.assertEqual(agent.sessions[agent.key]["messages"], [])
        client.put("/account/routes/local", json={"level": 3, "policies": ["Hide plans"]}).raise_for_status()
        draft = "plan rejected@example.com"
        agent.text.setPlainText(draft)
        agent.start()
        self.wait(lambda: console.review_dialog is not None)
        console.review_dialog.edit.click()
        self.wait(lambda: agent.process is None)
        self.assertEqual(agent.text.toPlainText(), draft)
        self.assertFalse(agent.store.load(agent.key)["messages"])
        self.assertFalse(stream_requests)
        client.put("/account/routes/local", json={"level": 1}).raise_for_status()
        agent.text.setPlainText("创建 demo.txt")
        agent.start()
        self.wait(lambda: agent.approval is not None or agent.process is None, 20)
        self.assertIsNotNone(agent.approval, agent.status.text())
        self.assertFalse((root/"demo.txt").exists())
        agent.approval.accept()
        self.wait(lambda: agent.process is None)
        self.assertEqual((root/"demo.txt").read_text(), "ok")
        self.assertIn("已创建", agent.chat.toPlainText())
        self.assertNotIn("rejected@example.com", json.dumps(stream_requests))
        self.assertNotIn("draft", agent.store.load(agent.key))
        self.assertFalse(client.get("/account/history/chat").json()["items"])
        self.assertEqual(sessions.SessionStore().load(agent.key)["messages"][-1]["content"], "已创建 **demo.txt**")
        self.assertEqual(agent.store.load(agent.key)["model"], "PrivacyGate · local")
        console.navigate("monitor")
        self.wait(lambda: "上游" in console.workbench.load.text())
        console.navigate("history")
        history = console.workbench.history
        self.wait(lambda: history.grid.rowCount() >= 4)
        history.grid.selectRow(0)
        self.wait(lambda: history.record)
        key = history.record["id"]
        history.filter()
        self.assertEqual(history.record["id"], key)
        self.assertEqual(list(console.nav)[:3], ["overview", "routes", "semantic"])
        self.assertNotIn("demo", console.nav)
        board = history.dashboard
        self.assertIs(history.tabs.currentWidget(), board.view)
        self.assertEqual(board.record["id"], key)
        board.nodes[2].click()
        self.assertEqual(board.index, 2)
        board.live()
        self.assertTrue(board.follow)
        self.assertFalse({"回放", "对照差异", "切换全屏"} &
                         {item.text() for item in history.view.findChildren(QPushButton)})
        console.navigate("logs")
        self.wait(lambda: "gateway" in console.workbench.lines.toPlainText())
        console.close()
        self.wait(lambda: console.close_ready)
