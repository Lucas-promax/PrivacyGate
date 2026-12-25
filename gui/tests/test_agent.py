"""Standalone desktop interaction, no gateway or model process required."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from MiniAgent.miniagent import config, gui, sessions


class AgentDesktopTest(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for module in (config, gui, sessions):
            self.enterContext(patch.object(module, "DATA_ROOT", self.root))
        config.save_settings({"default_model": "local", "models": {
            name: {"model": name, "base_url": "http://127.0.0.1:9000/v1"} for name in ("local", "other")}})
        self.widget = gui.MiniAgent()
        self.widget.resize(1120, 750)
        self.widget.show()
        self.addCleanup(self.widget.close)
        self.widget.enter()
        self.widget.create(str(self.root))

    def test_commands_and_drafts(self):
        w = self.widget
        before = w.key
        w.text.setPlainText("/model other")
        QTest.keyClick(w.text, Qt.Key_Return)
        self.assertEqual(sessions.SessionStore().load(before)["model"], "other")
        self.assertEqual(config.load_settings()["default_model"], "local")
        w.text.setPlainText("/model")
        QTest.keyClick(w.text, Qt.Key_Return)
        self.assertTrue(w.model.view().isVisible())
        w.model.hidePopup()
        self.assertIsNone(w.process)
        self.assertFalse(w.sessions[before]["messages"])
        w.text.setPlainText("first")
        QTest.keyClick(w.text, Qt.Key_Return, Qt.ShiftModifier)
        draft = w.text.toPlainText()
        self.assertIn("\n", draft)
        w.new()
        w.choose("local")
        w.switch(before)
        self.assertEqual(w.text.toPlainText(), draft)
        self.assertEqual(w.model.currentData(), "other")
        self.assertIsNone(w.process)

    def test_hide_and_restore_chat(self):
        w = self.widget
        first = w.key
        w.sessions[first]["title"] = "隐藏测试"
        w.sessions[first]["messages"] = [{"role": "user", "content": "保留消息"}]
        w.save()
        w.text.setPlainText("未发送的草稿")
        w.approved.add(first)
        original = w.store.path(first).read_bytes()
        w.remove_chat.click()
        self.assertIsNone(w.key)
        self.assertFalse(w.remove_chat.isEnabled())
        self.assertNotIn(first, w.approved)
        w.enter()
        w.search.setText("保留消息")
        self.assertEqual(w.threads.count(), 0)
        self.assertEqual(w.store.path(first).read_bytes(), original)
        with patch.object(gui.QInputDialog, "getItem", side_effect=lambda *args: (args[3][0], True)):
            w.hidden_chats.click()
        self.assertEqual(w.key, first)
        self.assertEqual(w.text.toPlainText(), "未发送的草稿")
        self.assertIn("保留消息", w.chat.toPlainText())
        self.assertEqual(w.permission.currentIndex(), 0)
        w.new()
        current = w.key
        w.text.setPlainText("另一条草稿")
        w.delete(first)
        self.assertEqual(w.key, current)
        self.assertEqual(w.text.toPlainText(), "另一条草稿")
        self.assertNotIn(first, w.sessions)

    def test_tui_reopen_and_search(self):
        store = sessions.SessionStore()
        saved = store.create(self.root / "project", "local")
        saved["title"] = "TUI session"
        saved["messages"] = [{"role":"user", "content":"find me"},
                             {"role":"assistant", "content":"```python\nprint(42)\n```"}]
        store.save(saved)
        w = self.widget
        w.enter()
        w.search.setText("find me")
        w.first_result()
        self.assertEqual(w.key, saved["id"])
        self.assertIn("print(42)", w.chat.toPlainText())
        self.assertTrue(any(b.text() == "复制代码" for b in w.chat.findChildren(QPushButton)))
        w.search.clear()
        w.fold(saved["workspace"])
        self.assertIn(saved["workspace"], w.collapsed)
        w.theme()
        self.app.processEvents()

    def test_tab_and_single_click_selection(self):
        from gui.widgets import SelectBox
        w = self.widget
        w.text.setFocus()
        QTest.keyClicks(w.text, "/mo")
        QTest.keyClick(w.text, Qt.Key_Tab)
        self.assertFalse(w.text.toPlainText())
        self.assertTrue(w.model.view().isVisible())
        gateway = SelectBox(w)
        gateway.setGeometry(100, 200, 200, 44)
        gateway.addItems(["one", "two"])
        self.addCleanup(gateway.close)
        for combo in (w.model, gateway):
            if combo is gateway:
                combo.show()
                QTest.mouseClick(combo, Qt.LeftButton)
            self.app.processEvents()
            view = combo.view()
            index = view.model().index(1, 0)
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(index).center())
            self.assertEqual(combo.currentIndex(), 1)
            self.assertFalse(view.isVisible())
        self.assertIsNone(w.process)

    def test_transcript_expansion_and_resize(self):
        import json
        from MiniAgent.miniagent.agent_widgets import ToolText
        w = self.widget
        w.empty(False)
        w.chat.message("请写一个简单的网页", True)
        code = "<html>\n" + "  <p>hello</p>\n"*60 + "</html>"
        detail = w.chat.tool("write_file", json.dumps(dict(path="demo.html", content=code)), "ok")
        w.chat.message("已写入")
        for width, height in [(2560, 1524), (1000, 660)]:
            w.resize(width, height)
            toggle = w.chat.toggles[0]
            toggle.click()
            for _ in range(12):
                self.app.processEvents()
            self.assertTrue(detail.isVisible())
            self.assertLess(w.chat.questions[0][0].height(), 90)
            if width > 2000:
                self.assertGreater(w.chat.viewport().width(), 1600)
            self.assertEqual(w.chat.horizontalScrollBar().maximum(), 0)
            fields = detail.findChildren(ToolText)
            self.assertEqual([v.toPlainText() for v in fields], ["demo.html", code, "ok"])
            self.assertGreater(fields[1].verticalScrollBar().maximum(), 0)
            self.assertLess(detail.height(), 650)
            toggle.click()
            self.assertTrue(detail.isHidden())

    def test_menu_stays_inside_window_and_toggles_from_whole_control(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QWheelEvent
        w = self.widget
        w.empty(False)
        for combo in (w.model, w.permission):
            for x in (4, combo.width()//2, combo.width()-4):
                point = QPoint(x, combo.height()//2)
                QTest.mouseClick(combo, Qt.LeftButton, pos=point)
                self.app.processEvents()
                view = combo.view()
                self.assertTrue(view.isVisible())
                self.assertIs(view.window(), w)
                self.assertTrue(w.rect().contains(view.geometry()))
                self.assertLess(view.geometry().bottom(), combo.mapTo(w, QPoint()).y())
                QTest.mouseClick(combo, Qt.LeftButton, pos=point)
                self.assertFalse(view.isVisible())
            combo.showPopup()
            QTest.keyClick(combo.view(), Qt.Key_Escape)
            self.assertFalse(combo.view().isVisible())
            combo.showPopup()
            QTest.mouseClick(w.text.viewport(), Qt.LeftButton)
            self.assertFalse(combo.view().isVisible())
            combo.showPopup()
            point = QPoint(10, 10)
            wheel = QWheelEvent(point, w.mapToGlobal(point), QPoint(), QPoint(0, -120), Qt.NoButton,
                                Qt.NoModifier, Qt.ScrollUpdate, False)
            self.app.sendEvent(w.chat.viewport(), wheel)
            self.assertFalse(combo.view().isVisible())
            combo.showPopup()
            view = combo.view()
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(view.currentIndex()).center())
            self.assertFalse(view.isVisible())
